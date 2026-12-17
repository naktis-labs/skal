# SPDX-License-Identifier: MPL-2.0
"""Worker enrollment and establishment flows driven by the lifecycle helpers."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ENROLL = Path(os.environ.get('SKAL_WORKER_ENROLL', Path(__file__).resolve().parents[1] / 'lib/skal/worker-enroll.sh'))
READY = Path(os.environ.get('SKAL_WORKER_READY', Path(__file__).resolve().parents[1] / 'lib/skal/worker-ready.sh'))


def write(path, text, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


class WorkerEnroll(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / 'kubernetes'
        self.kubelet = self.root / 'kubelet'
        self.etcd = self.root / 'etcd'
        self.lifecycle = self.root / 'lifecycle'
        self.lifecycle.mkdir(mode=0o700)
        self.identity = write(self.root / 'identity.json', '{"nodeName": "worker"}')
        self.credential = write(self.root / 'bootstrap.conf', 'secret')
        self.ca = write(self.root / 'ca.crt', 'ca')
        self.kubectl = self.root / 'kubectl'
        self.kubectl.write_text('#!/bin/sh\nexit 0\n')
        self.kubectl.chmod(0o700)
        self.preflight = self.root / 'preflight.py'
        self.lifecycle_tool = self.root / 'lifecycle.py'
        self.bootstrap = self.root / 'bootstrap.sh'
        self.record = self.lifecycle / 'operation.json'
        self.calls = self.root / 'calls.log'
        self.write_helpers()

    def write_helpers(self):
        write(self.bootstrap, '''#!/usr/bin/env bash
set -euo pipefail
state=$1 kubelet=$2 etcd=$3 identity=$4 credential=$5
mkdir -p "$state/status"
cp -- "$identity" "$state/identity.json"
''', 0o700)
        write(self.preflight, '''#!/usr/bin/env python3
import json, os, sys
print(json.dumps({'outcome': os.environ.get('PREFLIGHT_OUTCOME', 'ready'),
                  'node': 'worker', 'target_endpoint': 'https://control:6443',
                  'ca_sha256': 'a' * 64, 'version': '1.36.4', 'fingerprint': 'b' * 64,
                  'error': 'blocked for test'}))
sys.exit(0 if os.environ.get('PREFLIGHT_OUTCOME', 'ready') == 'ready' else 1)
''', 0o700)
        write(self.lifecycle_tool, '''#!/usr/bin/env python3
import json, os, sys
payload = sys.stdin.read()
with open(os.environ['CALLS'], 'a') as log:
    log.write(sys.argv[2] + ' ' + payload + '\\n')
print(json.dumps({'phase': 'running', 'outcome': 'running'}))
''', 0o700)

    def env(self, **extra):
        environment = dict(os.environ, SKAL_WORKER_PREFLIGHT=str(self.preflight),
                           SKAL_WORKER_LIFECYCLE=str(self.lifecycle_tool),
                           SKAL_WORKER_BOOTSTRAP=str(self.bootstrap), CALLS=str(self.calls))
        environment.update(extra)
        return environment

    def enroll(self, **extra):
        return subprocess.run(['bash', str(ENROLL), str(self.state), str(self.kubelet), str(self.etcd),
                               str(self.identity), str(self.credential), str(self.lifecycle),
                               str(self.ca), 'worker', '1.36.4', str(self.kubectl)],
                              capture_output=True, text=True, env=self.env(**extra))

    def calls_log(self):
        return self.calls.read_text() if self.calls.exists() else ''


class EnrollFlow(WorkerEnroll):
    def test_fresh_enrollment_records_intent(self):
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('start ', self.calls_log())
        self.assertIn('https://control:6443', self.calls_log())

    def test_blocked_preflight_stops_before_record(self):
        result = self.enroll(PREFLIGHT_OUTCOME='blocked')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('blocked for test', result.stderr)
        self.assertEqual(self.calls_log(), '')

    def test_established_node_skips_preflight_and_record(self):
        (self.state / 'status').mkdir(parents=True)
        (self.state / 'status' / 'established').touch()
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls_log(), '')
        self.assertTrue((self.state / 'identity.json').exists())

    def test_established_node_still_validates_credentials(self):
        (self.state / 'status').mkdir(parents=True)
        (self.state / 'status' / 'established').touch()
        write(self.bootstrap, '''#!/usr/bin/env bash
set -euo pipefail
state=$1
if [ ! -s "$state/kubelet.conf" ]; then
  echo "established worker credentials missing; explicit recovery required" >&2
  exit 1
fi
''', 0o700)
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('recovery required', result.stderr)

    def test_lifecycle_start_failure_is_reported(self):
        write(self.lifecycle_tool, '''#!/usr/bin/env python3
import json, sys
print(json.dumps({'outcome': 'recovery_required', 'error': 'existing operation'}))
sys.exit(2)
''', 0o700)
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('existing operation', result.stderr)


class ReadyFlow(WorkerEnroll):
    def setUp(self):
        super().setUp()
        self.kubelet_conf = write(self.state / 'kubelet.conf', 'credentials')
        self.client_cert = write(self.kubelet / 'pki' / 'kubelet-client-current.pem', 'certificate')
        self.observe = self.root / 'observe.py'
        write(self.observe, '''#!/usr/bin/env python3
import json, os, sys
expected = ''
args = sys.argv[1:]
if '--expected-uid' in args:
    expected = args[args.index('--expected-uid') + 1]
uid = os.environ.get('NODE_UID', 'uid-1')
if expected and expected != uid:
    print(json.dumps({'error': 'worker node UID changed; recovery required'}))
    sys.exit(1)
print(json.dumps({'node_uid': uid}))
sys.exit(int(os.environ.get('OBSERVE_EXIT', '0')))
''', 0o700)
        self.record.write_text(json.dumps({'phase': 'running', 'outcome': 'running',
                                           'identity': {'node': 'worker', 'target_endpoint': 'https://control:6443',
                                                        'ca_sha256': 'a' * 64, 'version': '1.36.4',
                                                        'fingerprint': 'b' * 64}}))
        self.record.chmod(0o600)

    def ready(self, endpoint='', **extra):
        environment = dict(self.env(), SKAL_WORKER_OBSERVE=str(self.observe))
        environment.update(extra)
        return subprocess.run(['bash', str(READY), str(self.state), str(self.kubelet), str(self.lifecycle),
                               str(self.ca), 'worker', str(self.kubectl), endpoint],
                              capture_output=True, text=True, env=environment)

    def test_established_marker_requires_authoritative_observation(self):
        result = self.ready()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('complete ', self.calls_log())
        self.assertIn('uid-1', self.calls_log())
        self.assertTrue((self.state / 'status' / 'established').exists())

    def test_failed_observation_leaves_no_marker(self):
        result = self.ready(OBSERVE_EXIT='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.state / 'status' / 'established').exists())
        self.assertNotIn('complete ', self.calls_log())

    def test_configured_endpoint_mismatch_is_rejected(self):
        result = self.ready(endpoint='https://other:6443')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.state / 'status' / 'established').exists())

    def test_replaced_node_uid_is_rejected(self):
        self.record.write_text(json.dumps({'phase': 'running', 'outcome': 'running',
                                           'identity': {'node': 'worker', 'target_endpoint': 'https://control:6443',
                                                        'ca_sha256': 'a' * 64, 'version': '1.36.4',
                                                        'fingerprint': 'b' * 64},
                                           'evidence': {'node_uid': 'uid-old', 'node': 'worker'}}))
        self.record.chmod(0o600)
        result = self.ready()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.state / 'status' / 'established').exists())


if __name__ == '__main__':
    unittest.main()

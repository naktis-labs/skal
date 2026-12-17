# SPDX-License-Identifier: MPL-2.0
"""Worker enrollment and establishment flows driven by the lifecycle tool."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENROLL = Path(os.environ.get('SKAL_WORKER_ENROLL', ROOT / 'lib/skal/worker-enroll.sh'))
READY = Path(os.environ.get('SKAL_WORKER_READY', ROOT / 'lib/skal/worker-ready.sh'))
LIFECYCLE = Path(os.environ.get('SKAL_WORKER_LIFECYCLE', ROOT / 'lib/skal/worker-lifecycle.py'))
RETRY = Path(os.environ.get('SKAL_WORKER_ENROLL_RETRY', ROOT / 'lib/skal/worker-enroll-retry.sh'))

IDENTITY = {'node': 'worker', 'target_endpoint': 'https://control:6443',
            'ca_sha256': 'a' * 64, 'version': '1.36.4', 'fingerprint': 'b' * 64}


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
        self.lifecycle = self.root / 'worker-lifecycle'
        self.lifecycle.mkdir(mode=0o700)
        self.lifecycle.chmod(0o700)
        self.lock = self.root / '.skal-bootstrap.lock'
        self.identity = write(self.root / 'identity.json', '{"nodeName": "worker"}')
        self.credential = write(self.root / 'bootstrap.conf', 'secret')
        self.ca = write(self.root / 'ca.crt', 'ca')
        self.kubectl = write(self.root / 'kubectl', '#!/bin/sh\nexit 0\n', 0o700)
        self.preflight = write(self.root / 'preflight.py', PREFLIGHT, 0o700)
        self.observe = write(self.root / 'observe.py', OBSERVER, 0o700)
        self.bootstrap = write(self.root / 'bootstrap.sh', BOOTSTRAP, 0o700)

    def env(self, **extra):
        environment = dict(os.environ,
                           SKAL_WORKER_PREFLIGHT=str(self.preflight),
                           SKAL_WORKER_LIFECYCLE=str(LIFECYCLE),
                           SKAL_WORKER_OBSERVE=str(self.observe),
                           SKAL_WORKER_BOOTSTRAP=str(self.bootstrap),
                           RECORD=str(self.lifecycle / 'operation.json'))
        environment.update(extra)
        return environment

    def enroll(self, **extra):
        return subprocess.run(['bash', str(ENROLL), str(self.state), str(self.kubelet), str(self.etcd),
                               str(self.identity), str(self.credential), str(self.lifecycle),
                               str(self.ca), 'worker', '1.36.4', str(self.kubectl)],
                              capture_output=True, text=True, env=self.env(**extra))

    def enroll_with_retry(self, attempts=3, **extra):
        environment = self.env(**extra)
        environment['SKAL_WORKER_ENROLL_ATTEMPTS'] = str(attempts)
        environment['SKAL_WORKER_ENROLL_RETRY_DELAY'] = '0'
        return subprocess.run(['bash', str(RETRY), 'bash', str(ENROLL), str(self.state), str(self.kubelet),
                               str(self.etcd), str(self.identity), str(self.credential), str(self.lifecycle),
                               str(self.ca), 'worker', '1.36.4', str(self.kubectl)],
                              capture_output=True, text=True, env=environment)

    def ready(self, endpoint='', **extra):
        return subprocess.run(['bash', str(READY), str(self.state), str(self.kubelet), str(self.lifecycle),
                               str(self.ca), 'worker', str(self.kubectl), endpoint],
                              capture_output=True, text=True, env=self.env(**extra))

    def lifecycle_tool(self, *arguments, payload=None):
        return subprocess.run(['python3', str(LIFECYCLE), str(self.lifecycle), *arguments,
                               '--coordination-lock', str(self.lock)],
                              input=json.dumps(payload) if payload is not None else None,
                              capture_output=True, text=True)

    def record(self):
        result = subprocess.run(['python3', str(LIFECYCLE), str(self.lifecycle), 'status'],
                                 capture_output=True, text=True)
        return json.loads(result.stdout)

    def start_record(self, identity=None):
        result = self.lifecycle_tool('start', payload=identity or IDENTITY)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)


PREFLIGHT = '''#!/usr/bin/env python3
import json, os, sys
plan = {'outcome': os.environ.get('PREFLIGHT_OUTCOME', 'ready'),
        'node': 'worker', 'target_endpoint': 'https://control:6443',
        'ca_sha256': 'a' * 64, 'version': '1.36.4', 'fingerprint': 'b' * 64}
if plan['outcome'] != 'ready':
    plan['error'] = os.environ.get('PREFLIGHT_ERROR', 'blocked for test')
    plan['error_code'] = os.environ.get(
        'PREFLIGHT_ERROR_CODE',
        'api_unavailable' if plan['outcome'] == 'retryable' else 'invalid_input')
plan['retryable'] = plan['outcome'] == 'retryable'
print(json.dumps(plan))
sys.exit({'ready': 0, 'retryable': 75}.get(plan['outcome'], 1))
'''

OBSERVER = '''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
expected = args[args.index('--expected-uid') + 1] if '--expected-uid' in args else ''
if os.environ.get('OBSERVE_EMPTY'):
    sys.exit(1)
code = os.environ.get('OBSERVE_ERROR', '')
if code:
    print(json.dumps({'error': code}))
    sys.exit(1)
uid = os.environ.get('NODE_UID', 'uid-1')
if expected and expected != uid:
    print(json.dumps({'error': 'node_uid_changed'}))
    sys.exit(1)
print(json.dumps({'node_uid': uid}))
'''

BOOTSTRAP = '''#!/usr/bin/env bash
set -euo pipefail
state=$1 kubelet=$2 etcd=$3 identity=$4 credential=$5
mkdir -p "$state/status"
cp -- "$identity" "$state/identity.json"
'''

# A preflight that fails transiently for the first attempts and then reports
# a ready plan, so the repeated enrollment can be observed.
FLAKY_PREFLIGHT = '''#!/usr/bin/env python3
import json, os, sys
counter = os.environ['PREFLIGHT_COUNTER']
count = 0
if os.path.exists(counter):
    count = int(open(counter).read().strip())
with open(counter, 'w') as handle:
    handle.write(str(count + 1))
failures = int(os.environ.get('PREFLIGHT_FAILURES', '0'))
plan = {'outcome': 'ready', 'node': 'worker', 'target_endpoint': 'https://control:6443',
        'ca_sha256': 'a' * 64, 'version': '1.36.4', 'fingerprint': 'b' * 64, 'retryable': False}
if count < failures:
    plan['outcome'] = 'retryable'
    plan['retryable'] = True
    plan['error'] = 'the API server could not be reached'
    plan['error_code'] = 'api_unavailable'
print(json.dumps(plan))
sys.exit(75 if plan['outcome'] == 'retryable' else 0)
'''


class EnrollFlow(WorkerEnroll):
    def test_fresh_enrollment_records_intent(self):
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        record = self.record()
        self.assertEqual(record['phase'], 'running')
        self.assertEqual(record['identity']['node'], 'worker')
        self.assertEqual(record['identity']['target_endpoint'], 'https://control:6443')
        self.assertTrue((self.state / 'identity.json').exists())

    def test_record_never_holds_a_credential(self):
        self.assertEqual(self.enroll().returncode, 0)
        text = (self.lifecycle / 'operation.json').read_text()
        self.assertNotIn('secret', text)
        self.assertNotIn('token', text)

    def test_blocked_preflight_stops_before_record(self):
        result = self.enroll(PREFLIGHT_OUTCOME='blocked')
        self.assertEqual(result.returncode, 1)
        self.assertIn('blocked for test', result.stderr)
        self.assertFalse((self.lifecycle / 'operation.json').exists())
        self.assertFalse(self.state.exists())

    def test_a_transient_preflight_failure_is_retryable(self):
        # The API server could not be reached: the plan is not a decision, so
        # nothing is created and the enrollment may be repeated.
        result = self.enroll(PREFLIGHT_OUTCOME='retryable',
                             PREFLIGHT_ERROR='the API server could not be reached')
        self.assertEqual(result.returncode, 75)
        self.assertIn('the API server could not be reached', result.stderr)
        # The stable code of the plan is reported to the operator.
        self.assertIn('api_unavailable', result.stderr)
        self.assertFalse((self.lifecycle / 'operation.json').exists())
        self.assertFalse(self.state.exists())

    def test_a_trust_failure_in_the_preflight_fails_closed(self):
        # A certificate the worker does not trust is permanent: it must not
        # be retried as if the API server were unavailable.
        result = self.enroll(PREFLIGHT_OUTCOME='blocked',
                             PREFLIGHT_ERROR='the API server certificate is not trusted',
                             PREFLIGHT_ERROR_CODE='trust_failed')
        self.assertEqual(result.returncode, 1)
        self.assertNotEqual(result.returncode, 75)
        self.assertIn('trust_failed', result.stderr)
        self.assertFalse((self.lifecycle / 'operation.json').exists())
        self.assertFalse(self.state.exists())

    def test_a_transient_preflight_failure_without_a_plan_is_retryable(self):
        write(self.preflight, '#!/usr/bin/env python3\nimport sys\nsys.exit(75)\n', 0o700)
        result = self.enroll()
        self.assertEqual(result.returncode, 75)
        self.assertFalse((self.lifecycle / 'operation.json').exists())
        self.assertFalse(self.state.exists())

    def test_a_repeated_enrollment_keeps_one_operation(self):
        # The repeated enrollment decides nothing until the control plane
        # answers. The record it writes afterwards is the only operation: the
        # earlier attempts left no evidence and the operation identifier is
        # not replaced.
        counter = self.root / 'preflight-counter'
        self.preflight = write(self.root / 'flaky.py', FLAKY_PREFLIGHT, 0o700)
        result = self.enroll_with_retry(PREFLIGHT_FAILURES='2', PREFLIGHT_COUNTER=str(counter))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(int(counter.read_text().strip()), 3)
        record = self.record()
        self.assertEqual(record['phase'], 'running')
        self.assertTrue(record['operation_id'])
        self.assertNotIn('previous_operations', record)
        operation_id = record['operation_id']

        # A further enrollment of the same identity continues the operation
        # instead of archiving it and starting a new one.
        self.assertEqual(self.enroll(PREFLIGHT_COUNTER=str(counter),
                                     PREFLIGHT_FAILURES='0').returncode, 0)
        repeated = self.record()
        self.assertEqual(repeated['operation_id'], operation_id)
        self.assertNotIn('previous_operations', repeated)

    def test_a_transient_failure_leaves_a_recovery_record_untouched(self):
        # A record that needs explicit recovery stays exactly as it is. A
        # transient outage must neither clear it nor archive it.
        started = self.start_record()
        self.lifecycle_tool('recovery', payload={'reason': 'credentials_invalid'})
        escalated = self.record()
        self.assertEqual(escalated['phase'], 'recovery_required')
        result = self.enroll(PREFLIGHT_OUTCOME='retryable',
                             PREFLIGHT_ERROR='the API server could not be reached')
        self.assertEqual(result.returncode, 75)
        record = self.record()
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'credentials_invalid')
        self.assertEqual(record['operation_id'], started['operation_id'])
        self.assertNotIn('previous_operations', record)

    def test_a_transient_failure_leaves_a_running_record_untouched(self):
        # An unfinished operation stays exactly as it is. A transient outage
        # decides nothing and changes no evidence.
        started = self.start_record()
        result = self.enroll(PREFLIGHT_OUTCOME='retryable',
                             PREFLIGHT_ERROR='the API server could not be reached')
        self.assertEqual(result.returncode, 75)
        record = self.record()
        self.assertEqual(record['phase'], 'running')
        self.assertEqual(record['operation_id'], started['operation_id'])
        self.assertNotIn('previous_operations', record)

    def test_an_unreadable_preflight_plan_fails_closed(self):
        write(self.preflight, '#!/usr/bin/env python3\nimport sys\nsys.exit(2)\n', 0o700)
        result = self.enroll()
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.lifecycle / 'operation.json').exists())
        self.assertFalse(self.state.exists())

    def test_missing_helper_reports_a_diagnostic(self):
        result = self.enroll(SKAL_WORKER_PREFLIGHT='/nonexistent/worker-preflight.py')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('required helper is missing', result.stderr)

    def test_completed_record_does_not_restore_marker_without_observation(self):
        self.start_record()
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        write(self.state / 'kubelet.conf', 'credentials')
        write(self.kubelet / 'pki' / 'kubelet-client-current.pem', 'certificate')
        result = self.enroll(OBSERVE_ERROR='node_not_found')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.state / 'status' / 'established').exists())
        self.assertEqual(self.record()['failure_reason'], 'node_missing')

    def test_completed_record_rejected_credentials_require_recovery(self):
        self.start_record()
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        write(self.state / 'kubelet.conf', 'credentials')
        write(self.kubelet / 'pki' / 'kubelet-client-current.pem', 'certificate')
        result = self.enroll(OBSERVE_ERROR='unauthorized')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotEqual(result.returncode, 75)
        self.assertFalse((self.state / 'status' / 'established').exists())
        self.assertEqual(self.record()['failure_reason'], 'credentials_invalid')

    def test_a_trust_failure_in_the_observation_requires_recovery(self):
        # A trust failure that the observer reports is permanent: it must not
        # be retried as if the API server were unavailable.
        self.start_record()
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        write(self.state / 'kubelet.conf', 'credentials')
        write(self.kubelet / 'pki' / 'kubelet-client-current.pem', 'certificate')
        result = self.enroll(OBSERVE_ERROR='trust_failed')
        self.assertEqual(result.returncode, 1)
        self.assertNotEqual(result.returncode, 75)
        self.assertFalse((self.state / 'status' / 'established').exists())
        record = self.record()
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'credentials_invalid')

    def test_an_unknown_observation_failure_fails_closed(self):
        # An error code the contract does not define is permanent: it must not
        # be treated as a transient outage.
        self.start_record()
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        write(self.state / 'kubelet.conf', 'credentials')
        write(self.kubelet / 'pki' / 'kubelet-client-current.pem', 'certificate')
        result = self.enroll(OBSERVE_ERROR='something_new')
        self.assertEqual(result.returncode, 1)
        self.assertNotEqual(result.returncode, 75)
        record = self.record()
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'observation_inconsistent')

    def test_completed_record_keeps_evidence_during_api_outage(self):
        self.start_record()
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        write(self.state / 'kubelet.conf', 'credentials')
        write(self.kubelet / 'pki' / 'kubelet-client-current.pem', 'certificate')
        before = self.record()
        result = self.enroll(OBSERVE_ERROR='unavailable')
        # The API server could not be reached: the enrollment is transient and
        # may be repeated, and the recorded evidence is not touched.
        self.assertEqual(result.returncode, 75)
        self.assertEqual(self.record(), before)
        self.assertFalse((self.state / 'status' / 'established').exists())
        self.assertEqual(self.enroll().returncode, 0)
        self.assertTrue((self.state / 'status' / 'established').exists())

    def test_completed_record_restores_marker_after_matching_observation(self):
        self.start_record()
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        write(self.state / 'kubelet.conf', 'credentials')
        write(self.kubelet / 'pki' / 'kubelet-client-current.pem', 'certificate')
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.state / 'status' / 'established').exists())

    def test_missing_observer_blocks_enrollment(self):
        result = self.enroll(SKAL_WORKER_OBSERVE='/nonexistent/worker-observe.py')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('required helper is missing', result.stderr)
        self.assertFalse((self.lifecycle / 'operation.json').exists())

    def test_the_plan_is_made_under_the_node_lock(self):
        probe = self.root / 'lock-probe'
        write(self.preflight, '''#!/usr/bin/env python3
import fcntl, json, os, sys
state = 'held'
fd = os.open(os.environ['LOCK_PATH'], os.O_RDWR)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    fcntl.flock(fd, fcntl.LOCK_UN)
    state = 'free'
except OSError:
    pass
open(os.environ['LOCK_PROBE'], 'w').write(state)
print(json.dumps({'outcome': 'ready', 'node': 'worker', 'target_endpoint': 'https://control:6443',
                  'ca_sha256': 'a' * 64, 'version': '1.36.4', 'fingerprint': 'b' * 64}))
''', 0o700)
        result = self.enroll(LOCK_PATH=str(self.lock), LOCK_PROBE=str(probe))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(probe.read_text(), 'held')
        # The intent is recorded under the same lock: the lifecycle tool
        # refuses a start that claims a held lock that is free, so a recorded
        # intent proves the lock was held across the plan and the start.
        self.assertEqual(self.record()['phase'], 'running')

    def test_intent_is_recorded_before_local_state(self):
        write(self.bootstrap, '''#!/usr/bin/env bash
set -euo pipefail
[ -f "$RECORD" ] || { echo "no enrollment record" >&2; exit 1; }
mkdir -p "$1/status"
''', 0o700)
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_local_state_records_a_failure(self):
        write(self.bootstrap, '''#!/usr/bin/env bash
set -euo pipefail
echo "cannot prepare state" >&2
exit 1
''', 0o700)
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        record = self.record()
        self.assertEqual(record['phase'], 'failed')
        self.assertEqual(record['failure_reason'], 'bootstrap_failed')

    def test_failed_operation_is_retried_with_the_same_identity(self):
        write(self.bootstrap, '#!/usr/bin/env bash\nexit 1\n', 0o700)
        self.assertNotEqual(self.enroll().returncode, 0)
        write(self.bootstrap, BOOTSTRAP, 0o700)
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        record = self.record()
        self.assertEqual(record['phase'], 'running')
        self.assertEqual(record['identity']['node'], 'worker')
        self.assertEqual(len(record['previous_operations']), 1)
        self.assertEqual(record['previous_operations'][0]['phase'], 'failed')
        self.assertEqual(record['previous_operations'][0]['failure_reason'], 'bootstrap_failed')

    def test_established_worker_requires_a_record(self):
        (self.state / 'status').mkdir(parents=True)
        (self.state / 'status' / 'established').touch()
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('explicit recovery required', result.stderr)

    def test_established_worker_with_a_record_is_not_re_enrolled(self):
        (self.state / 'status').mkdir(parents=True)
        (self.state / 'status' / 'established').touch()
        write(self.state / 'kubelet.conf', 'credentials')
        write(self.kubelet / 'pki' / 'kubelet-client-current.pem', 'certificate')
        self.start_record()
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.record()['phase'], 'completed')

    def test_established_worker_without_credentials_requires_recovery(self):
        (self.state / 'status').mkdir(parents=True)
        (self.state / 'status' / 'established').touch()
        self.start_record()
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('explicit recovery required', result.stderr)
        record = self.record()
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'credentials_missing')

    def test_established_worker_with_a_recovery_record_is_not_re_enrolled(self):
        (self.state / 'status').mkdir(parents=True)
        (self.state / 'status' / 'established').touch()
        write(self.state / 'kubelet.conf', 'credentials')
        write(self.kubelet / 'pki' / 'kubelet-client-current.pem', 'certificate')
        self.start_record()
        self.lifecycle_tool('recovery', payload={'reason': 'node_uid_changed'})
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('explicit recovery', result.stderr)
        self.assertEqual(self.record()['phase'], 'recovery_required')

    def test_established_worker_with_a_failed_record_is_not_re_enrolled(self):
        (self.state / 'status').mkdir(parents=True)
        (self.state / 'status' / 'established').touch()
        write(self.state / 'kubelet.conf', 'credentials')
        write(self.kubelet / 'pki' / 'kubelet-client-current.pem', 'certificate')
        self.start_record()
        self.lifecycle_tool('fail', payload={'reason': 'bootstrap_failed'})
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('failed previously', result.stderr)
        self.assertEqual(self.record()['phase'], 'failed')

    def test_retry_after_a_lost_record_observes_the_authoritative_state(self):
        # The node is registered but the local record was lost: the retry must
        # confirm the registration instead of enrolling again.
        write(self.kubelet / 'pki' / 'kubelet-client-current.pem', 'certificate')
        write(self.state / 'kubelet.conf', 'credentials')
        (self.state / 'status').mkdir(parents=True, exist_ok=True)
        self.start_record()
        self.lifecycle_tool('fail', payload={'reason': 'bootstrap_failed'})
        result = self.enroll()
        self.assertEqual(result.returncode, 0, result.stderr)
        record = self.record()
        self.assertEqual(record['phase'], 'completed')
        self.assertEqual(record['evidence']['node_uid'], 'uid-1')
        self.assertTrue((self.state / 'status' / 'established').exists())


    def test_a_completed_enrollment_without_credentials_writes_no_marker(self):
        self.start_record()
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        result = self.enroll()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('explicit recovery required', result.stderr)
        self.assertFalse((self.state / 'status' / 'established').exists())
        record = self.record()
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'credentials_missing')

class ReadyFlow(WorkerEnroll):
    def setUp(self):
        super().setUp()
        write(self.kubelet / 'pki' / 'kubelet-client-current.pem', 'certificate')
        write(self.state / 'kubelet.conf', 'credentials')
        self.start_record()

    def test_established_marker_requires_authoritative_observation(self):
        result = self.ready()
        self.assertEqual(result.returncode, 0, result.stderr)
        record = self.record()
        self.assertEqual(record['phase'], 'completed')
        self.assertEqual(record['evidence']['node_uid'], 'uid-1')
        self.assertEqual(record['evidence']['node'], 'worker')
        self.assertTrue((self.state / 'status' / 'established').exists())

    def test_missing_registration_is_pending_and_not_a_failure(self):
        result = self.ready(OBSERVE_ERROR='node_not_found')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.state / 'status' / 'established').exists())
        record = self.record()
        self.assertEqual(record['phase'], 'pending')
        self.assertEqual(record['pending_reason'], 'registration_pending')

    def test_unreachable_api_is_pending(self):
        result = self.ready(OBSERVE_ERROR='unavailable')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.record()['phase'], 'pending')

    def test_rejected_credential_is_a_failure(self):
        result = self.ready(OBSERVE_ERROR='unauthorized')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.state / 'status' / 'established').exists())
        record = self.record()
        self.assertEqual(record['phase'], 'failed')
        self.assertEqual(record['failure_reason'], 'verification_failed')

    def test_replaced_node_uid_requires_recovery(self):
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-old', 'node': 'worker'})
        result = self.ready()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.state / 'status' / 'established').exists())
        record = self.record()
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'node_uid_changed')

    def test_configured_endpoint_mismatch_is_rejected(self):
        result = self.ready(endpoint='https://other:6443')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.state / 'status' / 'established').exists())
        self.assertEqual(self.record()['phase'], 'running')

    def test_a_failed_enrollment_is_not_retried_silently(self):
        self.lifecycle_tool('fail', payload={'reason': 'bootstrap_failed'})
        result = self.ready()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('failed previously', result.stderr)
        self.assertEqual(self.record()['phase'], 'failed')

    def test_a_recovery_required_enrollment_is_reported(self):
        self.lifecycle_tool('recovery', payload={'reason': 'node_uid_changed'})
        result = self.ready()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('explicit recovery', result.stderr)
        self.assertFalse((self.state / 'status' / 'established').exists())

    def test_a_completed_enrollment_keeps_the_marker(self):
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        result = self.ready()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.state / 'status' / 'established').exists())

    def test_missing_established_credentials_require_recovery(self):
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        (self.state / 'kubelet.conf').unlink()
        result = self.ready()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('explicit recovery', result.stderr)
        record = self.record()
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'credentials_missing')

    def test_a_missing_registered_node_requires_recovery(self):
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        result = self.ready(OBSERVE_ERROR='node_not_found')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('explicit recovery', result.stderr)
        record = self.record()
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'node_missing')

    def test_a_rejected_credential_requires_recovery(self):
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        result = self.ready(OBSERVE_ERROR='unauthorized')
        self.assertNotEqual(result.returncode, 0)
        record = self.record()
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'credentials_invalid')

    def test_an_empty_observation_is_not_a_confirmation(self):
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        result = self.ready(OBSERVE_EMPTY='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.state / 'status' / 'established').exists())
        record = self.record()
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'observation_inconsistent')

    def test_an_unreachable_api_leaves_the_record_alone(self):
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        result = self.ready(OBSERVE_ERROR='unavailable')
        self.assertNotEqual(result.returncode, 0)
        record = self.record()
        self.assertEqual(record['phase'], 'completed')
        self.assertNotIn('failure_reason', record)

    def test_an_untrusted_api_requires_recovery(self):
        # The worker does not trust the API server. That is permanent, so the
        # service must not retry it as a transient outage.
        self.lifecycle_tool('complete', payload={'node_uid': 'uid-1', 'node': 'worker'})
        result = self.ready(OBSERVE_ERROR='trust_failed')
        self.assertNotEqual(result.returncode, 0)
        record = self.record()
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'credentials_invalid')


if __name__ == '__main__':
    unittest.main()

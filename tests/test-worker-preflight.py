# SPDX-License-Identifier: MPL-2.0
"""Read-only worker enrollment preflight behavior."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(os.environ.get("SKAL_WORKER_PREFLIGHT", Path(__file__).resolve().parents[1] / "lib/skal/worker-preflight.py"))

class Preflight(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fake = self.root / "kubectl"
        self.fake.write_text('''#!/bin/sh
case "$*" in
 *"config view"*) printf '%s' "$CONFIG";;
 *"get --raw=/version"*) printf '%s' "$VERSION";;
 *"auth can-i"*) printf '%s' "$AUTH"; [ "$AUTH" = yes ];;
 *"auth whoami"*) printf '%s' "$WHOAMI";;
 *) exit 1;;
esac
''')
        self.fake.chmod(0o700)
        self.ca = self.root / "ca"
        self.ca.write_text("test-ca")
        (self.root / 'identity').write_text('{"schema": 1}')
        self.cred = self.root / "bootstrap"
        self.cred.write_text("secret")
        self.cred.chmod(0o600)
        import base64
        self.config = json.dumps({"clusters": [{"cluster": {"server": "https://cluster:6443", "certificate-authority-data": base64.b64encode(b"test-ca").decode()}}], "users": [{"user": {"token": "secret"}}]})

    def run_plan(self, version='v1.36.4', auth='yes', desired='1.36.4', whoami=None):
        return subprocess.run(['python3', str(SCRIPT), '--kubeconfig', str(self.cred), '--ca', str(self.ca), '--node', 'worker', '--version', desired, '--kubectl', str(self.fake), '--state', str(self.root / 'state'), '--identity', str(self.root / 'identity'), '--kubelet-state', str(self.root / 'kubelet'), '--etcd-state', str(self.root / 'etcd')], env=dict(os.environ, CONFIG=self.config, VERSION=json.dumps({'gitVersion': version}), AUTH=auth, WHOAMI=json.dumps(whoami or {'status': {'userInfo': {'username': 'system:bootstrap:abcdef', 'groups': ['system:bootstrappers']}}})), capture_output=True, text=True)

    def test_valid_plan_has_no_mutation_or_secrets(self):
        before = set(self.root.iterdir())
        result = self.run_plan()
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'ready')
        self.assertEqual(plan['node'], 'worker')
        self.assertEqual(plan['target_endpoint'], 'https://cluster:6443')
        self.assertEqual(len(plan['ca_sha256']), 64)
        self.assertEqual(len(plan['fingerprint']), 64)
        self.assertNotEqual(plan['ca_sha256'], plan['fingerprint'])
        self.assertNotIn('secret', result.stdout + result.stderr)
        self.assertEqual(before, set(self.root.iterdir()))

    def test_newer_worker_is_blocked(self):
        result = self.run_plan(version='v1.35.0')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['outcome'], 'blocked')

    def test_unauthorized_token_is_blocked(self):
        result = self.run_plan(auth='no')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['outcome'], 'blocked')
        self.assertEqual(json.loads(result.stdout)['error'], 'bootstrap token lacks required CSR authorization')

    def test_proxy_override_is_blocked(self):
        config = json.loads(self.config)
        config['clusters'][0]['cluster']['proxy-url'] = 'http://attacker'
        self.config = json.dumps(config)
        self.assertNotEqual(self.run_plan().returncode, 0)

    def test_endpoint_credentials_are_rejected_without_leak(self):
        config = json.loads(self.config)
        config['clusters'][0]['cluster']['server'] = 'https://secret@cluster:6443'
        self.config = json.dumps(config)
        result = self.run_plan()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('secret', result.stdout + result.stderr)

    def test_anonymous_identity_is_blocked(self):
        whoami = {'status': {'userInfo': {'username': 'system:anonymous', 'groups': ['system:unauthenticated']}}}
        self.assertNotEqual(self.run_plan(whoami=whoami).returncode, 0)

    def test_existing_unmanaged_state_is_blocked(self):
        (self.root / 'state').mkdir()
        result = self.run_plan()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'unmanaged or inconsistent worker state')

    def test_an_incomplete_enrollment_is_retryable(self):
        # The state of an interrupted enrollment matches the desired identity:
        # the plan is ready and the enrollment may be retried.
        state = self.root / 'state'
        (state / 'status').mkdir(parents=True)
        state.chmod(0o700)
        (state / 'identity.json').write_text('{"schema": 1}')
        result = self.run_plan()
        self.assertEqual(result.returncode, 0, result.stdout)
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'ready')
        self.assertEqual(plan['checks']['existingState'], 'incomplete enrollment')

    def test_a_different_identity_in_existing_state_is_blocked(self):
        state = self.root / 'state'
        (state / 'status').mkdir(parents=True)
        state.chmod(0o700)
        (state / 'identity.json').write_text('{"schema": 2}')
        result = self.run_plan()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'unmanaged or inconsistent worker state')

    def test_an_established_worker_has_no_applicable_plan(self):
        state = self.root / 'state'
        (state / 'status').mkdir(parents=True)
        state.chmod(0o700)
        (state / 'identity.json').write_text('{"schema": 1}')
        (state / 'status' / 'established').touch()
        result = self.run_plan()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'worker is established; enrollment plan is not applicable')

    def test_existing_kubelet_data_blocks_adoption(self):
        kubelet = self.root / 'kubelet'
        kubelet.mkdir()
        (kubelet / 'data').write_text('preserve')
        self.assertNotEqual(self.run_plan().returncode, 0)

    def test_skew_boundaries(self):
        self.assertEqual(self.run_plan(version='v1.36.4', desired='1.33.0').returncode, 0)
        self.assertNotEqual(self.run_plan(version='v1.36.4', desired='1.32.0').returncode, 0)
        self.assertEqual(self.run_plan(version='v1.26.0', desired='1.24.0').returncode, 0)
        self.assertNotEqual(self.run_plan(version='v1.27.0', desired='1.24.0').returncode, 0)

    def test_insecure_credential_permissions_are_blocked(self):
        self.cred.chmod(0o644)
        self.assertNotEqual(self.run_plan().returncode, 0)

    def test_symlink_credential_is_blocked(self):
        self.cred.unlink()
        self.cred.symlink_to(self.ca)
        self.assertNotEqual(self.run_plan().returncode, 0)

    def test_rejected_token_reports_authorization(self):
        self.fake.write_text('#!/bin/sh\ncase "$*" in\n *"config view"*) printf \'%s\' "$CONFIG";;\n *) echo "error: You must be logged in to the server (Unauthorized)" >&2; exit 1;;\nesac\n')
        self.fake.chmod(0o700)
        result = self.run_plan()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'bootstrap token was rejected by the API server')

    def test_unreachable_api_reports_generic_failure(self):
        self.fake.write_text('#!/bin/sh\nexit 7\n')
        self.fake.chmod(0o700)
        result = self.run_plan()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'preflight input or API request failed')

    def test_bad_ca_is_blocked(self):
        self.ca.write_text('wrong')
        self.assertNotEqual(self.run_plan().returncode, 0)

    def test_unknown_server_version_is_blocked(self):
        self.assertNotEqual(self.run_plan(version='garbage').returncode, 0)

if __name__ == '__main__':
    unittest.main()

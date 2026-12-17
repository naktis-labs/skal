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
if [ -n "$FAIL_COMMAND" ]; then
  case "$*" in
    *"$FAIL_COMMAND"*) echo "$FAIL_MESSAGE" >&2; exit "${FAIL_CODE:-1}";;
  esac
fi
if [ -n "$HANG_COMMAND" ]; then
  case "$*" in
    *"$HANG_COMMAND"*) exec sleep "${HANG_SECONDS:-30}";;
  esac
fi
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

    def run_plan(self, version='v1.36.4', auth='yes', desired='1.36.4', whoami=None, timeout=None, **environment):
        command = ['python3', str(SCRIPT), '--kubeconfig', str(self.cred), '--ca', str(self.ca),
                   '--node', 'worker', '--version', desired, '--kubectl', str(self.fake),
                   '--state', str(self.root / 'state'), '--identity', str(self.root / 'identity'),
                   '--kubelet-state', str(self.root / 'kubelet'), '--etcd-state', str(self.root / 'etcd')]
        if timeout is not None:
            command += ['--timeout', str(timeout)]
        env = dict(os.environ, CONFIG=self.config, VERSION=json.dumps({'gitVersion': version}), AUTH=auth, WHOAMI=json.dumps(whoami or {'status': {'userInfo': {'username': 'system:bootstrap:abcdef', 'groups': ['system:bootstrappers']}}}))
        env.update(environment)
        return subprocess.run(command, env=env, capture_output=True, text=True)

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
        plan = json.loads(result.stdout)
        self.assertEqual(plan['error'], 'bootstrap token was rejected by the API server')
        # A rejected credential is permanent: it is not retried.
        self.assertEqual(plan['outcome'], 'blocked')
        self.assertFalse(plan['retryable'])
        self.assertEqual(result.returncode, 1)

    def test_a_failing_config_command_is_not_retryable(self):
        # The kubeconfig is read locally: a command that cannot read it is a
        # local problem and must not be retried as if the API were down.
        result = self.run_plan(FAIL_COMMAND='config view',
                               FAIL_MESSAGE='error: error loading config file "bootstrap": invalid configuration')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'blocked')
        self.assertFalse(plan['retryable'])
        self.assertEqual(plan['error_code'], 'invalid_config')
        self.assertEqual(result.returncode, 1)

    def test_an_unreachable_api_is_retryable(self):
        # A transport failure of an API request says nothing about the
        # credentials or the local files: the inspection may be repeated.
        result = self.run_plan(FAIL_COMMAND='get --raw=/version',
                               FAIL_MESSAGE='The connection to the server cluster:6443 was refused - did you specify the right host or port?')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'retryable')
        self.assertTrue(plan['retryable'])
        self.assertEqual(plan['error_code'], 'api_unavailable')
        self.assertEqual(result.returncode, 75)

    def test_a_timed_out_request_is_retryable(self):
        result = self.run_plan(timeout=1, HANG_COMMAND='get --raw=/version')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'retryable')
        self.assertTrue(plan['retryable'])
        self.assertEqual(plan['error_code'], 'timeout')
        self.assertEqual(result.returncode, 75)

    def test_a_forbidden_credential_is_not_retryable(self):
        result = self.run_plan(FAIL_COMMAND='auth can-i',
                               FAIL_MESSAGE='Error from server (Forbidden): certificatesigningrequests.certificates.k8s.io is forbidden')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'blocked')
        self.assertFalse(plan['retryable'])
        self.assertEqual(plan['error_code'], 'credentials_rejected')
        self.assertEqual(result.returncode, 1)

    def test_a_server_side_error_is_retryable(self):
        # The API server answered with an error status. That is transient in
        # the same way an unreachable API server is, and the observer treats
        # it the same way.
        result = self.run_plan(FAIL_COMMAND='get --raw=/version',
                               FAIL_MESSAGE='Error from server (ServiceUnavailable): the server is currently unable to handle the request')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'retryable')
        self.assertTrue(plan['retryable'])
        self.assertEqual(plan['error_code'], 'api_unavailable')
        self.assertEqual(result.returncode, 75)

    def test_a_server_error_status_is_retryable(self):
        result = self.run_plan(FAIL_COMMAND='get --raw=/version',
                               FAIL_MESSAGE='Error from server (InternalError): an error on the server has prevented the request from succeeding')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'retryable')
        self.assertEqual(plan['error_code'], 'api_unavailable')

    def test_a_rate_limited_api_is_retryable(self):
        result = self.run_plan(FAIL_COMMAND='get --raw=/version',
                               FAIL_MESSAGE='Error from server (TooManyRequests): please try again later')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'retryable')
        self.assertEqual(plan['error_code'], 'api_unavailable')

    def test_a_failed_trust_check_is_not_retryable(self):
        # A certificate the worker does not trust is a trust failure, not an
        # outage: it must not be retried.
        result = self.run_plan(FAIL_COMMAND='get --raw=/version',
                               FAIL_MESSAGE='x509: certificate signed by unknown authority')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'blocked')
        self.assertFalse(plan['retryable'])
        self.assertEqual(plan['error_code'], 'trust_failed')
        self.assertEqual(result.returncode, 1)

    def test_an_expired_server_certificate_is_not_retryable(self):
        result = self.run_plan(FAIL_COMMAND='get --raw=/version',
                               FAIL_MESSAGE='x509: certificate has expired or is not yet valid: current time is too late')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'blocked')
        self.assertEqual(plan['error_code'], 'trust_failed')

    def test_a_rejected_client_certificate_is_not_retryable(self):
        # The API server refuses the worker's own certificate. The message
        # names no x509 condition, so it must still be a trust failure.
        result = self.run_plan(FAIL_COMMAND='get --raw=/version',
                               FAIL_MESSAGE='remote error: tls: unknown certificate authority')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'blocked')
        self.assertEqual(plan['error_code'], 'trust_failed')
        self.assertEqual(result.returncode, 1)

    def test_a_dropped_connection_is_retryable(self):
        # The connection ended before an answer arrived.
        result = self.run_plan(FAIL_COMMAND='get --raw=/version',
                               FAIL_MESSAGE='error: EOF')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'retryable')
        self.assertEqual(plan['error_code'], 'api_unavailable')

    def test_an_unrelated_word_is_not_a_dropped_connection(self):
        # The end-of-file marker is matched as a word of its own, so a message
        # that merely contains the letters is not an outage.
        result = self.run_plan(FAIL_COMMAND='get --raw=/version',
                               FAIL_MESSAGE='error: the endpoint beof.example.com:6443 is not allowed')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'blocked')
        self.assertNotEqual(plan['error_code'], 'api_unavailable')

    def test_a_closed_connection_is_retryable(self):
        # The API server closed the connection while the request was in
        # flight, for example while it restarts. That is transient.
        result = self.run_plan(FAIL_COMMAND='get --raw=/version',
                               FAIL_MESSAGE='error: Get "https://cluster:6443/api?timeout=10s": http2: server sent GOAWAY and closed the connection')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'retryable')
        self.assertEqual(plan['error_code'], 'api_unavailable')

    def test_a_broken_connection_is_retryable(self):
        result = self.run_plan(FAIL_COMMAND='get --raw=/version',
                               FAIL_MESSAGE='error: write tcp 10.0.0.1:44321->10.0.0.2:6443: write: broken pipe')
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'retryable')
        self.assertEqual(plan['error_code'], 'api_unavailable')

    def test_every_failure_reports_a_code(self):
        cases = (
            ({'FAIL_COMMAND': 'config view', 'FAIL_MESSAGE': 'error: invalid configuration'}, 'invalid_config', 'blocked'),
            ({'FAIL_COMMAND': 'get --raw=/version',
              'FAIL_MESSAGE': 'The connection to the server cluster:6443 was refused'}, 'api_unavailable', 'retryable'),
            ({'FAIL_COMMAND': 'get --raw=/version',
              'FAIL_MESSAGE': 'Error from server (ServiceUnavailable): the server is currently unable to handle the request'},
             'api_unavailable', 'retryable'),
            ({'FAIL_COMMAND': 'get --raw=/version',
              'FAIL_MESSAGE': 'x509: certificate signed by unknown authority'}, 'trust_failed', 'blocked'),
            ({'FAIL_COMMAND': 'auth whoami',
              'FAIL_MESSAGE': 'error: You must be logged in to the server (Unauthorized)'}, 'credentials_rejected', 'blocked'),
        )
        for environment, code, outcome in cases:
            with self.subTest(code=code, message=environment['FAIL_MESSAGE']):
                result = self.run_plan(**environment)
                plan = json.loads(result.stdout)
                self.assertEqual(plan['outcome'], outcome)
                self.assertTrue(plan['error_code'])
                self.assertEqual(plan['error_code'], code)

    def test_a_local_check_failure_reports_a_code(self):
        (self.root / 'state').mkdir()
        result = self.run_plan()
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'blocked')
        self.assertEqual(plan['error'], 'unmanaged or inconsistent worker state')
        self.assertTrue(plan['error_code'])
        self.assertEqual(plan['error_code'], 'invalid_state')

    def test_a_missing_local_file_is_not_retryable(self):
        self.cred.unlink()
        result = self.run_plan()
        plan = json.loads(result.stdout)
        self.assertEqual(plan['outcome'], 'blocked')
        self.assertFalse(plan['retryable'])
        self.assertEqual(plan['error_code'], 'invalid_config')
        self.assertEqual(result.returncode, 1)

    def test_a_transient_failure_reports_no_api_output(self):
        result = self.run_plan(FAIL_COMMAND='get --raw=/version',
                               FAIL_MESSAGE='dial tcp 192.0.2.1:6443: connect: connection refused token=super-secret')
        self.assertNotIn('super-secret', result.stdout + result.stderr)

    def test_bad_ca_is_blocked(self):
        self.ca.write_text('wrong')
        self.assertNotEqual(self.run_plan().returncode, 0)

    def test_unknown_server_version_is_blocked(self):
        self.assertNotEqual(self.run_plan(version='garbage').returncode, 0)

if __name__ == '__main__':
    unittest.main()

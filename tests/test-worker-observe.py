# SPDX-License-Identifier: MPL-2.0
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(os.environ.get('SKAL_WORKER_OBSERVE', Path(__file__).resolve().parents[1] / 'lib/skal/worker-observe.py'))

class ObserveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.kubectl = self.root / 'kubectl'
        self.kubectl.write_text('''#!/bin/sh
case "$*" in
 *"config view"*) printf '%s' "$CONFIG";;
 *"auth whoami"*) printf '%s' "$WHOAMI";;
 *"get node"*)
   if [ -n "$NODE_ERROR" ]; then printf '%s' "$NODE_ERROR" >&2; exit 1; fi
   printf '%s' "$NODE";;
 *) exit 1;;
esac
''')
        self.kubectl.chmod(0o700)
        self.ca = self.root / 'ca'
        self.ca.write_bytes(b'ca')
        self.cert = self.root / 'client.pem'
        self.cert.write_bytes(b'certificate')
        self.config = self.root / 'kubelet.conf'
        self.config.write_text('credentials')
        self.config.chmod(0o600)
        import base64
        self.key = self.root / 'client-key.pem'
        self.key.write_bytes(b'key')
        self.conf = {'clusters': [{'cluster': {'server': 'https://control:6443', 'certificate-authority-data': base64.b64encode(b'ca').decode()}}], 'users': [{'user': {'client-certificate': str(self.cert), 'client-key': str(self.key)}}]}
        self.whoami = {'status': {'userInfo': {'username': 'system:node:worker', 'groups': ['system:nodes']}}}
        self.node = {'metadata': {'name': 'worker', 'uid': 'uid-1'}}

    def observe(self, expected_uid='', node_error=''):
        env = dict(os.environ, CONFIG=json.dumps(self.conf), WHOAMI=json.dumps(self.whoami),
                   NODE=json.dumps(self.node), NODE_ERROR=node_error)
        return subprocess.run(['python3', str(SCRIPT), '--kubectl', str(self.kubectl), '--kubeconfig', str(self.config), '--ca', str(self.ca), '--certificate', str(self.cert), '--endpoint', 'https://control:6443', '--node', 'worker', '--expected-uid', expected_uid], capture_output=True, text=True, env=env)

    def test_authenticated_node(self):
        result = self.observe()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['node_uid'], 'uid-1')

    def test_wrong_identity_rejected(self):
        self.whoami['status']['userInfo']['username'] = 'system:node:other'
        self.assertNotEqual(self.observe().returncode, 0)

    def test_replaced_uid_rejected(self):
        self.assertNotEqual(self.observe('old-uid').returncode, 0)

    def test_deleting_node_rejected(self):
        self.node['metadata']['deletionTimestamp'] = '2026-01-01T00:00:00Z'
        self.assertNotEqual(self.observe().returncode, 0)

    def test_embedded_client_certificate_is_accepted(self):
        import base64 as b64
        self.conf['users'][0]['user'] = {'client-certificate-data': b64.b64encode(b'certificate').decode(),
                                         'client-key-data': b64.b64encode(b'key').decode()}
        result = self.observe()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_foreign_client_certificate_rejected(self):
        self.conf['users'][0]['user']['client-certificate'] = str(self.root / 'other.pem')
        self.assertNotEqual(self.observe().returncode, 0)

    def test_token_credential_rejected(self):
        self.conf['users'][0]['user'] = {'token': 'secret'}
        self.assertNotEqual(self.observe().returncode, 0)

    def test_endpoint_override_rejected(self):
        self.conf['clusters'][0]['cluster']['proxy-url'] = 'http://example'
        self.assertNotEqual(self.observe().returncode, 0)

    def test_missing_node_reports_not_found(self):
        result = self.observe(node_error='Error from server (NotFound): nodes "worker" not found')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'node_not_found')

    def test_unreachable_api_reports_unavailable(self):
        result = self.observe(node_error='Unable to connect to the server: dial tcp: i/o timeout')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'unavailable')

    def test_a_rejected_connection_reports_unavailable(self):
        # A refused connection is a transport failure: the API server may come
        # back, so the caller may repeat the request.
        result = self.observe(node_error='Unable to connect to the server: dial tcp 10.0.0.1:6443: connect: connection refused')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'unavailable')

    def test_an_untrusted_certificate_reports_a_permanent_code(self):
        # A certificate the worker does not trust is permanent: repeating the
        # request cannot make the worker trust the API server.
        result = self.observe(node_error='Unable to connect to the server: x509: certificate signed by unknown authority')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'trust_failed')

    def test_an_expired_certificate_reports_a_permanent_code(self):
        result = self.observe(node_error='Unable to connect to the server: x509: certificate has expired or is not yet valid')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'trust_failed')

    def test_a_rejected_client_certificate_reports_a_permanent_code(self):
        # The API server refuses the worker's own certificate. The message
        # names no x509 condition, so it must still be a trust failure and not
        # an unreachable API server.
        result = self.observe(node_error='remote error: tls: unknown certificate authority')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'trust_failed')

    def test_a_server_error_reports_unavailable(self):
        # The API server answered with an error status. It is transient in the
        # same way an unreachable API server is.
        result = self.observe(node_error='Error from server (ServiceUnavailable): the server is currently unable to handle the request')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'unavailable')

    def test_an_unclassified_error_is_not_an_outage(self):
        # An error that names no known condition is not a proven outage.
        # Repeating the request cannot be assumed to change the answer, so
        # the caller must not treat it as transient.
        result = self.observe(node_error='error: the request failed for an unnamed reason')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'inconsistent')

    def test_a_closed_connection_reports_unavailable(self):
        # The API server closed the connection while the request was in
        # flight, for example while it restarts. That is transient.
        result = self.observe(node_error='error: Get "https://control:6443/api?timeout=10s": http2: server sent GOAWAY and closed the connection')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'unavailable')

    def test_a_broken_connection_reports_unavailable(self):
        result = self.observe(node_error='error: write tcp 10.0.0.1:44321->10.0.0.2:6443: write: broken pipe')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'unavailable')

    def test_rejected_credential_reports_unauthorized(self):
        result = self.observe(node_error='error: You must be logged in to the server (Unauthorized)')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'unauthorized')

    def test_forbidden_credential_reports_forbidden(self):
        result = self.observe(node_error='nodes "worker" is forbidden: User "system:node:worker" cannot get resource "nodes"')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'forbidden')

    def test_replaced_uid_reports_a_recovery_code(self):
        result = self.observe('old-uid')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'node_uid_changed')

    def test_error_output_carries_no_credential(self):
        result = self.observe(node_error='error: You must be logged in to the server (Unauthorized)')
        self.assertNotIn('certificate', result.stdout)
        self.assertNotIn('key', result.stdout)


    def test_an_unexpected_shape_reports_inconsistent(self):
        self.conf['clusters'][0]['cluster'] = 'not-an-object'
        result = self.observe()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['error'], 'inconsistent')
        self.assertNotIn('Traceback', result.stderr)

if __name__ == '__main__':
    unittest.main()

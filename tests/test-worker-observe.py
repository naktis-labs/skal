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
 *"get node"*) printf '%s' "$NODE";;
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

    def observe(self, expected_uid=''):
        env = dict(os.environ, CONFIG=json.dumps(self.conf), WHOAMI=json.dumps(self.whoami), NODE=json.dumps(self.node))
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

if __name__ == '__main__':
    unittest.main()

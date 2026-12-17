# SPDX-License-Identifier: MPL-2.0
"""Worker state safety checks independent of a running cluster."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(os.environ.get("SKAL_WORKER_BOOTSTRAP", Path(__file__).resolve().parents[1] / "lib/skal/worker-bootstrap.sh"))

class WorkerBootstrap(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "kubernetes"
        self.kubelet = self.root / "kubelet"
        self.etcd = self.root / "etcd"
        self.identity = self.root / "identity.json"
        self.identity.write_text(json.dumps({"nodeName": "worker"}))
        self.credential = self.root / "bootstrap.conf"
        self.credential.write_text("secret")
        self.credential.chmod(0o600)

    def run_bootstrap(self):
        return subprocess.run(["bash", str(SCRIPT), str(self.state), str(self.kubelet),
                               str(self.etcd), str(self.identity), str(self.credential)],
                              capture_output=True, text=True)

    def test_fresh_then_retry_preserves_identity(self):
        result = self.run_bootstrap()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.state / "identity.json").read_text(), self.identity.read_text())
        self.assertEqual(self.run_bootstrap().returncode, 0)

    def test_unmanaged_state_rejected(self):
        self.kubelet.mkdir()
        (self.kubelet / "foreign").write_text("preserve")
        self.assertNotEqual(self.run_bootstrap().returncode, 0)
        self.assertEqual((self.kubelet / "foreign").read_text(), "preserve")

    def test_missing_completed_credential_fails_closed(self):
        self.assertEqual(self.run_bootstrap().returncode, 0)
        (self.state / "status/established").touch()
        self.assertNotEqual(self.run_bootstrap().returncode, 0)

    def test_changed_identity_rejected(self):
        self.assertEqual(self.run_bootstrap().returncode, 0)
        self.identity.write_text('{"nodeName":"other"}')
        self.assertNotEqual(self.run_bootstrap().returncode, 0)

    def test_established_corrupt_certificate_is_rejected(self):
        self.assertEqual(self.run_bootstrap().returncode, 0)
        (self.state / "status/established").touch()
        (self.state / "kubelet.conf").write_text("invalid")
        pki = self.kubelet / "pki"
        pki.mkdir(parents=True)
        (pki / "kubelet-client-current.pem").write_text("invalid")
        result = self.run_bootstrap()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("certificate", result.stderr)

    def test_established_valid_certificate_is_accepted(self):
        self.assertEqual(self.run_bootstrap().returncode, 0)
        (self.state / "status/established").touch()
        (self.state / "kubelet.conf").write_text("fixture")
        pki = self.kubelet / "pki"
        pki.mkdir(parents=True)
        pem = pki / "kubelet-client-current.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-subj", "/CN=system:node:worker/O=system:nodes", "-days", "1",
                        "-keyout", str(pki / "key.pem"), "-out", str(pem)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.credential.unlink()
        result = self.run_bootstrap()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_established_expired_certificate_is_rejected(self):
        self.assertEqual(self.run_bootstrap().returncode, 0)
        (self.state / "status/established").touch()
        (self.state / "kubelet.conf").write_text("fixture")
        pki = self.kubelet / "pki"
        pki.mkdir(parents=True)
        pem = pki / "kubelet-client-current.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-subj", "/CN=system:node:worker/O=system:nodes",
                        "-not_before", "20200101000000Z", "-not_after", "20200102000000Z",
                        "-keyout", str(pki / "key.pem"), "-out", str(pem)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        result = self.run_bootstrap()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expired", result.stderr)

    def test_unmanaged_state_directory_is_preserved(self):
        self.state.mkdir(mode=0o700)
        sentinel = self.state / "foreign"
        sentinel.write_text("preserve")
        result = self.run_bootstrap()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unmanaged state", result.stderr)
        self.assertEqual(sentinel.read_text(), "preserve")

    def test_state_directory_symlink_is_rejected(self):
        foreign = self.root / "foreign"
        foreign.mkdir()
        self.state.symlink_to(foreign, target_is_directory=True)
        result = self.run_bootstrap()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid state directory", result.stderr)
        self.assertEqual(list(foreign.iterdir()), [])

    def test_nonempty_etcd_directory_is_preserved(self):
        self.etcd.mkdir()
        sentinel = self.etcd / "foreign"
        sentinel.write_text("preserve")
        result = self.run_bootstrap()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("existing state", result.stderr)
        self.assertEqual(sentinel.read_text(), "preserve")
        self.assertFalse(self.state.exists())

    def test_symlinked_bootstrap_credential_is_rejected(self):
        target = self.root / "secret"
        self.credential.rename(target)
        self.credential.symlink_to(target)
        result = self.run_bootstrap()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("bootstrap kubeconfig is missing", result.stderr)
        self.assertFalse(self.state.exists())

    def test_missing_status_directory_is_rejected(self):
        self.assertEqual(self.run_bootstrap().returncode, 0)
        (self.state / "status").rmdir()
        result = self.run_bootstrap()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing status directory", result.stderr)

    def test_world_readable_secret_rejected(self):
        self.credential.chmod(0o644)
        self.assertNotEqual(self.run_bootstrap().returncode, 0)
        self.assertFalse(self.state.exists())

if __name__ == "__main__":
    unittest.main()

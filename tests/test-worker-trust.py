# SPDX-License-Identifier: MPL-2.0
"""Exercise the worker bootstrap kubeconfig trust predicate."""
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(os.environ.get("SKAL_WORKER_TRUST", Path(__file__).resolve().parents[1] / "lib/skal/worker-trust.sh"))

class WorkerTrust(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ca = Path(self.tmp.name) / "ca.crt"
        self.ca.write_bytes(b"trusted-ca")
        self.config = {
            "clusters": [{"cluster": {"server": "https://cluster:6443", "certificate-authority-data": base64.b64encode(b"trusted-ca").decode()}}],
            "users": [{"user": {"token": "test-token"}}],
        }

    def check_config(self, expected):
        result = subprocess.run(["bash", str(SCRIPT), str(self.ca)], input=json.dumps(self.config),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, expected, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("test-token", result.stderr)
        if not expected:
            self.assertTrue(result.stderr.strip(), "rejections must explain the failure")

    def test_empty_input_is_rejected_without_leaking_credentials(self):
        result = subprocess.run(["bash", str(SCRIPT), str(self.ca)], input="", capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.strip())

    def test_pinned_https_token_accepted(self):
        self.check_config(True)

    def test_mismatched_trust_rejected(self):
        self.ca.write_bytes(b"wrong-ca")
        self.check_config(False)

    def test_insecure_tls_rejected(self):
        self.config["clusters"][0]["cluster"]["insecure-skip-tls-verify"] = True
        self.check_config(False)

    def test_plain_http_rejected(self):
        self.config["clusters"][0]["cluster"]["server"] = "http://cluster:6443"
        self.check_config(False)

    def test_missing_or_invalid_ca_rejected(self):
        for value in ("", "%%%"):
            with self.subTest(value=value):
                self.config["clusters"][0]["cluster"]["certificate-authority-data"] = value
                self.check_config(False)

    def test_non_token_or_exec_user_rejected(self):
        for user in ({"client-certificate-data": "abc"}, {"token": "x", "exec": {"command": "bad"}}, {"token": ""}):
            with self.subTest(user=user):
                self.config["users"][0]["user"] = user
                self.check_config(False)

    def test_multiple_clusters_or_users_rejected(self):
        self.config["clusters"].append(self.config["clusters"][0])
        self.check_config(False)
        self.config["clusters"].pop()
        self.config["users"].append(self.config["users"][0])
        self.check_config(False)

if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: MPL-2.0
"""Exercise the state transition using a fake kubeadm and real shell/openssl/jq."""
import base64
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

BOOTSTRAP = Path(sys.argv.pop(1) if len(sys.argv) > 1 else "modules/skal/bootstrap.sh").resolve()
FAKE_KUBEADM = r"""
import json
import os
from pathlib import Path
import subprocess
import sys

args = sys.argv[1:]
config = Path(args[args.index("--config") + 1])
cluster = json.loads(config.read_text().split("---", 1)[1])
pki = Path(cluster["certificatesDir"])
if args[2] == "certs":
    pki.mkdir(parents=True)
    (pki / "etcd").mkdir()
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "365",
         "-subj", "/CN=test-ca", "-keyout", str(pki / "ca.key"), "-out", str(pki / "ca.crt")],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for name in [
        "apiserver", "apiserver-kubelet-client", "front-proxy-ca",
        "front-proxy-client", "etcd/ca", "etcd/server", "etcd/peer",
        "etcd/healthcheck-client", "apiserver-etcd-client",
    ]:
        for ext in ["crt", "key"]:
            (pki / f"{name}.{ext}").write_text("fixture, not a certificate")
    (pki / "sa.key").write_text("fixture")
    (pki / "sa.pub").write_text("fixture")
    if os.environ.get("FAIL_CERTS") == "1":
        sys.exit(7)
elif args[2] == "kubeconfig":
    assert args[args.index("--kubeconfig-dir") + 1] == str(config.parent)
    for name in ["admin", "super-admin", "kubelet", "controller-manager", "scheduler"]:
        (config.parent / f"{name}.conf").write_text("fixture")
else:
    raise RuntimeError(f"Unexpected kubeadm invocation: {args}")
"""


class BootstrapState(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "kubernetes"
        self.etcd = self.root / "etcd"
        self.kubelet = self.root / "kubelet"
        self.etcd.mkdir()
        self.identity = self.root / "identity.json"
        self.identity.write_text(json.dumps({
            "schema": 1,
            "nodeName": "test",
            "nodeAddress": "192.168.1.1",
            "kubernetesVersion": "1.36.0",
            "etcdVersion": "3.6.0",
        }))
        self.init = self.root / "init.json"
        self.cluster = self.root / "cluster.json"
        self.init.write_text("{}")
        self.cluster.write_text("{}")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "kubeadm"
        fake.write_text(f"#!{sys.executable}\n" + FAKE_KUBEADM)
        fake.chmod(0o700)
        self.env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")

    def invoke(self, good=True, **extra_env):
        result = subprocess.run(
            ["bash", str(BOOTSTRAP), str(self.state), str(self.etcd),
             str(self.identity), str(self.init), str(self.cluster), str(self.kubelet)],
            env=dict(self.env, **extra_env), capture_output=True, text=True, timeout=30,
        )
        if good:
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        return result

    def digest(self):
        return hashlib.sha256((self.state / "encryption-config.json").read_bytes()).digest()

    def test_fresh_identity_and_retry(self):
        self.invoke()
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertFalse((self.state / "kubeadm.yaml").exists())
        self.assertFalse(list(self.root.glob(".skal-bootstrap.??????")))
        key = json.loads((self.state / "encryption-config.json").read_text())[
            "resources"][0]["providers"][0]["secretbox"]["keys"][0]["secret"]
        self.assertEqual(len(base64.b64decode(key, validate=True)), 32)
        subprocess.run(["openssl", "verify", "-CAfile", str(self.state / "pki/ca.crt"),
                        "-verify_ip", "192.168.1.1",
                        str(self.state / "pki/kubelet-serving.crt")], check=True,
                       stdout=subprocess.DEVNULL)
        ca = (self.state / "pki/ca.crt").read_bytes()
        digest = self.digest()
        self.invoke()
        self.assertEqual(ca, (self.state / "pki/ca.crt").read_bytes())
        self.assertEqual(digest, self.digest())

    def test_interrupted_generation_not_published(self):
        self.invoke(good=False, FAIL_CERTS="1")
        self.assertFalse(self.state.exists())
        self.assertFalse(list(self.root.glob(".skal-bootstrap.??????")))
        self.invoke()

    def test_existing_unmanaged_identity_refused(self):
        self.state.mkdir()
        sentinel = self.state / "existing"
        sentinel.write_text("preserve")
        self.invoke(good=False)
        self.assertEqual(sentinel.read_text(), "preserve")

    def test_existing_datastore_refused(self):
        sentinel = self.etcd / "existing"
        sentinel.write_text("preserve")
        self.invoke(good=False)
        self.assertFalse(self.state.exists())
        self.assertEqual(sentinel.read_text(), "preserve")

    def test_existing_kubelet_state_refused(self):
        self.kubelet.mkdir()
        (self.kubelet / "existing").write_text("preserve")
        self.invoke(good=False)
        self.assertFalse(self.state.exists())

    def test_changed_identity_refused(self):
        self.invoke()
        digest = self.digest()
        data = json.loads(self.identity.read_text())
        data["kubernetesVersion"] = "1.37.0"
        self.identity.write_text(json.dumps(data))
        self.invoke(good=False)
        self.assertEqual(digest, self.digest())

    def test_missing_credential_refused(self):
        self.invoke()
        (self.state / "pki/sa.key").unlink()
        self.invoke(good=False)
        self.assertFalse((self.state / "pki/sa.key").exists())

    def test_established_missing_datastore_refused(self):
        self.invoke()
        (self.state / "status/established").touch()
        self.invoke(good=False)
        db = self.etcd / "member/snap/db"
        db.parent.mkdir(parents=True)
        db.write_text("existing db fixture")
        self.invoke()
        self.assertEqual(db.read_text(), "existing db fixture")


if __name__ == "__main__":
    unittest.main()

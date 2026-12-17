# SPDX-License-Identifier: MPL-2.0
{ skalModule }:
let
  common = { config, lib, pkgs, ... }: {
    imports = [ skalModule ];
    environment.systemPackages = [ pkgs.jq pkgs.openssl ];
    virtualisation = {
      cores = 4;
      memorySize = 4096;
      diskSize = 8192;
      writableStore = true;
      writableStoreUseTmpfs = false;
      restrictNetwork = true;
      vlans = [ 1 ];
    };
    nix.settings.substituters = lib.mkForce [ ];
    networking.firewall.enable = false;
    services.skal = {
      enable = true;
      nodeAddress = config.networking.primaryIPAddress;
      podCIDR = "10.244.0.0/16";
    };
  };
  cni = subnet: {
    environment.etc."cni/net.d/10-test.conflist".text = builtins.toJSON {
      cniVersion = "1.0.0";
      name = "skal-test";
      plugins = [{
        type = "bridge";
        bridge = "cni0";
        isGateway = true;
        ipam = {
          type = "host-local";
          ranges = [[ { inherit subnet; } ]];
          routes = [{ dst = "0.0.0.0/0"; }];
        };
      }];
    };
  };
in
{
  name = "skal-multi-node";
  node.pkgsReadOnly = false;
  nodes.control = { ... }: {
    imports = [ common (cni "10.244.0.0/24") ];
    services.skal.bootstrap = {
      mode = "initialize";
      allowWorkerJoin = true;
    };
    environment.etc."skal-worker-workload.json".text = builtins.toJSON {
      apiVersion = "apps/v1";
      kind = "Deployment";
      metadata.name = "worker-workload";
      spec = {
        replicas = 1;
        selector.matchLabels.app = "worker-workload";
        template = {
          metadata.labels.app = "worker-workload";
          spec = {
            nodeSelector."kubernetes.io/hostname" = "worker";
            containers = [{
              name = "workload";
              image = "localhost/skal/test-workload:test";
              imagePullPolicy = "Never";
            }];
          };
        };
      };
    };
  };
  nodes.worker = { pkgs, ... }:
    let
      workload = pkgs.dockerTools.buildImage {
        name = "localhost/skal/test-workload";
        tag = "test";
        compressor = "none";
        copyToRoot = pkgs.busybox;
        config.Cmd = [ "/bin/busybox" "sleep" "3600" ];
      };
    in
    {
      imports = [ common (cni "10.244.1.0/24") ];
      services.skal = {
        role = "worker";
        bootstrap.mode = "join";
        bootstrap.kubeconfigFile = "/var/lib/skal/bootstrap.conf";
        bootstrap.clientCAFile = "/var/lib/skal/ca.crt";
      };
      # Keep kubelet stopped until credentials have been provisioned; the
      # enrollment marker persists and permits normal startup after reboot.
      systemd.services.kubelet.unitConfig.ConditionPathExists = "/var/lib/skal/enrollment-enabled";
      environment.systemPackages = [
        pkgs.iptables
        (pkgs.writeShellScriptBin "load-test-workload" ''
          exec ${pkgs.containerd}/bin/ctr --namespace k8s.io images import \
            --local --snapshotter nix ${workload}
        '')
      ];
    };

  testScript = ''
    import json
    from datetime import timedelta

    k = "kubectl --kubeconfig=/var/lib/kubernetes/admin.conf"
    control.start()
    control.wait_for_unit("skal-ready.service")
    control.wait_until_succeeds(f"{k} get --raw=/readyz", timeout=timedelta(seconds=180))
    control.succeed(f"{k} wait --for=condition=Ready node/control --timeout=180s")
    control.wait_until_succeeds(f"{k} -n kube-system wait --for=condition=Ready pod/kube-controller-manager-control --timeout=5s", timeout=timedelta(seconds=180))
    control.wait_until_succeeds(f"{k} -n kube-system wait --for=condition=Ready pod/kube-scheduler-control --timeout=5s", timeout=timedelta(seconds=180))

    with subtest("Provision a pinned CA and short-lived token outside the Nix store"):
        # control is the configured node name and is included in API certificate SANs.
        control.succeed("openssl x509 -in /var/lib/kubernetes/pki/apiserver.crt -noout -ext subjectAltName | grep -F 'DNS:control'")
        # The shared directory is private to the test and never copied to $out.
        control.succeed("install -d -m 700 /tmp/shared/skal-credentials")
        control.succeed("umask 077; kubeadm token create --kubeconfig=/var/lib/kubernetes/admin.conf --ttl 30m > /tmp/shared/skal-credentials/token")
        control.succeed("install -m 600 /var/lib/kubernetes/pki/ca.crt /tmp/shared/skal-credentials/ca.crt")
        control.succeed(f"{k} delete clusterrolebinding kubeadm:node-autoapprove-bootstrap --ignore-not-found")
        worker.start()
        worker.wait_for_unit("network-online.target")
        worker.succeed("systemctl stop kubelet.service skal-bootstrap.service || true")
        worker.succeed("install -d -m 700 /var/lib/skal")
        worker.succeed("install -m 600 /tmp/shared/skal-credentials/ca.crt /var/lib/skal/ca.crt")
        # Commands only reference the token file, so the token is not logged.
        worker.succeed(
            "umask 077; token=$(cat /tmp/shared/skal-credentials/token); "
            "kubectl config --kubeconfig=/var/lib/skal/bootstrap.conf set-cluster skal "
            "--server=https://control:6443 --certificate-authority=/var/lib/skal/ca.crt --embed-certs=true >/dev/null; "
            "kubectl config --kubeconfig=/var/lib/skal/bootstrap.conf set-credentials bootstrap --token=\"$token\" >/dev/null; "
            "kubectl config --kubeconfig=/var/lib/skal/bootstrap.conf set-context bootstrap --cluster=skal --user=bootstrap >/dev/null; "
            "kubectl config --kubeconfig=/var/lib/skal/bootstrap.conf use-context bootstrap >/dev/null"
        )
        worker.succeed("rm -rf /tmp/shared/skal-credentials")
        worker.succeed("test $(stat -c %a /var/lib/skal/bootstrap.conf) = 600")
        # ADR-0020: the read-only validation is also runnable on its own,
        # outside activation, and reports a machine-readable plan.
        worker.succeed("command -v skal-worker-preflight")
        plan = json.loads(worker.succeed("skal-worker-preflight || true"))
        assert plan["outcome"] in ("ready", "blocked", "retryable"), plan

    with subtest("Untrusted CA and invalid token cannot join"):
        worker.succeed("cp /var/lib/skal/bootstrap.conf /var/lib/skal/bad-ca.conf; openssl req -x509 -newkey rsa:2048 -nodes -subj /CN=wrong-ca -keyout /var/lib/skal/wrong.key -out /var/lib/skal/wrong.crt -days 1 >/dev/null 2>&1")
        worker.succeed("kubectl config --kubeconfig=/var/lib/skal/bad-ca.conf set-cluster skal --certificate-authority=/var/lib/skal/wrong.crt --embed-certs=true >/dev/null")
        worker.fail("kubectl --kubeconfig=/var/lib/skal/bad-ca.conf get nodes --request-timeout=10s")
        worker.succeed("cp /var/lib/skal/bootstrap.conf /var/lib/skal/good.conf; cp /var/lib/skal/bad-ca.conf /var/lib/skal/bootstrap.conf")
        worker.succeed("systemctl reset-failed skal-bootstrap.service kubelet.service || true")
        worker.fail("systemctl start skal-bootstrap.service")
        worker.succeed("systemctl is-failed --quiet skal-bootstrap.service")
        worker.succeed("journalctl -u skal-bootstrap.service --no-pager | grep -F 'bootstrap CA does not match provisioned CA'")
        # The read-only preflight runs before any persistent state is created.
        worker.fail("test -e /var/lib/skal/worker-lifecycle/operation.json")
        control.succeed(f"{k} get csr -o json | jq -e '[.items[] | select(.spec.username | startswith(\"system:bootstrap:\"))] | length == 0'")
        control.fail(f"{k} get node worker")
        worker.succeed("systemctl stop kubelet.service; cp /var/lib/skal/good.conf /var/lib/skal/bad-token.conf; kubectl config --kubeconfig=/var/lib/skal/bad-token.conf set-credentials bootstrap --token=abcdef.0123456789abcdef >/dev/null; cp /var/lib/skal/bad-token.conf /var/lib/skal/bootstrap.conf")
        worker.fail("kubectl --kubeconfig=/var/lib/skal/bad-token.conf get nodes --request-timeout=10s")
        worker.succeed("touch /var/lib/skal/enrollment-enabled; systemctl reset-failed skal-bootstrap.service kubelet.service || true; systemctl start --no-block kubelet.service")
        worker.wait_until_succeeds("journalctl -u skal-bootstrap.service --no-pager | grep -i -E 'rejected by the API server|lacks required CSR authorization'", timeout=timedelta(seconds=180))
        worker.fail("test -e /var/lib/skal/worker-lifecycle/operation.json")
        control.succeed(f"{k} get csr -o json | jq -e '[.items[] | select(.spec.username | startswith(\"system:bootstrap:\"))] | length == 0'")
        control.fail(f"{k} get node worker")
        worker.succeed("systemctl stop kubelet.service; cp /var/lib/skal/good.conf /var/lib/skal/bootstrap.conf; rm -f /var/lib/skal/good.conf /var/lib/skal/bad-ca.conf /var/lib/skal/bad-token.conf /var/lib/skal/wrong.key /var/lib/skal/wrong.crt")

    with subtest("A transient control-plane outage recovers without operator action"):
        # The endpoint and the trust material do not change: only the API
        # server is unreachable while the enrollment runs. The rule rejects
        # the connection on the worker, so the API server itself stays intact.
        worker.succeed("iptables -A OUTPUT -p tcp --dport 6443 -j REJECT")
        # The client reports the refused connection. The command itself fails,
        # so it is run in a shell of its own: the pipeline of the test driver
        # fails as soon as one of its commands does.
        worker.succeed(
            "bash -c 'kubectl --kubeconfig=/var/lib/skal/bootstrap.conf get nodes --request-timeout=5s 2>&1 || true' "
            "| grep -E 'refused|no route to host|network is unreachable|connection reset'"
        )
        worker.succeed("systemctl reset-failed skal-bootstrap.service kubelet.service || true")
        worker.succeed("systemctl start --no-block kubelet.service")
        # The enrollment reports the outage as transient and waits for the
        # control plane instead of failing closed.
        worker.wait_until_succeeds(
            "journalctl -u skal-bootstrap.service --no-pager | grep -F 'the control plane is unavailable; retrying'",
            timeout=timedelta(seconds=180),
        )
        # The retry budget of the enrollment runs out and the unit is repeated
        # by systemd itself. Two exhausted budgets are only possible if the
        # unit was activated again.
        worker.wait_until_succeeds(
            "test $(journalctl -u skal-bootstrap.service --no-pager | grep -c 'the control plane stayed unavailable after') -ge 2",
            timeout=timedelta(seconds=300),
        )
        # The kubelet does not start while the enrollment is unresolved, and a
        # transient failure decides nothing, so no evidence is recorded.
        worker.fail("systemctl is-active kubelet.service | grep -qx active")
        worker.fail("test -e /var/lib/skal/worker-lifecycle/operation.json")
        # The control plane returns and the enrollment continues on its own.
        worker.succeed("iptables -D OUTPUT -p tcp --dport 6443 -j REJECT")
        worker.wait_for_unit("kubelet.service", timeout=timedelta(seconds=300))
        # The repeated enrollment still records one operation. The outage
        # left no evidence behind, so this is the first operation and it
        # archives nothing.
        record = json.loads(worker.succeed("cat /var/lib/skal/worker-lifecycle/operation.json"))
        assert not record.get("previous_operations"), record

    with subtest("Inspect and approve the worker bootstrap CSR"):
        worker.succeed("systemctl reset-failed skal-bootstrap.service kubelet.service || true")
        worker.succeed("systemctl start --no-block kubelet.service")
        control.wait_until_succeeds(
            f"{k} get csr -o json | jq -e '[.items[] | select(.spec.username | startswith(\"system:bootstrap:\")) | select(.status.conditions == null)] | length == 1'",
            timeout=timedelta(seconds=180),
        )
        csrs = json.loads(control.succeed(f"{k} get csr -o json"))["items"]
        csr = next(c for c in csrs if c["spec"]["username"].startswith("system:bootstrap:") and not c.get("status", {}).get("conditions"))
        assert csr["spec"]["signerName"] == "kubernetes.io/kube-apiserver-client-kubelet"
        assert "system:bootstrappers" in csr["spec"]["groups"]
        control.succeed(f"{k} get csr {csr['metadata']['name']} -o jsonpath='{{.spec.request}}' | base64 -d | openssl req -noout -subject | grep -F 'system:node:worker'")
        control.succeed(f"{k} certificate approve {csr['metadata']['name']}")
        control.wait_until_succeeds(
            f"{k} wait --for=condition=Ready node/worker --timeout=5s",
            timeout=timedelta(seconds=180),
        )
        node = json.loads(control.succeed(f"{k} get node worker -o json"))
        node_uid = node["metadata"]["uid"]

    with subtest("Inspect and approve the worker serving CSR"):
        control.wait_until_succeeds(
            f"{k} get csr -o json | jq -e '[.items[] | select(.spec.signerName == \"kubernetes.io/kubelet-serving\") | select(.spec.username == \"system:node:worker\") | select(.status.conditions == null)] | length == 1'",
            timeout=timedelta(seconds=180),
        )
        csrs = json.loads(control.succeed(f"{k} get csr -o json"))["items"]
        serving = next(c for c in csrs if c["spec"]["signerName"] == "kubernetes.io/kubelet-serving" and c["spec"]["username"] == "system:node:worker" and not c.get("status", {}).get("conditions"))
        assert "system:nodes" in serving["spec"]["groups"]
        usages = set(serving["spec"]["usages"])
        assert "server auth" in usages and usages <= {"server auth", "digital signature", "key encipherment"}
        worker_ip = next(a["address"] for a in node["status"]["addresses"] if a["type"] == "InternalIP")
        assert worker_ip in worker.succeed("hostname -I").split()
        request = f"{k} get csr {serving['metadata']['name']} -o jsonpath='{{.spec.request}}' | base64 -d"
        control.succeed(f"{request} | openssl req -noout -verify")
        subject = control.succeed(f"{request} | openssl req -noout -subject -nameopt RFC2253").strip()
        assert subject.replace(" ", "") == "subject=CN=system:node:worker,O=system:nodes"
        request_text = control.succeed(f"{request} | openssl req -noout -text")
        lines = request_text.splitlines()
        san_headers = [i for i, line in enumerate(lines) if "X509v3 Subject Alternative Name:" in line]
        assert len(san_headers) == 1
        sans = {san.strip() for san in lines[san_headers[0] + 1].split(",")}
        assert sans == {"DNS:worker", f"IP Address:{worker_ip}"}
        control.succeed(f"{k} certificate approve {serving['metadata']['name']}")

    with subtest("A normal OCI workload schedules on the worker"):
        worker.succeed("load-test-workload")
        control.succeed(f"{k} apply -f /etc/skal-worker-workload.json")
        control.succeed(f"{k} rollout status deployment/worker-workload --timeout=180s")
        pod = json.loads(control.succeed(f"{k} get pods -l app=worker-workload -o json"))["items"][0]
        assert pod["spec"]["nodeName"] == "worker"
        assert pod["status"]["podIP"].startswith("10.244.1.")
        apiserver = json.loads(control.succeed(f"{k} -n kube-system get pod kube-apiserver-control -o json"))
        apiserver_container = apiserver["spec"]["containers"][0]
        apiserver_args = apiserver_container.get("command", []) + apiserver_container.get("args", [])
        assert "--kubelet-certificate-authority=/var/lib/kubernetes/pki/ca.crt" in apiserver_args
        control.wait_until_succeeds(
            f"{k} exec {pod['metadata']['name']} -- /bin/busybox true",
            timeout=timedelta(seconds=180),
        )

    with subtest("Enrollment is recorded and verified against the cluster"):
        worker.wait_until_succeeds("test -e /var/lib/kubernetes/status/established", timeout=timedelta(seconds=180))
        record = json.loads(worker.succeed("cat /var/lib/skal/worker-lifecycle/operation.json"))
        assert record["kind"] == "worker-enrollment"
        assert record["outcome"] == "completed"
        assert record["phase"] == "completed"
        assert record["identity"]["node"] == "worker"
        assert record["evidence"]["node_uid"] == node_uid
        assert record["evidence"]["node"] == "worker"
        assert "token" not in json.dumps(record)
        # The record is inspectable without the API server.
        status = json.loads(worker.succeed("skal-worker-lifecycle /var/lib/skal/worker-lifecycle status"))
        assert status["phase"] == "completed"
        assert status["evidence"]["node_uid"] == node_uid
        assert "token" not in json.dumps(status)

    with subtest("Worker identity survives service restart and reboot"):
        worker.wait_until_succeeds("test -e /var/lib/kubernetes/status/established", timeout=timedelta(seconds=90))
        worker.succeed("sha256sum /var/lib/kubelet/pki/kubelet-client-current.pem > /var/lib/skal/client-sha256")
        worker.succeed("rm /var/lib/skal/bootstrap.conf")
        worker.succeed("systemctl restart skal-bootstrap.service kubelet.service")
        worker.wait_for_unit("kubelet.service")
        worker.succeed("sha256sum -c /var/lib/skal/client-sha256")
        # The restart does not re-enroll the worker and keeps the record.
        record = json.loads(worker.succeed("cat /var/lib/skal/worker-lifecycle/operation.json"))
        assert record["phase"] == "completed"
        assert record["evidence"]["node_uid"] == node_uid
        control.succeed(f"{k} wait --for=condition=Ready node/worker --timeout=180s")
        boot_id = worker.succeed("cat /proc/sys/kernel/random/boot_id")
        worker.succeed("busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager Reboot b false")
        worker.wait_for_shutdown()
        worker.start()
        worker.wait_for_unit("kubelet.service")
        assert worker.succeed("cat /proc/sys/kernel/random/boot_id") != boot_id
        worker.succeed("sha256sum -c /var/lib/skal/client-sha256")
        control.wait_until_succeeds(f"{k} wait --for=condition=Ready node/worker --timeout=5s", timeout=timedelta(seconds=180))
        assert json.loads(control.succeed(f"{k} get node worker -o json"))["metadata"]["uid"] == node_uid
        control.wait_until_succeeds(f"{k} rollout status deployment/worker-workload --timeout=5s", timeout=timedelta(seconds=180))
  '';
}

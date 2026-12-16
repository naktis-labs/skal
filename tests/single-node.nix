# SPDX-License-Identifier: MPL-2.0
{ skalModule }:
{
  name = "skal-single-node";
  # The exported module imports the upstream versioned package overlay.
  node.pkgsReadOnly = false;

  nodes.machine =
    { config, lib, pkgs, ... }:
    let
      # Fixture only. Application images remain ordinary OCI images; no
      # network access or registry is required by this test.
      workload = pkgs.dockerTools.buildImage {
        name = "localhost/skal/test-workload";
        tag = "test";
        # ctr images import --local expects an uncompressed outer tar.
        compressor = "none";
        copyToRoot = pkgs.busybox;
        config.Cmd = [ "/bin/busybox" "sleep" "3600" ];
      };
    in
    {
      imports = [ skalModule ];

      virtualisation = {
        cores = 4;
        memorySize = 4096;
        diskSize = 8192;
        writableStore = true;
        writableStoreUseTmpfs = false;
        restrictNetwork = true;
        vlans = [ 1 ];
      };
      # Requiring a cache or registry during startup is a test failure.
      nix.settings.substituters = lib.mkForce [ ];
      system.switch.enable = true;
      networking.firewall.enable = false; # isolated test VM only
      services.skal = {
        enable = true;
        bootstrap.mode = "initialize";
        nodeAddress = config.networking.primaryIPAddress;
        podCIDR = "10.244.0.0/16";
      };

      # Skal does not install a CNI; the test provides a minimal bridge
      # network. No kube-proxy or cluster DNS is needed for this fixture.
      environment.etc."cni/net.d/10-test.conflist".text = builtins.toJSON {
        cniVersion = "1.0.0";
        name = "skal-test";
        plugins = [
          {
            type = "bridge";
            bridge = "cni0";
            isGateway = true;
            ipam = {
              type = "host-local";
              ranges = [
                [ { subnet = "10.244.0.0/24"; } ]
              ];
              routes = [ { dst = "0.0.0.0/0"; } ];
            };
          }
        ];
      };

      # A durable marker proves that the application actually received SIGTERM
      # and finished its shutdown handler before the VM powered off.
      systemd.tmpfiles.rules = [ "d /var/lib/skal-test-shutdown 0755 root root -" ];
      environment.etc."skal-test-workload.json".text = builtins.toJSON {
        apiVersion = "apps/v1";
        kind = "Deployment";
        metadata.name = "skal-oci";
        spec = {
          replicas = 1;
          selector.matchLabels.app = "skal-oci";
          template = {
            metadata.labels.app = "skal-oci";
            spec = {
              terminationGracePeriodSeconds = 15;
              containers = [
                {
                  name = "workload";
                  image = "localhost/skal/test-workload:test";
                  imagePullPolicy = "Never";
                  command = [ "/bin/busybox" "sh" "-c" ];
                  args = [
                    "trap 'echo graceful > /shutdown/terminated; /bin/busybox sync; exit 0' TERM; while true; do /bin/busybox sleep 1; done"
                  ];
                  volumeMounts = [ { name = "shutdown"; mountPath = "/shutdown"; } ];
                }
              ];
              volumes = [
                {
                  name = "shutdown";
                  hostPath = { path = "/var/lib/skal-test-shutdown"; type = "Directory"; };
                }
              ];
            };
          };
        };
      };

      environment.systemPackages = [
        pkgs.jq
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
    start_all()

    def wait_for_cluster():
        machine.wait_for_unit("nix-snapshotter.service")
        machine.wait_for_unit("containerd.service")
        machine.wait_for_unit("skal-bootstrap.service")
        machine.wait_for_unit("skal-pause.service")
        machine.wait_for_unit("kubelet.service")
        machine.wait_for_unit("skal-ready.service")
        machine.wait_until_succeeds(f"{k} get --raw=/readyz", timeout=timedelta(seconds=120))
        machine.succeed(f"{k} wait --for=condition=Ready node/machine --timeout=120s")
        for pod in ["etcd-machine", "kube-apiserver-machine",
                    "kube-controller-manager-machine", "kube-scheduler-machine"]:
            # The API and node may be ready before built-in PriorityClasses
            # and static mirror pods have been registered. Retry NotFound as
            # well as transient readiness failures, with a bounded deadline.
            machine.wait_until_succeeds(
                f"{k} -n kube-system wait --for=condition=Ready pod/{pod} --timeout=5s",
                timeout=timedelta(seconds=180),
            )

    def get_uid(kind, name):
        return json.loads(machine.succeed(f"{k} get {kind} {name} -o json"))["metadata"]["uid"]

    with subtest("A fresh control plane boots without a registry or cache"):
        wait_for_cluster()
        machine.succeed("test -e /var/lib/kubernetes/status/bootstrap-complete")
        machine.succeed("test -s /var/lib/etcd/member/snap/db")
        machine.succeed("test $(stat -c %a /var/lib/kubernetes) = 700")
        machine.succeed(
            "crictl --runtime-endpoint unix:///run/containerd/containerd.sock info "
            "| jq -e '.config.containerd.defaultRuntimeName == \"crun\"'"
        )
        machine.succeed(
            f"{k} -n kube-system get pod etcd-machine -o json "
            "| jq -e '.spec.containers[0].image | startswith(\"nix:0/nix/store/\")'"
        )

    with subtest("An ordinary OCI workload runs with the operator-provided CNI"):
        machine.succeed("load-test-workload")
        machine.succeed(f"{k} apply -f /etc/skal-test-workload.json")
        machine.succeed(f"{k} rollout status deployment/skal-oci --timeout=120s")
        pod = json.loads(machine.succeed(f"{k} get pods -l app=skal-oci -o json"))["items"][0]
        assert pod["status"]["podIP"].startswith("10.244.0.")
        workload_uid = get_uid("deployment", "skal-oci")
        # Also tests verified API-server -> kubelet TLS and exec proxying.
        assert "skal-ok" in machine.succeed(f"{k} exec deployment/skal-oci -- /bin/busybox echo skal-ok")

    with subtest("Secrets are encrypted at rest; cluster identity survives repeated bootstrap"):
        machine.succeed(f"{k} create configmap persistence --from-literal=value=skal")
        machine.succeed(f"{k} create secret generic skal-secret --from-literal=value=test-fixture")
        machine.succeed(
            "etcdctl --endpoints=https://127.0.0.1:2379 "
            "--cacert=/var/lib/kubernetes/pki/etcd/ca.crt "
            "--cert=/var/lib/kubernetes/pki/etcd/healthcheck-client.crt "
            "--key=/var/lib/kubernetes/pki/etcd/healthcheck-client.key "
            "get /registry/secrets/default/skal-secret --print-value-only "
            "| grep -aFq 'k8s:enc:secretbox:v1:skal-initial:'"
        )
        configmap_uid = get_uid("configmap", "persistence")
        node_uid = get_uid("node", "machine")
        identity = machine.succeed(
            "sha256sum /var/lib/kubernetes/pki/ca.crt /var/lib/kubernetes/pki/sa.pub "
            "/var/lib/kubernetes/encryption-config.json"
        )
        machine.succeed("/run/current-system/bin/switch-to-configuration test")
        machine.succeed("systemctl restart skal-bootstrap.service")
        machine.succeed("systemctl start kubelet.service skal-ready.service")
        wait_for_cluster()
        assert identity == machine.succeed(
            "sha256sum /var/lib/kubernetes/pki/ca.crt /var/lib/kubernetes/pki/sa.pub "
            "/var/lib/kubernetes/encryption-config.json"
        )

    with subtest("Graceful shutdown and persistent cluster recovery after reboot"):
        # Ensure kubelet really holds a shutdown delay lock on logind.
        machine.wait_until_succeeds("systemd-inhibit --list --no-pager | grep -F 'Kubelet needs time to handle node shutdown'", timeout=timedelta(seconds=30))
        machine.succeed("test ! -e /var/lib/skal-test-shutdown/terminated")
        # QEMU starts with -no-reboot by default. Wait for the old process
        # to exit, then recreate QEMU and virtiofsd using the same disk.
        boot_id = machine.succeed("cat /proc/sys/kernel/random/boot_id")
        # Request reboot through logind, not Ctrl+Alt+Delete (which can
        # bypass logind's PrepareForShutdown signal and delay inhibitors).
        machine.succeed("busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager Reboot b false")
        machine.wait_for_shutdown()
        machine.start()
        wait_for_cluster()
        assert machine.succeed("cat /proc/sys/kernel/random/boot_id") != boot_id
        machine.succeed("grep -Fx graceful /var/lib/skal-test-shutdown/terminated")
        assert get_uid("deployment", "skal-oci") == workload_uid
        assert get_uid("configmap", "persistence") == configmap_uid
        assert get_uid("node", "machine") == node_uid
        assert "skal" in machine.succeed(f"{k} get configmap persistence -o jsonpath='{{.data.value}}'")
        assert identity == machine.succeed(
            "sha256sum /var/lib/kubernetes/pki/ca.crt /var/lib/kubernetes/pki/sa.pub "
            "/var/lib/kubernetes/encryption-config.json"
        )
        # Graceful node shutdown terminates pods; the Deployment controller
        # restores the workload rather than requiring the same pod UID.
        machine.succeed(f"{k} rollout status deployment/skal-oci --timeout=120s")
        machine.wait_until_succeeds(f"{k} exec deployment/skal-oci -- /bin/busybox echo skal-ok | grep -Fx skal-ok", timeout=timedelta(seconds=120))
        assert "test-fixture" in machine.succeed(
            f"{k} get secret skal-secret -o jsonpath='{{.data.value}}' | base64 -d"
        )
  '';
}

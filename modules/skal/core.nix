# SPDX-License-Identifier: MPL-2.0
{
  flake.modules.nixos.skalBare =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      inherit (lib) mkIf mkOption mkEnableOption types;
      cfg = config.services.skal;
      k8s = cfg.kubernetes.packageSet;
      worker = cfg.role == "worker";
      stateDir = "/var/lib/kubernetes";
      etcdDir = "/var/lib/etcd";
      # ADR-0018/ADR-0019: Skal-owned lifecycle metadata lives outside the
      # bootstrap state directory, whose mere existence is meaningful to the
      # initialization guard in worker-bootstrap.sh.
      workerLifecycleDir = "/var/lib/skal/worker-lifecycle";
      # ADR-0018: the operation record must be inspectable without the API
      # server. The status command is a thin wrapper around the lifecycle tool
      # so that operators do not need to know a store path.
      workerLifecycleTool = pkgs.writeShellScriptBin "skal-worker-lifecycle" ''
        exec ${pkgs.python3}/bin/python3 ${../../lib/skal/worker-lifecycle.py} "$@"
      '';
      # ADR-0020: the same read-only validation must be runnable on its own
      # when maintenance is planned, not only during activation.
      workerPreflightTool = pkgs.writeShellScriptBin "skal-worker-preflight" ''
        exec ${pkgs.python3}/bin/python3 ${../../lib/skal/worker-preflight.py} \
          --kubeconfig ${lib.escapeShellArg cfg.bootstrap.kubeconfigFile} \
          --ca ${lib.escapeShellArg cfg.bootstrap.clientCAFile} \
          --node ${lib.escapeShellArg cfg.nodeName} \
          --version ${lib.escapeShellArg kubernetesVersion} \
          --kubectl ${lib.escapeShellArg "${k8s.kubectl}/bin/kubectl"} \
          --state ${stateDir} \
          --identity ${workerIdentity} \
          --kubelet-state /var/lib/kubelet \
          --etcd-state ${etcdDir} "$@"
      '';
      pkiDir = "${stateDir}/pki";
      runtimeEndpoint = "unix:///run/containerd/containerd.sock";
      snapshotterSocket = "/run/nix-snapshotter/nix-snapshotter.sock";
      imageEndpoint = "unix://${snapshotterSocket}";

      kubernetesVersion = lib.getVersion k8s.kube-apiserver;
      # Prevent unsupported configuration/version transitions in the first
      # implementation. Upgrades and adoption require a deliberate workflow.
      identity = pkgs.writeText "skal-cluster-identity.json" (builtins.toJSON {
        schema = 1;
        inherit (cfg) nodeName nodeAddress podCIDR serviceCIDR clusterDomain;
        kubernetesVersion = kubernetesVersion;
        etcdVersion = lib.getVersion cfg.etcd.package;
      });

      workerIdentity = pkgs.writeText "skal-worker-identity.json" (builtins.toJSON {
        schema = 1;
        inherit (cfg) nodeName nodeAddress clusterDomain;
        inherit kubernetesVersion;
        bootstrapKubeconfig = cfg.bootstrap.kubeconfigFile;
      });

      initConfig = pkgs.writeText "skal-kubeadm-init.json" (builtins.toJSON {
        apiVersion = "kubeadm.k8s.io/v1beta4";
        kind = "InitConfiguration";
        localAPIEndpoint = {
          advertiseAddress = cfg.nodeAddress;
          bindPort = 6443;
        };
        nodeRegistration = {
          name = cfg.nodeName;
          criSocket = runtimeEndpoint;
          taints = [ ];
        };
      });

      clusterConfig = pkgs.writeText "skal-kubeadm-cluster.json" (builtins.toJSON {
        apiVersion = "kubeadm.k8s.io/v1beta4";
        kind = "ClusterConfiguration";
        kubernetesVersion = "v${kubernetesVersion}";
        controlPlaneEndpoint = "${cfg.nodeAddress}:6443";
        # bootstrap.sh injects only its private staging directory at runtime.
        networking = {
          dnsDomain = cfg.clusterDomain;
          serviceSubnet = cfg.serviceCIDR;
          podSubnet = cfg.podCIDR;
        };
        apiServer.certSANs = [
          cfg.nodeAddress
          cfg.nodeName
          "127.0.0.1"
          "localhost"
        ];
        etcd.local = {
          dataDir = etcdDir;
          serverCertSANs = [ "127.0.0.1" ];
          peerCertSANs = [ "127.0.0.1" ];
        };
      });

      staticPods = import ../../lib/skal/manifests.nix {
        inherit pkgs cfg stateDir pkiDir etcdDir;
      };

      pausePackage = cfg.runtime.pausePackage;
      # The sandbox is pulled internally by containerd, not by the kubelet image
      # service. Preload a normal locally-built OCI archive before starting kubelet.
      pauseName = "localhost/skal/pause";
      pauseTag = builtins.substring 0 32 (baseNameOf (toString pausePackage));
      pauseRef = "${pauseName}:${pauseTag}";
      pauseImage = pkgs.dockerTools.buildImage {
        name = pauseName;
        tag = pauseTag;
        # ctr images import --local expects an uncompressed outer tar.
        compressor = "none";
        copyToRoot = pausePackage;
        config.Entrypoint = [ "/bin/pause" ];
      };

      snapshotterConfig = (pkgs.formats.toml { }).generate "skal-nix-snapshotter.toml" {
        address = snapshotterSocket;
        root = "/var/lib/containerd/io.containerd.snapshotter.v1.nix";
        image_service = {
          enable = true;
          containerd_address = "/run/containerd/containerd.sock";
        };
      };

      # The worker enrollment repeats itself while the control plane is only
      # transiently unavailable. The control plane bootstrap is unchanged.
      bootstrapCommand =
        if worker then
          "${pkgs.bash}/bin/bash ${../../lib/skal/worker-enroll-retry.sh} ${pkgs.bash}/bin/bash ${../../lib/skal/worker-enroll.sh}"
        else
          "${pkgs.bash}/bin/bash ${../../lib/skal/bootstrap.sh}";

      kubeletConfig = pkgs.writeText "skal-kubelet.json" (
        builtins.toJSON (
          lib.recursiveUpdate {
            apiVersion = "kubelet.config.k8s.io/v1beta1";
            kind = "KubeletConfiguration";
            address = cfg.nodeAddress;
            staticPodPath = if worker then "" else toString staticPods.directory;
            containerRuntimeEndpoint = runtimeEndpoint;
            imageServiceEndpoint = imageEndpoint;
            cgroupDriver = "systemd";
            failSwapOn = false;
            memorySwap.swapBehavior = "NoSwap";
            authentication = {
              anonymous.enabled = false;
              webhook.enabled = true;
              x509.clientCAFile = if worker then cfg.bootstrap.clientCAFile else "${pkiDir}/ca.crt";
            };
            authorization.mode = "Webhook";
            tlsCertFile = if worker then "" else "${pkiDir}/kubelet-serving.crt";
            tlsPrivateKeyFile = if worker then "" else "${pkiDir}/kubelet-serving.key";
            rotateCertificates = true;
            serverTLSBootstrap = worker;
            readOnlyPort = 0;
            registerNode = true;
            # The upstream shutdown manager is enabled by default, but needs
            # nonzero budgets to acquire its logind shutdown delay inhibitor.
            shutdownGracePeriod = "${toString (if cfg.shutdown.enable then cfg.shutdown.gracePeriodSeconds else 0)}s";
            shutdownGracePeriodCriticalPods = "${toString (if cfg.shutdown.enable then cfg.shutdown.criticalPodsGracePeriodSeconds else 0)}s";
            clusterDomain = cfg.clusterDomain;
            clusterDNS = cfg.clusterDNS;
          } cfg.kubelet.settings
        )
      );

      bootstrapRBAC = pkgs.writeText "skal-bootstrap-rbac.json" (builtins.toJSON {
        apiVersion = "v1";
        kind = "List";
        items =
          map
            (
              {
                name,
                subject,
                kind ? "Group",
                role,
              }:
              {
                apiVersion = "rbac.authorization.k8s.io/v1";
                kind = "ClusterRoleBinding";
                metadata.name = name;
                roleRef = {
                  apiGroup = "rbac.authorization.k8s.io";
                  kind = "ClusterRole";
                  name = role;
                };
                subjects = [
                  {
                    apiGroup = "rbac.authorization.k8s.io";
                    inherit kind;
                    name = subject;
                  }
                ];
              }
            )
            ([
              {
                name = "kubeadm:cluster-admins";
                subject = "kubeadm:cluster-admins";
                role = "cluster-admin";
              }
              {
                name = "skal:node-client-certificate-rotation";
                subject = "system:nodes";
                role = "system:certificates.k8s.io:certificatesigningrequests:selfnodeclient";
              }
              {
                # The API server authenticates to kubelet with this certificate CN.
                # Use the upstream kubelet API role, not cluster-admin.
                name = "skal:apiserver-kubelet-client";
                subject = "kube-apiserver-kubelet-client";
                kind = "User";
                role = "system:kubelet-api-admin";
              }
            ]);
      });
      workerBootstrapRBAC = pkgs.writeText "skal-worker-bootstrap-rbac.json" (builtins.toJSON {
        apiVersion = "rbac.authorization.k8s.io/v1";
        kind = "ClusterRoleBinding";
        metadata.name = "skal:worker-bootstrap-requests";
        roleRef = { apiGroup = "rbac.authorization.k8s.io"; kind = "ClusterRole"; name = "system:node-bootstrapper"; };
        subjects = [{ apiGroup = "rbac.authorization.k8s.io"; kind = "Group"; name = "system:bootstrappers"; }];
      });
    in
    {
      options.services.skal = {
        enable = mkEnableOption "the experimental single-node Skal Kubernetes distribution";

        role = mkOption {
          type = types.enum [ "control-plane" "worker" ];
          default = "control-plane";
          description = "Node role; worker joins an existing cluster.";
        };
        bootstrap.kubeconfigFile = mkOption {
          type = types.str;
          default = "/var/lib/skal/bootstrap.conf";
          description = "Root-owned mode 0600 runtime bootstrap kubeconfig; never a Nix store path.";
        };
        bootstrap.clientCAFile = mkOption {
          type = types.str;
          default = "/var/lib/skal/ca.crt";
          description = "Runtime provisioned cluster CA certificate for kubelet authentication.";
        };
        bootstrap.allowWorkerJoin = mkOption {
          type = types.bool;
          default = false;
          description = "Enable bootstrap token authentication and CSR creation for worker enrollment.";
        };
        bootstrap.mode = mkOption {
          type = types.nullOr (types.enum [ "initialize" "join" ]);
          default = null;
          description = ''
            Explicit intent: initialize a control plane or join an existing
            cluster as a worker. Subsequent starts validate local identity.
          '';
        };

        nodeName = mkOption {
          type = types.strMatching "[a-z0-9]([-a-z0-9.]*[a-z0-9])?";
          default = lib.toLower config.networking.hostName;
          description = "Kubernetes node name, fixed for the lifetime of this prototype cluster.";
        };

        nodeAddress = mkOption {
          type = types.strMatching "[0-9]{1,3}(\\.[0-9]{1,3}){3}";
          example = "192.168.1.10";
          description = "Explicit IPv4 address already configured on the host for kubelet and the API server.";
        };

        podCIDR = mkOption {
          type = types.str;
          default = "10.244.0.0/16";
          description = "IPv4 pod network; the operator supplies the CNI.";
        };
        serviceCIDR = mkOption {
          type = types.str;
          default = "10.96.0.0/12";
          description = "IPv4 Kubernetes service network.";
        };
        clusterDomain = mkOption {
          type = types.str;
          default = "cluster.local";
          description = "Kubernetes cluster DNS domain.";
        };
        clusterDNS = mkOption {
          type = types.listOf types.str;
          default = [ ];
          description = "Optional cluster DNS IPs; Skal does not install a DNS addon.";
        };

        kubernetes.packageSet = mkOption {
          type = types.raw;
          default = pkgs.kubernetes_1_36;
          defaultText = lib.literalExpression "pkgs.kubernetes_1_36";
          description = ''
            Upstream versioned Kubernetes component package set. Select
            independently of the OS. Version transitions of an existing
            prototype cluster are deliberately rejected.
          '';
        };

        etcd.package = mkOption {
          type = types.package;
          default = pkgs.etcd_3_6;
          defaultText = lib.literalExpression "pkgs.etcd_3_6";
          description = "Package providing the managed single-member etcd and its client tools.";
        };

        runtime.pausePackage = mkOption {
          type = types.package;
          default = import ../../lib/skal/pause.nix {
            inherit pkgs;
            inherit (k8s) kubernetes;
          };
          defaultText = lib.literalMD "Pause built from the selected Kubernetes source.";
          description = "Package providing bin/pause for the locally built sandbox image.";
        };

        shutdown = {
          enable = mkOption {
            type = types.bool;
            default = true;
            description = "Enable kubelet graceful node shutdown via systemd-logind.";
          };
          gracePeriodSeconds = mkOption {
            type = types.ints.positive;
            default = 60;
            description = "Total graceful node shutdown budget in seconds, including critical pods.";
          };
          criticalPodsGracePeriodSeconds = mkOption {
            type = types.ints.positive;
            default = 30;
            description = "Final portion of the shutdown budget reserved for critical pods, including the control plane.";
          };
        };

        kubelet.settings = mkOption {
          type = types.attrsOf ((pkgs.formats.json { }).type);
          default = { };
          description = ''
            Upstream KubeletConfiguration overrides. Do not replace required
            bootstrap or runtime parameters unless deliberately adapting the node.
          '';
        };
      };

      config = mkIf cfg.enable {
        assertions = [
          {
            assertion = !cfg.shutdown.enable || cfg.shutdown.criticalPodsGracePeriodSeconds < cfg.shutdown.gracePeriodSeconds;
            message = "Skal shutdown requires a positive budget for ordinary pods before critical pods.";
          }
          {
            assertion = !(cfg.kubelet.settings ? shutdownGracePeriod)
              && !(cfg.kubelet.settings ? shutdownGracePeriodCriticalPods)
              && !(cfg.kubelet.settings ? shutdownGracePeriodByPodPriority);
            message = "Configure graceful shutdown through services.skal.shutdown, not raw kubelet shutdown periods.";
          }
          {
            assertion = !cfg.shutdown.enable || (cfg.kubelet.settings.featureGates.GracefulNodeShutdown or true);
            message = "Skal graceful shutdown requires the kubelet GracefulNodeShutdown feature.";
          }
          {
            assertion = config.nix.enable;
            message = "Skal requires a functioning Nix store and daemon for nix-snapshotter.";
          }
          {
            assertion = (worker && cfg.bootstrap.mode == "join") || (!worker && cfg.bootstrap.mode == "initialize");
            message = "Skal requires worker/join or control-plane/initialize.";
          }
          {
            assertion = !worker || (lib.hasPrefix "/var/" cfg.bootstrap.kubeconfigFile && lib.hasPrefix "/var/" cfg.bootstrap.clientCAFile);
            message = "Worker bootstrap credentials and CA must be provisioned under /var, outside the Nix store.";
          }
          {
            assertion = !(lib.hasPrefix "127." cfg.nodeAddress) && cfg.nodeAddress != "0.0.0.0";
            message = "Skal needs a non-loopback, non-wildcard IPv4 nodeAddress.";
          }
          {
            assertion = !(config.services.k3s.enable or false);
            message = "Skal cannot be enabled alongside k3s. Migration is not implemented.";
          }
          {
            assertion = !(config.services.kubernetes.kubelet.enable or false)
              && (config.services.kubernetes.roles or [ ]) == [ ];
            message = "Disable the nixpkgs Kubernetes distribution before enabling Skal.";
          }
          {
            assertion = !(config.services.etcd.enable or false);
            message = "The prototype owns local etcd; a separate managed etcd service would conflict.";
          }
          {
            assertion = config.virtualisation.containerd.configFile == null;
            message = "Skal needs containerd.settings; an overriding containerd.configFile is unsupported.";
          }
          {
            # ADR-0020: the enrollment validation must be runnable on its
            # own, outside activation, so the plan can be made before
            # maintenance.
            assertion = !worker || builtins.any (p: (p.name or "") == "skal-worker-preflight")
              config.environment.systemPackages;
            message = "A worker must provide the read-only enrollment preflight as an operator command.";
          }
        ];

        # Configure the host declaratively rather than relying on kubelet's
        # fallback, which writes /etc/systemd/logind.conf.d at runtime.
        services.logind.enable = mkIf cfg.shutdown.enable true;
        services.logind.settings.Login.InhibitDelayMaxSec = mkIf cfg.shutdown.enable (
          lib.mkDefault (cfg.shutdown.gracePeriodSeconds + 5)
        );

        boot.kernelModules = [
          "br_netfilter"
          "overlay"
        ];
        boot.kernel.sysctl = {
          "net.ipv4.ip_forward" = lib.mkDefault 1;
          "net.bridge.bridge-nf-call-iptables" = lib.mkDefault 1;
          "net.bridge.bridge-nf-call-ip6tables" = lib.mkDefault 1;
        };

        # In particular, do not create /var/lib/kubernetes: its existence is
        # meaningful to the initialization guard.
        systemd.tmpfiles.rules = [
          "d /etc/cni/net.d - - - -"
          "d /etc/containerd/certs.d - - - -"
        ] ++ lib.optionals worker [
          # The lifecycle record directory is created by systemd so that its
          # ownership and mode are explicit and independent of the operator's
          # /var/lib/skal provisioning.
          "d ${workerLifecycleDir} 0700 root root -"
        ];

        # ADR-0018: the operation record must be inspectable without the API
        # server. The status command is a thin wrapper around the lifecycle
        # tool so that operators do not need to know a store path.
        environment.systemPackages = [
          k8s.kubectl
          k8s.kubeadm
          cfg.etcd.package
          pkgs.cri-tools
          pkgs.crun
        ] ++ lib.optionals worker [ workerLifecycleTool workerPreflightTool ];
        # Retain the archives themselves and their entire realizable closures.
        # No registry is required to start these components.
        system.extraDependencies = lib.optionals (!worker) staticPods.images ++ [ pauseImage ];

        virtualisation.containerd = {
          enable = true;
          # nixpkgs's module uses config version 2; containerd 2 migrates it.
          settings = {
            plugins."io.containerd.grpc.v1.cri" = {
              sandbox_image = pauseRef;
              disable_snapshot_annotations = false;
              containerd = {
                snapshotter = "nix";
                default_runtime_name = "crun";
                runtimes.crun = {
                  runtime_type = "io.containerd.runc.v2";
                  options = {
                    BinaryName = "${pkgs.crun}/bin/crun";
                    SystemdCgroup = true;
                  };
                };
              };
              cni.conf_dir = "/etc/cni/net.d";
              registry.config_path = "/etc/containerd/certs.d";
            };
            plugins."io.containerd.transfer.v1.local".unpack_config = [
              {
                platform = "linux/${pkgs.go.GOARCH}";
                snapshotter = "nix";
              }
            ];
            proxy_plugins.nix = {
              type = "snapshot";
              address = snapshotterSocket;
              exports.enable_remote_snapshot_annotations = "true";
            };
          };
        };

        # nix-snapshotter initializes the backend CRI connection asynchronously,
        # so its snapshot socket can be ready before containerd starts.
        systemd.services.nix-snapshotter = {
          description = "Nix image service and containerd snapshotter";
          wantedBy = [ "multi-user.target" ];
          before = [ "containerd.service" ];
          after = [ "local-fs.target" "nix-daemon.socket" ];
          requires = [ "nix-daemon.socket" ];
          partOf = [ "containerd.service" ];
          path = [ config.nix.package ];
          serviceConfig = {
            ExecStart = "${pkgs.nix-snapshotter}/bin/nix-snapshotter --config ${snapshotterConfig}";
            Type = "notify";
            Delegate = true;
            Restart = "on-failure";
            RestartSec = 2;
            RuntimeDirectory = "nix-snapshotter";
            RuntimeDirectoryMode = "0750";
            RuntimeDirectoryPreserve = "yes";
          };
        };

        systemd.services.containerd = {
          requires = [ "nix-snapshotter.service" ];
          after = [ "nix-snapshotter.service" ];
          path = [ pkgs.crun ];
        };

        systemd.services.skal-pause = {
          description = "Preload the locally built Kubernetes sandbox image";
          requires = [ "containerd.service" "nix-snapshotter.service" ];
          after = [ "containerd.service" "nix-snapshotter.service" ];
          before = [ "kubelet.service" ];
          partOf = [ "containerd.service" ];
          path = [ pkgs.containerd pkgs.cri-tools pkgs.coreutils ];
          serviceConfig = {
            Type = "oneshot";
            RemainAfterExit = true;
            TimeoutStartSec = 120;
          };
          script = ''
            ctr --namespace k8s.io images import --local --snapshotter nix ${pauseImage}
            for attempt in $(seq 1 60); do
              if crictl --runtime-endpoint ${runtimeEndpoint} --image-endpoint ${imageEndpoint} \
                inspecti ${pauseRef} >/dev/null 2>&1; then
                exit 0
              fi
              sleep 1
            done
            echo "Skal: sandbox image was not visible through CRI" >&2
            exit 1
          '';
        };

        systemd.services.skal-bootstrap = {
          description = "Initialize or validate Skal's persistent cluster identity";
          before = [ "kubelet.service" ];
          after = [ "local-fs.target" "systemd-tmpfiles-setup.service" "network-online.target" ];
          wants = [ "network-online.target" ];
          path = [
            k8s.kubeadm
            k8s.kubectl
            pkgs.bash
            pkgs.coreutils
            pkgs.diffutils
            pkgs.findutils
            pkgs.jq
            pkgs.openssl
            pkgs.python3
            pkgs.util-linux
          ];
          serviceConfig = {
            Type = "oneshot";
            RemainAfterExit = true;
            UMask = "0077";
          } // lib.optionalAttrs worker {
            # A transient control-plane outage must not leave the worker
            # without a kubelet. The enrollment is repeated while the outage
            # lasts, and the direct restart keeps the dependent kubelet
            # waiting for the enrollment instead of failing with it.
            Restart = "on-failure";
            RestartSec = 30;
            RestartMode = "direct";
            # A permanent failure is not repeated: the enrollment reports it
            # with a plain failure status, the unit fails and the dependent
            # kubelet does not start.
            RestartPreventExitStatus = [ "1" ];
            # A single activation is bounded, so one attempt cannot run
            # forever. The unit repeats the attempt while the outage lasts.
            TimeoutStartSec = 1800;
          };
          script = ''
            set -o pipefail
            if [ ! -e /sys/fs/cgroup/cgroup.controllers ]; then
              echo "Skal requires cgroups v2" >&2
              exit 1
            fi
            ${lib.optionalString worker ''
              SKAL_WORKER_PREFLIGHT=${../../lib/skal/worker-preflight.py}
              SKAL_WORKER_LIFECYCLE=${../../lib/skal/worker-lifecycle.py}
              SKAL_WORKER_OBSERVE=${../../lib/skal/worker-observe.py}
              SKAL_WORKER_BOOTSTRAP=${../../lib/skal/worker-bootstrap.sh}
              export SKAL_WORKER_PREFLIGHT SKAL_WORKER_LIFECYCLE SKAL_WORKER_OBSERVE SKAL_WORKER_BOOTSTRAP
            ''}
            exec ${bootstrapCommand} ${lib.escapeShellArgs (if worker then [
              stateDir
              "/var/lib/kubelet"
              etcdDir
              (toString workerIdentity)
              cfg.bootstrap.kubeconfigFile
              workerLifecycleDir
              cfg.bootstrap.clientCAFile
              cfg.nodeName
              kubernetesVersion
              "${k8s.kubectl}/bin/kubectl"
            ] else [
              stateDir
              etcdDir
              (toString identity)
              (toString initConfig)
              (toString clusterConfig)
              "/var/lib/kubelet"
            ])}
          '';
        };

        systemd.services.kubelet = {
          description = "Skal Kubernetes kubelet";
          wantedBy = [ "multi-user.target" ];
          wants = [ "network-online.target" ];
          requires = [
            "containerd.service"
            "nix-snapshotter.service"
            "skal-pause.service"
            "skal-bootstrap.service"
          ] ++ lib.optional cfg.shutdown.enable "systemd-logind.service";
          after = [
            "network-online.target"
            "containerd.service"
            "nix-snapshotter.service"
            "skal-pause.service"
            "skal-bootstrap.service"
          ] ++ lib.optional cfg.shutdown.enable "systemd-logind.service";
          path = with pkgs; [
            coreutils
            iproute2
            iptables
            ethtool
            util-linux
            socat
            conntrack-tools
          ];
          serviceConfig = {
            ExecStart = lib.escapeShellArgs ([
              "${k8s.kubelet}/bin/kubelet"
              "--config=${kubeletConfig}"
              "--kubeconfig=${stateDir}/kubelet.conf"
              "--hostname-override=${cfg.nodeName}"
              "--node-ip=${cfg.nodeAddress}"
              "--root-dir=/var/lib/kubelet"
            ] ++ lib.optionals worker [ "--bootstrap-kubeconfig=${cfg.bootstrap.kubeconfigFile}" "--cert-dir=/var/lib/kubelet/pki" ]);
            Delegate = true;
            KillMode = "process";
            Restart = "always";
            RestartSec = 5;
            OOMScoreAdjust = -999;
            StateDirectory = "kubelet";
            StateDirectoryMode = "0700";
          };
          unitConfig.StartLimitIntervalSec = 0;
        };

        systemd.services.skal-worker-ready = mkIf worker {
          wantedBy = [ "kubelet.service" ];
          requires = [ "kubelet.service" ];
          after = [ "kubelet.service" ];
          partOf = [ "kubelet.service" ];
          path = [
            k8s.kubectl
            pkgs.bash
            pkgs.coreutils
            pkgs.jq
            pkgs.python3
          ];
          serviceConfig = { Type = "oneshot"; Restart = "on-failure"; RestartSec = 30; TimeoutStartSec = 720; };
          unitConfig.StartLimitIntervalSec = 0;
          script = ''
            while [ ! -s ${stateDir}/kubelet.conf ] || [ ! -s /var/lib/kubelet/pki/kubelet-client-current.pem ]; do sleep 2; done
            SKAL_WORKER_PREFLIGHT=${../../lib/skal/worker-preflight.py}
            SKAL_WORKER_LIFECYCLE=${../../lib/skal/worker-lifecycle.py}
            SKAL_WORKER_OBSERVE=${../../lib/skal/worker-observe.py}
            SKAL_WORKER_BOOTSTRAP=${../../lib/skal/worker-bootstrap.sh}
            export SKAL_WORKER_PREFLIGHT SKAL_WORKER_LIFECYCLE SKAL_WORKER_OBSERVE SKAL_WORKER_BOOTSTRAP
            exec ${pkgs.bash}/bin/bash ${../../lib/skal/worker-ready.sh} ${lib.escapeShellArgs [
              stateDir
              "/var/lib/kubelet"
              workerLifecycleDir
              cfg.bootstrap.clientCAFile
              cfg.nodeName
              "${k8s.kubectl}/bin/kubectl"
              ""
            ]}
          '';
        };

        systemd.services.skal-ready = mkIf (!worker) {
          description = "Wait for Skal's API and finish initial cluster enrollment";
          wantedBy = [ "multi-user.target" ];
          requires = [ "kubelet.service" ];
          after = [ "kubelet.service" ];
          partOf = [ "kubelet.service" ];
          path = [ k8s.kubectl pkgs.coreutils ];
          serviceConfig = {
            Type = "oneshot";
            RemainAfterExit = true;
            Restart = "on-failure";
            RestartSec = 5;
            TimeoutStartSec = 720;
            UMask = "0077";
          };
          unitConfig.StartLimitIntervalSec = 0;
          script = ''
            exec ${pkgs.bash}/bin/bash ${../../lib/skal/ready.sh} ${lib.escapeShellArgs [
              stateDir
              etcdDir
              cfg.nodeName
              (toString bootstrapRBAC)
              (if cfg.bootstrap.allowWorkerJoin then toString workerBootstrapRBAC else "")
            ]}
          '';
        };
      };
    };
}

# SPDX-License-Identifier: MPL-2.0
{
  pkgs,
  cfg,
  stateDir,
  pkiDir,
  etcdDir,
}:
let
  k8s = cfg.kubernetes.packageSet;
  statusDir = "${stateDir}/status";

  # Prevent an etcd container restart from silently constructing an empty
  # cluster after its data is lost, even if kubelet itself wasn't restarted.
  etcdEntrypoint = pkgs.writeShellScript "skal-etcd" ''
    set -eu
    if [ -e ${statusDir}/established ] && [ ! -s ${etcdDir}/member/snap/db ]; then
      echo "Skal: established cluster is missing its etcd database; recovery required" >&2
      exit 1
    fi
    exec ${cfg.etcd.package}/bin/etcd "$@"
  '';

  tlsFiles = name: [
    "${pkiDir}/${name}.crt"
    "${pkiDir}/${name}.key"
  ];
  file = path: {
    inherit path;
    type = "File";
    readOnly = true;
  };
  probe = host: port: scheme: path: {
    httpGet = {
      inherit host port scheme path;
    };
    timeoutSeconds = 5;
    periodSeconds = 10;
  };

  mkPod =
    {
      name,
      executable,
      args,
      files,
      directories ? [ ],
      probeHost ? "127.0.0.1",
      port,
      scheme ? "HTTPS",
      livenessPath ? "/healthz",
      readinessPath ? livenessPath,
    }:
    let
      image = pkgs.nix-snapshotter.buildImage {
        inherit name;
        resolvedByNix = true;
        config = {
          entrypoint = [ executable ];
          env = [ "SSL_CERT_FILE=${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt" ];
        };
      };
      mounts = map file files ++ directories;
      mountName = mount: "mount-${builtins.substring 0 16 (builtins.hashString "sha256" mount.path)}";
      live = probe probeHost port scheme livenessPath;
    in
    {
      manifest = {
        apiVersion = "v1";
        kind = "Pod";
        metadata = {
          inherit name;
          namespace = "kube-system";
          labels = {
            component = name;
            tier = "control-plane";
          };
        };
        spec = {
          hostNetwork = true;
          dnsPolicy = "Default";
          automountServiceAccountToken = false;
          priorityClassName = "system-node-critical";
          priority = 2000001000;
          containers = [
            {
              inherit name args;
              image = "nix:0${image}";
              imagePullPolicy = "IfNotPresent";
              securityContext = {
                runAsUser = 0;
                allowPrivilegeEscalation = false;
              };
              startupProbe = live // {
                failureThreshold = 30;
              };
              livenessProbe = live // {
                failureThreshold = 8;
              };
              readinessProbe = probe probeHost port scheme readinessPath;
              volumeMounts = map (mount: {
                name = mountName mount;
                mountPath = mount.path;
                inherit (mount) readOnly;
              }) mounts;
            }
          ];
          volumes = map (mount: {
            name = mountName mount;
            hostPath = {
              inherit (mount) path type;
            };
          }) mounts;
        };
      };
      inherit image;
    };

  etcd = mkPod {
    name = "etcd";
    executable = toString etcdEntrypoint;
    args = [
      "--name=${cfg.nodeName}"
      "--data-dir=${etcdDir}"
      "--listen-client-urls=https://127.0.0.1:2379"
      "--advertise-client-urls=https://127.0.0.1:2379"
      "--listen-peer-urls=https://127.0.0.1:2380"
      "--initial-advertise-peer-urls=https://127.0.0.1:2380"
      "--initial-cluster=${cfg.nodeName}=https://127.0.0.1:2380"
      "--initial-cluster-state=new"
      "--client-cert-auth=true"
      "--trusted-ca-file=${pkiDir}/etcd/ca.crt"
      "--cert-file=${pkiDir}/etcd/server.crt"
      "--key-file=${pkiDir}/etcd/server.key"
      "--peer-client-cert-auth=true"
      "--peer-trusted-ca-file=${pkiDir}/etcd/ca.crt"
      "--peer-cert-file=${pkiDir}/etcd/peer.crt"
      "--peer-key-file=${pkiDir}/etcd/peer.key"
      "--listen-metrics-urls=http://127.0.0.1:2381"
    ];
    files = [ "${pkiDir}/etcd/ca.crt" ] ++ tlsFiles "etcd/server" ++ tlsFiles "etcd/peer";
    directories = [
      {
        path = etcdDir;
        type = "Directory";
        readOnly = false;
      }
      {
        path = statusDir;
        type = "Directory";
        readOnly = true;
      }
    ];
    port = 2381;
    scheme = "HTTP";
    livenessPath = "/livez";
    readinessPath = "/readyz";
  };

  apiserver = mkPod {
    name = "kube-apiserver";
    executable = "${k8s.kube-apiserver}/bin/kube-apiserver";
    args = [
      "--advertise-address=${cfg.nodeAddress}"
      "--bind-address=${cfg.nodeAddress}"
      "--secure-port=6443"
      "--allow-privileged=true"
      "--enable-bootstrap-token-auth=${if cfg.bootstrap.allowWorkerJoin then "true" else "false"}"
      "--authorization-mode=Node,RBAC"
      "--enable-admission-plugins=NodeRestriction"
      "--client-ca-file=${pkiDir}/ca.crt"
      "--tls-cert-file=${pkiDir}/apiserver.crt"
      "--tls-private-key-file=${pkiDir}/apiserver.key"
      "--kubelet-client-certificate=${pkiDir}/apiserver-kubelet-client.crt"
      "--kubelet-client-key=${pkiDir}/apiserver-kubelet-client.key"
      "--kubelet-certificate-authority=${pkiDir}/ca.crt"
      "--kubelet-preferred-address-types=InternalIP,Hostname,ExternalIP"
      "--etcd-servers=https://127.0.0.1:2379"
      "--etcd-cafile=${pkiDir}/etcd/ca.crt"
      "--etcd-certfile=${pkiDir}/apiserver-etcd-client.crt"
      "--etcd-keyfile=${pkiDir}/apiserver-etcd-client.key"
      "--requestheader-client-ca-file=${pkiDir}/front-proxy-ca.crt"
      "--requestheader-allowed-names=front-proxy-client"
      "--requestheader-username-headers=X-Remote-User"
      "--requestheader-group-headers=X-Remote-Group"
      "--requestheader-extra-headers-prefix=X-Remote-Extra-"
      "--proxy-client-cert-file=${pkiDir}/front-proxy-client.crt"
      "--proxy-client-key-file=${pkiDir}/front-proxy-client.key"
      "--service-account-issuer=https://kubernetes.default.svc.${cfg.clusterDomain}"
      "--service-account-key-file=${pkiDir}/sa.pub"
      "--service-account-signing-key-file=${pkiDir}/sa.key"
      "--service-cluster-ip-range=${cfg.serviceCIDR}"
      "--encryption-provider-config=${stateDir}/encryption-config.json"
    ];
    files = [
      "${pkiDir}/ca.crt"
      "${pkiDir}/etcd/ca.crt"
      "${pkiDir}/front-proxy-ca.crt"
      "${pkiDir}/sa.pub"
      "${pkiDir}/sa.key"
      "${stateDir}/encryption-config.json"
    ]
    ++ tlsFiles "apiserver"
    ++ tlsFiles "apiserver-kubelet-client"
    ++ tlsFiles "apiserver-etcd-client"
    ++ tlsFiles "front-proxy-client";
    probeHost = cfg.nodeAddress;
    port = 6443;
    livenessPath = "/livez";
    readinessPath = "/readyz";
  };

  controller = mkPod {
    name = "kube-controller-manager";
    executable = "${k8s.kube-controller-manager}/bin/kube-controller-manager";
    args = [
      "--bind-address=127.0.0.1"
      "--secure-port=10257"
      "--kubeconfig=${stateDir}/controller-manager.conf"
      "--authentication-kubeconfig=${stateDir}/controller-manager.conf"
      "--authorization-kubeconfig=${stateDir}/controller-manager.conf"
      "--client-ca-file=${pkiDir}/ca.crt"
      "--root-ca-file=${pkiDir}/ca.crt"
      "--requestheader-client-ca-file=${pkiDir}/front-proxy-ca.crt"
      "--cluster-signing-cert-file=${pkiDir}/ca.crt"
      "--cluster-signing-key-file=${pkiDir}/ca.key"
      "--service-account-private-key-file=${pkiDir}/sa.key"
      "--use-service-account-credentials=true"
      "--leader-elect=true"
      "--allocate-node-cidrs=true"
      "--cluster-cidr=${cfg.podCIDR}"
      "--service-cluster-ip-range=${cfg.serviceCIDR}"
    ];
    files = [
      "${stateDir}/controller-manager.conf"
      "${pkiDir}/ca.crt"
      "${pkiDir}/ca.key"
      "${pkiDir}/sa.key"
      "${pkiDir}/front-proxy-ca.crt"
    ];
    port = 10257;
  };

  scheduler = mkPod {
    name = "kube-scheduler";
    executable = "${k8s.kube-scheduler}/bin/kube-scheduler";
    args = [
      "--bind-address=127.0.0.1"
      "--secure-port=10259"
      "--kubeconfig=${stateDir}/scheduler.conf"
      "--authentication-kubeconfig=${stateDir}/scheduler.conf"
      "--authorization-kubeconfig=${stateDir}/scheduler.conf"
      "--leader-elect=true"
    ];
    files = [ "${stateDir}/scheduler.conf" ];
    port = 10259;
  };

  pods = [
    etcd
    apiserver
    controller
    scheduler
  ];

  manifests = map (pod: {
    name = "${pod.manifest.metadata.name}.json";
    path = pkgs.writeText "${pod.manifest.metadata.name}.json" (builtins.toJSON pod.manifest);
  }) pods;
in
{
  directory = pkgs.linkFarm "skal-static-pods" manifests;
  images = map (pod: pod.image) pods;
}

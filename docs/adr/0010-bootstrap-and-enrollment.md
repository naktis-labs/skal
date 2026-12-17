# ADR-0010: Automatic, explicit-intent bootstrap and enrollment

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Ordinary use of the module is through NixOS configuration and activation, with systemd units and upstream utilities performing bootstrap and reconciling local prerequisites automatically. No public Skal CLI is required. Internal helpers can initially be small scripts; replace them with Rust binaries if useful without changing the user-facing contract.

Distinguish initialize, join and adopt intent. Initialization creates identity only when explicitly requested and no incompatible existing state is present. Joining requires validated cluster identity, a trusted endpoint and enrollment material. Adoption requires existing identity and datastore metadata to match expectations. Missing state on an already-initialized node is a recovery error, not permission to initialize a new cluster. Repeated activation must be idempotent and interruption-safe.

Use Kubernetes-native kubelet TLS bootstrap and client certificate rotation. Separate worker enrollment from privileged control-plane/etcd enrollment; do not grant worker join credentials control-plane authority. Provide managed or externally provisioned PKI, with separate upstream trust domains (cluster CA, front proxy and etcd where appropriate), distinct node identity and service-account signing keys. Protect cluster-wide CA private keys and shared signing material.

Use kubeadm selectively for certificate and kubeconfig generation, tokens, eligible certificate distribution and renewal. It is not authoritative for configuration, image management, static pods, services, membership or upgrades. Prefer native API/etcd tools or small node-local helpers for operations whose kubeadm phases conflate state and manifests.

The following phase decisions are initial implementation guidance:

- Reuse/adapt init certificate and kubeconfig generation, optionally token creation and encrypted control-plane certificate upload/download. Audit CSR approval RBAC and configuration upload dependencies.
- Replace init etcd/control-plane manifest generation, kubelet start/finalize, addon installation and implicit role labeling. Adapt preflight checks to Nix-backed images and existing hosts; do not rely on registry pulls.
- Reuse/adapt join certificate, kubeconfig and bootstrap wait functionality; replace phase logic that writes static pods, starts kubelet or couples etcd membership to generated manifests. Handle role labels/taints explicitly.
- Review certificate renewal helpers for hardcoded conventional kubeconfig paths or restart assumptions; use compatible output directories or narrow adapters.
- Never invoke kubeadm reset or its remove-etcd-member/cleanup phases implicitly; member removal may also clear local data. Replace destructive phases with explicit, independently authorized operations.
- Replace upgrade phases that generate manifests or mutate the kubelet configuration; review optional kubeadm metadata use rather than maintaining a second desired-state authority.

Audit phase interfaces per supported kubeadm version. The above is a source-level design, not an execution-tested contract.

References: [kubeadm certificate handling](https://kubernetes.io/docs/tasks/administer-cluster/kubeadm/kubeadm-certs/), [kubeadm cert implementation](https://github.com/kubernetes/kubernetes/blob/master/cmd/kubeadm/app/cmd/certs.go), [kubeadm etcd removal](https://github.com/kubernetes/kubernetes/blob/master/cmd/kubeadm/app/cmd/phases/reset/removeetcdmember.go).

## Worker increment

A worker explicitly selects `role = "worker"` and `bootstrap.mode = "join"`.
The operator provisions a short-lived bootstrap-token kubeconfig and the trusted
cluster CA under `/var`; kubelet requests its own client certificate and rotates
it using Kubernetes TLS bootstrap. Initial client and serving certificate
requests require independent administrative verification and approval. Tokens
are not node identities: possession authorizes CSR submission, not approval.
Skal never runs `kubeadm join` or `reset`, and does not automatically adopt or
replace a node's state. A persistent local identity and established marker
separate a retryable partial enrollment from loss of established credentials.

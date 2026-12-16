# ADR-0003: Node services and static pods

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Run kubelet and containerd as native systemd services. Deploy kube-apiserver, kube-controller-manager and kube-scheduler as kubelet-managed static pods; managed etcd may also run as a static pod. Kine is a managed local service or static pod as appropriate to the bootstrap topology; the precise process placement is to be validated.

Static pod definitions and immutable component configuration are generated declaratively from Nix. The module owns these definitions, not kubeadm. The kubelet must be able to start static pods without an available API server or cluster CNI. Use host networking and explicit host mounts where required, with least necessary privileges.

Reuse existing NixOS modules selectively (especially kubelet, containerd and nix-snapshotter), after auditing their options and lifecycle assumptions; do not enable the monolithic Kubernetes module simply to get its components. Where its defaults conflict, use narrow adapters or replacement modules. In particular evaluate kubelet configuration and CNI-directory cleanup behaviour.

Preserve standard filesystem discovery paths when useful; the kubelet static-pod directory is configurable. Generated files may be referenced directly in the Nix store. Do not add a compatibility symlink per file.

**Consequences:** node services can recover the API while it is down; static pod lifecycle must be carefully ordered around persistent credentials, datastore readiness and image availability. Avoid competing writers of watched manifests.

Reference: [Static Pods](https://kubernetes.io/docs/tasks/configure-pod-container/static-pod/).

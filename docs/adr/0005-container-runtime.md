# ADR-0005: Containerd and extensible workload runtimes

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Initially use containerd, with crun as the default OCI runtime and systemd cgroups. CRI-O was considered as the preferred runtime, but nix-snapshotter integrates with containerd; the experimental [nix-storage-plugin](https://github.com/bitbloxhub/nix-storage-plugin) alternative is not mature enough to make CRI-O a baseline dependency. Reconsider CRI-O when a maintained, sufficiently stable integration exists.

Expose additional containerd runtime handlers and standard Kubernetes RuntimeClasses. Support alternative OCI runtimes (runc, youki), gVisor (runsc) and Kata Containers as incremental features. Runtime-specific prerequisites are opt-in. Prefer the standard overlayfs snapshotter for alternative sandboxes unless Nix-backed images are proven compatible with them. Do not require alternative runtimes to support Nix images. For Kata validate the shim, guest kernel/image, hypervisor, KVM and filesystem sharing; for gVisor validate shim and runtime availability. Runwasi and krun are future investigations, not MVP commitments.

Configure registry mirrors and trust using native containerd `hosts.toml` and the registry config directory. Respect Kubernetes imagePullSecrets and kubelet credential providers; make private credential paths runtime-provided. No custom registry protocol or registry service.

**Consequences:** runtime features can be enabled independently per node; publish RuntimeClass objects only when the corresponding handlers are configured and use scheduling constraints for heterogeneous nodes. Validate runtime-specific support separately rather than claiming universal compatibility.

References: [containerd registry hosts](https://github.com/containerd/containerd/blob/main/docs/hosts.md), [Kubernetes RuntimeClass](https://kubernetes.io/docs/concepts/containers/runtime-class/).

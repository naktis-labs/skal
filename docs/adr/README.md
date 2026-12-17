# Architecture decision records

These records consolidate the initial Skal architecture discussion. All records are **Proposed** pending maintainer review; they describe an intended architecture, not implemented features or an established compatibility guarantee. Option names, automation boundaries and version-specific behaviour remain subject to implementation and testing. This is the architecture for the reusable module first, with the dedicated OS layered on it later.

## Index

- [ADR-0001: Project scope and layering](0001-project-scope.md)
- [ADR-0002: Upstream packages and independently selectable versions](0002-packages-and-versions.md)
- [ADR-0003: Node services and static pods](0003-node-process-model.md)
- [ADR-0004: Nix-backed control-plane images and offline startup](0004-nix-image-distribution.md)
- [ADR-0005: Containerd and extensible workload runtimes](0005-container-runtime.md)
- [ADR-0006: Datastore backend independence](0006-datastore-backends.md)
- [ADR-0007: Independent node roles and managed etcd membership](0007-roles-and-membership.md)
- [ADR-0008: Network and endpoint independence](0008-networking-and-endpoints.md)
- [ADR-0009: Declarative configuration and persistent state](0009-configuration-and-state.md)
- [ADR-0010: Automatic, explicit-intent bootstrap and enrollment](0010-bootstrap-and-enrollment.md)
- [ADR-0011: State-aware upgrade and rollback](0011-upgrade-and-rollback.md)
- [ADR-0012: Datastore-native backup and explicit disaster recovery](0012-backup-and-recovery.md)
- [ADR-0013: Non-destructive adoption and k3s migration](0013-existing-cluster-adoption.md)
- [ADR-0014: Provider-agnostic secrets and key lifecycle](0014-credential-and-encryption-lifecycle.md)
- [ADR-0015: Respect host ownership and upstream configuration](0015-host-integration.md)
- [ADR-0016: Upstream observability and health](0016-observability.md)
- [ADR-0017: Integration tests and release acceptance](0017-verification-and-mvp.md)
- [ADR-0018: Durable lifecycle operations and concurrency control](0018-lifecycle-operations.md)
- [ADR-0019: Persistent state schemas and compatibility](0019-persistent-state-compatibility.md)
- [ADR-0020: Preflight validation and operation planning](0020-operation-planning.md)
- [ADR-0021: Release provenance and supply-chain trust](0021-release-provenance.md)
- [ADR-0022: Supported configurations and compatibility guarantees](0022-supported-configurations.md)

## Open implementation questions

- Exact kubeadm phase interfaces, PKI output paths and safe credential renewal/reload strategy for supported versions.
- Exact nix-snapshotter image and GC root lifecycle, including the sandbox image and alternate runtime handlers.
- Managed HA enrollment serialization and identity validation when recovering interrupted operations.
- Encryption key provisioning and rotation in HA; exact defaults for kube-proxy, swap, reservations and enrollment trust.
- Kine packaging, process placement, backend compatibility and watch/restore semantics.
- Supported Kubernetes, NixOS and hardware matrix; definitive Nix module option schema.
- The concrete non-destructive k3s migration procedure after version-specific rehearsal.
- Lifecycle operation record schema, recovery semantics and cluster-wide mutation coordination; state migration compatibility and read-only preflight interfaces.
- Release provenance format and automation; tested configuration matrix and support policy.
- The dedicated OS management API, rollout coordinator and security policy (deliberately deferred).

## Implementation sequence

1. Module skeleton, packages, runtime, Nix images and immutable config.
2. Single-node etcd and static control plane, automatic bootstrap and worker enrollment.
3. HA enrollment, external etcd, role separation, secure configuration, durable lifecycle/state contracts, and upgrade/recovery tests.
4. Production migration rehearsal, tested configuration matrix and documentation; incremental release provenance.
5. Incremental Kine and alternative runtime support; dedicated OS on the validated module.

The proposal intentionally does not commit to release dates, a fixed Skal/Kubernetes version mapping, a proprietary management CLI for the module, or bundled cluster addons.

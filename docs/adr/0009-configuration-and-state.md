# ADR-0009: Declarative configuration and persistent state

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Generate immutable, non-secret configuration and manifests in the Nix store. Prefer direct references to those paths when tools accept them. Expose upstream structured settings and component-specific overrides, rather than wrapping every option in a Skal abstraction.

Follow Kubernetes and runtime directory conventions where practical. Persist mutable secrets and state outside the Nix store:

- `/var/lib/kubernetes/pki` for cluster/control-plane PKI; use other paths under `/var/lib/kubernetes` for credential-bearing kubeconfigs.
- `/var/lib/kubelet`, including native kubelet PKI.
- `/var/lib/etcd` for managed etcd state.
- Standard containerd and CNI state/configuration locations.
- `/etc/kubernetes/manifests` or a directly configured static-pod discovery directory; no credentials in generated static-pod manifests.
- `/var/lib/skal` only for Skal-specific persistent lifecycle metadata.

These are defaults, not mandates for a specific partition layout. Permit external secret locations and explicit state relocation. Respect ownership and permissions of root- and service-readable credentials. Distinguish files that must be mutable or discoverable from configs that can be immutable direct references. No proliferation of conventional-path symlinks.

Use Nix evaluation assertions for configuration-only errors. Use systemd services/oneshots for stateful checks and transitions. NixOS generations do not make those operations transactional.

**Consequences:** restarting or switching a generation must not regenerate identities, erase local state or rewrite third-party files. Secret-bearing configurations are assembled or supplied at runtime, never interpolated into derivations.

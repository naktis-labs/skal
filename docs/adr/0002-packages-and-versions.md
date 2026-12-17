# ADR-0002: Upstream packages and independently selectable versions

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Use versioned upstream Kubernetes component packages from [kubernetes.nix](https://github.com/Zariel/kubernetes.nix) as the initial source, pinned through Nix inputs. Reuse nixpkgs packages where appropriate, and permit overrides rather than hardcoding one package source.

Select one desired Kubernetes package set per node, independently of the Skal release and host OS revision. All managed Kubernetes components converge to that set. Do not expose per-component Kubernetes version selection as a normal configuration feature. During upgrades, the lifecycle logic may temporarily retain components from the previously applied set and select when to replace them according to upstream version-skew constraints; see [ADR-0011](0011-upgrade-and-rollback.md). Different nodes may declare different target package sets during a staged rollout.

Preserve normal Nix package-set overrides for custom builds and targeted patches, provided the resulting packages remain compatible with the intended Kubernetes version. Such overrides are not a supported mechanism for arbitrary mixed-minor desired configurations. Keep kubeadm compatible with the selected bootstrap and upgrade workflow.

Do not publish a compulsory Skal-to-Kubernetes release mapping. This is independence of version selection, not a promise that every historical or future Kubernetes version will work with every Skal revision. Validate observable upstream compatibility constraints and document which combinations have been tested. Where upstream flag or configuration schemas change, support them intentionally instead of silently ignoring options.

Keep OS, Kubernetes, container runtime and datastore package inputs independently selectable, subject to compatibility requirements. Avoid a single OCI image containing the whole distribution; use native Nix closures for its components.

**Consequences:** tests must cover more than one Kubernetes minor, supported upgrade transitions and temporary skew across components and nodes, rather than combinations of independently selected component versions. A new component package version may require changes in configuration adapters, not a new packaging architecture.

Reference: [Kubernetes version skew policy](https://kubernetes.io/releases/version-skew-policy/).

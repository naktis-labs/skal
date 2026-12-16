# ADR-0002: Upstream packages and independently selectable versions

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Use versioned upstream Kubernetes component packages from [kubernetes.nix](https://github.com/Zariel/kubernetes.nix) as the initial source, pinned through Nix inputs. Reuse nixpkgs packages where appropriate, and permit overrides rather than hardcoding one package source.

Select the desired Kubernetes package set independent of the Skal release and host OS revision. Default component versions to the selected set; allow individual components to be overridden (including kubelet) for supported version-skew and staged upgrades. Keep kubeadm compatible with the selected bootstrap workflow.

Do not publish a compulsory Skal-to-Kubernetes release mapping. This is independence of version selection, not a promise that every historical or future Kubernetes version will work with every Skal revision. Validate observable upstream compatibility constraints and document which combinations have been tested. Where upstream flag or configuration schemas change, support them intentionally instead of silently ignoring options.

Keep OS, Kubernetes, container runtime and datastore package inputs independently selectable, subject to compatibility requirements. Avoid a single OCI image containing the whole distribution; use native Nix closures for its components.

**Consequences:** tests must cover more than one Kubernetes minor and mixed versions. A new component package version may require changes in configuration adapters, not a new packaging architecture.

Reference: [Kubernetes version skew policy](https://kubernetes.io/releases/version-skew-policy/).

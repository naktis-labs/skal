# ADR-0004: Nix-backed control-plane images and offline startup

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Use [nix-snapshotter](https://github.com/pdtpartners/nix-snapshotter) with containerd. Build per-component images with its Nix image tooling from the selected packages; retain immutable image references and dependencies in the system closure. The expected image construction uses `resolvedByNix = true` and an entrypoint referencing the actual Nix-built executable; validate the exact image reference and tooling against the pinned nix-snapshotter version.

Nix-backed images are intended for components provided by Skal, not a requirement for application images. Conventional OCI workloads continue to use standard CRI image handling. Worker-only nodes need not run nix-snapshotter unless they consume Skal-provided Nix images.

Realization and transfer of the NixOS closure must precede activation. Once deployed, the control plane must start without fetching images from an OCI registry or contacting a Nix cache. This includes all managed control-plane dependencies and the pod sandbox image. Validate how containerd preloads or resolves the sandbox image for each runtime.

A static pod's RuntimeClass cannot be assumed to resolve before the API is available. Use a bootstrap-capable default runtime and snapshotter on control-plane nodes. Test that ordinary OCI images still work with that snapshotter; do not introduce a custom CRI proxy merely to select an alternative snapshotter for static pods.

Preserve each active image's Nix closure until no running container or supported rollback can reference it. Coordinate the protection of old generations and runtime GC roots with the snapshotter's actual GC behaviour. Workload images otherwise follow kubelet/containerd GC.

**Consequences:** switching generations changes the per-component images without a monolithic distro bundle. Registry-free component startup, garbage collection during upgrades, and conventional OCI compatibility are mandatory integration test scenarios.

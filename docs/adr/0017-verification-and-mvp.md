# ADR-0017: Integration tests and release acceptance

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Use the NixOS VM integration testing framework for real single- and multi-node clusters alongside module evaluation and smaller unit tests. Test relevant component versions and supported platforms; evaluate both minimal and shared-host configurations.

The initial release is intended to satisfy the following acceptance checks; none is marked as completed by this design:

- [ ] Automatic explicit-intent single-node initialization via NixOS module, without a public CLI.
- [ ] A minimal operator-provided CNI and ordinary OCI workload using containerd/crun.
- [ ] Additional worker and control-plane enrollment; managed etcd single-member and HA, external etcd.
- [ ] Failure and retry handling: interrupted bootstrap, duplicate enrollment attempts, loss of a member, missing credentials, role changes, failed datastore access and unsafe downgrade; no accidental reinitialization/deletion.
- [ ] Rebuild and reboot without cluster identity or API resource loss; staged upgrade to a new desired Kubernetes package set, safe temporary component/node skew and compatible rollback.
- [ ] Registry-free control-plane startup from deployed closures including sandbox image, and Nix/containerd GC during component replacement.
- [ ] IPv4 baseline plus IPv6/dual-stack combinations declared supported; separate control-plane, etcd and worker roles.
- [ ] Explicit datastore snapshot/restore with preserved trust and encryption material.
- [ ] Isolated k3s embedded-etcd migration rehearsal, preserving API object identities and validating representative workloads/storage, with verified rollback plan.
- [ ] Standard metrics/health endpoints and actionable diagnostics; no secrets in generated store paths or logged output.

Test API server restarts, static pod replacement, HA loss of one member, cert renewal and temporary skew during supported upgrades, including interrupted convergence, delayed HA prerequisites and retention of still-active component closures. Use upstream Kubernetes conformance testing for supported CNI/configuration combinations when ready; do not claim certification without completing the appropriate process.

Kine backends, gVisor/Kata/alternative runtimes, local API proxy, automated backup timers, coordinated upgrades, CRI-O and appliance OS are incremental work, not prerequisites for a useful first module release. Tests may require dedicated hardware or nested virtualization for sandbox runtimes.

**Consequences:** use migration and fault-injection tests as acceptance gates before moving a real cluster; defer optional features instead of making the initial implementation a full OS management platform.

Reference: [NixOS VM testing framework](https://nixos.org/manual/nixos/stable/#sec-nixos-tests).

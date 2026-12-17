# ADR-0022: Supported configurations and compatibility guarantees

- Status: Proposed
- Date: 2026-12-17

## Context and decision

Skal permits independent selection of host OS, Kubernetes package set, datastore and runtime. This flexibility needs a clear distinction between configurable combinations and combinations which have been validated.

Maintain a published compatibility matrix alongside the release documentation. Identify the tested Skal revision, NixOS/nixpkgs input or supported baseline, architecture, Kubernetes minor and relevant patch versions, supported upgrade transitions and temporary component/node skew, datastore versions and topology, runtime/snapshotter, network family and CNI test coverage. Record relevant feature prerequisites and limitations, including nested virtualization for sandbox runtimes. Update the matrix from actual test results, not from option availability or upstream package names.

Use explicit support categories: tested (the applicable acceptance checks pass for the documented combination), experimental (available but not fully validated), and unsupported (known incompatibility or outside the documented scope). Untested overrides are not automatically incompatible, but carry no tested-support claim. Do not claim production readiness, conformance certification, zero downtime or support for arbitrary future versions without the corresponding evidence. Track upstream support lifecycles and document when a previously tested configuration is no longer maintained.

Enforce known safety-critical incompatibilities using Nix assertions or runtime preflight checks as appropriate. Do not hardcode a compulsory Skal-to-Kubernetes release mapping: valid alternate Kubernetes package sets and compatible Nix package overrides remain permitted, subject to upstream compatibility constraints and the operator's responsibility to validate combinations outside the matrix. Each node declares one desired Kubernetes package set; temporary skew is an upgrade implementation detail, not a configurable steady-state support dimension. See [ADR-0011](0011-upgrade-and-rollback.md). Keep version-sensitive configuration adapters explicit and test their behavior rather than silently dropping unsupported options.

Prioritize the deployable module MVP: the first useful production target is a tested configuration suitable for replacing a minimal k3s embedded-etcd cluster, including worker enrollment, required recovery and migration checks. Expand topology, datastore, network and alternative-runtime coverage incrementally. The future appliance OS will have its own host lifecycle and hardware support matrix; its requirements must not unnecessarily restrict the standalone module.

**Consequences:** make compatibility claims traceable to CI or documented test evidence. Test representative positive combinations, supported upgrade paths, and rejected incompatible configuration; do not promise exhaustive combinatorial coverage. Revisit the matrix on component upgrades. See [ADR-0002](0002-packages-and-versions.md), [ADR-0017](0017-verification-and-mvp.md) and [ADR-0021](0021-release-provenance.md).

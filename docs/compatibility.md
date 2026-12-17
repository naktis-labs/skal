# Compatibility

This prototype is not production-ready. [ADR-0022](adr/0022-supported-configurations.md)
is proposed; this matrix records available evidence, not a release guarantee.

- **Tested:** the applicable acceptance checks passed for the exact documented
  combination and revision, with a traceable result.
- **Experimental:** implemented or configurable but not fully validated for
  the documented combination. An untested override is not necessarily incompatible.
- **Unsupported:** known incompatible or outside the current implementation's scope.

## Current pinned baseline

The following is an **experimental**, configured baseline, not a claim that a VM
run passed. Versions were evaluated from the inputs in `flake.lock` on
`x86_64-linux`, with the Kubernetes overlay and default packages, at Skal
revision `0279baa`. A caller that makes `nixpkgs` follow another input or
overrides packages has a different baseline.

| Dimension | Baseline / status |
| --- | --- |
| Host | NixOS `27.05pre-git`; nixpkgs `0e38b80e89954d74990f056730ca713b6d95cdd6`; x86_64 Linux |
| Virtualization | The VM fixtures require KVM. Nested virtualization inside a sandbox or a hypervisor without nested-virtualization support is not supported and could not be validated for this baseline. |
| Kubernetes | `kubernetes_1_36`, API server version 1.36.4; overlay `8bb3b07b4479562cab0ce3802d648ae0e5b3cd67` |
| Datastore | etcd 3.6.17, one local member |
| Runtime | containerd 2.4.1, crun 1.31, nix-snapshotter 0.3.0 at `8e875fb8eeb28947e2b4c3e7552f511d8d1f405a` |
| Topology | One control plane, optionally joined workers; experimental |
| Network | IPv4; no CNI, DNS or kube-proxy installed by Skal. VM fixtures supply their own bridge CNI. |
| Upgrades and skew | No supported component upgrades, rollback transitions or node skew are established; version changes are rejected for recorded identity. |
| Lifecycle metadata | Operation record schema `1` under `/var/lib/skal/worker-lifecycle`, with the phases `pending`, `running`, `completed`, `failed` and `recovery_required`. The schema is internal and unpublished; a record with an unknown schema version blocks every mutation and reports `recovery_required`. |
| Worker enrollment | **Experimental.** The read-only preflight, the durable operation record and the authenticated observation are covered by the offline check. The preflight is also runnable on its own as `skal-worker-preflight`, and the record through `skal-worker-lifecycle status`. The preflight reports `ready`, `blocked` or `retryable`; only `retryable` is repeated, and the worker unit repeats that attempt while the dependent kubelet waits for it. The multi-node VM fixture that exercises the full join is not a receipt for this revision. |
| Out of scope | HA, external etcd, control-plane join, Kine, IPv6/dual-stack, migration and alternate runtime classes are unsupported by this prototype. |

## Provenance

The committed `flake.lock` pins every build-time input, and the generated
`flake.nix` is verified to be current by the `check-flake-file` check. The
official substituter is `https://skal.cachix.org` with the trusted key
`skal.cachix.org-1:kjD+hV0OT/Jv65DVRVXZ2lyNlhmvLifHxwVly/LXCVw=`; Nix verifies
every downloaded path against that key. See
[the release provenance section](../README.md#release-provenance) for how to
select another trusted cache or to build from source.

A `path:` evaluation carries no revision metadata. CI records the evaluated
commit in the job summary of every run; a local evaluation must record
`git rev-parse HEAD` next to the build output to make the receipt traceable.
A `path:` reference also copies ignored and untracked files, so it must be
evaluated from a clean checkout: a secret in the working tree becomes part of
the flake source.

## Evidence and limits

The workflow in [checks.yml](../.github/workflows/checks.yml) defines evaluation,
bootstrap regression and single-node and multi-node KVM VM jobs. The fixtures
in [single-node.nix](../tests/single-node.nix) and
[multi-node.nix](../tests/multi-node.nix) describe intended integration coverage,
including their test CNI. A workflow definition or fixture is not a successful
run receipt. No matching successful VM receipt was found in the repository for
this revision and pinned baseline, so **no configuration is classified as
tested here**. Record a successful CI run or equivalent receipt, exact revision,
input pins and component versions before promoting a combination. No
conformance, production-readiness or zero-downtime claim is made. Upstream
support lifecycles have not been assessed for this baseline.

The offline check `nix build path:.#checks.x86_64-linux.bootstrap-state` covers
the bootstrap, worker bootstrap, trust, preflight, lifecycle, observation,
enrollment and enrollment retry suites. It is a unit-level receipt for the
node-local helpers only; it exercises no cluster, no API server and no kubelet,
so it is not evidence for the VM integration.

The offline check `nix build path:.#checks.x86_64-linux.worker-bootstrap` renders
the bootstrap unit of the worker and of the control plane from the module and
asserts the recovery policy: the worker enrollment is repeated through the
retry wrapper, the worker unit restarts a transient failure and keeps the
dependent kubelet waiting for it, a permanent failure is not restarted, and the
control plane bootstrap is unchanged. It renders units only; it starts no
systemd unit and therefore is not evidence that the unit behaves as asserted
in a running system.

# ADR-0007: Independent node roles and managed etcd membership

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Model control-plane, etcd and worker as composable roles, not mutually exclusive machine types. Control-plane and datastore nodes receive kubelet/containerd if their selected component deployment needs them. Worker eligibility controls ordinary workload scheduling; define appropriate default taints for dedicated infrastructure nodes and allow overrides.

Treat desired node configuration and actual etcd membership as different state. Membership is consensus-managed mutable data, not something Nix evaluation can replace. On initial bootstrap use an explicit intended topology; later additions must join existing membership. Prefer upstream learner enrollment, verify replication health, then promote, where supported. Serialize mutations so concurrent node activation cannot over-enroll or destabilize a cluster.

Automatic role enrollment is permitted with explicit join intent and credentials. Removal of roles from a configuration, failure to contact a node, or temporary loss of connectivity must not implicitly remove an etcd member. Decommissioning is an explicit operation. Keep membership removal and deletion of node-local data distinct. Never silently force a new cluster.

External datastores are not managed by the etcd enrollment logic. Kine membership is governed by its underlying backend rather than this mechanism.

**Consequences:** HA bootstrap and recovery must be retry-safe, fail closed when identity is ambiguous, and protect quorum. Initial-member metadata that cannot be generated at evaluation time is persisted or derived from the existing cluster under an explicit bootstrap workflow.


## Initial implementation boundary

The first worker increment exposes a combined single-node control-plane role
and a worker-only role. These are currently mutually exclusive implementation
choices, not the eventual composable role model above. Worker joins do not
modify etcd membership; control-plane joins and HA remain future work.

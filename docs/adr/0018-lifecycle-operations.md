# ADR-0018: Durable lifecycle operations and concurrency control

- Status: Proposed
- Date: 2026-12-17

## Context and decision

Automatic activation and future OS management must share the same safety model for operations that change persistent local or cluster state. A systemd unit's exit status alone is not sufficient to determine whether an interrupted operation has changed etcd membership or credentials.

Represent lifecycle operations that span multiple durable steps (initialization, enrollment, member promotion/removal, upgrades, credential rotation and recovery) as explicit, versioned state machines. Persist an operation identifier, kind, target node/cluster identity, non-secret desired configuration fingerprint, phase, last verified observations, timestamps and outcome under /var/lib/skal. Use atomic, durable updates. Keep the active record distinct from bounded historical records; exclude secret values and credential-bearing command output.

Record intent before a side effect and verify the resulting authoritative state before marking its phase complete. Retries must tolerate a crash between a remote mutation and the local record update: for example, query actual etcd membership before retrying enrollment. A record is evidence of progress, not the authority for membership or cluster identity. Distinguish pending, running, completed, failed and recovery-required outcomes; do not treat interruption as proof that no mutation took place. Reconcile only when the target and observed state are unambiguous. Otherwise stop with actionable recovery guidance.

Serialize conflicting operations on one node with a lock held by the executing process. Cluster-wide mutations additionally require coordination with the appropriate authoritative service and protection against stale or concurrent actors. A local lock alone cannot serialize etcd membership changes across machines. Choose and test the cluster-wide coordination mechanism before enabling concurrent HA enrollment; do not make a running Kubernetes API a prerequisite for rebuilding that API. Preserve quorum, and make destructive removal and restore separate explicit operations. Cancellation or a timed-out client does not imply rollback.

Initial helpers may remain scripts and systemd services. Provide a documented local status representation and diagnostics independent of an API server; a future Skal OS may expose the same operation records via an authenticated management API. Do not introduce a fleet daemon or require skalctl in the reusable module.

**Consequences:** test interrupted and repeated operations, simultaneous activation, stale observations and lost responses before permitting HA mutations. Apply the operation model incrementally to worker enrollment and HA; simple stateless service restarts need not create lifecycle records. See [ADR-0007](0007-roles-and-membership.md), [ADR-0010](0010-bootstrap-and-enrollment.md) and [ADR-0019](0019-persistent-state-compatibility.md).

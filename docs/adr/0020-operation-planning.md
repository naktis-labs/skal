# ADR-0020: Preflight validation and operation planning

- Status: Proposed
- Date: 2026-12-17

## Context and decision

Nix evaluation can reject contradictory desired configuration, but it cannot establish the state of a running cluster, available credentials or quorum. Stateful changes need a separate validation step before mutation.

Separate configuration assertions, read-only runtime inspection and mutation. Derive a plan from the desired configuration, realized artifacts, target operation and observed local/cluster state. For supported operations report the target identity, current and desired versions/roles, necessary transitions, affected services, prerequisites, availability or quorum implications, and any blocking or unknown conditions. Plans must not contain secret material. Provide a documented machine-readable outcome as well as actionable human-readable diagnostics; the interface can initially be internal helpers invoked through systemd or ordinary NixOS tooling.

For enrollment, validate identity, endpoint trust, authorization, compatible role and existing state. For upgrades, check version skew, supported transition order, datastore and metadata compatibility, image realization and prerequisites for continuing or recovering. For restore/adoption, verify source identity and available recovery artifacts and prevent concurrent writers. Distinguish a fresh bootstrap, ordinary restart and recovery from an established cluster; an unavailable API must not prevent a safe local restart of its static control plane.

Preflight must not perform persistent or remote mutations (including generating identities, approving membership, draining nodes or uploading credentials). Explicitly report checks that cannot be performed without a functional API. A plan is an observation at a point in time, not an authorization or guarantee: revalidate relevant conditions under the mutation's coordination mechanism and before each irreversible or quorum-sensitive step. Do not proceed when a required condition is unknown. A failed operation must preserve evidence of actual changes for recovery under [ADR-0018](0018-lifecycle-operations.md).

Run the necessary checks automatically on NixOS activation; provide a way to invoke the same validation separately when planning maintenance. The operator or deployment system coordinates host rollout and drain decisions. A future Skal OS can aggregate node-local plans into cluster-wide operations without changing the module's contract.

**Consequences:** tests must distinguish plan-only execution from application and cover failed prerequisites, changes between planning and execution, unavailable API/datastore, and legitimate offline control-plane recovery. The enrollment plan reports one of three outcomes: `ready`, `blocked` or `retryable`. Only a `retryable` outcome, an API server that cannot be reached or cannot answer, may be repeated; every other outcome is permanent and fails closed. The distinction is part of the contract, because a repeated plan changes no evidence. Full fleet planning and unattended upgrades remain deferred. See [ADR-0011](0011-upgrade-and-rollback.md).

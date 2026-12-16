# ADR-0011: State-aware upgrade and rollback

- Status: Proposed
- Date: 2026-12-16

## Context and decision

NixOS generations deploy local desired configuration and immutable components. They do not coordinate cluster-wide version transitions, roll back API storage, or undo persistent state changes.

Support per-component version selection and enforce upstream version-skew policy for the endpoints a component can actually reach. Follow the upstream upgrade sequence: datastore if needed, API servers, controllers/schedulers, then kubelets and kube-proxy. Coordinate availability, quorum and node drain between hosts. Do not skip unsupported minor versions.

The module is responsible for node-local checks and transitions; the operator or existing deployment tools coordinate rollout. Do not implicitly drain workloads, override disruption budgets or remove datastore members. Optional coordination belongs to a later OS-management layer.

Guard known incompatible transitions before replacing affected component configuration where feasible. Persist sufficient information to distinguish last applied component state from the target generation; a failed NixOS activation is not a transactional rollback. Document recovery of interrupted activation. Upgrade checks must account for legitimate bootstrap and recovery cases.

OS rollback and compatible component rollback use NixOS generations. Datastore downgrade or restore, PKI renewal, service-account keys and at-rest encryption are separate operations. Never restore a datastore snapshot or delete state as a side effect of generation rollback. Application resource changes remain under GitOps or explicit recovery.

**Consequences:** full unattended multi-node upgrades are not a module MVP feature. Unsupported downgrade attempts fail safely with guidance; operational procedures must explain how to roll forward or recover.

References: [Kubernetes cluster upgrades](https://kubernetes.io/docs/tasks/administer-cluster/cluster-upgrade/), [etcd downgrade guidance](https://etcd.io/docs/v3.6/downgrades/).

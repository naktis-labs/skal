# ADR-0012: Datastore-native backup and explicit disaster recovery

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Use upstream backend-native consistent backup tools: etcd snapshots, SQLite online backups, and appropriate native PostgreSQL/MySQL backup mechanisms. External backend backup policy is owned by its operator. Optional local systemd backup timers and retention for managed datastores may be added after correctness; integrate with established remote backup tools rather than providing a proprietary remote-storage system.

A recoverable cluster requires datastore state plus trusted CA/key material, service-account signing material, encryption keys or reachable KMS, and the declarative configuration with dependency locks. Protect backups as secrets, encrypt them as appropriate and verify restorability. Retain the versions needed to restore and read the data.

Restoration is explicit and independent of normal activation and generation rollback. For etcd use the upstream snapshot restore procedure appropriate to the version, including revision bumping and compaction for Kubernetes watch-cache consistency where supported. Restore all intended members from consistent data into new directories; retain original state until recovery is validated. Prevent old and restored instances from competing for the same cluster identity or clients.

For Kine follow backend-specific recovery and test API resource visibility and watch semantics; do not assume etcd snapshot tooling is valid for SQL.

**Scope:** infrastructure/cluster recovery, not application-aware database protection, persistent volume backups, object replication or off-site orchestration. Those are independent concerns.

References: [etcd recovery](https://etcd.io/docs/v3.6/op-guide/recovery/), [Kubernetes etcd operations](https://kubernetes.io/docs/tasks/administer-cluster/configure-upgrade-etcd/).

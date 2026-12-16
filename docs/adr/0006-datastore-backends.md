# ADR-0006: Datastore backend independence

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Support managed etcd (single-member or HA) and externally managed etcd. Preserve a clear distinction between the API-facing etcd-compatible endpoint and lifecycle ownership of its backing store.

Design for [Kine](https://github.com/k3s-io/kine) as an additional etcd-compatible endpoint backed by SQLite, PostgreSQL or MySQL. SQLite is local single-instance persistence; HA is conditional on the capabilities and configuration of the SQL backend and Kine version. Do not present SQLite as a distributed consensus cluster.

Managed local storage lives under persistent state directories. External etcd and SQL databases retain their own membership, upgrades, credentials and recovery procedures. Validate compatibility between the selected Kubernetes API server, etcd/Kine version and backend.

No implicit conversion between datastore types or backends. Migration/adoption is an explicit, tested operation. Keep datastore package and schema lifecycle separate from NixOS and Kubernetes version changes.

**Consequences:** ship etcd first; add Kine backends incrementally without forcing a datastore rewrite or changing the control-plane architecture. Never instantiate a replacement empty datastore just because an expected external or existing store is unavailable.

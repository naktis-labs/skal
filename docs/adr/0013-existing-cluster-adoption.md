# ADR-0013: Non-destructive adoption and k3s migration

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Provide an explicit path to adopt an existing Kubernetes cluster rather than assuming every installation is greenfield. Initial migration target is k3s with embedded etcd. Do not claim compatibility solely because both expose Kubernetes APIs.

Preserve cluster datastore data and identities: CA and service account keys; issuer, audiences and encryption configuration; service/pod CIDRs; API endpoint identity; API resource UIDs and persistent volume references; relevant node identity and runtime/CNI expectations. Inventory third-party dependencies on k3s-specific controllers, paths, flags and packaging. k3s certificate, token and datastore formats require version-specific validation before extracting or importing.

Rehearse the full transition using an isolated copy with equivalent versions. Validate that the selected upstream Kubernetes and etcd versions can read the source data. Obtain verified recoverable backups and preserve original k3s persistent directories. Initial cutover is explicit and offline: stop source components from writing, restore/import into independently managed state, verify certificates and datastore contents, start the target and validate workloads. Never run two writers against overlapping data with incompatible configurations. Do not invoke the k3s uninstaller as part of adoption.

Plan rollback of datastore/cluster identity separately from NixOS generations. Document that writes after cutover can make a return to the original snapshot lossy; do not automate that rollback. Persistent application data requires an independent protection plan.

**Consequences:** migration is a release acceptance test, initially with an intentionally minimal k3s configuration and a representative CNI/storage workload. Do not advertise a live in-place cutover or zero downtime until actually tested.

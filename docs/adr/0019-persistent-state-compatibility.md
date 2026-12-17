# ADR-0019: Persistent state schemas and compatibility

- Status: Proposed
- Date: 2026-12-17

## Context and decision

NixOS generations make executable and declarative configuration changes reversible. They do not automatically reverse changes to Skal metadata, credentials, etcd data, containerd state or Kubernetes API objects.

Define a versioned schema for Skal-owned persistent metadata under /var/lib/skal. Distinguish metadata schema version, node and cluster identity, last verified applied component versions/configuration, and in-progress operation records. Do not infer the on-disk schema or applied state from the active system generation or the Skal release number. Keep mutable credentials outside this metadata and preserve standard upstream state directories as described in [ADR-0009](0009-configuration-and-state.md).

Maintain explicit read/write compatibility rules for each metadata schema. Prefer additive changes and tolerate unknown fields only when doing so cannot bypass a safety invariant. An unknown or unsupported schema must block mutating operations and produce a diagnostic; missing or inconsistent metadata on an established node must enter recovery rather than initialize a new cluster. Existing data may be imported into the new schema only after verifying identity and authoritative state through an intentional, tested migration.

Perform schema migrations under the lifecycle operation lock. Validate inputs and compatibility before mutation, preserve a recoverable copy of previous metadata, and publish the new state atomically. Treat storage-format changes and key rotations as their own operations with independent compatibility rules. Never assume that reversing a metadata migration downgrades a datastore or restores credentials. If an older generation cannot safely read current state, it must refuse activation of incompatible managed components rather than erase or reinterpret their state. Document the supported recovery or roll-forward procedure.

Track active Nix closures and component versions sufficiently to support safe replacement and permitted rollback, including coordination with image GC as specified in [ADR-0004](0004-nix-image-distribution.md). Validate compatibility against actual upstream datastore/runtime state and version-skew requirements; a metadata field is not proof of upstream compatibility.

**Consequences:** each state schema change needs migration and interrupted-migration tests, including attempting to activate an older generation. Keep the schema small and internal to the reusable module; publish its compatibility behavior without promising a stable external file API until needed. See [ADR-0011](0011-upgrade-and-rollback.md) and [ADR-0018](0018-lifecycle-operations.md).

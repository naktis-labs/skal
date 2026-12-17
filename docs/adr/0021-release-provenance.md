# ADR-0021: Release provenance and supply-chain trust

- Status: Proposed
- Date: 2026-12-17

## Context and decision

Skal is composed of independently selectable Nix packages, generated configuration and Nix-backed component images. Its release provenance must describe the actual artifacts and inputs, without requiring one monolithic Kubernetes distribution image or a fixed Skal-to-Kubernetes version mapping.

Commit flake.lock and generated flake.nix with their input declarations. Pin build-time inputs and establish the source identity used by CI. When using path-based flake evaluation for SHA-256 Git repositories, build from a clean checkout of the intended revision and record the commit explicitly; a path reference alone does not provide equivalent Git-aware filtering or revision metadata. Do not include untracked secrets or publish secret-bearing derivations.

Use Nix's normal store verification and trusted binary-cache signatures. Document the official substituter and public key, and how to select alternative trusted caches or build from source. Keep cache publication credentials restricted to trusted release or main-branch workflows; untrusted pull request builds must have no publication authority. Prefer short-lived, narrowly scoped publishing credentials where supported. Pin CI actions and review dependency and trust-root updates.

For published releases, record a machine-readable build manifest that identifies the Skal source revision, lockfile, tested platform, resolved component versions, relevant derivation/output or closure identifiers, and published image or artifact digests where applicable. Bind build provenance to the exact published outputs using signed attestations or equivalent verifiable release metadata when supported by the publishing infrastructure. Cache signatures authenticate trusted cache outputs; they do not by themselves establish source revision or builder provenance. Document verification before deployment, trust-root rotation, and revocation of compromised publication credentials.

Apply the same trust boundary to optional OCI releases and future Skal OS images; do not require operators deploying via ordinary NixOS builds to use a proprietary verifier. Operator-selected package overrides remain possible and must be recorded as such; they do not inherit official release validation. SBOMs and automated vulnerability reporting are incremental improvements where tooling can represent the actual Nix closures.

**Consequences:** provenance publication is incremental and must be verifiable before it is advertised as supported. Initial requirements are locked inputs, trusted-cache separation and CI traceability; release attestations and manifests can follow without blocking the deployable module MVP. See [ADR-0002](0002-packages-and-versions.md) and [ADR-0022](0022-supported-configurations.md).

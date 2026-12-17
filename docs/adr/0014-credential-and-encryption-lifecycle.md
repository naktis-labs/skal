# ADR-0014: Provider-agnostic secrets and key lifecycle

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Consume runtime filesystem paths for externally provisioned credentials. Permit sops-nix, agenix, suitable systemd credential delivery, or other provisioning without mandating any one system. Check that the selected delivery mechanism is actually accessible to each consuming static pod or service; per-unit credential paths are not automatically visible inside a pod.

Use Kubernetes-native EncryptionConfiguration. Proposed modes are internally managed encryption, externally supplied configuration (including KMS v2 where supported), and disabled encryption. Prefer managed encryption for new clusters (candidate provider: secretbox), subject to safe generation, distribution and verification of common keys across HA control planes. Preserve the existing configuration and encryption keys when adopting a cluster. Until consistent shared key provisioning is implemented, require explicitly supplied keys/configuration for HA encryption rather than generating incompatible per-node keys.

Renew kubelet credentials through native rotation. For managed control-plane certificates, schedule checks and renewal using appropriate upstream helpers; make renewed credentials visible to/reload affected components safely. Externally managed identities are never overwritten by Skal. CA and service-account signing rotation, and encryption key rotation/re-encryption, are explicit independent workflows; do not discard old decrypt/verify material until it is no longer needed, including for required backups.

Bootstrap secrets must be available before the Kubernetes API is running. A Kubernetes-hosted secret operator or in-cluster KMS cannot be the sole provider of credentials on which its own cluster startup depends. Avoid custom secret stores and never put secret values in Nix derivations, logs or public repository files.

References: [Kubernetes encryption at rest](https://kubernetes.io/docs/tasks/administer-cluster/encrypt-data/), [KMS provider](https://kubernetes.io/docs/tasks/administer-cluster/kms-provider/), [kubelet certificate rotation](https://kubernetes.io/docs/tasks/tls/certificate-rotation/).

## Worker bootstrap material

Provision the bootstrap kubeconfig and CA through an authenticated out-of-band
channel, not Nix evaluation or the store. A short-lived token permits CSR
submission; it is not proof of node identity. Administrators verify each CSR
and approve it separately, including serving CSRs. Remove the bootstrap token
and provisioned kubeconfig after client enrollment; protect the persistent
kubelet private key and back it up or explicitly re-enroll after loss. Token
expiry does not renew or revoke issued client certificates. Native client
certificate rotation depends on the control plane's CSR approver, CA validity,
and uninterrupted connectivity; serving renewal requires further approval.

# ADR-0001: Project scope and layering

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Skal is an upstream Kubernetes distribution implemented as a standalone NixOS module. The dedicated Skal OS will consume that same module and add an appliance-oriented host lifecycle and management interface.

Kuberaid is a separate Kubernetes controller; it has no dependency on Skal. A downstream Kuberaid OS may combine Skal OS and the controller. Neither the module nor Skal OS will require Kuberaid.

The standalone module must coexist with ordinary NixOS configurations. Its public interface is the NixOS module system and ordinary NixOS deployment commands, not a bespoke CLI. A future OS may introduce `skalctl` when its management interface actually requires one.

Use upstream Kubernetes APIs, binaries and conventions. Do not fork Kubernetes or bundle a second cluster management platform. No mandatory CNI, ingress, DNS, storage, policy or monitoring addon; cluster operators provision the addons they need. The distribution is not an addon lifecycle manager.

**Consequences:** maintain one implementation of the node stack; postpone the appliance-specific API and policies. A cluster with no CNI is a valid bootstrapped control plane but is not expected to schedule functioning networked workloads. Installation documentation must distinguish those states.

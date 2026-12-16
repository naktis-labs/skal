# ADR-0008: Network and endpoint independence

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Support IPv4-only, IPv6-only and both dual-stack orderings. Declare service and pod CIDRs explicitly where needed, preserve their order, and support explicit advertised/listen addresses and node IPs consistent with upstream version-specific capabilities.

NixOS owns host interfaces, routing, firewall and DNS. Cluster operators own CNI and cluster DNS addons. Expose upstream kubelet and control-plane networking parameters. kube-proxy is optional; the proposed default is disabled for an addon-independent distribution (review this default in the first usability test). Do not require a particular CNI backend.

Separate local control-plane connectivity, stable cluster/join endpoint and external administrator endpoint. A stable externally configured load balancer or a single-node endpoint is sufficient initially. Supply explicit endpoint and CA trust configuration; certificates must match advertised names and addresses.

Consider an optional node-local, KubePrism-like API proxy later. It must use independently available upstream discovery and health checks, not require a functional Kubernetes API or CNI to start. Local control components may use a local endpoint when topology permits; any endpoint capable of reaching multiple API versions must be accounted for in version-skew checks.

**Consequences:** external HA endpoints, dual-stack and network-policy requirements are not hidden by convenience defaults. Network and CNI compatibility tests are necessary; the module must not clobber the host's network configuration.

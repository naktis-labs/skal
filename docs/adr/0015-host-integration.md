# ADR-0015: Respect host ownership and upstream configuration

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Require cgroup v2 for the initial supported host baseline; use systemd cgroups for the kubelet and container runtime. Configure necessary kernel modules and sysctls through existing NixOS options, with role- and runtime-specific settings. Validate compatibility without assuming ownership of the kernel, disks, network, DNS or other services.

The module must not unconditionally disable SSH, firewall, swap, or ordinary services; nor enable system-wide automatic upgrades. Any appliance-only policy belongs to Skal OS. Use native kubelet resource accounting, system/kube reservations, eviction thresholds, and pod limit configuration. Exact quantitative defaults need measurement and can be overridden.

Proposed swap default: allow host swap while using upstream NoSwap policy for pods (failSwapOn false and memorySwap.swapBehavior NoSwap where supported by selected kubelet); allow explicit LimitedSwap or stricter policies. Check version-specific configuration support and ensure critical system services receive appropriate resource protection. Do not disable host swap on shared machines.

Expose upstream configuration structures and argument extensions through native Nix module options; use defaults that can be overridden without replacing whole components. Assert contradictory role and component settings, and document settings that require coordinated cluster-wide changes.

**Consequences:** shared hosts can remain general-purpose NixOS hosts. The opinionated dedicated OS can layer on security and management policy without making the reusable module invasive.

References: [Kubernetes container runtimes](https://kubernetes.io/docs/setup/production-environment/container-runtimes/), [Linux swap behavior](https://kubernetes.io/docs/reference/node/swap-behavior/), [resource reservations](https://kubernetes.io/docs/tasks/administer-cluster/reserve-compute-resources/).

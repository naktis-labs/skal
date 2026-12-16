# ADR-0016: Upstream observability and health

- Status: Proposed
- Date: 2026-12-16

## Context and decision

Use standard systemd/journald diagnostics for host services and the kubelet's normal static-pod log path/CRI diagnostics. Configure upstream readiness/liveness/startup probes as appropriate for component versions. Expose the upstream metrics endpoints and Kubernetes API readiness/liveness semantics with appropriate authentication and network restrictions.

Operators can use ordinary kubectl, crictl, etcdctl, systemctl and journalctl without a Skal daemon. Provide troubleshooting documentation for distinguishing unrealized images, missing credentials, datastore health, runtime failure, bootstrap failure and API readiness. Avoid logging secret-bearing configs or tokens.

No bundled Prometheus, metrics-server, log shipping system or custom health API is required. Integrating an existing monitoring stack is an operator concern.

**Consequences:** node-local diagnostics work without Kubernetes; API-level monitoring becomes available when the API is functional. The dedicated OS may expose these via its future management API without altering the underlying observability contract.

Reference: [Kubernetes API health endpoints](https://kubernetes.io/docs/reference/using-api/health-checks/).

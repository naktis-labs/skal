# skal
A declarative Kubernetes distribution built on NixOS, available as a NixOS module or a purpose-built operating system.

## Design

See the [architecture decision records](docs/adr/README.md) for the proposed architecture and implementation scope.

## Experimental single-node module

**Development prototype. Do not enable on an existing Kubernetes node or a production cluster.**
The first implementation targets a fresh, combined control-plane/etcd/worker node on NixOS,
with Kubernetes 1.36, etcd 3.6, containerd, crun and nix-snapshotter.
The implementation is intentionally not an adoption, join, upgrade or disaster recovery tool.

The flake exports `nixosModules.default` (with the kubernetes.nix overlay)
and `nixosModules.skalBare` (for callers who provide their own component package set).
Both exports supply a pinned upstream nix-snapshotter recipe and its globset
dependency, avoiding the missing dependency and import-from-derivation in the
initial nixpkgs nix-snapshotter package.
For an existing NixOS flake, add the input and import its module:

```nix
# flake.nix inputs
skal = {
  url = "github:naktis-labs/skal";
  inputs.nixpkgs.follows = "nixpkgs";
};
```

```nix
# In the experimental node configuration
{ inputs, pkgs, ... }:
{
  imports = [ inputs.skal.nixosModules.default ];

  services.skal = {
    enable = true;
    bootstrap.mode = "initialize";
    nodeAddress = "192.168.1.10"; # An IPv4 address already configured on this host.
    kubernetes.packageSet = pkgs.kubernetes_1_36;
  };
}
```

Use ordinary NixOS deployment commands to activate the configuration.
The module leaves the firewall, host DNS, swap devices and ordinary host services
under the operator's control. It does not install CNI, DNS, kube-proxy or other
addons. Supply a compatible CNI separately; the API can start before CNI is
installed, but the node will not be Ready for networked workloads. Only expose
the API port to the networks that need it.

After bootstrap:

```sh
sudo kubectl --kubeconfig=/var/lib/kubernetes/admin.conf get nodes
sudo kubectl --kubeconfig=/var/lib/kubernetes/admin.conf get pods -A
sudo journalctl -u skal-bootstrap -u skal-ready -u kubelet -u containerd -u nix-snapshotter
```

Control-plane pods are Nix-backed images, and the sandbox image is built from
upstream pause source and preloaded into the local containerd image store.
Kubeadm is only used for local certificate and kubeconfig generation.
Credentials and the encryption-at-rest key are generated at runtime under
`/var/lib/kubernetes`, not in the Nix store. etcd data lives under
`/var/lib/etcd`. The kubelet's own state is under `/var/lib/kubelet`.
Cluster identity, versions and datastore presence are checked before boot;
etcd container startup also rejects loss of an established database.

### Graceful node shutdown

Enabled by default. Skal configures kubelet's native graceful node shutdown
manager and systemd-logind's shutdown delay budget declaratively. Ordinary
pods receive the first 30 seconds; critical pods (including control-plane
static pods) receive the final 30 seconds. The host inhibitor allows five
additional seconds for bookkeeping.

```nix
services.skal.shutdown = {
  enable = true;
  gracePeriodSeconds = 60;
  criticalPodsGracePeriodSeconds = 30;
};
```

These are maximum phase budgets, not fixed sleeps. Use normal logind-mediated
reboot or poweroff; forced shutdown, sudden power loss and direct shutdown
target activation bypass this guarantee. A host override of logind's
`InhibitDelayMaxSec` must leave sufficient time for the configured budget.
Graceful shutdown terminates ordinary pods; use controllers such as Deployments
or StatefulSets for workload recovery. This is not a cluster-wide drain or
a guarantee of strict ordering within the critical-pod phase.

### Flake architecture

Skal uses flake-parts with the dendritic pattern. All Nix files in
`modules/` are flake-parts modules, recursively discovered by import-tree.
Features declare their own inputs with `flake-file.inputs` and contribute
NixOS aspects via `flake.modules.nixos`. The existing `nixosModules` exports
are compatibility aliases. Nix helper functions and runtime scripts live
in `lib/skal/`, and NixOS VM fixtures live in `tests/`.

The root `flake.nix` is generated, not the source of truth. After modifying
input declarations, regenerate it and update the lock:

```sh
nix run 'path:.#write-flake'
nix flake lock path:.
nix build -L 'path:.#checks.x86_64-linux.check-flake-file'
```

For a new input that is not yet in the generated flake, first run the
generator without referencing that input in any eagerly evaluated module
imports. Commit the generated flake and lock alongside the declarations.

### Run the checks

On an x86_64 Linux development host with Nix flakes enabled and KVM available:

```sh
nix flake lock path:.
nix flake check --no-build --show-trace --option allow-import-from-derivation false path:.
nix build -L 'path:.#checks.x86_64-linux.bootstrap-state'
nix build -L 'path:.#checks.x86_64-linux.single-node'
nix build -L 'path:.#checks.x86_64-linux.multi-node'
```

The explicit `path:` flake reference also works in SHA-256 Git checkouts where
Nix's Git fetcher cannot open the repository. It includes ignored and untracked
files, so use a clean checkout without local secrets.
CI evaluates the flake and VM derivation without IFD, checks that the generated
flake is current, and runs bootstrap regression tests before the KVM integration build.
CI jobs substitute from `https://skal.cachix.org`; trusted pushes to main
can publish build results there if `CACHIX_AUTH_TOKEN` is configured as a
repository Actions secret. Pull requests never receive that write token.

The flake-parts modules pin upstream input revisions; flake-file renders those pins into `flake.nix`.
The lockfile needs to be generated on a Nix-capable host.
The state-machine tests also run without Nix using Python, Bash, jq, OpenSSL and
standard GNU/Linux utilities:

```sh
python3 tests/test-bootstrap.py lib/skal/bootstrap.sh
```

The VM test requires restricted networking, supplies its own bridge CNI and
local ordinary OCI workload image, verifies encrypted secrets and runs
`kubectl exec`. It checks a durable application SIGTERM marker, verifies that
API resource identity and key material survive a reboot, and checks that the
Deployment workload becomes executable again. The mocked bootstrap tests cover interrupted generation and
non-destructive rejection of existing or incomplete state.

### Release provenance

The committed `flake.lock` and the generated `flake.nix` pin every build-time
input: `nixpkgs`, `kubernetes.nix`, `nix-snapshotter`, `flake-parts`,
`import-tree`, `flake-file` and `globset`. The lock file is the input
declaration of record; the generated `flake.nix` is verified to be current by
the `check-flake-file` check.

The official binary cache is:

| | |
| --- | --- |
| Substituter | `https://skal.cachix.org` |
| Trusted key | `skal.cachix.org-1:kjD+hV0OT/Jv65DVRVXZ2lyNlhmvLifHxwVly/LXCVw=` |

Nix verifies every path it downloads against the trusted key, so the key is
what makes a cache trusted, not the URL. Configure it as an extra
substituter and keep the upstream defaults:

```sh
nix build --extra-substituters https://skal.cachix.org \
  --extra-trusted-public-keys 'skal.cachix.org-1:kjD+hV0OT/Jv65DVRVXZ2lyNlhmvLifHxwVly/LXCVw=' \
  'path:.#checks.x86_64-linux.bootstrap-state'
```

Selecting a different trusted cache is the same operation: add it with
`--extra-substituters` and its own key with `--extra-trusted-public-keys`, and
only for a cache whose key you trust. Building from source needs no cache:
without the Skal substituter Nix builds the outputs locally and substitutes
only the upstream inputs. To force that while the Skal cache is configured,
override the substituter list:

```sh
nix build --option substituters 'https://cache.nixos.org' \
  'path:.#checks.x86_64-linux.bootstrap-state'
```

The source identity of a build is the Git commit it was evaluated from. A
`path:` reference carries no revision metadata, so record the commit next to
the build output:

```sh
git rev-parse HEAD
```

CI records the evaluated revision in the job summary of every run. A `path:`
reference copies the whole working tree, including ignored and untracked
files, so evaluate a clean checkout: a token, a kubeconfig or any other
secret in the tree becomes part of the flake source. Skal declares no
secret-bearing derivation, and provisioned credentials never belong in the
repository.

### Known limitations

- Initial implementation only: one IPv4 control plane and joined workers; no
  external etcd, HA, control-plane join, Kine, IPv6/dual-stack, migration,
  runtime classes or coordinated upgrades.
- The module rejects changes to the recorded cluster identity or selected
  Kubernetes/etcd version. Automatic certificate renewal for the control
  plane and the kubelet's serving certificate, key rotation, backups and
  explicit restore/decommission workflows are not implemented.
- On the first node, kubeadm provisions an initial kubelet client identity;
  native client rotation is configured. Workers use TLS bootstrap with manual
  initial client and serving CSR approval.
- nix-snapshotter's image service can resolve Nix image references, and the
  default snapshotter also handles conventional OCI images. Workload-level
  restriction of Nix image references is not implemented; do not treat this
  prototype as a hardened multi-tenant host.
- See the [compatibility matrix](docs/compatibility.md) for pinned component
  versions and the limits of available test evidence. Existing persistent
  state is never intentionally reinitialized by the module. Recovery from
  interrupted transitions still requires operator review.

## Experimental worker enrollment

This increment is intended for a fresh machine, not migration from k3s or
adoption of an existing Kubernetes node. On the existing Skal control plane,
set `services.skal.bootstrap.allowWorkerJoin = true;` and activate the new
configuration. It enables bootstrap-token authentication and grants token
identities permission to submit CSRs, not automatic initial approval. The
worker-bootstrap ClusterRoleBinding is applied only once per cluster, tracked
by `/var/lib/kubernetes/status/worker-bootstrap-enabled`; setting the option
again does not recreate a revoked or missing binding. Setting the option to
false disables bootstrap-token authentication but does not delete the binding.
Changing the option changes the API server static-pod manifest and causes an
API server restart; plan for temporary API unavailability.

To re-enable enrollment after revocation or a restore, first verify cluster
identity, restored state, the existing binding and your intended access policy.
Set the option true and activate it, allowing the API server to restart if its
manifest changes. If `skal:worker-bootstrap-requests` is absent, explicitly
recreate the ClusterRoleBinding with role `system:node-bootstrapper` and group
`system:bootstrappers` using trusted administrative credentials and reviewed
RBAC configuration. Do not remove the marker to force reapplication. Verify
the binding and token authentication before issuing a short-lived token;
inspect and approve CSRs as described below. Restoring a marker without the
binding will not automatically restore enrollment permissions.

On a fresh worker configure:

```nix
services.skal = {
  enable = true;
  role = "worker";
  bootstrap.mode = "join";
  nodeAddress = "192.0.2.11";
  bootstrap.kubeconfigFile = "/var/lib/skal/bootstrap.conf";
  bootstrap.clientCAFile = "/var/lib/skal/ca.crt";
};
```

Provision both files via a trusted out-of-band secret-delivery system before
starting `skal-bootstrap.service`. The kubeconfig must be owned by root, mode
`0600`, contain a token and an HTTPS endpoint with the cluster CA embedded,
and the embedded CA must match the separately provisioned CA. The endpoint
must match a subject alternative name in the API server certificate. Neither
file's contents belong in Nix configuration or the Nix store. The bootstrap
kubeconfig path itself is recorded in worker identity: changing
`bootstrap.kubeconfigFile` on an established worker is rejected and requires
explicit recovery, even after the credential file has been removed. Restrict access
to the API and kubelet ports; configure a suitable multi-node CNI and routing
on every node. Skal does not install a CNI, DNS, or kube-proxy.

### Enrollment preflight and lifecycle record

Enrollment runs in three stages, and each stage is observable.

1. **Read-only preflight.** `skal-bootstrap.service` first inspects the
   existing local state, the bootstrap kubeconfig, the embedded CA, the API
   server version and the token's authorization to submit CSRs. It changes
   nothing on disk and contacts the API server only with read requests. A
   failed check stops enrollment before any persistent state is created and
   reports the reason, for example `bootstrap CA does not match provisioned
   CA` or `bootstrap token lacks required CSR authorization`. Checks that
   cannot be performed, such as whether the node name is already taken, are
   reported as unknown rather than as success. The plan is made while the
   node lock is held, so a concurrent enrollment cannot interleave between
   the plan and the recorded intent. The same validation runs on demand as
   `skal-worker-preflight`, outside activation, for maintenance planning.
   The plan reports one of three outcomes: `ready`, `blocked` or `retryable`.
   A `retryable` outcome means the control plane could not be reached or
   could not answer: the endpoint, the trust material and the token were not
   at fault, and the enrollment may be repeated without operator action. Every
   other outcome blocks the enrollment and fails closed.
2. **Intent, then registration.** The preflight must pass before the worker
   creates its local state. The enrollment intent is then recorded before the
   kubelet contacts the cluster. The record is a versioned JSON document at
   `/var/lib/skal/worker-lifecycle/operation.json`, owned by root with mode
   `0600` in a `0700` directory. It holds the operation identifier, the
   operation kind, the node and target identity, a non-secret fingerprint of
   the desired configuration, the phase, the outcome, timestamps and a
   bounded history. It never contains tokens, keys or certificate bodies.
   Inspect it with `cat /var/lib/skal/worker-lifecycle/operation.json`.
3. **Authoritative completion.** `skal-worker-ready.service` completes the
   enrollment only after the worker has read its own Node object back from
   the API server using the worker's own client certificate, and only writes
   `/var/lib/kubernetes/status/established` afterwards. A certificate on disk
   is not evidence of registration. If the observed node UID differs from the
   UID already recorded, the enrollment stops as a recovery error instead of
   adopting the new object.

The record distinguishes five outcomes and never collapses one into another.

| Phase | Meaning | Operator action |
| --- | --- | --- |
| `pending` | The worker has credentials but registration cannot yet be confirmed, for example because the Node object is not yet available. | Check the API and the worker registration; the service retries on its own. |
| `running` | The intent is recorded and the side effects are in progress; this includes waiting for the initial client certificate. | Inspect and approve the verified client CSR when needed, and read the journal of `skal-bootstrap.service` and `skal-worker-ready.service`. |
| `completed` | The worker read its own Node object back from the API server and it matched. | None. |
| `failed` | The attempt failed. | Fix the cause, then re-run `systemctl restart skal-bootstrap.service` with the same identity. The failure evidence is archived under `previous_operations`, never overwritten. |
| `recovery_required` | The state is inconsistent: the registered node identity changed or disappeared, the established credentials are missing or were rejected, or an enrollment with a different identity was refused. | Explicit recovery only, except for a refused identity change: re-run the enrollment with the recorded identity to continue. Every other recovery reason, including a missing node, a rejected credential and an inconsistent observation, stays refused. Restore the expected state or decommission the node deliberately. |

A retry with the same identity is allowed after `failed`. After
`recovery_required` it is refused, with one exception: an escalation whose
reason is `identity_changed` is resumed when the enrollment is re-run with the
recorded identity, and the escalation is archived under `previous_operations`.
A refused start is persisted as `recovery_required`, so the record always names
the outcome an operator has to act on. The same node-local
lock that serializes bootstrap also serializes lifecycle transitions, so a
lifecycle transition cannot interleave with bootstrap state initialization. A
retry also tolerates a crash between the cluster-side registration and the
local record update: the worker asks the API server for its own Node object
before it enrolls again.

The establishment service re-verifies a completed enrollment every time it
runs. While the API server is unreachable it fails and retries, and the unit
therefore reports a failure during an outage even though the recorded evidence
is intact and unchanged. A replaced node, a rejected credential or a missing
node is not an outage: those are recovery cases and are recorded as such.

### Transient control-plane outages

The worker enrollment tells a transient outage from a permanent failure, and
only the transient one is repeated.

| Condition | Enrollment result | Effect |
| --- | --- | --- |
| The API server cannot be reached, or answers with a rate limit or a server error | transient, exit status `75` | The enrollment is repeated while the outage lasts. The kubelet starts as soon as the enrollment succeeds. |
| The CA is not trusted, the credential is rejected, the configuration or the local state is wrong, or the enrollment needs explicit recovery | permanent, exit status `1` | The enrollment stops. The worker fails closed and the kubelet does not start. |

A transient failure decides nothing and records nothing: the repeated
enrollment keeps the same operation identifier and the same evidence, and it
does not archive an earlier attempt. The retry budget is
`SKAL_WORKER_ENROLL_ATTEMPTS` attempts, three by default, with a pause of
`SKAL_WORKER_ENROLL_RETRY_DELAY` seconds, twenty by default, between them. A
budget that is not a number fails closed. When the budget is used up the
service repeats the enrollment itself after thirty seconds, so the worker
keeps waiting for the control plane and the kubelet waits with it instead of
failing with it. A permanent failure is not repeated: the enrollment reports
it with a plain failure status, the unit fails and the dependent kubelet does
not start. Every activation is bounded to thirty minutes, so no single attempt
can run forever. The control plane bootstrap is not affected by any of this.

Inspect the record without the API server:

```
skal-worker-lifecycle /var/lib/skal/worker-lifecycle status
cat /var/lib/skal/worker-lifecycle/operation.json
journalctl -u skal-bootstrap.service -u skal-worker-ready.service
```

Run the same read-only validation outside activation, for example before a
maintenance window. It changes nothing on disk and prints the plan as JSON.
On an established worker the plan is not applicable, and the command reports
that instead of a plan:

```
skal-worker-preflight
```

Create a short-lived authentication token on the control plane using
`kubeadm token create --kubeconfig /var/lib/kubernetes/admin.conf --ttl 30m --usages authentication`.
Protect its output and deliver it only to the intended worker. Build the
kubeconfig on that worker using `kubectl config` and `--embed-certs=true`; avoid
exposing the token in shell history or process arguments. Start the bootstrap
and kubelet services. Inspect pending CSRs with `kubectl get csr -o yaml`,
verify `spec.signerName` is exactly `kubernetes.io/kube-apiserver-client-kubelet`,
`spec.username` is the intended bootstrap token identity, and verify the CSR
subject is `CN=system:node:<node-name>,O=system:nodes` and public key matches
the intended node through a separate trusted channel. Approve only that CSR using
`kubectl certificate approve NAME`. Serving CSRs must have signer `kubernetes.io/kubelet-serving` and a matching
`system:node:<node-name>` requester and subject. Verify the public key and every
requested DNS/IP SAN against the intended node through a separate trusted
channel before approval. Bootstrap tokens may submit CSRs for other signers;
never approve them merely because they appear in the queue. A bootstrap token
alone cannot establish which node submitted a request. Revocation of the token
does not revoke certificates already issued.

After enrollment remove the token and bootstrap kubeconfig; retain the trusted
CA, `/var/lib/kubernetes`, `/var/lib/kubelet` and `/var/lib/skal/worker-lifecycle`
state. Client certificates
rotate using Kubernetes' native mechanism; serving certificate renewals need
manual CSR approval. Provision a replacement token if a partial join's token
expires. An expired or missing established client credential or changed node identity is a
recovery error. If a node was offline beyond client certificate expiry, restore
valid credentials from a trusted backup or explicitly decommission and re-enroll
it; merely replacing its bootstrap token does not bypass the established-state
safety guard. In all such cases: stop the service, investigate and restore valid state, then run
`systemctl restart skal-bootstrap.service kubelet.service` (or reboot); or
explicitly decommission the old Kubernetes Node and re-enroll a freshly
prepared machine. Never delete or reset state implicitly. Initial CSR approval,
certificate revocation and CA rotation remain operator responsibilities; HA
control planes and automated node decommission are not implemented.

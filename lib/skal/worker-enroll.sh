#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Worker enrollment: verify the desired enrollment, record intent, then let the
# kubelet perform the cluster-side registration.
set -euo pipefail
umask 077

state=$1 kubelet=$2 etcd=$3 identity=$4 credential=$5 lifecycle=$6
ca=$7 node=$8 version=$9 kubectl=${10}

preflight=${SKAL_WORKER_PREFLIGHT:-/usr/libexec/skal/worker-preflight.py}
lifecycle_tool=${SKAL_WORKER_LIFECYCLE:-/usr/libexec/skal/worker-lifecycle.py}
bootstrap=${SKAL_WORKER_BOOTSTRAP:-/usr/libexec/skal/worker-bootstrap.sh}
lock=$(dirname "$state")/.skal-bootstrap.lock

fail() { echo "skal-worker-enroll: $*" >&2; exit 1; }

# An established worker is not enrolling again: its credentials were verified
# by an earlier successful registration.
if [ -e "$state/status/established" ]; then
  bash "$bootstrap" "$state" "$kubelet" "$etcd" "$identity" "$credential"
  exit 0
fi

# The read-only plan must succeed before any persistent state is created.
plan=$(python3 "$preflight" --kubeconfig "$credential" --ca "$ca" --node "$node" \
  --version "$version" --kubectl "$kubectl" --state "$state" --identity "$identity" \
  --kubelet-state "$kubelet" --etcd-state "$etcd") || {
  reason=$(printf '%s' "$plan" | jq -r '.error // "preflight failed"')
  fail "$reason"
}
outcome=$(printf '%s' "$plan" | jq -r '.outcome')
[ "$outcome" = ready ] || fail "preflight did not report a ready plan"

# Local state preparation is the first persistent side effect.
bash "$bootstrap" "$state" "$kubelet" "$etcd" "$identity" "$credential"

# Record the intent before the kubelet contacts the cluster.
record=$(printf '%s' "$plan" | jq -c '{node, target_endpoint, ca_sha256, version, fingerprint}' |
  python3 "$lifecycle_tool" "$lifecycle" start --coordination-lock "$lock") ||
  fail "could not record enrollment intent: $(printf '%s' "$record" | jq -r '.error // "unknown error"')"

#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Worker establishment: verify the cluster-side registration of this node with
# the worker's own credentials before recording the enrollment as complete.
set -euo pipefail
umask 077

state=$1 kubelet=$2 lifecycle=$3 ca=$4 node=$5 kubectl=$6 endpoint=$7

lifecycle_tool=${SKAL_WORKER_LIFECYCLE:-/usr/libexec/skal/worker-lifecycle.py}
observe=${SKAL_WORKER_OBSERVE:-/usr/libexec/skal/worker-observe.py}
lock=$(dirname "$state")/.skal-bootstrap.lock

fail() { echo "skal-worker-ready: $*" >&2; exit 1; }

record="$lifecycle/operation.json"
[ -f "$record" ] || fail "no enrollment record to complete"

# The expected endpoint comes from the recorded operation, not from a second
# configuration source.
recorded_endpoint=$(jq -r '.identity.target_endpoint // empty' "$record")
[ -n "$recorded_endpoint" ] || fail "the enrollment record has no target endpoint"
if [ -n "$endpoint" ] && [ "$endpoint" != "$recorded_endpoint" ]; then
  fail "the configured endpoint differs from the recorded enrollment endpoint"
fi

previous_uid=$(jq -r '.evidence.node_uid // empty' "$record")
observed=$(python3 "$observe" --kubectl "$kubectl" --kubeconfig "$state/kubelet.conf" \
  --ca "$ca" --certificate "$kubelet/pki/kubelet-client-current.pem" \
  --endpoint "$recorded_endpoint" --node "$node" --expected-uid "$previous_uid") ||
  fail "could not verify the worker node registration"
node_uid=$(printf '%s' "$observed" | jq -r '.node_uid // empty')
[ -n "$node_uid" ] || fail "worker node registration could not be confirmed"

printf '%s' "{\"node_uid\": \"$node_uid\", \"node\": \"$node\"}" |
  python3 "$lifecycle_tool" "$lifecycle" complete --coordination-lock "$lock" >/dev/null ||
  fail "could not record the completed enrollment"

# The marker is written only after the cluster-side state is confirmed.
mkdir -p "$state/status"
touch "$state/status/established"

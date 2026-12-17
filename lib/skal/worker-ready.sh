#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Worker establishment: verify the cluster-side registration of this node with
# the worker's own credentials before recording the enrollment as complete.
set -euo pipefail
umask 077

state=$1 kubelet=$2 lifecycle=$3 ca=$4 node=$5 kubectl=$6 endpoint=$7

lifecycle_tool=${SKAL_WORKER_LIFECYCLE:-}
observe=${SKAL_WORKER_OBSERVE:-}

fail() { echo "skal-worker-ready: $*" >&2; exit 1; }

# Persist that the enrollment needs explicit recovery before stopping.
escalate() {
  printf '{"reason": "%s"}' "$1" |
    python3 "$lifecycle_tool" "$lifecycle" recovery --coordination-lock "$lock" >/dev/null 2>&1 || true
  fail "$2"
}

for helper in "$lifecycle_tool" "$observe"; do
  [ -n "$helper" ] && [ -f "$helper" ] || fail "a required helper is missing: ${helper:-unset}"
done

lock=$(dirname "$state")/.skal-bootstrap.lock

# The record is read through the lifecycle tool, which validates it and holds
# the state lock while reading it.
record=$(python3 "$lifecycle_tool" "$lifecycle" status) ||
  fail "the enrollment record could not be read"
phase=$(printf '%s' "$record" | jq -r '.phase // empty')
[ -n "$phase" ] || fail "no enrollment record to complete"

case "$phase" in
  completed)
    # The enrollment was confirmed earlier. The registered identity is still
    # compared with the recorded one: a replaced or missing node is a
    # recovery case, not a reason to tear the established worker down.
    if [ ! -s "$state/kubelet.conf" ] || [ ! -s "$kubelet/pki/kubelet-client-current.pem" ]; then
      escalate 'credentials_missing' "the established worker credentials are missing; explicit recovery required"
    fi
    recorded_uid=$(printf '%s' "$record" | jq -r '.evidence.node_uid // empty')
    if [ -n "$recorded_uid" ]; then
      observed=$(python3 "$observe" --kubectl "$kubectl" --kubeconfig "$state/kubelet.conf" \
        --ca "$ca" --certificate "$kubelet/pki/kubelet-client-current.pem" \
        --endpoint "$(printf '%s' "$record" | jq -r '.identity.target_endpoint')" \
        --node "$node" --expected-uid "$recorded_uid" || true)
      error=$(printf '%s' "$observed" | jq -r '.error // empty' 2>/dev/null || true)
      case "$error" in
        '')
          # The observation must confirm the node, not merely avoid an error.
          node_uid=$(printf '%s' "$observed" | jq -r '.node_uid // empty' 2>/dev/null || true)
          [ -n "$node_uid" ] ||
            escalate 'observation_inconsistent' "the worker node registration could not be confirmed; explicit recovery required"
          ;;
        node_uid_changed)
          escalate 'node_uid_changed' "the worker node identity changed; explicit recovery required"
          ;;
        node_not_found)
          escalate 'node_missing' "the registered worker node is missing; explicit recovery required"
          ;;
        unauthorized|forbidden|trust_failed)
          escalate 'credentials_invalid' "the worker credential was rejected; explicit recovery required"
          ;;
        unavailable)
          # The API server could not be reached. That is transient and does
          # not change the recorded evidence, so the record is left alone and
          # the service retries.
          fail "the worker node registration could not be confirmed: $error"
          ;;
        *)
          escalate 'observation_inconsistent' "the worker node registration could not be confirmed; explicit recovery required"
          ;;
      esac
    fi
    mkdir -p "$state/status"
    touch "$state/status/established"
    exit 0
    ;;
  failed)
    reason=$(printf '%s' "$record" | jq -r '.failure_reason // "unknown"')
    fail "the enrollment failed previously (reason: $reason); re-run the bootstrap service to retry"
    ;;
  recovery_required)
    reason=$(printf '%s' "$record" | jq -r '.failure_reason // "unknown"')
    fail "the enrollment requires explicit recovery (reason: $reason)"
    ;;
  pending)
    # The registration is still in flight. The observation below decides
    # whether it completed in the meantime.
    ;;
esac

recorded_node=$(printf '%s' "$record" | jq -r '.identity.node // empty')
[ "$recorded_node" = "$node" ] || fail "the enrollment record describes another node"

# The expected endpoint comes from the recorded operation, not from a second
# configuration source.
recorded_endpoint=$(printf '%s' "$record" | jq -r '.identity.target_endpoint // empty')
[ -n "$recorded_endpoint" ] || fail "the enrollment record has no target endpoint"
if [ -n "$endpoint" ] && [ "$endpoint" != "$recorded_endpoint" ]; then
  fail "the configured endpoint differs from the recorded enrollment endpoint"
fi

previous_uid=$(printf '%s' "$record" | jq -r '.evidence.node_uid // empty')
if observed=$(python3 "$observe" --kubectl "$kubectl" --kubeconfig "$state/kubelet.conf" \
  --ca "$ca" --certificate "$kubelet/pki/kubelet-client-current.pem" \
  --endpoint "$recorded_endpoint" --node "$node" --expected-uid "$previous_uid"); then
  node_uid=$(printf '%s' "$observed" | jq -r '.node_uid // empty')
  [ -n "$node_uid" ] || fail "worker node registration could not be confirmed"
else
  error=$(printf '%s' "$observed" | jq -r '.error // "inconsistent"')
  case "$error" in
    node_not_found|unavailable)
      # The registration is still in flight. The operation stays pending with a
      # durable reason instead of being failed.
      printf '%s' '{"reason": "registration_pending"}' |
        python3 "$lifecycle_tool" "$lifecycle" pending --coordination-lock "$lock" >/dev/null || true
      fail "the worker node is not registered yet"
      ;;
    node_uid_changed)
      printf '%s' '{"reason": "node_uid_changed"}' |
        python3 "$lifecycle_tool" "$lifecycle" recovery --coordination-lock "$lock" >/dev/null || true
      fail "the worker node identity changed; explicit recovery required"
      ;;
    *)
      printf '%s' '{"reason": "verification_failed"}' |
        python3 "$lifecycle_tool" "$lifecycle" fail --coordination-lock "$lock" >/dev/null || true
      fail "could not verify the worker node registration"
      ;;
  esac
fi

jq -n --arg node_uid "$node_uid" --arg node "$node" '{node_uid: $node_uid, node: $node}' |
  python3 "$lifecycle_tool" "$lifecycle" complete --coordination-lock "$lock" >/dev/null ||
  fail "could not record the completed enrollment"

# The marker is written only after the cluster-side state is confirmed.
mkdir -p "$state/status"
touch "$state/status/established"

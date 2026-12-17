#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Worker enrollment: verify the desired enrollment, record the intent, then let
# the kubelet perform the cluster-side registration.
set -euo pipefail
umask 077

state=$1 kubelet=$2 etcd=$3 identity=$4 credential=$5 lifecycle=$6
ca=$7 node=$8 version=$9 kubectl=${10}

preflight=${SKAL_WORKER_PREFLIGHT:-}
lifecycle_tool=${SKAL_WORKER_LIFECYCLE:-}
bootstrap=${SKAL_WORKER_BOOTSTRAP:-}
observe=${SKAL_WORKER_OBSERVE:-}

fail() { echo "skal-worker-enroll: $*" >&2; exit 1; }

# EX_TEMPFAIL: the condition is transient. Nothing was decided and nothing
# was changed, so the enrollment may be repeated without operator action.
transient() { echo "skal-worker-enroll: $*" >&2; exit 75; }

# Persist that the enrollment needs explicit recovery before stopping.
escalate() {
  printf '{"reason": "%s"}' "$1" |
    python3 "$lifecycle_tool" "$lifecycle" recovery --coordination-lock "$lock" >/dev/null 2>&1 || true
  fail "$2"
}

for helper in "$preflight" "$lifecycle_tool" "$bootstrap" "$observe"; do
  [ -n "$helper" ] && [ -f "$helper" ] || fail "a required helper is missing: ${helper:-unset}"
done

lock=$(dirname "$state")/.skal-bootstrap.lock

# An established worker is not enrolling again. Its credentials are still
# validated, and ADR-0019 requires an established node without lifecycle
# metadata to enter recovery rather than silently continue.
if [ -e "$state/status/established" ]; then
  if [ ! -s "$state/kubelet.conf" ] || [ ! -s "$kubelet/pki/kubelet-client-current.pem" ]; then
    escalate 'credentials_missing' "the established worker credentials are missing; explicit recovery required"
  fi
  if ! bash "$bootstrap" "$state" "$kubelet" "$etcd" "$identity" "$credential"; then
    escalate 'established_state_invalid' "the established worker state is not valid; explicit recovery required"
  fi
  record=$(python3 "$lifecycle_tool" "$lifecycle" status) ||
    fail "the enrollment record of an established worker could not be read"
  phase=$(printf '%s' "$record" | jq -r '.phase // empty')
  [ -n "$phase" ] || fail "an established worker has no enrollment record; explicit recovery required"
  case "$phase" in
    recovery_required)
      reason=$(printf '%s' "$record" | jq -r '.failure_reason // "unknown"')
      fail "an established worker requires explicit recovery (reason: $reason)"
      ;;
    failed)
      reason=$(printf '%s' "$record" | jq -r '.failure_reason // "unknown"')
      fail "the enrollment failed previously (reason: $reason); re-run the bootstrap service to retry"
      ;;
  esac
  exit 0
fi

# ADR-0020: the plan is an observation at a point in time. The node lock is
# held across the plan and the intent, so a concurrent enrollment cannot
# interleave between them and the recorded intent matches the plan.
exec 9>"$lock"
flock -x 9

# The read-only plan must succeed before any persistent state is created.
preflight_status=0
plan=$(python3 "$preflight" --kubeconfig "$credential" --ca "$ca" --node "$node" \
  --version "$version" --kubectl "$kubectl" --state "$state" --identity "$identity" \
  --kubelet-state "$kubelet" --etcd-state "$etcd") || preflight_status=$?
outcome=$(printf '%s' "$plan" | jq -r '.outcome // empty' 2>/dev/null || true)
reason=$(printf '%s' "$plan" | jq -r '.error // empty' 2>/dev/null || true)
code=$(printf '%s' "$plan" | jq -r '.error_code // empty' 2>/dev/null || true)
[ -n "$reason" ] || reason="preflight failed"
# The stable code of the plan is reported with the reason, so that the
# journal names the condition that was classified.
if [ -n "$code" ]; then
  reason="$reason ($code)"
fi
# The plan is the authority: a plan that reports a transient condition is
# repeated, and every other failure fails closed.
if [ "$outcome" = retryable ]; then
  transient "$reason"
fi
if [ -z "$outcome" ] && [ "$preflight_status" -eq 75 ]; then
  transient "the preflight reported a transient failure"
fi
if [ "$preflight_status" -ne 0 ] || [ "$outcome" != ready ]; then
  fail "$reason"
fi

# The state of the previous attempt decides whether this is a first attempt,
# a retry or an already completed enrollment.
previous=$(python3 "$lifecycle_tool" "$lifecycle" status) || previous='{}'
previous_phase=$(printf '%s' "$previous" | jq -r '.phase // empty')

# ADR-0018: record the intent before the first persistent side effect. A
# failed operation is retried with the same identity; its evidence is
# archived, not overwritten.
record=$(printf '%s' "$plan" | jq -c '{node, target_endpoint, ca_sha256, version, fingerprint}' |
  python3 "$lifecycle_tool" "$lifecycle" start --coordination-lock "$lock" \
  --coordination-lock-held) ||
  fail "could not record enrollment intent: $(printf '%s' "$record" | jq -r '.error // "unknown error"')"
phase=$(printf '%s' "$record" | jq -r '.phase // empty')
[ -n "$phase" ] || fail "the enrollment intent was not recorded"

# The plan and the intent are recorded; the local state is prepared under its
# own lock so that the two critical sections cannot overlap.
flock -u 9
exec 9>&-

if [ "$phase" = completed ]; then
  # The enrollment was confirmed earlier; only the marker was missing. The
  # established marker implies usable credentials, so they are required.
  if [ ! -s "$state/kubelet.conf" ] || [ ! -s "$kubelet/pki/kubelet-client-current.pem" ]; then
    escalate 'credentials_missing' "the established worker credentials are missing; explicit recovery required"
  fi
  recorded_uid=$(printf '%s' "$record" | jq -r '.evidence.node_uid // empty')
  endpoint=$(printf '%s' "$record" | jq -r '.identity.target_endpoint // empty')
  if ! observed=$(python3 "$observe" --kubectl "$kubectl" --kubeconfig "$state/kubelet.conf" \
      --ca "$ca" --certificate "$kubelet/pki/kubelet-client-current.pem" \
      --endpoint "$endpoint" --node "$node" --expected-uid "$recorded_uid"); then
    error=$(printf '%s' "$observed" | jq -r '.error // "inconsistent"' 2>/dev/null || true)
    case "$error" in
      unavailable) transient "the completed enrollment could not be confirmed; API unavailable" ;;
      node_not_found) reason=node_missing ;;
      node_uid_changed) reason=node_uid_changed ;;
      # A rejected credential and a failed trust check are permanent. They
      # must not be retried as if the API server were unavailable.
      unauthorized|forbidden|trust_failed) reason=credentials_invalid ;;
      *) reason=observation_inconsistent ;;
    esac
    escalate "$reason" "the completed enrollment could not be confirmed; explicit recovery required"
  fi
  node_uid=$(printf '%s' "$observed" | jq -r '.node_uid // empty' 2>/dev/null || true)
  [ -n "$recorded_uid" ] && [ "$node_uid" = "$recorded_uid" ] ||
    escalate 'observation_inconsistent' "the completed enrollment could not be confirmed; explicit recovery required"
  mkdir -p "$state/status"
  touch "$state/status/established"
  exit 0
fi

# A retry must tolerate a crash between the cluster-side registration and the
# local record update: the authoritative state decides, not the local files.
if [ "$previous_phase" = failed ] && [ -n "$observe" ] && [ -f "$observe" ] &&
   [ -s "$state/kubelet.conf" ] && [ -s "$kubelet/pki/kubelet-client-current.pem" ]; then
  endpoint=$(printf '%s' "$previous" | jq -r '.identity.target_endpoint // empty')
  if [ -n "$endpoint" ] && observed=$(python3 "$observe" --kubectl "$kubectl" \
      --kubeconfig "$state/kubelet.conf" --ca "$ca" \
      --certificate "$kubelet/pki/kubelet-client-current.pem" \
      --endpoint "$endpoint" --node "$node" --expected-uid ""); then
    node_uid=$(printf '%s' "$observed" | jq -r '.node_uid // empty')
    if [ -n "$node_uid" ]; then
      jq -n --arg node_uid "$node_uid" --arg node "$node" '{node_uid: $node_uid, node: $node}' |
        python3 "$lifecycle_tool" "$lifecycle" complete --coordination-lock "$lock" >/dev/null ||
        fail "could not record the completed enrollment"
      mkdir -p "$state/status"
      touch "$state/status/established"
      exit 0
    fi
  fi
fi

# Local state preparation is the first persistent side effect.
if ! bash "$bootstrap" "$state" "$kubelet" "$etcd" "$identity" "$credential"; then
  printf '%s' '{"reason": "bootstrap_failed"}' |
    python3 "$lifecycle_tool" "$lifecycle" fail --coordination-lock "$lock" >/dev/null || true
  fail "local enrollment state could not be prepared"
fi

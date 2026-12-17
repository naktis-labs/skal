#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Repeat the worker enrollment while the control plane is only transiently
# unavailable.
#
# The enrollment reports a transient condition with EX_TEMPFAIL (75); every
# other exit status is permanent and is reported unchanged, so a trust
# failure, a rejected credential and an inconsistent state still fail closed.
#
# The retry covers only the window before a decision is recorded: a transient
# preflight writes no state, and a completed enrollment that cannot be
# confirmed is confirmed again without recording a new operation.
set -uo pipefail

if [ "$#" -lt 1 ]; then
  echo "skal-worker-enroll-retry: no enrollment command was given" >&2
  exit 1
fi

attempts=${SKAL_WORKER_ENROLL_ATTEMPTS:-3}
delay=${SKAL_WORKER_ENROLL_RETRY_DELAY:-20}

case "$attempts" in
  ''|*[!0-9]*) echo "skal-worker-enroll-retry: the attempt budget is not a number" >&2; exit 1 ;;
esac
case "$delay" in
  ''|*[!0-9]*) echo "skal-worker-enroll-retry: the retry delay is not a number" >&2; exit 1 ;;
esac
if [ "$attempts" -lt 1 ]; then
  echo "skal-worker-enroll-retry: the attempt budget must be at least one" >&2
  exit 1
fi

attempt=1
while :; do
  status=0
  "$@" || status=$?
  if [ "$status" -ne 75 ]; then
    exit "$status"
  fi
  if [ "$attempt" -ge "$attempts" ]; then
    echo "skal-worker-enroll-retry: the control plane stayed unavailable after $attempt attempts" >&2
    exit 75
  fi
  attempt=$((attempt + 1))
  echo "skal-worker-enroll-retry: the control plane is unavailable; retrying (attempt $attempt of $attempts)" >&2
  sleep "$delay"
done

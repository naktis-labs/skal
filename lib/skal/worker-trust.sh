#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Receive the minified kubeconfig JSON on stdin; never print credentials.
set -euo pipefail
ca=$1
bootstrap_json=$(cat)
if ! printf '%s' "$bootstrap_json" | jq -e '
  (.clusters | length == 1) and
  (.clusters[0].cluster | (.server | startswith("https://")) and
    ((."certificate-authority-data" // "") != "") and
    (."insecure-skip-tls-verify" != true)) and
  (.users | length == 1) and
  (.users[0].user | (keys == ["token"]) and (.token | type == "string" and length > 0))
' >/dev/null 2>/dev/null; then
  echo 'Skal: invalid bootstrap kubeconfig; require HTTPS, embedded CA and a token-only user' >&2
  exit 1
fi
[[ -f $ca && -r $ca ]] || { echo 'Skal: cluster CA file missing or unreadable' >&2; exit 1; }
printf '%s' "$bootstrap_json" | jq -r '.clusters[0].cluster."certificate-authority-data"' |
  base64 -d | cmp -s - "$ca" || {
    echo "Skal: bootstrap trust and kubelet client CA differ" >&2
    exit 1
  }

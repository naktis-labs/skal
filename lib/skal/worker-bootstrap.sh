#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
set -euo pipefail
umask 077
state=$1 kubelet=$2 etcd=$3 identity=$4 credential=$5
parent=$(dirname "$state")
fail() { echo "skal-worker-bootstrap: $*" >&2; exit 1; }
exec 9>"$parent/.skal-bootstrap.lock"
flock -x 9
if [[ -e $state || -L $state ]]; then
  [[ -d $state && ! -L $state && $(stat -c %u "$state") == "$(id -u)" && $(stat -c %a "$state") == 700 ]] || fail 'invalid state directory'
  [[ -f $state/identity.json && ! -L $state/identity.json ]] || fail 'unmanaged state; adoption is not supported'
  cmp -s "$identity" "$state/identity.json" || fail 'worker identity changed; explicit recovery required'
  [[ -d $state/status && ! -L $state/status ]] || fail 'missing status directory'
  if [[ -e $state/status/established ]]; then
    [[ -s $state/kubelet.conf && ! -L $state/kubelet.conf && -s $kubelet/pki/kubelet-client-current.pem ]] || fail 'established worker credentials missing; explicit recovery required'
    openssl x509 -in "$kubelet/pki/kubelet-client-current.pem" -noout -checkend 0 >/dev/null 2>&1 || fail 'established worker client certificate is invalid or expired; explicit recovery required'
    exit 0
  fi
else
  for path in "$kubelet" "$etcd"; do
    if [[ -e $path || -L $path ]]; then
      [[ -d $path && ! -L $path && -z $(find "$path" -mindepth 1 -maxdepth 1 -print -quit) ]] || fail "existing state at $path; adoption is not supported"
    fi
  done
fi
[[ -f $credential && ! -L $credential && -s $credential ]] || fail 'bootstrap kubeconfig is missing'
[[ $(stat -c %u "$credential") == "$(id -u)" && $(stat -c %a "$credential") == 600 ]] || fail 'bootstrap kubeconfig must be owned by root and mode 0600'
if [[ ! -e $state ]]; then
  stage=$(mktemp -d "$parent/.skal-worker.XXXXXX")
  trap 'rm -rf -- "$stage"' EXIT
  mkdir "$stage/status"
  cp -- "$identity" "$stage/identity.json"
  mv -T --no-clobber "$stage" "$state"
  [[ ! -e $stage ]] || fail 'state path appeared during initialization'
fi

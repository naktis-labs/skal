#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
set -euo pipefail
umask 077

state_dir=$1
etcd_dir=$2
node_name=$3
rbac=$4
worker_rbac=${5:-}

admin=(kubectl --kubeconfig "$state_dir/super-admin.conf" --request-timeout=5s)

wait_for() {
  local i
  for i in $(seq 1 120); do
    if "$@" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  printf 'skal-ready: timed out waiting for %s\n' "$*" >&2
  return 1
}

wait_for "${admin[@]}" get --raw=/readyz
# Once the API can serve requests, a missing database is an explicit recovery
# error on future boots, not permission to start with an empty datastore.
[[ -s "$etcd_dir/member/snap/db" ]]
touch "$state_dir/status/established"

if [[ ! -e "$state_dir/status/bootstrap-complete" ]]; then
  # kubeadm-generated admin.conf uses the kubeadm:cluster-admins group; the
  # corresponding binding is normally installed by kubeadm init. Bootstrap
  # it once, along with native kubelet client rotation approval and the
  # API server client identity\x27s access to the kubelet API.
  "${admin[@]}" apply -f "$rbac"
  wait_for "${admin[@]}" get node "$node_name"
  "${admin[@]}" label node "$node_name" 'node-role.kubernetes.io/control-plane=' --overwrite
  touch "$state_dir/status/bootstrap-complete"
fi

# Enable worker enrollment once per cluster, including clusters initialized
# before this option was enabled. Do not silently restore a revoked binding.
if [[ -n "$worker_rbac" && ! -e "$state_dir/status/worker-bootstrap-enabled" ]]; then
  "${admin[@]}" apply -f "$worker_rbac"
  touch "$state_dir/status/worker-bootstrap-enabled"
fi

# On future boots, never re-grant an intentionally revoked admin role.
kubectl --kubeconfig "$state_dir/admin.conf" --request-timeout=5s get node "$node_name" >/dev/null

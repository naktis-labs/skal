#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Initialize only a fresh local cluster. Existing state is strictly validated.
set -euo pipefail
umask 077

state_dir=$1
etcd_dir=$2
identity=$3
init_config=$4
cluster_config=$5
kubelet_dir=$6
parent=$(dirname -- "$state_dir")

fail() {
  printf 'skal-bootstrap: %s\n' "$*" >&2
  exit 1
}

required_files=(
  pki/ca.crt pki/ca.key
  pki/apiserver.crt pki/apiserver.key
  pki/apiserver-kubelet-client.crt pki/apiserver-kubelet-client.key
  pki/front-proxy-ca.crt pki/front-proxy-ca.key
  pki/front-proxy-client.crt pki/front-proxy-client.key
  pki/sa.pub pki/sa.key
  pki/etcd/ca.crt pki/etcd/ca.key
  pki/etcd/server.crt pki/etcd/server.key
  pki/etcd/peer.crt pki/etcd/peer.key
  pki/etcd/healthcheck-client.crt pki/etcd/healthcheck-client.key
  pki/apiserver-etcd-client.crt pki/apiserver-etcd-client.key
  pki/kubelet-serving.crt pki/kubelet-serving.key
  admin.conf super-admin.conf kubelet.conf controller-manager.conf scheduler.conf
  encryption-config.json identity.json
)

validate_files() {
  local dir=$1 file
  for file in "${required_files[@]}"; do
    [[ -f "$dir/$file" && -s "$dir/$file" && ! -L "$dir/$file" ]] ||
      fail "Required state file missing or invalid: $dir/$file; recover it explicitly."
  done
}

ensure_etcd_directory() {
  if [[ -e "$etcd_dir" || -L "$etcd_dir" ]]; then
    [[ -d "$etcd_dir" && ! -L "$etcd_dir" ]] ||
      fail "Unexpected datastore path: $etcd_dir"
    [[ "$(stat -c %u "$etcd_dir")" == "$(id -u)" ]] ||
      fail "Datastore path has a different owner."
  else
    mkdir -m 0700 -- "$etcd_dir"
  fi
  # Only called after ownership of the cluster identity is established.
  chmod go-rwx -- "$etcd_dir"
}

# Serialize even unexpected repeated activation.
exec 9>"$parent/.skal-bootstrap.lock"
flock -x 9

if [[ -e "$state_dir" || -L "$state_dir" ]]; then
  [[ -d "$state_dir" && ! -L "$state_dir" ]] ||
    fail "Unexpected state path: $state_dir"
  [[ "$(stat -c %u "$state_dir")" == "$(id -u)" && "$(stat -c %a "$state_dir")" == 700 ]] ||
    fail "Cluster state directory has unexpected ownership or mode."
  [[ -f "$state_dir/identity.json" ]] ||
    fail "Existing state is not a Skal-initialized cluster. Adoption is not implemented."
  cmp -s "$identity" "$state_dir/identity.json" ||
    fail "Cluster identity or component version changed. This prototype does not support migration or version transitions."
  validate_files "$state_dir"
  [[ -d "$state_dir/status" && ! -L "$state_dir/status" ]] || fail "Cluster status directory missing; recover it explicitly."
  if [[ -e "$state_dir/status/established" && ! -s "$etcd_dir/member/snap/db" ]]; then
    fail "Established cluster is missing its etcd database; restore it explicitly."
  fi
  ensure_etcd_directory
  printf 'skal-bootstrap: existing cluster identity validated\n'
  exit 0
fi

if [[ -e "$etcd_dir" || -L "$etcd_dir" ]]; then
  [[ -d "$etcd_dir" && ! -L "$etcd_dir" ]] ||
    fail "Unexpected datastore path: $etcd_dir"
  [[ "$(stat -c %u "$etcd_dir")" == "$(id -u)" ]] ||
    fail "Existing datastore path has a different owner."
  contents=$(find "$etcd_dir" -mindepth 1 -maxdepth 1 -print -quit)
  [[ -z "$contents" ]] ||
    fail "Datastore already contains data but cluster identity is absent. Refusing to initialize."
fi

if [[ -e "$kubelet_dir" || -L "$kubelet_dir" ]]; then
  [[ -d "$kubelet_dir" && ! -L "$kubelet_dir" ]] ||
    fail "Unexpected kubelet state path: $kubelet_dir"
  contents=$(find "$kubelet_dir" -mindepth 1 -maxdepth 1 -print -quit)
  [[ -z "$contents" ]] ||
    fail "Existing kubelet state is not supported by fresh initialization."
fi

# All secret material is generated outside the store in a private directory on
# the same filesystem as the final path. No partially generated PKI is published.
stage=$(mktemp -d "$parent/.skal-bootstrap.XXXXXX")
trap 'rm -rf -- "$stage"' EXIT

{
  cat "$init_config"
  printf '\n---\n'
  jq --arg dir "$stage/pki" '.certificatesDir = $dir' "$cluster_config"
} > "$stage/kubeadm.yaml"

kubeadm init phase certs all --config "$stage/kubeadm.yaml"
kubeadm init phase kubeconfig all --config "$stage/kubeadm.yaml" --kubeconfig-dir "$stage"

# The init phases issue the kubelet client identity, but not a trusted serving
# certificate. Issue a local serving-only certificate so apiserver -> kubelet
# traffic can verify TLS without blindly approving serving CSRs.
node_name=$(jq -er '.nodeName' "$identity")
node_address=$(jq -er '.nodeAddress' "$identity")
openssl req -new -newkey rsa:2048 -nodes \
  -subj "/CN=$node_name" \
  -keyout "$stage/pki/kubelet-serving.key" \
  -out "$stage/kubelet-serving.csr"
printf 'subjectAltName=DNS:%s,IP:%s\nextendedKeyUsage=serverAuth\nkeyUsage=digitalSignature,keyEncipherment\nbasicConstraints=critical,CA:FALSE\n' \
  "$node_name" "$node_address" > "$stage/kubelet-serving.ext"
openssl x509 -req -in "$stage/kubelet-serving.csr" \
  -CA "$stage/pki/ca.crt" -CAkey "$stage/pki/ca.key" -CAcreateserial \
  -days 365 -sha256 -extfile "$stage/kubelet-serving.ext" \
  -out "$stage/pki/kubelet-serving.crt"

# Pass the key over stdin, never through an argument, a derivation or a log.
openssl rand -base64 32 | jq -Rn '{
  apiVersion: "apiserver.config.k8s.io/v1",
  kind: "EncryptionConfiguration",
  resources: [{
    resources: ["secrets"],
    providers: [{secretbox: {keys: [{name: "skal-initial", secret: input}]}}]
  }]
}' > "$stage/encryption-config.json"

mkdir -- "$stage/status"
cp -- "$identity" "$stage/identity.json"
rm -- "$stage/kubeadm.yaml" "$stage/kubelet-serving.csr" "$stage/kubelet-serving.ext"
chmod -R go-rwx "$stage"
validate_files "$stage"

# No replacement is permitted even if a different process creates the target.
mv -T --no-clobber -- "$stage" "$state_dir"
[[ ! -e "$stage" ]] || fail "State path appeared during initialization; refusing to replace it."
ensure_etcd_directory
printf 'skal-bootstrap: initialized persistent PKI and encryption configuration\n'

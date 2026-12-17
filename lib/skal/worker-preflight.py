#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Read-only, secret-free worker enrollment inspection."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from urllib.parse import urlsplit


class ApiError(Exception):
    """The API request failed for a reason that is not an authorization denial."""


def version(value):
    match = re.match(r'^v?(\d+)\.(\d+)(?:\.|$)', value)
    if not match:
        raise ValueError('unrecognized Kubernetes version')
    return tuple(map(int, match.groups()))


def run():
    parser = argparse.ArgumentParser()
    for arg in ('kubeconfig', 'ca', 'node', 'version', 'kubectl', 'state', 'identity', 'kubelet-state', 'etcd-state'):
        parser.add_argument('--' + arg, required=True)
    args = parser.parse_args()
    plan = {'schema': 1, 'operation': 'worker-enrollment', 'node': args.node,
            'role': 'worker', 'target_endpoint': '', 'ca_sha256': '', 'version': args.version,
            'fingerprint': '', 'services': ['skal-bootstrap', 'kubelet', 'skal-worker-ready'],
            'outcome': 'blocked', 'checks': {},
            'unknown': ['node name availability requires administrator verification',
                        'cluster-wide API server skew is not observable from one endpoint']}
    try:
        state = Path(args.state)
        if state.exists() or state.is_symlink():
            info = state.lstat()
            identity = state / 'identity.json'
            status = state / 'status'
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or
                    stat.S_IMODE(info.st_mode) != 0o700 or identity.is_symlink() or
                    not identity.is_file() or identity.read_bytes() != Path(args.identity).read_bytes() or
                    status.is_symlink() or not status.is_dir()):
                raise ValueError('unmanaged or inconsistent worker state')
            if (status / 'established').exists():
                raise ValueError('worker is established; enrollment plan is not applicable')
            plan['checks']['existingState'] = 'incomplete enrollment'
        else:
            for other in (Path(args.kubelet_state), Path(args.etcd_state)):
                if other.exists() or other.is_symlink():
                    if other.is_symlink() or not other.is_dir() or any(other.iterdir()):
                        raise ValueError('existing upstream state; adoption is not supported')
            plan['checks']['existingState'] = 'fresh'
        path = Path(args.kubeconfig)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError('bootstrap kubeconfig must be owned by the service user and mode 0600')
        def kubectl(*command):
            result = subprocess.run([args.kubectl, '--kubeconfig', str(path), '--request-timeout=10s', *command],
                                    capture_output=True, text=True, timeout=20)
            return result

        def output(result):
            if result.returncode != 0:
                message = result.stderr.lower()
                if 'unauthorized' in message:
                    raise ValueError('bootstrap token was rejected by the API server')
                if 'forbidden' in message:
                    raise ValueError('bootstrap token is not permitted to perform this request')
                raise ApiError
            return result.stdout
        conf = json.loads(output(kubectl('config', 'view', '--raw', '--minify', '-o', 'json')))
        clusters, users = conf['clusters'], conf['users']
        if len(clusters) != 1 or len(users) != 1:
            raise ValueError('expected one bootstrap cluster and user')
        cluster, user = clusters[0]['cluster'], users[0]['user']
        if (not cluster.get('server', '').startswith('https://') or
                cluster.get('insecure-skip-tls-verify') is True or
                'proxy-url' in cluster or 'tls-server-name' in cluster or
                set(user) != {'token'} or not isinstance(user['token'], str) or not user['token']):
            raise ValueError('bootstrap requires HTTPS, embedded CA and a token-only user')
        if not cluster.get('certificate-authority-data'):
            raise ValueError('bootstrap kubeconfig must embed the cluster CA')
        endpoint = urlsplit(cluster['server'])
        if (endpoint.scheme != 'https' or not endpoint.hostname or endpoint.username is not None
                or endpoint.password is not None or endpoint.query or endpoint.fragment
                or endpoint.path not in ('', '/')):
            raise ValueError('invalid bootstrap endpoint')
        ca = Path(args.ca).read_bytes()
        if not ca or base64.b64decode(cluster['certificate-authority-data'], validate=True) != ca:
            raise ValueError('bootstrap CA does not match provisioned CA')
        plan['target_endpoint'] = cluster['server']
        plan['ca_sha256'] = hashlib.sha256(ca).hexdigest()
        plan['fingerprint'] = hashlib.sha256(Path(args.identity).read_bytes()).hexdigest()
        plan['checks']['trust'] = 'passed'
        server_version = json.loads(output(kubectl('get', '--raw=/version')))['gitVersion']
        server, worker = version(server_version), version(args.version)
        max_skew = 2 if worker < (1, 25) else 3
        if worker[0] != server[0] or worker[1] > server[1] or server[1] - worker[1] > max_skew:
            raise ValueError('worker Kubernetes version is incompatible with API server')
        plan['apiServerVersion'] = server_version
        plan['checks']['versionSkew'] = 'passed'
        user_info = json.loads(output(kubectl('auth', 'whoami', '-o', 'json')))['status']['userInfo']
        if (not user_info.get('username', '').startswith('system:bootstrap:') or
                'system:bootstrappers' not in user_info.get('groups', [])):
            raise ValueError('bootstrap credential has an unexpected identity')
        plan['checks']['identity'] = 'passed'
        for verb in ('create', 'get', 'watch'):
            result = kubectl('auth', 'can-i', verb, 'certificatesigningrequests.certificates.k8s.io')
            if result.returncode == 1 and result.stdout.strip() == 'no':
                raise ValueError('bootstrap token lacks required CSR authorization')
            answer = output(result)
            if answer.strip() != 'yes':
                raise ValueError('bootstrap token lacks required CSR authorization')
        plan['checks']['authorization'] = 'passed'
        plan['outcome'] = 'ready'
    except (OSError, KeyError, TypeError, ValueError, ApiError, subprocess.SubprocessError) as exc:
        # Do not print subprocess output: it may contain credentials.
        plan['error'] = str(exc) if isinstance(exc, ValueError) else 'preflight input or API request failed'
    print(json.dumps(plan, sort_keys=True))
    return 0 if plan['outcome'] == 'ready' else 1

if __name__ == '__main__':
    sys.exit(run())

#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Read the authenticated worker's own Node without exposing credentials."""
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser()
    for arg in ('kubectl', 'kubeconfig', 'ca', 'certificate', 'endpoint', 'node', 'expected-uid'):
        parser.add_argument('--' + arg, required=True)
    args = parser.parse_args()
    try:
        def kubectl(*command):
            return subprocess.run([args.kubectl, '--kubeconfig', args.kubeconfig, '--request-timeout=10s', *command],
                                  capture_output=True, text=True, timeout=20, check=True).stdout
        conf = json.loads(kubectl('config', 'view', '--raw', '--minify', '-o', 'json'))
        if len(conf['clusters']) != 1 or len(conf['users']) != 1:
            raise ValueError('unexpected worker kubeconfig')
        cluster, user = conf['clusters'][0]['cluster'], conf['users'][0]['user']
        if (cluster.get('server') != args.endpoint or cluster.get('insecure-skip-tls-verify') is True or
                'proxy-url' in cluster or 'tls-server-name' in cluster):
            raise ValueError('worker endpoint or trust changed')
        expected_ca = Path(args.ca).read_bytes()
        if cluster.get('certificate-authority-data'):
            actual_ca = base64.b64decode(cluster['certificate-authority-data'], validate=True)
        elif cluster.get('certificate-authority'):
            actual_ca = Path(cluster['certificate-authority']).read_bytes()
        else:
            raise ValueError('worker kubeconfig does not carry the cluster CA')
        if actual_ca != expected_ca:
            raise ValueError('worker kubeconfig does not carry the expected cluster CA')
        if ('token' in user or 'exec' in user or 'username' in user or 'password' in user or
                set(user) not in ({'client-certificate', 'client-key'}, {'client-certificate-data', 'client-key-data'})):
            raise ValueError('worker kubeconfig does not use a client certificate')
        if 'client-certificate' in user:
            if (user['client-certificate'] != args.certificate or
                    not str(user['client-key']).startswith('/') or
                    os.path.dirname(str(user['client-key'])) != os.path.dirname(args.certificate)):
                raise ValueError('worker kubeconfig does not use expected client certificate')
        user_info = json.loads(kubectl('auth', 'whoami', '-o', 'json'))['status']['userInfo']
        if user_info['username'] != 'system:node:' + args.node or 'system:nodes' not in user_info['groups']:
            raise ValueError('unexpected authenticated worker identity')
        metadata = json.loads(kubectl('get', 'node', args.node, '-o', 'json'))['metadata']
        uid = metadata['uid']
        if metadata['name'] != args.node or not isinstance(uid, str) or not uid or metadata.get('deletionTimestamp'):
            raise ValueError('worker node is missing or deleting')
        if args.expected_uid and args.expected_uid != uid:
            raise ValueError('worker node UID changed; recovery required')
        print(json.dumps({'node_uid': uid}))
        return 0
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        print(json.dumps({'error': 'worker observation unavailable or inconsistent'}))
        return 1

if __name__ == '__main__':
    sys.exit(main())

#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Read the authenticated worker's own Node without exposing credentials.

The result is either the observed node UID or a stable, non-secret error code.
The code tells the caller whether the registration is still pending or the
worker state requires explicit recovery.
"""

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# Stable error codes. They carry no credentials and no command output.
NODE_NOT_FOUND = 'node_not_found'
NODE_UID_CHANGED = 'node_uid_changed'
UNAUTHORIZED = 'unauthorized'
FORBIDDEN = 'forbidden'
UNAVAILABLE = 'unavailable'
TRUST_FAILED = 'trust_failed'
INCONSISTENT = 'inconsistent'

# A certificate the worker does not trust is permanent: repeating the request
# cannot make the worker trust the API server. These markers name the TLS and
# certificate failures that a transport failure must not be mistaken for.
TRUST_MARKERS = (
    'x509:',
    'certificate signed by unknown authority',
    'unknown certificate authority',
    'certificate verify failed',
    'certificate has expired',
    'certificate is not valid',
    'certificate is valid for',
    'bad certificate',
    'certificate chain',
    'certificate required',
    'authority that is not trusted',
    'unable to load client certificate',
    'remote error: tls',
)

# The API server answered with an error status instead of a result. It is
# transient in the same way an unreachable API server is. The names are the
# status reasons the API server reports for the 429 and the 5xx range.
SERVER_ERRORS = (
    'internalerror',
    'internalservererror',
    'unexpectedservererror',
    'serviceunavailable',
    'toomanyrequests',
    'badgateway',
    'gatewaytimeout',
    'requesttimeout',
    'servertimeout',
    'timeout',
)

# A transport failure means the request never reached the API server. It is
# transient: the API server may come back.
TRANSPORT_MARKERS = (
    'the connection to the server',
    'unable to connect to the server',
    'connection refused',
    'connection reset',
    'connection timed out',
    'dial tcp',
    'no such host',
    'no route to host',
    'network is unreachable',
    'host is unreachable',
    'i/o timeout',
    'handshake timeout',
    'context deadline exceeded',
    'client.timeout exceeded',
    'request canceled',
    'request timeout',
    'timed out',
    'server gave http response to https client',
    # The API server closed the connection while the request was in flight,
    # for example while it restarts.
    'goaway',
    'not closed cleanly',
    'broken pipe',
    'server closed the connection',
)


class Observation(Exception):
    def __init__(self, code):
        self.code = code


def server_error(text):
    """Report whether the API server answered with an error status."""
    match = re.search(r'error from server \((\w+)\)', text)
    if match:
        return match.group(1) in SERVER_ERRORS
    return 'the server is currently unable to handle the request' in text


def transport_failure(text):
    """Report whether the request failed to reach the API server."""
    if any(marker in text for marker in TRANSPORT_MARKERS):
        return True
    # The connection ended before an answer arrived. The marker is matched as
    # a word of its own, so an unrelated word cannot be mistaken for it.
    return bool(re.search(r'(?<![0-9A-Za-z])eof(?![0-9A-Za-z])', text))


def classify(stderr):
    text = stderr.lower()
    if 'unauthorized' in text or 'must be logged in' in text or 'provide credentials' in text:
        return UNAUTHORIZED
    if 'forbidden' in text:
        return FORBIDDEN
    if any(marker in text for marker in TRUST_MARKERS):
        return TRUST_FAILED
    if server_error(text):
        return UNAVAILABLE
    if transport_failure(text):
        return UNAVAILABLE
    if 'notfound' in text or 'not found' in text:
        return NODE_NOT_FOUND
    # An error that names no known condition is not a proven outage.
    # Repeating the request cannot be assumed to change the answer, so the
    # caller must not treat it as transient.
    return INCONSISTENT


def main():
    parser = argparse.ArgumentParser()
    for arg in ('kubectl', 'kubeconfig', 'ca', 'certificate', 'endpoint', 'node', 'expected-uid'):
        parser.add_argument('--' + arg, required=True)
    args = parser.parse_args()
    try:
        def kubectl(*command):
            return subprocess.run([args.kubectl, '--kubeconfig', args.kubeconfig, '--request-timeout=10s', *command],
                                  capture_output=True, text=True, timeout=20)

        def output(result):
            if result.returncode != 0:
                raise Observation(classify(result.stderr))
            return result.stdout

        conf = json.loads(output(kubectl('config', 'view', '--raw', '--minify', '-o', 'json')))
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
        user_info = json.loads(output(kubectl('auth', 'whoami', '-o', 'json')))['status']['userInfo']
        if user_info['username'] != 'system:node:' + args.node or 'system:nodes' not in user_info['groups']:
            raise ValueError('unexpected authenticated worker identity')
        metadata = json.loads(output(kubectl('get', 'node', args.node, '-o', 'json')))['metadata']
        uid = metadata['uid']
        if metadata['name'] != args.node or not isinstance(uid, str) or not uid or metadata.get('deletionTimestamp'):
            raise ValueError('worker node is missing or deleting')
        if args.expected_uid and args.expected_uid != uid:
            raise Observation(NODE_UID_CHANGED)
        print(json.dumps({'node_uid': uid}))
        return 0
    except Observation as error:
        print(json.dumps({'error': error.code}))
        return 1
    except Exception:
        # The contract is a stable error code: an unexpected failure must not
        # become a traceback that a caller could mistake for an answer.
        print(json.dumps({'error': INCONSISTENT}))
        return 1


if __name__ == '__main__':
    sys.exit(main())

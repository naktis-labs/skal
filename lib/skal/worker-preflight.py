#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Read-only, secret-free worker enrollment inspection.

The plan reports exactly one outcome:

  ready      the enrollment may proceed
  blocked    the enrollment must not proceed; the condition is permanent and
             an operator has to act
  retryable  the inspection could not decide; the condition is transient and
             the inspection may be repeated without an operator

A transport failure of an API request, an error status answered by the API
server and a request that timed out are transient. A rejected credential, a
failed trust check, an unreadable local file, an invalid configuration and an
inconsistent identity are permanent: the inspection fails closed. The
kubeconfig is read locally, so a command that cannot read it is a local
failure and never an API outage.

Every failure carries a stable error code, so a caller can act on the
outcome without parsing a message.
"""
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

# Stable, machine-readable outcomes.
READY = 'ready'
BLOCKED = 'blocked'
RETRYABLE = 'retryable'

# Stable, machine-readable failure codes. They carry no secret.
INVALID_CONFIG = 'invalid_config'
INVALID_STATE = 'invalid_state'
INVALID_INPUT = 'invalid_input'
TRUST_FAILED = 'trust_failed'
CREDENTIALS_REJECTED = 'credentials_rejected'
IDENTITY_MISMATCH = 'identity_mismatch'
API_UNAVAILABLE = 'api_unavailable'
API_ERROR = 'api_error'
TIMEOUT = 'timeout'

# A failed kubectl request that carries one of these markers is a transport
# failure: the API server could not be reached.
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
    'error trying to reach service',
    # The API server closed the connection while the request was in flight,
    # for example while it restarts.
    'goaway',
    'not closed cleanly',
    'broken pipe',
    'server closed the connection',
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

# A certificate that the worker does not trust is a trust failure, not an
# outage: it is permanent and must not be retried.
TRUST_MARKERS = (
    'x509',
    'certificate signed by unknown authority',
    'unknown certificate authority',
    'certificate verify failed',
    'certificate has expired',
    'certificate is not valid',
    'certificate is valid for',
    'bad certificate',
    'certificate chain',
    'certificate required',
    'remote error: tls',
    'tls: failed to verify certificate',
)


class Failure(Exception):
    """A classified failure of the inspection.

    The code is stable and machine-readable. The outcome tells a caller
    whether the condition is transient ('retryable') or permanent
    ('blocked'). The message carries no secret.
    """

    def __init__(self, code, message, outcome=BLOCKED):
        super().__init__(message)
        self.code = code
        self.message = message
        self.outcome = outcome


def version(value):
    match = re.match(r'^v?(\d+)\.(\d+)(?:\.|$)', value)
    if not match:
        raise Failure(INVALID_INPUT, 'unrecognized Kubernetes version')
    return tuple(map(int, match.groups()))


def transport_failure(text):
    """Report whether a kubectl failure is a transport failure."""
    lowered = text.lower()
    if any(marker in lowered for marker in TRANSPORT_MARKERS):
        return True
    # The connection ended before an answer arrived. The marker is matched as
    # a word of its own, so an unrelated word cannot be mistaken for it.
    return bool(re.search(r'(?<![0-9A-Za-z])eof(?![0-9A-Za-z])', lowered))


def server_error(text):
    """Report whether the API server answered with an error status.

    The names are the status names the API server reports for the 429 and
    the 5xx range.
    """
    lowered = text.lower()
    match = re.search(r'error from server \((\w+)\)', lowered)
    if match:
        return match.group(1) in SERVER_ERRORS
    return 'the server is currently unable to handle the request' in lowered


def trust_failure(text):
    """Report whether a kubectl failure is a trust failure."""
    lowered = text.lower()
    return any(marker in lowered for marker in TRUST_MARKERS)


def run():
    parser = argparse.ArgumentParser()
    for arg in ('kubeconfig', 'ca', 'node', 'version', 'kubectl', 'state', 'identity', 'kubelet-state', 'etcd-state'):
        parser.add_argument('--' + arg, required=True)
    parser.add_argument('--timeout', type=float, default=20,
                        help='seconds a single kubectl request may take')
    args = parser.parse_args()
    plan = {'schema': 1, 'operation': 'worker-enrollment', 'node': args.node,
            'role': 'worker', 'target_endpoint': '', 'ca_sha256': '', 'version': args.version,
            'fingerprint': '', 'services': ['skal-bootstrap', 'kubelet', 'skal-worker-ready'],
            'outcome': BLOCKED, 'retryable': False, 'error_code': '', 'checks': {},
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
                raise Failure(INVALID_STATE, 'unmanaged or inconsistent worker state')
            if (status / 'established').exists():
                raise Failure(INVALID_STATE, 'worker is established; enrollment plan is not applicable')
            plan['checks']['existingState'] = 'incomplete enrollment'
        else:
            for other in (Path(args.kubelet_state), Path(args.etcd_state)):
                if other.exists() or other.is_symlink():
                    if other.is_symlink() or not other.is_dir() or any(other.iterdir()):
                        raise Failure(INVALID_STATE, 'existing upstream state; adoption is not supported')
            plan['checks']['existingState'] = 'fresh'
        path = Path(args.kubeconfig)
        try:
            info = path.lstat()
        except OSError:
            raise Failure(INVALID_CONFIG, 'the bootstrap kubeconfig could not be read')
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise Failure(INVALID_CONFIG, 'bootstrap kubeconfig must be owned by the service user and mode 0600')
        def kubectl(*command):
            try:
                return subprocess.run([args.kubectl, '--kubeconfig', str(path), '--request-timeout=10s', *command],
                                      capture_output=True, text=True, timeout=args.timeout)
            except subprocess.TimeoutExpired:
                # A request that ran out of time says nothing about the
                # credentials or the local files; the inspection may be
                # repeated.
                raise Failure(TIMEOUT, 'the API request timed out', RETRYABLE)

        def local(result):
            """The kubeconfig is read locally: a command that cannot read it
            is a local failure, not an API outage."""
            if result.returncode != 0:
                raise Failure(INVALID_CONFIG, 'the bootstrap kubeconfig could not be read')
            return result.stdout

        def classify(result):
            """Classify a failed API request.

            A rejected credential and a failed trust check are permanent, a
            transport failure and an error status of the API server are
            transient, and every other failure is permanent.
            """
            message = result.stderr.lower()
            if 'unauthorized' in message:
                return CREDENTIALS_REJECTED, 'bootstrap token was rejected by the API server', BLOCKED
            if 'forbidden' in message:
                return CREDENTIALS_REJECTED, 'bootstrap token is not permitted to perform this request', BLOCKED
            if trust_failure(message):
                return TRUST_FAILED, 'the API server certificate is not trusted', BLOCKED
            if server_error(message):
                return API_UNAVAILABLE, 'the API server could not answer the request', RETRYABLE
            if transport_failure(message):
                return API_UNAVAILABLE, 'the API server could not be reached', RETRYABLE
            return API_ERROR, 'the API server request failed', BLOCKED

        def remote(result):
            """An API request: a transport failure is transient, every other
            failure is permanent."""
            if result.returncode != 0:
                code, message, outcome = classify(result)
                raise Failure(code, message, outcome)
            return result.stdout

        def authorized(result):
            """The authorization check answers with 'yes' or 'no'; a request
            that failed is classified like any other API request."""
            if result.returncode != 0:
                code, message, outcome = classify(result)
                if code == API_ERROR and result.returncode == 1 and result.stdout.strip() == 'no':
                    return False
                raise Failure(code, message, outcome)
            return result.stdout.strip() == 'yes'

        def parse(text, code, message):
            """Decode a response. A response that cannot be decoded is
            classified like the request that produced it."""
            try:
                return json.loads(text)
            except ValueError:
                raise Failure(code, message)

        conf = parse(local(kubectl('config', 'view', '--raw', '--minify', '-o', 'json')),
                      INVALID_CONFIG, 'the bootstrap kubeconfig could not be read')
        clusters, users = conf['clusters'], conf['users']
        if len(clusters) != 1 or len(users) != 1:
            raise Failure(INVALID_CONFIG, 'expected one bootstrap cluster and user')
        cluster, user = clusters[0]['cluster'], users[0]['user']
        if (not cluster.get('server', '').startswith('https://') or
                cluster.get('insecure-skip-tls-verify') is True or
                'proxy-url' in cluster or 'tls-server-name' in cluster or
                set(user) != {'token'} or not isinstance(user['token'], str) or not user['token']):
            raise Failure(INVALID_CONFIG, 'bootstrap requires HTTPS, embedded CA and a token-only user')
        if not cluster.get('certificate-authority-data'):
            raise Failure(INVALID_CONFIG, 'bootstrap kubeconfig must embed the cluster CA')
        endpoint = urlsplit(cluster['server'])
        if (endpoint.scheme != 'https' or not endpoint.hostname or endpoint.username is not None
                or endpoint.password is not None or endpoint.query or endpoint.fragment
                or endpoint.path not in ('', '/')):
            raise Failure(INVALID_CONFIG, 'invalid bootstrap endpoint')
        ca = Path(args.ca).read_bytes()
        try:
            embedded = base64.b64decode(cluster['certificate-authority-data'], validate=True)
        except (TypeError, ValueError):
            raise Failure(INVALID_CONFIG, 'the bootstrap kubeconfig does not carry a valid cluster CA')
        if not ca or embedded != ca:
            raise Failure(TRUST_FAILED, 'bootstrap CA does not match provisioned CA')
        plan['target_endpoint'] = cluster['server']
        plan['ca_sha256'] = hashlib.sha256(ca).hexdigest()
        plan['fingerprint'] = hashlib.sha256(Path(args.identity).read_bytes()).hexdigest()
        plan['checks']['trust'] = 'passed'
        server_version = parse(remote(kubectl('get', '--raw=/version')),
                               API_ERROR, 'the API server returned an unusable version')['gitVersion']
        server, worker = version(server_version), version(args.version)
        max_skew = 2 if worker < (1, 25) else 3
        if worker[0] != server[0] or worker[1] > server[1] or server[1] - worker[1] > max_skew:
            raise Failure(INVALID_INPUT, 'worker Kubernetes version is incompatible with API server')
        plan['apiServerVersion'] = server_version
        plan['checks']['versionSkew'] = 'passed'
        user_info = parse(remote(kubectl('auth', 'whoami', '-o', 'json')),
                          API_ERROR, 'the API server returned an unusable identity')['status']['userInfo']
        if (not user_info.get('username', '').startswith('system:bootstrap:') or
                'system:bootstrappers' not in user_info.get('groups', [])):
            raise Failure(IDENTITY_MISMATCH, 'bootstrap credential has an unexpected identity')
        plan['checks']['identity'] = 'passed'
        for verb in ('create', 'get', 'watch'):
            if not authorized(kubectl('auth', 'can-i', verb, 'certificatesigningrequests.certificates.k8s.io')):
                raise Failure(CREDENTIALS_REJECTED, 'bootstrap token lacks required CSR authorization')
        plan['checks']['authorization'] = 'passed'
        plan['outcome'] = READY
    except Failure as exc:
        # Do not print subprocess output: it may contain credentials.
        plan['outcome'] = exc.outcome
        plan['error'] = exc.message
        plan['error_code'] = exc.code
        plan['retryable'] = exc.outcome == RETRYABLE
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        # An unclassified local failure is permanent and fails closed.
        plan['error'] = 'preflight input or API request failed'
        plan['error_code'] = INVALID_INPUT
    print(json.dumps(plan, sort_keys=True))
    if plan['outcome'] == READY:
        return 0
    return 75 if plan['outcome'] == RETRYABLE else 1

if __name__ == '__main__':
    sys.exit(run())

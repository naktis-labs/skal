#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Maintain one node-local worker operation. Inputs and outputs are JSON.

The record is the node-local representation of an operation state machine. It
holds the operation identifier, kind, target identity, a non-secret
configuration fingerprint, the phase, the last verified observation, bounded
historical entries and the outcome. It never holds secrets.
"""

import argparse
import datetime
import fcntl
import json
import os
import re
import stat
import sys
import uuid
from urllib.parse import urlsplit

FIELDS = {'node', 'target_endpoint', 'ca_sha256', 'version', 'fingerprint'}
NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,252}$')
HEX = re.compile(r'^[0-9a-f]{64}$')
REASON = re.compile(r'^[a-z][a-z0-9_]{0,63}$')
BOOTSTRAP_MARKERS = ('identity.json', 'status')

# ADR-0018: pending, running, completed, failed and recovery-required are
# distinct outcomes and are never collapsed into each other.
PENDING = 'pending'
RUNNING = 'running'
COMPLETED = 'completed'
FAILED = 'failed'
RECOVERY = 'recovery_required'
PHASES = (PENDING, RUNNING, COMPLETED, FAILED, RECOVERY)
HISTORY_LIMIT = 16
ARCHIVE_LIMIT = 4


class LifecycleError(Exception):
    def __init__(self, outcome, message):
        self.outcome = outcome
        self.message = message


def reject(message, outcome='invalid_input'):
    raise LifecycleError(outcome, message)


def timestamp():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def payload(expected):
    try:
        data = json.load(sys.stdin)
    except (ValueError, UnicodeError):
        reject('Expected a JSON object on stdin')
    if not isinstance(data, dict) or set(data) != expected:
        reject('Unexpected or missing input fields')
    if any(not isinstance(value, str) or not value.strip() for value in data.values()):
        reject('Input fields must be nonempty strings')
    return data


def identity(data):
    if not all(NAME.fullmatch(data[key]) for key in ('node', 'version')):
        reject('Invalid node or version')
    if not all(HEX.fullmatch(data[key]) for key in ('ca_sha256', 'fingerprint')):
        reject('Hashes must be lowercase SHA256 hex')
    try:
        endpoint = urlsplit(data['target_endpoint'])
        if (endpoint.scheme != 'https' or not endpoint.hostname or endpoint.username is not None
                or endpoint.password is not None or endpoint.query or endpoint.fragment
                or endpoint.path not in ('', '/') or endpoint.port is not None and not 1 <= endpoint.port <= 65535):
            reject('Invalid target endpoint')
    except ValueError:
        reject('Invalid target endpoint')


def valid_history(record):
    history = record.get('history')
    if not isinstance(history, list) or not history or len(history) > HISTORY_LIMIT:
        return False
    for entry in history:
        if not isinstance(entry, dict) or set(entry) != {'phase', 'at'}:
            return False
        if entry['phase'] not in PHASES or not isinstance(entry['at'], str) or not entry['at']:
            return False
    return True


def valid_archived(record):
    """An archived record keeps the evidence of an earlier attempt."""
    if not isinstance(record, dict) or record.get('schema_version') != 1:
        return False
    if record.get('phase') not in PHASES or record.get('outcome') != record.get('phase'):
        return False
    if not isinstance(record.get('identity'), dict) or set(record['identity']) != FIELDS:
        return False
    if not isinstance(record.get('operation_id'), str) or not valid_history(record):
        return False
    return True


def load(directory):
    try:
        fd = os.open('operation.json', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            reject('Unsafe operation record', RECOVERY)
        with os.fdopen(fd, 'r') as stream:
            fd = None
            record = json.load(stream)
    except (ValueError, UnicodeError):
        reject('Invalid operation record', RECOVERY)
    finally:
        if fd is not None:
            os.close(fd)
    if (not isinstance(record, dict) or type(record.get('schema_version')) is not int
            or record['schema_version'] != 1 or record.get('phase') not in PHASES
            or record.get('kind') != 'worker-enrollment' or record.get('outcome') != record['phase']
            or not isinstance(record.get('identity'), dict) or set(record['identity']) != FIELDS
            or not isinstance(record.get('operation_id'), str)):
        reject('Unsupported or invalid operation record', RECOVERY)
    try:
        if any(not isinstance(value, str) or not value.strip() for value in record['identity'].values()):
            raise ValueError()
        identity(record['identity'])
        uuid.UUID(record['operation_id'])
        if not record.get('created_at') or not record.get('updated_at') or not valid_history(record):
            raise ValueError()
        if record['phase'] == COMPLETED:
            evidence = record.get('evidence')
            if (not isinstance(evidence, dict) or set(evidence) != {'node_uid', 'node'}
                    or not isinstance(evidence['node_uid'], str) or not NAME.fullmatch(evidence['node_uid'])
                    or not isinstance(evidence['node'], str) or not NAME.fullmatch(evidence['node'])):
                raise ValueError()
        if record['phase'] in (FAILED, RECOVERY):
            reason = record.get('failure_reason')
            if not isinstance(reason, str) or not REASON.fullmatch(reason):
                raise ValueError()
        if record['phase'] == PENDING:
            reason = record.get('pending_reason')
            if not isinstance(reason, str) or not REASON.fullmatch(reason):
                raise ValueError()
        archived = record.get('previous_operations')
        if archived is not None:
            if not isinstance(archived, list) or len(archived) > ARCHIVE_LIMIT:
                raise ValueError()
            if any(not valid_archived(entry) for entry in archived):
                raise ValueError()
    except (ValueError, LifecycleError):
        reject('Invalid operation record', RECOVERY)
    return record


def save(directory, record):
    """Publish the record atomically inside the opened state directory."""
    name = '.operation-%s' % os.urandom(8).hex()
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(record, stream, sort_keys=True, separators=(',', ':'))
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, 'operation.json', src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(name, dir_fd=directory)
        except FileNotFoundError:
            pass


def open_state(directory_path, command):
    """Open the lifecycle directory. It is never created by this tool."""
    try:
        directory = os.open(directory_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        if command == 'status':
            return None
        reject('Lifecycle state directory is missing; provision it before use')
    info = os.fstat(directory)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        os.close(directory)
        reject('Unsafe state directory ownership or permissions', RECOVERY)
    try:
        for entry in os.listdir(directory):
            if entry in BOOTSTRAP_MARKERS:
                reject('Refusing to use a bootstrap state directory', RECOVERY)
    except OSError:
        os.close(directory)
        raise
    return directory


def open_coordination_lock(path, state_lock=None):
    """Open the node-wide lock shared with the bootstrap script."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
        os.close(fd)
        reject('Coordination lock is not a regular file owned by this user')
    if state_lock is not None and (info.st_dev, info.st_ino) == state_lock:
        os.close(fd)
        reject('Coordination lock must differ from the state lock')
    os.fchmod(fd, 0o600)
    return fd


def archive(record):
    """Keep the evidence of an earlier attempt without its own archive."""
    return {key: value for key, value in record.items() if key != 'previous_operations'}


def keep_archived(record, entry):
    """Add an archived attempt to the bounded archive of the record."""
    previous = (record.get('previous_operations') or []) + [entry]
    return previous[-ARCHIVE_LIMIT:]


def escalate(record, reason):
    """Record that the operation cannot continue without explicit recovery."""
    if record['phase'] == RECOVERY:
        return record
    record['failure_reason'] = reason
    record['phase'] = RECOVERY
    record['outcome'] = RECOVERY
    record.pop('pending_reason', None)
    record['updated_at'] = timestamp()
    record['history'] = (record['history'] + [{'phase': RECOVERY, 'at': record['updated_at']}])[-HISTORY_LIMIT:]
    return record


def start(record, data):
    """Begin or retry an operation. The identity is immutable per operation.

    Returns the record to store and, when the operation is refused, the
    reason for the refusal. A refusal is persisted: the operator must see
    that the operation needs explicit recovery.
    """
    previous = []
    if record is not None:
        if record['identity'] == data and record['phase'] in (RUNNING, PENDING, COMPLETED):
            # An identical, unfinished or finished operation is not restarted.
            return record, None
        if (record['phase'] == RECOVERY and record.get('failure_reason') == 'identity_changed'
                and record['identity'] == data):
            # The operation was escalated because a different identity was
            # offered. The recorded identity is restored, so the operator
            # reconciled the state unambiguously and the attempt continues.
            previous = keep_archived(record, archive(record))
        elif record['phase'] == FAILED:
            # A failed operation keeps its evidence: the failed attempt is
            # archived before the record is retried or escalated, so the
            # reason of the failure is never overwritten.
            previous = keep_archived(record, archive(record))
            if record['identity'] != data:
                # A different identity cannot continue a failed operation. The
                # escalation names the recovery requirement, and the failure
                # evidence stays in the archive.
                escalate(record, 'identity_changed')
                record['previous_operations'] = previous
                return record, 'Existing operation requires recovery'
        else:
            if record['phase'] == RECOVERY:
                return record, 'The operation requires explicit recovery'
            escalate(record, 'identity_changed')
            return record, 'Existing operation requires recovery'
    now = timestamp()
    started = {'schema_version': 1, 'kind': 'worker-enrollment', 'operation_id': str(uuid.uuid4()),
               'identity': data, 'phase': RUNNING, 'outcome': RUNNING,
               'created_at': now, 'updated_at': now, 'history': [{'phase': RUNNING, 'at': now}]}
    if previous:
        started['previous_operations'] = previous
    return started, None


def advance(record, command, data):
    """Move a running operation to its next phase."""
    phase = record['phase']
    if command == 'complete':
        if phase == COMPLETED:
            if record.get('evidence') == data:
                return record
            reject('The operation already completed with other evidence', RECOVERY)
        if phase not in (RUNNING, PENDING):
            reject('No running operation', RECOVERY)
        if data['node'] != record['identity']['node']:
            reject('Observed node does not match operation', RECOVERY)
        record['evidence'] = data
        record['phase'] = COMPLETED
        record.pop('pending_reason', None)
        record.pop('failure_reason', None)
    elif command == 'pending':
        if phase == PENDING:
            if record.get('pending_reason') == data['reason']:
                return record
            record['pending_reason'] = data['reason']
            record['updated_at'] = timestamp()
            return record
        if phase != RUNNING:
            reject('No running operation', RECOVERY)
        record['pending_reason'] = data['reason']
        record['phase'] = PENDING
    elif command == 'fail':
        if phase == FAILED:
            if record.get('failure_reason') == data['reason']:
                return record
            reject('The operation already failed with another reason', RECOVERY)
        if phase not in (RUNNING, PENDING):
            reject('No running operation', RECOVERY)
        record['failure_reason'] = data['reason']
        record['phase'] = FAILED
        record.pop('pending_reason', None)
    else:
        if phase == RECOVERY:
            if record.get('failure_reason') == data['reason']:
                return record
            reject('The operation already requires recovery', RECOVERY)
        # Recovery is the strongest outcome: it may escalate from any phase,
        # including an operation that was believed to be complete.
        record['failure_reason'] = data['reason']
        record['phase'] = RECOVERY
        record.pop('pending_reason', None)
    record['outcome'] = record['phase']
    record['updated_at'] = timestamp()
    record['history'] = (record['history'] + [{'phase': record['phase'], 'at': record['updated_at']}])[-HISTORY_LIMIT:]
    return record


def run(directory_path, command, coordination_lock, coordination_held=False):
    if command == 'start':
        data = payload(FIELDS)
        identity(data)
    elif command == 'complete':
        data = payload({'node_uid', 'node'})
        if not NAME.fullmatch(data['node_uid']):
            reject('Invalid observed node UID')
    elif command in ('fail', 'recovery', 'pending'):
        data = payload({'reason'})
        if not REASON.fullmatch(data['reason']):
            reject('Reason must be a nonsecret error code')
    else:
        data = None

    if command != 'status' and not coordination_lock:
        reject('Mutating commands require an explicit coordination lock')

    directory = open_state(directory_path, command)
    if directory is None:
        return {'outcome': 'not_found'}
    coordination = None
    lock = None
    try:
        try:
            flags = os.O_RDONLY if command == 'status' else os.O_CREAT | os.O_RDWR
            lock = os.open('.lock', flags | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        except FileNotFoundError:
            lock = None
            if command == 'status' and load(directory) is None:
                return {'outcome': 'not_found'}
            reject('Missing state lock', RECOVERY)
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            reject('Unsafe state lock', RECOVERY)
        state_lock = (info.st_dev, info.st_ino)
        if coordination_lock and command != 'status':
            coordination = open_coordination_lock(coordination_lock, state_lock)
            if coordination_held:
                # The caller holds the node lock for this critical section.
                # The claim is verified: the lock must be unavailable here.
                try:
                    fcntl.flock(coordination, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    pass
                else:
                    reject('The coordination lock is not held by the caller')
            else:
                fcntl.flock(coordination, fcntl.LOCK_EX)
        fcntl.flock(lock, fcntl.LOCK_SH if command == 'status' else fcntl.LOCK_EX)
        record = load(directory)
        if command == 'status':
            return record if record is not None else {'outcome': 'not_found'}
        if command == 'start':
            record, refusal = start(record, data)
            if refusal:
                # The refusal is persisted so that the durable record names
                # the recovery requirement instead of the previous phase.
                save(directory, record)
                reject(refusal, RECOVERY)
        else:
            if record is None:
                reject('No operation to update', RECOVERY)
            record = advance(record, command, data)
        save(directory, record)
        return record
    finally:
        if coordination is not None:
            os.close(coordination)
        if lock is not None:
            os.close(lock)
        os.close(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory')
    parser.add_argument('command', choices=('start', 'status', 'pending', 'complete', 'fail', 'recovery'))
    parser.add_argument('--coordination-lock')
    parser.add_argument('--coordination-lock-held', action='store_true',
                        help='the calling process already holds the coordination lock')
    args = parser.parse_args()
    try:
        result = run(args.directory, args.command, args.coordination_lock, args.coordination_lock_held)
    except LifecycleError as error:
        print(json.dumps({'outcome': error.outcome, 'error': error.message}))
        return 2
    except OSError:
        print(json.dumps({'outcome': RECOVERY, 'error': 'State I/O error'}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())

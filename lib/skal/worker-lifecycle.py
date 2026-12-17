#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Maintain one node-local worker operation. Inputs and outputs are JSON."""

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
BOOTSTRAP_MARKERS = ('identity.json', 'status')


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


def load(directory):
    try:
        fd = os.open('operation.json', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            reject('Unsafe operation record', 'recovery_required')
        with os.fdopen(fd, 'r') as stream:
            fd = None
            record = json.load(stream)
    except (ValueError, UnicodeError):
        reject('Invalid operation record', 'recovery_required')
    finally:
        if fd is not None:
            os.close(fd)
    if (not isinstance(record, dict) or type(record.get('schema_version')) is not int
            or record['schema_version'] != 1 or record.get('phase') not in ('running', 'completed', 'failed')
            or record.get('kind') != 'worker-enrollment' or record.get('outcome') != record['phase']
            or not isinstance(record.get('identity'), dict) or set(record['identity']) != FIELDS
            or not isinstance(record.get('history'), list) or not isinstance(record.get('operation_id'), str)):
        reject('Unsupported or invalid operation record', 'recovery_required')
    try:
        if any(not isinstance(value, str) or not value.strip() for value in record['identity'].values()):
            raise ValueError()
        identity(record['identity'])
        uuid.UUID(record['operation_id'])
        if not record.get('created_at') or not record.get('updated_at') or not record['history'] or len(record['history']) > 16:
            raise ValueError()
        if any(not isinstance(entry, dict) or set(entry) != {'phase', 'at'} or entry['phase'] not in
               ('running', 'completed', 'failed') for entry in record['history']):
            raise ValueError()
    except (ValueError, LifecycleError):
        reject('Invalid operation record', 'recovery_required')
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
        reject('Unsafe state directory ownership or permissions', 'recovery_required')
    try:
        for entry in os.listdir(directory):
            if entry in BOOTSTRAP_MARKERS:
                reject('Refusing to use a bootstrap state directory', 'recovery_required')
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


def run(directory_path, command, coordination_lock):
    if command == 'start':
        data = payload(FIELDS)
        identity(data)
    elif command == 'complete':
        data = payload({'node_uid', 'node'})
        if not NAME.fullmatch(data['node_uid']):
            reject('Invalid observed node UID')
    elif command == 'fail':
        data = payload({'reason'})
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', data['reason']):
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
            reject('Missing state lock', 'recovery_required')
        info = os.fstat(lock)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            reject('Unsafe state lock', 'recovery_required')
        state_lock = (info.st_dev, info.st_ino)
        if coordination_lock and command != 'status':
            coordination = open_coordination_lock(coordination_lock, state_lock)
            fcntl.flock(coordination, fcntl.LOCK_EX)
        fcntl.flock(lock, fcntl.LOCK_SH if command == 'status' else fcntl.LOCK_EX)
        record = load(directory)
        if command == 'status':
            return record if record is not None else {'outcome': 'not_found'}
        if command == 'start':
            previous = []
            if record is not None:
                if record['phase'] == 'running' and record['identity'] == data:
                    return record
                if record['phase'] == 'failed' and record['identity'] == data:
                    # A failed operation is retryable with the same identity:
                    # the failure evidence is kept, not overwritten.
                    previous = [record]
                else:
                    reject('Existing operation requires recovery', 'recovery_required')
            now = timestamp()
            record = {'schema_version': 1, 'kind': 'worker-enrollment', 'operation_id': str(uuid.uuid4()),
                      'identity': data, 'phase': 'running', 'outcome': 'running',
                      'created_at': now, 'updated_at': now, 'history': [{'phase': 'running', 'at': now}]}
            if previous:
                record['previous_operations'] = previous
        else:
            if record is not None and record['phase'] != 'running':
                # Terminal outcomes are idempotent for the same evidence.
                if command == 'complete' and record['phase'] == 'completed' and record.get('evidence') == data:
                    return record
                if command == 'fail' and record['phase'] == 'failed' and record.get('failure_reason') == data['reason']:
                    return record
                reject('No running operation', 'recovery_required')
            if record is None:
                reject('No running operation', 'recovery_required')
            if command == 'complete':
                if data['node'] != record['identity']['node']:
                    reject('Observed node does not match operation', 'recovery_required')
                record['evidence'] = data
                record['phase'] = 'completed'
            else:
                record['failure_reason'] = data['reason']
                record['phase'] = 'failed'
            record['outcome'] = record['phase']
            record['updated_at'] = timestamp()
            record['history'] = (record['history'] + [{'phase': record['phase'], 'at': record['updated_at']}])[-16:]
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
    parser.add_argument('command', choices=('start', 'status', 'complete', 'fail'))
    parser.add_argument('--coordination-lock')
    args = parser.parse_args()
    try:
        result = run(args.directory, args.command, args.coordination_lock)
    except LifecycleError as error:
        print(json.dumps({'outcome': error.outcome, 'error': error.message}))
        return 2
    except OSError:
        print(json.dumps({'outcome': 'recovery_required', 'error': 'State I/O error'}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())

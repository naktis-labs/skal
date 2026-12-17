import json
import fcntl
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

SCRIPT = pathlib.Path(os.environ.get('SKAL_WORKER_LIFECYCLE', pathlib.Path(__file__).resolve().parents[1] / 'lib/skal/worker-lifecycle.py'))
IDENTITY = {'node': 'worker-1', 'target_endpoint': 'https://control:6443',
            'ca_sha256': 'a' * 64, 'version': 'v1', 'fingerprint': 'b' * 64}


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = pathlib.Path(self.tmp.name) / 'state'
        self.directory.mkdir(mode=0o700)

    def run_cli(self, command, payload=None, lock='default'):
        command_line = [sys.executable, str(SCRIPT), str(self.directory), command]
        if lock == 'default':
            lock = self.directory.parent / '.skal-bootstrap.lock'
        if lock is not None:
            command_line += ['--coordination-lock', str(lock)]
        result = subprocess.run(command_line,
                                input=json.dumps(payload) if payload is not None else '',
                                text=True, capture_output=True)
        return result, json.loads(result.stdout)

    def start(self):
        result, record = self.run_cli('start', IDENTITY)
        self.assertEqual(result.returncode, 0, result.stderr)
        return record

    def test_status_does_not_create_state(self):
        missing = self.directory.parent / 'absent'
        result = subprocess.run([sys.executable, str(SCRIPT), str(missing), 'status'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['outcome'], 'not_found')
        self.assertFalse(missing.exists())

    def test_status_empty_directory_is_not_found(self):
        result, record = self.run_cli('status')
        self.assertEqual(result.returncode, 0)
        self.assertEqual(record['outcome'], 'not_found')
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_status_missing_lock_with_record_requires_recovery(self):
        self.start()
        (self.directory / '.lock').unlink()
        result, record = self.run_cli('status')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(record['outcome'], 'recovery_required')

    def test_start_retry_is_idempotent_and_a_mismatch_escalates(self):
        first = self.start()
        result, retry = self.run_cli('start', IDENTITY)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(first, retry)
        changed = dict(IDENTITY, version='v2')
        result, error = self.run_cli('start', changed)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'recovery_required')
        # The refusal is durable: the record names the recovery requirement
        # and keeps the identity that was actually recorded.
        record = self.run_cli('status')[1]
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['outcome'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'identity_changed')
        self.assertEqual(record['identity'], IDENTITY)

    def test_completion_requires_matching_observed_evidence(self):
        original = self.start()
        for evidence in ({}, {'node_uid': '', 'node': 'worker-1'}, {'node_uid': 'uid', 'node': 'other'}):
            result, _ = self.run_cli('complete', evidence)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.run_cli('status')[1], original)
        result, done = self.run_cli('complete', {'node_uid': 'uid', 'node': 'worker-1'})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(done['phase'], 'completed')
        self.assertEqual(done['evidence']['node_uid'], 'uid')

    def test_record_identifies_operation_and_outcome(self):
        record = self.start()
        self.assertEqual(record['kind'], 'worker-enrollment')
        self.assertEqual(record['outcome'], 'running')
        _, record = self.run_cli('complete', {'node_uid': 'uid', 'node': IDENTITY['node']})
        self.assertEqual(record['outcome'], 'completed')

    def test_unsupported_operation_kind_fails_closed(self):
        self.start()
        path = self.directory / 'operation.json'
        record = json.loads(path.read_text())
        record['kind'] = 'future-operation'
        path.write_text(json.dumps(record))
        result, error = self.run_cli('status')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'recovery_required')

    def test_mutation_waits_for_shared_bootstrap_lock(self):
        lock_path = self.directory.parent / '.skal-bootstrap.lock'
        with lock_path.open('w') as lock:
            lock_path.chmod(0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
            process = subprocess.Popen([sys.executable, str(SCRIPT), str(self.directory),
                                        'start', '--coordination-lock', str(lock_path)],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True)
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    process.communicate(json.dumps(IDENTITY), timeout=0.5)
                self.assertFalse((self.directory / 'operation.json').exists())
                fcntl.flock(lock, fcntl.LOCK_UN)
                out, err = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 0, err)
                self.assertEqual(json.loads(out)['phase'], 'running')
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()

    def test_status_does_not_create_coordination_lock(self):
        lock_path = self.directory.parent / 'absent.lock'
        result = subprocess.run([sys.executable, str(SCRIPT), str(self.directory),
                                 'status', '--coordination-lock', str(lock_path)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['outcome'], 'not_found')
        self.assertFalse(lock_path.exists())

    def test_mutation_requires_explicit_coordination_lock(self):
        result, error = self.run_cli('start', IDENTITY, lock=None)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'invalid_input')
        self.assertFalse((self.directory / 'operation.json').exists())

    def test_refuses_bootstrap_state_directory(self):
        (self.directory / 'identity.json').write_text('{}')
        result, error = self.run_cli('start', IDENTITY)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('state directory', error['error'])

    def test_status_uses_shared_lock(self):
        self.start()
        lock = open(self.directory / '.lock', 'r')
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_SH)
        result, record = self.run_cli('status')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(record['phase'], 'running')

    def test_fail_is_idempotent(self):
        self.start()
        first = self.run_cli('fail', {'reason': 'preflight_failed'})
        second = self.run_cli('fail', {'reason': 'preflight_failed'})
        self.assertEqual(first[0].returncode, 0)
        self.assertEqual(second[0].returncode, 0)
        self.assertEqual(first[1], second[1])

    def test_coordination_lock_equal_to_state_lock_is_rejected(self):
        result, error = self.run_cli('start', IDENTITY, lock=self.directory / '.lock')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'invalid_input')

    def test_coordination_lock_permissions_are_normalized(self):
        lock_path = self.directory.parent / '.skal-bootstrap.lock'
        lock_path.write_text('')
        lock_path.chmod(0o644)
        result, _ = self.run_cli('start', IDENTITY, lock=lock_path)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(lock_path.stat().st_mode & 0o777, 0o600)

    def test_completed_operation_retries_identically(self):
        self.start()
        evidence = {'node_uid': 'uid', 'node': IDENTITY['node']}
        result, first = self.run_cli('complete', evidence)
        self.assertEqual(result.returncode, 0)
        result, second = self.run_cli('complete', evidence)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(first, second)
        result, _ = self.run_cli('complete', dict(evidence, node_uid='changed'))
        self.assertNotEqual(result.returncode, 0)

    def test_retry_after_failure_archives_the_previous_operation(self):
        self.start()
        failed = self.run_cli('fail', {'reason': 'bootstrap_failed'})
        self.assertEqual(failed[0].returncode, 0)
        result, record = self.run_cli('start', IDENTITY)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(record['phase'], 'running')
        self.assertNotEqual(record['operation_id'], failed[1]['operation_id'])
        self.assertEqual(len(record['previous_operations']), 1)
        self.assertEqual(record['previous_operations'][0]['outcome'], 'failed')
        self.assertEqual(record['previous_operations'][0]['failure_reason'], 'bootstrap_failed')

    def test_retry_after_failure_with_changed_identity_requires_recovery(self):
        self.start()
        self.run_cli('fail', {'reason': 'bootstrap_failed'})
        result, error = self.run_cli('start', dict(IDENTITY, version='v2'))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'recovery_required')

    def test_identity_change_after_failure_archives_the_failure_evidence(self):
        self.start()
        failed = self.run_cli('fail', {'reason': 'bootstrap_failed'})
        self.assertEqual(failed[0].returncode, 0)
        result, error = self.run_cli('start', dict(IDENTITY, version='v2'))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'recovery_required')
        # The record names the recovery requirement the operator has to act on.
        record = self.run_cli('status')[1]
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['outcome'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'identity_changed')
        # The evidence of the failed attempt is archived, never overwritten.
        archived = record.get('previous_operations', [])
        self.assertEqual(len(archived), 1)
        self.assertEqual(archived[0]['phase'], 'failed')
        self.assertEqual(archived[0]['outcome'], 'failed')
        self.assertEqual(archived[0]['failure_reason'], 'bootstrap_failed')
        self.assertEqual(archived[0]['operation_id'], failed[1]['operation_id'])
        self.assertEqual(archived[0]['identity'], IDENTITY)
        self.assertNotIn('previous_operations', archived[0])

    def test_the_archived_failure_evidence_survives_a_resumed_attempt(self):
        self.start()
        self.run_cli('fail', {'reason': 'bootstrap_failed'})
        self.run_cli('start', dict(IDENTITY, version='v2'))
        # The operator restores the recorded identity: the attempt continues.
        result, record = self.run_cli('start', IDENTITY)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(record['phase'], 'running')
        reasons = [entry.get('failure_reason') for entry in record.get('previous_operations', [])]
        self.assertIn('bootstrap_failed', reasons)
        self.assertLessEqual(len(record['previous_operations']), 4)

    def test_the_escalation_archive_stays_bounded(self):
        self.start()
        for _ in range(6):
            self.run_cli('fail', {'reason': 'bootstrap_failed'})
            self.run_cli('start', dict(IDENTITY, version='v2'))
            self.run_cli('start', IDENTITY)
        record = self.run_cli('status')[1]
        self.assertLessEqual(len(record['previous_operations']), 4)

    def test_complete_uses_recorded_identity(self):
        self.start()
        result, record = self.run_cli('complete', {'node_uid': 'uid-1', 'node': 'worker-1'})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(record['evidence']['node_uid'], 'uid-1')
        self.assertEqual(record['identity'], IDENTITY)

    def test_complete_rejects_node_mismatch(self):
        self.start()
        result, error = self.run_cli('complete', {'node_uid': 'uid-1', 'node': 'other'})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'recovery_required')

    def test_complete_rejects_empty_node_uid(self):
        self.start()
        result, error = self.run_cli('complete', {'node_uid': '', 'node': 'worker-1'})
        self.assertNotEqual(result.returncode, 0)

    def test_unknown_schema_fails_closed(self):
        self.start()
        path = self.directory / 'operation.json'
        data = json.loads(path.read_text())
        data['schema_version'] = 999
        path.write_text(json.dumps(data))
        before = path.read_bytes()
        for command in ('status', 'start', 'fail'):
            result, error = self.run_cli(command, IDENTITY if command == 'start' else {'reason': 'failed'})
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(error['outcome'], 'recovery_required')
            self.assertEqual(path.read_bytes(), before)

    def test_an_unknown_phase_is_refused(self):
        # An older generation of the tool meets a record with a phase it does
        # not know. It must refuse instead of guessing.
        self.start()
        path = self.directory / 'operation.json'
        data = json.loads(path.read_text())
        data['phase'] = 'awaiting_approval'
        data['outcome'] = 'awaiting_approval'
        path.write_text(json.dumps(data))
        before = path.read_bytes()
        result, error = self.run_cli('status')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'recovery_required')
        result, error = self.run_cli('fail', {'reason': 'verification_failed'})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_bytes(), before)

    def test_permissions_atomic_replacement_and_no_secrets(self):
        self.start()
        path = self.directory / 'operation.json'
        old_inode = path.stat().st_ino
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        result, _ = self.run_cli('fail', {'reason': 'verification_failed'})
        self.assertEqual(result.returncode, 0)
        self.assertNotEqual(path.stat().st_ino, old_inode)
        self.assertEqual(list(self.directory.glob('.operation-*')), [])
        result, _ = self.run_cli('start', dict(IDENTITY, token='secret'))
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('secret', path.read_text())

    def test_concurrent_starts_do_not_overwrite(self):
        lock = self.directory.parent / '.skal-bootstrap.lock'
        processes = [subprocess.Popen([sys.executable, str(SCRIPT), str(self.directory), 'start',
                                       '--coordination-lock', str(lock)],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True) for _ in range(8)]
        results = [proc.communicate(json.dumps(IDENTITY)) for proc in processes]
        self.assertTrue(all(proc.returncode == 0 for proc in processes), results)
        records = [json.loads(out) for out, _ in results]
        self.assertTrue(all(record == records[0] for record in records))

    def test_malformed_record_is_not_overwritten(self):
        self.start()
        path = self.directory / 'operation.json'
        record = json.loads(path.read_text())
        record['identity']['node'] = None
        path.write_text(json.dumps(record))
        before = path.read_bytes()
        result, error = self.run_cli('fail', {'reason': 'failed'})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'recovery_required')
        self.assertEqual(path.read_bytes(), before)

    def test_fail_is_terminal_and_distinct(self):
        self.start()
        result, record = self.run_cli('fail', {'reason': 'verification_failed'})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(record['phase'], 'failed')
        self.assertEqual(record['failure_reason'], 'verification_failed')
        result, error = self.run_cli('start', dict(IDENTITY, fingerprint='c' * 64))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'recovery_required')

    def test_pending_is_distinct_from_running_and_idempotent(self):
        self.start()
        result, record = self.run_cli('pending', {'reason': 'registration_pending'})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(record['phase'], 'pending')
        self.assertEqual(record['outcome'], 'pending')
        self.assertEqual(record['pending_reason'], 'registration_pending')
        again = self.run_cli('pending', {'reason': 'registration_pending'})
        self.assertEqual(again[0].returncode, 0)
        self.assertEqual(again[1], record)

    def test_pending_keeps_the_history_bounded(self):
        self.start()
        for _ in range(40):
            result, record = self.run_cli('pending', {'reason': 'registration_pending'})
            self.assertEqual(result.returncode, 0)
        self.assertLessEqual(len(record['history']), 16)

    def test_pending_operation_can_be_completed(self):
        self.start()
        self.run_cli('pending', {'reason': 'registration_pending'})
        result, record = self.run_cli('complete', {'node_uid': 'uid', 'node': IDENTITY['node']})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(record['phase'], 'completed')
        self.assertNotIn('pending_reason', record)

    def test_recovery_escalates_from_a_completed_operation(self):
        self.start()
        self.run_cli('complete', {'node_uid': 'uid', 'node': IDENTITY['node']})
        result, record = self.run_cli('recovery', {'reason': 'node_uid_changed'})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(record['phase'], 'recovery_required')
        self.assertEqual(record['failure_reason'], 'node_uid_changed')
        self.assertEqual(record['evidence']['node_uid'], 'uid')

    def test_recovery_is_idempotent_and_not_downgradable(self):
        self.start()
        self.run_cli('recovery', {'reason': 'node_uid_changed'})
        again = self.run_cli('recovery', {'reason': 'node_uid_changed'})
        self.assertEqual(again[0].returncode, 0)
        self.assertEqual(again[1]['phase'], 'recovery_required')
        other = self.run_cli('recovery', {'reason': 'other_reason'})
        self.assertNotEqual(other[0].returncode, 0)
        self.assertEqual(other[1]['outcome'], 'recovery_required')

    def test_start_after_recovery_requires_explicit_recovery(self):
        self.start()
        self.run_cli('recovery', {'reason': 'node_uid_changed'})
        result, error = self.run_cli('start', IDENTITY)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'recovery_required')

    def test_an_identity_escalation_can_be_resumed_with_the_recorded_identity(self):
        self.start()
        result, error = self.run_cli('start', dict(IDENTITY, version='v2'))
        self.assertNotEqual(result.returncode, 0)
        escalated = self.run_cli('status')[1]
        self.assertEqual(escalated['phase'], 'recovery_required')
        self.assertEqual(escalated['failure_reason'], 'identity_changed')
        # The operator restored the recorded identity: the attempt continues
        # and the escalation is archived, not overwritten.
        result, record = self.run_cli('start', IDENTITY)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(record['phase'], 'running')
        self.assertEqual(record['identity'], IDENTITY)
        self.assertEqual(len(record['previous_operations']), 1)
        self.assertEqual(record['previous_operations'][0]['phase'], 'recovery_required')
        self.assertEqual(record['previous_operations'][0]['failure_reason'], 'identity_changed')

    def test_an_identity_escalation_does_not_admit_a_different_identity(self):
        self.start()
        self.run_cli('start', dict(IDENTITY, version='v2'))
        result, error = self.run_cli('start', dict(IDENTITY, version='v3'))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'recovery_required')
        self.assertEqual(self.run_cli('status')[1]['phase'], 'recovery_required')

    def test_fail_cannot_replace_a_completed_operation(self):
        self.start()
        self.run_cli('complete', {'node_uid': 'uid', 'node': IDENTITY['node']})
        result, error = self.run_cli('fail', {'reason': 'verification_failed'})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(error['outcome'], 'recovery_required')

    def test_archived_operations_are_bounded(self):
        self.start()
        for _ in range(10):
            self.run_cli('fail', {'reason': 'bootstrap_failed'})
            result, record = self.run_cli('start', IDENTITY)
            self.assertEqual(result.returncode, 0)
        self.assertLessEqual(len(record['previous_operations']), 4)
        for entry in record['previous_operations']:
            self.assertNotIn('previous_operations', entry)

    def test_reason_must_be_a_nonsecret_code(self):
        self.start()
        for reason in ('', 'Not A Code', 'token=secret', 'A' * 100):
            result, error = self.run_cli('fail', {'reason': reason})
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(error['outcome'], 'invalid_input')

    def test_a_held_coordination_lock_is_accepted(self):
        lock_path = self.directory.parent / '.skal-bootstrap.lock'
        with lock_path.open('w') as lock:
            lock_path.chmod(0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = subprocess.run([sys.executable, str(SCRIPT), str(self.directory), 'start',
                                     '--coordination-lock', str(lock_path),
                                     '--coordination-lock-held'],
                                    input=json.dumps(IDENTITY), capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout)['phase'], 'running')

    def test_a_claimed_held_lock_that_is_free_is_refused(self):
        lock_path = self.directory.parent / '.skal-bootstrap.lock'
        result = subprocess.run([sys.executable, str(SCRIPT), str(self.directory), 'start',
                                 '--coordination-lock', str(lock_path),
                                 '--coordination-lock-held'],
                                input=json.dumps(IDENTITY), capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['outcome'], 'invalid_input')
        self.assertFalse((self.directory / 'operation.json').exists())


if __name__ == '__main__':
    unittest.main()

#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The worker enrollment retry repeats only transient failures."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RETRY = Path(os.environ.get('SKAL_WORKER_ENROLL_RETRY', ROOT / 'lib/skal/worker-enroll-retry.sh'))

FAKE = '''#!/usr/bin/env bash
counter=$1
codes=$2
shift 2
count=0
[ -f "$counter" ] && count=$(cat "$counter")
count=$((count + 1))
echo "$count" > "$counter"
printf '%s\\n' "$*" >> "$counter.args"
code=$(sed -n "${count}p" "$codes")
[ -n "$code" ] || code=1
exit "$code"
'''


class WorkerEnrollRetry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.enroll = self.root / 'enroll.sh'
        self.enroll.write_text(FAKE)
        self.enroll.chmod(0o700)
        self.counter = self.root / 'counter'
        self.codes = self.root / 'codes'

    def codes_for(self, *codes):
        self.codes.write_text('\n'.join(str(code) for code in codes) + '\n')

    def attempts(self):
        if not self.counter.exists():
            return 0
        return int(self.counter.read_text().strip())

    def run_retry(self, *args, attempts=3, delay=0, enroll=None):
        env = dict(os.environ)
        env['SKAL_WORKER_ENROLL_ATTEMPTS'] = str(attempts)
        env['SKAL_WORKER_ENROLL_RETRY_DELAY'] = str(delay)
        # The fake runs through bash, so the test does not depend on an
        # interpreter path outside the build sandbox.
        command = ['bash', str(enroll or self.enroll), str(self.counter), str(self.codes), *args]
        return subprocess.run(['bash', str(RETRY), *command],
                              capture_output=True, text=True, env=env)

    def test_success_runs_the_enrollment_once(self):
        self.codes_for(0)
        result = self.run_retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.attempts(), 1)

    def test_a_transient_failure_is_retried(self):
        self.codes_for(75, 75, 0)
        result = self.run_retry()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.attempts(), 3)

    def test_a_permanent_failure_is_not_retried(self):
        self.codes_for(1)
        result = self.run_retry()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.attempts(), 1)

    def test_the_retry_budget_is_bounded(self):
        self.codes_for(*([75] * 10))
        result = self.run_retry(attempts=3)
        self.assertEqual(result.returncode, 75)
        self.assertEqual(self.attempts(), 3)
        self.assertIn('unavailable', result.stderr)

    def test_a_transient_failure_is_reported(self):
        self.codes_for(75, 0)
        result = self.run_retry()
        self.assertIn('retrying', result.stderr)

    def test_the_enrollment_arguments_are_forwarded(self):
        self.codes_for(0)
        self.run_retry('first', 'second')
        self.assertEqual((self.root / 'counter.args').read_text().split(), ['first', 'second'])

    def test_an_invalid_attempt_budget_fails_closed(self):
        self.codes_for(0)
        result = self.run_retry(attempts='many')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.attempts(), 0)

    def test_an_invalid_delay_fails_closed(self):
        self.codes_for(0)
        result = self.run_retry(delay='soon')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.attempts(), 0)

    def test_a_missing_enrollment_command_fails_closed(self):
        self.codes_for(0)
        result = self.run_retry(enroll=self.root / 'absent.sh')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.attempts(), 0)

    def test_the_retry_does_not_retry_an_unknown_failure(self):
        # An unexpected status is permanent: it is reported as a plain
        # failure, so the unit repeats the enrollment only for a transient
        # condition.
        self.codes_for(2)
        result = self.run_retry()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.attempts(), 1)
        self.assertIn('status 2', result.stderr)

    def test_no_command_fails_closed(self):
        result = subprocess.run(['bash', str(RETRY)], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)


if __name__ == '__main__':
    unittest.main()

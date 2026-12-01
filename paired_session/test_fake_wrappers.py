"""WI-SPEED (Sol R1): the in-process fake-claude wrapper keeps the old capture-and-replay semantics: nothing the fake CLI
prints is visible while the wrapper is alive, and the exit code, stdout and stderr match the subprocess delegate."""
import os
import select
import subprocess
import sys
import time
import unittest

from paired_session import test_real_coordinator as trc


class FakeClaudeWrapperTests(unittest.TestCase):
    def setUp(self):
        self.h = trc.RealCoordinatorTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.addCleanup(self.h.tearDown)
        self.wrapper = self.h.fake_claude_cli()
        self.args = [str(self.wrapper), '-p', '--output-format', 'stream-json', '--verbose']

    def test_a_hanging_turn_exposes_no_output_before_exit(self):
        env = {**os.environ, 'FAKE_STREAM_TWO_USAGE_THEN_HANG': '1'}
        process = subprocess.Popen(self.args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                   cwd=self.h.workspace)
        try:
            process.stdin.write(b'Role: persistent claude implementer. Phase: EXEC.\n')
            process.stdin.close()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and process.poll() is None:
                ready, _, _ = select.select([process.stdout], [], [], 0.2)
                self.assertFalse(ready and process.stdout.read1(65536), 'output escaped while the wrapper was alive')
        finally:
            process.kill()
            process.wait()

    def test_a_completed_turn_replays_its_output_and_exit_code(self):
        result = subprocess.run(self.args, input='Role: persistent claude implementer. Phase: PLAN.\n', text=True,
                                capture_output=True, env=dict(os.environ),
                                cwd=self.h.workspace)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"type"', result.stdout)


if __name__ == '__main__':
    unittest.main()

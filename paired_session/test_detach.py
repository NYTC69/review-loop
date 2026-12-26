"""detach (FIELD-17 follow-up, docs/detach.md): `run|resume|reject --detach` leaves the host's process tree
(setsid + a second fork) so a host that ends its turn (Claude Code: SIGTERM to the group; Codex: SIGKILL) cannot kill a run;
`stop` ends it the way Ctrl-C does. Real coordinator processes on the fake CLIs."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import time
import unittest
from datetime import datetime
from unittest.mock import patch

from paired_session import coordinator as rc
from paired_session import scratch_test_helpers
from paired_session import test_real_coordinator as trc
from paired_session import timeout_scale as tsc


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        return subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()[:1] not in ('Z', '')
    except OSError:   # a sandboxed shell may refuse to launch ps: ask the kernel directly (macOS libproc)
        return libproc_alive(pid)


def libproc_alive(pid):
    """macOS: proc_pidinfo(PROC_PIDTBSDINFO) fails for a zombie or a gone pid; pbi_status (offset 4) 5 is SZOMB. Elsewhere, or
    without libproc, a pid that answers kill(pid, 0) counts as alive."""
    import ctypes
    import ctypes.util
    try:
        libproc = ctypes.CDLL(ctypes.util.find_library('proc') or '/usr/lib/libproc.dylib')
    except OSError:
        return True
    info = ctypes.create_string_buffer(136)   # sizeof(struct proc_bsdinfo)
    if libproc.proc_pidinfo(ctypes.c_int(pid), ctypes.c_int(3), ctypes.c_uint64(0), info, ctypes.c_int(len(info))) <= 0:
        return False
    return int.from_bytes(info.raw[4:8], 'little') != 5


class DetachTests(unittest.TestCase):
    def setUp(self):
        self.h = trc.coordinator_fixture(self)
        scratch_test_helpers.isolate_tempdir(self)
        self.addCleanup(self.forget)

    def forget(self):
        record, _ = rc.detach_paths(self.h.run_dir)
        for path in record.parent.glob(record.stem + '*'):
            path.unlink(missing_ok=True)

    def call(self, *extra, action='run', env=None, wait_for_stop=False):
        command = self.h.command('--shadow', 'off', '--adversarial-gate', 'off', *extra) + ['--skip-probe']
        command[2] = action
        if wait_for_stop:
            # The detached grandchild inherits this patch and blocks until the real stop signal.
            command[1:2] = ['-c', (
                'import signal, sys\n'
                'sys.path.insert(0, sys.argv.pop(1))\n'
                'from paired_session import coordinator\n'
                'coordinator.sleep_rate_limit = lambda seconds: signal.pause()\n'
                'sys.exit(coordinator.main())\n'
            ), str(trc.MODULE_PATH.parent.parent)]
        return subprocess.run(command, cwd=self.h.root, env={**os.environ, **(env or {})}, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def record(self):
        path, _ = rc.detach_paths(self.h.run_dir)
        return json.loads(path.read_text()) if path.exists() else {}

    def wait(self, ready, seconds=60):
        deadline = time.monotonic() + tsc.scaled(seconds)
        while time.monotonic() < deadline:
            if ready():
                return True
            time.sleep(0.2)
        return False

    def state(self):
        path = self.h.run_dir / 'state.json'
        return json.loads(path.read_text()) if path.exists() else {}

    def test_a_detached_run_returns_at_once_outlives_its_caller_and_leaves_no_process(self):
        started = time.monotonic()
        result = self.call('--detach')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        banner, receipt = result.stdout.splitlines()
        self.assertTrue(banner.startswith('ROLES: '), result.stdout)
        self.assertTrue(receipt.startswith('DETACHED: pid '), result.stdout)
        pid = int(receipt.split()[2].rstrip(';'))
        record, _ = rc.detach_paths(self.h.run_dir)
        self.assertIn(f'wait until pid {pid} has exited (record {record} then reads "exited" with the exit code)',
                      result.stdout)
        saved = self.h.run_dir.resolve()
        self.assertIn(f"then read the last line of its log and `{rc.saved_command(saved, 'status', '--brief')}`; stop with "
                      f"`{rc.saved_command(saved, 'stop')}`", result.stdout)
        self.assertLess(time.monotonic() - started, tsc.scaled(10))           # the caller does not wait for the run
        self.assertNotEqual(os.getsid(pid) if alive(pid) else None, os.getsid(0))   # a new session, outside the caller's
        self.assertTrue(self.wait(lambda: self.record().get('status') == 'exited'), self.record())
        self.assertEqual(self.record()['exit_code'], 0, Path(self.record()['log']).read_text())
        self.assertEqual(self.state()['status'], 'DONE')
        self.assertFalse(alive(pid))
        for turn in self.state()['turns']:   # every turn's process group is gone after the run
            self.assertFalse(alive(turn['pid']), turn)

    def test_status_stop_and_abort_take_the_workspace_and_workitem_from_the_run(self):   # WI-ROR part 2 (field: stop needed both)
        result = self.call('--strict')   # v3.7.0: --strict is a NOTE only
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('NOTE: strict mode was removed in v3.7.0; the run uses the default mode', result.stdout)
        def bare(*argv):
            return subprocess.run([trc.sys.executable, str(trc.MODULE_PATH), *argv], cwd=self.h.root, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stop = bare('stop', '--run-dir', str(self.h.run_dir))
        self.assertEqual((stop.returncode, stop.stdout.strip()), (0, 'NOTE: no detached command is running for this run dir'), stop.stderr)
        status = bare('status', '--run-dir', str(self.h.run_dir))
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertIn('DONE', status.stdout)
        other = self.h.root / 'other'
        other.mkdir()
        for action in ('status', 'stop', 'abort'):   # R2: options before the action (the usage line's form) and after it
            for argv in ([action, '--workspace', str(other), '--run-dir', str(self.h.run_dir)],
                         ['--workspace', str(other), action, '--run-dir', str(self.h.run_dir)],
                         ['--workitem', str(other), '--run-dir', str(self.h.run_dir), action]):
                with self.subTest(argv=argv):
                    wrong = bare(*argv)
                    self.assertEqual(wrong.returncode, 2, wrong.stdout + wrong.stderr)
                    key, recorded = ('workspace', self.h.workspace) if '--workspace' in argv else ('workitem', self.h.workitem)
                    self.assertIn(f'REFUSED: --{key} {other} is not the {key} this run records ({recorded})', wrong.stdout)
        for argv in (['--workspace', str(self.h.workspace), 'stop', '--run-dir', str(self.h.run_dir)],
                     ['--workitem', str(self.h.workitem), 'status', '--run-dir', str(self.h.run_dir)],
                     ['status', '--workspace', str(self.h.workspace), '--run-dir', str(self.h.run_dir)]):
            with self.subTest(argv=argv):
                right = bare(*argv)
                self.assertEqual(right.returncode, 0, right.stdout + right.stderr)
        self.assertEqual(self.state()['status'], 'DONE')   # the refused abort changed nothing
        same = bare('status', '--workspace', str(self.h.workspace / '..' / self.h.workspace.name), '--run-dir', str(self.h.run_dir))
        self.assertEqual(same.returncode, 0, same.stdout + same.stderr)   # another spelling of the recorded path is that path
        text = self.h.root / 'text-run'   # test_winstdio's fixture: a recorded workitem that is not a path is no record to check
        text.mkdir()
        (text / 'state.json').write_text(json.dumps({'version': rc.STATE_VERSION, 'workitem': 'task text', 'run_dir': str(text)}))
        self.assertEqual(rc.fill_from_run(['status', '--workitem', 'w.md', '--run-dir', str(text)], 'status', str(text)),
                         ['status', '--workitem', 'w.md', '--run-dir', str(text)])
        old = self.h.root / 'old-run'   # the V3-B6 old-run gate sees the action in either order
        old.mkdir()
        (old / 'state.json').write_text(json.dumps({'version': 0, 'workspace': str(self.h.workspace), 'workitem': str(self.h.workitem)}))
        for argv in (['--workspace', str(self.h.workspace), 'resume', '--run-dir', str(old)], ['resume', '--run-dir', str(old)]):
            self.assertEqual(bare(*argv).stdout.strip(), 'REFUSED: ' + rc.OLD_STATE_REFUSAL)
        for argv in (['--workspace', str(self.h.workspace), 'stop', '--run-dir', str(old)], ['stop', '--run-dir', str(old)]):
            self.assertEqual(bare(*argv).stdout.strip(), 'NOTE: no detached command is running for this run dir')
        empty = bare('stop', '--run-dir', str(other))   # no recorded state: one error names every missing argument
        self.assertEqual(empty.returncode, 2)
        self.assertIn('the following arguments are required: --workspace, --workitem', empty.stderr)
        run = bare('run', '--run-dir', str(self.h.run_dir))   # every other action of a saved run takes them from it too
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_stop_ends_a_hanging_turn_and_its_group_and_keeps_the_turn_active(self):
        env = {'FAKE_STREAM_TWO_USAGE_THEN_HANG': '1'}
        result = self.call('--detach', '--timeout', '600', env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.wait(lambda: (self.state().get('active') or {}).get('pid')), self.state())
        turn_pid = self.state()['active']['pid']
        again = self.call('--detach', '--timeout', '600', env=env)              # one detached command per run dir
        self.assertEqual(again.returncode, 2)
        self.assertIn('a detached command for this run dir is still running', again.stdout)
        stopped = self.call(action='stop')
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertIn('STOPPED: detached command pid', stopped.stdout)
        self.assertEqual(self.record()['exit_code'], 130)
        self.assertIn('STOPPED: `stop` ended this detached command', Path(self.record()['log']).read_text())
        self.assertTrue(self.wait(lambda: not alive(turn_pid), 10))          # the coordinator killed the turn's group first
        self.assertTrue(self.wait(lambda: not alive(self.record()['pid']), 10))
        self.assertEqual(self.state()['active']['pid'], turn_pid)          # the interrupted turn stays active: uncertain on resume
        self.assertIn('NOTE: no detached command is running', self.call(action='stop').stdout)

    def test_stopped_quota_wait_uses_plain_resume_and_keeps_the_budget_charge(self):
        quota = {'FAKE_RATE_LIMIT': '1', 'FAKE_RATE_LIMIT_UNKNOWN': '1'}
        result = self.call('--detach', '--max-rate-limit-wait', '30', wait_for_stop=True,
                           env={**quota, 'FAKE_RATE_LIMIT_MATCH': 'plan author. Phase: PLAN.'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        try:
            self.assertTrue(self.wait(lambda: self.state().get('rate_limit_wait')), self.state())
            saved = self.state()
            wait = saved['rate_limit_wait']
            brief = self.call('--brief', action='status')
            self.assertEqual(brief.returncode, 0, brief.stdout + brief.stderr)
            self.assertIn('Quota retry pending at ' + wait['retry_at'], brief.stdout)
            self.assertIn('quota-wait', brief.stdout)
            competing = self.call(action='resume')
            self.assertEqual(competing.returncode, 2, competing.stdout + competing.stderr)
            self.assertRegex(competing.stdout, 'lease|another coordinator|still running')
        finally:
            started = time.monotonic()
            stopped = self.call(action='stop')
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertLess(time.monotonic() - started, tsc.scaled(5))
        self.assertEqual(self.record()['exit_code'], 130)
        stopped_state = self.state()
        self.assertEqual(stopped_state['rate_limit_wait'], wait)
        self.assertIsNone(stopped_state['active'])
        self.assertIsNone(stopped_state.get('uncertain_active'))
        self.assertEqual(stopped_state['rate_limit_wait_used'], 30)
        retry_at = datetime.fromisoformat(wait['retry_at']).timestamp()
        waits = []
        command = self.h.command('--shadow', 'off', '--adversarial-gate', 'off', '--skip-probe')
        command[2] = 'resume'
        with patch.object(rc.time, 'time', side_effect=lambda: retry_at - 7 + sum(waits)), \
                patch.object(rc, 'sleep_rate_limit', side_effect=waits.append), \
                patch.dict(os.environ, {**quota, 'FAKE_RATE_LIMIT_MATCH': 'persistent plan-only reviewer. Phase: PLAN.'}):
            self.assertEqual(rc.main(command[2:]), 2)
        final = self.state()
        self.assertEqual(waits, [7])
        self.assertEqual(final['rate_limit_wait_used'], 30)
        self.assertEqual(final['invocations_used'], 1)   # only the resumed author turn completed
        self.assertEqual(final['hold_kind'], 'rate_limited')
        self.assertIn('only 0 s of the run-wide wait budget remain', final['hold_reason'])
        self.assertEqual([(r['role'], r.get('error_kind')) for r in final['turns']],
                         [('author', 'rate_limited'), ('author', None), ('reviewer', 'rate_limited')])
        self.assertIsNone(final.get('uncertain_active'))
        self.assertNotIn('rate_limit_wait', final)

    def test_two_simultaneous_detaches_start_exactly_one(self):
        env = {**os.environ, 'FAKE_STREAM_TWO_USAGE_THEN_HANG': '1'}
        command = self.h.command('--shadow', 'off', '--adversarial-gate', 'off', '--detach', '--timeout', '600') + ['--skip-probe']
        calls = [subprocess.Popen(command, cwd=self.h.root, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                 for _ in range(2)]
        outputs = [call.communicate()[0] for call in calls]
        self.assertEqual(sorted(out.splitlines()[-1].split(':', 1)[0] for out in outputs), ['DETACHED', 'REFUSED'], outputs)
        self.assertTrue(self.wait(lambda: (self.state().get('active') or {}).get('pid')), self.state())
        self.assertIn('STOPPED: detached command pid', self.call(action='stop').stdout)

    def test_a_relative_run_dir_shares_the_record_and_lock(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.h.run_dir.parent)
        self.assertEqual(rc.detach_paths(self.h.run_dir.name), rc.detach_paths(self.h.run_dir))

    def test_a_start_that_fails_after_the_fork_is_reported_and_releases_the_lock(self):
        record, _ = rc.detach_paths(self.h.run_dir)
        now = time.time()
        for offset in range(8):   # the grandchild cannot open its log (a directory holds each name it could pick)
            blocker = record.with_name(record.stem + time.strftime('-%Y%m%dT%H%M%S.log', time.localtime(now + offset)))
            blocker.mkdir(exist_ok=True)
            self.addCleanup(blocker.rmdir)
        result = self.call('--detach')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('REFUSED: the detached command did not start: IsADirectoryError', result.stdout)
        self.assertIsNone(rc.detach_holder(self.h.run_dir))
        self.assertFalse((self.h.run_dir / 'state.json').exists())   # nothing ran

    def hold_lock(self, record_body):
        """Another holder: this test process holds the lock, with the given record."""
        record, lock = rc.detach_paths(self.h.run_dir)
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        rc.fcntl.flock(fd, rc.fcntl.LOCK_EX)
        record.write_text(json.dumps(record_body))
        sleeper = subprocess.Popen(['sleep', '60'], start_new_session=True)
        self.addCleanup(lambda: sleeper.poll() is None and sleeper.kill())
        return sleeper

    def test_stop_never_signals_an_older_run_s_pid_or_a_reused_one(self):
        sleeper = self.hold_lock({})
        for body, expected in (({'status': 'exited', 'pid': sleeper.pid, 'sid': os.getsid(sleeper.pid)}, 'HOLD: a detached command '
                                'for this run dir is starting'),   # an older run's record while a new holder starts
                               ({'status': 'running', 'pid': sleeper.pid, 'sid': os.getsid(sleeper.pid) + 99991},
                                'HOLD: the detached command')):   # a pid reused by another session
            with self.subTest(body=body):
                rc.detach_paths(self.h.run_dir)[0].write_text(json.dumps(body))
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(rc.stop_detached(str(self.h.run_dir), wait=0.5), 2)
                self.assertIn(expected, out.getvalue())
                self.assertIsNone(sleeper.poll())   # never signalled

    def test_stop_handles_a_holder_that_exited_before_the_signal(self):
        gone = subprocess.Popen(['true']); gone.wait()
        self.hold_lock({'status': 'running', 'pid': gone.pid, 'sid': 1})
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(rc.stop_detached(str(self.h.run_dir), wait=0.5), 2)   # no ProcessLookupError escapes
        self.assertIn('has not exited after', out.getvalue())   # the lock (held here) decides, not the pid

    def test_the_stop_handler_kills_the_turn_group_before_it_unwinds(self):
        sleeper = subprocess.Popen(['sleep', '60'], start_new_session=True)
        self.addCleanup(lambda: sleeper.poll() is None and sleeper.kill())
        rc.DETACH_TURN['group'] = sleeper.pid
        self.addCleanup(rc.DETACH_TURN.update, group=None)
        rc.DETACH_TURN['spawning'] = True   # a stop while the turn is being spawned is only noted
        self.addCleanup(rc.DETACH_TURN.update, spawning=False)
        self.assertIsNone(rc.stop_turn_group())
        self.assertTrue(rc.DETACH_TURN.pop('stop'))
        self.assertIsNone(sleeper.poll())
        rc.DETACH_TURN['spawning'] = False
        with self.assertRaises(rc.DetachStop):
            rc.stop_turn_group()
        self.assertEqual(sleeper.wait(timeout=10), -9)

    def test_detach_is_refused_for_other_actions(self):
        result = self.call('--detach', action='status')
        self.assertEqual(result.returncode, 2)
        self.assertIn('REFUSED: --detach is only for run, resume, reject\n', result.stdout)   # v3.7.0: permission-probe is gone


if __name__ == '__main__':
    unittest.main()

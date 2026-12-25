"""WI-ABORTEND: `abort` ends a run from its run directory alone, also when the workspace is gone."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import time
import unittest
from unittest.mock import patch

from paired_session import keylog
from paired_session import test_tewithdraw as tew
from paired_session import test_worktree_lifecycle as twl

rc, DONE, ROLES = tew.rc, tew.DONE, tew.ROLES
NO_RUN = {'FAKE_REVIEW_NO_TEST_EVENT': '1'}   # holds at EXEC
OFF = ('--lifecycle-mode', 'off', *ROLES)
ON = ('--lifecycle-mode', 'on', '--max-invocations', '60', *ROLES)
GONE = rc.OPERATOR_ABORTED_REFUSAL
SLEEP = [sys.executable, '-c', 'import time; time.sleep(60)']
# the group leader leaves a member behind and exits
LEAVE = [sys.executable, '-c', 'import subprocess, sys; subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])']


class AbortEndTests(unittest.TestCase):
    host_tests = 'off'   # these pin the stop of a run without a host test run
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in twl._HELPERS})
    state, action = tew.WaiverCliTests.state, tew.WaiverCliTests.action

    def held(self, flags=OFF):
        result = self.run_coordinator(*flags, env=NO_RUN)
        self.assertEqual(self.state()['status'], 'HOLD', result.stdout + result.stderr)

    def done(self):
        result = self.run_coordinator(*OFF)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)

    def edit(self, **changes):
        state = {**self.state(), **changes}
        (self.run_dir / 'state.json').write_text(json.dumps(state))
        return state

    def abort(self, *extra):
        """The bare command an operator types for an old run: the run directory only."""
        return rc.subprocess.run([sys.executable, str(rc.__file__), 'abort', '--run-dir', str(self.run_dir), *extra],
                                 cwd=self.root, text=True, capture_output=True)

    def files(self):
        roots = [root for root in (self.run_dir, keylog.keylog_dir(self.run_dir)) if root.exists()]
        return {str(path): path.read_bytes() for root in roots for path in root.rglob('*')
                if path.is_file() and path.name != '.coordinator.lock'}

    def ends(self, *extra):
        before = self.state()
        result = self.abort(*extra)
        self.assertEqual((result.returncode, result.stdout.strip().splitlines()[-1]), (0, 'ABORTED'),
                         result.stdout + result.stderr)
        self.assertNotIn('WARNING', result.stderr)
        state = self.state()
        self.assertEqual((state['status'], state['abort_kind']), ('ABORTED', 'operator'))
        self.assertEqual(state['operator_abort']['status_before'], before['status'])
        self.assertEqual(state.get('hold_reason'), before.get('hold_reason'))
        self.assertEqual(state['version'], before['version'])
        return state

    def refused(self, message, *extra):
        before = self.files()
        result = self.abort(*extra)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(message, result.stdout, result.stderr)
        self.assertEqual(self.files(), before)

    def logged(self):
        log = keylog.keylog_dir(self.run_dir)
        return [json.loads((log / name).read_text()) for name in ('decisions.json', 'metrics.json')]

    def test_abort_from_hold(self):
        self.held()
        reason = self.state()['hold_reason']
        state = self.ends('--text', 'dropped')
        self.assertEqual(state['operator_abort']['reason'], 'dropped')
        decided, metrics = self.logged()
        self.assertEqual((decided['hold_reason'], decided['abort_kind'], decided['operator_abort']),
                         (reason, 'operator', state['operator_abort']))
        self.assertEqual((metrics['status'], metrics['ended_at']), ('ABORTED', state['operator_abort']['timestamp']))
        status = self.action('status', *OFF)
        self.assertEqual(json.loads(status.stdout)['hold_reason'], reason)
        self.assertFalse(list((self.run_dir / 'internal').glob('*.tar')))
        self.assertFalse(Path(state['scratch_root']).exists())

    def test_abort_from_done(self):
        self.done()
        self.assertIsNone(self.ends()['operator_abort']['reason'])

    def test_abort_from_active(self):
        self.held()
        self.edit(status='ACTIVE', hold_reason='', rate_limit_wait={'retry_at': 'later'})
        self.assertNotIn('rate_limit_wait', self.ends())
        self.assertEqual(self.logged()[1]['status'], 'ABORTED')

    def test_workspace_workitem_scratch_gone(self):
        self.done()
        saved = self.root / 'saved-run'
        scratch = Path(self.state()['scratch_root'])
        shutil.copytree(self.run_dir, saved)
        shutil.rmtree(self.workspace)
        self.workitem.unlink()
        for status in ('HOLD', 'DONE', 'ACTIVE'):
            with self.subTest(status=status):
                shutil.rmtree(self.run_dir)
                shutil.rmtree(self.root / 'keylog', ignore_errors=True)
                shutil.copytree(saved, self.run_dir)
                shutil.rmtree(scratch, ignore_errors=True)
                self.edit(status=status)
                self.ends()
                self.assertFalse(self.workspace.exists() or self.workitem.exists() or scratch.exists())
                self.assertEqual(self.logged()[1]['status'], 'ABORTED')
        result = self.action('resume', *OFF)
        self.assertIn(GONE, result.stdout, result.stdout + result.stderr)

    def test_refuses_missing_run(self):
        result = self.abort('--workspace', str(self.workspace), '--workitem', str(self.workitem))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('requires an existing coordinator run', result.stdout)
        self.assertFalse(self.run_dir.exists())
        self.run_dir.mkdir()
        result = self.abort('--workspace', str(self.workspace), '--workitem', str(self.workitem))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('requires an existing coordinator run', result.stdout)
        self.assertEqual(list(self.run_dir.iterdir()), [])

    def test_paths_must_match_saved(self):
        self.held()
        for flag in ('--workspace', '--workitem'):
            self.refused('is not the', flag, str(self.root / 'other'))
        self.refused('saved supersedes differs', '--supersedes', str(self.root / 'other'))
        self.refused('resume configuration differs: max_invocations', '--max-invocations', '7')
        self.refused('intent action must be', '--intent-only')

    def test_successor_needs_no_supersedes_option(self):
        self.held()
        self.edit(supersedes=str(self.root / 'parent'), scope_chain_depth=1)
        self.ends()

    def test_second_abort_changes_nothing(self):
        self.held()
        self.ends('--text', 'first')
        for status in ('ABORTED', 'ACCEPTED', 'REPORTED', 'CLOSED'):
            with self.subTest(status=status):
                if status != 'ABORTED':
                    self.edit(status=status)
                before = self.files()
                again = self.abort('--text', 'second')
                self.assertEqual((again.returncode, again.stdout.strip()), (0, status), again.stderr)
                self.assertEqual(self.files(), before)

    def test_refuses_live_coordinator(self):
        self.held()
        with rc.run_lease(self.run_dir):
            self.refused('another coordinator currently owns this run')
        if os.name != 'nt':
            import fcntl
            record, lock = rc.detach_paths(str(self.run_dir))
            fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
            self.addCleanup(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.refused('a detached command for this run is still running')

    def spawn(self, command):
        child = rc.subprocess.Popen(command, start_new_session=True)

        def stop():
            try: os.killpg(child.pid, signal.SIGKILL)
            except OSError: pass
            child.wait()

        self.addCleanup(stop)
        return child

    @unittest.skipIf(os.name == 'nt', 'POSIX process groups')
    def test_refuses_live_child(self):
        self.held()
        child = self.spawn(SLEEP)
        for key in ('active', 'uncertain_active'):
            with self.subTest(key=key):
                self.edit(**{'active': None, 'uncertain_active': None, key: {'sequence': 9, 'pid': child.pid, 'start': time.time()}})
                self.refused(f'(pid {child.pid}) is still alive')
        os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        self.ends()

    @unittest.skipIf(os.name == 'nt', 'POSIX process groups')
    def test_refuses_surviving_group(self):
        self.held()
        leader = self.spawn(LEAVE)
        leader.wait()
        self.edit(uncertain_active={'sequence': 9, 'pid': leader.pid, 'start': time.time()})
        self.refused(f'(pid {leader.pid}) is still alive')

    @unittest.skipIf(os.name == 'nt', 'POSIX process groups')
    def test_reused_pid_is_not_alive(self):
        self.held()
        other = self.spawn(SLEEP)
        self.edit(uncertain_active={'sequence': 9, 'pid': other.pid, 'start': time.time() - 3600})
        self.ends()
        self.assertIsNone(other.poll())

    @unittest.skipIf(os.name == 'nt', 'POSIX signals')
    def test_signal_refused_child(self):
        """killpg answers EPERM (a sandbox) | the leader's start time decides."""
        receipt = {'pid': os.getpid(), 'start': time.time()}
        with patch.object(rc, 'probe_group', side_effect=PermissionError(1, 'not permitted')):
            self.assertTrue(rc.recorded_child_alive(receipt))
            self.assertFalse(rc.recorded_child_alive({**receipt, 'start': 0}))
            with patch.object(rc, 'process_start_time', return_value=None):
                self.assertFalse(rc.recorded_child_alive(receipt))
            with patch.object(rc, 'process_start_time', side_effect=PermissionError(1, 'no')):
                with self.assertRaisesRegex(ValueError, 'cannot verify'):
                    rc.recorded_child_alive(receipt)

    def test_unverifiable_child_refused(self):
        self.held()
        self.edit(uncertain_active={'sequence': 9, 'pid': 4242, 'job': 'name', 'start': 0})
        before = self.files()
        output = io.StringIO()
        with patch.object(rc, 'probe_group', side_effect=OSError('unknown')), patch.dict(os.environ), \
                contextlib.redirect_stdout(output):
            code = rc.main(['abort', '--run-dir', str(self.run_dir)])
        self.assertEqual(code, 2, output.getvalue())
        self.assertIn('REFUSED: cannot verify that the recorded CLI child (pid 4242) has stopped', output.getvalue())
        self.assertEqual(self.files(), before)

    @unittest.skipIf(os.name == 'nt', 'POSIX users')
    def test_another_users_process_is_not_the_child(self):
        """A reused pid now leads another user's process group | not alive, although its start time cannot be read."""
        receipt = {'pid': 4242, 'start': time.time()}
        with patch.object(rc, 'probe_group', side_effect=PermissionError(1, 'not permitted')), \
                patch.object(rc, 'process_start_time', side_effect=PermissionError(1, 'no')), \
                patch.object(rc, 'process_of_another_user', return_value=True):
            self.assertFalse(rc.recorded_child_alive(receipt))
        self.assertFalse(rc.process_of_another_user(os.getpid()))

    def test_receipt_without_pid(self):
        with patch.object(rc, 'probe_group', side_effect=AssertionError('probed')):
            for pid in (None, 0, 1, -5, '7', 2**31):
                self.assertFalse(rc.recorded_child_alive({'pid': pid}), pid)

    def test_windows_job_liveness(self):
        receipt = {'pid': 4242, 'job': 'name', 'start': 0}
        with patch.object(rc.winplat, 'IS_WINDOWS', True):
            self.assertFalse(rc.recorded_child_alive({'pid': 4242}))
            with patch.object(rc, 'probe_group', return_value=None):
                self.assertTrue(rc.recorded_child_alive(receipt))
            with patch.object(rc, 'probe_group', side_effect=ProcessLookupError):
                self.assertFalse(rc.recorded_child_alive(receipt))
            with patch.object(rc, 'probe_group', side_effect=PermissionError):
                with self.assertRaisesRegex(ValueError, 'cannot verify'):
                    rc.recorded_child_alive(receipt)

    def test_refuses_half_done(self):
        self.done()
        original = self.state()
        self.edit(scope_change_intent={'text': 'x'})
        self.refused('scope change is pending')
        (self.run_dir / 'state.json').write_text(json.dumps(original))
        self.edit(delivery_pending='digest')
        self.refused('half done (delivery_pending)')
        (self.run_dir / 'state.json').write_text(json.dumps(original))
        for name in ('delivery-commit.json', 'replan-delivery.json', 'scoped-backlog.json', 'acceptance.json'):
            with self.subTest(name=name):
                marker = self.run_dir / 'evidence' / name
                marker.write_text('{}')
                self.refused(f'half done (evidence/{name})')
                marker.unlink()
        (self.run_dir / 'replan-pending.json').write_text('{}')
        self.refused('a replan is being activated')

    def test_converts_old_aborted_hold(self):
        self.held()
        self.edit(hold_reason='aborted by operator')
        self.assertEqual(self.ends()['hold_reason'], 'aborted by operator')

    def test_later_actions_refused(self):
        self.held()
        self.ends()
        before = self.files()
        actions = (('run',), ('resume',), ('accept',), ('reject', '--text', 'x'), ('note', '--text', 'x'),
                   ('note', '--scope-change', '--text', 'x'), ('note', '--replan', '--text', 'x'),
                   ('withdraw-findings',), ('attach-verification',))

        def check():
            for action, *extra in actions:
                with self.subTest(action=action, extra=extra):
                    result = self.action(action, *OFF, *extra)
                    self.assertEqual((result.returncode, result.stdout.strip()), (2, 'REFUSED: ' + GONE), result.stderr)
            self.assertEqual(self.files(), before)

        check()
        args = rc.parser().parse_args(['resume', *self.command(*OFF)[3:]])
        with self.assertRaisesRegex(ValueError, 'aborted by the operator'):
            rc.Coordinator(args)
        shutil.rmtree(self.workspace)
        check()
        self.assertEqual(self.action('status', *OFF).returncode, 0)

    def test_scope_change_abort_unchanged(self):
        self.held()
        changed = self.action('note', *OFF, '--scope-change', '--text', 'Also reject floats.')
        self.assertEqual(changed.returncode, 0, changed.stdout + changed.stderr)
        self.refused('scope change is pending; finish that request')
        result = self.action('resume', *OFF)
        self.assertNotIn(GONE, result.stdout)
        self.assertEqual(result.returncode, 2)

    def test_operator_aborted_is_no_parent(self):
        self.held()
        self.ends()
        with self.assertRaisesRegex(ValueError, 'parent was not aborted by a scope change'):
            rc.validate_supersedes_parent(self.run_dir)

    def test_keylog_failure_still_aborts(self):
        self.held()
        kept = sorted((self.run_dir / 'internal').glob('*.tar'))
        (self.root / 'keylog').write_text('a file where the key log directory belongs')
        result = self.abort()
        self.assertEqual((result.returncode, self.state()['status']), (0, 'ABORTED'), result.stdout + result.stderr)
        self.assertEqual(result.stderr.count('WARNING: key log not written, nothing deleted'), 1, result.stderr)
        self.assertEqual(sorted((self.run_dir / 'internal').glob('*.tar')), kept)

    def test_old_state_format(self):
        self.run_dir.mkdir()
        old = {'version': 1, 'status': 'HOLD', 'hold_reason': 'old reason', 'workspace': str(self.workspace.resolve()),
               'workitem': str(self.workitem.resolve()), 'turns': []}
        (self.run_dir / 'state.json').write_text(json.dumps(old))
        shutil.rmtree(self.workspace)
        refused = self.action('resume')
        self.assertIn(rc.OLD_STATE_REFUSAL, refused.stdout)
        self.ends()
        self.assertEqual(self.logged()[0]['hold_reason'], 'old reason')
        self.assertIn(GONE, self.action('resume').stdout)

    def test_replan_entry_paths(self):
        """A replanned run records new paths | the paths it was started with still abort it; other paths are refused."""
        self.held(ON)
        planned = self.action('note', *ON, '--replan', '--text', 'Also accept an empty list.', '--include-path', 'sum_ints.py')
        self.assertEqual(planned.returncode, 0, planned.stdout + planned.stderr)
        state = self.state()
        entry = ('--workspace', str(self.workspace), '--workitem', str(self.workitem))
        self.assertNotEqual((state['workspace'], state['workitem']),
                            (str(self.workspace.resolve()), str(self.workitem.resolve())))
        for flag in ('--workspace', '--workitem'):
            self.refused('is not the', flag, str(self.root / 'other'))
        self.ends(*entry)

    def linked(self, folder):
        """Move a directory away and leave a symbolic link under its old name."""
        moved = folder.with_name(folder.name + '-moved')
        folder.rename(moved)
        try:
            os.symlink(moved, folder, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f'cannot create a symbolic link: {exc}')
        return moved

    def ends_after_linking(self, key):
        """The bare command, the recorded paths and their present targets all end the run; another path is refused."""
        saved = (self.run_dir / 'state.json').read_bytes()
        state = json.loads(saved)
        recorded = ('--workspace', state['workspace'], '--workitem', state['workitem'])
        moved = self.linked(Path(state[key]).parent)
        present = ('--workspace', str(Path(state['workspace']).resolve()), '--workitem', str(Path(state['workitem']).resolve()))
        self.assertNotEqual(present, recorded)
        self.assertTrue(str(Path(state[key]).resolve()).startswith(str(moved.resolve())))
        self.refused('is not the', '--' + key, str(self.root / 'other'))
        for options in ((), recorded, present):
            with self.subTest(options=options):
                (self.run_dir / 'state.json').write_bytes(saved)
                self.ends(*options)

    def test_linked_parent_of_the_workitem(self):
        folder = self.root / 'notes'
        folder.mkdir()
        self.workitem.rename(folder / 'WORKITEM.md')
        self.workitem = folder / 'WORKITEM.md'
        self.held()
        self.ends_after_linking('workitem')

    def test_linked_parent_of_the_workspace(self):
        folder = self.root / 'lanes'
        folder.mkdir()
        self.workspace.rename(folder / 'workspace')
        self.workspace = folder / 'workspace'
        self.held()
        self.ends_after_linking('workspace')

    def test_linked_parent_of_a_replanned_entry_path(self):
        folder = self.root / 'notes'
        folder.mkdir()
        self.workitem.rename(folder / 'WORKITEM.md')
        self.workitem = folder / 'WORKITEM.md'
        self.held()
        saved = self.state()
        generation = self.run_dir / 'replans' / '001'
        self.edit(replan={'entry_workspace': saved['workspace'], 'entry_workitem': saved['workitem']},
                  workspace=str((generation / 'workspace').resolve()), workitem=str((generation / 'workitem.md').resolve()))
        self.linked(folder.resolve())
        self.ends('--workspace', saved['workspace'], '--workitem', saved['workitem'])

    def test_keylog_written_and_snapshots_dropped(self):
        self.held()
        scratch = Path(self.state()['scratch_root'])
        log = keylog.keylog_dir(self.run_dir)
        self.assertTrue(list((self.run_dir / 'internal').glob('*.tar')))
        self.assertTrue(scratch.is_dir())
        self.assertFalse(log.exists())
        self.ends()
        self.assertEqual(list((self.run_dir / 'internal').glob('*.tar')), [])
        self.assertFalse(scratch.exists())
        self.assertEqual(self.logged()[1]['status'], 'ABORTED')
        self.assertTrue((log / 'findings-ledger.json').is_file())


if __name__ == '__main__':
    unittest.main()

"""v3.30.0: the coordinator runs the configured test itself on the host when a role would approve a tree without evidence."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

from paired_session import operator_verification as opv
from paired_session import scratch_test_helpers
from paired_session import test_d09_c1b3 as writers
from paired_session import test_gate_once as tgo
from paired_session import test_real_coordinator as trc
from paired_session import test_worktree_lifecycle as twl

rc = trc.rc
FLAGS = ('--shadow', 'on', '--adversarial-gate', 'on')
NO_SANDBOX = {'FAKE_MISSING_OBSERVED': '1'}   # the roles cannot run the configured test
RUN_BY = "coordinator's host run"
# The configured test is `python3 -m unittest`, which finds this module in the workspace. ../control.json steers it.
CHECK = '''import json, os, subprocess, sys, time, unittest
from pathlib import Path
ROOT = Path.cwd().parent


class Check(unittest.TestCase):
    def test_check(self):
        with open(ROOT / 'calls.log', 'a') as log:
            log.write('run\\n')
        control = json.loads((ROOT / 'control.json').read_text()) if (ROOT / 'control.json').exists() else {}
        if control.get('write'):
            Path('tracked.txt').write_text('changed by the test\\n')
            Path('left-over.lock').write_text('left by the test\\n')
        if control.get('print'):
            print(control['print'], file=sys.stderr)
        if control.get('sleep'):
            child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
            (ROOT / 'child.pid').write_text(str(child.pid))
            time.sleep(control['sleep'])
        if control.get('exit') is not None:
            os._exit(control['exit'])
        if word := control.get('fail_if'):
            source = Path('sum_ints.py')
            self.assertFalse(source.exists() and word in source.read_text())
        if marker := control.get('fail_once_if_docs'):
            docs = Path('CHANGELOG.md')
            if docs.exists() and 'Fake lifecycle' in docs.read_text() and not (ROOT / marker).exists():
                (ROOT / marker).write_text('failed\\n')
                self.fail('the written docs break the test')
        self.assertFalse(control.get('fail'))
'''


class HostHarness:
    def add_check(self):
        (self.workspace / 'test_check.py').write_text(CHECK)
        subprocess.run(['git', 'add', 'test_check.py'], cwd=self.workspace, check=True)
        subprocess.run(['git', 'commit', '-qm', 'check'], cwd=self.workspace, check=True)

    def control(self, **values):
        (self.root / 'control.json').write_text(json.dumps(values))

    def calls(self):
        log = self.root / 'calls.log'
        return len(log.read_text().splitlines()) if log.exists() else 0

    def saved(self):
        return json.loads((self.run_dir / 'state.json').read_text())

    def run_ok(self, *flags, env=None):
        done = self.run_coordinator(*flags, env={**NO_SANDBOX, **(env or {})})
        self.assertIn('DONE', done.stdout, done.stdout + done.stderr)
        return done

    def turns(self, role, phase='EXEC'):
        return [turn for turn in self.saved()['turns'] if turn['role'] == role and turn['phase'] == phase]

    def prompts(self, pattern='*.prompt.txt'):
        return {path.name: path.read_text() for path in sorted((self.run_dir / 'evidence').glob(pattern))}

    def exec_coordinator(self, *extra):
        co = self.coordinator('--test-command', 'python3 -m unittest', '--lifecycle-mode', 'off', *extra)
        co.state['phase'] = 'EXEC'
        return co

    def tree(self):
        return rc.git_snapshot(self.workspace)[0]

    def held_lock(self, number=2):
        """Hold the first `number` host test locks: with all of them held, the next host test waits."""
        fds = [rc.open_private_lock(path, 'host test lock') for path in rc.host_test_lock_paths()[:number]]
        for fd in fds:
            rc.winplat.lock_exclusive(fd)
        return fds

    def release(self, fds):
        for fd in fds:
            rc.winplat.unlock(fd)
            os.close(fd)

    def change_while_waiting(self, change, release=True):
        """Hold the host-test lock until a run waits for it, apply `change`, then release the lock. With release=False
        the lock stays held; the caller calls the returned function once the waiting run has ended."""
        fd, progress = self.held_lock(), self.run_dir / 'progress.jsonl'

        def act():
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline and not (progress.exists() and
                                                       'waiting for another host test' in progress.read_text()):
                time.sleep(0.05)
            change()
            if release:
                self.release(fd)
        thread = threading.Thread(target=act)
        thread.start()
        self.addCleanup(thread.join)

        def finish():
            thread.join()
            if not release:
                self.release(fd)
        poll = patch.object(rc, 'HOST_TEST_POLL_SECONDS', 0.05)
        poll.start()
        self.addCleanup(poll.stop)
        return finish

    def in_process(self, *flags):
        return rc.Coordinator(rc.parser().parse_args(self.command(*flags)[2:]))

    def record(self, co, exit_code, text='Ran 1 test\n'):
        log = self.root / 'record.log'
        log.write_text(text)
        return opv.record_run(co, co.args.test_command, exit_code, log, self.tree(), rc.atomic_json)


class HostTests(HostHarness, unittest.TestCase):
    locals().update({name: getattr(trc.RealCoordinatorTests, name) for name in twl._HELPERS})

    def setUp(self):
        trc.RealCoordinatorTests.setUp(self)
        self.add_check()

    def test_one_pass_serves_reviewer_shadow_gate(self):
        done = self.run_ok(*FLAGS)
        self.assertEqual(self.calls(), 1, done.stdout)
        state = self.saved()
        self.assertEqual([len(self.turns(role)) for role in ('reviewer', 'shadow', 'gate')], [1, 1, 1])
        [record] = state['operator_verifications']
        self.assertEqual((record['actor'], record['exit_code'], record['status']), ('coordinator', 0, 'current'))
        self.assertEqual(self.turns('reviewer')[0]['coordinator_test_evidence'], record['id'])

    def test_failure_reaches_author_and_is_fixed(self):
        self.control(fail_if='isinstance')
        done = self.run_ok(*FLAGS)
        self.assertEqual(self.calls(), 2, done.stdout)
        state = self.saved()
        first, second = [prompt for name, prompt in self.prompts('*exec-author.prompt.txt').items()]
        self.assertIn(RUN_BY, second)
        self.assertIn('Coordinator-run evidence for this exact tree', second)
        self.assertNotIn('Operator-verified', second)
        self.assertEqual({row['status'] for row in state['finding_ledger'] if row['source'] == 'test-failure'}, {'fixed'})
        for role in ('shadow', 'gate'):
            self.assertEqual([turn['snapshot_before'] for turn in self.turns(role)], [self.tree()], role)

    def test_unchanged_author_stops(self):
        self.control(fail=True)
        flags = (*FLAGS, '--auto-split-rounds', 'true')
        held = self.run_coordinator(*flags, env=NO_SANDBOX)
        self.assertIn('the author changed nothing; log: ', held.stdout, held.stdout + held.stderr)
        calls = self.calls()
        again = self.run_operator_action('resume', *flags, env=NO_SANDBOX)
        self.assertIn('the author changed nothing', again.stdout, again.stdout + again.stderr)
        self.assertEqual(self.calls(), calls)
        self.assertEqual(self.turns('shadow') + self.turns('gate'), [])

    def test_failed_tree_is_not_retried(self):
        co = self.exec_coordinator()
        record = self.record(co, 1)
        result = {'sequence': 0, 'snapshot': self.tree(), 'answer': {}}
        proof, rows = co._host_evidence(self.tree(), result)
        self.assertEqual((proof, self.calls()), ({}, 0))
        self.assertIn(f"({record['id']})", rows[0]['summary'])
        self.assertEqual(co._host_evidence(self.tree(), result)[1][0]['id'], rows[0]['id'])

    def test_timeout_and_missing_command_stop_and_resume(self):
        for name, control, why in (('missing', {'exit': 127}, 'the command could not be started (exit 127)'),
                                   ('slow', {'sleep': 120, 'write': True}, 'timed out after 20s')):
            with self.subTest(name=name):
                self.run_dir = self.root / name
                flags = (*FLAGS, '--exec-turn-timeout', '20')
                calls = self.calls()
                self.control(**control)
                held = self.run_coordinator(*flags, env=NO_SANDBOX)
                self.assertIn('did not finish: ' + why, held.stdout, held.stdout + held.stderr)
                state = self.saved()
                self.assertTrue(state['hold_reason'].startswith(rc.TEST_EVIDENCE_HOLD))
                self.assertNotIn('operator_verifications', state)
                self.assertEqual((self.workspace / 'tracked.txt').read_text(), 'base\n')
                self.control()
                done = self.run_operator_action('resume', *flags, env=NO_SANDBOX)
                self.assertIn('DONE', done.stdout, done.stdout + done.stderr)
                self.assertEqual((len(self.turns('reviewer')), self.calls() - calls), (1, 2))   # no second turn
                subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.workspace, check=True)
                subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)

    @unittest.skipIf(os.name == 'nt', '--detach and stop are POSIX only')
    def test_stop_ends_a_detached_host_run_and_resume_completes_it(self):
        scratch_test_helpers.isolate_tempdir(self)
        self.control(sleep=120, write=True)
        started = self.run_coordinator(*FLAGS, '--detach', env=NO_SANDBOX)
        self.assertIn('DETACHED: pid ', started.stdout, started.stdout + started.stderr)
        pid_file, deadline = self.root / 'child.pid', time.monotonic() + 120
        try:
            while not (pid_file.exists() and pid_file.read_text()) and time.monotonic() < deadline:
                time.sleep(0.1)
        finally:   # also when the test never started: no detached command outlives this test
            stopped = self.run_operator_action('stop', *FLAGS)
        child = int(pid_file.read_text())
        self.assertIn('STOPPED: ', stopped.stdout, stopped.stdout + stopped.stderr)
        while rc.winplat.pid_alive(child) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(rc.winplat.pid_alive(child))
        self.assertEqual((self.workspace / 'tracked.txt').read_text(), 'base\n')
        self.assertFalse((self.workspace / 'left-over.lock').exists())
        self.control()
        done = self.run_operator_action('resume', *FLAGS, env=NO_SANDBOX)
        self.assertIn('DONE', done.stdout, done.stdout + done.stderr)
        self.assertEqual(len(self.turns('reviewer')), 1)

    def test_tree_change_while_waiting_runs_nothing_and_needs_review(self):
        """Scenario: the reviewed tree changes while a host run waits for its turn | nothing is run or recorded for the old
        tree; the changed test script runs only after the changed tree was reviewed."""
        co = self.in_process(*FLAGS)
        probe = ("\nimport json\n(ROOT / 'reviews-before-run.log').write_text(str(sum(turn['role'] == 'reviewer' and "
                 "turn['phase'] == 'EXEC' for turn in json.loads((ROOT / 'run' / 'state.json').read_text())['turns'])))\n")
        script = self.workspace / 'test_check.py'
        self.change_while_waiting(lambda: script.write_text(CHECK + probe))
        with patch.dict(os.environ, NO_SANDBOX):
            self.assertEqual(co.drive(), 'DONE')
        self.assertEqual((self.root / 'reviews-before-run.log').read_text(), '2')
        first, second = self.turns('reviewer')
        self.assertNotEqual(first['snapshot_before'], second['snapshot_before'])
        [record] = self.saved()['operator_verifications']
        self.assertEqual((record['tree_sha256'], second['snapshot_before'], self.calls()), (self.tree(), self.tree(), 1))

    def test_tree_change_during_the_load_wait_or_before_a_writer_test_runs_nothing(self):
        co = self.exec_coordinator()
        reviewed = self.tree()
        co.args.host_test_max_load = 1
        loads = []

        def load():
            loads.append(None)
            if len(loads) == 1:
                (self.workspace / 'tracked.txt').write_text('changed during the load wait\n')
                return (5.0, 5.0, 5.0)
            return (0.0, 0.0, 0.0)
        with patch.object(rc, 'HOST_TEST_POLL_SECONDS', 0.05), patch.object(rc.os, 'getloadavg', load, create=True):
            with self.assertRaises(rc.HostTestTreeChanged):
                co._run_host_test(reviewed, rc.TEST_EVIDENCE_HOLD)
        self.assertNotIn('operator_verifications', co.state)
        co.args.host_test_max_load = None
        self.change_while_waiting(lambda: (self.workspace / 'tracked.txt').write_text('changed again\n'))
        with self.assertRaisesRegex(RuntimeError, 'it was not run'):
            co._test_run('baseline')
        self.assertEqual(((self.workspace / 'tracked.txt').read_text(), self.calls()), ('changed again\n', 0))

    def test_changed_tree_is_put_back(self):
        self.control(write=True)
        done = self.run_ok(*FLAGS)
        self.assertIn('the host test run changed the workspace; the files were put back', done.stdout)
        self.assertEqual((self.workspace / 'tracked.txt').read_text(), 'base\n')
        self.assertFalse((self.workspace / 'left-over.lock').exists())
        [diff] = (self.run_dir / 'evidence').glob('*host-test-1.workspace-change.diff')
        self.assertIn('left-over.lock', diff.read_text())
        self.assertEqual(self.saved()['operator_verifications'][0]['status'], 'current')

    def test_unrestorable_change_stops(self):
        co = self.exec_coordinator()
        self.control(write=True)
        with patch.object(rc.readonly_guard, 'restore', return_value='boom'):
            with self.assertRaisesRegex(RuntimeError, 'could not be put back .boom.'):
                co._run_host_test(self.tree(), rc.TEST_EVIDENCE_HOLD)
        self.assertEqual(co.state['unrestored_readonly_turn']['role'], 'host-test')
        self.assertNotIn('operator_verifications', co.state)

    @unittest.skipIf(os.name == 'nt', 'POSIX signals')
    def test_interrupt_ends_group_and_restores(self):
        co = self.exec_coordinator()
        self.control(sleep=60, write=True)
        pid_file = self.root / 'child.pid'

        def interrupt(*_):
            if pid_file.exists() and pid_file.read_text():
                signal.setitimer(signal.ITIMER_REAL, 0)
                raise KeyboardInterrupt
        previous = signal.signal(signal.SIGALRM, interrupt)
        self.addCleanup(signal.signal, signal.SIGALRM, previous)
        self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)
        signal.setitimer(signal.ITIMER_REAL, 0.2, 0.2)
        with self.assertRaises(KeyboardInterrupt):
            co._run_host_test(self.tree(), rc.TEST_EVIDENCE_HOLD)
        self.assertEqual((self.workspace / 'tracked.txt').read_text(), 'base\n')
        deadline = time.monotonic() + 10
        while rc.winplat.pid_alive(int(pid_file.read_text())) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(rc.winplat.pid_alive(int(pid_file.read_text())))
        self.assertIsNone(rc.DETACH_TURN['group'])
        self.control()
        self.assertEqual(co._run_host_test(self.tree(), rc.TEST_EVIDENCE_HOLD)['exit_code'], 0)   # the lock is free

    def test_second_run_waits_for_lock(self):
        co = self.exec_coordinator()
        fd = self.held_lock()
        timer = threading.Timer(0.5, self.release, (fd,))
        timer.start()
        self.addCleanup(timer.join)
        with patch.object(rc, 'HOST_TEST_POLL_SECONDS', 0.05):
            record = co._run_host_test(self.tree(), rc.TEST_EVIDENCE_HOLD)
        self.assertEqual((record['exit_code'], self.calls()), (0, 1))
        self.assertIn('waiting for another host test', (self.run_dir / 'progress.jsonl').read_text())

    def test_two_host_tests_run_at_a_time(self):
        """One other host test does not keep this one waiting, whichever lock it holds; the lock is free afterwards."""
        self.assertEqual(len(rc.host_test_lock_paths()), 2)
        co = self.exec_coordinator()
        first = self.held_lock(1)
        try: self.assertEqual(co._run_host_test(self.tree(), rc.TEST_EVIDENCE_HOLD)['exit_code'], 0)
        finally: self.release(first)
        both = self.held_lock()
        self.release(both[:1])
        try: self.assertEqual(co._run_host_test(self.tree(), rc.TEST_EVIDENCE_HOLD)['exit_code'], 0)
        finally: self.release(both[1:])
        self.assertNotIn('waiting for another host test', (self.run_dir / 'progress.jsonl').read_text())
        self.release(self.held_lock())

    def test_load_and_lock_waits_are_bounded(self):
        co = self.exec_coordinator()
        co.args.exec_turn_timeout = 1
        with patch.object(rc, 'HOST_TEST_POLL_SECONDS', 0.05):
            fd = self.held_lock()
            try:
                with self.assertRaisesRegex(rc.HostTestUnavailable, 'still held the lock after 1 s'):
                    co._run_host_test(self.tree(), rc.TEST_EVIDENCE_HOLD)
                run = co._test_run('baseline')   # an unchanged tree: a local test that could not run, as before
                self.assertEqual((run['passed'], run['tree_changed']), (False, False))
                self.assertIn('could not run: another host test still held the lock', run['reason'])
            finally:
                self.release(fd)
            co.args.host_test_max_load = 1
            with patch.object(rc.os, 'getloadavg', return_value=(5.0, 5.0, 5.0), create=True):
                with self.assertRaisesRegex(rc.HostTestUnavailable, 'load average stayed above 1 after 1 s'):
                    co._run_host_test(self.tree(), rc.TEST_EVIDENCE_HOLD)
        self.assertEqual(self.calls(), 0)

    def test_load_limit_without_getloadavg(self):
        co = self.exec_coordinator()
        co.args.host_test_max_load = 0
        real = getattr(os, 'getloadavg', None)
        if real:
            del os.getloadavg
            self.addCleanup(setattr, os, 'getloadavg', real)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(co._run_host_test(self.tree(), rc.TEST_EVIDENCE_HOLD)['exit_code'], 0)
        self.assertIn('NOTE: this system reports no load average; host_test_max_load is ignored', out.getvalue())

    def test_setting_values_are_validated(self):
        def parsed(profile, *extra, outside=True):
            path = (self.root if outside else self.workspace) / 'profile.json'
            path.write_text(json.dumps(profile))
            argv = self.command('--config', str(path), *extra)[2:]
            return rc.configure_parser(rc.parser(), argv).parse_args(argv)
        args = parsed({'host_tests': 'only', 'host_test_max_load': 2.5})
        self.assertEqual((args.host_tests, args.host_test_max_load, args.host_tests_explicit), ('only', 2.5, False))
        self.assertEqual(parsed({'host_tests': 'only'}, '--host-tests', 'off').host_tests, 'off')
        self.assertEqual(parsed({'host_tests': 'off'}, outside=False).host_tests, 'off')
        for bad in (-1, True, '2', float('nan'), float('inf')):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'number of 0 or more'):
                parsed({'host_test_max_load': bad})
        with self.assertRaisesRegex(ValueError, 'operator-only'):
            parsed({'host_test_max_load': 2}, outside=False)
        with self.assertRaisesRegex(ValueError, 'host_tests'):
            parsed({'host_tests': 'sometimes'})

    def test_report_and_unconfigured_never_run_on_host(self):
        co = self.coordinator()   # the built-in `npm test` default
        self.assertEqual((co.state['config']['host_tests'], co._host_mode()), ('auto', 'off'))
        self.run_dir = self.root / 'second'
        co = self.exec_coordinator()
        self.assertEqual(co._host_mode(), 'auto')
        co.state['config']['review_report'] = True
        self.assertEqual(co._host_mode(), 'off')
        del co.state['config']['review_report']
        co.args.test_command = None
        self.assertEqual(co._host_mode(), 'off')
        self.assertEqual(co._host_evidence(self.tree(), {'sequence': 0, 'snapshot': self.tree(), 'answer': {}}), ({}, []))
        self.assertEqual(self.calls(), 0)

    def test_known_failures_apply_to_host_run(self):
        self.workitem.write_text(self.workitem.read_text() + '\nknown-failure: test_check.Check.test_check\n')
        self.control(fail=True)
        done = self.run_ok(*FLAGS)
        self.assertEqual(self.calls(), 1, done.stdout)
        [record] = self.saved()['operator_verifications']
        self.assertEqual(record['exit_code'], 1)
        self.assertTrue(self.turns('reviewer')[0]['inherited_failures'])
        self.run_dir = self.root / 'second'
        co = self.exec_coordinator()
        later = {'command': co.args.test_command, 'exit_code': 1,
                 'output': 'FAIL: test_other (test_more.Other)\n\nRan 2 tests in 0.1s\n\nFAILED (failures=1)\n'}
        self.assertFalse(co._record_superseded(record, later, None))
        self.assertTrue(co._record_superseded({**record, 'actor': 'operator'}, later, None))

    def test_a_later_sandbox_failure_does_not_replace_the_host_record(self):
        self.workitem.write_text(self.workitem.read_text() + '\nknown-failure: test_check.Check.test_check\n')
        self.control(fail=True)
        responses = self.root / 'responses'
        responses.mkdir()
        output = 'FAIL: test_other (test_more.Other)\n\nRan 2 tests in 0.1s\n\nFAILED (failures=1)\n'
        (responses / 'gate-EXEC.json').write_text(json.dumps([{'observed_test': {'exit_code': 1, 'output': output}}]))
        done = self.run_coordinator(*FLAGS, env={'FAKE_REVIEW_NO_TEST_EVENT': '1', 'FAKE_CONVERGE_RESPONSES': str(responses)})
        self.assertIn('DONE', done.stdout, done.stdout + done.stderr)
        [gate] = self.turns('gate')
        self.assertIn(output, [row.get('output') for row in gate['observed_commands']])   # the gate did see it fail
        self.assertEqual((self.calls(), gate['coordinator_test_evidence']), (1, 'V001'))

    def test_large_log_is_safe(self):
        co = self.exec_coordinator()
        with patch.object(opv, 'MAX_LOG_BYTES', 8):
            record = self.record(co, 0, 'x' * 100 + 'the tail\n')
        self.assertEqual(Path(record['log_evidence']).read_text(), 'he tail\n')

    def test_sandbox_pass_cannot_override_host_failure(self):
        co = self.exec_coordinator()
        self.record(co, 1)
        tree = self.tree()
        turn = {'sequence': 9, 'role': 'reviewer', 'phase': 'EXEC', 'snapshot_before': tree, 'snapshot_after': tree,
                'observed_commands': [{'command': co.args.test_command, 'exit_code': 0, 'output': 'OK'}]}
        turn['answer'] = {'status': 'HOLD', 'verified_claims': [], 'observed_commands': turn['observed_commands']}
        co.state['turns'] = [turn]
        with patch.object(rc, 'verified_claims_error', return_value=''):
            self.assertEqual(co._test_proof(tree), {})
            log = self.root / 'host.log'
            log.write_text('OK\n')
            args = rc.argparse.Namespace(command=co.args.test_command, cwd=None, exit_code=0, log=str(log),
                                         log_sha256=rc.hashlib.sha256(log.read_bytes()).hexdigest(), note='ran it')
            opv.attach(co, args, tree, rc.atomic_json)
            self.assertIn('reused_test_evidence', co._test_proof(tree, result={'sequence': 9, 'snapshot': tree,
                                                                              'answer': turn['answer']}))

    def test_operator_record_and_waiver_precede(self):
        co = self.exec_coordinator()
        log = self.root / 'host.log'
        log.write_text('FAILED\n')
        args = rc.argparse.Namespace(command=co.args.test_command, cwd=None, exit_code=1, log=str(log),
                                     log_sha256=rc.hashlib.sha256(log.read_bytes()).hexdigest(), note='ran it')
        opv.attach(co, args, self.tree(), rc.atomic_json)
        result = {'sequence': 0, 'snapshot': self.tree(), 'answer': {}}
        self.assertEqual(co._host_evidence(self.tree(), result), ({}, []))
        self.assertEqual(self.calls(), 0)
        (self.workspace / 'tracked.txt').write_text('waived\n')
        co.state['operator_rulings'] = [{'id': 'R001', 'finding_ids': [], 'reason': 'r',
                                         'test_waiver': {'tree_sha256': self.tree(), 'test_command': co.args.test_command}}]
        self.record(co, 1)
        proof, rows = co._host_evidence(self.tree(), {**result, 'snapshot': self.tree()})
        self.assertEqual((proof, rows, self.calls()), ({'operator_test_waiver': 'R001'}, [], 0))

    def test_blocking_findings_demand_no_test(self):
        co = self.exec_coordinator()
        co.record_findings('secret-scan', 'EXEC', 1, [{'severity': 'MAJOR', 'category': 'correctness', 'file': 'a.py',
                                                               'summary': 'wrong result', 'failure_scenario': 's'}])
        self.assertEqual(co._host_evidence(self.tree(), {'sequence': 1, 'snapshot': self.tree(), 'answer': {}}), ({}, []))
        self.assertEqual(self.calls(), 0)
        self.run_dir = self.root / 'second'
        env = {'FAKE_SHADOW_CRITICAL': '1', 'FAKE_ROLE_TEST_FAILURE': 'shadow'}
        out = self.run_coordinator(*FLAGS, env=env)
        self.assertNotIn(rc.TEST_EVIDENCE_HOLD, out.stdout, out.stdout + out.stderr)
        self.assertGreater(len(self.turns('author')), 1)

    def test_record_void_and_carry(self):
        co = self.exec_coordinator()
        self.record(co, 1)
        failed = self.tree()
        (self.workspace / 'NOTES.md').write_text('docs\n')
        self.assertEqual(opv.carry_docs_only(co, {failed}, self.tree(), ['NOTES.md'], 1, rc.atomic_json), [])
        passed = self.record(co, 0)
        self.assertEqual(co.state['operator_verifications'][0]['status'], 'voided')
        old = self.tree()
        (self.workspace / 'NOTES.md').write_text('more docs\n')
        self.assertEqual(opv.carry_docs_only(co, {old}, self.tree(), ['NOTES.md'], 2, rc.atomic_json), [passed['id']])
        (self.workspace / 'tracked.txt').write_text('code\n')
        opv.void_stale(co, self.tree(), rc.atomic_json)
        self.assertEqual(passed['status'], 'voided')

    def test_only_and_off(self):
        done = self.run_coordinator(*FLAGS, '--host-tests', 'only')   # the sandboxes report a pass
        self.assertIn('DONE', done.stdout, done.stdout + done.stderr)
        self.assertEqual(self.calls(), 1)
        self.run_dir = self.root / 'second'
        held = self.run_coordinator(*FLAGS, '--host-tests', 'off', env=NO_SANDBOX)
        self.assertIn('EXEC approval lacks an observed successful configured test command', held.stdout,
                      held.stdout + held.stderr)
        self.assertEqual(self.calls(), 1)

    def test_gate_and_split_require_proof(self):
        self.control(fail_if='nothing-matches-this')
        responses = self.root / 'responses'
        responses.mkdir()
        (responses / 'gate-EXEC.json').write_text(json.dumps([{'observed_test': {'exit_code': 1, 'output': 'FAILED'}}]))
        done = self.run_coordinator(*FLAGS, env={'FAKE_CONVERGE_RESPONSES': str(responses)})
        self.assertIn('DONE', done.stdout, done.stdout + done.stderr)
        self.assertEqual(self.calls(), 1)   # the gate's sandbox run failed: the host run decides, once
        self.assertEqual(self.turns('gate')[0]['coordinator_test_evidence'], 'V001')
        self.run_dir = self.root / 'second'
        co = self.exec_coordinator()
        (self.workspace / 'tracked.txt').write_text('split\n')
        co.record_findings('secret-scan', 'EXEC', 1, [{'severity': 'MAJOR', 'category': 'correctness', 'file': 'a.py',
                                                               'summary': 'left open', 'failure_scenario': 's'}])
        proof, _ = co._host_evidence(self.tree(), {'sequence': 1, 'snapshot': self.tree(), 'answer': {}}, check_blocking=False)
        self.assertIn('coordinator_test_evidence', proof)

    def test_saved_run_defaults_off_and_resume_changes_it(self):
        held = self.run_coordinator(*FLAGS, '--host-tests', 'off', env=NO_SANDBOX)
        self.assertIn('HOLD', held.stdout, held.stdout + held.stderr)
        state = self.saved()
        del state['config']['host_tests']   # as a run saved by the previous release
        (self.run_dir / 'state.json').write_text(json.dumps(state))
        held = self.run_operator_action('resume', *FLAGS, env=NO_SANDBOX)
        self.assertIn('lacks an observed successful configured test command', held.stdout, held.stdout + held.stderr)
        self.assertNotIn('host_tests', self.saved()['config'])
        self.assertEqual(self.calls(), 0)
        done = self.run_operator_action('resume', *FLAGS, '--host-tests', 'auto', env=NO_SANDBOX)
        self.assertIn('DONE', done.stdout, done.stdout + done.stderr)
        state = self.saved()
        self.assertEqual((state['config']['host_tests'], self.calls()), ('auto', 1))
        self.assertEqual([(row['from'], row['to']) for row in state['host_tests_changes']], [('off', 'auto')])

    def test_off_prompts_unchanged(self):
        text = 'Role: persistent. Phase: PLAN.\nReturn only JSON.'
        for name, mode, report, added in (('off', 'off', False, ''), ('report', 'auto', True, ''),
                                          ('auto', 'auto', False, rc.HOST_TEST_PROMPTS['auto'])):
            with self.subTest(name=name):
                self.run_dir = self.root / name
                co = self.exec_coordinator('--host-tests', mode)
                if report:
                    co.state['config']['review_report'] = True
                with patch.object(co, '_report_budget', return_value=10):
                    co._invoke_once('author', 'PLAN', text, {})
                [prompt] = (co.evidence).glob('*-plan-author.prompt.txt')
                self.assertEqual(prompt.read_bytes(), (text + added).encode())
        self.run_dir = self.root / 'off-builders'
        co = self.exec_coordinator('--host-tests', 'off')
        self.assertEqual(co._test_instruction(None),
                         'Run this test command exactly as written in one Bash call: python3 -m unittest')
        self.assertIn('Configured verification command (run exactly as written): python3 -m unittest',
                      co.author_control_contract())
        self.run_dir = self.root / 'off-run'
        done = self.run_coordinator(*FLAGS, '--host-tests', 'off')
        self.assertIn('DONE', done.stdout, done.stdout + done.stderr)
        for name, prompt in self.prompts().items():
            self.assertNotIn('coordinator runs', prompt, name)

    def test_prompts_tell_every_role(self):
        for mode in ('auto', 'only'):
            with self.subTest(mode=mode):
                self.run_dir = self.root / mode
                done = self.run_coordinator(*FLAGS, '--host-tests', mode, env=NO_SANDBOX)
                self.assertIn('DONE', done.stdout, done.stdout + done.stderr)
                prompts = self.prompts()
                self.assertGreaterEqual(len(prompts), 6)
                for name, prompt in prompts.items():
                    if name.endswith('plan-reviewer.prompt.txt'):   # a PLAN review asks for no test run
                        self.assertNotIn(rc.HOST_TEST_PROMPTS[mode], prompt, name)
                        self.assertIn(rc.PLAN_TEST_RULE, prompt, name)
                    else:
                        self.assertIn(rc.HOST_TEST_PROMPTS[mode], prompt, name)
                    if mode == 'only':
                        self.assertNotIn('Run this test command exactly', prompt, name)
                        self.assertNotIn('(run exactly as written)', prompt, name)

    def test_texts_name_the_coordinator(self):
        self.run_ok(*FLAGS)
        accepted = self.run_operator_action('accept', *FLAGS)
        self.assertIn('VERIFICATION V001 (run by the coordinator)', accepted.stdout, accepted.stdout + accepted.stderr)
        state = self.saved()
        self.assertEqual(state['acceptance']['operator_verifications'][0]['actor'], 'coordinator')
        report = (self.run_dir / 'delivery-report.md').read_text()
        self.assertIn('V001（协调器在主机上运行）', report)
        self.assertNotIn('操作者运行', report)
        shadow = next(prompt for name, prompt in self.prompts().items() if name.endswith('exec-shadow.prompt.txt'))
        self.assertIn('Coordinator-run evidence for this exact tree', shadow)
        self.assertNotIn('operator ran', shadow)
        brief = self.run_operator_action('status', '--brief')
        self.assertIn('run by the coordinator', brief.stdout, brief.stdout + brief.stderr)


class HostDocsTests(HostHarness, unittest.TestCase):
    locals().update({name: getattr(trc.RealCoordinatorTests, name) for name in twl._HELPERS})

    def setUp(self):
        twl.WorktreeLifecycleActivationTests.setUp(self)
        self.add_check()

    def docs_run(self, **env):
        return self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60', env={
            'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_DOCS_REVIEW_NO_TEST': '1', **env})

    def test_docs_host_pass_and_failure(self):
        done = self.docs_run()
        self.assertIn(twl.DONE, done.stdout, done.stdout + done.stderr)
        self.assertEqual(self.calls(), 1)
        self.assertIn('coordinator_test_evidence',
                      [row for row in self.saved()['lifecycle']['receipts'] if row['stage'] == 'DOCS'][-1]['review'])
        for name, env in (('code', {}), ('docs', {'FAKE_AUTHOR_TEST_FAILURE_DOCS': '1'})):
            with self.subTest(repair=name):
                self.tearDown_workspace()
                self.run_dir = self.root / name
                self.control(fail_once_if_docs=name + '-failed')
                done = self.docs_run(**env)
                self.assertIn(twl.DONE, done.stdout, done.stdout + done.stderr)
                self.assertNotIn('already touches docs allowlist paths', done.stdout)
                state = self.saved()
                self.assertIn('CHANGELOG.md', state['lifecycle']['docs_owned'])
                routed = [row for row in state['lifecycle']['receipts'] if row.get('route') == 'EXEC' and row['stage'] == 'DOCS']
                self.assertEqual(len(routed), 1)
                author = list(self.prompts('*exec-author.prompt.txt').values())[-1]
                self.assertIn('a delivered docs finding or a delivered test failure', author)
                self.assertIn(RUN_BY, author)
                repair_turn = self.turns('author')[-1]['sequence']   # the open test failure sends even a docs-only repair
                self.assertTrue(any(turn['sequence'] > repair_turn for turn in self.turns('reviewer')))   # to the reviewer

    def tearDown_workspace(self):
        subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.workspace, check=True)
        subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)

    def test_report_run_never_runs_on_host(self):
        (self.workspace / 'sum_ints.py').write_text('def sum_ints(values):\n    return sum(values)\n')
        done = self.run_coordinator('--review-only', '--review-report', '--lifecycle-mode', 'on', '--max-invocations', '60',
                                    env=NO_SANDBOX)
        prompts = self.prompts()
        self.assertTrue(prompts, done.stdout + done.stderr)
        for name, prompt in prompts.items():
            for added in rc.HOST_TEST_PROMPTS.values():
                self.assertNotIn(added, prompt, name)
        self.assertEqual(self.calls(), 0)
        self.assertNotIn('host_tests', self.saved()['config'])

    def test_automatic_split_runs_on_host(self):
        flags = (*tgo.OFF, '--host-tests', 'only', '--auto-split-rounds', 'true')   # no sandbox result counts, so the split needs the host run
        for name, control in (('pass', {}), ('fail', {'fail': True})):
            with self.subTest(name=name):
                self.run_dir = self.root / name
                self.control(**control)
                calls = self.calls()
                done = self.run_coordinator(*flags, env={'FAKE_EXEC_MIXED_REVISE': '1'})
                state = self.saved()
                self.assertEqual((state['exec_rounds'], self.calls() - calls), (5, 1), done.stdout + done.stderr)
                if control:
                    self.assertEqual((state['status'], state['next']), ('HOLD', 'author'))
                    self.assertEqual(state['round_limit_hold']['phase'], 'EXEC')
                    self.assertIn('"source": "test-failure"', state['delivered_review'])
                    self.assertNotIn('round_splits', state)
                    self.assertEqual(self.turns('gate'), [])
                else:
                    self.assertIn('round_splits', state, done.stdout + done.stderr)
                    self.assertIn('EXEC', state['round_splits'])
                subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.workspace, check=True)
                subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)

    def test_docs_tree_change_while_waiting_goes_to_the_reviewer(self):
        co = self.in_process('--lifecycle-mode', 'on', '--max-invocations', '60')
        self.change_while_waiting(lambda: (self.workspace / 'tracked.txt').write_text('changed while DOCS waited\n'))
        with patch.dict(os.environ, {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_DOCS_REVIEW_NO_TEST': '1'}):
            self.assertEqual(co.drive(), 'DONE', co.state.get('hold_reason'))
        state = self.saved()
        docs = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'DOCS']
        self.assertEqual([row['route'] for row in docs], ['EXEC', 'SECURITY'])
        self.assertIn('CHANGELOG.md', state['lifecycle']['docs_owned'])
        # nothing ran or was recorded for the changed tree; after its review, the reviewer's own run covers the next pass
        self.assertEqual((self.calls(), state.get('operator_verifications', [])), (0, []))
        first, second = self.turns('reviewer')
        self.assertNotEqual(first['snapshot_before'], second['snapshot_before'])

    def writers_stopped_at(self, label, expire):
        """Drive to the quality writers' local test `label`; the test script is edited while it waits for its turn, and the
        lock is then released, or (`expire`) stays held until the wait runs out."""
        self.tearDown_workspace()   # each label starts from the committed tree
        (self.workspace / 'new_code.py').write_text(writers.CODE)
        (self.workspace / 'tests').mkdir()
        (self.workspace / 'tests' / 'test_new_code.py').write_text('import new_code\n')
        co = self.in_process(*writers.RUN)
        real, script = co._test_run, self.workspace / 'test_check.py'

        def waiting_run(name, *args):
            if name != label:
                return real(name, *args)
            saved = co.args.exec_turn_timeout
            co.args.exec_turn_timeout = 1 if expire else 300   # bounded either way: a stuck lock fails, never hangs
            finish = self.change_while_waiting(lambda: script.write_text(CHECK + '# edited while waiting\n'),
                                               release=not expire)
            try:
                return real(name, *args)
            finally:
                co.args.exec_turn_timeout = saved
                finish()
        with patch.object(co, '_test_run', waiting_run), patch.dict(os.environ, writers.NOTE):
            self.assertEqual(co.drive(), 'HOLD')
        self.assertIn('the workspace changed while the local test waited for its turn', co.state['hold_reason'])
        return script

    def test_an_expired_wait_never_rolls_back_an_edit(self):
        for label, ran in (('baseline', 0), ('simplifier', 1)):
            with self.subTest(label=label):
                self.run_dir, calls = self.root / f'expired-{label}', self.calls()
                script = self.writers_stopped_at(label, expire=True)
                self.assertEqual((script.read_text(), self.calls() - calls), (CHECK + '# edited while waiting\n', ran))
                self.assertEqual((self.workspace / 'writer_note.py').exists(), bool(ran))   # nothing was rolled back

    def test_resume_runs_the_local_test_only_on_the_tree_it_has_to_judge(self):
        for label in ('baseline', 'simplifier'):
            with self.subTest(label=label):
                self.run_dir, calls = self.root / f'resume-{label}', self.calls()
                script = self.writers_stopped_at(label, expire=False)
                stopped, reason = self.calls(), self.saved()['hold_reason']
                again = self.run_operator_action('resume', *writers.RUN, env=writers.NOTE)
                self.assertEqual((self.saved()['hold_reason'], self.calls()), (reason, stopped), again.stdout + again.stderr)
                self.assertEqual(script.read_text(), CHECK + '# edited while waiting\n')
                script.write_text(CHECK)   # the edit is taken back
                done = self.run_operator_action('resume', *writers.RUN, env=writers.NOTE)
                self.assertIn(twl.DONE, done.stdout, done.stdout + done.stderr)
                self.assertEqual(self.calls() - calls, 2)   # the baseline and the writer's check
                self.assertEqual(self.saved()['lifecycle']['quality_writers']['simplifier']['state'], 'wrote')

    def test_a_resume_after_an_interrupted_rollback_goes_on(self):
        """The writer's change failed its local test and was put back, but the process ended before that was saved."""
        class Interrupted(BaseException):
            pass
        (self.workspace / 'new_code.py').write_text(writers.CODE)
        (self.workspace / 'tests').mkdir()
        (self.workspace / 'tests' / 'test_new_code.py').write_text('import new_code\n')
        co = self.in_process(*writers.RUN)
        test_run, rollback = co._test_run, co._writer_rollback

        def failing_run(name, *args):
            self.control(fail=name == 'simplifier')
            try:
                return test_run(name, *args)
            finally:
                self.control()

        def interrupted(*args):
            rollback(*args)
            raise Interrupted
        with patch.object(co, '_test_run', failing_run), patch.object(co, '_writer_rollback', interrupted), \
                patch.dict(os.environ, writers.NOTE), self.assertRaises(Interrupted):
            co.drive()
        self.assertEqual(self.tree(), self.saved()['lifecycle']['writer_leg']['input_oid'])
        calls = self.calls()
        done = self.run_operator_action('resume', *writers.RUN, env=writers.NOTE)
        self.assertIn(twl.DONE, done.stdout, done.stdout + done.stderr)
        self.assertEqual((self.calls(), self.saved()['lifecycle']['quality_writers']['simplifier']['state']), (calls, 'no-op'))
        self.assertFalse((self.workspace / 'writer_note.py').exists())

    def test_docs_failure_route_from_every_caller(self):
        def prepared():
            co = self.coordinator('--test-command', 'python3 -m unittest', '--lifecycle-mode', 'on')
            co.state.update(phase='EXEC', next='docs')
            tree = self.tree()
            co.state['lifecycle'].update(stage='DOCS', candidate_oid=tree, docs_approval=co._save_approval_manifest('docs'))
            return co

        def failed(co):
            def review(tree, paths, recheck=False):
                rows = co._host_failure_findings(self.record(co, 1), 0)
                return {'sequence': 0, 'test_failure': rows, 'finding_ids': []}
            return review

        def check(co):
            life = co.state['lifecycle']
            self.assertEqual((life['stage'], life['pending'], life['receipts'][-1]['route'], co.state['next']),
                             ('EXEC', None, 'EXEC', 'author'))
            self.assertIn('CHANGELOG.md', life['docs_owned'])
            self.assertFalse({'writer_git', 'docs_feedback', 'docs_recheck', 'docs_skip', 'docs_only'} & set(life))
            self.assertIn('"source": "test-failure"', co.state['delivered_review'])
            self.tearDown_workspace()

        with self.subTest(caller='writer skip'):
            co = prepared()
            (self.workspace / 'CHANGELOG.md').write_text('operator docs\n')
            co.state['lifecycle']['candidate_oid'] = self.tree()
            co._docs_review_turn = failed(co)
            request = twl.wl.stage_request(co.state['lifecycle'], 'docs-writer')
            self.assertTrue(co._docs_writer_skip(request))
            check(co)
        with self.subTest(caller='docs-only fix'):
            self.run_dir = self.root / 'docs-only'
            co = prepared()
            (self.workspace / 'CHANGELOG.md').write_text('author docs\n')
            co.state['lifecycle'].update(candidate_oid=self.tree(), docs_only={'paths': ['CHANGELOG.md'], 'tree': self.tree()})
            co._docs_review_turn = failed(co)
            co.worktree_docs_review_only_turn()
            check(co)


if __name__ == '__main__':
    unittest.main()

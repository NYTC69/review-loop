"""WI-WAIT-COMMAND: `wait` returns once nothing works on a run and says where it stands in at most ten lines; a foreground
run, resume and reject print the same lines; a new run takes the operator file without --config; ROLES: names who works.
Real coordinator processes on the fake CLIs."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import time
import unittest
from unittest import mock

from paired_session import scratch_test_helpers
from paired_session import test_one_command as toc
from paired_session import test_worktree_lifecycle as twl

rc, MODULE, REPO = twl.rc, toc.MODULE, toc.Path(toc.MODULE).parent.parent
VARIABLE = 'PAIRED_SESSION_INTERNAL_TEST_OPERATOR_DIR'
RELEASED = '8565c8b'   # release 3.39.0
LABELS = ('STATUS:', 'REASON:', 'REVIEWS:', 'NEXT:', 'COMMAND:', 'FILE:')


def summary(stdout):
    """The summary lines of a foreground command: the run of labelled lines directly before its last line."""
    found = []
    for line in reversed(stdout.splitlines()[:-1]):
        if not line.startswith(LABELS):
            break
        found.insert(0, line)
    return found


class Base(unittest.TestCase):
    locals().update({name: getattr(toc.OneCommandTests, name) for name in (
        *twl._HELPERS, 'args', 'existing_change', 'go', 'other_dir', 'short', 'script', 'ok', 'held', 'state', 'profile')})

    def setUp(self):
        twl.WorktreeLifecycleActivationTests.setUp(self)
        scratch_test_helpers.isolate_tempdir(self)
        self.operator = self.root / 'operator'
        self.operator.mkdir()
        patched = mock.patch.dict(os.environ, {VARIABLE: str(self.operator)})
        patched.start()
        self.addCleanup(patched.stop)

    def wait(self, *extra, run_dir=None):
        return self.short('wait', *extra, run_dir=run_dir)

    def saved(self, state, rows=()):
        """A run folder holding this state."""
        self.run_dir.mkdir(exist_ok=True)
        (self.run_dir / 'state.json').write_text(json.dumps(state))
        (self.run_dir / 'progress.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))

    def lines(self, **state):
        return rc.summary_lines(self.run_dir.resolve(), {'version': rc.STATE_VERSION, 'status': 'HOLD', 'phase': 'EXEC', **state})

    def command_of(self, lines):
        found = [line for line in lines if line.startswith('COMMAND: ')]
        return found[0] if found else ''

    def files(self):
        return {str(path): (path.stat().st_mtime_ns, path.read_bytes())
                for base in (self.run_dir, self.workspace) for path in base.rglob('*') if path.is_file()}


class WaitTests(Base):
    def test_timeout_values(self):
        self.saved({'version': rc.STATE_VERSION, 'status': 'DONE'})
        for value in ('-1', 'nan', 'inf', 'soon'):
            with self.subTest(value):
                self.held(self.wait('--timeout-minutes', value), 'REFUSED: --timeout-minutes')
        for extra in ((), ('--timeout-minutes', '0'), ('--timeout-minutes', '0.5')):
            self.ok(self.wait(*extra), 'STATUS: DONE')
        self.held(self.short('status', '--timeout-minutes', '1'), 'only for wait')

    def test_ten_line_limit(self):
        proposal = self.root / 'proposal.md'
        proposal.write_text('choices\n')
        reason = 'EXEC round limit reached ' + 'very long\n' * 500
        rows = [{'ts': '2026-01-01T00:00:00Z', 'kind': 'verdict', 'verdict': 'REVISE'},
                {'ts': '2026-01-01T00:00:01Z', 'kind': 'verdict', 'verdict': 'FAIL', 'source': 'gate'}]
        self.saved({}, rows)
        lines = self.lines(hold_reason=reason, round_limit_hold={'hold_reason': reason, 'proposal': str(proposal)},
                           finding_ledger=[{'id': f'F{n:03d}', 'status': 'open'} for n in range(40)])
        self.assertLessEqual(len(lines), 10)
        self.assertFalse([line for line in lines if '\n' in line])
        self.assertLessEqual(len(lines[1]), len('REASON: ') + 400)
        self.assertEqual(lines[2], 'REVIEWS: reviewer REVISE, gate FAIL; open ' + ', '.join(f'F{n:03d}' for n in range(8)) + ' (+32)')
        self.assertEqual(lines[-1], f'FILE: {proposal}')

    def test_no_readable_run(self):
        missing = self.root / 'missing'
        self.held(self.wait(run_dir=missing), 'STATUS: no readable run')
        self.assertFalse(missing.exists())
        for name, text in (('empty', None), ('corrupt', '{'), ('list', '[]')):
            folder = self.root / name
            folder.mkdir()
            if text is not None:
                (folder / 'state.json').write_text(text)
            before = sorted(folder.iterdir())
            self.held(self.wait(run_dir=folder), 'STATUS: no readable run')
            self.assertEqual(sorted(folder.iterdir()), before)

    @unittest.skipIf(os.name == 'nt', 'nothing is detached on Windows')
    def test_detached_start_failed(self):
        record, _ = rc.detach_paths(self.run_dir)
        log = record.with_name(record.stem + '.log')
        log.write_text('starting\nHOLD: the workspace is busy\n')
        for code, shown in ((2, 'exit 2'), (None, 'no exit code recorded')):
            record.write_text(json.dumps({'log': str(log), 'status': 'exited', 'exit_code': code}))
            self.held(self.wait(), f'without making a run ({shown}): HOLD: the workspace is busy', f'FILE: {log}')

    def test_old_and_partial_state(self):
        self.saved({'status': 'HOLD', 'version': rc.STATE_VERSION})
        result = self.held(self.wait(), 'since unknown (no matching time)')
        self.assertNotIn('Traceback', result.stderr)
        for status in ('HOLD', 'DONE', 'ACTIVE'):
            with self.subTest(status):
                self.saved({'status': status, 'version': 1})
                result = self.wait()
                self.assertEqual(result.returncode, 0 if status == 'DONE' else 2, result.stdout + result.stderr)
                self.assertIn('NEXT: ' + rc.OLD_STATE_REFUSAL, result.stdout)
                self.assertEqual(self.command_of(result.stdout.splitlines()), '')
        for status in ('ABORTED', 'CLOSED', 'REPORTED', 'ACCEPTED'):   # a finished run of any format, with a left-over turn
            with self.subTest(status):
                self.saved({'status': status, 'version': 1, 'active': {'sequence': 1}})
                self.assertEqual(self.command_of(self.ok(self.wait()).stdout.splitlines()), '')

    def test_stale_stop_row(self):
        rows = [{'ts': '2026-01-01T00:00:00Z', 'kind': 'terminal', 'status': 'HOLD', 'reason': 'an earlier stop'}]
        self.saved({'version': rc.STATE_VERSION, 'status': 'HOLD', 'hold_reason': 'the present stop'}, rows)
        result = self.held(self.wait(), 'REASON: the present stop', 'since unknown')
        self.assertNotIn('earlier', result.stdout)

    def test_test_evidence_stop(self):
        self.saved({})
        test = 'python3 -m unittest'
        state = {'hold_reason': rc.TEST_EVIDENCE_HOLD, 'config': {'test_command': test}}
        lines = self.lines(**state)
        self.assertIn(rc.saved_command(self.run_dir.resolve(), 'attach-verification', '--command', test), self.command_of(lines))
        self.assertIn('withdraw-findings', ' '.join(lines))
        self.saved({}, [{'ts': '2026-01-01T00:00:00Z', 'kind': 'terminal', 'status': 'HOLD',
                         'reason': rc.brief_reason(rc.TEST_EVIDENCE_HOLD)}])
        record = {'exit_code': 0, 'command': test, 'time': '2026-01-02T00:00:00+00:00'}
        self.assertTrue(self.command_of(self.lines(**state, operator_verifications=[record])).endswith(' resume --run-dir '
                        + str(self.run_dir.resolve())) or os.name == 'nt')
        stale = {**record, 'time': '2025-12-31T00:00:00+00:00'}
        self.assertIn('attach-verification', self.command_of(self.lines(**state, operator_verifications=[stale])))
        report = self.lines(hold_reason=rc.REPORT_TEST_EVIDENCE_GUIDANCE, config={'test_command': test, 'review_report': True})
        self.assertNotIn('attach-verification', self.command_of(report))

    def test_cap_stops(self):
        self.saved({})
        for reason in ('invocation limit reached', 'the gate needs at least 2 more invocations; resume with a higher --max-invocations, or abort'):
            with self.subTest(reason):
                command = self.command_of(self.lines(hold_reason=reason, config={'max_invocations': 30}))
                self.assertIn('--max-invocations', command)
                self.assertIn('40', command)

    def test_report_hold_names_the_report(self):
        self.saved({})
        report = self.run_dir.resolve() / 'review-report.md'
        report.write_text('incomplete\n')
        state = {'hold_reason': 'reviewer HOLD', 'config': {'review_report': True}}
        self.assertEqual(self.lines(**state)[-1], f'FILE: {report}')
        self.saved({'version': rc.STATE_VERSION, 'status': 'HOLD', 'phase': 'EXEC', **state})
        self.held(self.wait(), f'FILE: {report}')

    def test_resumed_run_without_a_new_turn_has_no_time(self):
        stop = {'ts': '2026-01-01T00:00:00Z', 'kind': 'terminal', 'status': 'HOLD'}
        self.saved({'version': rc.STATE_VERSION, 'status': 'ACTIVE'}, [{**stop, 'kind': 'dispatch'}, stop])
        self.held(self.wait(), 'STATUS: ACTIVE · since unknown (no matching time)')

    def test_a_gate_fail_that_was_repaired_since(self):
        self.saved({}, [{'ts': '2026-01-01T00:00:00Z', 'kind': 'verdict', 'verdict': 'FAIL', 'source': 'gate-recheck'},
                        {'ts': '2026-01-01T00:00:01Z', 'kind': 'verdict', 'verdict': 'APPROVE'}])
        for status, shown in (('fixed', 'gate FAIL (every item fixed since)'), ('open', 'gate FAIL; open F001')):
            lines = self.lines(status='DONE', gate_fail_items=[{'id': 'F001'}], finding_ledger=[{'id': 'F001', 'status': status}])
            self.assertEqual(lines[1], 'REVIEWS: reviewer APPROVE, ' + shown)

    def test_operator_abort_reason(self):
        self.saved({'version': rc.STATE_VERSION, 'status': 'ABORTED', 'abort_kind': 'operator',
                    'operator_abort': {'reason': 'superseded by another item ' + 'x' * 600}})
        lines = self.ok(self.wait(), 'REASON: aborted by operator: superseded by another item').stdout.splitlines()
        self.assertLessEqual(len(lines[1]), len('REASON: ') + 400)

    def test_report_run_is_never_given_a_refused_command(self):
        # scenario: a report run stops where a delivery run would take a note, an added round or a successor
        self.saved({})
        expired = 'whole-WI deadline reached: 61s since the run started (--wi-deadline 60s)'
        report = {'review_report': True}
        self.assertIn(' abort ', self.command_of(self.lines(hold_reason=expired, config=report)))
        self.assertIn('--scope-change', self.command_of(self.lines(hold_reason=expired, config={})))
        passed = {'hold_reason': 'reviewer HOLD', 'config': {'wi_deadline': 60}, 'started_at': 0}
        self.assertIn('--scope-change', self.command_of(self.lines(**passed)))
        self.assertIn(' abort ', self.command_of(self.lines(hold_reason='invocation limit reached (report budget 6)',
                                                            config=report, report_budget=6, invocations_used=6)))
        for reason in ('rejected-tree', 'reviewer requests an operator ruling', 'EXEC round limit reached'):
            command = self.command_of(self.lines(hold_reason=reason, config=report,
                                                 round_limit_hold={'hold_reason': reason}))
            self.assertNotRegex(command, ' note |--add-rounds|--scope-change')

    def test_dead_coordinator_and_pending_delivery(self):
        self.saved({'version': rc.STATE_VERSION, 'status': 'ACTIVE', 'phase': 'EXEC', 'active': {'sequence': 3}},
                   [{'ts': '2026-01-01T00:00:00Z', 'kind': 'dispatch'}])
        result = self.held(self.wait(), 'since 2026-01-01T00:00:00Z', 'REASON: the coordinator ended without a result')
        self.assertIn('--retry-uncertain', self.command_of(result.stdout.splitlines()))
        self.saved({'version': rc.STATE_VERSION, 'status': 'ACTIVE'})
        self.assertNotIn('--retry-uncertain', self.command_of(self.held(self.wait()).stdout.splitlines()))
        self.saved({'version': rc.STATE_VERSION, 'status': 'HOLD', 'delivery_pending': 'abc123'})
        command = self.command_of(self.held(self.wait()).stdout.splitlines())
        self.assertIn('accept', command)
        self.assertIn('abc123', command)

    def still_working(self):
        result = self.wait('--timeout-minutes', '0')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1, result.stdout)

    def test_working_and_detach_starting(self):
        self.saved({'version': rc.STATE_VERSION, 'status': 'HOLD'})
        with rc.run_lease(self.run_dir):
            self.still_working()
            call = subprocess.Popen([sys.executable, MODULE, 'wait', '--run-dir', str(self.run_dir)], text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(call.kill)
            time.sleep(1.5)
            self.assertIsNone(call.poll())
        out, err = call.communicate(timeout=toc.TIME_LIMIT)
        self.assertEqual(call.returncode, 2, out + err)
        self.assertIn('STATUS: HOLD', out)
        if os.name != 'nt':   # a detached start holds its lock before it opens the run
            _, lock = rc.detach_paths(self.run_dir)
            fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
            self.addCleanup(os.close, fd)
            rc.fcntl.flock(fd, rc.fcntl.LOCK_EX)
            self.still_working()

    def test_stop(self):
        stopped = self.held(self.go(*toc.AT_LIMIT, env=self.script(toc.A)), toc.LIMIT)
        result = self.held(self.wait(), 'STATUS: HOLD · EXEC · since 20', 'REASON: EXEC round limit reached', 'open F001')
        lines = result.stdout.splitlines()
        self.assertLessEqual(len(lines), 10)
        self.assertEqual(lines, summary(stopped.stdout))
        self.assertTrue(lines[-1].startswith('FILE: '), lines)
        self.assertTrue(stopped.stdout.splitlines()[-1].startswith(toc.LIMIT))

    def test_done_and_finished(self):
        self.ok(self.go(*toc.OFF), twl.DONE)
        result = self.ok(self.wait(), 'STATUS: DONE')
        self.assertIn('accept', self.command_of(result.stdout.splitlines()))
        issued = self.ok(self.short('accept', '--intent-only'))
        self.ok(self.short('accept', '--expect', json.loads(issued.stdout)['digest']), 'ACCEPTED')
        result = self.ok(self.wait(), 'STATUS: ACCEPTED')
        self.assertEqual(self.command_of(result.stdout.splitlines()), '')

    def test_reads_only(self):
        self.held(self.go(*toc.AT_LIMIT, env=self.script(toc.A)), toc.LIMIT)
        (self.operator / 'paired-session.json').write_text('not json')   # no profile is read
        before = self.files()
        with mock.patch('subprocess.Popen', side_effect=AssertionError('wait started a process')), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(rc.main(['wait', '--run-dir', str(self.run_dir)]), 2)
        self.assertIn('STATUS: HOLD', out.getvalue())
        self.assertEqual(self.files(), before)

    def test_windows_placeholder(self):
        self.saved({})
        with mock.patch.object(rc.winplat, 'IS_WINDOWS', True):
            _, command = rc.summary_decision({
                'version': rc.STATE_VERSION, 'status': 'HOLD', 'hold_reason': rc.TEST_EVIDENCE_HOLD,
                'config': {'test_command': 'python -c "pass"'}}, None)
        self.assertIn('<configured test command>', command)


class SummaryTests(Base):
    def test_single_next_and_command(self):
        stopped = self.held(self.go(*toc.AT_LIMIT, env=self.script(toc.A)), toc.LIMIT)
        for label in ('NEXT: ', 'COMMAND: '):
            self.assertEqual(sum(line.startswith(label) for line in stopped.stdout.splitlines()), 1, stopped.stdout)
        self.assertIn('NEXT: resume --add-rounds N (1-10) continues this run with N more rounds; '
                      'note --scope-change starts a successor run; or abort', stopped.stdout)
        self.saved({})
        row = {'id': 'R1', 'test_waiver': {'tree_sha256': 'a'}}
        lines = self.lines(hold_reason=rc.TEST_EVIDENCE_HOLD, operator_rulings=[row], waiver_awaiting_resume=['R1', None])
        self.assertIn('NEXT: plain resume reviews the same tree again; no host test run is needed while the workspace is unchanged', lines)

    def test_foreground_matches_wait(self):
        first = self.ok(self.go(*toc.OFF), twl.DONE)
        self.assertEqual(summary(first.stdout), self.ok(self.wait()).stdout.splitlines())
        for result in (self.ok(self.short('resume'), twl.DONE),):
            self.assertEqual(summary(result.stdout), summary(first.stdout))
        issued = self.ok(self.short('reject', '--text', 'once more', '--intent-only'))
        rejected = self.short('reject', '--text', 'once more', '--expect', json.loads(issued.stdout)['digest'])
        self.assertTrue(summary(rejected.stdout), rejected.stdout + rejected.stderr)
        self.assertEqual(summary(rejected.stdout), self.wait().stdout.splitlines())

    def test_renderer_failure(self):
        self.ok(self.go(*toc.OFF), twl.DONE)
        with mock.patch.object(rc, 'summary_lines', side_effect=KeyError('gone')), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(rc.main(['resume', '--run-dir', str(self.run_dir)]), 0)
        self.assertEqual(out.getvalue().splitlines()[-1], 'DONE (acceptance pending)')
        self.assertIn('WARNING: the summary of this run could not be written', out.getvalue())

    def test_refusal_unchanged(self):
        self.ok(self.go(*toc.OFF), twl.DONE)
        with rc.run_lease(self.run_dir):
            refused = self.held(self.short('resume'), 'HOLD: another coordinator currently owns this run')
        self.assertEqual(len(refused.stdout.splitlines()), 1, refused.stdout)


class ProfileTests(Base):
    def write(self, name, context):
        path = self.operator / name
        path.write_text(json.dumps({'usage_context': context}))
        return path

    def used(self, name, *extra):
        self.run_dir = self.root / name
        self.ok(self.go(*toc.OFF, *extra), twl.DONE)
        state = self.state()
        return state['config'].get('usage_context'), state.get('profile')

    def test_order_and_linked_worktree(self):
        folder = self.workspace / '.review-loop'
        folder.mkdir(exist_ok=True)
        (folder / 'paired-session.json').write_text(json.dumps({'usage_context': 'from the workspace'}))
        self.assertEqual(self.used('workspace-only'), ('from the workspace', None))
        general = self.write('paired-session.json', 'general')
        self.assertEqual(self.used('general'), ('general', str(general.resolve())))
        named = self.write('paired-session.workspace.json', 'named')
        self.assertEqual(self.used('named'), ('named', str(named.resolve())))
        other = self.profile('other.json', {'usage_context': 'explicit'})
        self.assertEqual(self.used('explicit', '--config', str(other))[0], 'explicit')
        linked = self.root / 'linked'
        subprocess.run(['git', 'worktree', 'add', '-q', str(linked)], cwd=self.workspace, check=True)
        self.assertEqual(rc.operator_profile(linked), named)

    def test_bad_operator_file(self):
        for text in ('not json', '{"nope": 1}'):
            (self.operator / 'paired-session.json').write_text(text)
            self.held(self.go(*toc.OFF), 'REFUSED: ')
            self.assertFalse((self.run_dir / 'state.json').exists())


class RolesTests(Base):
    def roles(self, result):
        found = [line for line in result.stdout.splitlines() if line.startswith('ROLES: ')]
        self.assertEqual(len(found), 1, result.stdout + result.stderr)
        return found[0]

    def test_run_resume_switch_detach(self):
        profile = self.operator / 'paired-session.json'
        profile.write_text('{}')
        first = self.held(self.go(*toc.AT_LIMIT, env=self.script(toc.A)), toc.LIMIT)
        line = self.roles(first)
        for part in ('author codex ', ' low, reviewer ', f'; profile {profile.resolve()}'):
            self.assertIn(part, line)
        self.assertNotIn('gate ', line)
        self.assertNotIn('shadow ', line)
        switched = self.short('resume', '--reviewer-effort', 'high', '--add-rounds', '1', env=self.script('approve', 'approve'))
        self.assertRegex(self.roles(switched), r'reviewer \S+ \S+ high')
        self.assertEqual(self.roles(self.short('resume')), self.roles(switched))

    @unittest.skipIf(os.name == 'nt', 'detach is POSIX only')
    def test_detached_start(self):
        result = self.go(*toc.OFF, '--detach')
        lines = self.ok(result).stdout.splitlines()
        self.assertTrue(lines[-2].startswith('ROLES: author codex '), lines)
        self.assertTrue(lines[-1].startswith('DETACHED: pid '), lines)
        finished = self.ok(self.wait(), 'STATUS: DONE')
        self.assertLessEqual(len(finished.stdout.splitlines()), 10)
        resumed = self.ok(self.short('resume', '--detach', '--reviewer-effort', 'high'))
        self.assertIn(' high', self.roles(resumed))
        self.wait()


class CompatibilityTests(Base):
    def test_last_release_run(self):
        old = self.root / 'released'
        old.mkdir()
        archive = subprocess.run(['git', 'archive', RELEASED], cwd=REPO, capture_output=True, check=True)
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as packed:
            packed.extractall(old)
        command = self.command(*toc.AT_LIMIT)
        command[1] = str(old / 'paired_session' / 'coordinator.py')
        self.held(subprocess.run([*command, '--skip-probe'], cwd=self.root, env={**os.environ, **self.script(toc.A)},
                                 text=True, capture_output=True, timeout=toc.TIME_LIMIT), toc.LIMIT)
        (self.operator / 'paired-session.json').write_text('{"usage_context": "newer"}')
        self.held(self.wait(), 'STATUS: HOLD', 'COMMAND: ')
        resumed = self.short('resume', '--add-rounds', '1', env=self.script('approve'))
        self.ok(resumed, twl.DONE, 'profile none')
        self.assertNotIn('profile', self.state())


class IsolationTests(unittest.TestCase):
    def test_no_real_operator_folder(self):
        with scratch_test_helpers.tempfile.TemporaryDirectory() as home:
            folder = Path(home) / '.config' / 'review-loop'
            folder.mkdir(parents=True)
            (folder / 'paired-session.json').write_text('poisoned')
            env = {key: value for key, value in os.environ.items() if key != VARIABLE}
            env.update(HOME=home, USERPROFILE=home)
            script = ('import os, sys\n{}\nsys.path.insert(0, sys.argv[1])\nimport paired_session.coordinator as rc\n'
                      'print(os.environ.get(sys.argv[2], "unset"))\nprint(rc.operator_profile(sys.argv[3]))\n')
            def child(first):
                return subprocess.run([sys.executable, '-c', script.format(first), str(REPO), VARIABLE, home], env=env,
                                      text=True, capture_output=True, check=True).stdout.splitlines()
            tested = child('import unittest')
            self.assertNotEqual(tested[0], 'unset')
            self.assertEqual(tested[1], 'None')
            real = child('')
            self.assertEqual(real[0], 'unset')
            self.assertEqual(Path(real[1]), folder / 'paired-session.json')


if __name__ == '__main__':
    unittest.main()

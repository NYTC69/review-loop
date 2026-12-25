"""At an EXEC round limit the coordinator adds up to two rounds while the last author turn closes every earlier blocker; a
round-limit stop writes a proposal file; an operator change always gets one more SECURITY review. Fake provider CLIs only."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import unittest
from unittest import mock

from paired_session import test_d09_c1b2 as d09
from paired_session import test_gate_once as tgo
from paired_session import test_wi_postgate as postgate
from paired_session import test_worktree_lifecycle as twl

rc, DONE = twl.rc, twl.DONE
OFF = (*tgo.OFF, '--adversarial-gate', 'off')
LIMIT = 'HOLD: EXEC round limit reached'
TIME_LIMIT = 60   # seconds for one coordinator process: a mistake that waits fails instead of hanging
A, B, C, D, E = (f'correctness:{name} total is wrong' for name in ('first', 'second', 'third', 'fourth', 'fifth'))


class RoundLimitTests(unittest.TestCase):
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name)
                     for name in (*twl._HELPERS, 'setUp', 'args', 'existing_change')})
    state, clean = tgo.GateOnceTests.state, tgo.GateOnceTests.clean

    def run_coordinator(self, *extra, env=None, action='run'):
        command = self.command(*extra)
        command[2] = action
        return subprocess.run([*command, '--skip-probe'], cwd=self.root, env={**os.environ, **(env or {})}, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=TIME_LIMIT)

    def run_operator_action(self, action, *extra, env=None):
        """accept with its intent step, both processes under the time limit."""
        issued = self.run_coordinator(*extra, '--intent-only', action=action, env=env)
        if issued.returncode:
            return issued
        return self.run_coordinator(*extra, '--expect', json.loads(issued.stdout)['digest'], action=action, env=env)

    def script(self, *steps, phase='EXEC'):
        path = self.root / f'{self.run_dir.name}-{phase}.txt'
        path.write_text('\n'.join(steps) + '\n')
        return {f'FAKE_WI_{phase}_REVIEWS': str(path)}

    def added(self, state=None):
        return [row for row in (state or self.state()).get('round_extensions', []) if row.get('by') == 'coordinator']

    def in_process(self, *extra):
        co = rc.Coordinator(rc.parser().parse_args(self.command(*extra)[2:]))
        return co

    def at_limit(self, *extra):
        """An in-process run in EXEC with three rounds used and the last author turn at sequence 10."""
        co = self.in_process(*OFF, *extra)
        co.state.update(phase='EXEC', exec_rounds=3, sequence=11,
                        author_rounds=[{'phase': 'EXEC', 'round': 3, 'sequence': 10}])
        return co

    def blocker(self, co, sequence, summary='wrong total', **fields):
        [row] = co.record_findings('reviewer', 'EXEC', sequence, [
            {'severity': 'MAJOR', 'file': 'sum_ints.py', 'summary': summary, 'failure_scenario': 'a wrong sum is returned',
             'category': 'correctness'}])
        saved = next(item for item in co.state['finding_ledger'] if item['id'] == row['id'])
        saved.update(fields)
        return saved

    def proposal(self, state=None):
        return Path((state or self.state())['round_limit_hold']['proposal']).read_text()

    # --- the setting -------------------------------------------------------------------------------------------------------
    def test_new_run_defaults(self):
        config = self.in_process(*OFF).state['config']
        self.assertEqual((config['auto_exec_rounds'], config['auto_split_rounds']), (2, False))

    def test_setting_zero_stops(self):
        result = self.run_coordinator(*OFF, '--auto-exec-rounds', '0', env=self.script(A, B, C, 'approve'))
        self.assertIn(LIMIT, result.stdout, result.stdout + result.stderr)
        self.assertEqual((self.state()['exec_rounds'], self.added()), (3, []))

    def test_setting_invalid_refused(self):
        for value in ('3', '-1', 'two'):
            with self.subTest(cli=value), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                rc.parser().parse_args(self.command('--auto-exec-rounds', value)[2:])
        for value in (3, -1, True, '2'):
            with self.subTest(profile=value):
                profile = self.root / 'profile.json'
                profile.write_text(json.dumps({'auto_exec_rounds': value}))
                result = self.run_coordinator(*OFF, '--config', str(profile))
                self.assertIn('auto_exec_rounds', result.stdout + result.stderr)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((self.run_dir / 'state.json').exists())

    def test_saved_run_keeps_behavior(self):
        env = self.script(A, B, C, 'approve')
        self.run_coordinator(*OFF, '--auto-exec-rounds', '0', '--auto-split-rounds', 'false', env=env)
        state = self.state()
        del state['config']['auto_exec_rounds']
        (self.run_dir / 'state.json').write_text(json.dumps(state))
        differs = self.run_coordinator(*OFF, '--auto-exec-rounds', '2', action='resume', env=env)
        self.assertIn('resume configuration differs: auto_exec_rounds', differs.stdout + differs.stderr)
        same = self.run_coordinator(*OFF, action='resume', env=env)
        self.assertNotIn('REFUSED', same.stdout + same.stderr)
        state = self.state()
        self.assertNotIn('auto_exec_rounds', state['config'])
        self.assertFalse(state['config']['auto_split_rounds'])
        self.assertEqual(self.added(state), [])

    # --- the added rounds --------------------------------------------------------------------------------------------------
    def test_approval_in_added_round_one_and_two(self):
        for rounds, steps in ((4, (A, B, C)), (5, (A, B, C, D))):
            with self.subTest(rounds=rounds):
                self.run_dir = self.root / f'approve-{rounds}'
                flags = ('--lifecycle-mode', 'off', '--adversarial-gate', 'off', '--shadow', 'on')
                result = self.run_coordinator(*flags, env=self.script(*steps, 'approve'))
                self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
                state = self.state()
                self.assertEqual((state['exec_rounds'], len(self.added(state))), (rounds, rounds - 3))
                self.assertIn('the coordinator adds EXEC round 1 of 2', result.stdout)
                self.assertIn('auto-round', (self.run_dir / 'progress.jsonl').read_text())
                reasons = [state['shadow_decisions'][key]['reason'] for key in sorted(state['shadow_decisions'], key=int)]
                self.assertNotIn('round-cap', reasons[:-1])   # only the last review, the approval, is a final one
                status = self.run_coordinator(*flags, action='status')
                self.assertIn(f'Rounds added by the coordinator: EXEC +{rounds - 3}', status.stderr)
                accepted = self.run_operator_action('accept', *flags)
                self.assertIn('ACCEPTED', accepted.stdout, accepted.stdout + accepted.stderr)
                self.assertIn(f'协调器自动追加轮次：EXEC +{rounds - 3}', (self.run_dir / 'delivery-report.md').read_text())
                self.clean()

    def test_no_third_round(self):
        result = self.run_coordinator(*OFF, env=self.script(A, B, C, D, E, 'approve'))
        self.assertIn(LIMIT, result.stdout, result.stdout + result.stderr)
        state = self.state()
        self.assertEqual((state['exec_rounds'], len(self.added(state))), (5, 2))
        self.assertTrue([row for row in state['finding_ledger'] if row['status'] == 'open'])

    def test_old_blocker_stops(self):
        result = self.run_coordinator(*OFF, env=self.script(A, B, 'keep'))
        self.assertIn(LIMIT, result.stdout, result.stdout + result.stderr)
        self.assertEqual((self.state()['exec_rounds'], self.added()), (3, []))
        self.run_dir = self.root / 'reopened'
        co = self.at_limit()
        row = self.blocker(co, 11)
        self.assertTrue(co._auto_round_due())
        row['regressed_finding_id'] = row['id']   # any earlier row: opened again
        self.assertFalse(co._auto_round_due())

    def test_stop_rules_ruling_secret_add_nothing(self):
        structural = [f'correctness:[class: sums] {name}' for name in ('one', 'two', 'three')]
        cases = (
            ('stop-rule', (), lambda: self.script(A, 'keep', 'keep'), 'HOLD: ' + rc.STILL_OPEN_REASON),
            ('structural', (), lambda: self.script(*structural), LIMIT),
            ('ruling', ('--max-exec-rounds', '1'), lambda: {'FAKE_EXEC_RULING_ONCE': str(self.root / 'ruled')}, LIMIT),
            ('secret', ('--max-exec-rounds', '1'), lambda: {'FAKE_AUTHOR_SECRET': 'config_key.py'}, 'HOLD: '),
        )
        for name, flags, env, reason in cases:
            with self.subTest(name):
                self.run_dir = self.root / name
                result = self.run_coordinator(*OFF, *flags, env=env())
                self.assertIn(reason, result.stdout, result.stdout + result.stderr)
                self.assertEqual(self.added(), [])
                self.clean()

    def test_structural_stop_below_the_limit_writes_a_proposal(self):
        steps = [f'correctness:[class: sums] {name}' for name in ('one', 'two', 'three')]
        result = self.run_coordinator(*OFF, '--max-exec-rounds', '5', env=self.script(*steps))
        self.assertIn('HOLD: structural fix / re-scope needed', result.stdout, result.stdout + result.stderr)
        state = self.state()
        self.assertIn(f"PROPOSAL: {state['stop_proposal']['proposal']}", result.stdout)
        choices = Path(state['stop_proposal']['proposal']).read_text().split('## Choices', 1)[1]
        self.assertIn(' note ', choices)
        self.assertNotIn('--add-rounds', choices)
        status = self.run_coordinator(*OFF, action='status')
        self.assertIn('Round-limit proposal: ', status.stderr)

    def test_windows_commands_keep_their_words(self):
        """Rendering only; test_winend2end runs the printed lines in PowerShell."""
        argv = ['C:\\Program Files\\plugin\\bin\\paired-session', 'resume', '--workspace', 'C:\\my work\\tree',
                '--reason', 'moved to a follow-up work item', '--text', "the user's choice"]
        with mock.patch.object(rc.winplat, 'IS_WINDOWS', True):
            line = rc.operator_command_line(argv, self.root)
        words = rc.winplat.powershell_words(line)
        start = words.index('utf8') + 1
        self.assertIn(words[:start], (['python', '-X', 'utf8'], ['py', '-3', '-X', 'utf8']))
        self.assertEqual(words[start:], argv)

    def test_windows_command_with_a_double_quote_goes_through_a_script(self):
        program = str(Path(rc.__file__).resolve().parents[1] / 'bin' / 'paired-session')
        for text in ('python -c "x"', "it's $HOME", ''):
            with self.subTest(text=text):
                argv = [program, '--help', '--test-command', text]
                with mock.patch.object(rc.winplat, 'IS_WINDOWS', True):
                    line = rc.operator_command_line(argv, self.root)
                script = Path(rc.winplat.powershell_words(line)[-1])
                self.assertIn(f'sys.argv = {argv!r}', script.read_text())
                ran = subprocess.run([sys.executable, str(script)], cwd=self.root, capture_output=True, text=True,
                                     timeout=TIME_LIMIT)
                self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
                self.assertIn('--add-rounds', ran.stdout)

    def test_windows_commands_show_what_the_operator_edits(self):
        quoted = 'python3 -c "pass"'
        co = self.at_limit('--test-command', quoted, '--reviewer-command', 'grep -c "x" sum_ints.py', '--review-focus', 'the "sum"')
        co.args.raw_argv = self.command(*OFF, '--test-command', quoted, '--reviewer-command', 'grep -c "x" sum_ints.py',
                                        '--review-focus', 'the "sum"')[2:]
        first, second = self.blocker(co, 7), self.blocker(co, 8, 'wrong sign')

        def lines(phase, reason, **held):
            co.state.update(phase=phase, plan_rounds=3)
            held = {'phase': phase, 'hold_reason': reason, **held}
            with mock.patch.object(rc.winplat, 'IS_WINDOWS', True), contextlib.redirect_stdout(io.StringIO()):
                co._write_round_limit_proposal(held)
            return [line.strip() for line in Path(held['proposal']).read_text().splitlines() if ' -X utf8 ' in line]

        def one(rows, action):
            [line] = [line for line in rows if f' {action} ' in line]
            self.assertNotIn('operator-command-', line)
            return rc.winplat.powershell_words(line)

        stopped = lines('EXEC', 'EXEC round limit reached')
        self.assertIn('<new requirements>', one(stopped, 'note'))
        one(stopped, 'abort')
        stopped = lines('EXEC', 'the same class of blocker came back', way_on='note what the author should change')
        notes = [rc.winplat.powershell_words(line) for line in stopped if ' note ' in line]
        self.assertEqual([words[-1] for words in notes], ['<what the author should change>', '<new requirements>'])
        words = one([line for line in lines('PLAN', 'PLAN round limit reached') if '--intent-only' in line][:1],
                    'withdraw-findings')
        self.assertEqual([words[n + 1] for n, word in enumerate(words) if word == '--finding'], [first['id'], second['id']])

    def test_lookahead_leaves_state_unchanged(self):
        co = self.at_limit()
        row = self.blocker(co, 11)
        co.state['turns'] = [{'sequence': 11}]
        before = json.dumps(co.state, sort_keys=True)
        self.assertFalse(co._stop_rule_would_fire(11, {}, [row]))
        self.assertEqual(json.dumps(co.state, sort_keys=True), before)
        co._structural_block_hold('reviewer', 11, [row])
        self.assertEqual((co.state['unlabeled_blocking_findings'], co.state['turns'][0]['unlabeled_blocking_findings']), (1, 1))

    def test_replay_grants_once(self):
        env = self.script(A, B, C, 'approve')
        co = self.in_process(*OFF)
        save = co.save

        def stop_before_saving_the_grant():
            if co.state.get('round_extensions') and co.state['next'] == 'author':
                raise InterruptedError('stopped after the grant')
            save()

        with mock.patch.dict(os.environ, env), mock.patch.object(co, 'save', stop_before_saving_the_grant), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(InterruptedError):
            co.drive()
        result = self.run_coordinator(*OFF, action='resume', env=env)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = self.state()
        self.assertEqual((len(self.added(state)), list(state['automatic_invocation_allowances'])), (1, ['auto EXEC round 1']))

    def test_added_round_raises_invocation_limit(self):
        result = self.run_coordinator(*OFF, '--max-invocations', '8', env=self.script(A, B, C, 'approve'))
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = self.state()
        self.assertEqual((state['invocations_used'], state['automatic_invocation_allowances']), (10, {'auto EXEC round 1': 2}))

    def test_gate_fail_after_added_rounds(self):
        result = self.run_coordinator(*tgo.OFF, env={**self.script(A, B, C, 'approve'), **tgo.FAIL,
                                                     'FAKE_EXEC_STILL_OPEN': '[gate FAIL]'})
        self.assertIn('HOLD: ' + rc.GATE_SPLIT_REASON, result.stdout, result.stdout + result.stderr)
        state = self.state()
        self.assertEqual((state['gate_fail_round']['round'], state['exec_rounds'], len(self.added(state))), (4, 6, 1))
        text = self.proposal(state)
        self.assertIn('has to be fixed in this run', text)
        self.assertNotIn('withdraw-findings', text)

    def test_convergence_and_rollback_sites(self):
        for name, origin, outcome, rows in (('new', 11, 'ACTIVE', 1), ('old', 9, 'HOLD', 0)):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                self.run_dir = self.root / name
                co = rc.Coordinator(self.args())
                co.state.update(phase='EXEC', next='gate', exec_rounds=3, sequence=11,
                                author_rounds=[{'phase': 'EXEC', 'round': 3, 'sequence': 10}])
                self.blocker(co, origin)
                self.assertEqual(co.start_polish_or_done(), outcome)
                self.assertEqual(len(self.added(co.state)), rows)
        for name, origin, next_step, rows in (('rolled-new', 11, 'author', 1), ('rolled-old', 9, 'reviewer', 0)):
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()):
                self.run_dir = self.root / name
                co = rc.Coordinator(self.args())
                co.state.update(phase='EXEC', next='reviewer', exec_rounds=3, sequence=11,
                                author_rounds=[{'phase': 'EXEC', 'round': 3, 'sequence': 10}])
                co.state['lifecycle'] = {**co.state['lifecycle'], 'stage': 'EXEC', 'epoch': 1,
                                         'writer_replay': {'epoch': 1, 'writers': []},
                                         'quality_writers': {'base_oid': 'base', 'base_capture': str(self.root)}}
                retained = self.blocker(co, origin)
                with mock.patch.multiple(co, _writer_review_targets=mock.Mock(return_value=[]),
                                         _writer_unrelated_findings=mock.Mock(return_value=[retained]),
                                         _writer_rollback=mock.Mock(return_value='diff'),
                                         _revert_replay_findings=mock.DEFAULT):
                    self.assertTrue(co._writer_review_rollback('reviewer', 11))
                self.assertEqual((co.state['next'], len(self.added(co.state))), (next_step, rows))

    def test_review_only_adds_round(self):
        self.existing_change()
        result = self.run_coordinator(*tgo.ON, '--review-only', '--max-exec-rounds', '2', env=self.script(A, B, 'approve'))
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        self.assertEqual(len(self.added()), 1)

    def test_auto_split_on_unchanged(self):
        result = self.run_coordinator(*OFF, '--auto-split-rounds', 'true', env={'FAKE_EXEC_MIXED_REVISE': '1'})
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        self.assertEqual((self.state()['exec_rounds'], self.added()), (5, []))

    def test_report_mode_adds_nothing(self):
        co = self.at_limit()
        self.blocker(co, 11)
        self.assertTrue(co._auto_round_due())
        co.state['config']['review_report'] = True
        self.assertFalse(co._auto_round_due())

    # --- the coordinator's host test ----------------------------------------------------------------------------------------
    def host_failure(self, co, identifier, sequence):
        log = self.root / f'{identifier}.log'
        log.write_text('FAILED (failures=1)\n')
        return co._host_failure_findings({'id': identifier, 'exit_code': 1, 'log_evidence': str(log)}, sequence)

    def test_persisting_host_failure_stops(self):
        co = self.at_limit()
        co.state['author_rounds'] = [{'phase': 'EXEC', 'round': 2, 'sequence': 6}, {'phase': 'EXEC', 'round': 3, 'sequence': 10}]
        with contextlib.redirect_stdout(io.StringIO()):
            self.host_failure(co, 'V001', 7)
            rows = self.host_failure(co, 'V002', 11)
            [row] = [row for row in co.blocking_open_findings()]
            self.assertEqual((row['origin_round'], row['first_origin_round'], co._since_round(row)), (11, 7, 2))
            co._route_host_failure(rows, 11)
        self.assertEqual((co.state['status'], self.added(co.state)), ('HOLD', []))

    def test_new_host_failure_adds_round(self):
        co = self.at_limit()
        with contextlib.redirect_stdout(io.StringIO()):
            self.host_failure(co, 'V001', 7)
            co._close_test_failures(9, 'a passing run')
            rows = self.host_failure(co, 'V002', 11)
            other = self.blocker(co, 12, 'the total ignores negative numbers')
            co._route_host_failure(rows, 11)
        self.assertEqual((co.state['next'], len(self.added(co.state))), ('author', 1))
        delivered = [row['id'] for row in json.loads(co.state['delivered_review'])['findings']]
        self.assertEqual(sorted(delivered), sorted([rows[0]['id'], other['id']]))

    def withdrawn(self, co, row):
        """The operator withdrew this row on the current tree."""
        row['status'] = 'withdrawn'
        co.state.setdefault('operator_rulings', []).append(
            {'finding_ids': [row['id']], 'intent': {'tree_sha256': rc.git_snapshot(self.workspace)[0]}})

    def test_withdrawn_host_failure_stays_the_same_blocker(self):
        co = self.at_limit()
        with contextlib.redirect_stdout(io.StringIO()):
            self.host_failure(co, 'V001', 7)
            [row] = co.blocking_open_findings()
            self.withdrawn(co, row)
            self.host_failure(co, 'V002', 13)
        [again] = co.blocking_open_findings()
        self.assertEqual((again['origin_round'], co._blocker_since(again)), (13, 7))
        self.assertFalse(co._auto_round_due())

    def test_persisting_host_failure_is_fixed_here_and_the_rest_can_move(self):
        co = self.at_limit()
        co.args.raw_argv = self.command(*OFF, '--resume-timeout', '20')[2:]
        with contextlib.redirect_stdout(io.StringIO()):
            self.host_failure(co, 'V001', 7)
            rows = self.host_failure(co, 'V002', 11)
            other = self.blocker(co, 11, 'the total ignores negative numbers')
            co._route_host_failure(rows, 11)
        text = self.proposal(co.state)
        failure = rows[0]['id']
        self.assertRegex(text, rf'{failure} \[MAJOR\][^\n]*has to be fixed in this run')
        self.assertNotIn('--resume-timeout', text)
        lines = [line.strip() for line in text.splitlines() if 'paired-session ' in line]
        withdraw = next(line for line in lines if ' withdraw-findings ' in line)
        self.assertIn(other['id'], withdraw)
        self.assertNotIn(failure, withdraw)
        self.assertIn('--add-rounds 1', lines[lines.index(withdraw) + 1])
        issued = self.command_from(withdraw)
        self.assertEqual(issued.returncode, 0, issued.stdout + issued.stderr)
        done = self.command_from(json.loads(issued.stdout)['next_command'])
        self.assertIn('WITHDRAWN', done.stdout, done.stdout + done.stderr)
        resumed = rc.Coordinator(rc.parser().parse_args(['resume', *self.command(*OFF)[3:]]))
        resumed._add_rounds(1)
        self.assertEqual([row['id'] for row in json.loads(resumed.state['delivered_review'])['findings']], [failure])
        self.assertEqual((resumed.state['next'], self.added(resumed.state)), ('author', []))
        self.assertLess(resumed.state['exec_rounds'], resumed.exec_round_limit())

    def test_plan_take_out_of_one_finding_resumes_with_a_round(self):
        co = self.in_process(*OFF)
        co.state.update(plan_rounds=3, sequence=11)
        with contextlib.redirect_stdout(io.StringIO()):
            for sequence, summary in ((9, 'first gap'), (11, 'second gap')):
                co.record_findings('reviewer', 'PLAN', sequence, [{'severity': 'MAJOR', 'file': 'plan.md', 'summary': summary,
                                                                   'failure_scenario': 'x', 'category': 'correctness'}])
            co.round_limit_hold('PLAN round limit reached')
        take_out = self.proposal(co.state).split('## Choices', 1)[1].split('2. Split', 1)[0]
        self.assertIn('while a blocking finding stays open', take_out)
        self.assertIn('--add-rounds 1', take_out)

    def test_round_of_an_earlier_version_is_unknown(self):
        co = self.at_limit()
        co.state['turns'] = [{'role': 'author', 'phase': 'EXEC', 'sequence': 3}]
        self.assertIsNone(co._since_round(self.blocker(co, 7, 'older')))
        self.assertEqual(co._since_round(self.blocker(co, 11, 'newer')), 3)
        self.assertEqual(co._since_round(self.blocker(co, 2, 'first')), 1)

    # --- the proposal ---------------------------------------------------------------------------------------------------------
    def command_from(self, line):
        """The printed line, unchanged, in the shell."""
        self.assertTrue('paired-session' in line or 'operator-command-' in line, line)
        shell = ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command'] if rc.winplat.IS_WINDOWS else ['/bin/sh', '-c']
        return subprocess.run([*shell, line.strip()], cwd=self.root, env=dict(os.environ), text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=TIME_LIMIT)

    def split(self, result, env):
        text = self.proposal()
        lines = [line.strip() for line in text.split('## Choices', 1)[1].splitlines() if 'paired-session ' in line]
        withdraw = next(line for line in lines if ' withdraw-findings ' in line)
        resume = lines[lines.index(withdraw) + 1]
        with mock.patch.dict(os.environ, env):
            intent = self.command_from(withdraw)
            self.assertEqual(intent.returncode, 0, intent.stdout + intent.stderr)
            issued = json.loads(intent.stdout)
            done = self.command_from(issued['next_command'])
            self.assertIn('WITHDRAWN', done.stdout, done.stdout + done.stderr)
            resumed = self.command_from(resume)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)

    def test_proposal_split_commands_work(self):
        for name, flags, steps, reason in (('review', ('--auto-exec-rounds', '0'), (A, B, C, 'approve'), LIMIT),
                                           ('stop-rule', (), (A, 'keep', 'keep', 'approve'), 'HOLD: ' + rc.STILL_OPEN_REASON)):
            with self.subTest(name):
                self.run_dir = self.root / name
                env = self.script(*steps)
                result = self.run_coordinator(*OFF, *flags, env=env)
                self.assertIn(reason, result.stdout, result.stdout + result.stderr)
                state = self.state()
                self.assertIn(f"PROPOSAL: {state['round_limit_hold']['proposal']}", result.stdout)
                text = self.proposal(state)
                for part in ('## Still open', 'since round', 'Effect:', '## Draft follow-up work item', 'resume', '--add-rounds 1',
                             'note ', '--scope-change', ' abort '):
                    self.assertIn(part, text)
                status = self.run_coordinator(*OFF, action='status')
                self.assertIn('Round-limit proposal: ', status.stderr)
                self.split(result, env)
                self.clean()

    def test_followup_draft_starts_new_run(self):
        summary = f'correctness:verdict F{1:03d}: the total is broken'   # an id and a word the draft must not carry
        result = self.run_coordinator(*OFF, '--max-exec-rounds', '1', '--auto-exec-rounds', '0', env=self.script(summary))
        self.assertIn(LIMIT, result.stdout, result.stdout + result.stderr)
        [followup] = (self.run_dir / 'evidence').glob('round-limit-followup-*.md')
        draft = followup.read_text()
        self.assertIn('## Acceptance criteria\n1. ', draft)
        self.assertNotRegex(draft, r'F\d{3}|(?i:verdict|finding)')
        self.clean()
        self.workitem, self.run_dir = followup, self.root / 'followup'
        started = self.run_coordinator(*OFF)
        self.assertIn(DONE, started.stdout, started.stdout + started.stderr)

    def test_proposal_non_withdrawable(self):
        co = self.at_limit()
        free = self.blocker(co, 11, 'free problem')
        fixed = self.blocker(co, 12, 'gate problem', source='adversarial-gate', severity='HIGH')
        with contextlib.redirect_stdout(io.StringIO()):
            co.round_limit_hold('EXEC round limit reached')
        text = self.proposal(co.state)
        [command] = [line for line in text.splitlines() if ' withdraw-findings ' in line]
        self.assertIn(free['id'], command)
        self.assertNotIn(fixed['id'], command)
        self.assertRegex(text, rf"{fixed['id']} \[HIGH\][^\n]*has to be fixed in this run")

    def test_proposal_write_failure(self):
        co = self.at_limit()
        self.blocker(co, 11)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(co, '_followup_draft', side_effect=OSError('disk full')):
            self.assertEqual(co.round_limit_hold('EXEC round limit reached'), 'HOLD')
        self.assertIn('NOTE: the round-limit proposal was not written', out.getvalue())
        self.assertEqual(self.state()['hold_reason'], 'EXEC round limit reached')
        self.assertNotIn('proposal', self.state()['round_limit_hold'])

    def test_plan_stop_proposal(self):
        result = self.run_coordinator(*OFF, env=self.script(A, B, C, phase='PLAN'))
        self.assertIn('HOLD: PLAN round limit reached', result.stdout, result.stdout + result.stderr)
        self.assertEqual(self.added(), [])
        choices = self.proposal().split('## Choices', 1)[1]
        for part in ('Take a finding out', 'Split', 'One more round'):
            self.assertIn(part, choices)

    def test_followup_command_of_a_code_quality_run_starts(self):
        self.existing_change()
        flags = (*tgo.ON, '--review-only', '--advisory-fix-round', 'true', '--max-exec-rounds', '1', '--auto-exec-rounds', '0')
        co = self.in_process(*flags)
        co.args.raw_argv = [*self.command(*flags)[2:], '--skip-probe']
        with mock.patch.dict(os.environ, self.script(A)), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(co.drive(), 'HOLD')
        lines = [line.strip() for line in self.proposal(co.state).splitlines() if 'paired-session run ' in line]
        self.assertTrue(lines, self.proposal(co.state))
        started = self.command_from(lines[0])
        self.assertNotIn('REFUSED', started.stdout + started.stderr)
        followup = json.loads((self.run_dir.with_name(self.run_dir.name + '-followup') / 'state.json').read_text())
        self.assertFalse(followup['config']['advisory_fix_round'])
        self.assertGreater(followup['invocations_used'], 0)

    def test_report_separates_round_sources(self):
        env = self.script(A, B, C, D, E, 'approve')
        self.run_coordinator(*OFF, env=env)
        resumed = self.run_coordinator(*OFF, '--add-rounds', '1', action='resume', env=env)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        accepted = self.run_operator_action('accept', *OFF)
        self.assertIn('ACCEPTED', accepted.stdout, accepted.stdout + accepted.stderr)
        report = (self.run_dir / 'delivery-report.md').read_text()
        self.assertIn('操作员追加轮次（resume --add-rounds）：EXEC +1；协调器自动追加轮次：EXEC +2', report)


class WriterRollbackRoundTests(unittest.TestCase):
    """Writer rollback at the EXEC limit with a blocker outside the writer files.
    Scenario rows: no operator ruling requested | one added round, the author repairs | test_rollback_adds_a_round
    Operator ruling requested by the replay review | HOLD, no coordinator round, no author turn |
    test_rollback_with_a_ruling_request_adds_no_round"""
    locals().update({name: getattr(d09.D09C1b2Tests, name) for name in (*d09.twl._HELPERS, 'setUp', 'git', 'state')})

    def replay(self, ruling):
        d09.D09C1b2Tests.change(self)
        (self.workspace / 'sum_ints.py').write_text(
            'def sum_ints(values):\n    if not all(isinstance(x, int) for x in values):\n'
            '        raise TypeError("ints only")\n    return sum(values)\n')
        script = self.root / 'reviews.txt'   # one finding the author fixes, then an approval; the replay review comes after
        script.write_text(A + '\napprove\n')
        env = {'FAKE_WRITER_WRITE': 'simplifier', 'FAKE_WRITER_FILE': 'writer_note.py', 'FAKE_WRITER_BLOCK_SOURCE': 'reviewer',
               'FAKE_WI_EXEC_REVIEWS': str(script)}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
            co = rc.Coordinator(rc.parser().parse_args(self.command(*d09.RUN, '--max-exec-rounds', '2')[2:]))
            invoke, replayed = co.invoke, []

            def on_replay(role, phase, *args, **kwargs):
                if (role, phase) == ('reviewer', 'EXEC') and co.state['lifecycle'].get('writer_replay') and not replayed:
                    with mock.patch.dict(os.environ, {'FAKE_EXEC_RULING_ONCE': str(self.root / 'ruled')} if ruling else {}):
                        result = invoke(role, phase, *args, **kwargs)
                    replayed.append(result['sequence'])
                    return result
                return invoke(role, phase, *args, **kwargs)

            with mock.patch.object(co, 'invoke', side_effect=on_replay):
                status = co.drive()
        state = self.state()
        [sequence] = replayed
        authors = [turn for turn in state['turns'] if turn['sequence'] > sequence and turn['role'] == 'author'
                   and turn['phase'] == 'EXEC']
        added = [row for row in state.get('round_extensions', []) if row.get('by') == 'coordinator']
        return status, state, authors, added

    def test_rollback_adds_a_round(self):
        status, state, authors, added = self.replay(ruling=False)
        self.assertEqual((len(added), bool(authors)), (1, True), (status, state.get('hold_reason')))

    def test_rollback_with_a_ruling_request_adds_no_round(self):
        status, state, authors, added = self.replay(ruling=True)
        self.assertEqual((status, state.get('hold_reason'), authors, added), ('HOLD', 'EXEC round limit reached', [], []))
        self.assertNotIn('auto EXEC round 1', state.get('automatic_invocation_allowances', {}))


class SecurityBudgetTests(unittest.TestCase):
    locals().update({name: value for name, value in vars(postgate.SecurityLoopTests).items() if not name.startswith(('test_', '__'))})

    def test_operator_change_after_security_budget(self):
        self.drive(env=postgate.SECURITY_ALWAYS)
        before = self.state()
        module = self.workspace / 'sum_ints.py'
        module.write_text(module.read_text() + '# operator security fix\n')
        status, reason, out = self.drive(action='resume', env={'FAKE_PROVIDER_FAIL': '1', 'FAKE_PROVIDER_FAIL_MATCH': 'Role: security'})
        self.assertNotEqual(status, 'DONE', reason + out)
        self.assertEqual([row['open'] for row in self.state()['lifecycle']['security_extra_reviews']], [True])
        status, reason, out = self.drive(action='resume')
        self.assertEqual(status, 'DONE', reason + out)
        state = self.state()
        self.assertEqual([row['open'] for row in state['lifecycle']['security_extra_reviews']], [False])
        self.assertGreater(state['sequence'], before['sequence'])

    def test_security_author_budget_unchanged(self):
        self.drive(env=postgate.SECURITY_ALWAYS)
        state = self.state()
        self.assertEqual([row['by'] for row in state['lifecycle']['security_fix_history']], ['author', 'author'])
        self.assertNotIn('security_extra_reviews', state['lifecycle'])
        self.assertIn('change the workspace and resume (one more SECURITY review), or abort', state['hold_reason'])


if __name__ == '__main__':
    unittest.main()

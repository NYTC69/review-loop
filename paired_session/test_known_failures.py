"""WI-KIF (v3.21.0): `known-failure:` work-item lines. A configured-test run that fails only on declared tests counts as
passing evidence; any other failure blocks as before; without a declaration nothing changes."""
import hashlib
import json
import os
from pathlib import Path
import types
import unittest
from unittest.mock import patch

from paired_session import known_failures as kf
from paired_session import operator_verification as opv
from paired_session import review_report
from paired_session import test_real_coordinator as trc
from paired_session import test_worktree_lifecycle as twl

rc = trc.rc
HELPERS = ('tearDown', '_assert_no_real_provider_cli', '_guarded_test_popen', 'fake_codex_cli', 'fake_claude_cli', 'command')
A, B, C = 'tests.test_m.T.test_a', 'tests.test_m.T.test_b', 'tests.test_m.T.test_c'
HEADING = '## 已接受的继承失败（known-failure）'


def unittest_output(*failing, new_style=True, errors=()):
    """unittest's text output: one header per failure (3.11+ prints the full id, <=3.10 the class) and the summary."""
    def header(kind, test):
        owner, method = test.rsplit('.', 1)
        return [kind + f': {method} ({test if new_style else owner})', '-' * 70, 'Traceback (most recent call last):',
                '  File "tests/test_m.py", line 5', 'AssertionError: 1 != 2', '']
    lines = ['F' * len(failing) + 'E' * len(errors) + '.', '=' * 70]
    for test in failing:
        lines += header('FAIL', test)
    for test in errors:
        lines += header('ERROR', test)
    parts = [f'failures={len(failing)}'] * bool(failing) + [f'errors={len(errors)}'] * bool(errors)
    return '\n'.join(lines + ['-' * 70, f'Ran {len(failing) + len(errors) + 1} tests in 0.002s', '',
                              f"FAILED ({', '.join(parts)})", ''])


def pytest_output(*failing, passed=3, errors=()):
    """pytest's default output: as real pytest, one traceback header per erroring and per failing test (R3)."""
    def head(test, prefix=''):
        return ['_' * 20 + f" {prefix}{test.split('::', 1)[-1].replace('::', '.')} " + '_' * 20, 'E   assert 1 == 2']
    lines = ['=' * 29 + ' test session starts ' + '=' * 30, f'collected {len(failing) + len(errors) + passed} items', '']
    if errors:
        lines += ['=' * 36 + ' ERRORS ' + '=' * 36] + [line for test in errors for line in head(test, 'ERROR at setup of ')]
    if failing:
        lines += ['=' * 35 + ' FAILURES ' + '=' * 35] + [line for test in failing for line in head(test)]
    lines += ['=' * 27 + ' short test summary info ' + '=' * 28]
    lines += [f'FAILED {test} - assert 1 == 2' for test in failing] + [f'ERROR {test} - fixture missing' for test in errors]
    parts = [f'{len(failing)} failed'] * bool(failing) + [f'{passed} passed'] + [f'{len(errors)} error'
                                                                                + ('s' if len(errors) > 1 else '')] * bool(errors)
    return '\n'.join(lines + ['=' * 20 + f" {', '.join(parts)} in 0.12s " + '=' * 20, ''])


def real(name: str) -> str:
    """A captured real run (paths replaced by /work/proj, trailing blanks stripped) from testdata/known_failures."""
    return (Path(__file__).parent / 'testdata' / 'known_failures' / (name + '.txt')).read_text()


class ParserTests(unittest.TestCase):
    def test_declared_markers(self):   # S15
        text = ('# Item\nThe old `known-failure:` lines are mentioned inline here: known-failure: x is prose.\n'
                f'known-failure: {A}\n- known-failure: `{B}`\n> * known-failure: "{C}"\n  known-failure:   {A}  \n'
                'known-failure:\n')
        self.assertEqual(kf.declared(text), [A, B, C])
        self.assertEqual(kf.declared('# Item\nnothing declared\n'), [])

    def test_pytest_ids_and_counts(self):
        self.assertEqual(kf.failing_ids(pytest_output('tests/test_x.py::test_a', 'tests/test_x.py::test_b[1-2]')),
                         {'tests/test_x.py::test_a', 'tests/test_x.py::test_b[1-2]'})
        self.assertEqual(kf.failing_ids(pytest_output('tests/test_x.py::test_a', errors=('tests/test_x.py::test_e',))),
                         {'tests/test_x.py::test_a', 'tests/test_x.py::test_e'})
        section = '=' * 27 + ' short test summary info ' + '=' * 28 + '\n'   # real pytest -q prints it too (R2)
        quiet = section + 'FAILED tests/test_x.py::test_a - assert 0\n1 failed, 2 passed, 1 warning in 0.05s\n'   # -q
        self.assertEqual(kf.failing_ids(quiet), {'tests/test_x.py::test_a'})
        same_test = section + 'FAILED t.py::test_a - x\nERROR t.py::test_a - teardown\n=== 1 failed, 1 error in 1.00s ===\n'
        self.assertEqual(kf.failing_ids(same_test), {'t.py::test_a'})

    def test_quiet_runs_with_the_same_test_name_cannot_share_a_traceback(self):
        first = ('E\n===== ERRORS =====\n'
                 '________ ERROR at setup of test_smoke ________\n'
                 'test_old.py:4: ValueError\n')
        second = ('E         [100%]\n===== short test summary info =====\n'
                  'ERROR test_new.py::test_smoke - ValueError\n1 error in 0.02s\n')
        declared = ['test_new.py::test_smoke']
        self.assertEqual(kf.failing_ids(second, declared), set(declared))
        for progress in ('E', 'test_new.py E'):
            with self.subTest(progress=progress):
                self.assertIsNone(kf.failing_ids(first + second.replace('E         [', progress + '         ['), declared))

    def test_unknown_outputs_do_not_match(self):   # S4
        ok = pytest_output('t.py::test_a')
        for label, output in (
                ('other framework', '--- FAIL: TestA (0.00s)\nFAIL\nexit status 1\n'),
                ('passing pytest', '5 passed in 0.10s\n'),
                ('truncated (no summary)', ok.rsplit('\n', 2)[0]),
                ('summary without ids (-rN)', '=== 1 failed, 2 passed in 0.1s ===\n'),
                ('count mismatch', 'FAILED t.py::test_a - x\n=== 2 failed in 0.1s ===\n'),
                ('two summaries', ok + ok),
                ('stop banner', ok.replace('short test summary info', 'x') + '!!!!!!! stopping after 1 failures !!!!!!!\n'),
                ('collection interrupted', 'ERROR t.py\n!!!!! Interrupted: 1 error during collection !!!!!\n=== 1 error in 0.2s ===\n'),
                ('both formats', ok + unittest_output(A)),
                ('unexpected successes', unittest_output(A).replace('failures=1', 'failures=1, unexpected successes=1')),
                ('unittest headers missing', 'Ran 2 tests in 0.1s\n\nFAILED (failures=1)\n'),
                ('two unittest summaries', unittest_output(A) + unittest_output(A)),
                ('empty', '')):
            with self.subTest(label):
                self.assertIsNone(kf.failing_ids(output))

    def test_real_outputs_one_complete_invocation(self):   # R2 blockers 1-3: real pytest 8.4.2 / Python 3.9 unittest output
        ok4 = ['test_inner.py::test_a', 'test_inner.py::test_b', 'test_par.py::test_eq[1-2]', 'test_par.py::test_list']
        for name in ('pytest-8.4.2-inner_v', 'pytest-8.4.2-inner_40'):   # -v progress lines; a 40-column terminal
            with self.subTest(name):
                self.assertEqual(kf.inherited({'exit_code': 1, 'output': real(name)}, ok4)['failed'], ok4)
                self.assertIsNone(kf.inherited({'exit_code': 1, 'output': real(name)}, ok4[:3]))
        for name, declared in (
                # 1: the failing id is `[basic] - premium]`; only `[basic]` (which passed) is declared
                ('pytest-8.4.2-param_one', ['test_p1.py::test_price[basic]']),
                ('pytest-8.4.2-param', ['test_p.py::test_price[basic]']),
                ('pytest-8.4.2-param', ['test_p.py::test_price[basic]', 'test_p.py::test_price[basic] - premium]']),   # ambiguous
                ('pytest-8.4.2-param_q', ['test_p.py::test_price[basic]']),
                # 2: a declared status line in captured stdout of an outer -rN run; a second (quiet / -qq -rN) invocation
                ('pytest-8.4.2-nested_status_rN', ['test_inner.py::test_a']),
                ('pytest-8.4.2-nested_rN', ['test_inner.py::test_a']),
                ('pytest-8.4.2-compound_qq_rN', ['test_inner.py::test_a']),
                ('pytest-8.4.2-compound_quiet', ['test_inner.py::test_a']),
                ('pytest-8.4.2-second_qq', ['test_inner.py::test_a']),
                ('pytest-8.4.2-second_q_rN', ['test_inner.py::test_a']),
                ('unittest-py3.9-ok-then-fail', ['ut.T.test_a']),
                ('unittest-py3.9-two-runs', ['ut.T.test_a', 'ut2.U.test_b']),
                # 3: collection errors: the 80- and 40-column banners, and --continue-on-collection-errors
                ('pytest-8.4.2-coll80', ['test_bad.py']),
                ('pytest-8.4.2-coll40', ['test_bad.py']),
                ('pytest-8.4.2-coll_continue', ['test_good.py::test_g', 'test_bad.py'])):
            with self.subTest(name, declared=declared):
                self.assertIsNone(kf.inherited({'exit_code': 1, 'output': real(name)}, declared))
                # R3: the FAILURES header of param_one corroborates the exact failing id, which the text then names
                self.assertIn('failing tests not declared as known failures: test_p1.py::test_price[basic] - premium]'
                              if name == 'pytest-8.4.2-param_one' else
                              'could not be matched to the declared known failures', kf.undeclared_text(real(name), declared))
        long_id = 'test_p1.py::test_price[basic] - premium]'
        self.assertEqual(kf.inherited({'exit_code': 1, 'output': real('pytest-8.4.2-param_one')}, [long_id])['failed'], [long_id])
        self.assertEqual(kf.failing_ids(real('unittest-py3.9-one-run'), ['ut.T.test_a']), {'ut.T.test_a'})

    def test_real_outputs_round_three(self):   # R3: real pytest 8.4.2 / Python 3.9 unittest output
        # 1: an earlier invocation printed an ERRORS section (undeclared setup error) but no summary of its own
        for name in ('pytest-8.4.2-compound_errors', 'pytest-8.4.2-compound_errors_q'):
            with self.subTest(name):
                self.assertIsNone(kf.inherited({'exit_code': 1, 'output': real(name)}, ['test_declared.py::test_d']))
                self.assertIsNone(kf.failing_ids(real(name), ['test_declared.py::test_d']))
        # 3a: a parameterized id whose message ends in ']': the FAILURES header names the exact node id
        for name in ('pytest-8.4.2-param_list', 'pytest-8.4.2-param_list_q'):
            with self.subTest(name):
                self.assertEqual(kf.inherited({'exit_code': 1, 'output': real(name)}, ['test_pl.py::test_list[1]'])['failed'],
                                 ['test_pl.py::test_list[1]'])
                self.assertIsNone(kf.inherited({'exit_code': 1, 'output': real(name)}, ['test_pl.py::test_list[2]']))
        # 3b: -v prints [100%] twice when the last test passes and then errors in teardown
        both = ['test_td.py::test_a', 'test_td.py::test_last']
        self.assertEqual(kf.inherited({'exit_code': 1, 'output': real('pytest-8.4.2-teardown_v')}, both)['failed'], both)
        self.assertIsNone(kf.inherited({'exit_code': 1, 'output': real('pytest-8.4.2-teardown_v')}, both[:1]))
        klass = ['test_c.py::TestK::test_m[1]', 'test_c.py::test_last']   # class header `TestK.test_m[1]`; FAILED then ERROR
        self.assertEqual(kf.inherited({'exit_code': 1, 'output': real('pytest-8.4.2-class_v')}, klass)['failed'], klass)
        self.assertIsNone(kf.inherited({'exit_code': 1, 'output': real('pytest-8.4.2-class_v')}, klass[:1]))
        twice = real('pytest-8.4.2-teardown_v').replace('test_td.py::test_last ERROR', 'test_td.py::test_other ERROR')
        self.assertIsNone(kf.failing_ids(twice, both))   # a second [100%] of another test still means a second run
        # 3c: a test's print() flushed after the unittest summary (merged stdout/stderr)
        printed = real('unittest-py3.9-print-after')
        self.assertEqual(kf.failing_ids(printed, ['ut.T.test_a']), {'ut.T.test_a'})
        one = real('unittest-py3.9-one-run')
        for label, tail in (('second Ran', 'Ran 1 test in 0.000s\n'), ('second OK', 'OK\n'),
                            ('second FAILED', 'FAILED (failures=1)\n'), ('second run start', 'F.\n' + '=' * 70 + '\n'),
                            ('second run', one)):
            with self.subTest(label):
                self.assertIsNone(kf.failing_ids(printed + tail, ['ut.T.test_a']))

    def test_unittest_new_old_and_subtest_headers(self):   # S5
        self.assertEqual(kf.failing_ids(unittest_output(A, B)), {A, B})
        self.assertEqual(kf.failing_ids(unittest_output(A, B, new_style=False)), {A, B})
        self.assertEqual(kf.failing_ids(unittest_output(A, errors=(C,))), {A, C})
        subtests = unittest_output(A, A).replace(f'FAIL: test_a ({A})', f'FAIL: test_a ({A}) (i=1)', 1)
        self.assertEqual(kf.failing_ids(subtests), {A})
        self.assertEqual(kf.failing_ids(unittest_output(A).replace('\n', '\r\n')), {A})   # CRLF
        skipped = unittest_output(A).replace('failures=1', 'failures=1, skipped=2, expected failures=1')
        self.assertEqual(kf.failing_ids(skipped), {A})

    def test_inherited_needs_a_completed_row_and_a_declared_subset(self):
        row = {'exit_code': 1, 'output': unittest_output(A)}
        self.assertEqual(kf.inherited(row, [A, B]), {'declared': [A, B], 'failed': [A], 'not_failing': [B]})
        self.assertEqual(kf.inherited({**row, 'exit_code': -1}, [A])['failed'], [A])   # S6: Claude Bash rows carry -1
        for label, other, declared in (('undeclared', {}, [B]), ('no declaration', {}, []), ('no exit code', {'exit_code': None}, [A]),
                                       ('started', {'evidence_kind': 'started-only'}, [A]),
                                       ('unparsed', {'output': 'FAILED fake test'}, [A])):
            with self.subTest(label):
                self.assertIsNone(kf.inherited({**row, **other}, declared))
        self.assertIsNone(rc.inherited_test_run({**row, 'command': 'python3 -m unittest',
                                                 'output': 'Command timed out after 10m 0s\n' + row['output']},
                                                'python3 -m unittest', (A,)))
        self.assertIsNone(rc.inherited_test_run({**row, 'command': 'python3 -m unittest -v'}, 'python3 -m unittest', (A,)))

    def test_undeclared_text(self):
        self.assertEqual(kf.undeclared_text(unittest_output(A, B), ()), '')
        self.assertEqual(kf.undeclared_text(unittest_output(A, B), (A,)),
                         '; failing tests not declared as known failures: ' + B)
        self.assertIn('could not be matched to the declared known failures', kf.undeclared_text('FAILED fake test', (A,)))


class KnownFailureFlow(unittest.TestCase):
    host_tests = 'off'   # these pin the stop of a run without a host test run
    locals().update({name: getattr(trc.RealCoordinatorTests, name) for name in HELPERS})

    def setUp(self):
        trc.RealCoordinatorTests.setUp(self)
        passing = patch.dict(os.environ, {'FAKE_CODEX_LONG': 'yield'})
        passing.start()
        self.addCleanup(passing.stop)

    def coordinator(self, *extra, declare=(), vendor='codex'):
        self.workitem.write_text('# Toy\nCreate sum_ints; reject booleans.\n' + ''.join(f'- known-failure: `{test}`\n'
                                                                                         for test in declare))
        self.run_dir = self.root / ('run-' + str(len(list(self.root.glob('run-*')))))
        co = rc.Coordinator(rc.parser().parse_args(self.command(
            '--reviewer-vendor', vendor, '--gate-vendor', 'codex', '--shadow', 'off', '--adversarial-gate', 'off',
            '--skip-probe', *extra)[2:]))
        co.state.update(phase='EXEC', next='author')
        co.author_turn()
        return co

    def review(self, co, output):
        with patch.dict(os.environ, {'FAKE_REVIEW_TEST_FAILURE': '1', 'FAKE_REVIEW_TEST_OUTPUT': output}):
            co.reviewer_turn()

    @staticmethod
    def receipt(co, role):
        return next(turn for turn in reversed(co.state['turns']) if turn['role'] == role)

    def assert_inherited_done(self, co, failed, not_failing):
        self.assertEqual(co.state['status'], 'DONE', co.state.get('hold_reason'))
        self.assertFalse([row for row in co.state['finding_ledger'] if row['source'] == 'test-failure'])
        receipt = self.receipt(co, 'reviewer')
        self.assertEqual(receipt['inherited_failures'], {'declared': sorted([*failed, *not_failing]), 'failed': failed,
                                                         'not_failing': not_failing})
        saved = json.loads((co.evidence / f"{receipt['sequence']:03d}-exec-reviewer.receipt.json").read_text())
        self.assertEqual(saved['inherited_failures'], receipt['inherited_failures'])

    def test_subset_approves(self):   # S1, AC2
        co = self.coordinator(declare=(A,))
        self.assertEqual(co.state['config']['known_failures'], [A])
        self.assertIn(rc.KNOWN_FAILURES_RULE.format(ids=A), co._test_instruction(None))
        self.review(co, unittest_output(A))
        self.assert_inherited_done(co, [A], [])
        self.assertEqual(co._test_instruction(rc.git_snapshot(self.workspace)[0]),
                         f'The configured test passed on this tree apart from declared known failures ({A}): '
                         'python3 -m unittest\n' + rc.KNOWN_FAILURES_RULE.format(ids=A))

    def test_new_failure_blocks(self):   # S2, AC3
        for output, named in ((unittest_output(A, B), 'failing tests not declared as known failures: ' + B),
                              ('FAILED fake test', 'could not be matched to the declared known failures')):
            with self.subTest(named=named):
                co = self.coordinator(declare=(A,))
                self.review(co, output)
                self.assertEqual((co.state['status'], co.state['next'], co.state['hold_reason']),
                                 ('HOLD', 'reviewer', rc.TEST_EVIDENCE_HOLD))
                [row] = co.blocking_open_findings()
                self.assertEqual(row['source'], 'test-failure')
                self.assertIn(named, row['failure_scenario'])
                self.assertNotIn('inherited_failures', self.receipt(co, 'reviewer'))

    def test_declared_now_passing_noted(self):   # S3
        co = self.coordinator(declare=(A, C))
        self.review(co, unittest_output(A))
        self.assert_inherited_done(co, [A], [C])
        lines = kf.report_lines(co.state)
        self.assertIn(f'- EXEC #{self.receipt(co, "reviewer")["sequence"]} reviewer：失败 {A}（均已声明）；未失败（已修复或未运行） {C}', lines)

    def test_claude_bash_row(self):   # S6
        co = self.coordinator(declare=(A,), vendor='claude')
        self.review(co, pytest_output(A, passed=4))
        self.assert_inherited_done(co, [A], [])
        co = self.coordinator(declare=(A,), vendor='claude')
        self.review(co, pytest_output(A, B))
        self.assertEqual(co.state['hold_reason'], rc.TEST_EVIDENCE_HOLD)

    def attach(self, co, output, exit_code=1):
        log = self.root / 'host-tests.log'
        log.write_text(output)
        args = types.SimpleNamespace(command=co.args.test_command, cwd=None, exit_code=exit_code, log=str(log),
                                     log_sha256=hashlib.sha256(log.read_bytes()).hexdigest(), note='ran on the host')
        return opv.attach(co, args, rc.git_snapshot(self.workspace)[0], rc.atomic_json)

    def test_operator_record_inherited(self):   # S7, AC4
        co = self.coordinator(declare=(A,))
        tree = rc.git_snapshot(self.workspace)[0]
        self.attach(co, unittest_output(A, B))
        self.assertIsNone(co._operator_test_record(tree))
        self.attach(co, unittest_output(A))
        self.assertEqual(co._operator_test_record(tree)['id'], 'V002')
        self.review(co, 'FAILED fake test')   # the sandbox run is unparsed: the record settles it
        self.assertEqual(co.state['status'], 'DONE', co.state.get('hold_reason'))
        receipt = self.receipt(co, 'reviewer')
        self.assertEqual((receipt['operator_test_evidence'], receipt['inherited_failures']['failed']), ('V002', [A]))
        plain = self.coordinator()   # no declaration: an exit-1 record never settles anything (v3.20)
        self.attach(plain, unittest_output(A))
        self.assertIsNone(plain._operator_test_record(rc.git_snapshot(self.workspace)[0]))

    def test_later_undeclared_failure_beats_inherited_record(self):   # R3 blocker 2
        co = self.coordinator(declare=(A,))
        tree = rc.git_snapshot(self.workspace)[0]
        self.attach(co, unittest_output(A))   # exit 1, only the declared A
        self.assertEqual(co._operator_test_record(tree)['id'], 'V001')
        self.review(co, unittest_output(A, B))   # the reviewer then observes A and the undeclared B on the same tree
        self.assertEqual((co.state['status'], co.state['next'], co.state['hold_reason']),
                         ('HOLD', 'reviewer', rc.TEST_EVIDENCE_HOLD))
        [row] = co.blocking_open_findings()
        self.assertEqual(row['source'], 'test-failure')
        self.assertIn('failing tests not declared as known failures: ' + B, row['failure_scenario'])
        receipt = self.receipt(co, 'reviewer')
        self.assertNotIn('operator_test_evidence', receipt)
        self.assertNotIn('inherited_failures', receipt)
        self.assertFalse(co._test_proof(tree))
        self.assertTrue(co._exec_split_test_failed(tree, receipt['answer']))
        earlier = self.coordinator(declare=(A,))   # an observation before the attachment: the host record settles it
        self.review(earlier, unittest_output(A, B))
        self.assertEqual(earlier.state['hold_reason'], rc.TEST_EVIDENCE_HOLD)
        self.attach(earlier, unittest_output(A))
        self.assertEqual(earlier._test_proof(tree)['operator_test_evidence'], 'V001')
        plain = self.coordinator()   # control without a declaration: an exit-1 record settles nothing, the run holds
        self.attach(plain, unittest_output(A))
        self.review(plain, unittest_output(A, B))
        self.assertEqual((plain.state['status'], plain.state['hold_reason']), ('HOLD', rc.TEST_EVIDENCE_HOLD))
        self.assertNotIn('operator_test_evidence', self.receipt(plain, 'reviewer'))

    def test_attached_timeout_record_refused(self):   # R2 blocker 6: the role classifier's guards apply to a record too
        co = self.coordinator(declare=(A,))
        tree = rc.git_snapshot(self.workspace)[0]
        timed_out = 'Command timed out after 10m 0s\n' + unittest_output(A)
        self.assertIsNone(rc.inherited_test_run({'command': co.args.test_command, 'exit_code': 1, 'output': timed_out},
                                                co.args.test_command, (A,)))   # rejected as role evidence ...
        self.attach(co, timed_out)
        self.assertIsNone(co._operator_test_record(tree))   # ... and as an attached record
        self.attach(co, unittest_output(A))
        self.assertEqual(co._operator_test_record(tree)['id'], 'V002')

    def report_review(self, co, runs):
        co.state['config']['review_report'] = True
        co.state['report_budget'] = 50   # frozen as at a report run's first turn (this toy run is not a review-only clone)
        with patch.dict(os.environ, {'FAKE_REVIEW_TEST_FAILURE': '1', 'FAKE_REVIEW_TEST_RUNS': json.dumps(runs)}):
            co.reviewer_turn()
        return self.receipt(co, 'reviewer')

    def test_report_approval_uses_the_latest_run(self):   # R2 blocker 4
        co = self.coordinator(declare=(A,))
        with self.assertRaisesRegex(RuntimeError, 'reviewer EXEC approval lacks an observed successful configured test'):
            self.report_review(co, [[1, unittest_output(A)], [1, unittest_output(A, B)]])   # an undeclared failure last
        receipt = self.receipt(co, 'reviewer')
        self.assertIn('lacks an observed successful configured test command', receipt['error'])
        self.assertNotIn('inherited_failures', receipt)
        co = self.coordinator(declare=(A,))
        receipt = self.report_review(co, [[1, unittest_output(A, B)], [1, unittest_output(A)]])   # the latest run decides
        self.assertNotIn('error', receipt, receipt)
        self.assertEqual(receipt['inherited_failures']['failed'], [A])
        co = self.coordinator()   # no declaration: any successful observed run approves, as in v3.20
        receipt = self.report_review(co, [[0, 'OK'], [1, unittest_output(A)]])
        self.assertNotIn('error', receipt, receipt)
        self.assertNotIn('inherited_failures', receipt)

    def test_gate_recheck_inherited(self):   # S8, AC4
        co = self.coordinator('--adversarial-gate', 'on', declare=(A,))
        self.review(co, unittest_output(A))
        self.assertEqual((co.state['status'], co.state['next']), ('ACTIVE', 'gate'), co.state.get('hold_reason'))
        tree = rc.git_snapshot(self.workspace)[0]
        reviewer = self.receipt(co, 'reviewer')
        self.assertFalse(co._exec_split_test_failed(tree, reviewer['answer']))
        reviewer['reused_test_evidence'] = reviewer['sequence'] - 1   # as a receipt that reused the evidence
        self.assertFalse(co._gate_lacks_test_proof(reviewer['sequence']))
        co.state['config'].pop('known_failures')
        self.assertTrue(co._exec_split_test_failed(tree, reviewer['answer']))

    def test_security_stage_inherited(self):   # S9, AC4
        co = self.coordinator(declare=(A,))
        co.state['lifecycle'] = {}   # the stage review keeps its turn there
        tree = rc.git_snapshot(self.workspace)[0]
        answer = {'status': 'APPROVE', 'full_review': [], 'verified_claims': [{'claim': 'read', 'file': 'tracked.txt', 'line': 1}],
                  'observed_commands': [
            {'command': co.args.test_command, 'exit_code': 1, 'output': unittest_output(A), 'source': 'command_execution'}]}

        def invoke(role, phase, prompt, schema, fresh=False):
            co.state['turns'].append({'sequence': 99, 'role': role, 'phase': phase, 'snapshot_before': tree,
                                      'snapshot_after': tree, 'observed_tool_calls': ['Bash'], 'answer': answer,
                                      'observed_commands': answer['observed_commands']})
            return {'sequence': 99, 'answer': answer, 'snapshot': tree}   # an invoke result carries its tree

        with patch.object(co, 'invoke', side_effect=invoke), patch.object(co, 'materialize_review_context'), \
                patch.object(co, 'render'):
            co._security_review_turn(tree, 'w-SECURITY-0-0')
        self.assertEqual(co._test_proof(tree)['inherited_failures']['failed'], [A])
        self.assertEqual(self.receipt(co, 'reviewer')['inherited_failures']['failed'], [A])
        co.state['config'].pop('known_failures')   # the same run without the declaration fails as in v3.20
        self.assertEqual(co._test_proof(tree), {})

    def test_report_run_section(self):   # S10, AC5
        co = self.coordinator(declare=(A,))
        co.state['config']['review_report'] = True
        rows = {'observed_commands': [{'command': co.args.test_command, 'exit_code': 1, 'output': unittest_output(A),
                                       'source': 'command_execution'}]}
        self.assertTrue(co.configured_test_succeeded(rows))
        self.assertFalse(co.configured_test_failed(rows))
        self.assertEqual(co._report_inherited(rows)['failed'], [A])
        co.state['turns'].append({'sequence': 7, 'role': 'reviewer', 'phase': 'EXEC',
                                  'inherited_failures': co._report_inherited(rows)})
        report = review_report.render(co.state)
        self.assertIn(HEADING + f'\n- 声明：`{A}`\n- EXEC #7 reviewer：失败 {A}（均已声明）\n', report)
        mixed = {'observed_commands': [{**rows['observed_commands'][0], 'output': unittest_output(A, B)}]}
        self.assertFalse(co.configured_test_succeeded(mixed))
        co.state['config']['test_command'] = None   # a no-test report run ignores the declaration
        self.assertNotIn(HEADING, review_report.render(co.state))

    def test_no_declaration_byte_identical(self):   # S12, AC7
        co = self.coordinator()
        self.assertNotIn('known_failures', co.state['config'])
        self.assertEqual(co._test_instruction(None), 'Run this test command exactly as written in one Bash call: python3 -m unittest')
        self.review(co, unittest_output(A))
        [row] = co.blocking_open_findings()
        self.assertEqual(row['failure_scenario'].split(':\n')[0],
                         'the configured tests do not pass; repair the failure and rerun the configured command')
        self.assertEqual(co.state['hold_reason'], rc.TEST_EVIDENCE_HOLD)
        self.assertNotIn('inherited_failures', self.receipt(co, 'reviewer'))
        self.assertEqual(kf.report_lines(co.state), [])
        self.assertIsNone(kf.summary(co.state))
        self.assertNotIn(HEADING, review_report.delivery_section(co.state))
        self.assertFalse([key for key in json.loads(co.state_path.read_text()) if 'known_failure' in key])


class KnownFailureResumeTests(unittest.TestCase):   # S11, S13, S14 through the coordinator CLI, both lifecycle modes
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in twl._HELPERS})

    def state(self):
        return json.loads((self.run_dir / 'state.json').read_text())

    def test_resume_refreeze_and_accept_report(self):   # S11, S14, AC6, AC8
        self.host_tests = 'off'   # these pin the stop of a run without a host test run
        env = {'FAKE_REVIEW_TEST_FAILURE': '1', 'FAKE_REVIEW_TEST_OUTPUT': unittest_output(A, B)}
        for mode in (('--lifecycle-mode', 'off', '--shadow', 'off'), ('--lifecycle-mode', 'on', '--max-invocations', '80')):
            with self.subTest(mode=mode[1]), patch.dict(os.environ, env):
                self.run_dir = self.root / ('run-' + mode[1])
                self.workitem.write_text(f'# Toy\nCreate sum_ints; reject booleans.\nknown-failure: {A}\n')
                held = self.run_coordinator(*mode)
                self.assertIn('HOLD', held.stdout, held.stdout + held.stderr)
                state = self.state()
                self.assertEqual(state['hold_reason'], rc.TEST_EVIDENCE_HOLD)
                [row] = [row for row in state['finding_ledger'] if row['source'] == 'test-failure']
                self.assertIn('failing tests not declared as known failures: ' + B, row['failure_scenario'])
                self.workitem.write_text(self.workitem.read_text() + f'known-failure: {B}\n')
                resumed = self.run_operator_action('resume', *mode)
                note = f'NOTE: known-failure lines changed: +{B} (recorded; applies from this resume)'
                self.assertEqual(resumed.stdout.count(note), 1, resumed.stdout + resumed.stderr)
                self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
                state = self.state()
                self.assertEqual(state['config']['known_failures'], [A, B])
                [change] = state['known_failure_refreezes']
                self.assertEqual((change['from'], change['to']), ([A], [A, B]))
                self.assertEqual(state['role_dispatch_manifest']['config_sha256'], rc.hashlib.sha256(json.dumps(
                    state['config'], sort_keys=True, separators=(',', ':')).encode()).hexdigest())
                accepted = self.run_operator_action('accept', *mode)
                self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
                [report] = list(self.run_dir.rglob('delivery-report.md'))
                text = report.read_text()
                self.assertIn(HEADING + f'\n- 声明：`{A}`、`{B}`\n- resume 时变更（', text)
                self.assertIn(f'reviewer：失败 {A}, {B}（均已声明）', text)
                [acceptance] = list(self.run_dir.rglob('acceptance.json'))
                record = json.loads(acceptance.read_text())['known_failures']
                self.assertEqual(record['declared'], [A, B])
                self.assertIn({'failed': [A, B], 'not_failing': []},
                              [{key: row[key] for key in ('failed', 'not_failing')} for row in record['receipts']])

    def test_refreeze_never_reseals_an_invalid_manifest(self):   # R2 blocker 5
        self.host_tests = 'off'   # these pin the stop of a run without a host test run
        env = {'FAKE_REVIEW_TEST_FAILURE': '1', 'FAKE_REVIEW_TEST_OUTPUT': unittest_output(A, B)}
        for mode in (('--lifecycle-mode', 'on', '--max-invocations', '80'), ('--lifecycle-mode', 'off', '--shadow', 'off')):
            with self.subTest(mode=mode[1]), patch.dict(os.environ, env):
                self.run_dir = self.root / ('broken-' + mode[1])
                self.workitem.write_text(f'# Toy\nCreate sum_ints; reject booleans.\nknown-failure: {A}\n')
                held = self.run_coordinator(*mode)
                self.assertIn('HOLD', held.stdout, held.stdout + held.stderr)
                state = self.state()
                state['role_dispatch_manifest_sha256'] = '0' * 64   # the saved seal no longer verifies
                (self.run_dir / 'state.json').write_text(json.dumps(state))
                self.workitem.write_text(self.workitem.read_text() + f'known-failure: {B}\n')
                resumed = self.run_operator_action('resume', *mode)
                after = self.state()
                self.assertEqual(after['role_dispatch_manifest_sha256'], '0' * 64)   # never re-sealed
                if mode[1] == 'on':   # refused as an ordinary resume refuses it, before anything is saved
                    self.assertIn('frozen role dispatch changed; abort or start a new run', resumed.stdout + resumed.stderr)
                    self.assertNotIn('known-failure lines changed', resumed.stdout)
                    self.assertEqual(after['config'], state['config'])
                    self.assertNotIn('known_failure_refreezes', after)
                else:   # lifecycle off never verifies the manifest: the change is recorded, the manifest stays as saved
                    self.assertEqual(after['config']['known_failures'], [A, B])
                    self.assertEqual(after['role_dispatch_manifest'], state['role_dispatch_manifest'])

    def test_refused_to_author_saves_nothing(self):   # AC6
        self.workitem.write_text(f'# Toy\nknown-failure: {A}\n')
        mode = ('--lifecycle-mode', 'off', '--shadow', 'off')
        done = self.run_coordinator(*mode)
        self.assertIn(twl.DONE, done.stdout, done.stdout + done.stderr)
        before = self.state()
        self.workitem.write_text(self.workitem.read_text() + f'known-failure: {B}\n')
        refused = self.run_operator_action('resume', '--to-author', *mode)
        self.assertNotEqual(refused.returncode, 0, refused.stdout + refused.stderr)
        self.assertNotIn('known-failure lines changed', refused.stdout)
        self.assertEqual(self.state()['config'], before['config'])
        self.assertNotIn('known_failure_refreezes', self.state())

    def test_quality_writer_local_test_honours_the_declaration(self):   # the coordinator's own run (D09 §2 executor)
        output = self.root / 'host-output.txt'
        for declare, passed in (((A,), True), ((B,), False), ((), False)):
            with self.subTest(declare=declare):
                self.workitem.write_text('# Toy\n' + ''.join(f'known-failure: {test}\n' for test in declare))
                self.run_dir = self.root / ('local-' + str(len(declare)) + ''.join(declare))
                co = rc.Coordinator(rc.parser().parse_args(self.command('--lifecycle-mode', 'on')[2:]))
                output.write_text(unittest_output(A))
                script = self.root / 'red.sh'
                script.write_text(f'cat {output}\nexit 1\n')
                co.args.test_command = '/bin/sh ' + str(script)
                run = co._test_run('baseline')
                self.assertEqual((run['passed'], run['exit'], run['reason']), (passed, 1, '' if passed else 'exit 1'))
                self.assertEqual(run.get('inherited_failures', {}).get('failed'), [A] if passed else None)

    def test_old_run_resume_unchanged(self):   # S13, AC7
        mode = ('--lifecycle-mode', 'off', '--shadow', 'off')
        held = self.run_coordinator(*mode, '--stop-after-plan')
        self.assertIn('HOLD', held.stdout, held.stdout + held.stderr)
        before = self.state()
        self.assertNotIn('known_failures', before['config'])
        resumed = self.run_operator_action('resume', *mode)
        self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        self.assertNotIn('known-failure', resumed.stdout)
        state = self.state()
        self.assertEqual(state['config'], before['config'])
        self.assertNotIn('known_failure_refreezes', state)


if __name__ == '__main__':
    unittest.main()

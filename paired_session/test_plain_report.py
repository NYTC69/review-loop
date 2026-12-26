"""WI-PLAIN-REPORT (v3.39.0): delivery-report.md starts with four short answers for the owner, accept prints them, and
`missed` records a problem found after the delivery. Fake provider CLIs only."""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from paired_session import keylog
from paired_session import review_report
from paired_session import test_replan
from paired_session import test_worktree_lifecycle as twl

rc, DONE = twl.rc, twl.DONE
ON = ('--lifecycle-mode', 'on', '--max-invocations', '80')
OFF = ('--lifecycle-mode', 'off', '--shadow', 'off', '--max-exec-rounds', '3')
HEADINGS = list(review_report.OWNER_HEADINGS)
OWNER = ('## For the owner\n\n现在可以直接求和。坏的输入不会再让你拿到错误结果。\n\n- 坏的输入会算出错误的和。\n'
         '- 空列表会让程序报错。\n\nTechnical: changed sum_ints.py.\n\n## Checks\nran.\n\n'
         '## Scenario matrix\nTrivial: one function')
INTERNAL = re.compile(r'\[gate|\bF\d{3}\b|\b(?:PLAN|EXEC|POLISH-Q|SECURITY)\b|adversarial-gate|[0-9a-f]{12}')


def sections(text):
    """heading -> body lines of the four owner sections."""
    found = {}
    for line in text.split('\n## 详情\n', 1)[0].splitlines():
        if line.startswith('## '):
            body = found.setdefault(line, [])
        elif line:
            body.append(line)
    return found


def row(ident, severity='MAJOR', status='open', **extra):
    return {'id': ident, 'severity': severity, 'status': status, 'phase': 'EXEC', 'source': 'persistent-reviewer',
            'summary': 'problem ' + ident[1:].lstrip('0'), 'failure_scenario': '', **extra}


def rendered(state, waived=None):
    return sections(review_report.owner_sections(state, Path('/run'), 'WI-X: the title', rc.blocks_by_severity, waived or {}))


class RenderTests(unittest.TestCase):
    def test_an_empty_run_answers_with_the_title_and_nothing_left(self):
        done, fixed, left, actions = rendered({}).values()
        self.assertEqual(list(rendered({})), HEADINGS)
        self.assertEqual((done, len(fixed), left, actions), (['WI-X: the title'], 1, ['没有'], ['没有']))

    def test_the_owner_part_is_a_paragraph_and_a_list_from_the_last_exec_author_answer(self):
        self.assertEqual(review_report._owner_answer(OWNER), ('现在可以直接求和。坏的输入不会再让你拿到错误结果。',
                                                             ['坏的输入会算出错误的和。', '空列表会让程序报错。']))
        self.assertEqual(review_report._owner_answer('**For the owner**\nOne. Two. Three. Four. Five. Six.'),
                         ('One. Two. Three. Four. Five.', []))
        self.assertEqual(review_report._owner_answer('## For the owner\nDone.\n1. a\n  wrapped\n\n2) b\nMore.\n- c'),
                         ('Done.', ['a wrapped', 'b']))
        for body in ('## For the owner\nDone.\n\nChanges:\n- x', '## For the owner\nDone.\n## Changes\n- x'):
            self.assertEqual(review_report._owner_answer(body), ('Done.', []), body)
        self.assertEqual(review_report._owner_answer('Done.\n## For the owner\nlater'), ('', []))
        author = lambda body, **extra: {'role': 'author', 'phase': 'EXEC', 'answer': {'body': body}, **extra}
        first = author('## For the owner\nOld words.')
        for turns, expected in (([first, author('## For the owner\nNew words.')], 'New words.'),
                                ([first, author('no part')], 'WI-X: the title'),   # never an earlier turn's
                                ([first, author('## For the owner\nbroken', error='x')], 'Old words.'),
                                ([{**first, 'phase': 'PLAN'}], 'WI-X: the title')):
            self.assertEqual(rendered({'turns': turns})[HEADINGS[0]], [expected])

    def test_the_fixed_section_is_the_authors_list_and_the_ledgers_counts(self):
        ledger = [row('F001', status='fixed'), row('F002', 'HIGH', 'fixed', source='adversarial-gate'),
                  row('F003', 'MINOR', 'fixed'), row('F004', status='fixed', phase='PLAN'), row('F005', status='withdrawn'),
                  row('F006', status='fixed', source='test-failure'), row('F007', status='fixed', source='test-failure')]
        counts = '共修好 3 个需要拦下的问题，以及 2 个较小的或在方案审查中提出的问题'
        items = ['看不到结果 (F001)', 'GATE 之后会丢数据 ABCDEF1234567890'] + [f'问题 {n}' for n in range(9)]
        body = '## For the owner\n好了。\n' + ''.join(f'- {item}\n' for item in items)
        turns = [{'role': 'author', 'phase': 'EXEC', 'answer': {'body': body}}]
        lines = rendered({'finding_ledger': ledger, 'turns': turns})[HEADINGS[1]]
        self.assertEqual(lines[:3], ['- 看不到结果', '- 之后会丢数据', '- 问题 0'])
        self.assertEqual((len(lines), lines[-1]), (9, counts + '。'))
        self.assertEqual(rendered({'finding_ledger': ledger})[HEADINGS[1]], [counts + '；具体内容见下面的详情。'])
        self.assertEqual(rendered({'finding_ledger': [row('F001')], 'turns': turns})[HEADINGS[1]],
                         ['这次审查没有抓到需要拦下再修的问题。'])

    def test_the_count_lines_stand_apart_from_the_list_before_them(self):
        state = {'finding_ledger': [row('F001', status='fixed'), row('F002'), row('F003', 'MINOR')],
                 'turns': [{'role': 'author', 'phase': 'EXEC', 'answer': {'body': OWNER}}]}
        text = review_report.owner_sections(state, Path('/run'), 'WI-X: the title', rc.blocks_by_severity, {})
        self.assertIn('- 空列表会让程序报错。\n\n共修好 1 个需要拦下的问题。\n', text)
        self.assertIn('- problem 2\n\n另有 1 条较小的问题，', text)
        self.assertEqual(rendered({'finding_ledger': [row('F001', 'MINOR', 'fixed')]})[HEADINGS[1]],
                         ['共修好 1 个较小的或在方案审查中提出的问题；具体内容见下面的详情。'])
        still = [row('F001', status='fixed', source='test-failure'), row('F002', source='test-failure')]
        self.assertEqual(rendered({'finding_ledger': still})[HEADINGS[1]], ['这次审查没有抓到需要拦下再修的问题。'])

    def test_gate_rows_read_as_problems(self):
        gate = {'source': 'adversarial-gate', 'severity': 'HIGH', 'status': 'open'}
        ledger = [row('F001', **gate) | {'summary': '[gate FAIL] an empty list sums to 0', 'body': 'Basis: acceptance criterion: "x"'},
                  row('F002', **gate) | {'summary': '[gate FAIL] data-loss: keep the old file', 'body': 'Basis: data-loss'}]
        self.assertEqual(rendered({'finding_ledger': ledger})[HEADINGS[2]],
                         ['- 没有达到验收要求：an empty list sums to 0', '- keep the old file'])

    def test_hashes_and_stage_labels_of_any_case_are_removed_from_reviewer_text(self):
        text = 'GATE and SHADOW saw ABCDEF1234567890, aBc123F and 0a1b2c3 in the gate list for WI-EXEC-0A1B2C3D4E5F'
        found = rendered({'finding_ledger': [row('F002', failure_scenario=text)]})
        self.assertEqual(found[HEADINGS[2]], ['- and saw , and in the gate list for WI-EXEC-0A1B2C3D4E5F'])

    def test_open_problems_splits_and_the_count_of_smaller_ones(self):
        ledger = [row(f'F{n:03d}') for n in range(1, 11)]
        ledger += [row('F011', 'MINOR'), row('F012', 'CRITICAL', failure_scenario='data is lost', category='data-loss'),
                   row('F013', status='withdrawn', summary='transferred')]
        state = {'finding_ledger': ledger, 'round_splits': {'EXEC': {'target': 'WI-EXEC-0a1b2c3d4e5f', 'ids': []}}}
        lines = rendered(state)[HEADINGS[2]]
        self.assertEqual(lines[0], '- 一部分没做完的问题移交给了后续工作项 WI-EXEC-0a1b2c3d4e5f')
        self.assertEqual(lines[1], '- data is lost')
        self.assertEqual(len(lines), 9)
        self.assertEqual(lines[-1], f"另有 4 条没有列出的问题、1 条较小的问题，完整清单：`{Path('/run') / 'findings-ledger.md'}`")
        self.assertNotIn('transferred', '\n'.join(lines))

    def test_a_gate_item_the_recheck_reopened_is_left_and_not_fixed(self):
        reopened = row('F001', 'HIGH', source='adversarial-gate', summary='[gate FAIL] an empty list fails', body='Basis: x',
                       status_history=[{'status': 'fixed'}, {'status': 'reopened'}])
        found = rendered({'finding_ledger': [reopened]})
        self.assertEqual(found[HEADINGS[2]], ['- an empty list fails'])
        self.assertNotIn('an empty list', found[HEADINGS[1]][0])

    def test_known_failures_are_left_only_while_they_still_fail(self):
        def state(declared, *failed):
            return {'config': {'test_command': 'python3 -m unittest', 'known_failures': declared}, 'approved_snapshot': 'aa',
                    'turns': [{'sequence': n, 'inherited_failures': {'failed': ids}} for n, ids in enumerate(failed)]}
        for case, saved, remains in (('never used', state(['t.a']), False), ('cleared', state([], ['t.a']), False),
                                     ('failing', state(['t.a'], ['t.a']), True)):
            with self.subTest(case):
                self.assertIs(rc.inherited_failures_remain(saved), remains)
        passed = state(['t.a'], ['t.a'])
        passed['turns'].append({'sequence': 5, 'role': 'reviewer', 'phase': 'EXEC', 'snapshot_before': 'aa',
                                'snapshot_after': 'aa', 'answer': {'status': 'APPROVE', 'verified_claims': [{'claim': 'x', 'file': 'a.py', 'line': 1}]},
                                'observed_commands': [{'command': 'python3 -m unittest', 'exit_code': 0, 'output': 'OK'}]})
        self.assertIs(rc.inherited_failures_remain(passed), False)

    def test_a_git_failure_leaves_the_main_question_unanswered(self):
        for failure in (RuntimeError('git call timed out in the workspace'), OSError('no git')):
            with mock.patch.object(rc.candidate_tree, 'run_bounded', side_effect=failure):
                self.assertEqual(rc.Coordinator._main_membership(Path('.'), 'abc', 'refs/heads/topic'), {})

    def test_owner_actions_are_one_line_per_kind(self):
        waiver = {'id': 'O001', 'test_waiver': {'tree_sha256': 'aa', 'test_command': 'python3 -m unittest'}}
        state = {'backlog': [{'source': 'x', 'priority': 'P1', 'severity': 'MAJOR', 'summary': 'decide me', 'id': 'F001'}],
                 'finding_ledger': [row('F001')], 'ignored_config_written': ['.vscode/tasks.json'],
                 'operator_rulings': [waiver], 'approved_snapshot': 'aa',
                 'acceptance': {'uncommitted': [f'f{n}.py' for n in range(7)], 'commit_in_main': False, 'branch': 'topic'}}
        lines = rendered(state)[HEADINGS[3]]
        self.assertEqual(len(lines), 5, lines)
        for line, needle in zip(lines, ('decide me', '共 7 个', '`topic` 合并进 main', '.vscode/tasks.json', 'python3 -m unittest')):
            self.assertIn(needle, line)
        state['acceptance'] = {'commit_in_main': True}
        state['backlog'], state['ignored_config_written'] = [], []
        self.assertEqual(rendered(state, {'O001': 'turn 3'})[HEADINGS[3]], ['没有'])


class RunTests(unittest.TestCase):
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in (*twl._HELPERS, 'setUp', 'git')})

    def deliver(self, flags, env=None):
        done = self.run_coordinator(*flags, env=env)
        self.assertIn(DONE, done.stdout, done.stdout + done.stderr)
        accepted = self.run_operator_action('accept', *flags)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        report = (self.run_dir / 'delivery-report.md').read_text(encoding='utf-8')
        summary = review_report.report_summary(report)
        self.assertTrue(accepted.stdout.endswith(f'\n{summary}\nACCEPTED\n'), accepted.stdout)
        self.assertEqual(list(sections(report)), HEADINGS)
        return accepted, report

    def state(self):
        return json.loads((self.run_dir / 'state.json').read_text(encoding='utf-8'))

    def missed(self, *extra):
        return subprocess.run([sys.executable, str(twl.trc.MODULE_PATH), 'missed', '--run-dir', str(self.run_dir), *extra],
                              cwd=self.root, text=True, encoding='utf-8', capture_output=True)

    def check_mode(self, flags, title):
        accepted, report = self.deliver(flags, {'FAKE_AUTHOR_RATIONALE': OWNER})
        self.assertEqual(sections(report)[HEADINGS[0]], ['现在可以直接求和。坏的输入不会再让你拿到错误结果。'])
        self.assertIn('\n## 详情\n\n' + title, report)
        prompts = {turn['phase']: (self.run_dir / 'evidence' / f"{turn['sequence']:03d}-{turn['phase'].lower()}-author.prompt.txt"
                                   ).read_text(encoding='utf-8') for turn in self.state()['turns'] if turn['role'] == 'author'}
        self.assertIn(rc.OWNER_PART_INSTRUCTION, prompts['EXEC'])
        self.assertNotIn(rc.OWNER_PART_INSTRUCTION, prompts['PLAN'])
        again = self.run_operator_action('accept', *flags)
        self.assertEqual(again.stdout.split('\nREPORT: ', 1)[1], accepted.stdout.split('\nREPORT: ', 1)[1], again.stdout)
        self.assertEqual((self.run_dir / 'delivery-report.md').read_text(encoding='utf-8'), report)

    def test_lifecycle_off_report_and_accept_output(self):
        self.check_mode(OFF, '# 交付报告（lifecycle off）')
        self.assertIn('提交还没提交的文件', sections((self.run_dir / 'delivery-report.md').read_text(encoding='utf-8'))[HEADINGS[3]][0])

    def test_lifecycle_on_report_and_accept_output(self):
        self.check_mode(ON, '# 交付报告（worktree lifecycle）')

    def test_a_commit_outside_main_is_an_owner_action(self):
        self.git('checkout', '-q', '-B', 'main')
        self.git('checkout', '-q', '-b', 'topic')
        operator = self.root / 'operator.json'
        operator.write_text(json.dumps({'auto_commit': True}))
        _, report = self.deliver((*ON, '--config', str(operator)))
        self.assertIs(self.state()['acceptance']['commit_in_main'], False)
        self.assertIn('`topic` 合并进 main', '\n'.join(sections(report)[HEADINGS[3]]))

    def test_without_a_local_main_no_merge_is_asked(self):
        self.git('checkout', '-q', '-B', 'topic')
        subprocess.run(['git', 'branch', '-q', '-D', 'main'], cwd=self.workspace, capture_output=True)
        operator = self.root / 'operator.json'
        operator.write_text(json.dumps({'auto_commit': True}))
        _, report = self.deliver((*ON, '--config', str(operator)))
        self.assertNotIn('commit_in_main', self.state()['acceptance'])
        self.assertEqual(sections(report)[HEADINGS[3]], ['没有'])

    def test_a_repaired_gate_fail_is_listed_without_internal_names(self):
        _, report = self.deliver(OFF, {'FAKE_GATE_BLOCK_ONCE': str(self.root / 'gate-once'), 'FAKE_AUTHOR_RATIONALE': OWNER})
        state = self.state()
        self.assertTrue(state['gate_fail_items'])
        fixed = sections(report)[HEADINGS[1]]
        self.assertEqual(fixed[:2], ['- 坏的输入会算出错误的和。', '- 空列表会让程序报错。'])
        self.assertRegex(fixed[2], r'^共修好 [1-9]\d* 个需要拦下的问题')
        self.assertIsNone(INTERNAL.search('\n'.join(fixed)), fixed)

    def test_an_earlier_saved_run_gets_the_sections_and_an_earlier_report_stays(self):
        done = self.run_coordinator(*OFF)
        self.assertIn(DONE, done.stdout, done.stdout + done.stderr)
        state = self.state()   # what an earlier release did not record
        for key in ('author_rounds', 'backlog', 'ignored_config_written'):
            state.pop(key, None)
        (self.run_dir / 'state.json').write_text(json.dumps(state), encoding='utf-8')
        accepted = self.run_operator_action('accept', *OFF)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        report = self.run_dir / 'delivery-report.md'
        self.assertEqual(list(sections(report.read_text(encoding='utf-8'))), HEADINGS)
        report.write_text('# 交付报告（lifecycle off）\n', encoding='utf-8')
        again = self.run_operator_action('accept', *OFF)
        self.assertEqual(again.stdout.splitlines()[-2:], [f'REPORT: {report}', 'ACCEPTED'], again.stdout)
        self.assertEqual(report.read_text(encoding='utf-8'), '# 交付报告（lifecycle off）\n')

    def test_missed_records_on_an_accepted_run_whose_workspace_is_gone(self):
        early = self.missed('--text', 'x', '--stage', 'gate')
        self.assertEqual(early.returncode, 2, early.stdout)
        self.assertFalse(self.run_dir.exists())
        done = self.run_coordinator(*OFF)
        self.assertIn(DONE, done.stdout, done.stdout + done.stderr)
        self.assertIn('REFUSED', self.missed('--text', 'x', '--stage', 'gate').stdout)   # not delivered yet
        self.assertEqual(self.run_operator_action('accept', *OFF).returncode, 0)
        for wrong in (('--text', ' ', '--stage', 'gate'), ('--text', 'x'), ('--text', 'x', '--stage', 'qa')):
            self.assertEqual(self.missed(*wrong).returncode, 2, wrong)
        self.assertFalse((self.run_dir / 'missed.jsonl').exists())
        keep = {name: (self.run_dir / name).read_bytes() for name in ('state.json', 'drivers.jsonl')}
        shutil.rmtree(self.workspace)
        first = self.missed('--text', '空列表\n返回了错误', '--stage', 'gate')
        self.assertEqual((first.returncode, len(first.stdout.splitlines())), (0, 1), first.stdout + first.stderr)
        second = self.missed('--text', 'nobody could tell', '--stage', 'none')
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        rows = [json.loads(line) for line in (self.run_dir / 'missed.jsonl').read_text(encoding='utf-8').splitlines()]
        self.assertEqual([(r['text'], r['stage']) for r in rows], [('空列表\n返回了错误', 'gate'), ('nobody could tell', 'none')])
        log = keylog.keylog_dir(self.run_dir)
        self.assertEqual((log / 'missed.jsonl').read_bytes(), (self.run_dir / 'missed.jsonl').read_bytes())
        self.assertEqual(json.loads((log / 'metrics.json').read_text(encoding='utf-8'))['missed'], 2)
        report = (self.run_dir / 'delivery-report.md').read_text(encoding='utf-8')
        self.assertEqual(report.count(rc.MISSED_HEADING), 1)
        self.assertIn('（门审漏的）空列表 返回了错误\n- ', report)
        self.assertEqual((log / 'delivery-report.md').read_text(encoding='utf-8'), report)
        self.assertEqual({name: (self.run_dir / name).read_bytes() for name in keep}, keep)

    def test_missed_on_a_slimmed_run_without_a_report_and_with_a_held_lease(self):
        self.deliver(OFF)
        cleaned = subprocess.run([sys.executable, str(twl.trc.MODULE_PATH.parents[1] / 'scripts' / 'clean_runs.py'),
                                  '--apply', str(self.run_dir)], capture_output=True, text=True, encoding='utf-8')
        self.assertFalse((self.run_dir / 'rounds').exists(), cleaned.stdout + cleaned.stderr)
        (self.run_dir / 'delivery-report.md').unlink()
        with rc.run_lease(self.run_dir):
            held = self.missed('--text', 'x', '--stage', 'late')
        self.assertEqual(held.returncode, 2, held.stdout)
        self.assertFalse((self.run_dir / 'missed.jsonl').exists())
        profile = self.root / 'profile.json'
        profile.write_text('{"host_test_max_load": "x"}', encoding='utf-8')
        state = {**self.state(), 'version': 1, 'profile': str(profile)}   # a run of an older state format is recorded too
        (self.run_dir / 'state.json').write_text(json.dumps(state), encoding='utf-8')
        done = self.missed('--text', 'x', '--stage', 'late')
        self.assertEqual((done.returncode, len(done.stdout.splitlines())), (0, 1), done.stdout + done.stderr)
        self.assertFalse((self.run_dir / 'delivery-report.md').exists())
        log = keylog.keylog_dir(self.run_dir)
        self.assertEqual(json.loads((log / 'metrics.json').read_text(encoding='utf-8'))['missed'], 1)
        args = SimpleNamespace(run_dir=str(self.run_dir), text='y', stage='none')
        with mock.patch.object(rc.keylog, 'write_keylog', side_effect=OSError('disk full')), \
                mock.patch('sys.stderr') as warned, mock.patch('sys.stdout'):
            self.assertEqual(rc.record_missed(args), 0)
        self.assertIn('WARNING', ''.join(call.args[0] for call in warned.write.call_args_list))
        self.assertEqual(len((self.run_dir / 'missed.jsonl').read_text(encoding='utf-8').splitlines()), 2)


class ReplanTests(unittest.TestCase):
    locals().update({name: getattr(test_replan.ReplanTests, name)
                     for name in (*twl._HELPERS, 'setUp', 'state', 'coordinator_for', 'git', 'move', 'note')})

    def test_a_scoped_replan_asks_the_owners_repository_about_main(self):
        self.git('checkout', '-q', '-B', 'main')
        self.git('checkout', '-q', '-b', 'topic')
        flags = (*ON, '--auto-commit', 'true')
        rc.Coordinator(rc.parser().parse_args(self.command(*flags)[2:])).hold('parked')
        self.move()
        noted = self.note()
        self.assertEqual(noted.returncode, 0, noted.stdout + noted.stderr)
        done = self.run_operator_action('resume', *flags)
        self.assertIn(DONE, done.stdout, done.stdout + done.stderr)
        accepted = self.run_operator_action('accept', *flags)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertIs(self.state()['acceptance']['commit_in_main'], False)
        self.assertIn('`topic` 合并进 main', accepted.stdout)


if __name__ == '__main__':
    unittest.main()

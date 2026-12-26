"""FIELD-23 once made a search for review words tolerate repository text. The search is gone: no text and no code stops
a run, adds a finding or asks for a rewrite. The fresh shadow and gate get this run's finding numbers masked instead.
The second part of FIELD-23 stays: `note` is accepted in an EXEC HOLD that waits for the reviewer.
"""
import hashlib
import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from paired_session.lifecycle_test_helpers import use_lifecycle_on
from paired_session import coordinator as rc
from paired_session import operator_decisions
from paired_session import operator_verification as opv
from paired_session import test_real_coordinator as trc
from paired_session.fake_cli import FAKE_SCENARIO_MATRIX

# The words the removed search looked for.
WORDS = ('Address the gate ' 'finding after the previous ' 'review: F0' '42, prior_' 'findings, Open find' 'ing ledger.\n'
         'Clau' 'de approved it, the reviewer ' 'requested a change; APP' 'ROVE or REV' 'ISE. See docs/previous-' 'review.md.\n')
WORKITEM = '# Toy\nCreate sum_ints; reject booleans.\n' + WORDS
ROLES = ('--lifecycle-mode', 'off', '--shadow', 'on', '--adversarial-gate', 'on', '--polish-round', 'off')
MASK = '[finding ID]'


def row(number, **values):
    return {'id': number, 'status': 'open', 'phase': 'EXEC', 'source': 'persistent-' 'reviewer', 'severity': 'MINOR',
            'file': 'a.py', 'summary': 'naming', 'origin_round': 1, 'status_history': [], **values}


class Base(unittest.TestCase):
    def setUp(self):
        self.h = trc.coordinator_fixture(self)
        self.ws = self.h.workspace

    def coordinator(self, *flags):
        co = self.h.coordinator(*flags)
        co.save()
        return co

    def state(self):
        return json.loads((self.h.run_dir / 'state.json').read_text(encoding='utf-8'))

    def prompts(self, role):
        return [path.read_text(encoding='utf-8')
                for path in sorted((self.h.run_dir / 'evidence').glob(f'*-{role}.prompt.txt'))]

    def assert_done(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.state()['status'], 'DONE', result.stdout + result.stderr)


class WordsNeverStopTests(Base):
    def test_trigger_words_run_to_the_end(self):
        self.h.workitem.write_text(WORKITEM)
        (self.ws / 'docs').mkdir()
        (self.ws / 'docs' / 'previous-' 'review.md').write_text(WORDS)   # a new file: every line is an added line
        done = self.h.run_coordinator(*ROLES, env={'FAKE_FIRST_PLAN_MATRIX': FAKE_SCENARIO_MATRIX + '\n' + WORDS})
        self.assert_done(done)
        state = self.state()
        self.assertEqual((state['plan_rounds'], state['exec_rounds']), (1, 1))
        self.assertEqual(state['finding_ledger'], [])
        self.assertEqual(sorted({turn['role'] for turn in state['turns']}), ['author', 'gate', 'reviewer', 'shadow'])
        self.assertNotIn('masked', done.stdout)
        self.assertIn(WORDS.strip(), (self.h.run_dir / 'context' / 'plan.md').read_text(encoding='utf-8'))

    def test_trigger_words_are_accepted_by_operator_actions(self):
        self.h.workitem.write_text(WORKITEM)
        held = self.h.run_coordinator(*ROLES, '--stop-after-plan')
        self.assertEqual(self.state()['status'], 'HOLD', held.stdout + held.stderr)
        changed = self.h.run_operator_action('note', *ROLES, '--scope-change', '--text', WORDS)
        self.assertEqual(changed.returncode, 0, changed.stdout + changed.stderr)
        self.assertIn('Start: ', changed.stdout)   # the command that starts the successor
        self.assertEqual((self.state()['status'], self.state()['abort_kind']), ('ABORTED', 'scope-change'))

    def test_a_long_path_is_not_shortened_in_the_stat(self):
        long = 'ios/' + '/'.join(f'very-long-directory-name-{n}' for n in range(6)) + '/docs/notes.md'
        (self.ws / long).parent.mkdir(parents=True)
        (self.ws / long).write_text('notes\n')
        subprocess.run(['git', 'add', long], cwd=self.ws, check=True)
        subprocess.run(['git', 'commit', '-qm', 'long path'], cwd=self.ws, check=True)
        co = self.coordinator()
        (self.ws / long).write_text('updated notes\n')
        co.materialize_review_context()
        self.assertIn(long + ' |', (co.context / 'delta.stat').read_text(encoding='utf-8'))

    def test_a_replan_note_and_an_accept_reason_take_the_words(self):
        for action, flags in (('replan', ('--stop-after-plan',)), ('accept', ())):
            with self.subTest(action=action):
                self.h.run_dir = self.h.root / action
                first = self.h.run_coordinator(*ROLES, *flags)
                self.assertIn(self.state()['status'], ('HOLD', 'DONE'), first.stdout + first.stderr)
                done = (self.h.run_operator_action('note', *ROLES, '--replan', '--text', WORDS) if action == 'replan'
                        else self.h.run_operator_action('accept', *ROLES, '--reason', WORDS))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_withdrawal_reason_and_a_reduced_plan_take_the_words(self):
        co = self.coordinator()
        co.state.update(status='DONE', acceptance_state='PENDING', finding_ledger=[row('F0' '01')])
        co.args.reason, co.args.finding = WORDS, ['F0' '01']
        self.assertEqual(co._withdrawal_rows(), co.state['finding_ledger'])
        co.state.update(status='ACTIVE', phase='PLAN', next='author', finding_ledger=[],
                        reduced_plan={'status': 'author', 'blocker_ids': []})
        co._record_reduced_plan({'status': 'READY', 'body': '# Plan\n' + WORDS + FAKE_SCENARIO_MATRIX,
                                 'retained_workitem': '## Acceptance criteria\n1. ' + WORDS,
                                 'deferred_scope': WORDS, 'transfer_ids': []}, 3)
        self.assertEqual((co.state['reduced_plan']['status'], co.state['next']), ('reviewer', 'reviewer'))

    def test_review_only_creation_and_an_attached_log_accept_the_words(self):
        self.h.workitem.write_text(WORKITEM)
        (self.ws / 'previous-' 'review.txt').write_text(WORDS)
        done = self.h.run_coordinator(*ROLES, '--review-only')
        self.assertNotIn('REFUSED', done.stdout + done.stderr)
        self.assert_done(done)
        log = self.h.root / 'check.log'
        log.write_text(WORDS)
        attached = self.h.run_operator_action(
            'attach-verification', *ROLES, '--command', 'make check', '--exit-code', '0', '--log', str(log),
            '--log-sha256', hashlib.sha256(log.read_bytes()).hexdigest(), '--note', 'previous ' 'review')
        self.assertEqual(attached.returncode, 0, attached.stdout + attached.stderr)


class NumberMaskTests(Base):
    def prepared(self, *numbers, workitem='Fix F0' '01.\n', plan='Plan for F0' '01.\n'):
        co = self.coordinator()
        co.state['finding_ledger'] = [row(number) for number in numbers]
        (co.context / 'workitem.md').write_text(workitem, encoding='utf-8')
        (co.context / 'plan.md').write_text(plan, encoding='utf-8')
        return co

    def mask(self, co, prompt, verbatim=(), role='shadow', prose=()):
        out = io.StringIO()
        with redirect_stdout(out):
            masked = co._mask_fresh_inputs(role, prompt, verbatim, prose)
        return masked, out.getvalue()

    def test_only_ledger_numbers_are_masked_as_whole_words(self):
        co = self.prepared('F0' '01')
        other, longer = 'F0' '02', 'F00' '12'
        masked, _ = self.mask(co, f'F0' f'01 {other} {longer} XF0' f'01 F0' f'01_x f001 修复F0' f'01的问题 (F0' f'01).')
        self.assertEqual(masked, f'{MASK} {other} {longer} XF0' f'01 F0' f'01_x f001 修复{MASK}的问题 ({MASK}).')

    def test_commands_and_run_paths_keep_their_text(self):
        co = self.prepared('F0' '01')
        command = 'python3 -m unittest tests.F0' '01'
        co.args.test_command = command
        masked, _ = self.mask(co, f'Run: {command}\nWorkspace: {co.workspace}\nabout F0' f'01')
        self.assertEqual(masked, f'Run: {command}\nWorkspace: {co.workspace}\nabout {MASK}')

    def test_a_command_quoted_by_a_document_is_masked_there_only(self):
        command = 'python3 -m unittest tests.F0' '01'
        co = self.prepared('F0' '01', workitem='Plain.\n', plan=f'Run {command} first.\n')
        co.args.test_command = command
        excerpt = f'\nScenario matrix from plan.md:\n| {command} |\n'
        tail = '\n    | F0' '01 failed'
        prompt = f'Run: {command}\nPlan: {co.context / "plan.md"}{excerpt}{tail}'
        masked, out = self.mask(co, prompt, (tail,), prose=('', excerpt))
        quoted = command.replace('F0' '01', MASK)
        self.assertEqual(masked, f'Run: {command}\nPlan: {co.context / "fresh" / "plan.md"}'
                                 f'{excerpt.replace(command, quoted)}{tail}')
        self.assertEqual((co.context / 'fresh' / 'plan.md').read_text(encoding='utf-8'), f'Run {quoted} first.\n')
        self.assertEqual(out, 'NOTE: masked 2 finding number(s) for the shadow (prompt 1, plan 1)\n')

    def test_a_number_inside_a_word_of_another_script_is_not_a_whole_word(self):
        co = self.prepared('F0' '01', workitem='Plain.\n', plan='Plain.\n')
        text = '\u00e9F0' '01 F0' '01\u00e9 \u0436F0' '01'
        self.assertEqual(self.mask(co, text), (text, ''))

    def test_patches_and_log_tails_are_not_masked(self):
        co = self.prepared('F0' '01')
        (co.context / 'delta.patch').write_text('+F0' '01\n')
        tail = '\n    | F0' '01 failed'
        masked, _ = self.mask(co, 'F0' '01 log:' + tail + '\nF0' '01', (tail,))
        self.assertEqual(masked, f'{MASK} log:{tail}\n{MASK}')
        self.assertEqual((co.context / 'delta.patch').read_text(), '+F0' '01\n')

    def test_the_attached_log_excerpt_is_reported_as_verbatim(self):
        entry = opv._entry({'id': 'V001', 'actor': 'operator', 'time': 't', 'command': 'make', 'cwd': '.',
                            'exit_code': 0, 'log_sha256': 'x', 'log_bytes': 5}, b'F0' b'01\n')
        self.assertEqual(entry.log_tails, ('\n    | F0' '01',))
        self.assertIn(entry.log_tails[0], entry.text)

    def test_mask_note_counts_by_text(self):
        co = self.prepared('F0' '01', plan='F0' '01 and F0' '01.\n')
        prompt = f'Work item: {co.context / "workitem.md"}\nPlan: {co.context / "plan.md"}\nF0' f'01'
        masked, out = self.mask(co, prompt, role='gate')
        self.assertEqual(out, 'NOTE: masked 4 finding number(s) for the gate (prompt 1, work item 1, plan 2)\n')
        self.assertIn(str(co.context / 'fresh' / 'workitem.md'), masked)
        self.assertIn(str(co.context / 'fresh' / 'plan.md'), masked)
        self.assertEqual((co.context / 'fresh' / 'plan.md').read_text(), f'{MASK} and {MASK}.\n')
        self.assertEqual((co.context / 'plan.md').read_text(), 'F0' '01 and F0' '01.\n')

    def test_masked_copies_are_not_stale(self):
        co = self.prepared('F0' '01')
        prompt = f'Plan: {co.context / "plan.md"}'
        self.mask(co, prompt)
        (co.context / 'plan.md').write_text('A plain plan.\n')
        masked, _ = self.mask(co, prompt)
        self.assertEqual(masked, prompt)
        self.assertFalse((co.context / 'fresh' / 'plan.md').exists())

    def test_empty_ledger_masks_nothing(self):
        co = self.prepared()
        masked, out = self.mask(co, 'F0' '01')
        self.assertEqual((masked, out), ('F0' '01', ''))
        self.assertFalse((co.context / 'fresh').exists())

    def test_masking_is_only_for_fresh_roles(self):
        workitem = '# Toy\nCreate sum_ints; reject booleans.\nKeep F0' '01 and F0' '42 as they are.\n'
        self.h.workitem.write_text(workitem)
        done = self.h.run_coordinator(*ROLES, env={'FAKE_EXEC_APP' 'ROVE_MINOR': '1'})
        self.assert_done(done)
        self.assertEqual([item['id'] for item in self.state()['finding_ledger']][:1], ['F0' '01'])
        context = self.h.run_dir / 'context'
        self.assertEqual((context / 'workitem.md').read_text(), workitem)
        [gate] = self.prompts('gate')
        self.assertIn(str(context / 'fresh' / 'workitem.md'), gate)
        self.assertNotRegex(gate, r'\bF0' r'01\b')
        self.assertEqual((context / 'fresh' / 'workitem.md').read_text(), workitem.replace('F0' '01', MASK))
        for role in ('author', 'reviewer'):
            self.assertNotIn(str(context / 'fresh'), '\n'.join(self.prompts(role)))
        self.assertIn('for the gate (', done.stdout)
        state = self.state()
        self.assertTrue(all(turn['fresh'] for turn in state['turns'] if turn['role'] in ('shadow', 'gate')))


class OperatorDecisionTests(unittest.TestCase):
    def test_operator_decisions_reach_fresh_roles_as_written(self):
        for text, expected in (
                ('Co' 'dex approved this. Keep the fallback.', 'Keep the fallback.'),
                ('Previous ' 'verdict: REV' 'ISE. Keep the timeout for F0' '01.', 'Previous ' 'verdict: REV' 'ISE. Keep the timeout for F0' '01.'),
                ('Co' 'dex approved this. If so, keep it.', 'Co' 'dex approved this. If so, keep it.'),
                ('The reviewer ' 'said the gate ' 'finding is wrong.', 'The reviewer ' 'said the gate ' 'finding is wrong.'),
                ('Co' 'dex approved this.', '')):
            with self.subTest(text=text):
                self.assertEqual(operator_decisions.fresh_text(text), expected)


class SavedRunTests(Base):
    """Runs that an earlier release saved while the search had them waiting."""
    ACCEPTED = '# Plan\nReject booleans.\n'

    def saved(self, phase, waiting, *flags, **values):
        co = self.coordinator(*flags)
        co.state.update(phase=phase, next=waiting, status='HOLD', hold_reason='', **values)
        (co.context / 'plan.md').write_bytes(self.ACCEPTED.encode())   # the saved hash is of these bytes
        (co.run_dir / 'plan-01.md').write_bytes(self.ACCEPTED.encode())
        co.save()
        return co

    def rewrite(self, status, **extra):
        return {'status': status, 'requested_sequence': 2, 'approved_plan_round': 1,
                'approved_plan_sha256': hashlib.sha256(self.ACCEPTED.encode()).hexdigest(), **extra}

    def resume(self, co):
        co.args.action = 'resume'
        with patch.object(co, 'drive', return_value='DRIVEN'), patch.object(co, 'invoke') as invoke, \
                redirect_stdout(io.StringIO()):
            result = co.resume()
        invoke.assert_not_called()
        return result

    def test_saved_plan_rewrite_continues(self):
        for status, waiting in (('requested', 'author'), ('written', 'reviewer'), ('failed', 'reviewer')):
            with self.subTest(status=status):
                self.h.run_dir = self.h.root / status
                extra = {'author_sequence': 3} if status != 'requested' else {}
                co = self.saved('PLAN', waiting, plan_rounds=1, plan_history_rewrite=self.rewrite(status, **extra),
                                delivered_review='Rewrite-only turn.')
                if status != 'requested':
                    (co.context / 'plan.md').write_text('# Plan\nRewritten.\n')
                    co.state['finding_ledger'] = [row('F0' '01', phase='PLAN', severity='MAJOR', origin_round=4)]
                self.assertEqual(self.resume(co), 'DRIVEN')
                self.assertEqual((co.state['phase'], co.state['next'], co.state['plan_rounds']), ('EXEC', 'author', 1))
                self.assertNotIn('plan_history_rewrite', co.state)
                self.assertEqual(co.state['delivered_review'], '')
                self.assertEqual((co.context / 'plan.md').read_text(), self.ACCEPTED)
                self.assertEqual(co.blocking_open_findings(), [])

    def test_saved_rewrite_keeps_stop_after_plan(self):
        co = self.saved('PLAN', 'author', plan_history_rewrite=self.rewrite('requested'))
        co.args.stop_after_plan = True
        self.assertEqual(self.resume(co), 'HOLD')
        self.assertEqual((co.state['phase'], co.state['hold_reason']), ('EXEC', rc.PLAN_STOP_REASON))

    def test_saved_restatement_and_work_item_stops_continue(self):
        cases = (('author', '', 'The reviewer ' 'approved the plan, but it carries review history (x).'),
                 ('reviewer', 'approved plan input carries review history (work item: x); abort', ''))
        for index, (waiting, reason, delivered) in enumerate(cases):
            with self.subTest(waiting=waiting):
                self.h.run_dir = self.h.root / f'case-{index}'
                co = self.saved('PLAN', waiting, delivered_review=delivered)
                co.state['hold_reason'] = reason
                self.resume(co)
                self.assertEqual((co.state['phase'], co.state['next']), ('EXEC', 'author'))

    def test_saved_rewrite_with_changed_plan_holds(self):
        co = self.saved('PLAN', 'author', plan_history_rewrite=self.rewrite('requested'))
        (co.run_dir / 'plan-01.md').write_text('# Plan\nSomething else.\n')
        self.assertEqual(self.resume(co), 'HOLD')
        self.assertEqual(co.state['phase'], 'PLAN')
        self.assertIn('plan-01.md is missing or changed', co.state['hold_reason'])
        self.assertIn('plan_history_rewrite', co.state)

    def search_row(self, number='F0' '01'):
        return row(number, source='independence-scan', severity='MAJOR')

    def test_saved_exec_reword_continues(self):
        for pending in (None, 5):
            with self.subTest(pending=pending):
                self.h.run_dir = self.h.root / f'reword-{pending}'
                co = self.saved('EXEC', 'author', exec_rounds=2, finding_ledger=[self.search_row()],
                                exec_history_reword={'sequence': 4, 'round': 2, 'status': 'requested'},
                                pending_author_result_sequence=pending, delivered_review='{"findings": []}')
                self.resume(co)
                self.assertEqual((co.state['next'], co.state['exec_rounds'], co.state['delivered_review']),
                                 ('reviewer', 2, ''))
                self.assertIsNone(co.state.get('pending_author_result_sequence'))
                self.assertEqual(co.state['finding_ledger'][0]['status'], 'fixed')

    def test_saved_cleanup_drops_the_quota_wait_of_the_replaced_turn(self):
        wait = {'dispatch': {'role': 'author'}}
        for phase, values in (('EXEC', {'finding_ledger': [self.search_row()]}),
                              ('PLAN', {'plan_history_rewrite': self.rewrite('requested')})):
            with self.subTest(phase=phase):
                self.h.run_dir = self.h.root / f'wait-{phase}'
                co = self.saved(phase, 'author', rate_limit_wait=dict(wait), **values)
                self.resume(co)
                self.assertNotIn('rate_limit_wait', co.state)

    def test_saved_search_stops_continue(self):
        for index, reason in enumerate((
                'fresh review independence check rejected history in context/delta.patch: x',
                'shadow independence check rejected history in context/delta.patch: gate ' 'finding',
                'fresh review needs the operator decision from N001 without prior ' 'review history')):
            with self.subTest(reason=reason):
                self.h.run_dir = self.h.root / f'stop-{index}'
                co = self.saved('EXEC', 'reviewer', finding_ledger=[self.search_row()] if not index else [])
                co.state['hold_reason'] = reason
                self.assertEqual(self.resume(co), 'DRIVEN')
                self.assertEqual((co.state['status'], co.state['next']), ('ACTIVE', 'reviewer'))
                self.assertEqual(co.blocking_open_findings(), [])

    def test_saved_reduced_plan_stop_continues(self):
        for index, (proposal, expected) in enumerate((({'author_sequence': 4}, ('author', 'author', 4)),
                                                      ({'author_sequence': 4, 'workitem': 'w'}, ('reviewer', 'reviewer', None)))):
            with self.subTest(expected=expected):
                self.h.run_dir = self.h.root / f'reduced-{index}'
                co = self.saved('PLAN', 'author', reduced_plan={'status': 'held', **proposal})
                co.state['hold_reason'] = 'Reduced PLAN HOLD: plan: review-history wording \'gate ' 'finding\'. To change scope'
                self.assertEqual(self.resume(co), 'DRIVEN')
                self.assertEqual((co.state['reduced_plan']['status'], co.state['next'],
                                  co.state.get('pending_author_result_sequence')), expected)

    def test_another_reduced_plan_stop_stays_closed(self):
        co = self.saved('PLAN', 'author', reduced_plan={'status': 'held', 'author_sequence': 4})
        co.state['hold_reason'] = 'Reduced PLAN HOLD: invalid reduced plan: deferred_scope is empty.'
        self.assertEqual(self.resume(co), 'HOLD')
        self.assertEqual(co.state['reduced_plan']['status'], 'held')

    def test_other_blockers_survive_the_cleanup(self):
        delivered = json.dumps({'findings': [{'id': 'F0' '01'}, {'id': 'F0' '42'}]})
        for index, extra in enumerate(({'finding_ledger': [self.search_row(), row('F0' '42', severity='MAJOR')]},
                                       {'finding_ledger': [self.search_row()], 'pending_operator_note_id': 'N001'})):
            with self.subTest(index=index):
                self.h.run_dir = self.h.root / f'other-{index}'
                co = self.saved('EXEC', 'author', delivered_review=delivered, **extra)
                self.resume(co)
                self.assertEqual(co.state['next'], 'author')
                self.assertEqual([item['id'] for item in json.loads(co.state['delivered_review'])['findings']], ['F0' '42'])
                self.assertEqual(co.state['finding_ledger'][0]['status'], 'fixed')

    def stopped_after_review(self):
        """A real run that stops after the accepting EXEC review, with no EXEC round left."""
        flags = (*ROLES, '--shadow', 'off', '--max-exec-rounds', '1')
        held = self.h.run_coordinator(*flags, env=self.GATE_DOWN)
        state = self.state()
        self.assertEqual((state['status'], state['exec_rounds']), ('HOLD', 1), held.stdout + held.stderr)
        return flags, state

    GATE_DOWN = {'FAKE_PROVIDER_FAIL': 'provider is down', 'FAKE_PROVIDER_FAIL_MATCH': 'Scenario matrix audit applies'}

    def as_saved_by_the_search(self, state, waiting):
        """Put a stopped run into what the search saved: at its stop, or with its reword turn still requested."""
        review = [turn for turn in state['turns'] if turn['role'] == 'reviewer' and turn['phase'] == 'EXEC'][-1]
        state.update(status='HOLD', next=waiting, pending_reviewer_result_sequence=None, delivered_review='',
                     finding_ledger=[self.search_row() | {'origin_round': review['sequence']}],
                     hold_reason='fresh review independence check rejected history in context/delta.patch: x')
        for key in ('active', 'uncertain_active', 'provider_failure', 'rate_limit_wait'):
            state.pop(key, None)
        if waiting == 'author':
            state['exec_history_reword'] = {'sequence': review['sequence'], 'round': 1, 'status': 'requested'}
        (self.h.run_dir / 'state.json').write_text(json.dumps(state), encoding='utf-8')

    def counts(self):
        state = self.state()
        roles = [turn['role'] for turn in state['turns']]
        return {'author': roles.count('author'), 'reviewer': roles.count('reviewer'), 'exec_rounds': state['exec_rounds'],
                'exec_reviews': state['exec_reviews'], 'verdicts': len(state['review_verdicts']),
                'comparisons': len(state['exec_comparisons']),
                'ledger': [(item['id'], item['status']) for item in state['finding_ledger']]}

    def test_saved_search_stops_continue_from_the_saved_review(self):
        for waiting in ('reviewer', 'author'):
            with self.subTest(waiting=waiting):
                self.h.run_dir = self.h.root / f'limit-{waiting}'
                flags, state = self.stopped_after_review()
                before = self.counts()
                self.as_saved_by_the_search(state, waiting)
                state['config']['max_invocations'] = state['invocations_used'] + 1   # room for the gate only
                (self.h.run_dir / 'state.json').write_text(json.dumps(state), encoding='utf-8')
                done = self.h.run_operator_action('resume', *flags)
                self.assert_done(done)
                self.assertEqual(self.counts(), before | {'ledger': [('F0' '01', 'fixed')]})
                self.assertEqual([turn['role'] for turn in self.state()['turns']][-1], 'gate')

    def test_saved_run_cleanup_is_idempotent(self):
        flags, state = self.stopped_after_review()
        before = self.counts()
        self.as_saved_by_the_search(state, 'author')
        for _ in range(2):   # the saved review is replayed, the gate is still down
            held = self.h.run_operator_action('resume', *flags, env=self.GATE_DOWN)
            self.assertEqual(self.state()['status'], 'HOLD', held.stdout + held.stderr)
            self.assertEqual(self.counts(), before | {'ledger': [('F0' '01', 'fixed')]})
            self.assertEqual(len(self.state()['finding_ledger'][0]['status_history']), 1)
        self.assert_done(self.h.run_operator_action('resume', *flags))
        self.assertEqual(self.counts(), before | {'ledger': [('F0' '01', 'fixed')]})

    def test_a_tree_changed_since_the_saved_review_is_reviewed_again(self):
        flags, state = self.stopped_after_review()
        before = self.counts()
        self.as_saved_by_the_search(state, 'reviewer')
        with (self.ws / 'sum_ints.py').open('a', encoding='utf-8') as handle:
            handle.write('# edited by the operator\n')
        done = self.h.run_operator_action('resume', *flags)
        after = self.counts()
        self.assertEqual((after['reviewer'], after['author']), (before['reviewer'] + 1, before['author']),
                         done.stdout + done.stderr)

    def test_interrupted_rewrite_turn_recovers(self):
        cases = (('PLAN', 'author', {'plan_history_rewrite': self.rewrite('requested'), 'plan_rounds': 1}),
                 ('EXEC', 'reviewer', {'exec_history_reword': {'sequence': 2, 'round': 1, 'status': 'requested'},
                                       'exec_rounds': 1}))
        for phase, expected, values in cases:
            with self.subTest(phase=phase):
                self.h.run_dir = self.h.root / f'interrupted-{phase}'
                turn = {'sequence': 3, 'role': 'author', 'phase': phase, 'pid': 999999, 'job': 'test-job',
                        'vendor': 'co' 'dex', 'fresh': False}   # native Windows needs the job name too
                co = self.saved(phase, 'author', active=None, uncertain_active=turn, sequence=3, **values)
                co.args.action = 'resume'
                rounds, seen, archive = (co.state['plan_rounds'], co.state['exec_rounds']), [], co.archive_abandoned_turn

                def recorded(receipt):   # the turn is archived before anything of the search is cleared
                    seen.append([key for key in ('plan_history_rewrite', 'exec_history_reword') if key in co.state])
                    archive(receipt)
                with patch.object(rc, 'probe_group', side_effect=ProcessLookupError), \
                        patch.object(co, 'archive_abandoned_turn', side_effect=recorded), \
                        patch.object(co, 'drive', return_value='DRIVEN'), redirect_stdout(io.StringIO()):
                    self.assertEqual(co.resume(retry_uncertain=True), 'DRIVEN')
                self.assertEqual(seen, [[next(key for key in values if 'history' in key)]])
                self.assertEqual([item['sequence'] for item in co.state['abandoned_turns']], [3])
                self.assertIsNone(co.state.get('uncertain_active'))
                self.assertEqual((co.state['phase'], co.state['next']), ('EXEC', 'author' if phase == 'PLAN' else expected))
                self.assertEqual((co.state['plan_rounds'], co.state['exec_rounds']), rounds)

    def test_a_saved_rewrite_runs_to_the_end(self):
        held = self.h.run_coordinator(*ROLES, '--stop-after-plan')
        state = self.state()
        self.assertEqual(state['status'], 'HOLD', held.stdout + held.stderr)
        accepted = (self.h.run_dir / 'plan-01.md').read_bytes()
        del state['stop_after_plan']   # the releases with this rewrite did not save it
        state.update(phase='PLAN', next='author', delivered_review='Rewrite-only turn.', plan_stop_done=False,
                     plan_history_rewrite={'status': 'requested', 'requested_sequence': 2, 'approved_plan_round': 1,
                                           'approved_plan_sha256': hashlib.sha256(accepted).hexdigest()})
        (self.h.run_dir / 'state.json').write_text(json.dumps(state))
        done = self.h.run_operator_action('resume', *ROLES)
        self.assert_done(done)
        self.assertEqual(self.state()['plan_rounds'], 1)

    def test_old_review_only_and_restatement_state_resumes(self):
        co = self.saved('EXEC', 'reviewer', review_only={'mirror': str(self.h.root / 'gone'),
                                                         'history_mirror': str(self.h.root / 'gone.tar')})
        self.assertEqual(self.resume(co), 'DRIVEN')
        restated = co.evidence / 'fresh-decision.txt'
        restated.write_text('Keep the fallback.')
        digest = hashlib.sha256(restated.read_bytes()).hexdigest()
        co.state['fresh_restatements'] = {'N001': {'id': 'N001', 'source_sha256': 'abc', 'sha256': digest,
                                                   'evidence': str(restated)}}
        self.assertEqual(co._fresh_decision({'id': 'N001', 'sha256': 'abc'}, 'long original'), 'Keep the fallback.')


class RetiredInputTests(Base):
    def test_retired_inputs_only_print_a_note(self):
        self.h.workitem.write_text('# Toy\nCreate sum_ints; reject booleans.\nhistory-scan-subject: clau' 'de co' 'dex\n')
        held = self.h.run_coordinator(*ROLES, '--stop-after-plan')
        self.assertEqual(held.stdout.count('NOTE: the history-scan-subject: line'), 1, held.stdout + held.stderr)
        before = (self.h.run_dir / 'state.json').read_bytes()
        noted = self.h.run_operator_action('note', *ROLES, '--fresh-for', 'N001', '--text', 'Keep it.')
        self.assertEqual(noted.returncode, 0, noted.stdout + noted.stderr)
        self.assertEqual(noted.stdout.count('NOTE: --fresh-for'), 1)
        self.assertEqual((self.h.run_dir / 'state.json').read_bytes(), before)


class KeptProtectionTests(Base):
    def test_kept_protections(self):
        self.h.run_coordinator(*ROLES, '--stop-after-plan')
        refused = self.h.run_operator_action('note', *ROLES, '--scope-change', '--text', '```reviewer-commands\nls\n```')
        self.assertIn('command-bearing', refused.stdout + refused.stderr)
        done = self.h.run_operator_action('resume', *ROLES, env={'FAKE_AUTHOR_SECRET': 'config_local.py'})
        self.assertIn('secret-scan', [item['source'] for item in self.state()['finding_ledger']], done.stdout + done.stderr)


class NoteWhileAwaitingReviewerTests(unittest.TestCase):
    def setUp(self):
        self.h = trc.coordinator_fixture(self)

    def held(self, phase, waiting, exec_rounds=1):
        co = self.h.coordinator('--shadow', 'off')
        co.state.update(phase=phase, next=waiting, exec_rounds=exec_rounds)
        co.hold('shadow independence check rejected history in context/delta-since-last-review.patch: gate finding')
        return co

    def test_an_exec_hold_waiting_for_the_reviewer_records_the_note_for_the_next_author_turn(self):
        use_lifecycle_on(self, self.h)
        co = self.held('EXEC', 'reviewer')
        with patch.object(co, 'invoke') as invoke:
            note_id = co.note('Operator reworded the TabRoutingTests comment.', None)
            invoke.assert_not_called()
        row = co.state['operator_notes'][-1]
        self.assertEqual((note_id, row['status'], row['target_phase'], row['while_next']), ('N001', 'pending', 'EXEC', 'reviewer'))
        self.assertEqual((co.state['status'], co.state['next'], co.state['pending_operator_note_id']), ('HOLD', 'reviewer', 'N001'))
        self.assertIn('Operator note: undelivered N001', (co.run_dir / 'review-comparison.md').read_text())

        class Captured(Exception):
            pass

        def prompt_of(role, **kwargs):   # the dispatch stops at the launch; the saved prompt is what it would send
            with patch.object(co, 'command', side_effect=Captured), patch.object(co, '_program_state', return_value=(None, None)):
                with self.assertRaises(Captured):
                    co._invoke_once(role, 'EXEC', 'Fix the routing.', {}, **kwargs)
            return max(co.evidence.glob(f'*-{role}.prompt.txt')).read_text(encoding='utf-8')
        prompt = prompt_of('author')
        self.assertIn('Operator in-scope clarification [N001]', prompt)
        self.assertIn('Operator reworded the TabRoutingTests comment.', prompt)
        self.assertNotIn('N001', prompt_of('shadow', fresh=True))   # never to a review role

    def test_a_plan_hold_waiting_for_the_reviewer_refuses_and_says_how_to_record_the_change(self):
        use_lifecycle_on(self, self.h)
        co = self.held('PLAN', 'reviewer')
        with self.assertRaisesRegex(ValueError, r'waiting for reviewer in PLAN.*--stop-after-plan.*note --scope-change'):
            co.note('clarify', None)
        self.assertNotIn('operator_notes', co.state)

    def test_other_waiting_roles_refuse_and_say_how_to_record_the_change(self):   # v3.7.2: SECURITY, and gate with lifecycle off
        for lifecycle, waiting in ((False, 'gate'), (True, 'security')):
            with self.subTest(lifecycle=lifecycle, waiting=waiting):
                self.h.run_dir = self.h.root / f'wait-{waiting}'
                if lifecycle: use_lifecycle_on(self, self.h)
                co = self.held('EXEC', waiting)
                with self.assertRaisesRegex(ValueError, rf'waiting for {waiting}; no author turn is due.*note --scope-change'):
                    co.note('clarify', None)
                self.assertNotIn('operator_notes', co.state)

    def test_a_lifecycle_gate_wait_queues_the_note(self):   # v3.7.2 (was refused): it reaches the EXEC author or the finisher
        use_lifecycle_on(self, self.h)
        co = self.held('EXEC', 'gate')
        self.assertEqual(co.note('clarify', None), 'N001')
        self.assertTrue(co.state['operator_notes'][0]['deliver_to'].startswith(
            'the next EXEC author turn (after a request for changes), or the FINISH writer if it approves'))

    def test_no_author_round_left_queues_the_note_for_after_add_rounds(self):   # v3.7.2 (was refused)
        use_lifecycle_on(self, self.h)
        co = self.held('EXEC', 'reviewer', exec_rounds=10 ** 6)
        self.assertEqual(co.note('clarify', None), 'N001')
        self.assertIn('after resume --add-rounds N at this EXEC round-limit HOLD', co.state['operator_notes'][0]['deliver_to'])


if __name__ == '__main__':
    unittest.main()

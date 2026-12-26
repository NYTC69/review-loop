"""WI-GATE1 (owner 2026-11-19): the adversarial gate runs once per work item.

The gate has no history and checks the whole change against the acceptance criteria: PASS, or FAIL with items that each
carry a basis (an unmet criterion or a blocking class), evidence, the smallest change and the proof. A FAIL goes to the
author; every later EXEC reviewer round carries each open FAIL item in full as a mandatory check that closes only as
fixed. No route runs the gate again: not a reject, a note, an extension, a lifecycle change (FINISH, POLISH-Q fix, DOCS,
SECURITY, a writer replay) or a resume of a state an earlier version saved with gate_ran reset. A malformed answer is not
a verdict: the gate turn is dispatched once more, then the run HOLDs. Round rule R2 (supersedes owner Q3): a FAIL gets
one automatic fix round and at most one more, wherever the EXEC cap stood; owner Q4: every operator rejection note reaches every later EXEC review round."""
import json
import os
from pathlib import Path
import re
from unittest import mock
import unittest

from paired_session import test_worktree_lifecycle as twl
from paired_session import test_d09_c1b2 as d09
from paired_session import test_v319hold as v319

rc, DONE = twl.rc, twl.DONE
ON = ('--lifecycle-mode', 'on', '--max-invocations', '80')
OFF = ('--lifecycle-mode', 'off', '--shadow', 'off')
FAIL = {'FAKE_GATE_BLOCK': '1'}   # the gate fails every time it is asked: one gate turn proves it was asked once
ITEM = {'basis': 'blocking-class', 'criterion': '', 'blocking_class': 'correctness', 'evidence': 'sum_ints.py:1 accepts bool',
        'smallest_change': 'reject bool', 'proof': 'test_sum_ints rejects True'}


def gates(state):
    return [turn for turn in state['turns'] if turn.get('role') == 'gate']


class GateContractTests(unittest.TestCase):
    """The schema check alone (no run)."""

    def answer(self, verdict='FAIL', items=None, met=True):
        return {'verdict': verdict, 'criteria': [{'criterion': 'rejects bool', 'met': met, 'evidence': 'x.py:1'}],
                'fail_items': [dict(ITEM)] if items is None else items, 'verified_claims': [], 'self_run_evidence': []}

    def test_valid_verdicts(self):
        self.assertEqual(rc.gate_answer_error(self.answer()), '')
        self.assertEqual(rc.gate_answer_error(self.answer('PASS', [])), '')
        self.assertEqual(rc.gate_answer_error(self.answer(items=[{**ITEM, 'basis': 'criterion', 'criterion': 'rejects bool',
                                                                   'blocking_class': ''}])), '')

    def test_each_missing_field_is_malformed(self):
        cases = {'evidence': '', 'smallest_change': '', 'proof': ' '}
        for field, value in cases.items():
            with self.subTest(field=field):
                self.assertIn(field, rc.gate_answer_error(self.answer(items=[{**ITEM, field: value}])))
        self.assertIn('no quoted criterion', rc.gate_answer_error(self.answer(items=[{**ITEM, 'basis': 'criterion'}])))
        self.assertIn('blocking_class', rc.gate_answer_error(self.answer(items=[{**ITEM, 'blocking_class': ''}])))
        self.assertIn('basis', rc.gate_answer_error(self.answer(items=[{**ITEM, 'basis': 'style'}])))
        self.assertEqual(rc.gate_answer_error(self.answer(items=[])), 'FAIL with no fail_items')

    def test_pass_with_an_unmet_criterion_or_items_is_malformed(self):
        self.assertIn('PASS with an unmet criterion', rc.gate_answer_error(self.answer('PASS', [], met=False)))
        self.assertEqual(rc.gate_answer_error(self.answer('PASS')), 'PASS with fail_items')
        self.assertIn('verdict', rc.gate_answer_error({**self.answer(), 'verdict': 'needs-attention'}))

    def test_a_missing_or_mistyped_key_is_malformed_not_a_crash(self):
        # R1 F3: every required key is present with its type before anything is recorded
        for key in ('basis', 'criterion', 'blocking_class', 'evidence', 'smallest_change', 'proof'):
            with self.subTest(missing=key):
                item = dict(ITEM)
                item.pop(key)
                self.assertIn(key, rc.gate_answer_error(self.answer(items=[item])))
            with self.subTest(mistyped=key):
                self.assertIn(key, rc.gate_answer_error(self.answer(items=[{**ITEM, key: 7}])))
        for key in ('verified_claims', 'self_run_evidence'):
            with self.subTest(answer_key=key):
                answer = self.answer()
                answer.pop(key)
                self.assertIn(key, rc.gate_answer_error(answer))

    def test_every_unmet_criterion_needs_its_own_fail_item(self):
        # R1 F4: a FAIL that marks a criterion unmet without an item for it would leave no repair obligation
        unmet = self.answer(met=False)
        self.assertIn('unmet criterion without a fail item: rejects bool', rc.gate_answer_error(unmet))
        matched = self.answer(items=[{**ITEM, 'basis': 'criterion', 'criterion': '  rejects\n bool ', 'blocking_class': ''}],
                              met=False)
        self.assertEqual(rc.gate_answer_error(matched), '')   # equal after whitespace normalization

    def test_the_schema_requires_every_field(self):
        schema = rc.gate_schema()
        self.assertEqual(schema['properties']['verdict']['enum'], ['PASS', 'FAIL'])
        item = schema['properties']['fail_items']['items']
        self.assertEqual(sorted(item['required']), sorted(item['properties']))
        self.assertNotIn('findings', schema['properties'])


class GateOnceTests(unittest.TestCase):
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in (*twl._HELPERS, 'setUp', 'args')})
    # these pin the turns of a gate FAIL without the recheck (GateRecheckTests covers it), so every command turns it off
    def run_coordinator(self, *extra, env=None):
        return twl.WorktreeLifecycleActivationTests.run_coordinator(self, *extra, '--gate-recheck', 'off', env=env)

    def run_operator_action(self, action, *extra, env=None):
        return twl.WorktreeLifecycleActivationTests.run_operator_action(self, action, *extra, '--gate-recheck', 'off', env=env)

    def args(self, *extra, action='run'):
        return twl.WorktreeLifecycleActivationTests.args(self, *extra, '--gate-recheck', 'off', action=action)

    def state(self):
        return json.loads((self.run_dir / 'state.json').read_text())

    def prompts(self, log):
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def assert_one_gate_then_done(self, result, state=None):
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = state or self.state()
        self.assertEqual(len(gates(state)), 1, [(t['role'], t['phase']) for t in state['turns']])
        self.assertTrue(state['gate_ran'])
        self.assertNotIn('force_gate_after_reject', state)
        return state

    def clean(self):
        rc.subprocess.run(['git', 'checkout', '-q', '--', '.'], cwd=self.workspace, check=True)
        rc.subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)

    # --- the main path ----------------------------------------------------------------------------------------------------
    def test_stop_after_gate_done_is_bound_to_the_reviewers_tree(self):
        # R1 F7: an edit after the reviewer approved (here while held at the cap) is reviewed before DONE; no second gate
        held = self.run_coordinator(*OFF, '--max-invocations', '4')
        self.assertIn('HOLD: invocation limit reached', held.stdout, held.stdout + held.stderr)
        self.assertEqual(self.state()['next'], 'gate')
        (self.workspace / 'sum_ints.py').write_text(
            (self.workspace / 'sum_ints.py').read_text() + '# operator edit after the approval\n')
        resumed = self.run_operator_action('resume', *OFF, '--max-invocations', '80')
        state = self.assert_one_gate_then_done(resumed)
        reviewer = [t for t in state['turns'] if t['role'] == 'reviewer' and t['phase'] == 'EXEC'][-1]
        self.assertGreater(reviewer['sequence'], gates(state)[0]['sequence'])   # queued after the settled gate verdict
        self.assertEqual(reviewer['snapshot_before'], state['approved_snapshot'])
        self.assertEqual(state['approved_snapshot'], rc.git_snapshot(self.workspace)[0])

    def test_stop_after_gate_stale_approval_rereviews_once_per_tree(self):
        # v3.16.5: the stop-after-gate route uses the shared stale-approval route (one re-review per tree, then HOLD)
        command = self.command(*OFF)
        co = rc.Coordinator(rc.parser().parse_args(command[2:]))
        tree, other = rc.git_snapshot(self.workspace)[0], 'f' * 64
        co.state.update(turns=[{'role': 'reviewer', 'phase': 'EXEC', 'snapshot_before': other, 'sequence': 1},
                               {'role': 'gate', 'phase': 'EXEC', 'snapshot_before': tree, 'sequence': 2}],
                        gate_ran=True, phase='EXEC', next='gate', exec_comparisons=[
                            {'round': 1, 'review_sequence': 1, 'effective_verdict': 'APPROVE',
                             'persistent': {'verdict': 'APPROVE', 'findings': []}}])
        co.save()
        with mock.patch('builtins.print') as printed:
            self.assertEqual(co.start_polish_or_done(), 'ACTIVE')
        printed.assert_called_once_with(
            'NOTE: the tree changed after the EXEC reviewer approved. The reviewer will review the current tree.')
        self.assertEqual((co.state['next'], co.state['gate_ran'], co.state['stale_rereview_trees']), ('reviewer', True, [tree]))
        self.assertEqual(co.state['exec_comparisons'][-1]['effective_verdict'], 'STALE')
        command[2] = 'resume'
        again = rc.Coordinator(rc.parser().parse_args(command[2:]))
        self.assertEqual(again.start_polish_or_done(), 'HOLD')
        self.assertEqual((again.state['hold_reason'], again.state['next'], again.state['gate_ran']),
                         ('stale EXEC approval: the reviewer did not review the current tree', 'reviewer', True))
        self.assertEqual(len(gates(again.state)), 1)

    def test_a_gate_fail_goes_to_the_author_and_every_later_review_carries_its_items_then_done(self):
        for mode in (OFF, ON):
            with self.subTest(mode=mode[1]):
                self.run_dir = self.root / ('main-' + mode[1])
                log = self.root / f'prompts-{mode[1]}.jsonl'
                result = self.run_coordinator(*mode, env={**FAIL, 'FAKE_REVIEW_PROMPT_LOG': str(log), 'FAKE_FINISH_WRITE': '1'})
                state = self.assert_one_gate_then_done(result)
                [gate] = gates(state)
                [item] = state['gate_fail_items']
                self.assertEqual({key: item[key] for key in ITEM}, {**ITEM, 'evidence': 'sum_ints.py:1 accepts bool input'})
                row = next(r for r in state['finding_ledger'] if r['id'] == item['id'])
                self.assertEqual((row['source'], row['severity'], row['status']), ('adversarial-gate', 'HIGH', 'fixed'))
                self.assertEqual([r['id'] for r in state['finding_ledger'] if r['source'] == 'adversarial-gate'], [item['id']])
                author = next(t for t in state['turns'] if t['sequence'] > gate['sequence'])
                self.assertEqual((author['role'], author['phase']), ('author', 'EXEC'))
                delivered = (self.run_dir / 'evidence' / f"{author['sequence']:03d}-exec-author.prompt.txt").read_text()
                self.assertIn('Smallest change: reject bool', delivered)
                later = self.prompts(log)[1:]   # the first EXEC review ran before the gate
                self.assertTrue(later)
                first = later[0]
                for text in ('## Mandatory gate checks', f"{item['id']} (gate FAIL item)", 'Basis: blocking class: correctness',
                             'Evidence: sum_ints.py:1 accepts bool input', 'Smallest change: reject bool',
                             'Proof it is fixed: test_sum_ints rejects True',
                             'lives alongside its test in the workspace', 'do not require the row there'):
                    self.assertIn(text, first)
                if mode is ON:   # FINISH wrote: the re-check goes to the reviewer only; the convergence cites the one gate
                    self.assertEqual(state['lifecycle']['exec_convergence']['gate_sequence'], gate['sequence'])
                    self.assertGreaterEqual(len(later), 2)
                self.clean()

    def test_a_withdrawn_gate_item_stays_open_until_fixed(self):
        log = self.root / 'prompts.jsonl'
        result = self.run_coordinator(*OFF, env={**FAIL, 'FAKE_EXEC_WITHDRAW_GATE_ONCE': str(self.root / 'withdrawn'),
                                                 'FAKE_REVIEW_PROMPT_LOG': str(log)})
        state = self.assert_one_gate_then_done(result)
        [item] = state['gate_fail_items']
        row = next(r for r in state['finding_ledger'] if r['id'] == item['id'])
        self.assertEqual([h['status'] for h in row['status_history']], ['open', 'still_open', 'fixed'])
        self.assertTrue(row['status_history'][1]['evidence'].startswith('withdrawal refused'))
        self.assertTrue(state['approve_refusals'])   # RF-5: the APPROVE with the item still open was a REVISE
        self.assertEqual(sum('## Mandatory gate checks' in prompt for prompt in self.prompts(log)), 2)

    # --- R2 (supersedes owner Q3): two post-gate fix rounds wherever the cap stood --------------------------------------------
    def test_a_gate_fail_at_the_round_cap_gets_its_fix_round(self):
        result = self.run_coordinator(*OFF, '--auto-split-rounds', 'false', '--max-exec-rounds', '1', env=FAIL)
        state = self.assert_one_gate_then_done(result)
        self.assertEqual(state['exec_rounds'], 2)
        self.assertEqual(state['gate_fail_round']['round'], 1)

    def test_a_gate_item_open_after_both_fix_rounds_holds_and_add_rounds_continues_without_a_gate(self):
        keep = {**FAIL, 'FAKE_EXEC_STILL_OPEN': '[gate FAIL]'}
        held = self.run_coordinator(*OFF, '--auto-split-rounds', 'false', '--max-exec-rounds', '1', env=keep)
        self.assertIn('HOLD: ' + rc.GATE_SPLIT_REASON, held.stdout, held.stdout + held.stderr)
        state = self.state()
        self.assertEqual((len(gates(state)), state['exec_rounds'], state['turns'][-1]['role']), (1, 3, 'reviewer'))
        resumed = self.run_operator_action('resume', *OFF, '--auto-split-rounds', 'false', '--max-exec-rounds', '1', '--add-rounds', '1', env=FAIL)
        self.assert_one_gate_then_done(resumed)

    # --- operator actions ----------------------------------------------------------------------------------------------------
    def test_every_rejection_note_reaches_every_later_review_and_no_gate_reruns(self):
        log = self.root / 'prompts.jsonl'
        env = {**FAIL, 'FAKE_REVIEW_PROMPT_LOG': str(log), 'FAKE_AUTHOR_REJECTION_ID': '1'}
        self.assert_one_gate_then_done(self.run_coordinator(*OFF, env=env))
        for number, text in ((1, 'Recheck integer inputs.'), (2, 'Keep the error message short.')):
            before = len(self.prompts(log))
            rejected = self.run_operator_action('reject', *OFF, '--text', text, env=env)   # reject drives the run on
            self.assert_one_gate_then_done(rejected)
            after = self.prompts(log)[before:]
            self.assertTrue(after)
            for prompt in after:
                self.assertIn('## Operator rejection notes', prompt)
                self.assertIn('[R001]\nRecheck integer inputs.', prompt)   # the first note, also after the second reject
                if number == 2:
                    self.assertIn('[R002]\nKeep the error message short.', prompt)

    at_rejection_limit = v319.HoldExitTests.at_rejection_limit

    def test_the_note_of_the_rejection_that_hit_the_limit_reaches_the_author_and_reviewer(self):
        # R2 F11: the note is kept with the rejection-limit HOLD and delivered after the operator's edit and resume
        log = self.root / 'limit-prompts.jsonl'
        held_at = self.at_rejection_limit(OFF)
        state = self.state()
        self.assertEqual(state['rejections'][-1]['text'], 'Recheck integer inputs.')
        (self.workspace / 'sum_ints.py').write_text(
            'def sum_ints(values):\n    if not all(type(x) is int for x in values):\n'
            '        raise TypeError("integers only")\n    return sum(values)\n')
        resumed = self.run_operator_action('resume', *OFF, env={**v319.QUIET, 'FAKE_REVIEW_PROMPT_LOG': str(log)})
        state = self.assert_one_gate_then_done(resumed)
        after = [t for t in state['turns'] if t['sequence'] > held_at]
        self.assertEqual([(t['role'], t['phase']) for t in after], [('author', 'EXEC'), ('reviewer', 'EXEC')])   # no extra round
        author = (self.run_dir / 'evidence' / f"{after[0]['sequence']:03d}-exec-author.prompt.txt").read_text()
        self.assertIn('Recheck integer inputs.', author)
        self.assertIn('Recheck integer inputs.', self.prompts(log)[-1])

    def test_an_operator_note_on_the_repair_turn_does_not_regate(self):
        for mode in (OFF, ON):   # the repair turn (it carries the gate FAIL) is rate limited once: a HOLD that takes a note
            with self.subTest(mode=mode[1]):
                self.run_dir = self.root / ('note-' + mode[1])
                limited = {**FAIL, 'FAKE_RATE_LIMIT': '1', 'FAKE_RATE_LIMIT_MATCH': '"source": "adversarial-gate"',
                           'FAKE_RATE_LIMIT_ONCE': str(self.run_dir) + '.limited'}
                held = self.run_coordinator(*mode, '--max-rate-limit-wait', '0', env=limited)
                self.assertIn('HOLD:', held.stdout, held.stdout + held.stderr)
                self.assertEqual(self.state()['next'], 'author')
                noted = self.run_operator_action('note', *mode, '--text', 'Keep the TypeError message.', env=FAIL)
                self.assertEqual(noted.returncode, 0, noted.stdout + noted.stderr)
                state = self.assert_one_gate_then_done(self.run_operator_action('resume', *mode, env=FAIL))
                self.assertEqual(state['operator_notes'][0]['status'], 'delivered')
                self.clean()

    def test_a_state_saved_with_gate_ran_reset_after_a_fail_is_not_gated_again(self):
        held = self.run_coordinator(*OFF, '--max-invocations', '5', env=FAIL)
        self.assertIn('HOLD: invocation limit reached', held.stdout, held.stdout + held.stderr)
        state = self.state()   # what v3.8.6 saved after a gate FAIL: gate_ran reset, the gate forced, no FAIL items
        state.update(gate_ran=False, force_gate_after_reject=True)
        state.pop('gate_fail_items')
        (self.run_dir / 'state.json').write_text(json.dumps(state))
        log = self.root / 'prompts.jsonl'
        resumed = self.run_operator_action('resume', *OFF, '--max-invocations', '80', env={**FAIL, 'FAKE_REVIEW_PROMPT_LOG': str(log)})
        state = self.assert_one_gate_then_done(resumed)
        [item] = state['gate_fail_items']
        self.assertEqual(item['basis'], 'legacy')
        self.assertIn(f"{item['id']} (gate FAIL item)", self.prompts(log)[0])

    def test_a_legacy_regate_queued_after_the_reviewer_approved_is_settled_without_a_gate(self):
        self.assert_one_gate_then_done(self.run_coordinator(*OFF, '--max-invocations', '80', env=FAIL))
        co = rc.Coordinator(self.args('--lifecycle-mode', 'off', '--shadow', 'off', action='resume'))
        co.state.update(status='ACTIVE', next='gate', gate_ran=False, phase='EXEC')   # an earlier version queued a re-gate
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('a second gate')), \
                mock.patch.object(co, 'start_polish_or_done', return_value='DONE') as done:
            co.gate_turn()
        done.assert_called_once()
        self.assertTrue(co.state['gate_ran'])

    # --- malformed answers ---------------------------------------------------------------------------------------------------
    def test_a_malformed_answer_is_dispatched_once_more_then_holds(self):
        for field in ('evidence', 'smallest_change', 'proof', 'criterion', 'blocking_class', 'none', 'unmet'):
            with self.subTest(field=field):
                self.run_dir = self.root / ('malformed-' + field)
                held = self.run_coordinator(*OFF, env={'FAKE_GATE_MALFORMED': field})
                self.assertIn('HOLD: malformed gate verdict', held.stdout, held.stdout + held.stderr)
                state = self.state()
                self.assertEqual([bool(turn.get('gate_malformed')) for turn in gates(state)], [True, True])
                self.assertFalse(state['gate_ran'])
                self.assertNotIn('gate_fail_items', state)
                self.assertFalse([r for r in state['finding_ledger'] if r['source'] == 'adversarial-gate'])
                self.clean()

    def test_resume_after_a_malformed_hold_starts_a_new_bounded_gate_attempt(self):
        # R1 F2: the pending gate is re-dispatched on resume (one try + one re-dispatch); both earlier receipts are kept
        held = self.run_coordinator(*OFF, env={'FAKE_GATE_MALFORMED': 'evidence'})
        self.assertIn('HOLD: malformed gate verdict', held.stdout, held.stdout + held.stderr)
        again = self.run_operator_action('resume', *OFF, env={'FAKE_GATE_MALFORMED': 'proof'})   # still malformed: bounded
        self.assertIn('HOLD: malformed gate verdict', again.stdout, again.stdout + again.stderr)
        self.assertEqual([bool(turn.get('gate_malformed')) for turn in gates(self.state())], [True] * 4)
        resumed = self.run_operator_action('resume', *OFF)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        state = self.state()
        self.assertEqual([bool(turn.get('gate_malformed')) for turn in gates(state)], [True] * 4 + [False])
        for turn in gates(state):
            self.assertTrue((self.run_dir / 'evidence' / f"{turn['sequence']:03d}-exec-gate.receipt.json").exists())
        self.assertTrue(state['gate_ran'])

    def test_every_unusable_reply_shares_one_retry_budget(self):
        # R2 F9: a non-JSON reply, verdict null, missing evidence and a schema error each use the one re-dispatch
        for replies, done in (('text', True), ('null', True), ('noclaims', True), ('text,null', False),
                              ('noclaims,empty', False), ('empty,text', False)):
            with self.subTest(replies=replies):
                self.run_dir = self.root / ('replies-' + replies.replace(',', '-'))
                counter = self.root / (self.run_dir.name + '.count')
                result = self.run_coordinator(*OFF, env={'FAKE_GATE_REPLIES': replies, 'FAKE_GATE_REPLIES_COUNT': str(counter)})
                self.assertEqual(int(counter.read_text()), 2)   # one gate call plus one re-dispatch, never more
                state = self.state()
                if done:
                    self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
                    self.assertTrue(state['gate_ran'])
                else:
                    self.assertIn('HOLD: malformed gate verdict', result.stdout, result.stdout + result.stderr)
                    self.assertFalse(state['gate_ran'])
                self.assertEqual(sum(bool(turn.get('gate_malformed')) for turn in state['turns']), 1 if done else 2)
                self.clean()

    def test_a_gate_timeout_is_one_dispatch_and_not_a_malformed_verdict(self):
        # R3 F13: a turn failure is not a completed reply: no re-dispatch, the pre-R3 HOLD with its own reason
        counter = self.root / 'timeout.count'
        result = self.run_coordinator(*OFF, '--timeout', '5', env={'FAKE_GATE_REPLIES': 'timeout', 'FAKE_GATE_REPLIES_COUNT': str(counter)})
        self.assertEqual(int(counter.read_text()), 1)
        self.assertIn('HOLD', result.stdout, result.stdout + result.stderr)
        self.assertIn('timed out after', result.stdout, result.stdout + result.stderr)
        self.assertNotIn('malformed gate verdict', result.stdout)
        state = self.state()
        self.assertEqual(len(gates(state)), 1)
        self.assertFalse(any(turn.get('gate_malformed') for turn in state['turns']))

    def test_a_pass_with_an_unmet_criterion_and_no_test_is_malformed_not_a_test_evidence_hold(self):
        # R3 F9: the reply is validated before the test-evidence check, so it uses the one re-dispatch
        counter = self.root / 'unmettest.count'
        result = self.run_coordinator(*OFF, env={'FAKE_GATE_REPLIES': 'unmettest', 'FAKE_GATE_REPLIES_COUNT': str(counter)})
        self.assertEqual(int(counter.read_text()), 2, result.stdout + result.stderr)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        self.assertNotIn('lacks an observed successful configured test', result.stdout)
        state = self.state()
        self.assertIn('PASS with an unmet criterion', gates(state)[0]['gate_malformed'])

    def test_one_malformed_answer_then_a_verdict_is_the_single_gate(self):
        result = self.run_coordinator(*OFF, env={**FAIL, 'FAKE_GATE_MALFORMED_ONCE': str(self.root / 'malformed-once')})
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = self.state()
        self.assertEqual([bool(turn.get('gate_malformed')) for turn in gates(state)], [True, False])
        self.assertIn('not a valid verdict', (self.run_dir / 'evidence' / f"{gates(state)[1]['sequence']:03d}-exec-gate.prompt.txt").read_text())
        self.assertEqual(len(state['gate_fail_items']), 1)

    # --- lifecycle stages after the gate -------------------------------------------------------------------------------------
    def test_a_docs_only_rejection_fix_is_reviewed_by_the_exec_reviewer_with_the_note(self):
        # R1 F5: no docs-only shortcut for a rejection fix; the persistent EXEC reviewer sees the operator's note
        log = self.root / 'docs-reject-prompts.jsonl'
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_AUTHOR_REJECTION_DOCS': '1', 'FAKE_REVIEW_PROMPT_LOG': str(log)}
        self.assertIn(DONE, self.run_coordinator(*ON, env=env).stdout)
        first = self.state()
        note = 'The changelog entry must name the rejected input.'
        rejected = self.run_operator_action('reject', *ON, '--text', note, env=env)
        state = self.assert_one_gate_then_done(rejected)
        after = [(t['role'], t['phase']) for t in state['turns'] if t['sequence'] > first['sequence']]
        self.assertEqual(after[:2], [('author', 'EXEC'), ('reviewer', 'EXEC')])
        self.assertIn(note, self.prompts(log)[-1])
        self.assertIn('# rejection applied', (self.workspace / 'CHANGELOG.md').read_text())

    def test_a_docs_finding_on_a_path_the_docs_writer_cannot_edit_goes_to_the_run_backlog(self):
        # R1 F6: a stale code comment the DOCS writer may not fix is non-blocking: run backlog, no DOCS repair loop
        result = self.run_coordinator(*ON, env={'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_DOCS_REVIEW_CODE_COMMENT': '1'})
        state = self.assert_one_gate_then_done(result)
        docs = [r for r in state['lifecycle']['receipts'] if r['stage'] == 'DOCS']
        self.assertEqual([(r['route'], r['review']['status']) for r in docs], [('SECURITY', 'APPROVE')])
        self.assertFalse([r for r in state['finding_ledger'] if r['source'] == 'docs-reviewer' and r['file'] == 'sum_ints.py'])
        [entry] = state['backlog']
        self.assertEqual((entry['source'], entry['file'], entry['summary']), ('docs-reviewer', 'sum_ints.py', 'stale code comment'))
        self.assertIn('stale code comment', (self.run_dir / 'backlog.md').read_text())

    def test_a_rejection_repair_stays_with_the_exec_reviewer_until_it_approves(self):
        # R2 F5: a second docs-only correction the EXEC reviewer asks for is reviewed by it again, not by the DOCS shortcut
        log = self.root / 'docs-again-prompts.jsonl'
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_AUTHOR_REJECTION_DOCS': '1',
               'FAKE_AUTHOR_NO_REJECTION_CHANGE': ''}   # the env names are frozen at the start
        self.assertIn(DONE, self.run_coordinator(*ON, env=env).stdout)
        first = self.state()
        rejected = self.run_operator_action('reject', *ON, '--text', 'Name the rejected input.', env={
            **env, 'FAKE_EXEC_REJECTION_DOCS_REVISE_ONCE': str(self.root / 'again'), 'FAKE_REVIEW_PROMPT_LOG': str(log),
            'FAKE_AUTHOR_NO_REJECTION_CHANGE': '1'})   # the author's correction touches CHANGELOG.md only
        state = self.assert_one_gate_then_done(rejected)
        after = [(t['role'], t['phase']) for t in state['turns'] if t['sequence'] > first['sequence'] and t['role'] != 'shadow']
        self.assertEqual(after[:4], [('author', 'EXEC'), ('reviewer', 'EXEC'), ('author', 'EXEC'), ('reviewer', 'EXEC')])
        self.assertTrue(all('Name the rejected input.' in prompt for prompt in self.prompts(log)))
        self.assertNotIn('rejection_repair', state)

    def test_a_docs_only_review_revise_goes_to_the_docs_writer(self):
        # R1 F5: a pending docs-only REVISE is the DOCS writer's to fix, not the EXEC author's
        co = rc.Coordinator(self.args('--lifecycle-mode', 'on'))
        (self.workspace / 'CHANGELOG.md').write_text('# entry\n')
        tree = rc.git_snapshot(self.workspace)[0]
        [row] = co.record_findings('docs-reviewer', 'DOCS', 1, [
            {'severity': 'MAJOR', 'file': 'CHANGELOG.md', 'summary': 'docs describe the wrong behavior'}])
        life = co.state['lifecycle']
        life.update(stage='EXEC', docs_only={'paths': ['CHANGELOG.md'], 'tree': tree})
        epoch, rounds = life['epoch'], co.state['exec_rounds']
        review = {'status': 'REVISE', 'sequence': co.state['sequence'] + 1, 'finding_ids': [row['id']]}
        with mock.patch.object(co, '_docs_review_turn', return_value=review):
            co.worktree_docs_review_only_turn()
        life = co.state['lifecycle']
        self.assertEqual((co.state['next'], life['stage'], life['epoch'], co.state['exec_rounds']), ('docs', 'DOCS', epoch, rounds))
        self.assertEqual(life['docs_feedback'], [row['id']])

    def test_a_polish_q_fix_is_reviewed_without_a_gate(self):
        env = {**FAIL, 'FAKE_SPECIALIST_BLOCK': 'code-reviewer', 'FAKE_SPECIALIST_BLOCK_ONCE': str(self.root / 'block-once')}
        twl.WorktreeLifecycleActivationTests.existing_change(self)   # WI-POSTGATE: the POLISH-Q fix leg is review-only (Q1)
        state = self.assert_one_gate_then_done(self.run_coordinator('--review-only', *ON, env=env))
        self.assertEqual(len(state['lifecycle']['polish_fixes']), 1)
        fix = state['lifecycle']['polish_fixes'][0]['author_sequence']
        self.assertIn(('reviewer', 'EXEC'), [(t['role'], t['phase']) for t in state['turns'] if t['sequence'] > fix])

    def test_a_docs_write_outside_the_allowlist_is_rolled_back_and_exec_is_not_reopened(self):
        env = {**FAIL, 'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_DOCS_CODE_ONCE': str(self.root / 'docs-code-once')}
        state = self.assert_one_gate_then_done(self.run_coordinator(*ON, env=env))
        [docs] = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'DOCS']
        self.assertEqual((docs['route'], docs['docs_paths'], docs['rolled_back_outside']), ('SECURITY', ['CHANGELOG.md'], ['sum_ints.py']))
        self.assertNotIn('# docs comment fix', (self.workspace / 'sum_ints.py').read_text())
        self.assertTrue((self.workspace / 'CHANGELOG.md').is_file())
        self.assertEqual([t['phase'] for t in state['turns'] if t['sequence'] > docs['sequence']], ['DOCS', 'SECURITY'])

    def test_a_docs_review_revise_goes_back_to_the_docs_writer(self):
        env = {**FAIL, 'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_DOCS_REVIEW_BLOCK_ONCE': str(self.root / 'docs-block')}
        state = self.assert_one_gate_then_done(self.run_coordinator(*ON, env=env))
        docs = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'DOCS']
        self.assertEqual([row['route'] for row in docs], ['DOCS', 'SECURITY'])
        self.assertEqual({row['epoch'] for row in docs}, {docs[0]['epoch']})   # EXEC was not reopened
        between = [(t['role'], t['phase']) for t in state['turns'] if docs[0]['sequence'] < t['sequence'] <= docs[1]['sequence']]
        self.assertEqual(between, [('reviewer', 'DOCS'), ('author', 'DOCS')])
        self.assertIn('# corrected entry', (self.workspace / 'CHANGELOG.md').read_text())
        self.assertNotIn('docs_feedback', state['lifecycle'])

    def test_a_security_stage_change_goes_to_the_reviewer_only(self):
        co = rc.Coordinator(self.args())
        tree = rc.git_snapshot(self.workspace)[0]
        co.state.update(gate_ran=True, phase='SECURITY', next='security')
        co.state['lifecycle'].update(stage='SECURITY', candidate_oid='0' * 64)
        co.worktree_security_turn()
        self.assertEqual((co.state['next'], co.state['gate_ran'], co.state['lifecycle']['stage']), ('reviewer', True, 'EXEC'))
        self.assertNotEqual(tree, '0' * 64)


HOST_CHECK = '''import json, unittest
from pathlib import Path
ROOT = Path.cwd().parent


class Check(unittest.TestCase):
    def test_check(self):
        with open(ROOT / 'calls.log', 'a') as log:
            log.write('run\\n')
        self.assertNotIn(len((ROOT / 'calls.log').read_text().splitlines()), json.loads((ROOT / 'failing.json').read_text()))
'''


class GateRecheckTests(unittest.TestCase):
    """After the review of a gate repair passes, the gate's model checks once whether its FAIL items now hold."""
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in (*twl._HELPERS, 'setUp', 'args')})
    state, prompts, clean = GateOnceTests.state, GateOnceTests.prompts, GateOnceTests.clean

    def rechecks(self, state=None):
        return [turn for turn in gates(state or self.state()) if turn.get('gate_recheck')]

    def done_run(self, *flags, env=None):
        result = self.run_coordinator(*flags, env=env)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        return self.state()

    def evidence(self, turn, suffix='prompt.txt'):
        return (self.run_dir / 'evidence' / f"{turn['sequence']:03d}-exec-{turn['role']}.{suffix}").read_text()

    def recheck_env(self, kinds):
        return {**FAIL, 'FAKE_GATE_RECHECK': kinds, 'FAKE_GATE_RECHECK_COUNT': str(self.root / (self.run_dir.name + '.rechecks'))}

    def statuses(self, state, finding):
        return [h['status'] for r in state['finding_ledger'] if r['id'] == finding for h in r['status_history']]

    # --- the recheck and its answers --------------------------------------------------------------------------------------
    def test_every_item_holds(self):
        for mode in (OFF, ON):
            with self.subTest(mode=mode[1]):
                self.run_dir = self.root / ('holds-' + mode[1])
                state = self.done_run(*mode, env=FAIL)
                [gate, recheck] = gates(state)
                self.assertTrue(recheck['gate_recheck'])
                [item] = state['gate_fail_items']
                self.assertEqual((state['gate_recheck']['status'], state['gate_recheck']['ids']), ('done', [item['id']]))
                self.assertIn('closed_at', state['gate_fail_round'])
                self.assertEqual(state['invocations_used'], len(state['turns']))
                prompt = self.evidence(recheck)
                for text in ('Item 1', 'Evidence: sum_ints.py:1 accepts bool input', 'Smallest change: reject bool',
                             'Proof it is fixed: test_sum_ints rejects True', 'delta-since-gate.patch', 'delta.patch'):
                    self.assertIn(text, prompt)
                if mode is ON:
                    self.assertEqual(state['lifecycle']['exec_convergence']['gate_sequence'], gate['sequence'])
                self.clean()

    def test_an_item_that_does_not_hold_is_reopened_once(self):
        state = self.done_run(*OFF, env=self.recheck_env('open,open'))
        [item] = state['gate_fail_items']
        self.assertEqual(len(self.rechecks(state)), 1)
        self.assertEqual(self.statuses(state, item['id']), ['open', 'fixed', 'reopened', 'fixed'])
        after = [turn for turn in state['turns'] if turn['sequence'] > self.rechecks(state)[0]['sequence']]
        self.assertEqual([turn['role'] for turn in after], ['author', 'reviewer'])
        self.assertIn('The gate recheck found: sum_ints.py:1 still accepts bool', self.evidence(after[0]))

    def test_a_broken_criterion_becomes_an_item(self):
        state = self.done_run(*OFF, env=self.recheck_env('broken'))
        first, added = state['gate_fail_items']
        self.assertEqual((added['basis'], added['criterion'], added['added_by_recheck']),
                         ('criterion', 'the error message names the argument', True))
        self.assertEqual(self.statuses(state, first['id']), ['open', 'fixed'])
        self.assertEqual(self.statuses(state, added['id']), ['open', 'fixed'])
        self.assertEqual(len(self.rechecks(state)), 1)

    def test_a_new_finding_outside_the_items_does_not_block(self):
        state = self.done_run(*OFF, env=self.recheck_env('observe'))
        self.assertEqual(state['gate_recheck']['observations'], ['a helper could be shorter'])
        self.assertEqual(len(state['finding_ledger']), 1)
        section = rc.review_report.delivery_section(state)
        self.assertIn('a helper could be shorter', section)

    def test_a_reopened_item_with_no_round_left_holds(self):
        env = {**self.recheck_env('open'), 'FAKE_EXEC_WITHDRAW_GATE_ONCE': str(self.root / 'withdrawn')}
        held = self.run_coordinator(*OFF, env=env)
        self.assertIn('HOLD: ' + rc.GATE_SPLIT_REASON, held.stdout, held.stdout + held.stderr)
        state = self.state()
        self.assertEqual((state['exec_rounds'], len(self.rechecks(state))), (3, 1))
        proposal = Path(state['round_limit_hold']['proposal']).read_text(encoding='utf-8')
        self.assertIn('The gate recheck found: sum_ints.py:1 still accepts bool', proposal)
        again = self.run_operator_action('resume', *OFF, env=env)
        self.assertNotIn(DONE, again.stdout, again.stdout + again.stderr)
        self.assertEqual(self.state()['status'], 'HOLD')
        resumed = self.run_operator_action('resume', *OFF, '--add-rounds', '1', env=env)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        self.assertEqual(len(self.rechecks()), 1)
        author = next(turn for turn in self.state()['turns']
                      if turn['sequence'] > state['sequence'] and turn['role'] == 'author')
        for text in ('sum_ints.py:1 still accepts bool', 'Smallest change: reject bool', 'Proof it is fixed:'):
            self.assertIn(text, self.evidence(author))

    def test_no_recheck_outside_a_gate_fail(self):
        state = self.done_run(*OFF)   # a gate PASS
        self.assertEqual((len(gates(state)), state.get('gate_recheck')), (1, None))
        for name, flags, env in (('off', (*OFF, '--gate-recheck', 'off'), FAIL),):
            with self.subTest(name=name):
                self.run_dir = self.root / name
                self.clean()
                state = self.done_run(*flags, env=env)
                self.assertEqual((len(gates(state)), state.get('gate_recheck')), (1, None))
        self.run_dir = self.root / 'rejected'
        self.clean()
        self.done_run(*OFF)
        rejected = self.run_operator_action('reject', *OFF, '--text', 'Recheck integer inputs.')
        self.assertIn(DONE, rejected.stdout, rejected.stdout + rejected.stderr)
        self.assertEqual(self.rechecks(), [])
        co = rc.Coordinator(self.args(*OFF, action='resume'))   # report mode never asks, whatever the config says
        co.state['config'].update(gate_recheck='on', review_report=True)
        self.assertFalse(co._recheck_enabled())

    def test_a_malformed_recheck_answer_is_asked_once_more_then_holds(self):
        for kinds, done in (('missing', True), ('text', True), ('missing,text', False)):
            with self.subTest(kinds=kinds):
                self.run_dir = self.root / ('malformed-' + kinds.replace(',', '-'))
                result = self.run_coordinator(*OFF, env=self.recheck_env(kinds))
                state = self.state()
                self.assertEqual([bool(turn.get('gate_malformed')) for turn in self.rechecks(state)],
                                 [True, False] if done else [True, True])
                if done:
                    self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
                else:
                    self.assertIn('HOLD: malformed gate recheck answer', result.stdout, result.stdout + result.stderr)
                    resumed = self.run_operator_action('resume', *OFF, env=FAIL)
                    self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
                    self.assertEqual(len(self.rechecks()), 3)
                self.clean()

    # --- crashes, stale trees ---------------------------------------------------------------------------------------------
    def stopped_at_recheck(self):
        """A run held by the invocation limit just before the recheck."""
        held = self.run_coordinator(*OFF, '--max-invocations', '7', env=FAIL)
        self.assertIn('HOLD: invocation limit reached', held.stdout, held.stdout + held.stderr)
        state = self.state()
        self.assertEqual((state['next'], state['gate_recheck']['status'], self.rechecks(state)), ('gate', 'pending', []))

    def test_a_changed_tree_is_reviewed_before_the_recheck(self):
        self.stopped_at_recheck()
        with (self.workspace / 'sum_ints.py').open('a') as handle:
            handle.write('# operator edit\n')
        before = self.state()['sequence']
        resumed = self.run_operator_action('resume', *OFF, '--max-invocations', '80', env=FAIL)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        state = self.state()
        after = [(turn['role'], bool(turn.get('gate_recheck'))) for turn in state['turns'] if turn['sequence'] > before]
        self.assertEqual(after, [('reviewer', False), ('gate', True)])

    def test_a_crash_after_the_answer_replays_it(self):
        self.stopped_at_recheck()
        co = rc.Coordinator(self.args(*OFF, '--max-invocations', '80', action='resume'))
        co.state.update(status='ACTIVE')
        with mock.patch.dict(os.environ, self.recheck_env('broken')), \
                mock.patch.object(co, '_apply_recheck', side_effect=RuntimeError('stopped after the answer')):
            self.assertEqual(co.drive(), 'HOLD')
        self.assertEqual(len(self.rechecks()), 1)
        resumed = self.run_operator_action('resume', *OFF, '--max-invocations', '80', env=FAIL)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        state = self.state()
        self.assertEqual((len(self.rechecks(state)), len(state['gate_fail_items']), len(state['finding_ledger'])), (1, 2, 2))

    def test_a_finished_recheck_survives_a_tree_change(self):
        """Scenario matrix, Partial failure and recovery: crash after the answer, then the tree changes | the new tree is
        reviewed, the kept answer is applied once, its obligations stay and no second recheck is dispatched."""
        for kind in ('broken', 'open', 'hold'):
            with self.subTest(kind=kind):
                self.run_dir = self.root / ('kept-' + kind)
                self.stopped_at_recheck()
                co = rc.Coordinator(self.args(*OFF, '--max-invocations', '80', action='resume'))
                co.state.update(status='ACTIVE')
                with mock.patch.dict(os.environ, self.recheck_env(kind)), \
                        mock.patch.object(co, '_apply_recheck', side_effect=RuntimeError('stopped after the answer')):
                    self.assertEqual(co.drive(), 'HOLD')
                [answered] = self.rechecks()
                with (self.workspace / 'sum_ints.py').open('a') as handle:
                    handle.write('# operator edit\n')
                resumed = self.run_operator_action('resume', *OFF, '--max-invocations', '80', env=FAIL)
                self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
                state = self.state()
                [kept] = self.rechecks(state)
                self.assertEqual((kept['sequence'], kept['answer']), (answered['sequence'], answered['answer']))
                after = [turn['role'] for turn in state['turns'] if turn['sequence'] > answered['sequence']]
                self.assertEqual(after, ['reviewer'] if kind == 'hold' else ['reviewer', 'author', 'reviewer'])
                count = 2 if kind == 'broken' else 1
                self.assertEqual((len(state['gate_fail_items']), len(state['finding_ledger'])), (count, count))
                self.assertEqual({row['status'] for row in state['finding_ledger']}, {'fixed'})
                self.clean()

    def test_a_broken_row_with_a_field_that_is_not_text_is_malformed(self):
        """Scenario matrix, Input boundaries: a numeric criterion or object-valued evidence in a broken row | asked once
        more, then HOLD, without an exception."""
        for kinds, done in (('badcriterion', True), ('badevidence', True), ('badcriterion,badevidence', False)):
            with self.subTest(kinds=kinds):
                self.run_dir = self.root / ('typed-' + kinds.replace(',', '-'))
                result = self.run_coordinator(*OFF, env=self.recheck_env(kinds))
                self.assertNotIn('Traceback', result.stdout + result.stderr)
                state = self.state()
                self.assertEqual([bool(turn.get('gate_malformed')) for turn in self.rechecks(state)],
                                 [True, False] if done else [True, True])
                self.assertIn(DONE if done else 'HOLD: malformed gate recheck answer', result.stdout, result.stderr)
                self.clean()

    def test_an_unfinished_recheck_is_started_again(self):
        limited = {**FAIL, 'FAKE_RATE_LIMIT': '1', 'FAKE_RATE_LIMIT_MATCH': 'You are rechecking the items',
                   'FAKE_RATE_LIMIT_ONCE': str(self.root / 'limited')}
        held = self.run_coordinator(*OFF, '--max-rate-limit-wait', '0', env=limited)
        self.assertIn('HOLD:', held.stdout, held.stdout + held.stderr)
        self.assertEqual(self.state()['gate_recheck']['status'], 'pending')
        resumed = self.run_operator_action('resume', *OFF, env=FAIL)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        state = self.state()
        self.assertEqual([bool(turn.get('gate_recheck')) for turn in gates(state)], [False, True, True])

    # --- identity and compatibility ---------------------------------------------------------------------------------------
    def test_the_recheck_is_a_gate_turn_without_reviewer_text(self):
        marker = 'REVIEWER-ONLY-MARKER'
        responses = self.root / 'responses'
        responses.mkdir()
        (responses / 'reviewer-EXEC.json').write_text(json.dumps([{'verified_claims': [
            {'claim': marker, 'file': 'tracked.txt', 'line': 1}]}] * 4))
        state = self.done_run(*OFF, env={**FAIL, 'FAKE_CONVERGE_RESPONSES': str(responses)})
        gate, recheck = gates(state)
        for key in ('vendor', 'model', 'timeout_seconds', 'fresh'):
            self.assertEqual(gate[key], recheck[key], key)
        self.assertEqual(recheck['role'], 'gate')
        prompt = self.evidence(recheck)
        for text in (marker, 'Mandatory gate checks', '(gate FAIL item)'):
            self.assertNotIn(text, prompt)
        self.assertIsNone(re.search(r'\bF\d{3,}\b', prompt))

    def test_a_saved_run_without_the_setting_has_no_recheck(self):
        held = self.run_coordinator(*OFF, '--max-invocations', '5', env=FAIL)
        self.assertIn('HOLD: invocation limit reached', held.stdout, held.stdout + held.stderr)
        state = self.state()
        self.assertEqual(state['config']['gate_recheck'], 'on')
        with self.assertRaisesRegex(ValueError, 'resume configuration differs: gate_recheck'):
            rc.Coordinator(self.args(*OFF, '--gate-recheck', 'off', action='resume'))
        del state['config']['gate_recheck']
        state.pop('role_dispatch_manifest', None)
        (self.run_dir / 'state.json').write_text(json.dumps(state))
        with self.assertRaisesRegex(ValueError, 'resume configuration differs: gate_recheck'):
            rc.Coordinator(self.args(*OFF, '--gate-recheck', 'on', action='resume'))
        resumed = self.run_operator_action('resume', *OFF, '--max-invocations', '80', env=FAIL)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        self.assertEqual((self.rechecks(), self.state().get('gate_recheck')), ([], None))

    # --- what the operator reads -------------------------------------------------------------------------------------------
    def test_every_surface_says_how_each_item_ended(self):
        state = self.done_run(*OFF, env=self.recheck_env('broken'))
        first, added = state['gate_fail_items']
        status = self.run_operator_action('status', *OFF)
        self.assertIn(f"Gate item {first['id']}: fixed in EXEC round 2; recheck confirmed", status.stderr)
        self.assertIn(f"Gate item {added['id']}: fixed in EXEC round 3; added by the recheck", status.stderr)
        log = [json.loads(line) for line in (self.run_dir / 'progress.jsonl').read_text().splitlines()]
        self.assertEqual({row['id'] for row in log if row['kind'] == 'gate-item'}, {first['id'], added['id']})
        section = rc.review_report.delivery_section(state)
        self.assertIn('第 2 轮 EXEC 修复；复查确认', section)
        self.assertIn('FAIL → 全部条目已修复', section)
        self.assertNotIn('- gate：FAIL\n', section)

    # --- missing labels and the plan's format ------------------------------------------------------------------------------
    def test_a_fail_with_a_missing_label_is_used(self):
        answer = {'verdict': 'FAIL', 'fail_items': [{**ITEM, 'context_reachability': 'unsure', 'reachability': 'call it'}],
                  'criteria': [{'criterion': 'rejects bool', 'met': False, 'evidence': 'sum_ints.py:1'}],
                  'verified_claims': [], 'self_run_evidence': []}
        self.assertTrue(rc.gate_fill_labels(answer, scoped=True))
        self.assertEqual(rc.gate_answer_error(answer, scoped=True), '')
        self.assertEqual([item['basis'] for item in answer['fail_items']], ['blocking-class', 'criterion'])
        self.assertEqual(answer['fail_items'][0]['context_reachability'], 'supported')
        empty = {**answer, 'fail_items': [], 'criteria': [{'criterion': 'other', 'met': False, 'evidence': 'x.py:1'}]}
        self.assertEqual(rc.gate_fill_labels(empty), [])
        self.assertEqual(rc.gate_answer_error(empty), 'FAIL with no fail_items')

    def test_a_missing_label_is_filled_in_both_item_arrays(self):
        """Scenario matrix, Input boundaries: a scoped FAIL entry with an empty or unknown label, in fail_items or
        advisory_items | used as supported; explicit theoretical stays advisory; other faults are still refused."""
        real = {**ITEM, 'context_reachability': 'supported', 'reachability': 'call it'}
        for key in ('fail_items', 'advisory_items'):
            for label in ('', 'unsure', None, 'theoretical'):
                with self.subTest(key=key, label=label):
                    item = {**real, 'context_reachability': label}
                    if label is None:
                        del item['context_reachability']
                    answer = {'verdict': 'FAIL', 'fail_items': [], 'advisory_items': [], 'criteria': [],
                              'verified_claims': [], 'self_run_evidence': []}
                    answer[key] = [item]
                    rc.gate_fill_labels(answer, scoped=True)
                    self.assertEqual(rc.gate_answer_error(answer, scoped=True), '')
                    [(row, reason)] = rc.gate_items(answer, scoped=True)
                    wanted = 'theoretical' if label == 'theoretical' else 'supported'
                    self.assertEqual((row['context_reachability'], reason),
                                     (wanted, rc.THEORETICAL_ADVISORY if label == 'theoretical' else ''))
            for fault in ({'reachability': ''}, {'evidence': ''}, {'blocking_class': 'style'}):
                with self.subTest(key=key, fault=fault):
                    answer = {'verdict': 'FAIL', 'fail_items': [dict(real)], 'advisory_items': [], 'criteria': [],
                              'verified_claims': [], 'self_run_evidence': []}
                    answer[key] = [*answer[key], {**real, 'context_reachability': '', **fault}]
                    rc.gate_fill_labels(answer, scoped=True)
                    self.assertNotEqual(rc.gate_answer_error(answer, scoped=True), '')

    def test_the_gate_prompt_does_not_fail_on_matrix_format(self):
        template = rc.DEFAULT_GATE_PROMPT.read_text(encoding='utf-8')
        self.assertNotIn('FAIL if\na non-trivial work item has no matrix', template)
        for text in (template, rc.GATE_MATRIX_FORMAT_RULE):
            flat = ' '.join(text.split())
            self.assertIn('advisory item at most', flat)
            self.assertIn('context_reachability "theoretical"', flat)
            self.assertIn('stays a fail item', flat.lower())
        # a scoped FAIL with one real item and a format advisory written as asked has one mandatory item
        real = {**ITEM, 'context_reachability': 'supported', 'reachability': 'call it'}
        noted = {**ITEM, 'basis': 'criterion', 'criterion': 'the plan has a matrix', 'blocking_class': '',
                 'context_reachability': 'theoretical', 'reachability': ''}
        answer = {'verdict': 'FAIL', 'fail_items': [dict(real)], 'advisory_items': [dict(noted)], 'criteria': [],
                  'verified_claims': [], 'self_run_evidence': []}
        self.assertEqual(rc.gate_fill_labels(answer, scoped=True), [])
        self.assertEqual(rc.gate_answer_error(answer, scoped=True), '')
        self.assertEqual([item['basis'] for item, reason in rc.gate_items(answer, scoped=True) if not reason],
                         ['blocking-class'])


    # --- the configured test before the review of a repair --------------------------------------------------------------
    def prepare(self, *failing_calls):
        """A configured test in the workspace that counts its runs beside it and fails the listed ones."""
        (self.workspace / 'test_check.py').write_text(HOST_CHECK)
        rc.subprocess.run(['git', 'add', 'test_check.py'], cwd=self.workspace, check=True)
        rc.subprocess.run(['git', 'commit', '-qm', 'check'], cwd=self.workspace, check=True)
        (self.root / 'failing.json').write_text(json.dumps(failing_calls))

    def calls(self):
        log = self.root / 'calls.log'
        return len(log.read_text().splitlines()) if log.exists() else 0

    def test_the_host_runs_before_the_review_of_a_repair(self):
        self.prepare()
        state = self.done_run(*OFF, env={**FAIL, 'FAKE_MISSING_OBSERVED': '1'})
        [gate] = [turn for turn in gates(state) if not turn.get('gate_recheck')]
        repair = next(turn for turn in state['turns'] if turn['sequence'] > gate['sequence'] and turn['role'] == 'reviewer')
        self.assertIn('The configured test passed on this tree', self.evidence(repair))
        self.assertIn('coordinator_test_evidence', repair)

    def test_a_failed_host_run_before_the_repair_review_goes_to_the_author(self):
        self.prepare(1)
        state = self.done_run(*OFF, env={**FAIL, 'FAKE_AUTHOR_UNIQUE_TREE': '1'})
        gate = gates(state)[0]
        after = [turn['role'] for turn in state['turns'] if turn['sequence'] > gate['sequence']]
        self.assertEqual(after[:3], ['author', 'author', 'reviewer'])
        self.assertEqual({r['status'] for r in state['finding_ledger'] if r['source'] == 'test-failure'}, {'fixed'})

    def test_a_failed_host_run_in_the_last_round_is_routed_after_the_review(self):
        self.prepare(2)
        env = {**FAIL, 'FAKE_EXEC_WITHDRAW_GATE_ONCE': str(self.root / 'withdrawn'), 'FAKE_AUTHOR_UNIQUE_TREE': '1'}
        state = self.done_run(*OFF, env=env)
        [item] = state['gate_fail_items']
        [added] = [row for row in state['round_extensions'] if row.get('by') == 'coordinator']
        failure = next(r for r in state['finding_ledger'] if r['source'] == 'test-failure')
        fixed = next(h['round'] for r in state['finding_ledger'] if r['id'] == item['id']
                     for h in r['status_history'] if h['status'] == 'fixed')
        self.assertEqual(fixed, failure['origin_round'])   # the review closed the item and the same verdict got the failure
        self.assertEqual(failure['status'], 'fixed')


class LegacyGateResumeTests(unittest.TestCase):
    """R1 F1: states v3.8.6 saved around a gate FAIL resume into the gate-once contract without losing a blocker."""
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in twl._HELPERS})
    RELEASE = 'aa9eca6'   # v3.8.6, the release before WI-GATE1
    released = None
    command = v319.HoldExitTests.command
    released_launcher = v319.HoldExitTests.released_launcher

    @classmethod
    def setUpClass(cls):
        try:
            cls.released_source = rc.subprocess.check_output(
                ['git', 'show', cls.RELEASE + ':paired_session/coordinator.py'], cwd=twl.trc.MODULE_PATH.parent,
                text=True, stderr=rc.subprocess.PIPE)
        except rc.subprocess.CalledProcessError:
            cls.released_source = None

    def state(self):
        return json.loads((self.run_dir / 'state.json').read_text())

    def write_state(self, state):
        (self.run_dir / 'state.json').write_text(json.dumps(state))

    def clean(self):
        GateOnceTests.clean(self)

    def assert_repaired_without_a_gate(self, held_at, rows_before):
        state = self.state()
        after = [(t['role'], t['phase']) for t in state['turns'] if t['sequence'] > held_at]
        self.assertEqual(after[0], ('author', 'EXEC'), after)
        self.assertNotIn(('gate', 'EXEC'), after)
        rows = [r for r in state['finding_ledger'] if r['source'] == 'adversarial-gate' and r['severity'].lower() == 'high']
        self.assertEqual(len(rows), 1)
        if rows_before:
            self.assertEqual(rows[0]['id'], rows_before[0]['id'])   # the existing ledger id is reused
        [item] = state['gate_fail_items']
        self.assertEqual((item['id'], item['basis']), (rows[0]['id'], 'legacy'))
        self.assertEqual(rows[0]['status'], 'fixed')
        author = next(t for t in state['turns'] if t['sequence'] > held_at)
        prompt = (self.run_dir / 'evidence' / f"{author['sequence']:03d}-exec-author.prompt.txt").read_text()
        self.assertIn(rows[0]['id'], prompt)
        return state

    def test_a_v386_gate_round_limit_hold_resumes_into_the_repair(self):
        launcher = self.released_launcher()
        for mode in (OFF, ON):
            for add in (False, True):
                with self.subTest(mode=mode[1], add_rounds=add):
                    self.run_dir, self.released = self.root / f'v386-limit-{mode[1]}-{add}', launcher
                    env = {'FAKE_GATE_BLOCK_ONCE': str(self.run_dir) + '.blocked'}
                    held = self.run_coordinator(*mode, '--max-exec-rounds', '1', env=env)
                    self.assertIn('HOLD: EXEC round limit reached after adversarial gate', held.stdout, held.stdout + held.stderr)
                    saved, self.released = self.state(), None
                    rows = [r for r in saved['finding_ledger'] if r['source'] == 'adversarial-gate']
                    extra = ('--add-rounds', '1') if add else ()
                    resumed = self.run_operator_action('resume', *mode, '--max-exec-rounds', '1', *extra, env=env)
                    self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
                    state = self.assert_repaired_without_a_gate(saved['sequence'], rows)
                    self.assertIn('gate_fail_round', state)   # S3 R2 F5: resume rebuilds the saved FAIL's baseline either way
                    self.clean()

    def test_a_v386_gate_receipt_saved_before_its_findings_were_recorded_is_not_lost(self):
        launcher = self.released_launcher()
        for mode, cap in ((OFF, '5'), (ON, '6')):   # held at the cap right after the gate turn
            with self.subTest(mode=mode[1]):
                self.run_dir, self.released = self.root / ('v386-receipt-' + mode[1]), launcher
                env = {'FAKE_GATE_BLOCK_ONCE': str(self.run_dir) + '.blocked'}
                held = self.run_coordinator(*mode, '--max-invocations', cap, env=env)
                self.assertIn('HOLD: invocation limit reached', held.stdout, held.stdout + held.stderr)
                state, self.released = self.state(), None
                self.assertEqual(state['turns'][-1]['answer']['verdict'], 'needs-attention')
                # as if v3.8.6 stopped after saving the gate receipt, before recording its findings
                state['finding_ledger'] = [r for r in state['finding_ledger'] if r['source'] != 'adversarial-gate']
                state.update(next='gate', delivered_review='', gate_ran=False)
                self.write_state(state)
                resumed = self.run_operator_action('resume', *mode, '--max-invocations', '80', env=env)
                self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
                self.assert_repaired_without_a_gate(state['sequence'], [])
                self.clean()

    def second_verdict_fixture(self, name):
        """v3.8.6 stopped right after a second gate verdict (after a rejection), before its findings were recorded."""
        self.run_dir, self.released = self.root / name, self.released_launcher()
        done = self.run_coordinator(*OFF, env={'FAKE_GATE_BLOCK_ONCE': str(self.run_dir) + '.blocked'})
        self.assertIn(DONE, done.stdout, done.stdout + done.stderr)
        saved = self.state()
        saved['config']['max_invocations'] = cap = saved['invocations_used'] + 3   # stop right after the next gate turn
        self.write_state(saved)
        held = self.run_operator_action('reject', *OFF, '--max-invocations', str(cap), '--text', 'Recheck bool input.',
                                        env={'FAKE_GATE_BLOCK': '1', 'FAKE_AUTHOR_WRITE_NEW_REJECTION_TREE': '1'})
        self.assertIn('HOLD: invocation limit reached', held.stdout, held.stdout + held.stderr)
        state, self.released = self.state(), None
        first, second = [t for t in state['turns'] if t['role'] == 'gate' and t['answer']['verdict'] == 'needs-attention']
        self.assertEqual(state['turns'][-1]['sequence'], second['sequence'])
        state['finding_ledger'] = [r for r in state['finding_ledger'] if r.get('origin_round') != second['sequence']]
        state.update(next='gate', delivered_review='', gate_ran=False)
        self.write_state(state)
        return state, second

    def test_every_saved_v386_gate_verdict_is_imported_and_an_undelivered_one_is_repaired(self):
        # R2 F1: a second verdict (after a rejection) saved before its findings were recorded is not lost
        state, second = self.second_verdict_fixture('v386-second')
        before = {r['id'] for r in state['finding_ledger'] if r['source'] == 'adversarial-gate'}
        resumed = self.run_operator_action('resume', *OFF, '--max-invocations', '80', env={'FAKE_AUTHOR_WRITE_NEW_TREE': '1'})
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        after = self.state()
        turns = [(t['role'], t['phase']) for t in after['turns'] if t['sequence'] > state['sequence']]
        self.assertEqual(turns[0], ('author', 'EXEC'))
        self.assertNotIn(('gate', 'EXEC'), turns)
        items = {item['id']: item['sequence'] for item in after['gate_fail_items']}
        self.assertTrue(before <= set(items))   # the first verdict's rows keep their ids
        [new] = [i for i, seq in items.items() if seq == second['sequence'] and i not in before]
        self.assertEqual(next(r for r in after['finding_ledger'] if r['id'] == new)['status'], 'fixed')

    def test_to_author_refuses_an_unrouted_second_v386_gate_verdict(self):   # V319 review R2 #4
        state, _ = self.second_verdict_fixture('v386-second-to-author')
        state['config']['max_invocations'] = 80   # a note needs an invocation left for the author turn
        self.write_state(state)
        noted = self.run_operator_action('note', *OFF, '--max-invocations', '80', '--text', 'Keep the TypeError message.')
        self.assertEqual(noted.returncode, 0, noted.stdout + noted.stderr)
        saved = (self.run_dir / 'state.json').read_bytes()
        refused = self.run_operator_action('resume', *OFF, '--max-invocations', '80', '--to-author')
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn('REFUSED: a recorded role result is still pending; plain resume settles it first', refused.stdout)
        self.assertEqual((self.run_dir / 'state.json').read_bytes(), saved)

    def test_a_v386_report_gate_verdict_saved_before_routing_goes_to_polish_q(self):
        # R2 F10: a saved report-mode verdict takes the report transition (POLISH-Q), never FINISH or an author turn
        launcher = self.released_launcher()
        flags = ('--review-only', '--review-report', '--lifecycle-mode', 'on')
        for blocking in (False, True):
            with self.subTest(blocking=blocking):
                self.run_dir, self.released = self.root / f'v386-report-{blocking}', launcher
                (self.workspace / 'sum_ints.py').write_text('def sum_ints(values):\n    return sum(values)\n')
                env = {'FAKE_GATE_BLOCK': '1'} if blocking else {}
                held = self.run_coordinator(*flags, '--max-invocations', '3', env=env)
                self.assertIn('HOLD: POLISH-Q needs at least', held.stdout, held.stdout + held.stderr)   # stopped after the gate
                state, self.released = self.state(), None
                self.assertEqual(state['turns'][-1]['role'], 'gate')
                # as if v3.8.6 stopped right after saving the gate receipt, before its report transition
                state['finding_ledger'] = [r for r in state['finding_ledger'] if r['source'] != 'adversarial-gate']
                state.update(next='gate', gate_ran=False)
                state.get('report_progress', {}).pop('gate', None)
                state['lifecycle'].update(stage='EXEC', candidate_oid=None)
                self.write_state(state)
                resumed = self.run_operator_action('resume', *flags, '--max-invocations', '80', env=env)
                self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
                after = self.state()
                self.assertEqual((after['status'], after['lifecycle']['stage']), ('REPORTED', 'REPORTED'))
                self.assertFalse([t for t in after['turns'] if t['role'] == 'author'])
                self.assertEqual(len([t for t in after['turns'] if t['role'] == 'gate']), 1)
                if blocking:   # the saved blocker is reported, not lost
                    self.assertTrue([r for r in after['finding_ledger'] if r['source'] == 'adversarial-gate'])
                self.clean()



class WriterReplayGateOnceTests(unittest.TestCase):
    locals().update({name: getattr(d09.D09C1b2Tests, name) for name in (*twl._HELPERS, 'setUp', 'git', 'state', 'change', 'drive')})

    def test_a_writer_replay_is_reviewed_by_the_reviewer_and_shadow_without_a_gate(self):
        self.change()
        co, status = self.drive(extra=('--gate-recheck', 'off'), FAKE_WRITER_WRITE='simplifier',
                               FAKE_WRITER_FILE='writer_note.py', **FAIL)
        self.assertEqual(status, 'DONE', co.state.get('hold_reason'))
        state = self.state()
        self.assertEqual(len(gates(state)), 1)
        writer = state['lifecycle']['quality_writers']['simplifier']
        self.assertEqual(writer['state'], 'wrote')
        replay = [(t['role'], t['phase']) for t in state['turns'] if t['sequence'] > writer['sequence']]
        for step in (('reviewer', 'EXEC'), ('shadow', 'EXEC')):
            self.assertIn(step, replay)
        self.assertNotIn(('gate', 'EXEC'), replay)


if __name__ == '__main__':
    unittest.main()

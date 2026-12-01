"""V317-P: prompt inclusion and disposition guidance, with fake CLIs only."""
from pathlib import Path
import unittest
from unittest import mock

from paired_session import test_review_report_b1 as b1
from paired_session import test_real_coordinator as trc
from paired_session import worktree_lifecycle as wl
from paired_session.fake_cli import FAKE_SCENARIO_MATRIX
from paired_session.legacy_policy_fixture import saved_legacy_policy
from paired_session.lifecycle_test_helpers import use_lifecycle_on

rc = trc.rc
THRESHOLD = ('Report a new finding only when you would ask the author to change the work for a concrete failure '
             'or material waste in normal supported use; there is no target finding count, and full_review: [] is a normal answer.')
SEVERE_HARM = ('Rare but realistically reachable credential exposure, authorization bypass, irreversible data loss, '
               'destructive action, or comparable harm remains blocking.')


class PromptTests(unittest.TestCase):
    locals().update({name: getattr(trc.RealCoordinatorTests, name) for name in b1.HELPERS})

    def coordinator(self, *flags):
        return rc.Coordinator(rc.parser().parse_args(self.command(*flags)[2:]))

    def rows(self, co):
        for index, (source, severity, security) in enumerate((
                ('persistent-reviewer', 'MINOR', False), ('persistent-reviewer', 'MAJOR', False),
                ('adversarial-gate', 'LOW', False), ('adversarial-gate', 'HIGH', False),
                ('fresh-shadow', 'LOW', True))):
            co.record_findings(source, 'EXEC', index + 1, [
                {'severity': severity, 'security': security, 'file': 'tracked.txt', 'summary': 'issue ' + str(index)}])
        return co.open_findings()

    def test_built_prompts_and_fake_ledger_parser_on_every_route(self):
        use_lifecycle_on(self, self)
        (self.workspace / 'tracked.txt').write_text('changed\n')
        for name, flags in (
                ('full', ('--lifecycle-mode', 'on')),
                ('off', ('--lifecycle-mode', 'off')),
                ('review-only', ('--review-only', '--lifecycle-mode', 'on')),
                ('report', b1.FLAGS + ('--no-test-command',))):
            with self.subTest(route=name):
                self.run_dir = self.root / name
                legacy_gate = Path(__file__).with_name('testdata') / 'gate-prompt-v3.21.0.txt'
                with saved_legacy_policy(rc):
                    co = self.coordinator(*flags, '--gate-prompt', str(legacy_gate))
                rows = self.rows(co)
                self.assertEqual({row['id'] for row in co.blocking_open_findings()},
                                 {rows[1]['id'], rows[3]['id']})   # v3.8.1: a LOW security-tagged row is advisory
                (co.context / 'plan.md').write_text('# Plan\nReview supported behavior.\n')
                snap = rc.git_snapshot(self.workspace)[0]
                for phase in ('PLAN', 'EXEC'):
                    co.state['phase'] = phase
                    prompt = co._review_prompt('reviewer', snap)
                    self.assertIn(THRESHOLD, prompt)
                    self.assertIn(SEVERE_HARM.replace('remains blocking.', 'is still reported.'), prompt)
                    for sentence in (
                            'A still_open disposition records that a finding is unresolved and does not by itself require REVISE.',
                            # WI-GATE1 S3: the blocking threshold adds the category and reachability
                            'Blocking rows: severity CRITICAL, MAJOR or SECURITY from any source, and source=adversarial-gate with CRITICAL or HIGH, '
                            'with a blocking category (correctness, data-loss, security, money); a row listed without a category keeps its severity.',
                            'Every other row (MINOR or LOW, security-tagged or not; category other; adversarial-gate MEDIUM or LOW) is advisory; you may APPROVE while such rows stay open.',
                            "Do not raise another role's advisory row to a blocker only because it is still open.",
                            'Keep giving every listed row its disposition.',
                            'An advisory row that you would not report under the rule above (no concrete failure or material waste in normal supported use) may be withdrawn with evidence.',
                            'Close a blocking row only as fixed, or withdraw it with evidence that the finding itself is wrong.',
                            rc.APPROVE_CONVERSION_NOTE, rc.REVIEW_SEVERITY_GUIDANCE):
                        self.assertIn(sentence, prompt)
                    for row in rows:
                        self.assertIn(f"- {row['id']}: [source={row['source']}; severity={row['severity']}" +
                                      ('; security-tagged' if row['security'] else '') + f"] {row['summary']}", prompt)
                shadow = co._review_prompt('shadow', snap)
                self.assertIn(THRESHOLD, shadow)
                self.assertIn(SEVERE_HARM.replace('remains blocking.', 'is still reported.'), shadow)
                self.assertNotIn('prior_findings', shadow)
                gate = co._gate_prompt(snap)
                normalized = ' '.join(gate.split())
                self.assertIn('You are an adversarial reviewer with a skepticism-by-default stance.', gate)
                # WI-GATE1: the gate's acceptance contract replaced the finding rubric
                self.assertIn('Verdict: FAIL when an acceptance criterion is not met, or when the change has a blocking-class '
                              'defect (correctness, data-loss, security, money) even if no written criterion covers it.', normalized)
                self.assertIn('Do not report non-blocking observations, style or optional improvements.', normalized)
                self.assertIn('a contrived worst case that needs deliberate misuse is not a blocking-class defect.', normalized)
                co.materialize_review_context()
                co.assert_fresh_prompt('shadow', shadow)
                co.assert_fresh_prompt('gate', gate)
                # Exercise the actual fake CLI's ledger block and ID parser, not a copy of it.
                result = co.invoke('reviewer', 'EXEC', prompt, rc.review_schema())
                self.assertEqual([r['id'] for r in result['answer']['prior_findings']], [r['id'] for r in rows])

    def test_approve_allows_advisory_still_open_but_gate_high_triggers_rf5(self):
        for phase, high in (('PLAN', False), ('EXEC', False), ('EXEC', True)):
            with self.subTest(phase=phase, gate_high=high):
                self.run_dir = self.root / (phase.lower() + ('-high' if high else '-advisory'))
                co = self.coordinator('--lifecycle-mode', 'off', '--shadow', 'off')
                (co.context / 'plan.md').write_text('# Plan\nReview supported behavior.\n' + FAKE_SCENARIO_MATRIX)
                co.record_findings('persistent-reviewer', phase, 1, [
                    {'severity': 'MINOR', 'file': 'tracked.txt', 'summary': 'advisory', 'failure_scenario': 'material waste'}])
                if phase == 'EXEC':
                    co.record_findings('adversarial-gate', phase, 2, [
                        {'severity': 'LOW', 'file': 'tracked.txt', 'summary': 'gate advisory'}])
                if high:
                    co.record_findings('adversarial-gate', phase, 3, [
                        {'severity': 'HIGH', 'file': 'tracked.txt', 'summary': 'gate blocker', 'failure_scenario': 'breaks behavior'}])
                ids = [row['id'] for row in co.open_findings()]
                snap, command, sequence = rc.git_snapshot(self.workspace)[0], co.args.test_command, 4
                answer = {'status': 'APPROVE', 'reviewed_snapshot': snap, 'full_review': [],
                          'verified_claims': [{'claim': 'inspected supported behavior', 'file': 'tracked.txt', 'line': 1}],
                          'prior_findings': [{'id': finding_id, 'disposition': 'still_open', 'evidence': 'unresolved'}
                                             for finding_id in ids],
                          'self_run_evidence': [{'command': command}],
                          'observed_commands': [{'command': command, 'exit_code': 0, 'error': False,
                                                 'output': 'Ran 1 test successfully'}]}
                co.state.update(phase=phase, next='reviewer', plan_rounds=1, exec_rounds=1,
                                sequence=sequence, pending_reviewer_result_sequence=sequence)
                co.state['turns'].append({'sequence': sequence, 'role': 'reviewer', 'phase': phase,
                                          'answer': answer, 'snapshot_before': snap, 'open_finding_ids': ids})
                co.save()
                with mock.patch.object(co, 'invoke', side_effect=AssertionError('unexpected CLI dispatch')):
                    co.reviewer_turn()
                verdict = co.state['review_verdicts'][-1]
                self.assertEqual(verdict['reviewer_raw_verdict'], 'APPROVE')
                self.assertEqual(verdict['effective_verdict'], 'REVISE' if high else 'APPROVE')
                self.assertEqual(co.state['status'], 'ACTIVE')
                self.assertEqual(co.state['phase'], 'EXEC')
                self.assertEqual(co.state['next'], 'author' if phase == 'PLAN' or high else 'gate')
                self.assertEqual([row['id'] for row in co.open_findings()], ids)
                if high:
                    self.assertIn(ids[-1], co.state['approve_refusals'][-1]['reason'])
                else:
                    self.assertFalse(co.state.get('approve_refusals'))

    def test_built_specialist_and_security_prompts_show_owned_severity(self):
        use_lifecycle_on(self, self)
        co = self.coordinator('--lifecycle-mode', 'on')
        snap = rc.git_snapshot(self.workspace)[0]
        for source, severity in (('specialist:code-reviewer', 'MAJOR'), ('security-reviewer', 'LOW')):
            co.record_findings(source, 'EXEC', 1, [{'severity': severity, 'file': 'tracked.txt', 'summary': 'owned'}])
            row = co.open_findings()[-1]
            with mock.patch.object(co, 'invoke', side_effect=RuntimeError('captured')) as invoke:
                with self.assertRaisesRegex(RuntimeError, 'captured'):
                    if source == 'security-reviewer':
                        co._security_review_turn(snap, 'security-request')
                    else:
                        co._specialist_turn('code-reviewer', ['tracked.txt'], snap)
            self.assertIn(f"- {row['id']}: [severity={severity}] owned\n", invoke.call_args.args[2])

    def test_empty_ledger_keeps_disposition_guidance(self):
        co = self.coordinator()
        prompt = co.open_findings_prompt()
        self.assertIn('Return an empty prior_findings array.', prompt)
        self.assertIn('does not by itself require REVISE', prompt)

    def test_owned_rows_have_severity_and_withdrawal_ownership_is_unchanged(self):
        use_lifecycle_on(self, self)
        co = self.coordinator('--lifecycle-mode', 'off')
        for source in ('specialist:code-reviewer', 'security-reviewer'):
            co.record_findings(source, 'EXEC', 1, [{'severity': 'MINOR', 'file': 'tracked.txt', 'summary': 'owned'}])
            row = co.open_findings()[-1]
            expected = f"- {row['id']}: [severity=MINOR] owned\n"
            self.assertIn(expected, wl.owned_ledger([row]))
            self.assertIn(expected, wl.specialist_prompt('code-reviewer', 'Instructions', None, [row], 'Protocol'))
            with self.assertRaisesRegex(RuntimeError, 'requires its owning specialist'):
                co.apply_dispositions([{'id': row['id'], 'disposition': 'withdrawn', 'evidence': 'not material'}],
                                      2, expected_ids=[row['id']])
            self.assertEqual(co.apply_dispositions(
                [{'id': row['id'], 'disposition': 'withdrawn', 'evidence': 'not material'}],
                2, expected_ids=[row['id']], owner_role=source), [])


if __name__ == '__main__':
    unittest.main()

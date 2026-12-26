"""V317: PLAN prior-only advisory REVISE takes the final-round exit."""
import json
import unittest
from unittest.mock import patch

from paired_session import test_worktree_lifecycle as twl
from paired_session.fake_cli import FAKE_SCENARIO_MATRIX

rc = twl.rc


class PlanStillOpenTests(unittest.TestCase):
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in (*twl._HELPERS, 'setUp')})

    def review(self, severity='MINOR', rounds=3, rows=True):
        flags = ('--auto-split-rounds', 'false') if not rows or severity == 'MAJOR' else ()
        co = self.coordinator(*flags, '--lifecycle-mode', 'off', '--shadow', 'off', '--adversarial-gate', 'off')
        self.assertEqual(co.args.max_plan_rounds, 3)
        (co.context / 'plan.md').write_text('Implement the helper and run unittest.\n' + FAKE_SCENARIO_MATRIX)
        findings = co.record_findings('persistent-reviewer', 'PLAN', 1, [
            {'severity': severity, 'file': 'plan.md', 'summary': 'plan advisory', 'failure_scenario': 'detail missing'}]) if rows else []
        sequence = co.state['sequence'] + 1
        snapshot = rc.git_snapshot(co.workspace)[0]
        # PLAN deliberately has no observed test, self-run evidence or reviewed-snapshot precondition.
        answer = {'status': 'REVISE', 'full_review': [], 'verified_claims': [], 'self_run_evidence': [],
                  'observed_commands': [], 'reviewed_snapshot': '0' * 40,
                  'prior_findings': [{'id': row['id'], 'disposition': 'still_open', 'evidence': 'not addressed'}
                                     for row in findings]}
        co.state.update(phase='PLAN', next='reviewer', plan_rounds=rounds, sequence=sequence,
                        pending_reviewer_result_sequence=sequence)
        co.state['turns'].append({'sequence': sequence, 'role': 'reviewer', 'phase': 'PLAN', 'answer': answer,
                                  'snapshot_before': snapshot, 'open_finding_ids': [row['id'] for row in findings]})
        co.save()
        co.reviewer_turn()
        return co.state

    def test_at_the_plan_limit_advances_to_exec_with_open_advisory(self):
        state = self.review()
        self.assertEqual((state['status'], state['phase'], state['next']), ('ACTIVE', 'EXEC', 'author'))
        self.assertEqual(state['review_verdicts'][-1]['effective_verdict'], 'APPROVE_WITH_ADVISORY')
        [row] = state['finding_ledger']
        self.assertEqual((row['status'], row.get('advisory')), ('open', True))
        self.assertIn(row['id'], state['delivered_review'])

    def test_fake_cli_run_continues_into_exec_with_the_row_open_and_advisory(self):
        done = self.run_coordinator('--lifecycle-mode', 'off', '--shadow', 'off', '--adversarial-gate', 'off',
                                    '--max-exec-rounds', '1', env={'FAKE_PLAN_MINOR_REVISE': '1',
                                    'FAKE_PLAN_STILL_OPEN': '1', 'FAKE_EXEC_STILL_OPEN': 'plan advisory'})
        self.assertIn(twl.DONE, done.stdout, done.stdout + done.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual(state['plan_rounds'], 1)   # WI-GATE1 S3: the first advisory-only REVISE is the approval
        self.assertEqual([(r['reviewer_raw_verdict'], r['effective_verdict']) for r in state['review_verdicts']
                          if r['phase'] == 'PLAN'], [('REVISE', 'APPROVE_WITH_ADVISORY')])
        [row] = state['finding_ledger']
        self.assertEqual((row['phase'], row['status'], row.get('advisory')), ('PLAN', 'open', True))
        [author] = [t for t in state['turns'] if t['role'] == 'author' and t['phase'] == 'EXEC']
        prompt = (self.run_dir / 'evidence' / ('%03d-exec-author.prompt.txt' % author['sequence'])).read_text()
        self.assertIn(row['id'], prompt)
        self.assertIn('"status": "ADVISORY"', prompt)
        self.assertIn('These findings are explicitly non-blocking.', prompt)

    def test_one_round_left_also_advances_to_exec(self):   # WI-GATE1 S3: no advisory repair round, whatever the round
        state = self.review(rounds=2)
        self.assertEqual((state['status'], state['phase'], state['next']), ('ACTIVE', 'EXEC', 'author'))
        self.assertEqual(state['review_verdicts'][-1]['effective_verdict'], 'APPROVE_WITH_ADVISORY')
        self.assertTrue(state['finding_ledger'][0].get('advisory'))

    def test_major_still_open_at_the_limit_holds(self):
        state = self.review(severity='MAJOR')
        self.assertEqual((state['status'], state['hold_reason']), ('HOLD', 'PLAN round limit reached'))
        self.assertEqual(state['review_verdicts'][-1]['effective_verdict'], 'REVISE')
        self.assertFalse(state['finding_ledger'][0].get('advisory'))

    def test_no_prior_row_still_open_keeps_the_limit_hold(self):
        state = self.review(rows=False)
        self.assertEqual((state['status'], state['hold_reason']), ('HOLD', 'PLAN round limit reached'))


if __name__ == '__main__':
    unittest.main()

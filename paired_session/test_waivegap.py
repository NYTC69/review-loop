"""WI-WAIVEGAP: the operator test waiver at the stops that have no test-failure row: an EXEC approval without an observed
passing run, a test-evidence HOLD with no open row, and a DOCS review without one."""
import copy
import json
import os
import unittest
from unittest.mock import patch

from paired_session import test_tewithdraw as tew
from paired_session import test_v324_test as approvals
from paired_session import test_worktree_lifecycle as twl

rc, DONE, REASON, NOTICE, FAILING, ROLES = tew.rc, tew.DONE, tew.REASON, tew.NOTICE, tew.FAILING, tew.ROLES
NO_RUN = {'FAKE_REVIEW_NO_TEST_EVENT': '1'}
OMITTING_VENDOR = tew.opq.QUEUED_VENDOR   # its test double can leave the configured test unrun
OFF = ('--lifecycle-mode', 'off', *ROLES)
ON = ('--lifecycle-mode', 'on', '--max-invocations', '60', *ROLES)
DOCS = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md'}
NO_ROW = 'configured-test waiver, no ledger row'


def shortfall(role):
    return f'{role} EXEC approval lacks an observed successful configured test command'


class GapTests(unittest.TestCase):
    """The route through the command line."""
    host_tests = 'off'   # these pin the stop of a run without a host test run
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in twl._HELPERS})
    state, prompt, action, accepted_report, summaries = (getattr(tew.WaiverCliTests, name) for name in (
        'state', 'prompt', 'action', 'accepted_report', 'summaries'))

    def assert_stop(self, result, start):
        self.assertIn('HOLD: ' + start, result.stdout, result.stdout + result.stderr)
        reason = self.state()['hold_reason']
        self.assertIn('attach-verification', reason)
        self.assertIn(rc.TEST_WAIVER_OPTION, reason)
        self.assertEqual(reason.count(rc.TEST_WAIVER_OPTION), 1)

    def waive(self, *flags):
        """Both steps without --finding: no model turn, no ledger change, the exact tree and command."""
        before, tree = self.state(), rc.git_snapshot(self.workspace)[0]
        named = (*flags, '--reason', REASON)
        issued = self.action('withdraw-findings', *named, '--intent-only')
        self.assertEqual(issued.returncode, 0, issued.stdout + issued.stderr)
        done = self.action('withdraw-findings', *named, '--expect', json.loads(issued.stdout)['digest'])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        after = self.state()
        ruling = after['operator_rulings'][-1]
        self.assertEqual((ruling['finding_ids'], ruling['test_waiver']),
                         ([], {'tree_sha256': tree, 'test_command': before['config']['test_command']}))
        for key in ('turns', 'finding_ledger', 'hold_reason', 'status', 'sequence'):
            self.assertEqual(after.get(key), before.get(key), key)
        self.assertIn(f"WITHDRAWN {ruling['id']}: {NO_ROW} (evidence: ", done.stdout)
        return ruling, done

    def resume_to_done(self, *flags, env):
        count = len(self.state()['turns'])
        resumed = self.action('resume', *flags, env=env)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        return self.state()['turns'][count:]

    def test_exec_reviewer_never_ran_test(self):
        held = self.run_coordinator(*OFF, env=NO_RUN)
        self.assert_stop(held, shortfall('reviewer'))
        ruling, done = self.waive(*OFF)
        tree = rc.git_snapshot(self.workspace)[0]
        unverified = (f"Test waiver {ruling['id']}: the configured test is unverified on tree {tree[:12]} by operator "
                      'decision: python3 -m unittest')
        following = 'NEXT: plain resume reviews the same tree again; no host test run is needed while the workspace is unchanged'
        self.assertEqual(done.stdout.splitlines()[-3:-1], [unverified, following])
        self.assertEqual(self.summaries(*OFF), [unverified, following])
        turns = self.resume_to_done(*OFF, env=NO_RUN)
        self.assertEqual([turn['role'] for turn in turns], ['reviewer', 'shadow', 'gate'])
        for turn in turns:
            self.assertEqual(turn['operator_test_waiver'], ruling['id'])
            text = self.prompt(turn)
            self.assertIn(NOTICE, text)
            self.assertIn(REASON, text)
            self.assertNotIn(f"{ruling['id']}: :", text)
        self.assertIn(f"- {ruling['id']}: {NO_ROW}: {REASON}", self.prompt(turns[0]))
        self.assertNotIn('No disposition is due', self.prompt(turns[0]))
        self.assertEqual(self.summaries(*OFF), [unverified])
        self.assertIn(f"- {ruling['id']}: {NO_ROW}: {REASON}", (self.run_dir / 'open-findings.md').read_text())
        report = self.accepted_report(*OFF)
        self.assertIn(f"- {ruling['id']} (operator): （无台账条目，仅免除配置测试）: {REASON}", report)
        self.assertIn('该树上的配置测试未经验证；该树就是最终批准的树', report)

    def test_fresh_role_only_failure(self):
        for role in ('shadow', 'gate'):
            with self.subTest(role=role):
                rc.subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
                self.run_dir = self.root / f'only-{role}'
                env = {'FAKE_ROLE_TEST_FAILURE': role}
                self.assert_stop(self.run_coordinator(*OFF, env=env), shortfall(role))
                ruling, _ = self.waive(*OFF)
                turns = self.resume_to_done(*OFF, env=env)
                # only the stopped review runs again
                self.assertEqual([turn['role'] for turn in turns], ['shadow', 'gate'] if role == 'shadow' else ['gate'])
                # the stopped role fails again and is now accepted under the ruling
                self.assertEqual(turns[0]['operator_test_waiver'], ruling['id'])

    def docs_resume(self, ruling, env):
        turns = self.resume_to_done(*ON, env=env)
        docs = [turn for turn in turns if turn['phase'] == 'DOCS']
        self.assertEqual([turn['role'] for turn in docs], ['reviewer'])   # the writer is reused
        self.assertEqual(docs[0]['operator_test_waiver'], ruling['id'])
        self.assertIn(NOTICE, self.prompt(docs[0]))

    def test_docs_stop_after_docs_write(self):
        env = {**DOCS, 'FAKE_DOCS_REVIEW_NO_TEST': '1'}
        held = self.run_coordinator(*ON, env=env)
        self.assert_stop(held, rc.DOCS_TEST_SHORTFALL)
        self.assertEqual(self.state()['phase'], 'EXEC')
        ruling, _ = self.waive(*ON)
        self.docs_resume(ruling, env)

    def test_docs_write_after_an_exec_waiver_is_waived_again(self):
        self.assert_stop(self.run_coordinator(*ON, env=NO_RUN), shortfall('reviewer'))
        first, _ = self.waive(*ON)
        resumed = self.action('resume', *ON, env={**DOCS, **FAILING})
        self.assert_stop(resumed, rc.DOCS_TEST_SHORTFALL)
        second, _ = self.waive(*ON)
        self.assertEqual((first['id'], second['id']), ('O001', 'O002'))
        self.assertNotEqual(first['test_waiver']['tree_sha256'], second['test_waiver']['tree_sha256'])
        self.docs_resume(second, {**DOCS, **FAILING})


class GapStateTests(unittest.TestCase):
    """Refusals and tree binding, on the coordinator itself."""
    host_tests = 'off'   # these pin the stop of a run without a host test run
    locals().update({name: getattr(approvals.FailedTestApprovalTests, name)
                     for name in (*approvals.HELPERS, 'setUp', 'coordinator', 'failing_review', 'attach', 'receipt')})
    withdraw, refused = tew.WaiverTests.withdraw, tew.WaiverTests.refused

    def stopped(self, *flags):
        """An EXEC approval that never ran the configured test."""
        co = self.coordinator('--reviewer-vendor', OMITTING_VENDOR, *flags)   # this double can omit the configured test run
        co.args.finding, co.args.reason, co.args.expect = None, REASON, None
        self.skip_test(co)
        return co

    def skip_test(self, co):
        co.state.update(status='ACTIVE', hold_reason='')
        with patch.dict(os.environ, NO_RUN), self.assertRaises(RuntimeError) as caught:
            co.reviewer_turn()
        co.hold(str(caught.exception))

    def test_evidence_hold_without_row(self):
        earlier = rc.TEST_EVIDENCE_HOLD.removesuffix(rc.TEST_WAIVER_OPTION)   # as an earlier release saved it
        for reason in (rc.TEST_EVIDENCE_HOLD, earlier, shortfall('gate') + '. Saved by an earlier release'):
            with self.subTest(reason=reason):
                co = self.stopped()
                co.state['hold_reason'] = reason
                self.assertEqual(self.withdraw(co), 'HOLD')
                self.assertEqual(co.state['operator_rulings'][0]['finding_ids'], [])
                self.assertTrue(rc.waiver_awaits_resume(co.state))
                co.hold('something else')
                self.assertFalse(rc.waiver_awaits_resume(co.state))

    def test_open_row_must_be_named(self):
        co = self.coordinator('--reviewer-vendor', OMITTING_VENDOR)
        co.args.finding, co.args.reason, co.args.expect = None, REASON, None
        self.failing_review(co)
        [row] = co.blocking_open_findings()
        self.assertEqual(co.state['hold_reason'], rc.TEST_EVIDENCE_HOLD)
        self.refused(co, f"requires --finding ID here: pass each open test-failure row: {row['id']}")
        self.skip_test(co)
        self.assertTrue(co.state['hold_reason'].startswith(shortfall('reviewer')), co.state['hold_reason'])
        self.refused(co, f"open test-failure row: {row['id']}")
        co.args.finding = [row['id']]
        self.withdraw(co)
        self.assertEqual((co.state['operator_rulings'][0]['finding_ids'], row['status']), ([row['id']], 'withdrawn'))
        self.assertTrue(rc.waiver_awaits_resume(co.state))

    def test_other_states_refused(self):
        co = self.stopped()
        held = copy.deepcopy(co.state)
        for fields, message in (({'hold_reason': 'reviewer HOLD'}, 'requires DONE'),
                                ({'status': 'ACTIVE'}, 'requires DONE'),
                                ({'config': {**held['config'], 'review_report': True}}, 'requires DONE'),
                                ({'status': 'DONE', 'acceptance_state': 'PENDING', 'hold_reason': ''}, 'requires --finding ID'),
                                ({'hold_reason': 'rejected-tree'}, 'requires --finding ID'),
                                ({'hold_reason': 'EXEC round limit reached',
                                  'round_limit_hold': {'hold_reason': 'EXEC round limit reached', 'phase': 'EXEC'}},
                                 'requires --finding ID')):
            with self.subTest(fields=fields):
                co.state = {**copy.deepcopy(held), **fields}
                self.refused(co, message)
        co.state = held
        co.args.reason = ' '
        self.refused(co, 'non-empty --reason')
        co.args.reason = REASON
        co.args.expect = co.operator_intent('withdraw-findings', None, None)['digest']
        (self.workspace / 'tracked.txt').write_text('changed\n')
        with self.assertRaisesRegex(ValueError, 'stale or missing'):
            co.withdraw_findings()
        self.assertNotIn('operator_rulings', co.state)
        (self.workspace / 'tracked.txt').write_text('base\n')
        self.withdraw(co)
        self.refused(co, 'already waived by O001; run plain resume')

    def test_waiver_ends_with_the_tree(self):
        co = self.stopped()
        self.withdraw(co)
        tree = rc.git_snapshot(self.workspace)[0]
        self.assertEqual(co._test_proof(tree), {'operator_test_waiver': 'O001'})
        (self.workspace / 'tracked.txt').write_text('changed\n')
        self.assertEqual(co._test_proof(rc.git_snapshot(self.workspace)[0]), {})
        self.skip_test(co)
        self.assertTrue(co.state['hold_reason'].startswith(shortfall('reviewer')), co.state['hold_reason'])
        (self.workspace / 'tracked.txt').write_text('base\n')
        self.attach(co)   # a passing host record is used ahead of the waiver
        self.assertEqual(co._test_proof(tree), {'operator_test_evidence': 'V001'})


if __name__ == '__main__':
    unittest.main()

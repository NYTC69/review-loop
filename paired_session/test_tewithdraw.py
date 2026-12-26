"""WI-TEWITHDRAW: an operator waiver of the configured test at the test-evidence HOLD, strict queue-gate flags, and a queued
gate whose state save fails."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from paired_session import test_opqueue as opq
from paired_session import test_real_coordinator as trc
from paired_session import test_v324_test as approvals
from paired_session import test_worktree_lifecycle as twl

rc, DONE = twl.rc, twl.DONE
REASON = 'The local database cannot start in the sandbox; continue without this check.'
NOTICE = 'the configured test is unverified on this tree'
FAILING = {'FAKE_REVIEW_TEST_FAILURE': '1'}
# every read-only role runs on the vendor whose test double fails the configured test for each of them
ROLES = ('--shadow', 'on', '--gate-vendor', opq.QUEUED_VENDOR, '--gate-model', opq.QUEUED_MODEL)


def waiver(co, tree=None, ruling='O001'):
    return {'id': ruling, 'finding_ids': [], 'reason': REASON, 'test_waiver': {
        'tree_sha256': tree or rc.git_snapshot(co.workspace)[0], 'test_command': co.args.test_command}}


class WaiverCliTests(unittest.TestCase):
    """The whole route through the command line; every command is a new process."""
    host_tests = 'off'   # these pin the stop of a run without a host test run
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in twl._HELPERS})

    def state(self):
        return json.loads((self.run_dir / 'state.json').read_text())

    def prompt(self, turn):
        return (self.run_dir / 'evidence' /
                f"{turn['sequence']:03d}-{turn['phase'].lower()}-{turn['role']}.prompt.txt").read_text()

    def action(self, action, *extra, env=None):
        command = self.command(*extra)
        command[2] = action
        return rc.subprocess.run(command, cwd=self.root, env={**os.environ, **(env or {})}, text=True, capture_output=True)

    def held(self, *flags):
        result = self.run_coordinator(*flags, env=FAILING)
        self.assertIn('HOLD: ' + rc.TEST_EVIDENCE_HOLD, result.stdout, result.stdout + result.stderr)
        [row] = [row for row in self.state()['finding_ledger'] if row['status'] == 'open']
        self.assertEqual(row['source'], 'test-failure')
        return row['id']

    def withdraw(self, finding, *flags):
        named = (*flags, '--finding', finding, '--reason', REASON)
        issued = self.action('withdraw-findings', *named, '--intent-only')
        self.assertEqual(issued.returncode, 0, issued.stdout + issued.stderr)
        return self.action('withdraw-findings', *named, '--expect', json.loads(issued.stdout)['digest'])

    def test_waiver_continues_the_same_tree_to_done(self):
        flags = ('--lifecycle-mode', 'off', *ROLES)
        finding = self.held(*flags)
        tree = rc.git_snapshot(self.workspace)[0]
        before = self.state()
        done = self.withdraw(finding, *flags)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(self.state()['turns']), len(before['turns']))   # no model turn
        self.assertEqual(self.state()['hold_reason'], before['hold_reason'])
        resumed = self.action('resume', *flags, env=FAILING)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        state = self.state()
        turns = state['turns'][len(before['turns']):]
        self.assertEqual([turn['role'] for turn in turns], ['reviewer', 'shadow', 'gate'])
        for turn in turns:
            self.assertEqual((turn['operator_test_waiver'], turn['snapshot_before']), ('O001', tree))
            self.assertTrue(rc.completed_test_failure(turn['observed_commands'], state['config']['test_command']))
            self.assertTrue(turn['answer']['self_run_evidence'])
            text = self.prompt(turn)
            self.assertIn(NOTICE, text)
            self.assertIn(REASON, text)
            self.assertIn('Run this test command exactly as written', text)
            self.assertNotIn('The configured test passed on this tree', text)
        self.assertEqual([(row['id'], row['status']) for row in state['finding_ledger']], [(finding, 'withdrawn')])

    def summaries(self, *flags):
        """What both status modes say about the waiver; the saved JSON on stdout stays parseable."""
        plain, brief = self.action('status', *flags), self.action('status', *flags, '--brief')
        self.assertEqual(json.loads(plain.stdout), self.state())
        pick = lambda text: [line for line in text.splitlines() if line.startswith(('Test waiver', 'NEXT'))]
        self.assertEqual(pick(plain.stderr), pick(brief.stdout))
        return pick(plain.stderr)

    def accepted_report(self, *flags):
        accepted = self.run_operator_action('accept', *flags, '--reason', 'fine')
        self.assertIn('ACCEPTED', accepted.stdout, accepted.stdout + accepted.stderr)
        return (self.run_dir / 'delivery-report.md').read_text()

    def test_waiver_is_visible(self):
        flags = ('--lifecycle-mode', 'off', *ROLES)
        finding = self.held(*flags)
        tree = rc.git_snapshot(self.workspace)[0]
        done = self.withdraw(finding, *flags)
        unverified = (f'Test waiver O001: the configured test is unverified on tree {tree[:12]} by operator decision: '
                      'python3 -m unittest')
        following = ('NEXT: plain resume reviews the same tree again; no host test run is needed while the workspace is unchanged')
        lines = done.stdout.splitlines()
        command = 'COMMAND: ' + rc.saved_command(self.run_dir.resolve(), 'resume')
        self.assertEqual(lines[-4:], [unverified, following, command,
                                      'HOLD: the test-evidence HOLD is waived for this tree by O001; waiting for resume'])
        self.assertNotIn('attach-verification', done.stdout)
        self.assertNotIn('on the host', done.stdout)
        self.assertEqual(self.summaries(*flags), [unverified, following])
        resumed = self.action('resume', *flags, env=FAILING)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        self.assertEqual(self.summaries(*flags), [unverified])
        self.assertIn(NOTICE, self.prompt(next(turn for turn in self.state()['turns'] if turn['role'] == 'gate')))
        self.assertIn('该树上的配置测试未经验证；该树就是最终批准的树', self.accepted_report(*flags))

    def test_later_passing_evidence_replaces_the_unverified_statement(self):
        flags = ('--lifecycle-mode', 'off', *ROLES)
        for kind in ('observed', 'host record'):
            with self.subTest(kind=kind):
                trc.subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
                self.run_dir = self.root / kind.replace(' ', '-')
                finding = self.held(*flags)
                tree = rc.git_snapshot(self.workspace)[0]
                self.withdraw(finding, *flags)
                if kind == 'host record':
                    log = self.root / 'host.log'
                    log.write_text('OK\n')
                    attached = self.action('attach-verification', *flags, '--command', 'python3 -m unittest', '--exit-code', '0',
                                           '--log', str(log), '--note', 'ran on the host',
                                           '--log-sha256', rc.hashlib.sha256(log.read_bytes()).hexdigest())
                    self.assertEqual(attached.returncode, 0, attached.stdout + attached.stderr)
                resumed = self.action('resume', *flags, env=FAILING if kind == 'host record' else None)
                self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
                state = self.state()
                source = ('operator verification V001' if kind == 'host record' else
                          f"turn {rc.waived_test_evidence(state)['O001'].split()[-1]}")
                self.assertEqual(self.summaries(*flags), [
                    f'Test waiver O001: tree {tree[:12]} was waived by operator decision and now has passing evidence '
                    f'({source}): python3 -m unittest'])
                self.assertIn('test_waiver', state['operator_rulings'][0])   # the ruling stays as recorded
                self.assertNotIn(NOTICE, self.prompt(next(turn for turn in state['turns'] if turn['role'] == 'gate')))
                report = self.accepted_report(*flags)
                self.assertIn(f'该树之后已有通过证据（{source}）；该树就是最终批准的树', report)
                self.assertNotIn('未经验证', report)

    def test_stage_write_ends_the_waiver(self):
        flags = ('--lifecycle-mode', 'on', '--max-invocations', '60', *ROLES)
        self.withdraw(self.held(*flags), *flags)
        resumed = self.action('resume', *flags, env={**FAILING, 'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md'})
        self.assertIn('HOLD: ' + rc.FINAL_TEST_STOP, resumed.stdout,
                      resumed.stdout + resumed.stderr)
        state = self.state()
        finish = next(turn for turn in state['turns'] if turn['phase'] == 'FINISH')
        self.assertIn(NOTICE, self.prompt(finish))   # the same tree: the finisher knows why the test fails
        security = state['turns'][-1]
        self.assertEqual((security['role'], security['phase']), ('reviewer', 'SECURITY'))
        self.assertNotIn('operator_test_waiver', security)
        self.assertNotIn(NOTICE, self.prompt(security))


class WaiverTests(unittest.TestCase):
    host_tests = 'off'   # these pin the stop of a run without a host test run
    locals().update({name: getattr(approvals.FailedTestApprovalTests, name)
                     for name in (*approvals.HELPERS, 'setUp', 'coordinator', 'failing_review', 'attach', 'receipt')})

    def held(self, *flags):
        co = self.coordinator(*flags)
        self.failing_review(co)
        self.assertTrue(co._test_evidence_hold())
        [row] = co.blocking_open_findings()
        co.args.finding, co.args.reason, co.args.expect = [row['id']], REASON, None
        return co, row

    def withdraw(self, co):
        co.args.expect = co.operator_intent('withdraw-findings', None, None)['digest']
        return co.withdraw_findings()

    def waived(self, *flags):
        co, row = self.held(*flags)
        self.assertEqual(self.withdraw(co), 'HOLD')
        return co, row

    def review(self, co):
        co.state.update(status='ACTIVE', hold_reason='')
        self.failing_review(co)

    def refused(self, co, message):
        before = copy.deepcopy(co.state)
        with self.assertRaisesRegex(ValueError, message):
            self.withdraw(co)
        self.assertEqual(co.state, before)

    def test_invalid_withdrawals_change_nothing(self):
        co, row = self.held()
        for finding, reason, message in (([], REASON, 'requires --finding'), (['unlisted'], REASON, 'unknown finding'),
                                         ([row['id']], ' ', 'non-empty --reason')):
            with self.subTest(message=message):
                co.args.finding, co.args.reason = finding, reason
                self.refused(co, message)
        co.args.finding, co.args.reason = [row['id']], REASON
        self.withdraw(co)
        self.refused(co, 'already closed')
        self.assertEqual(len(co.state['operator_rulings']), 1)

    def test_only_test_failure_rows_are_accepted(self):
        co, row = self.held()
        [other] = co.record_findings('reviewer', 'EXEC', 2, [
            {'severity': 'MINOR', 'file': 'sum_ints.py', 'summary': 'naming', 'failure_scenario': 'unclear name'}])
        stored = next(item for item in co.state['finding_ledger'] if item['id'] == other['id'])
        original = copy.deepcopy(stored)
        for change in ({}, {'source': 'secret-scan'}, {'source': 'adversarial-gate', 'severity': 'HIGH'},
                       {'owner_role': 'specialist:code-reviewer'}, {'security': True, 'severity': 'MAJOR'}):
            for finding in ([other['id']], [row['id'], other['id']]):
                with self.subTest(change=change, finding=finding):
                    stored.clear()
                    stored.update({**original, **change})
                    co.args.finding = finding
                    self.refused(co, 'only test-failure rows at the test-evidence HOLD')

    def test_stale_intent_creates_no_waiver(self):
        co, _ = self.held()
        co.args.expect = None
        with self.assertRaisesRegex(ValueError, 'needs --expect'):
            co.withdraw_findings()
        co.args.expect = co.operator_intent('withdraw-findings', None, None)['digest']
        (self.workspace / 'tracked.txt').write_text('changed\n')
        with self.assertRaisesRegex(ValueError, 'stale or missing'):
            co.withdraw_findings()
        self.assertNotIn('operator_rulings', co.state)

    def test_other_withdrawals_create_no_waiver(self):
        co, _ = self.held()
        held = copy.deepcopy(co.state)
        co.state['config']['review_report'] = True
        self.refused(co, 'requires DONE')
        for fields in ({'hold_reason': 'reviewer HOLD'}, {'status': 'ACTIVE'}):
            with self.subTest(fields=fields):
                co.state = {**copy.deepcopy(held), **fields}
                self.refused(co, 'requires DONE')
        reason = 'EXEC round limit reached'
        co.state = {**copy.deepcopy(held), 'hold_reason': reason, 'round_limit_hold': {'hold_reason': reason, 'phase': 'EXEC'}}
        self.withdraw(co)
        self.assertNotIn('test_waiver', co.state['operator_rulings'][0])
        self.assertIsNone(co._test_waiver(rc.git_snapshot(self.workspace)[0]))

    def test_tree_change_ends_the_waiver(self):
        co, first = self.waived()
        waived = rc.git_snapshot(self.workspace)[0]
        (self.workspace / 'tracked.txt').write_text('changed\n')
        self.review(co)
        self.assertEqual((co.state['status'], co.state['hold_reason']), ('HOLD', rc.TEST_EVIDENCE_HOLD))
        [row] = co.blocking_open_findings()
        self.assertEqual(row['source'], 'test-failure')
        self.assertNotEqual(row['id'], first['id'])
        self.assertNotIn('operator_test_waiver', self.receipt(co, 'reviewer'))
        self.assertFalse(rc.waiver_awaits_resume(co.state))   # this HOLD is for another tree and does need evidence
        # back on the waived tree the ruling holds again and closes the row of the other tree as withdrawn, never as fixed
        (self.workspace / 'tracked.txt').write_text('base\n')
        self.assertEqual(rc.git_snapshot(self.workspace)[0], waived)
        self.review(co)
        self.assertEqual((co.state['status'], row['status']), ('DONE', 'withdrawn'))

    def test_drift_before_the_gate_holds(self):
        co, _ = self.waived('--adversarial-gate', 'on')
        self.review(co)
        self.assertEqual((co.state['status'], co.state['next']), ('ACTIVE', 'gate'))
        (self.workspace / 'tracked.txt').write_text('changed\n')
        co.gate_turn()
        self.assertEqual((co.state['status'], co.state['hold_reason']), ('HOLD', rc.TEST_EVIDENCE_HOLD))
        self.assertFalse([turn for turn in co.state['turns'] if turn['role'] == 'gate'])
        self.assertEqual(co.state['next'], 'reviewer')   # evidence for the current tree needs its own review

    def test_proof_of_another_tree_does_not_dispatch_the_gate(self):
        for proof in ('observed pass', 'waiver'):
            with self.subTest(proof=proof):
                (self.workspace / 'tracked.txt').write_text('base\n')
                self.run_dir = self.root / proof.replace(' ', '-')
                co, _ = self.waived('--adversarial-gate', 'on')
                (self.workspace / 'tracked.txt').write_text('changed\n')
                other = rc.git_snapshot(self.workspace)[0]
                if proof == 'waiver':
                    co.state['operator_rulings'].append({**waiver(co), 'id': 'O002'})
                else:
                    co.state.update(status='ACTIVE', hold_reason='')
                    co.reviewer_turn()   # the configured test passes on this tree
                (self.workspace / 'tracked.txt').write_text('base\n')
                self.review(co)
                self.assertEqual((co.state['status'], co.state['next']), ('ACTIVE', 'gate'))
                self.assertEqual(self.receipt(co, 'reviewer')['operator_test_waiver'], 'O001')
                (self.workspace / 'tracked.txt').write_text('changed\n')
                self.assertTrue(co._test_proof(other))
                co.gate_turn()
                self.assertEqual((co.state['status'], co.state['hold_reason'], co.state['next']),
                                 ('HOLD', rc.STALE_WAIVER_HOLD, 'reviewer'))
                self.assertFalse([turn for turn in co.state['turns'] if turn['role'] == 'gate'])
                co.state.update(status='ACTIVE', hold_reason='')
                co.reviewer_turn()   # the current tree is reviewed first, then the gate runs on it
                self.assertEqual((co.state['status'], co.state['next']), ('ACTIVE', 'gate'))
                co.gate_turn()
                [gate] = [turn for turn in co.state['turns'] if turn['role'] == 'gate']
                self.assertEqual(gate['snapshot_before'], other)

    def test_drift_during_a_gate_quota_wait_does_not_dispatch_the_gate(self):
        for case in ('unchanged', 'no proof', 'own waiver', 'automatic split'):
            with self.subTest(case=case):
                (self.workspace / 'tracked.txt').write_text('base\n')
                self.run_dir = self.root / case.replace(' ', '-')
                co, _ = self.waived('--adversarial-gate', 'on')
                self.review(co)
                self.assertEqual((co.state['status'], co.state['next']), ('ACTIVE', 'gate'))
                if case == 'automatic split':   # a split keeps the waived tree in its own record, not in the receipt
                    review = co.state['turns'][-1]
                    del review['operator_test_waiver']
                    co.state['pending_exec_split'] = {'review_sequence': review['sequence'], 'tree': review['snapshot_before']}

                def wait(_):
                    if case != 'unchanged':
                        (self.workspace / 'tracked.txt').write_text('changed\n')
                    if case == 'own waiver':
                        co.state['operator_rulings'].append({**waiver(co), 'id': 'O002'})

                with patch.dict(os.environ, {'FAKE_RATE_LIMIT': '1', 'FAKE_RATE_LIMIT_RETRY_AFTER': '12',
                                             'FAKE_RATE_LIMIT_ONCE': str(self.root / f'{case}.limited')}), \
                        patch.object(rc, 'sleep_rate_limit', side_effect=wait) as slept:
                    co.gate_turn()
                slept.assert_called_once()
                gates = [turn.get('error_kind') for turn in co.state['turns'] if turn['role'] == 'gate']
                if case == 'unchanged':
                    self.assertEqual((gates, co.state['gate_ran']), (['rate_limited', None], True))
                    continue
                self.assertEqual(gates, ['rate_limited'])   # the retry never started, so the gate turn is still available
                self.assertFalse(co.state['gate_ran'])
                self.assertEqual((co.state['status'], co.state['hold_reason'], co.state['next']), (
                    'HOLD', rc.STALE_WAIVER_HOLD if case == 'own waiver' else rc.TEST_EVIDENCE_HOLD, 'reviewer'))
                self.assertFalse({'rate_limit_wait', 'pending_exec_split'} & set(co.state))
                co.state.update(status='ACTIVE', hold_reason='')
                co.reviewer_turn()   # the changed tree is reviewed first, then the gate runs on it
                self.assertEqual((co.state['status'], co.state['next']), ('ACTIVE', 'gate'))
                co.gate_turn()
                gate = [turn for turn in co.state['turns'] if turn['role'] == 'gate'][-1]
                self.assertEqual(gate['snapshot_before'], rc.git_snapshot(self.workspace)[0])
                self.assertTrue(co.state['gate_ran'])

    def test_real_evidence_takes_precedence(self):
        co, _ = self.waived()
        tree = rc.git_snapshot(self.workspace)[0]
        self.assertEqual(co._test_proof(tree), {'operator_test_waiver': 'O001'})
        self.assertEqual(rc.waived_test_evidence(co.state), {'O001': ''})
        self.assertIn(NOTICE, co._finish_operator_evidence())
        self.attach(co)
        self.assertEqual(co._test_proof(tree), {'operator_test_evidence': 'V001'})
        self.assertEqual(rc.waived_test_evidence(co.state), {'O001': 'operator verification V001'})
        self.assertNotIn(NOTICE, co._finish_operator_evidence())
        self.assertNotIn(NOTICE, co._exec_author_operator_evidence())
        co.state['operator_verifications'] = []
        co.state.update(status='ACTIVE', hold_reason='')
        co.reviewer_turn()   # this run passes in the sandbox
        self.assertEqual(co._test_proof(tree), {'reused_test_evidence': co.state['turns'][-1]['sequence']})
        self.assertNotIn('operator_test_waiver', self.receipt(co, 'reviewer'))
        self.assertEqual(rc.waived_test_evidence(co.state), {'O001': f"turn {co.state['turns'][-1]['sequence']}"})
        self.assertEqual(co._live_test_waiver_notice(), '')

    def test_waiver_text_is_limited_to_its_tree(self):
        co, row = self.waived()
        self.assertIn(NOTICE, co._exec_author_operator_evidence())
        self.assertIn(NOTICE, co._finish_operator_evidence())
        self.assertIn(REASON, co.operator_rulings_prompt('fresh'))
        self.assertEqual(co._test_instruction(rc.git_snapshot(self.workspace)[0], reuse_only=True),
                         rc.TEST_WAIVER_NOTICE.format(id='O001'))
        self.assertEqual(co.operator_rulings_prompt('author'), '')   # never "do not reintroduce" a test repair
        self.assertIn('on any other tree the usual test rules apply', co.operator_rulings_prompt())
        (self.workspace / 'tracked.txt').write_text('changed\n')
        for text in (co._exec_author_operator_evidence(), co._finish_operator_evidence(), co.operator_rulings_prompt('fresh'),
                     co.operator_rulings_prompt('author')):
            self.assertEqual(text, '')
        self.assertNotIn(NOTICE, co._test_instruction(rc.git_snapshot(self.workspace)[0]))
        self.assertIn(row['id'], co.operator_rulings_prompt())   # its id still needs no disposition

    def test_prompts_without_a_waiver_are_unchanged(self):
        co, row = self.held()
        tree = rc.git_snapshot(self.workspace)[0]
        self.assertEqual(co._test_instruction(tree), 'Run this test command exactly as written in one Bash call: '
                         + co.args.test_command)
        self.assertEqual((co._exec_author_operator_evidence(), co._finish_operator_evidence()), ('', ''))
        co.state['operator_rulings'] = [{'id': 'O001', 'finding_ids': [row['id']], 'reason': REASON}]
        self.assertEqual(co.operator_ruling_lines(), [f"- O001: {row['id']}: {REASON}"])
        self.assertIn(f'operator decision: {REASON}\n', co.operator_rulings_prompt('fresh'))
        self.assertIn('Do not reintroduce the change', co.operator_rulings_prompt('author'))
        self.assertEqual(rc.waiver_summary_lines(co.state), [])
        self.assertNotIn('配置测试的免除验证', rc.review_report.delivery_section(co.state))

    def test_split_accepts_the_waiver(self):
        # the configured test fails in the shadow's or the gate's own run at the round cap, after a reused pass
        for role, flags in (('shadow', ('--shadow', 'on', '--adversarial-gate', 'off')),
                            ('gate', ('--shadow', 'on', '--adversarial-gate', 'on'))):
            for waive in (True, False):
                with self.subTest(role=role, waive=waive):
                    self.run_dir = self.root / f'split-{role}-{waive}'
                    trc.subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
                    co = rc.Coordinator(rc.parser().parse_args(self.command('--lifecycle-mode', 'off', '--auto-split-rounds', 'true', *flags)[2:]))
                    invoke = co.invoke

                    def last_round(name, phase, *args, **kwargs):
                        result = invoke(name, phase, *args, **kwargs)
                        if (name, phase) == (role, 'EXEC') and co.state['exec_rounds'] == 5:
                            turn = next(t for t in co.state['turns'] if t['sequence'] == result['sequence'])
                            for answer in {id(a): a for a in (result['answer'], turn['answer'])}.values():
                                answer['observed_commands'].append({
                                    'command': co.args.test_command, 'exit_code': 1, 'error': True,
                                    'output': 'FAILED: port already in use', 'source': 'Bash tool_use/tool_result'})
                            if waive:
                                co.state['operator_rulings'] = [waiver(co)]
                            co.save()
                        return result

                    with patch.dict(os.environ, {'FAKE_EXEC_MIXED_REVISE': '1'}), \
                            patch.object(co, 'invoke', side_effect=last_round):
                        outcome = co.drive()
                    self.assertEqual(outcome, 'DONE' if waive else 'HOLD', co.state.get('hold_reason'))
                    self.assertEqual('round_splits' in co.state, waive)
                    if not waive:
                        self.assertEqual(co.state['hold_reason'], rc.TEST_EVIDENCE_HOLD)


class QueueGateTests(unittest.TestCase):
    locals().update({name: getattr(opq.OpQueueTests, name) for name in (
        'setUp', 'base_tree_run', 'state', 'state_bytes', 'queue', 'argv', 'main', 'ok', 'held_run', 'gates', 'assert_gate',
        'assert_not_applied')})

    def queue_gate(self, *extra):
        """The command exactly as given, without the settings the harness adds."""
        argv = ['queue-gate', '--workspace', str(self.h.workspace), '--workitem', str(self.h.workitem),
                '--run-dir', str(self.h.run_dir), *opq.TO_QUEUED, *extra]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            return rc.main(argv), out.getvalue()

    def test_queue_gate_accepts_only_its_own_flags(self):
        self.held_run(*opq.OFF)
        code, output = self.queue_gate('--gate-effort', 'high')
        self.assertEqual(code, 0, output)
        row = json.loads(self.queue.read_text())
        self.assertEqual((row['gate_vendor'], row['gate_model'], row['gate_effort']),
                         (opq.QUEUED_VENDOR, opq.QUEUED_MODEL, 'high'))

    def test_queue_gate_refuses_every_unused_flag(self):
        self.held_run(*opq.OFF)
        saved = self.state_bytes()
        refused_before = {'--note', '--detach', '--fast-plan', '--adversarial-gate', '--override-rejection',
                          f'--accept-unverified-{opq.QUEUED_VENDOR}-author', '--accept-probe-skip'}   # refused by main() with their own text
        cases = [('--expect', ''), ('--expect=',), ('--timeout=2700',), ('--shadow', 'on'), ('--brief',)]
        for option in rc.parser()._actions:
            if not option.option_strings or option.dest in ('help', *rc.QUEUE_GATE_DESTS):
                continue
            value = (() if option.nargs == 0 else (str(list(option.choices)[0]),) if option.choices else
                     ('1',) if option.type is int else ('true',) if option.type else ('x',))
            cases += [(name, *value) for name in option.option_strings]
        self.assertLessEqual({'--timeout', '--shadow', '--test-command', '--gate-prompt', '--reviewer-model', '--config',
                              '--resume-timeout', '--quiet-progress'}, {case[0] for case in cases})
        for flags in cases:
            with self.subTest(flags=flags):
                code, output = self.queue_gate(*flags)
                self.assertEqual(code, 2, output)
                name = flags[0].split('=')[0]
                self.assertIn('REFUSED: ' if name in refused_before else
                              f'REFUSED: queue-gate does not take {name}; nothing was queued', output)
                self.assertFalse(self.queue.exists())
                self.assertEqual(self.state_bytes(), saved)

    def test_unused_flags_keep_the_queue(self):
        self.held_run(*opq.OFF)
        self.assertEqual(self.queue_gate()[0], 0)
        queued, saved = self.queue.read_bytes(), self.state_bytes()
        for flags in (('--timeout', '60'), ('--gate-prompt', 'other.txt'), ('--reviewer-model', opq.OTHER_MODEL)):
            with self.subTest(flags=flags):
                self.assertEqual(self.queue_gate(*flags)[0], 2)
                self.assertEqual((self.queue.read_bytes(), self.state_bytes()), (queued, saved))

    def test_failed_save_restores_the_unapplied_gate(self):
        write = rc.atomic_json
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md'}
        for flags in (opq.OFF, opq.ON):
            for replaced in (False, True):   # the file is untouched, or already replaced when the directory sync fails
                with self.subTest(flags=flags, replaced=replaced):
                    self.base_tree_run(f'save-{flags[1]}-{replaced}')
                    self.held_run(*flags)
                    before = self.state()
                    self.assertEqual(self.queue_gate()[0], 0)
                    failed = []

                    def failing(path, value):
                        if Path(path).name == 'state.json' and value.get('gate_queue_settled') and not failed:
                            failed.append(path)
                            if replaced:
                                write(path, value)
                            raise OSError('disk full')
                        write(path, value)

                    with patch.object(rc, 'atomic_json', failing):
                        output = self.ok(self.main('resume', *flags, env=env), 'disk full', code=2)
                    self.assertTrue(failed)
                    state = self.assert_not_applied(output)
                    for key in ('config', 'role_dispatch_manifest', 'role_dispatch_manifest_sha256'):
                        self.assertEqual(state[key], before[key], key)
                    self.assertFalse({'role_resume_changes', 'gemini_bin', 'gate_dispatching'} & set(state))
                    self.ok(self.main('resume', *flags, env=env), DONE)
                    self.assert_gate(opq.QUEUED_VENDOR, opq.QUEUED_MODEL)
                    self.assertFalse(self.queue.exists())
                    self.assertEqual([row['key'] for row in self.state()['role_resume_changes']], ['gate_vendor', 'gate_model'])


if __name__ == '__main__':
    unittest.main()

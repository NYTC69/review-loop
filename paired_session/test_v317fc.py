"""V317-FC: driven resume regressions, using only the existing fake provider CLIs."""
import json
import os
import unittest
from unittest import mock

from paired_session import test_worktree_lifecycle as twl

rc, DONE = twl.rc, twl.DONE
ON = ('--lifecycle-mode', 'on', '--max-invocations', '80')


class ResumeAccountingTests(unittest.TestCase):
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in (*twl._HELPERS, 'setUp')})

    def state(self):
        return json.loads((self.run_dir / 'state.json').read_text())

    def assert_done(self, result):
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)

    def test_a_finish_write_at_the_limit_uses_no_exec_round(self):
        # WI-GATE1 R5: a FINISH write is reviewed (reviewer + shadow, no gate) without an EXEC round, so it no longer holds
        # with 'EXEC round limit reached after a FINISH write'
        self.assert_done(self.run_coordinator(*ON, '--max-exec-rounds', '1', env={'FAKE_FINISH_WRITE': '1'}))
        state = self.state()
        self.assertEqual(state['exec_rounds'], 1)
        finish = next(r for r in state['lifecycle']['receipts'] if r['stage'] == 'FINISH')
        later = [(t['role'], t['phase']) for t in state['turns'] if t['sequence'] > finish['sequence']]
        self.assertIn(('reviewer', 'EXEC'), later)
        self.assertIn(('shadow', 'EXEC'), later)
        self.assertNotIn(('gate', 'EXEC'), later)   # WI-GATE1: the gate ran once

    def test_a_docs_code_write_at_the_limit_is_rolled_back_without_an_exec_round(self):
        # WI-GATE1: DOCS never reopens EXEC, so a DOCS code write no longer uses an EXEC round or holds at the limit
        self.assert_done(self.run_coordinator(*ON, '--max-exec-rounds', '1', env={'FAKE_DOCS_CODE_ONCE': str(self.root / 'docs-once')}))
        state = self.state()
        self.assertEqual(state['exec_rounds'], 1)
        [docs] = [r for r in state['lifecycle']['receipts'] if r['stage'] == 'DOCS']
        self.assertEqual((docs['route'], docs['rolled_back_outside']), ('SECURITY', ['sum_ints.py']))
        self.assertNotIn('# docs comment fix', (self.workspace / 'sum_ints.py').read_text())

    def equal_limit(self, mode):
        flags = ('--auto-split-rounds', 'false', '--auto-exec-rounds', '0', '--lifecycle-mode', mode, '--max-invocations', '80', '--max-exec-rounds', '1')
        self.assertIn('HOLD: EXEC round limit reached', self.run_coordinator(*flags, env={'FAKE_EXEC_MIXED_REVISE': '1'}).stdout)
        before = self.state()
        self.assertEqual(before['exec_rounds'], 1)
        # The operator repairs the implementation and asks the reviewer to inspect it again.
        module = self.workspace / 'sum_ints.py'
        module.write_text(module.read_text() + '# operator repair\n')
        self.assert_done(self.run_operator_action('resume', *flags))
        after = self.state()
        self.assertFalse(after.get('round_extensions'))
        self.assertEqual(after['exec_rounds'], 1)
        self.assertEqual(next(t for t in after['turns'] if t['sequence'] > before['sequence'])['role'], 'reviewer')

    def test_equal_limit_plain_resume_reviews_manual_repair_lifecycle_on(self):
        self.equal_limit('on')

    def test_equal_limit_plain_resume_reviews_manual_repair_stop_after_gate(self):
        self.equal_limit('off')

    def writer(self, retry, stopped):
        (self.workspace / 'new_code.py').write_text(''.join('VALUE_%s = %s\n' % (n, n) for n in range(30)))
        (self.workspace / 'test.py').write_text('import unittest\nclass Smoke(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n')
        flags = (*ON, '--review-only', '--quality-writers', 'simplify')
        env = {'FAKE_WRITER_WRITE': 'simplifier', 'FAKE_WRITER_FILE': 'writer_note.py',
               'FAKE_WRITER_WRITE_WITH_TOOLS_ONLY': '1'}
        if retry:
            env['FAKE_WRITER_NO_TOOLS_ONCE'] = str(self.root / 'empty-once')
        with mock.patch.dict(os.environ, env):
            co = rc.Coordinator(rc.parser().parse_args(self.command(*flags)[2:]))
            if stopped:
                original = rc.subprocess.Popen
                ended = False
                def launch(*args, **kwargs):
                    proc = original(*args, **kwargs)   # preserve the fixture's fake-provider guard
                    original_wait = proc.wait
                    def wait(*wait_args, **wait_kwargs):
                        nonlocal ended
                        code = original_wait(*wait_args, **wait_kwargs)
                        if (not ended and proc.args[:2] == ['/bin/sh', '-c']
                                and (self.workspace / 'writer_note.py').exists()):
                            ended = True
                            # End the host turn at local-command completion, before its result is saved.
                            raise KeyboardInterrupt('host turn ended during local test wait')
                        return code
                    proc.wait = wait
                    return proc
                with mock.patch.object(rc.subprocess, 'Popen', side_effect=launch), self.assertRaises(KeyboardInterrupt):
                    co.drive()
                saved = self.state()
                life = saved['lifecycle']
                self.assertEqual((life['writer_counts']['simplifier'], life['writer_leg']['attempts']), (2 if retry else 1,) * 2)
                self.assertIsNotNone(life['pending'])
                self.assertNotIn('test', life['writer_leg'])
                resumed = self.run_operator_action('resume', *flags, env=env)
                self.assert_done(resumed)
            else:
                self.assertEqual(co.drive(), 'DONE', co.state.get('hold_reason'))
        state = self.state()
        writer = state['lifecycle']['quality_writers']['simplifier']
        self.assertEqual((writer['state'], writer['attempts']), ('wrote', 2 if retry else 1))
        self.assertEqual(state['lifecycle']['writer_counts']['simplifier'], 2 if retry else 1)
        turns = [t for t in state['turns'] if t['phase'] == 'POLISH-Q' and t['role'] == 'author']
        self.assertEqual(len(turns), 2 if retry else 1)
        self.assertEqual(state['lifecycle']['polish_calls'], len([t for t in state['turns'] if t['phase'] == 'POLISH-Q']))
        self.assertEqual((self.workspace / 'writer_note.py').read_text(), '# simplifier edit\n')

    def test_second_successful_writer_attempt_survives_local_test_stop_and_resume(self):
        self.writer(retry=True, stopped=True)

    def test_second_successful_writer_attempt_uninterrupted(self):
        self.writer(retry=True, stopped=False)

    def test_first_successful_writer_attempt_survives_local_test_stop_and_resume(self):
        self.writer(retry=False, stopped=True)

    def docs_hold(self, target='CHANGELOG.md', **extra):
        env = {'FAKE_LIFECYCLE_DOCS_FILE': target, 'FAKE_DOCS_HOLD': '1', **extra}
        held = self.run_coordinator(*ON, env=env)
        self.assertIn('HOLD: docs writer: Fake docs writer held.', held.stdout, held.stdout + held.stderr)
        state = self.state()
        [receipt] = [r for r in state['lifecycle']['receipts'] if r['stage'] == 'DOCS']
        self.assertEqual(receipt['status'], 'HOLD')
        self.assertEqual(receipt['output_oid'], rc.git_snapshot(self.workspace)[0])
        return receipt, state

    def test_docs_allowed_write_then_hold_continues_from_original_base(self):
        first, before = self.docs_hold()
        self.assert_done(self.run_operator_action('resume', *ON))   # next writer is a no-op; still reviews the held write
        state = self.state()
        rows = [r for r in state['lifecycle']['receipts'] if r['stage'] == 'DOCS']
        self.assertEqual(len(rows), 2)
        second = rows[1]
        self.assertEqual((second['candidate_oid'], second['docs_paths'], second['route']),
                         (first['candidate_oid'], ['CHANGELOG.md'], 'SECURITY'))
        self.assertEqual(second['review']['status'], 'APPROVE')
        self.assertGreater(second['sequence'], before['sequence'])
        self.assertEqual(list(state['lifecycle']['docs_owned']), ['CHANGELOG.md'])

    def docs_refused(self, before):
        again = self.run_operator_action('resume', *ON)
        self.assertIn('HOLD: DOCS tree differs from the POLISH-Q-approved tree; restore it or abort', again.stdout,
                      again.stdout + again.stderr)
        self.assertEqual(self.state()['sequence'], before['sequence'])

    def rolled_back_then_resumed(self, target):   # WI-GATE1: an outside write is rolled back before the writer's HOLD
        first, _ = self.docs_hold(target=target)
        self.assertEqual(first['rolled_back_outside'], [target])
        self.assertFalse((self.workspace / target).exists())
        self.assert_done(self.run_operator_action('resume', *ON))

    def test_docs_outside_allowlist_write_then_hold_is_rolled_back_and_resume_continues(self):
        self.rolled_back_then_resumed('docs/other.md')

    def test_docs_denied_write_then_hold_is_rolled_back_and_resume_continues(self):
        self.rolled_back_then_resumed('CLAUDE.md')

    def test_docs_external_docs_change_after_hold_is_docs_reviewed(self):
        # WI-DOCSFIX (AC2): an operator edit of a docs allowlist path at the DOCS HOLD stays in DOCS and is docs-reviewed
        first, before = self.docs_hold()
        (self.workspace / 'CHANGELOG.md').write_text('# operator changed this\n')
        self.assert_done(self.run_operator_action('resume', *ON))
        state = self.state()
        second = [r for r in state['lifecycle']['receipts'] if r['stage'] == 'DOCS'][1]
        self.assertEqual((second['candidate_oid'], second['docs_paths'], second['route'], second['review']['status']),
                         (first['candidate_oid'], ['CHANGELOG.md'], 'SECURITY', 'APPROVE'))
        self.assertGreater(second['sequence'], before['sequence'])
        self.assertEqual((self.workspace / 'CHANGELOG.md').read_text(), '# operator changed this\n')

    def test_docs_external_tree_change_after_hold_still_refuses_without_a_candidate_manifest(self):
        # an older state, with no readable manifest of the tree DOCS was handed, keeps the refusal
        first, before = self.docs_hold()
        (self.workspace / 'CHANGELOG.md').write_text('# operator changed this\n')
        (self.run_dir / 'evidence' / f"{first['request_id']}-docs-base.json").unlink()
        saved = self.state()
        saved['lifecycle'].pop('polish_approval', None)
        (self.run_dir / 'state.json').write_text(json.dumps(saved))
        self.docs_refused(before)


if __name__ == '__main__':
    unittest.main()

"""V319-HOLD: HOLDs whose named exits work, driven through the fake provider CLIs.

1. At the post-DONE rejection limit, a tree the operator changes and resumes is reviewed (WI-GATE1: not gated again) before DONE, on the
   stop-after-gate route and on the full lifecycle; `reject --scope-change` from that HOLD starts a working successor.
2. SECURITY classifies a file name with a TAB or a backslash; a name it still cannot classify HOLDs with an exit that works.
3. The PLAN round-limit advisory exit, reached by a driven run (not through the one-attempt rule).
4. V3110-GATE, superseded by WI-GATE1 (the gate runs once): a gate-blocked repair that the release before held is
   reviewed on resume, not gated again; a run whose last gate approved is not gated again.
The rewrite-only PLAN review with only advisory rows left open is in test_v317_plan."""
import json
import subprocess
import tempfile
import unittest

from paired_session import test_worktree_lifecycle as twl

rc = twl.rc
ON = ('--lifecycle-mode', 'on', '--max-invocations', '80')
OFF = ('--lifecycle-mode', 'off', '--shadow', 'off')
QUIET = {'FAKE_AUTHOR_NO_REJECTION_CHANGE': '1', 'FAKE_AUTHOR_WRITE_NEW_TREE': ''}
LIMIT = 'rejected-tree; post-DONE rejection limit reached; note and resume, reject --scope-change, or abort'
RELEASED = '31b6593'   # v3.1.8 rc2: the release before V319-HOLD
LAUNCHER = """import sys
sys.path[0] = {folder!r}   # as when the coordinator file runs itself: its sibling modules of this checkout
sys.argv[0] = __file__ = {module!r}
import released_modules   # the sibling modules that release imported and this checkout no longer ships
sys.modules.update(released_modules.modules(released_modules.sources({revision!r})))
exec(compile(open({source!r}).read(), __file__, 'exec'))
"""
UNCLASSIFIABLE_EXIT = ('; rename or remove the unclassifiable path and resume (the narrow security loop: EXEC review of '
                       'the change, FINISH, SECURITY, within the EXEC round limit), or abort')   # WI-POSTGATE E


def legacy_tmp_writable():
    """Older coordinators take locks under literal /tmp regardless of the test scratch parent."""
    try:
        with tempfile.TemporaryDirectory(dir='/tmp'):
            return True
    except OSError:
        return False


class HoldExitTests(unittest.TestCase):
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in twl._HELPERS})

    @classmethod
    def setUpClass(cls):
        # The released coordinator source of this clone's history, run in place of the file (as test_v318cap loads one).
        try:
            cls.released_source = subprocess.check_output(
                ['git', 'show', RELEASED + ':paired_session/coordinator.py'], cwd=twl.trc.MODULE_PATH.parent,
                text=True, stderr=subprocess.PIPE)
        except subprocess.CalledProcessError:
            cls.released_source = None   # a shallow checkout: only the upgrade test skips

    RELEASE = RELEASED
    released = None   # the launcher path while the released coordinator drives the run

    def command(self, *extra):
        command = twl.trc.RealCoordinatorTests.command(self, *extra)
        if self.released:
            command[1] = str(self.released)
        return command

    def released_launcher(self):
        if self.released_source is None:
            self.skipTest(self.RELEASE + ' coordinator source unavailable (e.g. shallow checkout)')
        if not legacy_tmp_writable():
            self.skipTest('older coordinator release needs a writable /tmp')
        source, launcher = self.root / 'released-coordinator.txt', self.root / 'released-launcher.py'
        source.write_text(self.released_source)
        module = twl.trc.MODULE_PATH.resolve()
        launcher.write_text(LAUNCHER.format(folder=str(module.parent), module=str(module), source=str(source),
                                          revision=self.RELEASE))
        return launcher

    def state(self):
        return json.loads((self.run_dir / 'state.json').read_text())

    def clean_workspace(self):
        rc.subprocess.run(['git', 'checkout', '-q', '--', '.'], cwd=self.workspace, check=True)
        rc.subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)

    def at_rejection_limit(self, mode):
        """DONE, then a reject at the saved cap of zero: the rejection-limit HOLD (as test_v317g1)."""
        self.run_dir = self.root / ('limit-' + mode[1])
        (self.workspace / 'sum_ints.py').write_text(
            'def sum_ints(values):\n    if not all(type(x) is int for x in values):\n'
            '        raise TypeError("ints only")\n    return sum(values)\n')
        done = self.run_coordinator(*mode, env=QUIET)
        self.assertIn(twl.DONE, done.stdout, done.stdout + done.stderr)
        state = self.state()
        state['max_rejections'] = 0
        (self.run_dir / 'state.json').write_text(json.dumps(state))
        held = self.run_operator_action('reject', *mode, '--text', 'Recheck integer inputs.', env=QUIET)
        self.assertIn('HOLD: ' + LIMIT, held.stdout, held.stdout + held.stderr)
        return self.state()['sequence']

    def test_an_operator_edit_after_the_rejection_limit_is_reviewed_before_done(self):
        for mode in (OFF, ON):   # the stop-after-gate route and the full lifecycle
            with self.subTest(mode=mode[1]):
                held_at = self.at_rejection_limit(mode)
                unchanged = self.run_operator_action('resume', *mode, env=QUIET)   # the rejected tree keeps the HOLD
                self.assertIn('HOLD: ' + LIMIT, unchanged.stdout, unchanged.stdout + unchanged.stderr)
                self.assertEqual(self.state()['sequence'], held_at)
                (self.workspace / 'sum_ints.py').write_text(   # the operator's own change, then a plain resume
                    'def sum_ints(values):\n    if not all(type(x) is int for x in values):\n'
                    '        raise TypeError("integers only")\n    return sum(values)\n')
                resumed = self.run_operator_action('resume', *mode, env=QUIET)
                self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
                state = self.state()
                after = [turn for turn in state['turns'] if turn['sequence'] > held_at]
                roles = [(turn['role'], turn['phase']) for turn in after]
                self.assertIn(('reviewer', 'EXEC'), roles)
                self.assertNotIn(('gate', 'EXEC'), roles)   # WI-GATE1: the gate ran once, before the first DONE
                self.assertIn('raise TypeError("integers only")', (self.workspace / 'sum_ints.py').read_text())
                if mode is OFF:   # DONE carries exactly the tree the reviewer approved
                    self.assertEqual(state['approved_snapshot'], rc.git_snapshot(self.workspace)[0])
                else:             # FINISH..SECURITY ran after the new EXEC review converged
                    self.assertGreater(state['lifecycle']['exec_convergence']['reviewer_sequence'], held_at)
                    self.assertEqual(after[-1]['phase'], 'SECURITY')
                self.clean_workspace()

    def test_reject_scope_change_from_the_rejection_limit_hold_starts_a_successor(self):
        for mode in (OFF, ON):
            with self.subTest(mode=mode[1]):
                self.at_rejection_limit(mode)
                parent = self.run_dir
                changed = self.run_operator_action('reject', *mode, '--scope-change', '--text', 'New scope: include floats.')
                self.assertEqual(changed.returncode, 0, changed.stdout + changed.stderr)
                self.assertEqual((self.state()['status'], self.state()['abort_kind']), ('ABORTED', 'scope-change'))
                self.assertIn('Start: ', changed.stdout)
                evidence = parent / 'evidence'
                task = (evidence / 'successor-workitem.md').read_text()
                self.assertTrue(task.endswith('## Operator scope change\nNew scope: include floats.\n'), task)
                # the successor the printed Start command names, with the fake CLIs, through its own gate to DONE
                self.run_dir, workitem = parent.with_name(parent.name + '-successor'), self.workitem
                self.workitem = evidence / 'successor-workitem.md'
                try:
                    started = self.run_coordinator(*mode, '--config', str(evidence / 'successor-config.json'),
                                                   '--supersedes', str(parent), env=QUIET)
                finally:
                    self.workitem = workitem
                self.assertIn(twl.DONE, started.stdout, started.stdout + started.stderr)
                turns = self.state()['turns']   # its own PLAN, EXEC review and gate
                self.assertEqual([(turn['role'], turn['phase']) for turn in turns[:2]],
                                 [('author', 'PLAN'), ('reviewer', 'PLAN')])
                self.assertIn(('gate', 'EXEC'), [(turn['role'], turn['phase']) for turn in turns])
                self.clean_workspace()

    def test_a_rejection_limit_hold_saved_by_the_release_before_is_reviewed_after_an_edit(self):
        launcher = self.released_launcher()
        for mode in (OFF, ON):
            with self.subTest(mode=mode[1]):
                self.run_dir, self.released = self.root / ('upgrade-' + mode[1]), launcher
                (self.workspace / 'sum_ints.py').write_text(
                    'def sum_ints(values):\n    if not all(type(x) is int for x in values):\n'
                    '        raise TypeError("ints only")\n    return sum(values)\n')
                done = self.run_coordinator(*mode, env=QUIET)
                self.assertIn(twl.DONE, done.stdout, done.stdout + done.stderr)
                for _ in range(rc.DEFAULT_MAX_REJECTIONS):   # the default cap, used up by ordinary repaired rejections
                    repaired = self.run_operator_action('reject', *mode, '--text', 'Check input validation.',
                                                        env={**QUIET, 'FAKE_AUTHOR_WRITE_NEW_TREE': '1'})
                    self.assertIn(twl.DONE, repaired.stdout, repaired.stdout + repaired.stderr)
                held = self.run_operator_action('reject', *mode, '--text', 'Check one more input.', env=QUIET)
                self.assertIn('HOLD: ' + LIMIT, held.stdout, held.stdout + held.stderr)
                saved = self.state()
                self.assertIs(saved['gate_ran'], True)   # what the release before saved at this HOLD
                held_at, self.released = saved['sequence'], None
                (self.workspace / 'sum_ints.py').write_text(   # upgraded: the operator's own change, then a plain resume
                    'def sum_ints(values):\n    if not all(type(x) is int for x in values):\n'
                    '        raise TypeError("integers only")\n    return sum(values)\n')
                resumed = self.run_operator_action('resume', *mode, env=QUIET)
                self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
                state = self.state()
                after = [(turn['role'], turn['phase']) for turn in state['turns'] if turn['sequence'] > held_at]
                self.assertEqual(after[:2], [('author', 'EXEC'), ('reviewer', 'EXEC')])
                self.assertNotIn(('gate', 'EXEC'), after)   # WI-GATE1: no re-gate after an upgrade either
                if mode is OFF:
                    self.assertEqual(state['approved_snapshot'], rc.git_snapshot(self.workspace)[0])
                else:
                    self.assertEqual(after[-1], ('reviewer', 'SECURITY'))
                self.clean_workspace()

    def test_a_gate_round_limit_hold_saved_by_the_release_before_reviews_the_repair_without_a_second_gate(self):
        launcher = self.released_launcher()
        for mode in (OFF, ON):
            with self.subTest(mode=mode[1]):
                self.run_dir, self.released = self.root / ('upgrade-gate-' + mode[1]), launcher
                env = {'FAKE_GATE_BLOCK_ONCE': str(self.run_dir) + '.blocked'}
                held = self.run_coordinator(*mode, '--max-exec-rounds', '1', env=env)
                self.assertIn('HOLD: EXEC round limit reached after adversarial gate', held.stdout, held.stdout + held.stderr)
                saved = self.state()
                # what the release before saved: the off route kept the blocking gate as run, the full lifecycle did not
                self.assertEqual((saved['gate_ran'], saved.get('force_gate_after_reject')),
                                 (True, False) if mode is OFF else (False, False))
                held_at, self.released = saved['sequence'], None
                resumed = self.run_operator_action('resume', *mode, '--max-exec-rounds', '1', '--add-rounds', '1', env=env)
                self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
                state = self.state()
                after = [turn for turn in state['turns'] if turn['sequence'] > held_at]
                self.assertEqual([(turn['role'], turn['phase']) for turn in after[:2]], [('author', 'EXEC'), ('reviewer', 'EXEC')])
                gates = [turn for turn in state['turns'] if turn['role'] == 'gate']
                self.assertEqual(len(gates), 1)   # WI-GATE1: the saved gate verdict stands; the reviewer checks the repair
                self.assertLessEqual(gates[0]['sequence'], held_at)
                if mode is OFF:
                    self.assertEqual(state['approved_snapshot'], rc.git_snapshot(self.workspace)[0])
                else:
                    self.assertEqual(after[-1]['phase'], 'SECURITY')
                blocker = [row for row in state['finding_ledger'] if row['source'] == 'adversarial-gate'
                           and row['severity'].upper() in ('HIGH', 'CRITICAL')]
                self.assertEqual([row['status'] for row in blocker], ['fixed'])
                self.clean_workspace()

    def test_a_gate_blocked_repair_the_release_before_held_is_reviewed_on_resume_without_a_second_gate(self):
        # V3110-GATE: the release before held the repair at the invocation cap; WI-GATE1: the gate is not run again
        launcher = self.released_launcher()
        for mode, cap in ((OFF, '5'), (ON, '6')):   # the cap: the gate's own turn, so the repair's author turn holds
            with self.subTest(mode=mode[1]):
                self.run_dir, self.released = self.root / ('upgrade-cap-' + mode[1]), launcher
                env = {'FAKE_GATE_BLOCK_ONCE': str(self.run_dir) + '.blocked'}
                held = self.run_coordinator(*mode, '--max-invocations', cap, env=env)
                self.assertIn('HOLD: invocation limit reached', held.stdout, held.stdout + held.stderr)
                saved = self.state()
                self.assertEqual((saved['next'], saved['turns'][-1]['role']), ('author', 'gate'))
                self.assertEqual((saved['gate_ran'], saved.get('force_gate_after_reject')),
                                 (True, False) if mode is OFF else (False, False))
                held_at, self.released = saved['sequence'], None
                resumed = self.run_operator_action('resume', *mode, '--max-invocations', '80', env=env)
                self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
                state = self.state()
                after = [turn for turn in state['turns'] if turn['sequence'] > held_at]
                self.assertEqual([(turn['role'], turn['phase']) for turn in after[:2]], [('author', 'EXEC'), ('reviewer', 'EXEC')])
                gates = [turn for turn in state['turns'] if turn['role'] == 'gate']
                self.assertEqual(len(gates), 1)   # WI-GATE1: the saved gate verdict stands; the reviewer checks the repair
                self.assertLessEqual(gates[0]['sequence'], held_at)
                if mode is OFF:
                    self.assertEqual(state['approved_snapshot'], rc.git_snapshot(self.workspace)[0])
                else:
                    self.assertEqual(after[-1]['phase'], 'SECURITY')
                self.clean_workspace()

    def test_a_run_whose_last_gate_approved_is_not_gated_again_on_resume(self):
        # the full lifecycle, saved by the release before after the repaired tree's gate approved: FINISH held at the cap
        self.run_dir, self.released = self.root / 'upgrade-approved', self.released_launcher()
        env = {'FAKE_GATE_BLOCK_ONCE': str(self.run_dir) + '.blocked'}
        held = self.run_coordinator(*ON, '--max-invocations', '10', env=env)
        self.assertIn('HOLD: invocation limit reached', held.stdout, held.stdout + held.stderr)
        saved = self.state()
        self.assertEqual([turn['role'] for turn in saved['turns'] if turn['role'] == 'gate'], ['gate', 'gate'])
        self.assertEqual(saved['turns'][-1]['answer']['verdict'], 'approve')
        held_at, self.released = saved['sequence'], None
        resumed = self.run_operator_action('resume', *ON, env=env)
        self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        state = self.state()
        self.assertEqual([turn for turn in state['turns'] if turn['sequence'] > held_at and turn['role'] == 'gate'], [])
        self.assertFalse(state.get('force_gate_after_reject'))

    def test_a_tree_the_gate_rejected_is_reviewed_not_gated_again_after_its_repair(self):
        for mode in (OFF, ON):
            for limit in (False, True):   # a round still left, or the gate FAIL at the round limit (WI-GATE1 R2: its fix rounds)
                with self.subTest(mode=mode[1], at_limit=limit):
                    self.run_dir = self.root / f'gate-repair-{mode[1]}-{limit}'
                    rounds = ('--max-exec-rounds', '1') if limit else ()
                    env = {'FAKE_GATE_BLOCK_ONCE': str(self.run_dir) + '.blocked'}
                    result = self.run_coordinator(*mode, *rounds, '--gate-recheck', 'off', env=env)
                    self.assertIn(twl.DONE, result.stdout, result.stdout + result.stderr)   # no HOLD: the extra round
                    state = self.state()
                    [gate] = [turn for turn in state['turns'] if turn['role'] == 'gate']
                    repair = [(turn['role'], turn['phase']) for turn in state['turns']
                              if turn['sequence'] > gate['sequence'] and turn['phase'] == 'EXEC']
                    self.assertEqual([turn for turn in repair if turn[0] != 'shadow'],
                                     [('author', 'EXEC'), ('reviewer', 'EXEC')])
                    self.assertEqual(state['gate_fail_round']['round'], 1)   # WI-GATE1 R2: the fix round, at the cap or not
                    if mode is OFF:
                        self.assertEqual(state['approved_snapshot'], rc.git_snapshot(self.workspace)[0])
                    blocker = [row for row in state['finding_ledger'] if row['source'] == 'adversarial-gate'
                               and row['severity'].upper() in ('HIGH', 'CRITICAL')]
                    self.assertEqual([row['status'] for row in blocker], ['fixed'])
                    self.clean_workspace()

    def test_security_classifies_tab_and_backslash_names(self):
        for index, (name, held) in enumerate((('notes\tdraft.txt', None), ('docs\\draft.md', None),
                                              ('keys\\id_rsa', 'HOLD: SECURITY sensitive paths: keys\\id_rsa (ssh-private-key)'))):
            with self.subTest(name=name):
                self.run_dir = self.root / f'name-{index}'
                (self.workspace / name).write_text('plain notes\n')   # an untracked file the run delivers
                result = self.run_coordinator(*ON)
                self.assertNotIn('unclassifiable', result.stdout, result.stdout + result.stderr)
                if held:
                    self.assertIn(held + '\n', result.stdout, result.stdout + result.stderr)
                else:
                    self.assertIn(twl.DONE, result.stdout, result.stdout + result.stderr)
                (self.workspace / name).unlink()

    def test_an_unclassifiable_name_names_exits_that_work(self):
        name = 'notes\ndraft.txt'   # a line break: still not classifiable
        reason = 'SECURITY sensitive paths: ' + name + ' (unclassifiable path)' + UNCLASSIFIABLE_EXIT
        for step in ('rename', 'remove', 'abort'):
            with self.subTest(step=step):
                self.run_dir = self.root / ('unclassifiable-' + step)
                (self.workspace / name).write_text('plain notes\n')
                held = self.run_coordinator(*ON)
                self.assertIn('HOLD: ' + reason, held.stdout, held.stdout + held.stderr)
                self.assertEqual(self.state()['hold_reason'], reason)
                if step == 'abort':
                    aborted = self.run_operator_action('abort', *ON)
                    self.assertIn('ABORTED', aborted.stdout, aborted.stdout + aborted.stderr)
                    (self.workspace / name).unlink()
                    continue
                if step == 'rename':
                    (self.workspace / name).rename(self.workspace / 'notes-draft.txt')
                else:
                    (self.workspace / name).unlink()
                epoch = self.state()['lifecycle']['epoch']
                resumed = self.run_operator_action('resume', *ON)
                self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
                self.assertGreater(self.state()['lifecycle']['epoch'], epoch)   # EXEC review and gate ran on the new tree
                self.clean_workspace()

    def test_the_plan_round_limit_advisory_exit_in_a_driven_run(self):
        # one PLAN round: the first advisory REVISE is already at the cap, so no advisory-only repair attempt is spent
        self.run_dir = self.root / 'plan-limit'
        done = self.run_coordinator(*OFF, '--adversarial-gate', 'off', '--max-plan-rounds', '1', '--max-exec-rounds', '1',
                                    env={'FAKE_PLAN_MINOR_REVISE': '1', 'FAKE_EXEC_STILL_OPEN': 'plan advisory'})
        self.assertIn(twl.DONE, done.stdout, done.stdout + done.stderr)
        state = self.state()
        self.assertEqual(state['plan_rounds'], 1)
        self.assertNotIn('PLAN', state.get('advisory_repair_attempts', {}))
        self.assertEqual([(r['reviewer_raw_verdict'], r['effective_verdict']) for r in state['review_verdicts']
                          if r['phase'] == 'PLAN'], [('REVISE', 'APPROVE_WITH_ADVISORY')])
        [row] = [row for row in state['finding_ledger'] if row['phase'] == 'PLAN']
        self.assertEqual((row['status'], row.get('advisory')), ('open', True))
        [author] = [t for t in state['turns'] if t['role'] == 'author' and t['phase'] == 'EXEC']
        prompt = (self.run_dir / 'evidence' / ('%03d-exec-author.prompt.txt' % author['sequence'])).read_text()
        self.assertIn(row['id'], prompt)
        self.assertIn('These findings are explicitly non-blocking.', prompt)


if __name__ == '__main__':
    unittest.main()

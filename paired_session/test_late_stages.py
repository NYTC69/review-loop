"""WI-LATE-STAGES (v3.36.0): fewer stages after the gate. No pr-test-analyzer or python-reviewer outside a report run,
no docs review, a passing test result for the tree that reaches DONE, no new changelog, and only owner decisions and
auto-split follow-ups in BACKLOG.md. Runs saved by v3.35.0 continue with a plain resume. Fake provider CLIs only."""
import hashlib
import json
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from paired_session import test_host_tests as th
from paired_session import test_worktree_lifecycle as twl

rc, DONE = twl.rc, twl.DONE
ON = ('--lifecycle-mode', 'on', '--max-invocations', '80')
REVIEW_ONLY = ('--review-only', *ON)
REPORT = ('--review-only', '--review-report', *ON)
DOCS_ENV = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md'}
HOST_ONLY = ('--host-tests', 'only')   # only the coordinator's runs count, and a docs change carries them
NARROW = 'Scope of this pass'
DECISION = '## 不阻塞、需要你决定'
OTHERS = '## 其余未关闭的发现'
RELEASED = '4b4549b'   # v3.35.0, the release before this change
RELEASED_MODULES = ('budget_policy', 'review_report', 'worktree_lifecycle')   # in import order, before coordinator
LAUNCHER = """import os, sys, types
sys.path[0] = {folder!r}
sys.argv[0] = __file__ = {module!r}
for name in {names!r}:
    loaded = types.ModuleType(name)
    loaded.__file__ = os.path.join({folder!r}, name + '.py')
    sys.modules[name] = sys.modules['paired_session.' + name] = loaded
    exec(compile(open(os.path.join({released!r}, name), encoding='utf-8').read(), loaded.__file__, 'exec'), loaded.__dict__)
exec(compile(open(os.path.join({released!r}, 'coordinator'), encoding='utf-8').read(), __file__, 'exec'))
"""


class LateHarness(th.HostHarness):
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in (*twl._HELPERS, 'setUp')})
    released = None   # the launcher path while the released coordinator drives the run

    def command(self, *extra):
        command = twl.trc.RealCoordinatorTests.command(self, *extra)
        if self.released:
            command[1] = str(self.released)
        return command

    def release_launcher(self):
        folder = self.root / 'released'
        folder.mkdir(exist_ok=True)
        for name in (*RELEASED_MODULES, 'coordinator'):
            shown = subprocess.run(['git', 'show', f'{RELEASED}:paired_session/{name}.py'], cwd=twl.trc.MODULE_PATH.parent,
                                   capture_output=True, text=True, encoding='utf-8')
            if shown.returncode:
                self.skipTest(f'{RELEASED} is unavailable (e.g. a shallow checkout)')
            (folder / name).write_text(shown.stdout, encoding='utf-8')
        launcher = self.root / 'released-launcher.py'
        module = twl.trc.MODULE_PATH.resolve()
        launcher.write_text(LAUNCHER.format(folder=str(module.parent), module=str(module), names=RELEASED_MODULES,
                                            released=str(folder)), encoding='utf-8')
        return launcher

    def saved_by_release(self, *flags, env=None):
        """Drive the run with v3.35.0; the current coordinator serves every later command."""
        self.released = self.release_launcher()
        try:
            return self.run_coordinator(*flags, env=env)
        finally:
            self.released = None

    def resume(self, *flags, env=None):
        return self.run_operator_action('resume', *flags, env=env)

    def assert_done(self, result):
        self.assertEqual(self.saved()['status'], 'DONE', result.stdout + result.stderr)

    def assert_held(self, result):
        self.assertEqual(self.saved()['status'], 'HOLD', result.stdout + result.stderr)

    def receipts(self, stage):
        return [row for row in self.saved()['lifecycle']['receipts'] if row['stage'] == stage]

    def order(self, after=0):
        return [(turn['role'], turn['phase']) for turn in self.saved()['turns'] if turn['sequence'] > after]

    def specialists(self):
        return self.receipts('POLISH-Q')[-1]['specialists']

    def existing_change(self):
        (self.workspace / 'sum_ints.py').write_text(
            'def sum_ints(values):\n    if not all(type(x) is int for x in values):\n'
            '        raise TypeError("ints only")\n    return sum(values)\n')

    def commit(self, name, text):
        (self.workspace / name).write_text(text)
        subprocess.run(['git', 'add', name], cwd=self.workspace, check=True)
        subprocess.run(['git', 'commit', '-qm', name], cwd=self.workspace, check=True)

    def prompts_with(self, marker):
        return [text for text in self.prompts().values() if marker in text]

    def assert_final_result(self):
        """The DONE tree has a passing result."""
        state = self.saved()
        co = self.in_process(*ON)
        self.assertEqual(self.tree(), state['approved_snapshot'])
        self.assertTrue(co._test_proof(state['approved_snapshot']), state['turns'][-1])


class TurnOrderTests(LateHarness, unittest.TestCase):
    def test_delivery_and_review_only_turn_order(self):
        for name, flags in (('delivery', ON), ('review-only', REVIEW_ONLY)):
            with self.subTest(run=name):
                if name == 'review-only':
                    self.tearDown_workspace()
                    self.run_dir = self.root / name
                    self.existing_change()
                done = self.run_coordinator(*flags, env=DOCS_ENV)
                self.assert_done(done)
                self.assertEqual(self.specialists(), ['code-reviewer', 'silent-failure-hunter'])
                order = self.order()
                writer = order.index(('author', 'DOCS'))
                self.assertEqual(order[writer + 1:], [('reviewer', 'SECURITY')])
                self.assertEqual([row['route'] for row in self.receipts('DOCS')], ['SECURITY'])
                self.assertIn('docs_approval', self.saved()['lifecycle'])
                specialists = self.prompts_with('Role: specialist ')
                self.assertEqual([NARROW in text for text in specialists], [name == 'delivery'] * 2)

    def test_only_delivery_specialists_are_narrowed(self):
        asked = 'Report every missing test and every naming problem.'
        focus = ('--quality-focus', asked)
        for name, flags in (('delivery', ON), ('review-only', REVIEW_ONLY), ('report', REPORT)):
            with self.subTest(run=name):
                self.tearDown_workspace()
                self.run_dir = self.root / name
                if name != 'delivery':
                    self.existing_change()
                done = self.run_coordinator(*flags, *focus, env=DOCS_ENV)
                self.assertEqual(self.saved()['status'], 'REPORTED' if name == 'report' else 'DONE', done.stdout + done.stderr)
                prompts = self.prompts_with('Role: specialist ')
                self.assertTrue(prompts)
                for prompt in prompts:
                    self.assertIn('Quality focus', prompt)
                    self.assertIn(asked, prompt)
                    if name != 'delivery':
                        self.assertNotIn(NARROW, prompt)
                        continue
                    scope = prompt[prompt.index(NARROW):]
                    self.assertGreater(prompt.index(NARROW), prompt.index(asked))
                    for words in ('only problems in correctness, data loss, security or money, whatever their severity',
                                  'Leave out style, naming, comments, missing tests and ideas for a refactoring',
                                  'overrides the agent body, the shared severity guidance and the operator quality guidance'):
                        self.assertIn(words, scope)

    def tearDown_workspace(self):
        subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.workspace, check=True)
        subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)

    def test_report_run_keeps_its_agents(self):
        self.existing_change()
        done = self.run_coordinator(*REPORT)
        self.assertEqual(self.saved()['status'], 'REPORTED', done.stdout + done.stderr)
        for name in ('python-reviewer', 'pr-test-analyzer', 'code-reviewer', 'silent-failure-hunter'):
            self.assertIn(name, self.specialists())
        self.assertFalse(self.prompts_with(NARROW))

    def test_no_changelog_without_the_file(self):
        subprocess.run(['git', 'rm', '-q', 'CHANGELOG.md'], cwd=self.workspace, check=True)
        subprocess.run(['git', 'commit', '-qm', 'no changelog'], cwd=self.workspace, check=True)
        for name, flags, writers in (('alone', (), 0), ('guide', ('--docs-allowlist', 'docs/guide.md'), 1)):
            with self.subTest(name):   # a missing changelog alone gives the docs writer nothing to do
                self.run_dir = self.root / name
                done = self.run_coordinator(*ON, *flags)
                self.assert_done(done)
                prompts = self.prompts_with('Role: docs writer')
                self.assertEqual(len(prompts), writers)
                for prompt in prompts:
                    self.assertIn('do not create a changelog', prompt)
                    self.assertNotIn('Add one entry', prompt)
                [docs] = self.receipts('DOCS')
                self.assertEqual((docs.get('writer_skipped', False), docs['route']), (not writers, 'SECURITY'))
                self.assertNotIn('budget_spent', docs)
                self.assertEqual(done.stdout.count('NOTE: CHANGELOG.md does not exist'), 1, done.stdout)
                self.assertFalse((self.workspace / 'CHANGELOG.md').exists())
                if not flags:
                    self.assert_final_result()
            subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.workspace, check=True)
            subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
        self.commit('CHANGELOG.md', '# Changes\n')
        self.run_dir = self.root / 'present'
        done = self.run_coordinator(*ON)
        self.assert_done(done)
        [writer] = self.prompts_with('Role: docs writer')
        self.assertIn('Add one entry', writer)
        self.assertNotIn('does not exist', done.stdout)

    def test_a_security_fix_without_a_touch_up_needs_four_calls(self):
        co = self.in_process(*ON)
        co.state['invocations_used'] = co.invocation_limit() - 4
        self.assertIn('needs 5 more invocations (4 left', co._security_author_block())
        (self.workspace / 'CHANGELOG.md').unlink()
        self.assertIsNone(co._security_author_block())

    def test_writer_outside_write_is_still_rolled_back(self):
        done = self.run_coordinator(*ON, env={**DOCS_ENV, 'FAKE_DOCS_CODE_ONCE': str(self.root / 'code')})
        self.assert_done(done)
        [docs] = self.receipts('DOCS')
        self.assertEqual((docs['rolled_back_outside'], docs['route']), (['sum_ints.py'], 'SECURITY'))
        self.assertNotIn('# docs comment fix', (self.workspace / 'sum_ints.py').read_text())

    def test_docs_only_fix_goes_to_security(self):
        self.assert_done(self.run_coordinator(*ON, env=DOCS_ENV))
        for blocked, route in ((False, 'SECURITY'), (True, 'EXEC')):
            with self.subTest(blocked=blocked):
                co = self.in_process(*ON)
                state = json.loads((self.run_dir / 'state.json').read_text())
                (self.workspace / 'CHANGELOG.md').write_text(f'# repaired {blocked}\n')
                co.state.update(status='ACTIVE', phase='EXEC', next='docs-review')
                co.state['lifecycle'].update(stage='EXEC', epoch=state['lifecycle']['epoch'] + 1, candidate_oid=None,
                                             pending=None, docs_only={'paths': ['CHANGELOG.md'], 'tree': self.tree()})
                rows = [{'id': 'F999', 'severity': 'MAJOR'}] if blocked else []
                sequence = co.state['sequence']
                with mock.patch.object(co, 'blocking_open_findings', return_value=rows):
                    co.worktree_docs_review_only_turn()
                self.assertEqual(co.state['sequence'], sequence)   # no model turn
                self.assertEqual(co.state['lifecycle']['receipts'][-1]['route'], route)
                self.assertEqual(co.state['next'], 'security' if route == 'SECURITY' else 'reviewer')


class FinalTreeTests(LateHarness, unittest.TestCase):
    def setUp(self):
        twl.WorktreeLifecycleActivationTests.setUp(self)
        self.add_check()

    def test_final_tree_has_a_passing_result(self):
        for name, mode in (('host', 'only'), ('off', 'off')):
            with self.subTest(host_tests=name):
                subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.workspace, check=True)
                subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
                self.run_dir = self.root / name
                done = self.run_coordinator(*ON, '--host-tests', mode, env=DOCS_ENV)
                self.assert_done(done)
                self.assert_final_result()
                security = self.prompts_with('Phase: SECURITY')[-1]
                self.assertEqual('Run this test command exactly as written' in security, mode == 'off')

    def test_final_tree_failure_goes_to_the_author(self):
        self.control(fail_once_if_docs='failed')
        done = self.run_coordinator(*ON, env=DOCS_ENV)   # the roles' results are of the tree before the docs writer
        self.assert_done(done)
        self.assertIn('TEST-FAILED', [row.get('route') for row in self.receipts('SECURITY')])
        self.assertIn(th.RUN_BY, self.prompts_with('Phase: EXEC')[-1] + done.stdout + json.dumps(self.saved()['finding_ledger']))
        [row] = [row for row in self.saved()['finding_ledger'] if row['source'] == 'test-failure']
        self.assertEqual(row['status'], 'fixed')
        self.assert_final_result()

    def test_final_host_run_unavailable_holds_and_resumes(self):
        co_flags = ON
        original = rc.Coordinator._run_host_test

        def unavailable(co, tree, prefix):
            if prefix == rc.FINAL_TEST_STOP:
                raise rc.HostTestUnavailable(prefix + ". The coordinator's host run did not finish")
            return original(co, tree, prefix)
        co = self.in_process(*co_flags, '--skip-probe')
        with mock.patch.dict('os.environ', DOCS_ENV), mock.patch.object(rc.Coordinator, '_run_host_test', unavailable):
            co.drive()
        self.assertEqual(co.state['status'], 'HOLD')
        self.assertTrue(co.state['hold_reason'].startswith(rc.FINAL_TEST_STOP), co.state['hold_reason'])
        self.assert_done(self.resume(*co_flags, env=DOCS_ENV))
        self.assert_final_result()

    def held_without_result(self):
        env = {**DOCS_ENV, 'FAKE_SECURITY_NO_TEST': '1'}
        held = self.run_coordinator(*ON, '--host-tests', 'off', env=env)
        self.assert_held(held)
        reason = self.saved()['hold_reason']
        self.assertTrue(reason.startswith(rc.FINAL_TEST_STOP), reason)
        self.assertIn('attach-verification', reason)
        self.assertIn('withdraw-findings', reason)
        return env

    def security_turns(self):
        return len(self.turns('reviewer', 'SECURITY'))

    def test_no_final_result_stops(self):
        self.held_without_result()
        self.assertEqual(self.receipts('SECURITY'), [])

    def test_resume_without_evidence_reviews_again(self):
        env = self.held_without_result()
        self.assert_held(self.resume(*ON, '--host-tests', 'off', env=env))
        self.assertEqual(self.security_turns(), 2)
        self.assert_done(self.resume(*ON, '--host-tests', 'off', env=DOCS_ENV))
        self.assertEqual(self.security_turns(), 3)
        self.assert_final_result()

    def test_attached_result_or_waiver_settles_the_stop(self):
        for name in ('attached', 'waived'):
            with self.subTest(settled_by=name):
                subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.workspace, check=True)
                subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
                self.run_dir = self.root / name
                env = self.held_without_result()
                if name == 'attached':
                    log = self.root / 'attached.log'
                    log.write_text('Ran 1 test\nOK\n')
                    settled = self.run_operator_action('attach-verification', *ON, '--command', 'python3 -m unittest',
                                                       '--exit-code', '0', '--log', str(log), '--log-sha256',
                                                       hashlib.sha256(log.read_bytes()).hexdigest(), '--note', 'host run')
                else:
                    command = self.command(*ON, '--reason', 'the sandbox cannot run it', '--skip-probe')
                    command[2] = 'withdraw-findings'
                    issued = subprocess.run([*command, '--intent-only'], cwd=self.root, capture_output=True, text=True)
                    settled = subprocess.run([*command, '--expect', json.loads(issued.stdout)['digest']], cwd=self.root,
                                             capture_output=True, text=True)
                self.assertEqual(settled.returncode, 0, settled.stdout + settled.stderr)
                self.assert_done(self.resume(*ON, '--host-tests', 'off', env=env))
                self.assertEqual(self.security_turns(), 1)
                if name == 'waived':
                    self.run_operator_action('accept', *ON, '--reason', 'ok')
                    self.assertIn('该树上的配置测试未经验证', (self.run_dir / 'delivery-report.md').read_text())

    def test_docs_changes_carry_the_result(self):
        self.commit('CHANGELOG.md', '# Changes\n')
        done = self.run_coordinator(*ON, *HOST_ONLY, env=DOCS_ENV)
        self.assert_done(done)
        [docs] = self.receipts('DOCS')
        self.assertTrue(docs['opv_carried'])
        self.assertEqual(self.calls(), 1)   # the EXEC approval's run; the writer's docs change needs no second one
        self.assert_final_result()
        records = [row for row in self.saved()['operator_verifications'] if row['status'] == 'current']
        self.assertEqual([row['tree_sha256'] for row in records][-1], self.saved()['approved_snapshot'])

    def test_touch_up_carries_the_result(self):
        self.commit('CHANGELOG.md', '# Changes\n')
        done = self.run_coordinator(*ON, *HOST_ONLY, env={**DOCS_ENV, 'FAKE_DOCS_TOUCHUP_WRITE': '1',
                                              'FAKE_SPECIALIST_BLOCK': 'code-reviewer', 'FAKE_SPECIALIST_SECURITY': '1',
                                              'FAKE_SECURITY_KEEP_OPEN_ONCE': str(self.root / 'keep')})
        self.assert_done(done)
        touched = [row for row in self.receipts('DOCS') if row.get('touchup') and row.get('docs_paths')]
        self.assertTrue(touched, done.stdout)
        self.assertTrue(touched[-1]['opv_carried'])
        self.assertEqual(self.calls(), 2)   # the first tree and the security fix; neither docs change needs a run
        self.assert_final_result()

    def test_tree_change_during_final_test(self):
        original = rc.Coordinator._run_host_test

        def changed(co, tree, prefix):
            if prefix == rc.FINAL_TEST_STOP and not (self.root / 'changed').exists():
                (self.root / 'changed').write_text('once\n')
                (self.workspace / 'sum_ints.py').write_text((self.workspace / 'sum_ints.py').read_text() + '# operator\n')
                raise rc.HostTestTreeChanged(rc.HOST_TEST_TREE_CHANGED)
            return original(co, tree, prefix)
        co = self.in_process(*ON, '--skip-probe')
        with mock.patch.dict('os.environ', DOCS_ENV), \
                mock.patch.object(rc.Coordinator, '_run_host_test', changed):
            co.drive()
        self.assertEqual(co.state['status'], 'DONE', co.state.get('hold_reason'))
        self.assertTrue(co.state['lifecycle']['security_fix_history'])
        self.assertIn('# operator', (self.workspace / 'sum_ints.py').read_text())
        self.assert_final_result()

    def test_spent_docs_cap_still_needs_a_result(self):
        original = rc.Coordinator._worktree_run_cap
        co = self.in_process(*ON, '--host-tests', 'off', '--skip-probe')
        with mock.patch.dict('os.environ', {'FAKE_SECURITY_NO_TEST': '1'}), \
                mock.patch.object(rc.Coordinator, '_worktree_run_cap',
                                  lambda self_, stage: 0 if stage == 'DOCS' else original(self_, stage)):
            co.drive()
        [docs] = [row for row in co.state['lifecycle']['receipts'] if row['stage'] == 'DOCS']
        self.assertTrue(docs['budget_spent'])
        self.assertNotIn(('author', 'DOCS'), self.order())
        self.assertEqual(co.state['status'], 'DONE', co.state.get('hold_reason'))   # the EXEC tree is unchanged
        self.assert_final_result()

    def test_off_and_done_runs_are_unchanged(self):
        self.assert_done(self.run_coordinator('--lifecycle-mode', 'off', '--shadow', 'off'))
        self.assertNotIn(('reviewer', 'SECURITY'), self.order())
        subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.workspace, check=True)
        subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
        self.run_dir = self.root / 'done'
        self.assert_done(self.saved_by_release(*ON, env=DOCS_ENV))
        turns = len(self.saved()['turns'])
        resumed = self.resume(*ON)
        self.assertIn('DONE', resumed.stdout, resumed.stdout + resumed.stderr)
        self.assertEqual(len(self.saved()['turns']), turns)


class BacklogTests(LateHarness, unittest.TestCase):
    def plan(self, rows, ledger, existing=None):
        backlog = self.workspace / 'BACKLOG.md'
        if existing is None:
            backlog.unlink(missing_ok=True)
        else:
            backlog.write_text(existing)
        co = self.in_process(*ON)
        co.state.update(backlog=rows, finding_ledger=ledger)
        co.run_dir.mkdir(parents=True, exist_ok=True)
        return co._repo_backlog_plan()

    def test_accept_publishes_only_owner_work(self):
        small = {'source': 'specialist:code-reviewer', 'phase': 'POLISH-Q', 'sequence': 1, 'severity': 'MINOR',
                 'file': 'a.py', 'summary': 'small thing', 'failure_scenario': ''}
        decision = {**small, 'summary': 'owner decides', 'priority': 'P1'}
        split = {**small, 'source': 'auto-split by rule', 'summary': 'split follow-up', 'id': 'WI-EXEC-1', 'severity': ''}
        for existing in (None, '# Backlog\n\n## P1\n\n## P2\n'):
            with self.subTest(existing=existing):
                self.assertIsNone(self.plan([small], [], existing))
                text = self.plan([small, decision, split], [], existing)['text']
                self.assertNotIn('small thing', text)
                self.assertLess(text.index('owner decides'), text.index('split follow-up'))
                self.assertEqual(self.plan([decision], [], text), None)   # a replayed accept adds nothing

    def accept_after(self, env, auto_commit):
        flags = (*ON, *(['--config', str(self.operator)] if auto_commit else []))
        self.assert_done(self.run_coordinator(*flags, env=env))
        accepted = self.run_operator_action('accept', *flags, '--reason', 'ok')
        self.assertEqual(accepted.stdout.strip().splitlines()[-1], 'ACCEPTED', accepted.stdout + accepted.stderr)
        return (self.run_dir / 'delivery-report.md').read_text()

    def test_accept_of_a_run(self):
        self.operator = self.root / 'operator.json'
        self.operator.write_text(json.dumps({'auto_commit': True}))
        small = {'FAKE_SPECIALIST_BLOCK': 'code-reviewer', 'FAKE_SPECIALIST_SEVERITY': 'MINOR'}
        for name, env, auto_commit in (('small', small, False), ('small-commit', small, True),
                                       ('decision', {'FAKE_SPECIALIST_BLOCK': 'code-reviewer'}, True),
                                       ('decision-tree', {'FAKE_SPECIALIST_BLOCK': 'code-reviewer'}, False)):
            with self.subTest(name=name):
                subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.workspace, check=True)
                subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
                self.run_dir = self.root / name
                report = self.accept_after(env, auto_commit)
                backlog = self.workspace / 'BACKLOG.md'
                if name.startswith('small'):
                    self.assertFalse(backlog.exists())
                    self.assertIn(OTHERS, report)
                    self.assertIn('### specialist:code-reviewer\n- F', report)
                    self.assertIn('specialist blocker', (self.run_dir / 'backlog.md').read_text())
                else:
                    self.assertIn('- [P1 needs owner decision] specialist blocker', backlog.read_text())
                    self.assertIn(DECISION, report)
                    self.assertNotIn(OTHERS, report)


class SavedRunTests(LateHarness, unittest.TestCase):
    def docs_reviews(self):
        return len(self.turns('reviewer', 'DOCS'))

    def test_saved_docs_runs_resume(self):
        block = {**DOCS_ENV, 'FAKE_DOCS_REVIEW_BLOCK': '1'}
        for name, env, flags in (
                ('writer', {**DOCS_ENV, 'FAKE_DOCS_HOLD': '1'}, ON),
                ('in-review', {**DOCS_ENV, 'FAKE_DOCS_REVIEW_NO_TEST': '1'}, (*ON, '--host-tests', 'off')),
                ('revise', {**block, 'FAKE_DOCS_FAIL_ONCE': str(self.root / 'unused')}, ON),
                ('reviewed', {**DOCS_ENV, 'FAKE_SECURITY_MINOR_ONCE': str(self.root / 'minor')}, ON)):
            with self.subTest(saved=name):
                subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.workspace, check=True)
                subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
                self.run_dir = self.root / name
                if name == 'revise':
                    (self.root / 'unused').write_text('the writer does not fail\n')
                    env = {**block, 'FAKE_RATE_LIMIT': '1', 'FAKE_RATE_LIMIT_MATCH': 'The fresh docs review of the current'}
                    flags = (*ON, '--max-rate-limit-wait', '0')
                if name == 'reviewed':
                    env = {**DOCS_ENV, 'FAKE_RATE_LIMIT': '1', 'FAKE_RATE_LIMIT_MATCH': 'Phase: SECURITY'}
                    flags = (*ON, '--max-rate-limit-wait', '0')
                held = self.saved_by_release(*flags, env=env)
                self.assert_held(held)
                reviews, sequence = self.docs_reviews(), self.saved()['sequence']
                writers = [row for row in self.turns('author', 'DOCS') if row.get('error_kind') != 'rate_limited']
                self.assertEqual(reviews > 0, name != 'writer')
                # the saved run's docs reviews take nothing from the writer's cap
                self.assertEqual(self.in_process(*flags)._stage_calls('DOCS'), len(writers))
                self.assert_done(self.resume(*flags, env=DOCS_ENV))
                self.assertEqual(self.docs_reviews(), reviews)
                self.assertNotIn(('reviewer', 'DOCS'), self.order(sequence))

    def test_saved_rate_limit_wait_of_a_dropped_turn(self):
        """A run stopped while it slept on a quota wait keeps the wait; the held run here is given that wait."""
        for name, match in (('docs-review', 'Role: docs reviewer'), ('specialist', 'Role: specialist pr-test-analyzer')):
            with self.subTest(dropped=name):
                subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.workspace, check=True)
                subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
                self.run_dir = self.root / name
                flags = (*ON, '--max-rate-limit-wait', '0')
                self.assert_held(self.saved_by_release(*flags, env={**DOCS_ENV, 'FAKE_RATE_LIMIT': '1',
                                                                    'FAKE_RATE_LIMIT_MATCH': match}))
                state = self.saved()
                turn = state['turns'][-1]
                dispatch = {'next': state['next'], 'role': 'reviewer', 'phase': turn['phase'], 'fresh': True,
                            'vendor': 'claude', 'request_id': (state['lifecycle']['pending'] or {}).get('request_id')}
                if name == 'specialist':
                    dispatch.update(specialist='pr-test-analyzer', tool_attempt=1)
                state['rate_limit_wait'] = {'dispatch': dispatch, 'rejected_sequence': turn['sequence'],
                                            'retry_at': '2026-01-01T00:00:00+00:00', 'backoff_count': 1}
                (self.run_dir / 'state.json').write_text(json.dumps(state))
                done = self.resume(*flags, env=DOCS_ENV)
                self.assert_done(done)
                self.assertNotIn('rate_limit_wait', self.saved())

    def test_saved_in_flight_review(self):
        self.assert_held(self.saved_by_release(*ON, '--host-tests', 'off',
                                               env={**DOCS_ENV, 'FAKE_DOCS_REVIEW_NO_TEST': '1'}))
        state = self.saved()
        turn = next(row for row in reversed(state['turns']) if row['phase'] == 'DOCS' and row['role'] == 'reviewer')
        gone = subprocess.Popen([twl.trc.sys.executable, '-c', 'pass'])
        gone.wait()
        state.update(status='ACTIVE', hold_reason='', active={**turn, 'pid': gone.pid, 'job': 'gone'})
        (self.run_dir / 'state.json').write_text(json.dumps(state))
        refused = self.resume(*ON, '--host-tests', 'off', env=DOCS_ENV)
        self.assertIn('--retry-uncertain', self.saved()['hold_reason'], refused.stdout + refused.stderr)
        done = self.resume(*ON, '--host-tests', 'off', '--retry-uncertain', env=DOCS_ENV)
        self.assert_done(done)
        self.assertEqual(self.docs_reviews(), 1)

    def test_saved_retired_findings_block_nothing(self):
        flags = (*ON, '--max-rate-limit-wait', '0')
        stop = {**DOCS_ENV, 'FAKE_RATE_LIMIT': '1', 'FAKE_RATE_LIMIT_MATCH': 'Phase: SECURITY'}
        for name, env, source in (
                ('analyzer', {'FAKE_SPECIALIST_BLOCK': 'pr-test-analyzer'}, 'specialist:pr-test-analyzer'),
                ('analyzer-security', {'FAKE_SPECIALIST_BLOCK': 'python-reviewer', 'FAKE_SPECIALIST_SECURITY': '1'},
                 'specialist:python-reviewer'),
                ('docs-security', {'FAKE_DOCS_REVIEW_BLOCK': '1', 'FAKE_DOCS_SECURITY': '1'},
                 'docs-reviewer')):
            with self.subTest(row=name):
                subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.workspace, check=True)
                subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
                self.run_dir = self.root / name
                self.assert_held(self.saved_by_release(*flags, env={**stop, **env}))
                done = self.resume(*flags, env=DOCS_ENV)
                self.assert_done(done)
                rows = [row for row in self.saved()['finding_ledger'] if row['source'] == source and row['status'] == 'open']
                self.assertTrue(rows)
                for row in rows:
                    self.assertEqual(row['retired'], 'decide')
                    self.assertNotIn(f"- {row['id']}:", self.prompts_with('Phase: SECURITY')[-1])
                    self.assertIn(row['id'], (self.run_dir / 'open-findings.md').read_text().split(DECISION)[1])

    def test_saved_review_only_fix_leg(self):
        self.existing_change()
        held = self.saved_by_release(*REVIEW_ONLY, env={'FAKE_SPECIALIST_BLOCK': 'python-reviewer',
                                                        'FAKE_AUTHOR_NO_REJECTION_CHANGE': '1',
                                                        'FAKE_AUTHOR_WRITE_NEW_TREE': ''})
        self.assert_held(held)
        self.assertEqual(self.saved()['lifecycle']['stage'], 'POLISH-Q')
        sequence = self.saved()['sequence']
        done = self.resume(*REVIEW_ONLY, env=DOCS_ENV)
        self.assert_done(done)
        after = [text for name, text in self.prompts().items() if int(name.split('-')[0]) > sequence]
        self.assertFalse([text for text in after if 'Role: specialist python-reviewer' in text])

    def test_retired_row_absorbs_no_new_claim(self):
        co = self.in_process(*ON)
        claim = {'severity': 'MAJOR', 'file': 'a.py:3', 'summary': 'wrong total', 'category': 'correctness'}
        minor = {'severity': 'MINOR', 'file': 'b.py:7', 'summary': 'rounds down', 'category': 'correctness'}
        co.record_findings('specialist:python-reviewer', 'POLISH-Q', 1, [claim, minor])
        co._retire_dropped_roles()
        co.record_findings('specialist:code-reviewer', 'POLISH-Q', 2, [claim])
        co.record_findings('specialist:silent-failure-hunter', 'POLISH-Q', 2, [minor])
        old, old_minor, new, new_minor = co.state['finding_ledger']
        self.assertEqual([(row['retired'], row['owner_role']) for row in (old, old_minor)],
                         [('decide', 'specialist:python-reviewer'), ('report', 'specialist:python-reviewer')])
        self.assertEqual([new['owner_role'], new_minor['owner_role']],
                         ['specialist:code-reviewer', 'specialist:silent-failure-hunter'])
        self.assertFalse([row for row in (new, new_minor) if 'retired' in row])
        co._backlog_open_nonblocking()
        self.assertIn('specialist:silent-failure-hunter', [row['source'] for row in co.state['backlog']])


if __name__ == '__main__':
    unittest.main()

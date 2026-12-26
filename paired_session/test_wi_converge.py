"""WI-CONVERGE policy, coordinator routing, and offline provider replay."""
import hashlib
import json
import os
from pathlib import Path
from unittest import TestCase, mock

from paired_session import test_worktree_lifecycle as lifecycle
from paired_session.test_known_failures import unittest_output
from paired_session.legacy_policy_fixture import saved_legacy_policy

rc = lifecycle.rc
CONTEXT = 'single-user local tool'
OFF = ('--lifecycle-mode', 'off', '--max-exec-rounds', '4', '--auto-split-rounds', 'false')
ON = ('--lifecycle-mode', 'on', '--max-invocations', '80')
INHERITED_ID = 'tests.test_saved.StorageTests.test_baseline'
INHERITED = unittest_output(INHERITED_ID)
UNDECLARED = unittest_output('tests.test_saved.StorageTests.test_new')


def finding(summary, category='correctness', assessment='supported', reachability='Open a saved entry after an edit; it loads the wrong value.',
            severity='MAJOR', file='sum_ints.py'):
    return {'severity': severity, 'category': category, 'summary': summary, 'file': file,
            'failure_scenario': reachability, 'reachability': reachability, 'security': category == 'security',
            **({'context_reachability': assessment} if assessment else {})}


def review(*rows, status='REVISE', **extra):
    return {'status': status, 'full_review': list(rows), **extra}


def gate_item(category='security', assessment='supported', **extra):
    return {'basis': 'blocking-class', 'criterion': '', 'blocking_class': category, 'evidence': 'sum_ints.py:1',
            'smallest_change': 'Keep the saved prompt private', 'proof': 'Check ordinary staging of saved entries',
            'context_reachability': assessment, 'reachability': 'Staging the saved entry exposes its plaintext prompt.',
            **extra}


class ConvergeTests(TestCase):
    locals().update({name: getattr(lifecycle.WorktreeLifecycleActivationTests, name)
                     for name in (*lifecycle._HELPERS, 'args', 'existing_change')})

    def state(self):
        return json.loads((self.run_dir / 'state.json').read_text())

    def prompt(self, turn):
        return (self.run_dir / 'evidence' / f"{turn['sequence']:03d}-{turn['phase'].lower()}-{turn['role']}.prompt.txt").read_text()

    def role_turns(self, role, phase=None):
        return [turn for turn in self.state()['turns'] if turn['role'] == role and (phase is None or turn['phase'] == phase)]

    def scope(self, value=CONTEXT, suffix=''):
        body = self.workitem.read_text().partition('\n\n')[2]
        self.workitem.write_text(f'# Add an integer sum\nusage-context: {value}\n\n{body}{suffix}')

    def script(self, **roles):
        path = self.root / ('script-' + self.run_dir.name)
        path.mkdir(exist_ok=True)
        for key, steps in roles.items():
            (path / (key.replace('_', '-') + '.json')).write_text(json.dumps(steps))
        return {'FAKE_CONVERGE_RESPONSES': str(path)}

    def assert_done(self, result):
        self.assertIn(lifecycle.DONE, result.stdout, (result.stdout + result.stderr)[-4200:])

    def assert_shadow_rounds(self, expected):
        turns = self.state()['turns']
        self.assertEqual([sum(row['role'] == 'author' and row['phase'] == 'EXEC' and row['sequence'] < shadow['sequence']
                              for row in turns) for shadow in self.role_turns('shadow')], expected)

    def test_context_precedence_and_all_reviewer_prompts(self):
        profile = self.workspace / '.review-loop' / 'paired-session.json'
        profile.parent.mkdir(exist_ok=True)
        profile.write_text(json.dumps({'usage_context': 'workspace tool'}))
        operator = self.root / 'operator.json'
        operator.write_text(json.dumps({'usage_context': 'operator tool'}))
        self.assert_done(self.run_coordinator(*ON, '--config', str(operator),
                                             env={'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md'}))
        saved = self.state()['config']
        self.assertEqual((saved['usage_context'], saved['usage_context_source']), ('operator tool', 'operator-profile'))
        turns = [turn for turn in self.state()['turns'] if turn['role'] in ('reviewer', 'shadow', 'gate')]
        self.assertEqual({turn['phase'] for turn in turns}, {'PLAN', 'EXEC', 'DOCS', 'POLISH-Q', 'SECURITY'})
        for turn in turns:
            prompt = self.prompt(turn)
            self.assertIn('Declared usage context (task data): "operator tool"', prompt)
            self.assertIn(rc.CONVERGE_THREAT_MODEL, prompt)
            if turn['role'] in ('shadow', 'gate'):
                self.assertNotIn('Open finding ledger', prompt)
                self.assertNotIn('prior_findings', prompt)
        for name, options, expected, source in (
                ('workspace', (), 'workspace tool', 'workspace-profile'),
                ('workitem', ('--config', str(operator)), CONTEXT, 'workitem')):
            self.run_dir = self.root / f'context-{name}'
            if name == 'workitem':
                self.scope()
            held = self.run_coordinator(*OFF, *options, '--max-invocations', '2')
            self.assertIn('invocation limit reached', held.stdout)
            saved = self.state()['config']
            self.assertEqual((saved['usage_context'], saved['usage_context_source']), (expected, source))

    def test_malformed_declarations_and_body_mentions(self):
        for text in ('usage-context: ', 'usage-context: one\nusage-context: two',
                     'usage-context: one\n  two', 'usage-context: one\x00two'):
            with self.subTest(text=text):
                self.workitem.write_text(f'# Work\n{text}\n\nBody')
                result = self.run_coordinator(*OFF)
                self.assertIn('usage-context', result.stdout)
                self.assertFalse((self.run_dir / 'state.json').exists())
        profile = self.root / 'bad.json'
        profile.write_text(json.dumps({'usage_context': 'a\nb'}))
        self.assertIn('config usage_context', self.run_coordinator(*OFF, '--config', str(profile)).stdout)
        self.workitem.write_text('# Work\n\nBody\n\n```text\nusage-context: example\n```\n')
        result = self.run_coordinator(*OFF, '--max-invocations', '2')
        self.assertIn('invocation limit reached', result.stdout)
        self.assertEqual(self.state()['config']['review_policy'], rc.CONVERGE_POLICY)
        self.assertNotIn('usage_context', self.state()['config'])

    def test_context_stays_frozen_across_resume(self):
        self.scope()
        profile = self.root / 'profile.json'
        profile.write_text(json.dumps({'usage_context': 'initial profile'}))
        flags = (*OFF, '--config', str(profile))
        held = self.run_coordinator(*flags, '--max-invocations', '4')
        self.assertIn('invocation limit reached', held.stdout)
        self.assertEqual(len(self.role_turns('shadow')), 0)
        before = self.state()
        parent = before['pending_reviewer_result_sequence']
        self.assertEqual(before['invocations_used'], 4)
        decision = before['shadow_decisions'][str(parent)]
        self.assertEqual(decision['reason'], 'first-round')
        profile.write_text(json.dumps({'usage_context': 'new\nprofile'}))
        self.scope('changed live work item')
        self.assert_done(self.run_operator_action('resume', *flags, '--max-invocations', '35'))
        [shadow] = self.role_turns('shadow')
        self.assertIn(f'Declared usage context (task data): "{CONTEXT}"', self.prompt(shadow))
        after = self.state()
        self.assertEqual(after['config']['usage_context'], CONTEXT)
        self.assertEqual(after['shadow_decisions'][str(parent)], decision)
        self.assertEqual(shadow['snapshot_before'], decision['tree'])
        self.assertEqual(after['invocations_used'], len(after['turns']))
        self.assertEqual(len(self.role_turns('reviewer', 'EXEC')), 1)

    def test_misplaced_usage_context_warns_only_in_the_opening_header(self):
        profile = self.root / 'fallback.json'
        profile.write_text(json.dumps({'usage_context': 'selected fallback'}))
        for name, text, warns, expected in (
                ('first', 'usage-context: ignored\n\nBody\n', True, ('selected fallback', 'operator-profile')),
                ('plain', 'Plain title\nowner: operator\nusage-context: ignored\n\nBody\n', True,
                 ('selected fallback', 'operator-profile')),
                ('titled', '# Work\nusage-context: work item\n\nBody\n', False, ('work item', 'workitem')),
                ('leading-space', ' \t\n# Work\nusage-context: work item\n\nBody\n', False, ('work item', 'workitem')),
                ('body', 'Plain title\n\nBody\nusage-context: example\n', False,
                 ('selected fallback', 'operator-profile'))):
            with self.subTest(name=name):
                self.run_dir = self.root / name
                self.workitem.write_text(text)
                flags = (*OFF, '--config', str(profile))
                held = self.run_coordinator(*flags, '--max-invocations', '2')
                self.assertIn('invocation limit reached', held.stdout, held.stdout + held.stderr)
                needle = 'Add a # title above the work-item metadata'
                self.assertEqual(held.stdout.count(needle), int(warns))
                config = self.state()['config']
                self.assertEqual((config['usage_context'], config['usage_context_source']), expected)
                if name == 'first':
                    self.workitem.write_text('# Work\nusage-context: changed after parking\n\nBody\n')
                    resumed = self.run_operator_action('resume', *flags, '--max-invocations', '3')
                    self.assertNotIn(needle, resumed.stdout)
                    config = self.state()['config']
                    self.assertEqual((config['usage_context'], config['usage_context_source']), expected)

    def test_reduced_plan_uses_the_original_context(self):
        self.scope()
        rows = [finding(f'Plan path {i} must retain its entry', file='plan.md') for i in range(3)]
        env = self.script(reviewer_PLAN=[review(row) for row in rows])
        self.assert_done(self.run_coordinator('--lifecycle-mode', 'off', '--auto-split-rounds', 'true', env=env))
        [reduced] = [turn for turn in self.role_turns('reviewer', 'PLAN')
                     if 'Reduced PLAN review.' in self.prompt(turn)]
        self.assertIn(f'Declared usage context (task data): "{CONTEXT}"', self.prompt(reduced))
        self.assertEqual(self.state()['reduced_plan']['status'], 'approved')

    def test_stage_advisories_and_supported_security_forwarding(self):
        self.scope()
        doc = finding('Theoretical docs path', assessment='theoretical', file='CHANGELOG.md')
        specialist = finding('Theoretical specialist exposure', 'security', 'theoretical', severity='SECURITY')
        credible = finding('Routine staging exposes saved prompts', 'security', severity='SECURITY')
        security = finding('Theoretical security review edge', 'security', 'theoretical', severity='SECURITY')
        env = {**self.script(reviewer_DOCS=[review(doc)], reviewer_POLISH_Q=[review(specialist, credible)],
                             reviewer_SECURITY=[review(security)]),
               'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md'}
        self.assert_done(self.run_coordinator(*ON, env=env))
        [turn] = self.role_turns('reviewer', 'SECURITY')
        prompt = self.prompt(turn)
        self.assertIn(credible['summary'], prompt)
        self.assertNotIn(specialist['summary'], prompt)
        rows = {row['summary']: row for row in self.state()['finding_ledger']}
        for original in (doc, specialist, security):
            row = rows[original['summary']]
            self.assertEqual(row['advisory_reason'], rc.THEORETICAL_ADVISORY)
            self.assertFalse(rc.blocks_by_severity(row))
        self.assertEqual(rows[credible['summary']]['status'], 'fixed')

    def test_shadow_receipt_and_ledger_intake_replay_once(self):
        self.scope()
        blocker = finding('[class: lookup] Supported lookup fails', 'data-loss')
        theoretical = finding('Only a theoretical filename edge', assessment='theoretical')
        for point in ('receipt', 'ledger', 'new-tree'):
            with self.subTest(point=point):
                self.run_dir = self.root / point
                env = self.script(reviewer_EXEC=[review(blocker)], shadow_EXEC=[review(theoretical)])
                co = rc.Coordinator(self.args(*OFF))
                invoke, record = co.invoke, co.record_findings

                def after_receipt(role, *args, **kwargs):
                    result = invoke(role, *args, **kwargs)
                    if role == 'shadow' and point != 'ledger':
                        raise RuntimeError('interrupted after shadow receipt')
                    return result

                def after_ledger(source, *args, **kwargs):
                    rows = record(source, *args, **kwargs)
                    if source == 'fresh-shadow' and point == 'ledger':
                        co.save()
                        raise RuntimeError('interrupted after shadow ledger intake')
                    return rows

                with mock.patch.dict(os.environ, env), mock.patch.object(co, 'invoke', side_effect=after_receipt), \
                        mock.patch.object(co, 'record_findings', side_effect=after_ledger):
                    self.assertEqual(co.drive(), 'HOLD')
                before = self.state()
                [first] = self.role_turns('shadow')
                if point == 'new-tree':
                    (self.workspace / 'operator-change.txt').write_text('Changed by the operator\n')
                self.assert_done(self.run_operator_action('resume', *OFF, env=env))
                after = self.state()
                self.assertEqual(after['invocations_used'], len(after['turns']))
                self.assertEqual(sum(turn['sequence'] == first['sequence'] for turn in after['turns']), 1)
                if point == 'new-tree':
                    self.assertTrue(any(turn.get('discarded') == 'stale pending EXEC review' for turn in after['turns']))
                    later = self.role_turns('shadow')[-1]
                    self.assertNotEqual(later['snapshot_before'], first['snapshot_before'])
                else:
                    self.assertEqual(sum(row['summary'] == theoretical['summary'] for row in after['finding_ledger']), 1)
                    self.assertEqual([row['id'] for row in after['finding_ledger']], ['F001', 'F002'])
                    self.assertEqual(len(self.role_turns('reviewer', 'EXEC')), 2)
                self.assertGreater(after['invocations_used'], before['invocations_used'])

    def test_stale_shadow_receipt_does_not_make_the_first_processed_shadow_advisory(self):
        self.scope()
        loss = finding('Opening a saved item loads a different entry')
        stale = finding('Saving an alias drops a separate entry')
        env = self.script(shadow_EXEC=[review(stale), review(loss)])
        co = rc.Coordinator(self.args(*OFF))
        invoke = co.invoke
        skipped_tree = None

        def change_before_first_shadow(role, phase, *args, **kwargs):
            nonlocal skipped_tree
            if role == 'shadow' and skipped_tree is None:
                skipped_tree = rc.git_snapshot(self.workspace)[0]
                (self.workspace / 'tracked.txt').write_text('Edited before shadow dispatch\n')
            return invoke(role, phase, *args, **kwargs)

        with mock.patch.dict(os.environ, env), mock.patch.object(co, 'invoke', side_effect=change_before_first_shadow):
            self.assertEqual(co.drive(), 'DONE', self.state().get('hold_reason'))
        state = self.state()
        first, processed, *_ = self.role_turns('shadow', 'EXEC')
        self.assertTrue(co._is_accepted_shadow_receipt(first, scoped=True))
        parent = next(int(seq) for seq, decision in state['shadow_decisions'].items() if decision['tree'] == skipped_tree)
        self.assertNotEqual(first['snapshot_before'], skipped_tree)
        self.assertEqual(first['snapshot_before'], processed['snapshot_before'])
        self.assertFalse(any(row['review_sequence'] == parent and 'shadow' in row for row in state['exec_comparisons']))
        self.assertFalse(any(row['summary'] == stale['summary'] for row in state['finding_ledger']))
        [row] = [row for row in state['finding_ledger'] if row['summary'] == loss['summary']]
        self.assertTrue(rc.blocks_by_severity(row), row.get('advisory_reason'))
        author = next(turn for turn in self.role_turns('author', 'EXEC') if turn['sequence'] > processed['sequence'])
        self.assertIn(row['id'], self.prompt(author))

    def test_resumed_first_shadow_intakes_its_blocker_once(self):
        self.scope()
        loss = finding('Opening a saved item loads a different entry')
        env = self.script(shadow_EXEC=[review(loss)])
        co = rc.Coordinator(self.args(*OFF))
        invoke = co.invoke

        def interrupt_after_receipt(role, *args, **kwargs):
            result = invoke(role, *args, **kwargs)
            if role == 'shadow':
                raise RuntimeError('interrupted after shadow receipt')
            return result

        with mock.patch.dict(os.environ, env), mock.patch.object(co, 'invoke', side_effect=interrupt_after_receipt):
            self.assertEqual(co.drive(), 'HOLD')
        [first] = self.role_turns('shadow', 'EXEC')
        self.assertEqual(self.state()['exec_comparisons'], [])
        self.assert_done(self.run_operator_action('resume', *OFF, env=env))
        self.assertEqual(self.role_turns('shadow', 'EXEC')[0]['sequence'], first['sequence'])
        [row] = [row for row in self.state()['finding_ledger'] if row['summary'] == loss['summary']]
        self.assertEqual(row['origin_round'], first['sequence'])
        self.assertTrue(rc.blocks_by_severity(row), row.get('advisory_reason'))

    def test_advisories_keep_labels_and_persist_in_backlog(self):
        self.scope()
        plan = finding('Theoretical PLAN edge', assessment='theoretical', file='plan.md')
        loss = finding('Theoretical only-copy loss', 'data-loss', 'theoretical')
        exposure = finding('Theoretical prompt exposure', 'security', 'theoretical', severity='SECURITY')
        env = self.script(reviewer_PLAN=[review(plan)], reviewer_EXEC=[review(loss)],
                          shadow_EXEC=[review(exposure, status='HOLD')])
        self.assert_done(self.run_coordinator(*OFF, env=env))
        state = self.state()
        self.assertEqual(state['exec_rounds'], 1)
        self.assertEqual(state['review_verdicts'][-1]['effective_verdict'], 'APPROVE_WITH_ADVISORY')
        rows = {row['summary']: row for row in state['finding_ledger']}
        for original in (plan, loss, exposure):
            row = rows[original['summary']]
            self.assertEqual([row[key] for key in ('severity', 'category', 'security')],
                             [original[key] for key in ('severity', 'category', 'security')])
            self.assertEqual(row['advisory_reason'], rc.THEORETICAL_ADVISORY)
        self.assertIn(rc.THEORETICAL_ADVISORY, (self.run_dir / 'backlog.md').read_text())
        accepted = self.run_operator_action('accept', *OFF)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertIn('Theoretical only-copy loss', (self.workspace / 'BACKLOG.md').read_text())

    def test_scoped_malformed_is_retried_and_unscoped_blank_still_blocks(self):
        self.scope()
        missing = finding('missing classification', assessment=None)
        blank = finding('blank evidence', reachability=' ')
        env = self.script(reviewer_EXEC=[review(missing), review(blank)])
        result = self.run_coordinator(*OFF, env=env)
        self.assertIn('protocol error after one retry', result.stdout)
        self.assertEqual(len(self.role_turns('reviewer', 'EXEC')), 2)
        self.assertEqual(self.state()['finding_ledger'], [])
        self.assertTrue(all('verified_claims_error' in turn for turn in self.role_turns('reviewer', 'EXEC')))
        self.workitem.write_text('# Work\n\nCheck a saved entry.\n')
        self.run_dir = self.root / 'no-scope'
        env = self.script(reviewer_EXEC=[review(blank)])
        self.assert_done(self.run_coordinator(*OFF, env=env))
        [row] = self.state()['finding_ledger']
        self.assertTrue(rc.blocks_by_severity(row))
        self.assertEqual(self.state()['exec_rounds'], 2)

    def test_compass_shaped_replay(self):
        prompt_exposure = finding('Ordinary staging exposes a private prompt', 'security', assessment=None)
        deletion = finding('Delete by saved ID removes the only entry', 'data-loss', assessment=None)
        normalization = finding('[class: identity] Saved filename alias breaks access', assessment=None)
        split = finding('[class: identity] UTF-16 preview splits a display glyph', assessment=None, severity='MINOR')
        early = finding('[class: storage] First write skips an error', assessment=None, severity='MINOR')
        middle = finding('[class: storage] Legacy Shift-JIS file is not read', assessment=None, severity='MINOR')
        late = finding('[class: identity] Fallback compares an unsupported alias', assessment=None, severity='MINOR')
        counts = {}
        for policy, rounds in (('legacy', [1, 2, 3, 4]), ('converge', [1, 4])):
            self.run_dir = self.root / policy
            self.saved_legacy_policy = policy == 'legacy'
            env = self.script(reviewer_EXEC=[review(prompt_exposure), review(deletion), review(normalization),
                                            review(split)],
                              shadow_EXEC={'1': review(early), '2': review(middle), '3': review(middle), '4': review(late)})
            self.assert_done(self.run_coordinator(*OFF, env=env))
            self.assert_shadow_rounds(rounds)
            state = self.state()
            self.assertEqual(state['exec_rounds'], 4)
            self.assertEqual(len(self.role_turns('gate')), 1)
            counts[policy] = state['invocations_used']
            rows = {row['summary']: row for row in state['finding_ledger']}
            for defect in (prompt_exposure, deletion):
                self.assertTrue(rc.blocks_by_severity(rows[defect['summary']]))
                self.assertEqual(rows[defect['summary']]['status'], 'fixed')
            self.assertIn(late['summary'], (self.run_dir / 'backlog.md').read_text())
            self.assertEqual(middle['summary'] in rows, policy == 'legacy')
            self.assertEqual('review_policy' in state['config'], policy == 'converge')
        self.assertEqual(counts['legacy'] - counts['converge'], 2)

    def test_approval_refused_by_an_open_blocker_is_not_a_final_candidate(self):
        blocker = finding('Supported lookup fails', assessment=None)
        env = self.script(reviewer_EXEC=[review(blocker), review(status='APPROVE', dispositions_by_summary={
            blocker['summary']: {'disposition': 'still_open', 'evidence': 'The lookup still fails.'}})])
        self.assert_done(self.run_coordinator(*OFF, env=env))
        self.assert_shadow_rounds([1, 3])
        state = self.state()
        self.assertEqual(len(state['approve_refusals']), 1)
        self.assertEqual([row['reason'] for row in state['shadow_decisions'].values()],
                         ['first-round', 'middle-round', 'final-candidate'])

    def test_first_shadow_retry_preserves_blocking_severity_and_reaches_author(self):
        self.scope()
        loss = finding('Deleting one saved entry erases the only copy of another', 'data-loss',
                       reachability='Delete a saved entry by ID; the next entry is permanently erased.')
        malformed = {**loss, 'reachability': ''}
        env = self.script(shadow_EXEC=[review(malformed), review(loss)])
        self.assert_done(self.run_coordinator(*OFF, env=env))

        failed, retry, *_ = self.role_turns('shadow', 'EXEC')
        self.assertIn('reachability must describe', failed['verified_claims_error'])
        self.assertIn('Review context retry: your previous answer was rejected: full_review[0]: reachability must describe',
                      self.prompt(retry))
        self.assertEqual(failed['snapshot_before'], retry['snapshot_before'])
        [row] = self.state()['finding_ledger']
        self.assertTrue(rc.blocks_by_severity(row), row.get('advisory_reason'))
        self.assertEqual(row['source'], 'fresh-shadow')
        repair = next(turn for turn in self.role_turns('author', 'EXEC') if turn['sequence'] > retry['sequence'])
        self.assertIn(row['id'], self.prompt(repair))
        self.assertIn(loss['summary'], self.prompt(repair))

    def test_first_shadow_at_a_final_candidate_uses_ordinary_severity(self):
        blocker = finding('Configured test misses saved entries', assessment=None)
        first = finding('Loading a supported alias loses an entry', assessment=None)
        late = finding('Opening another alias loses an entry', assessment=None)
        failed_test = {'exit_code': 1, 'output': UNDECLARED}
        passing_review = {'observed_test': {'exit_code': 0, 'output': 'Ran 1 test\nOK\n'}}
        env = self.script(reviewer_EXEC=[review(blocker, status='APPROVE', observed_test=failed_test),
                                        passing_review, passing_review],
                          shadow_EXEC={'2': review(first), '3': review(late)})
        self.assert_done(self.run_coordinator(*OFF, '--reviewer-vendor', 'codex', env=env))
        self.assert_shadow_rounds([2, 3])
        state = self.state()
        self.assertEqual([row['reason'] for row in state['shadow_decisions'].values()],
                         ['final-candidate', 'final-candidate'])
        rows = {row['summary']: row for row in state['finding_ledger']}
        self.assertTrue(rc.blocks_by_severity(rows[first['summary']]))
        self.assertEqual(rows[first['summary']]['status'], 'fixed')
        self.assertEqual(rows[late['summary']]['advisory_reason'], rc.LATE_SHADOW_ADVISORY)

    def test_shadow_hold_outside_report_and_split_cap_allows_review_to_continue(self):
        blocker = finding('Supported lookup fails', assessment=None)
        env = self.script(reviewer_EXEC=[review(blocker)],
                          shadow_EXEC={'1': review(status='HOLD'), '2': review(status='HOLD')})
        self.assert_done(self.run_coordinator(*OFF, env=env))
        self.assert_shadow_rounds([1, 2])
        self.assertEqual([turn['answer']['status'] for turn in self.role_turns('shadow')], ['HOLD', 'HOLD'])
        self.assertEqual(len(self.role_turns('gate')), 1)

    def test_effective_exec_cap_schedules_shadow_for_split(self):
        rows = [finding(f'Supported input path {i} loses entries', 'data-loss', assessment=None) for i in range(5)]
        env = self.script(reviewer_EXEC=[review(row) for row in rows])
        self.assert_done(self.run_coordinator('--lifecycle-mode', 'off', '--auto-split-rounds', 'true', env=env))
        self.assert_shadow_rounds([1, 5])
        state = self.state()
        self.assertEqual(state['round_splits']['EXEC']['trigger'], 'round cap')
        [_, last] = self.role_turns('shadow')
        self.assertEqual(state['shadow_decisions'][str(state['round_splits']['EXEC']['sequence'])]['reason'],
                         'round-cap')
        self.assertTrue(last['answer']['self_run_evidence'])
        self.assertEqual(last['snapshot_before'], last['snapshot_after'])
        self.assertEqual(len(self.role_turns('gate')), 1)

    def test_report_runs_zero_or_one_configured_shadow(self):
        self.scope()
        self.existing_change()
        flags = (*ON, '--review-only', '--review-report', '--aspects', 'code')
        for shadow in ('on', 'off'):
            with self.subTest(shadow=shadow):
                self.run_dir = self.root / f'report-{shadow}'
                result = self.run_coordinator(*flags, '--shadow', shadow)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.state()['status'], 'REPORTED')
                self.assertEqual(len(self.role_turns('reviewer', 'EXEC')), 1)
                self.assertEqual(len(self.role_turns('shadow')), int(shadow == 'on'))
                self.assertEqual(len(self.role_turns('gate')), 1)

    def test_gate_repair_late_supported_security_blocks_directly(self):
        self.scope()
        security = finding('Routine staging exposes saved prompts', 'security', severity='SECURITY')
        env = {**self.script(shadow_EXEC=[{}, review(security)]), 'FAKE_GATE_BLOCK_ONCE': str(self.root / 'gate-failed')}
        self.assert_done(self.run_coordinator(*OFF, '--gate-recheck', 'off', env=env))
        state = self.state()
        self.assertEqual(state['exec_rounds'], 3)
        self.assertEqual(len(self.role_turns('gate')), 1)
        self.assert_shadow_rounds([1, 2, 3])
        row = next(row for row in state['finding_ledger'] if row['summary'] == security['summary'])
        self.assertEqual(row['status'], 'fixed')
        self.assertTrue(rc.blocks_by_severity(row))
        self.assertNotIn('confirmed_regression', row)
        self.assertFalse(state.get('shadow_confirmations'))

    def test_late_security_and_regression_confirmation(self):
        self.scope()
        blocker = finding('[class: identity] Ordinary lookup loses the entry', 'data-loss')
        candidate = finding('[class: identity] Saving after rename drops the entry',
                            reachability='regression: sum_ints.py drops an entry saved after rename.')
        ordinary = finding('Unsupported copy path deletes the wrong entry', 'data-loss')
        theoretical = finding('Theoretical plaintext exposure', 'security', 'theoretical', severity='SECURITY')
        security = finding('Ordinary Git staging exposes a saved prompt', 'security', severity='SECURITY')
        minor = finding('Minor security note', 'security', severity='MINOR')
        env = self.script(reviewer_EXEC=[review(blocker), {}, review(dispositions_by_summary={
            'Saving after rename': {'disposition': 'still_open', 'evidence': 'The earlier fix for F001 regressed.'},
            'Ordinary Git staging': {'disposition': 'still_open', 'evidence': 'The exposure is still open.'}})],
            shadow_EXEC=[{}, review(ordinary, theoretical, security, minor, candidate)])
        co = rc.Coordinator(self.args(*OFF))
        invoke = co.invoke

        def stop_at_confirmation(role, *args, **kwargs):
            result = invoke(role, *args, **kwargs)
            if role == 'reviewer' and co.state.get('confirm_shadow_rows'):
                raise RuntimeError('interrupted after same-tree confirmation receipt')
            return result

        with mock.patch.dict(os.environ, env), mock.patch.object(co, 'invoke', side_effect=stop_at_confirmation):
            self.assertEqual(co.drive(), 'HOLD')
        paid_confirmation = self.state()['pending_reviewer_result_sequence']
        self.assert_done(self.run_operator_action('resume', *OFF, env=env))
        self.assert_shadow_rounds([1, 2, 3])
        state = self.state()
        self.assertEqual(state['exec_comparisons'][0]['shadow']['findings'], [])
        rows = {row['summary']: row for row in state['finding_ledger']}
        self.assertEqual(rows[candidate['summary']]['regressed_finding_id'], 'F001')
        self.assertTrue(rc.blocks_by_severity(rows[security['summary']]))
        for item in (ordinary, theoretical, minor):
            self.assertFalse(rc.blocks_by_severity(rows[item['summary']]))
        self.assertEqual(rows[ordinary['summary']]['advisory_reason'], rc.LATE_SHADOW_ADVISORY)
        confirmation = next(turn for turn in self.role_turns('reviewer', 'EXEC')
                            if turn['sequence'] == rows[candidate['summary']]['confirmed_regression'])
        self.assertEqual(confirmation['sequence'], paid_confirmation)
        self.assertIn('earlier fixed finding ID', self.prompt(confirmation))
        self.assertIn(candidate['reachability'], self.prompt(confirmation))
        repair = next(turn for turn in self.role_turns('author', 'EXEC') if turn['sequence'] > confirmation['sequence'])
        self.assertIn(rows[candidate['summary']]['id'], self.prompt(repair))
        self.assertIn(candidate['summary'], self.prompt(repair))
        self.assertIn(candidate['failure_scenario'], self.prompt(repair))
        self.assertIn(security['summary'], self.prompt(repair))
        self.assertIn(rc.CLASS_REPAIR_GUIDANCE, self.prompt(repair))
        self.assertIn(rc.CLASS_REPAIR_GUIDANCE, self.prompt(confirmation))
        self.assertEqual(len(self.role_turns('gate')), 1)

    def test_regression_requires_a_fixed_id_on_the_same_tree(self):
        co = rc.Coordinator(self.args(*OFF))
        [fixed] = co.record_findings('persistent-reviewer', 'EXEC', 1, [finding('[class: identity] Earlier issue')])
        co.apply_dispositions([{'id': fixed['id'], 'disposition': 'fixed', 'evidence': 'repaired'}], 2,
                              [fixed['id']], 'persistent-reviewer')
        [open_row] = co.record_findings('persistent-reviewer', 'EXEC', 3, [finding('Unfixed issue')])
        cases = (('[class: identity]', 'tree'), ('F999', 'tree'), (open_row['id'], 'tree'), (fixed['id'], 'other tree'))
        for index, (evidence, tree) in enumerate(cases):
            shadow, reviewer = 10 + index * 2, 11 + index * 2
            co.state['turns'] += [{'sequence': shadow, 'snapshot_before': 'tree'},
                                  {'sequence': reviewer, 'snapshot_before': tree}]
            [candidate] = co.record_findings('fresh-shadow', 'EXEC', shadow, [
                {**finding('[class: identity] Maybe a regression'), 'needs_confirmation': True}])
            co.apply_dispositions([{'id': candidate['id'], 'disposition': 'still_open', 'evidence': evidence}],
                                  reviewer, [candidate['id']], 'persistent-reviewer')
            row = co.state['finding_ledger'][-1]
            self.assertFalse(rc.blocks_by_severity(row))
            self.assertEqual(row['advisory_reason'], rc.LATE_SHADOW_ADVISORY)

    def test_gate_advisory_and_mandatory_items(self):
        self.scope()
        hypothetical = gate_item(assessment='theoretical')
        criterion = gate_item(basis='criterion', criterion='Reject bool input', blocking_class='',
                              context_reachability='', reachability='')
        for name, items, criteria, effective in (
                ('advisory', [hypothetical], [], 'PASS'),
                ('mixed', [hypothetical, gate_item(), criterion],
                 [{'criterion': criterion['criterion'], 'met': False, 'evidence': 'sum_ints.py:1'}], 'FAIL')):
            with self.subTest(name=name):
                self.run_dir = self.root / name
                env = self.script(gate_EXEC=[{'verdict': 'FAIL', 'fail_items': items, 'criteria': criteria}],
                                  reviewer_EXEC=[{}, review(status='APPROVE', dispositions_by_summary={
                                      '[gate advisory]': {'disposition': 'still_open', 'evidence': 'Keep for later.'}})])
                self.assert_done(self.run_coordinator(*OFF, '--gate-recheck', 'off', env=env))
                [gate] = self.role_turns('gate')
                self.assertEqual((gate['answer']['verdict'], gate['raw_verdict'], gate['effective_verdict']),
                                 ('FAIL', 'FAIL', effective))
                state = self.state()
                self.assertEqual([item['basis'] for item in state['gate_fail_items']],
                                 ['blocking-class', 'criterion'] if effective == 'FAIL' else [])
                if effective == 'FAIL':
                    supported, _ = state['gate_fail_items']
                    self.assertEqual(supported['context_reachability'], 'supported')
                    self.assertEqual(supported['reachability'], gate_item()['reachability'])
                advisory = next(row for row in state['finding_ledger'] if row['advisory_reason'] == rc.THEORETICAL_ADVISORY)
                self.assertNotIn(advisory['id'], [item['id'] for item in state['gate_fail_items']])
                self.assertIn(advisory['id'], (self.run_dir / 'backlog.md').read_text())

    def test_gate_pass_records_a_theoretical_plan_criterion_as_advisory(self):
        self.scope()
        advisory = gate_item(
            basis='criterion', criterion='plan.md:8 says validation precedes all filesystem changes',
            blocking_class='', evidence='storage.py:24 creates the parent before validating the path',
            smallest_change='Validate the path before creating its parent',
            proof='Check that an invalid path leaves the parent absent',
            context_reachability='theoretical',
            reachability='Only a path through a nonexistent directory triggers this edge case.')
        answer = {'verdict': 'PASS', 'fail_items': [], 'advisory_items': [advisory],
                  'criteria': [{'criterion': 'Reject bool input', 'met': True, 'evidence': 'sum_ints.py:2'}],
                  'observed_test': {'exit_code': 0, 'output': 'Ran 1 test\nOK\n'}}
        env = self.script(gate_EXEC=[answer, answer])
        result = self.run_coordinator(*OFF, '--gate-vendor', 'claude', env=env)

        gates = self.role_turns('gate')
        self.assertEqual([gate.get('gate_malformed') for gate in gates], [None])
        self.assert_done(result)
        [gate] = gates
        self.assertEqual((gate['raw_verdict'], gate['effective_verdict']), ('PASS', 'PASS'))
        self.assertTrue(any(row['command'] == 'python3 -m unittest' and row['exit_code'] == 0
                            for row in gate['observed_commands']))
        self.assertEqual(gate['snapshot_before'], gate['snapshot_after'])
        state = self.state()
        self.assertEqual(state['gate_fail_items'], [])
        [recorded] = state['finding_ledger']
        self.assertEqual(recorded['advisory_reason'], rc.THEORETICAL_ADVISORY)
        self.assertEqual(recorded['context_reachability'], 'theoretical')
        self.assertIn(advisory['criterion'], recorded['summary'])
        self.assertIn(recorded['id'], (self.run_dir / 'backlog.md').read_text())

    def test_scoped_gate_requires_repair_for_non_theoretical_fail_advisories(self):
        criterion = gate_item(basis='criterion', criterion='Reject bool input', blocking_class='')
        no_basis = {**criterion, 'basis': ''}
        theoretical = {**criterion, 'context_reachability': 'theoretical'}
        for verdict, item, reason, error in (
                ('PASS', criterion, 'gate-advisory', ''),
                ('PASS', no_basis, 'gate-advisory', ''),
                ('FAIL', no_basis, '', 'advisory_items[0] needs basis criterion or blocking-class'),
                ('FAIL', {**criterion, 'evidence': ''}, '', 'advisory_items[0] has no evidence'),
                ('FAIL', theoretical, rc.THEORETICAL_ADVISORY, ''),
                ('FAIL', {**theoretical, 'basis': ''}, rc.THEORETICAL_ADVISORY, ''),
                ('FAIL', criterion, '', '')):
            with self.subTest(verdict=verdict, item=item):
                criteria = [{'criterion': criterion['criterion'], 'met': bool(reason or error),
                             'evidence': criterion['evidence']}]
                answer = {'verdict': verdict, 'fail_items': [], 'advisory_items': [item], 'criteria': criteria,
                          'verified_claims': [], 'self_run_evidence': []}
                self.assertEqual(rc.gate_answer_error(answer, scoped=True), error)
                self.assertEqual(rc.gate_effective_verdict(answer, scoped=True), 'PASS' if reason else 'FAIL')
                [(_, recorded_reason)] = rc.gate_items(answer, scoped=True)
                self.assertEqual(recorded_reason, reason)

    def test_gate_validates_raw_item_domains_for_both_verdicts(self):
        criterion = gate_item(basis='criterion', criterion='Reject bool input', blocking_class='',
                              context_reachability='', reachability='')
        blocking = gate_item(assessment='theoretical')
        for scoped, verdict, key, item, field, value in (
                (False, 'FAIL', 'fail_items', criterion, 'blocking_class', 'major'),
                (True, 'FAIL', 'fail_items', criterion, 'context_reachability', 'unknown'),
                (True, 'PASS', 'advisory_items', criterion, 'context_reachability', 'unknown'),
                (True, 'PASS', 'advisory_items', criterion, 'blocking_class', 'major'),
                (True, 'PASS', 'advisory_items', blocking, 'context_reachability', ''),
                (True, 'FAIL', 'advisory_items', blocking, 'blocking_class', ''),
        ):
            with self.subTest(scoped=scoped, verdict=verdict, key=key, field=field, value=value):
                answer = {'verdict': verdict, 'fail_items': [], 'advisory_items': [], 'criteria': [],
                          'verified_claims': [], 'self_run_evidence': []}
                answer[key] = [{**item, field: value}]
                self.assertRegex(rc.gate_answer_error(answer, scoped), rf'{key}\[0\].*{field}')

    def test_resume_redispatches_a_saved_theoretical_fail_with_an_invalid_blocking_class(self):
        self.scope()
        bad = {'verdict': 'FAIL', 'fail_items': [], 'advisory_items': [gate_item('major', 'theoretical')]}
        env = self.script(gate_EXEC=[bad, {}])
        co = rc.Coordinator(self.args(*OFF))
        invoke = co.invoke

        def stop_after_gate(role, *args, **kwargs):
            result = invoke(role, *args, **kwargs)
            if role == 'gate':
                raise RuntimeError('interrupted after gate receipt')
            return result

        with mock.patch.dict(os.environ, env), mock.patch.object(co, 'invoke', side_effect=stop_after_gate):
            self.assertEqual(co.drive(), 'HOLD')
        [saved] = self.role_turns('gate')
        self.assertEqual(saved['answer']['advisory_items'][0]['blocking_class'], 'major')
        self.assertIsNone(saved.get('gate_malformed'))

        self.assert_done(self.run_operator_action('resume', *OFF, env=env))
        self.assertEqual([gate['answer']['verdict'] for gate in self.role_turns('gate')], ['FAIL', 'PASS'])
        self.assertEqual(self.state()['finding_ledger'], [])

    def test_gate_retries_supported_fail_advisory_with_empty_basis_then_holds(self):
        self.scope()
        answer = {'verdict': 'FAIL', 'fail_items': [], 'advisory_items': [gate_item(basis='')],
                  'criteria': [{'criterion': 'Reject bool input', 'met': True, 'evidence': 'sum_ints.py:2'}],
                  'observed_test': {'exit_code': 0, 'output': 'Ran 1 test\nOK\n'}}
        env = self.script(gate_EXEC=[answer, answer])
        result = self.run_coordinator(*OFF, env=env)

        error = 'advisory_items[0] needs basis criterion or blocking-class'
        self.assertIn('HOLD: malformed gate verdict: ' + error, result.stdout)
        gates = self.role_turns('gate')
        self.assertEqual([gate['gate_malformed'] for gate in gates], [error, error])
        self.assertEqual([gate['answer']['verdict'] for gate in gates], ['FAIL', 'FAIL'])
        self.assertEqual([gate.get('effective_verdict') for gate in gates], [None, None])
        state = self.state()
        self.assertFalse(state['gate_ran'])
        self.assertEqual(state['finding_ledger'], [])

    def test_gate_retries_malformed_scope_and_requires_proof_for_conversion(self):
        self.host_tests = 'off'   # these pin the stop of a run without a host test run
        self.scope(suffix=f'\nknown-failure: {INHERITED_ID}\n')
        bad = {'verdict': 'FAIL', 'fail_items': [gate_item(reachability='')]}
        env = self.script(gate_EXEC=[bad, bad])
        result = self.run_coordinator(*OFF, env=env)
        self.assertIn('malformed gate verdict', result.stdout)
        self.assertEqual(len(self.role_turns('gate')), 2)
        self.assertEqual(self.state()['finding_ledger'], [])
        self.run_dir = self.root / 'gate-unproven'
        proof = {'exit_code': 1, 'output': INHERITED}
        env = self.script(reviewer_EXEC=[{'observed_test': proof}],
                          gate_EXEC=[{'verdict': 'FAIL', 'fail_items': [gate_item(assessment='theoretical')],
                                      'observed_test': {'exit_code': 1, 'output': UNDECLARED}}])
        result = self.run_coordinator(*OFF, '--reviewer-vendor', 'codex', env=env)
        self.assertIn('gate EXEC approval lacks an observed successful configured test command', result.stdout)
        [gate] = self.role_turns('gate')
        self.assertEqual(gate['error_kind'], 'test_evidence_shortfall')
        self.assertEqual(gate['answer']['verdict'], 'FAIL')
        self.assertEqual(self.state()['finding_ledger'], [])

    def test_pending_advisory_gate_cannot_approve_a_changed_tree(self):
        self.scope()
        env = self.script(gate_EXEC=[{'verdict': 'FAIL', 'fail_items': [gate_item(assessment='theoretical')]}])
        co = rc.Coordinator(self.args(*OFF))
        invoke = co.invoke

        def stop_after_gate(role, *args, **kwargs):
            result = invoke(role, *args, **kwargs)
            if role == 'gate':
                raise RuntimeError('interrupted after gate receipt')
            return result

        with mock.patch.dict(os.environ, env), mock.patch.object(co, 'invoke', side_effect=stop_after_gate):
            self.assertEqual(co.drive(), 'HOLD')
        (self.workspace / 'operator-change.txt').write_text('Changed since the gate observation\n')
        resumed = self.run_operator_action('resume', *OFF, env=env)
        self.assertIn('stale gate PASS', resumed.stdout)
        self.assertEqual(len(self.role_turns('gate')), 1)
        self.assertEqual(self.state()['finding_ledger'], [])

    def test_scheduled_shadow_observation_supersedes_inherited_proof(self):
        self.host_tests = 'off'   # these pin the stop of a run without a host test run
        self.scope(suffix=f'\nknown-failure: {INHERITED_ID}\n')
        env = self.script(reviewer_EXEC=[{'observed_test': {'exit_code': 1, 'output': INHERITED}}],
                          shadow_EXEC=[review(finding('Theoretical late failure', assessment='theoretical'),
                                              observed_test={'exit_code': 1, 'output': UNDECLARED})])
        result = self.run_coordinator(*OFF, '--reviewer-vendor', 'codex', env=env)
        self.assertIn(rc.TEST_EVIDENCE_HOLD, result.stdout)
        self.assertEqual(len(self.role_turns('gate')), 0)
        [reviewer] = self.role_turns('reviewer', 'EXEC')
        self.assertEqual(reviewer['inherited_failures']['failed'], [INHERITED_ID])

    def test_saved_legacy_policy_resumes_with_original_agent_hashes(self):
        args = self.args(*ON)
        with saved_legacy_policy(rc):
            co = rc.Coordinator(args)
        old = co.state['role_dispatch_manifest']['agent_body_sha256']
        self.assertNotIn('review_policy', co.state['config'])
        co = rc.Coordinator(self.args(*ON, action='resume'))
        self.assertEqual(co.state['role_dispatch_manifest']['agent_body_sha256'], old)
        for name, digest in old.items():
            path = Path(co.state['role_dispatch_manifest']['agents_dir']) / name
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
        co._verify_frozen_role_dispatch()

    def test_saved_legacy_pending_shadow_and_gate_fail_resume(self):
        flags = ('--lifecycle-mode', 'off', '--auto-split-rounds', 'false', '--gate-recheck', 'off')
        marker = str(self.root / 'gate-failed')
        env = {'FAKE_GATE_BLOCK_ONCE': marker}
        with saved_legacy_policy(rc):
            co = rc.Coordinator(self.args(*flags))
        invoke = co.invoke

        def interrupt(role, *args, **kwargs):
            result = invoke(role, *args, **kwargs)
            if role == 'shadow' and co.state['gate_ran']:
                raise RuntimeError('interrupted after legacy gate-repair shadow')
            return result

        with mock.patch.dict(os.environ, env), mock.patch.object(co, 'invoke', side_effect=interrupt):
            self.assertEqual(co.drive(), 'HOLD')
        before = self.state()
        [item] = before['gate_fail_items']
        self.assertIsNotNone(before['pending_reviewer_result_sequence'])
        self.assert_done(self.run_operator_action('resume', *flags, env=env))
        self.assert_shadow_rounds([1, 2])
        self.assertEqual(len(self.role_turns('gate')), 1)
        [resolved] = [row for row in self.state()['finding_ledger'] if row['id'] == item['id']]
        self.assertEqual(resolved['status'], 'fixed')
        self.assertNotIn('review_policy', self.state()['config'])

"""Stage disposition handling with scripted fake CLI answers."""
import copy
import json
import os
from unittest import TestCase, mock

from paired_session import test_wi_converge as converge
from paired_session import test_worktree_lifecycle as lifecycle

rc = converge.rc
STAGES = ('POLISH-Q', 'DOCS', 'SECURITY')
SLUG = 'search-rows-unclickable'
REVIEW_FIELDS = rc.review_schema()['properties']
DISPOSITIONS, = REVIEW_FIELDS.keys() - rc.fresh_review_schema()['properties'].keys()
REQUEST_CHANGES = converge.review()['status']
ACCEPTED, = set(REVIEW_FIELDS['status']['enum']) - {REQUEST_CHANGES, 'HOLD'}


def disposition(key, value='fixed'):
    return {'id': key, 'disposition': value, 'evidence': 'checked the change'}


def response(rows, status=ACCEPTED):
    return {**converge.review(status=status), DISPOSITIONS: rows}


class StageDispositionTests(TestCase):
    locals().update({name: getattr(converge.ConvergeTests, name) for name in (
        *lifecycle._HELPERS, 'args', 'state', 'prompt', 'role_turns', 'scope', 'script', 'assert_done')})

    def dropped(self):
        return [row for row in map(json.loads, (self.run_dir / 'progress.jsonl').read_text().splitlines())
                if row['kind'] == 'dropped unknown dispositions']

    def test_polish_q_operator_ids_without_owned_findings(self):
        self.scope()
        ids = ['operator-1-later-pages-not-read', 'operator-2-changelog-attribution']
        answer = response([disposition(key) for key in ids])
        result = self.run_coordinator(*converge.ON, env=self.script(reviewer_POLISH_Q=[answer]))
        self.assert_done(result)
        self.assertEqual(self.role_turns('reviewer', 'POLISH-Q')[0]['answer'][DISPOSITIONS], answer[DISPOSITIONS])
        self.assertEqual([event['ids'] for event in self.dropped()], [ids])
        for key in ids:
            self.assertIn(key, result.stdout)
        self.assertEqual(self.state()['finding_ledger'], [])

    def test_stage_unknown_ids_without_owned_findings(self):
        self.scope()
        answer = response([disposition(SLUG)])
        env = self.script(reviewer_DOCS=[answer], reviewer_SECURITY=[answer])
        env['FAKE_LIFECYCLE_DOCS_FILE'] = 'CHANGELOG.md'
        self.assert_done(self.run_coordinator(*converge.ON, env=env))
        self.assertEqual([(event['owner'], event['ids']) for event in self.dropped()],
                         [('docs-reviewer', [SLUG]), ('security-reviewer', [SLUG])])
        self.assertEqual(self.state()['finding_ledger'], [])

    def stage(self, phase, owned=True):
        self.run_dir = self.root / f'run-{phase}-{len(list(self.root.glob("run-*")))}'
        co = rc.Coordinator(self.args('--skip-probe', '--quiet-progress'))
        co.state.update(phase='EXEC', sequence=1)
        co.state['lifecycle']['stage'] = phase
        if not owned:
            return co, None
        source = 'specialist:pr-test-analyzer' if phase == 'POLISH-Q' else phase.lower() + '-reviewer'
        [row] = co.record_findings(source, phase, 1, [converge.finding('Owned finding')])
        return co, row['id']

    def turn(self, co, rows, status=ACCEPTED, **env):
        phase = co.state['lifecycle']['stage']
        tree = rc.git_snapshot(self.workspace)[0]
        answer = response(rows, status)
        env.update(self.script(**{'reviewer_' + phase.replace('-', '_'): [answer]}))
        with mock.patch.dict(os.environ, env):
            if phase == 'POLISH-Q':
                return co._specialist_turn('pr-test-analyzer', ['sum_ints.py'], tree)
            if phase == 'DOCS':
                return co._docs_review_turn(tree, ['CHANGELOG.md'])
            return co._security_review_turn(tree, 'w-SECURITY-0-0')

    def test_owned_and_unknown_dispositions(self):
        for phase in STAGES:
            for key in (SLUG, ''):
                with self.subTest(phase=phase, key=key):
                    co, owned = self.stage(phase)
                    rows = [disposition(owned), disposition(key)]
                    self.assertEqual(self.turn(co, rows)['status'], ACCEPTED)
                    [row] = co.state['finding_ledger']
                    self.assertEqual((row['id'], row['status']), (owned, 'fixed'))
                    self.assertEqual([item['status'] for item in row['status_history']], ['open', 'fixed'])
                    self.assertEqual([event['ids'] for event in self.dropped()], [[key]])
                    self.assertEqual(co.state['turns'][-1]['answer'][DISPOSITIONS], rows)
                    [rendered] = co.rounds.glob('*.md')
                    if key:
                        self.assertNotIn(key, rendered.read_text())

    def rejected(self, co, rows, reason, **options):
        before = copy.deepcopy(co.state['finding_ledger'])
        with self.assertRaisesRegex(RuntimeError, reason):
            self.turn(co, rows, **options)
        self.assertEqual(co.state['finding_ledger'], before)
        if co.state['lifecycle']['stage'] == 'SECURITY':
            self.assertIn('discarded', co.state['turns'][-1])
            self.assertNotIn('security_turn', co.state['lifecycle'])

    def test_duplicate_dispositions_still_fail(self):
        for phase in STAGES:
            for invented in (False, True):
                with self.subTest(phase=phase, invented=invented):
                    co, owned = self.stage(phase)
                    key = SLUG if invented else owned
                    rows = [disposition(owned)] + [disposition(key)] * (2 if invented else 1)
                    self.rejected(co, rows, 'duplicate or unknown id: ' + key)

    def test_unknown_id_does_not_satisfy_owned_disposition(self):
        for phase in STAGES:
            with self.subTest(phase=phase):
                co, owned = self.stage(phase)
                self.rejected(co, [disposition(SLUG)], 'omitted dispositions .*' + owned)

    def test_unknown_still_open_cannot_support_revise(self):
        for phase in STAGES:
            with self.subTest(phase=phase):
                co, _ = self.stage(phase, owned=False)
                self.rejected(co, [disposition(SLUG, 'still_open')], 'without a usable review', status=REQUEST_CHANGES)

    def test_docs_unknown_id_without_test_proof(self):
        self.host_tests = 'off'   # these pin the stop of a run without a host test run
        co, owned = self.stage('DOCS')
        self.rejected(co, [disposition(owned), disposition(SLUG)], 'did not observe a successful run',
                      FAKE_DOCS_REVIEW_NO_TEST='1')

    def test_invalid_mixed_answer_preserves_ledger(self):
        for phase in STAGES:
            with self.subTest(phase=phase):
                co, owned = self.stage(phase)
                self.rejected(co, [disposition(owned), disposition(SLUG), disposition(owned)],
                              'duplicate or unknown id: ' + owned)

    def test_known_unrequested_id_still_fails(self):
        for phase in STAGES:
            with self.subTest(phase=phase):
                co, owned = self.stage(phase)
                [other] = co.record_findings('fresh-shadow', 'EXEC', 1, [converge.finding('Other finding')])
                self.rejected(co, [disposition(owned), disposition(SLUG), disposition(other['id'])],
                              'unrequested id: ' + other['id'])

    def test_closed_ids_keep_existing_validation(self):
        for phase in STAGES:
            for value in ('fixed', 'withdrawn', 'still_open'):
                with self.subTest(phase=phase, value=value):
                    co, owned = self.stage(phase)
                    [other] = co.record_findings('fresh-shadow', 'EXEC', 1, [converge.finding('Closed finding')])
                    key = other['id']
                    co.apply_dispositions([disposition(key)], 1, [key])
                    closed = copy.deepcopy(co.state['finding_ledger'][-1])
                    rows = [disposition(owned), disposition(SLUG), disposition(key, value)]
                    if value == 'still_open':
                        self.rejected(co, rows, 'unrequested id: ' + key)
                    else:
                        self.assertEqual(self.turn(co, rows)['status'], ACCEPTED)
                        self.assertEqual(co.state['finding_ledger'][-1], closed)
                        self.assertEqual([event['ids'] for event in self.dropped()], [[SLUG]])

    def test_clean_stage_answers_unchanged(self):
        for phase in STAGES:
            for has_owned in (False, True):
                with self.subTest(phase=phase, has_owned=has_owned):
                    co, owned = self.stage(phase, has_owned)
                    self.assertEqual(self.turn(co, [disposition(owned)] if owned else [])['status'], ACCEPTED)
                    self.assertEqual([row['status'] for row in co.state['finding_ledger']], ['fixed'] if owned else [])
                    self.assertEqual(self.dropped(), [])

    def test_plan_unknown_id_still_retries(self):
        answer = response([disposition(SLUG)])
        self.assert_done(self.run_coordinator(*converge.OFF, env=self.script(reviewer_PLAN=[answer, {}])))
        rejected, retry = self.role_turns('reviewer', 'PLAN')
        self.assertEqual(rejected['discarded'], 'invalid finding dispositions')
        self.assertIn('duplicate or unknown id: ' + SLUG, self.prompt(retry))
        self.assertEqual(self.dropped(), [])

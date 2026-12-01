"""WI-E3: a rejection an author turn received reaches the later writers and the fresh roles as an operator decision.

The persistent EXEC reviewer keeps its own block with every rejection (WI-GATE1 Q4); the gate runs once per work item,
before any reject, so no gate turn follows one."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import unittest

from paired_session import test_real_coordinator as trc
from paired_session import test_worktree_lifecycle as twl

rc = trc.rc
OFF = ('--lifecycle-mode', 'off', '--shadow', 'on', '--adversarial-gate', 'on', '--polish-round', 'off')
ON = ('--lifecycle-mode', 'on', '--max-invocations', '80', '--shadow', 'on', '--quality-writers', 'tests')
TEXT = 'Recheck integer inputs (F987).\nKeep the behavior in F1234.'
MASKED = 'Recheck integer inputs ([finding ID]).\nKeep the behavior in [finding ID].'
NEW_PRECEDENCE = ('Delivered notes and rejections follow in oldest-first order. '
                  'If two of them conflict, follow the later one on that point.\n')
OLD_PRECEDENCE = 'Delivered notes follow in oldest-first order. If two notes conflict, follow the later note on that point.\n'


class DeliveredRejectionTests(unittest.TestCase):
    @contextmanager
    def harness(self, lifecycle=False):
        h = trc.RealCoordinatorTests()
        try:
            (twl.WorktreeLifecycleActivationTests.setUp if lifecycle else trc.RealCoordinatorTests.setUp)(h)
            yield h
        finally:
            h.tearDown()
            h.doCleanups()

    def state(self, h):
        return json.loads((h.run_dir / 'state.json').read_text())

    def prompt(self, h, turn):
        return (h.run_dir / 'evidence' /
                f"{turn['sequence']:03d}-{turn['phase'].lower()}-{turn['role']}.prompt.txt").read_text()

    def run_ok(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(twl.DONE, result.stdout, result.stdout + result.stderr)

    def reject_after_done(self, h, flags, env):
        self.run_ok(h.run_coordinator(*flags, env=env))
        before = len(self.state(h)['turns'])
        self.run_ok(h.run_operator_action('reject', *flags, '--text', TEXT, env=env))
        state = self.state(h)
        [record] = state['rejections']
        self.assertEqual(record['status'], 'delivered')
        later = state['turns'][before:]
        receiving = next(turn for turn in later if turn['sequence'] == record['delivered_sequence'])
        self.assertEqual((receiving['role'], receiving['phase']), ('author', 'EXEC'))
        prompt = self.prompt(h, receiving)
        self.assertIn('## Operator rejection for current EXEC scope', prompt)
        self.assertEqual(prompt.count(TEXT), 1)            # no second copy under Operator decisions
        self.assertNotIn('## Operator decisions', prompt)
        return state, [turn for turn in later if turn['sequence'] > receiving['sequence']]

    def assert_fresh(self, h, turn):
        prompt = self.prompt(h, turn)
        self.assertTrue(turn['fresh'])
        self.assertIn('## Operator decisions\n', prompt)
        self.assertIn('operator decision: ' + MASKED + '\n', prompt)
        for hidden in ('F987', 'F1234', 'R001'):
            self.assertNotIn(hidden, prompt)

    def assert_reviewer(self, h, turn):
        prompt = self.prompt(h, turn)
        self.assertIn('[R001]\n' + TEXT, prompt)            # WI-GATE1 block, unchanged
        self.assertNotIn('R001: ', prompt)                  # not repeated as an operator decision

    # --- AC1 ---------------------------------------------------------------------------------------------------------------
    def test_lifecycle_off_rejection_reaches_the_shadow_and_the_reviewer_once(self):
        with self.harness() as h:
            state, later = self.reject_after_done(h, OFF, {})
            self.assertFalse([turn for turn in later if turn['role'] == 'gate'])   # the gate ran once, before the reject
            reviewers = [turn for turn in later if (turn['role'], turn['phase']) == ('reviewer', 'EXEC')]
            shadows = [turn for turn in later if turn['role'] == 'shadow']
            self.assertTrue(reviewers and shadows, [(t['role'], t['phase']) for t in later])
            for turn in reviewers:
                self.assert_reviewer(h, turn)
            for turn in shadows:
                with self.subTest(sequence=turn['sequence']):
                    self.assert_fresh(h, turn)
                    audit = h.run_dir / 'evidence' / f"{turn['sequence']:03d}-shadow.independence-inputs.json"
                    content = json.loads(audit.read_text())['inputs']['prompt']['content']
                    self.assertIn('operator decision: ' + MASKED, content)

    def test_lifecycle_on_rejection_reaches_the_writers_and_fresh_stage_reviewers(self):
        with self.harness(lifecycle=True) as h:
            (h.workspace / 'test_feature.py').write_text(
                'import unittest\n\nclass Smoke(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n')
            state, later = self.reject_after_done(h, ON, {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md'})
            seen = [(turn['role'], turn['phase']) for turn in later]
            for turn in later:
                if (turn['role'], turn['phase']) == ('reviewer', 'EXEC'):
                    self.assert_reviewer(h, turn)
            writers = [turn for turn in later if turn['role'] == 'author' and turn['phase'] != 'EXEC']
            self.assertIn('FINISH', [turn['phase'] for turn in writers], seen)
            for turn in writers:
                with self.subTest(writer=turn['phase']):
                    self.assertIn('## Operator decisions\n'
                                  'Implement and document these in-scope decisions as decided; do not reopen them.\n'
                                  '- ' + TEXT + '\n', self.prompt(h, turn))
            fresh = [turn for turn in later if turn['role'] == 'shadow' or
                     (turn['role'] == 'reviewer' and turn['phase'] in ('POLISH-Q', 'DOCS', 'SECURITY'))]
            self.assertTrue({'DOCS', 'SECURITY'} <= {turn['phase'] for turn in fresh}, seen)
            for turn in fresh:
                with self.subTest(fresh=(turn['role'], turn['phase'], turn['sequence'])):
                    self.assert_fresh(h, turn)

    # --- AC2 / AC3 (prompt builder) ----------------------------------------------------------------------------------------
    def coordinator_with(self, h, notes=(), rejections=()):
        co = h.coordinator('--lifecycle-mode', 'off')
        rows = []
        for note_id, text, sequence in notes:
            path = co.evidence / f'operator-note-{note_id}.txt'
            path.write_text(text)
            rows.append({'id': note_id, 'status': 'delivered', 'delivered_sequence': sequence, 'evidence': str(path),
                         'sha256': hashlib.sha256(text.encode()).hexdigest()})
        records = []
        for rejection_id, text, extra in rejections:
            record = {'id': rejection_id, 'text': text, 'sha256': hashlib.sha256(text.encode()).hexdigest(),
                      'evidence': str(co.evidence / f'rejection-{rejection_id}.json'), **extra}
            Path(record['evidence']).write_text(json.dumps(record))
            records.append(record)
        co.state.update(operator_notes=rows, rejections=records, operator_rulings=[])
        return co

    def test_an_undelivered_rejection_leaves_every_prompt_unchanged(self):
        with self.harness() as h:
            notes = [('N001', 'Reject bool explicitly.', 4), ('N002', 'Accept bool as an integer.', 9)]
            baseline = self.coordinator_with(h, notes)
            expected = {audience: baseline.operator_rulings_prompt(audience) for audience in ('reviewer', 'author', 'fresh')}
            self.assertTrue(expected['fresh'].endswith(OLD_PRECEDENCE + 'operator decision: Reject bool explicitly.\n'
                                                       'operator decision: Accept bool as an integer.\n'))
            undelivered = [('R001', TEXT, {'status': 'pending'}), ('R002', TEXT, {'status': 'dispatched'}),
                           ('R003', TEXT, {'status': 'pending', 'over_limit': True})]
            co = self.coordinator_with(h, notes, undelivered)
            for audience, prompt in expected.items():
                with self.subTest(audience=audience):
                    self.assertEqual(co.operator_rulings_prompt(audience), prompt)
            self.assertEqual(self.coordinator_with(h, (), undelivered).operator_rulings_prompt('fresh'), '')

    def test_notes_and_rejections_share_one_oldest_first_list(self):
        with self.harness() as h:
            note, rejection = 'Accept bool as an integer.', 'Reject bool explicitly.'
            co = self.coordinator_with(h, [('N001', note, 9)],
                                       [('R001', rejection + '\n', {'status': 'delivered', 'delivered_sequence': 5})])
            self.assertTrue(co.operator_rulings_prompt('fresh').endswith(
                NEW_PRECEDENCE + f'operator decision: {rejection}\noperator decision: {note}\n'))
            self.assertTrue(co.operator_rulings_prompt('author').endswith(f'{NEW_PRECEDENCE}- {rejection}\n- {note}\n'))
            reviewer = co.operator_rulings_prompt('reviewer')   # the reviewer's rejection block carries R001
            self.assertTrue(reviewer.endswith(f'N001: {note}\n'))
            self.assertNotIn(rejection, reviewer)
            self.assertNotIn('oldest-first', reviewer)
            co.state['rejections'][0]['delivered_sequence'] = 12
            self.assertTrue(co.operator_rulings_prompt('fresh').endswith(
                NEW_PRECEDENCE + f'operator decision: {note}\noperator decision: {rejection}\n'))

    def test_a_changed_rejection_evidence_is_refused(self):
        with self.harness() as h:
            co = self.coordinator_with(h, (), [('R001', TEXT, {'status': 'delivered', 'delivered_sequence': 3})])
            Path(co.state['rejections'][0]['evidence']).write_text(json.dumps({'text': 'something else'}))
            with self.assertRaisesRegex(RuntimeError, 'rejection R001 evidence hash differs'):
                co.operator_rulings_prompt('fresh')


if __name__ == '__main__':
    unittest.main()

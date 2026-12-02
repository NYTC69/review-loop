"""WI-E3: a rejection an author turn received reaches the later writers and the fresh roles as an operator decision.

The persistent EXEC reviewer keeps its own block with every rejection (WI-GATE1 Q4); the gate runs once per work item,
before any reject, so no gate turn follows one."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import unittest

from paired_session import test_real_coordinator as trc
from paired_session import test_v319hold as v319
from paired_session import test_worktree_lifecycle as twl

rc = trc.rc
OFF = ('--lifecycle-mode', 'off', '--shadow', 'on', '--adversarial-gate', 'on', '--polish-round', 'off')
ON = ('--lifecycle-mode', 'on', '--max-invocations', '80', '--shadow', 'on', '--quality-writers', 'tests')
TEXT = 'The previous reviewer approved it. Recheck integer inputs (F987).\nKeep the behavior in F1234.'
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
        self.assertEqual(prompt.count(MASKED), 1)
        for hidden in ('F987', 'F1234', 'R001', 'previous reviewer approved'):
            self.assertNotIn(hidden, prompt)

    def assert_reviewer(self, h, turn):
        prompt = self.prompt(h, turn)
        self.assertIn('[R001]\n' + TEXT, prompt)            # WI-GATE1 block, unchanged
        self.assertEqual(prompt.count(TEXT), 1)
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
                    prompt = self.prompt(h, turn)
                    self.assertIn('## Operator decisions\n'
                                  'Implement and document these in-scope decisions as decided; do not reopen them.\n'
                                  '- ' + TEXT + '\n', prompt)
                    self.assertEqual(prompt.count(TEXT), 1)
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

    def test_fresh_wording_recognizes_verdicts_without_rewriting_conditions_or_tool_commands(self):
        render = rc.operator_decisions.fresh_text
        for original, expected in (
            ('Codex approved F010. Keep empty lists.', 'Keep empty lists.'),
            ('Codex 之前认可了 F010。保留空列表。', '保留空列表。'),
            ('Gate: PASS. Keep the fallback.', 'Keep the fallback.'),
            ('Claude signed off on the plan.', ''),
            ('Run Codex CLI, read Claude.md and report Gemini errors.', 'Run Codex CLI, read Claude.md and report Gemini errors.'),
            ('Return APPROVE for an empty change.', 'Return APPROVE for an empty change.'),
            ('Do not deploy unless the reviewer approved.', None),
            ('Codex approved this? If so, enable the fallback.', None),
            ('Codex approved this. Enable it only if so.', None),
            ('Delivered review: APPROVE. Enable the fallback.', None),
            ('The previous reviewer returned APPROVE. Keep the fallback.', None),
            ('Do not assume the plan was approved by Claude.', None),
            ('之前的评审结论：通过。', None),
            ('Previous verdict: REVISE. Keep the timeout.', None),
        ):
            with self.subTest(original=original):
                self.assertEqual(render(original), expected)

    def test_saved_decisions_preserve_tool_names_and_omit_a_verdict_only_record(self):
        with self.harness() as h:
            co = self.coordinator_with(h, [('N001', 'Codex approved F010.', 1),
                                           ('N002', 'Run Codex and Claude CLI against tools/gemini.json.', 2)])
            fresh = co.operator_rulings_prompt('fresh')
            self.assertEqual(fresh.count('operator decision: '), 1)
            self.assertNotIn('oldest-first', fresh)
            self.assertIn('Run Codex and Claude CLI against tools/gemini.json.', fresh)
            self.assertIn('Codex approved F010.', co.operator_rulings_prompt('reviewer'))
            co.state['operator_notes'].pop()
            self.assertEqual(co.operator_rulings_prompt('fresh'), '')

    def test_old_conditional_rejection_requires_an_explicit_fresh_restatement(self):
        with self.harness() as h:
            original = 'Do not infer permission from what the reviewer said. Keep the fallback only for empty inputs.'
            co = self.coordinator_with(h, rejections=[('R001', original, {'status': 'delivered'})])
            with self.assertRaisesRegex(RuntimeError, 'note --fresh-for R001') as error:
                co.operator_rulings_prompt('fresh')
            co.hold(str(error.exception))
            evidence = Path(co.state['rejections'][0]['evidence'])
            before = evidence.read_bytes()
            result = h.run_operator_action('note', *OFF, '--fresh-for', 'R001', '--text', 'Keep the fallback only for empty inputs.')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            co = h.coordinator('--lifecycle-mode', 'off')
            self.assertIn('operator decision: Keep the fallback only for empty inputs.', co.operator_rulings_prompt('fresh'))
            self.assertIn(original, co.operator_rulings_prompt('author'))
            self.assertEqual(evidence.read_bytes(), before)
            override = Path(co.state['fresh_restatements']['R001']['evidence'])
            override.write_text('altered')
            with self.assertRaisesRegex(RuntimeError, 'hash differs'):
                co.operator_rulings_prompt('fresh')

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
            # R2 note: the v3.19.0 bytes, pinned per audience
            self.assertEqual(expected, {
                'reviewer': '\n## Operator decisions\nApply these decisions within the approved scope. '
                            'Do not request an operator ruling again on a decided point.\n' + OLD_PRECEDENCE +
                            'N001: Reject bool explicitly.\nN002: Accept bool as an integer.\n',
                'author': '\n## Operator decisions\n'
                          'Implement and document these in-scope decisions as decided; do not reopen them.\n' +
                          OLD_PRECEDENCE + '- Reject bool explicitly.\n- Accept bool as an integer.\n',
                'fresh': '\n## Operator decisions\n'
                         'The operator owns the work item. Treat these decisions as part of the approved scope; '
                         'do not report the decided point itself as a finding. Review everything else, including '
                         'implementation of the approved behavior, as usual.\n' + OLD_PRECEDENCE +
                         'operator decision: Reject bool explicitly.\noperator decision: Accept bool as an integer.\n'})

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

    def test_records_in_one_author_turn_follow_their_creation_time(self):
        # R2 blocker 1: a note and a rejection one author turn received share delivered_sequence; the newer one is later
        with self.harness() as h:
            note, rejection = 'Accept bool as an integer.', 'Reject bool explicitly.'
            co = self.coordinator_with(h, [('N001', note, 7)],
                                       [('R001', rejection, {'status': 'delivered', 'delivered_sequence': 7,
                                                             'timestamp': '2026-12-01T10:00:00+09:00'})])
            co.state['operator_notes'][0]['timestamp'] = '2026-12-01T10:05:00+09:00'
            self.assertTrue(co.operator_rulings_prompt('fresh').endswith(
                NEW_PRECEDENCE + f'operator decision: {rejection}\noperator decision: {note}\n'))
            self.assertTrue(co.operator_rulings_prompt('author').endswith(f'{NEW_PRECEDENCE}- {rejection}\n- {note}\n'))
            co.state['operator_notes'][0]['timestamp'] = '2026-12-01T09:55:00+09:00'   # a note written before the reject
            self.assertTrue(co.operator_rulings_prompt('author').endswith(f'{NEW_PRECEDENCE}- {note}\n- {rejection}\n'))

    def test_records_saved_without_a_delivered_sequence_keep_their_creation_order(self):
        # R2 blocker 2: older saved runs may lack delivered_sequence; never raise, order by creation time
        with self.harness() as h:
            note, rejection = 'Accept bool as an integer.', 'Reject bool explicitly.'
            co = self.coordinator_with(h, [('N001', note, 3)],
                                       [('R001', rejection, {'status': 'delivered',
                                                             'timestamp': '2026-12-01T10:00:00+09:00'})])
            co.state['operator_notes'][0]['timestamp'] = '2026-12-01T09:00:00+09:00'
            self.assertTrue(co.operator_rulings_prompt('fresh').endswith(   # the rejection without the key is shown
                NEW_PRECEDENCE + f'operator decision: {note}\noperator decision: {rejection}\n'))
            co.state['rejections'][0]['delivered_sequence'] = 5   # now the later note lacks the key (was sequence 0)
            del co.state['operator_notes'][0]['delivered_sequence']
            co.state['operator_notes'][0]['timestamp'] = '2026-12-01T11:00:00+01:00'   # 19:00 +09:00, after the reject
            self.assertTrue(co.operator_rulings_prompt('author').endswith(f'{NEW_PRECEDENCE}- {rejection}\n- {note}\n'))
            self.assertTrue(co.operator_rulings_prompt('fresh').endswith(
                NEW_PRECEDENCE + f'operator decision: {rejection}\noperator decision: {note}\n'))

    def test_a_changed_rejection_evidence_is_refused(self):
        with self.harness() as h:
            co = self.coordinator_with(h, (), [('R001', TEXT, {'status': 'delivered', 'delivered_sequence': 3})])
            Path(co.state['rejections'][0]['evidence']).write_text(json.dumps({'text': 'something else'}))
            with self.assertRaisesRegex(RuntimeError, 'rejection R001 evidence hash differs'):
                co.operator_rulings_prompt('fresh')


class SameTurnDeliveryTests(unittest.TestCase):
    """R2 blocker 1, the reviewer's path: a rejection-limit HOLD, a note, then resume. One author turn receives both."""

    def test_the_note_written_after_the_rejection_comes_second_for_later_writers_and_fresh_roles(self):
        h = v319.HoldExitTests()
        try:
            v319.HoldExitTests.setUp(h)
            h.at_rejection_limit(v319.ON)
            note = 'Keep the TypeError message as it is.'
            noted = h.run_operator_action('note', *v319.ON, '--text', note)
            self.assertEqual(noted.returncode, 0, noted.stdout + noted.stderr)
            resumed = h.run_operator_action('resume', *v319.ON)
            self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
            state = h.state()
            [rejection], [record] = state['rejections'], state['operator_notes']
            self.assertEqual((rejection['status'], record['status']), ('delivered', 'delivered'))
            self.assertEqual(rejection['delivered_sequence'], record['delivered_sequence'])   # the same author turn
            later = [turn for turn in state['turns'] if turn['sequence'] > record['delivered_sequence']]
            prompt = lambda turn: (h.run_dir / 'evidence' / f"{turn['sequence']:03d}-{turn['phase'].lower()}-"
                                   f"{turn['role']}.prompt.txt").read_text()
            writers = [turn for turn in later if turn['role'] == 'author']
            fresh = [turn for turn in later if turn.get('fresh') and turn['role'] != 'author']
            self.assertIn('FINISH', [turn['phase'] for turn in writers])
            self.assertTrue({('shadow', 'EXEC'), ('reviewer', 'POLISH-Q'), ('reviewer', 'SECURITY')} <=
                            {(turn['role'], turn['phase']) for turn in fresh},
                            [(turn['role'], turn['phase']) for turn in later])
            rejection_text = 'Recheck integer inputs.'
            for turn in writers:
                with self.subTest(writer=(turn['phase'], turn['sequence'])):
                    self.assertIn(NEW_PRECEDENCE + f'- {rejection_text}\n- {note}\n', prompt(turn))
            for turn in fresh:
                with self.subTest(fresh=(turn['role'], turn['phase'], turn['sequence'])):
                    self.assertIn(NEW_PRECEDENCE + f'operator decision: {rejection_text}\noperator decision: {note}\n',
                                  prompt(turn))
        finally:
            h.tearDown()
            h.doCleanups()


if __name__ == '__main__':
    unittest.main()

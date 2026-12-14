"""An empty reachability is refused only at the blocking threshold, and the one retry names the rejected row and field."""
import itertools
import os
from unittest import TestCase, mock

from paired_session import test_wi_converge as converge
from paired_session import test_worktree_lifecycle as lifecycle

rc, OFF, ON = converge.rc, converge.OFF, converge.ON
finding, review, gate_item = converge.finding, converge.review, converge.gate_item
FIELD = 'reachability must describe'
CONTEXT_RETRY = 'Review context retry: your previous answer was rejected: '
EVIDENCE_RETRY = 'Evidence contract retry: your previous answer was rejected: '
NO_CLAIMS = 'approval requires nonempty verified_claims'
DOCS = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md'}   # a docs write, so the docs reviewer runs too
ROLES = (('reviewer', 'PLAN'), ('reviewer', 'EXEC'), ('shadow', 'EXEC'), ('reviewer', 'POLISH-Q'), ('reviewer', 'DOCS'),
         ('reviewer', 'SECURITY'))


def small(summary, severity='MINOR'):
    return finding(summary, 'other', 'theoretical', '', severity, 'CHANGELOG.md')


def blank_blocker(summary):
    """The blocking row is at index 1, after a row that may leave its reachability empty."""
    return review(small('Reword a label'), finding(summary, reachability=''))


class ReachTests(TestCase):
    locals().update({name: getattr(converge.ConvergeTests, name) for name in (
        *lifecycle._HELPERS, 'args', 'state', 'prompt', 'role_turns', 'scope', 'script', 'assert_done')})

    def script_key(self, role, phase):
        return f'{role}_{phase.replace("-", "_")}'

    def test_polish_q_empty_theoretical_other_rows_do_not_stop_the_run(self):
        self.scope()
        rows = [small('Shorten a comment'), small('Rename a local variable', 'LOW')]
        same = review(*rows)   # given twice in a row, as in the field: the retry of a refused answer would repeat it
        self.assert_done(self.run_coordinator(*ON, env=self.script(reviewer_POLISH_Q=[same, same])))
        turns = self.role_turns('reviewer', 'POLISH-Q')
        self.assertEqual([row['summary'] for row in turns[0]['answer']['full_review']], [row['summary'] for row in rows])
        self.assertFalse([turn['sequence'] for turn in turns if 'verified_claims_error' in turn])
        ledger = {row['summary']: row for row in self.state()['finding_ledger']}
        for row in rows:
            self.assertEqual(ledger[row['summary']]['advisory_reason'], rc.THEORETICAL_ADVISORY)
            self.assertEqual(ledger[row['summary']]['reachability'], '')

    def test_every_reviewer_role_accepts_nonblocking_empty_reachability(self):
        self.scope()
        steps = {self.script_key(*key): [review(small(f'Reword a label for {key[0]} {key[1]}'))] for key in ROLES}
        self.assert_done(self.run_coordinator(*ON, env={**self.script(**steps), **DOCS}))
        ledger = {row['summary'] for row in self.state()['finding_ledger']}
        for role, phase in ROLES:
            with self.subTest(role=role, phase=phase):
                turns = self.role_turns(role, phase)
                self.assertEqual(turns[0]['answer']['full_review'][0]['reachability'], '')
                self.assertFalse([turn['sequence'] for turn in turns if 'verified_claims_error' in turn])
                self.assertTrue(any(summary.endswith(f'Reword a label for {role} {phase}') for summary in ledger), ledger)

    def test_empty_reachability_matches_the_blocking_threshold(self):
        severities = sorted(rc.ADVISORY_REVIEW_SEVERITIES | rc.BLOCKING_REVIEW_SEVERITIES)
        for severity, category, assessment in itertools.product(severities, rc.FINDING_CATEGORIES, rc.CONTEXT_REACHABILITY):
            with self.subTest(severity=severity, category=category, assessment=assessment):
                row = finding('Row', category, assessment, severity=severity)
                self.assertEqual(rc.review_context_error(review(row)), '')
                blocks = severity in ('CRITICAL', 'MAJOR', 'SECURITY') and category != 'other'
                for blank in ('', ' \n'):
                    error = rc.review_context_error(review(row, {**row, 'reachability': blank}))
                    self.assertEqual(error.startswith('full_review[1]: ' + FIELD), blocks, error)
                    self.assertEqual(bool(error), blocks, error)
                for bad in ({**row, 'reachability': None}, {key: value for key, value in row.items() if key != 'reachability'}):
                    self.assertIn('reachability must be a string', rc.review_context_error(review(bad)))
                self.assertIn('context_reachability must be', rc.review_context_error(
                    review({**row, 'context_reachability': 'unknown'})))

    def test_blocking_empty_reachability_holds_after_one_retry(self):
        self.scope()
        bad = blank_blocker('Opening a saved entry loads another one')
        result = self.run_coordinator(*OFF, env=self.script(reviewer_EXEC=[bad, bad]))
        self.assertIn('reviewer review context protocol error after one retry: full_review[1]: ' + FIELD, result.stdout)
        self.assertEqual(len(self.role_turns('reviewer', 'EXEC')), 2)
        self.assertEqual(self.state()['finding_ledger'], [])

    def test_retry_prompt_names_row_and_field_for_every_reviewer_role(self):
        self.scope()
        steps = {self.script_key(*key): [blank_blocker('Opening a saved entry loads another one'), {}] for key in ROLES}
        self.assert_done(self.run_coordinator(*ON, env={**self.script(**steps), **DOCS}))
        for role, phase in ROLES:
            with self.subTest(role=role, phase=phase):
                first, retry = self.role_turns(role, phase)[:2]
                self.assertIn('full_review[1]: ' + FIELD, first['verified_claims_error'])
                self.assertNotIn('verified_claims_error', retry)
                self.assertNotIn(CONTEXT_RETRY, self.prompt(first))
                self.assertIn(CONTEXT_RETRY + first['verified_claims_error'], self.prompt(retry))
                self.assertNotIn('Evidence contract retry', self.prompt(retry))

    def test_evidence_retry_names_the_error_and_keeps_the_claims_text(self):
        self.scope()
        self.assert_done(self.run_coordinator(*OFF, env={'FAKE_EMPTY_CLAIMS': 'shadow'}))
        retry = self.prompt(self.role_turns('shadow')[1])
        self.assertIn(EVIDENCE_RETRY + NO_CLAIMS + '. Return verified_claims as an array', retry)
        self.assertNotIn('Review context retry', retry)

    def test_retry_names_both_errors(self):
        self.scope()
        both = {**blank_blocker('Opening a saved entry loads another one'), 'verified_claims': []}
        del both['status']   # the fake's default status accepts the change, which needs a verified claim
        self.assert_done(self.run_coordinator(*OFF, env=self.script(reviewer_EXEC=[both, {}])))
        _, retry, *_ = self.role_turns('reviewer', 'EXEC')
        self.assertNotIn('verified_claims_error', retry)
        self.assertIn(CONTEXT_RETRY + 'full_review[1]: ' + FIELD, self.prompt(retry))
        self.assertIn(EVIDENCE_RETRY + NO_CLAIMS, self.prompt(retry))

    def test_quota_wait_restores_the_retry_error(self):
        self.scope()
        for older in (False, True):   # older: a wait saved before the retry note was part of it
            with self.subTest(older=older):
                self.run_dir = self.root / f'quota-{older}'
                env = {**self.script(shadow_EXEC=[blank_blocker('Opening a saved entry loads another one'), {}]),
                       'FAKE_RATE_LIMIT': '1', 'FAKE_RATE_LIMIT_MATCH': 'Review context retry',
                       'FAKE_RATE_LIMIT_ONCE': str(self.run_dir) + '.limited', 'FAKE_RATE_LIMIT_RETRY_AFTER': '30'}
                co = rc.Coordinator(self.args(*OFF))
                saved = []

                def stop(_seconds):
                    saved.append(self.state())
                    raise rc.DetachStop()

                with mock.patch.dict(os.environ, env), mock.patch.object(rc, 'sleep_rate_limit', side_effect=stop), \
                        self.assertRaises(rc.DetachStop):
                    co.drive()
                [state] = saved
                wait = state['rate_limit_wait']
                self.assertEqual(wait['evidence_attempt'], 1)
                self.assertIn('full_review[1]: ' + FIELD, wait['evidence_note'])
                if older:
                    del wait['evidence_note']
                rc.atomic_json(self.run_dir / 'state.json', state)
                with mock.patch.dict(os.environ, env), mock.patch.object(rc, 'sleep_rate_limit'):
                    self.assertEqual(rc.Coordinator(self.args(*OFF, action='resume')).resume(), 'DONE',
                                     self.state().get('hold_reason'))
                rejected, limited, retry = self.role_turns('shadow')[:3]
                self.assertIn('verified_claims_error', rejected)
                self.assertEqual(limited['error_kind'], 'rate_limited')
                self.assertNotIn('verified_claims_error', retry)
                self.assertIn('Evidence contract retry: Return verified_claims' if older else
                              CONTEXT_RETRY + 'full_review[1]: ' + FIELD, self.prompt(retry))

    def test_gate_guidance_validation_and_retry_agree(self):
        met = [{'criterion': 'Reject bool input', 'met': True, 'evidence': 'sum_ints.py:2'}]
        mandatory, theoretical = gate_item(reachability=''), gate_item(assessment='theoretical', reachability='')
        for verdict, key, item, error in (
                ('FAIL', 'fail_items', mandatory, 'fail_items[0]: ' + FIELD),
                ('FAIL', 'fail_items', theoretical, 'fail_items[0]: ' + FIELD),
                ('FAIL', 'advisory_items', mandatory, 'advisory_items[0]: ' + FIELD),
                ('FAIL', 'advisory_items', theoretical, ''), ('PASS', 'advisory_items', theoretical, ''),
                ('PASS', 'advisory_items', mandatory, '')):
            with self.subTest(verdict=verdict, key=key, assessment=item['context_reachability']):
                answer = {'verdict': verdict, 'criteria': met, 'fail_items': [], 'advisory_items': [], 'verified_claims': [],
                          'self_run_evidence': [], key: [item]}
                actual = rc.gate_answer_error(answer, scoped=True)
                self.assertTrue(actual.startswith(error) if error else not actual, actual)
        self.scope()
        self.assert_done(self.run_coordinator(*OFF, env=self.script(
            gate_EXEC=[{'verdict': 'FAIL', 'fail_items': [mandatory]}, {'advisory_items': [theoretical]}])))
        first, retry = self.role_turns('gate')
        self.assertIn('fail_items[0]: ' + FIELD, first['gate_malformed'])
        self.assertIn('not a valid verdict (fail_items[0]: ' + FIELD, self.prompt(retry))

    def test_role_prompts_state_the_same_rule(self):
        self.scope()
        self.assert_done(self.run_coordinator(*ON, env=DOCS))
        rule = ('(required when the severity is CRITICAL, MAJOR or SECURITY and the category is correctness, data-loss, security '
                'or money; may be empty for every other finding)')
        for role, phase in (*ROLES, ('gate', 'EXEC')):
            with self.subTest(role=role, phase=phase):
                prompt = self.prompt(self.role_turns(role, phase)[0])
                self.assertIn('A blocking-class fail_items entry, and a supported blocking-class advisory_items entry in a FAIL, '
                              'needs a non-empty reachability; it may be empty in other advisory_items.'
                              if role == 'gate' else rule, prompt)
                self.assertIn('When reachability is required, explain their edge condition there.', prompt)
                self.assertNotIn('may be empty for category other', prompt)
                self.assertNotIn('Explain their edge condition in reachability.', prompt)

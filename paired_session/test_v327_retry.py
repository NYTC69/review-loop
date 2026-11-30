"""V327-RETRY (real run a277c903, v3.2.6 rc2, and gg-pipeline WI-282a, v3.2.6): a role turn whose CLI exits at once with a
transient provider error ("Selected model is at capacity", Anthropic's overloaded_error / 529) and shows no tool call is
refunded and re-dispatched once after a short backoff, with a NOTE. A second such failure, or one after a tool call, still
holds, with a hint that resume retries the turn. A Codex "unauthorized (401)" is never retried: its HOLD names the
CODEX_HOME whose login is missing or stale. Drives run in process on the fake CLIs (FAKE_PROVIDER_FAIL + _MATCH + _ONCE)."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from paired_session import test_real_coordinator as trc

rc = trc.rc
AUTHOR = 'implementer. Phase: EXEC.'
CAPACITY = 'Selected model is at capacity. Please try a different model.'
UNAUTHORIZED = 'workspace routing discovery unauthorized (401)'


class TransientRetryTests(unittest.TestCase):
    def setUp(self):
        self.h = trc.RealCoordinatorTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.addCleanup(self.h.tearDown)
        for module in {id(m): m for m in (rc, sys.modules.get('paired_session.coordinator')) if m}.values():
            pin = patch.object(module, 'TRANSIENT_RETRY_SECONDS', 0)
            pin.start()
            self.addCleanup(pin.stop)

    def drive(self, fail, once=True, **env):
        env = {'FAKE_PROVIDER_FAIL': fail, 'FAKE_PROVIDER_FAIL_MATCH': AUTHOR, **env}
        if once:
            env['FAKE_PROVIDER_FAIL_ONCE'] = str(self.h.root / 'failed-once')
        out = io.StringIO()
        with patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = rc.main([*self.h.command('--shadow', 'off')[2:], '--skip-probe'])
        return code, out.getvalue(), json.loads((self.h.run_dir / 'state.json').read_text())

    def failed(self, state):
        return [row for row in state['turns'] if row.get('error')]

    def assert_budget(self, state):
        self.assertEqual(state['invocations_used'], sum(row['invocation_budget_counted'] is not False for row in state['turns']))

    def test_a_capacity_error_before_any_work_is_retried_once_and_not_charged(self):
        code, out, state = self.drive(CAPACITY)
        self.assertEqual((code, state['status']), (0, 'DONE'), out + str(state.get('hold_reason')))
        self.assertIn(f'NOTE: transient provider error ({CAPACITY}); retrying the author turn once in 0 s', out)
        [failed] = self.failed(state)
        self.assertEqual((failed['role'], failed['phase'], failed['error_kind'], failed['invocation_budget_counted']),
                         ('author', 'EXEC', 'transient', False))
        self.assertEqual(failed['error'], f'CLI exit 1: {CAPACITY}' + rc.TRANSIENT_HOLD_HINT)
        retry = next(row for row in state['turns'] if row['sequence'] == failed['sequence'] + 1)
        self.assertEqual((retry['role'], retry['phase'], retry.get('error')), ('author', 'EXEC', None))
        self.assert_budget(state)

    def test_a_codex_401_is_not_retried_and_names_the_codex_home(self):
        code, out, state = self.drive(UNAUTHORIZED, once=False)
        self.assertEqual((code, state['status']), (2, 'HOLD'), out)
        self.assertNotIn('NOTE: transient provider error', out)
        [failed] = self.failed(state)
        self.assertEqual(state['hold_reason'], f'CLI exit 1: {UNAUTHORIZED}; the Codex login in {failed["global_codex_home"]} is '
                         "missing or stale: refresh that home's auth.json (copy a current login or log in there), then resume")
        self.assertTrue(failed['invocation_budget_counted'])
        self.assertNotIn('error_kind', failed)
        self.assert_budget(state)

    def test_a_second_capacity_error_holds_with_the_resume_hint(self):
        code, out, state = self.drive(CAPACITY, once=False)
        self.assertEqual((code, state['status']), (2, 'HOLD'), out)
        self.assertEqual(out.count('NOTE: transient provider error'), 1)
        self.assertEqual(state['hold_reason'], f'CLI exit 1: {CAPACITY}; a transient provider error: resume retries the turn')
        failed = self.failed(state)
        self.assertEqual([(row['role'], row['phase'], row['error_kind'], row['invocation_budget_counted']) for row in failed],
                         [('author', 'EXEC', 'transient', False)] * 2)
        self.assertNotIn('hold_kind', state)
        self.assert_budget(state)

    def assert_plain_hold(self, text):
        code, out, state = self.drive(text, once=False)
        self.assertEqual((code, state['status']), (2, 'HOLD'), out)
        self.assertEqual(state['hold_reason'], f'CLI exit 1: {text}')
        self.assertNotIn('transient provider error', out)
        [failed] = self.failed(state)
        self.assertTrue(failed['invocation_budget_counted'])
        self.assertNotIn('error_kind', failed)

    def test_an_invalid_api_key_holds_as_before_without_a_retry(self):
        self.assert_plain_hold('invalid api key')

    def test_a_generic_cli_error_holds_as_before_without_a_retry(self):
        self.assert_plain_hold('something went wrong')

    def test_a_capacity_error_after_a_tool_call_holds_with_the_hint(self):
        code, out, state = self.drive(CAPACITY, FAKE_PROVIDER_FAIL_AFTER_TOOL='1')
        self.assertEqual((code, state['status']), (2, 'HOLD'), out)
        self.assertNotIn('NOTE: transient provider error', out)
        self.assertEqual(state['hold_reason'], f'CLI exit 1: {CAPACITY}' + rc.TRANSIENT_HOLD_HINT)
        [failed] = self.failed(state)
        self.assertTrue(failed['invocation_budget_counted'])   # the provider did work: the attempt stays counted
        self.assertNotIn('error_kind', failed)
        self.assert_budget(state)

    def assert_held_after_work(self, **env):
        code, out, state = self.drive(CAPACITY, **env)
        self.assertEqual((code, state['status']), (2, 'HOLD'), out)
        self.assertNotIn('NOTE: transient provider error', out)
        self.assertEqual(state['hold_reason'], f'CLI exit 1: {CAPACITY}' + rc.TRANSIENT_HOLD_HINT)
        [failed] = self.failed(state)
        self.assertTrue(failed['invocation_budget_counted'])
        self.assertNotIn('error_kind', failed)
        self.assert_budget(state)
        return failed

    def test_a_tool_call_before_more_output_than_the_tail_still_holds(self):
        # V327-RETRY r2: the tool event lies outside the 64 KiB tail read for the error message; the full stream is read
        self.assert_held_after_work(FAKE_PROVIDER_FAIL_AFTER_TOOL='1', FAKE_PROVIDER_FAIL_PAD='70000')

    def test_a_capacity_error_after_a_workspace_change_holds(self):
        failed = self.assert_held_after_work(FAKE_PROVIDER_FAIL_WRITE='partial.txt')
        self.assertNotEqual(failed['snapshot_after'], failed['snapshot_before'])   # no tool event: only the tree change counts


class TransientClassifierTests(unittest.TestCase):
    def test_only_the_explicit_capacity_and_overload_texts_are_transient(self):
        claude_overloaded = json.dumps({'type': 'result', 'is_error': True, 'result': 'API Error: 529 {"type":"error","error":'
                                        '{"type":"overloaded_error","message":"Overloaded"}}'})
        codex_capacity = json.dumps({'type': 'turn.failed', 'error': {'message': CAPACITY}})
        for stderr, stdout in (('', claude_overloaded), ('', codex_capacity), (CAPACITY + '\n', ''),
                               ('', json.dumps({'type': 'error', 'error': {'type': 'overloaded_error', 'message': 'Overloaded'}})),
                               ('HTTP 529 Overloaded\n', '')):
            with self.subTest(stderr=stderr, stdout=stdout):
                self.assertTrue(rc.classify_transient_failure(1, stderr, stdout))
        for stderr, stdout in (('', json.dumps({'type': 'error', 'message': UNAUTHORIZED})), ('invalid api key\n', ''),
                               ('HTTP 429 rate limit\n', ''),
                               ('', json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': CAPACITY}}))):
            with self.subTest(stderr=stderr, stdout=stdout):
                self.assertFalse(rc.classify_transient_failure(1, stderr, stdout))
        self.assertFalse(rc.classify_transient_failure(0, CAPACITY, ''))
        self.assertFalse(rc.classify_transient_failure(-9, CAPACITY, ''))

    def test_gemini_503_unavailable_and_model_overloaded_are_transient(self):
        """v3.18.2: the agy capture (~/.gemini/antigravity-cli/log/cli-20261126_164852.log:336-344, a 503 on a telemetry call)
        gives the JSON body and the log line; "The model is overloaded" is Gemini's documented model message (not captured)."""
        body = {'code': 503, 'message': 'The service is currently unavailable.', 'status': 'UNAVAILABLE'}
        captured_json = ('Failed to make code assist backend request (https://example.invalid/v1internal:x): '
                         + json.dumps({'error': body}, indent=2) + '\n')
        log_line = 'E1126 16:50:32.692580    1903 errorreport.go:282] UNAVAILABLE (code 503): The service is currently unavailable.\n'
        overloaded = 'The model is overloaded. Please try again later.'
        for stderr, agy in ((captured_json, None), (log_line, None), ('error: ' + overloaded + '\n', None),
                            ('', {'status': 'ERROR', 'error': body}),
                            ('', {'status': 'ERROR', 'error': log_line.split('] ', 1)[1].strip()}),
                            ('', {'status': 'ERROR', 'error': json.dumps({'error': body}, indent=2)}),
                            ('', {'status': 'ERROR', 'error': {**body, 'message': overloaded}}),
                            ('', {'status': 'ERROR', 'error': {'status': 'UNAVAILABLE', 'code': 503}})):
            with self.subTest(stderr=stderr, agy=agy):
                self.assertTrue(rc.classify_transient_failure(1, stderr, '', agy_result=agy))
        far = '503' + ' ' * 200 + 'UNAVAILABLE'
        for stderr, agy in (('HTTP 503\n', None), ('upstream returned 503\n', None), ('status: UNAVAILABLE\n', None),
                            ('UNAVAILABLE: the tool server is down\n', None), (far + '\n', None), ('code 5030 UNAVAILABLE\n', None),
                            ('', {'status': 'ERROR', 'error': {'code': 503, 'message': 'backend error'}}),
                            ('', {'status': 'ERROR', 'error': {'status': 'UNAVAILABLE', 'message': 'no route'}}),
                            ('', {'status': 'ERROR', 'error': 'the model is busy'}),
                            ('', {'status': 'ERROR', 'error': body, 'denied_actions': ['write_file']})):
            with self.subTest(stderr=stderr, agy=agy):
                self.assertFalse(rc.classify_transient_failure(1, stderr, '', agy_result=agy))
        self.assertFalse(rc.classify_transient_failure(0, log_line, ''))   # exit 0 is never transient (unchanged)

    def test_an_incidental_503_does_not_make_an_auth_failure_or_an_unrelated_line_transient(self):
        """v3.18.2 review: the 503 and UNAVAILABLE must belong to one diagnostic, and an explicit auth failure wins over a
        prior 503 nested in its details."""
        prior = {'code': 503, 'message': 'The service is currently unavailable.', 'status': 'UNAVAILABLE'}
        auth = {'code': 401, 'message': 'Request had invalid authentication credentials.', 'status': 'UNAUTHENTICATED',
                'details': [prior]}
        denied = {'code': 403, 'message': 'The caller does not have permission.', 'status': 'PERMISSION_DENIED',
                  'details': [{'reason': 'retried after', 'error': prior}]}
        for error in (auth, denied):
            with self.subTest(error=error['status']):
                stderr = 'Failed to make code assist backend request: ' + json.dumps({'error': error}, indent=2) + '\n'
                self.assertFalse(rc.classify_transient_failure(1, stderr, ''))
                self.assertFalse(rc.classify_transient_failure(1, '', '', agy_result={'status': 'ERROR', 'error': error}))
                self.assertFalse(rc.classify_transient_failure(1, '', '', agy_result={'status': 'ERROR',
                                                                                      'error': json.dumps({'error': error})}))
        log_lines = ('E1126 16:50:32.1 errorreport.go:282] UNAVAILABLE (code 503): The service is currently unavailable.\n'
                     'E1126 16:50:33.4 errorreport.go:282] UNAUTHENTICATED (code 401): invalid authentication credentials.\n')
        self.assertFalse(rc.classify_transient_failure(1, log_lines, ''))
        for stderr in ('  File "server.py", line 503, in handle\nUNAVAILABLE: the tool server is down\n',
                       'step 503 done\nstatus UNAVAILABLE\n',
                       json.dumps({'error': {'code': 503, 'message': 'x', 'details': [{'status': 'UNAVAILABLE'}]}}) + '\n'):
            with self.subTest(stderr=stderr):
                self.assertFalse(rc.classify_transient_failure(1, stderr, ''))
        # a top-level 503 UNAVAILABLE stays transient even when its details carry an unrelated nested object
        self.assertTrue(rc.classify_transient_failure(1, '', '', agy_result={'status': 'ERROR', 'error': {
            **prior, 'details': [{'@type': 'type.googleapis.com/google.rpc.ErrorInfo', 'reason': 'MODEL_CAPACITY'}]}}))

    def test_work_is_read_from_the_whole_stream_and_a_broken_line_counts(self):
        failed = json.dumps({'type': 'turn.failed', 'error': {'message': CAPACITY}}) + '\n'
        message = json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'thinking'}}) + '\n'
        with tempfile.TemporaryDirectory() as root:
            stdout = Path(root) / 'stdout.jsonl'
            for text, worked in ((message + failed + '\n', False), ('{"type": "item.completed", "item": {"ty\n' + failed, True),
                                 ('not json\n' + failed, True)):
                with self.subTest(text=text[:40]):
                    stdout.write_text(text)
                    self.assertIs(rc.failed_turn_did_work('codex', stdout), worked)


if __name__ == '__main__':
    unittest.main()

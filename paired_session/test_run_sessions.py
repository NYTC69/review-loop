"""WI-RUN-SESSIONS: the key log of a run names its model sessions, its driving sessions, its work item and every model
request."""
from datetime import datetime
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from paired_session import keylog
from paired_session import test_keylog as tk
from paired_session import test_opqueue as opq
from paired_session import test_tewithdraw as tew
from paired_session import test_worktree_lifecycle as twl
from paired_session import timeout_scale as tsc

rc, DONE, ROLES = tew.rc, tew.DONE, tew.ROLES
OFF, ON, NO_RUN, CLEAN = tk.OFF, tk.ON, tk.NO_RUN, tk.CLEAN
DETAILED = {'FAKE_CLAUDE_REQUEST_EVENTS': '1'}
FIELDS = ['ts', 'vendor', 'session_id', 'message_id', 'request_id', 'model', 'effort', 'input', 'cache_write_5m',
          'cache_write_1h', 'cache_read', 'output', 'role', 'phase', 'turn']


class RunSessionsTests(unittest.TestCase):
    host_tests = 'off'
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in twl._HELPERS if name != 'setUp'})
    state, action = tew.WaiverCliTests.state, tew.WaiverCliTests.action
    log, done, held, accept, apply, contents = (getattr(tk.KeyLogTests, name) for name in
                                                ('log', 'done', 'held', 'accept', 'apply', 'contents'))
    tars = tk.KeyLogTests.tars

    def setUp(self):
        twl.WorktreeLifecycleActivationTests.setUp(self)
        env = patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'driver-a'})
        env.start()
        self.addCleanup(env.stop)

    def metrics(self):
        return json.loads((self.log() / 'metrics.json').read_text(encoding='utf-8'))

    def lines(self):
        return [json.loads(line) for line in (self.log() / keylog.REQUESTS).read_text(encoding='utf-8').splitlines()]

    def driven(self):
        path = self.run_dir / keylog.DRIVERS
        if not path.exists():
            return []
        return [(row['action'], row['id']) for row in map(json.loads, path.read_text().splitlines())]

    def assert_time(self, value):
        self.assertIsNotNone(datetime.fromisoformat(value).utcoffset(), value)

    def assert_sums(self, lines):
        usage = json.loads((self.run_dir / 'usage.json').read_text())
        abandoned = usage['abandoned_turn_usage']
        expected = [usage['overall'][key] + sum(row[key] for row in abandoned)
                    for key in ('input_tokens', 'cached_tokens', 'output_tokens')]
        total = lambda *keys: sum(line.get(key) or 0 for line in lines for key in keys)
        self.assertEqual([total('input', 'uncached', 'cache_write_5m', 'cache_write_1h', 'cache_write', 'cache_read'),
                          total('cache_read'), total('output')], expected)

    def test_full_run_sessions_and_sums(self):
        env = {**DETAILED, 'FAKE_RATE_LIMIT': '1', 'FAKE_RATE_LIMIT_ONCE': str(self.root / 'limited'),
               'FAKE_RATE_LIMIT_RETRY_AFTER': '1', 'FAKE_RATE_LIMIT_MATCH': 'Role: shadow,'}
        self.done(env=env)
        self.accept()
        turns = self.state()['turns']
        self.assertEqual(sum(turn.get('error_kind') == 'rate_limited' for turn in turns), 1)
        sessions = self.metrics()['sessions']
        self.assertEqual(sum(row['turns'] for row in sessions), len(turns))
        self.assertEqual({row['vendor'] for row in sessions}, {'claude', 'codex'})
        for row in sessions:
            self.assertEqual(list(row), ['vendor', 'id', 'role', 'phase', 'turns'])
        ids = lambda role: {row['id'] for row in sessions if row['role'] == role}
        self.assertIn(self.state()['sessions']['reviewer'], ids('reviewer'))
        self.assertEqual(ids('author'), {'fake-codex-thread'})
        lines = self.lines()
        self.assertEqual([line['turn'] for line in lines], sorted(line['turn'] for line in lines))
        for line in lines:
            self.assertEqual(list(line)[:len(FIELDS)], FIELDS)
            self.assertEqual(line['effort'], 'low')
        claude = [line for line in lines if line['vendor'] == 'claude' and line['message_id']]
        self.assertTrue(claude)
        for line in claude:
            self.assertEqual(line['request_id'], 'req_' + line['message_id'])
            self.assertEqual((line['input'], line['cache_write_5m'], line['cache_write_1h'], line['cache_read'],
                              line['output']), (10, 3, 2, 20, 12))
            self.assert_time(line['ts'])
        codex = [line for line in lines if line['vendor'] == 'codex']
        self.assertEqual(len(codex), sum(turn['vendor'] == 'codex' for turn in turns))
        self.assertEqual((codex[0]['input'], codex[0]['cache_read'], codex[0]['output'], codex[0]['cache_write_5m'],
                          codex[0]['message_id'], codex[0]['request_id']), (40, 60, 20, None, None, None))
        self.assert_sums(lines)
        self.assertNotIn('request_log', (self.run_dir / 'usage.json').read_text())
        item = self.metrics()['work_item']
        self.assertEqual((item['uuid'], item['id'], item['title']), (self.state()['item_uuid'], None, 'Toy'))
        self.assertTrue(item['branch'])

    def test_total_only_and_missing_values(self):
        self.done()
        self.accept()
        claude = [line for line in self.lines() if line['vendor'] == 'claude']
        self.assertTrue(claude)
        for line in claude:
            self.assertEqual((line['input'], line['cache_write_5m'], line['cache_write_1h'], line['cache_write'],
                              line['request_id']), (10, None, None, 5, None))
        self.assert_sums(self.lines())
        receipt = {'vendor': 'claude', 'role': 'reviewer', 'phase': 'PLAN', 'sequence': 1,
                   'usage_requests': [{'input': 0, 'cached': 0, 'output': 0, 'source': 'stream_event'}]}
        keylog.note_event(receipt, {'type': 'stream_event', 'event': {'type': 'message_start', 'message': {'id': 'm'}}})
        keylog.note_event(receipt, {'type': 'stream_event', 'event': None})   # an odd row is skipped
        [line] = keylog.request_lines([receipt])
        for key in ('model', 'input', 'cache_write_5m', 'cache_write_1h', 'cache_read', 'output', 'session_id'):
            self.assertIsNone(line[key], key)
        self.assertNotIn('cache_write', line)
        total = {'vendor': 'claude', 'usage_requests': [], 'request_log': []}
        keylog.note_event(total, {'type': 'result', 'usage': {'input_tokens': 4, 'output_tokens': 2}})
        total['usage_requests'] = [{'input': 4, 'cached': 0, 'output': 2, 'source': 'result-fallback'}]
        [line] = keylog.request_lines([total])
        self.assertEqual((line['input'], line['output'], line['cache_read'], line['message_id']), (4, 2, None, None))

    def test_subagent_requests(self):
        receipt = {'vendor': 'claude', 'usage_requests': []}
        path = self.root / 'stream.jsonl'
        use = {'input_tokens': 3, 'cache_creation_input_tokens': 1, 'cache_read_input_tokens': 2, 'output_tokens': 1}
        row = {'type': 'assistant', 'parent_tool_use_id': 'tool', 'request_id': 'req_sub',
               'message': {'id': 'sub', 'model': 'claude-sub', 'usage': use}}
        rows = [row, row, {'type': 'user', 'tool_use_result': {'usage': {**use, 'output_tokens': 9}},
                           'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'tool'}]}}]
        path.write_text(''.join(json.dumps(item) + '\n' for item in rows))
        rc.Coordinator._drain_usage_stream(path, 0, b'', None, receipt, final=True)
        [line] = keylog.request_lines([receipt])
        self.assertEqual((line['message_id'], line['request_id'], line['model'], line['output']),
                         ('sub', 'req_sub', 'claude-sub', 9))

    def test_codex_and_gemini_turn_lines(self):
        streams = {'codex': [{'type': 'thread.started', 'thread_id': 't1'},
                             {'type': 'turn.completed', 'usage': {'input_tokens': 9, 'output_tokens': 2}}],
                   'gemini': [{'event': 'init', 'conversation_id': 'c1', 'init': {'model': 'gemini-x'}},
                              {'event': 'result', 'result': {'usage': {'input_tokens': 7, 'cache_read_tokens': 3,
                                                                       'output_tokens': 2}}}]}
        expected = {'codex': ('t1', None, 9, None, 2), 'gemini': ('c1', 'gemini-x', 7, 3, 2)}
        for vendor, rows in streams.items():
            receipt = {'vendor': vendor, 'sequence': 1, 'usage_requests': []}
            path = self.root / (vendor + '.jsonl')
            path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
            rc.Coordinator._drain_usage_stream(path, 0, b'', None, receipt, final=True)
            [line] = keylog.request_lines([receipt])
            self.assertEqual(tuple(line[key] for key in ('session_id', 'model', 'input', 'cache_read', 'output')),
                             expected[vendor])
            self.assert_time(line['ts'])
        [line] = keylog.request_lines([{'vendor': 'codex', 'usage_requests': []}])
        self.assertEqual((line['input'], line['cache_read'], line['output'], line['session_id']), (None,) * 4)

    def test_rejected_tree_refusal_appends_nothing(self):
        self.done()
        first = self.driven()
        argv = self.command(*OFF)[2:]
        co = rc.Coordinator(rc.configure_parser(rc.parser(), argv).parse_args(argv))
        co.state['rejected_digests'] = [rc.git_snapshot(self.workspace)[0]]
        co.arm_driver()
        with self.assertRaises(ValueError):
            co.refuse_rejected_tree()
        self.assertEqual(co.state['status'], 'HOLD')
        self.assertEqual(self.driven(), first)

    def test_replayed_requests_are_one_line(self):
        receipt = {'vendor': 'claude', 'usage_requests': []}
        start = lambda name: {'type': 'stream_event', 'event': {'type': 'message_start', 'message': {
            'id': name, 'usage': {'input_tokens': 1, 'output_tokens': 0}}}}
        rows = lambda name, output: [
            start(name), {'type': 'assistant', 'request_id': 'req_' + name, 'message': {'id': name}},
            {'type': 'stream_event', 'event': {'type': 'message_delta', 'usage': {'output_tokens': output}}}]
        for row in [*rows('a', 7), *rows('b', 8)]:
            keylog.note_event(receipt, row)
        before = keylog.request_lines([receipt])
        for row in [*rows('a', 7), *rows('b', 8)]:
            keylog.note_event(receipt, row)
        self.assertEqual(keylog.request_lines([receipt]), before)
        self.assertEqual([(line['message_id'], line['request_id'], line['output']) for line in before],
                         [('a', 'req_a', 7), ('b', 'req_b', 8)])

    def test_refused_gemini_reply_keeps_its_conversation(self):
        rows = [{'event': 'result', 'result': {'status': 'SUCCESS', 'conversation_id': 'c1', 'response': ''}}]
        with self.assertRaises(rc.UnusableReply):
            rc.gemini_turn(rows, '', '')
        receipt = {'vendor': 'gemini', 'role': 'gate', 'phase': 'EXEC', 'sequence': 1, 'usage_requests': []}
        path = self.root / 'empty.jsonl'
        path.write_text(json.dumps(rows[0]) + '\n')
        rc.Coordinator._drain_usage_stream(path, 0, b'', None, receipt, final=True)
        self.assertEqual(keylog.request_lines([receipt])[0]['session_id'], 'c1')
        self.assertEqual(keylog._sessions([receipt]),
                         [{'vendor': 'gemini', 'id': 'c1', 'role': 'gate', 'phase': 'EXEC', 'turns': 1}])
        unnamed = {key: value for key, value in receipt.items() if key != 'provider_session_id'}
        self.assertIsNone(keylog._sessions([unnamed])[0]['id'])

    def test_rollout_only_counts(self):
        """A Codex turn known only from its rollout: a count no row carries is null, a reported 0 stays 0."""
        self.done()
        sessions = Path(os.environ['CODEX_HOME']) / 'sessions'
        sessions.mkdir(parents=True, exist_ok=True)
        now = time.time()
        stamp = datetime.fromtimestamp(now).astimezone().isoformat()
        (sessions / 'rollout-only-thread.jsonl').write_text(json.dumps({'timestamp': stamp, 'type': 'event_msg', 'payload': {
            'type': 'token_count', 'info': {'last_token_usage': {'input_tokens': 9, 'output_tokens': 0},
                                            'total_token_usage': {'input_tokens': 9}}}}) + '\n')
        receipt = {'vendor': 'codex', 'role': 'author', 'phase': 'EXEC', 'sequence': 90, 'start': now - 5,
                   'provider_session_id': 'only-thread', 'usage_requests': []}
        argv = self.command(*OFF)[2:]
        co = rc.Coordinator(rc.configure_parser(rc.parser(), argv).parse_args(argv))
        stopped = threading.Event()
        stopped.set()
        live = dict(receipt)
        co._monitor_provider_usage(self.root / 'no-stream', live, stopped)
        recovered = dict(receipt)
        co.archive_abandoned_turn(recovered)
        for turn in (live, recovered):
            [line] = keylog.request_lines([turn])
            self.assertEqual((line['input'], line['cache_read'], line['output']), (9, None, 0))
            self.assert_time(line['ts'])
        for sequence, source, kept in ((91, 'turn.completed-stream', (9, 0)), (92, str(sessions / 'rollout-only-thread.jsonl') + ':1', (100, 10))):
            co.state['active'] = {**receipt, 'sequence': sequence, 'usage_requests': [{'input': 100, 'cached': 0, 'output': 10, 'source': source}]}
            co.abandon_stopped_turns()   # the session file replaces a total of the stream, never a fuller reading of itself
            self.assertEqual([(use['input'], use['output']) for use in co.state['abandoned_turns'][-1]['usage_requests']], [kept])

    @unittest.skipIf(os.name == 'nt', '--detach is POSIX only')
    def test_abort_of_a_stopped_turn(self):
        self.stop_during_first_turn()
        aborted = self.action('abort', *OFF)
        self.assertEqual(aborted.returncode, 0, aborted.stdout + aborted.stderr)
        self.assertNotIn('WARNING', aborted.stderr)
        self.assertEqual([turn['sequence'] for turn in self.state()['abandoned_turns']], [1])
        self.assertIsNone(self.state()['active'])
        [line] = self.lines()
        self.assertEqual((line['turn'], line['input'], line['cache_read'], line['output']), (1, 38, 10, 14))
        self.assertEqual(self.metrics()['sessions'][0]['turns'], 1)
        self.assert_sums(self.lines())

    def test_abort_keeps_the_usage_already_counted(self):
        self.done()
        argv = self.command(*OFF)[2:]
        co = rc.Coordinator(rc.configure_parser(rc.parser(), argv).parse_args(argv))
        started = [json.dumps({'type': 'stream_event', 'event': {'type': 'message_start', 'message': {
            'id': name, 'usage': {'input_tokens': 5, 'output_tokens': 1}}}}) + '\n' for name in 'abc']
        ended = json.dumps({'type': 'stream_event', 'event': {'type': 'message_delta', 'usage': {'output_tokens': 9}}}) + '\n'
        live = started[0] + started[1] + ended
        cases = {91: ('a request lost', started[0], (2, 10, 10), 0), 92: ('its end lost', started[0] + started[1], (2, 10, 10), 0),
                 93: ('unreadable', 'null\n', (2, 10, 10), 1), 94: ('went on after the stop', live + started[2], (3, 15, 11), 0)}
        for sequence, (case, evidence, expected, warnings) in cases.items():
            with self.subTest(case):
                receipt = {'vendor': 'claude', 'role': 'author', 'phase': 'EXEC', 'sequence': sequence, 'usage_requests': []}
                path = co.evidence / f'{sequence:03d}-exec-author.stdout.jsonl'
                path.write_text(live)
                rc.Coordinator._drain_usage_stream(path, 0, b'', None, receipt, final=True)
                co.state['active'] = receipt
                path.write_text(evidence)
                with patch('sys.stderr', new_callable=io.StringIO) as stderr:
                    co.abandon_stopped_turns()
                self.assertIsNone(co.state['active'])
                self.assertEqual(stderr.getvalue().count('WARNING'), warnings, stderr.getvalue())
                lines = keylog.request_lines([co.state['abandoned_turns'][-1]])
                self.assertEqual((len(lines), sum(line['input'] for line in lines), sum(line['output'] for line in lines)), expected)
                co.write_usage()
                counted = json.loads((self.run_dir / 'usage.json').read_text(encoding='utf-8'))['abandoned_turn_usage'][-1]
                self.assertEqual((counted['sequence'], len(counted['requests']), counted['input_tokens'], counted['output_tokens']),
                                 (sequence, *expected))
        (co.evidence / '095-exec-author.stdout.jsonl').write_text('null\n')
        with patch('sys.stderr', new_callable=io.StringIO) as stderr:
            co.archive_abandoned_turn({**receipt, 'sequence': 95})   # `resume --retry-uncertain` goes on in the same way
        self.assertIn('WARNING: evidence of a stopped turn not read', stderr.getvalue())
        self.assertEqual((co.state['abandoned_turns'][-1]['sequence'], len(co.state['abandoned_turns'][-1]['usage_requests'])), (95, 2))

    def test_two_drivers(self):
        self.done()
        first = self.driven()
        self.assertEqual(first, [('run', 'driver-a')])
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'driver-b'}):
            self.assertEqual(self.action('status', *OFF).returncode, 0)
            self.accept()
        self.assertEqual(self.driven(), [*first, ('accept', 'driver-b')])
        drivers = self.metrics()['drivers']
        self.assertEqual([(row['vendor'], row['id']) for row in drivers], [('claude', 'driver-a'), ('claude', 'driver-b')])
        for row in drivers:
            self.assert_time(row['from'])
            self.assert_time(row['to'])

    def test_driver_without_variable(self):
        del os.environ['CLAUDE_CODE_SESSION_ID']
        self.done()
        self.accept()
        [row] = self.metrics()['drivers']
        self.assertEqual((row['vendor'], row['id']), (None, None))
        self.assertLessEqual(row['from'], row['to'])

    def test_refused_and_repeated_commands_append_nothing(self):
        self.done()
        first = self.driven()
        before = (self.run_dir / 'state.json').read_bytes()
        for args in (('note', '--text', 'x'), ('accept',), ('run', '--wi', 'WI-OTHER'), ('resume', '--wi', 'WI-OTHER'),
                     ('resume',), ('run',)):
            self.action(args[0], *OFF, *args[1:])
            self.assertEqual(self.driven(), first, args)
        self.assertEqual((self.run_dir / 'state.json').read_bytes(), before)
        self.accept()
        accepted = self.driven()
        self.accept()
        self.action('abort', *OFF)
        self.assertEqual(self.driven(), accepted)

    def test_abort_and_repeat(self):
        self.held()
        for _ in range(2):
            result = self.action('abort', *OFF)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.driven(), [('run', 'driver-a'), ('abort', 'driver-a')])
        self.assertEqual(self.metrics()['status'], 'ABORTED')
        self.assertTrue(self.lines())

    def test_note_resume_and_reject_are_recorded(self):
        self.held()
        self.assertEqual(self.action('note', *OFF, '--text', 'Keep it short.').returncode, 0)
        resumed = self.action('resume', *OFF)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        rejected = self.run_operator_action('reject', *OFF, '--text', 'Also reject floats.')
        self.assertIn(rejected.returncode, (0, 2), rejected.stdout + rejected.stderr)
        self.assertEqual([action for action, _ in self.driven()], ['run', 'note', 'resume', 'reject'])

    def test_queue_gate_records_and_leaves_state_alone(self):
        self.held()
        before = (self.run_dir / 'state.json').read_bytes()
        command = [*self.command()[:2], 'queue-gate', '--workspace', str(self.workspace), '--workitem', str(self.workitem),
                   '--run-dir', str(self.run_dir), '--gate-vendor', opq.QUEUED_VENDOR, '--gate-model', opq.QUEUED_MODEL]
        refused = subprocess.run([*command, '--wi', 'WI-X'], cwd=self.root, text=True, capture_output=True)
        self.assertIn('queue-gate does not take --wi; nothing was queued', refused.stdout)
        self.assertEqual(len(self.driven()), 1)
        queued = subprocess.run(command, cwd=self.root, text=True, capture_output=True)
        self.assertEqual(queued.returncode, 0, queued.stdout + queued.stderr)
        self.assertEqual(self.driven()[-1], ('queue-gate', 'driver-a'))
        self.assertEqual((self.run_dir / 'state.json').read_bytes(), before)

    def stop_during_first_turn(self):
        hang = {'FAKE_STREAM_TWO_USAGE_THEN_HANG': '1'}
        started = self.run_coordinator(*OFF, '--detach', '--timeout', '600', env=hang)
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        deadline = time.monotonic() + tsc.scaled(60)
        while time.monotonic() < deadline:
            path = self.run_dir / 'state.json'
            active = (json.loads(path.read_text()).get('active') or {}) if path.exists() else {}
            if len(active.get('usage_requests', [])) == 2:
                break
            time.sleep(0.1)
        stopped = self.action('stop', *OFF)
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)

    @unittest.skipIf(os.name == 'nt', '--detach is POSIX only')
    def test_stop_and_the_abandoned_turn(self):
        self.stop_during_first_turn()
        self.assertEqual(self.action('stop', *OFF).returncode, 0)   # nothing is running any more
        self.assertEqual([action for action, _ in self.driven()], ['run', 'stop'])
        resumed = self.action('resume', *OFF, '--retry-uncertain')
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        self.accept()
        first = self.lines()[0]
        self.assertEqual((first['turn'], first['session_id'], first['input'], first['cache_read'], first['output']),
                         (1, 'fake-codex-thread', 38, 10, 14))
        self.assertEqual(sum(line['turn'] == 1 for line in self.lines()), 1)
        self.assert_sums(self.lines())

    def test_work_item_id_sources(self):
        self.assertEqual(keylog.title_work_id('chore: v3 (WI-WAITING-LIST) — done'), 'WI-WAITING-LIST')
        self.assertEqual(keylog.title_work_id('WI-A1：修复'), 'WI-A1')
        self.assertIsNone(keylog.title_work_id('SWI-1 has none'))
        self.assertIsNone(keylog.title_work_id(None))
        self.workitem.write_text('# WI-TITLE: toy\nCreate sum_ints; reject booleans.\n')
        self.done()
        self.assertEqual(self.state()['work_item']['id'], 'WI-TITLE')
        for args in (('resume', '--wi', 'WI-X'), ('status', '--wi', 'WI-X'), ('run', '--wi', ' ')):
            refused = self.action(args[0], *OFF, *args[1:])
            self.assertIn('REFUSED: --wi', refused.stdout, refused.stdout + refused.stderr)

    def test_explicit_work_item_id(self):
        self.workitem.write_text('# WI-TITLE: toy\nCreate sum_ints; reject booleans.\n')
        self.done((*OFF, '--wi', 'ITEM-7'))
        self.accept()
        self.assertEqual(self.metrics()['work_item']['id'], 'ITEM-7')

    def test_replanned_run(self):
        self.held((*ON, '--wi', 'WI-KEPT'))
        branch = self.state()['work_item']['branch']
        earlier = len(self.state()['turns'])
        planned = self.action('note', *ON, '--replan', '--text', 'Also accept an empty list.', '--include-path', 'sum_ints.py')
        self.assertEqual(planned.returncode, 0, planned.stdout + planned.stderr)
        resumed = self.action('resume', *ON)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        self.accept(ON)
        item = self.metrics()['work_item']
        self.assertEqual((item['id'], item['branch']), ('WI-KEPT', branch))
        turns = [line['turn'] for line in self.lines()]
        self.assertEqual(turns, sorted(turns))
        self.assertEqual(sum(row['turns'] for row in self.metrics()['sessions']), earlier + len(self.state()['turns']))
        self.assertEqual([action for action, _ in self.driven()], ['run', 'note', 'resume', 'accept'])

    def test_old_state(self):
        self.done()
        state = self.state()
        del state['work_item']
        for turn in state['turns']:
            for key in ('request_log', 'request_total', 'effort', 'usage_read_at', 'usage_keys', 'stream_model'):
                turn.pop(key, None)
            if turn['vendor'] == 'claude':
                turn.pop('provider_session_id', None)
        parent = next(turn for turn in state['turns'] if turn['vendor'] == 'claude')
        parent['reported_model'] = 'claude-parent'
        sub = {'input': 0, 'cached': 0, 'output': 0, 'source': 'subagent-message', 'message_id': 'sub',
               'parent_tool_use_id': 'tool'}
        parent['usage_requests'].append(sub)
        (self.run_dir / 'state.json').write_text(json.dumps(state))
        (self.run_dir / keylog.DRIVERS).unlink()
        keylog.write_keylog(self.run_dir, state)
        [sub] = [line for line in self.lines() if line['message_id'] == 'sub']
        self.assertEqual((sub['model'], sub['uncached'], sub['cache_read'], sub['output']), (None, 0, 0, 0))
        self.assertIn('claude-parent', [line['model'] for line in self.lines() if line['turn'] == sub['turn']])
        claude = [line for line in self.lines() if line['vendor'] == 'claude' and line['message_id'] != 'sub']
        self.assertTrue(claude)
        for line in claude:
            self.assertEqual((line['uncached'], line['input'], line['cache_write_5m'], line['cache_write_1h'],
                              line['cache_read'], line['output'], line['ts'], line['session_id'], line['effort']),
                             (15, None, None, None, 20, 12, None, None, 'low'))
        self.assert_sums(self.lines())
        self.assertEqual(self.metrics()['drivers'], [])
        self.assertEqual((self.metrics()['work_item']['id'], self.metrics()['work_item']['branch']), (None, None))
        self.assertIn(None, [row['id'] for row in self.metrics()['sessions']])
        self.assertEqual(self.metrics()['state_version'], rc.STATE_VERSION)

    def test_write_errors(self):
        self.done()
        kept = self.tars()
        blocked = self.log() / keylog.REQUESTS
        blocked.mkdir(parents=True)
        result = self.accept()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr.count('WARNING: key log not written, nothing deleted'), 1, result.stderr)
        self.assertEqual((self.state()['status'], self.tars()), ('ACCEPTED', kept))
        self.assertFalse((self.log() / 'metrics.json').exists())
        blocked.rmdir()
        self.apply()
        self.assertIn('sessions', self.metrics())
        self.assertTrue(self.lines())

    def test_driver_append_error(self):
        self.done()
        (self.run_dir / keylog.DRIVERS).unlink()
        (self.run_dir / keylog.DRIVERS).mkdir()
        result = self.accept()
        self.assertEqual((result.returncode, self.state()['status']), (0, 'ACCEPTED'))
        self.assertEqual(result.stderr.count('WARNING: driving session not recorded'), 1, result.stderr)
        self.assertEqual(self.metrics()['drivers'], [])

    def test_cleanup_keeps_files(self):
        self.done(env=DETAILED)
        self.accept()
        before, drivers = self.contents(), (self.run_dir / keylog.DRIVERS).read_bytes()
        self.apply()
        keylog.write_keylog(self.run_dir, self.state())
        self.assertEqual(self.contents(), before)
        self.assertEqual((self.run_dir / keylog.DRIVERS).read_bytes(), drivers)


if __name__ == '__main__':
    unittest.main()

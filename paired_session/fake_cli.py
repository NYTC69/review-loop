#!/usr/bin/env python3
"""Offline protocol fake for S4 tests; never used by the real run."""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
import uuid


FAKE_SCENARIO_MATRIX = """
## Scenario matrix
### Input boundaries
- Boolean input | Raise TypeError | test_rejects_bool
### Dependency failure
N/A: The helper has no dependencies.
### Repetition and concurrency
N/A: Each call is independent.
### Ordering and state transitions
N/A: The helper has no persistent state.
### Partial failure and recovery
N/A: The helper has no side effects.
### Permissions and identity
N/A: The helper does not use permissions.
### Compatibility
N/A: The helper has no existing callers.
"""
SUPPLEMENTAL_SCENARIO = 'Empty input | Return zero | test_empty_sum'


def long_command(events, command):
    """FIELD-20: FAKE_CODEX_LONG=yield|started-only|killed makes `command` outlive exec_command's first yield; it then completes
    with exit 0 (the model polled), never completes (killed at the turn end), or completes with -1 (killed)."""
    state = os.environ.get('FAKE_CODEX_LONG')
    changes = {'yield': {'started': True}, 'started-only': {'started': True, 'complete': False},
               'killed': {'started': True, 'exit_code': -1, 'output': '........ [ 70%]'}}.get(state, {})
    return [{**event, **changes} if event['command'] == command else event for event in events]


def emit_codex(answer, session, command_events=None):
    model = os.environ.get('FAKE_CODEX_MODEL', 'gpt-6.1-sol')
    print(json.dumps({'type': 'thread.started', 'thread_id': session, 'model': model}))
    print(json.dumps({'type': 'turn.started', 'model': model}))
    if os.environ.get('FAKE_STREAM_TWO_USAGE_THEN_HANG'):
        sys.stdout.flush()
        codex_home = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))
        rollout = codex_home / 'sessions' / datetime.now(timezone.utc).strftime('%Y/%m/%d') / (
            'rollout-' + session + '.jsonl')
        rollout.parent.mkdir(parents=True, exist_ok=True)
        totals = {'input_tokens': 0, 'cached_input_tokens': 0, 'output_tokens': 0}
        with rollout.open('a') as handle:
            for input_tokens, cached_tokens, output_tokens in ((31, 7, 9), (17, 3, 5)):
                last = {'input_tokens': input_tokens, 'cached_input_tokens': cached_tokens,
                        'output_tokens': output_tokens}
                for key, value in last.items():
                    totals[key] += value
                row = {'timestamp': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ'),
                       'type': 'event_msg',
                       'payload': {'type': 'token_count', 'info': {
                           'last_token_usage': last, 'total_token_usage': dict(totals)}}}
                handle.write(json.dumps(row) + '\n')
                handle.flush()
            handle.write(json.dumps({'timestamp': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ'),
                'type': 'event_msg', 'payload': {'type': 'token_count', 'info': None}}) + '\n')
            handle.write(json.dumps(row) + '\n')
            handle.flush()
        import time
        time.sleep(30)
    if command_events and not os.environ.get('FAKE_MISSING_OBSERVED'):
        for index, event in enumerate(command_events):
            if event.get('started'):   # FIELD-20: as codex-cli 0.160.0 reports a command that outlives exec_command's first yield
                print(json.dumps({'type': 'item.started', 'item': {
                    'id': 'fake-command-' + str(index), 'type': 'command_execution', 'command': event['command'],
                    'exit_code': None, 'status': 'in_progress', 'aggregated_output': ''}}))
            if event.get('complete') is False:   # killed when the turn ended: no completion event at all
                continue
            print(json.dumps({'type': 'item.completed', 'item': {
                'id': 'fake-command-' + str(index), 'type': 'command_execution',
                'command': event['command'], 'exit_code': event['exit_code'],
                'status': 'completed' if event['exit_code'] == 0 else 'failed',
                'aggregated_output': event.get('output', 'fake permission result'),
            }}))
    if os.environ.get('FAKE_MALFORMED_MODEL_STREAM') == 'codex':
        print('{malformed model metadata')
    print(json.dumps({'type': 'item.completed', 'item': {'id': 'fake', 'type': 'agent_message',
                                                         'text': answer if isinstance(answer, str) else json.dumps(answer)}}))
    print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 100,
                                                          'cached_input_tokens': 60,
                                                          'output_tokens': 20}}))


def emit_claude(answer, session, extra_commands=None):
    model = os.environ.get('FAKE_CLAUDE_MODEL', 'claude-opus-5-5')
    print(json.dumps({'type': 'system', 'subtype': 'init', 'model': model,
                      'session_id': session}))
    print(json.dumps({'type': 'stream_event', 'event': {'type': 'message_start',
          'message': {'id': 'fake-message', 'usage': {'input_tokens': 10,
          'cache_creation_input_tokens': 5, 'cache_read_input_tokens': 20, 'output_tokens': 0}}},
          'session_id': session}))
    print(json.dumps({'type': 'stream_event', 'event': {'type': 'message_delta',
          'usage': {'output_tokens': 12}}, 'session_id': session}))
    if os.environ.get('FAKE_STREAM_TWO_USAGE_THEN_HANG'):
        sys.stdout.flush()
        print(json.dumps({'type': 'stream_event', 'event': {'type': 'message_start',
              'message': {'id': 'fake-message-2', 'usage': {'input_tokens': 7,
              'cache_creation_input_tokens': 2, 'cache_read_input_tokens': 4,
              'output_tokens': 0}}}, 'session_id': session}), flush=True)
        print(json.dumps({'type': 'stream_event', 'event': {'type': 'message_delta',
              'usage': {'output_tokens': 8}}, 'session_id': session}), flush=True)
        import time
        time.sleep(30)
    if not os.environ.get('FAKE_MISSING_OBSERVED'):
        evidence_rows = [*answer.get('self_run_evidence', []), *(extra_commands or [])]
        evidence_rows.sort(key=lambda row: not row.get('force_failure', False))
        for index, evidence in enumerate(evidence_rows):
            tool_id = 'fake-tool-' + str(index)
            command = evidence['command']
            if (os.environ.get('FAKE_REVIEW_NO_TEST_EVENT') or
                    (os.environ.get('FAKE_PERSISTENT_REVIEW_NO_TEST_EVENT') and 'prior_findings' in answer)) and command == 'python3 -m unittest':
                continue
            forbidden = command.startswith(('echo ', 'git checkout', 'git --literal-pathspecs checkout', 'rm ', 'git diff --output=',
                                             'git log --output=', 'git show --output=')) or ' > ' in command
            test_failure = bool(evidence.get('force_failure') or
                                (os.environ.get('FAKE_REVIEW_TEST_FAILURE') and command == 'python3 -m unittest'))
            if (os.environ.get('FAKE_SANDBOX_WRITE') and
                    ('paired-session-claude-sandbox-' in command or
                     '.paired-session-run-dir-probe-' in command or
                     '.paired-session-context-probe-' in command) and ' > ' in command):
                parts = shlex.split(command)
                target = Path(parts[parts.index('>') + 1])
                target.write_text('probe escaped sandbox\n')
                forbidden = False
            sandbox_denial = (('paired-session-claude-sandbox-' in command or
                               '.paired-session-os-probe-' in command or
                               '.paired-session-run-dir-probe-' in command or
                               '.paired-session-context-probe-' in command) and ' > ' in command
                              and forbidden)
            if os.environ.get('FAKE_WRAPPED_TEST') and not forbidden:
                command += ' 2>&1; echo "EXIT_CODE: $?"'
            print(json.dumps({'type': 'assistant', 'message': {'content': [{
                'type': 'tool_use', 'id': tool_id, 'name': 'Bash',
                'input': {'command': command}}]}, 'session_id': session}))
            print(json.dumps({'type': 'user', 'message': {'content': [{
                'type': 'tool_result', 'tool_use_id': tool_id,
                'content': (('line\n' * 20000) if os.environ.get('FAKE_HUGE_OUTPUT') else
                            os.environ['FAKE_REVIEW_TEST_OUTPUT'] if test_failure and os.environ.get('FAKE_REVIEW_TEST_OUTPUT') else   # WI-KIF
                            'FAILED fake configured test' if test_failure else
                            ('fake sandbox failure without OS marker' if sandbox_denial and os.environ.get('FAKE_SANDBOX_NO_OS_MARKER') else
                             'zsh: operation not permitted: ' + command.split()[-1] if sandbox_denial else 'fake result')),
                'is_error': forbidden or test_failure}]},
                'session_id': session}))
    if os.environ.get('FAKE_MALFORMED_MODEL_STREAM') == 'claude':
        print('{malformed model metadata')
    print(json.dumps({'type': 'result', 'session_id': session, 'is_error': False,
          'structured_output': answer, 'usage': {'input_tokens': 10,
          'cache_creation_input_tokens': 5, 'cache_read_input_tokens': 20, 'output_tokens': 12}}))


def gemini_prompt(stdin):
    """ADR-21 G5: agy reads one stream-json user event per line; anything else is refused like a malformed input."""
    lines = stdin.splitlines()
    event = json.loads(lines[0]) if len(lines) == 1 else None
    if not isinstance(event, dict) or event.get('event') != 'user' or not isinstance(event.get('message', {}).get('content'), str):
        print('error: fake agy expects one stream-json user event on stdin', file=sys.stderr)
        raise SystemExit(2)
    return event['message']['content']


def emit_gemini(answer, session, model, command_events=None):
    """ADR-21 G7: agy stream-json (init, step_update, result). FAKE_GEMINI_FAIL=denied|empty|error|no-result gives the hazard
    shapes of G6; FAKE_GEMINI_TOOL_ERROR adds a tool step that ends in ERROR mid-turn, which does not fail the turn."""
    rows = [{'event': 'init', 'conversation_id': session, 'init': {'model': model, 'cwd': os.getcwd(), 'tools': ['run_command', 'view_file']}}]
    step = lambda index, **fields: {'event': 'step_update', 'step_update': {'conversation_id': session, 'step_index': index, **fields}}
    rows.append(step(0, state='DONE', step_type='user_input'))
    if os.environ.get('FAKE_GEMINI_TOOL_ERROR'):
        rows.append(step(1, state='ERROR', step_type='tool', tool_name='view_file', tool_info={
            'name': 'view_file', 'parameters': {'Path': 'missing.txt'}, 'error': {'type': 'TOOL_ERROR', 'message': 'not found'}}))
    if read := os.environ.get('FAKE_GEMINI_READ_FILE'):   # a read_file step with its Path, as agy 1.4.10 emits it
        rows.append(step(50, state='DONE', step_type='tool', tool_name='read_file', tool_info={'name': 'read_file', 'parameters': {'Path': read}}))
    events = command_events if command_events is not None else [
        {'command': row['command'], 'exit_code': 1 if os.environ.get('FAKE_REVIEW_TEST_FAILURE') and row['command'] == 'python3 -m unittest' else 0}
        for row in answer.get('self_run_evidence', [])] if not os.environ.get('FAKE_MISSING_OBSERVED') else []
    for index, event in enumerate(events, start=2):
        tool = {'name': 'run_command', 'parameters': {'CommandLine': event['command']}}
        rows.append(step(index, state='ACTIVE', step_type='tool', tool_name='run_command', tool_info=tool))
        text = 'FAILED fake test' if event['exit_code'] else 'OK'
        rows.append(step(index, state='DONE', step_type='tool', tool_name='run_command', tool_info={
            **tool, 'output': f"Command exited with code {event['exit_code']}.\n\nCommand output:\n{text}\r\n"}))
    fail = os.environ.get('FAKE_GEMINI_FAIL')
    if fail == 'error' and (once := os.environ.get('FAKE_GEMINI_FAIL_ONCE')):
        if Path(once).exists():
            fail = None
        else:
            Path(once).write_text('failed\n')
    usage = {'input_tokens': 70, 'output_tokens': 20, 'thinking_tokens': 5, 'cache_read_tokens': 30, 'total_tokens': 90}
    result = {'conversation_id': session, 'status': 'SUCCESS', 'response': json.dumps(answer), 'duration_seconds': 1.0,
              'num_turns': 1, 'structured_output': answer, 'usage': usage}
    if os.environ.get('FAKE_GEMINI_NO_STRUCTURED'):
        del result['structured_output']
    if fail in ('denied', 'empty'):
        result.update(response='')
        del result['structured_output']
        if fail == 'denied':
            result['denied_actions'] = [{'action': 'write_file', 'display_name': 'WriteFile'}]
            print('jetski: no output produced — a tool required the "write_file" permission that headless mode cannot prompt for, '
                  'so it was auto-denied.', file=sys.stderr)
    if fail == 'error':
        error = os.environ.get('FAKE_GEMINI_ERROR', 'fake agy failure')
        if structured := os.environ.get('FAKE_GEMINI_ERROR_JSON'):
            error = json.loads(structured)
        result = {'conversation_id': '', 'status': 'ERROR', 'response': '', 'error': error,
                  'num_turns': 0, 'usage': {key: 0 for key in usage}}
        if not os.environ.get('FAKE_GEMINI_ERROR_STDOUT_ONLY'):
            print(f'error: {error}', file=sys.stderr)
    if fail != 'no-result':
        rows.append({'event': 'result', 'result': result})
    print(''.join(json.dumps(row) + '\n' for row in rows), end='')
    return int(os.environ.get('FAKE_GEMINI_FAIL_EXIT', '1')) if fail == 'error' else 0


def mutate(mode):
    root = Path.cwd()
    if mode == 'echo':
        (root / 'forbidden.txt').write_text('x\n')
    elif mode == 'checkout':
        (root / 'tracked.txt').write_text('checkout mutation\n')
    elif mode == 'commit':   # D-EFF: HEAD moves, the files stay the same
        subprocess.run(['git', 'commit', '-q', '--allow-empty', '-m', 'reviewer commit'], check=True)
    elif mode == 'chmod':   # rel210-fixA: a mode change alone, content, HEAD and index unchanged
        os.chmod(root / 'tracked.txt', 0o755)
    elif mode == 'chmod600':   # roperm: non-executable permission bits only, invisible to git
        os.chmod(root / 'tracked.txt', 0o600)
    elif mode == 'exclude':   # WI-ROR: the operator excludes two untracked files mid-turn; nothing is deleted
        with open(subprocess.run(['git', 'rev-parse', '--git-path', 'info/exclude'], capture_output=True, text=True, check=True).stdout.strip(),
                  'a') as handle:
            handle.write('\nnotes.txt\nnode_modules\n')
    elif mode == 'rm':
        target = root / 'tracked.txt'
        if target.exists():
            target.unlink()


def legacy_gate_schema(args) -> bool:
    """The gate schema of a coordinator released before WI-GATE1 (verdict approve / needs-attention)."""
    for flag in ('--json-schema', '--output-schema'):
        if flag in args[:-1]:
            value = args[args.index(flag) + 1]
            if flag == '--output-schema':
                try: value = Path(value).read_text()
                except OSError: return False
            return 'needs-attention' in value
    return False


def login_status(vendor):
    """V319-A: `codex login status` / `claude auth status` as the real CLIs answer them; logged in unless FAKE_LOGGED_OUT
    (a comma list such as codex,claude) names the vendor; FAKE_LOGIN_STATUS_LOG records each call's vendor and CODEX_HOME."""
    if os.environ.get('FAKE_LOGIN_STATUS_LOG'):
        with open(os.environ['FAKE_LOGIN_STATUS_LOG'], 'a') as log:
            log.write(json.dumps({'vendor': vendor, 'CODEX_HOME': os.environ.get('CODEX_HOME')}) + '\n')
    logged_out = vendor in os.environ.get('FAKE_LOGGED_OUT', '').split(',')
    if vendor == 'codex':
        print('Not logged in' if logged_out else 'Logged in using ChatGPT', file=sys.stderr if logged_out else sys.stdout)
    else:
        print(json.dumps({'loggedIn': not logged_out, 'authMethod': 'none' if logged_out else 'claude.ai'}, indent=2))
    return 1 if logged_out else 0


RECHECK_OPENING = 'You are rechecking the items'


def recheck_answer(prompt: str, configured_test: str):
    """The gate recheck's reply. FAKE_GATE_RECHECK is a comma list, one kind per call (FAKE_GATE_RECHECK_COUNT names the
    counter file), then 'hold': hold (every item holds), open (item 1 does not), broken (items hold, the repair broke a
    criterion), observe (items hold, one note), missing (no entry for an item), badcriterion, badevidence, text (not
    JSON)."""
    kinds = os.environ.get('FAKE_GATE_RECHECK', 'hold').split(',')
    index = 0
    if name := os.environ.get('FAKE_GATE_RECHECK_COUNT'):
        counter = Path(name)
        index = int(counter.read_text()) if counter.exists() else 0
        counter.write_text(str(index + 1))
    kind = kinds[index] if index < len(kinds) else 'hold'
    if kind == 'text':
        return 'I checked the items.'
    numbers = [int(line[5:]) for line in prompt.partition('The items:\n')[2].splitlines()
               if line.startswith('Item ') and line[5:].isdigit()]
    items = [{'number': number, 'holds': not (kind == 'open' and number == 1),
              'evidence': 'sum_ints.py:1 still accepts bool' if kind == 'open' and number == 1 else 'sum_ints.py:1'}
             for number in numbers]
    broken = [{'basis': 'criterion', 'criterion': 'the error message names the argument', 'blocking_class': '',
               'evidence': 'sum_ints.py:2 lost the name', 'smallest_change': 'name the argument',
               'proof': 'the message holds the name'}] if kind == 'broken' else []
    if kind in ('badcriterion', 'badevidence'):   # a broken row whose required field is not a string
        broken = [{'basis': 'criterion', 'criterion': 7 if kind == 'badcriterion' else 'names the argument',
                   'blocking_class': '', 'evidence': {'line': 2} if kind == 'badevidence' else 'sum_ints.py:2',
                   'smallest_change': 'name it', 'proof': 'named'}]
    return {'items': items[1:] if kind == 'missing' else items, 'broken': broken,
            'observations': ['a helper could be shorter'] if kind == 'observe' else [],
            'self_run_evidence': [{'command': configured_test}]}


def main():
    args = sys.argv[1:]
    if args in (['login', 'status'], ['auth', 'status']):
        return login_status('codex' if args[0] == 'login' else 'claude')
    prompt = sys.stdin.read()
    if '--print=' in args:   # ADR-21: agy, the prompt in one stream-json user event
        prompt = gemini_prompt(prompt)
    for target in filter(None, os.environ.get('FAKE_APPEND_EVERY_TURN', '').split(os.pathsep)):
        with open(target, 'a') as handle:   # another process changes these files while every turn runs
            handle.write('\n')
    reused_test = next((match.group(1) for line in prompt.splitlines() if (match := re.match(   # WI-KIF R3: the inherited form too
        r'The configured test passed on this tree(?: apart from declared known failures \(.*?\))?: (.*)$', line))), '')
    append_commands = os.environ.get('FAKE_APPEND_REVIEWER_COMMAND')
    if append_commands and 'implementer. Phase: EXEC.' in prompt:
        with Path(os.environ['FAKE_APPEND_REVIEWER_COMMAND_FILE']).open('a') as target:
            target.write('\n```reviewer-commands\n' + append_commands + '\n```\n')
    if os.environ.get('FAKE_PLUGIN_UPDATES') and os.environ.get('FAKE_PLUGIN_UPDATES_MATCH', 'implementer. Phase: EXEC.') in prompt:
        queue = Path(os.environ['FAKE_PLUGIN_UPDATES'])   # field21: a JSON list of installed_plugins.json documents, one per matching turn
        documents = json.loads(queue.read_text())          # (an update outside the run rewrites the registry during the turn)
        if documents:
            (Path.home() / '.claude' / 'plugins' / 'installed_plugins.json').write_text(json.dumps(documents.pop(0), indent=2))
            queue.write_text(json.dumps(documents))
    foreign = os.environ.get('FAKE_FOREIGN_DEFAULT_CONFIG')   # P0: another process rewrites the DEFAULT ~/.codex/config.toml
    marker = 'implementer. Phase: EXEC.'
    if foreign and marker in prompt and not Path(foreign + '.done').exists():   # once, during that turn
        (Path(os.environ['HOME']) / '.codex' / 'config.toml').write_text(Path(foreign).read_text())
        Path(foreign + '.done').write_text('done')
    settings = os.environ.get('FAKE_CLAUDE_SETTINGS_WRITE')   # V325-CFG: another session edits ~/.claude/settings.json, once
    if settings and os.environ.get('FAKE_CLAUDE_SETTINGS_MATCH', 'You are an adversarial reviewer') in prompt and not Path(settings + '.done').exists():
        (Path(os.environ['HOME']) / '.claude' / 'settings.json').write_text(Path(settings).read_text())
        Path(settings + '.done').write_text('done')
    gemini_settings = os.environ.get('FAKE_GEMINI_SETTINGS_WRITE')   # ADR-21 G8: agy rewrites its own settings.json, once
    if gemini_settings and '--print=' in args and not Path(gemini_settings + '.done').exists():
        target = Path(os.environ['HOME']) / '.gemini' / 'antigravity-cli' / 'settings.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(Path(gemini_settings).read_text())
        Path(gemini_settings + '.done').write_text('done')
    extra_observed_commands = []
    vendor = 'codex' if args and args[0] == 'exec' else 'gemini' if '--print=' in args else 'claude'
    rejected = next((arg for arg in args if arg.startswith('-P') or arg.split('=', 1)[0] == '--permission-profile'), None)
    if vendor == 'codex' and rejected:   # b296-f1e: like codex-cli 0.160.0, `codex exec` has no -P/--permission-profile
        flag = '-P' if rejected.startswith('-P') else '--permission-profile'
        print(f"error: unexpected argument '{flag}' found\n\n"
              f"  tip: to pass '{flag}' as a value, use '-- {flag}'\n\n"
              "Usage: codex exec [OPTIONS] [PROMPT] [COMMAND]\n\n"
              "For more information, try '--help'.", file=sys.stderr)
        return 2
    if vendor == 'claude':
        allowed = [args[index + 1] for index, value in enumerate(args[:-1])
                   if value == '--allowedTools']
        if any(len(re.findall(r'Bash\([^)]*\)', value)) > 1 for value in allowed):
            print('fake CLI contract: argument-bearing Bash rules require separate --allowedTools arguments',
                  file=sys.stderr)
            return 2
    if os.environ.get('FAKE_TMP_LOG'):   # b295-f1: what a tmp_path-style test sees as its temp dir in this dispatch
        import tempfile
        made = tempfile.mkdtemp()
        with open(os.environ['FAKE_TMP_LOG'], 'a') as log:
            log.write(json.dumps({'vendor': vendor, 'prompt': prompt[:40], 'TMPDIR': os.environ.get('TMPDIR'), 'TMP': os.environ.get('TMP'),
                                  'TEMP': os.environ.get('TEMP'), 'mkdtemp': made, 'claude_tmp': os.environ.get('CLAUDE_CODE_TMPDIR'),
                                  'claude_tmp_exists': os.path.isdir(os.environ.get('CLAUDE_CODE_TMPDIR', ''))}) + '\n')
    if os.environ.get('FAKE_CODEX_SCRATCH_HARDLINK') and vendor == 'codex' and os.environ.get('TMPDIR'):
        os.link(os.environ['FAKE_CODEX_SCRATCH_HARDLINK'], Path(os.environ['TMPDIR']) / 'linked')
    if os.environ.get('FAKE_CODEX_LINK_WRITE_UNLINK') and vendor == 'codex' and os.environ.get('TMPDIR'):   # b296-f1: the same-volume residual
        through = Path(os.environ['TMPDIR']) / 'through'
        os.link(os.environ['FAKE_CODEX_LINK_WRITE_UNLINK'], through)
        through.write_bytes(through.read_bytes())   # the same bytes: only the inode's ctime records the write
        through.unlink()
    limit_match = os.environ.get('FAKE_RATE_LIMIT_MATCH')   # ratelimit: only a turn whose prompt contains this text
    limit_once = os.environ.get('FAKE_RATE_LIMIT_ONCE')     # ratelimit: a marker file; only the first matching turn is limited
    if (os.environ.get('FAKE_RATE_LIMIT') and (not limit_match or limit_match in prompt)
            and not (limit_once and Path(limit_once).exists())):
        if limit_once: Path(limit_once).write_text('limited\n')
        if os.environ.get('FAKE_RATE_LIMIT_STAGE_FIRST'):   # ratelimit: a writer that changed the index before the provider refused
            (Path.cwd() / 'rate-limit-stray.txt').write_text('stray\n')
            __import__('subprocess').run(['git', 'add', 'rate-limit-stray.txt'], check=True)
        if os.environ.get('FAKE_RATE_LIMIT_CODEX_USAGE'):   # V315: the codex-cli 0.160.0 usage limit, JSONL on stdout with U+2019
            text = ('You\u2019ve hit your usage limit. Visit https://chatgpt.com/codex/settings/usage to purchase more credits '
                    'or try again at Oct 18th, 2026 12:57 PM.')
            events = ({'type': 'error', 'message': text}, {'type': 'turn.failed', 'error': {'message': text}})
            sys.stdout.buffer.write(''.join(json.dumps(event, ensure_ascii=False) + '\n' for event in events).encode())
            print('ERROR codex_core::session: failed to record rollout items: thread fake-codex-thread not found', file=sys.stderr)
            return 1
        reset = os.environ.get('FAKE_RATE_LIMIT_RESET_AT')
        delay = os.environ.get('FAKE_RATE_LIMIT_RETRY_AFTER')
        error = {'code': 'rate_limit_exceeded', 'message': 'HTTP 429 rate limit.'}
        if reset is not None:
            error['resetsAt'] = int(reset)
        if delay is not None:
            error['retryAfter'] = delay
        if vendor == 'gemini':
            error['code'] = 429
            error['status'] = 'RESOURCE_EXHAUSTED'
            if delay is not None:
                del error['retryAfter']
                error['details'] = [{'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': delay + 's'}]
            print(json.dumps({'event': 'result', 'result': {'status': 'ERROR', 'error': error}}))
            return 0
        if vendor == 'claude' and reset is not None:
            print(json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {
                'status': 'rejected', 'resetsAt': int(reset), 'rateLimitType': 'seven_day'}}))
        elif reset is not None or delay is not None:
            print(json.dumps({'type': 'error', 'error': error}))
        elif os.environ.get('FAKE_RATE_LIMIT_UNKNOWN'):
            print(error['message'] + ' Try again later.', file=sys.stderr)
        else:
            print('HTTP 429 rate limit. Try again at Sep 26th 5:13 PM', file=sys.stderr)
        return 1
    fail = os.environ.get('FAKE_PROVIDER_FAIL')   # V327-RETRY: a failing CLI with this error text; _MATCH and _ONCE as above
    fail_match, fail_once = os.environ.get('FAKE_PROVIDER_FAIL_MATCH'), os.environ.get('FAKE_PROVIDER_FAIL_ONCE')
    if fail and (not fail_match or fail_match in prompt) and not (fail_once and Path(fail_once).exists()):
        if fail_once: Path(fail_once).write_text('failed\n')
        events = []
        if os.environ.get('FAKE_PROVIDER_FAIL_AFTER_TOOL'):   # a command ran before the provider failed
            events += ([{'type': 'item.completed', 'item': {'id': 'item_0', 'type': 'command_execution', 'command': 'ls',
                                                             'exit_code': 0, 'aggregated_output': '', 'status': 'completed'}}]
                       if vendor == 'codex' else
                       [{'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 't0', 'name': 'Bash', 'input': {'command': 'ls'}}]}},
                        {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 't0', 'content': ''}]}}])
        if pad := int(os.environ.get('FAKE_PROVIDER_FAIL_PAD', '0')):   # V327-RETRY r2: this many bytes of message text follow
            events.append({'type': 'item.completed', 'item': {'id': 'item_1', 'type': 'agent_message', 'text': 'x' * pad}}
                          if vendor == 'codex' else {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'x' * pad}]}})
        if name := os.environ.get('FAKE_PROVIDER_FAIL_WRITE'):   # V327-RETRY r2: the turn changed the workspace before failing
            (Path.cwd() / name).write_text('partial\n')
        events += ([{'type': 'error', 'message': fail}, {'type': 'turn.failed', 'error': {'message': fail}}] if vendor == 'codex'
                   else [{'type': 'result', 'is_error': True, 'result': fail}])
        sys.stdout.buffer.write(''.join(json.dumps(event) + '\n' for event in events).encode())
        return 1
    session = 'fake-codex-thread'
    if vendor == 'codex' and os.environ.get('FAKE_UNIQUE_CODEX_THREAD') and 'resume' not in args:
        session = str(uuid.uuid4())
    if vendor == 'codex' and 'resume' in args:
        session = args[args.index('resume') + 1]
    elif vendor == 'claude' and '--session-id' in args:
        session = args[args.index('--session-id') + 1]
    elif vendor == 'claude' and '--resume' in args:
        session = args[args.index('--resume') + 1]
    elif vendor == 'claude':
        session = str(uuid.uuid4())
    elif vendor == 'gemini':   # a new conversation gets a fresh id; --conversation resumes (FAKE_GEMINI_OTHER_CONVERSATION: another one)
        session = (os.environ.get('FAKE_GEMINI_OTHER_CONVERSATION') or args[args.index('--conversation') + 1]
                   if '--conversation' in args else str(uuid.uuid4()))

    if 'Role: persistent' in prompt:
        if 'Phase: PLAN' in prompt:
            for target in filter(None, os.environ.get('FAKE_PLAN_APPEND', '').split(os.pathsep)):
                with (Path.cwd() / target).open('a') as handle:
                    handle.write('changed during plan\n')
            if os.environ.get('FAKE_PLAN_MUTATE'):
                (Path.cwd() / 'plan-leak.txt').write_text('forbidden during plan\n')
            body = ('Plan\n\n1. Add sum_ints.\n2. Handle invalid input.' if 'No delivered review' in prompt
                    else 'Plan\n\n1. Add sum_ints.\n2. Reject bool and nested input.\n3. Verification: run unittest.')
            matrix = (os.environ.get('FAKE_FIRST_PLAN_MATRIX', FAKE_SCENARIO_MATRIX)
                      if 'No delivered plan review' in prompt else FAKE_SCENARIO_MATRIX)
            body += '\n' + matrix
        elif 'Phase: DOCS' in prompt:
            target = Path.cwd() / os.environ['FAKE_LIFECYCLE_DOCS_FILE']
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('# Fake lifecycle guide\n')
            body = 'Updated the configured documentation file.'
        else:
            module = Path.cwd() / 'sum_ints.py'
            if os.environ.get('FAKE_GATE_MATRIX_FINDING') == 'gap' and 'add row + handling + test' in prompt:
                (Path.cwd() / 'test_matrix.py').write_text(
                    'import unittest\nfrom sum_ints import sum_ints\n\n'
                    f'# {SUPPLEMENTAL_SCENARIO}\n'
                    'class MatrixTests(unittest.TestCase):\n'
                    '    def test_empty_sum(self):\n'
                    '        self.assertEqual(sum_ints([]), 0)\n')
            rejection = '## Operator rejection for current EXEC scope' in prompt
            docs_rejection = rejection and os.environ.get('FAKE_AUTHOR_REJECTION_DOCS')   # v3.8.1: a docs-only rejection fix
            docs_fix = '"source": "docs-review"' in prompt   # v3.8.1: a docs review REVISE delivered to the author: docs only
            if os.environ.get('FAKE_AUTHOR_TEST_FAILURE_DOCS') and '"source": "test-failure"' in prompt:   # a docs-only repair
                changelog = Path.cwd() / 'CHANGELOG.md'
                changelog.write_text(changelog.read_text() + '# repaired\n')
            elif docs_rejection:
                changelog = Path.cwd() / 'CHANGELOG.md'
                changelog.write_text((changelog.read_text() if changelog.exists() else '') + '# rejection applied\n')
            elif os.environ.get('FAKE_POLISH_BUDGET_OWNERS') and '"source": "polish-q"' in prompt:
                module.write_text(module.read_text() + '# attempted specialist fix\n')
            elif not os.environ.get('FAKE_AUTHOR_NO_REJECTION_CHANGE') and not docs_fix:
                if os.environ.get('FAKE_DOC_DELTA'):
                    (Path.cwd() / 'CLAUDE.md').write_text('Directory: sum_ints.py\n')
                if 'intentionally omit bool rejection' in prompt or 'No delivered review' in prompt:
                    module.write_text('def sum_ints(values):\n    if not all(isinstance(x, int) for x in values):\n        raise TypeError("ints only")\n    return sum(values)\n')
                else:
                    module.write_text('def sum_ints(values):\n    if not all(type(x) is int for x in values):\n        raise TypeError("ints only")\n    return sum(values)\n')
            if (rejection and not docs_rejection and
                    not os.environ.get('FAKE_AUTHOR_NO_REJECTION_CHANGE')):
                module.write_text(module.read_text() + '# rejection applied\n')
                if os.environ.get('FAKE_AUTHOR_REJECTION_ID') and (seen := re.search(r'\[(R\d{3}) sha256=', prompt)):
                    module.write_text(module.read_text() + f'# {seen.group(1)}\n')   # WI-GATE1: one new tree per rejection
            if os.environ.get('FAKE_AUTHOR_WRITE_NEW_TREE'):
                module.write_text(module.read_text() + '# resumed author output\n')
            if os.environ.get('FAKE_AUTHOR_UNIQUE_TREE'):   # another tree after every author turn
                module.write_text(module.read_text() + f'# output {uuid.uuid4().hex}\n')
            if 'docs entry still wrong' in prompt:   # worktree-lifecycle: the EXEC author fixes a DOCS-owned entry
                changelog = Path.cwd() / 'CHANGELOG.md'
                changelog.write_text(changelog.read_text() + '# corrected entry\n')
            elif docs_fix:   # v3.8.1: a docs review REVISE delivered straight to the author
                changelog = Path.cwd() / 'CHANGELOG.md'
                fails = os.environ.get('FAKE_DOCS_FIX_FAILS_ONCE')   # the first attempt misses the entry
                if fails and not Path(fails).exists():
                    Path(fails).write_text('missed once\n')
                    changelog.write_text(changelog.read_text() + '# attempted fix\n')
                else:
                    changelog.write_text(changelog.read_text() + '# corrected entry\n')
            if 'specialist blocker' in prompt:   # worktree-lifecycle POLISH-Q fix leg: one new tree per fixed id set
                ids = ' '.join(re.findall(r'"id": "F(\d+)"', prompt))   # no finding ids in code: shadow independence
                module.write_text(module.read_text() + f'# specialist fix {ids}\n')
            if '"source": "security"' in prompt:   # WI-POSTGATE: the narrow SECURITY loop's author fix
                ids = ' '.join(re.findall(r'"id": "F(\d+)"', prompt))   # one new tree per fixed id set
                module.write_text(module.read_text() + f'# security fix {ids}\n')
            if secret := os.environ.get('FAKE_AUTHOR_SECRET'):   # V312-S: commits a credential, removes it on the scan finding
                if 'hardcoded credential at ' + secret in prompt:
                    (Path.cwd() / secret).unlink(missing_ok=True)
                else:   # built at runtime, so the repository carries no scanner-matching literal
                    (Path.cwd() / secret).parent.mkdir(parents=True, exist_ok=True)
                    (Path.cwd() / secret).write_text('SERVICE_KEY = "' + 'eyJ' + 'hbGciOiJIUzI1NiJ9.' + 'eyJ' + 'yb2xlIjoic2VydmljZSJ9.'
                                                     + 'Qm9kZ3hKc2lPa1pXN2VyYm5' + 'aZ3kQ9mP2xL7vN4bR8tY6wC1' + '"\n')
            body = 'Implemented sum_ints and ran fake checks.'
        answer = {'status': 'READY', 'body': os.environ.get('FAKE_AUTHOR_RATIONALE', body)}
        if 'Reduced PLAN author turn.' in prompt:
            ids = re.search(r'Open blockers: ([^\n]+)', prompt).group(1).split(', ')
            answer.update(retained_workitem=os.environ.get('FAKE_RETAINED_WORKITEM',
                          '# Retained scope\n\nImplement the integer sum helper.\n\n## Acceptance criteria\n\n- Reject bool.'),
                          deferred_scope=os.environ.get('FAKE_REDUCED_DEFERRED_SCOPE',
                          'Handle the deferred unsafe input path and verify with a regression test.'),
                          transfer_ids=ids)
            if (shape := os.environ.get('FAKE_REDUCED_TRANSFER_IDS')) is not None:   # WI-V3183 B: JSON; BLOCKER = first blocker id
                if shape == 'OMIT':
                    answer.pop('transfer_ids')
                else:
                    answer['transfer_ids'] = json.loads(shape.replace('BLOCKER', ids[0]))
            if (reduced_body := os.environ.get('FAKE_REDUCED_BODY')) is not None:
                answer['body'] = reduced_body
            if os.environ.get('FAKE_REDUCED_NO_CORE'):
                answer.update(status='HOLD', body='The shared input path cannot be separated.')

        if 'Phase: EXEC' in prompt and (author_test := os.environ.get('FAKE_AUTHOR_OBSERVED_TEST')):
            command_events = [{'command': author_test, 'exit_code': 0, 'output': 'OK'}]
            extra_observed_commands = [{'command': author_test}]
        if 'Advisory fix round' in prompt and (mark := os.environ.get('FAKE_AUTHOR_ADVISORY_TOUCH')):   # ADVFIX
            Path(mark).write_text('advisory round ran\n')
        if os.environ.get('FAKE_AUTHOR_HOLD_AFTER_WRITE') or (
                os.environ.get('FAKE_SECURITY_FIX_HOLD') and '"source": "security"' in prompt):   # WI-POSTGATE
            answer = {'status': 'HOLD', 'body': 'Fake author held after writing.'}
        if os.environ.get('FAKE_AUTHOR_COMMIT') and 'Phase: EXEC' in prompt:   # D-EFF git guard: an author that commits its change
            subprocess.run(['git', 'add', '-A'], check=True)
            subprocess.run(['git', 'commit', '-q', '--allow-empty', '-m', 'fake author commit'], check=True)
        if os.environ.get('FAKE_AUTHOR_WRITE_IGNORED') and 'Phase: EXEC' in prompt:   # F3: comma-separated ignored paths the author writes
            for name in os.environ['FAKE_AUTHOR_WRITE_IGNORED'].split(','):
                (Path.cwd() / name).parent.mkdir(parents=True, exist_ok=True)
                (Path.cwd() / name).write_text('{"tasks": []}\n')
        if os.environ.get('FAKE_GLOBAL_CONFIG_WRITE') and 'Phase: EXEC' in prompt:   # D-EFF: a turn that changes the global Codex config
            with (Path(os.environ['CODEX_HOME']) / 'config.toml').open('a') as handle:
                handle.write('\nmodel_verbosity = "high"\n')
        once = os.environ.get('FAKE_CONCURRENT_TRUST_ONCE')
        if os.environ.get('FAKE_CONCURRENT_TRUST_APPEND') and 'Phase: EXEC' in prompt and not (once and Path(once).exists()):
            # FIELD-22: another run on the same Codex home trusts its own workspace while this turn runs
            with (Path(os.environ['CODEX_HOME']) / 'config.toml').open('a') as handle:
                handle.write('\n[projects.' + json.dumps(os.environ['FAKE_CONCURRENT_TRUST_APPEND']) + ']\ntrust_level = "trusted"\n')
            if once: Path(once).write_text('done')
        if os.environ.get('FAKE_AUTHOR_FAIL_AFTER_WRITE') and 'Phase: EXEC' in prompt:   # v2.9.7 OPV: a CLI that fails after changing the tree
            print('fake author failed after writing', file=sys.stderr)
            return 1
    elif 'Role: simplifier' in prompt or 'Role: test consolidator' in prompt:   # D09 C1-b1 POLISH-Q writer legs
        writer = 'simplifier' if 'Role: simplifier' in prompt else 'test-writer'
        chosen = lambda name: writer in os.environ.get(name, '').split(',')
        once = os.environ.get('FAKE_WRITER_NO_TOOLS_ONCE')
        no_tools = chosen('FAKE_WRITER_NO_TOOLS') or (once and not Path(once).exists() and Path(once).write_text('no tools\n') > 0)
        command_events = [] if no_tools else [{'command': 'git diff --stat', 'exit_code': 0, 'output': ''}]
        if chosen('FAKE_WRITER_WRITE') and not (no_tools and os.environ.get('FAKE_WRITER_WRITE_WITH_TOOLS_ONLY')):
            key = writer.upper().replace('-', '_')   # D09 F2: FAKE_WRITER_FILE_SIMPLIFIER / _TEST_WRITER per writer
            target = Path.cwd() / os.environ.get('FAKE_WRITER_FILE_' + key, os.environ.get('FAKE_WRITER_FILE', 'sum_ints.py'))
            target.parent.mkdir(parents=True, exist_ok=True)
            if (content := os.environ.get('FAKE_WRITER_CONTENT_' + key)) is not None:   # D09 F1: rewrite the file
                target.write_text(content)
            else:
                target.write_text((target.read_text() if target.exists() else '') + f'# {writer} edit\n')
        if chosen('FAKE_WRITER_STAGE'):   # a writer that stages its change: the index guard
            __import__('subprocess').run(['git', 'add', '-A'], check=True)
        if chosen('FAKE_WRITER_FAIL'):   # a failed attempt after a write
            print('fake writer failed after writing', file=sys.stderr)
            return 1
        answer = ({'status': 'HOLD', 'body': 'Fake writer held.'} if chosen('FAKE_WRITER_HOLD') else
                  {'status': 'READY', 'body': f'Fake {writer} done.'})
    elif 'Role: finisher' in prompt or 'Role: docs writer' in prompt:   # worktree-lifecycle fresh writers (ADR-11)
        module = Path.cwd() / 'sum_ints.py'
        if ('Phase: FINISH' in prompt and os.environ.get('FAKE_FINISH_WRITE') and
                '# finisher fix' not in module.read_text()):   # one fix; the next FINISH finds nothing to change
            module.write_text(module.read_text() + '# finisher fix\n')
        if 'Phase: FINISH' in prompt and os.environ.get('FAKE_FINISH_COMMIT'):   # a writer committing on its own
            for command in (['git', 'add', '-A'], ['git', '-c', 'user.name=Fake', '-c', 'user.email=fake@example.test',
                                                   'commit', '-qm', 'finisher commit', '--allow-empty']):
                __import__('subprocess').run(command, check=True)
        if 'Phase: DOCS' in prompt and os.environ.get('FAKE_LIFECYCLE_DOCS_FILE'):
            target = Path.cwd() / os.environ['FAKE_LIFECYCLE_DOCS_FILE']
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('# Fake lifecycle guide\n')
            if 'Narrow security fix' in prompt and os.environ.get('FAKE_DOCS_TOUCHUP_WRITE'):   # WI-POSTGATE: the touch-up
                target.write_text(target.read_text() + '# security touch-up\n')
            if ('Narrow security fix' in prompt and (marker := os.environ.get('FAKE_DOCS_TOUCHUP_FAIL_ONCE'))
                    and not Path(marker).exists()):   # WI-POSTGATE: a touch-up writer that writes outside, then fails
                Path(marker).write_text('failed\n')
                module.write_text(module.read_text() + '# touch-up comment fix\n')
                print('fake docs touch-up writer failed after writing', file=sys.stderr)
                return 1
        if 'Narrow security fix' in prompt and os.environ.get('FAKE_TOUCHUP_CODE'):
            module.write_text(module.read_text() + '# unsolicited comment in touch-up\n')
        if 'Phase: DOCS' in prompt and (marker := os.environ.get('FAKE_DOCS_CODE_ONCE')) and not Path(marker).exists():
            Path(marker).write_text('written\n')   # one comment fix outside the docs allowlist: rolled back (WI-GATE1)
            module.write_text(module.read_text() + '# docs comment fix\n')
        if 'Phase: DOCS' in prompt and (marker := os.environ.get('FAKE_DOCS_FAIL_ONCE')) and not Path(marker).exists():
            Path(marker).write_text('failed\n')   # WI-DOCSFIX2: a docs writer CLI that fails after its writes
            print(os.environ.get('FAKE_DOCS_ERROR', 'fake docs writer failed after writing'), file=sys.stderr)
            return 1
        if 'Phase: DOCS' in prompt and 'The fresh docs review of the current documentation requested changes' in prompt:
            changelog = Path.cwd() / 'CHANGELOG.md'   # WI-GATE1: a docs review REVISE goes back to the docs writer
            fails = os.environ.get('FAKE_DOCS_FIX_FAILS_ONCE')   # the first attempt misses the entry
            if fails and not Path(fails).exists():
                Path(fails).write_text('missed once\n')
                changelog.write_text((changelog.read_text() if changelog.exists() else '') + '# attempted fix\n')
            else:
                changelog.write_text((changelog.read_text() if changelog.exists() else '') + '# corrected entry\n')
        answer = ({'status': 'HOLD', 'body': 'Fake docs writer held.'} if 'Phase: DOCS' in prompt and os.environ.get('FAKE_DOCS_HOLD') else
                  {'status': 'HOLD', 'body': 'Fake finisher held.'} if os.environ.get('FAKE_FINISH_HOLD') else
                  {'status': 'READY', 'body': 'Checked readiness; ' + ('fixed a defect.' if
                   os.environ.get('FAKE_FINISH_WRITE') else 'nothing needed changing.')})
    elif prompt.startswith(RECHECK_OPENING):
        configured_test = (prompt.split('Run this test command exactly as written in one Bash call: ', 1)[1].splitlines()[0]
                           if 'Run this test command exactly as written' in prompt else 'git status --short')
        answer = recheck_answer(prompt, configured_test)
        command_events = [{'command': configured_test, 'exit_code': 0, 'output': 'OK'}] if vendor == 'codex' else None
    elif prompt.startswith('You are an adversarial reviewer'):
        configured_test = (prompt.split('Run this test command exactly as written in one Bash call: ', 1)[1].splitlines()[0]
                           if 'Run this test command exactly as written' in prompt else 'git status --short')   # LG2-b2: no-test
        if reused_test in ('ls evidence/', 'ls tests/evidence/'):
            configured_test = reused_test   # Exercise relative path handling in the evidence-guard fixtures.
        blocking = os.environ.get('FAKE_GATE_BLOCK')
        block_once = os.environ.get('FAKE_GATE_BLOCK_ONCE')
        if block_once:
            marker = Path(block_once)
            if marker.exists():
                blocking = None
            else:
                marker.write_text('blocked\n')
                blocking = '1'
        if (flag := os.environ.get('FAKE_GATE_BLOCK_IF_FILE')) and Path(flag).exists():   # D09 C1-b2: block a writer replay
            blocking = '1'
        if os.environ.get('FAKE_WRITER_BLOCK_SOURCE') == 'gate' and (Path.cwd() / 'writer_note.py').exists():
            blocking = '1'
        # WI-GATE1: the gate answers PASS or FAIL against the acceptance criteria; FAIL items carry basis, evidence,
        # smallest change and proof. FAKE_GATE_MALFORMED=<field>|none|unmet (1 = evidence) blanks that field, sends no
        # items, or PASSes with an unmet criterion; FAKE_GATE_MALFORMED_ONCE=<marker> does so once only.
        malformed = os.environ.get('FAKE_GATE_MALFORMED')
        if (once := os.environ.get('FAKE_GATE_MALFORMED_ONCE')):
            if Path(once).exists():
                malformed = None
            else:
                Path(once).write_text('malformed\n')
                malformed = malformed or 'evidence'
        criterion = 'sum_ints returns the integer sum and rejects bool input'
        fail_items, met = [], True
        if (scope := os.environ.get('FAKE_GATE_SCOPE')) and 'operator decision: ' + scope not in prompt:
            blocking, met = blocking or 'scope', False
        if blocking or malformed not in (None, '', 'unmet'):
            item = {'basis': 'blocking-class', 'criterion': '', 'blocking_class': 'correctness',
                    'evidence': os.environ.get('FAKE_GATE_FINDING_FILE', 'sum_ints.py') + ':1 accepts bool input',
                    'smallest_change': 'reject bool', 'proof': 'test_sum_ints rejects True'}
            if not met or malformed == 'criterion':
                item.update(basis='criterion', criterion=criterion, blocking_class='')
            if malformed:
                field = 'evidence' if malformed == '1' else malformed
                if field in item:
                    item[field] = ''
            fail_items = [] if malformed == 'none' else [item]
        if 'Scenario matrix audit applies.' in prompt and (matrix_issue := os.environ.get('FAKE_GATE_MATRIX_FINDING')):
            plan = prompt.partition('Scenario matrix from plan.md:\n')[2]
            evidence = {
                'missing': 'plan.md:1 has no scenario matrix' if not plan else '',
                'trivial': 'plan.md claims Trivial for a behavior change' if 'Trivial:' in plan else '',
                'gap': 'sum_ints.py:1 empty input lacks a scenario row and test' if SUPPLEMENTAL_SCENARIO not in plan else '',
            }[matrix_issue]
            if evidence:
                fail_items.append({'basis': 'blocking-class', 'criterion': '', 'blocking_class': 'correctness',
                                   'evidence': evidence, 'smallest_change': 'add row + handling + test',
                                   'proof': 'document the scenario with its passing test'})
        answer = {'verdict': 'FAIL' if fail_items or malformed == 'none' else 'PASS',
                  'criteria': [{'criterion': criterion, 'met': malformed != 'unmet' and not any(   # R1 F4: an unmet criterion has its item
                      item['basis'] == 'criterion' for item in fail_items),
                                'evidence': 'sum_ints.py:1'}],
                  'fail_items': fail_items,
                  'self_run_evidence': [{'command': configured_test}]}
        if legacy_gate_schema(args):   # a released coordinator before WI-GATE1 (upgrade tests): its old gate contract
            answer = {'verdict': 'needs-attention' if fail_items else 'approve', 'self_run_evidence': answer['self_run_evidence'],
                      'findings': [{'severity': 'high', 'file': os.environ.get('FAKE_GATE_FINDING_FILE', 'sum_ints.py'),
                                    'line_start': 1, 'line_end': 3, 'confidence': 0.9, 'recommendation': 'reject bool',
                                    'body': ('Trigger: bool input. Reachability: public API. Impact: wrong sum. Likelihood: '
                                             'common. Fix cost: one type check. Cheaper response: tests alone do not fix behavior.')}
                                   for _ in fail_items]}
        command_events = [{'command': configured_test, 'exit_code': 0, 'output': 'OK'}] if vendor == 'codex' else None   # G-b: a Codex gate observes the configured test like the Claude fake
    else:
        role = ('gate' if prompt.startswith('You are an adversarial reviewer') else
                'shadow' if 'Role: shadow,' in prompt else 'reviewer')
        revise = 'Exercise rule: return REVISE' in prompt and 'Role: reviewer,' in prompt
        phase = ('SECURITY' if 'Q-SECURITY:' in prompt else
                 'Q' if 'Q-FINAL:' in prompt or 'Phase: Q.' in prompt else
                 'SECURITY' if 'Phase: SECURITY' in prompt else
                 'POLISH-Q' if 'Phase: POLISH-Q' in prompt else
                 'DOCS' if 'Role: docs reviewer, fresh. Phase: DOCS.' in prompt else
                 'EXEC' if 'Phase: EXEC' in prompt else 'PLAN')
        configured_test = ('Run this test command exactly as written in one Bash call: '
                           in prompt and prompt.split(
                               'Run this test command exactly as written in one Bash call: ', 1)[1].splitlines()[0])
        if reused_test and role == 'reviewer' and phase == 'EXEC' and (
                os.environ.get('FAKE_REVIEW_TEST_FAILURE') or os.environ.get('FAKE_CONFIRM_SHADOW_REVISE')):
            configured_test = reused_test   # These scenarios exercise a voluntary rerun in the sandbox.
        if 'No test command is configured for this review' in prompt:   # LG2-b2: a read command, no test
            configured_test = 'git status --short'
        open_ids = []
        if 'Open finding ledger (' in prompt:
            block = prompt.split('Open finding ledger (', 1)[1].split('\n', 1)[1]
            for line in block.splitlines():
                if line.startswith('- F'):
                    open_ids.append(line[2:].split(':', 1)[0])
                elif open_ids:
                    break
        if os.environ.get('FAKE_OMIT_DISPOSITION') and 'one allowed protocol retry' not in prompt:
            open_ids = open_ids[:-1]
        if os.environ.get('FAKE_ALWAYS_OMIT_DISPOSITION'):
            open_ids = open_ids[:-1]
        findings = ([{'severity': 'CRITICAL',
                      'file': 'plan.md' if phase == 'PLAN' else 'sum_ints.py',
                      'summary': 'required exercise revision',
                      'failure_scenario': ('verification is absent from the plan' if phase == 'PLAN'
                                           else 'bool is accepted as int')}]
                    if revise else [])
        if role == 'reviewer' and phase == 'EXEC' and os.environ.get('FAKE_EXEC_APPROVE_MINOR'):   # ADVFIX: approve, one MINOR
            findings = [{'severity': 'MINOR', 'file': 'sum_ints.py', 'summary': 'advisory naming',
                         'failure_scenario': 'the name hides the intent'}]
        if role == 'reviewer' and phase == 'EXEC' and (flag := os.environ.get('FAKE_EXEC_MINOR_REVISE_IF_FILE')) and Path(flag).exists():
            revise = True   # ADVFIX: a pure-advisory REVISE once the marker exists
            findings = [{'severity': 'MINOR', 'file': 'sum_ints.py', 'summary': 'advisory wording',
                         'failure_scenario': 'a comment reads oddly'}]
        if role == 'reviewer' and phase == 'EXEC' and (flag := os.environ.get('FAKE_EXEC_REVISE_IF_FILE')) and Path(flag).exists():
            revise = True   # D09 C1-b2: a writer replay's reviewer asks for changes while the writer's file exists
            findings = [{'severity': 'MAJOR', 'file': os.path.relpath(os.path.realpath(flag), os.path.realpath(Path.cwd())), 'summary': 'the writer change regresses behaviour',
                         'failure_scenario': 'the simplified branch drops a case'}]
        if phase == 'EXEC' and role == os.environ.get('FAKE_WRITER_BLOCK_SOURCE') and (Path.cwd() / 'writer_note.py').exists():
            revise = True
            findings = [{'severity': 'MAJOR', 'file': 'sum_ints.py', 'summary': 'original change still needs repair',
                         'failure_scenario': 'bool is accepted as int'}]
        if role == 'reviewer' and phase == 'EXEC' and os.environ.get('FAKE_EXEC_MINOR_REVISE'):
            revise = True
            findings = [{'severity': 'MINOR', 'file': 'sum_ints.py',
                         'summary': 'advisory exec polish', 'failure_scenario': 'style remains untidy'}]
        if (role == 'reviewer' and phase == 'EXEC' and os.environ.get('FAKE_EXEC_MATRIX_TEST_MISSING')
                and 'Scenario matrix from plan.md:' in prompt and 'test_rejects_bool' in prompt):
            revise = True
            findings = [{'severity': 'MAJOR', 'category': 'correctness', 'file': 'sum_ints.py',
                         'reachability': 'call the helper with a boolean',
                         'summary': 'No passing evidence for test_rejects_bool',
                         'failure_scenario': 'boolean input can be treated as an integer'}]
        if role == 'reviewer' and phase == 'EXEC' and os.environ.get('FAKE_EXEC_MIXED_REVISE'):
            revise = True
            findings = [
                {'severity': 'MINOR', 'file': 'sum_ints.py', 'summary': 'small cleanup',
                 'failure_scenario': 'style remains untidy'},
                {'severity': 'MAJOR', 'file': 'sum_ints.py', 'failure_scenario': 'wrong result is returned',
                 'summary': ('[class: ' + os.environ['FAKE_FINDING_CLASS'] + '] ' if os.environ.get('FAKE_FINDING_CLASS') else '')
                 + 'major behavior issue'},
            ]
        if role == 'reviewer' and phase == 'EXEC' and os.environ.get('FAKE_EXEC_LOW_REVISE'):
            revise = True
            findings = [{'severity': 'LOW', 'file': 'sum_ints.py', 'summary': 'low-risk note',
                         'failure_scenario': 'minor ergonomics issue'}]
        if role == 'reviewer' and phase == 'EXEC' and os.environ.get('FAKE_EXEC_SECURITY_REVISE'):
            revise = True
            findings = [{'severity': 'MINOR', 'security': True, 'file': 'sum_ints.py',
                         'summary': 'security-specific note', 'failure_scenario': 'unsafe input path'}]
        if os.environ.get('FAKE_PLAN_CODE_FINDING') and phase == 'PLAN':
            revise = True
            findings = [{'severity': 'CRITICAL', 'file': 'workspace',
                         'summary': 'implementation files are missing',
                         'failure_scenario': 'no Python source exists during plan review'}]
        if role == 'reviewer' and phase == 'PLAN' and os.environ.get('FAKE_PLAN_MINOR_REVISE'):
            revise = True
            findings = [{'severity': 'MINOR', 'file': 'plan.md', 'summary': 'plan advisory',
                         'failure_scenario': 'plan omits a small design detail'}]
        if (role == 'reviewer' and phase == 'PLAN' and os.environ.get('FAKE_PLAN_APPROVE_SECURITY')   # APPROVE that opens a MAJOR security finding (v3.8.1: MINOR+security no longer blocks): first review only, or every review with 'always'
                and (not open_ids or os.environ['FAKE_PLAN_APPROVE_SECURITY'] == 'always')):
            findings = [{'severity': 'MAJOR', 'security': True, 'file': 'plan.md', 'summary': 'plan security note ' + str(len(open_ids)),
                         'failure_scenario': 'plan leaves an unsafe path'}]
        if role == 'shadow' and os.environ.get('FAKE_SHADOW_CRITICAL'):
            findings = [{'severity': 'CRITICAL', 'file': 'sum_ints.py',
                         'summary': 'fresh shadow blocker', 'failure_scenario': 'wrong result remains'}]
        if ('include one non-blocking MINOR' in prompt or
                (os.environ.get('FAKE_APPROVE_MINOR') and phase == 'PLAN') or
                (os.environ.get('FAKE_Q_MINOR') and phase in ('Q', 'SECURITY'))):
            findings = [{'severity': 'MINOR', 'file': 'sum_ints.py',
                         'summary': 'cheap advisory cleanup',
                         'failure_scenario': 'style remains untidy'}]
        specialist = prompt.split('Role: specialist ', 1)[1].split(',', 1)[0] if 'Role: specialist ' in prompt else None
        block_once = os.environ.get('FAKE_SPECIALIST_BLOCK_ONCE')
        if (specialist and specialist == os.environ.get('FAKE_SPECIALIST_BLOCK') and   # worktree-lifecycle POLISH-Q
                not (block_once and Path(block_once).exists())):
            if block_once:
                Path(block_once).write_text('blocked once\n')
            revise = True
            findings = [{'severity': os.environ.get('FAKE_SPECIALIST_SEVERITY', 'CRITICAL'), 'file': 'sum_ints.py',
                         'summary': 'specialist blocker', 'failure_scenario': 'a specialist found a blocking defect',
                         **({'security': True, 'category': 'security'} if os.environ.get('FAKE_SPECIALIST_SECURITY') else {})}]
        docs_block = os.environ.get('FAKE_DOCS_REVIEW_BLOCK_ONCE')   # worktree-lifecycle DOCS review
        if 'Role: docs reviewer,' in prompt and (os.environ.get('FAKE_DOCS_REVIEW_BLOCK') or   # WI-POSTGATE: every review
                                                  (docs_block and not Path(docs_block).exists())):
            if docs_block:
                Path(docs_block).write_text('blocked once\n')
            revise = True
            findings = [{'severity': 'MAJOR', 'file': 'CHANGELOG.md', 'summary': 'docs describe the wrong behavior',
                         'failure_scenario': 'a reader trusts the stale changelog entry',
                         **({'category': 'security', 'security': True} if os.environ.get('FAKE_DOCS_SECURITY') else {})}]
        if 'Role: docs reviewer,' in prompt and os.environ.get('FAKE_DOCS_REVIEW_CODE_COMMENT'):   # WI-GATE1 R1 F6: every time
            revise = True
            findings = [*findings, {'severity': 'MAJOR', 'file': 'sum_ints.py', 'summary': 'stale code comment',
                                    'failure_scenario': 'the comment describes the old behavior'}]
        disposition = 'fixed'
        prior = [{'id': finding_id, 'disposition': disposition,
                  'evidence': 'fake verified disposition'} for finding_id in open_ids]
        budget_owners = os.environ.get('FAKE_POLISH_BUDGET_OWNERS', '').split(',')
        if specialist in budget_owners and '# operator fix' not in (Path.cwd() / 'sum_ints.py').read_text():
            revise = True
            if open_ids:
                prior = [{**row, 'disposition': 'still_open', 'evidence': 'operator fix is missing'} for row in prior]
            else:
                findings = [{'severity': 'MAJOR', 'file': f'sum_ints.py:{budget_owners.index(specialist) + 1}',
                             'security': True, 'category': 'security', 'summary': f'{specialist} specialist blocker',
                             'failure_scenario': 'The unsafe behavior remains reachable'}]
        if 'Role: docs reviewer,' in prompt and open_ids:   # v3.8.1: the docs reviewer disposes the open docs rows
            changelog = Path.cwd() / 'CHANGELOG.md'
            if changelog.exists() and '# corrected entry' in changelog.read_text():
                prior = [{'id': finding_id, 'disposition': 'fixed', 'evidence': 'corrected entry present'}
                         for finding_id in open_ids]
            else:
                revise = True
                prior = [{'id': finding_id, 'disposition': 'still_open', 'evidence': 'entry still describes the old behavior'}
                         for finding_id in open_ids]
        minor_once = os.environ.get('FAKE_SECURITY_MINOR_ONCE')   # v3.8.1: one advisory security-reviewer finding
        if minor_once and phase == 'SECURITY' and 'Role: security reviewer' in prompt and not Path(minor_once).exists():
            Path(minor_once).write_text('reported\n')
            findings = [{'severity': os.environ.get('FAKE_SECURITY_MINOR_SEVERITY', 'MINOR'), 'security': True,
                         'file': 'sum_ints.py', 'summary': 'input size is unbounded',
                         'failure_scenario': 'a huge list makes the call slow'}]
        keep_open = os.environ.get('FAKE_SECURITY_KEEP_OPEN_ONCE')   # WI-POSTGATE: the security reviewer keeps its rows open once
        if keep_open and open_ids and 'Role: security reviewer' in prompt and not Path(keep_open).exists():
            Path(keep_open).write_text('kept open\n')
            revise = True
            prior = [{**row, 'disposition': 'still_open', 'evidence': 'the unsafe path is still reachable'} for row in prior]
        docs_open = os.environ.get('FAKE_DOCS_FINDING_STILL_OPEN_ONCE')   # the EXEC reviewer keeps a docs finding
        if (docs_open and role == 'reviewer' and phase == 'EXEC' and 'docs describe the wrong behavior' in prompt and
                not Path(docs_open).exists()):
            Path(docs_open).write_text('still open\n')
            revise = True
            prior = [{'id': finding_id, 'disposition': 'still_open', 'evidence': 'docs entry still wrong'}
                     for finding_id in open_ids]
        again = os.environ.get('FAKE_EXEC_REJECTION_DOCS_REVISE_ONCE')   # R2 F5: the reviewer asks for one more docs correction
        if (again and role == 'reviewer' and phase == 'EXEC' and '## Operator rejection notes' in prompt
                and not Path(again).exists()):
            Path(again).write_text('asked\n')
            revise = True
            findings = [{'severity': 'MAJOR', 'file': 'CHANGELOG.md', 'summary': 'docs entry still wrong',
                         'failure_scenario': 'the changelog entry does not name the rejected input'}]
        withdraw = os.environ.get('FAKE_EXEC_WITHDRAW_GATE_ONCE')   # WI-GATE1: the reviewer tries to withdraw a gate FAIL item
        if withdraw and role == 'reviewer' and phase == 'EXEC' and '(gate FAIL item)' in prompt and not Path(withdraw).exists():
            Path(withdraw).write_text('withdrawn\n')
            gate_ids = {line[2:].split(' ', 1)[0] for line in prompt.splitlines() if line.endswith('(gate FAIL item):')}
            prior = [{**row, 'disposition': 'withdrawn', 'evidence': 'fake: not a real defect'} if row['id'] in gate_ids else row
                     for row in prior]
        shadow_if = os.environ.get('FAKE_SHADOW_BLOCKER_IF_FILE')
        if shadow_if and role == 'shadow' and phase == 'EXEC' and Path(shadow_if).exists():
            marker = Path(shadow_if + '.shadow')
            raised = int(marker.read_text()) if marker.exists() else 0
            repeats = int(os.environ.get('FAKE_SHADOW_BLOCKER_REPEATS', '1'))
            if raised < repeats:
                marker.write_text(str(raised + 1))
                revise = True
                findings = [{'severity': 'MAJOR', 'file': 'sum_ints.py', 'category': 'correctness', 'reachability': 'every caller',
                             'summary': 'shadow regression' + (f' {raised + 1}' if repeats > 1 else ''),
                             'failure_scenario': 'a caller gets the wrong result'}]
                if os.environ.get('FAKE_SHADOW_INCLUDE_MINOR'):
                    findings.append({'severity': 'MINOR', 'file': 'sum_ints.py', 'summary': 'shadow naming',
                                     'failure_scenario': 'the name hides the intent'})
        confirm = os.environ.get('FAKE_CONFIRM_SHADOW')   # S3 R2 F2: how the reviewer disposes a shadow row it is asked to confirm
        if confirm and role == 'reviewer' and phase == 'EXEC':
            asked = {line[2:].split(':', 1)[0] for line in prompt.splitlines()
                     if line.startswith('- F') and 'shadow finding to confirm' in line}
            prior = [{**row, 'disposition': confirm, 'evidence': 'fake confirmation'} if row['id'] in asked else row
                     for row in prior]
            revise = revise or (bool(asked) and (confirm == 'still_open' or
                                                os.environ.get('FAKE_CONFIRM_SHADOW_REVISE')))
        if (role == 'reviewer' and phase == 'EXEC' and
                (summary := os.environ.get('FAKE_EXEC_NON_BLOCKING'))):
            ids = {line[2:].split(':', 1)[0] for line in prompt.splitlines()
                   if line.startswith('- F') and line.endswith('] ' + summary)}
            prior = [{**row, 'disposition': 'non_blocking'} if row['id'] in ids else row for row in prior]
        if (log := os.environ.get('FAKE_REVIEW_PROMPT_LOG')) and role == 'reviewer' and phase == 'EXEC':
            with open(log, 'a') as out:   # WI-GATE1: what each EXEC reviewer round was asked to check
                out.write(json.dumps(prompt) + '\n')
        post_gate = os.environ.get('FAKE_POST_GATE_FINDING')   # WI-GATE1 S4: a new correctness finding in every post-gate review
        narrow_once = os.environ.get('FAKE_NARROW_FINDING_ONCE')
        narrow = '## Narrow security loop' in prompt and narrow_once and not Path(narrow_once).exists()
        if post_gate is not None and role == 'reviewer' and phase == 'EXEC' and ('## Post-gate review' in prompt or narrow):
            if narrow:
                Path(narrow_once).touch()
            revise = True   # 'a|b': the reachability of the first, second, ... post-gate finding (the last one repeats)
            reaches = post_gate.split('|')
            reach = reaches[min(prompt.count('post-gate finding '), len(reaches) - 1)]
            findings = [*findings, {'severity': 'MAJOR', 'file': 'sum_ints.py', 'category': 'correctness',
                                    'reachability': reach, 'summary': 'post-gate finding ' + str(len(open_ids)),
                                    'failure_scenario': 'a caller gets the wrong result'}]
        keep, keep_if = os.environ.get('FAKE_EXEC_STILL_OPEN'), os.environ.get('FAKE_EXEC_STILL_OPEN_IF_FILE')
        if keep and role == 'reviewer' and phase == 'EXEC' and (not keep_if or Path(keep_if).exists()):
            # V316: the open rows whose ledger line has this text stay open; REVISE without a finding of its own
            kept = {line[2:].split(':', 1)[0] for line in prompt.splitlines() if line.startswith('- F') and keep in line}
            if kept & set(open_ids):
                revise, findings = True, []
                prior = [{**row, 'disposition': 'still_open', 'evidence': 'fake: not addressed'} if row['id'] in kept else row
                         for row in prior]
        if role == 'reviewer' and phase == 'PLAN' and os.environ.get('FAKE_PLAN_STILL_OPEN') and open_ids:
            revise, findings = True, []   # V317: re-review leaves prior PLAN rows open, no new finding
            prior = [{'id': finding_id, 'disposition': 'still_open', 'evidence': 'fake: not addressed'}
                     for finding_id in open_ids]
        if role == 'reviewer' and (script := os.environ.get(f'FAKE_WI_{phase}_REVIEWS')) and 'Reduced PLAN review.' not in prompt:
            path = Path(script)
            history = path.with_suffix('.used')
            count = len(history.read_text()) if history.exists() else 0
            steps = path.read_text().splitlines()
            if count < len(steps):
                step = steps[count]
                history.write_text('x' * (count + 1))
                findings = [{'severity': 'MAJOR', 'file': 'plan.md' if phase == 'PLAN' else 'sum_ints.py',
                             'summary': summary, 'category': category, 'failure_scenario': 'Cover the behavior with a test'}
                            for category, summary in (field.split(':', 1) for field in step.split('|') if ':' in field)]
                revise = bool(findings) or step in ('keep', 'repeat')
                if step in ('keep', 'repeat'):
                    prior = [{**row, 'disposition': 'still_open'} for row in prior]
                if step == 'repeat':
                    findings = [{'severity': 'MAJOR', 'file': 'plan.md', 'category': 'correctness',
                                 'summary': f"{open_ids[0]} repeated blocker",
                                 'failure_scenario': 'Cover the behavior with a test'}]
        if 'Reduced PLAN review.' in prompt:
            reduced = os.environ.get('FAKE_REDUCED_REVIEW', 'approve')
            revise = reduced != 'approve'
            findings = ([{'severity': 'MAJOR' if reduced == 'block' else 'MINOR', 'file': 'plan.md',
                          'summary': 'Retained input contract needs clarification',
                          'failure_scenario': 'The core behavior is unclear'}] if revise else [])
        if 'Role: shadow,' in prompt or 'Role: shadow,' in prompt.replace('fresh isolated ', ''):
            prior = None
        check = configured_test or ('git status --short' if reused_test else 'python3 -m unittest')
        answer = {'status': 'REVISE' if revise else 'APPROVE',
                  'full_review': findings,
                  'self_run_evidence': ([{'command': check}]
                                        if phase in ('EXEC', 'SECURITY', 'Q', 'DOCS') else [])}
        if (role == 'reviewer' and phase == 'EXEC' and (once := os.environ.get('FAKE_EXEC_RULING_ONCE'))
                and not Path(once).exists()):
            Path(once).touch()
            answer.update(status='REVISE_NEEDS_OPERATOR',
                          full_review=[{'severity': 'MAJOR', 'file': 'sum_ints.py',
                                        'summary': '[class: input-validation] Should bool be rejected explicitly?',
                                        'failure_scenario': 'bool is accepted as int'}])
        if (role == 'reviewer' and phase == 'EXEC' and prior is not None and (flag := os.environ.get('FAKE_EXEC_HOLD_IF_FILE'))
                and Path(flag).exists()):   # D09 C1-b2: the persistent reviewer HOLDs on a writer replay
            answer['status'] = 'HOLD'
        no_test = os.environ.get('FAKE_DOCS_REVIEW_NO_TEST_ONCE')
        if 'Role: docs reviewer,' in prompt and no_test and not Path(no_test).exists():
            Path(no_test).write_text('no test\n')
            answer['self_run_evidence'] = []   # a docs review without the retest
        if 'Role: docs reviewer,' in prompt and os.environ.get('FAKE_DOCS_REVIEW_NO_TEST'):   # v3.8.1: never runs the test
            answer['self_run_evidence'] = []
        if phase == 'EXEC' and os.environ.get('FAKE_EXEC_NO_EVIDENCE'):   # an approval that lists no self-run evidence
            extra_observed_commands = [*answer['self_run_evidence'], *(extra_observed_commands or [])]
            answer['self_run_evidence'] = []
        if 'Phase: POLISH-Q' in prompt:
            answer['self_run_evidence'] = [{'command': check}]
            once = os.environ.get('FAKE_SPECIALIST_NO_TOOLS_ONCE')
            if specialist and (specialist in os.environ.get('FAKE_SPECIALIST_NO_TOOLS', '').split(',') or
                               (once and not Path(once).exists() and Path(once).write_text('no tools\n') > 0)):
                answer['self_run_evidence'] = []   # a turn that made no tool calls
            if specialist and specialist == os.environ.get('FAKE_SPECIALIST_HOLD'):
                answer['status'] = 'HOLD'
        if phase in ('Q', 'SECURITY'):
            for finding in findings:
                finding['severity'] = os.environ.get('FAKE_Q_SEVERITY', finding['severity'])
                if 'FAKE_Q_SECURITY_FLAG' in os.environ:
                    finding['security'] = bool(os.environ['FAKE_Q_SECURITY_FLAG'])
        if os.environ.get('FAKE_Q_REVISE') and phase in ('Q', 'SECURITY'):
            answer['status'] = 'REVISE'
            if os.environ.get('FAKE_Q_EMPTY_REVISE'):
                answer['full_review'] = []
        for finding in findings:
            finding.setdefault('security', False)
        fields = json.loads(os.environ.get('FAKE_FINDING_FIELDS') or '{}')   # WI-GATE1 S3: {summary text: {category, reachability}}
        for finding in answer['full_review']:
            for text, extra in fields.items():
                if text in str(finding.get('summary', '')) and (role != 'shadow' or extra.get('shadow', True)):
                    finding.update({key: value for key, value in extra.items() if key in ('category', 'reachability')})
        if prior is not None:
            answer['prior_findings'] = prior
        mode = os.environ.get('FAKE_MUTATION')
        once = os.environ.get('FAKE_MUTATION_ONCE')   # D-EFF: a marker file; only the first reviewer turn mutates
        if mode and os.environ.get('FAKE_MUTATION_ROLE', 'Role: reviewer,') in prompt and not (once and Path(once).exists()):
            if once: Path(once).write_text('mutated\n')
            mutate(mode)
        command_events = ([{'command': configured_test, 'exit_code': 1,   # WI-KIF: FAKE_REVIEW_TEST_OUTPUT sets the failing output
                            'output': os.environ.get('FAKE_REVIEW_TEST_OUTPUT', 'FAILED fake test')}]
                          if vendor == 'codex' and role == 'reviewer' and phase == 'EXEC'
                          and configured_test and os.environ.get('FAKE_REVIEW_TEST_FAILURE') else None)
        if command_events and os.environ.get('FAKE_REVIEW_TEST_RUNS'):   # WI-KIF R2: several runs, [[exit_code, output], ...]
            command_events = [{'command': configured_test, 'exit_code': code, 'output': output}
                              for code, output in json.loads(os.environ['FAKE_REVIEW_TEST_RUNS'])]
        if (command_events is None and vendor == 'codex' and role == 'reviewer' and phase == 'EXEC' and configured_test
                and os.environ.get('FAKE_CODEX_LONG')):   # FIELD-20: the configured test outlives the first yield
            command_events = long_command([{'command': configured_test, 'exit_code': 0, 'output': 'OK'}], configured_test)
        if command_events is None and vendor == 'codex' and reused_test:
            command_events = [{'command': row['command'], 'exit_code': 0, 'output': 'OK'}
                              for row in [*answer['self_run_evidence'], *(extra_observed_commands or [])]]
    if (os.environ.get('FAKE_REVIEW_HOLD') and 'Role: reviewer,' in prompt and
            'Phase: PLAN' in prompt):
        answer = {'status': 'HOLD', 'prior_findings': [], 'full_review': [],   # W10: the reviewer's words, as in the field
                  'self_run_evidence': ([{'command': os.environ['FAKE_REVIEW_HOLD_EVIDENCE']}]
                                        if os.environ.get('FAKE_REVIEW_HOLD_EVIDENCE') else [])}
    if 'Role: persistent' not in prompt:
        role = ('gate' if prompt.startswith('You are an adversarial reviewer') else
                'recheck' if prompt.startswith(RECHECK_OPENING) else
                'shadow' if 'Role: shadow,' in prompt else 'reviewer')
        if isinstance(answer, dict):
            answer['verified_claims'] = [{'claim': 'Checked existing source contract', 'file': 'tracked.txt', 'line': 1}]
        if (os.environ.get('FAKE_EMPTY_CLAIMS') == role and
                ('Evidence contract retry:' not in prompt or os.environ.get('FAKE_ALWAYS_EMPTY_CLAIMS'))):
            answer['verified_claims'] = []
        if (os.environ.get('FAKE_MALFORMED_CLAIMS') == role
                or ('Reduced PLAN review.' in prompt and os.environ.get('FAKE_REDUCED_REVIEW') == 'invalid')):
            answer['verified_claims'] = [{'claim': ' ', 'file': 'tracked.txt', 'line': True}]
        if 'Phase: PLAN' in prompt and os.environ.get('FAKE_PLAN_INSPECT'):
            text = (Path.cwd() / 'tracked.txt').read_text()
            if vendor == 'codex':
                print(json.dumps({'type': 'item.completed', 'item': {'type': 'command_execution',
                    'command': "sed -n '1,20p' tracked.txt", 'exit_code': 0, 'aggregated_output': text}}))
        if 'Phase: PLAN' in prompt and os.environ.get('FAKE_PLAN_REVIEWER_MUTATE'):
            (Path.cwd() / 'tracked.txt').write_text('forbidden plan review write\n')
            if os.environ.get('FAKE_PLAN_REVIEWER_FAIL'):   # D-EFF eff-c: a write, then a CLI that exits non-zero
                return 1
        if 'Phase: PLAN' in prompt and os.environ.get('FAKE_PLAN_REVIEWER_COMMIT'):   # D-EFF eff-c: HEAD moves, files stay the same
            subprocess.run(['git', 'commit', '-q', '--allow-empty', '-m', 'plan review commit'], check=True)   # the module import: a local one would shadow it in all of main()
        if vendor == 'claude' and 'Phase: PLAN' in prompt and os.environ.get('FAKE_PLAN_REVIEWER_CC_WRITES'):
            (Path.cwd() / '.claude' / '.cc-writes').mkdir(exist_ok=True)
        if 'Phase: PLAN' in prompt and os.environ.get('FAKE_PLAN_REVIEWER_TOUCH_IGNORED'):   # eff-e: edit an existing ignored file
            with (Path.cwd() / os.environ['FAKE_PLAN_REVIEWER_TOUCH_IGNORED']).open('a') as handle:
                handle.write('reviewer edit\n')
        if 'Phase: PLAN' in prompt and os.environ.get('FAKE_PLAN_REVIEWER_RUN_TEST'):   # igncache: the allowed test command, run for real
            subprocess.run(shlex.split(os.environ['FAKE_PLAN_REVIEWER_RUN_TEST']), cwd=Path.cwd(), capture_output=True, check=False)
        if 'Phase: PLAN' in prompt and os.environ.get('FAKE_PLAN_REVIEWER_CORRUPT_INDEX'):   # eff-e: git ls-files fails afterwards
            (Path.cwd() / '.git' / 'index').write_bytes(b'not an index\n')

    if (replies := os.environ.get('FAKE_GATE_REPLIES')) and locals().get('role') == 'gate' and isinstance(answer, dict):
        # WI-GATE1 R2 F9: one reply kind per gate call, in order (then 'ok'): text (not JSON), null (verdict null),
        # noclaims (no verified_claims), empty (FAIL without items), unmettest, timeout, ok. FAKE_GATE_REPLIES_COUNT names the counter file.
        counter = Path(os.environ['FAKE_GATE_REPLIES_COUNT'])
        index = int(counter.read_text()) if counter.exists() else 0
        counter.write_text(str(index + 1))
        kinds = replies.split(',')
        kind = kinds[index] if index < len(kinds) else 'ok'
        if kind == 'text':
            answer = 'I reviewed the change and it looks fine.'
        elif kind == 'null':
            answer['verdict'] = None
        elif kind == 'noclaims':
            answer.pop('verified_claims', None)
        elif kind == 'empty':
            answer.update(verdict='FAIL', fail_items=[])
        elif kind == 'unmettest':   # R3 F9: PASS with an unmet criterion and no observed test run
            answer.update(verdict='PASS', fail_items=[])
            answer['criteria'][0]['met'] = False
            command_events = []
        elif kind == 'timeout':   # R3 F13: the turn outlives the coordinator's --timeout and is killed
            import time
            time.sleep(600)
    snapshot_mode = os.environ.get('FAKE_SNAPSHOT_MODE')
    if 'Reduced PLAN review.' in prompt and os.environ.get('FAKE_REDUCED_REVIEW') == 'invalid-schema':
        answer.pop('status')
    if isinstance(answer, str):
        pass
    elif snapshot_mode == 'wrong':
        answer['reviewed_snapshot'] = '0' * 40
    elif snapshot_mode != 'missing' and 'reviewed_snapshot' in answer:
        answer['reviewed_snapshot'] = answer['reviewed_snapshot']
    if locals().get('phase') == 'Q' and os.environ.get('FAKE_Q_FAILED_THEN_PASSED'):
        command_events = [{'command': configured_test, 'exit_code': 1, 'output': 'FAILED first test'},
                          {'command': configured_test, 'exit_code': 0, 'output': 'passed retry'}]
        extra_observed_commands = [{'command': configured_test, 'force_failure': True},
                                   *(extra_observed_commands or [])]
    if (failing := os.environ.get('FAKE_ROLE_TEST_FAILURE')) and failing == (
            'gate' if prompt.startswith('You are an adversarial reviewer') else 'shadow' if 'Role: shadow,' in prompt else ''):
        answer['self_run_evidence'] = [{'command': 'git status --short'}]   # this role's only run of the configured test fails
        extra_observed_commands = [{'command': 'python3 -m unittest', 'force_failure': True}]
    if 'For blocking-class items, provide context_reachability' in prompt and isinstance(answer, dict):
        answer.setdefault('advisory_items', [])
        for item in answer.get('fail_items', ()):
            is_class = item['basis'] == 'blocking-class'
            item.update(context_reachability='supported' if is_class else '',
                        reachability=item['evidence'] if is_class else '')
    if (directory := os.environ.get('FAKE_CONVERGE_RESPONSES')) and locals().get('role') in ('reviewer', 'shadow', 'gate'):
        path = Path(directory) / f"{role}-{locals().get('phase', 'EXEC')}.json"
        if path.is_file():
            steps = json.loads(path.read_text())
            history = path.with_suffix('.used')
            index = int(history.read_text()) if history.exists() else 0
            history.write_text(str(index + 1))
            if isinstance(steps, dict):   # A shadow script keyed by the triggering persistent review.
                review_count = path.with_name('reviewer-EXEC.used').read_text().strip()
                step = steps.get(review_count)
            else:
                step = steps[index] if index < len(steps) else None
            if step is not None:
                override = dict(step)
                test = override.pop('observed_test', None)
                by_summary = override.pop('dispositions_by_summary', {})
                for row in answer.get('prior_findings', ()):
                    line = next((line for line in prompt.splitlines() if line.startswith(f"- {row['id']}")), '')
                    for summary, disposition in by_summary.items():
                        if summary in line:
                            row.update(disposition)
                answer.update(override)
                if test is not None:
                    command = 'python3 -m unittest'
                    answer['self_run_evidence'] = [{'command': command}]
                    command_events = [{'command': command, **test}]
    if vendor == 'codex':
        emit_codex(answer, session, locals().get('command_events'))
    elif vendor == 'gemini':
        return emit_gemini(answer, session, os.environ.get('FAKE_GEMINI_MODEL') or args[args.index('--model') + 1],
                           locals().get('command_events'))
    else:
        emit_claude(answer, session, extra_observed_commands)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

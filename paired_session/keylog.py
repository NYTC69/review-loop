"""WI-KEYLOG: the key log of a run (metrics and decisions, apart from the ordinary logs) and the workspace snapshot
archives an ended run no longer needs. Used by the coordinator when a run ends and by scripts/clean_runs.py."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

try:
    from paired_session import winplat
except ModuleNotFoundError:
    import winplat

ENDED = ('ACCEPTED', 'REPORTED', 'ABORTED')   # the statuses at which the coordinator slims; CLOSED is older releases only
# The only copies of some operator text live here (state keeps a hash and a path), so they are key in every generation.
EVIDENCE_DECISIONS = ('acceptance.json', 'scope-note.txt', 'operator-note-*.txt', 'fresh-decision-*.txt',
                      'rejection-*.json', 'operator-ruling-*.json', 'operator-verification-*.json')
RUN_COPIES = ('context/workitem.md', 'plan.md', 'findings-ledger.json', 'findings-ledger.md', 'open-findings.md',
              'review-comparison.md', 'delivery-report.md', 'review-report.md', 'scope-change-report.md', 'backlog.md',
              'progress.jsonl', 'usage.json', 'usage.md', 'missed.jsonl')
PRIOR_COPIES = ('plan.md', 'findings-ledger.json', 'review-comparison.md')
DECISION_KEYS = ('review_verdicts', 'operator_notes', 'rejections', 'operator_rulings', 'operator_verifications',
                 'fresh_restatements', 'acceptance', 'scope_change_intent', 'abort_kind', 'operator_abort',
                 'hold_reason')
GATE_KEYS = ('verdict', 'criteria', 'fail_items', 'advisory_items')
DRIVERS, REQUESTS = 'drivers.jsonl', 'usage-requests.jsonl'
MISSED = 'missed.jsonl'   # problems found after the delivery, one row each
WORK_ID_RE = re.compile(r'(?<![A-Za-z0-9])WI-[A-Za-z0-9._-]+')
# The usage keys behind input, cache_read and output of a Codex or Gemini turn.
TURN_USAGE_KEYS = {'codex': ('input_tokens', 'cached_input_tokens', 'output_tokens'),
                   'gemini': ('input_tokens', 'cache_read_tokens', 'output_tokens')}


def keylog_dir(run_dir: Path) -> Path:
    run_dir = Path(run_dir)
    for parent in run_dir.parents:
        if parent.name == 'runs' and parent.parent.name == '.review-loop':
            return parent.parent / 'keylog' / run_dir.name
    return run_dir.parent / 'keylog' / run_dir.name


@contextmanager
def preserved_times(*paths):
    """Put the directory modification times back, so that nothing reads a cleanup as new activity."""
    saved = [(path, os.stat(path)) for path in paths]
    try:
        yield
    finally:
        for path, info in saved:
            try: os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
            except OSError: pass


def _regular(path: Path) -> bool:
    try: return stat.S_ISREG(os.lstat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError): return False


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        winplat.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _without_snapshots(value):
    if isinstance(value, dict):
        return {key: _without_snapshots(item) for key, item in value.items() if key != 'tree_snapshot'}
    return [_without_snapshots(item) for item in value] if isinstance(value, list) else value


def _json_bytes(value) -> bytes:
    return (json.dumps(_without_snapshots(value), indent=2, ensure_ascii=False) + '\n').encode('utf-8', 'backslashreplace')


def _copy(source: Path, target: Path) -> None:
    if not _regular(source):
        return
    data = source.read_bytes()
    if source.suffix == '.json' and b'"tree_snapshot"' in data:
        data = _json_bytes(json.loads(data))
    _write(target, data)


def _copy_decisions(evidence: Path, target: Path) -> None:
    if evidence.is_symlink() or not evidence.is_dir():
        return
    for pattern in EVIDENCE_DECISIONS:
        for source in sorted(evidence.glob(pattern)):
            _copy(source, target / source.name)


def generations(run_dir: Path) -> list:
    """(name, directory, prior state) of every replan generation that was activated, oldest first. Activation is what moves
    evidence/ into prior/, so a cleanup keeps that directory, even empty."""
    found = []
    for generation in sorted((Path(run_dir) / 'replans').glob('*')):
        source = generation / 'prior' / 'state.json'
        if (generation / 'prior' / 'evidence').is_dir() and _regular(source):
            found.append((generation.name, generation, json.loads(source.read_text(encoding='utf-8'))))
    return found


def _iso(value):
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec='seconds')
    return value if isinstance(value, str) else None


def _turns(states: list) -> list:
    """The turns of every generation, each sequence once (the current state wins)."""
    turns = {}
    for state in states:
        for index, turn in enumerate([*state.get('abandoned_turns', []), *state.get('turns', [])]):
            turns[turn.get('sequence', f'unnumbered-{index}')] = turn
    return sorted(turns.values(), key=lambda turn: turn.get('sequence') if isinstance(turn.get('sequence'), int) else 0)


def _gate_turns(turns: list) -> list:
    """(turn, verdict) of every gate answer the coordinator acted on: a malformed one does not count, and the verdict it
    recorded as effective replaces the answer's own."""
    return [(turn, turn.get('effective_verdict') or turn['answer'].get('verdict')) for turn in turns
            if turn.get('role') == 'gate' and isinstance(turn.get('answer'), dict) and not turn.get('gate_malformed')
            and not turn.get('gate_recheck')]


def _invocation_limit(state: dict):
    base = (state.get('config') or {}).get('max_invocations')
    return None if base is None else base + sum((state.get('automatic_invocation_allowances') or {}).values())


def _fix_rounds(state: dict) -> int:
    """The charged EXEC rounds of one generation's gate repair: from the gate FAIL until the repair review passed, or until
    the run left that loop or a rejection reopened it. A retried, failed or held author turn charges no round."""
    turns = sorted(state.get('turns', []), key=lambda turn: turn.get('sequence') or 0)
    fail = state.get('gate_fail_round') or {}
    first = fail.get('sequence') or next(
        (turn.get('sequence') for turn, verdict in _gate_turns(turns) if verdict == 'FAIL'), None)
    if first is None:
        return 0
    closed = fail.get('closed_at')
    reopened = min((row['delivered_sequence'] for row in state.get('rejections', [])
                    if (row.get('delivered_sequence') or 0) > first), default=None)
    uncharged = {state.get('pending_author_result_sequence'),
                 ((state.get('rejected_tree_hold') or {}).get('rationale_evidence') or {}).get('turn_sequence')}
    later = [turn for turn in turns if (turn.get('sequence') or 0) > first]
    total = 0
    for index, turn in enumerate(later):
        sequence = turn['sequence']
        if (closed is not None and sequence > closed or reopened is not None and sequence >= reopened
                or turn.get('phase') != 'EXEC' or turn.get('role') not in ('author', 'reviewer', 'shadow', 'gate')):
            break
        answer = turn.get('answer')
        if (turn['role'] != 'author' or turn.get('error') or not isinstance(answer, dict) or answer.get('status') == 'HOLD'
                or sequence in uncharged):
            continue
        after = next((row for row in later[index + 1:] if row.get('role') != 'author' or row.get('phase') == 'EXEC'), None)
        total += after is None or after.get('role') in ('reviewer', 'shadow') and after.get('phase') == 'EXEC'
    return total


def _ended_at(state: dict):
    """When the run reached its final status. completed_at dates DONE too, so it only ends a report run."""
    accepted = state.get('accepted_at') or (state.get('acceptance') or {}).get('timestamp')
    status = state.get('status')
    if status == 'ACCEPTED':
        return accepted
    if status == 'REPORTED':
        return state.get('completed_at')
    if status == 'ABORTED':
        return (state.get('operator_abort') or state.get('scope_change_intent') or {}).get('timestamp')
    return accepted or state.get('completed_at')


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='milliseconds')


def title_work_id(title):
    """The first work-item id in a work item's title, else None."""
    found = WORK_ID_RE.search(title or '')
    return found.group(0).rstrip('.-_') if found else None


def work_item_title(text: str):
    return next((line.lstrip('# ').strip() for line in text.splitlines() if line.strip()), None)


def append_driver(run_dir: Path, action: str) -> None:
    """One line for a command that changed a run: which session drove it. A failure is a warning, never the command's."""
    try:
        row = {'ts': now_iso(), 'action': action, 'id': os.environ.get('CLAUDE_CODE_SESSION_ID') or None}
        with open(Path(run_dir) / DRIVERS, 'a', encoding='utf-8', errors='backslashreplace') as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')
    except Exception as exc:
        try: print(f'WARNING: driving session not recorded: {type(exc).__name__}: {exc}', file=sys.stderr)
        except Exception: pass


def note_event(receipt: dict, row: dict) -> None:
    """Keep from one provider stream row what the request ledger needs beyond usage_requests. It runs in the usage
    monitor of a live turn, so an odd row is skipped, never raised."""
    try:
        if receipt['vendor'] == 'claude':
            _note_claude(receipt, row)
        else:
            _note_turn_vendor(receipt, row)
    except Exception:
        pass


def _count(value):
    return value if type(value) is int else None


def _claude_entry(message_id, model, use: dict) -> dict:
    split = use.get('cache_creation') if isinstance(use.get('cache_creation'), dict) else {}
    entry = {'message_id': message_id, 'request_id': None, 'ts': now_iso(), 'model': model,
             'uncached': _count(use.get('input_tokens')), 'write': _count(use.get('cache_creation_input_tokens')),
             'write_5m': _count(split.get('ephemeral_5m_input_tokens')),
             'write_1h': _count(split.get('ephemeral_1h_input_tokens')),
             'read': _count(use.get('cache_read_input_tokens')), 'output': _count(use.get('output_tokens')) or 0,
             'has_output': _count(use.get('output_tokens')) is not None}
    # input, output and source are what coordinator.raise_subagent_final_output compares
    entry['input'] = (entry['uncached'] or 0) + (entry['write'] or 0) + (entry['read'] or 0)
    return entry


def _note_claude(receipt: dict, row: dict) -> None:
    kind = row.get('type')
    if kind == 'system' and row.get('subtype') == 'init':
        if isinstance(row.get('session_id'), str) and row['session_id']:
            receipt['provider_session_id'] = row['session_id']
        return
    log = receipt.setdefault('request_log', [])
    if kind == 'result' and isinstance(row.get('usage'), dict):
        receipt['request_total'] = _claude_entry(None, None, row['usage'])
    elif kind == 'stream_event':
        event = row.get('event', {})
        if event.get('type') == 'message_start':
            message = event.get('message', {})
            message_id = message.get('id')
            at = next((index for index, item in enumerate(log)
                       if message_id and item['message_id'] == message_id and item['source'] == 'stream_event'), None)
            if at is None:   # a row read again keeps the entry it made; requests without an id stay apart
                at = len(log)
                log.append({**_claude_entry(message_id, message.get('model'), message.get('usage', {})),
                            'source': 'stream_event'})
            receipt['request_current'] = at   # the request the next message_delta belongs to
        elif event.get('type') == 'message_delta':
            at = receipt.get('request_current')
            entry = log[at] if at is not None and at < len(log) else None
            output = _count(event.get('usage', {}).get('output_tokens'))
            if entry and output is not None:
                entry.update(output=output, has_output=True)
    elif kind == 'assistant':
        message, parent = row.get('message', {}), row.get('parent_tool_use_id')
        message_id = message.get('id')
        entry = next((item for item in reversed(log) if message_id and item['message_id'] == message_id), None)
        if parent:
            new = {**_claude_entry(message_id, message.get('model'), message.get('usage', {})),
                   'source': 'subagent-message', 'parent_tool_use_id': parent}
            if entry is None:
                log.append(new)
                entry = new
            else:
                new.update(ts=entry['ts'], request_id=entry['request_id'], output=max(new['output'], entry['output']),
                           has_output=new['has_output'] or entry['has_output'])
                entry.update(new)
        if entry is not None and isinstance(row.get('request_id'), str):
            entry['request_id'] = row['request_id']


def _note_turn_vendor(receipt: dict, row: dict) -> None:
    use = None
    if receipt['vendor'] == 'codex':
        if row.get('type') in ('thread.started', 'turn.started'):
            if model := row.get('model') or row.get('turn', {}).get('model'):
                receipt['stream_model'] = model
        elif row.get('type') == 'turn.completed':
            use = row.get('usage', {})
    elif row.get('event') == 'init':
        if model := (row.get('init') or {}).get('model'):
            receipt['stream_model'] = model
    elif row.get('event') == 'result' and isinstance(row.get('result'), dict):
        use = row['result'].get('usage') or {}
    if use is not None:
        receipt['usage_read_at'] = now_iso()
        receipt['usage_keys'] = sorted({*receipt.get('usage_keys', []), *use})


def note_rollout(receipt: dict, sent) -> None:
    """Codex rollout rows replaced the stream's usage: keep the counts they carry and when they were first read."""
    receipt['usage_keys'] = sorted(sent)
    receipt.setdefault('usage_read_at', now_iso())


def _ledger_turns(states: list) -> list:
    """Every model turn of the run: the finished and discarded ones, and one still recorded as running or uncertain."""
    turns = _turns(states)
    seen = {turn.get('sequence') for turn in turns}
    for state in states:
        for key in ('active', 'uncertain_active'):
            turn = state.get(key)
            if (isinstance(turn, dict) and turn.get('sequence') not in seen
                    and (turn.get('pid') or turn.get('provider_session_id') or turn.get('usage_requests'))):
                seen.add(turn.get('sequence'))
                turns.append(turn)
    return sorted(turns, key=lambda turn: turn.get('sequence') if isinstance(turn.get('sequence'), int) else 0)


def _sessions(turns: list) -> list:
    counts = {}
    for turn in turns:
        key = (turn.get('vendor'), turn.get('provider_session_id'), turn.get('role'), turn.get('phase'))
        counts[key] = counts.get(key, 0) + 1
    return [dict(zip(('vendor', 'id', 'role', 'phase'), key), turns=count) for key, count in counts.items()]


def _drivers(run_dir: Path) -> list:
    path = Path(run_dir) / DRIVERS
    found = {}
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines() if _regular(path) else []:
        try:
            row = json.loads(line)
            session, moment = row['id'], row['ts']
            found.setdefault(session, {'vendor': 'claude' if session else None, 'id': session,
                                       'from': moment, 'to': moment})['to'] = moment
        except (ValueError, KeyError, TypeError):
            continue
    return list(found.values())


def _effort(turn: dict):
    if turn.get('effort'):
        return turn['effort']
    command = turn.get('command') or []   # a receipt of an earlier release: what the CLI was started with
    for index, argument in enumerate(command):
        if argument == '--effort' and index + 1 < len(command):
            return command[index + 1]
        if str(argument).startswith('model_reasoning_effort='):
            return str(argument).split('=', 1)[1].strip('"')
    return None


def _model(value):
    return value if value and value != '<synthetic>' else None


def _claude_lines(turn: dict):
    """(values) of each request of one Claude turn."""
    reported = _model(turn.get('reported_model'))
    usage = turn.get('usage_requests', [])
    if 'request_log' not in turn:   # an earlier release: the input without cache reads is known only as one number
        for use in usage:
            # the turn's reported model is the top-level one: a subagent request of that release stored none
            model = _model(use.get('model')) or (None if use.get('source') == 'subagent-message' else reported)
            yield {'message_id': use.get('message_id'), 'model': model, 'cache_read': use.get('cached'),
                   'output': use.get('output'),
                   'uncached': use['input'] - use['cached'] if 'input' in use and 'cached' in use else None}
        return
    entries = list(turn['request_log'])
    if any(use.get('source') == 'result-fallback' for use in usage):   # the turn reported only a total
        entries.append(turn.get('request_total') or _claude_entry(None, None, {}))
    for entry in entries:
        split = entry['write_5m'] is not None or entry['write_1h'] is not None
        yield {'ts': entry['ts'], 'message_id': entry['message_id'], 'request_id': entry['request_id'],
               'model': _model(entry['model']) or (None if entry.get('parent_tool_use_id') else reported),
               'input': entry['uncached'], 'cache_write_5m': entry['write_5m'], 'cache_write_1h': entry['write_1h'],
               'cache_read': entry['read'], 'output': entry['output'] if entry['has_output'] or entry['output'] else None,
               **({'cache_write': entry['write']} if not split and entry['write'] is not None else {})}


def _turn_line(turn: dict) -> dict:
    """The one line of a Codex or Gemini turn: the sum of the usage the coordinator keeps for it."""
    usage = turn.get('usage_requests', [])
    values = {}
    if usage:
        values = {'input': sum(use.get('input', 0) - use.get('cached', 0) for use in usage),
                  'cache_read': sum(use.get('cached', 0) for use in usage),
                  'output': sum(use.get('output', 0) for use in usage)}
        if (keys := turn.get('usage_keys')) is not None:   # a 0 for a count the provider did not send is unknown
            for name, key in zip(('input', 'cache_read', 'output'), TURN_USAGE_KEYS.get(turn.get('vendor'), ())):
                if key not in keys and not values[name]:
                    values[name] = None
    return {'ts': turn.get('usage_read_at'), 'model': _model(turn.get('reported_model') or turn.get('stream_model')),
            **values}


def request_lines(turns: list) -> list:
    lines = []
    for turn in turns:
        for values in _claude_lines(turn) if turn.get('vendor') == 'claude' else [_turn_line(turn)]:
            line = dict.fromkeys(('ts', 'vendor', 'session_id', 'message_id', 'request_id', 'model', 'effort', 'input',
                                  'cache_write_5m', 'cache_write_1h', 'cache_read', 'output', 'role', 'phase', 'turn'))
            line.update(values, vendor=turn.get('vendor'), session_id=turn.get('provider_session_id'),
                        effort=_effort(turn), role=turn.get('role'), phase=turn.get('phase'), turn=turn.get('sequence'))
            lines.append(line)
    return lines


def metrics(run_dir: Path, state: dict, earlier: list, release) -> dict:
    states = [prior for _, _, prior in earlier] + [state]
    turns = _turns(states)
    tokens = {}
    for turn in turns:
        row = tokens.setdefault(turn.get('role', 'unknown'), {'turns': 0, 'input': 0, 'cached': 0, 'output': 0,
                                                            'wall_seconds': 0.0, 'gap_seconds': 0.0})
        row['turns'] += 1
        row['wall_seconds'] += turn.get('wall_seconds') or 0
        row['gap_seconds'] += turn.get('gap') or 0
        for use in turn.get('usage_requests', []):
            for key in ('input', 'cached', 'output'):
                row[key] += use.get(key) or 0
    fails = [turn for turn, verdict in _gate_turns(turns) if verdict == 'FAIL']
    workitem = Path(run_dir) / 'context' / 'workitem.md'
    text = workitem.read_text(encoding='utf-8') if _regular(workitem) else ''
    title = work_item_title(text)
    item = state.get('work_item')
    item = item if isinstance(item, dict) else {'id': title_work_id(title)}   # saved by an earlier release
    missed = Path(run_dir) / MISSED
    return {
        'run_id': Path(run_dir).name,
        'title': title,
        'work_item': {'uuid': state.get('item_uuid'), 'id': item.get('id'), 'branch': item.get('branch'), 'title': title},
        'missed': sum(bool(line.strip()) for line in missed.read_bytes().split(b'\n')) if _regular(missed) else 0,
        'sessions': _sessions(_ledger_turns(states)), 'drivers': _drivers(run_dir),
        'repository': (state.get('replan') or {}).get('entry_workspace') or state.get('workspace'),
        'version': release, 'state_version': state.get('version'), 'status': state.get('status'),
        'started_at': _iso(state.get('started_at')), 'ended_at': _iso(_ended_at(state)),
        'tokens_by_role': tokens,
        'plan_rounds': sum(row.get('plan_rounds') or 0 for row in states),
        'exec_rounds': sum(row.get('exec_rounds') or 0 for row in states),
        'gate_fails': len(fails),
        'fix_rounds': sum(_fix_rounds(row) for row in states),
        'wall_seconds': sum(turn.get('wall_seconds') or 0 for turn in turns),
        'gap_seconds': sum(turn.get('gap') or 0 for turn in turns),
        'invocations_used': state.get('invocations_used'),
        'max_invocations': _invocation_limit(state),
        'rate_limit_wait_seconds': state.get('rate_limit_wait_used', 0),
        'rate_limited_turns': sum(turn.get('error_kind') == 'rate_limited' for turn in turns),
    }


def decisions(state: dict) -> dict:
    record = {key: state[key] for key in DECISION_KEYS if key in state}
    record['gate_verdicts'] = [
        {'sequence': turn.get('sequence'), **{key: turn['answer'][key] for key in GATE_KEYS if key in turn['answer']},
         'effective_verdict': verdict} for turn, verdict in _gate_turns(state.get('turns', []))]
    return record


def _release(target: Path):
    """The release that first wrote this key log; state records none, so a rewrite keeps it."""
    try: return json.loads((target / 'metrics.json').read_text(encoding='utf-8'))['version']
    except (OSError, ValueError, KeyError, TypeError): pass
    for manifest in sorted(Path(__file__).resolve().parent.parent.glob('.*-plugin/plugin.json')):   # one version in each
        try: return json.loads(manifest.read_text(encoding='utf-8'))['version']
        except (OSError, ValueError, KeyError, TypeError): continue
    return None


def write_keylog(run_dir: Path, state: dict) -> Path:
    run_dir = Path(run_dir)
    target = keylog_dir(run_dir)
    target.mkdir(parents=True, exist_ok=True)
    ignore = target.parent / '.gitignore'
    if not ignore.exists():   # a repository may ignore only .review-loop/runs/
        _write(ignore, b'*\n')
    earlier = generations(run_dir)
    _write(target / 'decisions.json', _json_bytes({
        **decisions(state), 'earlier_generations': {name: decisions(prior) for name, _, prior in earlier}}))
    for name in RUN_COPIES:
        _copy(run_dir / name, target / Path(name).name)
    _copy_decisions(run_dir / 'evidence', target / 'evidence')
    for name, generation, _ in earlier:
        kept = target / 'replans' / name
        _copy(generation / 'workitem.md', kept / 'workitem.md')   # holds the note --replan requirements
        for item in PRIOR_COPIES:
            _copy(generation / 'prior' / item, kept / item)
        _copy_decisions(generation / 'prior' / 'evidence', kept / 'evidence')
    _write(target / REQUESTS, ''.join(
        json.dumps(line, ensure_ascii=False) + '\n'
        for line in request_lines(_ledger_turns([prior for _, _, prior in earlier] + [state]))
    ).encode('utf-8', 'backslashreplace'))
    # Last: metrics.json marks a complete key log, so a write that failed partway is done again.
    _write(target / 'metrics.json', _json_bytes(metrics(run_dir, state, earlier, _release(target))))
    return target


def snapshot_tars(run_dir: Path) -> list:
    """The workspace snapshot archives of an ended run."""
    folders = [run_dir / 'internal', *(run_dir / 'replans').glob('*/prior/internal')]
    return [tar for folder in folders if not folder.is_symlink()
            for tar in sorted(folder.glob('*.tar')) if _regular(tar)]


def finish_run(run_dir: Path, state: dict) -> None:
    """At the end of a run: write the key log, then drop its snapshots. One warning at most; the outcome never changes."""
    step = 'key log not written, nothing deleted'
    try:
        run_dir = Path(run_dir)
        with preserved_times(run_dir, run_dir.parent):
            write_keylog(run_dir, state)
            step = 'key log written, a workspace snapshot was not deleted'
            failure = None
            for tar in snapshot_tars(run_dir):
                try: tar.unlink()
                except OSError as exc: failure = exc
            if failure:
                raise failure
    except Exception as exc:
        try: print(f'WARNING: {step}: {type(exc).__name__}: {exc}', file=sys.stderr)
        except Exception: pass

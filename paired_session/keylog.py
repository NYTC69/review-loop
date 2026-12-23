"""WI-KEYLOG: the key log of a run (metrics and decisions, apart from the ordinary logs) and the workspace snapshot
archives an ended run no longer needs. Used by the coordinator when a run ends and by scripts/clean_runs.py."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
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
              'progress.jsonl', 'usage.json', 'usage.md')
PRIOR_COPIES = ('plan.md', 'findings-ledger.json', 'review-comparison.md')
DECISION_KEYS = ('review_verdicts', 'operator_notes', 'rejections', 'operator_rulings', 'operator_verifications',
                 'fresh_restatements', 'acceptance', 'scope_change_intent', 'abort_kind', 'operator_abort',
                 'hold_reason')
GATE_KEYS = ('verdict', 'criteria', 'fail_items', 'advisory_items')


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
            if turn.get('role') == 'gate' and isinstance(turn.get('answer'), dict) and not turn.get('gate_malformed')]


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
                 (state.get('exec_history_reword') or {}).get('author_sequence'),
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
    return {
        'run_id': Path(run_dir).name,
        'title': next((line.lstrip('# ').strip() for line in text.splitlines() if line.strip()), None),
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
    # Last: metrics.json marks a complete key log, so a write that failed partway is done again.
    _write(target / 'metrics.json', _json_bytes(metrics(run_dir, state, earlier, _release(target))))
    return target


def snapshot_tars(run_dir: Path, state: dict) -> list:
    """The workspace snapshot archives of an ended run, without the one a scope-change successor can still read."""
    run_dir = Path(run_dir)
    readable = None
    if state.get('status') == 'ABORTED' and state.get('abort_kind') == 'scope-change':
        record = state.get('review_only') or {}
        if mirror := record.get('history_mirror') or record.get('mirror'):
            readable = Path(mirror).resolve()
    folders = [run_dir / 'internal', *(run_dir / 'replans').glob('*/prior/internal')]
    return [tar for folder in folders if not folder.is_symlink()
            for tar in sorted(folder.glob('*.tar')) if _regular(tar) and tar.resolve() != readable]


def finish_run(run_dir: Path, state: dict) -> None:
    """At the end of a run: write the key log, then drop its snapshots. One warning at most; the outcome never changes."""
    step = 'key log not written, nothing deleted'
    try:
        run_dir = Path(run_dir)
        with preserved_times(run_dir, run_dir.parent):
            write_keylog(run_dir, state)
            step = 'key log written, a workspace snapshot was not deleted'
            failure = None
            for tar in snapshot_tars(run_dir, state):
                try: tar.unlink()
                except OSError as exc: failure = exc
            if failure:
                raise failure
    except Exception as exc:
        try: print(f'WARNING: {step}: {type(exc).__name__}: {exc}', file=sys.stderr)
        except Exception: pass

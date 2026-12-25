"""OPV (v2.9.5): operator-run verification evidence bound to one workspace tree.

The operator attaches a check it ran outside the author sandbox (command, cwd, exit code, log copy, note). The record is
bound to the workspace snapshot digest, voided for good once the tree differs or its log copy changes, and shown (without
the note) to the EXEC reviewer, shadow and gate prompts and, since v3.7.1, the FINISH prompt, only for that exact tree.
One change does not void it (v3.7.2): a DOCS writer change limited to DOCS allowlist paths re-binds a current record to the
new tree (`carry_docs_only`); the record lists the carry-over in `carried` and its prompt entry says so. It is prompt
evidence, with one exception: a current record for the exact reviewed tree whose command is the configured test command
and whose exit code is 0 settles the EXEC and DOCS configured-test checks for that tree (`passing_test_record`); since
v3.21.0 a record whose log fails only on the work item's declared known failures settles them too.

Since v3.30.0 the coordinator stores its own host runs of the configured test as the same records (`record_run`, actor
`coordinator`); every text names who ran a record. A failing coordinator run is not carried over a docs-only change."""
import copy
import hashlib
import os
import stat
import tempfile
from datetime import datetime
from pathlib import Path
from typing import NamedTuple
try:
    from paired_session import winplat
except ModuleNotFoundError:
    import winplat

MAX_LOG_BYTES = 16 * 1024 * 1024
MAX_TEXT_BYTES = 4096
EXCERPT_CHARS = 2000
SHOWN = 3   # the most recent current records for this tree


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _read_log(source: Path) -> bytes:
    with os.fdopen(os.open(source, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)), 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('--log must be a regular file')
        data = stream.read(MAX_LOG_BYTES + 1)
    if len(data) > MAX_LOG_BYTES:
        raise ValueError(f'--log is larger than {MAX_LOG_BYTES} bytes')
    return data


class PromptBlock(NamedTuple):
    text: str
    without_log_tails: str


def _entry(row: dict, data: bytes) -> PromptBlock:
    text = data.decode('utf-8', errors='replace')
    tail = text[-EXCERPT_CHARS:]
    header = (f"- {row['id']} ({row['actor']}, {row['time']}): command `{' '.join(row['command'].split())}` in {row['cwd']}; "
              f"exit code {row['exit_code']}; log sha256 {row['log_sha256']} ({row['log_bytes']} bytes)\n"
              f'  Log tail (last {len(tail)} of {len(text)} characters):')
    excerpt = ''.join('\n    | ' + line for line in tail.splitlines())
    if row.get('omit_log_tail'):
        excerpt = '\n    (left out of this prompt; the log is kept in the run evidence)'
    carried = ''.join(f"\n  Carried over from tree {entry['from_tree'][:12]}: only DOCS allowlist paths changed by the "
                      f"{'docs writer' if entry.get('by', 'docs-writer') == 'docs-writer' else 'author'}: "
                      f"{', '.join(entry['paths'])}" for entry in row.get('carried', []))
    return PromptBlock(header + excerpt + carried, header + carried)


def _block(tree_sha256: str, entries: list[PromptBlock], actors=frozenset({'operator'})) -> PromptBlock:
    tail = ('Use it as evidence for a check you cannot run in your own sandbox. It is not a decision: '
            'still inspect the delta, run your allowed checks and judge the change yourself.')
    if actors == {'operator'}:
        title, intro = '## Operator-verified evidence for this exact tree', (
            f'The operator ran each command below outside the author sandbox on this exact workspace tree '
            f'(snapshot {tree_sha256}) and attached its log; the coordinator withdraws a record as soon as the tree '
            'changes. ')
    elif actors == {'coordinator'}:
        title, intro = '## Coordinator-run evidence for this exact tree', (
            f'The coordinator ran each command below on the host, outside the role sandboxes, on this exact workspace tree '
            f'(snapshot {tree_sha256}) and saved its log; it withdraws a record as soon as the tree changes. ')
    else:
        title, intro = '## Verified evidence for this exact tree', (
            f'Each command below was run outside the role sandboxes on this exact workspace tree (snapshot {tree_sha256}), '
            'by the operator or by the coordinator as the record names; the coordinator withdraws a record as soon as the '
            'tree changes. ')
    header = '\n'.join(['', title, intro + tail])
    return PromptBlock(header + ''.join('\n' + entry.text for entry in entries),
                       header + ''.join('\n' + entry.without_log_tails for entry in entries))


def actors(co, ids) -> str:
    """Who ran the records with these ids, for a message: operator, coordinator or both."""
    found = {row.get('actor', 'operator') for row in co.state.get('operator_verifications', []) if row['id'] in ids}
    return ' and '.join(sorted(found, reverse=True)) or 'operator'


def _intact(row: dict) -> bool:
    try: return hashlib.sha256(Path(row['log_evidence']).read_bytes()).hexdigest() == row['log_sha256']
    except OSError: return False


def void_stale(co, tree_sha256, write_json) -> None:
    """Void for good every current record whose tree differs from `tree_sha256` (None: unknown) or whose log copy changed."""
    for row in co.state.get('operator_verifications', []):
        if row['status'] != 'current':
            continue
        if row['tree_sha256'] != tree_sha256:
            why = 'tree changed'
        elif not _intact(row):
            why = 'log copy changed'
        else:
            continue
        row.update(status='voided', voided={'time': datetime.now().astimezone().isoformat(), 'reason': why, 'tree_seen': tree_sha256})
        write_json(co.evidence / f"operator-verification-{row['id']}.json", row)
        co.save()


def carry_docs_only(co, from_trees, to_tree: str, paths: list, sequence: int, write_json, by: str = 'docs-writer') -> list:
    """v3.7.2: the DOCS writer changed only DOCS allowlist paths (`paths`, checked by the caller); every current, intact record
    bound to one of `from_trees` is re-bound to `to_tree` and the carry-over is noted in it. Returns the carried ids."""
    carried = []
    for row in co.state.get('operator_verifications', []):
        if row['status'] != 'current' or row['tree_sha256'] not in from_trees or row['tree_sha256'] == to_tree or not _intact(row):
            continue
        if row.get('actor') == 'coordinator' and row.get('exit_code') != 0 and not co._record_inherited(row):
            continue   # a docs change can be what repairs a failed run: the changed tree is run again
        row.setdefault('carried', []).append({'from_tree': row['tree_sha256'], 'to_tree': to_tree, 'paths': list(paths)[:50],
                                              'by': by, 'sequence': sequence,
                                              'time': datetime.now().astimezone().isoformat()})
        row['tree_sha256'] = to_tree
        write_json(co.evidence / f"operator-verification-{row['id']}.json", row)
        carried.append(row['id'])
    if carried:
        co.save()
    return carried


def prompt_block(co, tree_sha256: str, write_json, role: str = '') -> str:
    return prompt_block_parts(co, tree_sha256, write_json, role).text


def prompt_block_parts(co, tree_sha256: str, write_json, role: str = '') -> PromptBlock:
    """'' when no current record is bound to this exact tree, else the block appended to a reviewer, shadow or gate prompt. The persistent
    reviewer (role 'reviewer') also gets one Withdrawn line, id and reason only, for each voided record its thread was shown (OPV-M1).
    Call with the live workspace tree because this function voids records bound to other trees."""
    void_stale(co, tree_sha256, write_json)
    rows = co.state.get('operator_verifications', [])
    shown = [row for row in rows if row['status'] == 'current'][-SHOWN:]
    withdrawn = [f"\nWithdrawn {row.get('actor', 'operator')} verification: {row['id']} ({row['voided']['reason']}); do not rely on it." for row in rows
                 if role == 'reviewer' and row['status'] == 'voided' and row.get('shown_to_reviewer')]
    if role == 'reviewer' and shown:
        for row in shown:
            row['shown_to_reviewer'] = True
        co.save()
    block = (_block(tree_sha256, [_entry(row, Path(row['log_evidence']).read_bytes()) for row in shown],
                    {row.get('actor', 'operator') for row in shown})
             if shown else PromptBlock('', ''))
    return PromptBlock(block.text + ''.join(withdrawn), block.without_log_tails + ''.join(withdrawn))


def current_for_acceptance(co, tree_sha256: str) -> list:
    """N4-e: the records still current for the accepted tree, as acceptance.json lists them."""
    keys = ('id', 'command', 'cwd', 'exit_code', 'log_sha256', 'log_evidence', 'note', 'time', 'tree_sha256')
    return [{'actor': row.get('actor', 'operator'), **{key: row[key] for key in keys}, **({'carried': copy.deepcopy(row['carried'])} if 'carried' in row else {})}
            for row in co.state.get('operator_verifications', [])
            if row['status'] == 'current' and row['tree_sha256'] == tree_sha256 and _intact(row)]


def current_test_records(co, tree_sha256, invokes_test) -> list:
    """The current, intact records for this exact tree whose command invokes the configured test, oldest first."""
    return [row for row in co.state.get('operator_verifications', [])
            if tree_sha256 and row['status'] == 'current' and row['tree_sha256'] == tree_sha256
            and invokes_test(row.get('command', '')) and _intact(row)]


def passing_test_record(co, tree_sha256, invokes_test, accepts=None):
    """Read the newest current, intact record for this exact tree whose command invokes the configured test with exit code 0.
    `accepts(row)` replaces the exit-code-0 rule (WI-KIF: a run that failed only on declared known failures also passes)."""
    if not tree_sha256:
        return None
    accepts = accepts or (lambda row: row['exit_code'] == 0)
    return next((row for row in reversed(co.state.get('operator_verifications', []))
                 if row['status'] == 'current' and row['tree_sha256'] == tree_sha256
                 and type(row.get('exit_code')) is int and invokes_test(row.get('command', ''))
                 and _intact(row) and accepts(row)), None)


def _scan(co, block: PromptBlock) -> None:   # the fresh-role history scan the shadow and gate prompts get, on the block alone
    with tempfile.TemporaryDirectory() as tmp:
        trial = copy.copy(co)
        trial.context = trial.evidence = Path(tmp)
        trial.workitem = Path(tmp) / 'workitem.md'
        trial.workitem.write_text('')
        trial.state = {'sequence': 0, 'finding_ledger': co.state.get('finding_ledger', [])}
        try: trial.assert_fresh_prompt('shadow', block.text, bare_scan_prompt=block.without_log_tails)
        except RuntimeError as exc: raise ValueError('fresh-role input scan: ' + str(exc) + '; trim the log') from exc


def _new_row(co, actor: str, command: str, cwd: str, exit_code: int, data: bytes, source: str, note: str,
             tree_sha256: str) -> dict:
    record_id = f"V{len(co.state.get('operator_verifications', [])) + 1:03d}"
    return {'id': record_id, 'actor': actor, 'uid': winplat.uid(), 'time': datetime.now().astimezone().isoformat(),
            'phase': co.state.get('phase'), 'command': command, 'cwd': cwd, 'exit_code': exit_code,
            'log_sha256': hashlib.sha256(data).hexdigest(), 'log_bytes': len(data), 'log_source': source,
            'log_evidence': str(co.evidence / f'operator-verification-{record_id}.log'), 'note': note,
            'tree_sha256': tree_sha256, 'status': 'current'}


def _store(co, row: dict, data: bytes, write_json) -> None:
    temp = Path(row['log_evidence'] + '.tmp')
    with temp.open('wb') as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    winplat.replace(temp, row['log_evidence'])
    write_json(co.evidence / f"operator-verification-{row['id']}.json", row)
    co.state.setdefault('operator_verifications', []).append(row)
    co.save()


def record_run(co, command: str, exit_code: int, log: Path, tree_sha256: str, write_json) -> dict:
    """Store the coordinator's own host run as a record of this exact tree; a larger log keeps its tail."""
    with open(log, 'rb') as stream:
        stream.seek(max(0, os.fstat(stream.fileno()).st_size - MAX_LOG_BYTES))
        data = stream.read(MAX_LOG_BYTES)
    void_stale(co, tree_sha256, write_json)
    row = _new_row(co, 'coordinator', command, str(co.workspace), exit_code, data, str(log), '', tree_sha256)
    try: _scan(co, _block(tree_sha256, [_entry(row, data)], {'coordinator'}))
    except ValueError: row['omit_log_tail'] = True   # the run stands; only its log tail stays out of prompts
    _store(co, row, data, write_json)
    return row


def attach(co, args, tree_sha256: str, write_json) -> str:
    state = co.state
    if state.get('status') not in ('ACTIVE', 'HOLD', 'DONE') or state.get('active') or state.get('uncertain_active'):   # N4-e: DONE before accept too
        raise ValueError('attach-verification requires an idle ACTIVE, HOLD or DONE run')
    command, note = (args.command or '').strip(), (args.note or '').strip()
    if not command or not note or args.exit_code is None or not args.log or not args.log_sha256:
        raise ValueError('attach-verification needs --command, --exit-code, --log, --log-sha256 and a non-empty --note')
    if max(len(command.encode()), len(note.encode())) > MAX_TEXT_BYTES:
        raise ValueError(f'--command and --note are limited to {MAX_TEXT_BYTES} bytes')
    cwd = Path(args.cwd or co.workspace).expanduser().resolve()
    if not cwd.is_dir() or not _inside(cwd, co.workspace):
        raise ValueError('--cwd must be the workspace or a directory inside it')
    source = Path(args.log).expanduser().resolve()
    if _inside(source, co.workspace) or _inside(source, co.run_dir):
        raise ValueError('--log must be outside the workspace and run dir')
    try: data = _read_log(source)
    except OSError as exc: raise ValueError('cannot read --log: ' + str(exc)) from exc
    if (digest := hashlib.sha256(data).hexdigest()) != args.log_sha256.strip().lower():
        raise ValueError('log sha256 mismatch: the log file hashes to ' + digest)
    void_stale(co, tree_sha256, write_json)
    row = _new_row(co, 'operator', command, str(cwd), args.exit_code, data, str(source), note, tree_sha256)
    record_id = row['id']
    _scan(co, _block(tree_sha256, [_entry(row, data)]))
    _store(co, row, data, write_json)
    return f'{record_id} bound to tree {tree_sha256}'

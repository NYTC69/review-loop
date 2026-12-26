#!/usr/bin/env python3
"""List the paired-session runs that are not finished. Reads only: writes nothing, starts no model, changes no run.

PATH is a repository, a folder of run folders or one run folder. Without PATH: .review-loop/runs of every repository
beside this checkout and in ~/Github, and the run folders at ~/paired-runs/*/*/*.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT)]
# Light modules only: importing the coordinator would compile it on every call that has no bytecode cache.
import delivery_scope  # noqa: E402
from paired_session import keylog, winplat  # noqa: E402
from project_paths import project_repo  # noqa: E402

FINISHED = ('ABORTED', 'REPORTED', 'CLOSED')
GROUPS = ('Stopped or waiting for acceptance', 'Accepted, not on main', 'In work')


def warn(where, problem) -> None:
    print(' '.join(f'{where}: {problem}'.split()), file=sys.stderr)


def folders(path: Path, links: bool = False) -> list:
    """The sub-folders of path. An absent path has none; an unreadable folder or entry is one line on stderr."""
    try:
        children = sorted(path.iterdir())
    except FileNotFoundError:
        return []
    except OSError as exc:
        warn(path, exc)
        return []
    found = []
    for child in children:
        if child.name == 'keylog' or child.name.startswith('.'):
            continue
        try:
            if child.is_dir() and (links or not child.is_symlink()):
                found.append(child)
        except OSError as exc:   # one bad entry never hides the others
            warn(child, exc)
    return found


def runs_under(path: Path) -> list:
    """(run folder, was it named itself) for one PATH argument."""
    if not path.is_dir():
        raise ValueError('not a directory')
    repository = (path / '.git').exists()
    roots = dict.fromkeys((path, project_repo(path) or path) if repository else (path,))   # a linked worktree too
    found = []
    for root in roots:
        runs = root / '.review-loop' / 'runs'
        try:
            if runs.is_dir():
                found.append(runs)
        except OSError as exc:
            warn(runs, exc)
    if found or repository:
        return [(run, False) for runs in found for run in folders(runs)]
    if any((path / name).exists() for name in ('state.json', 'internal', 'evidence')):
        return [(path, True)]
    return [(run, False) for run in folders(path)]


def discover(paths: list) -> dict:
    found = []
    for value in paths:
        try:
            found += runs_under(Path(value).expanduser().resolve())
        except (OSError, ValueError, RuntimeError) as exc:
            warn(value, exc)
    if not paths:
        home = Path.home()
        beside = (project_repo(ROOT) or ROOT).parent
        for repo in folders(beside, links=True) + folders(home / 'Github', links=True):
            found += [(run, False) for run in folders(repo / '.review-loop' / 'runs')]
        for group in folders(home / 'paired-runs'):
            found += [(run, False) for series in folders(group) for run in folders(series)]
    runs = {}
    for run, named in found:
        runs[run.resolve()] = named or runs.get(run.resolve(), False)
    return runs


def header(text: str) -> dict:
    """The top-level values that are complete in the start of a state file, whatever its indentation."""
    decode, found, at = json.JSONDecoder().raw_decode, {}, 0

    def skip(position):
        while text[position] in ' \t\r\n':
            position += 1
        return position

    try:
        at = skip(0)
        while text[at] in '{,':
            key, at = decode(text, skip(at + 1))
            at = skip(at)
            if text[at] != ':':
                break
            value, at = decode(text, skip(at + 1))
            at = skip(at)
            if text[at] in ',}':   # a number cut off by the end of the text has no delimiter
                found[key] = value
    except (ValueError, IndexError, TypeError):
        pass
    return found


def read_full(run: Path) -> dict:
    state = json.loads((run / 'state.json').read_text(encoding='utf-8'))
    if not isinstance(state, dict):
        raise ValueError('state.json is not a state')
    return state


def read_state(run: Path):
    """(state, whether it is the whole state). The start of the file is enough for nearly every run."""
    with (run / 'state.json').open('rb') as stream:
        state = header(stream.read(2048).decode('utf-8', 'ignore'))
    complete = False
    if not (state.get('status') in FINISHED
            or isinstance(state.get('status'), str) and isinstance(state.get('workspace'), str)):
        state, complete = read_full(run), True
        if not isinstance(state.get('status'), str) or (
                state['status'] not in FINISHED and not isinstance(state.get('workspace'), str)):
            raise ValueError('state.json has no status and workspace')
    return state, complete


def held(run: Path) -> bool:
    """The test of resume: try the existing run lease and give it back at once. Nothing is created or written."""
    try:
        fd = os.open(run / '.coordinator.lock',
                     os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0))
    except FileNotFoundError:
        return False
    try:
        winplat.lock_exclusive(fd)
        winplat.unlock(fd)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def waits_for_main(workspace: str) -> bool:
    """An accepted run is unfinished while its tree is not committed or its HEAD is not on main."""
    def git(*args, codes=(0,)):
        return delivery_scope.git(workspace, *args, codes=codes)
    try:
        if not git('rev-parse', '--verify', '--quiet', 'refs/heads/main', codes=(0, 1)):
            return False
        # Explicit options: the repository's own settings can hide new files and submodule changes.
        if git('status', '--porcelain', '--untracked-files=normal', '--ignore-submodules=none'):
            return True
        # merge-base answers with its exit code alone, so ask for HEAD's commits that main does not have.
        return bool(git('rev-list', '--max-count=1', 'refs/heads/main..HEAD'))
    except (OSError, delivery_scope.CaptureError) as exc:
        warn(workspace, exc)
        return True


def moment(value):
    """A recorded epoch number or ISO text with an offset as a UTC time, else None."""
    try:
        if isinstance(value, str):
            when = datetime.fromisoformat(value.replace('Z', '+00:00'))   # Python 3.9 does not read Z
            return when.astimezone(timezone.utc) if when.utcoffset() is not None else None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value, timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def iso(when):
    return when.strftime('%Y-%m-%dT%H:%M:%SZ') if when else None


def progress(run: Path) -> list:
    try:
        lines = (run / 'progress.jsonl').read_bytes().splitlines()
    except FileNotFoundError:
        return []
    except OSError as exc:
        warn(run, exc)
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and moment(row.get('ts')):
            rows.append(row)
    return rows


def title(run: Path):
    try:
        text = (run / 'context' / 'workitem.md').read_text(encoding='utf-8')
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        warn(run, exc)
        return None
    return next((line.lstrip('# ').strip() for line in text.splitlines() if line.strip()), None)


def stop_row(rows: list, status: str) -> dict:
    """The terminal row of the present stop or finish: no role turn may have started after it."""
    for row in reversed(rows):
        if row.get('kind') in ('dispatch', 'phase'):
            break
        if row.get('kind') == 'terminal' and row.get('status') == status:
            return row
    return {}


def carries(row: dict, hold_reason: str) -> bool:
    """Does this row carry this hold reason, in the form the coordinator writes it (releases before 3.19 cut it at 120)?"""
    text = ' '.join(hold_reason.split())
    if text.startswith('implementer: '):
        text = 'implementer: (author text withheld)'
    short = text if len(text) <= 160 else f'{text[:62]} ... {text[-93:]}'
    return row.get('reason') in (short, text[:120])


def proposal(state: dict):
    """The proposal file of the present stop, when it wrote one."""
    for record in (state.get('round_limit_hold'), state.get('stop_proposal')):
        if isinstance(record, dict) and record.get('hold_reason') == state.get('hold_reason'):
            path = record.get('proposal')
            if isinstance(path, str) and os.path.isfile(path):
                return path
    return None


def stop_details(rows: list, status: str, whole):
    """(since, reason) of a run that stands at `status`, not ACTIVE; `whole()` gives the whole state. The time is None when
    no record of this stop or finish has one."""
    end = stop_row(rows, status)
    since = moment(end.get('ts'))
    if status != 'HOLD':
        return since or moment(keylog._ended_at(whole())), None
    current = str(whole().get('hold_reason') or '')
    if current and not carries(end, current):   # the row is of an older stop; this one's row was not written
        record = whole().get('round_limit_hold')
        since = (moment(record.get('time'))
                 if isinstance(record, dict) and record.get('hold_reason') == current else None)
        end = {'reason': current}
    return since, ' '.join(str(end.get('reason') or current).split()) or None


def describe(run: Path, days):
    """None for a finished run, 'old' for one that --days leaves out, else its JSON object."""
    state, complete = read_state(run)
    live = None
    if state['status'] == 'ACTIVE':
        try:
            live = held(run)
        except OSError as exc:
            warn(run, f'cannot test the run lock: {exc}')
        if live is False:
            state, complete = read_state(run)   # a coordinator may have ended between the first read and the test
            live = False if state['status'] == 'ACTIVE' else None
    status = state['status']
    if status in FINISHED:
        return None
    workspace = state['workspace']
    try:
        if not stat.S_ISDIR(os.stat(workspace).st_mode):
            return None
    except (FileNotFoundError, NotADirectoryError):
        return None
    if status == 'ACCEPTED' and not waits_for_main(workspace):
        return None
    rows = progress(run)
    last = moment(rows[-1]['ts']) if rows else None
    if days is not None and last and (datetime.now(timezone.utc) - last).total_seconds() > days * 86400:
        return 'old'

    def whole():
        nonlocal state, complete
        if not complete:
            complete = True
            try:
                state = read_full(run)
            except (OSError, ValueError) as exc:
                warn(run, exc)
        return state

    reason, action = None, None
    if status == 'ACTIVE':
        if live is False:
            since, reason, action = last, 'the coordinator ended without a result', 'resume'
        else:
            since = moment(rows[0]['ts']) if rows else moment(whole().get('started_at'))
    else:
        since, reason = stop_details(rows, status, whole)
        action = {'DONE': 'accept', 'ACCEPTED': 'merge'}.get(status)
        if not action and status == 'HOLD':
            action = proposal(whole())
        action = action or 'resume'
    phase = state.get('phase')
    return {'id': run.name, 'repo': str(project_repo(workspace) or Path(workspace)), 'title': title(run),
            'status': status, 'live': live, 'phase': phase, 'since': iso(since), 'last_activity': iso(last),
            'reason': reason, 'next': action, 'check': str(run), 'for': 'session'}


def group(row: dict) -> int:
    if row['status'] == 'ACCEPTED':
        return 1
    return 2 if row['status'] == 'ACTIVE' and row['live'] is not False else 0


def age(since) -> str:
    when = moment(since)
    if not when:
        return 'age unknown'
    minutes = max(0, int((datetime.now(timezone.utc) - when).total_seconds() // 60))
    count, unit = (minutes // 1440, 'day') if minutes >= 1440 else (
        (minutes // 60, 'hour') if minutes >= 60 else (minutes, 'minute'))
    return f"{count} {unit}{'' if count == 1 else 's'}"


def show(rows: list) -> None:
    for number, name in enumerate(GROUPS):
        members = [row for row in rows if group(row) == number]
        if not members:
            continue
        print(f'{name}:')
        for row in members:
            state = 'stopped' if row['status'] == 'ACTIVE' and row['live'] is False else row['status']
            print(f"  {age(row['since'])} · {state} {row['phase'] or ''} · {Path(row['repo']).name} · "
                  f"{row['title'] or row['id']}")
            detail = [row['reason'], row['next'] and f"next: {row['next']}", row['check']]
            print('      ' + ' · '.join(part for part in detail if part))
    if not rows:
        print('No run is waiting, stopped or in work.')


def whole_days(text: str) -> int:
    if not (text.isascii() and text.isdigit()):
        raise argparse.ArgumentTypeError(f'{text!r} is not a whole number, 0 or more')
    return int(text)


def main(argv=None) -> int:
    winplat.configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('paths', nargs='*', metavar='PATH')
    parser.add_argument('--json', action='store_true', help='one JSON object per line')
    parser.add_argument('--days', type=whole_days, metavar='N',
                        help='leave out runs without activity for N days (default 14; with --json none)')
    args = parser.parse_args(argv)
    days = 14 if args.days is None and not args.json else args.days
    rows, old = [], 0
    for run, named in discover(args.paths).items():
        try:
            if not named and not (run / 'state.json').exists():
                continue   # not a run folder
            row = describe(run, days)
        except Exception as exc:   # one bad run never stops the list
            warn(run, f'unreadable: {type(exc).__name__}: {exc}')
            continue
        if row == 'old':
            old += 1
        elif row:
            rows.append(row)
    rows.sort(key=lambda row: row['last_activity'] or row['since'] or '', reverse=True)
    if args.json:
        for row in rows:
            print(json.dumps(row))
    else:
        show(rows)
    if old:
        print(f"Left out: {old} run{'' if old == 1 else 's'} without activity for {days} days (--days N changes this).",
              file=sys.stderr if args.json else sys.stdout)
    return 0


if __name__ == '__main__':
    sys.exit(main())

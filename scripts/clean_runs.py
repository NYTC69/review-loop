#!/usr/bin/env python3
"""Slim finished paired-session runs: write each run's key log, then delete its ordinary files.

PATH is a repository, a directory of runs or one run directory; the default is the current repository. Prints the plan;
deletes only with --apply. --older-than-days N takes only runs that ended at least N x 24 hours ago. state.json and the key files stay in the run directory. Every decision comes from recorded
state, never from file system times.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]
from paired_session import coordinator, keylog, winplat  # noqa: E402
from project_paths import project_repo  # noqa: E402

FINISHED = (*keylog.ENDED, 'CLOSED')
KEPT_EVIDENCE = (*keylog.EVIDENCE_DECISIONS, 'delivery-commit.json', 'replan-delivery.json', 'successor-spec.json',
                 'successor-config.json', 'successor-claim.json', 'successor-workitem.md')


class Skip(Exception):
    pass


def current_repository() -> Path:
    found = subprocess.run(['git', 'rev-parse', '--show-toplevel'], capture_output=True, text=True, encoding='utf-8')
    if found.returncode:
        raise ValueError('the current directory is not in a Git repository; give a PATH')
    return Path(found.stdout.strip())


def _children(folder: Path) -> list:
    return sorted(child for child in folder.iterdir()
                  if child.is_dir() and not child.is_symlink() and child.name != 'keylog' and not child.name.startswith('.'))


def runs_under(path: Path) -> list:
    if not path.is_dir():
        raise ValueError(f'{path} is not a directory')
    repository = (path / '.git').exists()
    # A linked worktree keeps its runs in the main checkout; both are looked at.
    roots = dict.fromkeys((path, project_repo(path) or path) if repository else (path,))
    found = [runs for root in roots if (runs := root / '.review-loop' / 'runs').is_dir()]
    if found or repository:
        return [run for runs in found for run in _children(runs)]
    if (path / 'state.json').exists() or (path / 'internal').is_dir() or (path / 'evidence').is_dir():
        return [path]
    return _children(path)


def read_state(run_dir: Path) -> dict:
    try:
        state = json.loads((run_dir / 'state.json').read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise Skip('no readable state.json') from exc
    if not (isinstance(state, dict) and 'version' in state and isinstance(state.get('status'), str)
            and isinstance(state.get('workspace'), str) and isinstance(state.get('turns'), list)):
        raise Skip('state.json is not a paired-session state')
    return state


def lease_held(run_dir: Path) -> bool:
    """A live coordinator owns the run. Read-only: an absent lock file is not created, an existing one is not written."""
    if coordinator.detach_holder(run_dir) is not None:
        return True
    try:
        fd = os.open(run_dir / '.coordinator.lock', os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0))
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


def successor_finished(run_dir: Path) -> bool:
    """The scope-change successor of run_dir exists, names it as its parent and has ended."""
    candidates = []
    try:
        spec = json.loads((run_dir / 'evidence' / 'successor-spec.json').read_text(encoding='utf-8'))
        candidates.append(Path(spec['run_dir']))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    candidates.append(run_dir.with_name(run_dir.name + '-successor'))   # also after the repository moved
    for successor in candidates:
        try:
            state = read_state(successor)
        except Skip:
            continue
        link = state.get('supersedes') or (state.get('replan') or {}).get('entry_supersedes')
        if link and (Path(link).resolve() == run_dir or not Path(link).exists() and Path(link).name == run_dir.name):
            return state['status'] in FINISHED
    return False


def _moment(value):
    """A recorded epoch number or ISO text with an offset as a UTC time, else None."""
    try:
        if isinstance(value, str):
            moment = datetime.fromisoformat(value.replace('Z', '+00:00'))   # Python 3.9 does not read Z
            return moment.astimezone(timezone.utc) if moment.utcoffset() is not None else None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value, timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def end_time(state: dict):
    """When the work of a finished run ended. An abort can come long after the work stopped, so an aborted run counts
    from its latest role turn end when one is recorded."""
    if state['status'] == 'ABORTED':
        ends = [end for end in map(_moment, (state.get('last_end') or {}).values()) if end]
        if ends:
            return max(ends)
    return _moment(keylog._ended_at(state))


def whole_days(text: str) -> int:
    if not re.fullmatch('[0-9]+', text):
        raise argparse.ArgumentTypeError(f'{text!r} is not a whole number, 0 or more')
    return int(text)


def eligible(run_dir: Path, days=None) -> dict:
    state = read_state(run_dir)
    if state['status'] not in FINISHED:
        raise Skip(f"status {state['status']} keeps its files")
    if (run_dir / 'replan-pending.json').exists():
        raise Skip('a replan is pending')
    if state['status'] == 'ABORTED' and state.get('abort_kind') == 'scope-change' and not successor_finished(run_dir):
        raise Skip('the scope-change successor has not started or not finished')
    if days is not None:
        ended = end_time(state)
        if ended is None:
            raise Skip('no usable recorded end time, so --older-than-days cannot apply')
        if time.time() - ended.timestamp() < days * 86400:
            raise Skip(f'ended {ended.date()} (UTC), less than {days} x 24 hours ago (--older-than-days {days})')
    return state


def kept(parts: tuple) -> bool:
    """Is the regular file at these path parts, relative to the run directory, a key file?"""
    if parts[0] == 'replans':
        if len(parts) == 2:
            return True
        parts = parts[2:]
        if parts[0] == 'prior':
            parts = parts[1:]
    if len(parts) == 1:
        return not parts[0].endswith(('.tar', '.tmp'))
    if len(parts) != 2:
        return False
    if parts[0] == 'context':
        return parts[1] in ('workitem.md', 'plan.md')
    return parts[0] == 'evidence' and any(fnmatchcase(parts[1], pattern) for pattern in KEPT_EVIDENCE)


def ordinary_files(run_dir: Path, state: dict) -> tuple:
    """(files and links to delete, directories to prune when they end up empty, bytes). Links are never followed."""
    replan = state.get('replan') or {}
    # Real Git workspaces inside the run directory may hold undelivered work: left whole.
    workspaces = {Path(value).resolve() for value in (state['workspace'], replan.get('entry_workspace'),
                                                      state.get('workitem')) if value}
    files, folders, size = [], [], 0
    pending = [run_dir]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                path = Path(entry.path)
                parts = path.relative_to(run_dir).parts
                info = os.lstat(path)
                link = stat.S_ISLNK(info.st_mode) or winplat.IS_WINDOWS and winplat._reparse_or_link(info)
                if path in workspaces or len(parts) == 3 and parts[0] == 'replans' and parts[2] == 'workspace':
                    continue
                if stat.S_ISDIR(info.st_mode) and not link:
                    pending.append(path)
                    # An empty prior/evidence still records that the generation was activated (keylog.generations).
                    if not (len(parts) == 4 and parts[0] == 'replans' and parts[2:] == ('prior', 'evidence')):
                        folders.append(path)
                elif link or not kept(parts):
                    files.append(path)
                    size += info.st_size
    return files, folders, size


def delete(files: list, folders: list) -> None:
    failure = None
    for path in files:
        try:
            try:
                path.unlink()
            except PermissionError:
                if not winplat.IS_WINDOWS:
                    raise
                os.chmod(path, stat.S_IWRITE)
                path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            failure = exc
    for folder in sorted(folders, key=lambda path: len(path.parts), reverse=True):
        try: folder.rmdir()   # only an empty directory goes
        except OSError: pass
    if failure:
        raise failure


def slim(run_dir: Path, days=None) -> None:
    with keylog.preserved_times(run_dir, run_dir.parent):   # before the lease, which can create its lock file
        with coordinator.run_lease(run_dir):
            state = eligible(run_dir, days)   # again, now that nothing else can change it
            keylog.write_keylog(run_dir, state)
            files, folders, _ = ordinary_files(run_dir, state)
            delete(files, folders)


def amount(size: int) -> str:
    return f'{size / 1e6:.1f} MB'


def main(argv=None) -> int:
    winplat.configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('paths', nargs='*', metavar='PATH')
    parser.add_argument('--apply', action='store_true', help='write the key logs and delete the ordinary files')
    parser.add_argument('--older-than-days', type=whole_days, metavar='N',
                        help='only finished runs that ended at least N x 24 hours ago, by their recorded end time')
    args = parser.parse_args(argv)
    try:
        paths = [Path(path).expanduser().resolve() for path in args.paths] or [current_repository().resolve()]
        runs = list(dict.fromkeys(run for path in paths for run in runs_under(path)))
    except (OSError, ValueError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2
    total, failed = 0, 0
    for run_dir in runs:
        status, size = '-', 0
        try:
            status = read_state(run_dir)['status']
            if lease_held(run_dir):
                raise Skip('a live coordinator holds its lease')
            state = eligible(run_dir, args.older_than_days)
            files, _, size = ordinary_files(run_dir, state)
            logged = (keylog.keylog_dir(run_dir) / 'metrics.json').is_file()
            if not files and logged:
                action = 'nothing to do'
            elif args.apply:
                slim(run_dir, args.older_than_days)
                action = f'slimmed, {len(files)} files deleted'
            else:
                action = f'would write the key log and delete {len(files)} files'
        except Skip as exc:
            action, size = f'skipped: {exc}', 0
        except coordinator.RunLeaseError as exc:
            action, size = f'skipped: {exc}', 0
        except Exception as exc:   # one bad run never stops the others
            action, size, failed = f'FAILED: {type(exc).__name__}: {exc}', 0, failed + 1
        total += size
        print(f'{run_dir}  [{status}]  {action}  {amount(size)}')
    print(f"total: {len(runs)} runs, {amount(total)} {'deleted' if args.apply else 'reclaimable'}"
          + (f', {failed} failed' if failed else ''))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())

#!/usr/bin/env python3
"""Try a paired-session release on copies of saved runs before it ships.

PATH is a repository, a directory of runs or one run directory. Each run is copied into a temporary folder and the
release gets the copy; the saved run, its scratch folder, its workspace and its repository are not written.
  status  the answer must equal that of an earlier release (--old)
  abort   must end every run that has not ended
Prints how often each result came and names every run with a problem; the exit status is 1 when there is one.
"""
from __future__ import annotations

import argparse
from collections import Counter
from itertools import zip_longest
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from clean_runs import FINISHED, Skip, read_state, runs_under, winplat  # noqa: E402


def answer(release: Path, action: str, run: Path, state: dict, *flags: str) -> tuple:
    done = subprocess.run(
        [sys.executable, str(release / 'bin' / 'paired-session'), action, '--workspace', state['workspace'], '--workitem',
         state.get('workitem') or str(run / 'WORKITEM.md'), '--run-dir', str(run), *flags],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=300)
    return done.returncode, done.stdout, done.stderr


def without_programs(result: tuple, *releases: Path) -> tuple:
    """A printed command names the program of the release that printed it: no difference between two answers."""
    texts = result[1:]
    for release in releases:
        texts = [text.replace(str(release / 'bin' / 'paired-session'), 'paired-session') for text in texts]
    return result[0], *texts


def last_line(result: tuple) -> str:
    return f'exit status {result[0]}: ' + ((result[1] + result[2]).strip().splitlines() or ['no output'])[-1][:200]


def first_difference(before: tuple, now: tuple) -> str:
    was, got = ([f'exit status {code}', *out.splitlines(True), 'stderr:', *err.splitlines(True)]
                for code, out, err in (before, now))
    old, new = next(pair for pair in zip_longest(was, got, fillvalue='(nothing)') if pair[0] != pair[1])
    return f'before: {old.rstrip()[:200]} | now: {new.rstrip()[:200]}'


def rehearse_status(copy: Path, state: dict, release: Path, old: Path) -> tuple[str, str]:
    for flags in (('--brief', '60'), ()):
        before, now = (without_programs(answer(root, 'status', copy, state, *flags), old, release) for root in (old, release))
        if now[0]:   # also when both releases fail in the same way
            return 'no answer', last_line(now)
        if now != before:
            return 'another answer', first_difference(before, now)
    return 'same answer', ''


def rehearse_abort(copy: Path, state: dict, release: Path) -> tuple[str, str]:
    """`abort` deletes the recorded scratch folder and asks whether the recorded child process is alive: the copy names a
    scratch folder and a workspace of its own and no process."""
    state = {**state, 'workspace': str(copy.parent / 'gone'), 'scratch_root': str(copy.parent / 'scratch')}
    for key in ('active', 'uncertain_active'):
        if isinstance(state.get(key), dict):
            state[key] = {name: value for name, value in state[key].items() if name not in ('pid', 'job')}
    (copy / 'state.json').write_text(json.dumps(state), encoding='utf-8')
    result = answer(release, 'abort', copy, state)
    after = json.loads((copy / 'state.json').read_text(encoding='utf-8')).get('status')
    return ('ended', '') if after == 'ABORTED' and result[0] == 0 else ('not ended', last_line(result))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('status', 'abort'))
    parser.add_argument('path', nargs='+', type=Path)
    parser.add_argument('--release', required=True, type=Path, metavar='ROOT', help='checkout of the release to try')
    parser.add_argument('--old', type=Path, metavar='ROOT', help='checkout of the earlier release (status needs it)')
    args = parser.parse_args(argv)
    if (args.command == 'status') != bool(args.old):
        parser.error('--old belongs to status, which needs it')
    winplat.configure_stdio()
    seen, problems = Counter(), []
    for run in (run for path in args.path for run in runs_under(path.expanduser().resolve())):
        try:
            state = read_state(run)
        except Skip as exc:
            seen['?', f'left out: {exc}'] += 1
            continue
        if args.command == 'abort' and state['status'] in FINISHED:
            continue
        try:
            if any(winplat._reparse_or_link(path.lstat()) for path in run.rglob('*')):
                raise ValueError('it holds a link, which a copy cannot stand for')
            with tempfile.TemporaryDirectory(prefix='rehearse-run-') as folder:
                copy = Path(shutil.copytree(run, Path(folder).resolve() / 'run'))
                result, problem = (rehearse_status(copy, state, args.release.resolve(), args.old.resolve())
                                   if args.old else rehearse_abort(copy, state, args.release.resolve()))
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            result, problem = 'failed', f'{type(exc).__name__}: {exc}'
        seen[state['status'], result] += 1
        if problem:
            problems.append(f'{run}: {result}: {problem}')
    for (status, result), count in sorted(seen.items()):
        print(f'{count:5}  {status:9} {result}')
    print(*problems, sep='\n', end='\n' if problems else '')
    print(f'{sum(seen.values())} runs, {len(problems)} with a problem')
    return bool(problems)


if __name__ == '__main__':
    raise SystemExit(main())

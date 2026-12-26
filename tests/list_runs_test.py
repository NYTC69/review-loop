"""scripts/list_runs.py on made-up run folders and temporary Git repositories."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT))
import list_runs  # noqa: E402
from paired_session import coordinator, winplat  # noqa: E402

FIELDS = ['id', 'repo', 'title', 'status', 'live', 'phase', 'since', 'last_activity', 'reason', 'next', 'check', 'for']


def stamp(days=0, minutes=0):
    return (datetime.now(timezone.utc) - timedelta(days=days, minutes=minutes)).strftime('%Y-%m-%dT%H:%M:%SZ')


def git(repo, *args):
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false',
                    *args], cwd=repo, check=True, capture_output=True)


def repository(path, branch='main'):
    path.mkdir(parents=True)
    git(path, 'init', '-q')
    git(path, 'symbolic-ref', 'HEAD', f'refs/heads/{branch}')
    (path / '.gitignore').write_text('.review-loop/\n')
    git(path, 'add', '.')
    git(path, 'commit', '-qm', 'base')
    return path


def make_run(folder, status, workspace, rows=None, lock=False, indent=2, extra=None, **state):
    (folder / 'context').mkdir(parents=True)
    (folder / 'context' / 'workitem.md').write_text(f'\n# Title of {folder.name}\nbody\n', encoding='utf-8')
    body = {'version': 3, 'status': status, 'phase': 'EXEC', 'next': 'author', 'workspace': str(workspace),
            'workitem': 'w.md', **(extra or {}), 'turns': [], **state}
    (folder / 'state.json').write_text(json.dumps(body, indent=indent), encoding='utf-8')
    if rows is None:
        rows = [{'ts': stamp(minutes=90), 'kind': 'phase'}, {'ts': stamp(minutes=60), 'kind': 'terminal',
                                                             'status': status, 'reason': 'round\n limit'}]
    (folder / 'progress.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
    if lock:
        (folder / '.coordinator.lock').write_bytes(b'{}')
    return folder


@pytest.fixture
def work(tmp_path):
    folder = tmp_path / 'work'
    folder.mkdir()
    return folder


def listed(capsys, *args):
    assert list_runs.main(['--json', *map(str, args)]) == 0
    out, err = capsys.readouterr()
    return {row['id']: row for row in map(json.loads, out.splitlines())}, err


def human(capsys, *args):
    assert list_runs.main([str(arg) for arg in args]) == 0
    return capsys.readouterr().out


def snapshot(root):
    return {str(path): (path.lstat().st_mtime_ns, path.lstat().st_size) for path in [root, *root.rglob('*')]}


def test_statuses_and_workspace(tmp_path, work, capsys):
    runs = tmp_path / 'runs'
    for status in ('ACTIVE', 'HOLD', 'DONE', 'ACCEPTED', 'ABORTED', 'REPORTED', 'CLOSED'):
        make_run(runs / f'{status}-gone', status, tmp_path / 'gone')
        if status != 'ACCEPTED':
            make_run(runs / f'{status}-here', status, work)
    rows, err = listed(capsys, runs)
    assert set(rows) == {'ACTIVE-here', 'HOLD-here', 'DONE-here'} and not err
    assert rows['DONE-here']['next'] == 'accept' and rows['DONE-here']['reason'] is None
    assert rows['HOLD-here']['next'] == 'resume' and rows['HOLD-here']['reason'] == 'round limit'


def test_unreadable_is_one_line(tmp_path, work, capsys):
    runs = tmp_path / 'runs'
    make_run(runs / 'good', 'DONE', work)
    (runs / 'bad').mkdir()
    (runs / 'bad' / 'state.json').write_text('{"status": ')
    (runs / 'scratch').mkdir()
    rows, err = listed(capsys, runs, tmp_path / 'absent')
    assert set(rows) == {'good'}
    assert len(err.splitlines()) == 2 and 'bad' in err and 'absent' in err
    rows, err = listed(capsys, runs / 'scratch')   # an empty folder named itself holds no run
    assert not rows and not err


def test_one_bad_entry_keeps_the_others(tmp_path, work, capsys, monkeypatch):
    runs = tmp_path / 'runs'
    for name in ('a', 'b', 'c'):
        make_run(runs / name, 'DONE', work)
    real = Path.is_dir

    def is_dir(path, *args, **kwargs):
        if path.name == 'b':
            raise PermissionError('denied')
        return real(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'is_dir', is_dir)
    rows, err = listed(capsys, runs)
    assert set(rows) == {'a', 'c'} and len(err.splitlines()) == 1 and 'denied' in err


def test_liveness(tmp_path, work, capsys):
    runs = tmp_path / 'runs'
    make_run(runs / 'live', 'ACTIVE', work, lock=True)
    make_run(runs / 'free', 'ACTIVE', work, lock=True)
    make_run(runs / 'nolock', 'ACTIVE', work)
    fd = os.open(runs / 'live' / '.coordinator.lock', os.O_RDWR)
    try:
        winplat.lock_exclusive(fd)
        rows, _ = listed(capsys, runs)
        winplat.unlock(fd)
    finally:
        os.close(fd)
    assert rows['live']['live'] is True and rows['live']['next'] is None and rows['live']['reason'] is None
    for name in ('free', 'nolock'):
        assert rows[name]['status'] == 'ACTIVE' and rows[name]['live'] is False and rows[name]['next'] == 'resume'
        assert rows[name]['reason'] == 'the coordinator ended without a result'
    assert not (runs / 'nolock' / '.coordinator.lock').exists()
    fd = os.open(runs / 'free' / '.coordinator.lock', os.O_RDWR)
    try:
        winplat.lock_exclusive(fd)   # given back by the lister
        winplat.unlock(fd)
    finally:
        os.close(fd)


def test_unprobeable_lock(tmp_path, work, capsys, monkeypatch):
    make_run(tmp_path / 'runs' / 'a', 'ACTIVE', work, lock=True)

    def refuse(run):
        raise PermissionError('denied')
    monkeypatch.setattr(list_runs, 'held', refuse)
    rows, err = listed(capsys, tmp_path / 'runs')
    assert rows['a']['live'] is None and rows['a']['next'] is None and len(err.splitlines()) == 1


def test_status_reread_after_probe(tmp_path, work, capsys, monkeypatch):
    run = make_run(tmp_path / 'runs' / 'a', 'ACTIVE', work)

    def finishes(folder):
        state = json.loads((run / 'state.json').read_text())
        (run / 'state.json').write_text(json.dumps({**state, 'status': 'DONE'}))
        return False
    monkeypatch.setattr(list_runs, 'held', finishes)
    rows, _ = listed(capsys, tmp_path / 'runs')
    assert rows['a']['status'] == 'DONE' and rows['a']['live'] is None and rows['a']['next'] == 'accept'


def test_stop_row_and_proposal(tmp_path, work, capsys):
    runs = tmp_path / 'runs'
    file = tmp_path / 'proposal.md'
    file.write_text('choices')
    record = {'hold_reason': 'limit', 'proposal': str(file)}
    make_run(runs / 'round', 'HOLD', work, hold_reason='limit', round_limit_hold=record)
    make_run(runs / 'stop', 'HOLD', work, hold_reason='limit', stop_proposal=record)
    make_run(runs / 'stale', 'HOLD', work, hold_reason='later', round_limit_hold=record)
    make_run(runs / 'norow', 'HOLD', work, hold_reason='own\nreason', completed_at=None,
             rows=[{'ts': stamp(minutes=5), 'kind': 'terminal', 'status': 'DONE', 'reason': 'older'}])
    earlier = {'ts': stamp(minutes=50), 'kind': 'terminal', 'status': 'HOLD', 'reason': 'limit'}
    resumed = [earlier, {'ts': stamp(minutes=20), 'kind': 'dispatch'}]
    make_run(runs / 'oldhold', 'HOLD', work, hold_reason='newer stop', round_limit_hold=record,
             rows=[earlier, {'ts': stamp(minutes=20), 'kind': 'host-test'}])
    make_run(runs / 'again', 'HOLD', work, hold_reason='limit', round_limit_hold=record, rows=resumed)
    timed = {'hold_reason': 'timed', 'time': stamp(minutes=7)}
    make_run(runs / 'timed', 'HOLD', work, hold_reason='timed', round_limit_hold=timed, rows=resumed)
    long = 'cli failed: ' + 'x' * 300 + ' the cause'
    for name, written in (('long', coordinator.brief_reason(long)), ('cut', long[:120])):
        make_run(runs / name, 'HOLD', work, hold_reason=long, rows=[{**earlier, 'reason': written}])
    rows, _ = listed(capsys, runs)
    assert rows['oldhold']['reason'] == 'newer stop' and rows['oldhold']['since'] is None
    assert rows['oldhold']['next'] == 'resume'
    assert rows['again']['since'] is None and rows['again']['next'] == str(file)
    assert rows['timed']['since'] is not None and rows['timed']['since'] != rows['timed']['last_activity']
    assert rows['long']['reason'] == coordinator.brief_reason(long) and rows['cut']['reason'] == long[:120]
    assert rows['long']['since'] and rows['cut']['since']
    assert rows['round']['next'] == rows['stop']['next'] == str(file)
    assert rows['stale']['next'] == 'resume'
    assert rows['norow']['since'] is None and rows['norow']['reason'] == 'own reason'


def test_accepted_against_main(tmp_path, capsys):
    runs = tmp_path / 'runs'
    merged = repository(tmp_path / 'merged')
    dirty = repository(tmp_path / 'dirty')
    (dirty / 'new.txt').write_text('x')
    ahead = repository(tmp_path / 'ahead')
    git(ahead, 'checkout', '-qb', 'topic')
    git(ahead, 'commit', '-qm', 'more', '--allow-empty')
    other = repository(tmp_path / 'other', branch='trunk')
    (other / 'new.txt').write_text('x')
    for repo in (merged, dirty, ahead, other):
        make_run(runs / repo.name, 'ACCEPTED', repo)
    rows, err = listed(capsys, runs)
    assert set(rows) == {'dirty', 'ahead'} and not err
    assert rows['ahead']['next'] == 'merge' and rows['ahead']['repo'] == str(ahead.resolve())
    git(merged, 'config', 'status.showUntrackedFiles', 'no')
    (merged / 'new.txt').write_text('x')
    assert 'merged' in listed(capsys, runs)[0]
    (merged / 'new.txt').unlink()
    assert 'merged' not in listed(capsys, runs)[0]


def test_git_failure_keeps_run(tmp_path, work, capsys, monkeypatch):
    monkeypatch.setenv('GIT_CEILING_DIRECTORIES', str(tmp_path))
    make_run(tmp_path / 'runs' / 'a', 'ACCEPTED', work)
    rows, err = listed(capsys, tmp_path / 'runs')
    assert set(rows) == {'a'} and len(err.splitlines()) == 1


def test_crashed_run_partial_log(tmp_path, work, capsys):
    run = make_run(tmp_path / 'runs' / 'a', 'ACTIVE', work,
                   rows=[{'ts': stamp(minutes=50), 'kind': 'phase'}, {'ts': stamp(minutes=40), 'kind': 'dispatch'}])
    with (run / 'progress.jsonl').open('a') as log:
        log.write('{"ts": "20')
    rows, err = listed(capsys, tmp_path / 'runs')
    assert rows['a']['since'] == rows['a']['last_activity'] is not None and not err


def test_days(tmp_path, work, capsys):
    runs = tmp_path / 'runs'
    old = [{'ts': stamp(days=20), 'kind': 'terminal', 'status': 'DONE'}]
    make_run(runs / 'old', 'DONE', work, rows=old)
    make_run(runs / 'new', 'DONE', work)
    make_run(runs / 'unknown', 'DONE', work, rows=[])
    rows, err = listed(capsys, runs)
    assert set(rows) == {'old', 'new', 'unknown'} and not err
    rows, err = listed(capsys, '--days', 14, runs)
    assert set(rows) == {'new', 'unknown'} and 'Left out: 1 run ' in err
    out = human(capsys, runs)
    assert 'Title of old' not in out and 'Left out: 1 run without activity for 14 days' in out
    assert 'Title of old' in human(capsys, '--days', 30, runs)


def test_human_groups(tmp_path, work, capsys):
    runs = tmp_path / 'runs'
    runs.mkdir()
    assert human(capsys, runs) == 'No run is waiting, stopped or in work.\n'
    make_run(runs / 'older', 'DONE', work,
             rows=[{'ts': stamp(days=3), 'kind': 'terminal', 'status': 'DONE'}])
    make_run(runs / 'newer', 'HOLD', work)
    out = human(capsys, runs)
    assert out.startswith('Stopped or waiting for acceptance:\n')
    assert out.index('Title of newer') < out.index('Title of older') and '3 days' in out and '1 hour' in out
    assert 'In work' not in out and 'not on main' not in out and len(out.splitlines()) == 5


def test_order_is_by_last_activity(tmp_path, work, capsys):
    runs = tmp_path / 'runs'
    early_stop = [{'ts': stamp(days=3), 'kind': 'terminal', 'status': 'DONE'}, {'ts': stamp(minutes=1), 'kind': 'note'}]
    make_run(runs / 'a-busy', 'DONE', work, rows=early_stop)
    make_run(runs / 'b-quiet', 'DONE', work)
    make_run(runs / 'c-since-only', 'DONE', work, rows=[], completed_at=stamp(minutes=30))
    make_run(runs / 'd-unknown', 'DONE', work, rows=[])
    assert list(listed(capsys, runs)[0]) == ['a-busy', 'c-since-only', 'b-quiet', 'd-unknown']
    out = human(capsys, runs)
    assert out.index('Title of a-busy') < out.index('Title of b-quiet') < out.index('Title of d-unknown')


def test_paths_and_dedup(tmp_path, work, capsys):
    repo = repository(tmp_path / 'repo')
    run = make_run(repo / '.review-loop' / 'runs' / 'a', 'DONE', work)
    git(repo, 'worktree', 'add', '-q', str(tmp_path / 'linked'))
    assert list_runs.main(['--json', str(repo), str(run), str(tmp_path / 'linked')]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_default_roots(tmp_path, work, capsys, monkeypatch):
    home = tmp_path / 'home'
    checkout = repository(tmp_path / 'beside' / 'tool')
    git(checkout, 'worktree', 'add', '-q', str(tmp_path / 'elsewhere' / 'linked'))
    make_run(tmp_path / 'beside' / 'other' / '.review-loop' / 'runs' / 'sibling', 'DONE', work)
    make_run(home / 'Github' / 'repo' / '.review-loop' / 'runs' / 'github', 'DONE', work)
    make_run(home / 'paired-runs' / 'project' / 'series' / 'paired', 'DONE', work)
    (home / 'paired-runs' / 'release' / 'docs' / 'protocol').mkdir(parents=True)
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('USERPROFILE', str(home))
    monkeypatch.setattr(list_runs, 'ROOT', tmp_path / 'elsewhere' / 'linked')
    rows, err = listed(capsys)
    assert set(rows) == {'sibling', 'github', 'paired'} and not err


def test_header_forms(tmp_path, work, capsys):
    runs = tmp_path / 'runs'
    make_run(runs / 'compact', 'DONE', work, indent=None)
    make_run(runs / 'indented', 'DONE', work)
    make_run(runs / 'late', 'DONE', work, extra=None, scratch_root='x')
    state = json.loads((runs / 'late' / 'state.json').read_text())
    (runs / 'late' / 'state.json').write_text(json.dumps({'padding': 'p' * 5000, **state}))
    rows, err = listed(capsys, runs)
    assert set(rows) == {'compact', 'indented', 'late'} and not err
    assert all(row['phase'] == 'EXEC' for row in rows.values())


def test_finished_runs_are_not_parsed_whole(tmp_path, work, capsys, monkeypatch):
    runs = tmp_path / 'runs'
    big = {'turns_text': 'x' * 100_000}
    for status in ('ABORTED', 'REPORTED'):
        make_run(runs / status, status, work, **big)
    make_run(runs / 'gone', 'ACCEPTED', tmp_path / 'gone', **big)

    def whole(run):
        raise AssertionError('parsed ' + run.name)
    monkeypatch.setattr(list_runs, 'read_full', whole)
    rows, err = listed(capsys, runs)
    assert not rows and not err


def test_json_fields(tmp_path, work, capsys):
    make_run(tmp_path / 'runs' / 'a', 'HOLD', work)
    rows, _ = listed(capsys, os.path.relpath(tmp_path / 'runs'))
    row = rows['a']
    assert list(row) == FIELDS
    assert row['check'] == str((tmp_path / 'runs' / 'a').resolve()) and row['for'] == 'session'
    assert row['title'] == 'Title of a' and row['status'] == 'HOLD' and row['repo'] == str(work)
    assert row['since'] == row['last_activity'] and row['since'].endswith('Z')


def test_writes_nothing(tmp_path):
    repo = repository(tmp_path / 'repo')
    (repo / '.gitignore').touch()   # a stale index entry that a plain `git status` would rewrite
    runs = repo / '.review-loop' / 'runs'
    make_run(runs / 'active', 'ACTIVE', repo, lock=True)
    make_run(runs / 'nolock', 'ACTIVE', repo)
    make_run(runs / 'accepted', 'ACCEPTED', repo)
    make_run(runs / 'hold', 'HOLD', repo)
    before = snapshot(tmp_path)
    subprocess.run([sys.executable, str(ROOT / 'scripts' / 'list_runs.py'), '--json', str(repo)],
                   check=True, capture_output=True)
    assert snapshot(tmp_path) == before

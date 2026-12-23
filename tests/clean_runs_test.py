"""scripts/clean_runs.py on made-up run directories in temporary folders."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT))
import clean_runs  # noqa: E402
from paired_session import coordinator, keylog  # noqa: E402

OLD = 1_600_000_000
ORDINARY = ('internal/last-review.tar', 'internal/review-start/sum.py', 'internal/readonly/001/index', 'rounds/001.md',
            'context/delta.patch', 'evidence/001-plan-author.prompt.txt', 'evidence/001-plan-author.stdout.jsonl',
            'evidence/operator-verification-V001.log', 'agents/reviewer.md', 'author-tmp/scratch', 'usage.json.tmp')
KEY = ('state.json', 'progress.jsonl', 'plan.md', 'context/workitem.md', 'context/plan.md', 'evidence/acceptance.json',
       'evidence/operator-note-N001.txt', 'evidence/successor-claim.json')


def make_run(folder, status='ACCEPTED', files=ORDINARY + KEY, **state):
    for name in files:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# Title\n')
    (folder / 'state.json').write_text(json.dumps(
        {'version': 3, 'status': status, 'workspace': str(folder.parent / 'work'), 'turns': [], **state}))
    return folder


def listing(root):
    return {path.relative_to(root).as_posix() for path in root.rglob('*') if path.is_file() and not path.is_symlink()}


def tree(root):
    return {path.relative_to(root).as_posix(): (path.lstat().st_mtime_ns, path.lstat().st_size) for path in root.rglob('*')}


def run(capsys, *args):
    code = clean_runs.main([str(arg) for arg in args])
    return code, capsys.readouterr().out


@pytest.fixture
def runs(tmp_path):
    folder = tmp_path / 'repo' / '.review-loop' / 'runs'
    folder.mkdir(parents=True)
    return folder


def test_dry_run_changes_nothing(runs, capsys):
    make_run(runs / 'a')
    before = tree(runs.parent)
    code, out = run(capsys, runs)
    assert code == 0 and tree(runs.parent) == before
    assert '[ACCEPTED]' in out and f'would write the key log and delete {len(ORDINARY)} files' in out
    assert 'total: 1 runs' in out and 'reclaimable' in out


def contents(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob('*') if path.is_file()}


def test_apply(runs, capsys, monkeypatch):
    """Deletion stops partway, then apply runs again | remaining files are removed, key log content unchanged."""
    generation = ('replans/001-x/prior/state.json', 'replans/001-x/prior/plan.md',
                  'replans/001-x/prior/evidence/001-plan-author.prompt.txt')   # no decision file kept in prior/evidence
    folder = make_run(runs / 'a', files=ORDINARY + KEY + generation)
    (folder / generation[0]).write_text(json.dumps({'plan_rounds': 2, 'turns': []}))
    logged = keylog.write_keylog(folder, clean_runs.read_state(folder))
    complete = contents(logged)
    assert list(json.loads(complete['decisions.json'])['earlier_generations']) == ['001-x']
    unlink = Path.unlink

    def busy(path, *args, **kwargs):
        if path.name == '001.md':
            raise OSError('busy')
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(Path, 'unlink', busy)
        code, out = run(capsys, '--apply', runs)
    assert code == 1 and 'FAILED' in out, out
    assert (folder / 'rounds' / '001.md').exists() and not (folder / 'agents').exists()
    assert not (folder / generation[2]).exists()
    code, out = run(capsys, '--apply', runs)
    assert code == 0, out
    assert listing(folder) == {*KEY, *generation[:2], '.coordinator.lock'}
    assert not (folder / 'rounds').exists()
    assert (logged / 'evidence' / 'operator-note-N001.txt').is_file()
    assert contents(logged) == complete
    keylog.write_keylog(folder, clean_runs.read_state(folder))
    assert contents(logged) == complete


def test_failed_first_write_is_written_again(runs, capsys, monkeypatch):
    """A first key log write fails partway on a run with only key files | the next apply completes it, then nothing to do."""
    folder = make_run(runs / 'a', files=KEY)
    write, written = keylog._write, []

    def fail_after_first(path, data):
        if written:
            raise OSError('disk full')
        written.append(path.name)
        write(path, data)

    with monkeypatch.context() as patched:
        patched.setattr(keylog, '_write', fail_after_first)
        code, out = run(capsys, '--apply', runs)
    assert code == 1 and written, out
    code, out = run(capsys, '--apply', runs)
    assert code == 0 and 'nothing to do' not in out, out
    logged = keylog.keylog_dir(folder)
    for name in ('metrics.json', 'decisions.json', 'plan.md', 'workitem.md', 'progress.jsonl', 'evidence/acceptance.json',
                 'evidence/operator-note-N001.txt'):
        assert (logged / name).is_file(), name
    assert 'nothing to do' in run(capsys, '--apply', runs)[1]


def test_second_apply(runs, capsys):
    make_run(runs / 'a')
    run(capsys, '--apply', runs)
    before = tree(runs.parent)
    code, out = run(capsys, '--apply', runs)
    assert code == 0 and 'nothing to do' in out and tree(runs.parent) == before


def test_skip_reasons(runs, capsys):
    for status in ('HOLD', 'DONE', 'ACTIVE', 'NEW-STATUS'):
        make_run(runs / status, status)
    make_run(runs / 'leased')
    make_run(runs / 'pending', files=KEY + ORDINARY + ('replan-pending.json',))
    make_run(runs / 'orphan', 'ABORTED', abort_kind='scope-change')
    make_run(runs / 'parent', 'ABORTED', abort_kind='scope-change')
    make_run(runs / 'parent-successor', 'HOLD', supersedes=str(runs / 'parent'))
    for name, text in (('corrupt', '{'), ('foreign', '{"status": "ACCEPTED"}')):
        (runs / name / 'internal').mkdir(parents=True)
        (runs / name / 'state.json').write_text(text)
    (runs / 'stub' / 'internal').mkdir(parents=True)
    (runs / 'stub' / 'internal' / 'history-start.tar').write_text('x')
    before = listing(runs)
    with coordinator.run_lease(runs / 'leased'):
        code, out = run(capsys, '--apply', runs)
    lines = {Path(line.split('  [')[0]).name: line for line in out.splitlines() if '  [' in line}
    assert code == 0, out
    assert all('skipped: ' in line for line in lines.values()) and len(lines) == 12, out
    for name, reason in (('HOLD', 'status HOLD'), ('DONE', 'status DONE'), ('ACTIVE', 'status ACTIVE'),
                         ('leased', 'lease'), ('pending', 'replan is pending'), ('orphan', 'successor'),
                         ('parent', 'successor'), ('corrupt', 'no readable state.json'),
                         ('foreign', 'not a paired-session state'), ('stub', 'no readable state.json')):
        assert reason in lines[name], lines[name]
    assert listing(runs) - before <= {'leased/.coordinator.lock'}
    assert not (runs.parent / 'keylog').exists()


def test_successor_finished_slims_parent(runs, capsys):
    parent = make_run(runs / 'parent', 'ABORTED', abort_kind='scope-change')
    make_run(runs / 'parent-successor', 'ACCEPTED', supersedes=str(parent))
    code, out = run(capsys, '--apply', parent)
    assert code == 0 and 'slimmed' in out, out
    assert not (parent / 'internal').exists()


def test_times_preserved(tmp_path, capsys):
    folder = tmp_path / 'plain'   # no .review-loop: keylog/ is created next to the run, in the folder of the runs
    make_run(folder / 'a')
    for path in (folder / 'a', folder):
        os.utime(path, (OLD, OLD))
    code, out = run(capsys, '--apply', folder)
    assert code == 0 and (folder / 'keylog' / 'a' / 'metrics.json').is_file(), out
    assert [int(path.stat().st_mtime) for path in (folder / 'a', folder)] == [OLD, OLD]
    assert 'total: 1 runs' in run(capsys, folder)[1]   # keylog/ is not a run


def test_old_release_state(runs, capsys):
    folder = make_run(runs / 'old', 'CLOSED', version=1)
    (folder / 'context' / 'workitem.md').unlink()
    code, out = run(capsys, '--apply', runs)
    assert code == 0, out
    metrics = json.loads((keylog.keylog_dir(folder) / 'metrics.json').read_text())
    assert (metrics['status'], metrics['title'], metrics['state_version']) == ('CLOSED', None, 1)
    assert not (folder / 'internal').exists()


def test_keylog_failure_leaves_run(runs, capsys):
    folder = make_run(runs / 'a')
    (runs.parent / 'keylog').write_text('a file where the key log directory belongs')
    before = listing(folder)
    code, out = run(capsys, '--apply', runs)
    assert code == 1 and 'FAILED' in out, out
    assert listing(folder) - before <= {'.coordinator.lock'} and before <= listing(folder)


@pytest.mark.skipif(os.name == 'nt', reason='creating symlinks needs a privilege on Windows')
def test_symlink_and_replan_workspace_kept(runs, tmp_path, capsys):
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'precious').write_text('keep')
    folder = make_run(runs / 'a')
    (folder / 'rounds' / 'link').symlink_to(outside)
    (folder / 'evidence' / 'operator-note-N002.txt').symlink_to(outside / 'precious')
    make_run(folder, files=ORDINARY + KEY + ('replans/001-x/workspace/code.py', 'replans/001-x/workspace/.git/HEAD',
                                             'replans/001-x/workitem.md', 'replans/001-x/prior/state.json',
                                             'replans/001-x/prior/internal/last-review.tar'),
             workspace=str(folder / 'replans' / '001-x' / 'workspace'))
    code, out = run(capsys, '--apply', runs)
    assert code == 0, out
    assert (outside / 'precious').read_text() == 'keep'
    assert not (folder / 'rounds').exists()
    assert (folder / 'replans/001-x/workspace/.git/HEAD').is_file() and (folder / 'replans/001-x/workspace/code.py').is_file()
    assert (folder / 'replans/001-x/prior/state.json').is_file()
    assert not (folder / 'replans/001-x/prior/internal').exists()


@pytest.mark.parametrize('with_runs', (True, False))
def test_path_forms(tmp_path, runs, capsys, monkeypatch, with_runs):
    repo = runs.parent.parent
    subprocess.run(['git', 'init', '-q'], cwd=repo, check=True)
    (repo / 'internal').mkdir()   # common in Go projects
    if with_runs:
        make_run(runs / 'a')
        expected = 'total: 1 runs'
    else:
        runs.rmdir()
        expected = 'total: 0 runs'
    monkeypatch.chdir(repo / 'internal')
    for args in ([repo], [], [repo, repo]):
        code, out = run(capsys, *args)
        assert code == 0 and expected in out, out
    if with_runs:
        for path in (runs, runs / 'a'):
            assert expected in run(capsys, path)[1]
    assert run(capsys, tmp_path / 'missing')[0] == 2


def test_linked_worktree_finds_the_main_checkout_runs(tmp_path, runs, capsys, monkeypatch):
    repo = runs.parent.parent
    for command in (['init', '-q'], ['-c', 'user.name=t', '-c', 'user.email=t@example.test', 'commit', '-qm', 'base',
                                     '--allow-empty'], ['worktree', 'add', '-q', '--detach', str(tmp_path / 'lane')]):
        subprocess.run(['git', *command], cwd=repo, check=True)
    make_run(runs / 'a')
    monkeypatch.chdir(tmp_path / 'lane')
    for args in ([], [tmp_path / 'lane'], [tmp_path / 'lane', repo]):
        code, out = run(capsys, *args)
        assert code == 0 and 'total: 1 runs' in out, out


def test_metrics_follow_the_recorded_decisions(runs):
    gate = {'role': 'gate', 'phase': 'EXEC', 'answer': {'verdict': 'FAIL'}}
    turns = [{**gate, 'sequence': 1, 'gate_malformed': 'no evidence'}, {**gate, 'sequence': 2, 'effective_verdict': 'PASS'},
             {'role': 'author', 'phase': 'EXEC', 'sequence': 3}]
    folder = make_run(runs / 'a', turns=turns, config={'max_invocations': 25},
                      automatic_invocation_allowances={'one': 3, 'two': 2})
    logged = keylog.write_keylog(folder, clean_runs.read_state(folder))
    metrics = json.loads((logged / 'metrics.json').read_text())
    assert (metrics['gate_fails'], metrics['fix_rounds'], metrics['max_invocations']) == (0, 0, 30)
    decided = json.loads((logged / 'decisions.json').read_text())['gate_verdicts']
    assert [(row['sequence'], row['effective_verdict']) for row in decided] == [(2, 'PASS')]


def test_fix_rounds_count_only_the_charged_repair(runs):
    """Gate FAIL, an uncharged retry, one repair, later unrelated author work | exactly one fix round."""
    def turn(sequence, role, phase='EXEC', **extra):
        return {'sequence': sequence, 'role': role, 'phase': phase, 'answer': {'status': 'READY'}, **extra}

    start = [turn(1, 'author'), turn(2, 'reviewer'), turn(3, 'gate', answer={'verdict': 'FAIL'}),
             turn(4, 'author', error='rate limited'), turn(5, 'author'), turn(6, 'author'), turn(7, 'reviewer')]
    later = [turn(8, 'author'), turn(9, 'reviewer')]
    for name, state in (
            ('closed', {'turns': start + later, 'gate_fail_round': {'sequence': 3, 'closed_at': 7}}),
            ('rejected', {'turns': start + later, 'rejections': [{'delivered_sequence': 8}]}),
            ('left-the-loop', {'turns': start + [turn(8, 'finisher', 'FINISH'), turn(9, 'author'), turn(10, 'reviewer')],
                               'gate_fail_round': {'sequence': 3}})):
        folder = make_run(runs / name, **state)
        assert keylog.metrics(folder, clean_runs.read_state(folder), [], None)['fix_rounds'] == 1, name


def test_end_time_follows_the_final_status(runs):
    stamps = {'completed_at': 100.0, 'accepted_at': '2026-01-02T00:00:00+00:00',
              'scope_change_intent': {'timestamp': '2026-01-03T00:00:00+00:00'}}
    for status, expected in (('ACCEPTED', stamps['accepted_at']), ('REPORTED', '1970-01-01T00:01:40+00:00'),
                             ('ABORTED', stamps['scope_change_intent']['timestamp'])):
        folder = make_run(runs / status, status, **stamps)
        assert keylog.metrics(folder, clean_runs.read_state(folder), [], None)['ended_at'] == expected


def test_operator_abort_is_slimmed(runs, capsys):
    make_run(runs / 'ended', status='ABORTED', abort_kind='operator')
    for status in ('HOLD', 'DONE', 'ACTIVE'):
        make_run(runs / status.lower(), status=status)
    held = {status: listing(runs / status) for status in ('hold', 'done', 'active')}
    code, out = run(capsys, '--apply', runs)
    assert code == 0, out
    assert not (runs / 'ended' / 'rounds').exists() and (runs / 'ended' / 'state.json').is_file()
    assert held == {status: listing(runs / status) for status in held}

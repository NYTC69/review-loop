"""scripts/rehearse_saved_runs.py with made-up releases and run directories in temporary folders."""
import json
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import rehearse_saved_runs  # noqa: E402

# Like the real `abort`: it ends the run it is given and deletes the scratch folder the state names.
ABORT = '''
import json, pathlib, shutil, sys
run = pathlib.Path(sys.argv[sys.argv.index('--run-dir') + 1])
state = json.loads((run / 'state.json').read_text(encoding='utf-8'))
assert sys.argv[1] == 'abort' and sys.argv[sys.argv.index('--workspace') + 1] == state['workspace']
assert not pathlib.Path(state['workspace']).exists() and 'pid' not in state['active']
shutil.rmtree(state['scratch_root'], ignore_errors=True)
(run / 'state.json').write_text(json.dumps({**state, 'status': 'ABORTED'}), encoding='utf-8')
print('ABORTED')
'''


def release(folder, body):
    (folder / 'bin').mkdir(parents=True)
    (folder / 'bin' / 'paired-session').write_text(body, encoding='utf-8')
    return folder


@pytest.fixture
def saved(tmp_path):
    def make(name, status='HOLD'):
        run = tmp_path / 'repo' / '.review-loop' / 'runs' / name
        run.mkdir(parents=True)
        scratch = tmp_path / 'scratch' / name
        scratch.mkdir(parents=True)
        (scratch / 'notes.txt').write_text('kept\n', encoding='utf-8')
        (tmp_path / 'work').mkdir(exist_ok=True)
        (run / 'state.json').write_text(json.dumps({
            'version': 3, 'status': status, 'workspace': str(tmp_path / 'work'), 'turns': [], 'scratch_root': str(scratch),
            'workitem': str(run / 'WORKITEM.md'), 'active': {'sequence': 1, 'pid': os.getpid()}}, indent=2), encoding='utf-8')
        return run
    return make


def contents(root):
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob('*') if path.is_file()}


def rehearse(capsys, *args):
    code = rehearse_saved_runs.main([str(arg) for arg in args])
    return code, capsys.readouterr().out


def test_abort_gets_copies_and_leaves_the_saved_runs_and_their_scratch_folders_alone(tmp_path, saved, capsys):
    run = saved('a')
    saved('b', 'ACCEPTED')   # has ended: nothing to abort
    before = contents(tmp_path)
    new = release(tmp_path / 'new', ABORT)
    code, out = rehearse(capsys, 'abort', run.parent, '--release', new)
    after = contents(tmp_path)
    after.pop('new/bin/paired-session')
    assert code == 0 and '1 runs, 0 with a problem' in out
    assert after == before


@pytest.mark.parametrize('body, reason', [
    ("import sys\nprint('REFUSED: scope change is pending')\nsys.exit(2)\n", 'exit status 2: REFUSED: scope change is pending'),
    ('import sys\nsys.exit(3)\n', 'exit status 3: no output'),
    (ABORT + "raise KeyError('after the save')\n", "exit status 1: KeyError: 'after the save'"),
])
def test_a_run_that_abort_did_not_end_cleanly_is_named_with_the_reason(tmp_path, saved, capsys, body, reason):
    run = saved('a')
    code, out = rehearse(capsys, 'abort', run, '--release', release(tmp_path / 'new', body))
    assert code == 1 and f'{run}: not ended: {reason}' in out


def test_status_is_compared_with_the_earlier_release(tmp_path, saved, capsys):
    run = saved('a')
    show = ("import pathlib, sys\nrun = pathlib.Path(sys.argv[sys.argv.index('--run-dir') + 1])\n"
            "print((run / 'state.json').read_text(encoding='utf-8'))\n")
    old = release(tmp_path / 'old', show)
    same = release(tmp_path / 'same', show)
    more = release(tmp_path / 'more', show + "if '--brief' in sys.argv: print('Gate item F001')\n")
    compact = release(tmp_path / 'compact', show.replace("='utf-8')", "='utf-8').replace('  ', ' ')"))
    crash = release(tmp_path / 'crash', "raise KeyError('lifecycle')\n")
    assert rehearse(capsys, 'status', run, '--release', same, '--old', old)[0] == 0
    here, there = (release(tmp_path / name, show + 'print(sys.argv[0])\n') for name in ('work', 'there'))
    assert rehearse(capsys, 'status', run, '--release', here, '--old', there)[0] == 0   # also when one is the run's workspace
    code, out = rehearse(capsys, 'status', run, '--release', more, '--old', old)
    assert code == 1 and 'another answer: before: stderr: | now: Gate item F001' in out
    code, out = rehearse(capsys, 'status', run, '--release', compact, '--old', old)   # the copy keeps the saved layout
    assert code == 1 and 'another answer: before:   "version": 3, | now:  "version": 3,' in out
    code, out = rehearse(capsys, 'status', run, '--release', crash, '--old', crash)
    assert code == 1 and "no answer: exit status 1: KeyError: 'lifecycle'" in out


def test_a_folder_without_a_readable_state_is_left_out(tmp_path, saved, capsys):
    run = saved('a')
    (run / 'state.json').write_text('{', encoding='utf-8')
    code, out = rehearse(capsys, 'abort', run.parent, '--release', release(tmp_path / 'new', ABORT))
    assert code == 0 and 'left out: no readable state.json' in out


@pytest.mark.skipif(os.name == 'nt', reason='a symbolic link needs a privilege on Windows')
def test_a_run_with_a_symbolic_link_is_named_and_not_rehearsed(tmp_path, saved, capsys):
    run = saved('a')
    os.symlink(tmp_path / 'work', run / 'link')
    before = contents(tmp_path)
    code, out = rehearse(capsys, 'abort', run, '--release', release(tmp_path / 'new', ABORT))
    assert code == 1 and f'{run}: failed: ValueError: it holds a link' in out
    assert contents(tmp_path) == {**before, 'new/bin/paired-session': ABORT.encode()}

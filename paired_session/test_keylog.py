"""WI-KEYLOG: a run that ends writes its key log and drops its workspace snapshots; every other run keeps them."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import unittest
from unittest.mock import patch

from paired_session import keylog
from paired_session import test_tewithdraw as tew
from paired_session import test_worktree_lifecycle as twl

rc, DONE, ROLES = tew.rc, tew.DONE, tew.ROLES
NO_RUN = {'FAKE_REVIEW_NO_TEST_EVENT': '1'}   # holds at EXEC; a plain resume without it goes on
OFF = ('--lifecycle-mode', 'off', *ROLES)
ON = ('--lifecycle-mode', 'on', '--max-invocations', '60', *ROLES)
CLEAN = Path(__file__).resolve().parents[1] / 'scripts' / 'clean_runs.py'


class KeyLogTests(unittest.TestCase):
    host_tests = 'off'   # these pin the stop of a run without a host test run
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in twl._HELPERS})
    state, action = tew.WaiverCliTests.state, tew.WaiverCliTests.action

    def tars(self, run=None):
        return sorted(path.name for path in ((run or self.run_dir) / 'internal').glob('*.tar'))

    def log(self, run=None):
        return keylog.keylog_dir(run or self.run_dir)

    def done(self, flags=OFF, env=None):
        result = self.run_coordinator(*flags, env=env)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)

    def held(self, flags=OFF):
        result = self.run_coordinator(*flags, env=NO_RUN)
        self.assertIn('HOLD: ', result.stdout, result.stdout + result.stderr)
        self.assertEqual(self.state()['status'], 'HOLD')
        self.assertTrue(self.tars())
        self.assertFalse(self.log().exists())

    def accept(self, flags=OFF):
        result = self.run_operator_action('accept', *flags, '--reason', 'fine')
        self.assertIn('ACCEPTED', result.stdout, result.stdout + result.stderr)
        return result

    def apply(self):
        result = subprocess.run([sys.executable, str(CLEAN), '--apply', str(self.run_dir)], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def contents(self):
        return {path.relative_to(self.log()).as_posix(): path.read_bytes()
                for path in sorted(self.log().rglob('*')) if path.is_file()}

    def test_accept(self):
        self.done()
        self.assertTrue(self.tars())
        self.assertFalse(self.log().exists())
        result = self.accept()
        self.assertNotIn('WARNING: key log', result.stderr)
        self.assertEqual(self.tars(), [])
        files = self.contents()
        for name in ('metrics.json', 'decisions.json', 'workitem.md', 'plan.md', 'findings-ledger.json',
                     'review-comparison.md', 'delivery-report.md', 'progress.jsonl', 'usage.json',
                     'evidence/acceptance.json'):
            self.assertIn(name, files)
        self.assertFalse([name for name in files if name.endswith(('.tar', '.txt', '.log', '.jsonl'))
                          and name != 'progress.jsonl'])
        for name, data in files.items():
            self.assertNotIn(b'tree_snapshot', data, name)
        metrics = json.loads(files['metrics.json'])
        self.assertEqual((metrics['run_id'], metrics['status'], metrics['title'], metrics['repository']),
                         ('run', 'ACCEPTED', 'Toy', str(self.workspace.resolve())))
        self.assertTrue(metrics['started_at'] and metrics['ended_at'] and metrics['version'])
        self.assertEqual(metrics['invocations_used'], self.state()['invocations_used'])
        self.assertGreaterEqual(set(metrics['tokens_by_role']), {'author', 'reviewer', 'gate'})
        decided = json.loads(files['decisions.json'])
        self.assertEqual(decided['acceptance']['reason'], 'fine')
        self.assertEqual(decided['gate_verdicts'][-1]['verdict'], 'PASS')
        self.apply()
        self.assertFalse((self.run_dir / 'rounds').exists())
        self.assertFalse(list((self.run_dir / 'evidence').glob('*.prompt.txt')))
        for flags in (('status',), ('status', '--brief'), ('resume',)):
            after = self.action(flags[0], *OFF, *flags[1:])
            self.assertEqual(after.returncode, 0, after.stdout + after.stderr)
        self.accept()

    def test_replan_without_a_note_rewrites_the_same_log(self):
        """Replan with no decision file in prior/evidence, accept, cleanup, rewrite | byte-identical key log."""
        self.held(ON)
        planned = self.action('note', *ON, '--replan', '--text', 'Also accept an empty list.', '--include-path', 'sum_ints.py')
        self.assertEqual(planned.returncode, 0, planned.stdout + planned.stderr)
        resumed = self.action('resume', *ON)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        self.accept(ON)
        before = self.contents()
        metrics = json.loads(before['metrics.json'])
        self.assertEqual(len(json.loads(before['decisions.json'])['earlier_generations']), 1)
        self.apply()
        keylog.write_keylog(self.run_dir, self.state())
        self.assertEqual(self.contents(), before)
        self.assertEqual(json.loads(self.contents()['metrics.json']), metrics)

    def test_operator_note_text_kept(self):
        def note(*extra):
            result = self.action('note', *ON, *extra)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        first, second = 'Keep the helper name short.', 'Name the helper clearly.'
        self.held(ON)
        note('--text', first)
        note('--replan', '--text', 'Also accept an empty list.', '--include-path', 'sum_ints.py')
        held = self.action('resume', *ON, env=NO_RUN)
        self.assertEqual(self.state()['status'], 'HOLD', held.stdout + held.stderr)
        note('--text', second)
        resumed = self.action('resume', *ON)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        self.accept(ON)
        [generation] = [path for path in (self.run_dir / 'replans').iterdir() if (path / 'prior').is_dir()]

        def check():
            kept = self.log() / 'replans' / generation.name
            self.assertEqual((kept / 'evidence/operator-note-N001.txt').read_text(), first)
            self.assertEqual((self.log() / 'evidence/operator-note-N001.txt').read_text(), second)
            self.assertIn('Also accept an empty list.', (kept / 'workitem.md').read_text())
            decided = json.loads((self.log() / 'decisions.json').read_text())
            self.assertEqual(decided['earlier_generations'][generation.name]['operator_notes'][0]['id'], 'N001')

        check()
        self.assertFalse(list(self.run_dir.glob('replans/*/prior/internal/*.tar')))
        self.apply()
        check()
        self.assertEqual((generation / 'prior/evidence/operator-note-N001.txt').read_text(), first)
        self.assertEqual((self.run_dir / 'evidence/operator-note-N001.txt').read_text(), second)
        self.accept(ON)

    def test_operator_decision_files_copied(self):
        self.done()
        evidence = self.run_dir / 'evidence'
        (evidence / 'fresh-decision-N001-abc.txt').write_text('restated')
        (evidence / 'rejection-R001.json').write_text(json.dumps({'text': 'redo', 'intent': {'tree_snapshot': [['a', 'b']]}}))
        (evidence / 'operator-ruling-O001.json').write_text('{"reason": "keep"}')
        (evidence / 'operator-verification-V001.json').write_text('{"note": "ran it"}')
        (evidence / 'operator-verification-V001.log').write_text('raw output')
        self.accept()
        kept = self.log() / 'evidence'
        self.assertEqual((kept / 'fresh-decision-N001-abc.txt').read_text(), 'restated')
        self.assertEqual(json.loads((kept / 'rejection-R001.json').read_text()), {'text': 'redo', 'intent': {}})
        self.assertTrue((kept / 'operator-ruling-O001.json').is_file())
        self.assertTrue((kept / 'operator-verification-V001.json').is_file())
        self.assertFalse((kept / 'operator-verification-V001.log').exists())

    def test_reported(self):
        (self.workspace / 'tracked.txt').write_text('base\nreview this change\n')
        result = self.run_coordinator('--lifecycle-mode', 'on', '--review-only', '--review-report')
        self.assertEqual(self.state()['status'], 'REPORTED', result.stdout + result.stderr)
        self.assertEqual(self.tars(), [])
        self.assertEqual(json.loads((self.log() / 'metrics.json').read_text())['status'], 'REPORTED')
        self.assertTrue((self.log() / 'review-report.md').is_file())
        self.apply()
        self.assertTrue((self.run_dir / 'review-report.md').is_file())

    def test_operator_abort_ends_the_run(self):
        self.held()
        aborted = self.action('abort', *OFF)
        self.assertEqual(aborted.returncode, 0, aborted.stdout + aborted.stderr)
        self.assertEqual(self.state()['status'], 'ABORTED')
        self.assertEqual(self.tars(), [])
        self.assertTrue((self.log() / 'metrics.json').is_file())

    def test_hold_keeps_snapshots_and_resumes(self):
        self.held()
        resumed = self.action('resume', *OFF)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)

    def test_done_keeps_snapshots(self):
        self.done()
        self.assertTrue(self.tars())
        self.assertFalse(self.log().exists())

    def scope_change_then_start(self, *flags):
        self.held((*OFF, *flags))
        parent = self.run_dir
        changed = self.action('note', *OFF, '--scope-change', '--text', 'Also reject floats.')
        self.assertEqual(changed.returncode, 0, changed.stdout + changed.stderr)
        self.assertNotIn('WARNING: key log', changed.stderr)
        self.assertEqual(self.state()['status'], 'ABORTED')
        self.assertEqual(self.tars(), [])
        decided = json.loads((self.log() / 'decisions.json').read_text())
        self.assertEqual(decided['scope_change_intent']['text'], 'Also reject floats.')
        start = shlex.split(next(line for line in changed.stdout.splitlines() if line.startswith('Start: '))[7:])
        started = subprocess.run([*start, '--skip-probe'], cwd=self.root, text=True, capture_output=True)
        successor = parent.with_name(parent.name + '-successor')
        state = json.loads((successor / 'state.json').read_text())
        self.assertTrue(state['turns'], started.stdout + started.stderr)
        return state, started

    @unittest.skipIf(os.name == 'nt', 'the printed Start command runs the POSIX launcher')
    def test_scope_change_successor_starts(self):
        with self.subTest('delivery run'):
            self.scope_change_then_start()
        with self.subTest('review-only run, whose snapshot the successor reads'):
            rc.subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
            (self.workspace / 'tracked.txt').write_text('base\nreview this change\n')
            self.run_dir = self.root / 'reviewed'
            state, started = self.scope_change_then_start('--review-only')
            self.assertTrue(Path(state['review_only']['history_mirror']).is_file(), started.stdout + started.stderr)

    def test_scope_change_from_done_ends_at_the_change(self):
        """DONE, then reject --scope-change | the end time is the scope change, not the DONE time."""
        self.done()
        state = self.state()
        state['completed_at'] = 1_600_000_000.0
        (self.run_dir / 'state.json').write_text(json.dumps(state))
        changed = self.action('reject', *OFF, '--scope-change', '--text', 'Also reject floats.')
        self.assertEqual(changed.returncode, 0, changed.stdout + changed.stderr)
        self.assertEqual(self.state()['status'], 'ABORTED')
        metrics = json.loads((self.log() / 'metrics.json').read_text())
        self.assertEqual(metrics['ended_at'], self.state()['scope_change_intent']['timestamp'])

    def test_gate_repair_counts_one_fix_round(self):
        """A real gate FAIL and its repair | one gate fail, one fix round."""
        env = {'FAKE_GATE_BLOCK_ONCE': str(self.root / 'gate-blocked-once')}
        self.done(env=env)
        self.accept()
        metrics = json.loads((self.log() / 'metrics.json').read_text())
        self.assertEqual((metrics['gate_fails'], metrics['fix_rounds']), (1, 1))

    def test_keylog_write_failure(self):
        self.done()
        kept = self.tars()
        (self.root / 'keylog').write_text('a file where the key log directory belongs')
        result = self.accept()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr.count('WARNING: key log not written, nothing deleted'), 1, result.stderr)
        self.assertEqual(self.state()['status'], 'ACCEPTED')
        self.assertEqual(self.tars(), kept)

    def test_delete_failure_warns_once(self):
        self.done()
        issued = self.action('accept', *OFF, '--intent-only')
        command = self.command(*OFF, '--expect', json.loads(issued.stdout)['digest'], '--skip-probe')
        command[2] = 'accept'
        unlink = Path.unlink

        def busy(path, *args, **kwargs):
            if path.suffix == '.tar':
                raise PermissionError('busy')
            return unlink(path, *args, **kwargs)

        out, err = io.StringIO(), io.StringIO()
        with patch.object(Path, 'unlink', busy), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rc.main(command[2:])
        self.assertEqual((code, self.state()['status']), (0, 'ACCEPTED'), out.getvalue() + err.getvalue())
        self.assertEqual(err.getvalue().count('WARNING: key log written, a workspace snapshot was not deleted'), 1)
        self.assertTrue(self.tars())

    def test_rewrite_same_content(self):
        self.done()
        self.accept()
        before = self.contents()
        keylog.write_keylog(self.run_dir, self.state())
        self.assertEqual(self.contents(), before)

    def test_location_and_untracked(self):
        (self.workspace / '.gitignore').write_text('.review-loop/runs/\n')
        rc.subprocess.run(['git', 'commit', '-qam', 'ignore runs only'], cwd=self.workspace, check=True)
        inside = self.workspace / '.review-loop' / 'runs' / 'id'
        inside.mkdir(parents=True)
        keylog.write_keylog(inside, {'status': 'ACCEPTED'})
        self.assertTrue((self.workspace / '.review-loop' / 'keylog' / 'id' / 'metrics.json').is_file())
        status = rc.subprocess.run(['git', 'status', '--porcelain', '--untracked-files=all'], cwd=self.workspace,
                                   text=True, capture_output=True, check=True)
        self.assertEqual(status.stdout, '')
        self.assertEqual(keylog.keylog_dir(self.root / 'elsewhere' / 'id'), self.root / 'elsewhere' / 'keylog' / 'id')


if __name__ == '__main__':
    unittest.main()

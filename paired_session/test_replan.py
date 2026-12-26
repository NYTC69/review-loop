"""Parked delivery runs bind a fresh plan and scoped workspace before accepting."""
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from paired_session import replan
from paired_session import test_wi_docsfix as docs

rc = docs.rc


class ReplanTests(unittest.TestCase):
    locals().update({name: getattr(docs.DocsOperatorEditTests, name)
                     for name in (*docs.twl._HELPERS, 'setUp', 'state', 'coordinator_for')})

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.workspace, check=True, capture_output=True).stdout

    def move(self):
        (self.workspace / 'baseline.txt').write_text('new HEAD\n')
        self.git('add', 'baseline.txt')
        self.git('commit', '-qm', 'new baseline')

    def note(self, *extra):
        cmd = self.command(*docs.ON, '--replan', '--text', 'Also accept an empty list.', *extra)
        cmd[2] = 'note'
        return subprocess.run(cmd, cwd=self.root, text=True, capture_output=True)

    def test_changed_scope_requires_a_new_plan_review_in_the_same_run(self):
        co = self.coordinator_for()
        co.state['phase'] = 'EXEC'
        co.record_findings('persistent-reviewer', 'EXEC', 1, [{'severity': 'MAJOR', 'file': 'sum_ints.py',
                           'category': 'correctness', 'summary': 'empty input returns the wrong result',
                           'failure_scenario': 'empty list gives the wrong type'}])
        co.state['sequence'] = 1
        co.state['exec_history_reword'] = {'sequence': 1, 'round': 5, 'status': 'requested'}
        co.hold('operator pause')
        old = self.state()
        response = self.note()
        self.assertEqual(response.returncode, 0, response.stdout + response.stderr)
        new = self.state()
        self.assertEqual((new['phase'], new['next'], new['item_uuid']), ('PLAN', 'author', old['item_uuid']))
        self.assertEqual(json.loads((Path(new['replan']['archive']) / 'state.json').read_text()), old)
        self.assertIn('Also accept an empty list.', (self.run_dir / 'context/workitem.md').read_text())
        self.assertIsNone(new['approved_snapshot'])
        self.assertNotIn('exec_history_reword', new)
        self.assertEqual([row['id'] for row in new['replan_pending_findings']], ['F001'])
        result = self.run_operator_action('resume', *docs.ON)
        self.assertIn(docs.DONE, result.stdout, result.stdout + result.stderr)
        self.assertEqual(self.state()['finding_ledger'][0]['status'], 'fixed')
        turns = self.state()['turns']
        self.assertEqual([(r['phase'], r['role']) for r in turns[:2]], [('PLAN', 'author'), ('PLAN', 'reviewer')])

    def test_same_head_dirty_path_is_retained_and_operator_edits_refuse_delivery(self):
        co = self.coordinator_for()
        co.hold('parked')
        (self.workspace / 'keep.txt').write_text('mine\n')
        result = self.note()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        binding = self.state()['replan']['scope']
        self.assertIn('keep.txt', binding['excluded'])
        private = Path(binding['private'])
        (private / 'keep.txt').write_text('collision')
        with self.assertRaisesRegex(ValueError, 'retained by the operator'):
            replan.check_source(binding, rc.git_snapshot)
        (private / 'keep.txt').unlink()
        (private / 'new.txt').write_text('candidate')
        (self.workspace / 'new.txt').write_text('later owner change')
        with self.assertRaisesRegex(ValueError, 'operator file changed'):
            replan.check_source(binding, rc.git_snapshot)
        self.assertEqual((self.workspace / 'keep.txt').read_text(), 'mine\n')

    def test_selected_file_import_preserves_raw_bytes_and_executable_mode(self):
        co = self.coordinator_for()
        co.hold('parked')
        self.move()
        chosen = self.workspace / 'chosen.txt'
        chosen.write_bytes(b'hello\r\n')
        chosen.chmod(0o755)
        result = self.note('--include-path', chosen.name)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        imported = Path(self.state()['workspace']) / chosen.name
        self.assertEqual(imported.read_bytes(), chosen.read_bytes())
        if rc.os.name != 'nt':
            self.assertTrue(imported.stat().st_mode & 0o100)

    def test_directory_replacement_preserves_an_unlisted_index_only_child(self):
        co = self.coordinator_for()
        co.hold('parked')
        self.move()
        child = self.workspace / 'dir/keep.txt'
        child.parent.mkdir()
        child.write_text('staged change')
        self.git('add', 'dir/keep.txt')
        child.unlink()
        self.assertEqual(self.note().returncode, 0)
        binding = self.state()['replan']['scope']
        private = Path(binding['private'])
        (private / 'dir').write_text('replacement')
        with self.assertRaisesRegex(ValueError, 'retained by the operator'):
            replan.deliver(binding, {}, co.evidence, rc.git_snapshot, rc.atomic_json)
        self.assertEqual(self.git('show', ':dir/keep.txt'), b'staged change')
        (private / 'dir').unlink()
        later = self.workspace / 'later/also.txt'
        later.parent.mkdir()
        later.write_text('new staging')
        self.git('add', 'later/also.txt')
        later.unlink()
        (private / 'later').write_text('replacement')
        with self.assertRaisesRegex(ValueError, 'retained by the operator'):
            replan.check_source(binding, rc.git_snapshot)
        self.assertEqual(self.git('show', ':later/also.txt'), b'new staging')

    def test_interrupted_generation_switch_replays_without_losing_the_prior_plan(self):
        co = self.coordinator_for()
        co.hold('parked')
        (co.run_dir / 'plan.md').write_text('prior plan')
        # Stop after one directory has moved to the archive, with the activation journal durable.
        def interrupt(run_dir, generation, old, new, write):
            (run_dir / 'context').rename(generation / 'prior/context')
            raise OSError('interrupted')
        with mock.patch.object(replan, 'activate', side_effect=interrupt), self.assertRaisesRegex(OSError, 'interrupted'):
            co.replan('Also accept an empty list.', [])
        result = self.note()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        active = self.state()
        archived = Path(active['replan']['archive'])
        self.assertEqual((archived / 'plan.md').read_text(), 'prior plan')
        self.assertTrue((archived / 'context/workitem.md').is_file())
        self.assertFalse((co.run_dir / 'replan-pending.json').exists())
        self.assertEqual((active['phase'], active['next']), ('PLAN', 'author'))

    def test_directory_name_does_not_import_unlisted_children(self):
        co = self.coordinator_for()
        co.hold('parked')
        self.move()
        old_file = self.workspace / 'baseline.txt'
        old_file.unlink()
        old_file.mkdir()
        (old_file / 'retained.txt').write_text('not selected')
        result = self.note('--include-path', 'baseline.txt')
        self.assertIn('individual file', result.stdout)
        self.assertEqual(self.state()['status'], 'HOLD')
        self.assertEqual((old_file / 'retained.txt').read_text(), 'not selected')

    def test_interrupted_publication_replays_only_files_still_at_the_initial_value(self):
        co = self.coordinator_for()
        co.hold('parked')
        self.move()
        result = self.note()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        binding = self.state()['replan']['scope']
        private = Path(binding['private'])
        for name in ('one.txt', 'two.txt'):
            (private / name).write_text(name)
        def interrupt(path, data):
            rc.atomic_json(path, data)
            (self.workspace / 'one.txt').write_text('one.txt')
            raise RuntimeError('interrupted')
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            replan.deliver(binding, {}, co.evidence, rc.git_snapshot, interrupt)
        replan.deliver(binding, {}, co.evidence, rc.git_snapshot, rc.atomic_json)
        self.assertEqual((self.workspace / 'two.txt').read_text(), 'two.txt')

    def test_scoped_commit_leaves_an_unrelated_staged_change_in_the_index(self):
        cmd = self.command(*docs.ON, '--auto-commit', 'true')
        co = rc.Coordinator(rc.parser().parse_args(cmd[2:]))
        co.hold('parked')
        self.move()
        retained = self.workspace / 'private.txt'
        retained.write_text('staged only here\n')
        self.git('add', retained.name)
        included = self.workspace / 'mine.txt'
        included.write_text('selected\n')
        removed = self.workspace / 'baseline.txt'
        removed.unlink()
        result = self.note('--include-path', included.name, '--include-path', removed.name)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        done = self.run_operator_action('resume', *docs.ON, '--auto-commit', 'true')
        self.assertIn(docs.DONE, done.stdout, done.stdout + done.stderr)
        accept = self.coordinator_for('accept')
        accept.args.expect = accept.operator_intent('accept', None, None)['digest']
        publish = replan.deliver
        def interrupt(*args):
            publish(*args)
            raise RuntimeError('simulated interruption after publication')
        with mock.patch.object(replan, 'deliver', side_effect=interrupt):
            with self.assertRaisesRegex(RuntimeError, 'simulated interruption'):
                accept.accept()
        retry = self.coordinator_for('accept')
        retry.args.expect = accept.args.expect
        self.assertEqual(retry.accept(), 'ACCEPTED')
        self.assertFalse(removed.exists())
        self.assertEqual(self.git('show', 'HEAD:mine.txt'), b'selected\n')
        self.assertEqual(self.git('diff', '--cached', '--name-only'), b'private.txt\n')

    def test_dirty_moved_base_keeps_unlisted_work_and_index_through_accept(self):
        co = self.coordinator_for()
        co.hold('parked')
        self.move()
        chosen = self.workspace / 'selected.txt'
        chosen.write_text('include me\n')
        saved = self.workspace / 'private.txt'
        saved.write_text('staged\n')
        self.git('add', 'private.txt')
        saved.write_text('working\n')
        before = self.git('ls-files', '-s', '--', 'private.txt')
        ordinary = self.run_operator_action('resume', *docs.ON)
        self.assertIn(rc.saved_command(self.run_dir.resolve(), 'note', '--replan', '--text', '<requirements>'), ordinary.stdout)
        self.assertEqual(self.state()['sequence'], 0)
        result = self.note('--include-path', 'selected.txt')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = self.state()
        private = Path(state['workspace'])
        self.assertEqual((private / chosen.name).read_bytes(), chosen.read_bytes())
        self.assertFalse((private / saved.name).exists())
        self.assertEqual(state['base_commit'], self.git('rev-parse', 'HEAD').decode().strip())
        done = self.run_operator_action('resume', *docs.ON)
        self.assertIn(docs.DONE, done.stdout, done.stdout + done.stderr)
        # Publish an uncommitted backlog alongside the accepted change and replay a crash before ACCEPTED is saved.
        accept = self.coordinator_for('accept')
        accept.state.setdefault('backlog', []).append({'id': 'F100', 'source': 'docs-reviewer', 'phase': 'DOCS',
            'severity': 'MINOR', 'sequence': 10, 'file': 'guide.md', 'summary': 'add an example', 'failure_scenario': '', 'priority': 'P1'})
        accept.save()
        accept.args.expect = accept.operator_intent('accept', None, None)['digest']
        publish = replan.deliver
        def interrupt(*args):
            publish(*args)
            raise RuntimeError('interrupted')
        with mock.patch.object(replan, 'deliver', side_effect=interrupt), self.assertRaisesRegex(RuntimeError, 'interrupted'):
            accept.accept()
        retry = self.coordinator_for('accept')
        retry.args.expect = accept.args.expect
        self.assertEqual(retry.accept(), 'ACCEPTED')
        self.assertEqual((self.workspace / 'BACKLOG.md').read_text().count('add an example'), 1)
        self.assertTrue((self.workspace / 'sum_ints.py').is_file())
        self.assertEqual(self.git('ls-files', '-s', '--', 'private.txt'), before)
        self.assertEqual(saved.read_text(), 'working\n')
        self.assertNotIn(saved.name, self.state()['acceptance']['delivered_paths'])

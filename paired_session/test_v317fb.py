"""V317-FB operator recoveries, driven through fake provider CLIs."""
import json
import os
import unittest
from unittest.mock import patch

from paired_session import test_worktree_lifecycle as twl

rc = twl.rc
ON = ('--lifecycle-mode', 'on', '--max-invocations', '80')
OFF = ('--lifecycle-mode', 'off', '--shadow', 'off')
RESTORE = ('work-item reviewer allowlist changed; restore the reviewer-commands block of the work item and resume, '
           'or abort and start a new run')
RECORDED = "NOTE: the work item's reviewer commands changed; the run uses the new block"


class OperatorRecoveryTests(unittest.TestCase):
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name) for name in twl._HELPERS})

    def state(self):
        return json.loads((self.run_dir / 'state.json').read_text())

    def git(self, *args):
        return rc.subprocess.check_output(['git', *args], cwd=self.workspace, text=True).strip()

    def done(self, *flags):
        result = self.run_coordinator(*flags)
        self.assertIn(twl.DONE, result.stdout, result.stdout + result.stderr)

    def test_filemode_and_autocrlf_refusal_and_retry(self):
        for key, value, hint in (
                ('core.fileMode', 'false', 'set it to true and accept again, or abort and commit the tree yourself (auto_commit is frozen at run start)'),
                ('core.autocrlf', 'input', 'unset it (or set it to false in this repository) and accept again')):
            with self.subTest(key=key), patch.dict('os.environ', {
                    'GIT_CONFIG_GLOBAL': str(self.test_home / '.gitconfig')}):
                self.run_dir = self.root / key
                # Use the global autocrlf case: a repository override must also recover it.
                if key == 'core.autocrlf':
                    (self.test_home / '.gitconfig').write_text('[core]\n\tautocrlf = input\n')
                else:
                    self.git('config', key, value)
                self.assertEqual(self.git('config', '--get', key), value)
                self.done(*ON, '--auto-commit', 'true')
                for extra in ((), ('--auto-commit', 'false')):
                    refused = self.run_operator_action('accept', *extra)
                    self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                    self.assertIn(hint, refused.stdout)
                    self.assertTrue(self.state()['config']['auto_commit'])
                self.git('config', key, 'true' if key == 'core.fileMode' else 'false')
                accepted = self.run_operator_action('accept')
                self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
                self.assertIsNotNone(self.state()['acceptance']['delivery']['commit'])
                if key == 'core.autocrlf':
                    (self.test_home / '.gitconfig').unlink()
                    self.git('config', '--unset', key)

    def test_sparse_refusal_and_new_run_without_commit(self):
        self.git('update-index', '--skip-worktree', 'tracked.txt')
        self.done(*ON, '--auto-commit', 'true')
        refused = self.run_operator_action('accept', '--auto-commit', 'false')
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn('abort and commit the tree yourself, or start a new run with auto_commit false (the value is frozen at run start)', refused.stdout)
        aborted = self.run_operator_action('abort', *ON)
        self.assertIn('aborted by operator', aborted.stdout)
        self.run_dir = self.root / 'sparse-new'
        self.done(*ON, '--auto-commit', 'false')
        accepted = self.run_operator_action('accept')
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        self.assertIsNone(self.state()['acceptance']['delivery']['commit'])

    def test_real_submodule_start_refusal_and_stop_after_gate_recovery(self):
        source = self.root / 'submodule-source'
        source.mkdir()
        for args in (('init', '-q'), ('config', 'user.email', 'fake@example.test'),
                     ('config', 'user.name', 'Fake')):
            rc.subprocess.run(['git', *args], cwd=source, check=True)
        (source / 'lib.txt').write_text('local submodule fixture\n')
        rc.subprocess.run(['git', 'add', 'lib.txt'], cwd=source, check=True)
        rc.subprocess.run(['git', 'commit', '-qm', 'submodule base'], cwd=source, check=True)
        self.git('-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', '--', str(source), 'vendor/lib')
        self.git('commit', '-qm', 'real submodule')
        for value in ('true', 'false'):
            self.run_dir = self.root / ('submodule-' + value)
            refused = self.run_coordinator(*ON, '--auto-commit', value)
            self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
            self.assertIn('submodules/gitlinks are unsupported by this manifest version', refused.stdout)
            self.assertIn('use --lifecycle-mode off (stop-after-gate) for this repository', refused.stdout)
            self.assertIn('a review-pr report run needs lifecycle on and cannot review it', refused.stdout)
        self.run_dir = self.root / 'submodule-off'
        self.done(*OFF)
        self.assertEqual(self.state()['config']['lifecycle_mode'], 'off')
        (self.workspace / 'sum_ints.py').write_text('def sum_ints(values):\n    return sum(values)\n')
        self.run_dir = self.root / 'submodule-review-only-off'
        self.done(*OFF, '--review-only')
        self.run_dir = self.root / 'submodule-report-on'
        report = ('--review-only', '--review-report', '--auto-commit', 'false')
        refused = self.run_coordinator(*ON, *report)
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn('worktree lifecycle cannot capture its delivery baseline', refused.stdout)
        self.assertIn('a review-pr report run needs lifecycle on and cannot review it', refused.stdout)
        self.run_dir = self.root / 'submodule-report-off'
        held = self.run_coordinator(*OFF, *report)
        self.assertEqual(held.returncode, 2, held.stdout + held.stderr)
        self.assertIn('report POLISH-Q requires --lifecycle-mode on; start a new run', held.stdout)
        self.assertTrue(self.state()['config']['review_report'])
        self.assertEqual(self.state()['status'], 'HOLD')

    def test_review_only_default_accept_reports_only_the_skip_reason(self):
        for key, value, reason in (
                ('core.autocrlf', 'input', 'auto_commit refuses core.autocrlf'),
                ('core.fileMode', 'false', 'auto_commit refuses core.fileMode false')):
            with self.subTest(key=key):
                self.run_dir = self.root / ('review-default-' + key)
                self.git('config', key, value)
                (self.workspace / 'sum_ints.py').write_text('def sum_ints(values):\n    return sum(values)\n')
                self.done(*ON, '--review-only')
                self.assertEqual(self.state()['config']['auto_commit_source'], 'review-only-default')
                accepted = self.run_operator_action('accept')
                self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
                self.assertEqual(self.state()['status'], 'ACCEPTED')
                self.assertEqual(self.state()['acceptance']['delivery']['commit_skipped'], reason)
                [line] = [line for line in accepted.stdout.splitlines() if line.startswith('UNCOMMITTED:')]
                self.assertIn('UNCOMMITTED: no commit was made (auto_commit skipped: ' + reason + '); commit these yourself:', line)
                report = (self.run_dir / 'delivery-report.md').read_text()
                self.assertIn('auto_commit 已跳过（' + reason + '）', report)
                for text in (line, report):
                    for hint in ('accept again', 'unset it', 'set it to true', 'start a new run', 'abort and commit', 'auto_commit is frozen'):
                        self.assertNotIn(hint, text)
                self.git('config', key, 'true') if key == 'core.fileMode' else self.git('config', '--unset', key)

    def test_allowlist_restore_on_the_lifecycle_route(self):   # lifecycle on keeps its rule; the text no longer names a probe
        original = self.workitem.read_text()
        started = self.run_coordinator(*ON, '--stop-after-plan')
        self.assertIn('HOLD', started.stdout, started.stdout + started.stderr)
        self.workitem.write_text(original + '\n```reviewer-commands\npython3 -m unittest\n```\n')
        held = self.run_operator_action('resume', *ON)
        self.assertIn(RESTORE, held.stdout)
        self.assertNotIn('permission-probe', held.stdout)
        # The invocation-time check carries the same recovery text, without widening the frozen list.
        command = self.command(*ON); command[2] = 'accept'
        co = rc.Coordinator(rc.parser().parse_args(command[2:]))
        with self.assertRaisesRegex(RuntimeError, 'restore the reviewer-commands block'):
            co.reviewer_commands()
        self.workitem.write_text(original)
        resumed = self.run_operator_action('resume', *ON)
        self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)

    def test_all_codex_roles_still_require_claude_binding(self):
        for mode in (ON, OFF):
            with self.subTest(mode=mode):
                self.run_dir = self.root / ('binding-' + mode[1])
                command = self.command(*mode, '--reviewer-vendor', 'codex', '--claude-bin', str(self.root / 'missing-claude'))
                held = rc.subprocess.run(command, cwd=self.root, text=True,
                                         stdout=rc.subprocess.PIPE, stderr=rc.subprocess.PIPE)
                self.assertEqual(held.returncode, 2, held.stdout + held.stderr)
                self.assertIn('configured claude_bin is missing or inside an author-writable root', held.stdout)
                self.assertEqual(self.state()['turns'], [])

    @staticmethod
    def denied_names(manifest):   # the secret env-var names the frozen Claude sandbox denies
        names = set()
        for flags in manifest['role_flags'].values():
            settings = flags.get('sandbox') if flags.get('vendor') == 'claude' else flags.get('claude_bash_sandbox')
            if settings:
                names.update(entry['name'] for entry in settings['sandbox']['credentials']['envVars'])
        return names

    def test_credential_env_names_change_is_rebound_with_a_note(self):
        # WI-V3183 C (AC9): only the denied env-var names drifted; resume rebinds to the names present now and continues
        added, removed = 'V3110_ADDED_TOKEN', 'V3110_REMOVED_TOKEN'
        value = 'v3110-private-value-never-print'
        for case in ('removed', 'added'):
            with self.subTest(case=case), patch.dict(os.environ, {removed: value} if case == 'removed' else {}):
                self.run_dir = self.root / ('env-' + case)
                os.environ.pop(added, None)
                started = self.run_coordinator(*ON, '--stop-after-plan')
                self.assertIn('HOLD', started.stdout, started.stdout + started.stderr)
                frozen = self.denied_names(self.state()['role_dispatch_manifest'])
                if case == 'removed':
                    self.assertIn(removed, frozen)
                    del os.environ[removed]
                    expected, note = frozen - {removed}, '(removed: ' + removed + ')'
                else:
                    self.assertNotIn(added, frozen)
                    os.environ[added] = value
                    expected, note = frozen | {added}, 'added: ' + added + '; removed: none'
                resumed = self.run_operator_action('resume', *ON)
                if case == 'added':   # Sol R2: an added name keeps the restore HOLD (no Claude Bash sandbox on native Windows)
                    self.assertIn('credential env-var names ' + note + '; restore the environment (unset ' + added + ')',
                                  resumed.stdout, resumed.stdout + resumed.stderr)
                    self.assertNotIn('NOTE: denied credential', resumed.stdout)
                    self.assertEqual(self.denied_names(self.state()['role_dispatch_manifest']), frozen)
                    self.assertNotIn(value, resumed.stdout)
                    os.environ.pop(added, None)
                    continue
                self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
                notes = [line for line in resumed.stdout.splitlines() if 'credential env-var names' in line]
                self.assertEqual(len(notes), 1, resumed.stdout)
                self.assertTrue(notes[0].startswith('NOTE: '), notes)
                self.assertIn(note, notes[0])
                self.assertIn('a removed name cannot reach a role', notes[0])
                state = self.state()
                self.assertEqual(self.denied_names(state['role_dispatch_manifest']), expected)
                self.assertEqual(state['role_dispatch_manifest_sha256'], rc.hashlib.sha256(json.dumps(
                    state['role_dispatch_manifest'], sort_keys=True, separators=(',', ':')).encode()).hexdigest())
                for output in (started.stdout, resumed.stdout):
                    self.assertNotIn(value, output)
                for path in self.run_dir.rglob('*'):
                    if path.is_file() and path.suffix in ('.json', '.jsonl', '.md'):
                        self.assertNotIn(value, path.read_text(), str(path))
                os.environ.pop(added, None)

    def test_credential_env_names_change_with_another_drift_still_holds(self):
        # WI-V3183 C (AC10): a changed env-name list does not launder any other drift of the frozen dispatch
        removed = 'V3183_REMOVED_TOKEN'
        with patch.dict(os.environ, {removed: 'x'}):
            started = self.run_coordinator(*ON, '--stop-after-plan')
            self.assertIn('HOLD', started.stdout, started.stdout + started.stderr)
            digest = lambda value: rc.hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            state = self.state()
            manifest = state['role_dispatch_manifest']
            manifest['role_flags']['author']['model'] = 'another-model'
            manifest['role_flags_sha256'] = digest(manifest['role_flags'])
            state['role_dispatch_manifest_sha256'] = digest(manifest)
            (self.run_dir / 'state.json').write_text(json.dumps(state))
            del os.environ[removed]
            held = self.run_operator_action('resume', *ON)
            self.assertEqual(held.returncode, 2, held.stdout + held.stderr)
            self.assertIn('frozen role dispatch changed; abort or start a new run', held.stdout)
            self.assertNotIn('NOTE: credential env-var names', held.stdout)
            self.assertEqual(self.state()['role_dispatch_manifest'], manifest)

    def test_off_allowlist_change_is_recorded_with_a_note(self):   # v3.7.0: no probe to ask for; the new block is recorded
        started = self.run_coordinator(*OFF, '--stop-after-plan')
        self.assertIn('HOLD', started.stdout, started.stdout + started.stderr)
        before = self.state()['config']
        self.workitem.write_text(self.workitem.read_text() + '\n```reviewer-commands\npython3 --version\n```\n')
        resumed = self.run_operator_action('resume', *OFF)
        self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        self.assertEqual(resumed.stdout.count(RECORDED), 1, resumed.stdout)
        self.assertNotIn('permission-probe', resumed.stdout)
        state = self.state()
        self.assertEqual(state['config']['workitem_reviewer_commands'], ['python3 --version'])
        [row] = state['reviewer_command_refreezes']
        self.assertEqual((row['from'], row['to']), (before['workitem_reviewer_commands'], ['python3 --version']))
        self.assertEqual({k: v for k, v in state['config'].items() if k != 'workitem_reviewer_commands'},
                         {k: v for k, v in before.items() if k != 'workitem_reviewer_commands'})

    def test_rejection_limit_accept_refused_and_scope_change_works_on_both_routes(self):
        for mode in (ON, OFF):
            with self.subTest(mode=mode):
                self.run_dir = self.root / ('reject-' + mode[1])
                self.done(*mode)
                # A zero rejection budget isolates the real rejection-limit route after fake-CLI DONE.
                path = self.run_dir / 'state.json'
                state = self.state()
                state['max_rejections'] = 0
                path.write_text(json.dumps(state))
                held = self.run_operator_action('reject', '--text', 'Please handle an edge case.')
                self.assertIn('post-DONE rejection limit reached', held.stdout)
                hint = 'note and resume, reject --scope-change, or abort'
                self.assertIn(hint, held.stdout)
                refused = self.run_operator_action('accept')
                self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                changed = self.run_operator_action('reject', *mode, '--scope-change', '--text', 'New scope: include floats.')
                self.assertEqual(changed.returncode, 0, changed.stdout + changed.stderr)
                self.assertEqual(self.state()['status'], 'ABORTED')


if __name__ == '__main__':
    unittest.main()

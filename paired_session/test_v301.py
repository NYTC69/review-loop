"""V301: only an explicit resume may raise the saved invocation cap."""
import contextlib
import copy
import io
import json
import shutil
import unittest
from unittest.mock import patch

from paired_session.lifecycle_test_helpers import use_lifecycle_on
from paired_session import test_real_coordinator as trc
from paired_session.test_worktree_lifecycle import COVERING_GITIGNORE

rc = trc.rc
_HELPERS = ('setUp', 'tearDown', '_assert_no_real_provider_cli', '_guarded_test_popen',
            'fake_codex_cli', 'fake_claude_cli', 'coordinator', 'command')


class InvocationCapTests(unittest.TestCase):
    locals().update({name: getattr(trc.RealCoordinatorTests, name) for name in _HELPERS})

    def restored(self, action='resume', *extra, defaults=None):
        parser = rc.parser()
        if defaults:
            parser.set_defaults(**defaults)
        return rc.Coordinator(parser.parse_args([action, '--workspace', str(self.workspace),
            '--workitem', str(self.workitem), '--run-dir', str(self.run_dir),
            '--codex-bin', str(self.fake_codex_cli()), '--claude-bin', str(self.fake_claude_cli()),
            *extra]))

    def resume_without_drive(self, co):
        with patch.object(co, 'drive', return_value='HOLD'):
            self.assertEqual(co.resume(), 'HOLD')
        return json.loads(co.state_path.read_text())

    def test_raise_persists_and_later_dispatch_uses_new_cap(self):
        co = self.coordinator('--max-invocations', '1')
        co._invoke_once('author', 'PLAN', 'Role prompt.', {})
        with self.assertRaisesRegex(RuntimeError, 'invocation limit reached'):
            co._invoke_once('author', 'PLAN', 'Role prompt.', {})
        resumed = self.restored('resume', '--max-invocations', '2')
        saved = self.resume_without_drive(resumed)
        self.assertEqual(saved['config']['max_invocations'], 2)
        self.assertEqual(len(saved['invocation_cap_raises']), 1)
        row = saved['invocation_cap_raises'][0]
        self.assertEqual((row['old'], row['new']), (1, 2))
        self.assertTrue(row['timestamp'])
        events = [json.loads(line) for line in (self.run_dir / 'progress.jsonl').read_text().splitlines()]
        self.assertTrue(any(event['kind'] == 'invocation-cap-raise' and
                            event['old'] == 1 and event['new'] == 2 for event in events))
        later = self.restored()
        self.assertEqual(later.args.max_invocations, 2)
        later._invoke_once('author', 'PLAN', 'Role prompt.', {})
        self.assertEqual(later.state['invocations_used'], 2)
        with self.assertRaisesRegex(RuntimeError, 'invocation limit reached'):
            later._invoke_once('author', 'PLAN', 'Role prompt.', {})

    def test_lower_is_refused(self):
        use_lifecycle_on(self, self)
        self.coordinator('--max-invocations', '3')
        with self.assertRaisesRegex(ValueError, '--max-invocations cannot lower saved value 3'):
            self.restored('resume', '--max-invocations', '2')
        self.assertEqual(json.loads((self.run_dir / 'state.json').read_text())['config']['max_invocations'], 3)

    def test_same_is_accepted_without_raise_record(self):
        self.coordinator('--max-invocations', '3')
        saved = self.resume_without_drive(self.restored('resume', '--max-invocations', '3'))
        self.assertEqual(saved['config']['max_invocations'], 3)
        self.assertNotIn('invocation_cap_raises', saved)

    def test_profile_default_does_not_raise_cap(self):
        self.coordinator('--max-invocations', '3')
        co = self.restored(defaults={'max_invocations': 9})
        self.assertFalse(co.args.max_invocations_explicit)
        saved = self.resume_without_drive(co)
        self.assertEqual(saved['config']['max_invocations'], 3)
        self.assertNotIn('invocation_cap_raises', saved)

    def test_resume_downgrade(self):
        use_lifecycle_on(self, self)
        (self.workspace / '.gitignore').write_text(COVERING_GITIGNORE)
        rc.subprocess.run(['git', 'commit', '-qam', 'ignore sensitive files'], cwd=self.workspace, check=True)
        co = self.coordinator('--lifecycle-mode', 'on', '--shadow', 'on')
        original_digest = co.state['role_dispatch_manifest']['config_sha256']
        implicit = self.restored(defaults={'skip_quality_polish': True})
        self.assertFalse(implicit.args.skip_quality_polish)
        self.assertNotIn('quality_polish_downgrades', self.resume_without_drive(implicit))

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            first = self.restored('resume', '--skip-quality-polish', 'true')
            saved = self.resume_without_drive(first)
            first._verify_frozen_role_dispatch()
            self.assertNotEqual(saved['role_dispatch_manifest']['config_sha256'], original_digest)
            [transition] = saved['quality_polish_downgrades']
            self.assertEqual((transition['old'], transition['new']), (False, True))
            self.assertTrue(transition['timestamp'])
            plain = self.restored(defaults={'skip_quality_polish': False})
            self.assertTrue(self.resume_without_drive(plain)['config']['skip_quality_polish'])
            again = self.restored('resume', '--skip-quality-polish', 'true')
            self.assertEqual(again.resume(), 'DONE', again.state.get('hold_reason'))
        self.assertEqual(out.getvalue().count('NOTE: skip_quality_polish is now true'), 1)
        self.assertEqual(again.state['quality_polish_downgrades'], [transition])
        self.assertTrue(again.state['config']['skip_quality_polish'])
        self.assertTrue(any(turn['role'] == 'shadow' and turn['phase'] == 'EXEC' and turn['fresh']
                            for turn in again.state['turns']))
        self.assertFalse(any(turn['phase'] == 'POLISH-Q' for turn in again.state['turns']))
        for flag, value, key in (('--skip-quality-polish', 'false', 'skip_quality_polish'),
                                 ('--max-exec-rounds', '9', 'max_exec_rounds')):
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, 'resume configuration differs: ' + key):
                self.restored('resume', flag, value)

    def test_resume_reports_unsaved_quality_polish(self):
        use_lifecycle_on(self, self)
        (self.workspace / '.gitignore').write_text(COVERING_GITIGNORE)
        rc.subprocess.run(['git', 'commit', '-qam', 'ignore sensitive files'], cwd=self.workspace, check=True)
        co = self.coordinator('--lifecycle-mode', 'on', '--shadow', 'on',
                              '--wi-deadline', '100000', '--max-invocations', '1',
                              '--author-effort', 'low', '--reviewer-effort', 'low', '--gate-effort', 'low',
                              '--test-command', 'python3 -m unittest')
        original = copy.deepcopy(co.state)
        flag = ('--skip-quality-polish', 'true')
        unsaved = 'NOTE: --skip-quality-polish true was not saved.'
        success = 'NOTE: skip_quality_polish is now true for this run'

        def cli(*extra):
            argv = self.command(*extra)[2:]
            argv[0] = 'resume'
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = rc.main(argv)
            return code, output.getvalue(), json.loads(co.state_path.read_text())

        cases = (
            ('DONE', {'status': 'DONE'}, 0, 'DONE (acceptance pending)'),
            ('deadline', {'started_at': original['started_at'] - 100001}, 2,
             'REFUSED: resume refused: whole-WI deadline reached'),
            ('uncertain', {'uncertain_active': {'sequence': 1, 'role': 'author', 'phase': 'PLAN'}}, 2,
             'HOLD: uncertain CLI turn'),
            ('round limit', {'phase': 'EXEC', 'next': 'author', 'exec_rounds': co.exec_round_limit(),
                             'hold_reason': 'EXEC round limit reached',
                             'round_limit_hold': {'phase': 'EXEC', 'hold_reason': 'EXEC round limit reached'}},
             2, 'HOLD: EXEC round limit reached'),
        )
        for name, change, expected_code, result in cases:
            with self.subTest(case=name):
                state = {**original, 'status': 'HOLD', **change}
                rc.atomic_json(co.state_path, state)
                code, output, after = cli(*flag)
                self.assertEqual(code, expected_code, output)
                self.assertIn(result, output)
                self.assertEqual(output.splitlines().count(unsaved), 1)
                self.assertNotIn(success, output)
                self.assertFalse(after['config']['skip_quality_polish'])
                self.assertEqual(after.get('quality_polish_downgrades'), state.get('quality_polish_downgrades'))
                self.assertEqual(after['turns'], state['turns'])

        rc.atomic_json(co.state_path, {**original, 'status': 'DONE'})
        code, output, state = cli(*flag, '--author-effort=high')
        self.assertEqual(code, 0, output)
        notes = [line for line in output.splitlines() if line.startswith('NOTE:')]
        self.assertEqual(notes, [unsaved + ' Ignored role flags: --author-effort.'])
        self.assertEqual(state['config'], original['config'])

        profile = self.root / 'operator.json'
        profile.write_text('{"skip_quality_polish": true}')
        for extra in ((), ('--config', str(profile))):
            with self.subTest(extra=extra):
                code, output, state = cli(*extra)
                self.assertEqual(code, 0, output)
                self.assertNotIn(unsaved, output)
                self.assertNotIn(success, output)
                self.assertFalse(state['config']['skip_quality_polish'])

        rc.atomic_json(co.state_path, original)
        code, output, state = cli(*flag)
        self.assertEqual(code, 2, output)
        self.assertIn('HOLD: invocation limit reached', output)
        self.assertEqual(output.splitlines().count(success), 1)
        self.assertNotIn(unsaved, output)
        self.assertTrue(state['config']['skip_quality_polish'])
        self.assertEqual(len(state['turns']), 1)
        [downgrade] = state['quality_polish_downgrades']
        self.assertEqual((downgrade['old'], downgrade['new']), (False, True))
        code, output, repeated = cli(*flag)
        self.assertEqual(code, 2, output)
        self.assertIn('HOLD: invocation limit reached', output)
        self.assertNotIn(unsaved, output)
        self.assertNotIn(success, output)
        self.assertEqual(repeated['quality_polish_downgrades'], [downgrade])

    def lifecycle_raise(self, flag, value, key):
        original = ('--lifecycle-mode', 'on', '--max-invocations', '3',
                    '--timeout', '10', '--exec-turn-timeout', '7200')
        co = self.coordinator(*original)
        manifest = copy.deepcopy(co.state['role_dispatch_manifest'])
        resumed = self.restored('resume', *original, flag, str(value))
        self.resume_without_drive(resumed)
        expected = copy.deepcopy(manifest)
        expected['config_sha256'] = resumed.state['role_dispatch_manifest']['config_sha256']
        self.assertEqual(resumed.state['role_dispatch_manifest'], expected)
        self.assertNotEqual(expected['config_sha256'], manifest['config_sha256'])
        resumed._invoke_once('author', 'PLAN', 'Role prompt.', {})
        self.assertEqual(resumed.state['invocations_used'], 1)
        self.assertEqual(resumed.state['config'][key], value)
        # Follow-up resume uses original --timeout, but no new raise options.
        later_flags = ('--lifecycle-mode', 'on', '--timeout', '10')
        later = self.restored('resume', *later_flags)
        with patch.object(later, '_refresh_resumed_config_digest') as refresh:
            self.resume_without_drive(later)
            refresh.assert_not_called()
        later._invoke_once('author', 'PLAN', 'Role prompt.', {})
        self.assertEqual(later.state['invocations_used'], 2)
        self.assertEqual(getattr(later.args, key), value)
        # Operator commands restore raised settings, including original timeout flags.
        for action in ('accept', 'reject', 'note'):
            operator = self.restored(action, *original, '--max-invocations',
                                     str(later.state['config']['max_invocations']))
            self.assertEqual(getattr(operator.args, key), value)
            operator._verify_frozen_role_dispatch()
        return later

    def test_lifecycle_invocation_raise_and_followups(self):
        self.lifecycle_raise('--max-invocations', 5, 'max_invocations')

    def test_lifecycle_exec_timeout_raise_and_followups(self):
        self.lifecycle_raise('--exec-turn-timeout', 9000, 'exec_turn_timeout')

    def test_lifecycle_general_timeout_raise_and_followups(self):
        self.lifecycle_raise('--resume-timeout', 20, 'timeout')

    def test_lifecycle_raises_preserve_agent_body_and_role_flag_checks(self):
        agents = self.root / 'role-sources'
        shutil.copytree(rc.HERE.parent / 'agents', agents)
        frozen_role_manifest = rc.frozen_role_manifest

        def manifest_from_copied_agents(config, flags, agents_dir, prompt, bodies):
            return frozen_role_manifest(config, flags, agents, prompt, bodies)

        with patch.object(rc, 'frozen_role_manifest', side_effect=manifest_from_copied_agents):
            co = self.coordinator('--lifecycle-mode', 'on', '--max-invocations', '3')
            frozen = copy.deepcopy(co.state['role_dispatch_manifest'])
            # Drift before the raise must not be laundered by refreshing the config digest.
            body = agents / 'executor.md'
            original_body = body.read_text()
            body.write_text(original_body + '\nChanged agent instructions.\n')
            resumed = self.restored('resume', '--lifecycle-mode', 'on', '--max-invocations', '5')
            self.resume_without_drive(resumed)
            self.assertEqual(resumed.state['role_dispatch_manifest']['agent_body_sha256'],
                             frozen['agent_body_sha256'])
            with self.assertRaisesRegex(RuntimeError, 'frozen role dispatch changed'):
                resumed._invoke_once('author', 'PLAN', 'Role prompt.', {})
            self.assertEqual(resumed.state['invocations_used'], 0)
            # A later edit remains detectable too.
            body.write_text(body.read_text() + '\nAnother edit after the raise.\n')
            with self.assertRaisesRegex(RuntimeError, 'frozen role dispatch changed'):
                self.restored('resume')._invoke_once('author', 'PLAN', 'Role prompt.', {})
            body.write_text(original_body)
            resumed._verify_frozen_role_dispatch()
            resumed.state['role_dispatch_manifest']['role_flags']['author']['model'] = 'gpt-6-sol'
            with self.assertRaisesRegex(RuntimeError, 'frozen role dispatch changed'):
                resumed._verify_frozen_role_dispatch()

    def test_non_resume_actions_keep_frozen_cap(self):
        use_lifecycle_on(self, self)
        self.coordinator('--max-invocations', '3')
        for action in ('run', 'accept', 'reject', 'note', 'attach-verification'):
            with self.subTest(action=action), self.assertRaisesRegex(
                    ValueError, 'resume configuration differs: max_invocations'):
                self.restored(action, '--max-invocations', '4')

    def test_abort_uses_the_saved_cap_and_profile_only_settings_do_not_need_repeating(self):
        profile = self.root / 'operator.json'
        profile.write_text(json.dumps({'max_invocations': 20, 'max_plan_rounds': 3}))
        command = self.command('--config', str(profile), '--max-invocations', '40', '--max-plan-rounds', '2',
                               '--stop-after-plan', '--skip-probe')
        started = rc.subprocess.run(command, cwd=self.root, text=True, capture_output=True)
        self.assertIn('HOLD:', started.stdout, started.stdout + started.stderr)
        path = self.run_dir / 'state.json'
        before = path.read_bytes()
        abort = [*command[:2], 'abort', '--run-dir', str(self.run_dir), '--config', str(profile)]
        refused = rc.subprocess.run([*abort, '--max-invocations=20'], cwd=self.root, text=True, capture_output=True)
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn('REFUSED: resume configuration differs: max_invocations', refused.stdout)
        self.assertEqual(path.read_bytes(), before)

        aborted = rc.subprocess.run(abort, cwd=self.root, text=True, capture_output=True)
        self.assertEqual(aborted.returncode, 2, aborted.stdout + aborted.stderr)
        self.assertIn('HOLD: aborted by operator', aborted.stdout)
        after = json.loads(path.read_bytes())
        saved = json.loads(before)
        self.assertEqual(after['config'], saved['config'])
        self.assertEqual(after['turns'], saved['turns'])


if __name__ == '__main__':
    unittest.main()

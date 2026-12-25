"""v3.30.1: every Claude role has a temp folder of its own (CLAUDE_CODE_TMPDIR) and a shell without the operator's aliases of standard
commands. On 2026-12-26 the authors of two parallel runs wrote their test results into the same /tmp/claude-<uid>/mods, and a bare `ls` (an
alias for eza) held a turn for 41 minutes. The fake CLIs show what the coordinator hands over; that Claude Code honours both variables was
checked by hand with 2.1.358."""
import json
import os
import shutil
import stat
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from paired_session import scratch_test_helpers
from paired_session import test_real_coordinator as trc

rc = trc.rc
_HELPERS = ('setUp', 'tearDown', '_assert_no_real_provider_cli', '_guarded_test_popen', 'fake_codex_cli',
            'fake_claude_cli', 'command', 'run_coordinator', 'coordinator')
ALL_CLAUDE = ('--author-vendor', 'claude', '--reviewer-vendor', 'claude', '--gate-vendor', 'claude')


@unittest.skipIf(rc.winplat.IS_WINDOWS, 'Claude roles run without a sandbox on native Windows')
class ClaudeTempTests(unittest.TestCase):
    locals().update({name: getattr(trc.RealCoordinatorTests, name) for name in _HELPERS})

    def folders(self, run_dir):
        prefix = rc.claude_temp_prefix(run_dir)
        return sorted(path.name[len(prefix.name) + 1:] for path in prefix.parent.glob(prefix.name + '-*'))

    def test_each_role_has_its_own_folder_and_a_fresh_one_goes_after_its_turn(self):
        scratch_test_helpers.isolate_tempdir(self)
        log = self.root / 'tmp.jsonl'
        done = self.run_coordinator(*ALL_CLAUDE, '--polish-round', 'off', env={'FAKE_TMP_LOG': str(log)})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        turns = json.loads((self.run_dir / 'state.json').read_text())['turns']
        prefix, kept, fresh = rc.claude_temp_prefix(self.run_dir), {}, []
        for turn in turns:
            folder = turn['environment_overrides']['CLAUDE_CODE_TMPDIR']
            if turn['fresh']:
                fresh.append(turn['role'])
                self.assertEqual(folder, f"{prefix}-{turn['sequence']}")
            else: kept.setdefault(turn['role'], []).append(folder)
        self.assertIn('gate', fresh)
        self.assertGreater(len(kept['author']), 1)
        self.assertEqual({role: set(paths) for role, paths in kept.items()},   # a persistent session finds its files again
                         {role: {f'{prefix}-{role}'} for role in ('author', 'reviewer')})
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertTrue(rows and all(row['claude_tmp_exists'] for row in rows))
        self.assertEqual(self.folders(self.run_dir), ['author', 'reviewer'])

    def test_the_folders_are_private_and_go_with_their_run_only(self):
        co = self.coordinator(*ALL_CLAUDE)
        author = co._claude_temp('author', False)
        self.assertEqual(stat.S_IMODE(author.stat().st_mode) | stat.S_IMODE(author.parent.stat().st_mode), 0o700)
        (author / 'claude-501').mkdir()
        (author / 'claude-501' / 'run.log').write_text('exit 0\n')
        self.assertEqual(co._claude_temp('author', False), author)
        other = rc.claude_temp_prefix(self.root / 'other-run').with_name(rc.claude_temp_prefix(self.root / 'other-run').name + '-author')
        other.mkdir()
        self.assertNotEqual(other, author)
        co._cleanup_scratch()
        self.assertEqual((author.exists(), other.exists()), (False, True))

    def test_without_a_private_folder_the_turn_runs_as_before(self):
        co = self.coordinator(*ALL_CLAUDE)
        base = rc.claude_temp_prefix(self.run_dir).parent
        shutil.rmtree(base, ignore_errors=True)
        base.write_text('in the way')
        result = co._invoke_once('author', 'PLAN', 'Role: persistent. Phase: PLAN.', {})
        self.assertIsInstance(result, dict)
        self.assertNotIn('environment_overrides', co.state['turns'][-1])

    def test_a_codex_role_is_not_concerned(self):
        self.assertIsNone(self.coordinator('--author-vendor', 'codex')._claude_temp('author', False))

    def test_the_real_path_is_below_the_limit_of_claude_code(self):
        """More than 33 characters send Claude Code back to the shared folder; the limit is on CLAUDE_CODE_TMPDIR + /claude-<uid>."""
        with patch.dict(os.environ):
            del os.environ['PAIRED_SESSION_INTERNAL_TEST_SCRATCH_PARENT']
            prefix = str(rc.claude_temp_prefix(self.run_dir))
        self.assertTrue(prefix.startswith(f'/tmp/rl-{os.getuid()}/'))
        for suffix in ('-reviewer', '-author', '-9999'):
            self.assertLessEqual(len(prefix + suffix) - len(str(os.getuid())) + 3, 33, prefix + suffix)   # counted for a 3-digit uid

    def test_the_plan_scan_masks_the_new_folder_like_the_old_one(self):
        for path in ('/tmp/claude-501/mods/a.log', '/tmp/rl-501/0f3a99bc-author/claude-501/mods/a.log', '/private/tmp/rl-501/0f3a99bc-12/claude-501/mods/a.log'):
            self.assertEqual(rc.Coordinator.SANDBOX_SCRATCH_RE.sub('/sandbox-scratch/', path), '/sandbox-scratch/mods/a.log')


@unittest.skipIf(rc.winplat.IS_WINDOWS, 'not set on native Windows')
class RoleShellTests(unittest.TestCase):
    def test_the_child_env_names_the_file_unless_the_operator_has_one(self):
        with patch.dict(os.environ):
            os.environ.pop('CLAUDE_ENV_FILE', None)
            self.assertTrue(Path(rc.cli_env()['CLAUDE_ENV_FILE']).samefile(Path(rc.__file__).with_name('role_shell.sh')))
            os.environ['CLAUDE_ENV_FILE'] = '/x/own.sh'
            self.assertEqual(rc.cli_env()['CLAUDE_ENV_FILE'], '/x/own.sh')

    def test_standard_commands_lose_their_alias_and_others_keep_it(self):
        script = Path(rc.__file__).with_name('role_shell.sh')
        for shell in filter(shutil.which, ('bash', 'zsh')):
            options = 'shopt -s expand_aliases\n' if shell == 'bash' else 'setopt aliases\n'
            code = f"{options}alias ls='echo aliased'\nalias python='echo kept'\n. '{script}'\nls -d /\npython\n"
            with self.subTest(shell=shell):
                done = subprocess.run([shell], input=code, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
                self.assertEqual((done.stdout, done.stderr, done.returncode), ('/\nkept\n', '', 0))


if __name__ == '__main__':
    unittest.main()

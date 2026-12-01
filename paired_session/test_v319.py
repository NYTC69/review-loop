"""WI-V319 (v3.19.0, gg-pipeline WI-282a / WI-266b).

A: before run, resume or reject dispatches a role, the coordinator asks each dispatched vendor's CLI whether it is logged
in (`codex login status` with the run's CODEX_HOME, `claude auth status` with the inherited environment). Only a positive
logged-out answer refuses (exit 2, before any state or run-dir change); anything else is silent.
B: `resume --to-author` at an EXEC HOLD with an undelivered operator note dispatches the EXEC author first with the note;
the author's tree is then reviewed and gated as usual."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from paired_session import test_real_coordinator as trc
from paired_session import test_worktree_lifecycle as twl

rc, DONE = trc.rc, twl.DONE
NOTE_TEXT = 'Use a plain loop in sum_ints and keep the bool check.'


class LoginPreflightTests(unittest.TestCase):
    locals().update({name: getattr(trc.RealCoordinatorTests, name) for name in twl._HELPERS})

    def state_bytes(self):
        return (self.run_dir / 'state.json').read_bytes()

    def logged_calls(self, log):
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def test_a_new_run_is_refused_before_any_run_dir_when_a_dispatched_cli_is_logged_out(self):
        for vendor, needles in (('codex', ('Codex CLI reports "Not logged in"', f"CODEX_HOME {Path(os.environ['CODEX_HOME']).resolve()}",
                                           'auth.json', 'rerun the same command')),
                                ('claude', ('Claude CLI reports loggedIn false', os.environ.get('CLAUDE_CONFIG_DIR') or str(self.test_home / '.claude'),
                                            'claude auth login', 'rerun the same command'))):
            with self.subTest(vendor=vendor):
                self.run_dir = self.root / ('new-' + vendor)
                done = self.run_coordinator(env={'FAKE_LOGGED_OUT': vendor})
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                last = done.stdout.strip().splitlines()[-1]
                self.assertTrue(last.startswith('REFUSED: login pre-flight: '), last)
                for needle in needles:
                    self.assertIn(needle, last)
                self.assertFalse(self.run_dir.exists())   # AC1: no run dir is created
                self.assertEqual(rc.subprocess.run(['git', 'status', '--porcelain'], cwd=self.workspace, text=True,
                                                   capture_output=True).stdout, '')   # nor any workspace change

    def test_logged_in_clis_are_checked_once_with_the_role_environment_and_the_run_goes_on(self):
        log = self.root / 'status.log'
        done = self.run_coordinator(env={'FAKE_LOGIN_STATUS_LOG': str(log)})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('login pre-flight', done.stdout + done.stderr)
        calls = self.logged_calls(log)
        self.assertEqual(sorted(call['vendor'] for call in calls), ['claude', 'codex'])   # once each, before the run dir exists
        [codex] = [call for call in calls if call['vendor'] == 'codex']
        self.assertEqual(Path(codex['CODEX_HOME']).resolve(), Path(os.environ['CODEX_HOME']).resolve())

    def test_a_vendor_the_run_does_not_dispatch_is_not_checked(self):
        log = self.root / 'status.log'
        done = self.run_coordinator('--author-vendor', 'claude', '--reviewer-vendor', 'claude', '--gate-vendor', 'claude',
                                    env={'FAKE_LOGGED_OUT': 'codex', 'FAKE_LOGIN_STATUS_LOG': str(log)})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual({call['vendor'] for call in self.logged_calls(log)}, {'claude'})

    def test_resume_and_reject_are_refused_without_a_state_change_and_status_note_intent_are_not_checked(self):
        held = self.run_coordinator('--max-exec-rounds', '1', '--auto-split-rounds', 'false', '--exercise-revisions')
        self.assertEqual(held.stdout.strip().splitlines()[-1], 'HOLD: EXEC round limit reached', held.stdout + held.stderr)
        before, progress = self.state_bytes(), (self.run_dir / 'progress.jsonl').read_bytes()
        refused = self.run_operator_action('resume', '--max-exec-rounds', '1', '--auto-split-rounds', 'false', '--exercise-revisions',
                                           '--add-rounds', '1', env={'FAKE_LOGGED_OUT': 'claude'})
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn('REFUSED: login pre-flight: the Claude CLI reports loggedIn false', refused.stdout)
        self.assertEqual((self.state_bytes(), (self.run_dir / 'progress.jsonl').read_bytes()), (before, progress))   # AC1
        for action, extra in (('status', ()), ('note', ('--text', 'Keep it small.'))):   # AC2: no role is dispatched
            with self.subTest(action=action):
                command = self.command('--max-exec-rounds', '1', '--auto-split-rounds', 'false', *extra); command[2] = action
                done = rc.subprocess.run([*command, '--skip-probe'], cwd=self.root, text=True, capture_output=True,
                                         stdin=rc.subprocess.DEVNULL, env={**os.environ, 'FAKE_LOGGED_OUT': 'codex,claude'})
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn('login pre-flight', done.stdout + done.stderr)
        resumed = self.run_operator_action('resume', '--max-exec-rounds', '1', '--auto-split-rounds', 'false', '--exercise-revisions',
                                           '--add-rounds', '1')
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)   # logged in again: the same command goes on
        before = self.state_bytes()
        command = self.command('--text', 'Rename the helper.'); command[2] = 'reject'
        intent = rc.subprocess.run([*command, '--intent-only', '--skip-probe'], cwd=self.root, text=True, capture_output=True,
                                   stdin=rc.subprocess.DEVNULL, env={**os.environ, 'FAKE_LOGGED_OUT': 'codex'})
        self.assertEqual(intent.returncode, 0, intent.stdout + intent.stderr)   # an intent preview dispatches nothing
        rejected = rc.subprocess.run([*command, '--expect', json.loads(intent.stdout)['digest'], '--skip-probe'], cwd=self.root,
                                     text=True, capture_output=True, stdin=rc.subprocess.DEVNULL,
                                     env={**os.environ, 'FAKE_LOGGED_OUT': 'codex'})
        self.assertEqual(rejected.returncode, 2, rejected.stdout + rejected.stderr)
        self.assertIn('REFUSED: login pre-flight: the Codex CLI reports "Not logged in"', rejected.stdout)
        self.assertEqual(self.state_bytes(), before)

    def test_resume_of_a_finished_run_is_not_checked(self):
        self.assertIn(DONE, self.run_coordinator().stdout)
        again = self.run_operator_action('resume', env={'FAKE_LOGGED_OUT': 'codex,claude'})
        self.assertEqual((again.returncode, again.stdout.strip().splitlines()[-1]), (0, DONE), again.stdout + again.stderr)


class LoginStateTests(unittest.TestCase):
    """AC2: only a positive logged-out answer counts; everything else is 'unknown' and silent."""

    def setUp(self):
        root = Path(__file__).parent / 'test-tmp'
        root.mkdir(exist_ok=True)
        self.temp = rc.tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def script(self, name, body):
        path = self.root / name
        path.write_text(f'#!{sys.executable}\nimport sys, time\n{body}\n')
        path.chmod(0o755)
        return str(path)

    def test_answers(self):
        env = dict(os.environ)
        cases = (
            ('codex', 'print("Logged in using ChatGPT")', 'logged_in'),
            ('codex', 'print("Not logged in", file=sys.stderr); sys.exit(1)', 'logged_out'),
            ('codex', 'print("error: unrecognized subcommand \'status\'", file=sys.stderr); sys.exit(2)', 'unknown'),   # older CLI
            ('codex', 'print("test stub: no real provider CLI", file=sys.stderr); sys.exit(127)', 'unknown'),
            ('codex', 'print("Not logged in")', 'unknown'),   # a zero exit is never logged out
            ('claude', 'print(\'{"loggedIn": true}\')', 'logged_in'),
            ('claude', 'print(\'{"loggedIn": false}\'); sys.exit(1)', 'logged_out'),
            ('claude', 'print("garbage"); sys.exit(1)', 'unknown'),
            ('claude', 'print(\'{"loggedIn": "no"}\'); sys.exit(1)', 'unknown'),
            ('claude', 'print(\'[false]\'); sys.exit(1)', 'unknown'),
        )
        for index, (vendor, body, expected) in enumerate(cases):
            with self.subTest(vendor=vendor, body=body):
                self.assertEqual(rc.cli_login_state(vendor, self.script(f'cli{index}', body), env), expected)
        self.assertEqual(rc.cli_login_state('codex', str(self.root / 'missing-cli'), env), 'unknown')
        self.assertEqual(rc.cli_login_state('gemini', self.script('agy', 'sys.exit(1)'), env), 'unknown')   # no status command

    def test_a_status_command_past_the_timeout_is_unknown(self):
        slow = self.script('slow', 'time.sleep(30); print("Not logged in"); sys.exit(1)')
        with mock.patch.object(rc, 'LOGIN_STATUS_TIMEOUT_SECONDS', 0.5):
            self.assertEqual(rc.cli_login_state('codex', slow, dict(os.environ)), 'unknown')

    def test_preflight_skips_gemini_and_a_missing_codex_home(self):
        out = self.script('out', 'print("Not logged in"); sys.exit(1)')
        self.assertIsNone(rc.login_preflight_issue(('gemini',), {}, self.root))
        self.assertIsNone(rc.login_preflight_issue(('codex',), {'codex': out}, self.root / 'missing'))   # FIELD-7 names it
        self.assertIn('Codex CLI', rc.login_preflight_issue(('gemini', 'codex'), {'codex': out}, self.root))


class ToAuthorTests(unittest.TestCase):
    locals().update({name: getattr(trc.RealCoordinatorTests, name) for name in twl._HELPERS})
    setUp = twl.WorktreeLifecycleActivationTests.setUp

    def state(self):
        return json.loads((self.run_dir / 'state.json').read_text())

    def reviewer_hold(self, *flags):
        """An EXEC HOLD within the round budget that waits for the reviewer: the re-review HOLDs (round 1 used)."""
        flag = self.root / 'review-hold.flag'
        flag.write_text('hold\n')
        held = self.run_coordinator('--exercise-revisions', '--auto-split-rounds', 'false', *flags,
                                    env={'FAKE_EXEC_HOLD_IF_FILE': str(flag)})
        self.assertIn('HOLD: reviewer HOLD', held.stdout, held.stdout + held.stderr)
        state = self.state()
        self.assertEqual((state['phase'], state['next'], state['exec_rounds']), ('EXEC', 'reviewer', 1))
        flag.unlink()   # the next review approves
        return state

    def resume(self, *flags, env=None):
        return self.run_operator_action('resume', '--exercise-revisions', '--auto-split-rounds', 'false', *flags, env=env)

    def note(self, *flags, text=NOTE_TEXT):
        noted = self.run_operator_action('note', '--auto-split-rounds', 'false', *flags, '--text', text)
        self.assertEqual(noted.returncode, 0, noted.stdout + noted.stderr)

    def assert_refused(self, done, *needles):
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        last = done.stdout.strip().splitlines()[-1]
        self.assertTrue(last.startswith('REFUSED: '), last)
        for needle in needles:
            self.assertIn(needle, last)

    def assert_author_first(self, before, phase_flags=()):
        state = self.state()
        after = [turn for turn in state['turns'] if turn['sequence'] > before['sequence']]
        first = after[0]
        self.assertEqual((first['role'], first['phase'], first.get('operator_note_id')), ('author', 'EXEC', 'N001'))
        prompt = (self.run_dir / 'evidence' / f"{first['sequence']:03d}-exec-author.prompt.txt").read_text()
        self.assertIn('Operator in-scope clarification [N001]', prompt)
        self.assertIn(NOTE_TEXT, prompt)
        roles = [turn['role'] for turn in after]
        self.assertIn('reviewer', roles[1:])                                    # the new tree is reviewed ...
        self.assertIn('gate', roles[roles.index('reviewer', 1):])               # ... and then gated
        self.assertEqual(state['operator_notes'][0]['status'], 'delivered')
        return state, prompt

    def test_to_author_sends_the_note_to_the_exec_author_first_on_both_routes(self):   # AC3
        for route in ('off', 'on'):
            with self.subTest(route=route):
                self.run_dir = self.root / ('to-author-' + route)
                flags = ('--lifecycle-mode', route)
                before = self.reviewer_hold(*flags)
                self.note(*flags)
                done = self.resume(*flags, '--to-author')
                self.assertIn(DONE, done.stdout, done.stdout + done.stderr)
                self.assertIn('NOTE: resume --to-author: the EXEC author runs next with N001 (instead of the reviewer)', done.stdout)
                state, prompt = self.assert_author_first(before)
                self.assertEqual(state['exec_rounds'], 2)                            # the normal next EXEC round
                self.assertEqual([(row['note_id'], row['from']) for row in state['to_author_routes']], [('N001', 'reviewer')])
                self.assertIn('"source": "operator-to-author"', prompt)

    def test_to_author_at_the_round_cap_needs_add_rounds_and_combines_with_it(self):   # AC4 + AC3
        flags = ('--max-exec-rounds', '1')
        held = self.run_coordinator('--exercise-revisions', '--auto-split-rounds', 'false', *flags)
        self.assertEqual(held.stdout.strip().splitlines()[-1], 'HOLD: EXEC round limit reached', held.stdout + held.stderr)
        self.note(*flags)
        before = self.state()
        saved = (self.run_dir / 'state.json').read_bytes()
        self.assert_refused(self.resume(*flags, '--to-author'), 'no EXEC round is left for the author (1 of 1 used)',
                            'resume --to-author --add-rounds N (1-10)')
        self.assertEqual((self.run_dir / 'state.json').read_bytes(), saved)
        done = self.resume(*flags, '--to-author', '--add-rounds', '1')
        self.assertIn(DONE, done.stdout, done.stdout + done.stderr)
        state, _ = self.assert_author_first(before)
        self.assertEqual((state['exec_rounds'], state['round_extensions'][0]['n']), (2, 1))

    def test_refusals_leave_the_state_unchanged_and_name_the_next_command(self):   # AC4
        before = self.reviewer_hold()
        saved = (self.run_dir / 'state.json').read_bytes()
        self.assert_refused(self.resume('--to-author'), 'needs an undelivered EXEC operator note',
                            'note --text "<what the author should do>"')
        self.assertEqual((self.run_dir / 'state.json').read_bytes(), saved)
        self.note()
        saved = (self.run_dir / 'state.json').read_bytes()
        for key, value, needles in (
                ('uncertain_active', {'role': 'reviewer', 'phase': 'EXEC', 'pid': 99999999}, ('plain resume first', '--retry-uncertain')),
                ('rate_limit_wait', {'retry_at': '2026-12-01T00:00:00Z'}, ('quota retry is pending',)),
                ('delivery_pending', 'abc', ('auto_commit delivery is pending',)),   # plain resume's own refusal comes first
                ('status', 'DONE', ('this run is DONE', 'reject --intent-only')),
                ('status', 'ACCEPTED', ('this run is ACCEPTED', 'start a new run')),
                ('phase', 'PLAN', ('holds in PLAN', 'plain resume delivers a queued note')),
                ('next', 'docs-review', ('waits for docs-review', 'plain resume'))):
            with self.subTest(key=key, value=value):
                state = json.loads(saved)
                state[key] = value
                if key == 'delivery_pending':
                    state['status'] = 'HOLD'
                (self.run_dir / 'state.json').write_text(json.dumps(state))
                edited = (self.run_dir / 'state.json').read_bytes()
                self.assert_refused(self.resume('--to-author'), *needles)
                self.assertEqual((self.run_dir / 'state.json').read_bytes(), edited)   # the refusal wrote nothing
        (self.run_dir / 'state.json').write_bytes(saved)
        for action in ('run', 'reject', 'note'):
            with self.subTest(action=action):
                command = self.command('--auto-split-rounds', 'false', '--to-author', '--text', 'x'); command[2] = action
                done = rc.subprocess.run([*command, '--skip-probe'], cwd=self.root, text=True, capture_output=True,
                                         stdin=rc.subprocess.DEVNULL)
                self.assert_refused(done, rc.TO_AUTHOR_ACTION_REFUSAL)
                self.assertEqual((self.run_dir / 'state.json').read_bytes(), saved)
        done = self.resume('--to-author')   # the unchanged HOLD still takes the route
        self.assertIn(DONE, done.stdout, done.stdout + done.stderr)
        self.assert_author_first(before)

    def test_a_lifecycle_hold_after_exec_refuses_and_names_plain_resume(self):   # AC4: FINISH..SECURITY
        held = self.run_coordinator('--lifecycle-mode', 'on', '--auto-split-rounds', 'false', env={'FAKE_FINISH_HOLD': '1'})
        self.assertIn('HOLD: finisher: Fake finisher held.', held.stdout, held.stdout + held.stderr)
        self.note('--lifecycle-mode', 'on', text='Keep the finish summary short.')
        saved = (self.run_dir / 'state.json').read_bytes()
        self.assert_refused(self.run_operator_action('resume', '--lifecycle-mode', 'on', '--auto-split-rounds', 'false', '--to-author'),
                            'holds in FINISH', 'plain resume delivers a queued note')
        self.assertEqual((self.run_dir / 'state.json').read_bytes(), saved)

    def test_help_names_the_flag(self):
        text = ' '.join(rc.parser().format_help().split())
        self.assertIn('--to-author resume only, at an EXEC HOLD with an undelivered note', text)


if __name__ == '__main__':
    unittest.main()

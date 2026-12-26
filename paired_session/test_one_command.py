"""WI-ONE-COMMAND: after `run`, every command on a saved run needs only --run-dir and the action's own arguments; a profile
changes nothing on it; printed commands work as printed. Real coordinator processes on the fake CLIs."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
import unittest
from unittest import mock

from paired_session import test_gate_once as tgo
from paired_session import test_worktree_lifecycle as twl
from paired_session import timeout_scale as tsc

rc = twl.rc
MODULE = str(Path(rc.__file__).resolve())
TIME_LIMIT = tsc.scaled(120)
A, B, C = (f'correctness:{name} total is wrong' for name in ('first', 'second', 'third'))
GATED = tgo.OFF                                   # lifecycle off, with the gate
OFF = (*tgo.OFF, '--adversarial-gate', 'off')
AT_LIMIT = (*OFF, '--max-exec-rounds', '1', '--auto-exec-rounds', '0')
LIMIT = 'HOLD: EXEC round limit reached'


class OneCommandTests(unittest.TestCase):
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name)
                     for name in (*twl._HELPERS, 'setUp', 'args', 'existing_change')})
    state = tgo.GateOnceTests.state

    def go(self, *extra, env=None, action='run'):
        """A command with the run's long arguments."""
        command = self.command(*extra)
        command[2] = action
        return subprocess.run([*command, '--skip-probe'], cwd=self.root, env={**os.environ, **(env or {})}, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=TIME_LIMIT)

    def other_dir(self):
        path = self.root / 'elsewhere'
        path.mkdir(exist_ok=True)
        return path

    def short(self, action, *extra, env=None, run_dir=None):
        """The action, --run-dir and its own arguments, from another working directory."""
        return subprocess.run([sys.executable, MODULE, action, '--run-dir', str(run_dir or self.run_dir), *extra],
                              cwd=self.other_dir(), env={**os.environ, **(env or {})}, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=TIME_LIMIT)

    def shell(self, line, env=None):
        shell = ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command'] if rc.winplat.IS_WINDOWS else ['/bin/sh', '-c']
        return subprocess.run([*shell, line.strip()], cwd=self.other_dir(), env={**os.environ, **(env or {})}, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=TIME_LIMIT)

    def script(self, *steps, phase='EXEC'):
        path = self.root / f'{self.run_dir.name}-{phase}-{len(steps)}.txt'
        path.write_text('\n'.join(steps) + '\n')
        return {f'FAKE_WI_{phase}_REVIEWS': str(path)}

    def ok(self, result, *parts):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for part in parts:
            self.assertIn(part, result.stdout)
        return result

    def held(self, result, *parts):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        for part in parts:
            self.assertIn(part, result.stdout)
        return result

    def is_short(self, line, action):
        words = shlex.split(line)
        if not rc.winplat.IS_WINDOWS:
            self.assertEqual(words[1:4], [action, '--run-dir', str(self.run_dir.resolve())], line)
        for option in ('--workspace', '--workitem', '--codex-bin', '--test-command', '--author-effort'):
            self.assertNotIn(option, line)

    def profile(self, name, values):
        path = self.root / name
        path.write_text(json.dumps(values))
        return path

    def proposal(self):
        state = self.state()
        held = state.get('round_limit_hold') or state['stop_proposal']
        return Path(held['proposal']).read_text()

    def choices(self):
        return [line.strip() for line in self.proposal().split('## Choices', 1)[1].splitlines() if 'paired-session ' in line]

    # --- O1 ----------------------------------------------------------------------------------------------------------------
    def test_every_action_needs_only_the_run_dir(self):
        flags = (*GATED, '--max-exec-rounds', '5', '--max-plan-rounds', '4', '--max-invocations', '50',
                 '--review-focus', 'check the totals', '--auto-exec-rounds', '1', '--gate-recheck', 'off')
        self.ok(self.go(*flags), twl.DONE)
        config = self.state()['config']
        self.ok(self.short('status'), '"status": "DONE"')
        self.ok(self.short('stop'), 'no detached command')
        self.ok(self.short('resume'), twl.DONE)
        self.ok(self.short('run'), twl.DONE)
        log = self.root / 'host.log'
        log.write_text('passed\n')
        digest = __import__('hashlib').sha256(log.read_bytes()).hexdigest()
        self.ok(self.short('attach-verification', '--command', 'python3 -m unittest', '--exit-code', '0', '--log', str(log),
                           '--log-sha256', digest, '--note', 'ran on the host'), 'VERIFICATION: V001')
        for action, extra in (('reject', ('--text', 'once more')), ('accept', ('--reason', 'fine'))):
            issued = self.ok(self.short(action, *extra, '--intent-only'))
            command = json.loads(issued.stdout)['next_command']
            self.is_short(command, action)
        self.assertEqual(self.state()['config'], config)
        self.ok(self.shell(command), 'ACCEPTED')
        self.ok(self.short('status'), '"status": "ACCEPTED"')

    def test_note_on_a_held_run_needs_only_the_run_dir(self):
        self.held(self.go(*AT_LIMIT, env=self.script(A)), LIMIT)
        (self.workspace / '.review-loop').mkdir(exist_ok=True)
        (self.workspace / '.review-loop' / 'paired-session.json').write_text(json.dumps(self.OTHER))
        self.ok(self.short('note', '--text', 'keep the names'), 'NOTE: ')
        self.ok(self.short('abort'))
        self.assertEqual(self.state()['status'], 'ABORTED')

    def test_wrong_path_is_refused_for_every_action(self):
        self.ok(self.go(*OFF), twl.DONE)
        before = (self.run_dir / 'state.json').read_bytes()
        for action in rc.RUN_FILLED_ACTIONS:
            for key in ('workspace', 'workitem'):
                with self.subTest(action=action, key=key):
                    extra = ('--gate-vendor', 'codex', '--gate-model', 'gpt-6-luna') if action == 'queue-gate' else ()
                    result = self.held(self.short(action, '--' + key, str(self.other_dir()), *extra))
                    self.assertIn('workspace/workitem differs' if action == 'queue-gate' else
                                  f'is not the {key} this run records', result.stdout)
        self.assertEqual((self.run_dir / 'state.json').read_bytes(), before)

    def test_short_command_without_a_saved_run(self):
        empty = self.root / 'empty'
        empty.mkdir()
        for action in ('run', 'resume', 'status', 'accept'):
            result = self.short(action, run_dir=empty)
            self.assertEqual(result.returncode, 2)
            self.assertIn('the following arguments are required: --workspace, --workitem', result.stderr)
        self.assertEqual(list(empty.iterdir()), [])

    def test_explicit_option_refusals_are_unchanged(self):
        self.ok(self.go(*OFF), twl.DONE)
        for extra, refusal in ((('--max-plan-rounds', '9'), 'resume configuration differs: max_plan_rounds'),
                               (('--test-command', 'python3 -V'), 'resume configuration differs: test_command'),
                               (('--max-rate-limit-wait', '5'), 'resume configuration differs: max_rate_limit_wait'),
                               (('--reviewer-command', 'git status'), 'resume configuration differs: reviewer_command')):
            with self.subTest(extra=extra):
                self.held(self.short('run', *extra), refusal)
        self.held(self.short('run', '--author-model', 'gpt-6-other'), 'role models are fixed for this run')

    # --- O2 ----------------------------------------------------------------------------------------------------------------
    # Every setting a profile can name, each with a value the saved run below does not have. host_test_max_load is the one
    # setting read from a profile and has its own tests.
    OTHER = {'author_vendor': 'claude', 'author_model': 'claude-opus-5-5', 'author_effort': 'high',
             'reviewer_vendor': 'codex', 'reviewer_model': 'gpt-6-luna', 'reviewer_effort': 'high', 'gate_vendor': 'claude',
             'gate_model': 'claude-opus-5-5', 'gate_effort': 'high', 'shadow': 'on', 'allowed_models': {'codex': []},
             'adversarial_gate': 'on', 'polish_round': 'on', 'gate_prompt': 'no-such-prompt.md', 'max_plan_rounds': 9,
             'max_exec_rounds': 9, 'max_invocations': 9, 'timeout': 17, 'exec_turn_timeout': 999, 'max_rate_limit_wait': 5,
             'test_command': 'no-such-program test', 'reviewer_command': ['git log'], 'codex_bin': 'no-such-codex',
             'claude_bin': 'no-such-claude', 'gemini_bin': 'no-such-agy', 'author_subagents': 'off', 'lifecycle_mode': 'on',
             'docs_file': 'OTHER.md', 'docs_allowlist': ['OTHER.md'], 'skip_quality_polish': True, 'auto_commit': True,
             'external_delivery': True, 'safety_mode': 'strict', 'quality_writers': 'both', 'advisory_fix_round': True,
             'review_focus': 'other focus', 'review_style': 'other style', 'quality_focus': 'other quality',
             'extra_writable_roots': ['/no-such-root'], 'auto_split_rounds': True, 'auto_exec_rounds': 0,
             'usage_context': 'another context', 'host_tests': 'off', 'gate_recheck': 'off'}

    def test_profile_changes_nothing_on_a_saved_run(self):
        self.assertEqual(set(self.OTHER), rc.CONFIGURABLE_DESTS - {'host_test_max_load'})
        self.ok(self.go(*OFF), twl.DONE)
        config = self.state()['config']
        for key, value in self.OTHER.items():
            if key in config:
                self.assertNotEqual(config[key], value, key)
        workspace = self.workspace / '.review-loop'
        workspace.mkdir(exist_ok=True)
        (workspace / 'paired-session.json').write_text(json.dumps(self.OTHER))
        for action in ('resume', 'run'):
            result = self.ok(self.short(action), twl.DONE)
            self.assertNotIn('NOTE: the run keeps', result.stdout)
            self.assertNotIn('operator profile', result.stdout)
        self.assertEqual(self.state()['config'], config)
        (workspace / 'paired-session.json').unlink()
        operator = self.profile('ops.json', self.OTHER)
        for action in ('resume', 'run'):
            result = self.ok(self.short(action, '--config', str(operator)), twl.DONE)
            self.assertEqual(result.stdout.count('NOTE: the run keeps its own roles and limits'), 1, result.stdout)
            self.assertIn('--max-invocations', result.stdout)
        status = self.ok(self.short('status', '--config', str(operator)))
        json.loads(status.stdout)
        self.assertIn('NOTE: the run keeps its own', status.stderr)
        issued = self.ok(self.short('accept', '--intent-only', '--config', str(operator)))
        self.ok(self.shell(json.loads(issued.stdout)['next_command']), 'ACCEPTED')
        self.assertEqual(self.state()['config'], config)

    def test_a_run_dir_given_from_the_home_directory_restores_the_saved_run(self):
        self.run_dir = self.test_home / 'runs' / 'tilde'
        self.ok(self.go(*OFF, '--max-plan-rounds', '4'), twl.DONE)
        config = self.state()['config']
        home = {'HOME': str(self.test_home), 'USERPROFILE': str(self.test_home)}
        for action in ('run', 'resume'):
            self.ok(self.short(action, env=home, run_dir='~/runs/tilde'), twl.DONE)
        self.assertEqual(self.state()['config'], config)

    def test_the_commands_for_an_undelivered_note_deliver_it(self):
        flag = self.root / 'review-hold.flag'
        flag.write_text('hold\n')
        env = {'FAKE_EXEC_HOLD_IF_FILE': str(flag)}
        self.held(self.go(*OFF, '--exercise-revisions', env=env), 'HOLD: reviewer HOLD')
        flag.unlink()
        refused = self.held(self.short('resume', '--to-author'), 'needs an undelivered EXEC operator note')
        self.assertIn(rc.saved_command(self.run_dir.resolve(), 'note', '--text', '<what the author should do>'), refused.stdout)
        self.ok(self.short('note', '--text', 'keep the names'), 'NOTE: ')
        self.ok(self.short('resume'), twl.DONE)
        suggested = rc.saved_command(self.run_dir.resolve(), 'reject', '--text', '<rejection feedback>', '--intent-only')
        self.assertIn(suggested, self.ok(self.short('status')).stderr)
        self.assertIn(suggested, self.ok(self.short('status', '--brief')).stdout)
        self.assertIn(suggested, self.held(self.short('resume', '--to-author'), 'this run is DONE').stdout)
        issued = self.ok(self.shell(suggested.replace('<rejection feedback>', 'check the totals again')))
        before = len(self.state()['turns'])
        self.ok(self.shell(json.loads(issued.stdout)['next_command']), twl.DONE)
        author = self.state()['turns'][before]
        self.assertEqual((author['role'], author['phase'], author['operator_note_id']), ('author', 'EXEC', 'N001'))

    def test_config_missing_or_unreadable(self):
        self.ok(self.go(*OFF), twl.DONE)
        self.held(self.short('resume', '--config', str(self.root / 'absent.json')), '--config file does not exist')
        broken = self.root / 'broken.json'
        broken.write_text('{')
        self.ok(self.short('resume', '--config', str(broken)), 'NOTE: cannot read the profile', twl.DONE)
        unknown = self.profile('unknown.json', {'no_such_key': 1})
        self.ok(self.short('resume', '--config', str(unknown)), 'has unsupported keys', twl.DONE)

    def limit_seen(self, *extra):
        """The load limit and output of a `resume` up to the point where the coordinator would run."""
        seen, out = [], io.StringIO()
        with mock.patch.object(rc, '_execute_locked', side_effect=lambda args: seen.append(args.host_test_max_load) or 0), \
                mock.patch.dict(os.environ), contextlib.redirect_stdout(out):
            code = rc.main(['resume', '--run-dir', str(self.run_dir), *extra])
        self.assertEqual(code, 0, out.getvalue())
        return seen[0], out.getvalue()

    def test_load_limit_three_sources(self):
        started = self.profile('started.json', {'host_test_max_load': 3})
        self.ok(self.go(*OFF, '--config', str(started)), twl.DONE)
        self.assertEqual(self.state()['profile'], str(started.resolve()))
        self.assertEqual(self.limit_seen()[0], 3)
        self.assertEqual(self.limit_seen('--config', str(self.profile('seven.json', {'host_test_max_load': 7})))[0], 7)
        self.assertIsNone(self.limit_seen('--config', str(self.profile('none.json', {})))[0])

    def test_recorded_profile_gone_or_broken(self):
        started = self.profile('started.json', {'host_test_max_load': 3})
        self.ok(self.go(*OFF, '--config', str(started)), twl.DONE)
        for name, text in (('invalid', '{"host_test_max_load": -1}'), ('unreadable', '{'), ('gone', None)):
            with self.subTest(name):
                started.write_text(text) if text else started.unlink()
                limit, out = self.limit_seen()
                self.assertIsNone(limit)
                self.assertEqual(out.count('NOTE:'), 1, out)

    def test_workspace_profile_cannot_set_the_load_limit(self):
        self.ok(self.go(*OFF), twl.DONE)
        (self.workspace / '.review-loop').mkdir(exist_ok=True)
        path = self.workspace / '.review-loop' / 'mine.json'
        path.write_text('{"host_test_max_load": 1}')
        limit, out = self.limit_seen('--config', str(path))
        self.assertIsNone(limit)
        self.assertIn('operator-only', out)

    # --- O3 ----------------------------------------------------------------------------------------------------------------
    def test_printed_commands_run_as_printed(self):
        for name, flags, steps, reason in (('limit', AT_LIMIT, (A, 'approve'), LIMIT),
                                           ('stop-rule', OFF, (A, 'keep', 'keep', 'approve'), 'HOLD: ' + rc.STILL_OPEN_REASON)):
            with self.subTest(name):
                self.run_dir = self.root / name
                env = self.script(*steps)
                result = self.held(self.go(*flags, env=env), reason)
                if name == 'limit':
                    [command] = [line[len('COMMAND: '):] for line in result.stdout.splitlines() if line.startswith('COMMAND: ')]
                    self.is_short(command, 'resume')
                lines = self.choices()
                withdraw = next(line for line in lines if ' withdraw-findings ' in line)
                resume = lines[lines.index(withdraw) + 1]
                self.is_short(withdraw, 'withdraw-findings')
                self.is_short(resume, 'resume')
                issued = json.loads(self.ok(self.shell(withdraw, env)).stdout)
                bare = withdraw.replace(' --intent-only', '')
                refused = self.held(self.shell(bare, env), 'intent is stale or missing')
                again = refused.stdout.strip().split('run: ', 1)[1]
                self.is_short(again, 'withdraw-findings')
                self.ok(self.shell(again, env), 'WITHDRAWN')
                self.ok(self.shell(resume, env), twl.DONE)
                for tree_change in self.workspace.glob('*.py'):
                    tree_change.unlink()

    def test_the_starting_run_prints_short_commands_and_they_outlive_its_profile(self):
        started = self.profile('started.json', {'max_invocations': 40})
        env = self.script(A, 'approve')
        result = self.held(self.go(*AT_LIMIT, '--config', str(started), '--max-invocations', '41', env=env), LIMIT)
        [command] = [line[len('COMMAND: '):] for line in result.stdout.splitlines() if line.startswith('COMMAND: ')]
        saved_run = [line for line in self.choices() if ' run ' not in line]
        self.assertTrue(saved_run)
        for line in (command, *saved_run):
            self.assertNotIn('--config', line)
        started.unlink()
        resumed = self.ok(self.shell(command, env), twl.DONE)
        self.assertNotIn('NOTE: the run keeps', resumed.stdout)

    def test_waiver_summary_names_the_short_resume(self):
        state = {'status': 'HOLD', 'hold_reason': rc.TEST_EVIDENCE_STOPS[0], 'sequence': 4, 'waiver_awaiting_resume': ['R001', 4],
                 'operator_rulings': [{'id': 'R001', 'test_waiver': {'tree_sha256': 'a' * 64, 'test_command': 'true'}}]}
        self.assertEqual(rc.waiver_summary_lines(state, self.run_dir)[-1],
                         'COMMAND: ' + rc.saved_command(self.run_dir, 'resume'))

    @unittest.skipIf(rc.winplat.IS_WINDOWS, '--detach is POSIX only')
    def test_detach_names_short_commands_and_keeps_the_pid_receipt(self):
        record, _ = rc.detach_paths(self.run_dir)
        self.addCleanup(lambda: [path.unlink(missing_ok=True) for path in record.parent.glob(record.stem + '*')])
        self.ok(self.go(*OFF), twl.DONE)
        result = self.ok(self.short('resume', '--detach'))
        last = result.stdout.splitlines()[-1]
        self.assertRegex(last, r'^DETACHED: pid \d+; ')
        for command in (rc.saved_command(self.run_dir.resolve(), 'status', '--brief'),
                        rc.saved_command(self.run_dir.resolve(), 'stop')):
            self.assertIn(command, last)
        deadline = time.monotonic() + TIME_LIMIT
        while json.loads(record.read_text()).get('status') != 'exited' and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertEqual(json.loads(record.read_text())['exit_code'], 0)
        self.ok(self.shell(rc.saved_command(self.run_dir.resolve(), 'status', '--brief')))
        self.ok(self.shell(rc.saved_command(self.run_dir.resolve(), 'stop')))

    def test_stop_after_plan_survives_a_short_resume(self):
        env = self.script(A, 'approve', phase='PLAN')
        self.held(self.go(*OFF, '--stop-after-plan', '--max-plan-rounds', '1', env=env), 'HOLD: PLAN round limit reached')
        self.held(self.short('resume', '--add-rounds', '1', env=env), 'HOLD: ' + rc.PLAN_STOP_REASON)
        self.ok(self.short('resume', env=env), twl.DONE)

    def test_replanned_run_short_and_entry_paths(self):
        started = self.profile('started.json', {'host_test_max_load': 1000})
        env = self.script(A, 'approve')
        self.held(self.go(*AT_LIMIT, '--config', str(started), env=env), LIMIT)
        (self.workspace / '.review-loop').mkdir(exist_ok=True)
        (self.workspace / '.review-loop' / 'paired-session.json').write_text('{"codex_bin": "no-such-codex"}')
        self.ok(self.short('note', '--replan', '--text', 'also reject floats'), 'REPLAN')
        self.assertEqual(self.state()['profile'], str(started.resolve()))
        self.ok(self.short('status'))
        self.ok(self.short('resume', env=env), twl.DONE)
        self.ok(self.short('resume', '--workspace', str(self.workspace), '--workitem', str(self.workitem), env=env), twl.DONE)
        self.ok(self.short('status', '--workspace', str(self.workspace), '--workitem', str(self.workitem)))

    def test_followup_command_keeps_the_saved_settings(self):
        named = {'author_effort': 'high', 'reviewer_effort': 'high', 'gate_effort': 'high', 'max_plan_rounds': 7,
                 'max_invocations': 70, 'review_focus': 'the profile focus'}
        operator = self.profile('ops.json', named)
        saved = ('--author-effort', 'medium', '--reviewer-effort', 'medium', '--gate-effort', 'medium',
                 '--max-plan-rounds', '3', '--max-invocations', '45', '--review-focus', 'the run focus')
        env = self.script(A, B, 'approve')
        self.held(self.go(*AT_LIMIT, '--config', str(operator), *saved, env=env), LIMIT)
        first = self.state()['config']
        self.held(self.short('resume', '--add-rounds', '1', env=env), LIMIT)   # the proposal now comes from a short command
        command = self.choices()
        [follow_up] = [line for line in command if ' run ' in line]
        clean = self.root / 'WORKITEM-next.md'
        for path in self.workspace.glob('*.py'):
            path.unlink()
        self.ok(self.shell(follow_up), twl.DONE)
        new = json.loads((self.run_dir.with_name(self.run_dir.name + '-followup') / 'state.json').read_text())['config']
        for key in ('author_effort', 'reviewer_effort', 'gate_effort', 'max_plan_rounds', 'max_exec_rounds', 'max_invocations',
                    'review_focus', 'auto_exec_rounds', 'author_model', 'test_command'):
            self.assertEqual(new[key], first[key], key)
        self.assertFalse(clean.exists())

    def test_followup_command_names_roles_and_the_given_config(self):
        co = rc.Coordinator(rc.parser().parse_args(self.command(*GATED)[2:]))
        co.state['config'].update(gate_vendor='claude', gate_model='claude-opus-5-5', gate_vendor_source='default',
                                  allowed_models={'claude': ['claude-opus-5-5']})
        line = co._followup_command(self.workitem, self.root / 'next')
        self.assertIn('--gate-vendor claude', line)
        self.assertNotIn('--config', line)
        self.assertEqual(co._profile_only_settings(), ['allowed_models'])
        operator = self.profile('ops.json', {'allowed_models': {'claude': ['claude-opus-5-5']}})
        co.args.config = str(operator)
        self.assertIn('--config ' + shlex.quote(str(operator.resolve())), co._followup_command(self.workitem, self.root / 'next'))

    def test_new_run_commands_name_the_work_item_id_agy_and_whole_lists(self):
        self.workitem.write_text('# WI-TITLE: toy\nCreate sum_ints.\n')
        co = rc.Coordinator(rc.parser().parse_args([*self.command(*GATED)[2:], '--wi', 'ITEM-7', '--reviewer-command', 'pwd',
                                                    '--reviewer-command', 'ls']))
        operator = self.profile('ops.json', {'reviewer_command': ['pwd']})
        co.args.config = str(operator)
        co.state.update(gemini_bin='/opt/agy')
        line = co._followup_command(self.workitem, self.root / 'next')
        for part in ('--wi ITEM-7', '--reviewer-command pwd --reviewer-command ls'):
            self.assertIn(part, line)
        self.assertNotIn('--gemini-bin', line)   # no role uses it
        operator.write_text(json.dumps({'reviewer_command': ['ls', 'pwd']}))
        co.state['work_item']['id'] = 'WI-TITLE'
        line = co._followup_command(self.workitem, self.root / 'next')
        self.assertNotIn('--reviewer-command', line)
        self.assertNotIn('--wi ', line)
        co.state['work_item']['id'] = 'ITEM-7'
        co.state['config']['reviewer_vendor'] = 'gemini'
        self.assertEqual(co._new_run_args(), ['--wi', 'ITEM-7', '--gemini-bin', '/opt/agy'])
        self.workitem.unlink()
        self.assertEqual(co._new_run_args()[:2], ['--wi', 'ITEM-7'])

    def test_successor_resumes_short(self):
        env = self.script(A, B, C)
        self.held(self.go(*GATED, '--max-exec-rounds', '1', '--auto-exec-rounds', '0', env=env), LIMIT)
        started = self.ok(self.short('note', '--scope-change', '--text', 'also reject floats'), 'Start: ')
        line = started.stdout.split('Start: ', 1)[1].splitlines()[0]
        successor = self.run_dir.with_name(self.run_dir.name + '-successor')
        parent, self.run_dir = self.run_dir, successor
        env = self.script(A, B, C)
        self.held(self.shell(line, env), LIMIT)
        self.assertEqual(self.state()['supersedes'], str(parent.resolve()))
        self.held(self.short('resume', env=env), LIMIT)
        self.ok(self.short('queue-gate', '--gate-vendor', 'codex', '--gate-model', 'gpt-6-luna'), 'QUEUED:')

    def test_queue_gate_short_while_the_lease_is_held(self):
        self.held(self.go(*GATED, '--max-exec-rounds', '1', '--auto-exec-rounds', '0', env=self.script(A)), LIMIT)
        before = (self.run_dir / 'state.json').read_bytes()
        with rc.run_lease(self.run_dir):
            self.ok(self.short('queue-gate', '--gate-vendor', 'codex', '--gate-model', 'gpt-6-luna'), 'QUEUED:')
        self.assertEqual((self.run_dir / 'state.json').read_bytes(), before)

    # --- compatibility ------------------------------------------------------------------------------------------------------
    def test_run_saved_by_the_last_release(self):
        self.ok(self.go(*OFF), twl.DONE)
        state = self.state()
        self.assertNotIn('profile', state)
        self.assertNotIn('stop_after_plan', state)
        result = self.ok(self.short('resume'), twl.DONE)
        self.assertNotIn('load limit', result.stdout)
        self.assertIsNone(self.limit_seen()[0])

    def test_long_arguments_and_last_line_still_work(self):
        self.ok(self.go(*OFF), twl.DONE)
        result = self.ok(self.go(*OFF, action='resume'), twl.DONE)
        self.assertEqual(result.stdout.splitlines()[-1], twl.DONE)
        self.assertEqual(self.ok(self.short('resume')).stdout.splitlines()[-1], twl.DONE)


if __name__ == '__main__':
    unittest.main()

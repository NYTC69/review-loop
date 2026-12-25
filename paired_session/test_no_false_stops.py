"""A check that only saw another process's change becomes a note: global config files (F1), credential variable names (F2),
role scratch folders (F3), a PLAN turn's tree change (F4), foreign files in the run directory (F5) and missing .gitignore
patterns (F6). Also the call cap (F7), the refusal of a configured command that names the run's own records and the PLAN
prompts that ask for no test run (F12)."""
import contextlib
import hashlib
import io
import itertools
import json
import os
import subprocess
import unittest
from unittest.mock import patch

from paired_session import test_real_coordinator as trc
from paired_session.test_wi_switch import CLAUDE_MODEL
from paired_session import test_worktree_lifecycle as twl

rc = trc.rc
OFF = ('--shadow', 'off', '--adversarial-gate', 'off')
ASKS = 'Run this test command exactly as written'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self.h = trc.coordinator_fixture(self)

    def state(self):
        return json.loads((self.h.run_dir / 'state.json').read_text())

    def quiet(self, function, *args, **kwargs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            value = function(*args, **kwargs)
        return value, out.getvalue()


class GlobalConfigTests(Base):
    def paths(self):
        return {label: rc.Path(row['path']) for label, row in rc.global_config_snapshot(self.h.test_home).items()}

    def test_f1_changes_never_stop_any_role(self):
        paths = self.paths()
        for key, content in (('codex_config', ''), ('claude_settings', '{}\n')):
            if not paths[key].exists():
                paths[key].parent.mkdir(parents=True, exist_ok=True)
                paths[key].write_text(content)
        result = self.h.run_coordinator('--shadow', 'on', '--exercise-revisions', env={
            'FAKE_APPEND_EVERY_TURN': os.pathsep.join(str(paths[key]) for key in ('codex_config', 'claude_settings'))})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        turns = self.state()['turns']
        self.assertEqual({turn['role'] for turn in turns}, {'author', 'reviewer', 'shadow', 'gate'})
        self.assertEqual(result.stdout.count('NOTE: global config changed'), len(turns))
        for turn in turns:
            self.assertIn('answer', turn)
            self.assertNotIn('error', turn)
            self.assertEqual(turn['global_config_changes']['changed'], ['claude_settings', 'codex_config'], turn['role'])
            self.assertEqual(set(turn['global_config_before']), set(paths))
        for earlier, later in zip(turns, turns[1:]):
            self.assertEqual(later['global_config_changes']['before'], earlier['global_config_changes']['after'])

    def test_f1_codex_config_change_is_noted(self):
        result = self.h.run_coordinator(*OFF, env={'FAKE_GLOBAL_CONFIG_WRITE': '1'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('NOTE: global config changed during', result.stdout)
        self.assertIn('codex_config', result.stdout)

    def test_f1_config_missing_or_invalid_is_noted(self):
        for label, change in (('deleted', lambda path: path.unlink()), ('invalid', lambda path: path.write_text('{not json')),
                              ('created', lambda path: path.write_text('{}\n'))):
            with self.subTest(label):
                self.h.run_dir = self.h.root / label
                path = self.paths()['claude_plugins']
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('{}\n')
                if label == 'created':
                    path.unlink()
                co = self.h.coordinator()
                real = rc.wait_role_turn

                def changed(*args, **kwargs):
                    real(*args, **kwargs)
                    change(path)
                with patch.object(rc, 'wait_role_turn', side_effect=changed):
                    result, out = self.quiet(co._invoke_once, 'author', 'PLAN', 'Role: persistent. Phase: PLAN.', {})
                self.assertIn('answer', result)
                self.assertIn('NOTE: global config changed during the author turn: claude_plugins', out)
                changes = co.state['turns'][-1]['global_config_changes']
                self.assertNotEqual(changes['before']['claude_plugins']['sha256'], changes['after']['claude_plugins']['sha256'])
                self.quiet(co._invoke_once, 'author', 'PLAN', 'Role: persistent. Phase: PLAN.', {})
                self.assertEqual(co.state['turns'][-1]['global_config_changes']['before']['claude_plugins'],
                                 changes['after']['claude_plugins'])

    def uncertain(self, vendor, key, complete=False, **extra):
        """A run whose turn stopped uncertain, `key` changed since. complete=False is the record an earlier release saved."""
        path = self.paths()[key]
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{}\n')
        co = self.h.coordinator('--author-vendor', vendor)
        receipt = {'sequence': 1, 'pid': 987654321, 'role': 'author', 'vendor': vendor, 'phase': 'EXEC',
                   'workspace': str(self.h.workspace), 'global_codex_home': str(co.global_codex_home),
                   'global_config_home': str(co.global_config_home)}
        snapshot = rc.global_config_snapshot(co.global_config_home, co.global_codex_home)
        if complete:
            receipt['global_config_before'] = snapshot
        receipt[f'global_{vendor}_before'] = {label: row['sha256'] for label, row in snapshot.items() if label.startswith(vendor)}
        co.state.update(status='HOLD', uncertain_active=receipt, **extra)
        co.save()
        co.args.action = 'resume'
        path.write_bytes(path.read_bytes() + b'\n')
        return co

    def test_f1_uncertain_recovery_is_noted(self):
        for vendor, key, complete in (('codex', 'codex_config', False), ('claude', 'claude_settings', False),
                                      ('codex', 'claude_settings', True), ('codex', 'claude_plugins', True),
                                      ('claude', 'codex_config', True)):
            with self.subTest(vendor=vendor, key=key):
                self.h.run_dir = self.h.root / f'recover-{vendor}-{key}'
                co = self.uncertain(vendor, key, complete, hold_reason='uncertain CLI turn')
                changed_to = sha(self.paths()[key])
                with patch('os.killpg', side_effect=ProcessLookupError), patch.object(co, 'drive', return_value='ACTIVE'):
                    status, out = self.quiet(co.resume, retry_uncertain=True)
                self.assertEqual(status, 'ACTIVE')
                self.assertEqual(out.count('NOTE: global config changed'), 1, out)
                self.assertIn(f'during the uncertain {vendor} turn: {key}', out)
                changes = co.state['abandoned_turns'][0]['global_config_changes']
                self.assertEqual((changes['changed'], changes['after'][key]['sha256']), ([key], changed_to))
                self.assertNotEqual(changes['before'][key]['sha256'], changed_to)
                _, out = self.quiet(co._invoke_once, 'author', 'PLAN', 'Role: persistent. Phase: PLAN.', {})
                self.assertNotIn('global config', out)
                self.assertEqual(co.state['turns'][-1]['global_config_changes']['before'][key]['sha256'], changed_to)

    def test_f1_old_state_and_option_are_accepted(self):
        old = 'global Codex config changed during uncertain turn; inspect, then resume --acknowledge-codex-trust run'
        co = self.uncertain('codex', 'codex_config', hold_reason=old, recovery_config_hashes={'codex_config': 'x'},
                            claude_uncertain_config_change={'sequence': 1}, codex_trust_acknowledgments=[])
        co.args.acknowledge_codex_trust = self.h.run_dir.name
        with patch('os.killpg', side_effect=ProcessLookupError), patch.object(co, 'drive', return_value='ACTIVE'):
            self.assertEqual(co.resume(), 'HOLD')
            self.assertIn('resume --retry-uncertain', co.state['hold_reason'])
            self.assertEqual(co.resume(retry_uncertain=True), 'ACTIVE')
        args = self.h.command('--acknowledge-codex-trust', 'run')
        args[2] = 'resume'
        result = subprocess.run(args, cwd=self.h.root, text=True, capture_output=True)
        self.assertIn(rc.ACKNOWLEDGE_IGNORED_NOTE, result.stdout)


class EnvNameTests(unittest.TestCase):
    ON = ('--lifecycle-mode', 'on')
    ADDED, REMOVED = 'NFS_ADDED_TOKEN', 'NFS_REMOVED_TOKEN'

    def denied(self, state):
        return rc.manifest_env_names(state['role_dispatch_manifest'])

    def setUp(self):
        self.h = trc.coordinator_fixture(self)
        (self.h.workspace / '.gitignore').write_text(twl.COVERING_GITIGNORE)
        subprocess.run(['git', 'commit', '-qam', 'ignore'], cwd=self.h.workspace, check=True)

    def state(self):
        return json.loads((self.h.run_dir / 'state.json').read_text())

    def test_f2_env_names_rebind(self):
        with patch.dict(os.environ, {self.REMOVED: 'x'}):
            os.environ.pop(self.ADDED, None)
            started = self.h.run_coordinator(*self.ON, '--stop-after-plan')
            self.assertIn('HOLD', started.stdout, started.stdout + started.stderr)
            del os.environ[self.REMOVED]
            os.environ[self.ADDED] = 'y'
            resumed = self.h.run_operator_action('resume', *self.ON)
            self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
            notes = [line for line in resumed.stdout.splitlines() if 'credential env-var names' in line]
            self.assertEqual(len(notes), 1, resumed.stdout)
            self.assertIn(f'added: {self.ADDED}; removed: {self.REMOVED}', notes[0])
            state = self.state()
            self.assertIn(self.ADDED, self.denied(state))
            self.assertNotIn(self.REMOVED, self.denied(state))
            again = self.h.run_operator_action('resume', *self.ON)
            self.assertNotIn('credential env-var names', again.stdout)

    def test_f2_new_name_together_with_a_moved_install_rebinds(self):
        os.environ.pop(self.ADDED, None)
        started = self.h.run_coordinator(*self.ON, '--stop-after-plan')
        self.assertIn('HOLD', started.stdout, started.stdout + started.stderr)
        state = self.state()
        manifest = state['role_dispatch_manifest']
        installed, manifest['agents_dir'] = manifest['agents_dir'], str(self.h.root / 'old-install' / 'agents')
        state['role_dispatch_manifest_sha256'] = hashlib.sha256(json.dumps(
            manifest, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        (self.h.run_dir / 'state.json').write_text(json.dumps(state))
        with patch.dict(os.environ, {self.ADDED: 'y'}):
            resumed = self.h.run_operator_action('resume', *self.ON)
        self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        self.assertIn(f'added: {self.ADDED}; removed: none', resumed.stdout)
        self.assertEqual(self.state()['role_dispatch_manifest']['agents_dir'], installed)

    def test_f2_always_denied_name_is_noted_when_it_comes_and_goes(self):
        secret = 'value-never-printed'
        os.environ.pop('GH_TOKEN', None)
        co = self.h.coordinator('--author-vendor', 'claude')
        outputs = []
        for present in (False, True, True, False, False):
            with patch.dict(os.environ, {'GH_TOKEN': secret} if present else {}):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    co._invoke_once('author', 'PLAN', 'Role: persistent. Phase: PLAN.', {})
                denied = co._claude_sandbox_settings('author')['sandbox']['credentials']['envVars']
                self.assertIn({'name': 'GH_TOKEN', 'mode': 'deny'}, denied)
            outputs.append([line for line in out.getvalue().splitlines() if 'credential env-var names' in line])
            self.assertNotIn(secret, out.getvalue())
        self.assertEqual([len(lines) for lines in outputs], [0, 1, 0, 1, 0], outputs)
        self.assertIn('added: GH_TOKEN; removed: none', outputs[1][0])
        self.assertIn('added: none; removed: GH_TOKEN', outputs[3][0])
        self.assertNotIn(secret, (self.h.run_dir / 'state.json').read_text())

    def test_f2_env_names_rebind_together_with_a_vendor_switch(self):
        with patch.dict(os.environ, {self.REMOVED: 'x'}):
            os.environ.pop(self.ADDED, None)
            started = self.h.run_coordinator(*self.ON, '--stop-after-plan')
            self.assertIn('HOLD', started.stdout, started.stdout + started.stderr)
            del os.environ[self.REMOVED]
            os.environ[self.ADDED] = 'y'
            switch = ('--gate-vendor', 'claude', '--gate-model', CLAUDE_MODEL)
            resumed = self.h.run_operator_action('resume', *self.ON, *switch)
            self.assertIn(twl.DONE, resumed.stdout, resumed.stdout + resumed.stderr)
            self.assertEqual(resumed.stdout.count('credential env-var names'), 1, resumed.stdout)
            self.assertIn(f'added: {self.ADDED}; removed: {self.REMOVED}', resumed.stdout)
            state = self.state()
            self.assertEqual(state['config']['gate_vendor'], 'claude')
            self.assertIn(self.ADDED, self.denied(state))
            self.assertNotIn(self.REMOVED, self.denied(state))
            again = self.h.run_operator_action('resume', *self.ON)
            self.assertNotIn('credential env-var names', again.stdout)

    def test_f2_windows_drops_new_name(self):
        real = rc.Coordinator._leave_out_new_env_names

        def on_windows(co, env):
            with patch.object(rc.winplat, 'IS_WINDOWS', True):
                real(co, env)
        with patch.dict(os.environ, {self.REMOVED: 'x'}):
            os.environ.pop(self.ADDED, None)
            self.h.coordinator().save()
            os.environ[self.ADDED] = 'y'
            for resume in range(2):   # the saved run keeps what was there at its start
                co = rc.Coordinator(rc.parser().parse_args(
                    ['resume', '--workspace', str(self.h.workspace), '--workitem', str(self.h.workitem), '--run-dir',
                     str(self.h.run_dir), '--codex-bin', str(self.h.fake_codex_cli()), '--claude-bin', str(self.h.fake_claude_cli())]))
                for role, phase in (('author', 'PLAN'), ('reviewer', 'PLAN'), ('shadow', 'EXEC'), ('gate', 'EXEC')):
                    with self.subTest(resume=resume, role=role):
                        seen = []

                        def spawn(command, name, **kwargs):
                            seen.append(kwargs['env'])
                            raise OSError('captured')
                        with patch.object(rc.winplat, 'spawn_group', side_effect=spawn), \
                                patch.object(rc.Coordinator, '_leave_out_new_env_names', autospec=True, side_effect=on_windows), \
                                contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(Exception, 'captured'):
                            co._invoke_once(role, phase, f'Role: {role}. Phase: {phase}.', rc.review_schema(),
                                            fresh=role in ('shadow', 'gate'))
                        self.assertEqual((self.ADDED in seen[0], self.REMOVED in seen[0]), (False, True))
                co.save()


class ScratchAndRunDirTests(Base):
    def reviewer(self, during):
        co = self.h.coordinator('--reviewer-vendor', 'codex')
        co.state['config']['workitem_reviewer_commands'] = []
        real = rc.wait_role_turn
        scratch = []

        def wait(process, prompt, path, timeout, receipt, job):
            real(process, prompt, path, timeout, receipt, job)
            scratch.append(rc.Path(receipt['environment_overrides']['TMPDIR']))
            during(co, scratch[-1])
        with patch.object(rc, 'wait_role_turn', side_effect=wait):
            result, _ = self.quiet(co.invoke, 'reviewer', 'PLAN', 'Role: reviewer, persistent. Phase: PLAN.', rc.review_schema())
        return co, result, scratch

    def next_turn(self, co):
        result, _ = self.quiet(co.invoke, 'reviewer', 'PLAN', 'Role: reviewer, persistent. Phase: PLAN.', rc.review_schema())
        self.assertIn('answer', result)
        return rc.Path(co.state['turns'][-1]['environment_overrides']['TMPDIR'])

    def test_f3_scratch_oddities_do_not_fail_the_turn(self):
        target = self.h.root / 'kept.txt'
        target.write_text('kept\n')

        def odd(co, scratch):
            os.link(target, scratch / 'linked')
            (scratch / 'closed').mkdir()
            (scratch / 'closed' / 'f').write_text('x')
            os.chmod(scratch / 'closed', 0)
            os.chmod(scratch, 0o500)
        co, result, scratch = self.reviewer(odd)
        self.assertIn('answer', result)
        self.assertIn('linked', co.state['turns'][-1]['scratch_entries'])
        self.assertFalse(scratch[0].exists())
        self.assertEqual((target.read_text(), target.stat().st_nlink), ('kept\n', 1))
        self.assertNotEqual(self.next_turn(co), scratch[0])
        self.assertEqual(co.state['turns'][-1]['scratch_entries'], [])

    def test_f5_foreign_file_is_ignored(self):
        def foreign(co, scratch):
            (co.run_dir / 'somebody.txt').write_text('new')
            (co.evidence / 'somebody.txt').write_text('new')
            (co.run_dir / 'other.txt').write_text('changed')
            os.utime(co.evidence / 'kept.txt', (0, 0))
            os.chmod(co.evidence / 'kept.txt', 0o400)
        co = self.h.coordinator('--reviewer-vendor', 'codex')
        co.evidence.mkdir(exist_ok=True)
        (co.evidence / 'kept.txt').write_text('kept')
        (co.run_dir / 'other.txt').write_text('before')
        with patch.object(self.h, 'coordinator', return_value=co):
            _, result, _ = self.reviewer(foreign)
        self.assertIn('answer', result)
        self.next_turn(co)
        self.assertEqual((co.run_dir / 'somebody.txt').read_text(), 'new')

    def test_f5_coordinator_state_change_still_stops(self):
        def hard_link(record, scratch):
            os.link(record, scratch / 'alias')
            (scratch / 'alias').write_text('forged')

        def linked_folder(record, scratch):
            os.symlink(record.parent, scratch / 'folder')
            (scratch / 'folder' / record.name).unlink()
        cases = [('rewritten', lambda path, scratch: path.write_text('forged')),
                 ('removed', lambda path, scratch: path.unlink()), ('hard-link', hard_link)]
        if not rc.winplat.IS_WINDOWS:   # a symbolic link needs a privilege there
            cases.append(('linked-folder', linked_folder))
        for label, change in cases:
            with self.subTest(label):
                self.h.run_dir = self.h.root / label
                first = self.h.coordinator('--reviewer-vendor', 'codex')
                first.evidence.mkdir(exist_ok=True)
                (first.evidence / 'record.json').write_text('{}')
                with self.assertRaisesRegex(RuntimeError, 'changed run-dir files during its turn: .*record.json'):
                    self.reviewer(lambda co, scratch: change(co.evidence / 'record.json', scratch))


class PlanTests(Base):
    def test_f4_plan_tree_change_is_noted(self):
        names = [f'module_{index:02d}.txt' for index in range(21)]
        for name in names:
            (self.h.workspace / name).write_text('base\n')
        for command in (['git', 'add', *names], ['git', 'commit', '-qm', 'modules']):
            subprocess.run(command, cwd=self.h.workspace, check=True)
        result = self.h.run_coordinator(*OFF, env={'FAKE_PLAN_APPEND': os.pathsep.join(names)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [note] = [line for line in result.stdout.splitlines() if 'during the PLAN author turn' in line]
        self.assertTrue(note.endswith('(nothing is undone): ' + ', '.join(names)), note)
        state = self.state()
        self.assertEqual(state['plan_tree_changes'], names)
        for name in names:
            self.assertEqual((self.h.workspace / name).read_text(), 'base\nchanged during plan\n')
        state['plan_tree_changes'].append('not-delivered.txt')
        (self.h.run_dir / 'state.json').write_text(json.dumps(state))
        accepted = self.h.run_operator_action('accept', *OFF)
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        report = (self.h.run_dir / 'delivery-report.md').read_text(encoding='utf-8')
        [line] = [line for line in report.splitlines() if 'PLAN 作者回合期间' in line]
        for name in names:
            self.assertIn(name, line)
        self.assertNotIn('not-delivered.txt', line)

    def test_f12_plan_and_exec_prompts(self):
        for mode in ('auto', 'only', 'off'):
            with self.subTest(mode):
                self.h.run_dir = self.h.root / ('prompts-' + mode)
                result = self.h.run_coordinator('--host-tests', mode, '--adversarial-gate', 'off', '--shadow', 'on')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                prompts = {path.name: path.read_text(encoding='utf-8')
                           for path in (self.h.run_dir / 'evidence').glob('*.prompt.txt')}
                pick = lambda phase, role: [text for name, text in sorted(prompts.items()) if f'-{phase}-{role}.' in name]
                argv = self.h.command('--host-tests', mode, '--adversarial-gate', 'off', '--shadow', 'on')[2:]
                argv[0] = 'resume'
                co = rc.Coordinator(rc.parser().parse_args(argv))
                co.state['phase'] = 'PLAN'   # a PLAN shadow, built and dispatched as the run would
                shadow = co._shadow_prompt_parts(rc.git_snapshot(co.workspace)[0])
                self.quiet(co._invoke_once, 'shadow', 'PLAN', shadow, rc.review_schema(), fresh=True)
                [path] = (self.h.run_dir / 'evidence').glob('*-plan-shadow.prompt.txt')
                prompts[path.name] = path.read_text(encoding='utf-8')
                for role in ('reviewer', 'shadow'):
                    plan, review = pick('plan', role), pick('exec', role)
                    self.assertTrue(plan and review, sorted(prompts))
                    for text in plan:
                        self.assertIn(rc.PLAN_TEST_RULE, text)
                        self.assertIn(rc.PLAN_MATRIX_RULE, text)
                        for absent in ('- python3 -m unittest', ASKS, rc.HOST_TEST_PROMPT_END,
                                       'current implementation handles every scenario matrix row'):
                            self.assertNotIn(absent, text)
                    for text in review:
                        self.assertNotIn(rc.PLAN_TEST_RULE, text)
                        self.assertIn('python3 -m unittest', text)
                        self.assertIn('current implementation handles every scenario matrix row', text)
                        self.assertEqual(rc.HOST_TEST_PROMPT_END in text, mode != 'off')


class SecurityPreflightTests(Base):
    number = itertools.count()

    def preflight(self, document, returncode, raw=None):
        """raw replaces the report the script writes; an empty one means that it wrote none."""
        self.h.run_dir = self.h.root / f'preflight-{next(self.number)}'
        co = self.h.coordinator()
        baseline = self.h.root / 'baseline.json'
        baseline.write_text('{}')
        co.evidence.mkdir(exist_ok=True)
        co.state['lifecycle'] = {'security_baseline': {'path': str(baseline), 'sha256': sha(baseline)}}

        def script(name, *args):
            if name == 'security_preflight.py':
                if raw != '':
                    rc.Path(args[args.index('--output') + 1]).write_text(json.dumps(document) if raw is None else raw)
                return subprocess.CompletedProcess([], returncode, '', '')
            return subprocess.CompletedProcess([], 0, '', '')
        with patch.object(co, '_security_script', side_effect=script):
            result = co._security_preflight('request')
        _, out = self.quiet(co._note_ignore_gaps, result)
        return co, result, out

    GAP = {'status': 'review-required', 'coverage_complete': True, 'ignore_coverage': [{'category': 'keys', 'covered': False}],
           'findings': []}

    def test_f6_gap_is_a_report_line(self):
        co, result, out = self.preflight(self.GAP, 1)
        self.assertIsNone(result['reason'])
        self.assertIn('NOTE: .gitignore does not cover: keys', out)
        self.assertEqual(co.state['lifecycle']['security_ignore_gaps'], ['keys'])
        co.state['finding_ledger'] = []
        self.assertIn('.gitignore 未覆盖：keys', rc.review_report.delivery_section(co.state))

    def test_f6_scan_failure_still_stops(self):
        for document, code in (({}, 3), ({**self.GAP, 'status': 'stale', 'coverage_complete': False}, 1),
                               ({**self.GAP, 'status': 'incomplete'}, 3), ({**self.GAP, 'coverage_complete': False}, 1)):
            with self.subTest(document=document, code=code):
                self.assertIsNotNone(self.preflight(document, code)[1]['reason'])
        for label, code, raw in (('unreadable report', 0, '{not json'), ('no report', 1, ''), ('script failed', 2, '')):
            with self.subTest(label):
                self.assertIsNotNone(self.preflight(self.GAP, code, raw)[1]['reason'])

    def test_f6_a_run_with_a_gap_completes_security_and_reports_it(self):
        result = self.h.run_coordinator('--lifecycle-mode', 'on')
        self.assertIn(twl.DONE, result.stdout, result.stdout + result.stderr)
        self.assertIn('NOTE: .gitignore does not cover: ', result.stdout)
        gaps = json.loads((self.h.run_dir / 'state.json').read_text())['lifecycle']['security_ignore_gaps']
        self.assertTrue(gaps)
        accepted = self.h.run_operator_action('accept', '--lifecycle-mode', 'on')
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        report = (self.h.run_dir / 'delivery-report.md').read_text(encoding='utf-8')
        self.assertIn('.gitignore 未覆盖：' + '、'.join(gaps)[:20], report)

    def test_f6_finding_still_stops(self):
        document = {**self.GAP, 'status': 'blocked', 'findings': [{'rule': 'jwt', 'path': 'a.py', 'line': 1}]}
        self.assertIn('jwt in a.py', self.preflight(document, 1)[1]['reason'])


class CapAndCommandTests(Base):
    def test_f7_default_cap_new_and_saved_run(self):
        self.assertEqual(self.h.coordinator().state['config']['max_invocations'], 45)
        self.h.run_dir = self.h.root / 'saved'
        held = self.h.run_coordinator(*OFF, '--stop-after-plan', '--max-invocations', '25')
        self.assertIn('HOLD', held.stdout, held.stdout + held.stderr)
        resumed = self.h.run_operator_action('resume', *OFF)
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        self.assertEqual(self.state()['config']['max_invocations'], 25)

    def test_f10_configured_command_refusal(self):
        run_dir, workspace = self.h.run_dir, self.h.workspace
        relative = os.path.relpath(run_dir.resolve(), workspace.resolve()).replace(os.sep, '/')
        for command, label in ((f'/bin/bash {run_dir}/evidence/x.sh', 'evidence directory'),
                               (f'pytest > {relative}/evidence/out', 'evidence directory'),
                               (f'cat {relative}/rounds/x.md', 'review output directory')):
            with self.subTest(command=command):
                self.assertIn(f'names a protected path ({label})', rc.configured_command_issue(workspace, run_dir, [command]))
        self.assertIsNone(rc.configured_command_issue(workspace, run_dir, [
            'python3 -m unittest', 'pytest tests/evidence/', f'cat {run_dir}/evidence-notes']))
        command = f'python3 -m unittest > {relative}/evidence/out'
        result = self.h.run_coordinator('--test-command', command)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(f'REFUSED: configured command {command!r} names a protected path', result.stdout)
        self.assertFalse((run_dir / 'state.json').exists())


if __name__ == '__main__':
    unittest.main()

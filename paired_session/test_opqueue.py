"""WI-OPQUEUE: an operator note at a PLAN round-limit HOLD, and a gate change queued while the run is working."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from paired_session import gate_queue
from paired_session import test_worktree_lifecycle as twl
from paired_session import test_wi_switch as switch
from paired_session import timeout_scale as tsc
from paired_session.test_v317g1 import digest

rc, DONE = twl.rc, twl.DONE
SAVED_VENDOR, QUEUED_VENDOR = rc.VENDORS[:2]   # the vendor of the harness's author and gate, and the one most tests queue
SAVED_MODEL, QUEUED_MODEL = 'gpt-6.1-sol', switch.CLAUDE_MODEL
OTHER_MODEL = switch.OTHER_CLAUDE   # a second model of the queued vendor
THIRD_MODEL = rc.VENDOR_MODEL_PREFIXES[QUEUED_VENDOR] + 'haiku-5-5'
GEMINI_MODEL = 'gemini-3.8-flash-medium'
SHORT = ('--shadow', 'off')
OFF = ('--lifecycle-mode', 'off', *SHORT)
ON = ('--lifecycle-mode', 'on', *SHORT)
TO_QUEUED = ('--gate-vendor', QUEUED_VENDOR, '--gate-model', QUEUED_MODEL)
TO_SAVED = ('--gate-vendor', SAVED_VENDOR, '--gate-model', SAVED_MODEL)
TO_GEMINI = ('--gate-vendor', 'gemini', '--gate-model', GEMINI_MODEL)
NOTE = 'Reject bool explicitly before the integer check.'
CLARIFICATION = '## Operator in-scope clarification [N001]'
LIMIT = 'PLAN round limit reached'
PLAN_LIMIT = ('--exercise-revisions', '--max-plan-rounds', '1')
posix_only = unittest.skipIf(os.name == 'nt', 'gemini roles and execute bits are POSIX only')


class Crash(BaseException):
    """Stands for a killed coordinator: no handler of the run sees it."""


class OpQueueTests(unittest.TestCase):
    locals().update({name: getattr(switch.VendorSwitchTests, name)
                     for name in ('fake_agy', 'agy_copy', 'write_profile', 'base_tree_run')})

    def setUp(self):
        self.h = twl.WorktreeLifecycleActivationTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.addCleanup(self.h.tearDown)
        env = patch.dict(os.environ, {'FAKE_CODEX_LONG': 'yield'})   # a reviewer of the saved vendor reports the configured test
        env.start()
        self.addCleanup(env.stop)

    # ---- helpers ----
    def state(self):
        return json.loads((self.h.run_dir / 'state.json').read_text())

    def state_bytes(self):
        return (self.h.run_dir / 'state.json').read_bytes()

    @property
    def queue(self):
        return self.h.run_dir / gate_queue.NAME

    def argv(self, action, *extra):
        """The harness command without its --gate-effort: an explicit gate flag on resume clears a queued change."""
        argv = self.h.command(*extra)[2:]
        at = argv.index('--gate-effort')
        del argv[at:at + 2]
        if action == 'queue-gate':   # it refuses every flag it does not use
            for flag in (*(f'--{vendor}-bin' for vendor in (SAVED_VENDOR, QUEUED_VENDOR)), '--timeout', '--author-effort',
                         '--reviewer-effort', '--test-command', '--lifecycle-mode', '--shadow'):
                while flag in argv:
                    at = argv.index(flag)
                    del argv[at:at + 2]
        return [action, *argv[1:]]

    def main(self, action, *extra, env=None, drive=None):
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env or {}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                contextlib.ExitStack() as stack:
            if drive is not None:
                stack.enter_context(patch.object(rc.Coordinator, 'drive', autospec=True, side_effect=drive))
            code = rc.main(self.argv(action, *extra))
        self.err = err.getvalue()
        return code, out.getvalue()

    def ok(self, result, text='', code=0):
        self.assertEqual(result[0], code, result[1])
        self.assertIn(text, result[1])
        return result[1]

    def held_run(self, *flags):
        """A run at a HOLD before any turn."""
        argv = self.argv('run', *flags)
        co = rc.Coordinator(rc.configure_parser(rc.parser(), argv).parse_args(argv))
        co.hold('test hold')
        return co

    def prompt(self, turn):
        name = f"{turn['sequence']:03d}-{turn['phase'].lower()}-{turn['role']}.prompt.txt"
        return (self.h.run_dir / 'evidence' / name).read_text()

    def gates(self):
        return [turn for turn in self.state()['turns'] if turn['role'] == 'gate']

    def assert_gate(self, vendor, model):
        self.assertEqual([(turn['vendor'], turn['model']) for turn in self.gates()], [(vendor, model)])
        config = self.state()['config']
        self.assertEqual((config['gate_vendor'], config['gate_model']), (vendor, model))

    def assert_not_applied(self, output, *problems):
        """The HOLD of a queued change that cannot be applied: nothing dispatched, changed or dropped."""
        state = self.state()
        self.assertEqual(state['status'], 'HOLD')
        for text in ('queued gate change (', 'no gate turn was dispatched', 'run resume to apply it',
                     'resume --gate-vendor VENDOR --gate-model MODEL', *problems):
            self.assertIn(text, state['hold_reason'])
        self.assertEqual(self.gates(), [])
        self.assertTrue(self.queue.exists())
        self.assertNotIn('gate_queue_settled', state)
        return state

    def plan_limit_hold(self, *flags):
        code, output = self.main('run', *flags, *PLAN_LIMIT, '--auto-split-rounds', 'false')
        self.assertEqual((code, output.strip().splitlines()[-1]), (2, 'HOLD: ' + LIMIT), output)
        return self.state()

    # ---- the note at a PLAN round-limit HOLD ----
    def test_plan_limit_note_is_delivered_once_with_the_findings(self):
        for flags in (OFF, ON):
            with self.subTest(flags=flags):
                self.base_tree_run('note-' + flags[1])
                env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md'}
                before = self.plan_limit_hold(*flags)
                output = self.ok(self.main('note', *flags, '--text', NOTE), 'N001 queued')
                self.assertIn('the next PLAN author turn after resume --add-rounds N', output)
                self.ok(self.main('status', *flags, '--brief'), 'the next PLAN author turn after resume --add-rounds N')
                self.ok(self.main('status', *flags))
                self.assertIn('the next PLAN author turn after resume --add-rounds N', self.err)
                self.ok(self.main('resume', *flags, *PLAN_LIMIT, '--add-rounds', '1', env=env), DONE)
                state = self.state()
                turns = state['turns'][len(before['turns']):]
                self.assertEqual((turns[0]['role'], turns[0]['phase'], turns[0]['operator_note_id']), ('author', 'PLAN', 'N001'))
                prompt = self.prompt(turns[0])
                self.assertEqual(prompt.count(NOTE), 1)
                self.assertIn(CLARIFICATION, prompt)
                self.assertIn(before['finding_ledger'][0]['id'], prompt)
                self.assertFalse([turn for turn in turns[1:] if CLARIFICATION in self.prompt(turn)])
                self.assertEqual(state['operator_notes'][0]['status'], 'delivered')

    def withdraw(self, *flags):
        finding = self.state()['finding_ledger'][0]['id']
        ruling = (*flags, '--finding', finding, '--reason', 'The approved behavior stays.')
        intent = self.ok(self.main('withdraw-findings', *ruling, '--intent-only'))
        self.ok(self.main('withdraw-findings', *ruling, '--expect', json.loads(intent)['digest']), 'WITHDRAWN')

    def test_plan_limit_note_reaches_exec_after_withdrawal(self):
        before = self.plan_limit_hold(*OFF)
        self.ok(self.main('note', *OFF, '--text', NOTE))
        self.withdraw(*OFF, *PLAN_LIMIT)
        self.ok(self.main('resume', *OFF, *PLAN_LIMIT), DONE)
        state = self.state()
        turns = state['turns'][len(before['turns']):]
        self.assertEqual([(turn['role'], turn['phase']) for turn in turns[:2]], [('reviewer', 'PLAN'), ('author', 'EXEC')])
        self.assertEqual(turns[1]['operator_note_id'], 'N001')
        self.assertEqual([turn['sequence'] for turn in turns if CLARIFICATION in self.prompt(turn)], [turns[1]['sequence']])
        self.assertNotIn('pending_operator_note_id', state)

    def test_plan_limit_note_survives_stop_after_plan(self):
        self.plan_limit_hold(*OFF)
        self.ok(self.main('note', *OFF, '--text', NOTE))
        self.withdraw(*OFF, *PLAN_LIMIT)
        self.ok(self.main('resume', *OFF, *PLAN_LIMIT, '--stop-after-plan'), rc.PLAN_STOP_REASON, code=2)
        [note] = self.state()['operator_notes']
        self.assertEqual((note['status'], note['target_phase'], note['retargeted_from']), ('pending', 'EXEC', 'PLAN'))
        self.ok(self.main('status', *OFF, '--brief'), 'the next EXEC author turn')
        self.ok(self.main('resume', *OFF, *PLAN_LIMIT), DONE)
        self.assertEqual(self.state()['operator_notes'][0]['status'], 'delivered')

    def test_other_plan_reviewer_holds_still_refuse(self):
        co = self.held_run(*OFF)
        cases = (('another hold', {'plan_rounds': 1}, 'reviewer stopped'),
                 ('rounds used up, another hold', {'plan_rounds': 99, 'round_limit_hold': {
                     'phase': 'PLAN', 'hold_reason': LIMIT}}, 'reviewer stopped'))
        for name, fields, reason in cases:
            with self.subTest(name):
                co.state.update(phase='PLAN', next='reviewer', **fields)
                co.hold(reason)
                saved = self.state_bytes()
                self.ok(self.main('note', *OFF, '--text', NOTE), 'run is waiting for reviewer in PLAN', code=2)
                self.assertEqual(self.state_bytes(), saved)

    # ---- queue-gate: refusals ----
    def refused(self, message, *flags):
        saved = self.state_bytes()
        code, output = self.main('queue-gate', *flags)
        self.assertEqual(code, 2, output)
        self.assertIn('REFUSED: ', output)
        self.assertIn(message, output)
        self.assertFalse(self.queue.exists())
        self.assertEqual(self.state_bytes(), saved)

    def test_queue_gate_refusals_write_nothing(self):
        policy = self.h.root / 'operator.json'
        policy.write_text(json.dumps({'allowed_models': {SAVED_VENDOR: [SAVED_MODEL], QUEUED_VENDOR: [QUEUED_MODEL, OTHER_MODEL]}}))
        co = self.held_run(*OFF, '--config', str(policy), '--gate-vendor', QUEUED_VENDOR, '--gate-model', OTHER_MODEL)
        for message, flags in (
                ('needs --gate-vendor and --gate-model', ('--gate-vendor', QUEUED_VENDOR)),
                ('needs --gate-vendor and --gate-model', ('--gate-model', QUEUED_MODEL)),
                ('not a well-formed model id', ('--gate-vendor', QUEUED_VENDOR, '--gate-model', 'not a model')),
                ('not in allowed_models', ('--gate-vendor', QUEUED_VENDOR, '--gate-model', THIRD_MODEL)),
                ('--gemini-bin only with --gate-vendor gemini', (*TO_QUEUED, '--gemini-bin', 'agy')),
                (f'the author and the gate would both run {SAVED_VENDOR} {SAVED_MODEL}', TO_SAVED),
                ('workspace/workitem differs', (*TO_QUEUED, '--workitem', str(policy))),
                ('workspace/workitem differs', (*TO_QUEUED, '--workspace', str(self.h.root)))):
            with self.subTest(message=message, flags=flags):
                self.refused(message, *OFF, *flags)
        gate = {'sequence': 9, 'role': 'gate', 'phase': 'EXEC'}
        start = json.loads(json.dumps(co.state))
        for name, fields, message in (
                ('passed', {'gate_ran': True}, 'already been dispatched'),
                ('failed', {'turns': [{**gate, 'error': 'failed'}]}, 'already been dispatched'),
                ('interrupted', {'uncertain_active': gate}, 'already been dispatched'),
                ('archived', {'abandoned_turns': [gate]}, 'already been dispatched'),
                *((status, {'status': status}, 'this run has ended') for status in (
                    'DONE', 'ACCEPTED', 'CLOSED', 'REPORTED', 'ABORTED'))):
            with self.subTest(name):
                rc.atomic_json(self.h.run_dir / 'state.json', {**start, **fields})
                self.refused(message, *OFF, *TO_QUEUED)
        self.h.run_dir = self.h.root / 'open-policy'
        self.held_run(*OFF)
        self.refused('CLI alias', *OFF, '--gate-vendor', QUEUED_VENDOR, '--gate-model', 'sonnet')
        self.refused(f'does not belong to the {QUEUED_VENDOR} vendor', *OFF,
                     '--gate-vendor', QUEUED_VENDOR, '--gate-model', SAVED_MODEL)

    def test_flags_of_other_actions_are_refused_and_keep_the_queue(self):
        self.held_run(*OFF)
        self.refused('does not take --intent-only', *OFF, *TO_QUEUED, '--intent-only')
        self.ok(self.main('queue-gate', *OFF, *TO_QUEUED))
        queued, saved = self.queue.read_bytes(), self.state_bytes()
        for flags in (('--intent-only',), ('--expect', ''), ('--reason', 'why'), ('--text', NOTE), ('--file', 'note.md'),
                      ('--finding', 'one'), ('--replan',), ('--scope-change',), ('--add-rounds', '1'), ('--to-author',),
                      ('--retry-uncertain',)):
            with self.subTest(flags=flags):
                output = self.ok(self.main('queue-gate', *OFF, '--gate-vendor', QUEUED_VENDOR, '--gate-model', OTHER_MODEL, *flags),
                                 f'REFUSED: queue-gate does not take {flags[0]}; nothing was queued', code=2)
                self.assertNotIn('QUEUED', output)
                self.assertEqual((self.queue.read_bytes(), self.state_bytes()), (queued, saved))

    @posix_only
    def test_an_empty_binary_path_is_refused_and_keeps_the_queue(self):
        self.held_run(*OFF)
        for path in ('', '  '):
            self.refused('--gemini-bin needs a path', *OFF, *TO_GEMINI, '--gemini-bin', path)
        self.ok(self.main('queue-gate', *OFF, *TO_QUEUED))
        queued, saved = self.queue.read_bytes(), self.state_bytes()
        self.ok(self.main('queue-gate', *OFF, *TO_GEMINI, '--gemini-bin', ''), '--gemini-bin needs a path', code=2)
        self.assertEqual((self.queue.read_bytes(), self.state_bytes()), (queued, saved))
        # an explicitly empty path on the applying resume does not select the saved or default binary either
        self.ok(self.main('queue-gate', *OFF, *TO_GEMINI))
        output = self.ok(self.main('resume', *OFF, '--gemini-bin', ''), code=2)
        self.assert_not_applied(output, '--gemini-bin needs a path')
        self.ok(self.main('resume', *OFF, *TO_QUEUED), DONE)
        self.assert_gate(QUEUED_VENDOR, QUEUED_MODEL)

    # ---- queue-gate: while another process drives the run ----
    @contextlib.contextmanager
    def paused_run(self, marker, *flags):
        """A coordinator process paused inside the turn whose prompt has `marker`; yields (process, release)."""
        inside, release, wrapper = (self.h.root / name for name in ('inside', 'release', 'paused-cli'))
        wrapper.write_text(
            f'#!{sys.executable}\nimport subprocess, sys, time\nfrom pathlib import Path\n'
            f'inside, release = Path({str(inside)!r}), Path({str(release)!r})\n'
            'args = sys.argv[1:]\n'
            f'real = [{str(self.h.fake_codex_cli())!r}, *args]\n'
            'if not args or args[0] != "exec": sys.exit(subprocess.run(real).returncode)\n'
            'prompt = sys.stdin.read()\n'
            f'if {marker!r} in prompt and not inside.exists():\n'
            '    inside.touch(); end = time.monotonic() + 120\n'
            '    while not release.exists() and time.monotonic() < end: time.sleep(0.05)\n'
            'sys.exit(subprocess.run(real, input=prompt, text=True).returncode)\n')
        wrapper.chmod(0o755)
        command = [*self.h.command()[:2], *self.argv('run', *flags, f'--{SAVED_VENDOR}-bin', str(wrapper), '--timeout', '300')]
        process = subprocess.Popen(command, cwd=self.h.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            end = time.monotonic() + tsc.scaled(60)
            while not inside.exists() and process.poll() is None and time.monotonic() < end:
                time.sleep(0.05)
            self.assertTrue(inside.exists(), 'the paused turn was not reached')
            yield process, release
        finally:
            release.touch()
            try: process.communicate(timeout=tsc.scaled(120))
            except subprocess.TimeoutExpired: process.kill(); process.communicate()
            except ValueError: pass   # already collected by the test

    def queue_process(self, *flags):
        command = [*self.h.command()[:2], *self.argv('queue-gate', *flags)]
        return subprocess.run(command, cwd=self.h.root, text=True, capture_output=True, timeout=tsc.scaled(60))

    def test_queue_during_an_author_turn_is_applied_before_the_gate(self):
        with self.paused_run('implementer. Phase: EXEC.', *OFF) as (process, release):
            saved = self.state_bytes()
            done = self.queue_process(*OFF, *TO_QUEUED)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn(f'QUEUED: gate {QUEUED_VENDOR} {QUEUED_MODEL}', done.stdout)
            self.assertIsNone(process.poll())
            self.assertEqual(self.state_bytes(), saved)
            self.assertEqual(json.loads(saved)['active']['role'], 'author')
            self.ok(self.main('status', *OFF, '--brief'), f'Queued gate change: {QUEUED_VENDOR} {QUEUED_MODEL}')
            release.touch()
            output, _ = process.communicate(timeout=tsc.scaled(120))
        self.assertEqual(process.returncode, 0, output)
        self.assertIn(f'queued-gate · {SAVED_VENDOR}/{SAVED_MODEL} -> {QUEUED_VENDOR}/{QUEUED_MODEL}', output)
        self.assert_gate(QUEUED_VENDOR, QUEUED_MODEL)
        self.assertFalse(self.queue.exists())
        self.assertEqual([turn.get('error') for turn in self.state()['turns']], [None] * len(self.state()['turns']))

    def test_replacing_the_queue_during_a_codex_reviewer_turn_keeps_the_turn(self):
        flags = (*OFF, '--reviewer-vendor', SAVED_VENDOR, '--reviewer-model', SAVED_MODEL)
        with self.paused_run('Role: reviewer, read-only whole-delta reviewer. Phase: EXEC.', *flags) as (process, release):
            for model in (OTHER_MODEL, THIRD_MODEL, QUEUED_MODEL):
                done = self.queue_process(*OFF, '--gate-vendor', QUEUED_VENDOR, '--gate-model', model)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn('replaces the earlier queued change', done.stdout)
            release.touch()
            output, _ = process.communicate(timeout=tsc.scaled(120))
        self.assertEqual(process.returncode, 0, output)
        self.assert_gate(QUEUED_VENDOR, QUEUED_MODEL)
        self.assertEqual(len(self.state()['role_resume_changes']), 2)
        # a queue file that exists before a watched turn starts may be replaced during it: it is not one of the watched files
        self.queue.write_text('{}')
        (self.h.run_dir / 'other.json').write_text('{}')
        seen = {Path(path).name for path in rc.run_dir_inodes(self.h.run_dir, set(), self.h.run_dir / 'x')}
        self.assertNotIn(gate_queue.NAME, seen)
        self.assertIn('other.json', seen)

    def test_queue_is_refused_once_the_gate_claim_is_saved(self):
        seen = []
        parts = rc.Coordinator._gate_prompt_parts

        def spy(co, *args):
            seen.append(self.queue_process(*OFF, *TO_QUEUED))
            return parts(co, *args)

        with patch.object(rc.Coordinator, '_gate_prompt_parts', spy):
            self.ok(self.main('run', *OFF), DONE)
        self.assertEqual([done.returncode for done in seen], [2])
        self.assertIn('REFUSED: the gate has already been dispatched or is being dispatched', seen[0].stdout)
        self.assertFalse(self.queue.exists())
        self.assert_gate(SAVED_VENDOR, SAVED_MODEL)

    def test_a_busy_queue_lock_is_reported(self):
        self.held_run(*OFF)
        with gate_queue.lock(self.h.run_dir), patch.object(gate_queue, 'LOCK_TIMEOUT_SECONDS', 0):
            self.refused('the gate queue is busy', *OFF, *TO_QUEUED)

    # ---- applying a change ----
    def test_queue_at_a_hold_matches_a_resume_gate_switch(self):
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md'}
        for flags in (OFF, ON):
            rows = {}
            for way in ('queue', 'resume'):
                with self.subTest(flags=flags, way=way):
                    self.base_tree_run(f'{way}-{flags[1]}')
                    self.held_run(*flags)
                    if way == 'queue':
                        self.ok(self.main('queue-gate', *flags, *TO_QUEUED, '--gate-effort', 'high'))
                        self.ok(self.main('resume', *flags, env=env), DONE)
                    else:
                        self.ok(self.main('resume', *flags, *TO_QUEUED, '--gate-effort', 'high', env=env), DONE)
                    self.assert_gate(QUEUED_VENDOR, QUEUED_MODEL)
                    state = self.state()
                    self.assertEqual(state['config']['gate_effort'], 'high')
                    rows[way] = [{key: value for key, value in row.items() if key not in ('timestamp', 'hold_reason')}
                                 for row in state['role_resume_changes']]
                    manifest = state['role_dispatch_manifest']
                    self.assertEqual((manifest['config_sha256'], state['role_dispatch_manifest_sha256']),
                                     (digest(state['config']), digest(manifest)))
            self.assertEqual(rows['queue'], rows['resume'])

    def test_a_run_without_a_queue_is_unchanged(self):
        output = self.ok(self.main('run', *OFF), DONE)
        self.assertNotIn('queued-gate', output)
        self.assertNotIn('queued-gate', (self.h.run_dir / 'progress.jsonl').read_text())
        state = self.state()
        self.assertFalse({'gate_dispatching', 'gate_queue_settled', 'role_resume_changes', 'gemini_bin'} & set(state))
        self.assertFalse(self.queue.exists())
        self.assert_gate(SAVED_VENDOR, SAVED_MODEL)

    def test_status_and_progress_show_the_queue(self):
        self.held_run(*OFF)
        self.ok(self.main('queue-gate', *OFF, *TO_QUEUED))
        saved = self.state_bytes().decode()
        self.assertEqual(self.ok(self.main('status', *OFF)), saved + '\n')
        self.assertIn(f'Queued gate change: {QUEUED_VENDOR} {QUEUED_MODEL}', self.err)
        self.ok(self.main('status', *OFF, '--brief'), f'Queued gate change: {QUEUED_VENDOR} {QUEUED_MODEL}')
        self.ok(self.main('resume', *OFF), f'queued-gate · {SAVED_VENDOR}/{SAVED_MODEL} -> {QUEUED_VENDOR}/{QUEUED_MODEL}')
        self.assertNotIn('Queued gate change', self.ok(self.main('status', *OFF, '--brief')))

    def test_explicit_gate_flags_on_resume_clear_the_queue(self):
        self.held_run(*OFF)
        self.ok(self.main('queue-gate', *OFF, *TO_QUEUED))
        stop = lambda co: co.hold('test hold')
        self.ok(self.main('resume', *OFF, *TO_SAVED, '--add-rounds', '1'), 'REFUSED', code=2)
        self.assertTrue(self.queue.exists())
        self.ok(self.main('resume', *OFF, drive=stop), code=2)   # no gate flag: the change stays queued
        self.assertTrue(self.queue.exists())
        output = self.ok(self.main('resume', *OFF, *TO_SAVED, drive=stop), code=2)   # the saved gate, named explicitly
        self.assertIn(f'the queued gate change ({QUEUED_VENDOR} {QUEUED_MODEL}) was cleared', output)
        self.assertFalse(self.queue.exists())
        self.ok(self.main('queue-gate', *OFF, '--gate-vendor', QUEUED_VENDOR, '--gate-model', OTHER_MODEL))
        self.ok(self.main('resume', *OFF, *TO_QUEUED), DONE)
        self.assert_gate(QUEUED_VENDOR, QUEUED_MODEL)

    def test_profile_gate_values_neither_queue_nor_clear(self):
        self.held_run(*OFF)
        profile = self.write_profile({'gate_vendor': SAVED_VENDOR, 'gate_model': SAVED_MODEL})
        self.refused('needs --gate-vendor and --gate-model', *OFF)
        self.ok(self.main('queue-gate', *OFF, *TO_QUEUED))
        self.ok(self.main('resume', *OFF, drive=lambda co: co.hold('test hold')), code=2)
        self.assertTrue(self.queue.exists())
        profile.unlink()   # a workspace profile that names a vendor holds at dispatch
        self.ok(self.main('resume', *OFF), DONE)
        self.assert_gate(QUEUED_VENDOR, QUEUED_MODEL)

    def test_queue_gate_accepts_the_original_paths_after_replan(self):
        for private in (False, True):
            with self.subTest(private=private):
                self.base_tree_run(f'replan-{private}')
                self.held_run(*ON)
                if private:   # an unlisted change of the operator moves the new generation to a private workspace
                    (self.h.workspace / 'keep.txt').write_text('mine\n')
                self.ok(self.main('note', *ON, '--replan', '--text', 'Also accept an empty list.'), 'REPLAN')
                state = self.state()
                self.assertNotEqual(state['workitem'], str(self.h.workitem.resolve()))
                self.assertEqual(state['workspace'] != str(self.h.workspace.resolve()), private)
                other = self.h.root / 'other.md'
                other.write_text('# Other\n')
                self.refused('workspace/workitem differs', *ON, *TO_QUEUED, '--workitem', str(other))
                self.ok(self.main('queue-gate', *ON, *TO_QUEUED))
                self.ok(self.main('resume', *ON, env={'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md'}), DONE)
                self.assert_gate(QUEUED_VENDOR, QUEUED_MODEL)

    # ---- a change that cannot be applied ----
    def test_a_logged_out_queued_gate_holds_then_plain_resume_applies_it(self):
        flags = (*OFF, '--reviewer-vendor', SAVED_VENDOR, '--reviewer-model', SAVED_MODEL)
        self.held_run(*flags)
        self.ok(self.main('queue-gate', *OFF, *TO_QUEUED))
        output = self.ok(self.main('resume', *OFF, env={'FAKE_LOGGED_OUT': QUEUED_VENDOR}), code=2)
        state = self.assert_not_applied(output, 'login pre-flight', QUEUED_MODEL)
        self.assertEqual((state['config']['gate_vendor'], 'role_resume_changes' in state), (SAVED_VENDOR, False))
        self.ok(self.main('resume', *OFF), DONE)
        self.assert_gate(QUEUED_VENDOR, QUEUED_MODEL)

    def test_resume_login_check_skips_the_replaced_gate_vendor(self):
        self.held_run(*OFF, '--author-vendor', QUEUED_VENDOR, '--author-model', QUEUED_MODEL, *TO_SAVED)
        logged_out = {'FAKE_LOGGED_OUT': SAVED_VENDOR}
        self.ok(self.main('resume', *OFF, env=logged_out), 'REFUSED: login pre-flight', code=2)
        self.ok(self.main('queue-gate', *OFF, '--gate-vendor', QUEUED_VENDOR, '--gate-model', OTHER_MODEL))
        self.ok(self.main('resume', *OFF, env=logged_out, drive=lambda co: co.hold('test hold')), 'test hold', code=2)
        self.ok(self.main('resume', *OFF, *TO_SAVED, env=logged_out), 'REFUSED: login pre-flight', code=2)

    @posix_only
    def test_a_missing_queued_cli_holds_without_fallback(self):
        self.held_run(*OFF)
        self.ok(self.main('queue-gate', *OFF, *TO_GEMINI, '--gemini-bin', str(self.h.root / 'no-such-agy')))
        output = self.ok(self.main('resume', *OFF), code=2)
        state = self.assert_not_applied(output, 'gemini_bin is missing')
        self.assertEqual(state['config']['gate_vendor'], SAVED_VENDOR)
        self.ok(self.main('resume', *OFF, *TO_SAVED), DONE)   # the operator returns to the saved gate explicitly
        self.assert_gate(SAVED_VENDOR, SAVED_MODEL)

    @posix_only
    def test_a_queued_cli_that_cannot_start_holds_before_settling(self):
        self.held_run(*OFF)
        agy = self.agy_copy('other-agy')
        good = agy.read_text()
        self.ok(self.main('queue-gate', *OFF, *TO_GEMINI, '--gemini-bin', str(agy)))
        agy.chmod(0o644)
        self.assert_not_applied(self.ok(self.main('resume', *OFF), code=2), 'is not executable', str(agy))
        agy.write_text('#!/no/such/interpreter\n')
        agy.chmod(0o755)
        self.assert_not_applied(self.ok(self.main('resume', *OFF), code=2), 'cannot be started', str(agy))
        agy.write_text(good)
        self.ok(self.main('resume', *OFF), DONE)
        self.assert_gate('gemini', GEMINI_MODEL)

    @posix_only
    def test_a_login_failure_reported_by_the_gate_turn_is_recovered_by_resume(self):
        for way in ('same gate', 'another gate'):
            with self.subTest(way):
                self.base_tree_run('login-' + way.split()[0])
                self.held_run(*OFF)
                agy = self.agy_copy('login-agy-' + way.split()[0])
                good = agy.read_text()
                agy.write_text('#!/bin/sh\n[ "$1" = --version ] && exit 0\n'
                               'echo "UNAUTHENTICATED (code 401): invalid authentication credentials." >&2\nexit 1\n')
                self.ok(self.main('queue-gate', *OFF, *TO_GEMINI, '--gemini-bin', str(agy)))
                self.ok(self.main('resume', *OFF), 'HOLD', code=2)
                self.assertFalse(self.queue.exists())   # applied: the CLI has no login check to run before the turn
                self.assertTrue(self.gates()[-1]['error'])
                self.refused('already been dispatched', *OFF, *TO_QUEUED)
                agy.write_text(good)
                self.ok(self.main('resume', *OFF, *(TO_QUEUED if way == 'another gate' else ())), DONE)
                gate = self.gates()[-1]
                self.assertEqual((gate['vendor'], gate['model']), (QUEUED_VENDOR, QUEUED_MODEL) if way == 'another gate'
                                 else ('gemini', GEMINI_MODEL))

    def test_an_author_changed_to_the_queued_gate_holds_until_corrected(self):
        self.held_run(*OFF, '--reviewer-vendor', SAVED_VENDOR, '--reviewer-model', SAVED_MODEL)
        self.ok(self.main('queue-gate', *OFF, *TO_QUEUED))
        output = self.ok(self.main('resume', *OFF, '--author-vendor', QUEUED_VENDOR, '--author-model', QUEUED_MODEL), code=2)
        shared = f'the author and the gate would both run {QUEUED_VENDOR} {QUEUED_MODEL}'
        state = self.assert_not_applied(output, shared)
        self.assertEqual((state['config']['author_vendor'], state['config']['gate_vendor']), (QUEUED_VENDOR, SAVED_VENDOR))
        self.assert_not_applied(self.ok(self.main('resume', *OFF), code=2), shared)
        self.ok(self.main('queue-gate', *OFF, *TO_SAVED), 'replaces the earlier queued change')
        self.ok(self.main('resume', *OFF), DONE)
        self.assert_gate(SAVED_VENDOR, SAVED_MODEL)

    def test_an_unreadable_queue_holds_and_explicit_flags_clear_it(self):
        self.held_run(*OFF)
        for text in ('{"gate_vendor": ', '{}'):
            with self.subTest(text=text):
                self.queue.write_text(text)
                self.ok(self.main('resume', *OFF), gate_queue.NAME, code=2)
                self.assertEqual((self.state()['status'], self.gates()), ('HOLD', []))
                self.ok(self.main('status', *OFF, '--brief'), 'Queued gate change: ' + gate_queue.NAME)
        self.ok(self.main('resume', *OFF, *TO_SAVED), DONE)
        self.assertFalse(self.queue.exists())

    # ---- interruptions ----
    def test_a_crash_after_applying_does_not_apply_twice(self):
        self.held_run(*OFF)
        self.ok(self.main('queue-gate', *OFF, *TO_QUEUED))
        with patch.object(gate_queue, 'settle', side_effect=Crash), self.assertRaises(Crash):
            self.main('resume', *OFF)
        state = self.state()
        self.assertTrue(self.queue.exists())
        self.assertEqual((state['status'], state['config']['gate_vendor']), ('ACTIVE', QUEUED_VENDOR))
        self.assertNotIn('Queued gate change', self.ok(self.main('status', *OFF, '--brief')))
        self.ok(self.main('resume', *OFF), DONE)
        self.assert_gate(QUEUED_VENDOR, QUEUED_MODEL)
        self.assertEqual([row['key'] for row in self.state()['role_resume_changes']], ['gate_vendor', 'gate_model'])

    @posix_only
    def test_a_queued_gemini_binary_survives_a_stop_after_settlement(self):
        old, new = self.agy_copy('old-agy'), self.agy_copy('new-agy')
        self.held_run(*OFF, *TO_GEMINI, '--gemini-bin', str(old))
        self.ok(self.main('queue-gate', *OFF, *TO_GEMINI, '--gemini-bin', str(new)))
        with patch.object(gate_queue, 'settle', side_effect=Crash), self.assertRaises(Crash):
            self.main('resume', *OFF)
        self.assertEqual(self.state()['gemini_bin'], str(new))
        self.queue.unlink()
        self.ok(self.main('resume', *OFF), DONE)
        [gate] = self.gates()
        receipt = json.loads((self.h.run_dir / 'evidence' / f"{gate['sequence']:03d}-exec-gate.receipt.json").read_text())
        self.assertEqual(Path(receipt['command'][0]), new.resolve())

    def test_a_stale_gate_claim_is_cleared(self):
        self.held_run(*OFF)
        with patch.object(rc.Coordinator, '_gate_prompt_parts', side_effect=Crash), self.assertRaises(Crash):
            self.main('resume', *OFF)
        self.assertTrue(self.state()['gate_dispatching'])
        self.refused('is being dispatched', *OFF, *TO_QUEUED)
        with patch.object(rc.Coordinator, 'gate_turn', side_effect=RuntimeError('stopped before the gate')):
            self.ok(self.main('resume', *OFF), 'stopped before the gate', code=2)
        self.assertNotIn('gate_dispatching', self.state())
        self.ok(self.main('queue-gate', *OFF, *TO_QUEUED))
        self.ok(self.main('resume', *OFF), DONE)
        self.assert_gate(QUEUED_VENDOR, QUEUED_MODEL)

    def test_an_applied_gate_stays_after_a_predispatch_hold(self):
        self.held_run(*OFF)
        self.ok(self.main('queue-gate', *OFF, *TO_QUEUED))
        with patch.object(rc.Coordinator, '_gate_prompt_parts', side_effect=RuntimeError('stopped before the gate')):
            self.ok(self.main('resume', *OFF), 'stopped before the gate', code=2)
        self.assertEqual(self.gates(), [])
        self.assertFalse(self.queue.exists())
        self.ok(self.main('resume', *OFF), DONE)
        self.assert_gate(QUEUED_VENDOR, QUEUED_MODEL)


if __name__ == '__main__':
    unittest.main()

"""WI-ONE-STEP-ACCEPT (v3.41.0): `accept --reason` accepts a DONE run in one step when nothing is left to decide; with a
waived test or a blocking finding open it accepts nothing and names the two steps. Fake provider CLIs only."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import unittest
from unittest import mock

from paired_session import test_tewithdraw as tew
from paired_session import test_v319hold as v319
from paired_session import test_worktree_lifecycle as twl
from paired_session import timeout_scale as tsc

rc, DONE = twl.rc, twl.DONE
MODULE = str(Path(rc.__file__).resolve())
TIME_LIMIT = tsc.scaled(120)
ON = ('--lifecycle-mode', 'on', '--max-invocations', '80')
OFF = ('--lifecycle-mode', 'off', '--shadow', 'off')
COMMIT = (*ON, '--auto-commit', 'true')
REVIEW_ONLY = ('--review-only', '--lifecycle-mode', 'on', '--max-invocations', '80', '--max-exec-rounds', '1')
ADVISORY = {'FAKE_EXEC_MINOR_REVISE': '1'}
LAST_RELEASE = '8565c8b'   # v3.39.0
WHY = 'reviewer APPROVE, gate PASS'


def finding(number, severity='MAJOR', category='correctness', source='persistent-reviewer', **extra):
    return {'id': f'F{number:03d}', 'severity': severity, 'category': category, 'status': 'open', 'phase': 'EXEC',
            'round': 1, 'source': source, 'summary': f'problem {number}\nsecond line', 'failure_scenario': 'fails',
            'file': 'sum_ints.py', 'status_history': [], **extra}


class OneStepAcceptTests(unittest.TestCase):
    locals().update({name: getattr(twl.WorktreeLifecycleActivationTests, name)
                     for name in (*twl._HELPERS, 'setUp', 'args', 'git', 'existing_change')})

    def state(self):
        return json.loads((self.run_dir / 'state.json').read_text())

    def edit_state(self, change):
        state = self.state()
        change(state)
        (self.run_dir / 'state.json').write_text(json.dumps(state))

    def done(self, *flags, env=None):
        result = self.run_coordinator(*flags, env=env)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)

    def accept(self, *extra, reason=WHY, cwd=None, run_dir=None):
        """The command a session types: the action, --run-dir and its own arguments."""
        words = [] if reason is None else ['--reason', reason]
        return subprocess.run([sys.executable, MODULE, 'accept', '--run-dir', str(run_dir or self.run_dir), *words, *extra],
                              cwd=cwd or self.root, env=os.environ.copy(), text=True, capture_output=True, timeout=TIME_LIMIT)

    def accepted(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], 'ACCEPTED', result.stdout)
        self.assertEqual(self.state()['status'], 'ACCEPTED')
        return result.stdout

    def refused(self, result, *parts):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        for part in parts:
            self.assertIn(part, result.stdout)
        self.assertNotEqual(self.state()['status'], 'ACCEPTED')
        self.assertFalse((self.run_dir / 'evidence' / 'acceptance.json').exists())
        return result.stdout

    def printed(self, output, marker):
        """The command printed after `marker`, run as printed."""
        [line] = [line.split(marker, 1)[1] for line in output.splitlines() if marker in line] if marker else [output]
        shell = ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command'] if rc.winplat.IS_WINDOWS else ['/bin/sh', '-c']
        return subprocess.run([*shell, line], cwd=self.root, text=True, capture_output=True, timeout=TIME_LIMIT)

    def files(self):
        """Every file of the run and of the workspace, the repository's included."""
        return {str(path): path.read_bytes() for folder in (self.run_dir, self.workspace)
                for path in folder.rglob('*') if path.is_file() and not path.name.endswith('.lock')}

    # --- A1: the one step ---------------------------------------------------------------------------------------------------
    def test_one_step_lifecycle_off(self):
        self.done(*OFF)
        output = self.accepted(self.accept())
        report = self.run_dir.resolve() / 'delivery-report.md'
        self.assertIn('UNCOMMITTED: no commit was made', output)
        self.assertIn(f'REPORT: {report}\n', output)
        self.assertNotIn('"digest"', output)
        record = self.state()['acceptance']
        self.assertEqual((record['reason'], len(record['intent']['digest'])), (WHY, 64))

    def test_one_step_lifecycle_on_with_commit(self):
        self.done(*COMMIT)
        parent = self.git('rev-parse', 'HEAD')
        output = self.accepted(self.accept())
        commit = self.git('rev-parse', 'HEAD')
        self.assertIn(f'COMMIT: {commit}', output)
        self.assertEqual(self.git('rev-parse', 'HEAD~1'), parent)
        self.accepted(self.accept())   # repeated: no second commit
        self.assertEqual(self.git('rev-parse', 'HEAD'), commit)

    def test_one_step_without_commit_and_auto_commit_false(self):
        for name, flags, extra in (('off-by-default', ON, ()), ('asked', COMMIT, ('--auto-commit', 'false'))):
            with self.subTest(name):
                subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
                self.run_dir = self.root / name
                self.done(*flags)
                head = self.git('rev-parse', 'HEAD')
                self.assertIn('UNCOMMITTED: no commit was made', self.accepted(self.accept(*extra)))
                self.assertEqual(self.git('rev-parse', 'HEAD'), head)

    def test_one_step_from_another_directory(self):
        self.done(*OFF)
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()
        self.accepted(self.accept(cwd=elsewhere))
        self.assertEqual(self.state()['acceptance']['intent']['uid'], rc.winplat.uid())

    def test_changed_tree_is_refused(self):
        self.done(*OFF)
        (self.workspace / 'later.txt').write_text('after DONE\n')
        self.refused(self.accept(), 'REFUSED: stale: ')
        self.assertEqual(self.state()['status'], 'DONE')

    def test_active_turn_is_refused(self):
        self.done(*OFF)
        for key in ('active', 'uncertain_active'):
            with self.subTest(key=key):
                self.edit_state(lambda state: state.update({key: {'sequence': 7, 'role': 'reviewer', 'pid': 42424242}}))
                self.refused(self.accept(), 'CLI turn 7 is active or uncertain')
                self.edit_state(lambda state: state.pop(key))

    def test_moved_head_still_holds(self):
        self.done(*COMMIT)
        self.git('commit', '-q', '--allow-empty', '-m', 'someone else')
        head = self.git('rev-parse', 'HEAD')
        result = self.accept()
        self.assertIn('HEAD moved since the run started', result.stdout, result.stdout + result.stderr)
        self.assertEqual((self.state()['status'], self.git('rev-parse', 'HEAD')), ('HOLD', head))

    # --- A2: something is left to decide ------------------------------------------------------------------------------------
    def test_open_decisions_refuse_without_any_write(self):
        cases = {'blocking': (OFF, finding(901)),
                 'post-gate': (ON, finding(902, 'HIGH', 'security', 'adversarial-gate', out_of_delta=True)),
                 'review-only': (REVIEW_ONLY, finding(903, 'CRITICAL', 'data-loss'))}
        for name, (flags, row) in cases.items():
            with self.subTest(name):
                subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
                self.run_dir = self.root / name
                if name == 'review-only':
                    self.existing_change()
                self.done(*flags)
                self.edit_state(lambda state: state['finding_ledger'].append(row))
                before, head = self.files(), self.git('rev-parse', 'HEAD')
                output = self.refused(self.accept(), 'REFUSED: nothing was accepted: something is left to decide',
                                      f"finding {row['id']} {row['severity']} {row['category']}: problem ",
                                      ' second line', '--intent-only')
                self.assertEqual((self.files(), self.git('rev-parse', 'HEAD')), (before, head))
                issued = self.printed(output, 'run: ')
                self.assertEqual(issued.returncode, 0, issued.stdout + issued.stderr)
                self.assertIn('digest', json.loads(issued.stdout))

    def test_open_list_is_capped_at_five(self):
        self.done(*OFF)
        self.edit_state(lambda state: state['finding_ledger'].extend(finding(n) for n in range(901, 908)))
        output = self.refused(self.accept(), 'and 2 more')
        self.assertEqual(output.count('finding F9'), 5, output)

    def test_non_blocking_findings_do_not_stop_one_step(self):
        for name, flags in (('delivery', OFF), ('review-only', REVIEW_ONLY)):
            with self.subTest(name):
                subprocess.run(['git', 'clean', '-qfd'], cwd=self.workspace, check=True)
                self.run_dir = self.root / name
                if name == 'review-only':
                    self.existing_change()
                self.done(*flags, env=ADVISORY)
                self.edit_state(lambda state: state['finding_ledger'].append(finding(901, category='maintainability')))
                self.assertTrue([row for row in self.state()['finding_ledger'] if row['severity'] == 'MINOR'
                                 and row['status'] == 'open'])
                self.accepted(self.accept())
                self.assertIn('F901', (self.run_dir / 'delivery-report.md').read_text())

    def waived(self):
        """A DONE run whose configured test was waived at the test-evidence HOLD and never observed to pass."""
        self.host_tests = 'off'
        flags = ('--lifecycle-mode', 'off', *tew.ROLES)
        row = tew.WaiverCliTests.held(self, *flags)
        done = tew.WaiverCliTests.withdraw(self, row, *flags)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        resumed = tew.WaiverCliTests.action(self, 'resume', *flags, env=tew.FAILING)
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)

    action = tew.WaiverCliTests.action

    def test_unverified_waiver_takes_two_steps(self):
        self.waived()
        before = self.files()
        output = self.refused(self.accept(), 'waived test O001 without a passing result: python3 -m unittest')
        self.assertEqual(self.files(), before)
        issued = self.printed(output, 'run: ')
        self.assertEqual(issued.returncode, 0, issued.stdout + issued.stderr)
        self.accepted(self.printed('NEXT: ' + json.loads(issued.stdout)['next_command'], 'NEXT: '))

    def test_waiver_with_a_later_pass_is_one_step(self):
        self.waived()
        log = self.root / 'host.log'
        log.write_text('OK\n')
        attached = self.action('attach-verification', '--command', 'python3 -m unittest', '--exit-code', '0', '--log', str(log),
                               '--log-sha256', hashlib.sha256(log.read_bytes()).hexdigest(), '--note', 'ran on the host', '--lifecycle-mode', 'off', *tew.ROLES)
        self.assertEqual(attached.returncode, 0, attached.stdout + attached.stderr)
        self.accepted(self.accept())

    # --- A3 and the two steps -----------------------------------------------------------------------------------------------
    def test_no_reason_or_blank_is_refused_and_shows_the_one_step_command(self):
        self.done(*OFF)
        for reason in (None, '   '):
            with self.subTest(reason=reason):
                output = self.refused(self.accept(reason=reason), 'intent is stale or missing: accept needs --expect',
                                      'or accept in one step: ')
        [line] = [line for line in output.splitlines() if line.startswith('or accept in one step: ')]
        self.assertNotIn('--expect', line)
        if not rc.winplat.IS_WINDOWS:
            self.assertEqual(shlex.split(line.split(': ', 1)[1])[1:],
                             ['accept', '--run-dir', str(self.run_dir.resolve()), '--reason', '<why you accept>'])

    def test_empty_expect_is_not_one_step(self):
        self.done(*OFF)
        self.refused(self.accept('--expect', ''), 'intent is stale or missing')

    def test_two_steps_as_before(self):
        self.done(*OFF)
        for name, rows in (('clean', []), ('open', [finding(901)])):
            with self.subTest(name):
                self.edit_state(lambda state: state['finding_ledger'].extend(rows))
                if name == 'clean':
                    stale = json.loads(self.accept('--intent-only').stdout)['digest']
                    self.refused(self.accept('--expect', '0' * 64), 'intent is stale or missing')
                else:
                    self.refused(self.accept('--expect', stale), 'intent is stale or missing')
                    issued = json.loads(self.accept('--intent-only').stdout)
                    self.accepted(self.accept('--expect', issued['digest']))

    # --- interrupted delivery and older runs --------------------------------------------------------------------------------
    def test_delivery_hold_finishes_with_the_printed_command(self):
        self.done(*COMMIT)
        parent = self.git('rev-parse', 'HEAD')
        lock = self.workspace / '.git' / (self.git('symbolic-ref', 'HEAD') + '.lock')
        lock.write_text('')
        held = self.accept()
        self.assertEqual(self.state()['status'], 'HOLD', held.stdout + held.stderr)
        digest = self.state()['delivery_pending']
        self.assertIn('--expect ' + digest, self.state()['hold_reason'])
        self.refused(self.accept())   # a delivery HOLD is not the one step
        lock.unlink()
        self.accepted(self.printed(self.state()['hold_reason'].rsplit('; ', 1)[1], ''))
        self.assertEqual(self.git('rev-parse', 'HEAD~1'), parent)

    def test_delivery_hold_keeps_the_reason(self):
        self.done(*COMMIT)
        lock = self.workspace / '.git' / (self.git('symbolic-ref', 'HEAD') + '.lock')
        lock.write_text('')
        self.accept()
        lock.unlink()
        self.accepted(self.accept('--expect', self.state()['delivery_pending'], reason=None))   # as `wait` and `resume` name it
        self.assertEqual(self.state()['acceptance']['reason'], WHY)
        self.assertNotIn('delivery_reason', self.state())

    def test_one_step_rerun_replays_the_journal(self):
        """Scenario (partial failure): killed after the journal, retried with another reason | refused, then the original
        reason finishes the one commit and the record's reason is the one its intent binds."""
        self.done(*COMMIT)
        parent = self.git('rev-parse', 'HEAD')
        killed = rc.Coordinator(self.args('--auto-commit', 'true', '--reason', WHY, action='accept'))
        publish = rc.atomic_json

        def die(path, value):
            if Path(path).name == 'acceptance.json':
                raise KeyboardInterrupt('killed during the delivery')
            publish(path, value)

        with mock.patch.object(rc, 'atomic_json', side_effect=die), self.assertRaises(KeyboardInterrupt):
            killed.accept()
        commit = self.git('rev-parse', 'HEAD')
        self.assertEqual((self.git('rev-parse', 'HEAD~1'), self.state()['status']), (parent, 'DONE'))
        self.refused(self.accept(reason='another reason'), 'must finish with its original reason')
        self.assertEqual((self.git('rev-parse', 'HEAD'), self.state()['status']), (commit, 'DONE'))
        self.accepted(self.accept())
        self.assertEqual(self.git('rev-parse', 'HEAD'), commit)
        record = self.state()['acceptance']
        self.assertEqual((record['reason'], record['intent']['payload_sha256']),
                         (WHY, hashlib.sha256(WHY.encode()).hexdigest()))

    def test_run_saved_by_the_last_release(self):
        try:
            source = subprocess.check_output(['git', 'show', LAST_RELEASE + ':paired_session/coordinator.py'],
                                             cwd=Path(MODULE).parent, text=True, encoding='utf-8', stderr=subprocess.PIPE)
        except subprocess.CalledProcessError:
            self.skipTest(LAST_RELEASE + ' coordinator source unavailable (e.g. shallow checkout)')
        saved, launcher = self.root / 'released-coordinator.txt', self.root / 'released-launcher.py'
        saved.write_text(source, encoding='utf-8')
        launcher.write_text(v319.LAUNCHER.format(folder=str(Path(MODULE).parent), module=MODULE, source=str(saved),
                                                 revision=LAST_RELEASE))
        command = self.command(*OFF, '--skip-probe')
        command[1] = str(launcher)
        done = subprocess.run(command, cwd=self.root, text=True, capture_output=True, timeout=TIME_LIMIT)
        self.assertIn(DONE, done.stdout, done.stdout + done.stderr)
        self.accepted(self.accept())


if __name__ == '__main__':
    unittest.main()

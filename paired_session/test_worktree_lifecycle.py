"""Batch W1a (ADR-11, docs/e2e-6): worktree lifecycle activation on the real path."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import os
import types
import unittest
from unittest import mock

from paired_session import review_report
from paired_session import test_real_coordinator as trc
from paired_session import worktree_lifecycle as wl

rc = trc.rc
DONE = 'DONE (acceptance pending)'
COVERING_GITIGNORE = '\n'.join((   # the legacy sensitive patterns (tests/security_preflight_test.py), so preflight is clean
    '__pycache__/', '*.cache', '.review-loop/', '.env', '.env.*', '*.env', '!.env.example', '!.env.sample', '*.pem',
    '*.key', '*.crt', '*.cert', '*.cer', '*.p12', '*.pfx', '*.jks', '*.keystore', '*.ppk', 'id_rsa*', 'id_dsa*',
    'id_ecdsa*', 'id_ed25519*', '*.asc', '*.gpg', '*.pgp', '*credentials*', '!*credentials.example*',
    '!*credentials.sample*', 'service-account*.json', '.aws/', '.gcloud/', '*secret*', '!*secret.example*',
    '!*secret.sample*', 'secrets.*', '!secrets.example*', '!secrets.sample*', '*.sqlite', '*.sqlite3', '*.db', '*.dump',
    '*.sql.gz', '*.map', '*.tfstate', '*.tfstate.*', '*.tfvars', '!*.tfvars.example', '.terraform/', '*.log', 'logs/', ''))
_HELPERS = ('setUp', 'tearDown', '_assert_no_real_provider_cli', '_guarded_test_popen', 'fake_codex_cli',
            'fake_claude_cli', 'command', 'run_coordinator', 'run_operator_action', 'coordinator')


class WorktreeLifecycleActivationTests(unittest.TestCase):
    locals().update({name: getattr(trc.RealCoordinatorTests, name) for name in _HELPERS})

    def setUp(self):
        trc.RealCoordinatorTests.setUp(self)
        (self.workspace / '.gitignore').write_text(COVERING_GITIGNORE)
        rc.subprocess.run(['git', 'commit', '-qam', 'ignore sensitive files'], cwd=self.workspace, check=True)

    def existing_change(self):   # the change a --review-only run reviews
        (self.workspace / 'sum_ints.py').write_text('def sum_ints(values):\n    if not all(type(x) is int for x in values):\n'
                                                    '        raise TypeError("ints only")\n    return sum(values)\n')

    def args(self, *extra, action='run'):
        command = self.command('--lifecycle-mode', 'on', *extra)
        command[2] = action
        return rc.parser().parse_args(command[2:])

    def test_cli_lifecycle_on_creates_and_resumes_worktree_state_on_the_real_path(self):
        co = rc.Coordinator(self.args())
        life = co.state['lifecycle']
        self.assertFalse(co._fake_lifecycle)
        self.assertEqual((life['format'], life['stage'], life['epoch'], life['candidate_oid'], life['receipts']),
                         ('worktree', 'EXEC', 0, None, []))
        self.assertEqual((life['parent'], co.state['config']['lifecycle_mode']), (co.state['base_commit'], 'on'))
        co._verify_frozen_role_dispatch()   # the real-EXEC author TMP is accepted for W
        self.assertEqual(rc.Coordinator(self.args(action='resume')).state['lifecycle'], life)

    def test_waivers_gate_off_and_resume_polish_are_refused_before_state(self):
        cases = ((('--accept-unverified-claude-author', '--reason', 'owner opt-in'),
                  'removed user option: --accept-unverified-claude-author; removed in v3.7.0'),
                 (('--accept-probe-skip', '--reason', 'owner accepted'), 'removed user option: --accept-probe-skip; removed in v3.7.0'),
                 (('--adversarial-gate', 'off'), 'lifecycle refuses --adversarial-gate off'))
        for extra, message in cases:
            internal = '0' if extra[0].startswith('--accept') else '1'   # --adversarial-gate off reaches the lifecycle check
            with self.subTest(extra=extra), mock.patch.dict(os.environ, {'PAIRED_SESSION_INTERNAL_TEST_REMOVED_OPTIONS': internal}):
                with self.assertRaisesRegex(ValueError, message):
                    rc.Coordinator(self.args(*extra))
                self.assertFalse((self.run_dir / 'state.json').exists())
        with self.assertRaisesRegex(ValueError, 'lifecycle refuses resume --polish'):
            rc.Coordinator(self.args('--polish', action='resume'))

    def test_a_worktree_run_records_no_waiver_with_or_without_strict(self):   # v3.7.0: the old fixtures' flags are no-ops
        waivers = ('--accept-unverified-claude-author', '--accept-probe-skip', '--reason', 'owner opt-in')
        for extra in ((), ('--strict',)):
            with self.subTest(extra=extra):
                self.run_dir = self.root / ('waivers-' + str(len(extra)))
                argv = self.command('--lifecycle-mode', 'on', *extra, *waivers)[2:]
                out = io.StringIO()
                with mock.patch.object(rc.lifecycle_spine, 'fake_dispatch_guard', return_value=False), \
                        mock.patch.object(rc.Coordinator, 'drive', return_value='DONE'), contextlib.redirect_stdout(out):
                    code = rc.main(argv)
                self.assertEqual(code, 0, out.getvalue())
                state = json.loads((self.run_dir / 'state.json').read_text())
                self.assertEqual((state['config']['safety_mode'], state['config']['lifecycle_mode']), ('efficient', 'on'))
                self.assertFalse({'claude_author_override', 'probe_skip_override'} & state.keys())
                rc.Coordinator(self.args(*waivers, action='resume'))   # nor refused on resume

    def test_operator_profile_enables_and_author_writable_profiles_stay_refused(self):
        operator = self.root / 'operator.json'
        operator.write_text(json.dumps({'lifecycle_mode': 'on'}))
        argv = self.command('--config', str(operator))[2:]
        self.assertEqual(rc.configure_parser(rc.parser(), argv).parse_args(argv).lifecycle_mode, 'on')
        self.run_dir.mkdir()
        for profile in (self.workspace / 'ops.json', self.run_dir / 'ops.json', self.run_dir / 'author-tmp' / 'ops.json'):
            with self.subTest(profile=profile):
                profile.parent.mkdir(exist_ok=True)
                profile.write_text(json.dumps({'lifecycle_mode': 'on'}))
                argv = self.command('--config', str(profile))[2:]
                with self.assertRaisesRegex(ValueError, 'lifecycle_mode on is operator-only'):
                    rc.configure_parser(rc.parser(), argv)
                explicit = self.command('--config', str(profile), '--lifecycle-mode', 'on')[2:]
                self.assertEqual(rc.configure_parser(rc.parser(), explicit).parse_args(explicit).lifecycle_mode, 'on')

    def test_fake_format_is_refused_and_recorded_waivers_are_ignored_on_the_real_path(self):
        co = rc.Coordinator(self.args())
        saved = json.loads(co.state_path.read_text())
        saved['lifecycle'].pop('format')
        co.state_path.write_text(json.dumps(saved))
        with self.assertRaisesRegex(ValueError, 'not a worktree-lifecycle run'):
            rc.Coordinator(self.args(action='resume'))
        co.save()
        saved = json.loads(co.state_path.read_text())   # v3.7.0: a waiver recorded by an earlier release is tolerated
        saved.update(probe_skip_override={'actor': 'operator'}, claude_author_override={'actor': 'operator'})
        co.state_path.write_text(json.dumps(saved))
        resumed = rc.Coordinator(self.args(action='resume'))
        self.assertEqual(resumed.state['lifecycle']['format'], 'worktree')

    def efficient_command(self, *extra, action='run'):
        command = self.command('--lifecycle-mode', 'on', *extra)
        command[2] = action
        return command

    def test_an_efficient_worktree_run_needs_no_probe_and_reaches_done(self):
        result = rc.subprocess.run(self.efficient_command(), cwd=self.root, text=True, stdout=rc.subprocess.PIPE,
                                   stderr=rc.subprocess.PIPE)   # no --strict, no --skip-probe, no permission-probe
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(DONE, result.stdout)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual((state['config']['safety_mode'], state['lifecycle']['stage']), ('efficient', 'DONE'))
        self.assertFalse((self.run_dir / 'permission-probe.json').exists())
        self.assertEqual([row['stage'] for row in state['lifecycle']['receipts']], ['FINISH', 'POLISH-Q', 'DOCS', 'SECURITY'])

    def test_a_w_read_only_turn_that_edits_the_workspace_is_voided_restored_and_re_dispatched(self):   # category A in W
        marker = self.root / 'mutated-once'
        result = self.run_coordinator('--lifecycle-mode', 'on', env={
            'FAKE_MUTATION': 'echo', 'FAKE_MUTATION_ROLE': 'Role: security reviewer,', 'FAKE_MUTATION_ONCE': str(marker)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('re-dispatching the reviewer turn once', result.stdout)
        self.assertTrue(marker.exists())
        self.assertFalse((self.workspace / 'forbidden.txt').exists())
        state = json.loads((self.run_dir / 'state.json').read_text())
        void, again = [row for row in state['turns'] if row['phase'] == 'SECURITY']
        self.assertEqual((void['voided']['restored'], 'voided' in again), (True, False))
        [security] = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'SECURITY']
        self.assertEqual((security['status'], security['review']['sequence']), ('READY', again['sequence']))

    def test_a_w_re_dispatch_counts_against_the_stage_cap(self):   # INT-2c LOW-1
        co = rc.Coordinator(self.args())
        voided = RuntimeError('reviewer mutated workspace; the turn is void and the workspace was restored')
        co.state['turns'] += [{'phase': 'SECURITY'}, {'phase': 'SECURITY'}]
        co._redispatch_budget('SECURITY', voided)   # 2 + this one fit the cap of 3
        co.state['spawn_failures'] = [{'phase': 'SECURITY', 'invocation_budget_counted': False}]   # counted, as _security_review_turn does
        with self.assertRaisesRegex(RuntimeError, r'SECURITY budget has no room to re-dispatch the void turn \(reviewer mutated'):
            co._redispatch_budget('SECURITY', voided)
        cap = rc.budget_policy.BUDGET_CAPS['POLISH-Q'][0]
        co.state['turns'] += [{'phase': 'POLISH-Q'}] * (cap - 1) + [{'phase': 'POLISH-Q', 'invocation_budget_counted': False}]
        co._redispatch_budget('POLISH-Q', voided)   # POLISH-Q skips refunded rows, like polish_calls
        co.state['turns'].append({'phase': 'POLISH-Q'})
        with self.assertRaisesRegex(RuntimeError, 'POLISH-Q budget has no room'):
            co._redispatch_budget('POLISH-Q', voided)
        co._redispatch_budget('EXEC', voided)   # only the W stages have a stage cap here

    def finish_rows(self, state):
        return [row for row in state['lifecycle']['receipts'] if row['stage'] == 'FINISH']

    # --- FIELD-19: .gitignore coverage is known at start; the SECURITY HOLD names a recovery that works ------------------------
    def test_an_uncovered_gitignore_warns_at_start_and_an_in_run_edit_recovers_the_security_hold(self):
        (self.workspace / '.gitignore').write_text('__pycache__/\n*.cache\n.review-loop/\n')
        rc.subprocess.run(['git', 'commit', '-qam', 'narrow ignore rules'], cwd=self.workspace, check=True)
        held = self.run_coordinator('--lifecycle-mode', 'on')   # the run proceeds: a warning, not a gate
        missing = ['environment-and-config', 'keys-and-certificates', 'ssh-private-keys']
        self.assertIn('WARNING: the tracked .gitignore does not cover environment-and-config, keys-and-certificates, '
                      'ssh-private-keys', held.stdout, held.stdout + held.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        start = state['lifecycle']['ignore_coverage_at_start']
        self.assertTrue(start['checked'])
        self.assertTrue(set(missing) <= set(start['uncovered']))
        [security] = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'SECURITY']
        self.assertEqual((state['status'], security['preflight']['status']), ('HOLD', 'review-required'))
        self.assertEqual(security['preflight']['uncovered_ignore'], start['uncovered'])   # one computation, one answer
        self.assertIn('To recover, add the patterns to the tracked .gitignore in the worktree, neither committed nor staged',
                      state['hold_reason'])
        self.assertIn('plain resume keeps the HOLD; resume --add-rounds N (1-10) continues with the pending review',
                      state['hold_reason'])
        (self.workspace / '.gitignore').write_text(COVERING_GITIGNORE)   # the operator's in-run edit, not committed
        resumed = self.run_operator_action('resume', '--lifecycle-mode', 'on')
        self.assertIn(DONE, resumed.stdout, resumed.stdout + resumed.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        security = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'SECURITY'][-1]
        self.assertEqual((security['preflight']['status'], security['preflight']['uncovered_ignore']), ('clean', []))
        self.assertEqual(rc.subprocess.run(['git', 'status', '--porcelain', '.gitignore'], cwd=self.workspace, check=True,
                                           capture_output=True, text=True).stdout.strip(), 'M .gitignore')   # ships with the work

    def test_a_covering_gitignore_gives_no_start_warning(self):
        out = io.StringIO()
        with mock.patch('sys.stdout', out):
            co = rc.Coordinator(self.args())
        self.assertEqual(co.state['lifecycle']['ignore_coverage_at_start'], {'checked': True, 'uncovered': []})
        self.assertNotIn('.gitignore', out.getvalue())
        script = rc.Coordinator._security_script   # a failed check only notes it; the run is created

        def failing(me, name, *args):
            if name == 'security_preflight.py':
                raise RuntimeError('security_preflight.py could not run: no interpreter')
            return script(me, name, *args)
        out, self.run_dir = io.StringIO(), self.root / 'unchecked'
        with mock.patch.object(rc.Coordinator, '_security_script', autospec=True, side_effect=failing), mock.patch('sys.stdout', out):
            co = rc.Coordinator(self.args())
        self.assertEqual(co.state['lifecycle']['ignore_coverage_at_start'], {'checked': False})
        self.assertIn('NOTE: .gitignore coverage could not be checked at start', out.getvalue())

    def test_a_no_op_worktree_run_goes_through_every_stage_and_reaches_done_only_after_security(self):
        result = self.run_coordinator('--lifecycle-mode', 'on')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(DONE, result.stdout)
        state = json.loads((self.run_dir / 'state.json').read_text())
        tree = rc.git_snapshot(self.workspace)[0]
        self.assertEqual((state['status'], state['acceptance_state'], state['lifecycle']['stage'], state['next']),
                         ('DONE', 'PENDING', 'DONE', 'done'))
        self.assertEqual([row['stage'] for row in state['lifecycle']['receipts']],
                         ['FINISH', 'POLISH-Q', 'DOCS', 'SECURITY'])   # DONE only after SECURITY
        [security] = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'SECURITY']
        self.assertEqual((security['status'], security['route'], security['review']['status'], security['review']['finding_ids']),
                         ('READY', 'DONE', 'APPROVE', []))
        review = next(row for row in state['turns'] if row['sequence'] == security['review']['sequence'])
        self.assertEqual((review['role'], review['phase'], review['fresh'], review['snapshot_before']),
                         ('reviewer', 'SECURITY', True, tree))
        prompt = (self.run_dir / 'evidence' / f"{review['sequence']:03d}-security-reviewer.prompt.txt").read_text()
        for needle in ('Role: security reviewer, fresh. Phase: SECURITY.', 'delta.patch',
                       'CRITICAL, MAJOR and SECURITY findings stop delivery; report a MINOR or LOW security concern as MINOR'):
            self.assertIn(needle, prompt)
        [docs] = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'DOCS']
        self.assertEqual((docs['status'], docs['route'], docs['docs_paths'], docs['candidate_oid'], docs['output_oid']),
                         ('READY', 'SECURITY', [], tree, tree))
        writer = next(row for row in state['turns'] if row['sequence'] == docs['sequence'])
        self.assertEqual((writer['role'], writer['phase'], writer['fresh']), ('author', 'DOCS', True))
        prompt = (self.run_dir / 'evidence' / f"{docs['sequence']:03d}-docs-author.prompt.txt").read_text()
        self.assertIn('Role: docs writer, fresh. Phase: DOCS.', prompt)
        self.assertIn('Documentation paths you may write: CHANGELOG.md.', prompt)
        self.assertEqual(state['config']['docs_file'], str((self.workspace / 'CHANGELOG.md').resolve()))   # doc 6 W default
        [security] = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'SECURITY']
        preflight = security['preflight']   # a no-op run still scans
        self.assertEqual((security['sensitive_paths'], preflight['exit'], preflight['status'], preflight['reason']),
                         ([], 0, 'clean', None))
        self.assertGreaterEqual(preflight['scanned_files'], 3)
        self.assertTrue(Path(preflight['report']).is_file())
        baseline = json.loads(Path(state['lifecycle']['security_baseline']['path']).read_text())
        self.assertNotIn('sum_ints.py', baseline['state']['worktree'])   # captured before the author's first write
        self.assertNotIn('docs_file', json.loads((Path(rc.__file__).parent / 'paired-session-config.example.json').read_text()))
        for row in (next(row for row in state['turns'] if row['phase'] == 'FINISH'),
                    next(row for row in state['turns'] if row['role'] == 'author' and row['phase'] == 'EXEC')):
            prompt = (self.run_dir / 'evidence' / f"{row['sequence']:03d}-{row['phase'].lower()}-author.prompt.txt").read_text()
            self.assertIn('Reserved for the DOCS stage; do not edit: CHANGELOG.md.', prompt)   # earlier writers know
        [polish] = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'POLISH-Q']
        names = ['python-reviewer', 'code-reviewer', 'silent-failure-hunter', 'pr-test-analyzer']   # sum_ints.py is Python
        [reviewer] = [row for row in state['turns'] if row['role'] == 'reviewer' and row['phase'] == 'EXEC']
        self.assertEqual({row['observed_test'] for row in polish['specialist_turns']}, {None})
        self.assertEqual({row['reused_test_evidence'] for row in polish['specialist_turns']}, {reviewer['sequence']})
        self.assertNotIn('review', [row for row in state['lifecycle']['receipts'] if row['stage'] == 'DOCS'][0])
        self.assertEqual((polish['status'], polish['specialists'], polish['skipped'], polish['output_oid']),
                         ('READY', names, False, tree))
        turns = [row for row in state['turns'] if row['phase'] == 'POLISH-Q']
        self.assertEqual([(row['role'], row['fresh']) for row in turns], [('reviewer', True)] * 4)
        prompt = (self.run_dir / 'evidence' / f"{turns[0]['sequence']:03d}-polish-q-reviewer.prompt.txt").read_text()
        self.assertIn('Role: specialist python-reviewer, fresh. Phase: POLISH-Q.', prompt)
        self.assertIn('# Python Code Review', prompt)   # the frozen agent body is inlined without front matter
        self.assertNotIn('tier: cheap', prompt)
        for needle in ('Changed paths: sum_ints.py', 'delta.patch', 'Commands you may run exactly as written',
                       'Return verified_claims as an array', 'that is not a failure and not a reason to HOLD'):
            self.assertIn(needle, prompt)   # the EXEC reviewer protocol travels with the inlined body
        self.assertEqual(state['lifecycle']['candidate_oid'], tree)   # bound to the last reviewed tree
        [finish] = self.finish_rows(state)
        self.assertEqual((finish['status'], finish['candidate_oid'], finish['output_oid'], finish['request_id'], finish['epoch']),
                         ('READY', tree, tree, 'w-FINISH-0-0', 0))
        turn = next(row for row in state['turns'] if row['sequence'] == finish['sequence'])
        self.assertTrue(any(row['role'] == 'gate' and row['snapshot_before'] == tree for row in state['turns']))
        self.assertEqual((turn['role'], turn['phase'], turn['fresh']), ('author', 'FINISH', True))
        again = self.run_operator_action('resume', '--lifecycle-mode', 'on')
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn(DONE, again.stdout)
        self.assertEqual(len(json.loads((self.run_dir / 'state.json').read_text())['turns']), len(state['turns']))

    def test_lifecycle_writers_see_current_operator_evidence(self):
        self.host_tests = 'off'   # these pin the stop of a run without a host test run
        (self.workspace / 'feature.py').write_text(''.join(f'VALUE_{i} = {i}\n' for i in range(30)))
        (self.workspace / 'test_feature.py').write_text(
            'import unittest\n\nclass Smoke(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n')
        for kind in ('missing', 'current', 'stale', 'damaged'):
            with self.subTest(kind=kind):
                self.run_dir = self.root / f'writers-{kind}'
                co = rc.Coordinator(self.args('--review-only', '--quality-writers', 'both', '--max-invocations', '80',
                                              '--exec-turn-timeout', '10'))
                tree = rc.git_snapshot(self.workspace)[0]
                if kind != 'missing':
                    log = self.root / 'host-verification.log'
                    log.write_text('host tests passed\n')
                    args = types.SimpleNamespace(command=co.args.test_command, exit_code=0, cwd=None, log=str(log),
                                                 log_sha256=hashlib.sha256(log.read_bytes()).hexdigest(),
                                                 note='private operator note')
                    rc.opv.attach(co, args, 'older-tree' if kind == 'stale' else tree, rc.atomic_json)
                    if kind == 'damaged':
                        Path(co.state['operator_verifications'][0]['log_evidence']).write_text('damaged log\n')
                dispatch = co._lifecycle_writer
                seen = set()

                def check_writer(request, label, prompt):
                    if label == 'finisher':
                        return dispatch(request, label, prompt)
                    rulings = co.operator_rulings_prompt('author')
                    if label == 'docs writer':
                        expected = (wl.docs_prompt(co.state['config'].get('docs_file'), sorted(co._docs_allowlist()),
                                                   co.run_dir.name, co.workitem.read_text(encoding='utf-8'))
                                    + rulings + co._docs_feedback_prompt())
                    else:
                        writer = label.removeprefix('POLISH-Q ')
                        paths = co._changed_paths()
                        if writer == 'test-writer':
                            paths = [path for path in paths if wl.is_test_path(path)]
                        body = co._simplifier_body() if writer == 'simplifier' else ''
                        expected = (wl.writer_prompt(writer, body, paths, co.args.test_command, co._docs_reserved_note())
                                    + '\n' + rc.LONG_COMMAND_RULE + rulings)
                    result = dispatch(request, label, prompt)
                    filename = f"{result['sequence']:03d}-{request['stage'].lower()}-author.prompt.txt"
                    actual = (co.evidence / filename).read_text()
                    if kind == 'current':
                        base, header, block = actual.partition('\n## Operator-verified evidence for this exact tree')
                        self.assertTrue(header)
                        self.assertEqual(base, expected)
                        self.assertIn(tree, block)
                        self.assertIn('host tests passed', block)
                        self.assertNotIn('private operator note', block)
                    else:
                        self.assertEqual(actual, expected)
                    seen.add(label)
                    return result

                with mock.patch.object(co, '_lifecycle_writer', side_effect=check_writer):
                    self.assertEqual(co.drive(), 'DONE')
                self.assertEqual(seen, {'POLISH-Q simplifier', 'POLISH-Q test-writer', 'docs writer'})
                for phase in ('POLISH-Q', 'SECURITY'):
                    for turn in (row for row in co.state['turns'] if row['role'] == 'reviewer' and row['phase'] == phase):
                        prompt = (co.evidence / f"{turn['sequence']:03d}-{phase.lower()}-reviewer.prompt.txt").read_text()
                        self.assertIn(rc.MISSING_HOST_TEST_RULE, prompt)
                        if kind == 'current':
                            self.assertEqual(turn['operator_test_evidence'], 'V001')
                            self.assertIn('The configured test passed on this tree', prompt)
                            self.assertFalse(any(rc.command_invokes_test(row['command'], co.args.test_command)
                                                 for row in turn['observed_commands']))
                self.assertFalse(co.open_findings())
                self.assertTrue(co.state['lifecycle']['quality_writers']['baseline']['passed'])

    def test_a_finish_write_reopens_exec_review_without_a_second_gate_before_finishing_again(self):
        result = self.run_coordinator('--lifecycle-mode', 'on', env={'FAKE_FINISH_WRITE': '1'})
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        first, second = self.finish_rows(state)
        self.assertNotEqual(first['output_oid'], first['candidate_oid'])   # the finisher changed the reviewed tree
        self.assertEqual((first['epoch'], second['epoch'], state['lifecycle']['epoch']), (0, 1, 1))
        self.assertEqual((second['candidate_oid'], second['output_oid']), (first['output_oid'], first['output_oid']))
        between = [(row['role'], row['phase']) for row in state['turns']
                   if first['sequence'] < row['sequence'] < second['sequence']]
        self.assertIn(('reviewer', 'EXEC'), between)
        self.assertNotIn(('gate', 'EXEC'), between)   # WI-GATE1: the gate runs once; the reviewer reviews the write
        self.assertIn('# finisher fix', (self.workspace / 'sum_ints.py').read_text())

    def test_a_finisher_hold_and_an_uncertain_finish_turn_resume_with_stable_requests(self):
        held = self.run_coordinator('--lifecycle-mode', 'on', env={'FAKE_FINISH_HOLD': '1'})
        self.assertIn('HOLD: finisher: Fake finisher held.', held.stdout, held.stdout + held.stderr)
        co = rc.Coordinator(self.args(action='resume'))
        [hold_row] = self.finish_rows(co.state)
        self.assertEqual((hold_row['status'], co.state['lifecycle']['stage'], co.state['next']), ('HOLD', 'FINISH', 'finish'))
        request = wl.stage_request(co.state['lifecycle'], 'finisher')   # the attempt a crashed CLI left in flight
        co.state['lifecycle']['writer_git'] = {**co._writer_git_state(), 'sequence': co.state['sequence']}
        co.state['lifecycle'] = rc.lifecycle_spine.begin(co.state['lifecycle'], request)
        co.state.update(status='ACTIVE', hold_reason='', active={'pid': 43220, 'role': 'author', 'phase': 'FINISH',
                                                                  'sequence': co.state['sequence'] + 1})
        co.save()
        crashed = rc.Coordinator(self.args(action='resume'))
        self.assertEqual(crashed.resume(), 'HOLD')
        self.assertIn('uncertain in-flight', crashed.state['hold_reason'])
        with mock.patch.object(rc, 'retry_killpg_eperm', side_effect=ProcessLookupError):
            self.assertEqual(crashed.resume(retry_uncertain=True), 'DONE')
        rows = self.finish_rows(crashed.state)
        self.assertEqual([(row['request_id'], row['status']) for row in rows],
                         [('w-FINISH-0-0', 'HOLD'), (request['request_id'], 'READY')])
        self.assertEqual(request['request_id'], 'w-FINISH-0-1')
        self.assertIsNone(crashed.state['lifecycle']['pending'])
        self.assertEqual(crashed.state['abandoned_turns'][-1]['phase'], 'FINISH')

    def test_a_finisher_that_commits_holds_without_a_receipt(self):
        result = self.run_coordinator('--lifecycle-mode', 'on', env={'FAKE_FINISH_COMMIT': '1'})
        self.assertIn('HOLD: finisher changed HEAD, refs or the index', result.stdout, result.stdout + result.stderr)
        self.assertIn('(the turn failed: author changed HEAD or the branch', result.stdout)   # INT-2c: the original error stays
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual((state['lifecycle']['stage'], self.finish_rows(state)), ('FINISH', []))
        self.assertEqual(state['lifecycle']['pending']['request_id'], 'w-FINISH-0-0')   # never completed
        again = self.run_operator_action('resume', '--lifecycle-mode', 'on')
        self.assertIn('HOLD: finisher changed HEAD, refs or the index', again.stdout, again.stdout + again.stderr)
        self.assertEqual(len(json.loads((self.run_dir / 'state.json').read_text())['turns']), len(state['turns']))
        violating = next(row for row in state['turns'] if row['phase'] == 'FINISH')
        self.assertEqual(violating['discarded'], 'git guard')
        blocked = self.run_operator_action('note', '--lifecycle-mode', 'on', '--replan', '--text', 'Keep the original scope.')
        self.assertIn('HOLD: finisher changed HEAD, refs or the index', blocked.stdout)
        self.assertFalse((self.run_dir / 'replans').exists())
        rc.subprocess.run(['git', 'reset', '-q', '--mixed', 'HEAD~1'], cwd=self.workspace, check=True)   # operator restore
        restored = self.run_operator_action('resume', '--lifecycle-mode', 'on')
        self.assertIn(DONE, restored.stdout, restored.stdout + restored.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        [finish] = self.finish_rows(state)
        self.assertNotEqual(finish['sequence'], violating['sequence'])   # a fresh FINISH, not the violator's READY
        self.assertEqual(finish['request_id'], 'w-FINISH-0-0')

    def test_finish_binds_the_last_reviewed_snapshot_and_refuses_a_stale_tree(self):
        co = rc.Coordinator(self.args())
        tree = rc.git_snapshot(self.workspace)[0]
        co.state['turns'] = [{'role': 'reviewer', 'phase': 'EXEC', 'snapshot_before': tree, 'sequence': 1},
                             {'role': 'gate', 'phase': 'EXEC', 'snapshot_before': tree, 'sequence': 2}]
        self.assertEqual(co.start_polish_or_done(), 'ACTIVE')
        self.assertEqual((co.state['lifecycle']['stage'], co.state['lifecycle']['candidate_oid'], co.state['next']),
                         ('FINISH', tree, 'finish'))
        convergence = co.state['lifecycle']['exec_convergence']   # v3.8.1: plus the approved manifest
        self.assertEqual({key: convergence[key] for key in ('tree', 'reviewer_sequence', 'gate_sequence')},
                         {'tree': tree, 'reviewer_sequence': 1, 'gate_sequence': 2})
        self.assertEqual(co._approval_manifest(convergence), dict(rc.git_snapshot(self.workspace)[1]))
        other = 'f' * 64
        initial_state = (self.run_dir / 'state.json').read_text()
        for turns in ([{'role': 'gate', 'phase': 'EXEC', 'snapshot_before': tree, 'sequence': 1}],   # gate alone
                      [{'role': 'reviewer', 'phase': 'EXEC', 'snapshot_before': other, 'sequence': 1},
                       {'role': 'gate', 'phase': 'EXEC', 'snapshot_before': tree, 'sequence': 2}],   # reviewer saw another tree
                      [{'role': 'reviewer', 'phase': 'EXEC', 'snapshot_before': other, 'sequence': 1},
                       {'role': 'gate', 'phase': 'EXEC', 'snapshot_before': other, 'sequence': 2}]):   # both stale
            with self.subTest(turns=turns):
                (self.run_dir / 'state.json').write_text(initial_state)
                stale = rc.Coordinator(self.args(action='resume'))
                stale.state['lifecycle'].update(stage='EXEC', candidate_oid=None)
                stale.state.update(turns=turns, gate_ran=True, next='gate', phase='EXEC',
                                   status='ACTIVE', pending_reviewer_result_sequence=1)
                self.assertEqual(stale.start_polish_or_done(), 'ACTIVE')
                self.assertEqual((stale.state['lifecycle']['stage'], stale.state['lifecycle']['candidate_oid'],
                                  stale.state['gate_ran'], stale.state['next']), ('EXEC', None, True, 'reviewer'))
                self.assertIsNone(stale.state['pending_reviewer_result_sequence'])
                stale = rc.Coordinator(self.args(action='resume'))
                self.assertEqual(stale.start_polish_or_done(), 'HOLD')
                self.assertEqual(stale.state['hold_reason'],
                                 'stale EXEC approval: the reviewer did not review the current tree')
                self.assertEqual((stale.state['lifecycle']['stage'], stale.state['lifecycle']['candidate_oid'],
                                  stale.state['gate_ran'], stale.state['next']), ('EXEC', None, True, 'reviewer'))   # WI-GATE1: gate stays spent

    def test_lifecycle_keys_are_operator_only_for_worktree_runs(self):
        profile = self.workspace / '.review-loop' / 'paired-session.json'
        profile.parent.mkdir()
        profile.write_text(json.dumps({'docs_file': 'CHANGELOG.md', 'skip_quality_polish': 'true'}))
        argv = self.command('--lifecycle-mode', 'on')[2:]
        args = rc.configure_parser(rc.parser(), argv).parse_args(argv)
        self.assertEqual(args.workspace_lifecycle_keys, ['docs_file', 'skip_quality_polish'])
        with self.assertRaisesRegex(ValueError, 'lifecycle keys from a workspace profile: docs_file, skip_quality_polish'):
            rc.Coordinator(args)
        self.assertFalse((self.run_dir / 'state.json').exists())
        legacy = self.command()[2:]   # lifecycle off: the workspace profile keeps working as before
        self.assertEqual(rc.Coordinator(rc.configure_parser(rc.parser(), legacy).parse_args(legacy)).state['config']['docs_file'],
                         str(self.workspace / 'CHANGELOG.md'))
        operator = self.root / 'operator.json'
        operator.write_text(json.dumps({'docs_file': 'CHANGELOG.md', 'lifecycle_mode': 'on'}))
        self.run_dir = self.root / 'operator-run'
        argv = self.command('--config', str(operator))[2:]
        co = rc.Coordinator(rc.configure_parser(rc.parser(), argv).parse_args(argv))
        self.assertEqual((co.state['config']['docs_file'], co.state['lifecycle']['format']),
                         (str(self.workspace / 'CHANGELOG.md'), 'worktree'))

    def test_a_recorded_finish_turn_is_reused_instead_of_a_second_dispatch(self):
        for changed in (False, True):
            with self.subTest(changed=changed):
                self.run_dir = self.root / ('reuse-changed' if changed else 'reuse')
                self.check_recorded_finish_reuse(changed)

    def check_recorded_finish_reuse(self, changed):
        co = rc.Coordinator(self.args())
        tree = rc.git_snapshot(self.workspace)[0]
        (co.context / 'plan.md').write_text('Plan\n')
        co.state['lifecycle'].update(stage='FINISH', candidate_oid=tree)
        request = wl.stage_request(co.state['lifecycle'], 'finisher')
        co.state['lifecycle']['writer_git'] = {**co._writer_git_state(), 'sequence': co.state['sequence']}
        co.state['lifecycle'] = rc.lifecycle_spine.begin(co.state['lifecycle'], request)
        co.state['turns'].append({'role': 'author', 'phase': 'FINISH', 'sequence': co.state['sequence'] + 1,
                                  'answer': {'status': 'READY', 'body': 'done'}, 'snapshot_after': tree})
        if changed:   # the tree moved before the replay (e.g. an operator restore): the receipt binds the tree now
            (self.workspace / 'tracked.txt').write_text('changed before replay\n')
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('second FINISH dispatch')):
            co.worktree_finish_turn()   # the coordinator crashed after the turn was recorded, before its receipt
        [row] = self.finish_rows(co.state)
        now = rc.git_snapshot(self.workspace)[0]
        self.assertEqual((row['request_id'], row['status'], row['sequence'], row['output_oid']),
                         (request['request_id'], 'READY', co.state['sequence'] + 1, now))
        self.assertEqual((co.state['lifecycle']['stage'], co.state['next']),
                         ('EXEC', 'reviewer') if changed else ('POLISH-Q', 'polish-q'))
        self.assertNotIn('writer_git', co.state['lifecycle'])

    def test_a_finish_write_at_the_exec_round_limit_uses_no_round(self):   # WI-GATE1 R5 (was: ... _holds)
        result = self.run_coordinator('--lifecycle-mode', 'on', '--max-exec-rounds', '1', env={'FAKE_FINISH_WRITE': '1'})
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual((state['exec_rounds'], state['lifecycle']['epoch']), (1, 1))
        self.assertNotIn('round_limit_hold', state)
        self.assertIn('EXEC round limit reached after a FINISH write', rc.ROUND_LIMIT_REASONS)   # a v3.8.x HOLD is still known

    def test_a_crash_after_a_git_guard_violation_never_reuses_that_finish_turn(self):
        co = rc.Coordinator(self.args())
        tree = rc.git_snapshot(self.workspace)[0]
        co.state['lifecycle'].update(stage='FINISH', candidate_oid=tree)
        request = wl.stage_request(co.state['lifecycle'], 'finisher')
        co.state['lifecycle']['writer_git'] = {**co._writer_git_state(), 'sequence': co.state['sequence']}
        co.state['lifecycle'] = rc.lifecycle_spine.begin(co.state['lifecycle'], request)
        co.state['turns'].append({'role': 'author', 'phase': 'FINISH', 'sequence': co.state['sequence'] + 1,
                                  'answer': {'status': 'READY', 'body': 'done'}, 'snapshot_after': tree})
        (self.workspace / 'tracked.txt').write_text('staged by the finisher\n')
        rc.subprocess.run(['git', 'add', 'tracked.txt'], cwd=self.workspace, check=True)   # the index moved
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('dispatched past the guard')), \
                self.assertRaisesRegex(RuntimeError, 'finisher changed HEAD, refs or the index'):
            co.worktree_finish_turn()   # the crash came before the post-invoke check
        self.assertEqual(co.state['turns'][-1]['discarded'], 'git guard')
        rc.subprocess.run(['git', 'reset', '-q', 'tracked.txt'], cwd=self.workspace, check=True)   # operator restore
        co.context.mkdir(parents=True, exist_ok=True)
        (co.context / 'plan.md').write_text('plan\n')
        with mock.patch.object(co, 'invoke', side_effect=RuntimeError('fresh FINISH dispatch')), \
                self.assertRaisesRegex(RuntimeError, 'fresh FINISH dispatch'):
            co.worktree_finish_turn()

    def test_explicit_cli_values_and_resume_follow_the_operator_only_rule(self):
        profile = self.workspace / '.review-loop' / 'paired-session.json'
        profile.parent.mkdir()
        profile.write_text(json.dumps({'docs_file': 'CHANGELOG.md'}))
        argv = self.command('--lifecycle-mode', 'on', '--docs-file', 'CHANGELOG.md')[2:]   # the CLI value wins
        co = rc.Coordinator(rc.configure_parser(rc.parser(), argv).parse_args(argv))
        self.assertEqual(co.state['config']['docs_file'], str(self.workspace / 'CHANGELOG.md'))
        profile.write_text(json.dumps({'docs_file': 'CHANGELOG.md', 'skip_quality_polish': 'true'}))   # written later
        resume = self.command('--lifecycle-mode', 'on', '--docs-file', 'CHANGELOG.md')
        resume[2] = 'resume'
        with self.assertRaisesRegex(ValueError, 'lifecycle keys from a workspace profile: skip_quality_polish'):
            rc.Coordinator(rc.configure_parser(rc.parser(), resume[2:]).parse_args(resume[2:]))
        profile.write_text(json.dumps({'docs_file': 'CHANGELOG.md'}))   # same value as saved, from the profile
        abort = self.command('--lifecycle-mode', 'on')
        abort[2] = 'abort'   # operator actions that never read these keys still work
        rc.Coordinator(rc.configure_parser(rc.parser(), abort[2:]).parse_args(abort[2:]))

    def test_a_specialist_blocker_goes_to_the_fix_leg_and_only_its_owner_can_close_it(self):
        self.existing_change()   # WI-POSTGATE: the POLISH-Q fix leg is review-only (owner Q1)
        result = self.run_coordinator('--review-only', '--lifecycle-mode', 'on', '--max-invocations', '60',
                                      env={'FAKE_SPECIALIST_BLOCK': 'code-reviewer'})
        self.assertIn('HOLD: POLISH-Q blockers remain after the fix: ', result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        first, second = [row for row in state['finding_ledger'] if row['source'] == 'specialist:code-reviewer']
        self.assertEqual((first['status'], first['owner_role'], first['severity']), ('fixed', 'specialist:code-reviewer', 'CRITICAL'))
        self.assertEqual(second['status'], 'open')   # the owner re-reviewed the fixed tree and found a new blocker
        phases = [(row['role'], row['phase']) for row in state['turns'] if row['sequence'] > first['origin_round']]
        self.assertEqual(phases[:2], [('reviewer', 'POLISH-Q')] * 2)   # silent-failure-hunter, pr-test-analyzer
        self.assertEqual(phases[2:4], [('author', 'EXEC'), ('reviewer', 'POLISH-Q')])   # the fix, then the owner
        self.assertIn('# specialist fix', (self.workspace / 'sum_ints.py').read_text())   # the author got the blocker
        self.assertEqual((state['lifecycle']['stage'], state['next']), ('POLISH-Q', 'polish-fix'))
        co = rc.Coordinator(self.args('--review-only', '--max-invocations', '60', action='resume'))
        for role in (None, 'persistent-reviewer', 'specialist:python-reviewer'):   # None: the real persistent path
            with self.subTest(role=role), self.assertRaisesRegex(RuntimeError, 'requires its owning specialist'):
                co.apply_dispositions([{'id': second['id'], 'disposition': 'fixed', 'evidence': 'not mine'}],
                                      999, [second['id']], role)
        self.assertNotIn(second['id'], co.open_findings_prompt())   # the persistent reviewer is not asked to close it
        self.assertNotIn(second['id'], [row['id'] for row in co._reviewer_open_findings()])
        again = self.run_operator_action('resume', '--review-only', '--lifecycle-mode', 'on', '--max-invocations', '60')
        # a second fix round on a new tree; its owner closes F002, the write replays EXEC + gate + FINISH + POLISH-Q
        self.assertIn(DONE, again.stdout, again.stdout + again.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual([row['status'] for row in state['finding_ledger'] if row['id'] == second['id']], ['fixed'])
        first_fix, second_fix = state['lifecycle']['polish_fixes']
        self.assertEqual((first_fix['epoch'], second_fix['epoch'], second_fix['base_tree']), (0, 0, first_fix['tree']))
        self.assertEqual((state['lifecycle']['epoch'], state['lifecycle']['counts_epoch'],
                          state['lifecycle']['specialist_counts']['code-reviewer']), (1, 1, 1))   # caps are per epoch

    def test_the_operator_withdraws_specialist_blockers_at_a_polish_fix_hold_and_the_run_reaches_done(self):
        self.existing_change()   # WI-POSTGATE: the POLISH-Q fix leg is review-only (owner Q1)
        # v3.8.4 (poker-tools runs 4c1e6a6d, fe39d674): a specialist blocker the author cannot fix was a dead end
        result = self.run_coordinator('--review-only', '--lifecycle-mode', 'on', '--max-invocations', '60',
                                      env={'FAKE_SPECIALIST_BLOCK': 'code-reviewer'})
        self.assertIn('HOLD: POLISH-Q blockers remain after the fix: ', result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        [row] = [row for row in state['finding_ledger'] if row['source'] == 'specialist:code-reviewer' and row['status'] == 'open']
        epoch = state['lifecycle']['epoch']
        co = rc.Coordinator(self.args('--review-only', '--max-invocations', '60'))
        co.args.finding, co.args.reason = [row['id']], 'The sandbox cannot start the database; the host run passed.'
        co.args.expect = co.operator_intent('withdraw-findings', None, None)['digest']
        with mock.patch('builtins.print') as printed:
            self.assertEqual(co.withdraw_findings(), 'HOLD')   # the run stays held; resume continues
        self.assertIn('no POLISH-Q blocker remains', printed.call_args[0][0])
        self.assertEqual((co.state['phase'], co.state['next'], co.state['lifecycle']['stage'], co.state['lifecycle']['epoch']),
                         ('EXEC', 'reviewer', 'EXEC', epoch + 1))
        self.assertNotIn('fix_base', co.state['lifecycle'])
        again = self.run_operator_action('resume', '--review-only', '--lifecycle-mode', 'on', '--max-invocations', '60')
        self.assertIn(DONE, again.stdout, again.stdout + again.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual([item['status'] for item in state['finding_ledger'] if item['id'] == row['id']], ['withdrawn'])

    def test_a_withdrawal_at_a_budget_hold_raised_mid_pass_still_reaches_done(self):
        self.existing_change()   # WI-POSTGATE: the POLISH-Q fix leg is review-only (owner Q1)
        # v3.8.4 Opus review: the budget ran out inside a POLISH-Q pass, so its request was still pending
        result = self.run_coordinator('--review-only', '--lifecycle-mode', 'on', '--max-invocations', '60',
                                      env={'FAKE_SPECIALIST_BLOCK': 'code-reviewer'})
        self.assertIn('HOLD: POLISH-Q blockers remain after the fix: ', result.stdout, result.stdout + result.stderr)
        co = rc.Coordinator(self.args('--review-only', '--max-invocations', '60'))
        [row] = [row for row in co.state['finding_ledger'] if row['source'] == 'specialist:code-reviewer' and row['status'] == 'open']
        life = co.state['lifecycle']
        life.update(pending={'request_id': 'w-POLISH-Q-mid-pass', 'stage': 'POLISH-Q'}, specialist_done={'code-reviewer': {}},
                    polish_scope={'request_id': 'w-POLISH-Q-mid-pass', 'base': None, 'paths': None})
        co.state['hold_reason'] = 'POLISH-Q specialist budget exhausted: code-reviewer'
        co.save()
        co.args.finding, co.args.reason = [row['id']], 'The sandbox cannot start the database; the host run passed.'
        co.args.expect = co.operator_intent('withdraw-findings', None, None)['digest']
        self.assertEqual(co.withdraw_findings(), 'HOLD')
        self.assertIsNone(co.state['lifecycle']['pending'])
        self.assertFalse({'specialist_done', 'polish_scope'} & set(co.state['lifecycle']))
        again = self.run_operator_action('resume', '--review-only', '--lifecycle-mode', 'on', '--max-invocations', '60')
        self.assertIn(DONE, again.stdout, again.stdout + again.stderr)

    def test_specialist_rows_are_withdrawable_only_at_a_polish_fix_hold(self):
        co = rc.Coordinator(self.args())
        [row] = co.record_findings('specialist:code-reviewer', 'POLISH-Q', 1, [
            {'severity': 'MAJOR', 'file': 'tracked.txt', 'summary': 'the configured test fails in my sandbox'}])
        co.args.finding, co.args.reason = [row['id']], 'The host run passed.'
        for reason in ('POLISH-Q fix left the tree unchanged; only a fix on a new tree may close a specialist blocker',
                       'POLISH-Q specialist budget exhausted: code-reviewer', 'POLISH-Q blockers remain after the fix: X'):
            with self.subTest(reason=reason):
                co.state.update(status='HOLD', hold_reason=reason)
                self.assertEqual([item['id'] for item in co._withdrawal_rows()], [row['id']])
        co.state.update(status='DONE', acceptance_state='PENDING', hold_reason='')   # elsewhere specialist rows stay excluded
        with self.assertRaisesRegex(ValueError, r'specialist ownership \(except at a POLISH-Q fix HOLD\)'):
            co._withdrawal_rows()
        co.state.update(status='HOLD', hold_reason='POLISH-Q fix left the tree unchanged; ...')
        [secured] = co.record_findings('specialist:code-reviewer', 'POLISH-Q', 2, [
            {'severity': 'MAJOR', 'file': 'tracked.txt', 'summary': 'injection', 'security': True}])
        co.args.finding = [secured['id']]
        with self.assertRaisesRegex(ValueError, 'cannot be withdrawn'):   # a blocking security row still cannot go
            co._withdrawal_rows()

    def test_a_specialist_sees_a_current_operator_record_with_the_sandbox_rule(self):
        co = rc.Coordinator(self.args())
        tree = rc.git_snapshot(self.workspace)[0]
        self.assertEqual(co._specialist_operator_evidence(tree), '')   # no record: the prompt keeps its bytes
        log = self.root / 'host.log'
        log.write_text('ok\n')
        rc.opv.attach(co, types.SimpleNamespace(command='python3 -m unittest', cwd=None, exit_code=0, log=str(log),
                                                log_sha256=hashlib.sha256(b'ok\n').hexdigest(), note='host run'),
                      tree, rc.atomic_json)
        block = co._specialist_operator_evidence(tree)
        self.assertIn(f'(snapshot {tree})', block)
        self.assertTrue(block.endswith(rc.SPECIALIST_OPERATOR_TEST_RULE))

    def test_a_fix_that_leaves_the_tree_unchanged_cannot_close_a_blocker(self):
        self.existing_change()   # WI-POSTGATE: the POLISH-Q fix leg is review-only (owner Q1)
        tree = rc.git_snapshot(self.workspace)[0]
        for candidate in (tree, 'tree-of-an-earlier-epoch-round'):   # first fix round; a later round on its own base
            with self.subTest(candidate=candidate):
                self.run_dir = self.root / ('first' if candidate == tree else 'later')
                co = rc.Coordinator(self.args('--review-only'))
                [finding] = co.record_findings('specialist:code-reviewer', 'POLISH-Q', 1, [
                    {'severity': 'CRITICAL', 'file': 'tracked.txt', 'summary': 'held blocker'}])
                co.state['lifecycle'].update(stage='POLISH-Q', candidate_oid=candidate, fix_base=tree)
                co.state.update(next='polish-recheck', phase='EXEC', delivered_review='')   # author_turn cleared it
                with mock.patch.object(co, 'invoke', side_effect=AssertionError('re-reviewed an unchanged tree')):
                    co.worktree_polish_recheck_turn()
                self.assertEqual((co.state['status'], co.state['next']), ('HOLD', 'polish-fix'))
                self.assertIn('POLISH-Q fix left the tree unchanged', co.state['hold_reason'])
                self.assertIn('Delivered review:', co._author_prompt())   # the next fix round sees the blocker
                self.assertEqual(json.loads(co.state['delivered_review'])['findings'][0]['id'], finding['id'])

    def test_a_recheck_replay_keeps_the_owners_already_done(self):
        self.existing_change()   # WI-POSTGATE: the POLISH-Q fix leg is review-only (owner Q1)
        co = rc.Coordinator(self.args('--review-only'))
        tree = rc.git_snapshot(self.workspace)[0]
        for name in ('code-reviewer', 'pr-test-analyzer'):
            co.record_findings('specialist:' + name, 'POLISH-Q', 1, [
                {'severity': 'CRITICAL', 'file': 'tracked.txt', 'summary': name + ' blocker'}])
        done = {'name': 'code-reviewer', 'sequence': 7}
        co.state['lifecycle'].update(stage='POLISH-Q', candidate_oid='old', fix_base='old', recheck={
            'tree': tree, 'owners': ['code-reviewer', 'pr-test-analyzer'], 'done': {'code-reviewer': done}})
        calls = []
        with mock.patch.object(co, 'materialize_review_context'), \
                mock.patch.object(co, '_specialist_turn', side_effect=lambda name, *_: calls.append(name) or {'name': name}):
            co.worktree_polish_recheck_turn()
        self.assertEqual(calls, ['pr-test-analyzer'])
        [fix] = co.state['lifecycle']['polish_fixes']
        self.assertEqual((fix['recheck_turns'], fix['base_tree'], fix['tree']), ([done, {'name': 'pr-test-analyzer'}], 'old', tree))
        self.assertIn('POLISH-Q blockers remain after the fix', co.state['hold_reason'])
        self.assertEqual((co.state['lifecycle']['fix_base'], co.state['next']), (tree, 'polish-fix'))
        self.assertNotIn('recheck', co.state['lifecycle'])

    def test_the_fix_leg_checks_round_limit_and_owner_budget_before_the_author_writes(self):
        self.existing_change()   # WI-POSTGATE: the POLISH-Q fix leg is review-only (owner Q1)
        co = rc.Coordinator(self.args('--review-only'))
        co.record_findings('specialist:code-reviewer', 'POLISH-Q', 1, [
            {'severity': 'CRITICAL', 'file': 'tracked.txt', 'summary': 'held blocker'}])
        co.state['lifecycle'].update(stage='POLISH-Q', specialist_counts={'code-reviewer': 3})
        co.state['next'] = 'polish-fix'
        with mock.patch.object(co, 'author_turn', side_effect=AssertionError('author wrote')), \
                self.assertRaisesRegex(RuntimeError, 'POLISH-Q specialist budget exhausted: code-reviewer'):
            co.worktree_polish_fix_turn()
        co.record_findings('specialist:pr-test-analyzer', 'POLISH-Q', 1, [
            {'severity': 'CRITICAL', 'file': 'tracked.txt', 'summary': 'second owner'}])
        co.state['lifecycle'].update(specialist_counts={}, polish_calls=30)   # each owner fits, both together do not
        with mock.patch.object(co, 'author_turn', side_effect=AssertionError('author wrote')), \
                self.assertRaisesRegex(RuntimeError, 'POLISH-Q call budget cannot cover the re-reviews'):
            co.worktree_polish_fix_turn()
        co.state['lifecycle']['polish_calls'] = 0
        co.args.max_invocations = co.state['invocations_used'] + 2
        with mock.patch.object(co, 'author_turn', side_effect=AssertionError('author wrote')), \
                self.assertRaisesRegex(RuntimeError, 'the POLISH-Q fix needs at least 3 more invocations'):
            co.worktree_polish_fix_turn()
        co.args.max_invocations = co.state['invocations_used'] + 25
        co.state['exec_rounds'] = co.exec_round_limit()   # WI-GATE1 R5: the POLISH-Q fix uses no EXEC round, so it writes
        with mock.patch.object(co, 'author_turn') as author:
            co.worktree_polish_fix_turn()
        author.assert_called_once()
        self.assertNotIn('round_limit_hold', co.state)

    def test_a_fix_author_that_stopped_before_routing_still_goes_to_the_owners(self):
        self.existing_change()   # WI-POSTGATE: the POLISH-Q fix leg is review-only (owner Q1)
        co = rc.Coordinator(self.args('--review-only'))
        co.state['lifecycle']['stage'] = 'POLISH-Q'
        co.state.update(next='reviewer', phase='EXEC')   # author_turn saved next=reviewer, then the process died
        with mock.patch.object(co, 'reviewer_turn', side_effect=AssertionError('persistent reviewer')), \
                mock.patch.object(co, 'worktree_polish_recheck_turn', side_effect=lambda: co.hold('rechecked')):
            self.assertEqual(co._drive_loop(), 'HOLD')
        self.assertEqual((co.state['next'], co.state['hold_reason']), ('polish-recheck', 'rechecked'))

    def test_a_fixed_specialist_blocker_replays_exec_review_then_finish_and_polish_q(self):
        self.existing_change()   # WI-POSTGATE: the POLISH-Q fix leg is review-only (owner Q1)
        env = {'FAKE_SPECIALIST_BLOCK': 'code-reviewer', 'FAKE_SPECIALIST_BLOCK_ONCE': str(self.root / 'block-once')}
        result = self.run_coordinator('--review-only', '--lifecycle-mode', 'on', '--max-invocations', '60', env=env)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        [finding] = [row for row in state['finding_ledger'] if row['source'] == 'specialist:code-reviewer']
        self.assertEqual(finding['status'], 'fixed')
        first, second = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'POLISH-Q']
        self.assertEqual((first['status'], first['epoch'], second['status'], second['epoch']), ('HOLD', 0, 'READY', 1))
        [fix] = state['lifecycle']['polish_fixes']
        self.assertEqual(([row['name'] for row in fix['recheck_turns']], fix['tree']), (['code-reviewer'], second['candidate_oid']))
        between = [(row['role'], row['phase']) for row in state['turns']
                   if fix['recheck_turns'][0]['sequence'] < row['sequence'] < second['specialist_turns'][0]['sequence']]
        for step in (('reviewer', 'EXEC'), ('author', 'FINISH')):   # the write replays EXEC review
            self.assertIn(step, between)
        self.assertNotIn(('gate', 'EXEC'), between)   # WI-GATE1: the gate runs once
        self.assertIn('# specialist fix', (self.workspace / 'sum_ints.py').read_text())

    def test_a_same_tree_re_review_of_a_held_blocker_is_refused(self):
        self.existing_change()   # WI-POSTGATE: the POLISH-Q fix leg is review-only (owner Q1)
        co = rc.Coordinator(self.args('--review-only'))
        tree = rc.git_snapshot(self.workspace)[0]
        [finding] = co.record_findings('specialist:code-reviewer', 'POLISH-Q', 1, [
            {'severity': 'CRITICAL', 'file': 'tracked.txt', 'summary': 'held blocker'}])
        co.state['lifecycle'].update(stage='POLISH-Q', candidate_oid=tree, receipts=[
            {'stage': 'POLISH-Q', 'status': 'HOLD', 'epoch': 0, 'candidate_oid': tree, 'request_id': 'w-POLISH-Q-0-0'}])
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('re-reviewed the same tree')), \
                self.assertRaisesRegex(RuntimeError, 'need a fix on a new tree, not a re-review: ' + finding['id']):
            co.worktree_polish_turn()

    def test_a_specialist_without_tool_calls_is_retried_once_then_holds(self):
        marker = self.root / 'no-tools-once'
        result = self.run_coordinator('--lifecycle-mode', 'on', env={'FAKE_SPECIALIST_NO_TOOLS_ONCE': str(marker)})
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)   # the retry made tool calls
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual(state['lifecycle']['specialist_counts']['python-reviewer'], 2)
        self.assertEqual([row.get('discarded') for row in state['turns'] if row['phase'] == 'POLISH-Q'][:2],
                         ['no tool calls', None])   # the discarded turn stays marked, the retry counts
        self.run_dir = self.root / 'no-tools'
        result = self.run_coordinator('--lifecycle-mode', 'on', env={'FAKE_SPECIALIST_NO_TOOLS': 'code-reviewer'})
        self.assertIn('HOLD: specialist code-reviewer made no tool calls after one retry', result.stdout,
                      result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual((state['lifecycle']['specialist_counts']['code-reviewer'], state['lifecycle']['stage']), (2, 'POLISH-Q'))
        self.assertEqual(state['lifecycle']['pending']['stage'], 'POLISH-Q')   # no receipt for an incomplete POLISH-Q

    def test_a_specialist_hold_or_unknown_severity_never_passes(self):
        for env, reason in (({'FAKE_SPECIALIST_HOLD': 'silent-failure-hunter'},
                             'specialist silent-failure-hunter returned HOLD without a usable review'),
                            ({'FAKE_SPECIALIST_BLOCK': 'pr-test-analyzer', 'FAKE_SPECIALIST_SEVERITY': 'BLOCKER'},
                             "specialist pr-test-analyzer returned an unknown severity: 'BLOCKER'")):
            with self.subTest(env=env):
                self.run_dir = self.root / ('hold' if 'FAKE_SPECIALIST_HOLD' in env else 'severity')
                result = self.run_coordinator('--lifecycle-mode', 'on', env=env)
                self.assertIn('HOLD: ' + reason, result.stdout, result.stdout + result.stderr)
                state = json.loads((self.run_dir / 'state.json').read_text())
                self.assertEqual((state['lifecycle']['stage'], state['lifecycle']['pending']['stage']), ('POLISH-Q', 'POLISH-Q'))
                self.assertFalse([row for row in state['finding_ledger'] if row['phase'] == 'POLISH-Q'])

    def test_a_polish_q_replay_after_a_mid_stage_hold_reuses_completed_specialists(self):
        self.existing_change()   # WI-POSTGATE: the POLISH-Q fix leg is review-only (owner Q1)
        env = {'FAKE_SPECIALIST_BLOCK': 'code-reviewer', 'FAKE_SPECIALIST_NO_TOOLS': 'silent-failure-hunter'}
        held = self.run_coordinator('--review-only', '--lifecycle-mode', 'on', '--max-invocations', '60', env=env)
        self.assertIn('HOLD: specialist silent-failure-hunter made no tool calls after one retry', held.stdout,
                      held.stdout + held.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual(sorted(state['lifecycle']['specialist_done']), ['code-reviewer', 'python-reviewer'])
        [blocker] = [row['id'] for row in state['finding_ledger'] if row['status'] == 'open']
        first_code = next(row['sequence'] for row in state['turns'] if row['phase'] == 'POLISH-Q' and
                          'Role: specialist code-reviewer,' in (self.run_dir / 'evidence' /
                          f"{row['sequence']:03d}-polish-q-reviewer.prompt.txt").read_text())
        again = self.run_operator_action('resume', '--review-only', '--lifecycle-mode', 'on', '--max-invocations', '60')
        self.assertIn(DONE, again.stdout, again.stdout + again.stderr)   # fix leg, replay, clean
        state = json.loads((self.run_dir / 'state.json').read_text())
        attempt = next(row for row in state['lifecycle']['receipts'] if row['request_id'] == 'w-POLISH-Q-0-0')
        self.assertEqual((attempt['status'], [row['name'] for row in attempt['specialist_turns']]),
                         ('HOLD', attempt['specialists']))
        self.assertEqual(next(row['sequence'] for row in attempt['specialist_turns'] if row['name'] == 'code-reviewer'),
                         first_code)   # the completed specialist was reused, not re-dispatched, in the replay
        self.assertEqual([row['status'] for row in state['finding_ledger'] if row['id'] == blocker], ['fixed'])
        self.assertEqual((state['lifecycle']['epoch'], state['lifecycle']['specialist_counts']['silent-failure-hunter']), (1, 1))

    def test_skip_quality_polish_records_a_no_op_receipt(self):
        result = self.run_coordinator('--lifecycle-mode', 'on', '--skip-quality-polish', 'true')
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        [polish] = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'POLISH-Q']
        self.assertEqual((polish['status'], polish['specialists'], polish['skipped']), ('READY', [], True))
        self.assertFalse([row for row in state['turns'] if row['phase'] == 'POLISH-Q'])

    def test_mid_polish_downgrade(self):
        self.existing_change()   # WI-POSTGATE: the POLISH-Q fix leg is review-only (owner Q1)
        flags = ('--review-only', '--max-invocations', '60')
        env = {'FAKE_SPECIALIST_BLOCK': 'code-reviewer',
               'FAKE_SPECIALIST_BLOCK_ONCE': str(self.root / 'block-once'),
               'FAKE_RATE_LIMIT': '1', 'FAKE_RATE_LIMIT_MATCH': 'Role: specialist silent-failure-hunter,',
               'FAKE_RATE_LIMIT_RETRY_AFTER': '30'}
        co = rc.Coordinator(self.args(*flags))
        with mock.patch.dict(os.environ, env), mock.patch.object(rc, 'sleep_rate_limit', side_effect=rc.DetachStop), \
                self.assertRaises(rc.DetachStop):
            co.drive()
        saved = json.loads(co.state_path.read_text())
        wait = saved['rate_limit_wait']
        self.assertEqual((wait['dispatch']['next'], wait['dispatch']['specialist']), ('polish-q', 'silent-failure-hunter'))
        rejected = next(row for row in saved['turns'] if row['sequence'] == wait['rejected_sequence'])
        self.assertEqual(rejected['error_kind'], 'rate_limited')
        done = saved['lifecycle']['specialist_done']
        self.assertEqual(set(done), {'code-reviewer', 'python-reviewer'})
        [blocker] = [row for row in saved['finding_ledger'] if row['status'] == 'open']

        result = self.run_operator_action('resume', '--lifecycle-mode', 'on', *flags, '--skip-quality-polish', 'true')
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        final = json.loads(co.state_path.read_text())
        self.assertNotIn('rate_limit_wait', final)
        self.assertEqual(next(row for row in final['turns'] if row['sequence'] == rejected['sequence']), rejected)
        first, later = [row for row in final['lifecycle']['receipts'] if row['stage'] == 'POLISH-Q']
        self.assertEqual({row['name']: row for row in first['specialist_turns']}, done)
        self.assertEqual((first['status'], later['status'], later['specialist_turns']), ('HOLD', 'READY', []))
        [fix] = final['lifecycle']['polish_fixes']
        [recheck] = fix['recheck_turns']
        self.assertEqual(recheck['name'], 'code-reviewer')
        self.assertLess(rejected['sequence'], fix['author_sequence'])
        self.assertLess(fix['author_sequence'], recheck['sequence'])
        self.assertEqual([row['sequence'] for row in final['turns']
                          if row['phase'] == 'POLISH-Q' and row['sequence'] > rejected['sequence']], [recheck['sequence']])
        self.assertEqual([row['status'] for row in final['finding_ledger'] if row['id'] == blocker['id']], ['fixed'])

    def docs_rows(self, state):
        return [row for row in state['lifecycle']['receipts'] if row['stage'] == 'DOCS']

    def test_an_allowlisted_docs_write_gets_a_fresh_docs_review_with_an_observed_test_and_advances(self):
        result = self.run_coordinator('--lifecycle-mode', 'on', env={'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md'})
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        [docs] = self.docs_rows(state)
        digest = hashlib.sha256((self.workspace / 'CHANGELOG.md').read_bytes()).hexdigest()
        self.assertEqual((docs['status'], docs['route'], docs['docs_paths'], docs['docs_written'], docs['output_oid']),
                         ('READY', 'SECURITY', ['CHANGELOG.md'], {'CHANGELOG.md': digest}, rc.git_snapshot(self.workspace)[0]))
        review = docs['review']
        self.assertEqual((review['status'], review['observed_test'], review['finding_ids']),
                         ('APPROVE', state['config']['test_command'], []))
        self.assertEqual(state['lifecycle']['docs_owned'], {'CHANGELOG.md': digest})   # approved: DOCS owns it
        turn = next(row for row in state['turns'] if row['sequence'] == review['sequence'])
        self.assertEqual((turn['role'], turn['phase'], turn['fresh'], turn['snapshot_before']),
                         ('reviewer', 'DOCS', True, docs['output_oid']))
        prompt = (self.run_dir / 'evidence' / f"{review['sequence']:03d}-docs-reviewer.prompt.txt").read_text()
        for needle in ('Role: docs reviewer, fresh. Phase: DOCS.', 'Documentation written by the DOCS stage: CHANGELOG.md',
                       'delta.patch', 'Run this test command exactly as written in one Bash call: ' +
                       state['config']['test_command']):
            self.assertIn(needle, prompt)

    def test_a_docs_review_without_the_retest_holds_and_resume_reviews_again(self):
        self.host_tests = 'off'   # these pin the stop of a run without a host test run
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_DOCS_REVIEW_NO_TEST_ONCE': str(self.root / 'no-test')}
        held = self.run_coordinator('--lifecycle-mode', 'on', env=env)
        self.assertIn('HOLD: DOCS reviewer did not observe a successful run of the configured test command', held.stdout,
                      held.stdout + held.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual((self.docs_rows(state), state['lifecycle']['pending']['stage']), ([], 'DOCS'))   # no receipt
        again = self.run_operator_action('resume', '--lifecycle-mode', 'on')
        self.assertIn(DONE, again.stdout, again.stdout + again.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        [docs] = self.docs_rows(state)
        writers = [row for row in state['turns'] if row['role'] == 'author' and row['phase'] == 'DOCS']
        reviews = [row for row in state['turns'] if row['role'] == 'reviewer' and row['phase'] == 'DOCS']
        self.assertEqual((len(writers), len(reviews), docs['sequence'], docs['review']['sequence']),
                         (1, 2, writers[0]['sequence'], reviews[1]['sequence']))   # the writer is reused, not re-run

    def test_a_docs_finding_goes_to_the_docs_writer_not_the_exec_author(self):
        # WI-GATE1: DOCS never reopens EXEC; a docs review REVISE goes back to the DOCS writer
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_DOCS_REVIEW_BLOCK_ONCE': str(self.root / 'docs-block'),
               'FAKE_DOCS_FINDING_STILL_OPEN_ONCE': str(self.root / 'docs-open')}
        result = self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60', '--max-exec-rounds', '6',
                                      env=env)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        first, second = self.docs_rows(state)
        self.assertNotIn(('author', 'EXEC'), self.after(state, first['review']['sequence']))
        fix = next(turn for turn in state['turns'] if turn['role'] == 'author' and turn['phase'] == 'DOCS'
                   and first['review']['sequence'] < turn['sequence'] <= second['sequence'])
        prompt = (self.run_dir / 'evidence' / f"{fix['sequence']:03d}-docs-author.prompt.txt").read_text()
        self.assertIn('The fresh docs review of the current documentation requested changes.', prompt)
        self.assertEqual((second['route'], second['review']['status']), ('SECURITY', 'APPROVE'))   # entry check passed
        [row] = [row for row in state['finding_ledger'] if row['id'] in first['review']['finding_ids']]
        self.assertEqual(row['status'], 'fixed')
        self.assertIn(row['id'], prompt)

    def docs_review_with(self, answer, findings_before=()):
        co = rc.Coordinator(self.args())
        tree = rc.git_snapshot(self.workspace)[0]
        def invoke(role, phase, prompt, schema, fresh=False):
            co.state['sequence'] += 1
            co.state['turns'].append({'sequence': co.state['sequence'], 'role': role, 'phase': phase, 'snapshot_before': tree})
            return {'answer': answer, 'sequence': co.state['sequence'], 'snapshot': tree, 'role': role}
        with mock.patch.object(co, 'materialize_review_context'), mock.patch.object(co, 'render'), \
                mock.patch.object(co, 'invoke', side_effect=invoke):
            return co, co._docs_review_turn(tree, ['CHANGELOG.md'])

    def test_docs_review_verdicts_follow_the_ledger_blocking_rule(self):
        test = {'command': self.args().test_command, 'exit_code': 0, 'output': 'OK'}
        minor = {'severity': 'MINOR', 'file': 'CHANGELOG.md', 'summary': 'wording', 'failure_scenario': 'none'}
        for status, finding, verdict in (('APPROVE', {**minor, 'security': True}, 'APPROVE'),   # v3.8.1: a MINOR security row is advisory
                                         ('APPROVE', {**minor, 'severity': 'MAJOR', 'security': True}, 'REVISE'),
                                         ('REVISE', minor, 'APPROVE')):   # a MINOR-only REVISE is advisory
            with self.subTest(status=status, finding=finding):
                self.run_dir = self.root / (verdict + finding['severity'] + status)
                co, review = self.docs_review_with({'status': status, 'full_review': [finding],
                                                    'observed_commands': [test]})
                self.assertEqual(review['status'], verdict)
                [row] = [row for row in co.state['finding_ledger'] if row['id'] in review['finding_ids']]
                self.assertEqual((row['source'], row.get('owner_role')), ('docs-reviewer', None))
        self.run_dir = self.root / 'empty'
        with self.assertRaisesRegex(RuntimeError, 'docs reviewer returned REVISE without a usable review'):
            self.docs_review_with({'status': 'REVISE', 'full_review': [], 'observed_commands': [test]})

    def test_the_docs_budget_caps_writer_and_review_dispatches(self):
        co = rc.Coordinator(self.args())
        co.state['turns'].extend({'sequence': 900 + index, 'role': 'author', 'phase': 'DOCS'} for index in range(7))
        with mock.patch.object(co, 'materialize_review_context'), \
                mock.patch.object(co, 'invoke', side_effect=AssertionError('dispatched past the DOCS budget')), \
                self.assertRaisesRegex(RuntimeError, r'DOCS budget exhausted \(7 writer and review calls'):
            co._docs_review_turn(rc.git_snapshot(self.workspace)[0], ['CHANGELOG.md'])

    def after(self, state, sequence):
        return [(row['role'], row['phase']) for row in state['turns'] if row['sequence'] > sequence]

    def test_a_docs_review_revise_goes_to_the_docs_writer_then_only_the_docs_review_and_security(self):
        # WI-GATE1: a docs REVISE goes back to the DOCS writer; no EXEC round, reviewer, gate, FINISH or POLISH-Q
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_DOCS_REVIEW_BLOCK_ONCE': str(self.root / 'docs-block')}
        result = self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60', env=env)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        first, second = self.docs_rows(state)
        [finding] = first['review']['finding_ids']
        self.assertEqual((first['route'], first['review']['status'], second['route'], second['review']['status'],
                          second['docs_paths']),
                         ('DOCS', 'REVISE', 'SECURITY', 'APPROVE', ['CHANGELOG.md']))
        self.assertEqual(self.after(state, first['review']['sequence']),
                         [('author', 'DOCS'), ('reviewer', 'DOCS'), ('reviewer', 'SECURITY')])
        [row] = [row for row in state['finding_ledger'] if row['id'] == finding]
        self.assertEqual((row['source'], row['severity'], row['status']), ('docs-reviewer', 'MAJOR', 'fixed'))
        self.assertEqual(row['status_history'][-1], {'round': second['review']['sequence'], 'status': 'fixed',
                                                     'evidence': 'corrected entry present'})   # the docs reviewer closed it
        fix = next(turn for turn in state['turns'] if turn['role'] == 'author' and turn['sequence'] > first['sequence'])
        prompt = (self.run_dir / 'evidence' / f"{fix['sequence']:03d}-docs-author.prompt.txt").read_text()
        self.assertIn('"source": "docs-review"', prompt)   # the docs findings were delivered to the docs writer
        prompt = (self.run_dir / 'evidence' / f"{second['review']['sequence']:03d}-docs-reviewer.prompt.txt").read_text()
        self.assertIn('(1 open, owned by you)', prompt)
        self.assertEqual(list(state['lifecycle']['docs_owned']), ['CHANGELOG.md'])
        self.assertIn('# corrected entry', (self.workspace / 'CHANGELOG.md').read_text())
        self.assertEqual(state['lifecycle']['docs_approval']['tree'], rc.git_snapshot(self.workspace)[0])

    def test_an_unresolved_docs_row_goes_back_to_the_docs_writer_without_an_exec_round(self):
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_DOCS_REVIEW_BLOCK_ONCE': str(self.root / 'docs-block'),
               'FAKE_DOCS_FIX_FAILS_ONCE': str(self.root / 'fix-fails')}
        result = self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60', '--max-exec-rounds', '6', env=env)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        first, second, third = self.docs_rows(state)
        self.assertEqual([(row['route'], row['review']['status']) for row in (first, second, third)],
                         [('DOCS', 'REVISE'), ('DOCS', 'REVISE'), ('SECURITY', 'APPROVE')])
        self.assertEqual(second['review']['finding_ids'], [])   # a still_open-only REVISE is usable, not a HOLD
        self.assertEqual(self.after(state, first['review']['sequence']),
                         [('author', 'DOCS'), ('reviewer', 'DOCS'), ('author', 'DOCS'), ('reviewer', 'DOCS'),
                          ('reviewer', 'SECURITY')])
        [row] = [row for row in state['finding_ledger'] if row['id'] in first['review']['finding_ids']]
        self.assertEqual([item['status'] for item in row['status_history']][-2:], ['still_open', 'fixed'])
        self.assertEqual(state['exec_rounds'], 1)

    def test_a_docs_revise_at_the_exec_round_limit_needs_no_extension(self):
        # WI-GATE1: the docs writer fixes a docs REVISE inside DOCS, so the EXEC round limit does not apply
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_DOCS_REVIEW_BLOCK_ONCE': str(self.root / 'docs-block')}
        done = self.run_coordinator('--lifecycle-mode', 'on', '--max-exec-rounds', '1', env=env)
        self.assertIn(DONE, done.stdout, done.stdout + done.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual(state['exec_rounds'], 1)
        self.assertFalse(state.get('round_extensions'))
        self.assertNotIn('round_limit_hold', state)

    def test_a_docs_only_reject_after_done_is_reviewed_by_the_exec_reviewer(self):
        # WI-GATE1 R1 F5: a rejection fix goes to the persistent EXEC reviewer even when it touches only docs
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_AUTHOR_REJECTION_DOCS': '1'}   # acts on the rejection only
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60', env=env).stdout)
        first = json.loads((self.run_dir / 'state.json').read_text())
        module = (self.workspace / 'sum_ints.py').read_text()
        rejected = self.run_operator_action('reject', '--lifecycle-mode', 'on', '--max-invocations', '60',
                                            '--text', 'The changelog entry must name the rejected input.',
                                            env={**env, 'FAKE_AUTHOR_REJECTION_DOCS': '1'})
        self.assertIn(DONE, rejected.stdout, rejected.stdout + rejected.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        after = self.after(state, first['sequence'])
        self.assertEqual(after[:2], [('author', 'EXEC'), ('reviewer', 'EXEC')])
        self.assertNotIn(('gate', 'EXEC'), after)
        later = state['lifecycle']['receipts'][len(first['lifecycle']['receipts']):]
        self.assertEqual(([row['stage'] for row in later][-2:], state['status']), (['DOCS', 'SECURITY'], 'DONE'))
        self.assertFalse(any(row.get('docs_only') for row in later))
        self.assertEqual((self.workspace / 'sum_ints.py').read_text(), module)
        self.assertIn('# rejection applied', (self.workspace / 'CHANGELOG.md').read_text())

    def test_a_docs_only_reject_keeps_the_operator_record_for_the_docs_review(self):
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_AUTHOR_REJECTION_DOCS': '1'}
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60', env=env).stdout)
        old = rc.git_snapshot(self.workspace)[0]
        log = self.root / 'host-test.log'
        log.write_text('Ran 12 tests\nOK\n')
        attached = self.run_operator_action('attach-verification', '--lifecycle-mode', 'on', '--max-invocations', '60',
                                            '--command', 'python3 -m unittest', '--exit-code', '0', '--log', str(log),
                                            '--log-sha256', hashlib.sha256(log.read_bytes()).hexdigest(),
                                            '--note', 'ran on the host', env=env)
        self.assertIn(f'VERIFICATION: V001 bound to tree {old}', attached.stdout, attached.stdout + attached.stderr)
        rejected = self.run_operator_action('reject', '--lifecycle-mode', 'on', '--max-invocations', '60',
                                            '--text', 'The changelog entry must name the rejected input.',
                                            env={**env, 'FAKE_DOCS_REVIEW_NO_TEST_ONCE': str(self.root / 'no-test')})
        self.assertIn(DONE, rejected.stdout, rejected.stdout + rejected.stderr)   # the docs review ran no test of its own
        self.assertIn("carried over to the author's docs-only change (CHANGELOG.md)", rejected.stdout)
        state, tree = json.loads((self.run_dir / 'state.json').read_text()), rc.git_snapshot(self.workspace)[0]
        docs = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'DOCS'][-1]
        self.assertEqual((docs['review']['observed_test'], docs['review']['operator_test_evidence']), (None, 'V001'))
        [row] = state['operator_verifications']
        self.assertEqual((row['status'], row['tree_sha256'], row['carried'][-1]['by'], row['carried'][-1]['from_tree']),
                         ('current', tree, 'author', old))
        prompt = (self.run_dir / 'evidence' / f"{docs['review']['sequence']:03d}-docs-reviewer.prompt.txt").read_text()
        self.assertIn(f'Carried over from tree {old[:12]}: only DOCS allowlist paths changed by the author: CHANGELOG.md',
                      prompt)

    def test_a_saved_state_without_approval_manifests_replays_in_full(self):
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_AUTHOR_REJECTION_DOCS': '1'}
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60', env=env).stdout)
        path = self.run_dir / 'state.json'
        state = json.loads(path.read_text())
        manifest = json.dumps(state['role_dispatch_manifest'], sort_keys=True)
        state['lifecycle']['exec_convergence'].pop('manifest_file')   # as v3.8.0 saved it
        for key in ('polish_approval', 'docs_approval'):
            state['lifecycle'].pop(key)
        path.write_text(json.dumps(state))
        rejected = self.run_operator_action('reject', '--lifecycle-mode', 'on', '--max-invocations', '60',
                                            '--text', 'The changelog entry must name the rejected input.',
                                            env={**env, 'FAKE_AUTHOR_REJECTION_DOCS': '1'})
        # the fake DOCS writer rewrites its fixed entry, so the replayed tree is the rejected one again: refused after DOCS
        self.assertIn('rejected-tree', rejected.stdout, rejected.stdout + rejected.stderr)
        after = json.loads(path.read_text())
        later = [row['stage'] for row in after['lifecycle']['receipts'][len(state['lifecycle']['receipts']):]]
        self.assertEqual(later[:2], ['FINISH', 'POLISH-Q'])   # today's full replay
        [polish] = [row for row in after['lifecycle']['receipts'][len(state['lifecycle']['receipts']):]
                    if row['stage'] == 'POLISH-Q']
        self.assertNotIn('delta_paths', polish)   # no earlier pass recorded: the whole change
        steps = self.after(after, state['sequence'])
        for step in (('reviewer', 'EXEC'), ('author', 'FINISH'), ('author', 'DOCS')):
            self.assertIn(step, steps)
        self.assertNotIn(('gate', 'EXEC'), steps)   # WI-GATE1: a reject never re-gates
        self.assertEqual(json.dumps(after['role_dispatch_manifest'], sort_keys=True), manifest)   # byte-identical

    def test_a_minor_security_reviewer_finding_is_listed_but_reaches_done_and_is_withdrawable(self):
        env = {'FAKE_SECURITY_MINOR_ONCE': str(self.root / 'minor-once')}
        result = self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60', env=env)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        [row] = [row for row in state['finding_ledger'] if row['source'] == 'security-reviewer']
        self.assertEqual((row['status'], row['owner_role'], row['severity'], row['security']),
                         ('open', 'security-reviewer', 'MINOR', True))
        [security] = [item for item in state['lifecycle']['receipts'] if item['stage'] == 'SECURITY']
        self.assertEqual((security['route'], security['review']['finding_ids'], security['review']['reason']),
                         ('DONE', [row['id']], None))
        self.assertIsNone(state['lifecycle']['security_hold_tree'])
        self.assertIn(row['id'], wl.delivery_report(state, 'run', 'item', {}))   # listed under the open findings
        co = rc.Coordinator(self.args('--max-invocations', '60'))
        co.args.finding, co.args.reason = [row['id']], 'The list size is bounded by the caller.'
        co.args.expect = co.operator_intent('withdraw-findings', None, None)['digest']
        self.assertEqual(co.withdraw_findings(), 'DONE')
        self.assertEqual([item['status'] for item in co.state['finding_ledger'] if item['id'] == row['id']], ['withdrawn'])
        self.run_dir = self.root / 'major'
        env = {'FAKE_SECURITY_MINOR_ONCE': str(self.root / 'major-once'), 'FAKE_SECURITY_MINOR_SEVERITY': 'MAJOR'}
        with mock.patch.dict(os.environ, env), mock.patch.object(rc, 'SECURITY_FIX_LOOPS', 0), \
                mock.patch('sys.stdout', io.StringIO()):   # WI-POSTGATE: no automatic security fix, the operator's HOLD
            self.assertEqual(rc.Coordinator(self.args('--max-invocations', '60')).drive(), 'HOLD')
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertTrue(state['hold_reason'].startswith('security reviewer findings: '), state['hold_reason'])
        [row] = [row for row in state['finding_ledger'] if row['source'] == 'security-reviewer']
        co = rc.Coordinator(self.args('--max-invocations', '60'))
        co.state.update(status='DONE', acceptance_state='PENDING')   # even where withdrawal is allowed, MAJOR is refused
        co.args.finding, co.args.reason = [row['id']], 'The list size is bounded by the caller.'
        with self.assertRaisesRegex(ValueError, 'cannot be withdrawn'):
            co._withdrawal_rows()

    def docs_review_owned(self, answer):
        co = rc.Coordinator(self.args())
        [row] = co.record_findings('docs-reviewer', 'DOCS', 1, [
            {'severity': 'MAJOR', 'file': 'CHANGELOG.md', 'summary': 'stale entry', 'failure_scenario': 'misleads'}])
        row = next(item for item in co.state['finding_ledger'] if item['id'] == row['id'])
        tree = rc.git_snapshot(self.workspace)[0]
        ledger = json.dumps(co.state['finding_ledger'])
        answer = answer(row['id'])
        def invoke(role, phase, prompt, schema, fresh=False):
            co.state['sequence'] += 1
            co.state['turns'].append({'sequence': co.state['sequence'], 'role': role, 'phase': phase, 'snapshot_before': tree})
            self.prompt = prompt
            return {'answer': answer, 'sequence': co.state['sequence'], 'snapshot': tree, 'role': role}
        with mock.patch.object(co, 'materialize_review_context'), mock.patch.object(co, 'render'), \
                mock.patch.object(co, 'invoke', side_effect=invoke):
            try:
                return co, row, ledger, co._docs_review_turn(tree, ['CHANGELOG.md'])
            except RuntimeError as exc:
                return co, row, ledger, exc

    def test_the_docs_reviewer_disposes_its_open_rows(self):
        test = {'command': self.args().test_command, 'exit_code': 0, 'output': 'OK'}
        for disposition, status, verdict, final in (('fixed', 'APPROVE', 'APPROVE', 'fixed'),
                                                    ('still_open', 'REVISE', 'REVISE', 'open')):
            with self.subTest(disposition=disposition):
                self.run_dir = self.root / disposition
                co, row, _, review = self.docs_review_owned(lambda finding_id: {
                    'status': status, 'full_review': [], 'observed_commands': [test],
                    'prior_findings': [{'id': finding_id, 'disposition': disposition, 'evidence': 'checked'}]})
                self.assertEqual((review['status'], row['status']), (verdict, final))
                self.assertIn(f"- {row['id']}: [severity=MAJOR] stale entry", self.prompt)
        self.run_dir = self.root / 'omitted'
        co, row, ledger, error = self.docs_review_owned(lambda finding_id: {
            'status': 'APPROVE', 'full_review': [], 'observed_commands': [test], 'prior_findings': []})
        self.assertIsInstance(error, RuntimeError)
        self.assertIn('docs reviewer omitted dispositions for open docs rows', str(error))
        self.assertIn('resume reviews again', str(error))
        self.assertEqual(json.dumps(co.state['finding_ledger']), ledger)   # no partial disposition

    def polish_at(self, approve_first=True, review_only=False):
        co = None if review_only else rc.Coordinator(self.args())
        (self.workspace / 'sum_ints.py').write_text('def sum_ints(values):\n    return sum(values)\n')
        (self.workspace / 'other.py').write_text('VALUE = 1\n')
        co = co or rc.Coordinator(self.args('--review-only'))   # a review-only run needs its change first
        if approve_first:   # an earlier completed pass on this tree
            co.state['lifecycle']['polish_approval'] = co._save_approval_manifest('polish')
        return co

    def polish_invoke(self, co, findings=None, prompts=None):
        def invoke(role, phase, prompt, schema, fresh=False):
            tree = rc.git_snapshot(self.workspace)[0]
            name = prompt.split('Role: specialist ', 1)[1].split(',', 1)[0]
            co.state['sequence'] += 1
            answer = {'status': 'APPROVE', 'full_review': (findings or {}).get(name, []), 'prior_findings': [],
                      'observed_commands': []}
            co.state['turns'].append({'sequence': co.state['sequence'], 'role': role, 'phase': phase, 'answer': answer,
                                      'snapshot_before': tree, 'observed_tool_calls': 1})
            if prompts is not None:
                prompts[name] = prompt
            return {'answer': answer, 'sequence': co.state['sequence'], 'snapshot': tree, 'role': role}
        return invoke

    def test_fresh_stage_reviewers_see_operator_rulings(self):
        co = self.polish_at(approve_first=False, review_only=True)   # WI-POSTGATE: the recheck leg is review-only (owner Q1)
        tree = rc.git_snapshot(self.workspace)[0]
        [withdrawn, open_row] = co.record_findings('specialist:code-reviewer', 'POLISH-Q', 1, [
            {'severity': 'MAJOR', 'file': 'sum_ints.py:1', 'summary': 'decided issue'},
            {'severity': 'MAJOR', 'file': 'sum_ints.py:2', 'summary': 'unrelated issue'}])
        co.state['finding_ledger'][0]['status'] = 'withdrawn'
        co.state['lifecycle'].update(stage='POLISH-Q', fix_base='pre-fix tree')
        reason = 'Keep the public return type to preserve callers.'
        rulings = [{'id': 'R001', 'reason': reason, 'finding_ids': [withdrawn['id']]}]

        class PromptCaptured(Exception):
            pass

        cases = (('POLISH-Q', lambda: co._specialist_turn('python-reviewer', ['sum_ints.py'], tree)),
                 ('POLISH-Q', co.worktree_polish_recheck_turn),
                 ('DOCS', lambda: co._docs_review_turn(tree, [])),
                 ('SECURITY', lambda: co._security_review_turn(tree, 'security-test')))
        with mock.patch.object(co, 'invoke', side_effect=PromptCaptured) as invoke:
            for index, (phase, run) in enumerate(cases):
                with self.subTest(phase=phase, recheck=index == 1):
                    prompts = []
                    for rows in ([], rulings):
                        co.state['operator_rulings'] = rows
                        with self.assertRaises(PromptCaptured):
                            run()
                        role, actual_phase, prompt, _ = invoke.call_args.args
                        self.assertEqual((role, actual_phase, invoke.call_args.kwargs['fresh']), ('reviewer', phase, True))
                        prompts.append(prompt)
                    plain, ruled = prompts
                    self.assertNotIn('## Operator decisions', plain)
                    self.assertEqual(ruled.removesuffix(co.operator_rulings_prompt('fresh')).encode(), plain.encode())
                    self.assertIn(reason, ruled)
                    self.assertIn('implementation of the approved behavior', ruled)
                    self.assertNotIn(withdrawn['id'], ruled)
                    if index == 1:
                        self.assertIn(open_row['id'], ruled)

    def test_specialist_cross_owner_duplicate(self):
        co = self.polish_at(approve_first=False, review_only=True)   # WI-POSTGATE: the fix leg is review-only (owner Q1)
        tree = rc.git_snapshot(self.workspace)[0]
        a, b = 'code-reviewer', 'python-reviewer'
        first = {'severity': 'MAJOR', 'file': 'sum_ints.py:1', 'summary': 'first report'}
        second = {**first, 'summary': 'second report'}
        with mock.patch.object(co, 'invoke', side_effect=self.polish_invoke(co, {a: [first], b: [second]})):
            co._specialist_turn(a, ['sum_ints.py'], tree)
            receipt = co._specialist_turn(b, ['sum_ints.py'], tree)
        [row] = co.state['finding_ledger']
        [replayed] = co.record_findings('specialist:' + b, 'POLISH-Q', receipt['sequence'], [second])
        self.assertEqual(replayed['id'], row['id'])
        self.assertEqual(row['status_history'][1:], [
            {'round': receipt['sequence'], 'status': 'open', 'evidence': 'also reported by specialist:python-reviewer: second report'}])
        report = review_report.render({**co.state, 'turns': []})
        self.assertIn('## Important (1)', report)
        self.assertIn(f"**{row['id']}**", report)
        disposition = [{'id': row['id'], 'disposition': 'fixed', 'evidence': 'verified the fix'}]
        with self.assertRaisesRegex(RuntimeError, 'requires its owning specialist'):
            co.apply_dispositions(disposition, 3, [row['id']], 'specialist:' + b)
        co.state['lifecycle'].update(stage='POLISH-Q', fix_base=tree)
        co.args.max_invocations = co.state['invocations_used'] + 2  # one author and one owner fit
        with mock.patch.object(co, 'author_turn') as author, mock.patch.object(co, '_specialist_budget') as reserve:
            co.worktree_polish_fix_turn()
            author.assert_called_once()
            reserve.assert_called_once_with(a)
        (self.workspace / 'sum_ints.py').write_text('# fixed\n')
        with mock.patch.object(co, '_specialist_turn', return_value={'name': a}) as recheck:
            co.worktree_polish_recheck_turn()
        recheck.assert_called_once()
        self.assertEqual(recheck.call_args.args[0], a)

    def test_withdrawing_a_shared_specialist_row_leaves_no_open_attached_claim(self):
        co = self.polish_at(approve_first=False, review_only=True)   # WI-POSTGATE: the fix leg is review-only (owner Q1)
        a, b = 'python-reviewer', 'code-reviewer'
        first = {'severity': 'MAJOR', 'file': 'sum_ints.py:1', 'summary': 'first report', 'failure_scenario': 'x'}
        second = {**first, 'summary': 'second report'}

        def run_pass(findings):
            co.state['lifecycle'].update(stage='POLISH-Q', candidate_oid=rc.git_snapshot(self.workspace)[0])
            with mock.patch.object(co, 'invoke', side_effect=self.polish_invoke(co, findings)):
                co.worktree_polish_turn()
            return co.state['lifecycle']['receipts'][-1]

        with mock.patch.object(co, 'materialize_review_context'), mock.patch.object(co, 'render'):
            run_pass({a: [first], b: [second]})
            [shared] = co.state['finding_ledger']
            self.assertEqual(shared['owner_role'], 'specialist:' + a)
            self.assertEqual(co.blocking_open_findings(), [shared])
            attached = shared['status_history'][-1]
            self.assertEqual(attached['evidence'], 'also reported by specialist:code-reviewer: second report')
            self.assertEqual(co.state['next'], 'polish-fix')
            (self.workspace / 'other.py').write_text('VALUE = 2\n')
            stub = self.polish_invoke(co)

            def withdraw(*args, **kwargs):
                result = stub(*args, **kwargs)
                result['answer']['prior_findings'] = [
                    {'id': shared['id'], 'disposition': 'withdrawn', 'evidence': 'no longer applies'}]
                return result

            with mock.patch.object(co, 'invoke', side_effect=withdraw) as invoke:
                co.worktree_polish_recheck_turn()
            self.assertEqual([call.args[2].split('Role: specialist ', 1)[1].split(',', 1)[0]
                              for call in invoke.call_args_list], [a])
            self.assertEqual(shared['status'], 'withdrawn')
            self.assertIn(attached, shared['status_history'])
            self.assertEqual(co.state['finding_ledger'], [shared])
            self.assertEqual(co.blocking_open_findings(), [])
            self.assertEqual(co.state['next'], 'reviewer')

            out_of_scope = run_pass({})
            self.assertEqual(out_of_scope['delta_paths'], ['other.py'])
            self.assertIn(b, out_of_scope['specialists'])
            self.assertEqual(co.state['finding_ledger'], [shared])

            (self.workspace / 'sum_ints.py').write_text('def sum_ints(values):\n    return sum(values, 0)\n')
            eligible = run_pass({b: [second]})
            self.assertEqual(eligible['delta_paths'], ['sum_ints.py'])
            [new] = co.blocking_open_findings()
            self.assertNotEqual(new['id'], shared['id'])
            self.assertEqual((new['owner_role'], new['summary']), ('specialist:' + b, second['summary']))

    def test_specialist_location_boundaries(self):
        co = self.polish_at(approve_first=False)
        base = {'severity': 'MAJOR', 'file': 'sum_ints.py:12', 'summary': 'first report'}
        cases = (
            ('dot path', {}, {'file': './sum_ints.py:12'}, True),
            ('absolute range', {}, {'file': f'{self.workspace / "sum_ints.py"}:12-19'}, True),
            ('column', {}, {'file': 'sum_ints.py:12:5'}, True),
            ('first positive line', {}, {'file': 'sum_ints.py:0:012'}, True),
            ('other line', {}, {'file': 'sum_ints.py:13'}, False),
            ('no line', {}, {'file': 'sum_ints.py'}, False),
            ('multiple paths', {}, {'file': 'sum_ints.py:12, other.py:12'}, False),
            ('outside workspace', {}, {'file': f'{self.root / "sum_ints.py"}:12'}, False),
            ('out of delta', {'out_of_delta': True, 'advisory': True}, {}, False),
            ('advisory severity', {'severity': 'MINOR'}, {}, False),
            ('security tagged', {}, {'security': True}, False),
            ('security severity', {}, {'severity': 'SECURITY'}, False),
        )
        for label, first, second, covers in cases:
            with self.subTest(label=label):
                co.state['finding_ledger'].clear()
                co.record_findings('specialist:code-reviewer', 'POLISH-Q', 1, [{**base, **first}])
                if first.get('out_of_delta'):  # the specialist path marks this after ingestion
                    co.state['finding_ledger'][0].update(first)
                co.record_findings('specialist:python-reviewer', 'POLISH-Q', 2, [{**base, 'summary': 'second report', **second}])
                self.assertEqual(len(co.state['finding_ledger']), 1 if covers else 2)

    def test_a_later_polish_q_pass_reviews_only_the_paths_changed_since_the_last_pass(self):
        co = self.polish_at()
        (self.workspace / 'other.py').write_text('VALUE = 2\n')
        tree = rc.git_snapshot(self.workspace)[0]
        co.state['lifecycle'].update(stage='POLISH-Q', candidate_oid=tree)
        co.state['next'] = 'polish-q'
        prompts = {}
        finding = {'severity': 'MAJOR', 'file': './sum_ints.py:2', 'summary': 'unchanged code nit', 'failure_scenario': 'x'}
        with mock.patch.object(co, 'materialize_review_context'), mock.patch.object(co, 'render'), \
                mock.patch.object(co, 'invoke', side_effect=self.polish_invoke(co, {'code-reviewer': [finding]}, prompts)):
            co.worktree_polish_turn()
        [receipt] = [row for row in co.state['lifecycle']['receipts'] if row['stage'] == 'POLISH-Q']
        self.assertEqual((receipt['delta_paths'], receipt['specialists']),
                         (['other.py'], ['python-reviewer', 'code-reviewer', 'silent-failure-hunter', 'pr-test-analyzer']))
        for prompt in prompts.values():
            self.assertIn('Changed paths: other.py\n', prompt)
            self.assertIn('Only these paths changed since the last specialist pass', prompt)
        [row] = [row for row in co.state['finding_ledger'] if row['source'] == 'specialist:code-reviewer']
        self.assertEqual((row['status'], row['out_of_delta'], row['advisory']), ('open', True, True))
        self.assertNotIn(row, co.blocking_open_findings())
        self.assertEqual((co.state['status'], co.state['next'], co.state['lifecycle']['stage']), ('ACTIVE', 'docs', 'DOCS'))
        self.assertIn('open (advisory)', (self.run_dir / 'findings-ledger.md').read_text())
        self.assertIn(f"{row['id']} MAJOR+out-of-delta", co._progress_open())
        self.assertEqual(co.state['lifecycle']['polish_approval']['tree'], tree)
        self.assertNotIn('polish_scope', co.state['lifecycle'])

    def test_a_file_restored_to_its_base_content_is_still_in_the_polish_q_delta(self):
        co = rc.Coordinator(self.args())
        original = (self.workspace / 'tracked.txt').read_text()
        (self.workspace / 'tracked.txt').write_text('changed by the approved pass\n')
        co.state['lifecycle']['polish_approval'] = co._save_approval_manifest('polish')
        (self.workspace / 'tracked.txt').write_text(original)   # restored: no longer in the diff against HEAD
        tree = rc.git_snapshot(self.workspace)[0]
        co.state['lifecycle'].update(stage='POLISH-Q', candidate_oid=tree)
        prompts = {}
        finding = {'severity': 'MAJOR', 'file': 'tracked.txt', 'summary': 'restored text lost a case', 'failure_scenario': 'x'}
        with mock.patch.object(co, 'materialize_review_context'), mock.patch.object(co, 'render'), \
                mock.patch.object(co, 'invoke', side_effect=self.polish_invoke(co, {'code-reviewer': [finding]}, prompts)):
            co.worktree_polish_turn()
        [receipt] = [row for row in co.state['lifecycle']['receipts'] if row['stage'] == 'POLISH-Q']
        self.assertEqual((receipt['delta_paths'], receipt['skipped']), (['tracked.txt'], False))
        self.assertIn('Changed paths: tracked.txt\n', prompts['code-reviewer'])
        [row] = [row for row in co.state['finding_ledger'] if row['source'] == 'specialist:code-reviewer']
        self.assertFalse(row.get('out_of_delta'))   # the restored file is in this pass's scope: its finding would block;
        self.assertEqual(co._post_gate_class(row), 'decide')   # WI-POSTGATE: a delivery run reports it for the owner's decision

    def test_a_finding_file_with_suffixes_or_several_paths_matches_the_delta_by_token(self):
        co = rc.Coordinator(self.args())
        delta = ['src/a.py', 'b.py']
        for file in ('src/a.py', './src/a.py:12', 'src/a.py:12:5', 'src/a.py:3-9', 'b.py, c.py', 'c.py; b.py',
                     'src/a.py (foo)', str(self.workspace / 'b.py') + ':4', ''):
            with self.subTest(file=file):
                self.assertFalse(co._out_of_delta(file, delta))
        for file in ('c.py', 'c.py:2:1', 'src/c.py (src/a)', '/elsewhere/b.py'):
            with self.subTest(file=file):
                self.assertTrue(co._out_of_delta(file, delta))

    def test_a_polish_q_pass_with_no_changed_path_dispatches_no_specialist(self):
        co = self.polish_at()
        tree = rc.git_snapshot(self.workspace)[0]
        co.state['lifecycle'].update(stage='POLISH-Q', candidate_oid=tree)
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('dispatched a specialist')):
            co.worktree_polish_turn()
        [receipt] = [row for row in co.state['lifecycle']['receipts'] if row['stage'] == 'POLISH-Q']
        self.assertEqual((receipt['skipped'], receipt['specialists'], receipt['delta_paths'], co.state['next']),
                         (True, [], [], 'docs'))

    def test_a_delta_pass_held_mid_stage_resumes_with_the_same_scope(self):
        co = self.polish_at()
        (self.workspace / 'other.py').write_text('VALUE = 3\n')
        tree = rc.git_snapshot(self.workspace)[0]
        co.state['lifecycle'].update(stage='POLISH-Q', candidate_oid=tree)
        calls = []
        stub = self.polish_invoke(co)
        def flaky(*args, **kwargs):
            calls.append(args[2].split('Role: specialist ', 1)[1].split(',', 1)[0])
            if len(calls) == 2:
                raise RuntimeError('invocation limit reached')
            return stub(*args, **kwargs)
        with mock.patch.object(co, 'materialize_review_context'), mock.patch.object(co, 'render'), \
                mock.patch.object(co, 'invoke', side_effect=flaky), self.assertRaisesRegex(RuntimeError, 'invocation limit'):
            co.worktree_polish_turn()
        self.assertEqual(co.state['lifecycle']['polish_scope']['paths'], ['other.py'])
        self.assertEqual(co.state['lifecycle']['pending']['stage'], 'POLISH-Q')
        co = rc.Coordinator(self.args(action='resume'))   # the saved state, as resume loads it
        with mock.patch.object(co, 'materialize_review_context'), mock.patch.object(co, 'render'), \
                mock.patch.object(co, 'invoke', side_effect=lambda *a, **k: calls.append(
                    a[2].split('Role: specialist ', 1)[1].split(',', 1)[0]) or self.polish_invoke(co)(*a, **k)):
            co.worktree_polish_turn()   # begin() accepts the pending request; only the unfinished specialists run
        self.assertEqual(calls, ['python-reviewer', 'code-reviewer', 'code-reviewer', 'silent-failure-hunter',
                                 'pr-test-analyzer'])
        [receipt] = [row for row in co.state['lifecycle']['receipts'] if row['stage'] == 'POLISH-Q']
        self.assertEqual(receipt['delta_paths'], ['other.py'])
        self.assertNotIn('polish_scope', co.state['lifecycle'])
        self.run_dir = self.root / 'v380'   # a specialists request a v3.8.0 state left in flight: the whole change
        co = self.polish_at(approve_first=False)
        tree = rc.git_snapshot(self.workspace)[0]
        co.state['lifecycle'].update(stage='POLISH-Q', candidate_oid=tree)
        request = wl.stage_request(co.state['lifecycle'], 'specialists')
        co.state['lifecycle'].update(pending=request, specialist_done={})
        co.state['lifecycle']['polish_approval'] = co._save_approval_manifest('polish')   # yet no polish_scope
        prompts = {}
        with mock.patch.object(co, 'materialize_review_context'), mock.patch.object(co, 'render'), \
                mock.patch.object(co, 'invoke', side_effect=self.polish_invoke(co, prompts=prompts)):
            co.worktree_polish_turn()
        self.assertIn('Changed paths: other.py, sum_ints.py\n', prompts['code-reviewer'])
        self.assertNotIn('Only these paths changed', prompts['code-reviewer'])

    def test_the_docs_writer_is_not_dispatched_again_when_only_docs_or_nothing_changed(self):
        co = rc.Coordinator(self.args())
        (self.workspace / 'CHANGELOG.md').write_text('# entry\n')
        tree = rc.git_snapshot(self.workspace)[0]
        co.state['lifecycle'].update(stage='DOCS', candidate_oid=tree, docs_owned={'CHANGELOG.md': 'x'},
                                     docs_approval=co._save_approval_manifest('docs'))
        co.state.update(next='docs', phase='EXEC')
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('dispatched a DOCS writer or reviewer')):
            co.worktree_docs_turn()
        [docs] = self.docs_rows(co.state)
        self.assertEqual((docs['writer_skipped'], docs['docs_paths'], docs['route'], co.state['next'],
                          co.state['lifecycle']['stage']), (True, [], 'SECURITY', 'security', 'SECURITY'))
        self.run_dir = self.root / 'docs-changed'
        co = rc.Coordinator(self.args())
        co.state['lifecycle'].update(docs_owned={'CHANGELOG.md': 'x'}, docs_approval=co._save_approval_manifest('docs'))
        (self.workspace / 'CHANGELOG.md').write_text('# entry, corrected\n')
        tree = rc.git_snapshot(self.workspace)[0]
        co.state['lifecycle'].update(stage='DOCS', candidate_oid=tree)
        co.state.update(next='docs', phase='EXEC')
        reviewed = []
        with mock.patch.object(co, '_lifecycle_writer', side_effect=AssertionError('dispatched the DOCS writer')), \
                mock.patch.object(co, '_docs_review_turn', side_effect=lambda tree, paths: reviewed.append(paths) or {
                    'sequence': 9, 'status': 'APPROVE', 'finding_ids': []}):
            co.worktree_docs_turn()
        [docs] = self.docs_rows(co.state)
        self.assertEqual((reviewed, docs['docs_paths'], docs['route'], co.state['next']),
                         ([['CHANGELOG.md']], ['CHANGELOG.md'], 'SECURITY', 'security'))
        self.assertEqual(co.state['lifecycle']['docs_approval']['tree'], tree)
        self.run_dir = self.root / 'code-changed'   # any other path: today's writer path
        co = rc.Coordinator(self.args())
        co.state['lifecycle'].update(docs_approval=co._save_approval_manifest('docs'))
        (self.workspace / 'sum_ints.py').write_text('def sum_ints(values):\n    return 0\n')
        co.state['lifecycle'].update(stage='DOCS', candidate_oid=rc.git_snapshot(self.workspace)[0])
        self.assertFalse(co._docs_writer_skip(wl.stage_request(co.state['lifecycle'], 'docs-writer')))
        self.assertIsNone(co.state['lifecycle']['pending'])

    def test_a_docs_code_comment_write_is_rolled_back_without_reopening_exec(self):
        # WI-GATE1: DOCS never reopens EXEC; a write outside the docs allowlist is rolled back and recorded
        env = {'FAKE_DOCS_CODE_ONCE': str(self.root / 'docs-code-once')}
        result = self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60', env=env)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        self.assertIn('NOTE: the DOCS writer changed paths outside the docs allowlist; they were rolled back: sum_ints.py',
                      result.stdout)
        state = json.loads((self.run_dir / 'state.json').read_text())
        [docs] = self.docs_rows(state)
        self.assertEqual((docs['route'], docs['rolled_back_outside']), ('SECURITY', ['sum_ints.py']))
        self.assertNotIn('# docs comment fix', (self.workspace / 'sum_ints.py').read_text())
        self.assertFalse([turn for turn in state['turns'] if turn['phase'] == 'EXEC' and turn['sequence'] > docs['sequence']])

    def test_a_docs_write_past_the_exec_round_limit_is_rolled_back_without_a_hold(self):
        env = {'FAKE_DOCS_CODE_ONCE': str(self.root / 'docs-code-once')}
        result = self.run_coordinator('--lifecycle-mode', 'on', '--max-exec-rounds', '1', env=env)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertNotIn('round_limit_hold', state)
        self.assertEqual((state['exec_rounds'], state['lifecycle']['epoch']), (1, 0))

    def test_a_docs_write_to_a_protected_path_is_rolled_back(self):
        result = self.run_coordinator('--lifecycle-mode', 'on', env={'FAKE_LIFECYCLE_DOCS_FILE': 'CLAUDE.md'})
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        self.assertIn('they were rolled back: CLAUDE.md', result.stdout)
        self.assertFalse((self.workspace / 'CLAUDE.md').exists())
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual([(row['request_id'], row['route'], row['rolled_back_outside']) for row in self.docs_rows(state)],
                         [('w-DOCS-0-0', 'SECURITY', ['CLAUDE.md'])])

    def test_docs_own_entry_is_kept_when_a_code_write_beside_it_is_rolled_back(self):
        env = {'FAKE_LIFECYCLE_DOCS_FILE': 'CHANGELOG.md', 'FAKE_DOCS_CODE_ONCE': str(self.root / 'docs-code-once')}
        result = self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60', env=env)
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        [docs] = self.docs_rows(state)
        digest = hashlib.sha256((self.workspace / 'CHANGELOG.md').read_bytes()).hexdigest()
        self.assertEqual((docs['route'], docs['rolled_back_outside'], docs['docs_written']),
                         ('SECURITY', ['sum_ints.py'], {'CHANGELOG.md': digest}))
        self.assertEqual(state['lifecycle']['docs_owned'], {'CHANGELOG.md': digest})
        self.assertEqual(docs['review']['status'], 'APPROVE')
        self.assertNotIn('# docs comment fix', (self.workspace / 'sum_ints.py').read_text())

    def test_docs_paths_are_exact_documentation_files_and_an_empty_docs_file_turns_the_default_off(self):
        co = rc.Coordinator(self.args('--docs-file', ''))
        self.assertEqual((co.state['config']['docs_file'], co.state['config']['docs_allowlist']), ('', []))
        (self.workspace / 'docs').mkdir()
        (self.workspace / 'docs' / 'link.md').symlink_to(self.workspace / 'sum_ints.py')
        for extra, message in ((('--docs-allowlist', 'sum_ints.py'), 'not a documentation path: sum_ints.py'),
                               (('--docs-allowlist', 'docs/link.md'), 'reached without symlinks: docs/link.md'),
                               (('--docs-allowlist', 'CLAUDE.md'), 'not a documentation path: CLAUDE.md'),
                               (('--docs-allowlist', '.claude-plugin/README.md'),
                                'not a documentation path: .claude-plugin/README.md')):
            with self.subTest(extra=extra):
                self.run_dir = self.root / extra[1].replace('/', '-')
                with self.assertRaisesRegex(ValueError, message):
                    rc.Coordinator(self.args(*extra))

    def start_docs_attempt(self, co):
        tree, manifest = rc.git_snapshot(self.workspace)
        co.state['lifecycle'].update(stage='DOCS', candidate_oid=tree)
        request = wl.stage_request(co.state['lifecycle'], 'docs-writer')
        co.state['lifecycle']['writer_git'] = {**co._writer_git_state(), 'sequence': co.state['sequence']}
        co.state['lifecycle'] = rc.lifecycle_spine.begin(co.state['lifecycle'], request)
        co.evidence.mkdir(parents=True, exist_ok=True)
        return request, co.evidence / f"{request['request_id']}-docs-base.json", manifest

    def test_a_recorded_docs_writer_turn_is_reused_and_a_deletion_is_rolled_back(self):
        co = rc.Coordinator(self.args())
        request, base, manifest = self.start_docs_attempt(co)
        co._writer_capture(co._docs_capture_dir(request))   # WI-GATE1: the coordinator saves the restore point first
        rc.atomic_json(base, manifest)
        (self.workspace / 'tracked.txt').unlink()   # the writer deleted a tracked file, then the coordinator crashed
        co.state['turns'].append({'role': 'author', 'phase': 'DOCS', 'sequence': co.state['sequence'] + 1,
                                  'answer': {'status': 'READY', 'body': 'done'},
                                  'snapshot_after': rc.git_snapshot(self.workspace)[0]})
        rounds = co.state['exec_rounds']
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('second docs writer dispatch')):
            co.worktree_docs_turn()
        [docs] = self.docs_rows(co.state)
        self.assertEqual((docs['request_id'], docs['route'], docs['rolled_back_outside'], docs['sequence']),
                         (request['request_id'], 'SECURITY', ['tracked.txt'], co.state['sequence'] + 1))
        self.assertTrue((self.workspace / 'tracked.txt').exists())   # WI-GATE1: the deletion is rolled back, not replayed
        self.assertEqual((co.state['next'], co.state['exec_rounds'], co.state['lifecycle']['epoch']), ('security', rounds, 0))

    def test_a_missing_or_foreign_docs_base_holds_before_the_writer(self):
        for write, message in ((None, 'DOCS base manifest is unreadable'),
                               ([['other.md', 'x']], 'DOCS base manifest differs from the POLISH-Q-approved tree')):
            with self.subTest(message=message):
                self.run_dir = self.root / ('missing' if write is None else 'foreign')
                co = rc.Coordinator(self.args())
                _, base, _ = self.start_docs_attempt(co)
                if write is not None:
                    rc.atomic_json(base, write)
                with mock.patch.object(co, 'invoke', side_effect=AssertionError('docs writer dispatched')), \
                        self.assertRaisesRegex(RuntimeError, message):
                    co.worktree_docs_turn()

    def test_a_docs_allowlist_path_under_a_symlinked_parent_holds_at_the_docs_entry(self):
        (self.workspace / 'docs').mkdir()
        (self.workspace / 'docs' / 'guide.md').write_text('# Guide\n')
        co = rc.Coordinator(self.args('--docs-allowlist', 'docs/guide.md'))
        outside = self.root / 'outside'
        outside.mkdir()
        (self.workspace / 'docs' / 'guide.md').rename(outside / 'guide.md')
        (self.workspace / 'docs').rmdir()
        (self.workspace / 'docs').symlink_to(outside)   # the EXEC author's replacement of the parent directory
        co.state['lifecycle'].update(stage='DOCS', candidate_oid=rc.git_snapshot(self.workspace)[0])
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('docs writer dispatched')), \
                self.assertRaisesRegex(RuntimeError, 'now a directory or reached through a symlink: docs/guide.md'):
            co.worktree_docs_turn()

    def test_security_holds_on_an_added_sensitive_path_and_on_added_secret_content(self):
        key = 'AKIA' + 'ABCDEFGHIJKLMNOP'   # an AWS access key id shape, built at runtime
        # Exercise the whole-delivery SECURITY scan, independently of the unchanged added-line scan.
        self.workitem.write_text(self.workitem.read_text() + '\nsecret-scan-allow: settings.txt\n')
        for name, content, needle in (('deploy.pem', 'not a real key\n', 'SECURITY sensitive paths: deploy.pem (key-certificate)'),
                                      ('settings.txt', f'aws_key = {key}\n', 'aws-access-key-id in settings.txt')):
            with self.subTest(name=name):
                self.run_dir = self.root / name
                (self.workspace / name).write_text(content)
                rc.subprocess.run(['git', 'add', '-f', name], cwd=self.workspace, check=True)
                result = self.run_coordinator('--lifecycle-mode', 'on')
                self.assertIn(needle, result.stdout, result.stdout + result.stderr)
                self.assertNotIn(key, result.stdout + result.stderr)   # values are never printed
                state = json.loads((self.run_dir / 'state.json').read_text())
                [security] = [row for row in state['lifecycle']['receipts'] if row['stage'] == 'SECURITY']
                self.assertEqual((security['status'], state['status']), ('HOLD', 'HOLD'))
                self.assertEqual(security['preflight']['status'], 'blocked')
                rc.subprocess.run(['git', 'rm', '-qf', name], cwd=self.workspace, check=True)

    def at_security(self):
        co = rc.Coordinator(self.args())
        tree = rc.git_snapshot(self.workspace)[0]
        co.state['lifecycle'].update(stage='SECURITY', candidate_oid=tree, receipts=[
            {'stage': 'DOCS', 'epoch': 0, 'request_id': 'w-DOCS-0-0', 'route': 'SECURITY', 'output_oid': tree}])
        co.state.update(next='security', phase='EXEC')
        return co, tree

    def test_a_tree_changed_during_security_holds_and_resume_replays_exec(self):
        co, tree = self.at_security()
        def late_write(request_id):
            (self.workspace / 'late.txt').write_text('written during SECURITY\n')
            return {'status': 'clean', 'reason': None}
        with mock.patch.object(co, '_security_preflight', side_effect=late_write):
            co.worktree_security_turn()
        self.assertIn('SECURITY tree changed during the stage', co.state['hold_reason'])
        [security] = [row for row in co.state['lifecycle']['receipts'] if row['stage'] == 'SECURITY']
        self.assertEqual((security['status'], security['candidate_oid']), ('HOLD', tree))
        rounds = co.state['exec_rounds']
        co.state['status'] = 'ACTIVE'
        co.worktree_security_turn()   # resume: the changed tree is reviewed again (WI-POSTGATE E: the narrow loop)
        self.assertEqual((co.state['next'], co.state['gate_ran'], co.state['exec_rounds'], co.state['lifecycle']['stage'],
                          co.state['lifecycle']['epoch']), ('reviewer', False, rounds, 'EXEC', 1))   # WI-GATE1 R5: no round
        fix = co.state['lifecycle']['security_fix']
        self.assertEqual((fix['by'], fix['hold_tree'], fix['mirror'], co.state['lifecycle']['receipts'][-1]['route']),
                         ('operator', tree, False, 'SECURITY-FIX'))   # the tree changed during the stage: no mirror of it

    def test_security_preflight_fails_closed(self):
        co, _ = self.at_security()
        failed = rc.subprocess.CompletedProcess([], 3, '', '{"error": "scanner exploded", "kind": "scan"}')
        real = co._security_script
        with mock.patch.object(co, '_security_script', side_effect=lambda script, *args: (
                failed if script == 'security_preflight.py' else real(script, *args))):
            result = co._security_preflight('w-SECURITY-0-0')
        self.assertEqual((result['exit'], result['status']), (3, 'unknown'))
        self.assertIn('security preflight unknown (exit 3); {"error": "scanner exploded"', result['reason'])
        co.state['lifecycle'].pop('security_baseline')   # a W run created before W3a
        self.assertIn('no delivery baseline (the run started before W3a)', co._security_preflight('w-SECURITY-0-1')['reason'])

    def test_the_delivery_baseline_is_captured_when_the_state_is_created(self):
        started = rc.Coordinator(self.args())   # before any turn
        baseline = started.state['lifecycle']['security_baseline']
        self.assertEqual((started.state['sequence'], Path(baseline['path']).parent), (0, started.evidence))
        self.assertEqual(hashlib.sha256(Path(baseline['path']).read_bytes()).hexdigest(), baseline['sha256'])
        self.run_dir = self.root / 'refused'
        failed = rc.subprocess.CompletedProcess([], 3, '', '{"error": "nested repository", "kind": "capture"}')
        with mock.patch.object(rc.Coordinator, '_security_script', return_value=failed), \
                self.assertRaisesRegex(ValueError, r'cannot capture its delivery baseline \(delivery_scope exit 3\)'):
            rc.Coordinator(self.args())
        self.assertFalse((self.run_dir / 'state.json').exists())   # refused at the start, not at SECURITY

    def test_a_blocking_security_finding_holds_and_only_a_fix_on_a_new_tree_reaches_done(self):
        env = {'FAKE_Q_MINOR': '1', 'FAKE_Q_SEVERITY': 'CRITICAL', 'FAKE_Q_SECURITY_FLAG': '1'}
        def drive(action):   # WI-POSTGATE: with the automatic security fix off (cap 0) the fix is the operator's
            with mock.patch.dict(os.environ, env), mock.patch.object(rc, 'SECURITY_FIX_LOOPS', 0), \
                    contextlib.redirect_stdout(io.StringIO()):
                co = rc.Coordinator(self.args('--max-invocations', '60', action=action))
                return co.resume() if action == 'resume' else co.drive()
        self.assertEqual(drive('run'), 'HOLD')
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertTrue(state['hold_reason'].startswith('security reviewer findings: '), state['hold_reason'])
        self.assertIn('fix them outside the run and resume (narrow security loop)', state['hold_reason'])
        [finding] = [row for row in state['finding_ledger'] if row['source'] == 'security-reviewer']
        self.assertEqual((finding['owner_role'], finding['severity'], finding['security'], finding['status']),
                         ('security-reviewer', 'CRITICAL', True, 'open'))
        self.assertEqual((state['status'], state['lifecycle']['stage']), ('HOLD', 'SECURITY'))
        reviews = len([row for row in state['turns'] if row['phase'] == 'SECURITY'])
        self.assertEqual(drive('resume'), 'HOLD')
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertTrue(state['hold_reason'].startswith('security findings need a fix on a new tree, not a re-review: ' +
                                                        finding['id']), state['hold_reason'])
        self.assertEqual(len([row for row in state['turns'] if row['phase'] == 'SECURITY']), reviews)
        (self.workspace / 'NOTES.md').write_text('operator fix outside the run\n')
        fixed = self.run_operator_action('resume', '--lifecycle-mode', 'on', '--max-invocations', '60')
        # the blocking security finding does not gate EXEC, POLISH-Q or DOCS; its owner closes it at SECURITY after the narrow
        # loop (WI-POSTGATE E: the EXEC reviewer of the fix delta, FINISH, the docs touch-up)
        self.assertIn(DONE, fixed.stdout, fixed.stdout + fixed.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual([row['status'] for row in state['finding_ledger'] if row['id'] == finding['id']], ['fixed'])
        routes = [row['route'] for row in state['lifecycle']['receipts'] if row['stage'] == 'SECURITY']
        self.assertEqual(routes, ['HOLD', 'SECURITY-FIX', 'DONE'])
        self.assertIsNone(state['lifecycle']['security_hold_tree'])

    def security_turn_stub(self, co, tree, answer, tool_calls=1):
        def invoke(role, phase, prompt, schema, fresh=False):
            co.state['sequence'] += 1
            co.state['turns'].append({'sequence': co.state['sequence'], 'role': role, 'phase': phase, 'answer': answer,
                                      'snapshot_before': tree, 'observed_tool_calls': tool_calls})
            return {'answer': answer, 'sequence': co.state['sequence'], 'snapshot': tree, 'role': role}
        return invoke

    def test_a_security_reviewer_without_tool_calls_is_retried_once_and_never_touches_the_ledger(self):
        co, tree = self.at_security()
        [owned] = co.record_findings('security-reviewer', 'SECURITY', 1, [
            {'severity': 'CRITICAL', 'file': 'sum_ints.py', 'summary': 'earlier security finding'}])
        co.state['lifecycle']['security_hold_tree'] = 'the tree the finding was raised on'
        answer = {'status': 'APPROVE', 'full_review': [{'severity': 'MAJOR', 'file': 'x', 'summary': 'invented'}],
                  'prior_findings': [{'id': owned['id'], 'disposition': 'withdrawn', 'evidence': 'never looked'}]}
        ledger = json.dumps(co.state['finding_ledger'])
        with mock.patch.object(co, 'materialize_review_context'), mock.patch.object(co, 'render'), \
                mock.patch.object(co, 'invoke', side_effect=self.security_turn_stub(co, tree, answer, tool_calls=0)):
            review = co._security_review_turn(tree, 'w-SECURITY-0-0')
        self.assertEqual(review['reason'], 'security reviewer made no tool calls after one retry')
        self.assertEqual(json.dumps(co.state['finding_ledger']), ledger)   # no disposition, no invented finding
        self.assertEqual([row.get('discarded') for row in co.state['turns'] if row['phase'] == 'SECURITY'],
                         ['no tool calls'] * 2)
        self.assertEqual(co.state['lifecycle']['security_hold_tree'], 'the tree the finding was raised on')

    def test_only_the_recorded_security_turn_is_reused_and_a_malformed_one_is_dispatched_again(self):
        co, tree = self.at_security()
        good = {'status': 'APPROVE', 'full_review': [], 'prior_findings': []}
        stub = self.security_turn_stub(co, tree, good)
        stub('reviewer', 'SECURITY', '', {})   # a turn invoke rejected for its evidence contract
        co.state['turns'][-1]['verified_claims_error'] = 'claim not observed'
        calls = []
        with mock.patch.object(co, 'materialize_review_context'), mock.patch.object(co, 'render'), \
                mock.patch.object(co, 'invoke', side_effect=lambda *a, **k: calls.append(1) or stub(*a, **k)):
            first = co._security_review_turn(tree, 'w-SECURITY-0-0')
        self.assertEqual((len(calls), first['status'], first['reason']), (1, 'APPROVE', None))   # never the rejected turn
        self.assertEqual(co._security_review_turn(tree, 'w-SECURITY-0-0'), first)   # stored review, no re-apply
        co.state['lifecycle'].pop('security_review')
        co.state['lifecycle']['security_turn'] = {'request_id': 'w-SECURITY-0-1', 'sequence': first['sequence']}
        with mock.patch.object(co, 'render'), \
                mock.patch.object(co, 'invoke', side_effect=AssertionError('second security review')):
            self.assertEqual(co._security_review_turn(tree, 'w-SECURITY-0-1')['status'], 'APPROVE')   # crash replay

    def test_a_malformed_security_review_is_discarded_and_reviewed_again(self):
        co, tree = self.at_security()
        [owned] = co.record_findings('security-reviewer', 'SECURITY', 1, [
            {'severity': 'CRITICAL', 'file': 'sum_ints.py', 'summary': 'earlier security finding'}])
        ledger = json.dumps(co.state['finding_ledger'])
        omitted = {'status': 'APPROVE', 'full_review': [], 'prior_findings': []}   # no disposition for its finding
        with mock.patch.object(co, 'materialize_review_context'), mock.patch.object(co, 'render'), \
                mock.patch.object(co, 'invoke', side_effect=self.security_turn_stub(co, tree, omitted)), \
                self.assertRaisesRegex(RuntimeError, 'omitted dispositions for its findings: .*; resume reviews again'):
            co._security_review_turn(tree, 'w-SECURITY-0-0')
        self.assertEqual((co.state['turns'][-1]['discarded'][:40], co.state['lifecycle'].get('security_turn')),
                         ('security reviewer omitted dispositions f', None))
        self.assertEqual(json.dumps(co.state['finding_ledger']), ledger)
        fixed = {'status': 'APPROVE', 'full_review': [],
                 'prior_findings': [{'id': owned['id'], 'disposition': 'fixed', 'evidence': 'removed the secret'}]}
        with mock.patch.object(co, 'materialize_review_context'), mock.patch.object(co, 'render'), \
                mock.patch.object(co, 'invoke', side_effect=self.security_turn_stub(co, tree, fixed)):
            review = co._security_review_turn(tree, 'w-SECURITY-0-0')   # resume dispatches a fresh review
        self.assertEqual((review['finding_ids'], co.state['lifecycle']['security_hold_tree']), ([], None))

    def test_the_security_budget_caps_reviewer_dispatches(self):
        co, tree = self.at_security()
        co.state['turns'].extend({'sequence': 900 + index, 'role': 'reviewer', 'phase': 'SECURITY', 'discarded': 'x'}
                                 for index in range(3))
        with mock.patch.object(co, 'materialize_review_context'), \
                mock.patch.object(co, 'invoke', side_effect=AssertionError('dispatched past the SECURITY budget')), \
                self.assertRaisesRegex(RuntimeError, r'SECURITY budget exhausted \(3 security reviews'):
            co._security_review_turn(tree, 'w-SECURITY-0-0')

    def test_a_worktree_done_binds_the_scanned_tree_in_one_save(self):
        co, tree = self.at_security()
        self.assertEqual(co.done(expected='another tree'), 'HOLD')
        self.assertEqual(co.state['hold_reason'], 'the tree changed before DONE; resume replays EXEC review and gate')
        co.state['status'] = 'ACTIVE'
        self.assertEqual(co.done(expected=tree, lifecycle_stage='DONE'), 'DONE')
        self.assertEqual((co.state['lifecycle']['stage'], co.state['next']), ('DONE', 'done'))   # one save with the status

    def git_state(self):
        refs = rc.subprocess.run(['git', 'for-each-ref', '--format=%(refname) %(objectname)'], cwd=self.workspace,
                                 check=True, capture_output=True, text=True).stdout
        head = rc.subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.workspace, check=True, capture_output=True,
                                 text=True).stdout
        return head, refs, hashlib.sha256((self.workspace / '.git' / 'index').read_bytes()).hexdigest()

    def test_accept_on_a_worktree_done_changes_no_ref_or_index_and_writes_the_delivery_report(self):
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on').stdout)
        before = self.git_state()
        accepted = self.run_operator_action('accept', '--lifecycle-mode', 'on', '--reason', 'looks right')
        self.assertEqual((accepted.returncode, accepted.stdout.strip().splitlines()[-1]), (0, 'ACCEPTED'),
                         accepted.stdout + accepted.stderr)
        self.assertEqual(self.git_state(), before)   # auto_commit false: no ref, no index change
        state = json.loads((self.run_dir / 'state.json').read_text())
        record = json.loads((self.run_dir / 'evidence' / 'acceptance.json').read_text())
        receipts = hashlib.sha256(json.dumps(state['lifecycle']['receipts'], sort_keys=True).encode()).hexdigest()
        self.assertEqual((state['status'], record['delivery']['auto_commit'], record['delivery']['commit'],
                          record['intent']['receipts_sha256']), ('ACCEPTED', False, None, receipts))
        report = (self.run_dir / 'delivery-report.md').read_text()
        for needle in ('# 交付报告（worktree lifecycle）', 'auto_commit 关闭，没有改动任何 ref 或 index',
                       '外部交付（push、PR、merge）：未执行', 'SECURITY：敏感路径 0 个；preflight clean'):
            self.assertIn(needle, report)
        again = self.run_operator_action('accept', '--lifecycle-mode', 'on', '--reason', 'looks right')
        self.assertEqual(again.stdout.strip().splitlines()[-1], 'ACCEPTED')

    def test_worktree_accept_refusals(self):
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on').stdout)
        for change, message in (
                (lambda co: setattr(co.args, 'override_rejection', True), 'refuses accept --override-rejection'),
                (lambda co: co.state['config'].update(external_delivery=True), 'refuses external delivery'),
                (lambda co: co.state['lifecycle'].update(stage='SECURITY'), 'requires status DONE and stage DONE'),
                (lambda co: co.state.update(status='HOLD'), 'requires status DONE and stage DONE')):
            with self.subTest(message=message):
                co = rc.Coordinator(self.args(action='accept'))
                change(co)
                with self.assertRaisesRegex(ValueError, message):
                    co.accept()
        self.assertEqual(json.loads((self.run_dir / 'state.json').read_text())['status'], 'DONE')

    def test_a_moved_head_holds_the_accept_and_security_runs_again_after_the_restore(self):
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on').stdout)
        git = ['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.test']
        rc.subprocess.run([*git, 'commit', '-q', '--allow-empty', '-m', 'someone else'], cwd=self.workspace, check=True)
        held = self.run_operator_action('accept', '--lifecycle-mode', 'on')
        self.assertIn('HEAD moved since the run started', held.stdout, held.stdout + held.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual((state['status'], state['lifecycle']['stage'], state['next']), ('HOLD', 'SECURITY', 'security'))
        rc.subprocess.run(['git', 'reset', '-q', '--soft', 'HEAD~1'], cwd=self.workspace, check=True)   # operator restore
        self.assertIn(DONE, self.run_operator_action('resume', '--lifecycle-mode', 'on').stdout)
        accepted = self.run_operator_action('accept', '--lifecycle-mode', 'on')
        self.assertEqual(accepted.stdout.strip().splitlines()[-1], 'ACCEPTED', accepted.stdout + accepted.stderr)
        routes = [row['route'] for row in json.loads((self.run_dir / 'state.json').read_text())['lifecycle']['receipts']
                  if row['stage'] == 'SECURITY']
        self.assertEqual(routes, ['DONE', 'DONE'])

    def test_reject_on_a_worktree_done_reopens_exec_and_runs_every_stage_but_the_gate_again(self):
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60').stdout)
        first = json.loads((self.run_dir / 'state.json').read_text())
        rejected = self.run_operator_action('reject', '--lifecycle-mode', 'on', '--max-invocations', '60',
                                            '--text', 'Also reject floats.')
        self.assertIn(DONE, rejected.stdout, rejected.stdout + rejected.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        self.assertEqual((len(state['rejections']), state['lifecycle']['epoch'], state['acceptance_state']),
                         (1, first['lifecycle']['epoch'] + 1, 'PENDING'))
        later = [row['stage'] for row in state['lifecycle']['receipts'][len(first['lifecycle']['receipts']):]]
        self.assertEqual(later, ['FINISH', 'POLISH-Q', 'DOCS', 'SECURITY'])
        reopened = [(row['role'], row['phase']) for row in state['turns'] if row['sequence'] > first['sequence']]
        self.assertEqual(reopened[0], ('author', 'EXEC'))
        self.assertNotIn(('gate', 'EXEC'), reopened)   # WI-GATE1: a reject after DONE goes author -> reviewer
        self.assertIn('# rejection applied', (self.workspace / 'sum_ints.py').read_text())

    def test_a_successor_inherits_its_parent_delivery_baseline(self):
        parent = rc.Coordinator(self.args())
        base = parent.state['lifecycle']['security_baseline']
        child_dir = self.root / 'child'
        with mock.patch.object(rc.Coordinator, '_capture_security_baseline', side_effect=AssertionError('captured')):
            self.run_dir = child_dir
            child = rc.Coordinator.__new__(rc.Coordinator)   # only the inheritance step, not the successor checks
            child.evidence = child_dir / 'evidence'
            child.evidence.mkdir(parents=True)
            inherited = child._inherited_security_baseline(parent.run_dir)
        self.assertEqual((inherited['sha256'], inherited['inherited_from']), (base['sha256'], str(parent.run_dir)))
        self.assertEqual(Path(inherited['path']).read_bytes(), Path(base['path']).read_bytes())
        Path(base['path']).write_text('{}')   # the parent copy changed
        with self.assertRaisesRegex(ValueError, 'the parent delivery baseline changed'):
            child._inherited_security_baseline(parent.run_dir)

    def git(self, *args):
        return rc.subprocess.run(['git', *args], cwd=self.workspace, check=True, capture_output=True, text=True).stdout.strip()

    def test_auto_commit_makes_one_hook_free_commit_of_exactly_the_accepted_manifest(self):
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on', '--auto-commit', 'true').stdout)
        hooks = ('pre-commit', 'commit-msg', 'post-commit', 'reference-transaction', 'post-index-change', 'post-checkout')
        for name in hooks:
            hook = self.workspace / '.git' / 'hooks' / name
            hook.write_text(f'#!/bin/sh\ntouch "{self.root}/hook-{name}"\n')
            hook.chmod(0o755)
        parent = self.git('rev-parse', 'HEAD')
        accepted = self.run_operator_action('accept', '--lifecycle-mode', 'on', '--auto-commit', 'true')
        self.assertEqual(accepted.stdout.strip().splitlines()[-1], 'ACCEPTED', accepted.stdout + accepted.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        commit = self.git('rev-parse', 'HEAD')
        self.assertEqual((self.git('rev-parse', 'HEAD~1'), state['acceptance']['delivery']['commit']), (parent, commit))
        manifest = sorted(path for path, value in state['approved_manifest'] if value != 'missing')
        self.assertEqual(self.git('ls-tree', '-r', '--name-only', 'HEAD').splitlines(), manifest)   # exactly the manifest
        self.assertEqual(self.git('show', 'HEAD:sum_ints.py') + '\n', (self.workspace / 'sum_ints.py').read_text())
        self.assertEqual(self.git('status', '--porcelain'), '')   # the index follows the new HEAD
        self.assertEqual([name for name in hooks if (self.root / f'hook-{name}').exists()], [])   # no hook ran
        self.assertIn(f'本地提交 `{commit}`', (self.run_dir / 'delivery-report.md').read_text())
        again = self.run_operator_action('accept', '--lifecycle-mode', 'on', '--auto-commit', 'true')
        self.assertEqual((again.stdout.strip().splitlines()[-1], self.git('rev-parse', 'HEAD')), ('ACCEPTED', commit))

    def test_an_auto_commit_replay_finishes_the_journaled_commit_and_a_moved_head_holds(self):
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on', '--auto-commit', 'true').stdout)
        co = rc.Coordinator(self.args('--auto-commit', 'true', action='accept'))
        intent, parent = co.operator_intent('accept', None, None), self.git('rev-parse', 'HEAD')
        commit = co._worktree_commit(intent, None)['commit']   # the ref moved, then the coordinator crashed
        journal = json.loads((co.evidence / 'delivery-commit.json').read_text())
        self.assertEqual((self.git('rev-parse', 'HEAD'), journal['commit'], journal['parent']), (commit, commit, parent))
        self.assertEqual(co._worktree_commit(intent, journal)['commit'], commit)   # idempotent: no second commit
        self.assertEqual(self.git('rev-parse', 'HEAD~1'), parent)
        other = self.git('commit-tree', parent + '^{tree}', '-p', parent, '-m', 'someone else')
        self.git('update-ref', 'HEAD', other)
        held = rc.Coordinator(self.args('--auto-commit', 'true', '--expect', intent['digest'], action='accept'))
        self.assertEqual(held.accept(), 'HOLD')
        self.assertIn('auto_commit: HEAD is ', held.state['hold_reason'])
        self.assertTrue(held.state['hold_reason'].endswith('accept --expect ' + intent['digest']))
        with self.assertRaisesRegex(ValueError, 'an auto_commit delivery is pending; restore HEAD and accept --expect'):
            rc.Coordinator(self.args('--auto-commit', 'true', action='resume')).resume()
        self.git('update-ref', 'HEAD', parent)   # the operator restores the parent; the replay moves HEAD by CAS
        replay = rc.Coordinator(self.args('--auto-commit', 'true', '--expect', intent['digest'], action='accept'))
        self.assertEqual(replay.accept(), 'ACCEPTED')
        self.assertEqual((self.git('rev-parse', 'HEAD'), self.git('rev-parse', 'HEAD~1')), (commit, parent))
        self.assertEqual(replay.state['acceptance']['delivery']['commit'], commit)
        self.assertNotIn('delivery_pending', replay.state)

    def test_auto_commit_w04_refusals(self):
        co = rc.Coordinator(self.args())
        paths = ['tracked.txt', 'sum_ints.py']
        (self.workspace / 'staged.txt').write_text('staged before the run\n')
        self.git('add', 'staged.txt')
        with self.assertRaisesRegex(ValueError, 'refuses work staged before the run: staged.txt'):
            co._commit_refusals(paths)
        self.git('rm', '-q', '--cached', 'staged.txt')
        for value in ('input', 'yes'):
            self.git('config', 'core.autocrlf', value)
            with self.assertRaisesRegex(ValueError, 'refuses core.autocrlf'):
                co._commit_refusals(paths)
        self.git('config', '--unset', 'core.autocrlf')
        self.git('update-index', '--skip-worktree', 'tracked.txt')
        with self.assertRaisesRegex(ValueError, 'refuses skip-worktree'):
            co._commit_refusals(paths)
        self.git('update-index', '--no-skip-worktree', 'tracked.txt')
        self.git('update-index', '--add', '--cacheinfo', '160000,' + self.git('rev-parse', 'HEAD') + ',vendor/lib')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.test', 'commit', '-qm', 'a submodule')
        with self.assertRaisesRegex(ValueError, 'refuses a repository with submodules'):
            co._commit_refusals(paths)
        self.git('rm', '-q', '--cached', 'vendor/lib')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.test', 'commit', '-qm', 'no submodule')
        with self.assertRaisesRegex(ValueError, 'would rewrite'):
            co._manifest_tree([['"quoted"', 'x']])
        (self.workspace / '.gitattributes').write_text('*.py filter=lfs\n')
        with self.assertRaisesRegex(ValueError, 'content-transforming attributes: sum_ints.py: filter=lfs'):
            co._commit_refusals(paths)
        (self.workspace / '.gitattributes').unlink()
        co._commit_refusals(paths)   # nothing left to refuse

    def test_a_reject_at_the_limit_still_reopens_exec_and_budgets_grow_with_rejects(self):
        co = rc.Coordinator(self.args())
        co.state.update(status='DONE', rejections=[{'id': 'R001'}, {'id': 'R002'}])
        co.state['lifecycle'].update(stage='DONE')
        self.assertEqual((co._worktree_run_cap('SECURITY'), co._worktree_run_cap('DOCS')), (9, 21))
        co.args.expect = co.operator_intent('reject', 'again', None)['digest']
        self.assertEqual(co.reject('again', None), 'HOLD')
        self.assertEqual((co.state['hold_reason'], co.state['lifecycle']['stage'], co.state['lifecycle']['epoch']),
                         ('rejected-tree; post-DONE rejection limit reached; note and resume, reject --scope-change, or abort',
                          'EXEC', 1))

    def test_security_holds_before_any_review_when_head_moved(self):
        co, tree = self.at_security()
        self.git('commit', '-q', '--allow-empty', '-m', 'someone else')
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('security review dispatched')), \
                self.assertRaisesRegex(RuntimeError, 'HEAD moved since the run started'):
            co.worktree_security_turn()
        self.assertIsNone(co.state['lifecycle']['pending'])

    def journaled_commit(self):
        """A W DONE with auto_commit, whose commit was journaled and HEAD moved, then the coordinator crashed."""
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on', '--auto-commit', 'true').stdout)
        co = rc.Coordinator(self.args('--auto-commit', 'true', action='accept'))
        intent, parent = co.operator_intent('accept', None, None), self.git('rev-parse', 'HEAD')
        return intent, parent, co._worktree_commit(intent, None)['commit']

    def test_a_run_superseded_on_a_delivery_hold_cannot_be_replayed_into_accepted(self):
        intent, parent, commit = self.journaled_commit()
        self.git('update-ref', 'HEAD', parent)
        foreign = self.git('commit-tree', parent + '^{tree}', '-p', parent, '-m', 'someone else')
        self.git('update-ref', 'HEAD', foreign)
        held = rc.Coordinator(self.args('--auto-commit', 'true', '--expect', intent['digest'], action='accept'))
        self.assertEqual(held.accept(), 'HOLD')   # a delivery HOLD: delivery_pending is set
        note = rc.Coordinator(self.args('--auto-commit', 'true', action='note'))
        note.args.action = 'note'
        self.assertIn('Start: ', note.scope_change('Narrow the scope to integers only.', None))
        self.git('update-ref', 'HEAD', parent)   # even with the parent restored, the superseded run stays superseded
        for action in ('accept', 'resume'):   # the CLI refuses every non-scope action on a superseded run
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, 'scope change is pending'):
                rc.Coordinator(self.args('--auto-commit', 'true', '--expect', intent['digest'], action=action))
        note.args.expect, note.args.override_rejection = intent['digest'], False
        with self.assertRaisesRegex(ValueError, 'requires status DONE and stage DONE'):
            note._worktree_accept()   # and the replay itself refuses an ABORTED run
        self.assertEqual((self.git('rev-parse', 'HEAD'), json.loads((self.run_dir / 'state.json').read_text())['status']),
                         (parent, 'ABORTED'))

    def test_an_abort_after_a_crash_in_the_commit_window_is_recoverable_from_the_journal(self):
        intent, parent, commit = self.journaled_commit()   # HEAD is the commit; ACCEPTED was never saved
        aborted = self.run_operator_action('abort', '--lifecycle-mode', 'on', '--auto-commit', 'true')
        self.assertIn('REFUSED: an accept or delivery is half done', aborted.stdout, aborted.stdout + aborted.stderr)
        rc.Coordinator(self.args('--auto-commit', 'true', action='abort')).hold('paused')
        stale = rc.Coordinator(self.args('--auto-commit', 'true', '--expect', intent['digest'], action='accept'))
        stale.state['lifecycle']['receipts'].append({'stage': 'DOCS', 'request_id': 'w-DOCS-9-0', 'epoch': 9})
        with self.assertRaisesRegex(ValueError, 'requires status DONE and stage DONE'):
            stale.accept()   # a journal from other receipts (an earlier epoch) is never replayed
        replay = rc.Coordinator(self.args('--auto-commit', 'true', '--expect', intent['digest'], action='accept'))
        self.assertEqual(replay.accept(), 'ACCEPTED')
        self.assertEqual((self.git('rev-parse', 'HEAD'), self.git('rev-parse', 'HEAD~1')), (commit, parent))
        record = json.loads((self.run_dir / 'evidence' / 'acceptance.json').read_text())
        self.assertEqual(record['delivery']['commit'], commit)

    # --- rel210-fixA: the delivery binds the index, the branch and the file modes ---------------------------------------------
    def test_a_replay_holds_on_staged_changes_that_are_not_this_delivery_and_leaves_them(self):
        intent, parent, commit = self.journaled_commit()
        self.git('reset', '-q', parent)   # a crash after the journal write, before the ref moved
        partial = rc.subprocess.run(['git', 'hash-object', '-w', '--stdin'], cwd=self.workspace, input='a partial edit\n',
                                    check=True, capture_output=True, text=True).stdout.strip()
        self.git('update-index', '--cacheinfo', f'100644,{partial},tracked.txt')   # the user stages a different change
        staged = self.git('ls-files', '-s', 'tracked.txt')
        held = rc.Coordinator(self.args('--auto-commit', 'true', '--expect', intent['digest'], action='accept'))
        self.assertEqual(held.accept(), 'HOLD')
        self.assertIn('auto_commit: the index holds staged changes that are neither', held.state['hold_reason'])
        self.assertEqual((self.git('ls-files', '-s', 'tracked.txt'), self.git('rev-parse', 'HEAD')), (staged, parent))
        self.git('reset', '-q')   # the operator unstages; the replay finishes the journaled commit
        replay = rc.Coordinator(self.args('--auto-commit', 'true', '--expect', intent['digest'], action='accept'))
        self.assertEqual((replay.accept(), self.git('rev-parse', 'HEAD')), ('ACCEPTED', commit))
        self.assertEqual(self.git('status', '--porcelain'), '')

    def test_a_replay_after_a_branch_switch_holds_and_moves_no_branch(self):
        intent, parent, commit = self.journaled_commit()
        branch = self.git('symbolic-ref', 'HEAD')
        self.assertEqual(intent['head_ref'], branch)
        self.git('update-ref', branch, parent)   # a crash before the ref moved
        self.git('branch', 'other', parent)
        self.git('symbolic-ref', 'HEAD', 'refs/heads/other')   # the user switches to another branch on the same parent
        held = rc.Coordinator(self.args('--auto-commit', 'true', '--expect', intent['digest'], action='accept'))
        self.assertEqual(held.accept(), 'HOLD')
        self.assertIn(f'auto_commit: HEAD is refs/heads/other, not {branch} as at the journaled accept', held.state['hold_reason'])
        self.assertEqual((self.git('rev-parse', 'refs/heads/other'), self.git('rev-parse', branch)), (parent, parent))
        self.git('symbolic-ref', 'HEAD', branch)
        replay = rc.Coordinator(self.args('--auto-commit', 'true', '--expect', intent['digest'], action='accept'))
        self.assertEqual(replay.accept(), 'ACCEPTED')
        self.assertEqual((self.git('rev-parse', branch), self.git('rev-parse', 'refs/heads/other')), (commit, parent))

    def test_a_detached_replay_moves_only_head_and_a_replay_after_the_ref_moved_finishes_the_index(self):
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on', '--auto-commit', 'true').stdout)
        branch, parent = self.git('symbolic-ref', 'HEAD'), self.git('rev-parse', 'HEAD')
        self.git('checkout', '-q', '--detach')   # the operator accepts on a detached HEAD
        co = rc.Coordinator(self.args('--auto-commit', 'true', action='accept'))
        self.git('config', 'core.fileMode', 'false')   # no reliable mode bits: no commit
        with self.assertRaisesRegex(ValueError, 'auto_commit refuses core.fileMode false'):
            co._commit_refusals(['tracked.txt'])
        self.git('config', 'core.fileMode', 'true')
        intent = co.operator_intent('accept', None, None)
        self.assertIsNone(intent['head_ref'])
        commit = co._worktree_commit(intent, None)['commit']
        self.assertEqual((self.git('rev-parse', 'HEAD'), self.git('rev-parse', branch)), (commit, parent))   # the branch stays
        self.git('read-tree', parent)   # a crash after the ref moved, before the index sync: the index is the state before
        replay = rc.Coordinator(self.args('--auto-commit', 'true', '--expect', intent['digest'], action='accept'))
        self.assertEqual(replay.accept(), 'ACCEPTED')
        self.assertEqual((self.git('rev-parse', 'HEAD'), self.git('status', '--porcelain')), (commit, ''))
        journal = co.evidence / 'delivery-commit.json'
        old = json.loads(journal.read_text())
        rc.atomic_json(journal, {key: value for key, value in old.items() if key not in ('index_before', 'index_target')})
        with self.assertRaisesRegex(rc.WorktreeDeliveryHold, 'the journal predates the index and branch binding'):
            co._worktree_commit(intent, json.loads(journal.read_text()))
        self.git('symbolic-ref', 'HEAD', branch)   # a detached journal never moves a branch
        with self.assertRaisesRegex(rc.WorktreeDeliveryHold, f'auto_commit: HEAD is {branch}, not detached'):
            co._worktree_commit(intent, old)
        self.assertEqual(self.git('rev-parse', branch), parent)

    def test_a_mode_only_change_after_security_invalidates_the_accept_and_the_commit_takes_the_accepted_mode(self):
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on', '--auto-commit', 'true').stdout)
        co = rc.Coordinator(self.args('--auto-commit', 'true', action='accept'))
        intent = co.operator_intent('accept', None, None)
        (self.workspace / 'sum_ints.py').chmod(0o755)   # content unchanged
        self.assertEqual(dict(rc.git_snapshot(self.workspace)[1])['sum_ints.py'][:5], 'exec:')
        self.assertNotEqual(rc.git_snapshot(self.workspace)[0], intent['tree_sha256'])
        with self.assertRaisesRegex(ValueError, 'stale: 0 tracked, 1 untracked drift'):   # sum_ints.py is the author's new file
            co.operator_intent('accept', None, None)
        stale = rc.Coordinator(self.args('--auto-commit', 'true', '--expect', intent['digest'], action='accept'))
        with self.assertRaisesRegex(ValueError, 'stale'):
            stale.accept()
        self.assertEqual(self.git('rev-parse', 'HEAD'), intent['head'])   # nothing committed
        tree = co._manifest_tree(intent['tree_snapshot'])   # the accepted manifest's mode, not the live one
        self.assertTrue(self.git('ls-tree', tree, 'sum_ints.py').startswith('100644 '))

    def test_a_read_only_turn_that_only_changes_a_mode_is_voided_and_restored(self):
        marker = self.root / 'chmod-once'
        result = self.run_coordinator('--lifecycle-mode', 'on', env={
            'FAKE_MUTATION': 'chmod', 'FAKE_MUTATION_ROLE': 'Role: security reviewer,', 'FAKE_MUTATION_ONCE': str(marker)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('re-dispatching the reviewer turn once', result.stdout)
        self.assertTrue(marker.exists())
        self.assertFalse((self.workspace / 'tracked.txt').stat().st_mode & 0o111)   # the mode is back
        state = json.loads((self.run_dir / 'state.json').read_text())
        [void] = [row for row in state['turns'] if row['phase'] == 'SECURITY' and 'voided' in row]
        self.assertTrue(void['voided']['restored'])

    def test_a_successor_inherits_the_baseline_and_scopes_delivery_to_the_original_tree(self):
        self.assertIn(DONE, self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60').stdout)
        parent_dir = self.run_dir
        parent = rc.Coordinator(self.args(action='reject'))
        parent.args.action = 'reject'
        command = parent.scope_change('Also reject floats.', None)
        start = command.split('Start: ', 1)[1].split()
        option = lambda name: start[start.index(name) + 1]
        self.run_dir, self.workitem = Path(option('--run-dir')), Path(option('--workitem'))
        result = self.run_coordinator('--lifecycle-mode', 'on', '--max-invocations', '60', '--config', option('--config'),
                                      '--supersedes', str(parent_dir))
        self.assertIn(DONE, result.stdout, result.stdout + result.stderr)
        state = json.loads((self.run_dir / 'state.json').read_text())
        inherited = state['lifecycle']['security_baseline']
        original = json.loads((parent_dir / 'state.json').read_text())['lifecycle']['security_baseline']
        self.assertEqual((inherited['inherited_from'], inherited['sha256']), (str(parent_dir), original['sha256']))
        security = next(row for row in reversed(state['lifecycle']['receipts']) if row['stage'] == 'SECURITY')
        manifest = json.loads(Path(security['preflight']['report'].replace('-preflight.json', '-manifest.json')).read_text())
        [row] = [row for row in manifest['task_delta'] if row['path'] == 'sum_ints.py']
        # the parent's work is task delta against the tree before the work item, not a dirty baseline
        self.assertEqual((row['ownership'], row['baseline_dirty']), ('declared-post-baseline', False))
        self.assertEqual(manifest['baseline_changes']['untracked'], [])

    def test_the_docs_hold_set(self):
        for path, value, denied in (('CLAUDE.md', 'x', True), ('pkg/AGENTS.md', 'x', True), ('agents/new.md', 'x', True),
                                    ('docs/protocol/loading.md', 'x', True), ('sub/.claude/settings.json', 'x', True),
                                    ('.review-loop/config.md', 'x', True), ('.gitignore', 'x', True),
                                    ('.claude-plugin/plugin.json', 'x', True), ('docs/link.md', 'link:../../x', True),
                                    ('README.md', 'x', False), ('docs/guide.md', 'x', False), ('src/a.py', 'x', False),
                                    ('CHANGELOG.md', None, False)):
            with self.subTest(path=path):
                self.assertEqual(wl.docs_denied(path, value), denied)

    def test_docs_refuses_an_exec_change_that_already_touches_its_allowlist(self):
        co = rc.Coordinator(self.args())
        (self.workspace / 'CHANGELOG.md').write_text('written by the EXEC author\n')
        tree, manifest = rc.git_snapshot(self.workspace)
        co.state['lifecycle'].update(stage='DOCS', candidate_oid=tree)
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('docs writer dispatched')), \
                self.assertRaisesRegex(RuntimeError, 'already touches docs allowlist paths: CHANGELOG.md'):
            co.worktree_docs_turn()
        co.state['lifecycle']['docs_owned'] = {'CHANGELOG.md': dict(manifest)['CHANGELOG.md']}
        with mock.patch.object(co, 'invoke', side_effect=RuntimeError('docs writer dispatched')), \
                self.assertRaisesRegex(RuntimeError, 'docs writer dispatched'):
            co.worktree_docs_turn()   # DOCS's own entry, reviewed by the EXEC replay, may be rewritten
        self.run_dir = self.root / 'symlinked'
        co = rc.Coordinator(self.args())
        (self.workspace / 'CHANGELOG.md').unlink()
        (self.workspace / 'CHANGELOG.md').symlink_to(self.root / 'outside.md')   # the EXEC author's replacement
        co.state['lifecycle'].update(stage='DOCS', candidate_oid=rc.git_snapshot(self.workspace)[0],
                                     docs_owned={'CHANGELOG.md': 'an earlier digest'})
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('docs writer dispatched')), \
                self.assertRaisesRegex(RuntimeError, 'now a directory or reached through a symlink: CHANGELOG.md'):
            co.worktree_docs_turn()

    def test_docs_refuses_a_staged_deletion_or_rename_of_a_reserved_path(self):
        git = ['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.test']
        (self.workspace / 'CHANGELOG.md').write_text('# Changelog\n')
        rc.subprocess.run(['git', 'add', 'CHANGELOG.md'], cwd=self.workspace, check=True)
        rc.subprocess.run([*git, 'commit', '-qm', 'changelog'], cwd=self.workspace, check=True)
        for command in (['git', 'rm', '-q', 'CHANGELOG.md'], ['git', 'mv', 'CHANGELOG.md', 'HISTORY.md']):
            with self.subTest(command=command[1]):
                self.run_dir = self.root / command[1]
                co = rc.Coordinator(self.args())
                rc.subprocess.run(command, cwd=self.workspace, check=True)   # the EXEC author's git operation
                co.state['lifecycle'].update(stage='DOCS', candidate_oid=rc.git_snapshot(self.workspace)[0])
                with mock.patch.object(co, 'invoke', side_effect=AssertionError('docs writer dispatched')), \
                        self.assertRaisesRegex(RuntimeError, 'already touches docs allowlist paths: CHANGELOG.md'):
                    co.worktree_docs_turn()
                rc.subprocess.run(['git', 'reset', '-q', '--hard', 'HEAD'], cwd=self.workspace, check=True)

    def test_a_docs_writer_that_moves_the_index_holds(self):
        co = rc.Coordinator(self.args())
        _, base, manifest = self.start_docs_attempt(co)
        rc.atomic_json(base, manifest)
        (self.workspace / 'tracked.txt').write_text('staged by the docs writer\n')
        rc.subprocess.run(['git', 'add', 'tracked.txt'], cwd=self.workspace, check=True)
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('dispatched past the guard')), \
                self.assertRaisesRegex(RuntimeError, 'docs writer changed HEAD, refs or the index'):
            co.worktree_docs_turn()

    def test_specialist_caps_hold_before_dispatch(self):
        for counts, calls in (({'code-reviewer': 4}, 0), ({'code-reviewer': 3}, 0), ({}, 31)):   # room for 2 dispatches
            with self.subTest(counts=counts, calls=calls):
                self.run_dir = self.root / f'cap-{calls}'
                co = rc.Coordinator(self.args())
                co.state['lifecycle'].update(stage='POLISH-Q', candidate_oid=rc.git_snapshot(self.workspace)[0],
                                             specialist_counts=dict(counts), polish_calls=calls)
                with mock.patch.object(co, 'invoke', side_effect=AssertionError('dispatched past the cap')), \
                        self.assertRaisesRegex(RuntimeError, 'POLISH-Q specialist budget exhausted: code-reviewer'):
                    co.worktree_polish_turn()

    def test_specialist_reservations_are_reconciled_and_the_budget_is_preflighted(self):
        co = rc.Coordinator(self.args())
        co.state['lifecycle'].update(stage='POLISH-Q', candidate_oid=rc.git_snapshot(self.workspace)[0])
        with mock.patch.object(co, 'invoke', side_effect=RuntimeError('invocation limit reached')), \
                self.assertRaisesRegex(RuntimeError, 'invocation limit reached'):
            co.worktree_polish_turn()   # refused before any dispatch: the reservation is given back
        self.assertEqual((co.state['lifecycle']['specialist_counts']['code-reviewer'], co.state['lifecycle']['polish_calls']), (0, 0))
        co.state['lifecycle']['pending'] = None
        co.args.max_invocations = co.state['invocations_used'] + 2
        with mock.patch.object(co, 'invoke', side_effect=AssertionError('dispatched without budget')), \
                self.assertRaisesRegex(RuntimeError, 'POLISH-Q needs at least 3 more invocations'):
            co.worktree_polish_turn()

    def test_accept_is_refused_before_the_worktree_done_stage_even_on_override_paths(self):
        co = rc.Coordinator(self.args())
        for status, kind in (('DONE', None), ('HOLD', 'rejection_limit')):   # stage EXEC: FINISH..SECURITY not run
            with self.subTest(status=status):
                co.state.update(status=status, terminal_hold_kind=kind)
                with self.assertRaisesRegex(ValueError, 'worktree lifecycle accept requires status DONE and stage DONE'):
                    co.accept()
                self.assertNotEqual(co.state['status'], 'ACCEPTED')

    def test_open_blocker_at_convergence_starts_a_repair_round(self):
        co = rc.Coordinator(self.args('--auto-split-rounds', 'false'))
        co.state['gate_ran'] = True
        with mock.patch.object(co, 'blocking_open_findings', return_value=[{'id': 'F007', 'summary': 'gate blocker'}]):
            self.assertEqual(co.start_polish_or_done(), 'ACTIVE')   # the author repairs; the reviewer follows (WI-GATE1: no new gate)
        self.assertEqual((co.state['next'], co.state['phase'], co.state['gate_ran']), ('author', 'EXEC', True))
        self.assertEqual(json.loads(co.state['delivered_review'])['findings'][0]['id'], 'F007')
        self.assertEqual((co.state['lifecycle']['stage'], co.state['lifecycle']['candidate_oid']), ('EXEC', None))
        co.state.update(gate_ran=True, exec_rounds=co.exec_round_limit())
        with mock.patch.object(co, 'blocking_open_findings', return_value=[{'id': 'F007', 'summary': 'gate blocker'}]):
            self.assertEqual(co.start_polish_or_done(), 'HOLD')
        self.assertEqual((co.state['hold_reason'], co.state['round_limit_hold']['hold_reason']),
                         ('EXEC round limit reached', 'EXEC round limit reached'))

    def test_saved_config_paths_still_refuse_removed_waivers_and_pre_lifecycle_states(self):
        rc.Coordinator(self.args())
        reject = self.command('--accept-probe-skip', '--reason', 'skip')
        reject[2] = 'reject'
        with mock.patch.dict(os.environ, {'PAIRED_SESSION_INTERNAL_TEST_REMOVED_OPTIONS': '0'}), \
                self.assertRaisesRegex(ValueError, 'removed user option: --accept-probe-skip'):
            rc.Coordinator(rc.parser().parse_args(reject[2:]))   # lifecycle_mode comes from the saved config here
        self.run_dir = self.root / 'pre-lifecycle'
        legacy = self.coordinator()
        legacy.state['config'].pop('lifecycle_mode', None)
        legacy.save()
        with self.assertRaisesRegex(ValueError, 'not a worktree-lifecycle run'):
            rc.Coordinator(self.args(action='resume'))

    def test_a_profile_in_a_relocated_author_tmp_is_still_refused(self):
        outside = self.root / 'isolated-tmp'
        outside.mkdir()
        self.run_dir.mkdir()
        (self.run_dir / 'author-tmp').symlink_to(outside, target_is_directory=True)
        (outside / 'ops.json').write_text(json.dumps({'lifecycle_mode': 'on'}))
        argv = self.command('--config', str(outside / 'ops.json'))[2:]
        with self.assertRaisesRegex(ValueError, 'lifecycle_mode on is operator-only'):
            rc.configure_parser(rc.parser(), argv)

    def test_a_case_alias_of_the_workspace_profile_is_still_refused(self):
        profile = self.workspace / 'ops.json'
        profile.write_text(json.dumps({'lifecycle_mode': 'on'}))
        alias = self.workspace.parent / self.workspace.name.upper() / 'ops.json'
        if not alias.exists():
            self.skipTest('case-sensitive filesystem')
        argv = self.command('--config', str(alias))[2:]
        with self.assertRaisesRegex(ValueError, 'lifecycle_mode on is operator-only'):
            rc.configure_parser(rc.parser(), argv)

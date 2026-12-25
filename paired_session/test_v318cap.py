"""V318-CAP: each fake-CLI dispatch gives commands its own turn budget."""
import copy
import os
import subprocess
import sys
import types
import unittest
from unittest.mock import patch

from paired_session import released_modules
from paired_session import test_real_coordinator as trc
from paired_session import test_worktree_lifecycle as twl

rc = trc.rc


class DispatchBudgetTests(unittest.TestCase):
    locals().update({name: getattr(trc.RealCoordinatorTests, name) for name in twl._HELPERS})

    @classmethod
    def setUpClass(cls):
        # Execute the released source in this clone, with its original file location so
        # bundled assets and imports resolve identically. No other repository is read.
        cls.released = None
        try:
            source = subprocess.check_output(
                ['git', 'show', '59ce540:paired_session/coordinator.py'], cwd=trc.MODULE_PATH.parent,
                text=True, stderr=subprocess.PIPE)
        except subprocess.CalledProcessError:
            return   # Only the release-dependent tests need to skip in shallow checkouts.
        cls.released = types.ModuleType('v318cap_released_coordinator')
        cls.released.__file__ = str(trc.MODULE_PATH)
        with patch.dict(sys.modules, released_modules.modules(released_modules.sources('59ce540'))):
            exec(compile(source, str(trc.MODULE_PATH), 'exec'), cls.released.__dict__)

    def released_coordinator(self):
        if self.released is None:
            self.skipTest('59ce540 coordinator source unavailable (e.g. shallow checkout)')
        return self.released

    def prepare(self, *extra, released=False):
        module = self.released_coordinator() if released else rc
        with patch.object(trc, 'rc', module):
            co = self.coordinator('--lifecycle-mode', 'off', *extra)
        co.state['phase'] = 'EXEC'
        (co.context / 'plan.md').write_text('# Plan\nImplement the feature.\n')
        return co

    def finish_prompt(self, co):
        """The prompt the real FINISH builder (worktree_finish_turn) hands to its writer, captured before dispatch."""
        class Captured(Exception):
            pass
        built = []

        def capture(request, role, prompt):
            built.append(prompt())
            raise Captured()
        with patch.object(co, '_lifecycle_writer', side_effect=capture), self.assertRaises(Captured):
            co.worktree_finish_turn()
        return built[0]

    def dispatch(self, co, role, phase='EXEC', maximum=None, prompt=None):
        co.state['phase'] = phase
        if role == 'author':
            prompt = prompt or (co._author_prompt() if phase in ('PLAN', 'EXEC') else
                                f'Role: persistent implementer. Phase: {phase}.\n' + rc.LONG_COMMAND_RULE)
            schema = rc.author_schema()
        else:
            prompt = co._gate_prompt('snapshot') if role == 'gate' else co._review_prompt(role, 'snapshot')
            schema = rc.gate_schema() if role == 'gate' else rc.review_schema()
        seen = []
        popen = rc.subprocess.Popen

        def capture(*args, **kwargs):
            if str(getattr(kwargs.get('stdout'), 'name', '')).endswith('.stdout.jsonl'):
                seen.append(kwargs['env'].copy())
            return popen(*args, **kwargs)

        overrides = {'BASH_MAX_TIMEOUT_MS': maximum or '1'}
        if phase == 'DOCS':
            overrides['FAKE_LIFECYCLE_DOCS_FILE'] = 'docs/guide.md'
        with patch.dict(os.environ, overrides), \
                patch.object(rc.subprocess, 'Popen', side_effect=capture):
            result = co._invoke_once(role, phase, prompt, schema, fresh=role in ('shadow', 'gate'))
        prefix = co.evidence / f"{result['sequence']:03d}-{phase.lower()}-{role}"
        actual = prefix.with_suffix('.prompt.txt').read_text()
        return actual, seen[-1], prompt

    def test_four_hour_review_roles_and_larger_operator_maximum(self):
        co = self.prepare('--timeout', '14400')
        for role in ('reviewer', 'gate', 'shadow'):
            actual, env, original = self.dispatch(co, role)
            self.assertEqual(env['BASH_MAX_TIMEOUT_MS'], '13800000')   # V319-RULE: 14400 s less a 600 s answer margin
            self.assertEqual(actual, original.replace('gets 3600000 for a long command.',
                                                      'gets 13800000 for a long command.'))
            co.assert_fresh_prompt(role, actual)
        actual, env, _ = self.dispatch(co, 'gate', maximum='20000000')
        self.assertEqual(env['BASH_MAX_TIMEOUT_MS'], '20000000')
        self.assertIn('gets 13800000 for a long command.', actual)

    def test_default_review_dispatch_bytes_match_release_except_for_review_rules_and_exec_author_grows(self):
        released = self.released_coordinator()
        co = self.prepare()
        # Same state/paths: compare the complete prompt builder output against 59ce540.
        old = object.__new__(released.Coordinator)
        old.__dict__.update(co.__dict__)
        for role in ('reviewer', 'gate', 'shadow'):
            actual, env, _ = self.dispatch(co, role)
            baseline = old._gate_prompt('snapshot') if role == 'gate' else old._review_prompt(role, 'snapshot')
            for name in ('REVIEW_SEVERITY_GUIDANCE', 'LEDGER_DISPOSITION_GUIDANCE', 'APPROVE_CONVERSION_NOTE'):   # v3.8.1: the
                baseline = baseline.replace(getattr(released, name), getattr(rc, name))                          # security rule text only
            baseline = baseline.replace(released.REVIEW_HISTORY_GUIDANCE, rc.REVIEW_HISTORY_GUIDANCE)
            if role == 'gate':   # WI-GATE1: the gate reports FAIL items, not class-labelled findings
                baseline = baseline.replace('\n' + released.CLASS_LABEL_GUIDANCE.format(field='body'), '')
            baseline = baseline.replace('to that Bash call.', 'to a Bash call.').replace(
                'Do not report exit codes; the coordinator reads tool results directly.',
                'Do not report exit codes; the coordinator reads tool results directly. ' + rc.MISSING_HOST_TEST_RULE)
            # WI-CONVERGE default runs reinforce the ordinary-use threat model for all three review roles.
            if role == 'gate':
                baseline += '\n' + rc.CONVERGE_THREAT_MODEL
            else:
                baseline = baseline.replace(rc.REVIEW_SEVERITY_GUIDANCE + '\n',
                                            rc.REVIEW_SEVERITY_GUIDANCE + '\n' + rc.CONVERGE_THREAT_MODEL + '\n')
            if role == 'reviewer':
                # Group variants of the same defect so the author addresses the shared repair in one pass.
                label = rc.CLASS_LABEL_GUIDANCE.format(field='summary') + rc.CLASS_LABEL_REUSE
                baseline = baseline.replace(label + '\n', label + '\n' + rc.CLASS_REPAIR_GUIDANCE + '\n')
                baseline = baseline.replace(
                    rc.REVIEW_HISTORY_GUIDANCE + '\n',
                    rc.REVIEW_HISTORY_GUIDANCE + '\n'
                    'If a blocking repair needs an in-scope operator ruling, return REVISE_NEEDS_OPERATOR '
                    'and put a short, explicit question in the summary of the first new blocking finding.\n')
                baseline = baseline.replace('APPROVE in EXEC requires non-empty self_run_evidence.',
                                            'APPROVE in EXEC requires non-empty self_run_evidence. '
                                            'List the commands you ran yourself; the reused test result need not be listed.')
            elif role == 'shadow':
                # The regression marker requests same-tree confirmation of a late shadow row.
                label = rc.CLASS_LABEL_GUIDANCE.format(field='summary')
                baseline = baseline.replace(label + '\n', label + '\n'
                                            'Start reachability with "regression:" for an apparent regression and name the '
                                            'changed path and failing behavior.\n')
            # S7 adds a matrix-specific suffix to each EXEC review role's existing prompt.
            heading = '\nScenario matrix audit applies.' if role == 'gate' else '\n\nScenario matrix review:'
            existing, separator, matrix_instructions = actual.partition(heading)
            self.assertEqual(existing, baseline)
            self.assertEqual(separator, heading)
            self.assertIn('scenario-matrix.md' if role == 'gate' else 'passing', matrix_instructions)
            with patch.dict(os.environ, {'BASH_MAX_TIMEOUT_MS': '1'}):
                baseline_env = released.cli_env()
            if co._role_vendor(role) == 'codex':
                baseline_env['CODEX_HOME'] = str(co.global_codex_home)
            if not rc.winplat.IS_WINDOWS:   # v3.30.1: a temp folder of its own, and a shell without the operator's aliases
                if co._role_vendor(role) == 'claude': baseline_env['CLAUDE_CODE_TMPDIR'] = env['CLAUDE_CODE_TMPDIR']
                baseline_env.setdefault('CLAUDE_ENV_FILE', str(trc.MODULE_PATH.resolve().with_name('role_shell.sh')))
            self.assertEqual(env, baseline_env)
        actual, env, original = self.dispatch(co, 'author')
        self.assertEqual(co.args.exec_turn_timeout, 7200)
        self.assertEqual(env['BASH_MAX_TIMEOUT_MS'], '6600000')   # V319-RULE: 7200 s less a 600 s answer margin
        self.assertEqual(actual, original + rc.LONG_COMMAND_RULE_HEADING +
                         rc.LONG_COMMAND_RULE.replace('gets 3600000', 'gets 6600000'))

    def test_real_finish_builder_keeps_default_bytes_and_grows_with_a_long_turn(self):
        released = self.released_coordinator()
        for turn, expected in ((3600, '3600000'), (7200, '6600000')):
            with self.subTest(turn=turn):
                self.run_dir = self.root / f'finish-{turn}'
                co = self.prepare('--lifecycle-mode', 'on', '--timeout', '3600', '--exec-turn-timeout', str(turn))
                built = self.finish_prompt(co)
                old = object.__new__(released.Coordinator)
                old.__dict__.update(co.__dict__)
                baseline = self.finish_prompt(old)   # the 59ce540 FINISH call site, same state and paths
                self.assertEqual(built, baseline)
                self.assertIn(rc.LONG_COMMAND_RULE, built)
                actual, env, _ = self.dispatch(co, 'author', 'FINISH', prompt=built)
                self.assertEqual(env['BASH_MAX_TIMEOUT_MS'], expected)
                self.assertEqual(actual, baseline.replace('gets 3600000 for a long command.',
                                                          f'gets {expected} for a long command.'))
                self.assertNotIn(rc.LONG_COMMAND_RULE_HEADING, actual)   # replaced in place, not appended

    def test_author_exec_finish_docs_use_author_timeout_other_phases_use_general(self):
        co = self.prepare('--timeout', '3600', '--exec-turn-timeout', '10800')
        for phase in ('EXEC', 'FINISH', 'DOCS', 'PLAN'):
            actual, env, original = self.dispatch(co, 'author', phase)
            expected = '3600000' if phase == 'PLAN' else '10200000'   # V319-RULE: 10800 s less a 600 s answer margin
            self.assertEqual(env['BASH_MAX_TIMEOUT_MS'], expected)
            if phase == 'PLAN':
                self.assertEqual(actual, original)
            else:
                self.assertIn(f'gets {expected} for a long command.', actual)

    def test_all_short_turns_keep_prompt_and_environment(self):
        co = self.prepare('--timeout', '3600', '--exec-turn-timeout', '3600')
        for role in ('author', 'reviewer', 'shadow', 'gate'):
            actual, env, original = self.dispatch(co, role)
            self.assertEqual(actual, original)
            self.assertEqual(env['BASH_MAX_TIMEOUT_MS'], '3600000')

    def test_released_frozen_state_resumes_and_gate_uses_four_hours(self):
        co = self.prepare('--timeout', '14400', released=True)
        self.assertIsNone(co._program_state()[1])
        frozen = copy.deepcopy({key: co.state[key] for key in
                                ('config', 'role_dispatch_manifest', 'operator_programs')})
        co.save()
        args = copy.deepcopy(co.args)
        args.action = 'resume'
        resumed = rc.Coordinator(args)
        self.assertIsNone(resumed._program_state()[1])
        self.assertEqual({key: resumed.state[key] for key in frozen}, frozen)
        # v3.6.0 (owner 2026-11-08) opened the sandbox and network on purpose: the released manifest differs only by that rewrite
        self.assertEqual(resumed._role_dispatch_manifest(), rc.v360_sandbox_migration(frozen['role_dispatch_manifest']))
        actual, env, _ = self.dispatch(resumed, 'gate')
        self.assertEqual(env['BASH_MAX_TIMEOUT_MS'], '13800000')
        self.assertIn('gets 13800000 for a long command.', actual)
        self.assertEqual({key: resumed.state[key] for key in frozen}, frozen)

    def test_resume_timeout_raises_review_and_gate_command_budgets(self):
        co = self.prepare()
        co.save()
        args = copy.deepcopy(co.args)
        args.action = 'resume'
        args.resume_timeout = 14400
        resumed = rc.Coordinator(args)
        for role in ('reviewer', 'gate'):
            actual, env, _ = self.dispatch(resumed, role)
            self.assertEqual(env['BASH_MAX_TIMEOUT_MS'], '13800000')
            self.assertIn('gets 13800000 for a long command.', actual)


if __name__ == '__main__':
    unittest.main()

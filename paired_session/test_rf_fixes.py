"""Batch RF (v2.9.2 release fixes): Claude plugin auto-update, APPROVE with open blocking findings, TOML-aware trust attribution."""
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from paired_session import scratch_test_helpers as sth
from paired_session.lifecycle_test_helpers import use_lifecycle_on
from paired_session import test_real_coordinator as trc

rc = trc.rc
_HELPERS = ('setUp', 'tearDown', '_assert_no_real_provider_cli', '_guarded_test_popen', 'fake_codex_cli',
            'fake_claude_cli', 'command', 'run_coordinator', 'coordinator')


class ClaudeAutoUpdateTests(unittest.TestCase):
    locals().update({name: getattr(trc.RealCoordinatorTests, name) for name in _HELPERS})

    def test_the_child_env_disables_the_updater_and_unsets_plugin_force(self):
        with patch.dict(os.environ, {'FORCE_AUTOUPDATE_PLUGINS': '1', 'DISABLE_AUTOUPDATER': '0'}):
            env = rc.cli_env()
        self.assertEqual(env['DISABLE_AUTOUPDATER'], '1')
        self.assertNotIn('FORCE_AUTOUPDATE_PLUGINS', env)

    def test_claude_cli_version_runs_in_the_claude_child_env(self):   # G-b, RF follow-up (a)
        seen = []
        def fake(argv, **kwargs):
            seen.append((list(argv), kwargs.get('env')))
            return type('R', (), {'stdout': 'claude 1.0\n'})()
        with patch.dict(os.environ, {'FORCE_AUTOUPDATE_PLUGINS': '1'}), patch.object(rc.subprocess, 'run', fake):
            self.assertEqual(rc.claude_cli_version('claude'), 'claude 1.0')
        (argv, env), = seen
        self.assertEqual((argv, env['DISABLE_AUTOUPDATER']), (['claude', '--version'], '1'))
        self.assertNotIn('FORCE_AUTOUPDATE_PLUGINS', env)

    def test_the_claude_flags_digests_bind_the_child_env_and_codex_only_runs_do_not(self):
        use_lifecycle_on(self, self)
        co = self.coordinator('--author-vendor', 'claude', '--reviewer-vendor', 'claude', '--gate-vendor', 'claude')
        self.assertEqual(co.reviewer_flags()['claude_child_env'], rc.CLAUDE_CHILD_ENV)
        digests = (co.reviewer_flags_digest(), co.gate_flags_digest())   # v3.7.0: the author flags digest went with the probe
        with patch.object(rc, 'CLAUDE_CHILD_ENV', {}):
            self.assertTrue(all(old != new for old, new in zip(digests, (co.reviewer_flags_digest(), co.gate_flags_digest()))))
        self.run_dir = self.root / 'codex-only'
        codex = self.coordinator('--author-vendor', 'codex', '--reviewer-vendor', 'codex', '--gate-vendor', 'codex')
        self.assertNotIn('claude_child_env', codex.reviewer_flags())

class ApproveWithOpenBlockingFindingsTests(unittest.TestCase):
    locals().update({name: getattr(trc.RealCoordinatorTests, name) for name in _HELPERS})

    def state(self):
        return json.loads((self.run_dir / 'state.json').read_text())

    def test_an_approve_that_opens_a_security_finding_goes_to_the_author_without_a_hold(self):
        result = self.run_coordinator('--max-plan-rounds', '3', env={'FAKE_PLAN_APPROVE_SECURITY': '1'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = self.state()
        self.assertEqual(state['status'], 'DONE')
        plan = [row for row in state['review_verdicts'] if row['phase'] == 'PLAN']
        self.assertEqual([(row['reviewer_raw_verdict'], row['effective_verdict']) for row in plan], [('APPROVE', 'REVISE'), ('APPROVE', 'APPROVE')])
        self.assertEqual(state['plan_rounds'], 2)                              # the author revised once more
        (refusal,) = state['approve_refusals']
        self.assertEqual((refusal['phase'], refusal['reason']), ('PLAN', 'APPROVE rejected with open blocking findings: F001'))
        self.assertTrue(any(turn.get('approve_refusal') == refusal['reason'] for turn in state['turns']))
        self.assertEqual([row for row in state['finding_ledger'] if row['status'] == 'open' and row.get('security')], [])

    def test_at_the_round_limit_the_usual_limit_hold_applies_and_done_is_never_reached(self):
        for limit in ('1', '3'):
            with self.subTest(limit=limit):
                self.run_dir = self.root / ('limit-' + limit)
                result = self.run_coordinator('--auto-split-rounds', 'false', '--max-plan-rounds', limit, env={'FAKE_PLAN_APPROVE_SECURITY': 'always'})
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                state = self.state()
                self.assertEqual((state['status'], state['hold_reason'], state['plan_rounds']), ('HOLD', 'PLAN round limit reached', int(limit)))
                self.assertEqual(len(state['approve_refusals']), int(limit))
                self.assertNotEqual(state['phase'], 'EXEC')
                self.assertTrue(any(row['status'] == 'open' and row.get('security') for row in state['finding_ledger']))

    def test_the_reviewer_prompt_says_the_approve_is_converted(self):
        use_lifecycle_on(self, self)
        co = self.coordinator()
        prompt = co._review_prompt('reviewer', '')
        self.assertIn('converted to REVISE', prompt)
        self.assertIn('close the finding with evidence', prompt)


if __name__ == '__main__':
    unittest.main()

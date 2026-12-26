"""V304: bounded normal-use regressions, not a malicious-evasion boundary."""
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from paired_session import coordinator as rc
from paired_session import worktree_lifecycle as wl


class DocsScopeTests(unittest.TestCase):
    def test_writer_supports_results_read_in_this_turn(self):
        for docs_file in (None, 'CHANGELOG.md'):
            prompt = wl.docs_prompt(docs_file, ['README.md'], 'v304', 'Update docs.')
            self.assertIn('a command you ran or results you read yourself in this turn', prompt)
            self.assertIn('never claim tests, checks or results that were not observed', prompt)

    def test_reviewer_scopes_major_rule_and_keeps_nonexistent_results_blocking(self):
        co = object.__new__(rc.Coordinator)
        co.args = SimpleNamespace(test_command='python3 -m unittest')
        co.state = {'finding_ledger': []}   # v3.8.1: the docs review lists its own open rows
        with patch.object(co, 'materialize_review_context'), \
                patch.object(co, '_change_noun', return_value='this change'), \
                patch.object(co, '_changed_paths', return_value=[]), \
                patch.object(co, '_review_protocol', return_value=''), \
                patch.object(co, '_docs_budget'), \
                patch.object(rc.opv, 'prompt_block', return_value=''), \
                patch.object(co, 'invoke', side_effect=RuntimeError('captured')) as invoke:
            with self.assertRaisesRegex(RuntimeError, 'captured'):
                co._docs_review_turn('tree', ['README.md'])
        prompt = invoke.call_args.args[2]
        self.assertIn('statement written by the DOCS stage', prompt)
        self.assertIn('Documentation written by the DOCS stage: README.md', prompt)
        self.assertIn('Any claimed test, check or result that does not exist is also at least MAJOR, '
                      'regardless of who wrote it', prompt)
        self.assertIn('Judge other inaccurate documentation with normal severity judgement', prompt)


if __name__ == '__main__':
    unittest.main()

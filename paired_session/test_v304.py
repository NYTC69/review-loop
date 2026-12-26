"""V304: bounded normal-use regressions, not a malicious-evasion boundary."""
import unittest

from paired_session import worktree_lifecycle as wl


class DocsScopeTests(unittest.TestCase):
    def test_writer_supports_results_read_in_this_turn(self):
        for docs_file in (None, 'CHANGELOG.md'):
            prompt = wl.docs_prompt(docs_file, ['README.md'], 'v304', 'Update docs.')
            self.assertIn('a command you ran or results you read yourself in this turn', prompt)
            self.assertIn('never claim tests, checks or results that were not observed', prompt)

if __name__ == '__main__':
    unittest.main()

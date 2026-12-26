"""V302-W: DOCS prompts require observed facts and blocking false-claim findings."""
import unittest

from paired_session import worktree_lifecycle as wl


class DocsObservedFactsTests(unittest.TestCase):
    def test_docs_prompt_requires_supported_observed_facts_with_and_without_entry(self):
        for docs_file in ('CHANGELOG.md', None):
            with self.subTest(docs_file=docs_file):
                prompt = wl.docs_prompt(docs_file, ['README.md'], 'run-v302w', 'Update docs.')
                self.assertIn('Write only facts supported by the diff, the worktree, a command you ran or results you read yourself in this turn',
                              prompt)
                self.assertIn('never claim tests, checks or results that were not observed', prompt)
                self.assertNotIn('review results', prompt)
                if docs_file:
                    self.assertIn('with the work item and the changes', prompt)
                    self.assertIn('Do not state test, check, review or security results unless you ran or read them '
                                  'yourself in this turn and can name them', prompt)
                    self.assertIn('final review, security and commit facts belong to the delivery report, not the docs',
                                  prompt)
                else:
                    self.assertNotIn('Add one entry for run', prompt)

if __name__ == '__main__':
    unittest.main()

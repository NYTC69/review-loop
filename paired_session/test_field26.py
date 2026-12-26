"""FIELD-26 (LG2 closing check, PR #6): review-report.md lists every open finding (the run's LOW F003 was missing)."""
import unittest

from paired_session import review_report


class EveryOpenFindingIsReportedTests(unittest.TestCase):
    def test_low_high_medium_and_unknown_severities_are_rendered(self):
        rows = [{'id': f'F00{n}', 'severity': severity, 'source': source, 'phase': 'EXEC', 'file': 'a.py', 'summary': severity.lower(),
                 'status': 'open'} for n, (severity, source) in enumerate(
                     (('MINOR', 'persistent-reviewer'), ('LOW', 'persistent-reviewer'), ('HIGH', 'adversarial-gate'),
                      ('MEDIUM', 'adversarial-gate'), ('INFO', 'fresh-shadow')), 1)]
        text = review_report.render({'report': {'complete': True}, 'turns': [], 'config': {}, 'finding_ledger': rows})
        for row in rows:
            self.assertIn(f"- **{row['id']}** ", text)
        self.assertIn('## Suggestions (2)', text)
        self.assertIn('- **F002** [EXEC reviewer, EXEC, LOW]', text)
        self.assertIn('## Important (2)', text)
        self.assertIn('- **F003** [gate, EXEC, HIGH]', text)
        self.assertIn('## Other (1)', text)
        self.assertIn('- **F001** [EXEC reviewer, EXEC] ', text)   # a canonical severity shows no tag
        self.assertNotIn('## Other', review_report.render({'report': {'complete': True}, 'turns': [], 'config': {},
                                                           'finding_ledger': rows[:1]}))


if __name__ == '__main__':
    unittest.main()

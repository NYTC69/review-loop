"""WI-SPEED: the G1 filter-driver query is cached only inside one composite operation (candidate_tree.filter_scope), once
per workspace; a driver configured between two operations is read and neutralised by the next one."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import unittest.mock

from paired_session import scratch_test_helpers as sth
from paired_session import candidate_tree as tree
from paired_session import coordinator as rc
from paired_session import readonly_guard


class FilterScopeTests(unittest.TestCase):
    def setUp(self):
        env = unittest.mock.patch.dict(os.environ, {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'})
        env.start()   # a host or CI runner global config (e.g. git-lfs filters) must not leak into the baseline
        self.addCleanup(env.stop)
        temp = tempfile.TemporaryDirectory(dir=sth.test_temp_root())
        self.addCleanup(temp.cleanup)
        self.root = Path(os.path.realpath(temp.name))
        self.ws = self.root / 'ws'
        self.ws.mkdir()
        self.git('init', '-q')
        (self.ws / 'tracked.txt').write_text('one\n')
        self.git('add', 'tracked.txt')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'tracked')
        self.queries = []
        real = tree._query_filter_overrides
        patcher = unittest.mock.patch.object(tree, '_query_filter_overrides', side_effect=lambda cwd: (self.queries.append(Path(cwd)), real(cwd))[1])
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args, cwd=None):
        subprocess.run(['git', '-C', str(cwd or self.ws), *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def rig_driver(self):
        """Configure filter driver x on tracked.txt (through info/attributes, which --attr-source does not replace)."""
        marker, script = self.root / 'filter.marker', self.root / 'filter.sh'
        script.write_text(f'#!/bin/sh\ntouch "{marker}"\ncat\n')
        script.chmod(0o755)
        for key in ('clean', 'process'): self.git('config', 'filter.x.' + key, str(script))
        (self.ws / '.git' / 'info').mkdir(exist_ok=True)
        (self.ws / '.git' / 'info' / 'attributes').write_text('tracked.txt filter=x\n')
        return marker

    def test_without_a_scope_every_workspace_git_command_queries(self):
        tree.git_command('status', cwd=self.ws)
        tree.git_command('status', cwd=self.ws)
        self.assertEqual(len(self.queries), 2)

    def test_within_one_scope_the_query_runs_once_per_workspace(self):
        other = self.root / 'other'
        other.mkdir()
        self.git('init', '-q', cwd=other)
        with tree.filter_scope():
            first = tree.git_command('status', cwd=self.ws)
            with tree.filter_scope():                                     # a nested operation reuses the outer cache
                self.assertEqual(tree.git_command('status', cwd=str(self.ws) + '/.'), first)
            tree.git_command('status', cwd=other)
            tree.git_command('status', cwd=other)
        self.assertEqual(self.queries, [self.ws, other])
        tree.git_command('status', cwd=self.ws)                           # the scope has ended
        self.assertEqual(len(self.queries), 3)

    def test_each_composite_operation_queries_once(self):
        keep = self.root / 'keep'
        for operation in (lambda: readonly_guard.capture(self.ws, keep), lambda: readonly_guard.state(self.ws, keep),
                          lambda: readonly_guard.marks(self.ws), lambda: rc.git_snapshot(self.ws),
                          lambda: rc._git_control_state(self.ws)):
            self.queries.clear()
            operation()
            self.assertEqual(self.queries, [self.ws])

    def test_a_driver_configured_between_two_operations_is_neutralised_by_the_next(self):
        keep = self.root / 'keep'
        recorded = readonly_guard.capture(self.ws, keep)                  # operation 1: no driver yet (cached empty)
        self.assertEqual(tree._filter_overrides(self.ws), ())
        marker = self.rig_driver()                                        # what a turn could do between two operations
        (self.ws / 'tracked.txt').write_text('two\n')
        now = readonly_guard.state(self.ws, keep)                         # operation 2: `git add -A` would run the clean filter
        rc.git_snapshot(self.ws)
        rc._git_control_state(self.ws)
        readonly_guard.marks(self.ws)
        self.assertFalse(marker.exists())
        self.assertNotEqual(recorded['tree'], now['tree'])
        self.assertIn('filter.x.clean=', tree._filter_overrides(self.ws))
        self.git('add', 'tracked.txt')                                    # control: plain git runs the driver on this rig
        self.assertTrue(marker.exists())


if __name__ == '__main__':
    unittest.main()

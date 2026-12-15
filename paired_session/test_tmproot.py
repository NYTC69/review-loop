"""Test scratch selection, lease placement and cleanup in a TMPDIR-only sandbox."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import call, MagicMock, patch

from paired_session import coordinator as rc, scratch_test_helpers as sth, winplat
from paired_session import test_gate_once, test_v319hold


def load_tests(loader, tests, pattern):
    """Include scratch and lease integration cases when running this module explicitly.
    Discovery collects them from their own modules.
    """
    if pattern is not None:
        return tests
    from paired_session import test_field28, test_real_coordinator

    tests.addTests(loader.loadTestsFromTestCase(test_field28.NewScratchRootTests))
    if not winplat.IS_WINDOWS:  # The real coordinator fixture uses POSIX executables and permissions.
        tests.addTest(test_field28.RunStartWarningTests('test_a_run_directory_inside_a_repository_warns_once_on_stderr'))
        for name in ('test_one_workspace_lease_blocks_a_second_run_directory_cli_process',
                     'test_workspace_lease_refuses_a_non_private_lock_directory',
                     'test_workspace_lease_key_uses_device_and_inode_not_path_text'):
            tests.addTest(test_real_coordinator.RealCoordinatorTests(name))
    return tests


class TempRootTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=sth.test_temp_root())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_legacy_tmp_probe_creation_failure(self):
        with patch.object(tempfile, 'TemporaryDirectory', side_effect=PermissionError('denied')) as probe:
            self.assertFalse(test_v319hold.legacy_tmp_writable())
            probe.assert_called_once_with(dir='/tmp')

    def test_legacy_tmp_probe_cleanup_failure(self):
        directory = MagicMock()
        directory.__exit__.side_effect = OSError('cannot remove probe')
        with patch.object(tempfile, 'TemporaryDirectory', return_value=directory):
            self.assertFalse(test_v319hold.legacy_tmp_writable())

    def test_legacy_tmp_probe_cleans_up(self):
        directory = tempfile.TemporaryDirectory(dir=self.root)
        with patch.object(tempfile, 'TemporaryDirectory', return_value=directory) as probe:
            self.assertTrue(test_v319hold.legacy_tmp_writable())
            probe.assert_called_once_with(dir='/tmp')
            self.assertFalse(Path(directory.name).exists())

    def test_legacy_tmp_probe_is_not_cached(self):
        with patch.object(tempfile, 'TemporaryDirectory', side_effect=[MagicMock(), PermissionError('denied')]):
            self.assertTrue(test_v319hold.legacy_tmp_writable())
            self.assertFalse(test_v319hold.legacy_tmp_writable())

    def legacy_cases(self, source):
        for cls in (test_v319hold.HoldExitTests, test_gate_once.LegacyGateResumeTests):
            case = cls()
            case.released_source = source
            case.root = self.root / cls.__name__
            case.root.mkdir()
            yield case

    def test_legacy_source_skip_precedes_tmp_probe(self):
        for case in self.legacy_cases(None):
            with self.subTest(case=case.id()), patch.object(test_v319hold, 'legacy_tmp_writable') as probe:
                with self.assertRaisesRegex(unittest.SkipTest, 'coordinator source unavailable'):
                    case.released_launcher()
                probe.assert_not_called()
                self.assertEqual(list(case.root.iterdir()), [])

    def test_legacy_launchers_skip_without_writable_tmp(self):
        for case in self.legacy_cases('pass'):
            with self.subTest(case=case.id()), patch.object(tempfile, 'TemporaryDirectory', side_effect=PermissionError('denied')):
                with self.assertRaisesRegex(unittest.SkipTest, 'older coordinator release needs a writable /tmp'):
                    case.released_launcher()
                self.assertEqual(list(case.root.iterdir()), [])

    def test_legacy_launchers_run_with_writable_tmp(self):
        for case in self.legacy_cases('pass'):
            with self.subTest(case=case.id()), patch.object(test_v319hold, 'legacy_tmp_writable', return_value=True):
                launcher = case.released_launcher()
                source = case.root / 'released-coordinator.txt'
                self.assertEqual(source.read_text(), case.released_source)
                self.assertIn(repr(str(source)), launcher.read_text())

    @unittest.skipIf(winplat.IS_WINDOWS, 'POSIX fake CLI executables')
    def test_dispatch_fixture_cleans_inherited_tempdirs(self):
        from paired_session import test_readonly_scratch

        case = test_readonly_scratch.ScratchRootTests('test_each_dispatch_gets_its_own_usable_temp_root_which_is_gone_after_the_turn')
        with patch.dict(os.environ, TMPDIR=str(self.root)), patch.object(tempfile, 'tempdir', str(self.root)):
            result = case.run()
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertFalse(result.skipped)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_external_tmpdir_is_preferred(self):
        preferred = self.root / 'a long temporary directory' / 'nested'
        preferred.mkdir(parents=True)
        with patch.dict(os.environ, TMPDIR=str(preferred)), patch.object(tempfile, 'tempdir', None):
            self.assertEqual(sth.test_temp_root(), preferred)
            self.assertEqual(list(preferred.iterdir()), [])
            case = unittest.TestCase()
            try:
                self.assertEqual(sth.isolate_scratch(case).parent, preferred)
            finally:
                case.doCleanups()

    def assert_fallback(self, preferred, first_probe=None):
        # Exercise the actual /tmp choice without requiring write access to it.
        fallback = Path('/tmp').resolve()
        probes = [] if first_probe is None else [first_probe]
        with patch.object(winplat, 'IS_WINDOWS', False), patch.object(tempfile, 'tempdir', str(preferred)), \
                patch.object(tempfile, 'TemporaryDirectory', side_effect=[*probes, MagicMock()]) as probe:
            self.assertEqual(sth.test_temp_root(), fallback)
            expected = [call(dir=preferred)] if probes else []
            self.assertEqual(probe.call_args_list, expected + [call(dir=fallback)])

    def test_repository_tmpdir_falls_back(self):
        for name in ('checkout', 'linked'):
            with self.subTest(name=name):
                repo = self.root / name
                (repo / 'tmp').mkdir(parents=True)
                if name == 'checkout':
                    (repo / '.git').mkdir()
                else:
                    (repo / '.git').write_text('gitdir: elsewhere\n')
                self.assert_fallback(repo / 'tmp')

    @unittest.skipIf(winplat.IS_WINDOWS, 'POSIX fallback to /tmp')
    def test_repository_tmpdir_is_excluded_from_fixture_allocations(self):
        """Repository-local TMPDIR | platform, lease and mirror fixtures use only the external fallback | test_repository_tmpdir_is_excluded_from_fixture_allocations"""
        from paired_session import test_review_mirror_cwd, test_winplat, test_winplat_locks

        checkout = self.root / 'checkout'
        (checkout / '.git').mkdir(parents=True)
        local = checkout / 'tmp'
        local.mkdir()
        fallback = self.root / 'external'
        fallback.mkdir()
        make_dir = tempfile.mkdtemp
        created = []

        def record_directory(*args, **kwargs):
            directory = make_dir(*args, **kwargs)
            created.append(Path(directory).resolve())
            return directory

        cases = [
            test_winplat.CrossPlatformTests('test_replace_moves_over_an_existing_file'),
            test_winplat_locks.LeaseProcessTests('test_two_processes_contend_release_and_reacquire'),
            test_review_mirror_cwd.ReviewMirrorCwdTests('test_the_since_last_review_diff_works_when_launched_outside_any_git_repo'),
        ]
        with patch.dict(os.environ, TMPDIR=str(local)), patch.object(tempfile, 'tempdir', str(local)), \
                patch.object(winplat, 'temp_root', return_value=fallback), \
                patch.object(tempfile, 'mkdtemp', side_effect=record_directory):
            for case in cases:
                with self.subTest(case=case.id()):
                    created.clear()
                    result = case.run()
                    self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
                    self.assertTrue(created)
                    for path in created:
                        self.assertIn(fallback, path.parents)
                    self.assertEqual(list(local.iterdir()), [])
                    self.assertEqual(list(fallback.iterdir()), [])
                    self.assertEqual(tempfile.gettempdir(), str(local))
                    self.assertEqual(os.environ['TMPDIR'], str(local))

    def test_missing_tmpdir_falls_back(self):
        missing = self.root / 'missing'
        self.assert_fallback(missing, FileNotFoundError('missing'))
        self.assertFalse(missing.exists())

    def test_unwritable_tmpdir_falls_back(self):
        self.assert_fallback(self.root, PermissionError('denied'))

    def test_probe_failure_falls_back(self):
        probe = MagicMock()
        probe.__exit__.side_effect = OSError('cannot remove probe')
        self.assert_fallback(self.root, probe)

    def test_all_rejections_are_reported(self):
        (self.root / '.git').mkdir()
        preferred = self.root / 'tmp'
        preferred.mkdir()
        with patch.object(winplat, 'IS_WINDOWS', False), patch.object(tempfile, 'tempdir', str(preferred)), \
                patch.object(tempfile, 'TemporaryDirectory', side_effect=PermissionError('denied')), \
                self.assertRaises(RuntimeError) as error:
            sth.test_temp_root()
        self.assertIn(f'{preferred}: inside a git work tree at {self.root}', str(error.exception))
        self.assertIn(f'{Path("/tmp").resolve()}: not writable: denied', str(error.exception))

    def test_duplicate_candidates_are_probed_once(self):
        with patch.object(winplat, 'IS_WINDOWS', False), patch.object(tempfile, 'tempdir', '/tmp'), \
                patch.object(tempfile, 'TemporaryDirectory', side_effect=OSError('denied')) as probe, \
                self.assertRaises(RuntimeError):
            sth.test_temp_root()
        probe.assert_called_once_with(dir=Path('/tmp').resolve())

    def test_windows_uses_existing_temp_root(self):
        with patch.object(winplat, 'IS_WINDOWS', True), patch.object(tempfile, 'tempdir', str(self.root)):
            self.assertEqual(sth.test_temp_root(), self.root)
            with patch.object(tempfile, 'TemporaryDirectory', side_effect=OSError('denied')) as probe, \
                    self.assertRaises(RuntimeError):
                sth.test_temp_root()
            probe.assert_called_once_with(dir=self.root)

    def test_test_parent_controls_workspace_lease(self):
        parent = sth.isolate_scratch(self)
        self.assertEqual(rc._workspace_lease_temp_roots(), (parent,))
        with rc.workspace_lease(self.root, self.root / 'run'):
            lock = rc.workspace_lease_path(self.root)
            self.assertEqual(lock.parent.parent, parent)
            self.assertTrue(lock.is_file())

    def test_production_lease_roots_are_unchanged(self):
        fixed = (Path('/tmp').resolve(), Path('/var/tmp').resolve())
        with patch.dict(os.environ), patch.object(tempfile, 'tempdir', str(self.root)):
            os.environ.pop(sth.ENV, None)
            with patch.object(winplat, 'IS_WINDOWS', True):
                self.assertEqual(rc._workspace_lease_temp_roots(), (self.root,))
            with patch.object(winplat, 'IS_WINDOWS', False):
                self.assertEqual(rc._workspace_lease_temp_roots(), (*fixed, self.root))
                os.environ[sth.ENV] = ''
                with patch.object(tempfile, 'tempdir', '/tmp'):
                    self.assertEqual(rc._workspace_lease_temp_roots(), fixed)

    def test_isolation_restores_environment_and_removes_tree(self):
        with patch.dict(os.environ, {sth.ENV: 'prior'}), patch.object(tempfile, 'tempdir', str(self.root)):
            parents = set()
            for _ in range(2):
                case = unittest.TestCase()
                try:
                    parent = sth.isolate_scratch(case)
                    sth.isolate_tempdir(case)
                    parents.add(parent)
                    self.assertEqual(Path(os.environ['TMPDIR']), parent)
                    self.assertEqual(Path(tempfile.gettempdir()), parent)
                    rc.detach_holder(self.root / 'run')
                finally:
                    case.doCleanups()
                self.assertEqual(os.environ[sth.ENV], 'prior')
                self.assertEqual(Path(tempfile.gettempdir()), self.root)
                self.assertEqual(list(self.root.iterdir()), [])
            self.assertEqual(len(parents), 2)

    def test_setup_failure_cleans_scratch_and_leases(self):
        workspace = self.root / 'workspace'
        workspace.mkdir()

        class InterruptedSetup(unittest.TestCase):
            def setUp(case):
                parent = sth.isolate_scratch(case)
                with rc.workspace_lease(workspace, workspace / 'run'):
                    (parent / 'readonly').touch(mode=0o400)
                    raise RuntimeError('interrupted')

            def runTest(case):
                case.fail('setup should have failed')

        with patch.object(tempfile, 'tempdir', str(self.root)):
            result = InterruptedSetup().run()
        self.assertEqual(len(result.errors), 1)
        self.assertIn('RuntimeError: interrupted', result.errors[0][1])
        self.assertEqual(list(self.root.iterdir()), [workspace])

    def test_nested_setup_failure_restores_environment_and_parent(self):
        """Git init fails in nested setup | restore the environment and remove both trees | test_nested_setup_failure_restores_environment_and_parent"""
        from paired_session import test_detach, test_field22

        cases = [
            test_detach.DetachTests('test_a_relative_run_dir_shares_the_record_and_lock'),
            test_field22.Field22Tests('test_lease_discovery_needs_a_live_active_run_and_a_genuine_lease_file'),
        ]
        with patch.object(tempfile, 'tempdir', str(self.root)):
            before = dict(os.environ)
            for case in cases:
                with self.subTest(case=case.id()), patch('subprocess.run', side_effect=OSError('git unavailable')) as git:
                    result = case.run()
                    self.assertEqual(git.call_args.args[0], ['git', 'init', '-q'])
                    self.assertEqual(len(result.errors), 1)
                    self.assertIn('OSError: git unavailable', result.errors[0][1])
                    self.assertEqual(dict(os.environ), before)
                    self.assertEqual(list(self.root.iterdir()), [])

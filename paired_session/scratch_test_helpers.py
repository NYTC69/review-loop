"""WI-HYG: keep the per-run scratch roots that tests create out of the real <temp>/review-loop-<user>/."""
import os
import shutil
import stat
import tempfile
import warnings
from pathlib import Path
from unittest.mock import patch

from paired_session import coordinator, winplat

ENV = 'PAIRED_SESSION_INTERNAL_TEST_SCRATCH_PARENT'


def test_temp_root() -> Path:
    """Prefer the sandbox temp directory, falling back to /tmp only on POSIX."""
    errors = []
    try:
        candidates = [winplat.temp_root() if winplat.IS_WINDOWS else Path(tempfile.gettempdir())]
    except OSError as exc:
        errors.append(f'{os.environ.get("TMPDIR") or "system temp directory"}: not writable: {exc}')
        candidates = []
    if not winplat.IS_WINDOWS:
        candidates.append(winplat.temp_root())
    seen = set()
    for root in candidates:
        try:
            root = root.resolve()
            if root in seen:
                continue
            seen.add(root)
            repo = coordinator.git_work_tree_root(root)
            if repo is not None:
                errors.append(f'{root}: inside a git work tree at {repo}')
                continue
            with tempfile.TemporaryDirectory(dir=root):
                pass
            return root
        except OSError as exc:
            errors.append(f'{root}: not writable: {exc}')
    raise RuntimeError('no usable test temp root: ' + '; '.join(errors))


def _remove(path):
    if not os.path.isdir(path):
        return
    os.chmod(path, stat.S_IRWXU)
    for folder, dirs, files in os.walk(path):   # a test may leave a scratch directory or file read-only (Windows: undeletable)
        for name in dirs + files:
            child = os.path.join(folder, name)
            if not os.path.islink(child):
                try:
                    os.chmod(child, stat.S_IRWXU)
                except OSError:
                    pass
    shutil.rmtree(path, ignore_errors=True)
    if os.path.exists(path):
        warnings.warn(f'WI-HYG: could not remove the test scratch parent {path}', RuntimeWarning)


def isolate_scratch(test):
    """Point new_scratch_root (in process and in the coordinators a test starts) at a private parent of this test,
    outside every git work tree, and remove it with the test."""
    root = test_temp_root()
    parent = Path(tempfile.mkdtemp(prefix='review-loop-test-scratch-', dir=root)).resolve()
    test.addCleanup(_remove, parent)
    # A rejected TMPDIR must not be used by incidental tempfile calls or child processes either.
    _set_tempdir(test, root, **{ENV: str(parent)})
    return parent


def isolate_tempdir(test):
    """Keep stop/detach records and protocol bundles under this test's private scratch parent.
    Children read TMPDIR, while this interpreter already cached its temp directory.
    """
    _set_tempdir(test, os.environ[ENV])


def _set_tempdir(test, root, **extra):
    for override in (patch.dict(os.environ, TMPDIR=str(root), **extra), patch.object(tempfile, 'tempdir', str(root))):
        override.start()
        test.addCleanup(override.stop)

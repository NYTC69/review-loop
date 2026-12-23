"""Plugin cache cleanup, and the marketplace source that keeps the cached copy small."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import clean_plugin_cache as cleaner  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setattr(cleaner, "process_references", lambda: "")
    (tmp_path / "projects").mkdir()
    cache = tmp_path / "config/plugins/cache/review-loop-marketplace/review-loop"
    for name in ("3.9.0", "3.26.0", "3.27.1", "3.27.4", "3.27.10", "3.27.4.tmp~0a1b2c3d", "notes"):
        (cache / name).mkdir(parents=True)
    (cache / "3.27.4.tmp~0a1b2c3d/.orphaned_at").write_text("1")
    install(tmp_path, cache / "3.27.10")
    return tmp_path


def install(home, path):
    (home / "config/plugins/installed_plugins.json").write_text(json.dumps(
        {"plugins": {"review-loop@review-loop-marketplace": [{"installPath": str(path)}]}}))


def cache_of(home):
    return home / "config/plugins/cache/review-loop-marketplace/review-loop"


def clean(home, *extra):
    code = cleaner.main(["--projects", str(home / "projects"), *extra])
    return code, sorted(p.name for p in cache_of(home).iterdir())


def add_run(home, status, version, parent="projects/repo"):
    run = home / parent / ".review-loop/runs/r1"
    run.mkdir(parents=True)
    (run / "state.json").write_text(json.dumps(
        {"status": status, "tool": f"{cache_of(home)}/{version}/paired_session/coordinator.py"}))


def test_keeps_three_newest_by_number_and_unknown_names(home):
    assert clean(home, "--apply") == (0, ["3.27.1", "3.27.10", "3.27.4", "notes"])


def test_dry_run_deletes_nothing(home):
    before = sorted(p.name for p in cache_of(home).iterdir())
    assert clean(home) == (0, before)


def test_keeps_an_older_installed_version(home):
    install(home, cache_of(home) / "3.9.0")
    assert "3.9.0" in clean(home, "--apply")[1]


@pytest.mark.parametrize("parent", ["projects/repo", "projects/client/repo", "projects/repo/.worktrees/lane"])
@pytest.mark.parametrize("status,kept", [("HOLD", True), ("ACTIVE", True), ("DONE", True),
                                         ("ACCEPTED", False), ("ABORTED", False), ("REPORTED", False), ("CLOSED", False)])
def test_unfinished_run_protects_its_version(home, parent, status, kept):
    add_run(home, status, "3.26.0", parent)
    assert ("3.26.0" in clean(home, "--apply")[1]) is kept


@pytest.mark.skipif(os.name == "nt", reason="HOME does not set the home folder on Windows")
@pytest.mark.parametrize("folder", ["home/.local/state/review-loop/runs/r1", "home/paired-runs/repo/runs/WI-1"])
def test_runs_outside_the_repositories_protect_their_version(home, folder):
    (home / folder).mkdir(parents=True)
    (home / folder / "state.json").write_text(json.dumps({"status": "HOLD", "tool": f"{cache_of(home)}/3.26.0/x"}))
    assert "3.26.0" in clean(home, "--apply")[1]


def test_process_started_by_relative_path_protects_its_version(home, monkeypatch):
    monkeypatch.setattr(cleaner, "process_references", lambda: "python3 3.26.0/bin/paired-session resume\n")
    names = clean(home, "--apply")[1]
    assert "3.26.0" in names and "3.9.0" not in names


def test_reference_matches_the_whole_version(home):
    (cache_of(home) / "3.2.0").mkdir()
    add_run(home, "HOLD", "3.2.01")
    assert "3.2.0" not in clean(home, "--apply")[1]


def test_running_process_protects_its_version(home, monkeypatch):
    monkeypatch.setattr(cleaner, "process_references", lambda: f"python3 {cache_of(home)}/3.9.0/bin/paired-session run")
    assert "3.9.0" in clean(home, "--apply")[1]


def test_process_started_during_the_cleanup_protects_its_version(home, monkeypatch):
    answers = iter(["", f"n{cache_of(home)}/3.26.0"])
    monkeypatch.setattr(cleaner, "process_references", lambda: next(answers, ""))
    assert "3.26.0" in clean(home, "--apply")[1]


@pytest.mark.skipif(sys.platform != "darwin", reason="uses the real ps and lsof")
def test_working_directory_of_a_real_process_is_seen(tmp_path):
    child = subprocess.Popen(["sleep", "30"], cwd=tmp_path)
    try:
        assert str(tmp_path.resolve()) in cleaner.process_references()
    finally:
        child.kill()
        child.wait()


def test_live_session_lock_protects_its_version(home):
    finished = subprocess.Popen([sys.executable, "-c", ""])
    finished.wait()
    for version, pid in (("3.9.0", os.getpid()), ("3.26.0", finished.pid)):
        (cache_of(home) / version / ".in_use").mkdir()
        (cache_of(home) / version / ".in_use" / str(pid)).write_text("{}")
    names = clean(home, "--apply")[1]
    assert "3.9.0" in names and "3.26.0" not in names


def test_unmarked_recent_leftover_may_be_a_copy_in_progress(home):
    fresh, stale = (cache_of(home) / f"3.27.10.tmp~{tag}" for tag in ("aaaaaaaa", "bbbbbbbb"))
    fresh.mkdir()
    stale.mkdir()
    os.utime(stale, (1, 1))
    names = clean(home, "--apply")[1]
    assert fresh.name in names and stale.name not in names


def test_unreadable_install_record_deletes_nothing(home):
    (home / "config/plugins/installed_plugins.json").write_text("{")
    before = sorted(p.name for p in cache_of(home).iterdir())
    assert clean(home, "--apply") == (1, before)


def test_symlinked_version_is_left_alone(home):
    target = home / "checkout"
    target.mkdir()
    (cache_of(home) / "3.1.0").symlink_to(target)
    assert "3.1.0" in clean(home, "--apply")[1] and target.is_dir()


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell hook")
@pytest.mark.parametrize("ref,oid,runs", [("refs/tags/v9.9.9", "a1", True), ("refs/tags/v9.9.9", "0" * 40, False),
                                          ("refs/heads/main", "a1", False)])
def test_pre_push_hook_runs_only_for_a_release_tag_and_never_blocks(tmp_path, ref, oid, runs):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/clean_plugin_cache.py").write_text("import sys; print(sys.argv[1:]); sys.exit(1)")
    result = subprocess.run(["sh", str(ROOT / "scripts/hooks/pre-push"), "origin", "url"], cwd=tmp_path, text=True,
                            capture_output=True, input=f"refs/heads/main 1 refs/heads/x 0\n{ref} {oid} {ref} 0\n")
    assert result.returncode == 0
    assert ("--apply" in result.stdout) is runs


def test_marketplace_source_is_a_git_clone_not_the_working_directory():
    # A relative source copies the whole checkout, gitignored run data included (13 GB per version before v3.27.6).
    entry = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())["plugins"][0]
    assert entry["source"] == {"source": "url", "url": "https://github.com/NYTC69/review-loop.git"}

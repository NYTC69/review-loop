"""WI-SPEED: the batched ignore_coverage() returns exactly what the v3.18.4 per-sample logic returned, in few git calls."""
from __future__ import annotations

import os
import subprocess

import pytest

from scripts import delivery_scope as ds
from scripts import security_preflight as sp


GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], env={**os.environ, **GIT_ENV}, stderr=subprocess.STDOUT)


# ---- v3.18.4 reference: a verbatim copy of the per-sample logic this WI replaced ------------------------------------

def _old_ignored_by_repo_gitignore(repo, sample, owned_gitignores=frozenset()):
    output = ds.git(repo, "check-ignore", "--verbose", "--no-index", "--", sample, codes=(0, 1))
    if not output:
        return False
    line = output.decode("utf-8", "surrogateescape").splitlines()[0]
    decision, separator, _matched_path = line.partition("\t")
    fields = decision.rsplit(":", 2)
    if not separator or len(fields) != 3:
        return False
    if fields[2].strip().startswith("!"):
        return False
    source = fields[0]
    if not os.path.isabs(source):
        source = os.path.join(repo, source)
    source = os.path.realpath(source)
    if os.path.basename(source) != ".gitignore":
        return False
    try:
        if os.path.commonpath((repo, source)) != repo:
            return False
        relative = os.path.relpath(source, repo)
        if relative.replace(os.sep, "/") in owned_gitignores:
            return True
        tracked = ds.git(repo, "ls-files", "--error-unmatch", "--", relative, codes=(0, 1))
        worktree_matches_head = sp._git_diff_clean(repo, "diff", "HEAD", "--", relative)
        index_matches_head = sp._git_diff_clean(repo, "diff", "--cached", "HEAD", "--", relative)
        return bool(tracked) and worktree_matches_head and index_matches_head
    except ValueError:
        return False


def _old_ignore_coverage(repo, owned_gitignores=frozenset()):
    rows = []
    for category, (positive, exceptions) in sp.IGNORE_CASES.items():
        uncovered = [s for s in positive if not _old_ignored_by_repo_gitignore(repo, s, owned_gitignores)]
        incorrectly_ignored = [s for s in exceptions if _old_ignored_by_repo_gitignore(repo, s, owned_gitignores)]
        rows.append({"category": category, "covered": not uncovered and not incorrectly_ignored,
                     "uncovered_samples": uncovered, "incorrectly_ignored_examples": incorrectly_ignored})
    return rows


# ---- fixture ---------------------------------------------------------------------------------------------------------

GITIGNORES = 5   # root, keys/, certs/, static/, config/ (the most .gitignore sources a sample can match here)


@pytest.fixture
def mixed_repo(tmp_path):
    """Every way a sample can resolve: a tracked clean root .gitignore (plain, negated, directory and a ':' pattern), a
    tracked nested one, a tracked but dirty nested one, a nested negation over a root rule, an untracked nested one,
    info/exclude, tracked-ignored and untracked-ignored files on disk, and samples nothing matches."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / ".gitignore").write_text(".env\n.env.*\n!.env.example\n*.pem\nid_*\n!id_ecdsa\n.aws/\nlogs/\n"
                                     ".terraform/\n*.map\nsecrets.production.js[[:alpha:]]n\n*.tfvars\n*.tfvars.*\n")
    for sub, text in (("keys", "*.key\n*.p12\n!app.pfx\n"), ("certs", "*.crt\n*.cert\n"), ("static", "!app.js.map\n"),
                      ("config", "secrets.yaml\n")):
        (root / sub).mkdir()
        (root / sub / ".gitignore").write_text(text)
    (root / "app.py").write_text("print('ok')\n")
    (root / "keys" / "app.key").write_text("tracked although ignored\n")
    git(root, "add", ".gitignore", "keys/.gitignore", "certs/.gitignore", "static/.gitignore", "app.py")
    git(root, "add", "-f", "keys/app.key")                                       # tracked-ignored
    git(root, "commit", "-qm", "base")
    (root / "certs" / ".gitignore").write_text("*.crt\n*.cert\n*.cer\n")         # tracked but dirty
    (root / ".git" / "info").mkdir(exist_ok=True)
    (root / ".git" / "info" / "exclude").write_text("*.db\n*.sqlite\n")          # not a repo .gitignore
    (root / ".env").write_text("A=1\n")                                          # untracked-ignored on disk
    (root / "logs").mkdir()
    (root / "logs" / "app.log").write_text("x\n")
    return root


@pytest.mark.parametrize("owned", [frozenset(), frozenset({"config/.gitignore"}), frozenset({"certs/.gitignore"})])
def test_batched_ignore_coverage_equals_the_per_sample_logic(mixed_repo, owned):
    repo = os.path.realpath(mixed_repo)
    assert sp.ignore_coverage(repo, owned) == _old_ignore_coverage(repo, owned)


def test_the_fixture_exercises_every_branch(mixed_repo):
    """Guards the equivalence test itself: covered, uncovered and incorrectly-ignored outcomes all occur."""
    rows = {row["category"]: row for row in _old_ignore_coverage(os.path.realpath(mixed_repo))}
    assert rows["ssh-private-keys"]["uncovered_samples"] == ["id_ecdsa"]               # root negation
    assert rows["environment-and-config"]["uncovered_samples"] == ["apps/service.env"]   # no rule matches
    assert "keys/app.key" not in rows["keys-and-certificates"]["uncovered_samples"]   # nested, tracked, clean
    assert "keys/app.pfx" in rows["keys-and-certificates"]["uncovered_samples"]       # nested negation
    assert "certs/app.crt" in rows["keys-and-certificates"]["uncovered_samples"]      # dirty nested .gitignore
    assert "static/app.js.map" in rows["source-maps"]["uncovered_samples"]            # nested negation over root rule
    assert rows["database-and-dumps"]["uncovered_samples"] == ["data.sqlite", "data.db", "backup.dump", "db.sql.gz"]
    assert rows["logs"]["covered"]                                                     # directory pattern, file on disk
    assert "secrets.production.json" in rows["generic-secrets"]["uncovered_samples"]  # a ':' pattern stays uncredited
    assert rows["terraform"]["incorrectly_ignored_examples"] == ["prod.tfvars.example"]


def test_batched_ignore_coverage_runs_a_small_constant_number_of_git_calls(mixed_repo, monkeypatch):
    repo = os.path.realpath(mixed_repo)
    calls = []
    real_run = subprocess.run

    def counting_run(command, *args, **kwargs):
        calls.append(command)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counting_run)
    _old_ignore_coverage(repo)
    old_calls, calls[:] = len(calls), []
    sp.ignore_coverage(repo)
    assert sum(1 for c in calls if "check-ignore" in c) == 1
    assert len(calls) <= 1 + 3 * GITIGNORES < old_calls


def test_a_unicode_line_separator_in_a_pattern_keeps_the_per_sample_result(tmp_path):
    """Sol R1: git frames check-ignore records with "\\n" only; a literal U+2028 in a pattern must not split a record."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / ".gitignore").write_text(".en[v ]\n*.pem\n", encoding="utf-8")
    git(root, "add", ".gitignore")
    git(root, "commit", "-qm", "base")
    repo = os.path.realpath(root)
    assert sp.ignore_coverage(repo) == _old_ignore_coverage(repo)


def test_samples_that_cannot_be_framed_losslessly_use_the_per_sample_call(mixed_repo, monkeypatch):
    repo = os.path.realpath(mixed_repo)
    samples = ['"quoted', "new\nline", ".env"]
    calls = []
    monkeypatch.setattr(sp, "_check_ignore_one", lambda repo, sample: calls.append(sample) or "")
    assert sp._check_ignore_lines(repo, samples) == ["", "", ""]
    assert calls == samples

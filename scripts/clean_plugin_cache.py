#!/usr/bin/env python3
"""Prune old review-loop copies from the Claude Code plugin cache.

Keeps the newest KEEP versions, every installed version, and every version that a live process, a live Claude Code
session (`.in_use/<pid>`) or an unfinished paired-session run still refers to. Removes the other version directories
and the `<version>.tmp~<hex>` leftovers of interrupted copies. Prints the plan; deletes only with --apply.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

PLUGIN = "review-loop"
MARKETPLACE = "review-loop-marketplace"
KEEP = 3
COPY_GRACE_SECONDS = 3600  # an unmarked .tmp~ younger than this may be a copy in progress
FINISHED = {"ACCEPTED", "ABORTED", "REPORTED", "CLOSED"}
VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
CACHED_NAME = re.compile(re.escape(f"{MARKETPLACE}/{PLUGIN}/") + r"([\w.~-]+)")
LEFTOVER = re.compile(r"\d+\.\d+\.\d+\.tmp~[0-9a-f]+")


def plugins_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "plugins"


def default_projects_dir() -> Path:
    """The directory that holds the repositories: the parent of the main checkout, also from a linked worktree."""
    here = Path(__file__).resolve().parent
    common = subprocess.run(["git", "-C", str(here), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True, check=True).stdout.strip()
    return Path(common).parent.parent


def installed_versions(plugins: Path) -> set[str]:
    record = plugins / "installed_plugins.json"
    entries = json.loads(record.read_text())["plugins"].get(f"{PLUGIN}@{MARKETPLACE}", [])
    return {Path(entry["installPath"]).name for entry in entries}


def process_references() -> str:
    """Command lines plus working directories, so a program started with a relative path is seen too."""
    commands = subprocess.run(["ps", "axww", "-o", "command="], capture_output=True, text=True, check=True).stdout
    # lsof exits 1 when it cannot inspect some process; its output is still usable.
    folders = subprocess.run(["lsof", "-w", "-a", "-d", "cwd", "-Fn"], capture_output=True, text=True).stdout
    return commands + folders


def unfinished_runs(projects: Path) -> list[tuple[Path, set[str]]]:
    """Run folders with the cached versions they mention: runs in the repositories, in the coordinator's fallback
    folder and in ~/paired-runs (`--run-dir` runs)."""
    state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    places = [(projects, f"{folder}/.review-loop/runs/*/state.json") for folder in ("*", "*/*", "*/.worktrees/*")]
    places += [(state_home / "review-loop/runs", "**/state.json")]
    places += [(Path.home() / "paired-runs", f"{folder}/state.json") for folder in ("*", "*/*", "*/*/*")]
    found = []
    for root, pattern in places:
        for path in root.glob(pattern):
            text = path.read_text(errors="replace")
            versions = set(CACHED_NAME.findall(text))
            if not versions:
                continue
            try:
                status = json.loads(text).get("status")
            except ValueError:
                status = None  # unreadable state: treat the run as unfinished
            if status not in FINISHED:
                found.append((path.parent, versions))
    return found


def live_session(directory: Path) -> bool:
    locks = directory / ".in_use"
    for lock in locks.iterdir() if locks.is_dir() else ():
        if not lock.name.isdigit():
            continue
        try:
            os.kill(int(lock.name), 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            pass
        return True
    return False


def reference(name: str) -> re.Pattern[str]:
    # The lookahead keeps 3.27.1 from matching 3.27.10 or 3.27.1.tmp~x.
    # The second form is a coordinator started by relative path from the folder above the version.
    exact = re.escape(name)
    return re.compile(re.escape(f"{MARKETPLACE}/{PLUGIN}/") + exact + r"(?![\w.~-])"
                      + rf"|(?<![\w.~/-])(?:\./)?{exact}/(?:bin|paired_session)/")


def in_use_now(path: Path) -> bool:
    return bool(live_session(path) or reference(path.name).search(process_references()))


def plan(cache: Path, installed: set[str], commands: str, runs: list[tuple[Path, set[str]]],
         keep: int, now: float) -> list[tuple[Path, str | None]]:
    """Every recognised directory with the reason to keep it, or None when it can go."""
    entries = [p for p in sorted(cache.iterdir()) if p.is_dir() and not p.is_symlink()]
    versions = sorted((p for p in entries if VERSION.fullmatch(p.name)),
                      key=lambda p: tuple(map(int, p.name.split("."))), reverse=True)
    newest = {p.name for p in versions[:keep]}
    rows = []
    for path in versions + [p for p in entries if LEFTOVER.fullmatch(p.name)]:
        run = next((folder for folder, versions in runs if path.name in versions), None)
        reason = None
        if path.name in installed:
            reason = "installed"
        elif path.name in newest:
            reason = f"one of the newest {keep}"
        elif reference(path.name).search(commands):
            reason = "used by a running process"
        elif live_session(path):
            reason = "in use by a live session"
        elif run:
            reason = f"unfinished run {run}"
        elif (LEFTOVER.fullmatch(path.name) and not (path / ".orphaned_at").exists()
              and now - path.stat().st_mtime < COPY_GRACE_SECONDS):
            reason = "copy may be in progress"
        rows.append((path, reason))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="delete; without it only print the plan")
    parser.add_argument("--keep", type=int, default=KEEP, help="newest versions to keep (default %(default)s)")
    parser.add_argument("--projects", type=Path, help="directory holding the repositories whose runs are checked")
    args = parser.parse_args(argv)
    if args.keep < 1:
        parser.error("--keep must be at least 1")
    plugins = plugins_dir()
    cache = plugins / "cache" / MARKETPLACE / PLUGIN
    if not cache.is_dir():
        print(f"no plugin cache at {cache}")
        return 0
    try:
        rows = plan(cache, installed_versions(plugins), process_references(),
                    unfinished_runs(args.projects or default_projects_dir()), args.keep, time.time())
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(f"cannot tell which copies are in use, nothing deleted: {error}", file=sys.stderr)
        return 1
    failed = False
    for path, reason in rows:
        if args.apply and not reason and in_use_now(path):  # deleting the earlier ones took time
            reason = "in use since the plan was made"
        if reason:
            print(f"keep    {path.name}  ({reason})")
        elif not args.apply:
            print(f"remove  {path.name}  (dry run)")
        else:
            try:
                shutil.rmtree(path)
                print(f"removed {path.name}")
            except OSError as error:
                failed = True
                print(f"FAILED  {path.name}: {error}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

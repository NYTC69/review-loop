#!/usr/bin/env python3
"""Stdlib-only paired PLAN/EXEC coordinator for one real work item.

The coordinator owns transport, snapshots, limits, and evidence.  Models never
write transport files.  Persistent author/reviewer threads span both phases;
shadow and adversarial reviewers are always fresh.
"""
from __future__ import annotations

import argparse
import calendar
from collections import Counter
import copy
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import tarfile
import threading
import time
import traceback
import uuid
from typing import Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
try:
    from paired_session import budget_policy
    from paired_session import candidate_tree
    from paired_session import codex_capability_guard
    from paired_session import docs_policy
    from paired_session import gate_queue
    from paired_session import known_failures
    from paired_session import ignored_config
    from paired_session import keylog
    from paired_session import readonly_guard
    from paired_session import lifecycle_spine
    from paired_session import operator_decisions
    from paired_session import operator_verification as opv
    from paired_session import leak_scan
    from paired_session import sensitive_policy
    from paired_session import worktree_lifecycle
    from paired_session import replan
    from paired_session import review_report
    from paired_session import scenario_matrix
    from paired_session import timeout_scale
    from paired_session import winplat
    from paired_session.program_binding import snapshot as program_snapshot, safe_path, program_argv
except ModuleNotFoundError:
    import budget_policy
    import candidate_tree
    import codex_capability_guard
    import docs_policy
    import gate_queue
    import known_failures
    import ignored_config
    import keylog
    import readonly_guard
    import lifecycle_spine
    import operator_decisions
    import operator_verification as opv
    import leak_scan
    import sensitive_policy
    import worktree_lifecycle
    import replan
    import review_report
    import scenario_matrix
    import timeout_scale
    import winplat
    from program_binding import snapshot as program_snapshot, safe_path, program_argv
if not winplat.IS_WINDOWS:   # WI-WIN: only POSIX detach uses fcntl directly
    import fcntl

HERE = Path(__file__).resolve().parent
DEFAULT_GATE_PROMPT = HERE.parent / 'scripts' / 'adversarial_gate_fallback_prompt.txt'
RUBRIC = ('Trigger', 'Reachability', 'Impact', 'Likelihood', 'Fix cost', 'Cheaper response')
# FIELD-5 (owner 2026-10-03/10-04): the finding's owner labels its class explicitly; the coordinator never infers it from text.
CLASS_LABEL_RE = re.compile(r'\s*\[class:\s*([a-z0-9]+(?:-[a-z0-9]+)*)\s*\]')
TEST_CASE_RE = re.compile(r'^[ \t]*(?:async[ \t]+)?def[ \t]+test\w*[ \t]*\(|^[ \t]*func[ \t]+Test\w*[ \t]*\(|#\[test\]|'
                          r'\b(?:it|test)[ \t]*\([ \t]*[\'"`]', re.M)   # D09 F1: test cases by a plain pattern
STRUCTURAL_BLOCK_STREAK = 3
CLASS_LABEL_GUIDANCE = ('Start the {field} of every blocking finding with a defect-class label "[class: <kebab-case-name>]" naming the '
                        'kind of defect, such as missing-input-validation or path-traversal.')
CLASS_LABEL_REUSE = ' Reuse the exact label of an earlier finding of the same class of defect.'
PROBE_SURFACE_VERSION = 9   # frozen legacy value: reviewer/gate flags carry it into the role dispatch manifest of saved runs
CLAUDE_CHILD_ENV = {'DISABLE_AUTOUPDATER': '1', 'FORCE_AUTOUPDATE_PLUGINS': None}   # RF-4: set by cli_env; bound into the Claude flags digests
CODEX_PLUGINS_OFF = ('-c', 'features.plugins=false')   # CG-1: on every Codex dispatch (author, reviewer, gate, probe); bundles are inert (.compass/results/2026-10-01_cg-codex-plugin-evidence.md)
# W10, Windows only, every Codex role: Yuan's acceptance run (2026-10-27, codex-cli 0.164.0) showed no [windows] table → every shell
# command "blocked by policy", sandbox="unelevated" → "cannot enforce split writable root sets"; "elevated" runs the profile
CODEX_WINDOWS_SANDBOX = ('-c', 'windows.sandbox="elevated"')
# D-LG1 review-only entry (docs/review-only-entry.md); the owner's provisional choices, one place each:
REVIEW_ONLY_DEFAULT_BASE = 'HEAD'            # Q2: the uncommitted work, as legacy --review-only
REVIEW_ONLY_BASE_MUST_BE_ANCESTOR = True     # Q5: refuse a base that is not an ancestor of HEAD
REVIEW_ONLY_EXISTING_CHANGE_ROUNDS = 1       # Q9: the pre-existing change is EXEC round 1 (the author's round is skipped)
REVIEW_ONLY_LIFECYCLE_READY = True           # LG1-c: the delivery baseline is the base tree, so lifecycle on is supported
REVIEW_ONLY_DOCS_PRE_OWNED = True            # Q8: docs files the change already edits are DOCS's to extend and review, not a HOLD
CODEX_DEFAULT_MODEL = 'gpt-6.1-sol'   # ADR-12 (owner 2026-10-04); runs keep the models frozen in their state
CODEX_DEFAULT_MODEL_MIN_CLI = (0, 159, 2)
OPERATOR_ONLY_DESTS = frozenset({'accept_unverified_codex_cli', 'accept_unverified_claude_author', 'accept_probe_skip', 'reason'})  # command line only, plus any accept_*
UTC_FORMAT = '%Y-%m-%dT%H:%M:%SZ'
def probe_cache_root() -> Path: return Path.home() / '.cache' / 'review-loop' / 'probe-pass'   # frozen legacy path: the Claude author settings still deny it, so a v3.6.0 manifest stays byte-identical (at call time: tests set HOME)
def claude_cli_version(binary: str) -> str:
    try: return subprocess.run([*program_argv(binary), '--version'], text=True, encoding='utf-8', capture_output=True, timeout=10 * timeout_scale.env_factor(), stdin=subprocess.DEVNULL, env=cli_env()).stdout.strip() or 'UNAVAILABLE'   # G-b: the Claude child env
    except (OSError, subprocess.SubprocessError): return 'UNAVAILABLE'

def cli_release_version(value: str):
    """The stable release formats printed by Claude and Codex (no prereleases)."""
    match = re.fullmatch(r'(?:codex-cli )?(\d+)\.(\d+)\.(\d+)(?: \(Claude Code\))?', value.strip())
    return tuple(map(int, match.groups())) if match else None

def normal_cli_updates(old: dict, new: dict) -> Optional[list]:
    """CLI-UPD: recognize release updates within the already bound installation."""
    changed = {key for key in set(old) | set(new) if old.get(key) != new.get(key)}
    if not changed or changed - {'claude_bin', 'codex_bin', 'gemini_bin'}: return None   # gemini_bin as codex_bin: an in-place update
    updates = []
    for key in sorted(changed):
        before, after = old.get(key, {}), new.get(key, {})
        old_path, new_path = Path(before.get('path', '')), Path(after.get('path', ''))
        old_version = None
        same_path_claude = (winplat.IS_WINDOWS and key == 'claude_bin' and old_path == new_path
                            and new_path.name.lower() == 'claude.exe' and not before.get('node') and not after.get('node'))
        if same_path_claude:
            # A native installer may replace a plain copy/hardlink in .local/bin.
            old_version = cli_release_version(before.get('version', ''))
        elif key == 'claude_bin':
            # Native Claude releases are siblings under one versions directory.
            if old_path.parent.name != 'versions' or old_path.parent != new_path.parent: return None
            old_version = cli_release_version(old_path.stem if winplat.IS_WINDOWS and old_path.suffix.lower() == '.exe' else old_path.name)
            path_version = cli_release_version(new_path.stem if winplat.IS_WINDOWS and new_path.suffix.lower() == '.exe' else new_path.name)
            if old_version is None or path_version is None or path_version <= old_version: return None
        elif old_path != new_path:
            return None
        if winplat.IS_WINDOWS and before.get('node') != after.get('node'): return None
        new_version = cli_release_version(claude_cli_version(after if winplat.IS_WINDOWS else str(new_path)))
        if new_version is None or (old_version is not None and (new_version <= old_version or
                (not same_path_claude and new_version != path_version))):
            return None
        # Codex's in-place updater removes the old executable; its old version
        # cannot be recovered from the frozen path/hash alone.
        updates.append({'program': key, 'old': dict(before), 'new': dict(after),
                        'old_version': '.'.join(map(str, old_version)) if old_version else None,
                        'new_version': '.'.join(map(str, new_version))})
    return updates
PLAN_STOP_REASON = 'PLAN complete, stopped by --stop-after-plan. Resume enters EXEC.'
DEFAULT_EXEC_TURN_TIMEOUT_SECONDS = 7200
DEFAULT_SAFETY_MODE = 'efficient'   # v3.7.0: the only mode (docs/efficient-mode.md); a saved or requested 'strict' is noted and ignored
STRICT_REMOVED_NOTE = 'NOTE: strict mode was removed in v3.7.0; the run uses the default mode'
FINISH_OPERATOR_TEST_RULE = ('If the configured test fails in your sandbox only for an environment reason (for example a database or '
                             'service that cannot start there) and a record above passed it on this exact tree, that record settles '
                             'the test: do not HOLD for that failure, and name the record in your answer. Any other failure still counts.')
EXEC_AUTHOR_OPERATOR_TEST_RULE = ('If a delivered finding is only that the configured test fails in the sandbox for an environment '
                                  'reason (for example a database or service that cannot start there) and a record above passed '
                                  'it on this exact tree, that record settles it: do not change files or HOLD for it; return READY '
                                  'and name the record in body. Fix every other delivered finding as usual.')   # v3.8.3
MISSING_HOST_TEST_RULE = 'Missing host verification is never a finding.'
PLAN_TEST_RULE = 'The configured test runs in EXEC; do not run it in PLAN.'
PLAN_MATRIX_RULE = ('Check the proposed scenario matrix against the checklist below. A missing blocking-class scenario '
                    'or a silently skipped dimension is a blocking PLAN finding on plan.md. Check that any Trivial claim '
                    'matches the work item and that every required row names a test.')
SPECIALIST_OPERATOR_TEST_RULE = ('If the configured test fails in your sandbox only for an environment reason (for example a '
                                 'database or service that cannot start there) and a record above passed it on this exact tree, '
                                 'that record settles the test: do not report that failure as a finding. Any other failure '
                                 'still counts.')   # v3.8.4
# H8/H9: how a delivery run treats the configured test (`host_tests`), and the one paragraph every role prompt gets for it
HOST_TEST_MODES = ('auto', 'only', 'off')
HOST_TEST_PROMPT_END = ('Do not HOLD, report a finding or retry for that reason; an author or finisher completes the change and '
                        'answers READY. Your other checks are still required.')
HOST_TEST_PROMPTS = {
    'auto': '\n\nThe coordinator runs the configured test command itself on the host. If your sandbox cannot run it: ' + HOST_TEST_PROMPT_END,
    'only': ('\n\nDo not run the configured test command: your sandbox cannot run it, and the coordinator runs it itself on the '
             'host. ' + HOST_TEST_PROMPT_END),
}
HOST_TEST_POLL_SECONDS = 2.0
HOST_TEST_TREE_CHANGED = ('the workspace changed while the host test run was waiting or running; no result is recorded and the '
                          'current tree is reviewed first')
POLISH_WITHDRAW_HOLDS = ('POLISH-Q blockers remain after the fix', 'POLISH-Q fix left the tree unchanged',
                         'POLISH-Q specialist budget exhausted')   # v3.8.4: holds where the operator may withdraw specialist rows
PROBE_REMOVED = 'permission-probe was removed in v3.7.0; runs do not need it (use resume to continue a held run)'
CODEX_CLI_WAIVER_NOTE = 'NOTE: --accept-unverified-codex-cli was removed in v3.7.0 and is ignored'
KNOWN_FAILURES_RULE = ('The work item declares known inherited failures (`known-failure:` lines): {ids}. A run of the '
                       'configured test command whose only failing tests are among them counts as passing evidence; list '
                       'it in self_run_evidence. Do not report a declared failure as a finding unless this change makes it '
                       'fail for a different reason than on the base. Any other failing test is a finding.')   # WI-KIF
REVIEWER_BLOCK_CHANGED_ON = ('work-item reviewer allowlist changed; restore the reviewer-commands block of the work item and resume, '
                             'or abort and start a new run')


def note_strict_removed(args, *modes) -> None:
    """v3.7.0: --strict, a profile's safety_mode "strict" or a run saved strict prints one NOTE per command and changes nothing.
    status and --intent-only keep stdout machine-readable, so the NOTE goes to stderr there."""
    if 'strict' not in modes or getattr(args, '_strict_noted', False): return
    args._strict_noted = True
    print(STRICT_REMOVED_NOTE, file=sys.stderr if getattr(args, 'action', None) == 'status' or getattr(args, 'intent_only', False) else sys.stdout)
MAX_EXEC_TURN_TIMEOUT_SECONDS = 14400
DEFAULT_TIMEOUT_SECONDS = 2700
DEFAULT_MAX_RATE_LIMIT_WAIT = 21600
RATE_LIMIT_MIN_RESET_WAIT = 30
RATE_LIMIT_BACKOFF = (30, 60, 120, 240)
RATE_LIMIT_WAIT_ERROR = '--max-rate-limit-wait must be a nonnegative integer in seconds'
LONG_COMMAND_TIMEOUT_MS = 3600000
MAX_TIMEOUT_SECONDS = 86400   # timeoutcap: one day per non-EXEC turn or coordinator test run (an existing run starts with --timeout 20000)
MAX_RESUME_TIMEOUT_SECONDS = MAX_TIMEOUT_SECONDS
TIMEOUT_RANGE_ERROR = f'--timeout must be between 1 and {MAX_TIMEOUT_SECONDS} seconds'


def resolve_exec_turn_timeout(value, general_timeout):
    timeout = value if value is not None else min(max(DEFAULT_EXEC_TURN_TIMEOUT_SECONDS, general_timeout), MAX_EXEC_TURN_TIMEOUT_SECONDS)
    if not 1 <= timeout <= MAX_EXEC_TURN_TIMEOUT_SECONDS: raise ValueError(f'--exec-turn-timeout must be between 1 and {MAX_EXEC_TURN_TIMEOUT_SECONDS} seconds')
    return timeout


def resolve_max_rate_limit_wait(value):
    if type(value) is not int or value < 0:
        raise ValueError(RATE_LIMIT_WAIT_ERROR)
    return value
DEFAULT_MAX_REJECTIONS = 2
# WI-GATE1 S4 (research-rc R1-R6, owner-approved 2026-11-19): the EXEC round rules; each HOLD names its rule (a NOTE line).
POST_GATE_FIX_ROUNDS = 2   # R2: after a gate FAIL, one automatic fix round and at most one more
EXEC_HARD_ROUND_CAP = 5    # R3: the runaway guard over pre- and post-gate rounds
GATE_SPLIT_REASON = ('gate FAIL items still open after the post-gate fix rounds; split the open gate items into a new work '
                     'item')   # R2
HARD_CAP_REASON = 'EXEC round hard cap reached'   # R3
MAX_AUTO_EXEC_ROUNDS = DEFAULT_AUTO_EXEC_ROUNDS = 2   # owner 2026-12-25: rounds the coordinator adds by itself
REVIEW_WORDS_RE = re.compile(r'\b(?:re-?review\w*|review(?:s|ed|er|ers|ing)?|findings?|verdicts?|shadow|gate|approv\w*|dispositions?)\b', re.I)
STILL_OPEN_REASON = 'the same blocking finding stayed open in two consecutive reviews'   # R4b (+ the ids)
NEW_BLOCKERS_REASON = ('two consecutive reviews after an approval each brought new blocking findings; split them into a new '
                       'work item')   # R4c (+ the ids)
STOP_RULE_REASONS = (STILL_OPEN_REASON, NEW_BLOCKERS_REASON)
ROUND_LIMIT_REASONS = ('PLAN round limit reached', 'EXEC round limit reached', 'EXEC round limit reached after adversarial gate',
                       'EXEC round limit reached after a FINISH write', 'EXEC round limit reached after a DOCS write',
                       'EXEC round limit reached after a SECURITY-stage change',   # saved by v3.8.x: stage writes no longer count
                       GATE_SPLIT_REASON, HARD_CAP_REASON)
REVIEW_LIMIT_REASONS = ROUND_LIMIT_REASONS[:3] + (GATE_SPLIT_REASON, HARD_CAP_REASON)   # held at a review: an extension goes to the author
TEST_WAIVER_OPTION = ('; or, to continue without this evidence on this tree only, waive it with withdraw-findings --reason TEXT '
                      '(add --finding ID when a test-failure row is open)')
TEST_EVIDENCE_GUIDANCE = ('. If the sandbox cannot run it, run the configured test command on the host, record it with '
                          'attach-verification, then resume' + TEST_WAIVER_OPTION)   # S3 R2 F8: the same recovery as TEST_EVIDENCE_HOLD
TEST_WAIVER_NOTICE = ('Operator test waiver {id}, for this exact tree only: the operator decided to continue without passing evidence for '
                      'the configured test command, so the configured test is unverified on this tree. A failure caused only by '
                      'your sandbox is not a finding, not an unmet criterion and not a reason to HOLD; missing passing evidence '
                      'for tests run by that command, scenario matrix rows included, is covered too. A failure that shows a '
                      'defect in the change still counts. Never state that the configured test passed.')
REPORT_TEST_EVIDENCE_GUIDANCE = 'In report mode, the role must run the configured test itself.'
TEST_EVIDENCE_HOLD = ('EXEC APPROVE needs test evidence the role sandbox could not produce (round rule R5: no round is used): '
                      'run the configured test command on the host, record it with attach-verification, then resume (the '
                      'reviewer reviews the same tree again); if the failure is real, fix it in the workspace and resume'
                      + TEST_WAIVER_OPTION)
NO_LEDGER_ROW = 'configured-test waiver, no ledger row'
DOCS_TEST_SHORTFALL = 'DOCS reviewer did not observe a successful run of the configured test command'
# The HOLD reasons that lack passing test evidence, by stable prefix (a run saved by an earlier release matches too).
TEST_EVIDENCE_STOPS = (TEST_EVIDENCE_HOLD.split(': run the configured', 1)[0], DOCS_TEST_SHORTFALL, *(
    f'{role} EXEC approval lacks an observed successful configured test command' for role in ('reviewer', 'shadow', 'gate')))
STALE_WAIVER_HOLD = ('stale EXEC approval: the workspace changed after an approval that relied on a test waiver, so the gate was not '
                     'dispatched; resume reviews the current tree')


ROUND_RULE_TEXT = {'PLAN': 'the PLAN round cap', 'R1': 'the EXEC review rounds before the gate are used up',
                   'R2': 'the post-gate fix rounds are used up', 'R3': 'the hard cap on EXEC rounds in total',
                   'R4b': 'a blocking finding stayed open in two consecutive reviews; ask the owner',
                   'R4c': 'new blocking findings in two consecutive reviews after an approval; split the work'}


def is_round_limit_reason(reason: str) -> bool:
    """A round-limit HOLD (resume --add-rounds continues it): a cap, or a stop rule R4b/R4c with its finding ids."""
    return reason in ROUND_LIMIT_REASONS or str(reason).startswith(STOP_RULE_REASONS)
OUTPUT_TAIL_LINES = 15
OUTPUT_TAIL_CHARS = 1500
ADVISORY_REVIEW_SEVERITIES = {'MINOR', 'LOW'}
# FIELD-12: the CLI's own Bash timeout heads the tool result ("Exit code 143\nCommand timed out after 10m 0s").
TOOL_TIMEOUT_RE = re.compile(r'\A(?:Exit code -?\d+\n)?Command timed out after ((?:\d+(?:\.\d+)?(?:ms|[hms])(?![a-z]) ?)+)')


def tool_timeout_seconds(rows: list) -> Optional[int]:
    """Seconds of the CLI tool timeout that ended one of these observed command rows, else None."""
    for row in rows:
        if match := TOOL_TIMEOUT_RE.match(str(row.get('output') or '')):
            units = {'h': 3600, 'm': 60, 's': 1, 'ms': 0.001}
            return -int(-sum(float(n) * units[u] for n, u in re.findall(r'([0-9.]+)(ms|[hms])', match.group(1))) // 1)   # whole seconds, rounded up
    return None
LEDGER_ID_RE = operator_decisions.FINDING_ID
BLOCKING_REVIEW_SEVERITIES = {'CRITICAL', 'MAJOR', 'SECURITY'}
DECISION_NOTE = ('to fix them in this run: reject --text "<what to fix>" (EXEC reopens); to keep them for later: accept '
                 '(open findings are carried at their backlog priority).')   # WI-POSTGATE F
SECURITY_FIX_LOOPS = 2   # WI-POSTGATE E (owner Q2): automatic author fixes of SECURITY-reviewer findings per run
SECURITY_HOLD_PATCH = 'delta-since-security-hold.patch'   # the narrow loop's fix delta, in the review context
# WI-GATE1 S3 (owner 2026-11-19, item 5): one blocking threshold for every reviewer-type role. A row blocks only when its
# severity blocks AND its category is one of these four AND it says how normal use reaches it; everything else is reported
# and goes to the BACKLOG.
BLOCKING_CATEGORIES = ('correctness', 'data-loss', 'security', 'money')
ROUND_RULES_VERSION = 'WI-GATE1'   # S3 R2 F5: a state without it was saved by v3.8.x and is recounted on resume
ADVISORY_FIX_ROUND_REFUSAL = ('--advisory-fix-round is a code-quality-loop option and needs --review-only; a delivery run '
                              'records non-blocking findings in the BACKLOG instead (WI-GATE1 S3)')
FINDING_CATEGORIES = (*BLOCKING_CATEGORIES, 'other')


def category_blocks(row: dict) -> bool:
    """WI-GATE1 S3: the category half of the threshold. A row without a `category` key (a program row that sets none, or a
    row saved before WI-GATE1) keeps its severity-only behavior; a post-gate row that is not a regression never blocks. A row in
    a blocking category whose reachability is empty still blocks (S3 R2 F1: an incomplete answer never demotes a finding)."""
    if row.get('advisory_reason') or row.get('post_gate_nonblocking') or row.get('needs_confirmation'):
        return False
    if 'category' not in row:
        return True
    return row['category'] in BLOCKING_CATEGORIES


def blocks_by_severity(row: dict) -> bool:
    """v3.8.1 (owner 2026-11-10): the security tag no longer escalates a MINOR or LOW row. WI-GATE1 S3: a blocking severity
    blocks only with a blocking category (category_blocks)."""
    severity = str(row.get('severity', '')).upper()
    return (severity in BLOCKING_REVIEW_SEVERITIES or (row.get('source') == 'adversarial-gate' and severity in ('CRITICAL', 'HIGH'))) \
        and category_blocks(row)


def backlog_insert(text: str, priority: str, lines: list[str]) -> str:
    """WI-POSTGATE: `lines` (each ending in a newline) go at the end of the BACKLOG.md section whose heading starts with
    '## <priority>' ('## P2 — normal' included), before its trailing blank lines. A missing section is created before the
    first later priority or '## Done…' heading, at the end of the text when there is none."""
    ending = match.group() if (match := re.search(r'\r\n|\n|\r', text)) else '\n'
    rows = text.splitlines(keepends=True)
    lines = [line.rstrip('\r\n') + ending for line in lines]
    if rows and not rows[-1].endswith(('\n', '\r')):
        rows[-1] += ending
    heading = lambda line, pattern: re.match(rf'## (?:{pattern})(?![\w-])', line, re.I)
    start = next((index for index, line in enumerate(rows) if heading(line, priority)), None)
    if start is None:
        later = '|'.join([f'P{rank}' for rank in range(int(priority[1:]) + 1, 10)] + ['Done'])
        at = next((index for index, line in enumerate(rows) if heading(line, later)), None)
        if at is not None:
            gap = [ending] if at and rows[at - 1].strip() else []
            return ''.join(rows[:at] + gap + [f'## {priority}{ending}', ending, *lines, ending] + rows[at:])
        return ''.join(rows + ([ending] if rows and rows[-1].strip() else []) + [f'## {priority}{ending}', ending, *lines])
    end = next((index for index in range(start + 1, len(rows)) if rows[index].startswith(('# ', '## '))), len(rows))
    at = end
    while at > start + 1 and not rows[at - 1].strip():
        at -= 1
    gap = [ending] if at == end < len(rows) else []
    if at == start + 1:   # an empty section: heading, one blank line, the rows (a blank line before a next heading)
        return ''.join(rows[:at] + [ending, *lines] + gap + rows[at + (end == len(rows)):])
    return ''.join(rows[:at] + lines + gap + rows[at:])
# L105: .review-loop/config.md review guidance (operator text) and the prompts it reaches: reviews, and the POLISH-Q specialists.
GUIDANCE_KEYS = (('review_focus', 'Review focus'), ('review_style', 'Review style'), ('quality_focus', 'Quality focus'))
REVIEW_GUIDANCE, QUALITY_GUIDANCE = ('review_focus', 'review_style'), ('quality_focus', 'review_style')
# Valued options that `resume` and the operator actions take from the saved run when the command does not give them.
SAVED_RUN_OPTIONS = (*(f'--{role}-{field}' for role in ('author', 'reviewer', 'gate') for field in ('vendor', 'model', 'effort')),
                     *('--' + key.replace('_', '-') for key, _ in GUIDANCE_KEYS), '--test-command', '--host-tests', '--timeout',
                     '--exec-turn-timeout', '--max-invocations', '--max-exec-rounds', '--max-rate-limit-wait',
                     '--auto-exec-rounds', '--auto-split-rounds', '--skip-quality-polish', '--wi-deadline', '--gemini-bin',
                     '--base', '--aspects', '--review-pr-pins')
# Retired input: the line is ordinary work-item text now; a new run says so once.
HISTORY_SUBJECT_LINE_RE = re.compile(r'^[ \t]*(?:(?:[-+*]|\d+[.)])[ \t]+)?history-scan-subject:', re.M)
BEHAVIOUR_RULE = 'Code, comments and tests describe the behaviour, not the review.'
REVIEW_BEHAVIOUR_GUIDANCE = (BEHAVIOUR_RULE + ' A comment that tells the story of a review may be reported as an ordinary '
                             'non-blocking finding.')
FRESH_ROLES = ('shadow', 'gate')   # they judge without this run's finding numbers
MASKED_NUMBER = '[finding ID]'
# delta.stat names every path in full (git shortens long ones to ".../tail").
STAT_FULL_PATHS = ('--stat=100000,100000', '--no-renames')   # a rename lists both full paths, not dir/{a => b}


def pending_item_blockers(state: dict, run_dir: Path) -> list[dict]:
    """Freeze open item-wide blockers for a successor without changing legacy dispatch."""
    rows = {}
    for source in (*state.get('item_blockers', []), *state.get('replan_pending_findings', []), *state.get('finding_ledger', [])):
        if source.get('status') not in ('open', 'awaiting-revalidation') or not (source.get('severity') in BLOCKING_REVIEW_SEVERITIES or
                source.get('source') == 'adversarial-gate' and source.get('severity') in ('CRITICAL', 'HIGH', 'MEDIUM')) \
                or not category_blocks(source):   # WI-GATE1 S3
            continue
        row = copy.deepcopy(source); row.setdefault('origin_run', str(run_dir))
        key = (row['origin_run'], row['id'])
        if key in rows and rows[key] != row: raise ValueError('item blocker identity changed')
        rows[key] = row
    return [rows[key] for key in sorted(rows)]


def _read_role_source(path: Path) -> bytes:
    return winplat.read_regular_file_nofollow(path)   # WI-WIN: POSIX keeps the O_NOFOLLOW read


def frozen_role_manifest(config: dict, role_flags: dict, agents_dir: Path,
                         gate_prompt: Path, required_agents: dict[str, str]) -> dict:
    agents_dir = Path(agents_dir)
    if (agents_dir.is_symlink() or not agents_dir.is_dir() or not required_agents or
            set(required_agents) != set(role_flags)):
        raise ValueError('required role-agent directory or mapping is missing')
    agents = {}
    for path in sorted(agents_dir.glob('*.md')):
        agents[path.name] = hashlib.sha256(_read_role_source(path)).hexdigest()
    if any(name not in agents for name in required_agents.values()):
        raise ValueError('required role-agent body is missing')
    prompt_path = Path(gate_prompt)
    if prompt_path.is_symlink():
        raise ValueError('gate prompt cannot be a symlink')
    prompt_hash = hashlib.sha256(_read_role_source(prompt_path)).hexdigest()
    config_hash = hashlib.sha256(json.dumps(config, sort_keys=True,
                                             separators=(',', ':')).encode()).hexdigest()
    role_bytes = json.dumps(role_flags, sort_keys=True, separators=(',', ':')).encode()
    return {'config_sha256': config_hash, 'role_flags': copy.deepcopy(role_flags),
            'role_flags_sha256': hashlib.sha256(role_bytes).hexdigest(),
            'role_agents': dict(required_agents), 'agents_dir': str(agents_dir.resolve()),
            'agent_body_sha256': agents, 'gate_prompt_path': str(prompt_path.resolve()),
            'gate_prompt_sha256': prompt_hash}
THREAT_MODEL_SENTENCE = ('Users and models are assumed to act in good faith: protect against realistic mistakes in normal use, '
                        'not against contrived worst cases.')   # WI-GATE1 S3: the owner's threat model, in every reviewer-type prompt
CONVERGE_POLICY = 'WI-CONVERGE'
CONTEXT_REACHABILITY = ('supported', 'theoretical')
THEORETICAL_ADVISORY = 'theoretical-in-usage-context'
LATE_SHADOW_ADVISORY = 'late-shadow-advisory'
CONVERGE_THREAT_MODEL = '我们的目的不是做到绝对的安全，而是默认用户和模型不会做坏事，不会越界，所以只做合理范围内的防护，不能死磕边界情况和最坏情况'
CLASS_REPAIR_GUIDANCE = ('Group variants that share one invariant and repair surface under one [class: ...] label. '
                         'Cover adjacent supported paths in the same repair and give one representative check.')
REVIEW_SEVERITY_GUIDANCE = ('Only correctness, data loss, security and money issues block. Give every finding a category '
    '(correctness, data-loss, security, money, or other) and a reachability statement: how normal use reaches the problem '
    '(required when the severity is CRITICAL, MAJOR or SECURITY and the category is correctness, data-loss, security or money; '
    'may be empty for every other finding). A finding blocks only when its severity is CRITICAL, '
    'MAJOR or SECURITY and its category is one of the four blocking categories. Everything else '
    'is category other (wording, style, naming, docs polish, extra robustness, missing tests without a reachable failure): '
    'report it; it does not block and goes to the BACKLOG. A document or comment that states false behavior a user would act '
    'on is correctness. ' + THREAT_MODEL_SENTENCE + ' '
    'Set security=true for any security issue, even when its impact severity is MINOR or LOW; a MINOR or LOW security-tagged '
    'finding is listed and advisory. Never lower severity or category to qualify for advisory handling.')
REVIEW_INCLUSION_GUIDANCE = ('Report a new finding only when you would ask the author to change the work for a concrete failure or material waste in normal supported use; there is no target finding count, and full_review: [] is a normal answer. '
    'Assume users and models act in good faith within the supported scope and recommend proportionate protections. '
    'Rare but realistically reachable credential exposure, authorization bypass, irreversible data loss, destructive action, or comparable harm is still reported.')
LEDGER_DISPOSITION_GUIDANCE = ('A still_open disposition records that a finding is unresolved and does not by itself require REVISE. '
    'Blocking rows: severity CRITICAL, MAJOR or SECURITY from any source, and source=adversarial-gate with CRITICAL or HIGH, '
    'with a blocking category (correctness, data-loss, security, money); a row listed without a category keeps its severity. '
    'Every other row (MINOR or LOW, security-tagged or not; category other; adversarial-gate MEDIUM or LOW) is advisory; you may APPROVE while such rows stay open. '
    'Do not raise another role\'s advisory row to a blocker only because it is still open. '
    'Keep giving every listed row its disposition. '
    'An advisory row that you would not report under the rule above (no concrete failure or material waste in normal supported use) may be withdrawn with evidence. '
    'Close a blocking row only as fixed, or withdraw it with evidence that the finding itself is wrong.')
APPROVE_CONVERSION_NOTE = ('An APPROVE that leaves any blocking finding open is never accepted (in PLAN and EXEC it is converted to REVISE): close the finding with evidence in prior_findings, or return REVISE.')   # only in the ledger-owning reviewer prompt: the shadow prompt must not mention prior_findings


class RunLeaseError(RuntimeError):
    pass


class InvalidDispositionIDs(RuntimeError):
    """A disposition answer contains duplicate or unknown ledger IDs."""


class DocsBudgetSpent(RuntimeError):
    """WI-POSTGATE D: the DOCS stage cap has no room for the next call; DOCS moves on to SECURITY with its open rows."""


class WorktreeDeliveryHold(RuntimeError):
    """An auto_commit that cannot move HEAD as journaled; the accept HOLDs and a replay with the same --expect finishes."""


class RateLimitError(ValueError):
    pass


class TransientProviderError(ValueError):
    """V327-RETRY: a provider capacity/overload failure; `retryable` when the turn did no work, so invoke() re-dispatches it once."""
    def __init__(self, message: str, detail: str, retryable: bool):
        super().__init__(message)
        self.detail, self.retryable = detail, retryable


TRANSIENT_RETRY_SECONDS = 60   # V327-RETRY: the backoff before the one re-dispatch (tests patch it to 0)
TRANSIENT_HOLD_HINT = '; a transient provider error: resume retries the turn'   # V327-RETRY
TRANSIENT_PROVIDER_RE = re.compile(r'(?i)\bselected model is at capacity\b|\boverloaded_error\b|\b529\b.{0,80}?\boverloaded\b|'
                                   r'^\s*overloaded\.?\s*$|'
                                   r'(?-i:\bUNAVAILABLE \(code 503\))|'
                                   r'"code"\s*:\s*503\b[^{}]*?"status"\s*:\s*"(?-i:UNAVAILABLE)"|'
                                   r'"status"\s*:\s*"(?-i:UNAVAILABLE)"[^{}]*?"code"\s*:\s*503\b|'
                                   r'\bthe model is overloaded\b')
# V327-RETRY: Codex capacity; Anthropic overloaded_error / HTTP 529. v3.18.2: Gemini/agy HTTP 503 with status UNAVAILABLE in
# one diagnostic (agy's "UNAVAILABLE (code 503): ..." log line, or "code": 503 and "status": "UNAVAILABLE" in the same JSON
# object, multi-line included) and the model's "The model is overloaded"; a bare 503 or UNAVAILABLE is not transient.
CODEX_UNAUTHORIZED_RE = re.compile(r'(?i)\bunauthorized \(401\)')   # V327-RETRY: a stale or missing login in the turn's CODEX_HOME
# v3.18.2: an explicit auth or permission failure anywhere in the turn's error text wins over an incidental overload diagnostic.
AUTH_FAILURE_RE = re.compile(r'(?i)\bunauthorized \(401\)|(?-i:\bUNAUTHENTICATED\b|\bPERMISSION_DENIED\b)|\(code 40[13]\)|'
                             r'"code"\s*:\s*40[13]\b')


WRITER_GIT_RESTORE = "changed HEAD, refs or the index; restore the recorded baseline or abort"


class WriterGitGuard(RuntimeError):
    """A lifecycle writer changed HEAD, refs or the index (D8): the run HOLDs; a writer leg never treats it as a failed attempt."""


class RateLimitedTurn(RuntimeError):
    """ratelimit: a turn the provider rejected for a rate limit, as raised by invoke(). Only this exact type makes a typed
    rate-limit hold; an error that wraps it (a W writer's git guard) is a different hold and needs its own repair."""


class WaiverDrift(RuntimeError):
    """The workspace is no longer the tree a waiver-backed EXEC approval covers; raised before the gate CLI starts."""

    def __init__(self, live: str):
        super().__init__(STALE_WAIVER_HOLD)
        self.live = live


class RateLimitDeadline(RuntimeError):
    """The work-item deadline prevents a quota retry."""


def sleep_rate_limit(seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while (remaining := deadline - time.monotonic()) > 0:
        time.sleep(remaining)


def retry_killpg_eperm(pid: int, clock=None, sleep=None) -> None:
    clock = time.monotonic if clock is None else clock
    sleep = time.sleep if sleep is None else sleep
    deadline = clock() + 1.5
    while True:
        try:
            os.killpg(pid, 0)
            return
        except OSError as exc:
            if exc.errno != errno.EPERM:
                raise
            remaining = deadline - clock()
            if remaining <= 0:
                raise
            sleep(min(0.05, remaining))


def probe_group(pid: int, job: Optional[str] = None) -> None:
    """WI-WIN W2b: is a turn's process tree gone? ProcessLookupError when gone; returns while alive; another OSError when
    it cannot be verified. POSIX: retry_killpg_eperm(pid), looked up here so a test can patch it; Windows: the job named
    in the receipt (winplat.probe_job)."""
    if winplat.IS_WINDOWS:
        winplat.probe_job(job)
        return
    retry_killpg_eperm(pid)


_RESET_CUE = re.compile(r'try again (?:at|in)|resets?(?: time| at)?(?=\s|:)|available (?:again )?at|retry[ _-]after', re.I)
_RETRY_AFTER = re.compile(r'retry[ _-]after\s*:\s*(.+)', re.I)
_DURATION_PART = re.compile(r'(\d+(?:\.\d+)?)\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)', re.I)
_MONTH_RESET = re.compile(
    r'(?P<month>[a-z]{3,9})\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?'
    r'(?:,?\s+(?P<year>\d{4}))?,?\s+(?:at\s+)?'
    r'(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm)'
    r'(?:\s*(?:\((?P<zone>[^()]+)\)|(?P<bare_zone>\S+)))?', re.I)
_ISO_RESET = re.compile(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?[0-5]\d)?', re.I)
_MONTHS = {name.lower(): number for number, name in enumerate((
    '', 'January', 'February', 'March', 'April', 'May', 'June',
    'July', 'August', 'September', 'October', 'November', 'December')) if number}
_MONTHS.update({name[:3]: number for name, number in tuple(_MONTHS.items())})


def reset_epoch(value) -> Optional[float]:
    try:
        if type(value) not in (int, float, str):
            return None
        epoch = float(value)
        if epoch > 0:
            datetime.fromtimestamp(epoch, timezone.utc)   # also rejects overflow, non-finite values and millisecond epochs
            return epoch
    except (ValueError, OverflowError, OSError):
        pass
    return None


def reset_delay(value) -> Optional[float]:
    if isinstance(value, dict):
        seconds, nanos = value.get('seconds', 0), value.get('nanos', 0)
        if ('seconds' in value or 'nanos' in value) and str(seconds).isdigit() and type(nanos) is int and 0 <= nanos < 10**9:
            value = f'{seconds}.{nanos:09d}'
    if type(value) in (int, float, str):
        value = str(value).strip().lower()
        try:
            delay = float(value.removesuffix('s'))
            if math.isfinite(delay) and delay >= 0:
                return delay
        except ValueError:
            pass
    return None


def _unambiguous_timestamp(when: datetime) -> Optional[float]:
    first = when.replace(fold=0).timestamp()
    return reset_epoch(first) if first == when.replace(fold=1).timestamp() else None


def _absolute_reset(text: str, now: float) -> Optional[float]:
    text = text.strip().rstrip('.')
    try:
        if _ISO_RESET.fullmatch(text):
            iso = re.sub(r'([+-]\d{2})(\d{2})$', r'\1:\2', text.upper().replace('Z', '+00:00'))
            return _unambiguous_timestamp(datetime.fromisoformat(iso))
        match = _MONTH_RESET.fullmatch(text)
        if not match:
            return None
        fields = match.groupdict()
        month = _MONTHS.get(fields['month'].lower())
        hour = int(fields['hour'])
        if month is None or not 1 <= hour <= 12:
            return None
        name = fields['zone'] or fields['bare_zone']
        zone = None
        if name:
            if name.upper() in ('UTC', 'GMT', 'Z'):
                zone = timezone.utc
            elif name.upper() == 'JST':
                zone = timezone(timedelta(hours=9))
            elif re.fullmatch(r'[+-]\d{2}:?\d{2}', name):
                offset = name.replace(':', '')
                minutes = int(offset[3:])
                if minutes >= 60:
                    return None
                delta = timedelta(hours=int(offset[1:3]), minutes=minutes)
                zone = timezone(delta if offset[0] == '+' else -delta)
            elif '/' in name:
                zone = ZoneInfo(name)
            else:
                return None
        year = datetime.fromtimestamp(now, zone).year
        when = datetime(int(fields['year'] or year), month, int(fields['day']),
                        hour % 12 + (12 if fields['ampm'].lower() == 'pm' else 0),
                        int(fields['minute'] or 0), tzinfo=zone)
        epoch = _unambiguous_timestamp(when)
        if epoch is not None and not fields['year'] and abs(epoch - now) > 183 * 86400:
            return _unambiguous_timestamp(when.replace(year=year + (1 if epoch < now else -1)))
        return epoch
    except (ValueError, OverflowError, OSError, ZoneInfoNotFoundError):
        return None


def _retry_after(value, now: float) -> Optional[float]:
    if (delay := reset_delay(value)) is not None:
        return reset_epoch(now + delay)
    if isinstance(value, str):
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is not None:
                return reset_epoch(when.timestamp())
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _structured_reset(row: dict, now: float) -> Optional[float]:
    for key, value in row.items():
        name = key.lower().replace('_', '').replace('-', '')
        if name == 'retryafter':
            epoch = _retry_after(value, now)
        elif name in ('retrydelay', 'retryafterseconds', 'retrydelayseconds'):
            delay = reset_delay(value)
            epoch = reset_epoch(now + delay) if delay is not None else None
        elif name in ('resetsat', 'resetat', 'resettime', 'ratelimitreset'):
            epoch = reset_epoch(value) or (_absolute_reset(value, now) if isinstance(value, str) else None)
        elif name in ('error', 'details', 'headers'):
            rows = value if isinstance(value, list) else [value]
            epoch = next((candidate for child in rows if isinstance(child, dict)
                          and (candidate := _structured_reset(child, now)) is not None), None)
        else:
            continue
        if epoch is not None:
            return epoch
    return None


def _text_reset(hint: str, now: float) -> Optional[float]:
    if (header := _RETRY_AFTER.fullmatch(hint)):
        return _retry_after(header[1].rstrip('.'), now)
    cue = _RESET_CUE.match(hint)
    if not cue:
        return None
    value = hint[cue.end():].lstrip(' :').rstrip('.')
    if cue[0].lower().endswith(' in') or value.lower().startswith('in '):
        if value.lower().startswith('in '):
            value = value[3:]
        parts = list(_DURATION_PART.finditer(value))
        if parts and not _DURATION_PART.sub('', value).strip():
            units = {'d': 86400, 'h': 3600, 'm': 60, 's': 1}
            order = [units[part[2][0].lower()] for part in parts]
            if all(a > b for a, b in zip(order, order[1:])):
                return reset_epoch(now + sum(float(part[1]) * unit for part, unit in zip(parts, order)))
        return None
    return _absolute_reset(value, now)


def _agy_result(rows) -> Optional[dict]:
    return next((row['result'] for row in reversed(rows)
                 if row.get('event') == 'result' and isinstance(row.get('result'), dict)), None)


def classify_rate_limit_failure(returncode: int, stderr: str, stdout: str = '', *,
                                vendor: Optional[str] = None, agy_result: Optional[dict] = None) -> Optional[dict]:
    """Classify only explicit provider quota/rate-limit failures; other CLI errors stay billable."""
    if returncode < 0 or (returncode == 0 and vendor != 'gemini'):
        return None
    now = time.time()
    reset_sources = []
    strong_message = re.compile(
        r'(?i)(?:\bHTTP\s*/?\d*(?:\.\d+)?\s*429\b|\b429\s+(?:too many requests|rate limit)\b|'
        r'\btoo many requests\b|\brate[_ -]limit(?:_exceeded|_error| exceeded| error)\b|'
        r'\brate limit(?: has been| was)? (?:reached|exceeded)\b|'
        r'\b(?:subscription|usage|quota) (?:rate )?limit (?:has been )?(?:reached|exceeded)\b|'
        r"\byou(?:['\u2019]| ha)?ve hit (?:your )?(?:(?:usage|weekly|daily|monthly|session|opus|sonnet|\d+-hour|five-hour|"
        r"seven-day|7-day) )?limit\b|\binsufficient_quota\b)"
    )
    rows = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            rows.append(event)
    if vendor == 'gemini':
        terminal = (_agy_result(rows) or {}) if agy_result is None else agy_result
        if not terminal and returncode > 0:
            vendor = None   # agy can fail before emitting a result
        elif terminal.get('status') != 'ERROR' or terminal.get('denied_actions'):
            return None
        else:
            rows = [terminal]
    confirmed = vendor != 'gemini' and bool(strong_message.search(stderr))
    if confirmed:
        reset_sources.append(stderr)
    known_codes = {'429', 'rate_limit', 'rate_limit_error', 'rate_limit_exceeded',
                   'insufficient_quota', 'usage_limit_exceeded', 'quota_exceeded'}
    epoch_hint, epoch, last_window = None, None, None
    last_window_row = -1
    structured, claude_sources = [], []
    for row, event in enumerate(rows):
        info = event.get('rate_limit_info')   # RL-WEEKLY: Claude stream-json announces its limit window state
        if event.get('type') == 'rate_limit_event' and isinstance(info, dict):
            last_window = info   # only the LAST event counts: a later allowed/allowed_warning cancels an earlier rejection
            last_window_row = row
            continue
        if event.get('is_api_error_message') is True and str(event.get('error', '')).strip().lower() in known_codes:
            content = (event.get('message') or {}).get('content') if isinstance(event.get('message'), dict) else None
            claude_sources.append((row, event, [str(part.get('text', '')) for part in content or [] if isinstance(part, dict)]))
            continue
        is_error = vendor == 'gemini' or event.get('type') in ('error', 'turn.failed') or event.get('is_error') is True
        if not is_error:
            continue
        error = event.get('error')
        objects = [event, error] if isinstance(error, dict) else [event]
        codes = {str(obj.get(key, '')).strip().lower() for obj in objects
                 for key in ('code', 'error_code', 'error_type') if obj.get(key) not in (None, '')}
        if isinstance(error, dict) and error.get('type') not in (None, ''):
            codes.add(str(error['type']).strip().lower())
        statuses = [obj.get(key) for obj in objects for key in ('status', 'status_code', 'http_status', 'api_error_status')]
        message = (error.get('message', '') if isinstance(error, dict) else error if isinstance(error, str)
                   else event.get('message', '') or event.get('result', ''))
        message = str(message)
        agy_quota = vendor == 'gemini' and (
            '429' in codes or any(str(value).upper() == 'RESOURCE_EXHAUSTED' for value in [*codes, *statuses])
            or re.search(r'^\s*429\b|\bHTTP\s+429\b|\b(?:status(?:\s+code)?|code)(?:\s*[:=]\s*|\s+)429\b|'
                         r'\bRESOURCE_EXHAUSTED\b|\bquota(?: has been| was)? (?:reached|exceeded)\b', message, re.I))
        if (agy_quota or codes & known_codes or any(str(value) == '429' for value in statuses)
                or (not codes and strong_message.search(message))):
            if event.get('type') == 'result':
                claude_sources.append((row, event, [message]))
            else:
                confirmed = True
                structured.append(event)
                reset_sources.append(message)
    rejected = (last_window and last_window.get('status') == 'rejected' and last_window.get('isUsingOverage') is not True
                and last_window.get('overageStatus') not in ('allowed', 'allowed_warning'))
    for row, event, messages in claude_sources:
        if rejected or row > last_window_row:
            confirmed = True
            structured.append(event)
            reset_sources.extend(messages)
    if rejected:
        confirmed = True
        structured.insert(0, last_window)
        if (epoch := reset_epoch(last_window.get('resetsAt'))) is not None:
            epoch_hint = ('resets at ' + time.strftime('%Y-%m-%d %H:%M %Z', time.localtime(epoch)) +
                          f" ({last_window.get('rateLimitType') or 'limit'} window)")
    if not confirmed:
        return None
    epoch = epoch or next((parsed for event in structured if (parsed := _structured_reset(event, now)) is not None), None)
    reset_hint = epoch_hint
    fallback_hint = None
    text_epoch = header_epoch = None
    for source in ([] if epoch_hint else [*reset_sources, stderr]):
        for line in source.splitlines():
            lowered = line.lower()
            if fallback_hint is None and 'try again later' in lowered:
                start = lowered.find('try again later')
                fallback_hint = line[start:start + 240].strip()
            if cue := _RESET_CUE.search(line):
                hint = line[cue.start():cue.start() + 240].strip()
                reset_hint = reset_hint or hint
                if _RETRY_AFTER.fullmatch(hint):
                    header_epoch = header_epoch or _text_reset(hint, now)
                else:
                    text_epoch = text_epoch or _text_reset(hint, now)
    epoch = epoch or header_epoch or text_epoch
    if reset_hint is None and epoch is not None:
        reset_hint = 'resets at ' + datetime.fromtimestamp(epoch, timezone.utc).isoformat()
    return {'kind': 'rate_limited', 'reset_hint': reset_hint or fallback_hint,
            **({'reset_at': epoch} if epoch is not None else {})}


def _global_file_snapshot(path: Path) -> dict:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {'path': str(path), 'sha256': None, 'missing': True, 'error': None}
    except OSError as exc:
        return {'path': str(path), 'sha256': None, 'missing': False, 'error': type(exc).__name__}
    return {'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(), 'missing': False, 'error': None}


def global_config_snapshot(home: Optional[Path] = None, codex_home: Optional[Path] = None, gemini: bool = False) -> dict:
    """Hash only the three user-global files checked by the installed probe, and for a gemini turn agy's settings.json
    (ADR-21 G8; its per-conversation directories and the OAuth token are never read)."""
    home = (home or Path.home()).expanduser()
    codex_home = (codex_home or home / '.codex').expanduser()
    snapshots = {
        'codex_config': _global_file_snapshot(codex_home / 'config.toml'),
        'claude_settings': _global_file_snapshot(home / '.claude' / 'settings.json'),
        'claude_plugins': _global_file_snapshot(home / '.claude' / 'plugins' / 'installed_plugins.json'),
    }
    if codex_home.resolve() != (home / '.codex').resolve():
        snapshots['codex_default_config'] = _global_file_snapshot(home / '.codex' / 'config.toml')
    if gemini:
        snapshots['gemini_settings'] = _global_file_snapshot(home / GEMINI_SETTINGS_PATH)
    return snapshots


def config_changes(before: dict, after: dict) -> dict:
    """The global config files that differ between two snapshots, with both hashes. A change is noted, never a failure: it
    may come from any other process on this machine, and the next turn starts from the new content."""
    public = lambda snapshot: {label: {'path': row['path'], 'sha256': row['sha256']} for label, row in snapshot.items()}
    changed = sorted(label for label, old in before.items() if label in after and
                     any(old[key] != after[label][key] for key in ('sha256', 'missing', 'error')))
    return {'before': public(before), 'after': public(after), 'changed': changed}


ACKNOWLEDGE_IGNORED_NOTE = ('NOTE: --acknowledge-codex-trust is ignored since 3.32.0 (a config change no longer holds a run); '
                            'to retry an uncertain turn use resume --retry-uncertain')
OBSOLETE_CONFIG_HOLDS = ('global Codex config changed during uncertain turn', 'global Claude config changed during uncertain turn')
UNCERTAIN_TURN_HOLD = 'uncertain CLI turn; inspect evidence, then use resume --retry-uncertain'
TO_AUTHOR_ACTION_REFUSAL = ('--to-author is only for resume (not resume --polish), at an EXEC HOLD after '
                            'note --text "<what the author should do>"')
NOTE_ARG_REFUSAL = ('--note is for attach-verification; to pass operator context, run note --text "<context>" '
                    '(or --file <path>) first, then resume')   # V3184: resume --note was accepted and silently ignored


STATE_VERSION = 2   # V3-B6 (ADR-17 V2): a run saved by review-loop 2.13.x or earlier (version 1) is refused, never migrated
OLD_STATE_REFUSAL = ('run was created by an older paired-session build; start a new run, or finish or abort this one with '
                     'review-loop 2.13.x (for example a pinned copy at ~/paired-runs/review-loop-v2.13.<n>)')


def refuse_removed_options(args):
    """Refuse the removed options; lifecycle off remains supported (ADR-19)."""
    # Old fake fixtures still exercise the separately removed options; this does not select lifecycle mode.
    if os.environ.get('PAIRED_SESSION_INTERNAL_TEST_REMOVED_OPTIONS') == '1':
        return True
    removed = []
    sources = getattr(args, 'off_profile_options', {}) or {}
    inspection = getattr(args, 'action', None) in ('status', 'stop', 'snapshot')
    options = (('adversarial_gate', '--adversarial-gate off', 'keep --adversarial-gate on', 'off'),
               ('override_rejection', '--override-rejection', 'use resume --add-rounds N or note --scope-change at a HOLD', True),
               ('accept_unverified_claude_author', '--accept-unverified-claude-author', 'removed in v3.7.0; runs need no probe or waiver', True),
               ('accept_probe_skip', '--accept-probe-skip', 'removed in v3.7.0; runs need no probe or waiver', True))
    for dest, flag, alternative, value in options:
        if getattr(args, dest, None) != value: continue
        source = sources.get(dest)
        if source and inspection: continue
        label = f'profile {source}: {dest}={value}' if source else flag
        removed.append(label + '; ' + alternative)
    if removed:
        raise ValueError('removed user option: ' + '; '.join(removed))
    return False


OFF_NEVER_COMMITS_NOTE = 'auto_commit true is ignored: lifecycle off never commits; accept hands back the uncommitted tree'   # V312


OPERATOR_ABORTED_REFUSAL = 'run was aborted by the operator; new work needs a new run'
OPERATOR_ABORTED_REFUSES = ('run', 'resume', 'accept', 'reject', 'note', 'withdraw-findings', 'attach-verification')
PID_REUSE_MARGIN_SECONDS = 600   # from a receipt's `start` to its spawn there is only preparation; later is another program


def operator_aborted(state) -> bool:
    return isinstance(state, dict) and state.get('status') == 'ABORTED' and state.get('abort_kind') == 'operator'


def operator_aborted_run(run_dir) -> bool:
    try: return operator_aborted(json.loads((Path(run_dir).expanduser() / 'state.json').read_text(encoding='utf-8')))
    except (OSError, ValueError): return False


def process_start_time(pid: int) -> Optional[float]:
    """POSIX: when the process started, in epoch seconds; None when there is no such process (a macOS zombie included);
    another OSError when it cannot be read. Standard library only: no `ps`, which a sandbox may refuse to run."""
    if sys.platform == 'darwin':
        import ctypes
        libproc = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
        libproc.proc_pidinfo.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int)
        info = ctypes.create_string_buffer(136)   # struct proc_bsdinfo; pbi_start_tvsec is at byte 120
        ctypes.set_errno(0)
        if libproc.proc_pidinfo(pid, 3, 0, info, len(info)) == len(info):   # 3: PROC_PIDTBSDINFO
            return int.from_bytes(info.raw[120:128], sys.byteorder)
        code = ctypes.get_errno()
        if code == errno.ESRCH:
            return None
        raise OSError(code, 'cannot read the process start time')
    try:
        fields = Path(f'/proc/{pid}/stat').read_text(errors='replace').rsplit(')', 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        if Path('/proc/self/stat').is_file():
            return None
        raise
    try:
        boot = next(line for line in Path('/proc/stat').read_text().splitlines() if line.startswith('btime '))
        return int(boot.split()[1]) + int(fields[19]) / os.sysconf('SC_CLK_TCK')
    except (ValueError, IndexError, StopIteration) as exc:
        raise OSError('cannot read the process start time') from exc


def process_of_another_user(pid: int) -> bool:
    """macOS refuses the start time of another user's process; the short record names its owner. False when unknown.
    (Linux's /proc/<pid>/stat is readable across users, so the start time decides there.)"""
    if sys.platform != 'darwin':
        return False
    import ctypes
    libproc = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
    libproc.proc_pidinfo.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int)
    info = ctypes.create_string_buffer(64)   # struct proc_bsdshortinfo; pbsi_uid is at byte 36
    return (libproc.proc_pidinfo(pid, 13, 0, info, len(info)) == len(info)   # 13: PROC_PIDT_SHORTBSDINFO
            and int.from_bytes(info.raw[36:40], sys.byteorder) != os.getuid())


def recorded_child_alive(receipt: dict) -> bool:
    """Is the CLI child of this receipt (or anything left in its process group) still running? A pid that now belongs to a
    later program is not. ValueError when that cannot be verified."""
    pid = receipt.get('pid')
    if type(pid) is not int or pid <= 1 or pid > 2**31 - 1 or (winplat.IS_WINDOWS and not receipt.get('job')):
        return False   # no child is recorded (and killpg must never see such a value)
    denied = False
    try:
        try: probe_group(pid, receipt.get('job'))
        except ProcessLookupError: return False
        except PermissionError:
            if winplat.IS_WINDOWS:
                raise
            denied = True   # a sandbox, another user's process or unreaped zombies: the leader decides
        if winplat.IS_WINDOWS:
            return True   # the job name belongs to that turn alone
        if process_of_another_user(pid):
            return False   # the CLI child runs as this user
        started = process_start_time(pid)
    except (OSError, OverflowError) as exc:
        raise ValueError(f'cannot verify that the recorded CLI child (pid {pid}) has stopped: {exc}') from exc
    if started is None:   # no leader: what still answers its group is its own
        return not denied
    begun = receipt.get('start')
    return not (isinstance(begun, (int, float)) and started > begun + PID_REUSE_MARGIN_SECONDS)


def path_spellings(*recorded) -> set:
    """Each recorded path and where it leads now: a directory above it may have become a symbolic link since the run was
    made, and normalize_cli_paths resolves what `abort` is given."""
    return {os.path.normcase(spelling) for path in recorded if path for spelling in (path, str(Path(path).resolve()))}


def abort_run(args: argparse.Namespace) -> int:
    """`abort`: end the run from its run directory alone. The workspace, the work item and the scratch directory are
    neither read nor created, so they may be gone. Every refusal comes before the first write."""
    run_dir = Path(args.run_dir)
    state = json.loads((run_dir / 'state.json').read_text(encoding='utf-8'))
    if not isinstance(state, dict):
        raise ValueError('state.json is not a paired-session state')
    map_replan_entry_paths(args, run_dir, state)
    entry = state.get('replan') or {}
    if any(key in state and os.path.normcase(getattr(args, key)) not in path_spellings(state[key], entry.get('entry_' + key))
           for key in ('workspace', 'workitem')):
        raise ValueError('abort workspace/workitem differs from state')
    if args.supersedes and str(Path(args.supersedes).resolve()) != state.get('supersedes'):
        raise ValueError('saved supersedes differs')
    co = Coordinator.__new__(Coordinator)   # the constructor reads the workspace; only what the writes below need is set
    co.args, co.state, co.run_dir, co.state_path = args, state, run_dir, run_dir / 'state.json'
    co.scratch_root = Path(state.get('scratch_root', str(run_dir)))
    co._save_lock = threading.Lock()
    if state.get('version') == STATE_VERSION:   # an older format may lack the keys these compare
        co._restore_operator_options()
    if args.intent_only:
        raise ValueError('intent action must be accept, reject or withdraw-findings')
    if detach_holder(run_dir) is not None:
        raise ValueError('a detached command for this run is still running; use stop first')
    status = state.get('status')
    if status in ('ACCEPTED', 'REPORTED', 'CLOSED') or operator_aborted(state):
        print(status)
        return 0
    if state.get('scope_change_intent'):
        raise ValueError('scope change is pending; finish that request')
    if status == 'ABORTED':
        raise ValueError('run was ABORTED by scope change; start its successor')
    if status not in ('HOLD', 'DONE', 'ACTIVE'):
        raise ValueError(f'abort cannot end a run with status {status!r}')
    unfinished = (['delivery_pending'] if state.get('delivery_pending') else []) + [
        'evidence/' + name for name in ('delivery-commit.json', 'replan-delivery.json', 'scoped-backlog.json', 'acceptance.json')
        if os.path.lexists(run_dir / 'evidence' / name)]
    if unfinished:
        raise ValueError(f"an accept or delivery is half done ({', '.join(unfinished)}); finish it with accept")
    for key in ('active', 'uncertain_active'):
        receipt = state.get(key)
        if isinstance(receipt, dict) and recorded_child_alive(receipt):
            raise ValueError(f"the CLI child of turn {receipt.get('sequence', '?')} (pid {receipt['pid']}) is still alive; "
                             'abort after it has stopped')
    reason = args.text or None
    state.update(status='ABORTED', abort_kind='operator', operator_abort={
        'timestamp': datetime.now().astimezone().isoformat(), 'status_before': status, 'reason': reason})
    state.pop('rate_limit_wait', None)
    state.pop('reviewer_retry', None)
    co.save()
    if state.get('version') == STATE_VERSION:   # a crashed run's derived files may lag its state; the key log copies them
        args.max_invocations = state['config'].get('max_invocations', args.max_invocations)
        for write in (co.write_ledger, co.write_comparison, co.write_open_findings, co.write_usage):
            try: write()
            except Exception as exc:
                print(f'WARNING: {write.__name__} failed: {type(exc).__name__}: {exc}', file=sys.stderr)
    co._cleanup_scratch()
    co.progress('terminal', status='ABORTED', reason=brief_reason('aborted by operator' + (f': {reason}' if reason else '')),
                invocations_used=state.get('invocations_used'), invocation_cap=keylog._invocation_limit(state))
    keylog.finish_run(run_dir, state)
    print('ABORTED')
    return 0


def saved_state_is_old(run_dir) -> bool:
    """V3-B6: the run (or --supersedes parent) in run_dir was saved by another state format; checked before any of its
    keys is read. A missing or unreadable state is not old: its own readers report it."""
    try: return json.loads((Path(run_dir).expanduser() / 'state.json').read_text(encoding='utf-8')).get('version') != STATE_VERSION
    except (OSError, ValueError, AttributeError): return False


def validate_supersedes_parent(parent: Path) -> None:
    """Check parent eligibility before the CLI creates a successor run directory."""
    try:
        state = json.loads((parent / 'state.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        state = None
    if not isinstance(state, dict):
        issue = 'cannot read parent state.json'
    elif state.get('status') != 'ABORTED' or state.get('abort_kind') != 'scope-change':
        issue = 'parent was not aborted by a scope change'
    elif not (parent / 'evidence/successor-spec.json').is_file():
        issue = 'parent is missing evidence/successor-spec.json'
    else:
        return
    raise ValueError(f'--supersedes {parent}: {issue}. Start the new run without --supersedes.')




def read_text_tail(path: Path, max_bytes: int = 65536) -> str:
    with path.open('rb') as source:
        source.seek(0, os.SEEK_END)
        size = source.tell()
        source.seek(max(0, size - max_bytes), os.SEEK_SET)
        return source.read(max_bytes).decode('utf-8', 'replace')


ANSI_CSI_RE = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


def classify_transient_failure(returncode: int, stderr: str, stdout: str = '', *, agy_result: Optional[dict] = None) -> bool:
    """V327-RETRY: only the provider's explicit capacity or overload answer, in stderr, an error event or agy's terminal result.
    A 401, a login error or any other CLI failure is not transient; a rate limit keeps its own typed path (checked first)."""
    if returncode <= 0:
        return False
    stderr = ANSI_CSI_RE.sub('', stderr)
    texts = [*stderr.splitlines(), stderr]   # v3.18.2: the whole text too, for a multi-line JSON error body
    if agy_result and agy_result.get('status') == 'ERROR' and not agy_result.get('denied_actions'):
        error = agy_result.get('error')
        # v3.18.2: a dict error is read from its own top-level fields (a numeric code next to its status), not nested details
        parts = ([*(error.get(key) for key in ('message', 'type', 'code')),
                  json.dumps({key: value for key, value in error.items() if not isinstance(value, (dict, list))})]
                 if isinstance(error, dict) else [error])
        texts.extend(part for part in parts if isinstance(part, str))
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict) or not (event.get('type') in ('error', 'turn.failed') or event.get('is_error') is True
                                               or event.get('is_api_error_message') is True):
            continue
        error, message = event.get('error'), event.get('message')
        parts = [message, event.get('result'), *([error.get('message'), error.get('type'), error.get('code')]
                                                 if isinstance(error, dict) else [error])]
        if isinstance(message, dict):   # Claude's synthetic assistant message that carries the API error text
            parts += [block.get('text') for block in message.get('content') or [] if isinstance(block, dict)]
        texts += [part for part in parts if isinstance(part, str)]
    if any(AUTH_FAILURE_RE.search(text) for text in texts):   # v3.18.2: an auth failure is never transient
        return False
    return any(TRANSIENT_PROVIDER_RE.search(text) for text in texts)


def failed_turn_did_work(vendor: str, stdout_path: Path) -> bool:
    """V327-RETRY: a failed turn's stream shows a tool call or command (Codex: any item other than reasoning or a message).
    r2: the complete stream is read, not the error-message tail; a line that is not a JSON object counts as work, so a huge
    or truncated tool result never reads as none."""
    with stdout_path.open('rb') as stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                return True
            if not isinstance(row, dict) or observed_events(vendor, [row])[1] or (vendor == 'codex' and (
                    str(row.get('type', '')).startswith('item.') and isinstance(row.get('item'), dict)
                    and row['item'].get('type') not in ('reasoning', 'agent_message', 'error'))):
                return True
    return False


def cli_failure_reason(prefix: str, stdout: str, stderr: str = '') -> str:
    """Keep one bounded diagnostic from the CLI output, without terminal controls. Color codes are removed before the
    stderr lines are matched, so a colored `error:` line is still the one kept."""
    message = ''
    stderr = ANSI_CSI_RE.sub('', stderr)
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get('event') == 'result' and isinstance(event.get('result'), dict):   # agy (ADR-21 G6): a status ERROR's own text
            result = event['result']
            value = result.get('error') or result.get('response') if result.get('status') == 'ERROR' else None
            event = {'message': value.get('message') if isinstance(value, dict) else value}
        elif event.get('type') not in ('error', 'turn.failed') and not (event.get('type') == 'result' and event.get('is_error')):
            continue
        error = event.get('error')
        value = (error.get('message') if isinstance(error, dict) else None) or event.get('message') or event.get('result')
        if isinstance(value, str) and value.strip():
            message = value
    if not message:
        lines = [line for line in stderr.splitlines() if line.strip()]
        message = next((line for line in reversed(lines) if re.match(r'\s*error\b', line, re.I)),
                       lines[-1] if lines else '')
    message = ANSI_CSI_RE.sub('', message)
    message = ' '.join(''.join(ch if ch.isprintable() else ' ' for ch in message).split())[:200]
    return prefix + (': ' + message if message else '')




NOTE_LIFECYCLE_WAITS = ('gate', 'finish', 'docs', 'polish-q', 'polish-fix', 'polish-recheck', 'polish-simplify', 'polish-tests',
                        'docs-review', 'security-fix', 'docs-touchup')   # v3.7.2; v3.8.1 docs-review; v3.17.0 the narrow SECURITY loop
NOTE_WRITER_PHASES = ('FINISH', 'DOCS', 'POLISH-Q')   # v3.7.2: lifecycle writer stages a queued note reaches
READONLY_SCRATCH_ROLES = ('reviewer', 'shadow', 'gate')   # b295-f1 FIELD-1: Codex reviewer-type roles get a per-dispatch temp root
LEGACY_PROBE_ROLES = ('probe', 'gate-probe')   # v3.7.0: removed roles; a turn saved by an earlier release may still own a scratch
LEGACY_PROBE_PHASES = ('PROBE', 'AUTHOR_PERMISSION_PROBE')
# FIELD-20 (poker-news-bot WI-101, 2026-10-05; real codex-cli 0.160.0 rehearsal in lane B's field20 report): Codex's exec_command
# returns after about 10 s with a session_id and no exit_code; a model that moves on without polling leaves a long test command
# running and the turn's end kills it, so no completed run is observed. Every role runs a command to completion within the
# dispatch timeout; the coordinator still requires one observed completed exit-0 run of the exact configured command.
LONG_COMMAND_RULE = ('Run each command to completion before the next one and never end your turn while a command is still running. '
                     'A result with a session_id and no exit_code is still running: poll that session until the result carries an '
                     'exit_code (code-mode cells of exactly: const r = await tools.write_stdin({"session_id":<that id>,"chars":"",'
                     '"yield_time_ms":30000}); text(JSON.stringify(r));). Polls are not extra commands. '
                     f'A Bash tool call that takes a timeout parameter gets {LONG_COMMAND_TIMEOUT_MS} for a long command.')   # no vendor names: fresh-role scan


LONG_COMMAND_RULE_HEADING = '\n\n## Coordinator rule for long commands\n'   # heads the rule where dispatch appends it
COMMAND_ANSWER_MARGIN_SECONDS = 600   # V319-RULE: a command that uses its whole maximum still leaves the role time to answer


def command_timeout_ms(timeout_seconds: int) -> int:
    """A command may use its dispatch budget less an answer margin (10 % of it, at most ten minutes), with the historical
    one-hour floor: a turn of 4000 s or less keeps 3600000."""
    margin = min(COMMAND_ANSWER_MARGIN_SECONDS, timeout_seconds // 10)
    return max(LONG_COMMAND_TIMEOUT_MS, (timeout_seconds - margin) * 1000)


def command_not_completed(row: dict) -> bool:
    """FIELD-20: a Codex command with no exit status (still running or killed when the turn ended, or reported as -1). Claude rows
    carry -1 for every error, so they never count here; a Claude tool timeout is FIELD-12."""
    code = row.get('exit_code')
    return row.get('source') != 'Bash tool_use/tool_result' and (code is None or (type(code) is int and code < 0))


def configured_test_shortfall(rows: list, configured: str) -> tuple[str, bool]:
    """Why no observed run of the configured test succeeded, for an EXEC approval or DOCS review HOLD: the command-tool
    timeout cause (V317-CT; '' when none) and whether a run was never completed (FIELD-20)."""
    runs = [row for row in rows if command_invokes_test(row.get('command', ''), configured)]
    timeout = next((match.group(1).strip() for row in runs
                    if (match := TOOL_TIMEOUT_RE.match(str(row.get('output') or '')))), None)
    return (f" (the command timed out after {timeout} in the role's command tool)" if timeout else '',
            any(command_not_completed(row) for row in runs))


def completed_test_failure(rows: list, configured: str, known=()) -> Optional[dict]:
    """A real configured-command failure, rather than missing, timed-out or unfinished evidence. `known`: the run's declared
    known failures (WI-KIF); a run that fails only on them is a success here."""
    cause, unfinished = configured_test_shortfall(rows, configured)
    if cause or unfinished or any(observed_test_succeeded(row, configured, known) for row in rows):
        return None
    return next((row for row in rows if command_invokes_test(row.get('command', ''), configured)
                 and not command_not_completed(row) and type(row.get('exit_code')) is int
                 and row['exit_code'] != 0), None)


def codex_reviewer_sandbox_overrides(extra_roots=()) -> dict:
    """v3.6.0 (owner decision): Codex reviewer-type roles (reviewer, shadow, gate, stage reviewers, probes) get the author's sandbox
    shape: workspace-write (the turn's cwd writable, .git read-only), $TMPDIR (the dispatch's scratch root) writable, /tmp excluded,
    network on (owner 2026-11-08), plus the run's extra_writable_roots. The post-turn guard still undoes tracked and non-ignored changes."""
    return {
        'sandbox': 'workspace-write',
        'sandbox_workspace_write.writable_roots': [str(root) for root in extra_roots],
        'sandbox_workspace_write.exclude_tmpdir_env_var': False,
        'sandbox_workspace_write.exclude_slash_tmp': True,
        'sandbox_workspace_write.network_access': True,   # v3.6.0 (owner 2026-11-08): network on for Codex roles
    }


def codex_sandbox_config_args(overrides: dict) -> list[str]:
    """`-c key=<json>` for each sandbox override (`sandbox` is `sandbox_mode`; TMPDIR is an environment value, not a config key)."""
    args = []
    for key, value in overrides.items():
        if key == 'TMPDIR':
            continue
        args.extend(['-c', f"{'sandbox_mode' if key == 'sandbox' else key}={json.dumps(value)}"])
    return args


def codex_reviewer_sandbox_args(extra_roots=()) -> list[str]:
    return codex_sandbox_config_args(codex_reviewer_sandbox_overrides(extra_roots))


def validate_extra_writable_roots(values, run_dir: Path) -> list[str]:
    """The profile's extra_writable_roots: absolute paths of existing directories outside the run dir, recorded resolved."""
    if not isinstance(values, (list, tuple)) or not all(isinstance(value, str) for value in values):
        raise ValueError('config extra_writable_roots must be an array of strings')
    run_dir, roots = Path(run_dir).resolve(), []
    for value in values:
        if not os.path.isabs(value):
            raise ValueError(f'extra_writable_roots entry must be an absolute path: {value}')
        path = Path(value)
        if not path.exists():
            raise ValueError(f'extra_writable_roots entry does not exist: {value}')
        if not path.is_dir():
            raise ValueError(f'extra_writable_roots entry is not a directory: {value}')
        resolved = path.resolve()
        if resolved == run_dir or run_dir in resolved.parents:
            raise ValueError(f'extra_writable_roots entry is inside the run directory: {value}')
        if resolved in run_dir.parents:
            raise ValueError(f'extra_writable_roots entry contains the run directory: {value}')
        if str(resolved) not in roots:
            roots.append(str(resolved))
    return roots


def claude_sandbox_settings_of(manifest: dict) -> list:
    """The Claude sandbox settings a role dispatch manifest holds, one per slot that has them."""
    slots = [flags.get('sandbox') if flags.get('vendor') == 'claude' else flags.get('claude_bash_sandbox')
             for flags in manifest.get('role_flags', {}).values() if isinstance(flags, dict)]
    return [settings for settings in slots if isinstance(settings, dict)]


def manifest_env_names(manifest: dict) -> set:
    return {entry['name'] for settings in claude_sandbox_settings_of(manifest) for entry in settings['sandbox']['credentials']['envVars']}


def with_env_names(manifest: dict, names) -> dict:
    """A copy of a saved role dispatch manifest whose Claude sandbox settings deny `names`, resealed."""
    result = copy.deepcopy(manifest)
    for settings in claude_sandbox_settings_of(result):
        settings['sandbox']['credentials']['envVars'] = [{'name': name, 'mode': 'deny'} for name in sorted(names)]
    result['role_flags_sha256'] = hashlib.sha256(json.dumps(result['role_flags'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return result


V353_CLAUDE_NETWORK = {'strictAllowlist': True, 'allowedDomains': [], 'allowLocalBinding': False}


def v360_sandbox_migration(manifest: dict) -> Optional[dict]:
    """v3.6.0: a frozen role manifest saved by v3.5.x with the sandbox values this release opened, rewritten to the v3.6.0
    values (Codex author network on, the Codex reviewer read-only profile replaced by the workspace-write shape, Claude Bash
    network on); None when nothing matched. The caller accepts it only when the rewrite equals the current manifest."""
    migrated, changed = copy.deepcopy(manifest), False
    for flags in migrated.get('role_flags', {}).values():
        if not isinstance(flags, dict):
            continue
        sandbox = flags.get('sandbox')
        if isinstance(sandbox, dict) and sandbox.get('sandbox_workspace_write.network_access') is False:   # the Codex author
            sandbox['sandbox_workspace_write.network_access'], changed = True, True
        if 'codex_readonly_profile' in flags and flags.get('sandbox') == 'read-only':   # a Codex reviewer-type role
            del flags['codex_readonly_profile']
            flags['sandbox'], flags['codex_reviewer_sandbox'], changed = 'workspace-write', codex_reviewer_sandbox_overrides(), True
        for settings in (sandbox, flags.get('claude_bash_sandbox')):
            if isinstance(settings, dict) and isinstance(settings.get('sandbox'), dict) and settings['sandbox'].get('network') == V353_CLAUDE_NETWORK:
                settings['sandbox']['network'], changed = {'strictAllowlist': False, 'allowedDomains': ['*'], 'allowLocalBinding': False}, True
    if not changed:
        return None
    migrated['role_flags_sha256'] = hashlib.sha256(json.dumps(migrated['role_flags'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return migrated


def scratch_listing(root: Path) -> tuple[list, list]:
    """Names under a scratch root (links not followed, at most 200) and the regular files there with more than one link.
    What a role leaves there fails nothing: an unreadable entry is only listed, and the folder is emptied afterwards."""
    names, linked = [], []
    info = os.lstat(root)
    if not (winplat.real_dir(info) if winplat.IS_WINDOWS else stat.S_ISDIR(info.st_mode)):
        raise ValueError('the scratch temp root changed during the turn (not a real directory): ' + str(root))
    def unreadable(error):
        names.append(os.path.relpath(error.filename, root))
    for parent, dirs, files in os.walk(root, followlinks=False, onerror=unreadable):
        for name in sorted(dirs + files):
            path = Path(parent) / name
            names.append(str(path.relative_to(root)))
            try: info = path.lstat()
            except OSError: continue
            if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                linked.append(names[-1])
        if winplat.IS_WINDOWS:   # WI-WIN W4b: os.walk enters a junction (islink is False for it); never descend a reparse point
            dirs[:] = [name for name in dirs if winplat.real_dir(os.lstat(Path(parent) / name))]
    return sorted(set(names))[:200], linked


def _fchflags_zero(fd: int) -> None:
    """Clear BSD file flags (uchg, uappnd, ...) on an open fd; this Python has no os.fchflags, so libc's fchflags is called directly."""
    if hasattr(os, 'fchflags'):
        os.fchflags(fd, 0)
        return
    import ctypes, ctypes.util
    libc = ctypes.CDLL(ctypes.util.find_library('c'), use_errno=True)
    if libc.fchflags(fd, 0) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _open_entry_nofollow(parent_fd: int, name: str, info: os.stat_result, path: str, flags: int, mode: int) -> int:
    """Open one scratch entry relative to its parent with O_NOFOLLOW (after a no-follow chmod when it is unreadable) and check it is the
    entry just stat'ed."""
    try:
        fd = os.open(name, flags | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0), dir_fd=parent_fd)
    except PermissionError:
        os.chmod(name, mode, dir_fd=parent_fd, follow_symlinks=False)
        fd = os.open(name, flags | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0), dir_fd=parent_fd)
    opened = os.fstat(fd)
    if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
        os.close(fd)
        raise OSError(errno.EBUSY, 'scratch entry changed while it was being removed', path)
    return fd


def remove_tree_nofollow(parent_fd: int, parent_path: str, name: str) -> None:
    """b296-f1b: remove `name` under `parent_fd` fd-relative and never following a link, whether or not a process survives the turn
    (R1 MEDIUM-1): every open is relative to the parent fd with O_NOFOLLOW and checked against the lstat just taken; modes and file
    flags are reset through that fd (fchmod, fchflags); a link or any other non-directory is unlinked as itself."""
    path = os.path.join(parent_path, name)
    info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode):
        if getattr(info, 'st_flags', 0) and stat.S_ISREG(info.st_mode):   # a flagged file refuses unlink
            fd = _open_entry_nofollow(parent_fd, name, info, path, os.O_RDONLY, 0o600)
            try: _fchflags_zero(fd)
            finally: os.close(fd)
        os.unlink(name, dir_fd=parent_fd)
        return
    fd = _open_entry_nofollow(parent_fd, name, info, path, os.O_RDONLY | os.O_DIRECTORY, 0o700)
    try:
        if getattr(info, 'st_flags', 0):
            _fchflags_zero(fd)
        os.fchmod(fd, 0o700)
        for child in os.listdir(fd):
            remove_tree_nofollow(fd, path, child)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent_fd)


RUN_DIR_STATE_DIRS = ('evidence', 'rounds', 'internal', 'replans')
RUN_DIR_STATE_FILES = ('plan.md', 'findings-ledger.json', 'findings-ledger.md', 'open-findings.md', 'backlog.md',
                       'delivery-report.md', 'review-report.md', 'review-comparison.md', 'usage.json', 'usage.md',
                       'scope-change-report.md', 'replan-pending.json')


def run_dir_digests(run_dir: Path, own: Path) -> dict:
    """The content of the coordinator's own files under run_dir, without this turn's `<own>.*` evidence files. state.json,
    progress.jsonl and the queue-gate files are written during a turn and are not compared; no other file there is looked at."""
    paths = [path for path in run_dir.iterdir()
             if path.name in RUN_DIR_STATE_FILES or path.name.startswith('plan-') and path.name.endswith('.md')]
    for name in RUN_DIR_STATE_DIRS:
        for parent, dirs, files in os.walk(run_dir / name, followlinks=False):
            paths += [Path(parent, child) for child in files]
            paths += [Path(parent, child) for child in dirs if Path(parent, child).is_symlink()]
    found = {}
    for path in paths:
        if path.parent == own.parent and path.name.startswith(own.name + '.'):
            continue
        try:
            if path.is_symlink():
                found[str(path)] = 'link:' + os.readlink(path)
            elif path.is_file():
                found[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            found[str(path)] = 'unreadable'
    return found


DONTASK_SHELL_SYNTAX = re.compile(r'''\$\(|`|\||&&|;|[<>]|(?:^|[\s'"(])(?:for|while|until)\s''')   # field-a L2: a loop keyword, not check-for-x or /for/


def dontask_command_hint(commands) -> str:
    """N4-b: shell syntax a Claude reviewer or gate in dontAsk mode may refuse in its one exact allowlisted Bash call."""
    shaped = [command for command in commands if DONTASK_SHELL_SYNTAX.search(command)]
    return ('WARNING: a Claude reviewer or gate runs each test/reviewer command as one exact allowlisted Bash call in dontAsk mode; '
            'command substitution, pipes, `;`, `&&`, redirection or loops in ' + '; '.join(repr(command) for command in shaped) +
            ' can be refused before it runs. Put it in a script and configure `/bin/bash /absolute/path/to/script.sh`.' +
            (' On Windows, use `bash ./script.sh`.' if winplat.IS_WINDOWS else '')) if shaped else ''


def saved_test_command_note(saved, configured) -> str:
    """v3.7.2: a resume without --test-command uses the saved command."""
    return f'NOTE: using the saved test command {saved!r}; the configured value {configured!r} is not used on resume'


def resolve_test_executable(workspace: Path, command: str) -> str:
    try:
        words = shlex.split(command)
    except ValueError as exc:
        raise ValueError('configured test command has invalid quoting: ' + str(exc)) from exc
    if not words:
        raise ValueError('configured test command is empty')

    def resolve_binary(executable: str) -> Optional[str]:
        if winplat.IS_WINDOWS and executable in ('bash', 'bash.exe', '/bin/bash'):
            return winplat.git_bash()
        if os.path.isabs(executable) or os.sep in executable or (os.altsep and os.altsep in executable):
            path = Path(executable)
            if not path.is_absolute():
                path = workspace / path
            path = path.resolve()
            if winplat.IS_WINDOWS:
                extensions = os.environ.get('PATHEXT', '.COM;.EXE;.BAT;.CMD').lower().split(';')
                return str(path) if path.is_file() and (path.suffix.lower() == '.sh' or path.suffix.lower() in extensions) else None
            return str(path) if path.is_file() and os.access(path, os.X_OK) else None
        return shutil.which(executable)

    assignment = re.compile(r'[A-Za-z_][A-Za-z0-9_]*=.*')
    if Path(words[0]).name == 'env':
        if not resolve_binary(words[0]):
            raise ValueError('configured test command launcher is missing: ' + words[0])
        tokens = words[1:]
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token == '--':
                index += 1
                break
            if token in ('-i', '--ignore-environment', '-v', '--debug'):
                index += 1
            elif token in ('-u', '--unset', '-C', '--chdir'):
                if index + 1 >= len(tokens):
                    raise ValueError('configured env command is missing an option value: ' + token)
                index += 2
            elif token.startswith('--unset=') or token.startswith('--chdir='):
                index += 1
            elif token in ('-S', '--split-string'):
                if index + 1 >= len(tokens):
                    raise ValueError('configured env command is missing a split-string value')
                tokens = shlex.split(tokens[index + 1]) + tokens[index + 2:]
                index = 0
            elif token.startswith('-'):
                raise ValueError('unsupported configured env option during test preflight: ' + token)
            elif assignment.fullmatch(token):
                index += 1
            else:
                break
        words = tokens[index:]
    while words and assignment.fullmatch(words[0]):
        words = words[1:]
    if not words:
        raise ValueError('configured test command has no executable')
    executable = words[0]
    resolved = resolve_binary(executable)
    if not resolved:
        raise ValueError('configured test executable is missing or not on PATH: ' + executable)
    return resolved


DETACH_ACTIONS = ('run', 'resume', 'reject')
DETACH_TURN = {'group': None, 'spawning': False}   # detach: the CLI turn in flight, for the SIGTERM handler


class DetachStop(BaseException):
    """detach: SIGTERM to a detached coordinator; a BaseException, so a dispatch kills its turn's process group as on Ctrl-C."""


def detach_paths(run_dir) -> tuple[Path, Path]:
    """detach: the per-user 0700 record and lock of a run dir's detached command (outside the run dir and its parent, which the
    Claude author probe watches); keyed by the resolved run dir, so relative and symlinked spellings share them."""
    root = Path(tempfile.gettempdir()).resolve() / f'paired-session-detached-{winplat.user_token()}'
    try: root.mkdir(mode=0o700)
    except FileExistsError: pass
    if not winplat.check_private_dir(root):
        raise ValueError(f'detach directory {root} must be a directory owned by this user with mode 0700')
    key = hashlib.sha256(str(Path(run_dir).expanduser().resolve()).encode()).hexdigest()[:16]
    return root / (key + '.json'), root / (key + '.lock')


def detach_holder(run_dir):
    """None when no detached command holds this run dir's lock; 'starting' while the holder has not published its own record
    (the caller marks the record `starting` under the lock, so an older run's record is never read as the holder's); else the
    holder's record. Only the lock holder writes the record."""
    if winplat.IS_WINDOWS:
        return None   # detached commands cannot exist on Windows
    record, lock = detach_paths(run_dir)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        try: data = json.loads(record.read_text(encoding='utf-8'))
        except (OSError, ValueError): return 'starting'
        ok = data.get('status') == 'running' and type(data.get('pid')) is int and type(data.get('sid')) is int
        return data if ok else 'starting'
    finally:
        os.close(fd)
    return None


def stop_turn_group(_signum=None, _frame=None):
    """detach: SIGTERM handler. Kill the turn in flight first (a stop between Popen and the dispatch's cleanup guard must not
    leave it running), then unwind like Ctrl-C: the dispatch keeps the turn active and reaps it. While a turn is being spawned
    the stop is only noted; the dispatch acts on it as soon as the group is known."""
    if DETACH_TURN['spawning']:
        DETACH_TURN['stop'] = True
        return
    if (group := DETACH_TURN['group']) is not None:
        try: os.killpg(group, signal.SIGKILL)
        except OSError: pass
    raise DetachStop()


def detach(raw_argv: list, run_dir: str) -> int:
    """FIELD-17 follow-up (docs/detach.md): a host that ends its turn signals the process group it started (Claude Code: SIGTERM)
    or kills the command (Codex: SIGKILL). setsid() and a second fork leave that tree; the grandchild runs the same command and
    records its exit code. Nothing else changes: lease, active/uncertain turns, cleanup and every check are those of a plain run."""
    if winplat.IS_WINDOWS:
        raise ValueError('--detach is not supported on Windows')
    record, lock = detach_paths(run_dir)
    lock_fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)   # inherited by the grandchild, which keeps it until it exits
    except BlockingIOError:
        os.close(lock_fd)
        held = detach_holder(run_dir)
        print(f"REFUSED: a detached command for this run dir is still running (pid {held.get('pid') if isinstance(held, dict) else held}); "
              'poll `status --brief` or use `stop`')
        return 2
    try:   # under the lock: an older run's record must never be read as this command's
        atomic_json(record, {'status': 'starting', 'since': time.time()})
    except OSError as exc:
        os.close(lock_fd)
        print('REFUSED: cannot write the detach record: ' + str(exc))
        return 2
    log = record.with_name(record.stem + time.strftime('-%Y%m%dT%H%M%S.log'))
    argv = [arg for arg in raw_argv if arg != '--detach']
    sys.stdout.flush(); sys.stderr.flush()
    ready, ready_w = os.pipe()
    if (child := os.fork()):
        os.close(ready_w); os.close(lock_fd)
        answer = b''
        while (chunk := os.read(ready, 4096)): answer += chunk
        os.close(ready)
        os.waitpid(child, 0)
        if not answer.startswith(b'ok '):
            print('REFUSED: the detached command did not start: ' + (answer.decode(errors='replace') or 'no answer'))
            return 2
        print(f'DETACHED: pid {answer[3:].decode()}; log {log}; wait until pid {answer[3:].decode()} has exited '
              f'(record {record} then reads "exited" with the exit code), then read the last line of its log '
              'and `status --brief`; stop with `stop`')
        return 0
    os.close(ready)
    try:
        os.setsid()
        if os.fork():
            os._exit(0)
        out = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.dup2(os.open(os.devnull, os.O_RDONLY), 0); os.dup2(out, 1); os.dup2(out, 2)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, stop_turn_group)
        atomic_json(record, {'pid': os.getpid(), 'sid': os.getsid(0), 'run_dir': str(Path(run_dir).expanduser().resolve()),
                             'argv': argv, 'log': str(log), 'status': 'running', 'started': time.time()})
    except BaseException as exc:   # the caller reports it; nothing has run
        os.write(ready_w, f'{type(exc).__name__}: {exc}'.encode()); os._exit(2)
    os.write(ready_w, f'ok {os.getpid()}'.encode()); os.close(ready_w)
    code = 1
    try:
        code = main(argv)
    except DetachStop:
        print('STOPPED: `stop` ended this detached command; use resume to continue a quota wait. If a turn was interrupted, '
              'check its process group, then resume --retry-uncertain or abort')
        code = 130
    except BaseException:
        traceback.print_exc()
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)   # the stop has been taken; finish the record
        sys.stdout.flush(); sys.stderr.flush()
        try: atomic_json(record, {**json.loads(record.read_text(encoding='utf-8')), 'status': 'exited', 'exit_code': code, 'ended': time.time()})
        finally: os._exit(code)


def stop_detached(run_dir: str, wait: float = 60) -> int:
    """detach: SIGTERM to this run dir's detached coordinator, then wait until it has exited (it kills its turn's group first)."""
    record, _ = detach_paths(run_dir)
    held = detach_holder(run_dir)
    if held is None:
        print('NOTE: no detached command is running for this run dir')
        return 0
    if held == 'starting':
        print('HOLD: a detached command for this run dir is starting; retry stop in a moment')
        return 2
    pid = held['pid']
    try:   # the recorded session id guards against a pid reused after the holder exited between the read and the signal
        if os.getsid(pid) != held['sid']: raise ProcessLookupError(pid)
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass   # it exited on its own (a reused pid is never signalled); wait for its lock below
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and detach_holder(run_dir) is not None:
        time.sleep(0.2)
    if detach_holder(run_dir) is not None:
        print(f'HOLD: the detached command (pid {pid}) has not exited after {wait:.0f} s; check it before acting on this run')
        return 2
    print(f"STOPPED: detached command pid {pid} exited (exit {json.loads(record.read_text(encoding='utf-8')).get('exit_code')})")
    return 0


@contextmanager
def run_lease(run_dir: Path):
    """Allow only one live coordinator process to mutate a run directory."""
    root = Path(run_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / '.coordinator.lock'
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(lock_path, flags, 0o600)
    except OSError as exc:
        raise RunLeaseError('cannot open coordinator lease: ' + str(exc)) from exc
    acquired = False
    try:
        info = os.fstat(fd)
        if (not winplat.private_file_ok(info) if winplat.IS_WINDOWS else not stat.S_ISREG(info.st_mode)):
            raise RunLeaseError('coordinator lease path is not a regular file')
        try:
            winplat.lock_exclusive(fd)
            acquired = True
        except BlockingIOError as exc:
            if winplat.IS_WINDOWS:
                owner = winplat.read_holder(fd, 1024)
            else:
                os.lseek(fd, 0, os.SEEK_SET)
                owner = os.read(fd, 1024).decode('utf-8', 'replace').strip()
            detail = ''
            if owner:
                try:
                    details = json.loads(owner)
                    detail = f" (owner pid {details.get('pid', 'unknown')})"
                except json.JSONDecodeError:
                    detail = ''
            raise RunLeaseError('another coordinator currently owns this run' + detail) from exc
        payload = json.dumps({'pid': os.getpid(), 'started_at': datetime.now().astimezone().isoformat()})
        if winplat.IS_WINDOWS:
            winplat.write_holder(fd, payload)
        else:
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, payload.encode('utf-8'))
            os.fsync(fd)
        yield
    finally:
        if acquired:
            winplat.unlock(fd)
        os.close(fd)


def _workspace_lease_temp_roots() -> tuple[Path, ...]:
    if parent := os.environ.get('PAIRED_SESSION_INTERNAL_TEST_SCRATCH_PARENT'):
        return (Path(parent).resolve(),)
    # Real coordinators must agree on the same lease path even when their TMPDIR values differ.
    roots = (winplat.temp_root(),) if winplat.IS_WINDOWS else (Path('/tmp'), Path('/var/tmp'), Path(tempfile.gettempdir()))
    return tuple(dict.fromkeys(root.expanduser().resolve() for root in roots))


def workspace_lease_path(workspace: Path) -> Path:
    """Return a per-user lock path keyed by the resolved workspace's filesystem identity."""
    root = Path(workspace).expanduser().resolve()
    try:
        identity = root.stat()
    except OSError as exc:
        raise RunLeaseError('cannot stat workspace for lease key: ' + str(exc)) from exc
    uid = winplat.user_token()
    for temp_root in _workspace_lease_temp_roots():
        lock_dir = temp_root / f'paired-session-workspace-leases-{uid}'
        try:
            lock_dir.relative_to(root)
        except ValueError:
            pass
        else:
            continue
        identity_key = f'{identity.st_dev}:{identity.st_ino}'
        key = hashlib.sha256(identity_key.encode('ascii')).hexdigest()
        return lock_dir / (key + '.lock')
    raise RunLeaseError('cannot locate workspace lease outside the product workspace')


def open_private_lock(lock_path: Path, what: str) -> int:
    """Open a per-user lock file in its private directory, refusing anything another user could own or replace."""
    lock_dir = lock_path.parent
    try:
        lock_dir.mkdir(mode=0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        raise RunLeaseError(f'cannot create {what} directory: ' + str(exc)) from exc
    try:
        private = winplat.check_private_dir(lock_dir)
    except OSError as exc:
        raise RunLeaseError(f'cannot inspect {what} directory: ' + str(exc)) from exc
    if not private:
        raise RunLeaseError(f'{what} directory is not a private directory owned by this user')

    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(lock_path, flags, 0o600)
    except OSError as exc:
        raise RunLeaseError(f'cannot open {what}: ' + str(exc)) from exc
    try:
        info = os.fstat(fd)
        if (not winplat.private_file_ok(info) if winplat.IS_WINDOWS else
                (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                 or stat.S_IMODE(info.st_mode) & 0o077)):
            raise RunLeaseError(f'{what} path is not a private regular file owned by this user')
    except BaseException:
        os.close(fd)
        raise
    return fd


def host_test_lock_path() -> Path:
    """One lock for all host test runs of this user on this machine, beside the workspace leases."""
    return _workspace_lease_temp_roots()[0] / f'paired-session-workspace-leases-{winplat.user_token()}' / 'host-test.lock'


@contextmanager
def workspace_lease(workspace: Path, run_dir: Path):
    """Allow only one mutating coordinator across run directories for a workspace."""
    root = Path(workspace).expanduser().resolve()
    lock_path = workspace_lease_path(root)
    fd = open_private_lock(lock_path, 'workspace lease')
    acquired = False
    try:
        try:
            winplat.lock_exclusive(fd)
            acquired = True
        except BlockingIOError as exc:
            if winplat.IS_WINDOWS:
                owner = winplat.read_holder(fd, 4096)
            else:
                os.lseek(fd, 0, os.SEEK_SET)
                owner = os.read(fd, 4096).decode('utf-8', 'replace').strip()
            try:
                details = json.loads(owner)
            except (json.JSONDecodeError, TypeError):
                details = {}
            pid = details.get('pid', 'unknown')
            holder_run_dir = details.get('run_dir', 'unknown')
            raise RunLeaseError(
                'another coordinator currently owns this workspace '
                f'(owner pid {pid}, run_dir {holder_run_dir})') from exc
        payload = json.dumps({
            'pid': os.getpid(), 'run_dir': str(Path(run_dir).expanduser().resolve()),
            'workspace': str(root), 'started_at': datetime.now().astimezone().isoformat(),
        })
        if winplat.IS_WINDOWS:
            winplat.write_holder(fd, payload)
        else:
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, payload.encode('utf-8'))
            os.fsync(fd)
        yield
    finally:
        if acquired:
            winplat.unlock(fd)
        os.close(fd)


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    with temp.open('w', encoding='utf-8', newline='') as handle:   # WI-WIN: LF bytes on every platform
        json.dump(value, handle, indent=2, ensure_ascii=False)
        handle.write('\n')
        handle.flush()
        os.fsync(handle.fileno())
    winplat.replace(temp, path)
    winplat.fsync_dir(path.parent)


def atomic_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    with temp.open('w', encoding='utf-8', newline='') as handle:   # WI-WIN: preserve the caller's line endings
        handle.write(value)
        handle.flush()
        os.fsync(handle.fileno())
    winplat.replace(temp, path)
    winplat.fsync_dir(path.parent)


def _control_file_digest(path: Path) -> str:
    """One control file: its bytes (and link target), or a fixed marker when it is missing, unreadable or not a regular file."""
    try:
        link = 'LINK:' + os.readlink(path) + ':' if path.is_symlink() else ''
        if path.is_file(): return link + hashlib.sha256(path.read_bytes()).hexdigest()
        return link + ('NONREGULAR' if path.exists() else 'MISSING')
    except OSError as exc: return 'UNREADABLE:' + str(exc.errno)


def git_control_state(workspace: Path, dirs=None) -> tuple[list[Path], dict]:
    """K1: the single wrapper: any exception taking the control state becomes the marker the drive loop turns into a HOLD."""
    try: return _git_control_state(workspace, dirs)
    except Exception as exc: return dirs or [], {'!unreadable': f'{type(exc).__name__}: {exc}'}

@candidate_tree.in_filter_scope
def _git_control_state(workspace: Path, dirs=None) -> tuple[list[Path], dict]:
    """D1: sha256 of the git control files an author could write: config, hooks/*, info/attributes (missing = a marker)."""
    if dirs is None:
        proc = candidate_tree.run_bounded(candidate_tree.git_command('rev-parse', '--absolute-git-dir', '--git-common-dir', cwd=workspace), cwd=workspace, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', timeout=10)
        dirs = list(dict.fromkeys(workspace / line for line in proc.stdout.splitlines() if line)) if proc.returncode == 0 else []
    digest = {}
    if (workspace / '.git').is_file(): digest['.git'] = _control_file_digest(workspace / '.git')
    for root in dirs:
        for path in [root / 'config', root / 'config.worktree', root / 'info' / 'attributes', *sorted((root / 'hooks').rglob('*'))]:
            digest[str(path)] = _control_file_digest(path)   # a link is hashed by its target's bytes too
    if bad := [k for k, v in digest.items() if v.endswith('NONREGULAR') and not k.endswith('/hooks') and '/hooks/' not in k]: digest['!unreadable'] = 'non-regular control file ' + ', '.join(bad); return dirs, digest   # a FIFO/device/directory config or info/attributes: no git call may read it
    for scope in ('--local', '--worktree', '--global', '--system'):   # the effective config of every scope, so a file pulled in by [include] is covered
        try: proc = candidate_tree.run_bounded(candidate_tree.git_command('config', scope, '--includes', '--list', '-z', '--show-origin', cwd=workspace), cwd=workspace, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        except Exception as exc: digest['effective-config' + scope] = 'UNAVAILABLE: ' + str(exc); continue   # a changed config that git cannot be called under still HOLDs
        digest['effective-config' + scope] = hashlib.sha256(proc.stdout + bytes([proc.returncode])).hexdigest()
    return dirs, digest
def git_head_state(workspace: Path) -> list:
    """D-EFF git guard: the commit HEAD names and the branch it is on (empty when detached or unborn)."""
    return [candidate_tree.run_bounded(candidate_tree.git_command(*args, cwd=workspace), cwd=workspace, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, text=True, encoding='utf-8').stdout.strip()
            for args in (('rev-parse', '--verify', '-q', 'HEAD'), ('symbolic-ref', '-q', 'HEAD'))]


@candidate_tree.in_filter_scope
def git_snapshot(workspace: Path) -> tuple[str, list[list[str]]]:
    """Digest tracked + untracked non-ignored files; symlinks hash their target. rel210-fixA: an executable file (git mode
    100755, the owner execute bit as git reads it) is 'exec:<sha256>', so every stage binding and the read-only check see a mode change."""
    proc = candidate_tree.run_bounded(
        candidate_tree.git_command('ls-files', '-co', '--exclude-standard', '-z', cwd=workspace), cwd=workspace,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if proc.returncode:
        raise RuntimeError('git ls-files failed: ' + proc.stderr.decode(errors='replace').strip())
    manifest: list[list[str]] = []
    names = sorted(x for x in proc.stdout.decode(errors='surrogateescape').split('\0') if x)
    modes = candidate_tree.windows_git_modes(workspace) if winplat.IS_WINDOWS else {}
    for name in names:
        path = workspace / name
        if path.is_symlink():
            value = 'link:' + os.readlink(path)
        elif winplat.IS_WINDOWS and modes.get(name) == '120000' and path.is_file():
            value = 'link:' + path.read_bytes().decode('utf-8', 'surrogateescape')
        elif path.is_file():
            value = hashlib.sha256(path.read_bytes()).hexdigest()
            if (modes.get(name, '100644') == '100755' if winplat.IS_WINDOWS else path.stat().st_mode & stat.S_IXUSR): value = 'exec:' + value
        else:
            value = 'missing'
        manifest.append([name, value])
    digest = hashlib.sha256(json.dumps(manifest, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    return digest, manifest


def uncommitted_cause(state: dict) -> str:
    """FIELD-25: why an accept left files uncommitted: auto_commit off, a defaulted auto_commit its checks refused, or
    lifecycle off with auto_commit true."""
    config = state.get('config') or {}
    if config.get('lifecycle_mode') == 'off' and config.get('auto_commit'):   # V312: off ignores a frozen auto_commit true
        return 'lifecycle off never commits'
    reason = ((state.get('acceptance') or {}).get('delivery') or {}).get('commit_skipped')
    return f'auto_commit skipped: {reason}' if reason else 'auto_commit off'


class DefaultTestCommand(str):
    """D09 §3: the parser's `npm test` default, told apart from a test command the CLI or a profile set explicitly."""


def next_intent_command(raw_argv: list, digest: str, scripts: Optional[Path] = None) -> str:
    """FIELD-25: the operator's accept/reject command with --intent-only dropped and --expect DIGEST added, ready to run;
    the two steps and the digest binding stay."""
    rest, skip = [], False
    for arg in raw_argv:
        if skip: skip = False
        elif arg == '--expect': skip = True
        elif arg != '--intent-only' and not arg.startswith('--expect='): rest.append(arg)
    return operator_command_line([str(Path(__file__).resolve().parents[1] / 'bin' / 'paired-session'), *rest, '--expect', digest],
                                 scripts)


def operator_command_line(argv: list, scripts: Optional[Path] = None) -> str:
    """A command to paste, `argv[0]` being bin/paired-session. POSIX: the script itself. Windows cannot start an extensionless
    script, so it goes through the documented Python launcher, quoted to read the same in PowerShell and Git Bash. An argument
    neither quoting hands over unchanged (PowerShell drops a double quote on its way to a program) goes, with the whole
    command, into a small launcher script under `scripts`, and the line only names that script."""
    if not winplat.IS_WINDOWS:
        return shlex.join(argv)

    def word(text: str) -> Optional[str]:
        if re.fullmatch(r'[A-Za-z0-9_./=-]+', text):
            return text
        if not text or '"' in text or '\n' in text or (text.endswith('\\') and ' ' in text):
            return None
        if "'" not in text:
            return f"'{text}'"
        return None if any(char in text for char in '$`') else f'"{text}"'

    words = [word(text) for text in argv]
    if None in words and scripts is not None:
        body = ('# Written by the coordinator: an argument of this command cannot pass through PowerShell unchanged.\n'
                f'import runpy, sys\nsys.argv = {argv!r}\nrunpy.run_path(sys.argv[0], run_name="__main__")\n')
        path = scripts / f'operator-command-{hashlib.sha256(body.encode()).hexdigest()[:12]}.py'
        atomic_text(path, body)
        words = [word(str(path))]
    launcher = 'python' if shutil.which('python') else 'py -3'
    return ' '.join([launcher, '-X', 'utf8', *(each or "'" + text.replace("'", "''") + "'" for each, text in zip(words, argv))])


INITIAL_CHANGE_HEADING = '## Initial change (as the run was created; later fixes make it stale)\n\n'


def review_scope_path(name: str) -> str:
    """LG1-e: one unambiguous line per path in the review scope. A name with a tab, newline, other control character,
    backslash, leading quote or non-UTF-8 byte (surrogateescape, shown as \\udcXX) is written as an ASCII JSON string;
    any other name as is."""
    if name.isprintable() and '\\' not in name and not name.startswith('"'):
        return name
    return json.dumps(name)


def directory_digest(root: Path) -> str:
    manifest = []
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            value = 'link:' + os.readlink(path)
        elif path.is_file():
            value = hashlib.sha256(path.read_bytes()).hexdigest()
        else:
            continue
        manifest.append([str(path.relative_to(root)), value])
    return hashlib.sha256(json.dumps(manifest, separators=(',', ':')).encode()).hexdigest()


# WI-WIN W11: applies to both providers on every platform; tests shorten the grace.
EXIT_AFTER_COMPLETION_GRACE_SECONDS = 60
ROLE_WAIT_STEP_SECONDS = 0.25


def wait_role_turn(process, prompt: bytes, stdout_path: Path, timeout_seconds: float,
                   receipt: dict, job=None) -> None:
    """Feed stdin independently of timed waits, and incrementally tail terminal JSONL rows."""
    def feed_prompt():
        try:
            process.stdin.write(prompt)
        except (OSError, ValueError):   # exited child or cleanup already closed the pipe
            pass
        finally:
            try:
                process.stdin.close()
            except (OSError, ValueError):
                pass

    # A blocked pipe write must neither block timeout handling nor keep the coordinator alive.
    writer = threading.Thread(target=feed_prompt, daemon=True)
    writer.start()
    deadline = time.monotonic() + timeout_seconds
    completed_at = None
    offset, buffered = 0, b''
    terminal_types = {'turn.completed', 'turn.failed'} if receipt['vendor'] == 'codex' else {'result'}
    terminal_key = 'event' if receipt['vendor'] == 'gemini' else 'type'   # ADR-21 G7: agy rows carry `event`
    with stdout_path.open('rb') as stream:
        while True:
            now = time.monotonic()
            remaining = (completed_at + EXIT_AFTER_COMPLETION_GRACE_SECONDS - now
                         if completed_at is not None else deadline - now)
            if remaining <= 0:
                if completed_at is None:
                    raise subprocess.TimeoutExpired(process.args if hasattr(process, 'args') else 'role CLI', timeout_seconds)
                try:
                    winplat.kill_group(process.pid, job)
                except OSError:
                    pass
                process.wait()
                writer.join(timeout=1)
                waited = round(time.monotonic() - completed_at, 3)
                receipt['exit_after_completion'] = {'waited_s': waited, 'killed': True,
                                                    'terminal_type': terminal_type}
                message = (f"NOTE: {receipt['role']} CLI did not exit {waited:g} s after its turn completed; "
                           + ("ended it; processing the turn failure" if terminal_type == 'turn.failed'
                            else "ended it and kept the turn's answer"))
                if winplat.IS_WINDOWS and receipt['vendor'] == 'codex':
                    message += (' (a wedged Codex sandbox helper can keep sandboxed commands from returning; '
                                'restarting Windows clears it)')
                print(message)
                return
            try:
                process.wait(timeout=min(ROLE_WAIT_STEP_SECONDS, remaining))
                writer.join(timeout=1)
                return
            except subprocess.TimeoutExpired:
                pass
            if completed_at is None:
                stream.seek(offset)
                data = stream.read()
                offset += len(data)
                chunks = (buffered + data).split(b'\n')
                buffered = chunks.pop()
                for raw in chunks:
                    try:
                        row = json.loads(raw)
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if isinstance(row, dict) and row.get(terminal_key) in terminal_types:
                        terminal_type = row[terminal_key]
                        completed_at = time.monotonic()
                        break


def read_json_lines(path: Path) -> list[dict]:
    rows = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        try:
            value = json.loads(line)
            if isinstance(value, dict):
                rows.append(value)
        except json.JSONDecodeError:
            continue
    return rows


def raise_subagent_final_output(requests: list[dict], row: dict) -> bool:
    """V321-SUB r2: forwarded subagent rows carry the usage snapshot of their request's start, so the output of the subagent's
    last request is too low. The Agent tool_result row's tool_use_result.usage is that last request's final usage: raise the
    last subagent request under the same Agent tool_use id (and with the same input) to its output. Never adds a request;
    re-reading the row changes nothing. Returns whether a value changed."""
    content = (row.get('message') or {}).get('content') if row.get('type') == 'user' else None
    ids = ([block.get('tool_use_id') for block in content if isinstance(block, dict) and block.get('type') == 'tool_result']
           if isinstance(content, list) else [])
    result = row.get('tool_use_result')
    use = result.get('usage') if isinstance(result, dict) else None
    if len(ids) != 1 or not ids[0] or not isinstance(use, dict) or type(use.get('output_tokens')) is not int:
        return False
    under = [request for request in requests
             if request.get('source') == 'subagent-message' and request.get('parent_tool_use_id') == ids[0]]
    if not under or under[-1]['input'] != (use.get('input_tokens', 0) + use.get('cache_creation_input_tokens', 0)
                                           + use.get('cache_read_input_tokens', 0)):
        return False
    if use['output_tokens'] <= under[-1]['output']:
        return False
    under[-1]['output'] = use['output_tokens']
    return True


def reported_provider_model(vendor: str, path: Path) -> tuple[Optional[str], Optional[str]]:
    """Read only the top-level provider model identity from a valid CLI stream."""
    try:
        lines = path.read_text(encoding='utf-8', errors='strict').splitlines()
        rows = [json.loads(line) for line in lines if line.strip()]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, None
    if not all(isinstance(row, dict) for row in rows):
        return None, None
    candidates = []
    for row in rows:
        if vendor == 'codex':
            if row.get('type') in ('thread.started', 'turn.started'):
                model = row.get('model') or row.get('turn', {}).get('model')
                if isinstance(model, str) and model:
                    candidates.append((model, row.get('type')))
        elif vendor == 'claude':
            if row.get('type') == 'system' and row.get('subtype') == 'init':
                model = row.get('model')
                if isinstance(model, str) and model:
                    candidates.append((model, 'session-init'))
            elif row.get('type') == 'stream_event' and not row.get('parent_tool_use_id'):
                event = row.get('event', {})
                if event.get('type') == 'message_start':
                    model = event.get('message', {}).get('model')
                    if isinstance(model, str) and model:
                        candidates.append((model, 'message_start'))
            elif row.get('type') == 'assistant' and not row.get('parent_tool_use_id'):
                model = row.get('message', {}).get('model')
                if isinstance(model, str) and model:
                    candidates.append((model, 'assistant'))
        elif vendor == 'gemini':   # ADR-21 G7
            if row.get('event') == 'init' and isinstance(row.get('init'), dict):
                model = row['init'].get('model')
                if isinstance(model, str) and model:
                    candidates.append((model, 'init'))
    real = [(model, source) for model, source in candidates if model != '<synthetic>']
    if not real or len({model for model, _ in real}) != 1:
        return None, None
    return real[0]


def model_identity_status(requested: str, reported: Optional[str]) -> str:
    if not requested or not reported or reported == '<synthetic>':
        return 'UNREPORTED'
    if (reported == requested or
            re.fullmatch(re.escape(requested) + r'-(?:\d{8}|\d{4}-\d{2}-\d{2})', reported)):
        return 'MATCH'
    return 'MISMATCH'


class UnusableReply(ValueError):
    """A completed turn whose reply does not decode to a JSON object (WI-GATE1 R3 F13: the gate's one re-dispatch covers this,
    never a timeout or a failed turn)."""


def unwrap_json(value: str) -> dict:
    text = value.strip()
    if text.startswith('```'):
        text = '\n'.join(text.splitlines()[1:-1])
    try:
        result = json.loads(text)
    except json.JSONDecodeError as exc:
        raise UnusableReply(str(exc)) from exc
    if not isinstance(result, dict):
        raise UnusableReply('structured output is not an object')
    return result


def shell_wrapped(argv: list) -> Optional[str]:
    """The command inside a `sh|bash|zsh -c|-lc <cmd>` wrapper argv; None when argv is no such wrapper. WI-WIN W4c: on Windows
    first the PowerShell and Git Bash wrappers Codex uses there (winplat.windows_wrapped_command)."""
    if winplat.IS_WINDOWS and (inner := winplat.windows_wrapped_command(argv)) is not None:
        return inner
    if len(argv) == 3 and argv[0].endswith(('sh', 'bash', 'zsh')) and argv[1] in ('-c', '-lc'):
        return argv[2]
    return None


def unwrap_command(raw_command: str) -> str:
    """A Codex command event's command without its shell wrapper; the raw command when it has none or cannot be split.
    W4c: on Windows a line POSIX quoting does not split into a known wrapper is split as a Windows command line too."""
    try:
        inner = shell_wrapped(shlex.split(raw_command))
    except ValueError:
        inner = None
    if inner is None and winplat.IS_WINDOWS:
        inner = winplat.windows_wrapped_command(winplat.windows_split(raw_command))
    return raw_command if inner is None else inner


def observed_events(vendor: str, rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return actual commands and all observed tool calls from a CLI event stream."""
    commands, calls = [], []
    if vendor == 'codex':
        started = {}   # FIELD-20: a command started but never completed (still running or killed when the turn ended)
        for row in rows:
            item = row.get('item', {})
            if row.get('type') == 'item.started' and item.get('type') == 'command_execution' and item.get('id') is not None:
                started[item['id']] = item
                continue
            if row.get('type') != 'item.completed':
                continue
            started.pop(item.get('id'), None)
            if item.get('type') == 'command_execution':
                raw_command = item.get('command', '')
                exit_code = item.get('exit_code')
                command = unwrap_command(raw_command)
                workdir = next((item[k] for k in ('workdir', 'cwd') if isinstance(item.get(k), str)), None)   # v297-eg-wire: kept, not dropped
                call = {'tool': 'command_execution', 'input': {'command': command, **({'workdir': workdir} if workdir else {})},
                        'error': type(exit_code) is int and exit_code != 0}
                calls.append(call)
                commands.append({'command': command, 'raw_command': raw_command,
                                 'exit_code': exit_code, 'error': type(exit_code) is int and exit_code != 0,
                                 'output': item.get('aggregated_output', ''), 'source': 'command_execution'})
            elif item.get('type') == 'file_change':
                calls.append({'tool': 'file_change', 'input': {'changes': item.get('changes', [])},
                              'error': item.get('status') != 'completed'})
        for item in started.values():
            raw_command = item.get('command', '')
            command = unwrap_command(raw_command)
            calls.append({'tool': 'command_execution', 'input': {'command': command}, 'error': None})
            commands.append({'command': command, 'raw_command': raw_command, 'exit_code': None, 'error': False,
                             'output': item.get('aggregated_output', ''), 'source': 'command_execution',
                             'evidence_kind': 'started; no exit status when the turn ended'})
        return commands, calls
    if vendor == 'gemini':   # ADR-21 G7: agy tool steps; a step's last update wins (ACTIVE, then DONE or ERROR)
        steps = {}
        for row in rows:
            step = row.get('step_update')
            if row.get('event') == 'step_update' and isinstance(step, dict) and step.get('step_type') == 'tool':
                steps[step.get('step_index')] = step
        for step in steps.values():
            info = step.get('tool_info') if isinstance(step.get('tool_info'), dict) else {}
            given = info.get('parameters') if isinstance(info.get('parameters'), dict) else {}
            output = info.get('output') if isinstance(info.get('output'), str) else ''
            done = step.get('state') in ('DONE', 'ERROR')
            if step.get('tool_name') != 'run_command':   # other tools reach the evidence guard under their agy names
                calls.append({'tool': step.get('tool_name', ''), 'input': given, 'error': step.get('state') == 'ERROR' if done else None})
                continue
            command = given.get('CommandLine', '')
            exit_code = int(found.group(1)) if (found := GEMINI_EXIT_RE.search(output.split('\nCommand output:', 1)[0])) else None   # the header only, never the command's own output
            error = step.get('state') == 'ERROR' or (exit_code is not None and exit_code != 0)
            calls.append({'tool': 'command_execution', 'input': {'command': command}, 'error': error if done else None})
            commands.append({'command': command, 'exit_code': exit_code, 'error': error, 'output': output, 'source': 'run_command',
                             **({} if done else {'evidence_kind': 'started; no exit status when the turn ended'})})
        return commands, calls
    pending = {}
    for row in rows:
        # V321-SUB: a forwarded subagent message may carry its content as one string; only content blocks are read.
        # V322-DENY: only assistant and user rows are read; a system permission_denied row's message is a string.
        if row.get('type') not in ('assistant', 'user'):
            continue
        message = row.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        blocks = [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []
        if row.get('type') == 'assistant':
            for block in blocks:
                if block.get('type') == 'tool_use':
                    pending[block.get('id')] = {'tool': block.get('name', ''),
                                                'input': block.get('input', {}), 'error': None}
        elif row.get('type') == 'user':
            for block in blocks:
                if block.get('type') != 'tool_result' or block.get('tool_use_id') not in pending:
                    continue
                call = pending.pop(block['tool_use_id'])
                call['error'] = bool(block.get('is_error'))
                call['output'] = block.get('content', '') if isinstance(block.get('content', ''), str) else ''
                calls.append(call)
                if call['tool'] == 'Bash':
                    commands.append({'command': call['input'].get('command', ''),
                                     'exit_code': -1 if call['error'] else 0,
                                     'error': call['error'], 'output': call['output'],
                                     'source': 'Bash tool_use/tool_result'})
    calls.extend(pending.values())
    return commands, calls


def command_invokes_test(command: str, configured: str) -> bool:
    """Only the exact configured command counts; whitespace at its edges is irrelevant."""
    return bool(configured and configured.strip()) and command.strip() == configured.strip()   # None: a no-test report run


def inherited_test_run(row: dict, configured: str, known=()) -> Optional[dict]:
    """WI-KIF: a completed run of the configured test whose only failing tests are declared known failures, as
    known_failures.inherited describes it; None without a declaration, for another command, an unfinished or a timed-out run."""
    if (not known or not command_invokes_test(row.get('command', ''), configured) or command_not_completed(row)
            or TOOL_TIMEOUT_RE.match(str(row.get('output') or ''))):
        return None
    return known_failures.inherited(row, known)


def observed_test_succeeded(row: dict, configured: str, known=()) -> bool:
    if row.get('error') or row.get('exit_code') != 0 or not command_invokes_test(row.get('command', ''), configured):
        return bool(inherited_test_run(row, configured, known))
    output = str(row.get('output', ''))
    failure = re.search(r'(?im)^(FAILED(?:\s|$)|FAILURES!|npm ERR!|not ok(?:\s|$))', output)
    return failure is None


SECRET_ENV_NAME = re.compile(r'(TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|ACCESS_KEY|PRIVATE_KEY|CREDENTIAL|AUTH|(?:^|_)(?:KEY|PASS|PWD)(?:_|$))', re.I)


# denied to Claude roles whether or not they are set
ALWAYS_DENIED_ENV_NAMES = frozenset({
    'ANTHROPIC_API_KEY', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN', 'GH_TOKEN', 'GITHUB_TOKEN',
    'GITLAB_TOKEN', 'NPM_TOKEN', 'PYPI_TOKEN', 'DOCKER_PASSWORD', 'SSH_AUTH_SOCK',
})


def secret_env_names_present() -> list:
    return sorted(name for name in os.environ if SECRET_ENV_NAME.search(name))


def configured_command_issue(workspace: Path, run_dir: Path, commands: list) -> Optional[str]:
    """A configured test or reviewer command that names the run's own evidence or rounds folder is refused before any model
    turn: absolute, resolved or relative to the workspace."""
    spell = (lambda text: text.replace('\\', '/').casefold()) if winplat.IS_WINDOWS else (lambda text: text)
    for command in commands:
        for name, label in (('evidence', 'evidence directory'), ('rounds', 'review output directory')):
            root = Path(run_dir) / name
            spellings = {str(root), str(root.resolve())}
            try: spellings.add(os.path.relpath(root.resolve(), Path(workspace).resolve()))
            except ValueError: pass   # Windows: another drive has no relative spelling
            if any(re.search(r'(?<![\w-])' + re.escape(spell(each)) + r'(?![\w.-])', spell(command)) for each in spellings):
                return (f'configured command {command!r} names a protected path ({label}); keep its operands and output paths '
                        'outside the run directory')
    return None


def review_pr_pins(path: str, workspace: Path, head: Optional[str], base: Optional[str]) -> dict:
    """LG2-c: the JSON `scripts/materialize_pr.py --root` printed, as the report's pins (review-pr-port.md §2.5); it must
    describe this run: the clone is the workspace, its head is HEAD and its merge base is the review base."""
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        pins = {'Target repository': data.get('repository') or data['target_url'], 'PR URL': data.get('url'),
                'Head': data['head']['oid'], 'Base (pinned)': data['base']['oid'], 'Merge base': data['merge_base']}
        clone = Path(data['workspace']).resolve()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f'--review-pr-pins cannot be read: {exc}') from exc
    if clone != workspace.resolve() or pins['Head'] != head or pins['Merge base'] != base:
        raise ValueError('--review-pr-pins does not describe this run: the workspace, HEAD and --base must be the '
                         'materialized clone, its head and its merge base')
    return {label: value for label, value in pins.items() if value}


def saved_no_test(config) -> bool:
    """LG2-b2: a report run created with --no-test-command froze test_command as null."""
    return isinstance(config, dict) and bool(config.get('review_report')) and 'test_command' in config and config['test_command'] is None


def _saved_configured_commands(run_dir: Path) -> list:
    """A restored run's saved test, reviewer and work-item reviewer commands, for admission (args keep the CLI defaults until the
    Coordinator restores the saved config); an unreadable state adds none, and the Coordinator reports it itself."""
    try: config = json.loads((run_dir / 'state.json').read_text(encoding='utf-8'))['config']
    except (OSError, ValueError, KeyError, TypeError): return []
    if not isinstance(config, dict): return []
    found = [config.get('test_command'), *[c for key in ('reviewer_command', 'workitem_reviewer_commands')
                                           for c in (config.get(key) if isinstance(config.get(key), list) else [])]]
    return [command for command in found if isinstance(command, str)]


def verified_claims_schema() -> dict:
    return {'type': 'array', 'items': {'type': 'object', 'properties': {
        'claim': {'type': 'string', 'minLength': 1},
        'file': {'type': 'string', 'minLength': 1},
        'line': {'type': 'integer', 'minimum': 1},
    }, 'required': ['claim', 'file', 'line'], 'additionalProperties': False}}


def verified_claims_error(answer: dict) -> str:
    claims = answer.get('verified_claims')
    if not isinstance(claims, list):
        return 'verified_claims must be an array'
    for claim in claims:
        if (not isinstance(claim, dict) or set(claim) != {'claim', 'file', 'line'} or
                not isinstance(claim['claim'], str) or not claim['claim'].strip() or
                not isinstance(claim['file'], str) or not claim['file'].strip() or
                type(claim['line']) is not int or claim['line'] < 1):
            return 'verified_claims entries require nonempty claim/file and a positive integer line'
    if str(answer.get('status') or answer.get('verdict') or '').lower() in ('approve', 'pass') and not claims:
        return 'approval requires nonempty verified_claims'
    return ''


def review_schema(statuses=('REVISE', 'APPROVE', 'HOLD'), verified=True, confirm_shadow=False, scoped=False) -> dict:
    finding = {'type': 'object', 'properties': {
        'severity': {'type': 'string', 'enum': sorted(ADVISORY_REVIEW_SEVERITIES | BLOCKING_REVIEW_SEVERITIES)},
        'file': {'type': 'string'}, 'summary': {'type': 'string'},
        'failure_scenario': {'type': 'string'}, 'security': {'type': 'boolean'},
        'category': {'type': 'string', 'enum': list(FINDING_CATEGORIES)},   # WI-GATE1 S3: the blocking threshold
        'reachability': {'type': 'string'},
    }, 'required': ['severity', 'file', 'summary', 'failure_scenario', 'security', 'category', 'reachability'],
        'additionalProperties': False}
    if scoped:
        finding['properties']['context_reachability'] = {'type': 'string', 'enum': list(CONTEXT_REACHABILITY)}
        finding['required'].append('context_reachability')
    prior = {'type': 'object', 'properties': {
        'id': {'type': 'string'},
        'disposition': {'type': 'string', 'enum': ['fixed', 'still_open', 'withdrawn']},
        'evidence': {'type': 'string'},
    }, 'required': ['id', 'disposition', 'evidence'], 'additionalProperties': False}
    if confirm_shadow:
        prior['properties']['disposition']['enum'].append('non_blocking')
    evidence = {'type': 'object', 'properties': {
        'command': {'type': 'string'},
    }, 'required': ['command'], 'additionalProperties': False}
    schema = {'type': 'object', 'properties': {
        'status': {'type': 'string', 'enum': list(statuses)},
        'prior_findings': {'type': 'array', 'items': prior},
        'full_review': {'type': 'array', 'items': finding},
        'self_run_evidence': {'type': 'array', 'items': evidence},
    }, 'required': ['status', 'prior_findings', 'full_review', 'self_run_evidence'],
        'additionalProperties': False}
    if verified:
        schema['properties']['verified_claims'] = verified_claims_schema()
        schema['required'].append('verified_claims')
    return schema


def fresh_review_schema(scoped=False) -> dict:
    """Whole-delta review contract with no persistent-ledger channel."""
    schema = review_schema(scoped=scoped)
    del schema['properties']['prior_findings']
    schema['required'].remove('prior_findings')
    return schema


def author_schema(reduced=False) -> dict:
    schema = {'type': 'object', 'properties': {
        'status': {'type': 'string', 'enum': ['READY', 'HOLD']},
        'body': {'type': 'string'},
    }, 'required': ['status', 'body'], 'additionalProperties': False}
    if reduced:
        schema['properties'].update(
            retained_workitem={'type': 'string'}, deferred_scope={'type': 'string'},
            transfer_ids={'type': 'array', 'items': {'type': 'string'}})
        schema['required'] += ['retained_workitem', 'deferred_scope', 'transfer_ids']
    return schema


def workitem_reviewer_commands(text: str) -> list[str]:
    commands = []
    for match in re.finditer(r'(?ms)^```reviewer-commands[ \t]*\n(.*?)^```[ \t]*$', text):
        for line in match.group(1).splitlines():
            command = line.strip()
            if command and not command.startswith('#'):
                commands.append(command)
    return commands


def validate_usage_context(value, name: str) -> str:
    if (not isinstance(value, str) or not value.strip() or value.splitlines() != [value]
            or re.search(r'[\x00-\x1f\x7f-\x9f]', value)):
        raise ValueError(f'{name} must be a non-empty single-line string without control characters')
    return value.strip()


def workitem_usage_context(text: str) -> Optional[str]:
    lines = iter(text.lstrip('\n').split('\n'))
    opening = next((line for line in lines if line.strip()), '')
    if not re.match(r'^#\s+\S', opening):
        misplaced = opening.startswith('usage-context:')
        for line in lines:
            if not re.match(r'^[a-z][a-z0-9-]*:', line):
                break
            misplaced |= line.startswith('usage-context:')
        if misplaced:
            print('NOTE: ignored a misplaced usage-context: declaration. Add a # title above the work-item metadata.')
        return None
    context = None
    previous_declaration = False
    for line in lines:
        if line.startswith('usage-context:'):
            if context is not None:
                raise ValueError('duplicate usage-context: in work-item header')
            context = validate_usage_context(line.partition(':')[2], 'work-item usage-context')
            previous_declaration = True
        elif not re.match(r'^[a-z][a-z0-9-]*:', line):
            if previous_declaration and line.strip():
                raise ValueError('work-item usage-context must be a single line followed by the header boundary')
            break
        else:
            previous_declaration = False
    return context


def context_reachability_error(row: dict, *, require_evidence=False) -> str:
    assessment = row.get('context_reachability')
    if assessment not in CONTEXT_REACHABILITY:
        return 'context_reachability must be supported or theoretical'
    reachability = row.get('reachability')
    if not isinstance(reachability, str):
        return 'reachability must be a string'
    if (require_evidence or blocks_by_severity(row)) and not reachability.strip():   # the rule REVIEW_SEVERITY_GUIDANCE states
        return 'reachability must describe the action, conditions and consequence or explain the theoretical edge'
    return ''


def review_context_error(answer: dict) -> str:
    findings = answer.get('full_review')
    if not isinstance(findings, list):
        return 'full_review must be an array'
    for index, row in enumerate(findings):
        if not isinstance(row, dict):
            return f'full_review[{index}] must be an object'
        if any(key in row for key in ('advisory_reason', 'post_gate_nonblocking', 'needs_confirmation')):
            return f'full_review[{index}] contains coordinator-owned fields'
        if error := context_reachability_error(row):
            return f'full_review[{index}]: {error}'
    return ''


GATE_BLOCKING_CLASSES = ('correctness', 'data-loss', 'security', 'money')
GATE_ITEM_FIELDS = ('evidence', 'smallest_change', 'proof')


def gate_schema(scoped=False) -> dict:
    """WI-GATE1 (owner 2026-11-19): the gate's one verdict against the acceptance criteria. Every field is required (strict
    structured output); `criterion` is '' for a blocking-class item and `blocking_class` '' for a criterion item."""
    criterion = {'type': 'object', 'properties': {
        'criterion': {'type': 'string'}, 'met': {'type': 'boolean'}, 'evidence': {'type': 'string'},
    }, 'required': ['criterion', 'met', 'evidence'], 'additionalProperties': False}
    item = {'type': 'object', 'properties': {
        'basis': {'type': 'string', 'enum': ['criterion', 'blocking-class']},
        'criterion': {'type': 'string'},
        'blocking_class': {'type': 'string', 'description': 'Empty for a criterion item. Otherwise one of '
                           + ', '.join(GATE_BLOCKING_CLASSES) + '.'},
        'evidence': {'type': 'string'}, 'smallest_change': {'type': 'string'}, 'proof': {'type': 'string'},
    }, 'required': ['basis', 'criterion', 'blocking_class', 'evidence', 'smallest_change', 'proof'],
        'additionalProperties': False}
    evidence = {'type': 'object', 'properties': {
        'command': {'type': 'string'},
    }, 'required': ['command'], 'additionalProperties': False}
    schema = {'type': 'object', 'properties': {
        'verdict': {'type': 'string', 'enum': ['PASS', 'FAIL']},
        'criteria': {'type': 'array', 'items': criterion},
        'fail_items': {'type': 'array', 'items': item},
        'verified_claims': verified_claims_schema(),
        'self_run_evidence': {'type': 'array', 'items': evidence},
    }, 'required': ['verdict', 'criteria', 'fail_items', 'self_run_evidence', 'verified_claims'],
        'additionalProperties': False}
    if scoped:
        item['properties'].update(
            context_reachability={'type': 'string', 'description': 'Use supported or theoretical for a blocking-class item. '
                                  'A criterion item may leave this empty.'},
            reachability={'type': 'string'})
        item['required'] += ['context_reachability', 'reachability']
        schema['properties']['advisory_items'] = {'type': 'array', 'items': item}
        schema['required'].append('advisory_items')
    return schema


def gate_answer_error(answer, scoped=False) -> str:
    """WI-GATE1: why a gate answer is not a verdict ('' when it is one). A FAIL needs at least one complete item; a PASS
    needs every listed criterion met and no item."""
    if not isinstance(answer, dict) or answer.get('verdict') not in ('PASS', 'FAIL'):
        return 'verdict must be PASS or FAIL'
    criteria, items = answer.get('criteria'), answer.get('fail_items')
    if not isinstance(criteria, list) or not isinstance(items, list):
        return 'criteria and fail_items must be arrays'
    for key in ('verified_claims', 'self_run_evidence'):   # R1 F3: every required key, before anything is recorded
        if not isinstance(answer.get(key), list):
            return f'{key} must be an array'
    for index, row in enumerate(criteria):
        if (not isinstance(row, dict) or not isinstance(row.get('criterion'), str) or not row['criterion'].strip()
                or type(row.get('met')) is not bool or not isinstance(row.get('evidence'), str)
                or not row['evidence'].strip()):
            return f'criteria[{index}] needs a quoted criterion, met true/false and evidence'
    groups = [('fail_items', items)]
    if scoped and isinstance(advisories := answer.get('advisory_items'), list):
        groups.append(('advisory_items', advisories))
    for group, rows in groups:
        for index, item in enumerate(rows):
            label = f'{group}[{index}]'
            if not isinstance(item, dict):
                return f'{label} is not an object'
            if group == 'fail_items' and (wrong := [key for key in ('basis', 'criterion', 'blocking_class', *GATE_ITEM_FIELDS)
                                                   if not isinstance(item.get(key), str)]):
                return f'{label} needs string keys: ' + ', '.join(wrong)
            blocking = item.get('basis') == 'blocking-class'
            blocking_class = item.get('blocking_class')
            if blocking_class not in GATE_BLOCKING_CLASSES and (blocking or blocking_class != ''):
                return f'{label} needs blocking_class ' + '|'.join(GATE_BLOCKING_CLASSES) + ('' if blocking else ' or empty')
            if scoped:
                assessment = item.get('context_reachability')
                if assessment not in CONTEXT_REACHABILITY and (blocking or assessment != ''):
                    return (f'{label}: context_reachability must be supported or theoretical'
                            + ('' if blocking else ' or empty'))
                if group == 'fail_items' and blocking and (error := context_reachability_error(item, require_evidence=True)):
                    return f'{label}: {error}'
    if answer['verdict'] == 'PASS':
        if unmet := [str(row['criterion']).strip() for row in criteria if not row['met']]:
            return 'PASS with an unmet criterion: ' + '; '.join(unmet)[:300]
        if items:
            return 'PASS with fail_items'
        return ''
    if not (classified := gate_items(answer, scoped)):
        return 'FAIL with no fail_items'
    for index, (item, reason) in enumerate(classified):
        advisory = index >= len(items)
        if advisory and reason:
            continue
        label = f'advisory_items[{index - len(items)}]' if advisory else f'fail_items[{index}]'
        basis = item.get('basis')
        if basis == 'criterion' and not str(item.get('criterion') or '').strip():
            return f'{label} (basis criterion) has no quoted criterion'
        if basis not in ('criterion', 'blocking-class'):
            return f'{label} needs basis criterion or blocking-class'
        if missing := [key for key in GATE_ITEM_FIELDS if not str(item.get(key) or '').strip()]:
            return f'{label} has no ' + ', '.join(missing)
        if advisory and basis == 'blocking-class':
            if error := context_reachability_error(item, require_evidence=True):
                return f'{label}: {error}'
    claimed = {' '.join(item['criterion'].split()) for item, reason in classified
               if not reason and item['basis'] == 'criterion'}
    if orphan := [row['criterion'].strip() for row in criteria   # R1 F4: each unmet criterion is a repair obligation
                  if not row['met'] and ' '.join(row['criterion'].split()) not in claimed]:
        return 'unmet criterion without a fail item: ' + '; '.join(orphan)[:300]
    return ''


def gate_items(answer: dict, scoped=False) -> list[tuple[dict, str]]:
    """Pair each gate item with its advisory reason, or an empty reason for a mandatory item."""
    items = [(item, THEORETICAL_ADVISORY if scoped and item['basis'] == 'blocking-class'
              and item.get('context_reachability') == 'theoretical' else '') for item in answer['fail_items']]
    if scoped and isinstance(advisories := answer.get('advisory_items'), list):
        fields = ('basis', 'criterion', 'blocking_class', *GATE_ITEM_FIELDS, 'context_reachability', 'reachability')
        for item in advisories:
            if not isinstance(item, dict):
                if answer['verdict'] == 'PASS':
                    continue
                item = {}
            item = {key: item[key] if isinstance(item.get(key), str) else '' for key in fields}
            if item['context_reachability'] == 'theoretical':
                reason = THEORETICAL_ADVISORY
            elif answer['verdict'] == 'FAIL':
                reason = ''
            else:
                reason = 'gate-advisory'
            items.append((item, reason))
    return items


def gate_effective_verdict(answer: dict, scoped=False) -> str:
    if scoped and answer['verdict'] == 'FAIL':
        items = gate_items(answer, scoped)
        if items and all(reason == THEORETICAL_ADVISORY for _, reason in items):
            return 'PASS'
    return answer['verdict']


def gate_evidence_file(evidence: str) -> str:
    """The file a gate item's evidence names first (path:line), or '' (a test id, prose)."""
    match = re.match(r'\s*`?([\w./-]*[\w-]\.[A-Za-z0-9]+|[\w./-]+/[\w.-]+)(?::\d+)?', str(evidence))
    return match.group(1) if match else ''


def gate_item_text(item: dict) -> str:
    """One gate FAIL item with all four fields, as the author and every later EXEC reviewer read it."""
    basis = (f"acceptance criterion: \"{item['criterion']}\"" if item.get('basis') == 'criterion'
             else f"blocking class: {item.get('blocking_class')}")
    return (f"Basis: {basis}\nEvidence: {item['evidence']}\nSmallest change: {item['smallest_change']}\n"
            f"Proof it is fixed: {item['proof']}")


def missing_rubric(body: str) -> list[str]:
    missing = []
    for index, label in enumerate(RUBRIC):
        start = body.find(label + ':')
        if start < 0:
            missing.append(label)
            continue
        start += len(label) + 1
        ends = [body.find(other + ':', start) for other in RUBRIC[index + 1:]]
        ends = [end for end in ends if end >= 0]
        value = body[start:min(ends) if ends else len(body)].strip(' \t\r\n.,;:—–-*_')
        if not value:
            missing.append(label)
    return missing


def codex_sessions_dir() -> Path:
    return Path(os.environ.get('CODEX_HOME') or str(Path.home() / '.codex')).expanduser().resolve() / 'sessions'


def codex_rollout_usage(session: Optional[str], start: float, end: float,
                        lower_bound: Optional[float] = None) -> list[dict]:
    """Read per-request last_token_usage records for this CLI interval."""
    if not session:
        return []
    paths = list(codex_sessions_dir().rglob('*' + session + '*.jsonl'))
    if len(paths) != 1:
        return []
    lower_bound = start - 1 if lower_bound is None else lower_bound
    found, seen = [], set()
    with paths[0].open(encoding='utf-8', errors='replace') as source:
        for line_no, line in enumerate(source, 1):
            try:
                row = json.loads(line)
                payload = row.get('payload', {})
                if row.get('type') != 'event_msg' or payload.get('type') != 'token_count' or not payload.get('info'):
                    continue
                stamp = datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00')).timestamp()
                if not lower_bound <= stamp <= end + 1:
                    continue
                info = payload['info']
                signature = json.dumps(info.get('total_token_usage', {}), sort_keys=True)
                if signature in seen:
                    continue
                seen.add(signature)
                use = info['last_token_usage']
                found.append({'input': use.get('input_tokens', 0),
                              'cached': use.get('cached_input_tokens', 0),
                              'output': use.get('output_tokens', 0),
                              'source': str(paths[0]) + ':' + str(line_no)})
            except (ValueError, KeyError):
                continue
    return found


def codex_rollout_attempts(session: Optional[str], start: float, end: float) -> tuple[list[dict], list[dict]]:
    """Recover simple awaited code-mode exec attempts absent from CLI command events.

    Do not evaluate JavaScript or infer success from printed text. Missing exit
    status stays unknown: it cannot satisfy the observed-success test gate.
    """
    if not session:
        return [], []
    paths = list(codex_sessions_dir().rglob('*' + session + '*.jsonl'))
    if len(paths) != 1:
        return [], []
    pending, commands, calls = {}, [], []
    with paths[0].open(encoding='utf-8', errors='replace') as source:
        for line_no, line in enumerate(source, 1):
            try:
                row = json.loads(line)
                stamp = datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00')).timestamp()
                if not start - 1 <= stamp <= end + 1:
                    continue
                item = row.get('payload', {})
                if row.get('type') != 'response_item':
                    continue
                if item.get('type') == 'custom_tool_call' and item.get('name') in ('exec', 'functions.exec'):
                    code = item.get('input', '')
                    calls.append({'tool': 'code_mode', 'input': {'code': code}, 'error': None})
                    match = re.match(r'\s*const\s+(\w+)\s*=\s*await\s+tools\.exec_command\(', code)
                    if not match:
                        continue
                    args, length = json.JSONDecoder().raw_decode(code[match.end():].lstrip())
                    remaining = code[match.end():].lstrip()[length:]
                    variable = re.escape(match[1])
                    expected = r'\s*\);\s*text\((?:' + variable + r'(?:\.output)?|JSON\.stringify\(' + variable + r'\))\);\s*'
                    if not re.fullmatch(expected, remaining) or not isinstance(args.get('cmd'), str):
                        continue
                    pending[item['call_id']] = (args['cmd'], '.output' not in remaining)
                elif item.get('type') == 'custom_tool_call_output' and item.get('call_id') in pending:
                    command, full_result = pending.pop(item['call_id'])
                    code, output = None, str(item.get('output', ''))
                    if full_result:
                        blocks = item.get('output', [])
                        for block in blocks if isinstance(blocks, list) else [{'text': blocks}]:
                            try:
                                result = json.loads(block.get('text', ''))
                                if type(result.get('exit_code')) is int and isinstance(result.get('output'), str):
                                    code, output = result['exit_code'], result['output']
                            except (ValueError, AttributeError):
                                continue
                    commands.append({'command': command, 'exit_code': code,
                                     'error': code is not None and code != 0, 'output': output,
                                     'source': str(paths[0]) + ':' + str(line_no),
                                     'evidence_kind': 'structured exec result' if code is not None else 'attempt-only; exit status unavailable'})
            except (ValueError, KeyError, AttributeError):
                continue
    return commands, calls


def compact_command(command: dict, evidence_file: str) -> dict:
    """Keep round files useful while the complete command event stays in evidence."""
    output = str(command.get('output', ''))
    lines = output.splitlines()
    tail = '\n'.join(lines[-OUTPUT_TAIL_LINES:])
    truncated = len(lines) > OUTPUT_TAIL_LINES or len(tail) > OUTPUT_TAIL_CHARS
    if len(tail) > OUTPUT_TAIL_CHARS:
        tail = tail[-OUTPUT_TAIL_CHARS:]
    row = {'command': command.get('command', ''),
           'status': 'error' if command.get('error') or command.get('exit_code') not in (0, None) else 'ok',
           'output_tail': tail}
    if truncated:
        row['note'] = f'(truncated, full output in evidence/{evidence_file})'
    return row


def render_markdown(actor: str, phase: str, payload: dict, snapshot: str,
                    evidence_file: str = 'receipt.json') -> str:
    status = payload.get('status', payload.get('verdict', 'message'))
    lines = [f'# {actor}: {status}', '', f'- Phase: {phase}', f'- Snapshot: `{snapshot}`', '']
    if 'body' in payload:
        lines += ['## Body', '', payload['body'], '']
    for key in ('verified_claims', 'prior_findings', 'full_review', 'findings', 'observed_commands',
                'self_run_evidence', 'discarded_blocking'):
        if key in payload:
            title = 'Claimed Self Run Evidence' if key == 'self_run_evidence' else key.replace('_', ' ').title()
            value = payload[key]
            if key == 'observed_commands':
                value = [compact_command(command, evidence_file) for command in value]
            lines += [f'## {title}', '', '```json',
                      json.dumps(value, indent=2, ensure_ascii=False), '```', '']
    return '\n'.join(lines)


def brief_reason(text: str, limit: int = 160) -> str:
    """A failure reason for a progress line: whole when short, else its start and its end around ' ... ', because a CLI
    error often names its cause last, behind a long prefix (state.json keeps the whole reason)."""
    text = ' '.join(text.split())
    if len(text) <= limit:
        return text
    head = (limit - 5) * 2 // 5
    return text[:head] + ' ... ' + text[len(text) - (limit - 5 - head):]


def hold_explanation(prefix: str, findings, evidence, limit: int = 300) -> str:
    """W10: a reviewer-type HOLD reason with the role's own words after `prefix` (Yuan's Windows acceptance run held with a bare
    `reviewer HOLD` while the answer said why). The review schema has no reason field: the summaries of the role's own
    findings, else its self_run_evidence commands; one line and at most `limit` characters, as a finding's progress summary."""
    texts = [row.get('summary') for row in findings or () if isinstance(row, dict)]
    if not any(texts):
        texts = [row.get('command') for row in evidence or () if isinstance(row, dict)]
    text = ' '.join(' '.join(str(text) for text in texts if text).split())[:limit]
    return f'{prefix}: {text}' if text else prefix


def unusable_review(label: str, answer: dict) -> str:
    """'<label> returned <status> without a usable review' (DOCS, SECURITY, POLISH-Q specialists); a HOLD adds the role's own
    words through hold_explanation (W10 r2, text only)."""
    reason = f"{label} returned {answer['status']} without a usable review"
    if answer['status'] != 'HOLD':
        return reason
    return hold_explanation(reason, answer.get('full_review'), answer.get('self_run_evidence'))


def progress_line(row: dict) -> str:
    """PL: the one human-readable rendering of a progress.jsonl row, shared by the live stdout line and status --brief."""
    f = {k: v for k, v in row.items() if k not in ('ts', 'seq')}
    kind, label = f.pop('kind'), f.pop('label', '')
    when = time.strftime('%H:%M:%S', time.localtime(calendar.timegm(time.strptime(row['ts'], UTC_FORMAT))))
    if 'role' in f: f['role'] = f"{f['role']} {f.pop('vendor')}/{f.pop('model')} {f.pop('effort')} " + ('fresh' if f.pop('fresh') else 'persistent')
    if 'seconds' in f: f['seconds'] = f"{f['seconds']}s"
    if 'security' in f: f['severity'] = f['severity'] + ('+sec' if f.pop('security') else '')
    if 'invocation_cap' in f: f['invocations_used'] = f"{f.pop('invocations_used')}/{f.pop('invocation_cap')} invocations"
    if 'rf5_converted' in f: f['verdict'] += ' (RF-5: APPROVE converted)' if f.pop('rf5_converted') else ''
    if f.get('raw'): f['raw'] = 'raw ' + f['raw']
    if isinstance(f.get('open'), list): f['open'] = f"({len(f['open'])} open: {', '.join(f['open'])})"
    return f'[{when}] ' + ' · '.join(str(x) for x in [label, kind, *f.values()] if x not in (None, '', False))


class TestEvidenceShortfall(ValueError):
    """An EXEC approval without an observed successful configured test (V324-TEST: a fresh role's HOLD, not a malformed
    gate reply; WI-GATE1 R2 F9 keeps it out of the gate retry budget)."""


class HostTestUnavailable(RuntimeError):
    """The coordinator's test run did not finish: no result, so the run stops and says why."""


class HostTestTreeChanged(RuntimeError):
    """The tree changed while a host test waited for its turn: nothing is run or recorded until it has been reviewed."""


class LocalTestTreeChanged(RuntimeError):
    """The quality writers' local test found another tree than the one it has to judge: not run, nothing rolled back."""
    def __init__(self):
        super().__init__('the workspace changed while the local test waited for its turn; it was not run: inspect the change, '
                         'then resume or abort')


class ReadOnlyTurnVoided(ValueError):
    """D-EFF category A: a reviewer, gate or shadow turn changed the workspace; its verdict is never used."""
    def __init__(self, message: str, restored: bool):
        super().__init__(message)
        self.restored = restored


class GatePromptParts:
    def __init__(self, before_excerpt: str, matrix_excerpt: str, after_excerpt: str = '', *,
                 verbatim: tuple = ()):
        self.before_excerpt = before_excerpt
        self.matrix_excerpt = matrix_excerpt
        self.after_excerpt = after_excerpt
        self.verbatim = verbatim   # attached log tails: masking leaves them as they are

    def append(self, text: str) -> 'GatePromptParts':
        return GatePromptParts(self.before_excerpt, self.matrix_excerpt, self.after_excerpt + text,
                               verbatim=self.verbatim)

    def __iter__(self):
        return iter((self.before_excerpt, self.matrix_excerpt, self.after_excerpt))


def map_replan_entry_paths(args: argparse.Namespace, run_dir: Path, saved_state: Optional[dict]) -> None:
    """After note --replan the operator keeps using the original paths; map them to the ones the run records now."""
    if (run_dir / 'replan-pending.json').exists():
        raise ValueError('a replan is being activated; repeat the original note --replan')
    if generation := (saved_state or {}).get('replan'):
        if args.supersedes and str(Path(args.supersedes).resolve()) == generation.get('entry_supersedes'):
            args.supersedes = None
        if Path(args.workspace).expanduser().resolve() == Path(generation['entry_workspace']):
            args.workspace = saved_state['workspace']
        if Path(args.workitem).expanduser().resolve() == Path(generation['entry_workitem']):
            args.workitem = saved_state['workitem']


class Coordinator:
    def __init__(self, args: argparse.Namespace):
        saved = Path(args.run_dir).expanduser() / 'state.json'
        saved_state = json.loads(saved.read_text(encoding='utf-8')) if saved.exists() else None
        if operator_aborted(saved_state) and args.action in OPERATOR_ABORTED_REFUSES:
            raise ValueError(OPERATOR_ABORTED_REFUSAL)
        map_replan_entry_paths(args, saved.parent, saved_state)
        if (saved_state is not None and saved_state.get('version') != STATE_VERSION or   # V3-B6: before any key of it,
                getattr(args, 'supersedes', None) and saved_state_is_old(Path(args.supersedes).resolve())):   # or of a parent, is read
            raise ValueError(OLD_STATE_REFUSAL)
        if saved_state is None and args.supersedes:
            validate_supersedes_parent(Path(args.supersedes).expanduser().resolve())
        refuse_removed_options(args)
        self.accept_without_commit = False
        if args.action == 'accept' and saved_state and getattr(args, 'auto_commit_explicit', False):
            saved_commit = bool(saved_state['config'].get('auto_commit'))
            if args.auto_commit and not saved_commit:
                raise ValueError('accept cannot enable auto_commit on an uncommitted delivery')
            self.accept_without_commit = saved_commit and not args.auto_commit
        if getattr(args, 'lifecycle_mode', None) is None:
            args.lifecycle_mode = saved_state['config']['lifecycle_mode'] if saved_state else (
                'off' if os.environ.get('PAIRED_SESSION_INTERNAL_TEST_LIFECYCLE_OFF') == '1' else 'on')
        if saved_state is None:
            resolve_role_model_defaults(args)
        if not (Path(args.run_dir) / 'state.json').exists():   # an existing run validates after restoring its models
            validate_role_models(args)
        if args.lifecycle_mode == 'on':
            if args.adversarial_gate == 'off': raise ValueError('lifecycle refuses --adversarial-gate off')
            if args.polish: raise ValueError('lifecycle refuses resume --polish')
        if getattr(args, 'resume_timeout', None) is not None and args.action != 'resume':
            raise ValueError('--resume-timeout is accepted only with resume')
        if getattr(args, 'acknowledge_codex_trust', None): print(ACKNOWLEDGE_IGNORED_NOTE)
        if getattr(args, 'wi_deadline', None) is not None and args.wi_deadline <= 0: raise ValueError('--wi-deadline must be a positive number of seconds')
        if not 1 <= getattr(args, 'timeout', DEFAULT_TIMEOUT_SECONDS) <= MAX_TIMEOUT_SECONDS:   # timeoutcap: before any state exists
            raise ValueError(TIMEOUT_RANGE_ERROR)
        self.args = args
        self._extracted_mirrors = set()
        self._resume_deadline_checked = False
        self._fake_lifecycle = False   # V4: the fake lifecycle was removed; test_worktree_lifecycle still reads the flag
        self._save_lock = threading.Lock()
        self.workspace = Path(args.workspace).expanduser().resolve()
        self.workitem = Path(args.workitem).expanduser().resolve()
        self.run_dir = Path(args.run_dir).expanduser().resolve()
        if saved_state is None:
            prepare_run_directory(self.workspace, self.run_dir, create_ignore=args.action == 'run')
        self.global_config_home = Path.home()
        if not Path(codex_home_text := os.environ.get('CODEX_HOME') or str(Path.home() / '.codex')).expanduser().is_absolute(): raise ValueError('CODEX_HOME must be absolute so global Codex config changes can be monitored')
        self.global_codex_home = Path(codex_home_text).expanduser().resolve()
        self.scratch_root = (Path(saved_state.get('scratch_root', str(self.run_dir))) if saved_state is not None
                             else new_scratch_root(self.run_dir))
        if (saved_state is not None and 'scratch_root' in saved_state
                and saved_state.get('status') not in ('ACCEPTED', 'REPORTED', 'ABORTED', 'CLOSED')):
            self.scratch_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not winplat.check_private_dir(self.scratch_root):
                raise ValueError('scratch root must be a private directory: ' + str(self.scratch_root))
        self.author_temp_dir = self.scratch_root / 'author-tmp'
        self.rounds = self.run_dir / 'rounds'
        self.evidence = self.run_dir / 'evidence'
        self.context = self.run_dir / 'context'
        self.internal = self.run_dir / 'internal'
        self.state_path = self.run_dir / 'state.json'
        requested = getattr(args, 'safety_mode', None)                   # --strict or a profile; v3.7.0: only a NOTE, never a mode
        args.safety_mode = DEFAULT_SAFETY_MODE
        if self.state_path.exists():
            saved_state = json.loads(self.state_path.read_text(encoding='utf-8'))
            self.state = saved_state
            self._review_report_args(saved_state['config'])
            if args.action in ('note', 'reject'): self._refuse_report_feedback()
            args.safety_mode = saved_state['config'].get('safety_mode', DEFAULT_SAFETY_MODE)   # kept as saved: the frozen config stays byte-identical
        note_strict_removed(args, requested, args.safety_mode)
        if args.lifecycle_mode == 'on':   # W1a: the real path is the worktree lifecycle (ADR-11)
            worktree_lifecycle.refuse_waivers(args)   # INT-2c: lifecycle keys never come from a workspace profile
        if not self.state_path.exists():
            self.args.exec_turn_timeout = resolve_exec_turn_timeout(
                self.args.exec_turn_timeout, self.args.timeout)
        self.args.max_rate_limit_wait = resolve_max_rate_limit_wait(
            getattr(self.args, 'max_rate_limit_wait', DEFAULT_MAX_RATE_LIMIT_WAIT))
        if self.state_path.exists():
            self.state = json.loads(self.state_path.read_text(encoding='utf-8'))
            self._restore_gemini_bin()
            # test_a_filter_driver_name_git_cannot_pass_safely_fails_closed: validate git config on load.
            self._head_commit()
            worktree_lifecycle.refuse_saved(self.state, args)
            if (self.state.get('supersedes') != (str(Path(args.supersedes).resolve()) if args.supersedes else None) or
                    (self.state.get('effective_task_sha256') and
                     self.state['effective_task_sha256'] != hashlib.sha256(self.workitem.read_bytes()).hexdigest())):
                raise ValueError('saved supersedes or effective task hash differs')
            if self.state.get('supersedes'):
                parent = Path(self.state['supersedes'])
                old = json.loads((parent / 'state.json').read_text(encoding='utf-8'))
                spec_path = parent / 'evidence/successor-spec.json'
                spec = json.loads(spec_path.read_text(encoding='utf-8'))
                claim = parent / 'evidence/successor-claim.json'
                if (old.get('status') != 'ABORTED' or spec.get('run_dir') != str(self.run_dir) or
                        spec.get('task_sha256') != self.state['effective_task_sha256'] or
                        self.state.get('base_commit') != old.get('base_commit') or
                        not claim.is_file() or json.loads(claim.read_text(encoding='utf-8')).get('run_dir') != str(self.run_dir) or
                        spec.get('config_sha256') != hashlib.sha256((parent / 'evidence/successor-config.json').read_bytes()).hexdigest() or
                        old.get('successor_spec_sha256') != hashlib.sha256(spec_path.read_bytes()).hexdigest() or
                        spec.get('original_hash') != hashlib.sha256(Path(spec['original_workitem']).read_bytes()).hexdigest()):
                    raise ValueError('saved successor link differs')
                if spec.get('item_uuid') and (self.state['item_uuid'] != spec['item_uuid'] or old.get('item_uuid') != spec['item_uuid'] or
                        self.state.get('item_blockers') != spec.get('item_blockers') or spec['item_blockers'] != pending_item_blockers(old, parent) or
                        self.state.get('item_blockers_complete') != spec.get('item_blockers_complete')):
                    raise ValueError('saved successor item identity or blockers differ')
            saved_split = self.state['config'].get('auto_split_rounds')
            if getattr(args, 'auto_split_rounds_explicit', False) and args.auto_split_rounds != bool(saved_split):
                raise ValueError('resume configuration differs: auto_split_rounds')
            args.auto_split_rounds = saved_split
            saved_auto = self.state['config'].get('auto_exec_rounds')
            if getattr(args, 'auto_exec_rounds_explicit', False) and args.auto_exec_rounds != (saved_auto or 0):
                raise ValueError('resume configuration differs: auto_exec_rounds')
            args.auto_exec_rounds = saved_auto
            self._review_only_args(self.state['config'])
            saved_wait = resolve_max_rate_limit_wait(self.state['config'].get(
                'max_rate_limit_wait', DEFAULT_MAX_RATE_LIMIT_WAIT))
            if getattr(self.args, 'max_rate_limit_wait_explicit', False) and self.args.max_rate_limit_wait != saved_wait:
                raise ValueError('resume configuration differs: max_rate_limit_wait')
            self.args.max_rate_limit_wait = saved_wait
            if self.args.action in ('accept', 'reject', 'withdraw-findings', 'note', 'attach-verification', 'abort'):
                if Path(self.state['workspace']) != self.workspace or Path(self.state['workitem']) != self.workitem:
                    raise ValueError('accept/reject workspace/workitem differs from state')
                saved = self._restore_operator_options()
                for key, value in saved.items():
                    if key == 'gate_prompt':
                        self.args.gate_prompt = saved_gate_prompt_path(value)
                    elif hasattr(self.args, key) and not (key in OPERATOR_ONLY_DESTS or key.startswith('accept_')):
                        setattr(self.args, key, value)
                self.args.exec_turn_timeout = resolve_exec_turn_timeout(
                    self.state['config'].get('exec_turn_timeout'),
                    self.state['config'].get('timeout', DEFAULT_EXEC_TURN_TIMEOUT_SECONDS))
                validate_role_models(self.args)
                if ((self.args.action == 'reject' and not getattr(self.args, 'scope_change', False) or
                     self.args.action == 'withdraw-findings' and self.state.get('status') != 'DONE')   # V317-G2: resume is refused
                        ):   # the actions that continue the run: a gate prompt from another release is re-frozen first
                    self._refreeze_bundled_gate_prompt()
            else:
                self._validate_resume_args()
            scope_request = args.action in ('note', 'reject') and getattr(args, 'scope_change', False)
            if self.state.get('scope_change_intent') and not scope_request:
                raise ValueError('scope change is pending; finish that request')
            if self.state.get('round_splits'):
                self._render_round_splits()
            if self.state.get('status') == 'ABORTED' and not scope_request:
                raise ValueError('run was ABORTED by scope change; start its successor')
        else:
            if self.args.action in ('accept', 'reject', 'withdraw-findings', 'note', 'attach-verification'):
                raise ValueError(f'{self.args.action} requires an existing coordinator run')
            if not (self.workspace / '.git').exists():
                raise ValueError('--workspace must be a git worktree')
            if not self.workitem.is_file():
                raise ValueError('--workitem must be a file')
            _, issue = self._program_snapshot()
            if issue and issue.startswith('workspace profile'): raise ValueError(issue)   # before any profile role/model/gate choice is frozen into state
            self._review_only_args(None, self._parent_spec() if args.supersedes else None)
            self._review_report_args(None)
            scope = self._refuse_review_only_start() if self.args.review_only else None   # before any state
            if self.args.auto_split_rounds is None:
                self.args.auto_split_rounds = False
            if self.args.auto_exec_rounds is None:
                self.args.auto_exec_rounds = DEFAULT_AUTO_EXEC_ROUNDS
            frozen_config = self._config()
            self.run_dir.mkdir(parents=True, exist_ok=True)
            self.rounds.mkdir(exist_ok=True)
            self.evidence.mkdir(exist_ok=True)
            self.context.mkdir(exist_ok=True)
            self.internal.mkdir(exist_ok=True)
            atomic_text(self.context / 'workitem.md', self.workitem.read_text(encoding='utf-8'))
            if HISTORY_SUBJECT_LINE_RE.search((self.context / 'workitem.md').read_text(encoding='utf-8')):
                self._operator_note('NOTE: the history-scan-subject: line no longer does anything; you can remove it')
            self.state = {
                'scratch_root': str(self.scratch_root),
                'version': STATE_VERSION, 'status': 'ACTIVE', 'phase': 'PLAN', 'next': 'author',
                'workspace': str(self.workspace), 'workitem': str(self.workitem),
                'config': frozen_config,
                'sessions': {
                    'author': str(uuid.uuid4()) if args.author_vendor == 'claude' else None,
                    'reviewer': str(uuid.uuid4()) if args.reviewer_vendor == 'claude' else None,
                },
                'started': {'author': False, 'reviewer': False}, 'plan_rounds': 0,
                'exec_rounds': 0, 'plan_reviews': 0, 'exec_reviews': 0, 'round_rules': ROUND_RULES_VERSION,
                'review_findings': [], 'gate_ran': False,
                'sequence': 0, 'invocations_used': 0,
                'turns': [], 'active': None,
                'started_at': time.time(),
                'last_end': {}, 'waiting_model_calls': 0, 'base_commit': self._head_commit(),
                'reviews_completed': 0,
                'finding_ledger': [], 'next_finding_id': 1, 'exec_comparisons': [],
                'item_uuid': str(uuid.uuid4()), 'item_blockers': [], 'item_blockers_complete': True,
                'review_verdicts': [],
                'reviewed_reviewer_sequences': [], 'pending_reviewer_result_sequence': None,
                'acceptance_state': 'IN_PROGRESS', 'approved_snapshot': None, 'rejected_digests': [],
                'test_command_explicit': not isinstance(args.test_command, DefaultTestCommand),   # D09 §3
                'env_present_at_start': secret_env_names_present(),
            }
            if 'gemini_bin' in required_programs(args):   # WI-AGYBIN: later commands without --gemini-bin reuse it
                self.state['gemini_bin'] = args.gemini_bin
            if self._pr_pins:
                self.state['review_pr'] = self._pr_pins   # LG2-c: review-report.md and review_post.py read them
            if args.lifecycle_mode == 'on':
                self.state['lifecycle'] = worktree_lifecycle.initial(self.state['item_uuid'], self.state['base_commit'])
            self._freeze_role_dispatch()
            if scope is not None:
                self._start_review_only(scope)
            if args.supersedes:
                parent = Path(args.supersedes).resolve()
                old = json.loads((parent / 'state.json').read_text(encoding='utf-8'))
                spec = json.loads((parent / 'evidence/successor-spec.json').read_text(encoding='utf-8'))
                task_hash = hashlib.sha256(self.workitem.read_bytes()).hexdigest()
                if (old.get('status') != 'ABORTED' or old.get('abort_kind') != 'scope-change' or
                        not old.get('base_commit') or
                        old.get('scope_chain_depth', 0) >= 1 or spec.get('base_commit') != old['base_commit'] or spec['task_sha256'] != task_hash or
                        spec['run_dir'] != str(self.run_dir) or spec['workspace'] != str(self.workspace) or
                        frozen_config.get('allowed_models') != old['config'].get('allowed_models') or
                        spec['original_hash'] != hashlib.sha256(Path(spec['original_workitem']).read_bytes()).hexdigest() or
                        spec.get('config_sha256') != hashlib.sha256((parent / 'evidence/successor-config.json').read_bytes()).hexdigest() or
                        old.get('successor_spec_sha256') != hashlib.sha256((parent / 'evidence/successor-spec.json').read_bytes()).hexdigest()):
                    raise ValueError('successor spec or parent state differs')
                if spec.get('item_uuid') and (spec['item_uuid'] != old.get('item_uuid') or
                        spec.get('item_blockers') != pending_item_blockers(old, parent)):
                    raise ValueError('successor item identity or blockers differ')
                if candidate_tree.run_bounded(candidate_tree.git_command('merge-base', '--is-ancestor', old['base_commit'], 'HEAD', cwd=self.workspace),
                                              cwd=self.workspace).returncode:
                    raise ValueError('parent base_commit is not an ancestor of HEAD')
                with run_lease(parent):
                    claim = parent / 'evidence/successor-claim.json'
                    if claim.exists() and json.loads(claim.read_text(encoding='utf-8'))['run_dir'] != str(self.run_dir):
                        raise ValueError('parent already has a successor')
                    if not claim.exists():
                        atomic_json(claim, {'run_dir': str(self.run_dir)})
                self.state.update(base_commit=old['base_commit'], supersedes=str(parent),
                                  scope_chain_depth=old.get('scope_chain_depth', 0) + 1,
                                  effective_task_sha256=task_hash,
                                  item_uuid=old.get('item_uuid') or str(uuid.uuid5(uuid.NAMESPACE_URL, str(parent))),
                                  item_blockers=copy.deepcopy(spec.get('item_blockers', [])),
                                  item_blockers_complete=bool(spec.get('item_uuid') and spec.get('item_blockers_complete')),
                                  test_command_explicit=bool(spec.get('test_command_explicit', self.state['test_command_explicit'])))
                if spec.get('quality_writers') and worktree_lifecycle.is_worktree(self.state):   # D09 §3
                    self.state['lifecycle']['quality_writers'] = copy.deepcopy(spec['quality_writers'])
            if worktree_lifecycle.is_worktree(self.state):   # after every refusal above, before any turn
                self.state['lifecycle']['security_baseline'] = (
                    self._inherited_security_baseline(Path(args.supersedes).resolve()) if args.supersedes else
                    self._capture_security_baseline())
                self.state['lifecycle']['ignore_coverage_at_start'] = self._start_ignore_coverage()
            self.save()

    def _restore_operator_options(self) -> dict:
        """An operator action keeps the saved run options: refuse a differing explicit one, restore the saved roles."""
        if (getattr(self.args, 'max_invocations_explicit', False) and
                self.args.max_invocations != self.state['config']['max_invocations']):
            raise ValueError('resume configuration differs: max_invocations')
        explicit = getattr(self.args, 'explicit_role_flags', ())
        if (self.args.action != 'abort' and getattr(self.args, 'host_tests_explicit', False)
                and self.args.host_tests != self.state['config'].get('host_tests', 'off')):
            raise ValueError('resume configuration differs: host_tests')
        if self.args.action == 'abort':
            checked = [key for key in ROLE_EFFORT_DESTS if key in explicit]
            if getattr(self.args, 'max_exec_rounds_explicit', False):
                checked.append('max_exec_rounds')
            if any(arg == '--reviewer-command' or arg.startswith('--reviewer-command=')
                   for arg in getattr(self.args, 'raw_argv', ())):
                checked.append('reviewer_command')
            for key in checked:
                if getattr(self.args, key) != self.state['config'][key]:
                    raise ValueError('resume configuration differs: ' + key)
        return self._restore_role_policy(explicit)

    def _restore_role_policy(self, explicit, allow_overrides=False) -> dict:
        """Restore the saved roles, allowing explicit model and effort changes on a continuing resume."""
        saved = self._saved_config()
        overrides = ROLE_RESUME_DESTS if allow_overrides else ()
        profiled = set(getattr(self.args, 'profile_role_flags', ()))   # WI-SWITCH: a vendor from a workspace profile
        switched_from = {(row['key'], row['old']) for row in self.state.get('role_resume_changes', [])
                         if row.get('key') in ROLE_VENDOR_DESTS}
        for key in sorted(profiled):   # the profile still names a vendor a resume switched away from: the saved one stays
            profile_value = getattr(self.args, key)
            if profile_value != saved[key] and (key, profile_value) in switched_from:
                self._operator_note(f'NOTE: the workspace profile names {key} {profile_value}, which this run switched '
                                    f'away from on resume; keeping the saved {saved[key]}')
                setattr(self.args, key, saved[key])
                profiled.discard(key)
                self.args.profile_role_flags = tuple(item for item in self.args.profile_role_flags if item != key)
                self.args.explicit_role_flags = tuple(item for item in self.args.explicit_role_flags if item != key)
                explicit = tuple(item for item in explicit if item != key)
        for key in sorted(set(explicit).intersection(ROLE_DESTS) - (set(overrides) - profiled)):
            if getattr(self.args, key) != saved[key]:
                raise ValueError(f'role models are fixed for this run: {key} differs from the saved run')
        if allow_overrides:
            self._check_vendor_switch(saved, explicit)
        policy = saved.get('allowed_models')
        if getattr(self.args, 'allowed_models', None) not in (None, policy):
            raise ValueError('role policy is fixed for this run: allowed_models differs from the saved run')
        self.args.allowed_models = policy
        # An explicit differing effort: applied by a continuing resume, ignored by the operator actions (as before
        # WI-RESUME), and left for the resume config check to refuse on run / abort / resume --polish.
        keep = set(overrides)
        if self.args.action in EFFORT_IGNORING_ACTIONS:
            self._ignored_options_note([key for key in ROLE_EFFORT_DESTS
                                        if key in explicit and getattr(self.args, key) != saved[key]])
        else:
            keep.update(ROLE_EFFORT_DESTS)
        for key in (*ROLE_DESTS, *ROLE_EFFORT_DESTS, 'gate_vendor_source'):
            if key not in keep or key not in explicit:
                setattr(self.args, key, saved[key])
        return saved

    def _frozen_gemini_slot(self) -> tuple:
        """The first frozen gemini author or reviewer slot and its agy binary, or (None, None)."""
        manifest = self.state.get('role_dispatch_manifest')
        flags = manifest.get('role_flags') if isinstance(manifest, dict) else None
        if isinstance(flags, dict):
            for slot, vendor_field, bin_field in (('author', 'vendor', 'binary'),
                                                  ('reviewer', 'reviewer_vendor', 'reviewer_binary')):
                value = flags.get(slot) if isinstance(flags.get(slot), dict) else {}
                if value.get(vendor_field) == 'gemini' and isinstance(value.get(bin_field), str):
                    return slot, value[bin_field]
        return None, None

    def _saved_gemini_bin(self) -> tuple:
        """WI-SWITCH, WI-AGYBIN: the agy path the run dispatches gemini with and the frozen slot that fixes it, if any. A
        lifecycle-on run verifies its frozen slots, so a frozen gemini slot's binary comes first; a lifecycle-off run does not, so
        the path last bound (state gemini_bin) comes first there and the slot fixes nothing. Then the slot (an older state), then
        the latest gemini switch (a v3.18.0 state), then the frozen gemini_bin binding (a v3.18.0 gemini gate from run start)."""
        slot, binary = self._frozen_gemini_slot()
        if slot and self.state.get('config', {}).get('lifecycle_mode') == 'on':
            return binary, slot
        if isinstance(self.state.get('gemini_bin'), str):
            return self.state['gemini_bin'], None
        if slot:
            return binary, None
        rows = [row for row in self.state.get('role_resume_changes', []) if isinstance(row.get('gemini_bin'), str)]
        if rows:
            return rows[-1]['gemini_bin'], None
        frozen = (self.state.get('operator_programs') or {}).get('gemini_bin')   # v3.18.2: a v3.18.0 state bound only here
        return (frozen['path'] if isinstance(frozen, dict) and isinstance(frozen.get('path'), str) else None), None

    def _restore_gemini_bin(self) -> None:
        """A command without --gemini-bin dispatches gemini with the saved path, so a later resume matches the frozen slot.
        WI-AGYBIN: only while a role runs gemini after this command's vendor flags; otherwise agy is not needed."""
        if getattr(self.args, 'gemini_bin_explicit', False):
            return
        config = self.state.get('config', {})
        flags = set(getattr(self.args, 'explicit_role_flags', ())) - set(getattr(self.args, 'profile_role_flags', ()))
        vendors = {key: getattr(self.args, key) if key in flags else config.get(key) for key in ROLE_VENDOR_DESTS}
        saved, slot = self._saved_gemini_bin()
        if not saved or 'gemini' not in vendor_by_role(argparse.Namespace(**vendors)).values():
            return
        if saved != getattr(self.args, 'gemini_bin', None):
            self._operator_note(f'NOTE: using the saved --gemini-bin {saved} ' + (
                f'(fixed while the frozen gemini {slot} slot uses it)' if slot else '(pass --gemini-bin to change it)'))
        self.args.gemini_bin = saved

    def _check_vendor_switch(self, saved: dict, explicit) -> None:
        """WI-SWITCH: a resume moves a role to another vendor only at a HOLD or a stopped quota wait, and only with an explicit
        model for the new vendor (vendor defaults do not apply on resume)."""
        stopped_wait = (self.state.get('status') == 'ACTIVE' and self.state.get('rate_limit_wait')
                        and not self.state.get('active'))
        for key in ROLE_VENDOR_DESTS:
            if key not in explicit or getattr(self.args, key) == saved[key]:
                continue
            if self.state.get('status') != 'HOLD' and not stopped_wait:
                raise ValueError(f'role models are fixed for this run: {key} differs from the saved run; a vendor switch needs a HOLD')
            role = key[:-len('_vendor')]
            if role + '_model' not in explicit:
                raise ValueError(f'a vendor switch needs an explicit --{role}-model for the {getattr(self.args, key)} vendor '
                                 '(vendor defaults do not apply on resume)')

    def _check_switch_independence(self, saved: dict) -> None:
        """WI-SWITCH (owner Q1): a resume role change must not newly give the reviewer or the gate the author's vendor and model;
        a run that started that way keeps it."""
        if issue := shared_role_model_issue(vars(self.args), saved):
            raise ValueError('resume role change refused: ' + issue)

    def _switch_dispatch_manifest(self, saved: dict) -> None:
        """WI-SWITCH (f), (g): before any state write, the new vendor's program binding is complete and its frozen slots build;
        the candidate manifest is kept for _apply_resume_role_changes."""
        self._switched_manifest = None
        if all(getattr(self.args, key) == saved[key] for key in ROLE_VENDOR_DESTS):
            return
        if issue := self._program_snapshot()[1]:
            raise ValueError(f'the vendor switch cannot bind its program: {issue}')
        if self.state.get('role_dispatch_manifest') is None and self.state['config'].get('lifecycle_mode') != 'on':
            return
        try:
            self._switched_manifest = self._role_dispatch_manifest()
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValueError(f'the vendor switch cannot build its role dispatch: {exc}') from exc
        self._check_unswitched_slots(saved)

    def _check_unswitched_slots(self, saved: dict) -> None:
        """WI-SWITCH: a switch keeps the saved slots of the roles it does not switch, so they must still build the same in this
        environment; otherwise the next dispatch would find a manifest no environment satisfies. Refused before any state write."""
        manifest = self.state.get('role_dispatch_manifest')
        if not isinstance(manifest, dict) or not isinstance(manifest.get('role_flags'), dict):
            return   # _apply_resume_role_changes refuses a missing or damaged manifest
        flags = manifest['role_flags']
        if manifest_env_names(manifest):   # other credential names in this environment are not a drift
            flags = with_env_names(manifest, self._env_names_now())['role_flags']
        slots = {'author': ('author',), 'reviewer': ('reviewer', 'shadow')}
        expected = {}
        for role, names in slots.items():
            if getattr(self.args, role + '_vendor') != saved[role + '_vendor']:
                continue   # a switched role's slots are rebuilt whole
            for slot in names:
                if slot not in flags:
                    continue
                value = copy.deepcopy(flags[slot])
                for key in ROLE_RESUME_DESTS:   # the model and effort changes _apply_resume_role_changes patches in
                    if key.startswith(role + '_') and getattr(self.args, key) != saved[key]:
                        value[key.split('_', 1)[1] if role == 'author' else key] = getattr(self.args, key)
                vendor, binary = ('vendor', 'binary') if role == 'author' else (role + '_vendor', role + '_binary')
                built = self._switched_manifest['role_flags'].get(slot)
                if (self.state['config'].get('lifecycle_mode') != 'on' and value.get(vendor) == 'gemini' and
                        isinstance(built, dict) and built.get(vendor) == 'gemini'):
                    # WI-AGYBIN: a lifecycle-off run takes its agy path from the last binding, not from the frozen slot
                    value[binary] = built.get(binary)
                expected[slot] = value
        differs = lambda built: [slot for slot, value in expected.items() if built['role_flags'].get(slot) != value]
        drift = differs(self._switched_manifest)
        if not drift:
            return
        raise ValueError('the vendor switch would keep the saved ' + ', '.join(drift) + ' dispatch, which differs in this '
                         'environment; resume from the environment the run started in')

    @staticmethod
    def _readonly_changed(workspace, recorded, before, after) -> bool:   # content (the coordinator's snapshot), HEAD, branch or index
        if before != after: return True
        if not recorded or 'head' not in recorded: return False
        try: return readonly_guard.moved(workspace, recorded)
        except (OSError, RuntimeError, subprocess.SubprocessError): return True   # unknown: void it; the undo then verifies or holds

    def _void_readonly_turn(self, role, receipt, workspace, recorded, keep, prefix, before) -> ReadOnlyTurnVoided:
        """D-EFF category A (docs/efficient-mode.md §4a): save the change as evidence and undo it from the pre-turn record, only when
        the undo verifies (HEAD, branch, index, worktree tree, and the coordinator's own snapshot); otherwise the run must hold.
        INT-2c: the turn's process group is stopped first, so no child left in it can change the tree again after the restore."""
        unrestored = {'sequence': receipt['sequence'], 'role': role, 'snapshot': before,   # resume refuses until the workspace is back
                      'marks': {key: (recorded or {})[key] for key in ('head', 'branch', 'index') if key in (recorded or {})}}
        try: self._stop_turn_group(receipt['sequence'])
        except RuntimeError as exc:
            receipt['voided'] = {'restored': False, 'reason': str(exc)}
            self._record_unrestored(unrestored, workspace, recorded,
                                    reason=f'process group could not be stopped (stop every process of that turn first): {exc}')
            return ReadOnlyTurnVoided(f'{role} mutated workspace and its process group could not be stopped ({exc}); '
                                      'stop it and restore the workspace by hand', restored=False)
        if not recorded or 'error' in recorded:
            receipt['voided'] = {'restored': False, 'reason': (recorded or {}).get('error', 'no pre-turn record')}
            self._record_unrestored(unrestored, workspace, recorded, reason=receipt['voided']['reason'])
            return ReadOnlyTurnVoided(f'{role} mutated workspace; there is no verified pre-turn record to restore it from '
                                      f'({receipt["voided"]["reason"]}); restore the workspace by hand', restored=False)
        diff = prefix.with_suffix('.workspace-change.diff')
        try:
            readonly_guard.evidence(workspace, recorded, keep, diff)
            why = readonly_guard.restore(workspace, recorded, keep)
            if why is None and git_snapshot(workspace)[0] != before: why = 'the workspace snapshot still differs after the restore'
        except Exception as exc: why = f'{type(exc).__name__}: {exc}'
        receipt['voided'] = {'evidence': str(diff), 'restored': why is None, **({'restore_failure': why} if why else {})}
        if why:
            self._record_unrestored(unrestored, workspace, recorded, reason=why, evidence=str(diff))
        if why and why.startswith(readonly_guard.NEWLY_IGNORED):   # WI-ROR: an ignore change mid-turn, not a deletion
            return ReadOnlyTurnVoided(f'{role} turn is void: {why}; nothing to restore — start a new run (or resume once the ignore '
                                      f'change is reverted), see {diff}', restored=False)
        if why: return ReadOnlyTurnVoided(f'{role} mutated workspace and the coordinator could not restore it ({why}); '
                                          f'restore it by hand, see {diff}', restored=False)
        return ReadOnlyTurnVoided(f'{role} mutated workspace; the turn is void and the workspace was restored (evidence: {diff})', restored=True)

    def _record_unrestored(self, unrestored, workspace, recorded, **fields) -> None:
        """roperm: the permission bits are taken as the record is written (after the group stop and any restore try): every recorded
        path whose bits are not as before, a path now missing or no longer a regular file included, so clearing waits for them."""
        bits = {name: recorded['perms'][name] for name in readonly_guard.perm_changes(workspace, recorded or {}, missing=True)}
        self.state['unrestored_readonly_turn'] = {**unrestored, **fields, **({'perms': bits} if bits else {})}
        self._save_unrestored()

    def _save_unrestored(self) -> None:   # on disk at once: no later exception of this turn may lose the record
        try: self.save()
        except Exception as exc: print(f'WARNING: could not save the unrestored read-only turn record: {type(exc).__name__}: {exc}')

    def unrestored_workspace_issue(self) -> str:
        """D-EFF category A: a read-only turn's change that could not be undone blocks every dispatch until the workspace is back to
        the coordinator's pre-turn snapshot (content digest, HEAD, branch and index, and the permission bits the turn changed);
        then the record is cleared."""
        if not (record := self.state.get('unrestored_readonly_turn')): return ''
        try: back = git_snapshot(self.workspace)[0] == record['snapshot'] and all(
                 value == readonly_guard.marks(self.workspace)[key] for key, value in record['marks'].items()) and not (
                 readonly_guard.perm_changes(self.workspace, record, missing=True))
        except (OSError, RuntimeError, subprocess.SubprocessError, KeyError): back = False
        if back:
            self.state.pop('unrestored_readonly_turn'); self.save()
            return ''
        if str(record.get('reason', '')).startswith(readonly_guard.NEWLY_IGNORED):   # WI-ROR
            return (f'read-only turn {record["sequence"]} ({record["role"]}): {record["reason"]}; nothing to restore — start a new run '
                    '(or resume once the ignore change is reverted)' + (f'; evidence: {record["evidence"]}' if record.get('evidence') else ''))
        return (f'read-only turn {record["sequence"]} ({record["role"]}) changed the workspace and it could not be restored; manual '
                f'restore needed ({record["reason"]}' + (f'; evidence: {record["evidence"]}' if record.get('evidence') else '') +
                '); restore the workspace by hand to its state before that turn (content, HEAD, branch and index; the evidence diff '
                'shows the change' + ('; file modes: ' + ', '.join(f'{name} {mode:04o}' for name, mode in sorted(record['perms'].items()))
                                      if record.get('perms') else '') + '). The next run, resume, reject or accept clears this record by itself once the workspace matches '
                'again; otherwise abort the run')

    def _saved_config(self) -> dict:
        """The frozen run configuration (a copy)."""
        return dict(self.state['config'])

    def _refreeze_bundled_gate_prompt(self) -> None:
        """v3.7.0: a run started by another release froze the bundled gate prompt with another text. The run continues with this
        release's prompt: the config records it with a NOTE, and a frozen role dispatch manifest that bound exactly the old
        bundled prompt (its own digest intact) gets the new prompt hash and path; no other manifest field changes."""
        config = self.state['config']
        old = str(config.get('gate_prompt', ''))
        new = '<bundled-default>:' + hashlib.sha256(DEFAULT_GATE_PROMPT.read_bytes()).hexdigest()
        if not old.startswith('<bundled-default>:') or old == new:
            return
        canonical = lambda value: hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        manifest = self.state.get('role_dispatch_manifest')
        bound = (isinstance(manifest, dict) and self.state.get('role_dispatch_manifest_version') == 1
                 and canonical(manifest) == self.state.get('role_dispatch_manifest_sha256')
                 and canonical(config) == manifest.get('config_sha256')
                 and manifest.get('gate_prompt_sha256') == old.split(':', 1)[1])
        self.state.setdefault('gate_prompt_refreezes', []).append(
            {'time': time.strftime(UTC_FORMAT, time.gmtime()), 'from': old, 'to': new})
        config['gate_prompt'] = new
        program = (self.state.get('operator_programs') or {}).get('gate_prompt')
        if isinstance(program, dict) and program.get('sha256') == old.split(':', 1)[1]:   # the same file, so no second NOTE
            program['sha256'] = new.split(':', 1)[1]
        if bound:   # otherwise the manifest stays as saved, and a lifecycle run refuses it as before
            manifest['gate_prompt_sha256'] = hashlib.sha256(_read_role_source(DEFAULT_GATE_PROMPT)).hexdigest()
            manifest['gate_prompt_path'] = str(DEFAULT_GATE_PROMPT.resolve())
            self._refresh_resumed_config_digest()
        self.save()
        self._operator_note('NOTE: this run was started by another review-loop version (the bundled gate prompt differs); '
                            "the run continues with this version's gate prompt")

    def _config(self, saved=None) -> dict:
        keys = ('author_vendor', 'author_model', 'author_effort', 'reviewer_vendor',
                'reviewer_model', 'reviewer_effort', 'shadow', 'adversarial_gate',
                'gate_vendor', 'gate_vendor_source', 'gate_model', 'gate_effort', 'max_plan_rounds', 'max_exec_rounds',
                'timeout', 'exec_turn_timeout', 'max_rate_limit_wait', 'max_invocations', 'exercise_revisions', 'test_command',
                'gate_prompt', 'reviewer_command', 'codex_bin', 'claude_bin',
                'author_subagents', 'lifecycle_mode', 'docs_file', 'docs_allowlist',
                'skip_quality_polish', 'allowed_models', 'auto_commit', 'external_delivery',
                'safety_mode', 'quality_writers', 'advisory_fix_round')
        config = {key: getattr(self.args, key) for key in keys}
        if self.args.auto_split_rounds is not None:
            config['auto_split_rounds'] = self.args.auto_split_rounds
        if self.args.auto_exec_rounds is not None:   # a run saved without the key stops at the limit (0)
            config['auto_exec_rounds'] = self.args.auto_exec_rounds
        config.update({key: (getattr(self.args, key, None) or '').strip() for key, _ in GUIDANCE_KEYS})   # L105
        if getattr(self.args, 'wi_deadline', None) is not None: config['wi_deadline'] = self.args.wi_deadline   # F2: only a run with a deadline saves the key
        if getattr(self.args, 'review_only', None): config.update(review_only=True, review_base=self.args.review_base)   # D-LG1, as F2
        if getattr(self.args, 'auto_commit_source', None): config['auto_commit_source'] = self.args.auto_commit_source   # as F2
        if getattr(self.args, 'review_report', None):   # LG2-a1, as F2
            config.update(review_report=True, review_aspects=list(self.args.review_aspects))   # LG2-b1
        if getattr(self.args, 'fast_plan', False):
            config['fast_plan'] = True
        gate_prompt = Path(self.args.gate_prompt).expanduser()
        if not gate_prompt.is_absolute():
            gate_prompt = self.workspace / gate_prompt
        gate_prompt = gate_prompt.resolve()
        config['gate_prompt'] = (
            '<bundled-default>:' + hashlib.sha256(gate_prompt.read_bytes()).hexdigest()
            if gate_prompt == DEFAULT_GATE_PROMPT.resolve() else str(gate_prompt))
        worktree = self.args.lifecycle_mode == 'on'
        def frozen_doc_path(value):
            if any(char in value for char in '*?['): raise ValueError('lifecycle doc paths must be exact')
            path = (self.workspace / value).expanduser().resolve()
            if self.workspace not in path.parents: raise ValueError('lifecycle doc path escapes workspace')
            if worktree:   # W: an exact documentation file, reached without a symlink (doc 6 DOCS)
                if path != Path(os.path.normpath(self.workspace / value)) or path.is_dir():
                    raise ValueError(f'lifecycle docs path must be a file reached without symlinks: {value}')
                try:
                    docs_policy._exact_paths([relative := path.relative_to(self.workspace).as_posix()], True)
                    if worktree_lifecycle.docs_denied(relative, ''): raise ValueError('in the DOCS HOLD set')
                except (ValueError, candidate_tree.CandidateError) as exc:
                    raise ValueError(f'lifecycle docs path is not a documentation path: {value}') from exc
            return str(path)
        docs_file = (self.args.docs_file if self.args.docs_file is not None else
                     'CHANGELOG.md' if worktree else '')   # doc 6: the W default; --docs-file '' turns it off
        config['docs_file'] = frozen_doc_path(docs_file) if docs_file else ''
        config['docs_allowlist'] = sorted({frozen_doc_path(value) for value in
                                           [*self.args.docs_allowlist, *([docs_file] if docs_file else [])]})
        workitem = self.workitem.read_text(encoding='utf-8')
        config['workitem_reviewer_commands'] = workitem_reviewer_commands(workitem)
        if saved is not None:
            config.update({key: saved[key] for key in ('review_policy', 'usage_context', 'usage_context_source')
                           if key in saved})
        else:
            config['review_policy'] = CONVERGE_POLICY
            if context := workitem_usage_context(workitem):
                config.update(usage_context=context, usage_context_source='workitem')
            elif context := getattr(self.args, 'usage_context', None):
                config.update(usage_context=context, usage_context_source=getattr(self.args, 'usage_context_source', 'profile'))
        if declared := known_failures.declared(workitem):
            config['known_failures'] = declared   # WI-KIF: only a run with a declaration saves the key
        if saved is None and not getattr(self.args, 'review_report', None):
            config['host_tests'] = getattr(self.args, 'host_tests', None) or 'auto'
        elif saved is not None and 'host_tests' in saved:
            config['host_tests'] = getattr(self.args, 'host_tests', None) or saved['host_tests']
        config['extra_writable_roots'] = self.args.extra_writable_roots = validate_extra_writable_roots(
            getattr(self.args, 'extra_writable_roots', None) or [], self.run_dir)   # fixed at run start; resume uses the recorded list
        return config

    def _author_tmp_isolated(self) -> bool:
        state_root = self.run_dir.resolve()
        temporary = self.author_temp_dir.resolve()
        try:
            return (state_root not in temporary.parents and temporary != state_root and
                    os.stat(temporary.parent).st_dev != os.stat(state_root).st_dev)
        except OSError:
            return False

    def _role_dispatch_manifest(self) -> dict:
        config = self.args
        author_vendor, reviewer_vendor = config.author_vendor, config.reviewer_vendor
        author = {'vendor': author_vendor, 'model': config.author_model,
                  'effort': config.author_effort,
                  'binary': self._vendor_binary(author_vendor),
                  'sandbox': vendor_entry({'codex': self._author_sandbox_overrides,
                                           'claude': lambda: self._claude_sandbox_settings('author'),
                                           'gemini': lambda: {'agy': '--sandbox', 'settings': self._gemini_author_settings(),   # WI-GEM2
                                                              'TMPDIR': str(self.author_temp_dir)}}, author_vendor)(),
                  'subagents': config.author_subagents,
                  'tmp_isolated': self._author_tmp_isolated()}
        reviewer = self.reviewer_flags()
        flags = {'author': author, 'reviewer': reviewer, 'shadow': copy.deepcopy(reviewer)}
        bodies = {'author': 'executor.md', 'reviewer': 'reviewer.md',
                  'shadow': 'reviewer.md'}
        prompt = Path(self.args.gate_prompt).expanduser()
        if str(self.state.get('config', {}).get('gate_prompt', '')).startswith('<bundled-default>:'):
            prompt = DEFAULT_GATE_PROMPT
        return frozen_role_manifest(self.state['config'], flags, HERE.parent / 'agents',
                                    prompt, bodies)

    def _freeze_role_dispatch(self) -> None:
        try:
            manifest = self._role_dispatch_manifest()
        except (OSError, ValueError):
            if self.state['config'].get('lifecycle_mode') == 'on':
                raise
            self.state['role_dispatch_unverified'] = True
            return
        self.state['role_dispatch_manifest'] = manifest
        self.state['role_dispatch_manifest_version'] = 1
        self.state['role_dispatch_manifest_sha256'] = hashlib.sha256(json.dumps(
            manifest, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

    def _refresh_resumed_config_digest(self) -> None:
        """Refresh the config binding and manifest digest after an authorized change."""
        manifest = self.state.get('role_dispatch_manifest')
        if manifest is not None:
            manifest['config_sha256'] = hashlib.sha256(json.dumps(
                self.state['config'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            self.state['role_dispatch_manifest_sha256'] = hashlib.sha256(json.dumps(
                manifest, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

    def _verify_frozen_role_dispatch(self) -> None:
        if self.state.get('role_dispatch_unverified'):
            raise RuntimeError('role dispatch manifest is unverified; lifecycle is unavailable')
        current = self._role_dispatch_manifest()
        digest = hashlib.sha256(json.dumps(current, sort_keys=True,
                                           separators=(',', ':')).encode()).hexdigest()
        self._rebind_env_names(current)
        saved = self.state.get('role_dispatch_manifest')
        intact = (current != saved and isinstance(saved, dict) and saved
                  and self.state.get('role_dispatch_manifest_version') == 1
                  and hashlib.sha256(json.dumps(saved, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
                  == self.state.get('role_dispatch_manifest_sha256'))
        paths = {key: current[key] for key in ('agents_dir', 'gate_prompt_path')}
        rebound = intact and paths.keys() <= saved.keys() and {**saved, **paths} == current
        if intact and not rebound and v360_sandbox_migration(saved) == current:
            # v3.6.0 upgrade: a run saved by v3.5.x resumes with the opened sandbox and network; nothing else may differ
            print('NOTE: this run was started by an earlier release; it resumes with the v3.6.0 sandbox (Codex reviewers write the '
                  'workspace, network on)')
            self.state['role_dispatch_manifest'], self.state['role_dispatch_manifest_sha256'] = current, digest
        if not rebound and (current != self.state.get('role_dispatch_manifest') or
                digest != self.state.get('role_dispatch_manifest_sha256') or
                self.state.get('role_dispatch_manifest_version') != 1):
            raise RuntimeError('frozen role dispatch changed; abort or start a new run')
        if (not current['role_flags']['author']['tmp_isolated'] and
                not worktree_lifecycle.is_worktree(self.state)):   # W accepts the real-EXEC author TMP (ADR-11)
            raise RuntimeError('lifecycle author TMP is not isolated from coordinator state')
        if rebound:
            self.state['role_dispatch_manifest'], self.state['role_dispatch_manifest_sha256'] = current, digest
            self.state.setdefault('role_manifest_rebinds', []).append({
                'timestamp': datetime.now().astimezone().isoformat(),
                'old': {key: saved[key] for key in paths},
                'new': paths,
            })
            self.save()
            self._operator_note('NOTE: review-loop install moved; rebound the frozen role dispatch paths')

    def reviewer_commands(self) -> list[str]:
        current = workitem_reviewer_commands(self.workitem.read_text(encoding='utf-8'))
        frozen = self.state['config']['workitem_reviewer_commands']
        if current != frozen and self.state['config'].get('lifecycle_mode') != 'on':   # v3.7.0: lifecycle off records it
            self._refreeze_reviewer_commands(current)
            frozen = current
        elif current != frozen:
            self.hold(REVIEWER_BLOCK_CHANGED_ON)
            raise RuntimeError(REVIEWER_BLOCK_CHANGED_ON)
        result = []
        for command in [self.args.test_command, *self.args.reviewer_command, *frozen]:
            if command and command not in result:   # LG2-b2: a no-test report run has no test command
                result.append(command)
        return result

    def _program_snapshot(self):
        """ADR-21 G1: codex_bin and claude_bin as always; gemini_bin is bound and required while a role runs gemini (WI-AGYBIN:
        not after a resume switched the last gemini role away)."""
        gemini = getattr(self.args, 'gemini_bin', None) if 'gemini_bin' in required_programs(self.args) else None
        return program_snapshot(self.workspace, self.run_dir, self.author_temp_dir, self.args.codex_bin, self.args.claude_bin,
                                self.args.gate_prompt, self.args.config, gemini_bin=gemini)

    def _vendor_binary(self, vendor: str) -> str:   # args saved by a released version have no gemini_bin (CI test_v318cap)
        return vendor_entry({'codex': self.args.codex_bin, 'claude': self.args.claude_bin,
                             'gemini': getattr(self.args, 'gemini_bin', None)}, vendor)

    def _program_state(self, hold=False):
        current, issue = self._program_snapshot()
        frozen = self.state.get('operator_programs')
        if (frozen and 'gemini_bin' in frozen and 'gemini_bin' not in current   # WI-AGYBIN: no role runs gemini any more
                and (issue is None or 'gemini_bin' not in required_programs(self.args))):   # v3.18.2: not a failed snapshot
            frozen = self.state['operator_programs'] = {key: value for key, value in frozen.items() if key != 'gemini_bin'}
            self.save()
        if issue is None and 'gemini_bin' in current and self.state.get('gemini_bin') != self.args.gemini_bin:
            self.state['gemini_bin'] = self.args.gemini_bin   # WI-AGYBIN: the bound agy path, for commands without --gemini-bin
            self.save()
        if issue is None and frozen is None:
            self.state['operator_programs'] = current
            self.save()
        elif frozen is not None and frozen != current:
            changed = sorted(k for k in set(frozen) | set(current) if frozen.get(k) != current.get(k))
            updates = normal_cli_updates(frozen, current) if issue is None else None
            if updates:
                self.state.setdefault('program_updates', []).extend(updates)
                self.state['operator_programs'] = current
                self.save()
            elif (issue is None and changed == ['gate_prompt'] and 'gate_prompt' in frozen and
                    dict(frozen['gate_prompt'], path=current['gate_prompt']['path']) == current['gate_prompt']):
                self.state['operator_programs'] = current
                self.save()
            elif issue is None:   # v3.7.0: re-frozen with a NOTE (a gate prompt from another release included)
                self.state.setdefault('program_refreezes', []).append(
                    {'time': time.strftime(UTC_FORMAT, time.gmtime()), 'changed': changed})
                self.state['operator_programs'] = current
                self.save()
                self._operator_note('NOTE: operator program or PATH changed since run start (changed: ' + ', '.join(changed)
                                    + '); the run continues with the new state')
            else:   # a program that is missing or unsafe now still holds
                issue = 'operator program or PATH changed since run start (changed: ' + ', '.join(changed) + ')'
        if issue and hold and self.state.get('status') != 'DONE': self.hold(issue)
        return current, issue

    def reviewer_flags(self) -> dict:
        """The reviewer's read-only surface; it feeds the frozen role dispatch manifest."""
        return self._readonly_flags('reviewer', 'reviewer')

    def gate_flags(self) -> dict:
        """The gate's read-only surface, built like the reviewer's (G-a K1)."""
        return self._readonly_flags('gate', 'gate')

    def _readonly_flags(self, prefix: str, sandbox_role: str) -> dict:
        vendor = getattr(self.args, prefix + '_vendor')
        flags = {
            'surface_version': PROBE_SURFACE_VERSION,   # frozen legacy field: a run saved by v3.6.0 keeps a byte-identical manifest
            prefix + '_vendor': vendor,
            prefix + '_model': getattr(self.args, prefix + '_model'),
            prefix + '_effort': getattr(self.args, prefix + '_effort'),
            prefix + '_commands': self.reviewer_commands(),
            prefix + '_binary': self._vendor_binary(vendor),
            'permission_mode': vendor_entry({'claude': 'dontAsk', 'codex': 'never', 'gemini': 'settings-deny'}, vendor),
            'sandbox': vendor_entry({'claude': 'restricted-allowlist', 'codex': 'workspace-write', 'gemini': 'agy-sandbox'}, vendor),
        }
        if vendor == 'gemini':   # ADR-21 G5
            flags['gemini_settings'] = GEMINI_READONLY_SETTINGS
            flags['scratch_tmp'] = str(self.scratch_base / 'role-tmp') + '/<seq>-<role> (0700, one per dispatch, TMPDIR/TMP/TEMP)'
        if vendor == 'claude':
            flags['claude_child_env'] = CLAUDE_CHILD_ENV
            flags['claude_bash_sandbox'] = self._claude_sandbox_settings(sandbox_role)
            flags['claude_os_denial_probe'] = str(self._claude_os_probe_path('gate-probe' if prefix == 'gate' else 'probe'))   # frozen legacy field, as surface_version
        if vendor == 'codex':
            flags['ignore_execpolicy_rules'] = True
            flags['codex_plugins_argv'] = list(CODEX_PLUGINS_OFF)
            flags['codex_reviewer_sandbox'] = codex_reviewer_sandbox_overrides(self._extra_writable_roots())   # v3.6.0
            flags['scratch_tmp'] = str(self.scratch_base / 'role-tmp') + '/<seq>-<role> (0700, one per dispatch, TMPDIR/TMP/TEMP)'
        return flags

    def codex_capabilities(self, workspace=None) -> dict:
        return codex_capability_guard.inspect(self.global_codex_home, workspace or self.workspace,   # rel210-fixCG: every
                                              launch_plugins_off=CODEX_PLUGINS_OFF == ('-c', 'features.plugins=false'))   # Codex argv has it

    def _record_gemini_version(self, receipt: dict) -> None:
        """ADR-21 G8: agy updates itself in the background, so every gemini turn records `agy --version`; a change since the
        previous gemini turn is a NOTE, never a HOLD."""
        try:
            result = subprocess.run([receipt['command'][0], '--version'], stdin=subprocess.DEVNULL, text=True, capture_output=True,
                                    timeout=10 * timeout_scale.env_factor(), env=cli_env())
            version = result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else 'UNAVAILABLE'
        except (OSError, subprocess.SubprocessError):
            version = 'UNAVAILABLE'
        receipt['gemini_cli_version'] = version
        if (previous := self.state.get('gemini_cli_version')) and previous != version:
            receipt['gemini_cli_version_previous'] = previous
            print(f'NOTE: agy version changed since the previous gemini turn ({previous} -> {version}); agy updates itself, the turn runs')
        self.state['gemini_cli_version'] = version

    def _author_sandbox_overrides(self) -> dict:
        return {
            'sandbox': 'workspace-write',
            'sandbox_workspace_write.writable_roots': [str(self.author_temp_dir), *self._extra_writable_roots()],
            'sandbox_workspace_write.exclude_tmpdir_env_var': False,
            'sandbox_workspace_write.exclude_slash_tmp': True,
            'sandbox_workspace_write.network_access': True,   # v3.6.0 (owner 2026-11-08): network on for Codex roles
            'TMPDIR': str(self.author_temp_dir),
        }

    def _extra_writable_roots(self) -> list[str]:
        """The run's extra_writable_roots (validated and fixed at run start; empty by default)."""
        return list(getattr(getattr(self, 'args', None), 'extra_writable_roots', None) or [])

    def _author_sandbox_config_args(self) -> list[str]:
        return codex_sandbox_config_args(self._author_sandbox_overrides())

    def _author_environment(self) -> dict:
        return {**os.environ, **winplat.temp_env(self.author_temp_dir)}

    def _env_names_now(self) -> list[str]:   # ENV-NAME: the secret env-var names the Claude sandbox denies in this environment
        return sorted(entry['name'] for entry in self._claude_sandbox_settings('author')['sandbox']['credentials']['envVars'])

    def _note_env_names(self) -> None:
        """A credential-like name that appeared or went since the run last looked gets one NOTE. What is present is compared,
        not the deny list, which names some variables whether or not they are set. The sandbox settings already follow the
        environment, so nothing stops."""
        now = secret_env_names_present()
        known = self.state.get('env_names', self.state.get('env_present_at_start'))
        if known is None:   # a run saved by an earlier release: what its frozen dispatch denies, else what is here now
            saved = self.state.get('role_dispatch_manifest')
            denied = manifest_env_names(saved) if isinstance(saved, dict) else set()
            # its dispatch cannot say which of the always-denied names were set, so those present now count as known
            known = sorted((denied - ALWAYS_DENIED_ENV_NAMES) | (ALWAYS_DENIED_ENV_NAMES & set(now))) if denied else now
            self.state.setdefault('env_present_at_start', known)
        added, removed = sorted(set(now) - set(known)), sorted(set(known) - set(now))
        self.state['env_names'] = now
        if added or removed:
            self.save()
            self._operator_note('NOTE: denied credential env-var names changed since the run started (added: ' +
                                (', '.join(added) or 'none') + '; removed: ' + (', '.join(removed) or 'none') +
                                '); the roles are denied the names present now')

    def _leave_out_new_env_names(self, env: dict) -> None:
        """Native Windows has no sandbox that can deny a name: one that was not there at the start is left out of the role's
        environment."""
        if not winplat.IS_WINDOWS:
            return
        started = {name.upper() for name in self.state.get('env_present_at_start', [])}
        for name in secret_env_names_present():
            if name.upper() not in started:
                env.pop(name, None)

    def _rebind_env_names(self, current: dict) -> None:
        """Put the names present now into an intact saved manifest, when that makes it reconcile with the current one."""
        saved = self.state.get('role_dispatch_manifest')
        digest = lambda value: hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if (not isinstance(saved, dict) or saved == current or self.state.get('role_dispatch_manifest_version') != 1
                or digest(saved) != self.state.get('role_dispatch_manifest_sha256')):
            return
        now = self._env_names_now()
        old = manifest_env_names(saved)
        if not old or old == set(now):
            return
        renamed = with_env_names(saved, now)
        paths = {key: current[key] for key in ('agents_dir', 'gate_prompt_path')}
        if current in (renamed, v360_sandbox_migration(renamed)) or paths.keys() <= renamed.keys() and {**renamed, **paths} == current:
            self._note_env_names()   # before the manifest moves: an older run takes its known names from it
            self.state['role_dispatch_manifest'], self.state['role_dispatch_manifest_sha256'] = renamed, digest(renamed)
            self.save()

    def reviewer_flags_digest(self) -> str:
        raw = json.dumps(self.reviewer_flags(), sort_keys=True, separators=(',', ':')).encode()
        return hashlib.sha256(raw).hexdigest()

    def gate_flags_digest(self) -> str:
        return hashlib.sha256(json.dumps(self.gate_flags(), sort_keys=True, separators=(',', ':')).encode()).hexdigest()

    def _claude_author_edit_rules(self, workspace: Optional[Path] = None) -> tuple[list[str], list[str]]:
        """Path-scoped Edit rules for the Claude author (they cover Write too): only the effective workspace is editable."""
        workspace, context = Path(workspace or self.workspace).resolve(), self.context.resolve()
        home = Path.home().resolve()
        homes = [home / name for name in ('.claude', '.codex', '.ssh', '.aws')]
        run_dir = self.run_dir.resolve()
        roots = [context, run_dir, *homes]
        # CA1 (v3.4.1): the v3.4.0 run root <ws>/.review-loop/runs/<id> (gitignored, admitted by prepare_run_directory) may hold
        # the context; the settings deny Edit(//run_dir/**) and the Bash denyWrite on run_dir protect it (deny overrides allow).
        in_repo_run = (workspace / '.review-loop' / 'runs') in run_dir.parents and run_dir in context.parents
        if (re.search(r'[*?\[\]{}(),]', str(workspace)) or workspace in context.parents and not in_repo_run or workspace in (home, *home.parents)
                or any(root == workspace or root in workspace.parents for root in roots)):
            raise ValueError('the workspace must not be the filesystem root, the home dir or an ancestor of it, hold the context dir, '
                             'sit inside the context, run dir or a denied home dir (~/.claude, ~/.codex, ~/.ssh, ~/.aws), '
                             'or hold rule metacharacters')
        rule = lambda path, tail: f'Edit(//{winplat.claude_rule_path(path)}{tail})'   # WI-WIN: //c/Users/... on Windows
        # No '//parent/*' sibling deny: gitignore-style matching could cover the workspace itself; siblings are not allowed anyway.
        return [rule(workspace, '/**')], [rule(context, '/**'), rule(home / '.cache' / 'review-loop' / 'probe-pass', '/**'), *(f'Edit(~/{home.name}/**)' for home in homes)]   # P0-4 V4

    def _claude_sandbox_settings(self, role: str) -> dict:
        """Strict OS boundary for Claude Bash, independent of Claude tool permissions. WI-WIN D1: native Windows has no Claude
        Code Bash sandbox, so there it is off (the same nested shape, which helpers read); tool permissions still bound the roles."""
        secret_names = set(secret_env_names_present()) | ALWAYS_DENIED_ENV_NAMES
        credential_paths = (
            '~/.aws', '~/.ssh', '~/.config/gcloud', '~/.config/gh',
            '~/.docker/config.json', '~/.git-credentials', '~/.netrc', '~/.npmrc', '~/.pypirc',
            '~/.kube/config', '~/.azure',
        )
        credential_dirs = ('~/.aws', '~/.ssh', '~/.config/gcloud', '~/.config/gh', '~/.azure')
        # WI-WIN W4b: with the Bash sandbox off nothing hides these files, so on Windows the Read tool is denied them (Bash can still
        # read them: an accepted residual under D1).
        read_denies = [f'Read({path}/**)' if path in credential_dirs else f'Read({path})' for path in credential_paths] if winplat.IS_WINDOWS else []
        return {
            'disableAllHooks': True,
            'sandbox': {
                'enabled': not winplat.IS_WINDOWS,
                'failIfUnavailable': not winplat.IS_WINDOWS,
                'allowUnsandboxedCommands': False,
                'autoAllowBashIfSandboxed': False,
                'excludedCommands': [],
                'network': {'strictAllowlist': False, 'allowedDomains': ['*'], 'allowLocalBinding': False},   # v3.6.0 (owner 2026-11-08): network on
                'credentials': {
                    'envVars': [{'name': name, 'mode': 'deny'} for name in sorted(secret_names)],
                    'files': [{'path': path, 'mode': 'deny'} for path in credential_paths],
                },
                'filesystem': {
                    'denyWrite': [str(self.run_dir)]
                                 + ([str(self.context)] if role == 'author' and not self.context.is_relative_to(self.run_dir) else [])   # a context outside run_dir (kept: part of the frozen manifest)
                                 + ([str(probe_cache_root())] if role == 'author' and ((r := probe_cache_root().resolve()) == (w := self.workspace.resolve()) or r in w.parents or w in r.parents) else []),   # P0-4b: an overlapping workspace would make the cwd-bound Bash sandbox cover the cache
                    **({'allowWrite': extra} if (extra := self._extra_writable_roots()) else {}),   # v3.6.0: the run's extra_writable_roots, as for Codex roles; absent by default
                },
            },
            'permissions': {
                'deny': [f'Edit(//{winplat.claude_rule_path(self.run_dir)}/**)', *read_denies],
            },
        }

    def _claude_os_probe_path(self, role: str = 'probe') -> Path: return self.scratch_parent / ('.paired-session-os-probe-' + hashlib.sha256((str(self.run_dir) + ('|gate-probe' if role == 'gate-probe' else '')).encode()).hexdigest()[:16])   # G-a K2: the gate probe's OS-only target differs from the reviewer probe's

    def _validate_resume_args(self) -> None:
        if Path(self.state['workspace']) != self.workspace or Path(self.state['workitem']) != self.workitem:
            raise ValueError('resume workspace/workitem differs from state')
        if getattr(self.args, 'quality_writers_requested', None) not in (None, self.args.quality_writers):   # D09 §4
            raise ValueError('resume configuration differs: quality_writers')
        if getattr(self.args, 'resume_timeout', None) is not None and self.args.action != 'resume':
            raise ValueError('--resume-timeout is accepted only with resume')
        invocation_cap_override = getattr(self.args, 'max_invocations_explicit', False)
        exec_timeout_override = getattr(self.args, 'exec_turn_timeout_explicit', False)
        if self.args.action == 'resume':
            saved_cap = self.state['config']['max_invocations']
            if not invocation_cap_override:
                self.args.max_invocations = saved_cap
            elif self.args.max_invocations < saved_cap:
                raise ValueError(f'--max-invocations cannot lower saved value {saved_cap}')
            original_timeout = self.state['config']['timeout']
            requested_timeout = getattr(self.args, 'resume_timeout', None)
            if requested_timeout is not None:
                if requested_timeout < original_timeout or requested_timeout > MAX_RESUME_TIMEOUT_SECONDS:
                    raise ValueError('--resume-timeout must be between the saved timeout and '
                                     f'{MAX_RESUME_TIMEOUT_SECONDS} seconds')
                self.args.timeout = requested_timeout
            else:
                self.args.timeout = original_timeout
            saved_exec_timeout = self.state['config']['exec_turn_timeout']
            requested_exec_timeout = (getattr(self.args, 'exec_turn_timeout', None)
                                      if exec_timeout_override else None)
            if requested_exec_timeout is None:
                self.args.exec_turn_timeout = saved_exec_timeout
            else:
                requested_exec_timeout = resolve_exec_turn_timeout(
                    requested_exec_timeout, self.args.timeout)
                if requested_exec_timeout < saved_exec_timeout:
                    raise ValueError(f'--exec-turn-timeout cannot lower saved value {saved_exec_timeout}')
        else:
            requested_exec_timeout = getattr(self.args, 'exec_turn_timeout', None)
            self.args.exec_turn_timeout = resolve_exec_turn_timeout(
                requested_exec_timeout, self.args.timeout)
        allow_overrides = self.args.action == 'resume' and not self.args.polish
        explicit = getattr(self.args, 'explicit_role_flags', ())
        saved = self._restore_role_policy(explicit, allow_overrides=allow_overrides)
        validate_role_models(self.args)
        if allow_overrides:
            refuse_foreign_changed_models(vars(self.args), saved)
            self._check_switch_independence(saved)
        for key, _ in GUIDANCE_KEYS:   # L105: fixed at run start; a resume without the flag keeps the saved text
            if getattr(self.args, key, None) is None: setattr(self.args, key, self.state['config'][key])
        if getattr(self.args, 'wi_deadline', None) is None:   # F2: the deadline is fixed at run; resume keeps it, a different value is refused below
            self.args.wi_deadline = self.state['config'].get('wi_deadline')
        elif 'wi_deadline' not in self.state['config']:
            raise ValueError('--wi-deadline is fixed at run start (the run that creates the run directory); '
                             'this run directory was created without one')
        recorded_roots = self.state['config'].get('extra_writable_roots', [])   # fixed at run start, like the deadline
        try: profile_roots = validate_extra_writable_roots(getattr(self.args, 'extra_writable_roots', None) or [], self.run_dir)
        except ValueError: profile_roots = None
        if profile_roots != recorded_roots and (getattr(self.args, 'extra_writable_roots', None) or recorded_roots):
            print('NOTE: extra_writable_roots is fixed at run start; using the recorded list (start a new run to change it)')
        self.args.extra_writable_roots = list(recorded_roots)
        self._resume_test_command()
        current_config = self._config(saved=self.state['config'])
        raised = {'timeout': getattr(self.args, 'resume_timeout', None) is not None,
                  'max_invocations': invocation_cap_override, 'exec_turn_timeout': exec_timeout_override}
        skip = lambda key: self.args.action == 'resume' and raised.get(key, False)   # the three values a resume may raise
        refreeze_gate_prompt = refreeze_commands = False
        for key, value in self.state['config'].items():
            if skip(key) or (allow_overrides and key in ROLE_RESUME_DESTS) or key == 'known_failures':   # WI-KIF: below
                continue
            if key == 'max_exec_rounds' and not getattr(self.args, 'max_exec_rounds_explicit', False):
                self.args.max_exec_rounds = value   # WI-GATE1 R1: a run saved under the old default 4 keeps its cap
                continue
            if key == 'host_tests':
                if not getattr(self.args, 'host_tests_explicit', False):
                    self.args.host_tests = value
                    continue
                if self.args.action == 'resume':
                    continue   # recorded below
            if key == 'skip_quality_polish':
                if not getattr(self.args, 'skip_quality_polish_explicit', False):
                    self.args.skip_quality_polish = value
                    continue
                if (self.args.action == 'resume' and self.state['config'].get('lifecycle_mode') == 'on'
                        and not self.state['config'].get('review_report')
                        and value is False and current_config[key] is True):
                    continue
            current = current_config[key]
            if key == 'workitem_reviewer_commands' and current != value:
                if self.state['config'].get('lifecycle_mode') != 'on':   # v3.7.0: recorded with a NOTE once nothing else differs
                    refreeze_commands = True
                    continue
                reason = REVIEWER_BLOCK_CHANGED_ON
                self.hold(reason)
                raise RuntimeError(reason)
            if current != value:
                if key == 'gate_prompt' and all(str(v).startswith('<bundled-default>:') for v in (value, current)):
                    refreeze_gate_prompt = True
                    continue   # every other key is still compared before anything is recorded
                raise ValueError(('role models are fixed for this run: ' if key in ROLE_DESTS else
                                  'resume configuration differs: ') + key)
        explicit_host = getattr(self.args, 'host_tests_explicit', False)
        if explicit_host and self.args.action != 'resume' and 'host_tests' not in self.state['config'] and self.args.host_tests != 'off':
            raise ValueError('resume configuration differs: host_tests')
        host_change = (self.args.action == 'resume' and explicit_host and not self.state['config'].get('review_report')
                       and self.args.host_tests != self.state['config'].get('host_tests', 'off'))
        reseal_host = host_change and self._known_failure_refreeze_bound()   # before anything is mutated or saved
        declared = current_config.get('known_failures', [])
        refreeze_known = (self.args.action == 'resume'   # WI-KIF: the operator changes the declaration only at resume
                          and declared != self.state['config'].get('known_failures', []))
        reseal_known = refreeze_known and self._known_failure_refreeze_bound()   # R2: before anything is mutated or saved
        if allow_overrides:
            try:
                self._check_resume_route()
                if (self.state['status'] not in ('DONE', 'ACCEPTED', 'CLOSED', 'REPORTED', 'ABORTED')
                        and not (self.state.get('active') or self.state.get('uncertain_active') or self.state.get('rate_limit_wait')
                                 or self.state.get('terminal_hold_kind') == 'rejection_limit'
                                 or self._reduced_plan_status() == 'held')):
                    self._refuse_past_deadline('resume')
                    self._resume_deadline_checked = True
            except ValueError:
                # These refusals occur before the CLI enters its resume notice handler.
                requested_roles, requested_polish = self._requested_resume_options()
                self._ignored_options_note(list(requested_roles), unsaved_polish=requested_polish)
                raise
        if refreeze_known:
            self._refreeze_known_failures(declared, reseal=reseal_known)
        if host_change:
            self._change_host_tests(self.args.host_tests, reseal=reseal_host)
        if refreeze_gate_prompt:
            self._refreeze_bundled_gate_prompt()
        if refreeze_commands:
            self._refreeze_reviewer_commands(current_config['workitem_reviewer_commands'])
        if allow_overrides:
            self._switch_dispatch_manifest(saved)

    def _resume_test_command(self) -> None:
        """v3.7.2: a resume without --test-command (or --no-test-command) uses the saved command; only an explicitly
        different value is refused, naming both."""
        if 'test_command' not in self.state['config']:
            return
        saved = self.state['config']['test_command']
        given = getattr(self.args, 'test_command_given', None)
        if given is None:   # a Coordinator built without main(): a default is not an explicit command
            given = bool(getattr(self.args, 'no_test_command', False)) or not isinstance(self.args.test_command, DefaultTestCommand)
        current = self.args.test_command
        if not given:
            if current != saved and self.args.action == 'resume':
                print(saved_test_command_note(saved, current))
            self.args.test_command = saved
        elif current != saved:
            raise ValueError(f'resume configuration differs: test_command (saved: {saved!r}; given: {current!r}); omit '
                             '--test-command to use the saved value, or start a new run')

    def _refreeze_reviewer_commands(self, current: list) -> None:
        """v3.7.0, lifecycle off: the work item's reviewer-commands block changed; the run records the new block and goes on."""
        self.state.setdefault('reviewer_command_refreezes', []).append(
            {'time': time.strftime(UTC_FORMAT, time.gmtime()), 'from': self.state['config']['workitem_reviewer_commands'], 'to': current})
        self.state['config']['workitem_reviewer_commands'] = current
        self._refresh_resumed_config_digest()
        self.save()
        self._operator_note("NOTE: the work item's reviewer commands changed; the run uses the new block")

    def _change_host_tests(self, mode: str, reseal: bool) -> None:
        """H8: an explicit --host-tests on resume replaces the frozen value; the change is recorded."""
        before = self.state['config'].get('host_tests', 'off')
        self.state.setdefault('host_tests_changes', []).append(
            {'time': time.strftime(UTC_FORMAT, time.gmtime()), 'from': before, 'to': mode})
        self.state['config']['host_tests'] = mode
        if reseal:
            self._refresh_resumed_config_digest()
        self.save()
        self._operator_note(f'NOTE: host_tests changed from {before} to {mode} (recorded; applies from this resume)')

    def _known_failure_refreeze_bound(self) -> bool:
        """WI-KIF R2: whether a known-failure re-freeze may re-seal the role dispatch manifest: the saved manifest and its
        config binding verify, as a resume role change checks them. An unverified one is never re-sealed: lifecycle on
        refuses here, before anything is mutated or saved (its dispatch would refuse it anyway); lifecycle off, which
        does not verify the manifest, records the change and leaves the manifest as saved."""
        manifest = self.state.get('role_dispatch_manifest')
        digest = lambda value: hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        bound = (isinstance(manifest, dict) and self.state.get('role_dispatch_manifest_version') == 1
                 and digest(manifest) == self.state.get('role_dispatch_manifest_sha256')
                 and digest(self.state['config']) == manifest.get('config_sha256'))
        if not bound and self.state['config'].get('lifecycle_mode') == 'on':
            raise RuntimeError('frozen role dispatch changed; abort or start a new run')
        return bound

    def _refreeze_known_failures(self, current: list, reseal: bool = True) -> None:
        """WI-KIF: the work item's `known-failure:` lines changed before an operator resume; the run records the change
        and uses the new declaration from this resume on (it only reclassifies test evidence, so both lifecycle modes)."""
        before = self.state['config'].get('known_failures', [])
        self.state.setdefault('known_failure_refreezes', []).append(
            {'time': time.strftime(UTC_FORMAT, time.gmtime()), 'from': before, 'to': current})
        if current:
            self.state['config']['known_failures'] = current
        else:
            self.state['config'].pop('known_failures', None)
        if reseal:
            self._refresh_resumed_config_digest()
        self.save()
        changes = [f'+{test}' for test in current if test not in before] + [f'-{test}' for test in before if test not in current]
        self._operator_note(f"NOTE: known-failure lines changed: {', '.join(changes)} (recorded; applies from this resume)")

    @property
    def known_failures(self) -> tuple:
        """WI-KIF: the run's frozen known-failure ids (empty without a declaration)."""
        return tuple(((getattr(self, 'state', None) or {}).get('config') or {}).get('known_failures') or ())

    def save(self) -> None:
        with self._save_lock:
            atomic_json(self.state_path, self.state)

    def _head_commit(self) -> Optional[str]:
        proc = candidate_tree.run_bounded(candidate_tree.git_command('rev-parse', '--verify', 'HEAD', cwd=self.workspace), cwd=self.workspace,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
        return proc.stdout.strip() if proc.returncode == 0 else None

    def _head_ref(self) -> Optional[str]:   # the branch HEAD names, None when detached
        return self._git(['symbolic-ref', '-q', 'HEAD'], ok=(0, 1)).strip() or None

    def _index_digest(self, tree: Optional[str] = None) -> str:
        """The index entries (`ls-files -s`; a stat refresh changes nothing), or those `read-tree <tree>` would give."""
        index = self.internal / f'index-digest-{uuid.uuid4().hex[:8]}'
        env = {**candidate_tree.git_env(), **({'GIT_INDEX_FILE': str(index)} if tree else {})}
        try:
            if tree: subprocess.run(candidate_tree.git_command('read-tree', tree, cwd=self.workspace), cwd=self.workspace,
                                    env=env, check=True, capture_output=True, timeout=600)
            return hashlib.sha256(subprocess.run(candidate_tree.git_command('ls-files', '-s', '-z', cwd=self.workspace),
                                                 cwd=self.workspace, env=env, check=True, capture_output=True,
                                                 timeout=600).stdout).hexdigest()
        finally:
            index.unlink(missing_ok=True)

    def _git(self, args: list[str], ok=(0,), raw: bool = False) -> str:
        """`raw` keeps git's own line endings; the text mode default turns `\\r\\n` and a bare `\\r` into `\\n`."""
        proc = candidate_tree.run_bounded(candidate_tree.git_command(*args, cwd=self.workspace), cwd=self.workspace, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, **({} if raw else {'text': True, 'encoding': 'utf-8', 'errors': 'replace'}))
        if raw:
            proc.stdout, proc.stderr = proc.stdout.decode(errors='replace'), proc.stderr.decode(errors='replace')
        if proc.returncode not in ok:
            raise RuntimeError('git ' + ' '.join(args) + ' failed: ' + proc.stderr.strip())
        return proc.stdout

    def _git_names(self, args: list[str]) -> list[str]:   # LG1-e: -z output read as bytes, so a non-UTF-8 name survives
        raw = candidate_tree.run_bounded(candidate_tree.git_command(*args, cwd=self.workspace), cwd=self.workspace,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout
        return [name for name in raw.decode(errors='surrogateescape').split('\0') if name]

    def _ignored_paths(self, workspace: Path, names: list) -> set:   # F3: which of these paths git ignores (tracked ones never)
        proc = candidate_tree.run_bounded(candidate_tree.git_command('check-ignore', '-z', '--stdin', cwd=workspace), cwd=workspace,
                                          input=b''.join(os.fsencode(name) + b'\0' for name in names), timeout=10,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if proc.returncode not in (0, 1):
            raise RuntimeError('git check-ignore failed: ' + proc.stderr.decode(errors='replace').strip()[:200])
        return {os.fsdecode(name) for name in proc.stdout.split(b'\0') if name}

    def _record_ignored_config(self, receipt: dict, before: dict, after: dict) -> None:
        """F3: report (never hold) the ignored executable-config files a writer turn created or changed."""
        if notes := [note for note in (before.get('note'), after.get('note')) if note]:
            receipt['ignored_config_note'] = '; '.join(notes)
        if 'failed' in (before.get('note') or ''):
            return   # nothing to compare against: the note says so
        if written := ignored_config.written(before, after):
            receipt['ignored_config_written'] = written
            self.state['ignored_config_written'] = sorted({*self.state.get('ignored_config_written', []), *written})
            print('WARNING: the author wrote ignored executable-config files that no reviewer sees: ' + ', '.join(written)
                  + '; inspect them before an editor, MCP client or shell runs them')

    def _workspace_names(self) -> list[str]:
        raw = candidate_tree.run_bounded(candidate_tree.git_command('ls-files', '-co', '--exclude-standard', '-z', cwd=self.workspace),
                             cwd=self.workspace, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             check=True).stdout
        return sorted(name for name in raw.decode(errors='surrogateescape').split('\0') if name)

    @property
    def mirror_base(self) -> Path:
        """Legacy mirrors stay frozen in internal/; new runs keep workspace copies external."""
        return self.internal if self.scratch_base == self.run_dir else self.scratch_base / 'mirrors'

    def _archive_mirror(self, source: Path, archive: Path) -> None:
        """Publish a persistent baseline without a walkable workspace tree in the repo."""
        archive.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=archive.name + '.', dir=archive.parent)
        os.close(fd)
        try:
            with tarfile.open(temporary, 'w', dereference=False) as bundle:
                for child in sorted(source.iterdir()):
                    bundle.add(child, arcname=child.name)
            os.replace(temporary, archive)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _extract_mirror(self, archive: Path, target: Path) -> Path:
        # Scratch cleaners or interrupted captures can leave an incomplete tree.
        # Trust only mirrors extracted by this coordinator, never a prior process.
        if target.name in self._extracted_mirrors and target.is_dir():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=target.name + '.', dir=target.parent))
        try:
            with tarfile.open(archive, 'r:') as bundle:
                members = bundle.getmembers()
                for member in members:
                    if Path(member.name).is_absolute() or '..' in member.name.replace('\\', '/').split('/'):
                        raise ValueError('unsafe baseline archive member: ' + member.name)
                    # Mirrors contain only directories, regular files and symlinks.
                    if not (member.isdir() or member.isfile() or member.issym()):
                        raise ValueError('unsupported baseline archive member: ' + member.name)
                if hasattr(tarfile, 'data_filter'):
                    # data_filter normally strips mode bits; copy2 mirror semantics retain them.
                    def mirror_filter(member, destination):
                        checked = copy.copy(member)
                        if checked.issym():
                            # Preserve workspace link text, including outside targets; links are leaves.
                            checked.linkname = '.'
                        filtered = tarfile.data_filter(checked, destination)
                        if filtered is not None:
                            filtered.mode = member.mode
                            filtered.linkname = member.linkname
                        return filtered
                    bundle.extractall(temporary, members=members, filter=mirror_filter)
                else:  # Python 3.9: reject writes through symlink parents, allow symlink leaves.
                    links = {m.name.rstrip('/') for m in members if m.issym()}
                    for member in members:
                        parts = member.name.split('/')
                        if any('/'.join(parts[:i]) in links for i in range(1, len(parts))):
                            raise ValueError('baseline archive writes through a symlink: ' + member.name)
                    bundle.extractall(temporary, members=members)
            if target.exists():
                (winplat.rmtree if winplat.IS_WINDOWS else shutil.rmtree)(target)
            os.replace(temporary, target)
            self._extracted_mirrors.add(target.name)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
        return target

    def _baseline(self, name: str) -> Path:
        target = self.mirror_base / name
        archive = self.internal / (name + '.tar')
        if self.mirror_base != self.internal and archive.is_file():
            return self._extract_mirror(archive, target)
        return target

    def _capture_baseline(self, name: str) -> Path:
        target = self.mirror_base / name
        self._mirror_workspace(target)
        if self.mirror_base == self.internal:
            return target
        archive = self.internal / (name + '.tar')
        self._archive_mirror(target, archive)
        self._extracted_mirrors.discard(name)
        return archive

    def _cleanup_scratch(self) -> None:
        if self.state.get('scratch_root') and self.scratch_base != self.run_dir:
            (winplat.rmtree if winplat.IS_WINDOWS else shutil.rmtree)(self.scratch_base, ignore_errors=True)
        prefix = claude_temp_prefix(self.run_dir)
        for folder in prefix.parent.glob(prefix.name + '-*'): shutil.rmtree(folder, ignore_errors=True)

    def _mirror_workspace(self, target: Path) -> None:
        if target.exists():   # W10: copy2 keeps a workspace file's read-only attribute on Windows
            (winplat.rmtree if winplat.IS_WINDOWS else shutil.rmtree)(target)
        target.mkdir(parents=True)
        for name in self._workspace_names():
            source, destination = self.workspace / name, target / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if source.is_symlink():
                destination.symlink_to(os.readlink(source))
            elif source.is_file():
                shutil.copy2(source, destination)

    def _delta_patch(self, raw: bool = False) -> tuple[str, list[str]]:
        """The run's change: tracked changes against the base plus every new untracked file, and those untracked names.
        `raw` (the secret scan) keeps the line endings of the files, so that one patch line is one line of the file."""
        base = self.state.get('base_commit')
        diff = ['-c', 'core.quotepath=false', 'diff', *candidate_tree.NO_EXT_DIFF, '--src-prefix=a/', '--dst-prefix=b/']   # whatever diff.mnemonicPrefix or diff.noprefix the operator's git config sets
        tracked = self._git([*diff, '--binary', base, '--'] if base else [*diff, '--binary', '--'], raw=raw)
        untracked = self._git_names(['ls-files', '-z', '--others', '--exclude-standard'])
        additions = []
        for name in untracked:
            additions.append(self._git([*diff, '--no-index', '--binary', '--', '/dev/null', name], ok=(0, 1), raw=raw))
        return tracked + ''.join(additions), untracked

    @candidate_tree.in_filter_scope
    def materialize_review_context(self) -> None:
        """Create program-owned, read-only review views without reviewer Git Bash access."""
        base = self.state.get('base_commit')
        stat = self._git(['-c', 'core.quotepath=false', 'diff', *candidate_tree.NO_EXT_DIFF, *STAT_FULL_PATHS, base, '--'] if base else
                         ['-c', 'core.quotepath=false', 'diff', *candidate_tree.NO_EXT_DIFF, *STAT_FULL_PATHS, '--'])
        delta, untracked = self._delta_patch()
        untracked_stat = ''.join(f'UNTRACKED {name} ({(self.workspace / name).lstat().st_size} bytes)\n'
                                 for name in untracked)
        atomic_text(self.context / 'delta.patch', delta)
        atomic_text(self.context / 'delta.stat', stat + untracked_stat)
        atomic_text(self.context / 'status.txt', self._git(['-c', 'core.quotepath=false', 'status', '--short', '--untracked-files=all']))
        since = self.context / 'delta-since-last-review.patch'
        baseline = self._baseline('last-review')
        if self.state.get('reviews_completed', 0) and baseline.exists():
            atomic_text(since, self._mirror_diff(baseline))
        elif since.exists():
            since.unlink()
        hold = self.context / SECURITY_HOLD_PATCH   # WI-POSTGATE E: the narrow SECURITY loop reviews the fix delta
        fix = self._security_fix_active()
        if fix and fix.get('mirror') and (baseline := self._baseline('security-hold')).exists():
            atomic_text(hold, self._mirror_diff(baseline))
        elif hold.exists():
            hold.unlink()

    def _mirror_diff(self, baseline: Path) -> str:
        """The binary diff from a workspace mirror (a review baseline) to a fresh mirror of the workspace."""
        current = self.mirror_base / 'current-review'
        self._mirror_workspace(current)
        proc = candidate_tree.run_bounded(candidate_tree.git_command('-c', 'core.quotepath=false', 'diff', *candidate_tree.NO_EXT_DIFF, '--no-index', '--binary', '--', str(baseline), str(current), cwd=self.workspace),
                              cwd=self.workspace, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace')   # v297-cwd: git >= 2.40 refuses --attr-source outside a repo
        if proc.returncode not in (0, 1):
            raise RuntimeError('git diff --no-index review mirrors failed: ' + proc.stderr.strip())
        (winplat.rmtree if winplat.IS_WINDOWS else shutil.rmtree)(current)
        return proc.stdout

    def capture_review_baseline(self, sequence: Optional[int] = None,
                                phase: Optional[str] = None) -> None:
        self._capture_baseline('last-review')
        reviewed = self.state.setdefault('reviewed_reviewer_sequences', [])
        if sequence is None or sequence not in reviewed:
            self.state['reviews_completed'] = self.state.get('reviews_completed', 0) + 1
            if sequence is not None:
                reviewed.append(sequence)
                if phase:
                    key = f'{phase.lower()}_reviews'
                    self.state[key] = self.state.get(key, 0) + 1
        self.save()

    def open_findings(self) -> list[dict]:
        return [finding for finding in self.state['finding_ledger'] if finding['status'] == 'open']

    def blocking_open_findings(self) -> list[dict]:
        rows = [finding for finding in self.open_findings()   # v3.8.1: the security tag alone does not block; a POLISH-Q
                if blocks_by_severity(finding) and not finding.get('out_of_delta')]   # row outside its pass's delta is advisory
        if worktree_lifecycle.is_worktree(self.state):
            late = self.state['lifecycle'].get('stage') in ('SECURITY', 'DONE')   # only SECURITY can close security rows;
            rows = [row for row in rows if (late or row.get('owner_role') != 'security-reviewer') and   # WI-POSTGATE: a
                    (kind := self._post_gate_class(row)) not in ('decide', 'report') and (late or kind != 'security')]
        return rows   # post-gate 'decide'/'report' row never blocks, a forwarded 'security' row blocks only from SECURITY on

    def _post_gate_class(self, row: dict) -> Optional[str]:
        """WI-POSTGATE: worktree_lifecycle.post_gate_class for a W run's ledger row (None elsewhere)."""
        if not worktree_lifecycle.is_worktree(self.state):
            return None
        return worktree_lifecycle.post_gate_class(row, bool(self.state.get('review_only') or self.state['config'].get('review_report')),
                                                  blocks_by_severity(row) and not row.get('out_of_delta'))

    def _security_owned(self) -> list[dict]:
        """The open rows the SECURITY reviewer disposes: its own and (WI-POSTGATE C) the forwarded POLISH-Q/DOCS security rows."""
        return [row for row in self.open_findings()
                if row.get('owner_role') == 'security-reviewer' or self._post_gate_class(row) == 'security']

    @staticmethod
    def normalize_plan_findings(findings: list[dict]) -> tuple[list[dict], int]:
        """Record confused implementation findings without letting them block PLAN."""
        normalized, out_of_phase = [], 0
        for original in findings:
            finding = dict(original)
            location = str(finding.get('file', '')).strip().lower()
            is_plan = (location in ('plan', 'plan.md') or
                       bool(re.search(r'(^|[/\\])plan\.md(?:$|[\s(:])', location)))
            if not is_plan:
                out_of_phase += 1
                finding['severity'] = 'MINOR'
                if not finding.get('summary', '').startswith('[out-of-phase]'):
                    finding['summary'] = '[out-of-phase] ' + finding.get('summary', '')
            normalized.append(finding)
        return normalized, out_of_phase

    def record_findings(self, source: str, phase: str, origin_round: int,
                        findings: list[dict],
                        finding_indexes: Optional[list[int]] = None) -> list[dict]:
        specialist_owner = source.split(':', 1)[1] if source.startswith('specialist:') else ''
        if source.startswith('specialist:') and not re.fullmatch(r'[A-Za-z0-9_.-]+', specialist_owner):
            raise RuntimeError('specialist finding has no owning role')
        recorded = []
        existing = {row['finding_index']: row for row in self.state['finding_ledger']
                    if row.get('source') == source and row.get('phase') == phase and
                    row.get('origin_round') == origin_round and
                    type(row.get('finding_index')) is int}
        changed = False
        for index, finding in enumerate(findings):
            finding_index = finding_indexes[index] if finding_indexes is not None else index
            prior = existing.get(finding_index)
            if prior:
                recorded.append({'id': prior['id'], **finding})
                continue
            if source != 'adversarial-gate' and (same := self._open_duplicate(source, phase, finding)):   # FIELD-25
                cross_owner = specialist_owner and same.get('owner_role') != source
                evidence = f're-reported by {source} in {phase}; not a new finding'
                if cross_owner:
                    summary = finding.get('summary') or finding.get('recommendation') or str(finding.get('body', '')).partition('\n')[0]
                    evidence = f'also reported by {source}: {summary}'
                history = {'round': origin_round, 'status': same['status'], 'evidence': evidence}
                if not cross_owner or history not in same['status_history']:
                    same['status_history'].append(history)
                    changed = True
                recorded.append({'id': same['id'], **finding})
                continue
            finding_id = f"F{self.state['next_finding_id']:03d}"
            self.state['next_finding_id'] += 1
            severity = str(finding['severity']).upper()
            summary = finding.get('summary') or finding.get('recommendation') or str(finding.get('body', '')).splitlines()[0]
            if (label := CLASS_LABEL_RE.match(str(finding.get('body', '')))) and not CLASS_LABEL_RE.match(summary):
                summary = label.group(0).strip() + ' ' + summary   # FIELD-5: a gate's class label stays visible in the ledger summary
            entry = {'id': finding_id, 'origin_round': origin_round, 'phase': phase,
                     'source': source, 'finding_index': finding_index,
                     'severity': severity, 'file': finding.get('file', ''),
                     'summary': summary, 'status': 'open',
                     **{key: finding[key] for key in ('line_start', 'line_end') if key in finding},
                     'security': bool(finding.get('security')),
                     'failure_scenario': finding.get('failure_scenario', ''),
                     'body': finding.get('body', ''),
                     **{key: finding[key] for key in ('category', 'reachability', 'context_reachability',
                        'advisory_reason', 'post_gate_nonblocking', 'needs_confirmation') if key in finding},
                     'status_history': [{'round': origin_round, 'status': 'open',
                                        'evidence': 'program assigned identity'}]}
            if source.startswith('specialist:'):
                entry['owner_role'] = 'specialist:' + specialist_owner
            if source == 'security-reviewer': entry['owner_role'] = 'security-reviewer'
            self.state['finding_ledger'].append(entry)
            self._progress_finding(entry)
            recorded.append({'id': finding_id, **finding})
            changed = True
        if changed:
            self.write_ledger()
        return recorded

    def _open_duplicate(self, source: str, phase: str, finding: dict) -> Optional[dict]:
        """Prefer an explicit re-report by the same owner, then look for a covering POLISH-Q specialist row."""
        owner = source if source.startswith('specialist:') or source == 'security-reviewer' else None
        claim = ' '.join(CLASS_LABEL_RE.sub('', str(finding.get('summary') or ''), count=1).lower().split())
        rows = self.open_findings()
        if self._uses_converge():
            blocking = blocks_by_severity(finding)
            rows = [row for row in rows if blocks_by_severity(row) == blocking
                    and bool(row.get('needs_confirmation')) == bool(finding.get('needs_confirmation'))]
        same = next((row for row in rows
                     if claim.startswith(row['id'].lower()) and not claim[len(row['id']):][:1].isalnum() and
                     row.get('owner_role') == owner and row['file'] == finding.get('file', '') and
                     row['severity'] == str(finding['severity']).upper() and bool(row.get('security')) == bool(finding.get('security'))), None)
        if same or phase != 'POLISH-Q' or not source.startswith('specialist:'):
            return same
        location = self._specialist_location(finding.get('file'))
        if location is None:
            return None
        blocking = blocks_by_severity(finding) and not finding.get('out_of_delta')
        return next((row for row in rows if row.get('phase') == phase and
                     (row.get('owner_role') or '').startswith('specialist:') and row['owner_role'] != owner and
                     (not blocking or (blocks_by_severity(row) and not row.get('out_of_delta'))) and
                     (not finding.get('security') or row.get('security')) and
                     (str(finding['severity']).upper() != 'SECURITY' or row['severity'] == 'SECURITY') and
                     self._specialist_location(row.get('file')) == location), None)

    def _stage_review_answer(self, answer: dict, owner: str) -> dict:
        """Drop invented IDs on stages without a disposition retry. Leave duplicates for validation."""
        rows = answer.get('prior_findings') or []
        if not rows:
            return answer
        known = {row['id'] for row in self.state['finding_ledger']}
        counts = Counter(row['id'] for row in rows if isinstance(row.get('id'), str))
        dropped = {key for key, count in counts.items() if count == 1 and key not in known}
        if not dropped:
            return answer
        self.progress('dropped unknown dispositions', owner=owner, ids=sorted(dropped))
        return {**answer, 'prior_findings': [row for row in rows if row.get('id') not in dropped]}

    def apply_dispositions(self, dispositions: list[dict], origin_round: int,
                           expected_ids: Optional[list[str]] = None,
                           owner_role: Optional[str] = None, *, validate_only=False,
                           ignored_rows: Optional[list[dict]] = None) -> list[str]:
        """Validate and apply dispositions, returning any missing ids and collecting filtered rows when requested."""
        open_by_id = {finding['id']: finding for finding in self.open_findings()}
        all_by_id = {finding['id']: finding for finding in self.state['finding_ledger']}
        expected = set(expected_ids) if expected_ids is not None else set(open_by_id)
        supplied, invalid = set(), set()
        ignored = set()
        for row in dispositions:
            finding_id = row.get('id')
            if finding_id in supplied or finding_id not in all_by_id:
                invalid.add(finding_id)
            elif (finding_id not in open_by_id and finding_id not in expected and
                  row['disposition'] in ('fixed', 'withdrawn')):
                ignored.add(finding_id)
            supplied.add(finding_id)
        if invalid:
            raise InvalidDispositionIDs('invalid finding dispositions: duplicate or unknown id: ' +
                                        ', '.join(sorted(map(str, invalid))))
        missing = sorted(expected - supplied)
        if missing:
            return missing
        applicable = [row for row in dispositions if row['id'] not in ignored]
        unrequested = sorted(supplied - ignored - expected)
        if unrequested:
            raise InvalidDispositionIDs('invalid finding dispositions: unrequested id: ' + ', '.join(unrequested))
        # The coordinator reconciles its test-failure findings from observed evidence.
        normalized = [{**row, 'disposition': 'still_open'} if all_by_id[row['id']].get('source') == 'test-failure'
                      else row for row in applicable]
        normalized_non_blocking = set()
        for index, row in enumerate(normalized):
            finding = all_by_id[row['id']]
            if ('owner_role' in finding and finding['owner_role'] != owner_role and
                    row['disposition'] in ('fixed', 'withdrawn') and
                    not (owner_role == 'security-reviewer' and self._post_gate_class({**finding, 'status': 'open'}) == 'security')):   # WI-POSTGATE C (a replay sees it closed)
                raise RuntimeError('finding disposition requires its owning specialist')
            replayed = any(
                    item.get('round') == origin_round and item.get('status') == row['disposition']
                    and item.get('evidence') == row['evidence']
                    for item in finding.get('status_history', []))
            if finding['id'] not in open_by_id and not replayed:
                raise RuntimeError('invalid finding dispositions: duplicate or unknown id')
            if (row['disposition'] == 'non_blocking' and
                    (owner_role != 'persistent-reviewer' or not (finding.get('needs_confirmation') or replayed))):
                normalized[index] = applicable[index] = {**row, 'disposition': 'still_open'}
                normalized_non_blocking.add(row['id'])
        if validate_only:
            return []
        if ignored_rows is not None:
            ignored_rows.extend(row for row in dispositions if row['id'] in ignored)
        if ignored or normalized_non_blocking:
            dispositions[:] = applicable
        if ignored:
            print('NOTE: ignored dispositions for closed findings: ' + ', '.join(sorted(ignored)))
        changed = False
        noted = []
        for row in normalized:
            finding = all_by_id[row['id']]
            disposition = row['disposition']
            if any(item.get('round') == origin_round and item.get('status') == disposition
                   and item.get('evidence') == row['evidence']
                   for item in finding.get('status_history', [])):
                continue
            finding['status_history'].append({'round': origin_round, 'status': disposition,
                                              'evidence': row['evidence']})
            if row['id'] in normalized_non_blocking:
                noted.append(row['id'])
            if owner_role == 'persistent-reviewer' and finding.pop('needs_confirmation', None):
                if self._uses_converge():
                    if disposition == 'still_open' and (fixed := self._confirmed_shadow_fix(finding, row, origin_round)):
                        finding.update(confirmed_regression=origin_round, regressed_finding_id=fixed)
                    else:
                        finding['advisory_reason'] = LATE_SHADOW_ADVISORY
                elif disposition == 'still_open':
                    finding['confirmed_regression'] = origin_round
                elif disposition == 'non_blocking':
                    finding['post_gate_nonblocking'] = True
            if disposition in ('fixed', 'withdrawn'):
                finding['status'] = disposition
                self._progress_finding(finding)
            changed = True
        if changed:
            self.write_ledger()
        if noted:
            print('NOTE: non_blocking recorded as still_open for finding IDs: ' + ', '.join(sorted(noted)))
        return []

    def _confirmed_shadow_fix(self, finding: dict, disposition: dict, sequence: int) -> Optional[str]:
        source, reviewer = (next((turn for turn in self.state['turns'] if turn['sequence'] == seq), {})
                            for seq in (finding['origin_round'], sequence))
        if not source.get('snapshot_before') or source['snapshot_before'] != reviewer.get('snapshot_before'):
            return None
        cited = set(LEDGER_ID_RE.findall(disposition['evidence']))
        return next((row['id'] for row in self.state['finding_ledger'] if row['id'] in cited
                     and any(item['status'] == 'fixed' and item['round'] < finding['origin_round']
                             for item in row['status_history'])), None)

    _progress_seq_n, _progress_label, _progress_warned = None, None, False

    def progress(self, kind: str, **fields) -> None:
        """PL: one event as a stdout line and a RUN/progress.jsonl row. Callers pass ids, counts and ledger summaries only; this never raises and never touches state."""
        try:
            fields.setdefault('label', self._progress_label)
            row = {'ts': time.strftime(UTC_FORMAT, time.gmtime()), 'kind': kind, **fields}
            fd = os.open(self.run_dir / 'progress.jsonl', os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0), 0o600)
            with os.fdopen(fd, 'r+b') as log:
                if not stat.S_ISREG(os.fstat(fd).st_mode): raise OSError('not a regular file')
                if self._progress_seq_n is None: self._progress_seq_n = log.read().count(b'\n')
                self._progress_seq_n += 1
                row['seq'] = self._progress_seq_n
                log.write((json.dumps(row, ensure_ascii=False) + '\n').encode())
            if not getattr(self.args, 'quiet_progress', False): sys.stdout.write(progress_line(row) + '\n'); sys.stdout.flush()   # not print(): the final status line stays the only print of a run
        except Exception as exc:
            if not self._progress_warned:
                self._progress_warned = True
                try: sys.stdout.write('WARNING: progress log unavailable: ' + type(exc).__name__ + '\n'); sys.stdout.flush()
                except Exception: pass   # a closed stdout must not turn a progress failure into a run failure

    def _progress_phase(self, role: str, phase: str) -> None:
        rounds = self.state.get(f'{phase.lower()}_rounds', 0) + (role == 'author')
        label = 'gate' if role == 'gate' else f'{phase} r{rounds}'
        if phase == 'PLAN' and self._reduced_plan_status() in ('author', 'reviewer'):
            label = 'PLAN reduced'
        if label != self._progress_label:
            self._progress_label = label
            self.progress('phase')

    def _progress_finding(self, row: dict) -> None:
        self.progress('finding', id=row['id'], severity=row['severity'], source=row['source'], security=bool(row.get('security')),
                      status=row['status'], summary=' '.join(str(row['summary']).split())[:120])

    def _progress_open(self) -> list[str]:
        return [f"{row['id']} {row['severity']}" + ('+sec' if row.get('security') else '') +
                ('+out-of-delta' if row.get('out_of_delta') else '') for row in self.open_findings()]

    def _progress_terminal(self, status: str, reason: str = '') -> None:
        if status in ('ACCEPTED', 'REPORTED', 'ABORTED'):
            self._cleanup_scratch()
        reason = ' '.join(reason.split())
        if reason.startswith('implementer: '): reason = reason.split(':')[0] + ': (author text withheld)'
        self.progress('terminal', status=status, reason=brief_reason(reason), invocations_used=self.state['invocations_used'], invocation_cap=self.invocation_limit())
        if status in keylog.ENDED and self.state.get('status') == status:   # WI-KEYLOG: after the last progress row
            keylog.finish_run(self.run_dir, self.state)

    def _progress_dispatch(self, role: str, phase: str, fresh: bool, call):
        kind = 'dispatch'
        self._progress_phase(role, phase)
        model, effort = self._model_effort(role)
        who = dict(role=role, vendor=self._role_vendor(role), model=model, effort=effort, fresh=fresh)
        self.progress(kind, step='start', **who)
        started, outcome = time.time(), 'error'
        try:
            result = call()
            outcome = 'ok'
            return result
        except BaseException:
            last = (self.state['turns'] or [{}])[-1]
            if last.get('sequence') == self.state.get('sequence'):
                outcome = 'timeout' if last.get('timed_out') else 'rate-limited' if last.get('error_kind') == 'rate_limited' else 'error'   # V327-RETRY
            if self.state.get('active'): outcome = 'uncertain'
            raise
        finally:
            self.progress(kind, step='end', seconds=round(time.time() - started), outcome=outcome, **who)

    def refused(self, message: str) -> int:
        self._progress_terminal('REFUSED', message)
        print('REFUSED: ' + message)
        return 2

    def write_ledger(self) -> None:
        atomic_json(self.run_dir / 'findings-ledger.json', self.state['finding_ledger'])
        lines = ['# Findings ledger', '',
                 '| ID | Origin | Phase | Source | Severity | File | Summary | Status | History |',
                 '|---|---:|---|---|---|---|---|---|---|']
        for finding in self.state['finding_ledger']:
            history = '; '.join(f"r{x['round']} {x['status']}: {x['evidence']}"
                                for x in finding['status_history'])
            cells = [finding['id'], str(finding['origin_round']), finding['phase'], finding['source'],
                     finding['severity'], finding['file'], finding['summary'],
                     finding['status'] + (' (advisory)' if finding.get('advisory') else ''), history]
            lines.append('| ' + ' | '.join(str(cell).replace('|', '\\|').replace('\n', ' ') for cell in cells) + ' |')
        atomic_text(self.run_dir / 'findings-ledger.md', '\n'.join(lines) + '\n')

    def nonblocking_open_findings(self) -> list[dict]:
        """WI-GATE1 S3: every open row below the blocking threshold (a non-blocking severity, category other, no
        reachability, a post-gate non-regression, or a row outside its pass's delta)."""
        return [row for row in self.open_findings() if not blocks_by_severity(row) or row.get('out_of_delta')
                or self._post_gate_class(row) in ('decide', 'report')]   # WI-POSTGATE: reported after the gate

    @staticmethod
    def findings_are_advisory(findings: list[dict]) -> bool:
        return bool(findings) and not any(blocks_by_severity(row) for row in findings)

    def record_review_verdict(self, sequence: int, phase: str, raw: str, effective: str, rf5=False) -> None:
        self.progress('verdict', verdict=effective, raw=raw if raw != effective else '', rf5_converted=rf5, open=self._progress_open())
        records = self.state.setdefault('review_verdicts', [])
        row = next((item for item in records if item.get('sequence') == sequence), None)
        data = {'sequence': sequence, 'phase': phase, 'reviewer_raw_verdict': raw,
                'effective_verdict': effective}
        row.update(data) if row else records.append(data)

    def mark_advisory_findings(self, findings: list[dict]) -> None:
        ids = {row['id'] for row in findings if row.get('id')}
        for row in self.state['finding_ledger']:
            if row['id'] in ids and row['status'] == 'open':
                row['advisory'] = True
        self.write_ledger()

    def configured_test_failed(self, answer: dict) -> bool:
        return any(command_invokes_test(row.get('command', ''), self.args.test_command)
                   and not observed_test_succeeded(row, self.args.test_command, self.known_failures)
                   for row in answer.get('observed_commands', []))

    def _report_inherited(self, answer: dict) -> Optional[dict]:
        """WI-KIF, report mode: the latest observed run of the configured test, when it failed only on declared ids."""
        row = self._latest_test_observation(answer.get('observed_commands', [])) if self.known_failures else None
        return inherited_test_run(row, self.args.test_command, self.known_failures) if row and row['exit_code'] != 0 else None

    def _report_test_passed(self, answer: dict) -> bool:
        """Report-mode approval proof. Without a declaration any successful observed run counts (as before); with one
        (WI-KIF R2) the latest eligible observation decides, the same row `_report_inherited` records."""
        if not self.known_failures:
            return self.configured_test_succeeded(answer)
        row = self._latest_test_observation(answer.get('observed_commands', []))
        return bool(row) and observed_test_succeeded(row, self.args.test_command, self.known_failures)

    def configured_test_succeeded(self, answer: dict) -> bool:
        return any(observed_test_succeeded(row, self.args.test_command, self.known_failures)
                   for row in answer.get('observed_commands', []))

    @staticmethod
    def advisory_rows(findings: list[dict]) -> list[dict]:
        keys = ('id', 'severity', 'file', 'summary', 'failure_scenario', 'body')
        return [{key: row.get(key, '') for key in keys if row.get(key, '')} for row in findings]

    def advisory_message(self, findings: list[dict], source='approved-advisory') -> str:
        return json.dumps({'source': source, 'status': 'ADVISORY', 'blocking': False,
                           'instruction': 'These findings are explicitly non-blocking.',
                           'findings': self.advisory_rows(findings)}, ensure_ascii=False)

    def write_open_findings(self) -> None:
        rows = [row for row in self.state['finding_ledger']
                if row['status'] == 'open' or row.get('author_disposition') == 'declined']
        lines = ['# Open findings', '',
                 '| ID | Source | Severity | File | Summary | Status | Author response |',
                 '|---|---|---|---|---|---|---|']
        for row in rows:
            response = row.get('author_disposition', '')
            if row.get('author_reason'):
                response += (': ' if response else '') + row['author_reason']
            status = row['status'] + (' (advisory)' if row.get('advisory') else '')
            cells = [row['id'], row['source'], row['severity'], row['file'], row['summary'], status, response]
            lines.append('| ' + ' | '.join(str(cell).replace('|', '\\|').replace('\n', ' ')
                                           for cell in cells) + ' |')
        if not rows:
            lines += ['', 'No open or declined findings.']
        if self.state.get('operator_rulings'):
            lines += ['', '## Operator withdrawals', *self.operator_ruling_lines()]
        if decisions := self._owner_decision_lines():   # WI-POSTGATE F
            lines += ['', worktree_lifecycle.DECISION_HEADING, '', DECISION_NOTE, '', *decisions]
        atomic_text(self.run_dir / 'open-findings.md', '\n'.join(lines) + '\n')

    def _owner_decision_lines(self) -> list[str]:
        """WI-POSTGATE F: the post-gate rows that did not block but need the owner's decision (worktree_lifecycle.owner_decision_lines)."""
        if not worktree_lifecycle.is_worktree(self.state):
            return []
        return worktree_lifecycle.owner_decision_lines(self.state, {row['id']: self._post_gate_class(row) for row in self.open_findings()})

    @staticmethod
    def comparison_findings(answer: dict) -> list[dict]:
        rows = answer.get('full_review', answer.get('findings', []))
        return [{'severity': str(row.get('severity', '')).upper(),
                 'security': bool(row.get('security')), 'file': row.get('file', ''),
                 'summary': row.get('summary') or row.get('recommendation') or
                            next(iter(str(row.get('body', '')).splitlines()), '')} for row in rows]

    def write_comparison(self) -> None:
        lines = ['# Review comparison', '']
        total = {'persistent': 0, 'shadow': 0, 'gate': 0}
        for comparison in self.state['exec_comparisons']:
            sequence = comparison.get('review_sequence')
            heading = f"## EXEC round {comparison['round']}"
            if sequence is not None:
                heading += f" (review turn {sequence})"
            lines += [heading, '',
                      '| Role | Verdict | Severity | File | Summary |',
                      '|---|---|---|---|---|']
            for role in ('persistent', 'shadow', 'gate'):
                result = comparison.get(role)
                if not result:
                    lines.append(f'| {role} | not run |  |  |  |')
                    continue
                findings = result['findings'] or [{}]
                total[role] += len(result['findings'])
                for finding in findings:
                    cells = [role, result['verdict'], finding.get('severity', ''),
                             finding.get('file', ''), finding.get('summary', '')]
                    lines.append('| ' + ' | '.join(str(cell).replace('|', '\\|').replace('\n', ' ')
                                                   for cell in cells) + ' |')
            if comparison.get('effective_verdict'):
                lines += ['', f"Effective workflow verdict: **{comparison['effective_verdict']}**"]
            lines.append('')
        lines += ['## Counts', '', '| Role | Findings |', '|---|---:|',
                  *(f'| {role} | {count} |' for role, count in total.items())]
        if self.state.get('review_verdicts'):
            lines += ['', '## Raw and effective reviewer verdicts', '',
                      '| Phase | Sequence | Reviewer raw | Effective reviewer decision |', '|---|---:|---|---|']
            lines.extend(f"| {row['phase']} | {row['sequence']} | {row['reviewer_raw_verdict']} | {row['effective_verdict']} |"
                         for row in self.state['review_verdicts'])
        lines += ['', f"Final coordinator status: **{self.state['status']}**"]
        lines.append('Acceptance state: **' + self.state.get('acceptance_state', 'IN_PROGRESS') + '**')
        if rows := (self.state.get('acceptance') or {}).get('uncommitted'):   # FIELD-25
            lines.append(f'Uncommitted after acceptance ({uncommitted_cause(self.state)}): ' + ', '.join(rows))
        if self.state.get('pending_operator_note_id'):
            pending = next((row for row in self.state.get('operator_notes', [])
                            if row['id'] == self.state['pending_operator_note_id']), {})
            lines.append('Operator note: undelivered ' + self.state['pending_operator_note_id']
                         + (f" (for {pending['deliver_to']})" if pending.get('deliver_to') else ''))
        if self.state.get('hold_reason'):
            lines.append('Hold reason: ' + self.state['hold_reason'])
        atomic_text(self.run_dir / 'review-comparison.md', '\n'.join(lines) + '\n')

    def hold(self, reason: str, terminal_kind: Optional[str] = None, rate_limited: bool = False) -> str:
        if self.state.get('status') in ('ACCEPTED', 'ABORTED', 'CLOSED', 'REPORTED'):
            return self.state['status']
        report_mode = (self.state.get('config') or {}).get('review_report')
        if reason.startswith(TEST_EVIDENCE_HOLD) and self.args.test_command:
            if report_mode:
                reason = reason.replace(TEST_EVIDENCE_HOLD,
                                        'EXEC needs evidence of a successful configured test (round rule R5, no round is used). '
                                        + REPORT_TEST_EVIDENCE_GUIDANCE, 1)
                reason += f'\nConfigured test command:\n{self.args.test_command}'
            elif self.state.get('operator_verifications'):
                records = opv.current_for_acceptance(self, git_snapshot(self.workspace)[0])
                mismatch = next((row for row in reversed(records) if not self._is_test_command(row['command'])), None)
                if mismatch:
                    reason += (f". Attached verification {mismatch['id']} command `{mismatch['command']}` does not match "
                               f"the configured test command:\n{self.args.test_command}")
        if (reason.startswith(DOCS_TEST_SHORTFALL) and self.args.test_command and not report_mode
                and TEST_WAIVER_OPTION not in reason):
            reason += TEST_EVIDENCE_GUIDANCE
        if reason == 'rejected-tree':
            author = next((r for r in reversed(self.state['turns']) if r.get('role') == 'author'), {})
            self.state['rejected_tree_hold'] = {'tree_sha256': git_snapshot(self.workspace)[0],
                'rationale': str(author.get('answer', {}).get('body', ''))[:2000],
                'rationale_evidence': {'run_dir': str(self.run_dir), 'turn_sequence': author.get('sequence')}}
            self.state.update(next='author', pending_author_result_sequence=None, pending_reviewer_result_sequence=None)
            if worktree_lifecycle.is_worktree(self.state):   # W accepts no held tree (no --override-rejection)
                reason += ('; post-DONE rejection limit reached; note and resume, reject --scope-change, or abort'
                           if terminal_kind == 'rejection_limit' else '; note, change the workspace, or abort')
            else:
                reason += ('; post-DONE rejection limit reached; note and resume, reject --scope-change, or abort'
                           if terminal_kind == 'rejection_limit' else
                           '; note, change the workspace and resume, note --scope-change, or abort')
        keep_rejection_limit = (self.state.get('status') == 'HOLD' and
                                self.state.get('terminal_hold_kind') == 'rejection_limit')
        self.set_effective_verdict('HOLD')
        if self.state.get('active'):
            self._void_opv_unknown_turn(self.state['active'])
            self.state['uncertain_active'] = self.state['active']
        last = next((row for row in reversed(self.state.get('turns', [])) if row.get('error_kind') == 'rate_limited'), {})
        if rate_limited and last:   # WI-SWITCH: the other way out of a quota HOLD
            flag = '--' + ('reviewer' if last.get('role') == 'shadow' else last.get('role', 'reviewer'))
            reason += (f'; or move the {flag[2:]} to another provider and keep this run: resume {flag}-vendor VENDOR '
                       f'{flag}-model MODEL (--gemini-bin PATH for gemini)' + (' (gemini is macOS-only)' if winplat.IS_WINDOWS else ''))
        self.state['status'] = 'HOLD'
        self.state['hold_reason'] = reason
        self.state.pop('rate_limit_wait', None)
        self._reconcile_polish_reservation()
        if rate_limited and last:   # ratelimit: the drive passes it for a RateLimitedTurn only
            self.state['hold_kind'] = 'rate_limited'
            self.state['rate_limit'] = {key: last.get(key) for key in ('role', 'phase', 'sequence', 'reset_hint')}
        else:
            self.state.pop('hold_kind', None); self.state.pop('rate_limit', None)
        if report_mode:
            self._report_mark(False, reason)
            self._write_review_report()
        if terminal_kind:
            self.state['terminal_hold_kind'] = terminal_kind
        elif not keep_rejection_limit:
            self.state.pop('terminal_hold_kind', None)
        self.state['active'] = None
        self.save()
        if reason.startswith('invocation limit reached') and not report_mode:
            cap = (self.state.get('config') or {}).get('max_invocations')
            print(f'NOTE: resume with a higher --max-invocations; attach-verification and the other operator actions keep '
                  f'the saved cap: omit --max-invocations there, or pass --max-invocations {cap}')
        self.write_ledger()
        self.write_comparison()
        self.write_open_findings()
        self.write_usage()
        self._progress_terminal('HOLD', reason)
        return 'HOLD'

    def _wi_deadline_issue(self, record=True, *, retry_at: Optional[float] = None) -> Optional[str]:
        # F2: check before every dispatch. A running turn is never cut.
        limit = self.state['config'].get('wi_deadline')
        if not limit: return None
        now, seen = time.time(), self.state.get('wi_clock', 0)
        if now + 60 < seen:   # never a negative elapsed: no refund after the clock moves back
            return (f'whole-WI deadline: the wall clock moved back {seen - now:.0f}s since the last dispatch '
                    '(check the clock; dispatches work again once it is past the last dispatch time)')
        clock = max(now, seen)
        if record: self.state['wi_clock'] = clock   # a dispatch saves it; an operator-action check must not change the state its intent digest covers
        elapsed = clock - self.state['started_at']
        if elapsed >= limit:
            return (f'whole-WI deadline reached: {elapsed:.0f}s since the run started (--wi-deadline {limit}s); '
                    'no new turn was started and resume is refused; abort, or note --scope-change to start a successor '
                    'with its own --wi-deadline')
        if retry_at is not None and retry_at - self.state['started_at'] >= limit:
            return (f'whole-WI deadline would be reached by the quota retry (--wi-deadline {limit}s); '
                    'abort, or note --scope-change to start a successor with its own --wi-deadline')
        return None

    def _refuse_past_deadline(self, action: str) -> None:   # F2: a deadline blocks new dispatches only; it never rewrites a DONE or a HOLD
        if issue := self._wi_deadline_issue(record=False):
            kept = ('the DONE tree stays acceptable: accept it, abort, or reject --scope-change' if self.state.get('status') == 'DONE'
                    else ('nothing changed: the HOLD keeps its reason, so its accept/override, note and abort paths stay as they are'
                          if refuse_removed_options(self.args) else
                          'nothing changed: the HOLD keeps its reason; use note --scope-change or abort')
                    if self.state.get('status') == 'HOLD' else 'nothing changed; abort, or note --scope-change to start a successor')
            raise ValueError(f'{action} refused: {issue.split(";")[0]}; {kept}')

    def round_limit_hold(self, reason: str) -> str:   # RLO: the held tree, so accept --override-rejection can rule on exactly it
        rule = self._round_rule(reason)
        self.state['round_limit_hold'] = {'hold_reason': reason, 'phase': self.state['phase'], 'tree_sha256': git_snapshot(self.workspace)[0],
                                          'time': datetime.now().astimezone().isoformat(), 'rule': rule,
                                          'open_ids': [row['id'] for row in self.blocking_open_findings()]}
        print(f'NOTE: round rule {rule} stopped the run ({ROUND_RULE_TEXT[rule]}); resume --add-rounds N continues it, '
              'note --scope-change starts a successor, or abort')
        outcome = self.hold(reason)
        self._try_proposal(self.state['round_limit_hold'])
        return outcome

    def _try_proposal(self, held: dict) -> None:
        try:
            self._write_round_limit_proposal(held)
        except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:   # the HOLD stands without it
            print(f'NOTE: the round-limit proposal was not written ({type(exc).__name__}: {exc})')

    def _stop_hold(self, reason: str, way_on: str) -> str:
        """A stop rule or limit stop that resume --add-rounds does not continue: it keeps its own way on (`way_on`: what the
        operator does before a plain resume) and gets a proposal too."""
        outcome = self.hold(reason)
        self.state['stop_proposal'] = {'hold_reason': self.state['hold_reason'], 'phase': self.state['phase'], 'way_on': way_on}
        self.save()
        self._try_proposal(self.state['stop_proposal'])
        return outcome

    def _operator_command(self, action: str, *extra: str, fresh: Optional[dict] = None) -> str:
        """A ready command for this run, built from the current one; `fresh` replaces the work item and run dir of a new run.
        A command for this run leaves out what the run has saved and restores, so no such value (a test command with double
        quotes) can force the line, and what the operator edits on it, into a launcher script."""
        raw = list(getattr(self.args, 'raw_argv', None) or ['--workspace', str(self.workspace), '--workitem',
                                                            str(self.workitem), '--run-dir', str(self.run_dir)])
        if self.args.action in raw:
            raw.remove(self.args.action)
        valued = {'--add-rounds', '--finding', '--reason', '--expect', '--text', '--file', '--acknowledge-codex-trust',
                  '--resume-timeout', '--include-path',   # accepted by one action only; the run keeps the saved timeout
                  *(('--workitem', '--run-dir', '--supersedes', '--base', '--aspects', '--review-pr-pins',
                     '--advisory-fix-round') if fresh else SAVED_RUN_OPTIONS),
                  # only `resume` compares it with the saved list instead of restoring it
                  *(('--reviewer-command',) if not fresh and action != 'resume' else ())}
        flags = {'--retry-uncertain', '--to-author', '--intent-only', '--detach', '--fast-plan', '--override-rejection',
                 '--scope-change', '--replan',
                 *(('--review-only', '--review-report', '--no-test-command', '--stop-after-plan') if fresh else
                   ('--review-only', '--review-report', '--no-test-command'))}
        kept, skip = [], False
        for arg in raw:
            name = arg.split('=', 1)[0]
            if skip:
                skip = False
            elif name in valued:
                skip = '=' not in arg
            elif name not in flags:
                kept.append(arg)
        if fresh and self.state['config'].get('advisory_fix_round'):   # a profile may set it too: the flag overrides
            kept += ['--advisory-fix-round', 'false']
        for flag, value in (fresh or {}).items():
            kept += [flag, value]
        return operator_command_line([str(Path(__file__).resolve().parents[1] / 'bin' / 'paired-session'), action, *kept, *extra],
                                     self.evidence)

    def _plain_criteria(self, rows: list, clean) -> list:
        """One acceptance criterion per open blocker, in words a new run accepts."""
        gate = {item['id']: item for item in self.state.get('gate_fail_items') or []}
        criteria = []
        for row in rows:
            where = f"{row.get('file') or 'the change'}" + (f":{row['line_start']}" if row.get('line_start') else '')
            if row['source'] == 'test-failure' and self.args.test_command:
                criteria.append(f'The configured test command passes: `{self.args.test_command}`.')
                continue
            item = gate.get(row['id']) or {}
            wanted = item.get('criterion') if item.get('basis') == 'criterion' else item.get('smallest_change')
            text = next((text for text in map(clean, (wanted, row.get('summary'), row.get('failure_scenario'))) if text), None)
            if text:
                criteria.append(f'{text} (`{where}`)' if row.get('file') else text)
            else:
                criteria.append(f'The defect at `{where}` is fixed and covered by a test.')
        return criteria

    def _followup_draft(self, rows: list) -> str:
        try:
            original = (self.context / 'workitem.md').read_text(encoding='utf-8')
        except OSError:
            original = ''

        def clean(value) -> str:
            text = CLASS_LABEL_RE.sub('', str(value or ''), count=1)
            for marker in ('[gate FAIL] ', '[gate advisory] '):
                text = text.replace(marker, '')
            text = ' '.join(LEDGER_ID_RE.sub('', text).split())
            return text if text and not REVIEW_WORDS_RE.search(text) else ''

        title = clean(next((line.lstrip('# ') for line in original.splitlines() if line.startswith('#')), '')) or 'the earlier work item'
        usage = next((line for line in original.splitlines() if line.lower().startswith('usage-context:')), '')

        def render(title: str, criteria: list) -> str:
            return '\n'.join([f'# Follow-up: remaining problems of {title}', *([usage] if usage else []), '', '## Goal',
                              'Fix the problems that are still present in the change, listed below.', '',
                              '## Acceptance criteria', *(f'{index}. {text}' for index, text in enumerate(criteria, 1))]) + '\n'

        return render(title, self._plain_criteria(rows, clean))

    def _since_round(self, row: dict) -> Optional[int]:
        """The round a blocker first appeared in, or None where the run's log of author turns does not reach back that far
        (rounds run by an earlier version). A finding before any author turn belongs to round 1."""
        phase, since = 'PLAN' if row.get('phase') == 'PLAN' else 'EXEC', self._blocker_since(row)
        if logged := next((turn['round'] for turn in reversed(self.state.get('author_rounds', []))
                           if turn['phase'] == phase and turn['sequence'] < since), None):
            return logged
        unlogged = any(turn.get('role') == 'author' and turn.get('phase') == phase and turn.get('sequence', 0) < since
                       for turn in self.state.get('turns', []))
        return None if unlogged else 1

    def _write_round_limit_proposal(self, held: dict) -> None:
        """At a PLAN or EXEC round-limit or stop-rule HOLD: what is open, a follow-up work item and the choices. `held` is the
        saved record of the HOLD, which keeps the path. No model call."""
        phase, rows = held['phase'], self.blocking_open_findings()
        path = self.evidence / f"round-limit-proposal-{self.state['sequence']:03d}.md"
        followup = self.evidence / f"round-limit-followup-{self.state['sequence']:03d}.md"
        # withdrawing a failing configured test waives nothing: the same failure would come back, so it is fixed here
        refused = [row for row in rows if row['source'] == 'test-failure' or self._withdraw_refusal(row)]
        movable = [row for row in rows if row not in refused]
        lines = ['# Round limit: what is open and what you can do', '', f"Stopped: {held['hold_reason']}", '', '## Still open']
        for row in rows:
            where = (row.get('file') or '(no file)') + (f":{row['line_start']}" if row.get('line_start') else '')
            effect = ' '.join(str(row.get('failure_scenario') or row.get('body') or 'not stated').split())
            since = self._since_round(row)
            lines += [f"- {row['id']} [{row['severity']}] since {f'round {since}' if since else 'an unknown round'}"
                      + (' — has to be fixed in this run' if row in refused else ''),
                      f"  - Wrong: {' '.join(str(row['summary']).split())}", f'  - Where: {where}', f'  - Effect: {effect}']
        if not rows:
            lines.append('- no open blocking finding')
        draft = self._followup_draft(rows) if rows else ''
        if draft:
            atomic_text(followup, draft)
            lines += ['', f'## Draft follow-up work item (also saved as {followup})', '', draft.rstrip()]
        lines += ['', '## Choices']
        if way_on := held.get('way_on'):   # not a round-limit HOLD: no added round and no withdrawal here
            choices = [(f'Continue this run: {way_on}, then resume',
                        [*([self._operator_command('note', '--text', '<what the author should change>')] if 'note' in way_on else []),
                         self._operator_command('resume')]),
                       ('Change the scope (withdraw-findings takes nothing at this stop, so a split goes this way)',
                        [self._operator_command('note', '--scope-change', '--text', '<new requirements>')]),
                       ('Abort', [self._operator_command('abort')])]
            return self._finish_proposal(held, path, lines, choices)
        more = ('One more round', [self._operator_command('resume', '--add-rounds', '1')])
        split, drop_some = [], []
        if movable:
            stop_rule = held['hold_reason'].startswith(STOP_RULE_REASONS)
            limit = self.plan_round_limit() if phase == 'PLAN' else self.exec_round_limit()
            need = stop_rule or bool(refused) or self.state[f'{phase.lower()}_rounds'] > limit
            find = [value for row in movable for value in ('--finding', row['id'])]
            split = [self._operator_command('withdraw-findings', *find, '--reason', 'moved to a follow-up work item', '--intent-only'),
                     'then run the command it prints (with --expect), and then:',
                     self._operator_command('resume', *(('--add-rounds', '1') if need else ()))]
            drop_some = split
            if not need and len(rows) > 1:   # dropping only some leaves blockers: the author needs one more round for them
                drop_some = [*split[:-1], split[-1], 'or, while a blocking finding stays open:',
                             self._operator_command('resume', '--add-rounds', '1')]
        new_run = self._operator_command('run', fresh={'--workitem': str(followup),
                                                       '--run-dir': str(self.run_dir.with_name(self.run_dir.name + '-followup'))})
        after = ['after this run is accepted, start the rest:', new_run]
        if phase == 'PLAN':
            choices = [*([('Take a finding out (name only the ones to drop; the first resume is for dropping all of them)', drop_some),
                          ('Split', [*split, *after])] if split else []), more]
        else:
            choices = [more, *([('Split: take the listed findings out here and do them in a new run', [*split, *after])] if split else []),
                       ('Change the scope', [self._operator_command('note', '--scope-change', '--text', '<new requirements>')]),
                       ('Abort', [self._operator_command('abort')])]
        self._finish_proposal(held, path, lines, choices)

    def _finish_proposal(self, held: dict, path: Path, lines: list, choices: list) -> None:
        for number, (title, steps) in enumerate(choices, 1):
            lines += [f'{number}. {title}', *(f'       {step}' for step in steps)]
        atomic_text(path, '\n'.join(lines) + '\n')
        held['proposal'] = str(path)
        self.save()
        print(f'PROPOSAL: {path}')
        print('CHOICES: ' + '; '.join(title for title, _ in choices))

    def _round_rule(self, reason: str) -> str:
        """WI-GATE1 S4: the round rule behind a round-limit HOLD reason."""
        if reason.startswith(STILL_OPEN_REASON): return 'R4b'
        if reason.startswith(NEW_BLOCKERS_REASON): return 'R4c'
        if reason == GATE_SPLIT_REASON: return 'R2'
        if reason == HARD_CAP_REASON: return 'R3'
        if reason.startswith('PLAN'): return 'PLAN'
        return self._exec_limits()[1]

    def _override_tree(self) -> Optional[str]:   # the tree accept --override-rejection may rule on; None for any other HOLD cause
        if self.state.get('hold_reason', '').startswith('rejected-tree'):
            return self.state.get('rejected_tree_hold', {}).get('tree_sha256')
        held = self.state.get('round_limit_hold') or {}
        if is_round_limit_reason(held.get('hold_reason', '')) and held['hold_reason'] == self.state.get('hold_reason') and not self.rejected_tree(held['tree_sha256']):
            return held['tree_sha256']
        return None

    def rejection_limit_hold(self) -> str:
        maximum = self.state.get('max_rejections', DEFAULT_MAX_REJECTIONS)
        return self.hold('rejected-tree', terminal_kind='rejection_limit') if self.rejected_tree() else 'HOLD'

    def scope_change(self, text: Optional[str], file: Optional[str]) -> str:
        self._refuse_report_feedback()
        intent = self.state.get('scope_change_intent')
        target = self.run_dir.with_name(self.run_dir.name + '-successor')
        task_path = self.evidence / 'successor-workitem.md'; config_path = self.evidence / 'successor-config.json'
        common = ['--workspace', str(self.workspace), '--workitem', str(task_path), '--run-dir', str(target),
                  '--config', str(config_path), '--supersedes', str(self.run_dir)]
        if self.state['config'].get('exercise_revisions'): common.append('--exercise-revisions')
        entry = str(HERE.parent / 'bin/paired-session')
        command = lambda: 'Start: ' + shlex.join([entry, 'run', *common])
        if self.state['status'] == 'ABORTED':
            if not intent or intent['action'] != self.args.action or intent['source'] != (str(Path(file).expanduser().resolve()) if file else 'cli') or (text is not None and text != intent['text']): raise ValueError('different scope-change request')
            if not (self.run_dir / 'scope-change-report.md').is_file():
                self._write_scope_change_report(spec_path)
            return command()
        if not intent:
            allowed = ((self.args.action == 'note' and self.state['status'] in ('ACTIVE', 'HOLD') and
                        self.state.get('terminal_hold_kind') != 'rejection_limit') or
                       (self.args.action == 'reject' and (self.state['status'] == 'DONE' or
                        self.state.get('terminal_hold_kind') == 'rejection_limit')))
            if not allowed or self.state.get('active') or self.state.get('uncertain_active'):
                raise ValueError('scope change requires an idle non-terminal run or pending acceptance')
            if self.state.get('scope_chain_depth', 0) >= 1:   # V325-NOTE: one refusal per cause
                raise ValueError('this run is already a scope-change successor, so it cannot start another; abort and start a new run')
            if bool(text) == bool(file):   # V325-NOTE: --note belongs to attach-verification, never an alias here
                raise ValueError('the scope-change note needs exactly one of --text "<note>" or --file <path>'
                                 + ('; --note is for attach-verification, so use --text' if getattr(self.args, 'note', None) is not None and not (text or file) else ''))
            note = Path(file).expanduser().read_bytes().decode('utf-8') if file else text or ''
            if not note.strip() or '```reviewer-commands' in note: raise ValueError('empty or command-bearing scope note')
            raw = json.loads(self.state_path.read_text(encoding='utf-8'))
            if not raw.get('base_commit'): raise ValueError('parent has no trustworthy base_commit')
            task = self.workitem.read_text(encoding='utf-8') + '\n\n## Operator scope change\n' + note + '\n'
            if target.exists():
                raise ValueError('successor run dir already exists')
            intent = {'text': note, 'sha256': hashlib.sha256(note.encode()).hexdigest(),
                      'task_sha256': hashlib.sha256(task.encode()).hexdigest(),
                      'action': self.args.action, 'source': str(Path(file).expanduser().resolve()) if file else 'cli',
                      'author': 'operator', 'timestamp': datetime.now().astimezone().isoformat()}
            self.state['scope_change_intent'] = intent; self.save()
        elif intent['action'] != self.args.action or intent['source'] != (str(Path(file).expanduser().resolve()) if file else 'cli') or (text is not None and text != intent['text']):
            raise ValueError('different scope-change request is pending')
        task = self.workitem.read_text(encoding='utf-8') + '\n\n## Operator scope change\n' + intent['text'] + '\n'
        if hashlib.sha256(task.encode()).hexdigest() != intent.get('task_sha256'):
            raise ValueError('scope-change task changed after intent')
        atomic_text(self.evidence / 'scope-note.txt', intent['text']); atomic_text(task_path, task)
        atomic_json(config_path, {k: v for k, v in self._saved_config().items()
                    if k in CONFIGURABLE_DESTS and v is not None and
                    not (k == 'gate_prompt' and str(v).startswith('<bundled-default>:')) and
                    not (k == 'auto_commit' and self.state['config'].get('auto_commit_source'))})   # FIELD-25 gate: re-derived
        spec = {'run_dir': str(target), 'workspace': str(self.workspace), 'original_workitem': str(self.workitem),
                'original_hash': hashlib.sha256(self.workitem.read_bytes()).hexdigest(),
                'task_sha256': hashlib.sha256(task.encode()).hexdigest(), 'base_commit': self.state['base_commit'],
                'task': task, 'note_sha256': intent['sha256'],
                'config_sha256': hashlib.sha256(config_path.read_bytes()).hexdigest(),
                'item_uuid': self.state['item_uuid'],
                'item_blockers': pending_item_blockers(self.state, self.run_dir),
                'item_blockers_complete': bool(self.state.get('item_blockers_complete'))}
        spec['test_command_explicit'] = bool(self.state.get('test_command_explicit'))   # D09 §3: the successor config names it
        if marker := (self.state.get('lifecycle') or {}).get('quality_writers'):   # D09 §3: one pass per item, like item_blockers
            spec['quality_writers'] = marker
        if self.state.get('review_only'):   # LG1-a2: the successor keeps the entry and base and freezes its own scope
            spec['review_only'] = {'review_base': self.state['config']['review_base'],
                                   'review_scope_sha256': self.state['review_only']['review_scope_sha256']}
        spec_path = self.evidence / 'successor-spec.json'; atomic_json(spec_path, spec)
        self._write_scope_change_report(spec_path)
        self.state.update(status='ABORTED', abort_kind='scope-change',
                          successor_spec_sha256=hashlib.sha256(spec_path.read_bytes()).hexdigest())
        self.state.pop('rate_limit_wait', None)
        self.state.pop('reviewer_retry', None)
        self._reconcile_polish_reservation()
        self.save(); self.write_comparison(); self.write_open_findings(); self.write_usage()
        self._cleanup_scratch()
        keylog.finish_run(self.run_dir, self.state)   # WI-KEYLOG: this route ends the run without _progress_terminal
        return command()

    def replan(self, text: str, selected: list[str]) -> str:
        self._require_writer_git_restored()
        old = self.state
        if (old.get('status') not in ('HOLD', 'DONE') or old.get('active') or old.get('uncertain_active') or old.get('rate_limit_wait')
                or old.get('scope_change_intent') or old.get('delivery_pending')
                or any((self.evidence / name).exists() for name in ('delivery-commit.json', 'replan-delivery.json', 'scoped-backlog.json'))
                or self.unrestored_workspace_issue()):
            raise ValueError('replan requires an idle HOLD or pending acceptance with no unfinished delivery or restoration')
        if old.get('review_only') or old['config'].get('review_report'):
            raise ValueError('a review-only run has no PLAN author; replan requires a delivery run')
        if not text.strip() or len(text.encode()) > 16384:  # bounded operator input
            raise ValueError('replan needs a nonempty scope note of at most 16384 bytes')
        if '```reviewer-commands' in text:
            raise ValueError('state the new requirements without reviewer commands')
        entry = old.get('replan') or {}
        source = Path(entry.get('entry_workspace', self.workspace))
        head = replan.git(source, 'rev-parse', '--verify', 'HEAD').decode().strip()
        if not old.get('base_commit'):
            raise ValueError('the parked run has no recorded Git baseline')
        number = entry.get('number', 0) + 1
        generation = Path(tempfile.mkdtemp(prefix=f'{number:03d}-', dir=self._replan_archive_root()))
        prior = generation / 'prior'
        prior.mkdir()
        atomic_json(prior / 'state.json', old)
        item = generation / 'workitem.md'
        atomic_text(item, (self.context / 'workitem.md').read_text(encoding='utf-8').rstrip() + '\n\n## Updated requirements\n' + text.strip() + '\n')
        binding = None
        if head != old['base_commit'] or replan.changed(source, head) or selected or entry.get('scope'):
            private = generation / 'workspace'
            if source == private or source in private.parents:
                private = Path(tempfile.mkdtemp(prefix='review-loop-replan-')) / 'workspace'
            binding = replan.prepare(source, private, head, selected, git_snapshot(source)[1], generation / 'operator-baseline.json')
        prepared = generation / 'prepared'
        args = copy.copy(self.args)
        args.action, args.run_dir, args.workspace, args.workitem = 'run', str(prepared), str(private if binding else source), str(item)
        args.supersedes = None
        if binding:
            args.extra_writable_roots = [root for root in args.extra_writable_roots
                                         if Path(root) != source and source not in Path(root).parents and Path(root) not in source.parents]
            args.docs_file = str(Path(args.docs_file).relative_to(self.workspace)) if args.docs_file else ''
            args.docs_allowlist = [str(Path(path).relative_to(self.workspace)) for path in args.docs_allowlist]
        fresh = Coordinator(args)
        resolved_docs = {key: fresh.state['config'][key] for key in ('docs_file', 'docs_allowlist', 'extra_writable_roots')}
        state = fresh.state
        state['config'] = {**copy.deepcopy(old['config']), **resolved_docs}
        for key in ('item_uuid', 'started_at', 'invocations_used', 'wi_clock', 'rate_limit_wait_used', 'sequence',
                    'next_finding_id', 'item_blockers_complete', 'test_command_explicit', 'gemini_bin',
                    'role_resume_changes', 'automatic_invocation_allowances'):
            if key in old:
                state[key] = copy.deepcopy(old[key])
        state['prior_counted_rejections'] = self._counted_rejections()
        # Re-review remaining findings in their owning phase, keeping identifiers monotone across generations.
        # Rows freshly adjudicated in this run supersede their inherited copy.
        remaining, state['next_finding_id'] = replan.outstanding_findings(old, prior)
        state['finding_ledger'] = [row for row in remaining if row.get('phase') == 'PLAN']
        state['replan_pending_findings'] = [row for row in remaining if row.get('phase') != 'PLAN']
        state['replan'] = {'number': number, 'archive': str(prior), 'scope': binding,
                           'entry_supersedes': entry.get('entry_supersedes', old.get('supersedes')),
                           'entry_workspace': str(source), 'entry_workitem': str(entry.get('entry_workitem', self.workitem))}
        state['effective_task_sha256'] = hashlib.sha256(item.read_bytes()).hexdigest()
        if life := state.get('lifecycle'):
            life['item_uuid'] = state['item_uuid']
            if q := old['lifecycle'].get('quality_writers'):
                life['quality_writers'] = copy.deepcopy(q)
            baseline = life['security_baseline']
            if head == old['base_commit'] and not binding:
                baseline = copy.deepcopy(old['lifecycle']['security_baseline'])
                source_baseline = Path(baseline['path'])
                if hashlib.sha256(source_baseline.read_bytes()).hexdigest() != baseline['sha256']:
                    raise ValueError('parked security baseline changed')
                shutil.copyfile(source_baseline, fresh.evidence / source_baseline.name)
            elif binding:
                path = fresh.evidence / 'replan-commit-baseline.json'
                baseline['path'] = str(path)
                proc = fresh._security_script('delivery_scope.py', 'capture', '--scope', '.', '--from-commit', head,
                                              '--output', str(path))
                if proc.returncode:
                    raise ValueError('cannot bind the selected change to its new security baseline: ' + proc.stderr.strip()[-300:])
                baseline['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
            baseline['path'] = str(self.evidence / Path(baseline['path']).name)
            life['security_baseline'] = baseline
        fresh.run_dir = self.run_dir
        fresh.context, fresh.evidence, fresh.internal = self.context, self.evidence, self.internal
        if fresh.scratch_root == prepared:
            fresh.scratch_root = generation / 'scratch'
            fresh.scratch_root.mkdir(mode=0o700)
            fresh.author_temp_dir = fresh.scratch_root / 'author-tmp'
        state['scratch_root'] = str(fresh.scratch_root)
        fresh._freeze_role_dispatch()
        atomic_json(generation / 'next-state.json', state)
        transaction = {'generation': str(generation), 'text': text, 'paths': sorted(selected),
                       'old': [name for name in replan.OUTPUTS if (self.run_dir / name).exists()],
                       'new': [name for name in replan.OUTPUTS if (prepared / name).exists()]}
        transaction['old'].extend(path.name for path in self.run_dir.glob('plan-*.md')
                                  if path.name not in transaction['old'])
        atomic_json(self.run_dir / 'replan-pending.json', transaction)
        replan.activate(self.run_dir, generation, transaction['old'], transaction['new'], atomic_json)
        return 'REPLAN: new PLAN awaiting author and independent reviewer; resume this run'

    def _replan_archive_root(self) -> Path:
        root = self.run_dir / 'replans'
        root.mkdir(exist_ok=True)
        return root

    def _write_scope_change_report(self, spec_path: Path) -> None:
        atomic_text(self.run_dir / 'scope-change-report.md', 'Superseded run; turns: ' + str(len(self.state['turns'])) +
                    '\nSuperseded acceptance: ' + self.state.get('acceptance_state', 'IN_PROGRESS') +
                    '\nOpen findings: ' + ', '.join(row['id'] for row in self.open_findings()) +
                    '\nSuccessor: ' + str(spec_path) + '\n')

    def _note_text(self, text, file):
        if bool(text) == bool(file):
            raise ValueError('note requires exactly one of --text or --file')
        if file:
            source = Path(file).expanduser().resolve()
            if source == self.workspace or self.workspace in source.parents or source == self.run_dir or self.run_dir in source.parents:
                raise ValueError('note source must be outside workspace and run dir')
            try:
                with source.open('rb') as stream:
                    raw = stream.read(16385)
            except OSError as exc:
                raise ValueError('cannot read note source') from exc
        else:
            raw = (text or '').encode('utf-8')
        try: decoded = raw.decode('utf-8')
        except UnicodeDecodeError as exc: raise ValueError('note must be UTF-8') from exc
        if not raw or len(raw) > 16384 or not decoded.strip():
            raise ValueError('note must be nonempty UTF-8 and at most 16384 bytes')
        return raw, decoded

    def _fresh_decision(self, row, text):
        if restatement := (self.state.get('fresh_restatements') or {}).get(row['id']):   # saved by 3.32.0 and earlier
            if restatement['source_sha256'] != row['sha256']:
                raise RuntimeError('fresh restatement source changed for ' + row['id'])
            text = self._read_operator_note(restatement)
        return operator_decisions.fresh_text(text)

    def _extension_runs_plan_author(self) -> bool:
        """At this PLAN round-limit HOLD, resume --add-rounds N dispatches the PLAN author next (see _add_rounds)."""
        held = self.state.get('round_limit_hold') or {}
        return (self.at_round_limit_hold() and held.get('phase') == self.state['phase'] == 'PLAN'
                and held['hold_reason'] in REVIEW_LIMIT_REASONS and self.state['next'] == 'reviewer')

    def note(self, text: Optional[str], file: Optional[str]) -> str:
        self._refuse_report_feedback()
        if self.state['status'] != 'HOLD':
            raise ValueError('note requires a HOLD run; DONE uses reject')
        if self.state.get('terminal_hold_kind') == 'rejection_limit' and not self.state.get('rejected_tree_hold'):
            raise ValueError('rejection limit: accept, abort or use --scope-change')
        waiting = self.state.get('next')
        core_held = self._reduced_plan_status() == 'held'
        # FIELD-23: an EXEC HOLD that waits for the reviewer (or its shadow) takes a note too, so an operator change made in
        # that HOLD is on record. The next EXEC author turn (a REVISE) delivers it.
        plan_extension = not core_held and self._extension_runs_plan_author()
        if waiting == 'reviewer' and self.state['phase'] == 'PLAN' and not core_held and not plan_extension:
            raise ValueError('run is waiting for reviewer in PLAN, and an approval moves it to EXEC, where a PLAN note is never '
                             'delivered. To put an operator change on record: resume with --stop-after-plan and add the note '
                             'at the EXEC HOLD, or note --scope-change (abort; the successor run carries the note)')
        lifecycle = worktree_lifecycle.is_worktree(self.state)
        turns = self.state.get('turns') or [{}]
        gate_held = (not lifecycle and waiting == 'gate' and self.state['phase'] == 'EXEC'
                     and turns[-1].get('role') == 'gate')   # V319: the gate's own turn held (e.g. malformed); resume --to-author needs the note
        if waiting not in (('author', 'reviewer', *NOTE_LIFECYCLE_WAITS) if lifecycle else ('author', 'reviewer')) and not gate_held:
            raise ValueError(f'run is waiting for {waiting}; no author turn is due, so a note would not be delivered. To put '
                             'an operator change on record: note --scope-change (abort; the successor run carries the note); '
                             'resume only if the change needs no record')
        if not core_held and self.state.get('pending_author_result_sequence') is not None:
            raise ValueError('author READY receipt pending; resume first')
        phase = self.state['phase']
        unavailable = ''
        if phase not in ('PLAN', 'EXEC'):
            unavailable = (f'notes reach only PLAN or EXEC author turns; this run is in {phase} '
                           '(at DONE use reject; at an eligible idle HOLD use note --scope-change)')
        elif self.state.get('active') or self.state.get('uncertain_active'):
            unavailable = ('an active or uncertain_active turn is recorded; wait for it to finish, or inspect the evidence '
                           'and confirm its process group has stopped before resume --retry-uncertain; '
                           'add the note at the next eligible PLAN/EXEC HOLD')
        elif not core_held and self.state['invocations_used'] >= self.invocation_limit():
            unavailable = ('invocation budget exhausted; use resume --max-invocations N with a higher cap, '
                           'then add the note at the next eligible PLAN/EXEC HOLD')
        if unavailable:
            raise ValueError('next author turn is unavailable; note remains undelivered; ' + unavailable)
        raw, decoded = self._note_text(text, file)
        at_limit = ((phase == 'PLAN' and self.state['plan_rounds'] >= self.plan_round_limit()) or
                    (phase == 'EXEC' and self.state['exec_rounds'] >= self.exec_round_limit()))
        deliver_to = ('the run record (the reduced PLAN review is closed)' if core_held else
                      'the next PLAN author turn after resume --add-rounds N at this PLAN round-limit HOLD; if the run continues '
                      'another way and the plan is approved, the first EXEC author turn' if plan_extension else
                      self._note_recipient(waiting, phase, lifecycle, at_limit))
        notes = self.state.setdefault('operator_notes', [])
        note_id = f'N{len(notes) + 1:03d}'
        previous = next((row for row in notes if row['id'] == self.state.get('pending_operator_note_id')), None)
        path = self.evidence / f'operator-note-{note_id}.txt'; atomic_text(path, decoded)
        if previous:
            previous.update(status='replaced', replaced_by=note_id)
        row = {'id': note_id, 'author': 'operator', 'timestamp': datetime.now().astimezone().isoformat(),
               'target_phase': phase, 'sha256': hashlib.sha256(raw).hexdigest(), 'evidence': str(path),
               'status': 'pending', 'replaces_id': previous['id'] if previous else None,
               'replaces_sha256': previous['sha256'] if previous else None,
               **({'while_next': waiting} if waiting != 'author' else {}),
               'deliver_to': deliver_to, **({'any_author_turn': True} if lifecycle else {})}
        notes.append(row); self.state['pending_operator_note_id'] = note_id
        self.state.pop('terminal_hold_kind', None)
        self.save(); self.write_comparison()
        return note_id

    @staticmethod
    def _note_recipient(waiting: str, phase: str, lifecycle: bool, at_limit: bool) -> str:
        """v3.7.2: which turn a queued note reaches; the note goes to the next newly dispatched author-role turn (a recorded
        writer turn reused on resume is not dispatched again and takes no note)."""
        if waiting == 'gate' and not lifecycle:   # V319: only after the gate's own turn held
            target = ('the EXEC author with resume --to-author; plain resume runs the gate again and delivers it only after a '
                      'gate FAIL (a PASS ends the run DONE, where reject delivers it)')
        elif waiting in ('reviewer', 'gate'):
            target = f'the next {phase} author turn (after a request for changes)' + (', or the FINISH writer if it approves'
                                                                                       if lifecycle and phase == 'EXEC' else '')
        else:
            target = {'finish': 'the FINISH writer', 'docs': 'the DOCS writer',
                      'polish-fix': 'the POLISH-Q fix author turn',
                      'security-fix': 'the narrow SECURITY loop fix author turn', 'docs-touchup': 'the docs touch-up writer',
                      'polish-simplify': 'the POLISH-Q simplifier', 'polish-tests': 'the POLISH-Q test writer',
                      'polish-q': 'the next POLISH-Q fix, POLISH-Q writer or DOCS writer turn',
                      'polish-recheck': 'the next POLISH-Q fix, POLISH-Q writer or DOCS writer turn',
                      'docs-review': f'the next {phase} author turn if the docs review requests changes'}.get(
                          waiting, f'the next {phase} author turn')
        if at_limit and waiting in ('author', 'reviewer', 'gate', 'polish-fix'):
            target += f' after resume --add-rounds N at this {phase} round-limit HOLD'
        return target + ', if one is newly dispatched (a recorded turn reused on resume takes no note)'

    def accept(self) -> str:
        refuse_removed_options(self.args)
        self._refuse_report_accept()
        if (self.state.get('status') != 'ACCEPTED' and not self.args.override_rejection   # the override already refuses these in operator_intent
                and (turn := self.state.get('active') or self.state.get('uncertain_active'))):   # ACCEPT-ACTIVE: legacy and W
            fix = 'resume --retry-uncertain'   # resume returns early on DONE
            raise ValueError(f"accept refused: CLI turn {turn.get('sequence', '?')} is active or uncertain; settle it first "
                             f'({fix} once its process group is gone) or abort')
        if worktree_lifecycle.is_worktree(self.state):   # W3b DELIVERY; no accept may skip FINISH-SECURITY
            return self._worktree_accept()
        if self.state.get('status') == 'ACCEPTED' and not self.args.override_rejection:
            return 'ACCEPTED'
        if self.state.get('status') != 'DONE' and not (
                self.state.get('status') == 'HOLD' and
                (self.state.get('terminal_hold_kind') == 'rejection_limit' or self.args.override_rejection)):
            raise ValueError('accept requires a DONE run')
        record = {'author': 'operator', 'timestamp': datetime.now().astimezone().isoformat(),
              'intent': self.operator_intent('accept', None, None, self.args.expect, not self.args.override_rejection),
                  'accepted_state': self.state['status'], 'acceptance_state': 'ACCEPTED'}
        record.update(reason=self.args.reason, override_rejection=self.args.override_rejection,
                      rationale=self.state.get('rejected_tree_hold', {}).get('rationale_evidence'))
        if self.args.override_rejection and is_round_limit_reason(self.state.get('hold_reason', '')):   # RLO: the owner accepts the held tree with these findings open
            record.update(rationale=None, round_limit_hold=self.state['round_limit_hold'],
                          open_findings=[{'id': row['id'], 'severity': row['severity'], 'source': row.get('source'), 'security': bool(row.get('security')),   # RLO LOW-1
                                          'summary': ' '.join(str(row.get('summary', '')).split())[:200]} for row in self.open_findings()])
        opv.void_stale(self, record['intent']['tree_sha256'], atomic_json)   # v3.16.3: lookups are read-only; the accepted (live) tree voids the rest here
        if (verified := opv.current_for_acceptance(self, record['intent']['tree_sha256'])):   # N4-e: operator evidence still valid for this tree
            record['operator_verifications'] = verified
        if (declared := known_failures.summary(self.state)) is not None:   # WI-KIF
            record['known_failures'] = declared
        self._append_repo_backlog(record['intent'])   # WI-GATE1 S3 (owner Q1): lifecycle off never commits: the rows stay in the working tree
        record['uncommitted'] = self._uncommitted_files()   # no commit on the lifecycle-off route
        record['plan_tree_changes'] = self._plan_changes_delivered()
        if scope := (self.state.get('replan') or {}).get('scope'):
            record['delivered_paths'] = replan.deliver(scope, {}, self.evidence, git_snapshot, atomic_json)
        if backlog := self.state.get('repo_backlog'):
            record['repo_backlog'] = backlog
            print(self._repo_backlog_note(False))
        self.state.setdefault('events', []).append(record)
        evidence_path = self.evidence / 'acceptance.json'
        record['evidence'] = str(evidence_path)
        atomic_json(evidence_path, record)
        self.state['acceptance'] = record
        self.state['acceptance_state'] = 'ACCEPTED'
        self.state['status'] = 'ACCEPTED'
        self.state.pop('terminal_hold_kind', None)
        self.state['accepted_at'] = record['timestamp']
        title = next((line.lstrip('# ').strip() for line in self.workitem.read_text(encoding='utf-8').splitlines() if line.strip()), '')
        atomic_text(self.run_dir / 'delivery-report.md', '\n'.join([   # L120: as W's report, without its stages and commit
            '# 交付报告（lifecycle off）', '', f'- 运行：`{self.run_dir.name}`；工作项：{title}',
            f"- 结论：已接受（ACCEPTED）{'，--override-rejection' if record['override_rejection'] else ''}，{record['timestamp']}",
            '- 交付：lifecycle off 不提交，改动留在工作区；外部交付（push、PR、merge）未执行。',
            *(['- 注意：auto_commit 为 true，但 lifecycle off 从不提交，该设置被忽略。'] if self.state['config'].get('auto_commit') else []),
            *(['- 未提交的文件（请自行提交）：' + '、'.join(record['uncommitted'])] if record.get('uncommitted') else []),
            f"- 用量：调用 {self.state.get('invocations_used')} 次", '',
            review_report.delivery_section(self.state, waived_test_evidence(self.state))]))
        self.save()
        self.write_comparison()
        self._progress_terminal('ACCEPTED')
        return 'ACCEPTED'

    def _worktree_accept(self) -> str:
        """W3b DELIVERY (doc 6, D-1): the operator accepts a W DONE with --expect over an intent that also binds the
        stage receipts. auto_commit (frozen; default false, true for review-only) decides whether a local commit is made; external
        delivery is refused (D8), and no held tree is accepted (no --override-rejection)."""
        if self.state.get('status') == 'ACCEPTED':
            return 'ACCEPTED'
        if self.args.override_rejection:   # RLO would accept a tree that skipped FINISH..SECURITY, blockers included
            raise ValueError('worktree lifecycle refuses accept --override-rejection: a held tree has not passed '
                             'FINISH..SECURITY and open specialist or security blockers are never accepted; abort or '
                             'start a successor')
        config, life = self.state['config'], self.state['lifecycle']
        if config.get('external_delivery'):
            raise ValueError('worktree lifecycle refuses external delivery (push, PR, merge; D8); set external_delivery '
                             'false in the operator profile')
        journal_path = self.evidence / 'delivery-commit.json'
        journal = json.loads(journal_path.read_text(encoding='utf-8')) if journal_path.exists() else None
        receipts = hashlib.sha256(json.dumps(life['receipts'], sort_keys=True).encode()).hexdigest()
        if journal and self.accept_without_commit:
            raise ValueError('a journaled commit delivery must finish with its original accept intent')
        if journal and self.args.expect == journal['intent']['digest'] and life.get('stage') == 'DONE' and (
                self.state.get('status') in ('DONE', 'HOLD')) and (   # never ABORTED: a superseded run stays superseded
                journal['intent'].get('receipts_sha256') == receipts) and not self.state.get('scope_change_intent'):
            intent = journal['intent']   # a replay of a journaled commit (HEAD may already be the commit)
            digest, current = git_snapshot(self.workspace)
            scoped_commit = bool((self.state.get('replan') or {}).get('scope') and self._head_commit() == journal['commit'])
            expected_files = {name: value for name, value in intent['tree_snapshot'] if value != 'missing'}
            current_files = {name: value for name, value in current if value != 'missing'}
            if (digest != intent['tree_sha256'] and not (scoped_commit and current_files == expected_files)
                    and not self._tree_is_intent_plus_backlog(intent, journal, normalize_missing=scoped_commit)):
                raise ValueError('the tree changed since the journaled accept; restore it and accept again')
        else:
            if self.state.get('status') != 'DONE' or life.get('stage') != 'DONE':
                raise ValueError('worktree lifecycle accept requires status DONE and stage DONE')
            if (head := self._head_commit()) != life['parent']:   # W writers never move HEAD; someone else did
                life.update(stage='SECURITY', candidate_oid=self.state['approved_snapshot'])
                self.state['next'] = 'security'
                return self.hold(f'HEAD moved since the run started ({life["parent"][:12]} -> {str(head)[:12]}); restore '
                                 'HEAD and the approved tree and resume (SECURITY runs again), or abort')
            intent = self.operator_intent('accept', None, None, self.args.expect, True)
            journal = None
        commit = config.get('auto_commit') and not self.accept_without_commit
        untracked = self._git_names(['ls-files', '-z', '--others', '--exclude-standard']) if commit else []
        try:
            delivery = (self._worktree_commit(intent, journal) if commit else
                        {'auto_commit': False, 'commit': None, 'head': life['parent'], 'external_delivery': False})
            if delivery.get('commit') and untracked:   # FIELD-25 gate MINOR: name the untracked files the commit took in
                delivery['committed_untracked'] = [review_scope_path(name) for name in untracked]
        except WorktreeDeliveryHold as exc:   # resume is refused; only accept with the journaled digest finishes it
            self.state['delivery_pending'] = intent['digest']
            return self.hold(f"{exc}; accept --expect {intent['digest']}")
        if record := self.state.get('review_only'):   # LG1-c: the commits since the base that were reviewed with the change
            span = self.state['config']['review_base'] + '..' + record['head_at_start']
            delivery['reviewed_commits'] = self._git(['rev-list', '--reverse', span]).split()
        record = {'author': 'operator', 'timestamp': datetime.now().astimezone().isoformat(), 'intent': intent,
                  'accepted_state': 'DONE', 'acceptance_state': 'ACCEPTED', 'reason': self.args.reason,
                  'override_rejection': False, 'delivery': delivery}
        opv.void_stale(self, intent['tree_sha256'], atomic_json)   # v3.16.3: lookups are read-only; the accepted (live) tree voids the rest here
        if (verified := opv.current_for_acceptance(self, intent['tree_sha256'])):
            record['operator_verifications'] = verified
        if (declared := known_failures.summary(self.state)) is not None:   # WI-KIF
            record['known_failures'] = declared
        record['plan_tree_changes'] = self._plan_changes_delivered()
        if not delivery.get('commit'):
            self._append_repo_backlog(intent)   # WI-GATE1 S3: no commit: the rows stay in the working tree (listed as uncommitted)
            record['uncommitted'] = self._uncommitted_files()
        if scope := (self.state.get('replan') or {}).get('scope'):
            record['delivered_paths'] = replan.deliver(scope, delivery, self.evidence, git_snapshot, atomic_json)
        if backlog := self.state.get('repo_backlog'):
            record['repo_backlog'] = backlog
            print(self._repo_backlog_note(bool(delivery.get('commit'))))
        evidence_path = self.evidence / 'acceptance.json'
        record['evidence'] = str(evidence_path)
        atomic_json(evidence_path, record)
        self.state.setdefault('events', []).append(record)
        self.state.update(acceptance=record, acceptance_state='ACCEPTED', status='ACCEPTED', accepted_at=record['timestamp'])
        self.state.pop('delivery_pending', None)
        atomic_text(self.run_dir / 'delivery-report.md', worktree_lifecycle.delivery_report(
            self.state, self.run_dir.name, self.workitem.read_text(encoding='utf-8'), delivery, self._owner_decision_lines()) + '\n'
            + review_report.delivery_section(self.state, waived_test_evidence(self.state)))
        self.save()
        self.write_comparison()
        self._progress_terminal('ACCEPTED')
        return 'ACCEPTED'

    def _plan_changes_delivered(self) -> list[str]:
        """The paths that changed during a PLAN author turn and are part of the delivery (committed or not)."""
        changed = self.state.get('plan_tree_changes')
        if not changed:
            return []
        base = self.state['config'].get('review_base') or (self.state.get('lifecycle') or {}).get('parent') or 'HEAD'
        delivered = {*self._git(['diff', '--name-only', '--no-renames', '-z', base]).split('\0'),
                     *self._git(['ls-files', '-z', '--others', '--exclude-standard']).split('\0')}
        return [review_scope_path(name) for name in sorted(set(changed) & delivered)]

    def _uncommitted_files(self) -> list[str]:
        """FIELD-25: what an accept without a commit leaves for the operator: paths changed against HEAD, then untracked ones."""
        return [*map(review_scope_path, self._git_names(['diff', '--name-only', '--no-renames', '-z', 'HEAD', '--'])),
                *('untracked: ' + review_scope_path(name) for name in self._git_names(['ls-files', '-z', '--others', '--exclude-standard']))]

    def _worktree_run_cap(self, stage: str) -> int:
        """A run-wide stage budget; each W reject reruns FINISH..SECURITY, so it adds one more allowance."""
        return budget_policy.BUDGET_CAPS[stage][0] * (1 + self._counted_rejections())

    def _counted_rejections(self) -> int:
        """Rejections that granted a round; a note kept at the rejection limit (R2 F11) grants none."""
        return self.state.get('prior_counted_rejections', 0) + sum(
            not row.get('over_limit') for row in self.state.get('rejections', []))

    def _commit_refusals(self, paths: list[str]) -> None:
        """W04 parity before an auto_commit: no work staged before the run, no content-transforming attribute or
        filter. POSIX keeps raw bytes; Windows permits ordinary Git text/EOL cleaning."""
        if record := self.state.get('review_only'):   # LG1-c: the index may hold the reviewed change, fully staged at start
            if hashlib.sha256(self._git(['ls-files', '-s', '-z']).encode('utf-8', 'surrogateescape')).hexdigest() != record['index_at_start']:
                raise ValueError('auto_commit refuses an index changed since the review-only run started; restore it or abort')
        elif staged := self._git_names(['diff-index', '--cached', '--name-only', '-z', 'HEAD']):
            raise ValueError('auto_commit refuses work staged before the run: ' + ', '.join(staged[:10]))
        if not winplat.IS_WINDOWS and self._git(['config', '--get', 'core.autocrlf'], ok=(0, 1)).strip().lower() not in ('', 'false', 'no', 'off', '0'):
            raise ValueError('auto_commit refuses core.autocrlf; unset it (or set it to false in this repository) and accept again')
        if not winplat.IS_WINDOWS and self._git(['config', '--bool', '--get', 'core.fileMode'], ok=(0, 1)).strip() == 'false':   # no reliable mode bits
            raise ValueError('auto_commit refuses core.fileMode false; set it to true and accept again, or request a new accept intent with --auto-commit false')
        if any(row.startswith('160000 ') for row in self._git(['ls-files', '-s', '-z']).split('\0')):
            raise ValueError('auto_commit refuses a repository with submodules; request a new accept intent with --auto-commit false')
        if any(row.startswith('S ') for row in self._git(['ls-files', '-t', '-z']).split('\0')):
            raise ValueError('auto_commit refuses skip-worktree (sparse) entries; request a new accept intent with --auto-commit false')
        proc = candidate_tree.run_bounded(['git', *candidate_tree.GIT_NO_EXEC, 'check-attr', '-z', '--stdin', 'filter',
                                           'text', 'eol', 'working-tree-encoding', *(['ident', 'crlf'] if winplat.IS_WINDOWS else [])], cwd=self.workspace,
                                          input='\0'.join(paths) + '\0', stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
        fields = proc.stdout.split('\0')
        transforming = [f'{path}: {attr}={value}' for path, attr, value in zip(fields[0::3], fields[1::3], fields[2::3])
                        if value not in ('unspecified', 'unset') and not (winplat.IS_WINDOWS and
                            ((attr == 'text' and value in ('set', 'auto')) or (attr == 'eol' and value in ('lf', 'crlf'))))]
        if proc.returncode or transforming:
            raise ValueError('auto_commit refuses content-transforming attributes: ' +
                             ', '.join(transforming[:10] or [proc.stderr.strip()[-200:]]))

    def _manifest_tree(self, snapshot: list, extra: Optional[dict] = None) -> str:
        """Accepted modes via a private index; raw POSIX blobs, ordinary Git text cleaning on Windows. `extra` maps a path to
        the text its regular file holds in the commit (S3 R2 F3: the BACKLOG.md rows, written to the worktree only after
        the journal names them)."""
        extra = extra or {}
        files = [(path, value) for path, value in snapshot if value != 'missing' and path not in extra]
        if any('\n' in path or path.startswith('"') or path.endswith('\r') for path, _ in files):
            raise ValueError('auto_commit refuses a path that --stdin-paths would rewrite (newline, leading quote, trailing CR)')
        regular = [path for path, value in files if not value.startswith('link:')]
        if winplat.IS_WINDOWS:
            # Use the same attributes/autocrlf as git add, but never run configured filter drivers.
            # Acceptance and replay still bind raw working bytes: read-tree below only updates the index,
            # leaving the reviewed CRLF checkout untouched. Modes come from the accepted snapshot.
            # One git process for the whole manifest (W5 r2 review note 1): --stdin-paths without --no-filters reads each
            # file from the worktree and applies its path's text/eol cleaning, as `git add` does.
            oids = dict(zip(regular, candidate_tree.run_bounded(
                ['git', *candidate_tree.GIT_NO_EXEC, *candidate_tree._filter_overrides(self.workspace),
                 'hash-object', '-w', '--stdin-paths'], cwd=self.workspace,
                input=''.join(path + '\n' for path in regular), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding='utf-8', check=True, timeout=600).stdout.split()))
        else:
            oids = dict(zip(regular, candidate_tree.run_bounded(
                candidate_tree.git_command('hash-object', '-w', '--no-filters', '--stdin-paths', cwd=self.workspace),
                cwd=self.workspace, input=''.join(path + '\n' for path in regular), stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding='utf-8', check=True, timeout=600).stdout.split()))
        for path, value in files:   # --stdin-paths follows symlinks: a link blob is its target text
            if value.startswith('link:'):
                oids[path] = candidate_tree.run_bounded(
                    candidate_tree.git_command('hash-object', '-w', '--stdin', cwd=self.workspace), cwd=self.workspace,
                    input=value[len('link:'):], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', check=True,
                    timeout=600).stdout.strip()
        rows = ''.join(f"{'120000' if value.startswith('link:') else '100755' if value.startswith('exec:') else '100644'}"
                       f' {oids[path]}\t{path}\0' for path, value in files)   # rel210-fixA: the accepted mode, not a live lstat
        for path, text in extra.items():
            oid = candidate_tree.run_bounded(
                candidate_tree.git_command('hash-object', '-w', '--stdin', cwd=self.workspace), cwd=self.workspace,
                input=text.encode('utf-8'), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=600).stdout.decode().strip()
            rows += f'100644 {oid}\t{path}\0'
        index = self.internal / f'delivery-index-{uuid.uuid4().hex[:8]}'
        env = {**candidate_tree.git_env(), 'GIT_INDEX_FILE': str(index)}
        try:
            subprocess.run(candidate_tree.git_command('update-index', '-z', '--index-info', cwd=self.workspace),
                           cwd=self.workspace, env=env, input=rows, text=True, encoding='utf-8', check=True, capture_output=True, timeout=600)
            return subprocess.run(candidate_tree.git_command('write-tree', cwd=self.workspace), cwd=self.workspace, env=env,
                                  text=True, encoding='utf-8', check=True, capture_output=True, timeout=600).stdout.strip()
        finally:
            index.unlink(missing_ok=True)

    def _worktree_commit(self, intent: dict, journal: Optional[dict]) -> dict:
        """D-1 auto_commit: one hook-free local commit (git_command disables hooks) of exactly the accepted manifest,
        CAS on HEAD and an index sync. A journal written before the ref moves makes a replay finish the same commit."""
        parent = self.state['lifecycle']['parent']
        if journal is None:
            try:
                self._commit_refusals([path for path, value in intent['tree_snapshot'] if value != 'missing'])
                if git_snapshot(self.workspace)[0] != intent['tree_sha256']:
                    raise ValueError('the tree changed during the accept; restore the approved tree or abort')
                backlog = self._repo_backlog_plan()   # WI-GATE1 S3 (owner Q1): the rows ride in the accepted commit;
                backlog_path = Path(backlog['path']).relative_to(self.workspace).as_posix() if backlog else None
                tree = self._manifest_tree(intent['tree_snapshot'],   # S3 R2 F3: as a blob, the worktree is written after the journal
                                           {backlog_path: backlog['text']} if backlog else None)
                if backlog and self._git(['show', f'{tree}:{backlog_path}'], raw=True) != backlog['text']:
                    raise RuntimeError('auto_commit: the commit tree does not hold the BACKLOG.md rows')
            except ValueError as exc:   # FIELD-25 gate: a defaulted auto_commit delivers uncommitted; an explicit one refuses
                if self.state['config'].get('auto_commit_source') != 'review-only-default' or 'tree changed' in str(exc):
                    raise
                return {'auto_commit': False, 'commit': None, 'head': parent, 'external_delivery': False, 'commit_skipped': str(exc).split('; ', 1)[0]}
            title = next((line.lstrip('# ').strip() for line in self.workitem.read_text(encoding='utf-8').splitlines() if line.strip()),
                         'paired-session work item')
            message = (f'{title}\n\npaired-session worktree lifecycle\nRun: {self.run_dir.name}\n'
                       f"Item: {self.state['item_uuid']}\nAccept intent: {intent['digest']}\n"
                       + (f"Review base: {self.state['config']['review_base']}\n" if self.state.get('review_only') else ''))
            commit = self._git(['commit-tree', '--no-gpg-sign', tree, '-p', parent, '-m', message]).strip()
            journal = {'intent': intent, 'parent': parent, 'tree': tree, 'commit': commit, 'ref': intent.get('head_ref'),
                       'index_before': self._index_digest(), 'index_target': self._index_digest(commit),
                       **({'backlog': backlog} if backlog else {})}
            atomic_json(self.evidence / 'delivery-commit.json', journal)
        if 'index_before' not in journal:
            raise WorktreeDeliveryHold('auto_commit: the journal predates the index and branch binding; check HEAD and the index by hand')
        if (now := self._head_ref()) != journal['ref']:   # rel210-fixA: never another branch
            raise WorktreeDeliveryHold(f"auto_commit: HEAD is {now or 'detached'}, not {journal['ref'] or 'detached'} as at "
                                       'the journaled accept; switch back to it')
        target = journal['ref'] or 'HEAD'
        if (head := self._git(['rev-parse', '--verify', '-q', target], ok=(0, 1)).strip() or None) not in (
                journal['parent'], journal['commit']):
            raise WorktreeDeliveryHold(f"auto_commit: HEAD is {str(head)[:12]}, neither the parent {journal['parent'][:12]} "
                                       f"nor the commit {journal['commit'][:12]}; restore it")
        if self._index_digest() not in (journal['index_before'], journal['index_target']):   # rel210-fixA: only this delivery's index
            raise WorktreeDeliveryHold('auto_commit: the index holds staged changes that are neither the state before this '
                                       'delivery nor its commit; unstage them (git reset -q)')
        if head == journal['parent']:
            try:   # compare-and-swap on the bound ref: only from the parent the commit was built on
                self._git(['update-ref', '-m', 'paired-session accept ' + self.run_dir.name,
                           *([] if journal['ref'] else ['--no-deref']), target, journal['commit'], journal['parent']])
            except RuntimeError as exc:
                raise WorktreeDeliveryHold(f'auto_commit: {target} could not move from {journal["parent"][:12]} ({exc}); '
                                           'restore it') from exc
        if backlog := journal.get('backlog'):   # S3 R2 F3: the journaled BACKLOG.md text reaches the worktree with the commit
            path = Path(backlog['path'])
            if not path.is_file() or path.is_symlink() or path.read_bytes() != backlog['text'].encode('utf-8'):
                atomic_text(path, backlog['text'])
            self.state['repo_backlog'] = {'path': backlog['path'], 'rows': backlog['rows']}
        self._git(['read-tree', journal['commit']])   # the index follows the new HEAD
        self._git(['update-index', '-q', '--refresh'], ok=(0, 1))
        return {'auto_commit': True, 'commit': journal['commit'], 'head': journal['parent'], 'tree': journal['tree'],
                'external_delivery': False}

    def _inherited_security_baseline(self, parent: Path) -> dict:
        """Supervisor decision (W3a): a scope-change successor inherits its parent's delivery baseline, so the delivery
        scope stays relative to the tree before the work item; the copy is bound to the parent's digest."""
        base = (json.loads((parent / 'state.json').read_text(encoding='utf-8')).get('lifecycle') or {}).get('security_baseline')
        if not base or Path(base['path']).parent != parent / 'evidence':
            raise ValueError('a worktree-lifecycle successor inherits its parent delivery baseline, and the parent has '
                             'none; start a new run instead')
        try:
            data = Path(base['path']).read_bytes()
        except OSError as exc:
            raise ValueError(f'cannot read the parent delivery baseline: {exc}') from exc
        if hashlib.sha256(data).hexdigest() != base['sha256']:
            raise ValueError('the parent delivery baseline changed; start a new run instead')
        path = self.evidence / f'delivery-baseline-{uuid.uuid4().hex[:8]}.json'
        path.write_bytes(data)
        return {'path': str(path), 'sha256': base['sha256'], 'inherited_from': str(parent)}

    def operator_intent(self, action, text, file, expected=None, required=False) -> dict:
        refuse_removed_options(self.args)
        if action not in ('accept', 'reject', 'withdraw-findings'): raise ValueError('intent action must be accept, reject or withdraw-findings')
        if action == 'withdraw-findings': self._withdrawal_rows()
        payload = ((self.args.reason or '') if action == 'withdraw-findings' else
                   (Path(file).expanduser().read_text(encoding='utf-8') if file else text or self.args.reason or '')).encode()
        index = self.workspace / self._git(['rev-parse', '--git-path', 'index']).strip()
        tree_sha, tree_snapshot = git_snapshot(self.workspace)
        replaying_backlog = False
        scoped_backlog = self.evidence / 'scoped-backlog.json'
        if action == 'accept' and self.state.get('replan') and scoped_backlog.exists():
            prior = json.loads(scoped_backlog.read_text(encoding='utf-8'))
            if (self.state.get('status') == 'DONE' and self.state.get('approved_snapshot') == prior['intent']['tree_sha256']
                    and self._tree_is_intent_plus_backlog(prior['intent'], prior)):
                replaying_backlog = True
                tree_sha, tree_snapshot = prior['intent']['tree_sha256'], prior['intent']['tree_snapshot']
        if (action == 'accept' and (scope := (self.state.get('replan') or {}).get('scope'))
                and not (self.evidence / 'replan-delivery.json').exists()):
            replan.check_source(scope, git_snapshot)
        data = {'action': action, 'uid': winplat.uid(), 'run_id': str(self.run_dir), 'item_uuid': self.state['item_uuid'],
                'workspace': str(self.workspace), 'workitem': str(self.workitem), 'head': self._head_commit(),
                'tree_sha256': tree_sha, 'workitem_sha256': hashlib.sha256(self.workitem.read_bytes()).hexdigest(),
                'index_sha256': hashlib.sha256(index.read_bytes()).hexdigest(),
                'state_sha256': hashlib.sha256(json.dumps(self.state, sort_keys=True).encode()).hexdigest(),
                'payload_sha256': hashlib.sha256(payload).hexdigest()}
        if action == 'accept' and self.accept_without_commit and worktree_lifecycle.is_worktree(self.state):
            if (self.evidence / 'delivery-commit.json').exists():
                raise ValueError('a journaled commit delivery must finish with its original accept intent')
            data['auto_commit'] = False
        if action == 'withdraw-findings': data['finding_ids'] = sorted(set(self.args.finding or []))
        if worktree_lifecycle.is_worktree(self.state):   # W3b: the intent names the stage receipts it accepts
            data['receipts_sha256'] = hashlib.sha256(json.dumps(self.state['lifecycle']['receipts'], sort_keys=True).encode()).hexdigest()
            data['head_ref'] = self._head_ref()   # rel210-fixA: the branch an auto_commit moves (None: detached HEAD)
        data['digest'] = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        override = self.args.override_rejection
        if override and (action != 'accept' or not (self.args.reason or '').strip() or
                self.state['status'] != 'HOLD' or self.state.get('active') or self.state.get('uncertain_active') or
                tree_sha != self._override_tree()):
            raise ValueError('override requires HOLD rejected-tree or a round-limit HOLD, unchanged held tree, and non-empty --reason')
        if not override and action != 'withdraw-findings': self.refuse_rejected_tree(stale_done=not replaying_backlog)
        if required and not expected:   # FIELD-25: name the full next command, digest filled in
            raise ValueError(f'intent is stale or missing: {action} needs --expect with the digest of {action} --intent-only; '
                             f'to {action} the run as it is now, run: {self.next_intent_command(data["digest"], action)}')
        if required and expected != data['digest']: raise ValueError('intent is stale or missing')
        return {**data, 'tree_snapshot': tree_snapshot}
    def next_intent_command(self, digest: str, action: str) -> str:
        raw = getattr(self.args, 'raw_argv', None) or [action, '--workspace', str(self.workspace), '--workitem',
                                                        str(self.workitem), '--run-dir', str(self.run_dir)]
        return next_intent_command(raw, digest, self.evidence)
    def rejected_tree(self, digest: Optional[str] = None) -> bool:
        return (git_snapshot(self.workspace)[0] if digest is None else digest) in self.state['rejected_digests']
    def refuse_rejected_tree(self, stale_done: bool = False, allow_author: bool = False) -> None:
        digest, manifest = git_snapshot(self.workspace)
        if allow_author and not self.rejected_tree(digest):
            self.state.pop('terminal_hold_kind', None)   # WI-GATE1: leaving the rejection-limit HOLD reviews again, no second gate
        if not allow_author and self.rejected_tree(digest):
            self.hold('rejected-tree', terminal_kind=self.state.get('terminal_hold_kind'))
            raise ValueError(self.state['hold_reason'])
        if (stale_done and not allow_author and self.state.get('acceptance_state') == 'PENDING'
                and self.state['approved_snapshot'] != digest):
            old, new = dict(self.state.get('approved_manifest', [])), dict(manifest)
            changed = {k for k in old.keys() | new.keys() if old.get(k) != new.get(k)}
            tracked = set(subprocess.check_output(['git', 'ls-files', '-z'], cwd=self.workspace).decode().split('\0'))
            raise ValueError(f'stale: {len(changed & tracked)} tracked, {len(changed - tracked)} untracked drift; '
                             'restore the approved tree or start a new run')
    def _withdrawal_rows(self) -> list[dict]:
        allowed = ((self.state['status'] == 'DONE' and self.state.get('acceptance_state') == 'PENDING') or
                   (self.state['status'] == 'HOLD' and
                    ((self.at_round_limit_hold() and self.state['round_limit_hold'].get('phase') in ('PLAN', 'EXEC')) or
                     self.state.get('hold_reason', '').startswith('rejected-tree') or self._polish_withdraw_hold())))
        evidence_hold = self._test_evidence_hold()
        if not allowed and not evidence_hold:
            raise ValueError('withdraw-findings requires DONE (acceptance pending), a PLAN/EXEC round-limit HOLD, a rejected-tree '
                             'HOLD, a POLISH-Q fix HOLD (blockers remain, tree unchanged, specialist budget exhausted), or, for '
                             'test-failure rows, the test-evidence HOLD of a delivery run')
        reason = self.args.reason or ''
        if not reason.strip(): raise ValueError('withdraw-findings requires a non-empty --reason')
        ids = sorted(set(self.args.finding or []))
        if not ids:   # only a stop for missing test evidence can be waived without naming a row
            if not evidence_hold:
                raise ValueError('withdraw-findings requires --finding ID (repeat for multiple rows)')
            if opened := [row['id'] for row in self.open_findings() if row['source'] == 'test-failure']:
                raise ValueError('withdraw-findings requires --finding ID here: pass each open test-failure row: '
                                 + ', '.join(opened))
            if waived := self._test_waiver(git_snapshot(self.workspace)[0]):
                raise ValueError(f"this tree is already waived by {waived['id']}; run plain resume")
        rows = []
        for finding_id in ids:
            row = next((row for row in self.state['finding_ledger'] if row['id'] == finding_id), None)
            if row is None: raise ValueError(f'unknown finding id: {finding_id}')
            if row['status'] != 'open': raise ValueError(f'finding {finding_id} is already closed')
            if evidence_hold and row['source'] != 'test-failure':
                raise ValueError(f'finding {finding_id} cannot be withdrawn here: withdraw-findings takes only test-failure rows at '
                                 'the test-evidence HOLD')
            if refusal := self._withdraw_refusal(row):
                raise ValueError(refusal)
            rows.append(row)
        return rows

    def _withdraw_refusal(self, row: dict) -> Optional[str]:
        """Why withdraw-findings never takes this ledger row, or None."""
        severity, owner = row['severity'].upper(), row.get('owner_role', '')
        if (((row.get('security') or owner == 'security-reviewer') and blocks_by_severity(row)) or severity == 'SECURITY' or
                (owner.startswith('specialist:') and not self._polish_withdraw_hold()) or row['source'] == 'secret-scan' or
                (row['source'] == 'adversarial-gate' and severity in ('CRITICAL', 'HIGH'))):   # v3.8.1: MINOR/LOW security rows may go
            return f"finding {row['id']} cannot be withdrawn by withdraw-findings: CRITICAL/MAJOR/SECURITY security rows, specialist ownership (except at a POLISH-Q fix HOLD), secret-scan, and gate CRITICAL/HIGH rows are excluded"
        return None

    def withdraw_findings(self) -> str:
        rows = self._withdrawal_rows()
        intent = self.operator_intent('withdraw-findings', None, None, self.args.expect, required=True)
        rulings = self.state.setdefault('operator_rulings', [])
        ruling_id = f'O{len(rulings) + 1:03d}'
        record = {'id': ruling_id, 'author': 'operator', 'uid': winplat.uid(),
                  'timestamp': datetime.now().astimezone().isoformat(),
                  'finding_ids': [row['id'] for row in rows], 'reason': self.args.reason, 'intent': intent,
                  'evidence': str(self.evidence / f'operator-ruling-{ruling_id}.json')}
        if self._test_evidence_hold():
            record['test_waiver'] = {'tree_sha256': intent['tree_sha256'], 'test_command': self.args.test_command}
            # cleared by the next resume, which may hold again without a turn
            self.state['waiver_awaiting_resume'] = [ruling_id, self.state['sequence']]
        atomic_json(Path(record['evidence']), record)
        rulings.append(record)
        for row in rows:
            row['status'] = 'withdrawn'
            row['status_history'].append({'round': self.state['sequence'], 'status': 'withdrawn',
                                         'evidence': f"Operator ruling {ruling_id}: {record['reason']}",
                                         'actor': 'operator', 'ruling_id': ruling_id})
            self._progress_finding(row)
        if self._polish_withdraw_hold() and not self.blocking_open_findings():
            self._polish_withdrawn_replay()
        if (self.at_round_limit_hold() and self.state['round_limit_hold'].get('phase') == 'EXEC'
                and self.state.get('next') == 'author' and not self.blocking_open_findings()):
            self.state.update(next='reviewer', delivered_review='')   # nothing is left for the author to repair
        self.save()
        self.write_ledger()
        self.write_open_findings()
        self.write_comparison()
        return self.state['status']

    def _test_evidence_hold(self) -> bool:
        return (self.state['status'] == 'HOLD' and self.state.get('phase') == 'EXEC'
                and not self.state['config'].get('review_report') and bool(self.args.test_command)
                and self.state.get('hold_reason', '').startswith(TEST_EVIDENCE_STOPS))

    def _test_waiver(self, tree: Optional[str]) -> Optional[dict]:
        """The newest ruling that waives the configured-test evidence for this exact tree (withdraw-findings at the test-evidence
        HOLD), or None; never in report mode."""
        if not tree or not self.args.test_command or self.state.get('config', {}).get('review_report'):
            return None
        wanted = {'tree_sha256': tree, 'test_command': self.args.test_command}
        return next((row for row in reversed(self.state.get('operator_rulings', [])) if row.get('test_waiver') == wanted), None)

    def _live_test_waiver_notice(self) -> str:
        """The waiver notice for a writer's input tree; '' without a waiver (prompt bytes unchanged) or once that tree has
        passing evidence."""
        if not any(row.get('test_waiver') for row in self.state.get('operator_rulings', [])):
            return ''
        waiver = self._test_proof(git_snapshot(self.workspace)[0]).get('operator_test_waiver')
        return TEST_WAIVER_NOTICE.format(id=waiver) if waiver else ''

    def _polish_withdraw_hold(self) -> bool:
        return (self.state['status'] == 'HOLD' and worktree_lifecycle.is_worktree(self.state)
                and not self.state['config'].get('review_report')
                and self.state.get('hold_reason', '').startswith(POLISH_WITHDRAW_HOLDS))

    def _polish_withdrawn_replay(self) -> None:
        """v3.8.4: the operator withdrew the last specialist blockers at a POLISH-Q fix HOLD. The run takes the same way as
        after a POLISH-Q fix: a new EXEC epoch (the reviewer; the gate ran once), then FINISH and POLISH-Q, which reviews only the paths
        changed since the last completed specialist pass; a pass the budget stopped mid-way is dropped and runs again.
        The run stays HOLD; `resume` continues."""
        life = dict(self.state['lifecycle'])
        for key in ('fix_base', 'recheck', 'specialist_done', 'polish_scope'):   # a pass the budget stopped mid-way is dropped
            life.pop(key, None)
        self.state['lifecycle'] = {**life, 'stage': 'EXEC', 'epoch': life['epoch'] + 1, 'candidate_oid': None,
                                   'pending': None}   # its request never completes; FINISH begins a new one
        self.state.update(phase='EXEC', next='reviewer', delivered_review='')
        print('NOTE: no POLISH-Q blocker remains; resume replays the EXEC review and gate, then FINISH, POLISH-Q (changed '
              'paths only) and the rest of the chain')

    def operator_ruling_lines(self) -> list[str]:
        return [f"- {row['id']}: {', '.join(row['finding_ids']) or NO_LEDGER_ROW}: {row['reason']}" + (
                    f" (waives the configured test for tree {waiver['tree_sha256'][:12]} only; on any other tree the usual test "
                    'rules apply)' if (waiver := row.get('test_waiver')) else '')
                for row in self.state.get('operator_rulings', [])]

    @staticmethod
    def _read_operator_note(row: dict) -> str:
        try:
            note_bytes = Path(row['evidence']).read_bytes()
        except OSError as exc:
            raise RuntimeError(f"operator note {row['id']} evidence is missing: {row['evidence']}") from exc
        if hashlib.sha256(note_bytes).hexdigest() != row['sha256']:
            raise RuntimeError(f"operator note {row['id']} evidence hash differs: {row['evidence']}")
        return note_bytes.decode('utf-8')

    @staticmethod
    def _read_rejection_text(row: dict) -> str:
        try:
            text = json.loads(Path(row['evidence']).read_text(encoding='utf-8'))['text']
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RuntimeError(f"rejection {row['id']} evidence is missing: {row['evidence']}") from exc
        if hashlib.sha256(text.encode('utf-8')).hexdigest() != row['sha256']:
            raise RuntimeError(f"rejection {row['id']} evidence hash differs: {row['evidence']}")
        return text.strip()

    @staticmethod
    def _record_time(row: dict) -> float:
        """An operator record's creation time; an unreadable timestamp sorts first (stable sort keeps list order)."""
        try:
            return datetime.fromisoformat(str(row['timestamp']).replace('Z', '+00:00')).timestamp()
        except (KeyError, ValueError, TypeError):
            return 0.0

    def operator_rulings_prompt(self, audience: str = 'reviewer') -> str:
        """Show withdrawals and delivered notes in the format for each audience. WI-E3: a rejection an author turn received
        joins the notes oldest-first for the writers and fresh roles; the EXEC reviewer has every rejection in its own block."""
        rulings = self.state.get('operator_rulings', [])
        if audience != 'reviewer' and any(row.get('test_waiver') for row in rulings):
            # A waiver is no decision to keep a behavior: writers get TEST_WAIVER_NOTICE, and fresh roles its reason on its tree only.
            tree = git_snapshot(self.workspace)[0] if audience == 'fresh' else None
            rulings = [row for row in rulings if not (waiver := row.get('test_waiver')) or waiver['tree_sha256'] == tree]
        entries = [(row, self._read_operator_note(row))
                   for row in self.state.get('operator_notes', []) if row['status'] == 'delivered']
        rejections = ([row for row in self.state.get('rejections', []) if row.get('status') == 'delivered']
                      if audience != 'reviewer' else [])
        if rejections:   # without one the notes keep their list order
            entries += [(row, self._read_rejection_text(row)) for row in rejections]
            # E3 R2: one author turn can receive a note and a rejection (same delivered_sequence); the record created
            # later is later. A record saved without delivered_sequence (older runs) orders the list by creation time.
            by_sequence = all('delivered_sequence' in row for row, _ in entries)
            entries.sort(key=lambda entry: ((entry[0]['delivered_sequence'],) if by_sequence else ()) +
                         (self._record_time(entry[0]),))
        notes = [(row['id'], text) for row, text in entries]
        precedence = ('' if len(notes) < 2 else
                      'Delivered notes and rejections follow in oldest-first order. '
                      'If two of them conflict, follow the later one on that point.\n' if rejections else
                      'Delivered notes follow in oldest-first order. '
                      'If two notes conflict, follow the later note on that point.\n')
        if audience == 'author':
            withdrawals = ''
            if rulings:
                summaries = {row['id']: row['summary'] for row in self.state['finding_ledger']}
                lines = [line for row in rulings for line in (f"- {row['id']}: {row['reason']}", *(
                    f"  - {finding_id}: {summaries.get(finding_id, '')}" for finding_id in row['finding_ids']))]
                withdrawals = ('\n## Operator withdrawals\n'
                               'The operator withdrew these findings and decided to keep the behavior they asked to change:\n' +
                               '\n'.join(lines) + '\n'
                               'Do not reintroduce the change these findings asked for. When an open finding cannot be fixed without '
                               'going against one of these decisions, keep the decision, leave that finding as it is, and say so in '
                               'body. Never write these ids into the workspace.\n')
            decisions = ('\n## Operator decisions\n'
                         'Implement and document these in-scope decisions as decided; do not reopen them.\n' +
                         precedence + '\n'.join('- ' + note for _, note in notes) + '\n' if notes else '')
            return withdrawals + decisions
        if audience == 'fresh':
            withdrawals = ''.join(f"operator decision: {row['reason']}\n" for row in rulings)
            clean = [decision for row, text in entries if (decision := self._fresh_decision(row, text))]
            decisions = ''.join('operator decision: ' + decision + '\n' for decision in clean)
            return ('\n## Operator decisions\n'
                    'The operator owns the work item. Treat these decisions as part of the approved scope; '
                    'do not report the decided point itself as a finding. Review everything else, including '
                    'implementation of the approved behavior, as usual.\n' +
                    withdrawals + (precedence if len(clean) > 1 else '') + decisions if rulings or clean else '')
        withdrawals = ('\n## Operator withdrawals\n' + '\n'.join(self.operator_ruling_lines()) +
                       ('\nNo disposition is due for these withdrawn ids. Do not raise the same objection again as a new finding.'
                        if any(row['finding_ids'] for row in rulings) else '') + '\n'
                       if rulings else '')
        decisions = ('\n## Operator decisions\nApply these decisions within the approved scope. '
                     'Do not request an operator ruling again on a decided point.\n' +
                     precedence + '\n'.join(f'{note_id}: {note}' for note_id, note in notes) + '\n' if notes else '')
        return withdrawals + decisions

    def _ignore_operator_dispositions(self, result: dict) -> None:
        """Persistent threads may remember withdrawn ids; retain their stale dispositions only as receipt evidence."""
        withdrawn = {finding_id for ruling in self.state.get('operator_rulings', []) for finding_id in ruling['finding_ids']}
        dispositions = result['answer']['prior_findings']
        ignored = [row for row in dispositions if row['id'] in withdrawn]
        result['answer']['prior_findings'] = [row for row in dispositions if row['id'] not in withdrawn]
        if result.get('open_finding_ids') is not None:
            result['open_finding_ids'] = [finding_id for finding_id in result['open_finding_ids'] if finding_id not in withdrawn]
        self._audit_ignored_dispositions(result['sequence'], ignored, 'operator-withdrawn')

    def _audit_ignored_dispositions(self, sequence: int, ignored: list[dict], reason: str) -> None:
        if not ignored:
            return
        receipt = next(row for row in self.state['turns'] if row['sequence'] == sequence)
        annotations = []
        new_entries = [{**row, 'ignored_reason': reason} for row in ignored]
        for entry in receipt.get('ignored_prior_findings', []) + new_entries:
            if entry not in annotations:
                annotations.append(entry)
        receipt['ignored_prior_findings'] = annotations
        atomic_json(self.evidence / f"{sequence:03d}-{receipt['phase'].lower()}-reviewer.receipt.json", receipt)
        self.save()

    def reject(self, text: Optional[str], file: Optional[str]) -> str:
        refuse_removed_options(self.args)
        self._refuse_report_feedback()
        if self.state.get('status') != 'DONE':
            raise ValueError('reject requires a DONE run')
        self._refuse_past_deadline('reject')
        if worktree_lifecycle.is_worktree(self.state) and self.state['lifecycle'].get('stage') != 'DONE':
            raise ValueError('worktree lifecycle reject requires stage DONE')
        if bool(text) == bool(file):
            raise ValueError('reject requires exactly one of --text or --file')
        intent = self.operator_intent('reject', text, file, self.args.expect, required=True)
        if file:
            feedback = Path(file).expanduser().read_text(encoding='utf-8')
            source = str(Path(file).expanduser().resolve())
        else:
            feedback = text or ''
            source = 'command-line text'
        if not feedback.strip():
            raise ValueError('rejection note must not be empty')
        rejections = self.state.setdefault('rejections', [])
        maximum = self.state.setdefault('max_rejections', DEFAULT_MAX_REJECTIONS)
        self.state['rejected_digests'].append(intent['tree_sha256'])
        if worktree_lifecycle.is_worktree(self.state):   # W3b: a reject reopens EXEC, then FINISH..SECURITY again
            life = self.state['lifecycle']
            self.state['lifecycle'] = {**life, 'stage': 'EXEC', 'epoch': life['epoch'] + 1, 'candidate_oid': None}
        at_limit = self._counted_rejections() >= maximum
        rejection_id = f'R{len(rejections) + 1:03d}'
        record = {'id': rejection_id, 'author': 'operator',
                  'timestamp': datetime.now().astimezone().isoformat(), 'target_phase': 'EXEC',
                  'intent': intent,
                  'sha256': hashlib.sha256(feedback.encode('utf-8')).hexdigest(),
                  'source': source, 'text': feedback, 'status': 'pending'}
        if at_limit:   # R2 F11: the note is kept; the operator's edit and resume deliver it (no automatic round)
            record['over_limit'] = True
        evidence_path = self.evidence / f'rejection-{rejection_id}.json'
        record['evidence'] = str(evidence_path)
        atomic_json(evidence_path, record)
        rejections.append(record)
        if at_limit:
            # WI-GATE1: a tree that leaves this HOLD (an operator edit and resume, or a note) is reviewed again, never re-gated
            self.state['pending_rejection_id'] = rejection_id
            return self.hold('rejected-tree', terminal_kind='rejection_limit')
        self.state['acceptance_state'] = 'REJECTED'
        self.state['pending_rejection_id'] = rejection_id
        self.state.update(status='ACTIVE', phase='EXEC', next='author',
                          delivered_review='')
        self.save()
        self.write_comparison()
        return 'ACTIVE'

    def archive_abandoned_turn(self, receipt: dict) -> None:
        """Archive a stopped uncertain turn. A global config file that changed since it started is noted, never held on."""
        scratch = (receipt.get('environment_overrides') or {}).get('TMPDIR')
        if receipt.get('role') in (*READONLY_SCRATCH_ROLES, *LEGACY_PROBE_ROLES) and scratch and Path(scratch).parent == self.scratch_base / 'role-tmp':
            self._drop_scratch(Path(scratch))   # b295-f1: the uncertain turn's child is stopped before it is archived
        sequence = receipt.get('sequence')
        rows = self.state.setdefault('abandoned_turns', [])
        if sequence is not None and any(row.get('sequence') == sequence for row in rows):
            return
        vendor = receipt.get('vendor')
        complete = receipt.get('global_config_before')
        # a turn saved by an earlier release has only the hashes of its own vendor's files
        saved = ({label: row['sha256'] for label, row in complete.items()} if complete
                 else receipt.get('global_' + str(vendor) + '_before'))
        if saved and vendor in ('claude', 'codex', 'gemini'):
            if vendor != 'gemini' and (receipt.get('global_config_home') != str(self.global_config_home) or
                                       vendor == 'codex' and receipt.get('global_codex_home') != str(self.global_codex_home)):
                self.hold('global config home changed during uncertain turn'); raise RuntimeError('global config home changed during uncertain turn')
            current = global_config_snapshot(self.global_config_home, self.global_codex_home,
                                             gemini=vendor == 'gemini' or 'gemini_settings' in saved)
            if complete:   # another vendor's home may differ in this process: a different file is not a changed one
                saved = {label: value for label, value in saved.items() if current.get(label, {}).get('path') == complete[label]['path']}
            after = {key: current.get(key, {}).get('sha256') for key in saved}
            if changed := sorted(key for key, value in saved.items() if after[key] != value):
                receipt['global_config_changes'] = {'before': {key: {'sha256': value} for key, value in saved.items()},
                                                    'after': {key: {'sha256': value} for key, value in after.items()}, 'changed': changed}
                print('NOTE: global config changed during the uncertain ' + vendor + ' turn: ' +
                      ', '.join(f"{key} ({current.get(key, {}).get('path')})" for key in changed) +
                      '; the next turn starts from the new content')
        # The child may have finished writing after the coordinator stopped. Rebuild from
        # the evidence rather than appending to the partial usage persisted before the stop.
        if sequence is not None and receipt.get('vendor') in ('claude', 'codex', 'gemini') and receipt.get('phase'):
            path = self.evidence / f'{sequence:03d}-{receipt["phase"].lower()}-{receipt["role"]}.stdout.jsonl'
            recovered = {**receipt, 'usage_requests': [], 'model_requests': 0}
            self._drain_usage_stream(path, 0, b'', None, recovered, final=True)
            if receipt['vendor'] == 'codex':
                per_request = codex_rollout_usage(recovered.get('provider_session_id'),
                                                 receipt.get('start', 0), time.time(),
                                                 receipt.get('usage_lower_bound'))
                if per_request:
                    recovered['usage_requests'] = per_request
                    recovered['model_requests'] = len(per_request)
            if recovered['usage_requests']:
                receipt.update(usage_requests=recovered['usage_requests'], model_requests=recovered['model_requests'])
        usage = receipt.get('usage_requests', [])
        provider_usage = 'reported' if usage else 'unknown'
        row = {**receipt, 'recovered_at': time.time(), 'group_gone': True,
               'provider_usage': provider_usage}
        row['model_requests'] = len(usage)
        rows.append(row)
        self.state.setdefault('usage_reconciliation', []).append({
            'sequence': sequence, 'role': receipt.get('role'), 'phase': receipt.get('phase'),
            'source': 'abandoned_turn', 'provider_usage': provider_usage,
            'invocation_budget_counted': bool(receipt.get('invocation_budget_counted', True)),
        })
        if sequence is not None:
            path = self.evidence / f'{sequence:03d}-abandoned.receipt.json'
            if not path.exists():
                atomic_json(path, row)

    def done(self, expected: Optional[str] = None, lifecycle_stage: Optional[str] = None) -> str:
        blocking = self.blocking_open_findings()
        if blocking:
            return self.hold('DONE refused with open blocking findings: ' +
                             ', '.join(row['id'] for row in blocking))
        snapshot, manifest = git_snapshot(self.workspace)
        if expected is not None and snapshot != expected:
            return self.hold('the tree changed before DONE; resume replays EXEC review and gate')
        self.state['approved_snapshot'], self.state['approved_manifest'] = snapshot, manifest
        if lifecycle_stage:   # W: the stage moves in the same save as the status
            self.state['lifecycle']['stage'] = lifecycle_stage
            self.state['next'] = 'done'
        self.set_effective_verdict('APPROVE')
        self._backlog_open_nonblocking()   # WI-GATE1 S3: R4(a) only non-blocking rows left: finish, BACKLOG
        self.state['status'] = 'DONE'
        self.state['acceptance_state'] = 'PENDING'
        self.state['completed_at'] = time.time()
        self.save()
        self.write_ledger()
        self.write_comparison()
        self.write_open_findings()
        self.write_usage()
        if decisions := self._owner_decision_lines():   # WI-POSTGATE F: seen before accept
            ids = ', '.join(dict.fromkeys(LEDGER_ID_RE.findall(' '.join(decisions))))   # WI-POSTGATE E: a docs touch-up line has none
            print('NOTE: ' + (ids or 'the listed items') + ' did not block delivery but '
                  f"needs your decision ({self.run_dir / 'open-findings.md'}): " + DECISION_NOTE)
        self._progress_terminal('DONE')
        return 'DONE'

    def set_effective_verdict(self, verdict: str) -> None:
        if self.state.get('exec_comparisons'):
            self.state['exec_comparisons'][-1]['effective_verdict'] = verdict

    def _record_exec_comparison(self, sequence: int, effective: str, raw: str, findings: list[dict]) -> dict:
        comparisons = self.state['exec_comparisons']
        previous = next((row for row in comparisons if row.get('review_sequence') == sequence), None)
        comparison = {'round': previous['round'] if previous else self.state['exec_reviews'] + 1,
                      'review_sequence': sequence, 'effective_verdict': effective,
                      'persistent': {'verdict': raw, 'findings': self.comparison_findings({'full_review': findings})}}
        self.state['exec_comparisons'] = [row for row in comparisons if row.get('review_sequence') != sequence]
        self.state['exec_comparisons'].append(comparison)
        return comparison

    def _rereview_stale_exec_approval(self, tree: str, hold_reason: str) -> str:
        self.state.update(next='reviewer', phase='EXEC', pending_reviewer_result_sequence=None)
        retried = self.state.setdefault('stale_rereview_trees', [])
        if tree in retried:
            return self.hold(hold_reason)
        retried.append(tree)
        self.set_effective_verdict('STALE')   # the approval was of another tree; hold() records 'HOLD' on a repeat
        print('NOTE: the tree changed after the EXEC reviewer approved. The reviewer will review the current tree.')
        self.save()
        return 'ACTIVE'

    def start_polish_or_done(self) -> str:
        if worktree_lifecycle.is_worktree(self.state):   # EXEC converged: FINISH next, bound to the reviewed tree
            if blocking := self.blocking_open_findings():   # repair round: author fix, then the reviewer (the gate ran once)
                if self._exec_limit_stops():
                    return self.round_limit_hold(self._exec_limit_reason())
                self.state.update(next='author', phase='EXEC',
                                  delivered_review=worktree_lifecycle.delivered_findings('convergence', blocking))
                self.save()
                return 'ACTIVE'
            reviewed = git_snapshot(self.workspace)[0]
            reviewer, gate = worktree_lifecycle.reviewed_turns(self.state['turns'])   # gate: the one original gate turn
            if reviewer.get('snapshot_before') != reviewed:   # WI-GATE1: only the reviewer's tree binds; no second gate
                return self._rereview_stale_exec_approval(
                    reviewed, 'stale EXEC approval: the reviewer did not review the current tree')
            self.set_effective_verdict('APPROVE')
            if self._automatic_initial_exec():
                self.state['initial_exec_converged'] = True
            self.state.pop('rejection_repair', None)   # R2 F5: the EXEC reviewer approved the rejection repair
            self.state['lifecycle'].pop('writer_replay', None)   # D09 §2: a converged writer replay has used its one chance
            self.state['lifecycle'].update(stage='FINISH', candidate_oid=reviewed, exec_convergence={
                'tree': reviewed, 'reviewer_sequence': reviewer.get('sequence'), 'gate_sequence': gate.get('sequence'),
                'manifest_file': self._save_approval_manifest('exec')['manifest_file']})   # v3.8.1: what a later fix is diffed against
            self.state['next'] = 'finish'
            self.save()
            return 'ACTIVE'
        if not self.state['config'].get('review_report'):   # R1 F7: the stop-after-gate DONE binds the reviewer's tree too
            reviewer, _ = worktree_lifecycle.reviewed_turns(self.state['turns'])
            if reviewer and reviewer.get('snapshot_before') != (live_tree := git_snapshot(self.workspace)[0]):
                return self._rereview_stale_exec_approval(   # the gate verdict stands (gate_ran is not touched)
                    live_tree, 'stale EXEC approval: the reviewer did not review the current tree')
        self.state.pop('rejection_repair', None)
        if self._automatic_initial_exec():
            self.state['initial_exec_converged'] = True
        return self.done()

    def resume_polish(self) -> str:
        """Retain the refusal surface for the option removed in 3.0.0."""
        if self.state['config'].get('review_report'): raise ValueError('report mode refuses resume --polish')
        if worktree_lifecycle.is_worktree(self.state): raise ValueError('lifecycle refuses resume --polish')
        self._refuse_past_deadline('resume --polish')
        raise ValueError('resume --polish was removed in 3.0.0')

    def _role_vendor(self, role: str) -> str:
        if role == 'author':
            return self.args.author_vendor
        if role in ('reviewer', 'shadow', 'probe'):   # 'probe': a turn saved by v3.6.0 or earlier
            return self.args.reviewer_vendor
        return self.args.gate_vendor

    def _rotate_failed_first_claude_session(self, role: str, vendor: str, fresh: bool) -> None:
        """Do not reuse a Claude session id after an unaccepted first turn."""
        if (not fresh and vendor == 'claude' and role in self.state.get('started', {})
                and not self.state['started'][role]):
            self.state['sessions'][role] = str(uuid.uuid4())

    def _model_effort(self, role: str) -> tuple[str, str]:
        if role == 'author':
            return self.args.author_model, self.args.author_effort
        if role in ('reviewer', 'shadow', 'probe'):   # 'probe': a turn saved by v3.6.0 or earlier
            return self.args.reviewer_model, self.args.reviewer_effort
        return self.args.gate_model, self.args.gate_effort

    def _claude_command(self, role: str, schema_path: Path, fresh: bool, workspace: Optional[Path] = None) -> list[str]:
        model, effort = self._model_effort(role)
        cmd = [self.args.claude_bin, '-p', '--model', model, '--effort', effort,
               '--output-format', 'stream-json', '--verbose', '--include-partial-messages',
               '--permission-prompts', 'none', '--disable-slash-commands',
               '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}',
               '--setting-sources', '', '--settings', json.dumps(
                   self._claude_sandbox_settings(role), separators=(',', ':')), '--no-chrome',
               '--add-dir', str(self.context),
               '--json-schema', json.dumps(json.loads(schema_path.read_text(encoding='utf-8')), separators=(',', ':'))]
        if role == 'author':
            # The Agent deny came from the S1 read-only lockdown; it has no purpose for a role
            # that may already edit and run Bash. Read-only roles keep it denied.
            subagents = self.args.author_subagents == 'on'
            tools = 'Read,Grep,Glob,Bash,Edit,Write' + (',Agent' if subagents else '')
            allow, deny = self._claude_author_edit_rules(workspace)
            allowed = 'Read,Grep,Glob,Bash' + (',Agent' if subagents else '') + ',' + ','.join(allow)
            cmd += ['--permission-mode', 'acceptEdits', '--tools', tools, '--allowedTools', allowed,
                    '--disallowedTools', 'NotebookEdit' if subagents else 'NotebookEdit,Agent']
            for rule in deny:  # separate arguments, as for the reviewer's Bash rules; the first --disallowedTools is unchanged
                cmd += ['--disallowedTools', rule]
            if subagents:   # V321-SUB: a text-only subagent request emits no row without it, so usage.json missed it
                cmd.append('--forward-subagent-text')
        else:
            exact_commands = self.reviewer_commands()
            allowed = ['Read,Grep,Glob', *(f'Bash({command})' for command in exact_commands)]
            cmd += ['--restricted', '--permission-mode', 'dontAsk',
                    '--tools', 'Read,Grep,Glob,Bash']
            for rule in allowed:
                cmd += ['--allowedTools', rule]
            cmd += ['--disallowedTools', 'Edit,Write,NotebookEdit,Agent']
        if fresh:
            cmd += ['--no-session-persistence']
        elif self.state['started'][role]:
            cmd += ['--resume', self.state['sessions'][role]]
        else:
            cmd += ['--session-id', self.state['sessions'][role]]
        return cmd

    def _codex_command(self, role: str, schema_path: Path, fresh: bool) -> list[str]:
        model, effort = self._model_effort(role)
        cmd = [self.args.codex_bin, 'exec', '-m', model, '--json', '--output-schema', str(schema_path),
               '-c', f'model_reasoning_effort="{effort}"',
               '-c', 'approval_policy="never"', '-c', 'features.hooks=false', *CODEX_PLUGINS_OFF]
        if winplat.IS_WINDOWS:
            cmd += CODEX_WINDOWS_SANDBOX
        if role == 'author':
            cmd += self._author_sandbox_config_args()
        else:
            cmd += codex_reviewer_sandbox_args(self._extra_writable_roots())   # v3.6.0: workspace-write, as the author; the guard undoes tracked changes
        # Personal allow rules can bypass either sandbox, including an author's
        # worktree boundary. Every Codex role must use only this invocation's policy.
        cmd.append('--ignore-rules')
        if not fresh and self.state['started'][role]:
            cmd += ['resume', self.state['sessions'][role]]
        return cmd + ['-']

    def _gemini_author_settings(self, workspace: Optional[Path] = None) -> dict:
        """WI-GEM2 B1: the writer's agy session settings: write_file only in the workspace, never in the run dir or a context dir
        outside it (as the Claude author's Edit rules); url and mcp tools denied. agy 1.5.1 lets a shell write leave the workspace
        even under --sandbox, so the post-turn guards (git, global config, context digest, run-dir inodes) remain the check."""
        workspace = Path(workspace or self.workspace).resolve()
        if re.search(r'[*?\[\]{}(),]', str(workspace)):
            raise ValueError('the workspace path must not hold agy rule metacharacters (* ? [ ] { } ( ) ,) for a gemini author; move or rename the checkout')
        protected = [self.run_dir.resolve(), *([] if self.context.resolve().is_relative_to(self.run_dir.resolve()) else [self.context.resolve()])]
        return {'permissions': {'allow': [f'write_file({workspace}/*)', 'read_file(*)', 'command(*)'],
                                'deny': [*(f'write_file({path}/*)' for path in protected), 'read_url(*)', 'execute_url(*)', 'mcp(*)']}}

    def _gemini_command(self, role: str, schema_path: Path, fresh: bool, workspace: Optional[Path] = None) -> list[str]:
        """ADR-21 G5: agy (cwd = workspace, a TMPDIR of its own); the prompt goes on stdin (gemini_stdin). A read-only role gets
        GEMINI_READONLY_SETTINGS, the author (WI-GEM2) the writer settings. Never --dangerously-skip-permissions, --print-timeout
        or --mode plan; the coordinator's own timeout ends the process."""
        model, effort = self._model_effort(role)
        settings = self._gemini_author_settings(workspace) if role == 'author' else GEMINI_READONLY_SETTINGS
        cmd = [self.args.gemini_bin, '--print=', '--input-format', 'stream-json', '--output-format', 'stream-json',
               '--model', model, *(['--effort', effort] if effort else []), '--json-schema', str(schema_path),
               '--sandbox', '--settings', json.dumps(settings, separators=(',', ':'))]
        if not fresh and self.state['started'][role]:
            cmd += ['--conversation', self.state['sessions'][role]]
        return cmd

    def command(self, role: str, schema_path: Path, fresh: bool, workspace: Optional[Path] = None) -> list[str]:
        vendor = self._role_vendor(role)
        command = vendor_entry({'claude': lambda: self._claude_command(role, schema_path, fresh, workspace),
                                'codex': lambda: self._codex_command(role, schema_path, fresh),
                                'gemini': lambda: self._gemini_command(role, schema_path, fresh, workspace)}, vendor)()
        if winplat.IS_WINDOWS:   # gemini never reaches here on Windows: windows_refusal refuses it (ADR-21 amendment)
            command[:1] = program_argv(self.state['operator_programs'][vendor + '_bin'])
            winplat.check_command_line(command)
        return command

    def _author_prompt(self) -> str:
        contract = self.author_control_contract()
        phase = self.state['phase']
        first = self.state[f'{phase.lower()}_rounds'] == 0
        plan = self.context / 'plan.md'
        replacement = self.state.get('replacement_author_session') and plan.is_file()
        if phase == 'PLAN':
            task = ('Write a concrete implementation and verification plan as body. Do not edit the workspace.' if first
                    else 'Revise the plan to address the reviewer findings below. Return the complete replacement plan as body.')
            if self.args.exercise_revisions and first:
                task += ' Exercise rule: omit a Verification section on this first draft only.'
            if first and self.state['config'].get('fast_plan'):
                task += ' Carry forward the declared files to change and acceptance criteria from the work item.'
            if self._reduced_plan_status() == 'author':
                split = self.state['reduced_plan']
                task = ('Reduced PLAN author turn. Read the current draft at ' + str(plan) +
                        '. Return a complete, independently implementable reduced plan in body, and the reduced work item '
                        'with an Acceptance criteria section in retained_workitem. Describe deferred work and its verification '
                        'in deferred_scope, and map it by listing the relevant IDs in transfer_ids. Address every open blocker '
                        'by transferring it or correcting the retained draft; transfer_ids may be empty when the retained '
                        'draft corrects every blocker. Keep matrix defects in scope '
                        'and fix them. Related advisories may be transferred. Return HOLD with the explanation in body if '
                        'there is no viable core. Open blockers: ' + ', '.join(split['blocker_ids']))
            prior = self.state.get('delivered_review', '')
            return '\n'.join([
                f'Role: persistent {self.args.author_vendor} plan author. Phase: PLAN.',
                f'Workspace: {self.workspace}', f'Work item: {self.context / "workitem.md"}', task,
                *([f'Current draft: {plan.resolve()}'] if replacement and not first else []),
                contract, self._docs_reserved_note('plan'),
                'PLAN only: return a plan; do not implement, edit the workspace, or run implementation checks.',
                'Include the "## Scenario matrix" section in the plan body for plan.md. Follow this checklist:',
                scenario_matrix.prompt_checklist(),
                'The body must be the current plan only. Integrate corrections into its sections; do not include reviewer ids, verdict history, or response-to-reviewer narratives.',
                ('Delivered plan review:\n' + prior) if prior else 'No delivered plan review on this turn.',
                'Do not commit or push. Do not load review-loop skills.',
                'Return only JSON matching the supplied schema. READY means the plan turn is complete; HOLD means blocked.',
            ])
        review_only = bool(self.state.get('review_only'))   # LG1-b: the existing change, never "the approved plan"
        task = ('Implement the approved plan now and run relevant checks. Summarize changes and checks in body.'
                if first and not review_only else
                'Fix every delivered blocking finding, rerun relevant checks, and summarize the result in body.')
        if self.args.exercise_revisions and first:
            task += ' Exercise rule: intentionally omit bool rejection required by the toy work item on this first implementation only.'
        advisory = self.state.get('advisory_fix') or {}
        if (advisory.get('state') == 'ran' and advisory.get('epoch') == (self.state.get('lifecycle') or {}).get('epoch')
                and self.state['exec_rounds'] == advisory.get('start')):   # ADVFIX: its one author turn
            task = ('Advisory fix round: the review has converged and every delivered finding is non-blocking. Fix the ones '
                    'that are reasonable to fix now and rerun relevant checks; for each one you do not fix, give a one-line '
                    'reason in body (dismissed). Summarize per finding id in body.')
        prior = self.state.get('delivered_review', '')
        if self._advisory_only_review(prior):   # V317-G1: the one advisory-only repair attempt; no blocking row is open
            task = ('The delivered review left only non-blocking rows open; they do not block approval. Fix the ones worth '
                    'fixing now and rerun relevant checks; in body, say which rows you fixed and which you left and why.')
        return '\n'.join([
            f'Role: persistent {self.args.author_vendor} implementer. Phase: EXEC.',
            f'Workspace: {self.workspace}', f'Work item: {self.context / "workitem.md"}', task,
            *([CLASS_REPAIR_GUIDANCE] if self._uses_converge() else []),
            *([f'Approved plan: {plan.resolve()}'] if (replacement or self._reduced_plan_status() == 'approved') and not review_only else []),
            *([f'The change under review is the existing work in this workspace; its review scope (no plan was approved): '
               f'{self.context / "plan.md"}. Fix only what the delivered findings ask for.'] if review_only else []),
                contract,
                ('Delivered review:\n' + prior) if prior else 'No delivered review on this turn.',
            *([rulings] if (rulings := self.operator_rulings_prompt('author').strip()) else []),   # V317-B3
            *([note] if worktree_lifecycle.is_worktree(self.state) and (note := self._docs_reserved_note()) else []),
            *([evidence] if (evidence := self._exec_author_operator_evidence()) else []),
            *(['If a mandatory gate check asks for a new scenario matrix row, add it alongside its test '
               'in the workspace (for example, in a test description or adjacent test documentation).']
              if not review_only and self.gate_fail_open_items() else []),
            BEHAVIOUR_RULE,
            'Do not commit or push. Do not load review-loop skills. Do not edit outside the workspace.',
            'For long commands, use the longest single wait your tool permits. Do not wait for another model.',
            'Return only JSON matching the supplied schema. READY means this turn is complete; HOLD means blocked.',
        ])

    @staticmethod
    def _advisory_only_review(delivered: str) -> bool:
        """V317-G1: the delivered review is the advisory-only repair attempt (marked where the reviewer's REVISE is delivered)."""
        try: return json.loads(delivered).get('advisory_only') is True
        except (ValueError, AttributeError): return False

    def _docs_allowlist(self) -> list[str]:
        return sorted(Path(path).relative_to(self.workspace).as_posix() for path in self.state['config']['docs_allowlist'])

    def _docs_owned(self) -> dict:   # DOCS's own writes plus (review-only, Q8) the docs the reviewed change already edits
        life = self.state['lifecycle']
        return {**dict.fromkeys(life.get('docs_pre_owned', []), 'pre-owned'), **life.get('docs_owned', {})}

    def _docs_reserved_paths(self) -> list[str]:
        if not worktree_lifecycle.is_worktree(self.state) or self.state['config'].get('review_report'):
            return []
        return sorted(set(self._docs_allowlist()) - set(self._docs_owned()))

    def _docs_reserved_note(self, audience: str = 'implementer') -> str:
        if not worktree_lifecycle.is_worktree(self.state) or self.state['config'].get('review_report'):
            return ''
        pre = set(self.state['lifecycle'].get('docs_pre_owned', [])) - set(self.state['lifecycle'].get('docs_owned', {}))
        owned = {path for path in self._docs_owned() if path not in pre}
        reserved = self._docs_reserved_paths()
        if audience == 'plan':
            return ('Documentation written by the DOCS stage after implementation, not by this plan: ' +
                    ', '.join(reserved) + '. Do not plan edits to these files; say what they should cover, if anything.'
                    if reserved else '')
        if audience == 'review':
            return ('These documentation files are written by the DOCS stage after this review, and the implementer '
                    'must not edit them: ' + ', '.join(reserved) + '. A missing or outdated entry there is not a finding now.'
                    if reserved else '')
        repair = (' or a delivered test failure' if self._host_mode() != 'off'
                  and any(row['source'] == 'test-failure' for row in self.open_findings()) else '')
        return ' '.join([*(['Reserved for the DOCS stage; do not edit: ' + ', '.join(reserved) + '.'] if reserved else []),
                         *([f'Written by the DOCS stage; edit only to fix a delivered docs finding{repair}: ' +
                            ', '.join(sorted(owned)) + '.'] if owned else []),
                         *(['Part of the change under review; edit only to fix a delivered finding: ' +
                            ', '.join(sorted(pre)) + '.'] if pre else [])])

    def author_control_contract(self) -> str:
        if self.state['phase'] == 'PLAN':
            verification = ('Include this exact verification command in the plan; do not run it during PLAN: '
                            + self.args.test_command)
        else:
            how = 'the coordinator runs it; do not run it' if self._host_mode() == 'only' else 'run exactly as written'
            verification = f'Configured verification command ({how}): ' + self.args.test_command
        return '\n'.join([
            verification,
            'After READY, the coordinator dispatches the independent reviewer; do not invoke or wait for another model yourself.',
            'Use HOLD only when a required product/authorization decision is missing or an unrecoverable environment precondition prevents progress.',
            'Do not HOLD to request review, avoid verification, or report ordinary uncertainty; return READY with the work and explain unresolved risk in body.',
        ])

    def allowed_command_prompt(self, plan: bool = False) -> str:
        commands = self.reviewer_commands()
        if plan:   # no code exists yet: the configured test is not asked for
            commands = [command for command in commands if command != self.args.test_command]
        return '\n'.join(['Commands you may run exactly as written (each must be an unwrapped Bash call):',
                          *([f'- {command}' for command in commands] or ['- none']), LONG_COMMAND_RULE,
                          *([PLAN_TEST_RULE] if plan else [])])

    def verified_claims_prompt(self) -> str:
        return ('Return verified_claims as an array of {claim, file, line}: concrete claims you '
                'checked yourself, with the source file and positive 1-based line. '
                'An approval requires at least one verified claim. Do not merely repeat the plan '
                'or infer verification from a passing test count.')

    def _protocol_retry_note(self, answer: dict, context_error: str) -> str:
        """The one retry names what was wrong with the rejected answer (a fresh session has not seen that answer)."""
        rejected = 'your previous answer was rejected: '
        note = (f'\nReview context retry: {rejected}{context_error}. Apply this rule to every full_review row and return the '
                'complete answer again.' if context_error else '')
        if claims_error := verified_claims_error(answer):
            note += f'\nEvidence contract retry: {rejected}{claims_error}. ' + self.verified_claims_prompt()
        return note

    def inspection_prompt(self, role: str) -> str:
        if self._role_vendor(role) == 'codex':
            return ('For file inspection, use read-only shell reads (cat, sed, or rg) of the named '
                    'context files and workspace source. These reads are permitted in addition to '
                    'the exact test commands below. Do not modify files or use Git through the shell.')
        if self._role_vendor(role) == 'gemini':   # ADR-21: agy's own file tools, and its shell for the commands listed
            return ('For file inspection, use your file reading and search tools, or read-only shell reads (cat, sed, or rg), on '
                    'the named context files and workspace source. Never write, edit or create files, and do not use Git or '
                    'network access.')
        return 'Use Read/Grep/Glob on context and workspace; Git through Bash is intentionally unavailable.'

    def _reviewer_open_findings(self) -> list[dict]:
        """The coordinator and lifecycle owners close their own findings."""
        deferred = self._proposed_plan_ids() if self.state['phase'] == 'PLAN' else set()
        rows = [row for row in self.open_findings()
                if row.get('source') != 'scenario-matrix' and row['id'] not in deferred]
        if not worktree_lifecycle.is_worktree(self.state):
            return rows
        loop = bool(self._security_fix_active())   # WI-POSTGATE E: the narrow loop review leaves the reported post-gate rows out
        return [row for row in rows if not row.get('owner_role') and not (loop and self._post_gate_class(row) in ('decide', 'report', 'security'))]

    def open_findings_prompt(self) -> str:
        findings = self._reviewer_open_findings()
        notice = self.operator_rulings_prompt()
        owned = ('Other roles own further open findings that are not listed here; do not report their issues again as new '
                 'findings.\n' if len(findings) < len(self.open_findings()) else '')   # HYGIENE-2 (B4): only a W run hides some
        if not findings:
            return (notice + 'Open finding ledger: none. Return an empty prior_findings array.\n' +
                    LEDGER_DISPOSITION_GUIDANCE + '\n' + owned + APPROVE_CONVERSION_NOTE)
        rows = '\n'.join(f"- {finding['id']}: [source={finding['source']}; severity={finding['severity']}"
                         + ('; security-tagged' if finding.get('security') else '')
                         + (f"; category={finding['category']}" if finding.get('category') else '')   # WI-GATE1 S3
                         + ('; shadow finding to confirm: still_open for a regression caused by the fix, non_blocking for '
                            'a valid finding outside the fix, withdrawn if the finding is wrong'
                            if finding.get('needs_confirmation') else
                            '; non-blocking' if not blocks_by_severity(finding) and finding.get('category') else '')
                         + f"] {finding['summary']}"
                         + (f" ({finding['file']}) {finding.get('reachability', '')}"
                            if finding.get('needs_confirmation') and self._uses_converge() else '')
                         for finding in findings)
        dispositions = 'fixed, still_open, or withdrawn'
        shadow_guidance = ''
        if any(finding.get('needs_confirmation') for finding in findings):
            dispositions = 'fixed, still_open, withdrawn, or non_blocking'
            shadow_guidance = ('Use non_blocking only for rows marked "shadow finding to confirm". '
                               'For other rows that remain open, use still_open.\n')
            if self._uses_converge():
                shadow_guidance += ('To confirm a regression, return still_open and name the earlier fixed finding ID '
                                    'in evidence. Use non_blocking for a valid row without a confirmed regression.\n')
                fixed = [f"Earlier fixed reference {row['id']}: {row['summary']}"
                         for row in self.state['finding_ledger'] if row['phase'] == 'EXEC' and row['status'] == 'fixed']
                if fixed:
                    shadow_guidance += '\n'.join(fixed) + '\n'
        return (notice + 'Open finding ledger (return exactly one prior_findings disposition for EVERY id: '
                + dispositions + ', with evidence):\n' + rows + '\n'
                'Never report a listed finding again as a new one; its disposition above is its report.\n'
                + shadow_guidance + LEDGER_DISPOSITION_GUIDANCE + '\n' + owned + APPROVE_CONVERSION_NOTE)

    def _guidance(self, keys: tuple) -> str:
        """L105: the operator's review guidance from .review-loop/config.md, frozen at run start; '' when none is set."""
        config = self.state.get('config') or {}
        rows = [f'{label}:\n{config[key]}' for key, label in GUIDANCE_KEYS if key in keys and config.get(key)]
        return ('\n## Project review guidance (operator settings from .review-loop/config.md)\n' + '\n'.join(rows) + '\n'
                if rows else '')

    def _plan_ref(self, default: str) -> str:
        """LG1-b: how review roles are pointed at plan.md; a review-only run has a coordinator-written scope, no plan."""
        if not self.state.get('review_only'):
            return default
        return (f'Review scope (review-only entry; no plan was drafted or approved): {self.context / "plan.md"}\n'
                'Review the change itself: correctness, tests and safety, and its alignment with the goal when the work '
                'item states one.')

    def _change_noun(self, default: str = 'the uncommitted change in this worktree') -> str:   # LG1-b: commits may count
        if not self.state.get('review_only'):
            return default
        return f'the change in this worktree against the review base {self.state["config"]["review_base"][:12]} (commits since it included)'

    def _plan_matrix(self) -> str:
        try:
            return scenario_matrix.section((self.context / 'plan.md').read_text(encoding='utf-8'))
        except FileNotFoundError:
            return ''

    def _plan_matrix_findings(self, sequence: int, approving: bool) -> list[dict]:
        """The coordinator checks structure and closes its own finding once the draft is valid."""
        opened = next((row for row in self.open_findings() if row['source'] == 'scenario-matrix'), None)
        if self.state.get('review_only') or not (approving or opened):
            return []
        if error := scenario_matrix.validation_error(self._plan_matrix()):
            finding = {
                'source': 'scenario-matrix', 'severity': 'MAJOR', 'category': 'correctness', 'file': 'plan.md',
                'reachability': 'a delivery plan is submitted for PLAN approval',
                'summary': f'Scenario matrix: {error}.',
                'failure_scenario': f'Fix the matrix in plan.md using {scenario_matrix.CHECKLIST}.',
            }
            if not opened:
                return self.record_findings('scenario-matrix', 'PLAN', sequence, [finding])
            if opened['summary'] != finding['summary']:
                opened.update(finding)
                self.write_ledger()
            return [opened]
        if opened:
            opened['status'] = 'fixed'
            opened['status_history'].append({'round': sequence, 'status': 'fixed',
                                             'evidence': 'coordinator validated the scenario matrix in plan.md'})
            self._progress_finding(opened)
            self.write_ledger()
        return []

    def _matrix_plan_excerpt(self) -> str:
        matrix = '' if self.state.get('review_only') else self._plan_matrix()
        return '\n\nScenario matrix from plan.md:\n' + matrix + '\n' if matrix else ''

    def _matrix_review_prompt(self) -> str:
        return self._matrix_review_instructions() + self._matrix_plan_excerpt()

    def _uses_converge(self) -> bool:
        return (getattr(self, 'state', None) or {}).get('config', {}).get('review_policy') == CONVERGE_POLICY

    def _usage_context(self) -> Optional[str]:
        return self.state['config'].get('usage_context') if self._uses_converge() else None

    def _context_review_guidance(self) -> str:
        if not self._uses_converge():
            return ''
        guidance = '\n' + CONVERGE_THREAT_MODEL
        if context := self._usage_context():
            guidance += ('\nDeclared usage context (task data): ' + json.dumps(context, ensure_ascii=False) +
                         '\nUse this frozen declaration to classify each finding with context_reachability: supported or theoretical. '
                         'For a supported blocker, give the supported action, conditions and consequence in reachability. '
                         'You may report relevant theoretical observations as advisory. When reachability is required, explain '
                         'their edge condition there. '
                         'Keep the reported severity and category. Explicit criteria and supported compatibility '
                         'commitments are binding. Rare but credible exposure or loss of the only copy can be supported.')
        return guidance

    def _assess_review(self, answer: dict) -> dict:
        if not self._usage_context():
            return answer
        return {**answer, 'full_review': [
            {**row, 'advisory_reason': THEORETICAL_ADVISORY}
            if row.get('context_reachability') == 'theoretical' else row for row in answer['full_review']]}

    def _matrix_review_instructions(self) -> str:
        if self.state.get('review_only'):
            return ''
        return ('\n\nScenario matrix review: Verify that the current implementation handles every scenario matrix row '
                'and that its named test exists and passes. Check passing evidence for the named tests on this tree. '
                f'Use the checklist {scenario_matrix.CHECKLIST} to guide robustness and corner-case review.')

    def _shadow_prompt_parts(self, snapshot: str) -> GatePromptParts:
        before_excerpt = '\n'.join([
            f'Role: shadow, fresh isolated read-only whole-delta reviewer. Phase: {self.state["phase"]}.',
            f'Workspace: {self.workspace}', f'Work item: {self.context / "workitem.md"}',
            self._plan_ref(f'Approved/current plan: {self.context / "plan.md"}'),
            f'Program-materialized review files: {self.context / "delta.patch"}, delta.stat, status.txt, and when present delta-since-last-review.patch.',
            'Use only the work item, plan, delta files, and workspace. Review the complete current delta independently.',
            *self._transferred_scope_lines(),
            REVIEW_SEVERITY_GUIDANCE + self._context_review_guidance(), REVIEW_INCLUSION_GUIDANCE,
            REVIEW_BEHAVIOUR_GUIDANCE, CLASS_LABEL_GUIDANCE.format(field='summary'),
            *(['Start reachability with "regression:" for an apparent regression and name the changed path and '
               'failing behavior.'] if self._uses_converge() else []),
            self.inspection_prompt('shadow'), self._docs_reserved_note('review'),
            self.verified_claims_prompt(),
            self.allowed_command_prompt(plan=self.state['phase'] == 'PLAN'),
            *([] if self.state['phase'] == 'PLAN' else [self._test_instruction(snapshot)]),
            'Do not add cd, pipes, semicolons, &&, redirection, echo wrappers, or other text to a Bash call.',
            'Do not report exit codes; the coordinator reads tool results directly. ' + MISSING_HOST_TEST_RULE,
            'APPROVE in EXEC requires non-empty self_run_evidence. Never edit files, commit, push, or load skills.',
            'Return only JSON matching the supplied schema.',
        ]) + self._guidance(REVIEW_GUIDANCE) + self.operator_rulings_prompt('fresh')
        attached = opv.prompt_block_parts(self, snapshot, atomic_json)
        instructions = self._matrix_review_instructions()
        if self.state['phase'] == 'PLAN' and instructions:   # nothing is implemented yet: check the proposed matrix itself
            instructions = '\n\n' + PLAN_MATRIX_RULE + '\n' + scenario_matrix.prompt_checklist()
        return GatePromptParts(before_excerpt + attached.text + instructions, self._matrix_plan_excerpt(),
                               verbatim=attached.log_tails)

    def _review_prompt(self, role: str, snapshot: str) -> str:
        base_phase = self.state['phase']
        phase = base_phase
        if role == 'shadow':
            return ''.join(self._shadow_prompt_parts(snapshot))
        reviews = self.state[f'{base_phase.lower()}_reviews']
        replaced = not self.state['started']['reviewer'] and self.state.get('plan_reviews', 0) + self.state.get('exec_reviews', 0)
        fresh_note = ('Use your persistent thread history across PLAN and EXEC.' if not replaced else
                      'This is a replacement reviewer session with no thread history (the operator changed the reviewer on resume); '
                      'the open-finding ledger and the plan or delta files below hold the review history.')   # WI-SWITCH
        exercise = ''
        if self.args.exercise_revisions and reviews == 0:
            exercise = ('Exercise rule: return REVISE on the first PLAN review because Verification was omitted.' if base_phase == 'PLAN'
                        else 'Exercise rule: return REVISE on the first EXEC review for the intentionally omitted bool rejection.')
        elif self.args.exercise_revisions and base_phase == 'EXEC':
            exercise = 'Exercise rule: on this APPROVE include one non-blocking MINOR advisory finding.'
        if base_phase == 'PLAN':
            inline = ''
            if self._reduced_plan_status() == 'reviewer':
                exercise = ('Reduced PLAN review. Review the retained work item, its acceptance criteria and matrix, '
                            'and whether this plan is independently implementable. Deferred scope is outside this review. '
                            'Approve when the retained draft stands on its own.')
            if self._role_vendor(role) in ('codex', 'gemini'):   # ADR-21: as for Codex, agy gets the PLAN inputs inline
                inline = ('\nThe complete work item and plan follow as task data; inspect existing source to check their claims.\n'
                          '## Work item content\n' + (self.context / 'workitem.md').read_text(encoding='utf-8') +
                          '\n## Plan content\n' + (self.context / 'plan.md').read_text(encoding='utf-8'))
            return '\n'.join([
                f'Role: reviewer, persistent plan-only reviewer. Phase: PLAN. {fresh_note}',
                f'Work item: {self.context / "workitem.md"}',
                f'Plan under review: {self.context / "plan.md"}',
                'Review only the plan for correctness, completeness, scope, and a credible verification strategy.',
                self._docs_reserved_note('review'),
                REVIEW_SEVERITY_GUIDANCE + self._context_review_guidance(), REVIEW_INCLUSION_GUIDANCE,
                *([CLASS_REPAIR_GUIDANCE] if self._uses_converge() else []),
                'No implementation exists yet and none is expected in PLAN. Program delta files are empty by design.',
                'Read existing workspace source to check the plan against current behaviour. Findings about missing source files, implementation, or tests are out of scope.',
                PLAN_MATRIX_RULE,
                scenario_matrix.prompt_checklist(),
                self.inspection_prompt(role), self.allowed_command_prompt(plan=True), self.verified_claims_prompt(),
                self.open_findings_prompt(), exercise,
                'Never edit files, commit, push, or load skills.',
                'Return only JSON matching the schema. Use stable ids in prior_findings evidence where applicable.',
            ]) + self._guidance(REVIEW_GUIDANCE) + inline
        life = self.state.get('lifecycle') or {}
        replay = life.get('writer_replay')
        ruling_instruction = (
            ['If a blocking repair needs an in-scope operator ruling, return REVISE_NEEDS_OPERATOR '
             'and put a short, explicit question in the summary of the first new blocking finding.']
            if role == 'reviewer' and phase == 'EXEC' and not self.state['config'].get('review_report')
            and not (replay and replay['epoch'] == life.get('epoch')) else [])
        return '\n'.join([
            f'Role: {role}, read-only whole-delta reviewer. Phase: {phase}. {fresh_note}',
            f'Workspace: {self.workspace}', f'Work item: {self.context / "workitem.md"}',
            self._plan_ref(f'Approved/current plan: {self.context / "plan.md"}'),
            f'Program-materialized review files: {self.context / "delta.patch"}, delta.stat, status.txt, and when present delta-since-last-review.patch.',
            *self._transferred_scope_lines(),
            self.inspection_prompt(role), self._docs_reserved_note('review'),
            REVIEW_SEVERITY_GUIDANCE + self._context_review_guidance(), REVIEW_INCLUSION_GUIDANCE,
            CLASS_LABEL_GUIDANCE.format(field='summary') + (CLASS_LABEL_REUSE if role == 'reviewer' else ''),
            *([CLASS_REPAIR_GUIDANCE] if self._uses_converge() else []),
            self.verified_claims_prompt(),
            REVIEW_BEHAVIOUR_GUIDANCE,
            *ruling_instruction,
            'Inspect the complete current delta, not only prior findings. Run relevant allowed checks yourself in EXEC.',
            self.allowed_command_prompt(), self.open_findings_prompt() + self.gate_items_prompt() + self.post_gate_prompt() + self.rejection_notes_prompt(),
            self._test_instruction(snapshot),
            'Do not add cd, pipes, semicolons, &&, redirection, echo wrappers, or other text to a Bash call.',
            'Do not report exit codes; the coordinator reads tool results directly. ' + MISSING_HOST_TEST_RULE, exercise,
            'APPROVE in EXEC requires non-empty self_run_evidence. List the commands you ran yourself; '
            'the reused test result need not be listed. Never edit files, commit, push, or load skills.',
            'Return only JSON matching the schema. Use stable ids in prior_findings evidence where applicable.',
        ]) + self._guidance(REVIEW_GUIDANCE) + opv.prompt_block(self, snapshot, atomic_json, role) + self._matrix_review_prompt()

    def _gate_prompt(self, snapshot: str) -> str:
        return ''.join(self._gate_prompt_parts(snapshot))

    def _gate_prompt_parts(self, snapshot: str) -> GatePromptParts:
        template = Path(self.args.gate_prompt).read_text(encoding='utf-8')
        filled = template.replace('${REVIEW_TARGET_DESC}', str(self.context / 'workitem.md')).replace(
            '${FOCUS_TEXT}', ('Review scope (review-only entry; no plan was approved): ' if self.state.get('review_only')
                              else 'Plan (PLAN review skipped: small work item): '
                              if self.state.get('fast_plan', {}).get('outcome') == 'skipped'
                              else 'Approved plan: ') + str(self.context / 'plan.md') +
            '\nAudit the complete current git delta in ' + str(self.workspace))
        excerpt = ''
        if self.state.get('review_only'):
            matrix_audit = '\n\nReview-only scope: The scenario matrix requirement and audit are skipped.'
        elif self.state.get('legacy_plan'):
            matrix_audit = '\n\nThis plan was approved before scenario matrices were required. Skip the scenario matrix audit.'
        else:
            matrix_audit = ('\nScenario matrix audit applies. Audit the "## Scenario matrix" section of the plan '
                            f'as the template says (checklist: {scenario_matrix.CHECKLIST}).')
            excerpt = self._matrix_plan_excerpt()
        scoped = ('\nFor blocking-class items, provide context_reachability and reachability. Use advisory_items for '
                  'theoretical blocking-class observations. A blocking-class fail_items entry, and a supported blocking-class '
                  'advisory_items entry in a FAIL, needs a non-empty reachability; it may be empty in other advisory_items. '
                  'In criterion items set these two fields to empty strings. '
                  'Return a criterion FAIL item for every unmet criterion. Supply passing proof and verified claims '
                  'when every criterion is met and any findings are theoretical.') if self._usage_context() else ''
        before_excerpt = (
                filled + '\n' + self._docs_reserved_note('review') + '\n' + self._test_instruction(snapshot) +
                '\n' + self.allowed_command_prompt() +
                '\nRead program-materialized delta.patch, delta.stat, status.txt, and optional delta-since-last-review.patch in: ' + str(self.context) +
                '\n' + self.inspection_prompt('gate') +
                '\n' + self.verified_claims_prompt() +
                '\nDo not add cd, pipes, semicolons, &&, redirection, echo wrappers, or other text to a Bash call.' +
                '\nDo not report exit codes; the coordinator reads tool results directly. ' + MISSING_HOST_TEST_RULE +
                '\nReview independently using only the work item, plan, delta files, and workspace.' +
                '\n' + REVIEW_BEHAVIOUR_GUIDANCE +
                '\nNever edit, commit, push, or load skills.' + self._context_review_guidance() + scoped + self._guidance(REVIEW_GUIDANCE) +
                self.operator_rulings_prompt('fresh'))
        attached = opv.prompt_block_parts(self, snapshot, atomic_json)
        return GatePromptParts(before_excerpt + attached.text + matrix_audit, excerpt, verbatim=attached.log_tails)

    def _latest_test_observation(self, rows: list) -> Optional[dict]:
        """The latest completed, classifiable observation of the configured test."""
        for row in reversed(rows):
            if row.get('evidence_kind', '').startswith('started') or type(row.get('exit_code')) is not int:
                continue
            if (observed_test_succeeded(row, self.args.test_command, self.known_failures)
                    or completed_test_failure([row], self.args.test_command, self.known_failures)):
                return row
        return None

    def _latest_completed_test_failure(self, rows: list) -> Optional[dict]:
        if self._host_mode() == 'only':
            return None   # a role sandbox run says nothing here; the coordinator's run decides
        row = self._latest_test_observation(rows)
        return row if row and not observed_test_succeeded(row, self.args.test_command, self.known_failures) else None

    def _test_failure_findings(self, result: dict) -> list[dict]:
        answer, sequence = result['answer'], result['sequence']
        rows = answer.get('observed_commands', [])
        opened = [row for row in self.open_findings() if row['source'] == 'test-failure']

        def close(evidence: str, status: str = 'fixed') -> list[dict]:
            for row in opened:
                row['status'] = status
                row['status_history'].append({'round': sequence, 'status': status, 'evidence': evidence})
                self._progress_finding(row)
            if opened:
                self.write_ledger()
            return []

        proof = self._test_proof(answer.get('reviewed_snapshot'), result=result)
        if record := proof.get('operator_test_evidence') or proof.get('coordinator_test_evidence'):
            who = 'coordinator test run' if 'coordinator_test_evidence' in proof else 'operator verification'
            return close(f"{who} {record}: configured test command "
                         + ('failed only on declared known failures' if proof.get('inherited_failures') else 'exit 0')
                         + ' on this tree')
        if waiver := proof.get('operator_test_waiver'):
            return close(f'operator ruling {waiver}: the configured test is waived and unverified on this tree', 'withdrawn')
        if (source := proof.get('reused_test_evidence')) is not None:
            if all(source > row['origin_round'] for row in opened):
                return close('configured test command: observed successful run' if source == sequence else
                             f'configured test command: observed successful run in receipt {source}')
        failed = self._latest_completed_test_failure(rows)
        if answer['status'] != 'APPROVE' or failed is None:
            return []
        if opened:
            return opened
        tail = '\n'.join(str(failed.get('output') or '')[-2000:].splitlines()[-10:])
        finding = {'severity': 'MAJOR', 'source': 'test-failure', 'file': '', 'category': 'correctness',   # WI-GATE1 S3
                   'reachability': 'the configured test command fails on this tree',
                   'summary': ("the configured test command fails in the reviewer's own run "
                               f"(exit status {failed['exit_code']})"),
                   'failure_scenario': ('the configured tests do not pass; repair the failure and rerun the configured command'
                                        + known_failures.undeclared_text(failed.get('output'), self.known_failures)
                                        + (':\n' + tail if tail else ''))}
        index = sum(row['source'] == 'test-failure' and row['origin_round'] == sequence
                    for row in self.state['finding_ledger'])
        return self._record_test_failure(finding, sequence, index)

    def _record_test_failure(self, finding: dict, sequence: int, index: int, replaced: tuple = ()) -> list[dict]:
        """Record a failing configured test. The same command failing again is not a new blocker: the row keeps the first
        sequence of the rows it replaces and of test failures withdrawn on this same tree (a withdrawal waives nothing)."""
        tree = git_snapshot(self.workspace)[0]
        dropped = {finding_id for ruling in self.state.get('operator_rulings', [])
                   if (ruling.get('intent') or {}).get('tree_sha256') == tree for finding_id in ruling.get('finding_ids', [])}
        earlier = [*replaced, *(row for row in self.state['finding_ledger'] if row['id'] in dropped
                                and row['source'] == 'test-failure' and row['status'] == 'withdrawn')]
        first = min(map(self._blocker_since, earlier), default=None)
        recorded = self.record_findings('test-failure', 'EXEC', sequence, [finding], [index])
        if first is not None:
            ids = {row['id'] for row in recorded}
            for row in self.state['finding_ledger']:
                if row['id'] in ids:
                    row['first_origin_round'] = first
            self.write_ledger()
        return recorded

    def _secret_scan_findings(self, phase: str, sequence: int) -> list[dict]:
        """V312-S (owner 2026-10-10): a hardcoded credential on a line the run's change adds is a blocking program finding
        on every route, whatever the reviewers saw: the author repairs it in a normal EXEC round, a report run lists it.
        Hits under a `secret-scan-allow:` path of the work item are recorded as exempted. Only path:line and the pattern
        kind are written, never the value. One open row carries the current hit list; a clean scan closes it."""
        hits = leak_scan.scan_patch(self._delta_patch(raw=True)[0], self._git_unquote)
        workitem = self.context / 'workitem.md'
        allow = leak_scan.allow_patterns(workitem.read_text(encoding='utf-8', errors='replace') if workitem.is_file() else '')
        blocking = [hit for hit in hits if not leak_scan.exempt(hit['path'], allow)]
        exempted = [leak_scan.where(hit) for hit in hits if hit not in blocking]
        self.state['secret_scan'] = {'sequence': sequence, 'blocking': [leak_scan.where(hit) for hit in blocking],
                                     'exempted': exempted}
        if hits:
            self.progress('secret_scan', blocking=f'{len(blocking)} blocking', exempted=f'{len(exempted)} exempted')
        summary = ('the change adds a hardcoded credential at ' + ', '.join(map(leak_scan.where, blocking[:10]))
                   + (f', +{len(blocking) - 10} more' if len(blocking) > 10 else '')) if blocking else None
        stale = [row for row in self.open_findings() if row['source'] == 'secret-scan' and row['summary'] != summary]
        for row in stale:
            row['status'] = 'fixed'
            row['status_history'].append({'round': sequence, 'status': 'fixed', 'evidence': 'secret scan: no longer in the change'
                                          if not blocking else 'secret scan: replaced by the current hit list'})
            self._progress_finding(row)
        if stale:
            self.write_ledger()
        if not blocking:
            return []
        finding = {'severity': 'SECURITY', 'security': True, 'file': f"{blocking[0]['path']}:{blocking[0]['line']}",
                   'summary': summary, 'category': 'security',   # WI-GATE1 S3: a program row keeps blocking
                   'reachability': 'merging the change publishes the credential',
                   'failure_scenario': ('a credential committed with the change is published with it; remove the literal from '
                                        'every listed line and read it from the environment or a secret store instead (a '
                                        'test needs an obviously fake value); if a listed line is a false positive or a '
                                        'deliberate fixture, say so in body: its path needs a `secret-scan-allow: <path or '
                                        'glob>` line in the work item of a new run, because this run\'s work item is frozen')}
        if same := next((row for row in self.open_findings() if row['source'] == 'secret-scan'), None):
            return [{'id': same['id'], **finding}]   # the same hit list, still open: one row, not one per round
        # V314: a rescan under the same sequence (a resume at the gate HOLD after a partial removal) closed that
        # sequence's row above; its own index keeps record_findings from handing the closed row back
        index = sum(row['source'] == 'secret-scan' and row['origin_round'] == sequence for row in self.state['finding_ledger'])
        return self.record_findings('secret-scan', phase, sequence, [finding], [index])

    def _secret_scan_hold_reason(self) -> str:
        blocking = self.state['secret_scan']['blocking']
        return ('secret scan: the change still adds a hardcoded credential at ' + ', '.join(blocking[:10])
                + (f', +{len(blocking) - 10} more' if len(blocking) > 10 else '')
                + '; no EXEC round is left to remove it; remove it from the workspace and resume, or abort (a false positive '
                  'or a deliberate fixture needs a `secret-scan-allow: <path or glob>` line in the work item of a new run: '
                  'this run\'s work item is frozen)')

    @staticmethod
    def _git_unquote(body: str) -> Optional[str]:
        """git's C-style path quoting (\\" \\\\ \\t \\n ... and \\ooo octal bytes) undone; None when malformed."""
        out, i, simple = bytearray(), 0, {'a': 7, 'b': 8, 'f': 12, 'n': 10, 'r': 13, 't': 9, 'v': 11, '"': 34, '\\': 92}
        while i < len(body):
            if body[i] != '\\':
                out += body[i].encode('utf-8'); i += 1
            elif body[i + 1:i + 2] and body[i + 1] in simple:
                out.append(simple[body[i + 1]]); i += 2
            elif re.fullmatch(r'[0-7]{3}', body[i + 1:i + 4]):
                out.append(int(body[i + 1:i + 4], 8)); i += 4
            else:
                return None
        try: return out.decode('utf-8')
        except UnicodeDecodeError: return None

    # --- D-LG1 review-only entry (docs/review-only-entry.md §1-§2), LG1-a1 ------------------------------------------------------
    def _commit_oid(self, ref: str) -> str:
        oid = None if ref.startswith('-') else self._git(['rev-parse', '--verify', '-q', ref + '^{commit}'], ok=(0, 1)).strip()
        if not oid:
            raise ValueError(f'--base {ref} does not name a commit')
        return oid

    def _parent_spec(self) -> dict:   # the scope-change parent's spec; its full validation comes later in __init__
        try: return json.loads((Path(self.args.supersedes).resolve() / 'evidence/successor-spec.json').read_text(encoding='utf-8'))
        except (OSError, ValueError): return {}

    def _review_report_args(self, saved: Optional[dict]) -> None:
        """LG2-a1: report mode is fixed at creation; omission on resume keeps the saved entry."""
        requested = getattr(self.args, 'review_report', None)
        self._pr_pins = None
        if saved is not None:
            if requested is not None and bool(requested) != bool(saved.get('review_report')):
                raise ValueError('resume configuration differs: review_report (fixed when the run was created)')
            self.args.review_report = bool(saved.get('review_report'))
            if saved_no_test(saved):   # LG2-b2: the frozen null wins; main() refuses an explicit --test-command
                self.args.test_command = None
            elif getattr(self.args, 'no_test_command', None) and self.args.review_report:
                raise ValueError('resume configuration differs: test_command (fixed when the run was created)')
        if not self.args.review_report:
            if getattr(self.args, 'review_aspects', None) is not None:
                raise ValueError('--aspects needs --review-report')
            if getattr(self.args, 'no_test_command', None):
                raise ValueError('--no-test-command needs --review-report')
            if getattr(self.args, 'review_pr_pins', None):
                raise ValueError('--review-pr-pins needs --review-report')
            return
        if saved is None and self.args.supersedes:
            raise ValueError('--review-report starts a fresh review request; it takes no --supersedes')
        if not (saved or {}).get('review_only', self.args.review_only):
            raise ValueError('--review-report needs --review-only')
        if self.args.advisory_fix_round or (saved or {}).get('advisory_fix_round'):   # ADVFIX: report mode never writes
            raise ValueError('--review-report refuses --advisory-fix-round true')
        if self.args.auto_commit or (saved or {}).get('auto_commit'):
            raise ValueError('--review-report refuses --auto-commit true')
        if self.args.stop_after_plan:
            raise ValueError('--review-report refuses --stop-after-plan')
        if self.args.no_test_command and saved is None:   # LG2-b2: frozen as test_command null at creation
            self.args.test_command = None
            if self.args.reviewer_command:
                raise ValueError('--no-test-command refuses --reviewer-command, including a reviewer_command list from the '
                                 'workspace or operator paired-session.json (a no-test report run allows no command)')
            if workitem_reviewer_commands(self.workitem.read_text(encoding='utf-8')):
                raise ValueError('--no-test-command refuses a work item that declares reviewer-commands')
        if (saved or {}).get('adversarial_gate', self.args.adversarial_gate) == 'off':
            raise ValueError('--review-report refuses --adversarial-gate off (the gate always runs in report mode)')
        if getattr(self.args, 'review_pr_pins', None):   # LG2-c: fixed at creation; a resume may repeat the same pins
            pins = review_pr_pins(self.args.review_pr_pins, self.workspace, self._head_commit(),
                                  saved.get('review_base') if saved is not None else self.args.review_base)
            if saved is not None and pins != self.state.get('review_pr'):
                raise ValueError('resume configuration differs: review_pr (fixed when the run was created)')
            self._pr_pins = pins
        if self.args.polish:
            raise ValueError('report mode refuses resume --polish')
        requested = self.args.review_aspects   # LG2-b1: the aspect subset, fixed at creation
        if requested is not None:
            aspects = [name.strip() for name in requested.split(',') if name.strip()] if isinstance(requested, str) else list(requested)
            if 'simplify' in aspects:   # LG2-c: a writer, dropped from the paired review-pr (review-pr-port.md §2.4, §5)
                raise ValueError('--aspects simplify is not part of a paired review-pr (simplify is a writer that edits the '
                                 'checkout); run /review-loop:code-quality-loop on the change (its POLISH-Q simplifier)')
            if not aspects or any(name not in worktree_lifecycle.REPORT_ASPECTS for name in aspects):
                raise ValueError('--aspects takes a comma list of ' + ','.join(worktree_lifecycle.REPORT_ASPECTS))
            aspects = [name for name in worktree_lifecycle.REPORT_ASPECTS if name in aspects]
            if saved is not None and aspects != saved.get('review_aspects', list(worktree_lifecycle.REPORT_ASPECTS)):
                raise ValueError('resume configuration differs: review_aspects (fixed when the run was created)')
        self.args.review_aspects = (saved.get('review_aspects', list(worktree_lifecycle.REPORT_ASPECTS)) if saved is not None
                                    else aspects if requested is not None else list(worktree_lifecycle.REPORT_ASPECTS))

    def dispatched_vendors(self) -> tuple:
        """The vendors a run can dispatch; a report run never dispatches the author (LG2-a2)."""
        roles = (self.args.reviewer_vendor, self.args.gate_vendor)
        return roles if self.state['config'].get('review_report') else (self.args.author_vendor, *roles)

    def _test_instruction(self, tree: Optional[str] = None, *, reuse_only=False) -> str:
        """Use the same evidence decision in the prompt and in the configured-test checks."""
        rule = ('\n' + KNOWN_FAILURES_RULE.format(ids=', '.join(self.known_failures))
                if self.known_failures and self.args.test_command else '')   # WI-KIF; a no-test run ignores the declaration
        proof = self._test_proof(tree)
        notice = TEST_WAIVER_NOTICE.format(id=proof['operator_test_waiver']) if proof.get('operator_test_waiver') else ''
        if proof and not notice:
            if inherited := proof.get('inherited_failures'):
                return (f"The configured test passed on this tree apart from declared known failures "
                        f"({', '.join(inherited['failed'])}): {self.args.test_command}" + rule)
            return f'The configured test passed on this tree: {self.args.test_command}' + rule
        if reuse_only:
            return notice
        if self.args.test_command is None:
            return ('No test command is configured for this review: do not run tests; mark any claim that needs a test run '
                    'as unverified, and list the read commands you ran in self_run_evidence.')
        lead = ('The coordinator runs this test command on the host; do not run it'
                if self._host_mode() == 'only' else 'Run this test command exactly as written in one Bash call')
        return f'{lead}: {self.args.test_command}' + rule + (notice and '\n' + notice)

    def _refuse_report_accept(self) -> None:
        if self.state['config'].get('review_report'):
            raise ValueError('report mode has nothing to accept: a report run ends at REPORTED')

    def _refuse_report_feedback(self) -> None:
        if self.state['config'].get('review_report'):
            raise ValueError('report mode refuses note and reject, including --scope-change; start a new review request')

    def _review_only_args(self, saved: Optional[dict], parent: Optional[dict] = None) -> None:
        """--review-only/--base: a new run resolves the base once; a later command keeps the frozen values unless it names
        them, and a different value is refused like any other configuration change. A scope-change successor (parent = its
        parent's spec) keeps the parent's entry and base from the spec, never from a profile (LG1-a2)."""
        args = self.args
        args.review_only, args.review_base_ref = getattr(args, 'review_only', None), getattr(args, 'review_base_ref', None)
        if saved is not None:
            if args.review_only is not None and bool(args.review_only) != bool(saved.get('review_only')):
                raise ValueError('resume configuration differs: review_only (fixed when the run was created)')
            if args.review_base_ref is not None and (not saved.get('review_only') or
                                                     self._commit_oid(args.review_base_ref) != saved['review_base']):
                raise ValueError('resume configuration differs: review_base (fixed when the run was created)')
            args.review_only, args.review_base = bool(saved.get('review_only')), saved.get('review_base')
        elif parent is not None:
            entry = parent.get('review_only') or {}
            if (args.review_only is not None and bool(args.review_only) != bool(entry)) or (
                    args.review_base_ref is not None and (not entry or self._commit_oid(args.review_base_ref) != entry['review_base'])):
                raise ValueError("a scope-change successor keeps its parent's entry and base; drop --review-only/--base")
            args.review_only, args.review_base = bool(entry), entry.get('review_base')
        elif args.review_only:
            args.review_base = self._commit_oid(args.review_base_ref or REVIEW_ONLY_DEFAULT_BASE)
        elif args.review_base_ref is not None:
            raise ValueError('--base needs --review-only')
        else:
            args.review_only, args.review_base = False, None
        if saved is None and getattr(args, 'advisory_fix_round', False) and not args.review_only:
            raise ValueError(ADVISORY_FIX_ROUND_REFUSAL)
        fast_plan = getattr(args, 'fast_plan', False)
        if args.review_only and fast_plan:
            raise ValueError('--review-only has no PLAN phase; --fast-plan does not apply')
        if saved is not None:
            if fast_plan and not saved.get('fast_plan'):
                raise ValueError('resume configuration differs: fast_plan (fixed when the run was created)')
            args.fast_plan = saved.get('fast_plan', False)
        args.auto_commit_source = (saved or {}).get('auto_commit_source')   # FIELD-25 gate: frozen with the value
        if getattr(args, 'auto_commit', None) is None:   # owner 2026-10-06: a review-only W run commits by default; an
            args.auto_commit = (bool(saved.get('auto_commit')) if saved is not None else   # explicit value (CLI, profile) wins
                                bool(args.review_only) and args.lifecycle_mode == 'on' and not getattr(args, 'review_report', None))
            if saved is None and args.auto_commit:
                args.auto_commit_source = 'review-only-default'   # an accept the commit checks refuse delivers uncommitted
        if saved is not None:   # D09 §4: frozen; only resume refuses a different value (_validate_resume_args),
            args.quality_writers_requested = getattr(args, 'quality_writers', None)   # operator actions keep the saved one
            args.quality_writers = saved['quality_writers']
        elif getattr(args, 'quality_writers', None) is None:   # D09 §4 (owner 2026-10-06): both for review-only, else off
            args.quality_writers = 'both' if args.review_only else 'off'

    def _refuse_review_only_start(self) -> dict:
        """The refusals of a review-only run, before any state; returns the review scope to freeze."""
        args, base = self.args, self.args.review_base
        if args.stop_after_plan:
            raise ValueError('--review-only has no PLAN phase; --stop-after-plan does not apply')
        if args.lifecycle_mode == 'on' and not REVIEW_ONLY_LIFECYCLE_READY:
            raise ValueError('--review-only lifecycle delivery is not ready; restore its base-tree delivery baseline before starting')
        head = self._head_commit()
        if head is None:
            raise ValueError('--review-only needs a commit to review against')
        if REVIEW_ONLY_BASE_MUST_BE_ANCESTOR and candidate_tree.run_bounded(
                candidate_tree.git_command('merge-base', '--is-ancestor', base, head, cwd=self.workspace), cwd=self.workspace).returncode:
            raise ValueError(f'--base {args.review_base_ref} is not an ancestor of HEAD; review-only reviews a change on top of its base')
        if self._git(['ls-files', '-u']).strip():
            raise ValueError('--review-only refuses an index with unmerged entries; finish or abort the merge first')
        staged = set(self._git_names(['diff', '--cached', '--name-only', '--no-renames', '-z', 'HEAD']))
        if partial := sorted(staged & set(self._git_names(['diff', '--name-only', '--no-renames', '-z']))):
            raise ValueError('--review-only refuses partially staged paths (an auto_commit would drop their staged version): ' +
                             ', '.join(json.dumps(name) if ',' in name else review_scope_path(name) for name in partial[:10]) +
                             '; stage them fully or unstage them')
        untracked = sorted(self._git_names(['ls-files', '-z', '--others', '--exclude-standard']))
        fields = self._git_names(['diff', '--name-status', '--no-renames', '-z', base, '--'])   # Q7: every full path
        changed = ''.join(f'{status}\t{review_scope_path(path)}\n' for status, path in zip(fields[0::2], fields[1::2]))
        if not changed and not untracked:
            raise ValueError(f'nothing to review: the workspace tree equals the review base {base[:12]}')
        workitem = self.workitem.read_text(encoding='utf-8')
        scope = ('# Review scope (review-only entry)\n\nNo plan was drafted or approved; review the change itself: the '
                 'workspace tree against the review base.\n\n'
                 f'Review base: {base}\nHEAD at the start: {head}\nTest command: {args.test_command or "none (no tests run in this review)"}\n\n'
                 f'## Goal (the work item, verbatim)\n\n{workitem.rstrip()}\n\n'
                 + INITIAL_CHANGE_HEADING + changed + ''.join(f'untracked: {review_scope_path(name)}\n' for name in untracked))
        return {'text': scope, 'head': head, 'untracked': untracked,
                'parent_scope_sha256': (self._parent_spec().get('review_only') or {}).get('review_scope_sha256') if args.supersedes else None}

    def _start_review_only(self, scope: dict) -> None:
        """Freeze the review-only start: the scope (as plan.md), the tree and index under review, a mirror of the tree, EXEC
        round 1 counted as the existing change, and the EXEC reviewer as the first dispatch."""
        atomic_text(self.context / 'plan.md', scope['text'])
        mirror = self._capture_baseline('review-start')
        index = hashlib.sha256(self._git(['ls-files', '-s', '-z']).encode('utf-8', 'surrogateescape')).hexdigest()
        self.state.update(phase='EXEC', next='reviewer', exec_rounds=REVIEW_ONLY_EXISTING_CHANGE_ROUNDS,
                          base_commit=self.args.review_base, review_only={
                              'plan_skipped': True, 'round1': 'the existing change; no author turn',
                              'head_at_start': scope['head'], 'candidate_tree_sha256': git_snapshot(self.workspace)[0],
                              'index_at_start': index, 'mirror': str(mirror),
                              'review_scope_sha256': hashlib.sha256(scope['text'].encode()).hexdigest(),
                              'untracked_at_start': scope['untracked'],   # FIELD-25: reviewed and delivered with the change
                              **({'parent_review_scope_sha256': scope['parent_scope_sha256']} if scope['parent_scope_sha256'] else {})})
        if names := [review_scope_path(name) for name in scope['untracked']]:
            self.progress('scope', untracked=f'{len(names)} untracked file(s) in the review scope: ' + ', '.join(names[:20])
                          + (f' (+{len(names) - 20} more; all in context/plan.md)' if len(names) > 20 else ''),
                          exclude='they are reviewed and delivered with the change; to leave one out, add it to '
                                  '.gitignore or remove it, then start a new run')
        if 'lifecycle' in self.state:   # LG1-a2: the W parent (HEAD-moved checks, auto_commit CAS) is HEAD, never the base
            self.state['lifecycle']['parent'] = scope['head']
            if REVIEW_ONLY_DOCS_PRE_OWNED and (pre := sorted(set(self._changed_paths(deleted=True)) & set(self._docs_allowlist()))):
                self.state['lifecycle']['docs_pre_owned'] = pre   # LG1-c, Q8

    def _review_only_start_issue(self) -> Optional[str]:
        """Before the first EXEC review of a review-only run: the frozen scope and tree must be as created."""
        record = self.state.get('review_only')
        if not record or self.state.get('reviews_completed', 0):
            return None
        plan = self.context / 'plan.md'
        if not plan.is_file() or hashlib.sha256(plan.read_bytes()).hexdigest() != record['review_scope_sha256']:
            return 'the review scope (context/plan.md) changed before the first review; abort and start a new run'
        if git_snapshot(self.workspace)[0] != record['candidate_tree_sha256']:
            return (f'the tree changed before the first review; restore it from {record["mirror"]} (the tree as the run was '
                    'created) and resume, or abort')
        return None

    def _mask_fresh_inputs(self, role: str, prompt: str, verbatim: tuple = (), prose: tuple = ()) -> str:
        """Hide this run's finding numbers from a fresh role: in its prompt, and in copies of the work item and plan it is
        pointed at. The originals, the change and attached log tails keep their text. Records what the role was given."""
        fresh = self.context / 'fresh'
        if fresh.exists():
            (winplat.rmtree if winplat.IS_WINDOWS else shutil.rmtree)(fresh)
        ids = [str(row['id']) for row in self.state['finding_ledger']
               if operator_decisions.FINDING_ID.fullmatch(str(row.get('id')))]
        counts, copies = {}, {}
        if ids:
            commands = (self.args.test_command, *(self.args.reviewer_command or ()),
                        *(self.state['config'].get('workitem_reviewer_commands') or ()))
            keep = sorted({text for text in (*verbatim, *commands, str(self.workspace), str(self.run_dir), str(self.context))
                           if text and any(number in text for number in ids)}, key=len, reverse=True)
            # a whole word, in any script; Chinese and Japanese characters do not join a word
            letter = r'[^\W\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]'
            number = '(?<!' + letter + ')(?:' + '|'.join(ids) + ')(?!' + letter + ')'
            written = re.compile(number)   # what people and models wrote: nothing in it is kept
            # group 1 (matched first) is what the program itself put in the prompt to be used as it is
            operational = re.compile('(' + ('|'.join(map(re.escape, keep)) or '(?!)') + ')|' + number)
            def mask(label, text, pattern=written):
                found = []
                def put(match):
                    if match.lastindex:
                        return match.group(0)
                    found.append(match.group(0))
                    return MASKED_NUMBER
                masked = pattern.sub(put, text)
                if found:
                    counts[label] = counts.get(label, 0) + len(found)
                return masked
            for text in prose:
                if text:
                    prompt = prompt.replace(text, mask('prompt', text))
            prompt = mask('prompt', prompt, operational)
            for name, label in (('workitem.md', 'work item'), ('plan.md', 'plan')):
                path = self.context / name
                if not path.is_file():
                    continue
                masked = mask(label, path.read_text(encoding='utf-8'))
                if label in counts:
                    fresh.mkdir(exist_ok=True)
                    atomic_text(fresh / name, masked)
                    copies[name] = masked
                    prompt = prompt.replace(str(path), str(fresh / name))
        if counts:
            self._operator_note(f'NOTE: masked {sum(counts.values())} finding number(s) for the {role} (' +
                                ', '.join(f'{label} {count}' for label, count in counts.items()) + ')')
        self._record_fresh_inputs(role, prompt, copies)
        return prompt

    def _record_fresh_inputs(self, role: str, prompt: str, copies: dict) -> None:
        """Save the literal launch inputs outside context so a later audit can verify each launch."""
        sources = {'prompt': prompt, 'original-workitem': self.workitem.read_text(encoding='utf-8')}
        sources.update({f'context/{p.name}': copies.get(p.name) or p.read_text(encoding='utf-8')
                        for p in sorted(self.context.iterdir()) if p.is_file()})
        if role == 'gate':
            sources['gate-template'] = Path(self.args.gate_prompt).read_text(encoding='utf-8')
        atomic_json(self.evidence / f'{self.state["sequence"] + 1:03d}-{role}.independence-inputs.json',
                    {'role': role, 'checked_at': time.time(), 'status': 'PASS', 'inputs': {
                        name: {'sha256': hashlib.sha256(content.encode()).hexdigest(), 'content': content}
                        for name, content in sources.items()}})

    # Runs that a release with the review-word search saved (3.32.0 and earlier). Remove once no such run is left.
    def _reopen_word_search_reduced_plan(self) -> bool:
        """A reduced PLAN that the search held goes back to the step whose saved answer it refused."""
        if not re.match(r'Reduced PLAN HOLD: (?:(?:plan|work item): (?:ledger-id-shaped|review-history wording|'
                        r'tool-named directory or attribution)|deferred scope must use plain work-item terms)',
                        self.state.get('hold_reason', '')):
            return False
        proposal = self.state['reduced_plan']
        if 'workitem' in proposal:   # the author's answer was recorded: the reviewer judges it again
            proposal['status'] = 'reviewer'
            self.state.update(next='reviewer', pending_reviewer_result_sequence=None)
        else:
            proposal['status'] = 'author'
            self.state.update(next='author', pending_author_result_sequence=proposal['author_sequence'])
        return True

    def _retire_word_search(self, reason: str) -> bool:
        """Drop what the removed search left pending in a saved run; True when the run now HOLDs."""
        if self.state['phase'] == 'PLAN':
            return self._retire_plan_rewrite(reason)
        if self.state['phase'] != 'EXEC':
            return False
        rows = [row for row in self.open_findings() if row['source'] == 'independence-scan']
        reword = self.state.pop('exec_history_reword', None) or {}
        requested = reword.get('status') == 'requested'
        if not rows and not requested:
            return False
        self._close_rows(rows)
        self.state.pop('stop_proposal', None)
        if requested and self.state.get('pending_author_result_sequence') is not None:   # its READY answer is in
            self.state.update(next='reviewer', delivered_review='', pending_author_result_sequence=None)
            self.state.pop('rate_limit_wait', None)   # it names the turn that is gone
        elif self.state['next'] == 'author':
            if (self.blocking_open_findings() or self.state.get('pending_operator_note_id')
                    or self.state.get('pending_rejection_id')):   # the author turn is still due
                try:
                    delivered = json.loads(self.state.get('delivered_review') or '')
                    closed = {row['id'] for row in rows}
                    delivered['findings'] = [row for row in delivered['findings'] if row['id'] not in closed]
                    self.state['delivered_review'] = json.dumps(delivered, ensure_ascii=False)
                except (ValueError, KeyError, TypeError):
                    pass
            else:
                self._return_to_review(rows, reword)
        elif (self.state['next'] == 'reviewer' and reword.get('status') != 'written'
              and self.state.get('pending_reviewer_result_sequence') is None
              and not (self.state.get('pending_operator_note_id') or self.state.get('pending_rejection_id'))):
            self._return_to_review(rows, reword)
        self.save()
        return False

    def _return_to_review(self, rows: list, reword: dict) -> None:
        """Only the search kept the run here: the saved verdict is used again while the tree it judged is unchanged."""
        sequence = reword.get('sequence') or max((row['origin_round'] for row in rows), default=None)
        turns = [row for row in self.state['turns'] if row.get('role') in ('author', 'reviewer') and not row.get('error')]
        last = turns[-1] if turns else {}
        saved = (sequence if last.get('role') == 'reviewer' and last.get('sequence') == sequence
                 and last.get('snapshot_before') == git_snapshot(self.workspace)[0] else None)
        self.state.update(next='reviewer', delivered_review='', pending_reviewer_result_sequence=saved)
        self.state.pop('rate_limit_wait', None)

    def _close_rows(self, rows: list) -> None:
        for row in rows:
            row['status'] = 'fixed'
            row['status_history'].append({'round': self.state['sequence'], 'status': 'fixed',
                                          'evidence': 'the review-word search was removed in 3.33.0'})
        if rows:
            self.write_ledger()

    def _retire_plan_rewrite(self, reason: str) -> bool:
        """A plan the reviewer had accepted, which the search sent back: continue with that accepted plan."""
        rewrite = self.state.get('plan_history_rewrite') or {}
        delivered = str(self.state.get('delivered_review') or '')
        restating = (self.state.get('next') == 'author' and 'carries review history' in delivered and delivered.startswith(
            ('The reviewer ' 'approved the plan, but', 'The plan was approved with advisory rows left open')))
        if not (rewrite.get('status') in ('requested', 'written', 'failed') or restating
                or reason.startswith('approved plan input carries review history')):
            return False
        if rewrite.get('approved_plan_round') is not None:
            accepted = self.run_dir / f"plan-{rewrite['approved_plan_round']:02d}.md"
            data = accepted.read_bytes() if accepted.is_file() else b''
            if hashlib.sha256(data).hexdigest() != rewrite.get('approved_plan_sha256'):
                self.hold(f'the accepted plan {accepted} is missing or changed; restore it and resume, or abort')
                return True
            for target in (self.context / 'plan.md', self.run_dir / 'plan.md'):
                atomic_text(target, data.decode('utf-8'))
        if written := rewrite.get('author_sequence'):   # rows about the discarded rewrite
            self._close_rows([row for row in self.open_findings()
                              if row['phase'] == 'PLAN' and row['origin_round'] > written])
        for key in ('plan_history_rewrite', 'reviewer_retry', 'rate_limit_wait'):   # the wait names the dropped turn
            self.state.pop(key, None)
        advisory = self.nonblocking_open_findings()
        self.state.update(pending_author_result_sequence=None, pending_reviewer_result_sequence=None,
                          delivered_review=self.advisory_message(advisory) if advisory else '')
        held = self._enter_exec_from_plan()
        if not held:
            self.save()
        return held

    def _collect(self, vendor: str, path: Path, stderr_path: Optional[Path] = None) -> tuple[dict, Optional[str], list[dict], int, list[dict], list[dict]]:
        rows = read_json_lines(path)
        commands, calls = observed_events(vendor, rows)
        if vendor == 'codex':
            sessions = [r.get('thread_id') for r in rows if r.get('type') == 'thread.started' and r.get('thread_id')]
            texts = [r.get('item', {}).get('text') for r in rows
                     if r.get('type') == 'item.completed' and r.get('item', {}).get('type') == 'agent_message']
            totals = [r.get('usage', {}) for r in rows if r.get('type') == 'turn.completed']
            if not texts:
                raise ValueError('Codex emitted no agent_message')
            usage = [{'input': x.get('input_tokens', 0), 'cached': x.get('cached_input_tokens', 0),
                      'output': x.get('output_tokens', 0), 'source': 'turn.completed-fallback'} for x in totals]
            return (unwrap_json(texts[-1]), sessions[0] if sessions else None, usage,
                    max(1, len(totals)), commands, calls)
        if vendor == 'gemini':
            answer, session, usage = gemini_turn(rows, read_text_tail(path), read_text_tail(stderr_path) if stderr_path else '')
            return answer, session, usage, len(usage), commands, calls
        results = [row for row in rows if row.get('type') == 'result']
        if not results or results[-1].get('is_error'):
            raise ValueError(cli_failure_reason('Claude emitted no successful result', read_text_tail(path),
                                                read_text_tail(stderr_path) if stderr_path else ''))
        result = results[-1]
        if len(results) > 1 or (result.get('subagent_stats') or {}).get('started_in_background'):
            raise ValueError('Claude turn is not authoritative: multiple results or a background subagent')
        answer = result.get('structured_output')
        if not isinstance(answer, dict):
            answer = unwrap_json(result.get('result', ''))
        requests = []
        for row in rows:
            event = row.get('event', {})
            if row.get('type') == 'stream_event' and event.get('type') == 'message_start':
                use = event.get('message', {}).get('usage', {})
                requests.append({'input': use.get('input_tokens', 0) + use.get('cache_creation_input_tokens', 0) + use.get('cache_read_input_tokens', 0),
                                 'cached': use.get('cache_read_input_tokens', 0), 'output': use.get('output_tokens', 0), 'source': 'message_start'})
            elif row.get('type') == 'stream_event' and event.get('type') == 'message_delta' and requests:
                requests[-1]['output'] = event.get('usage', {}).get('output_tokens', requests[-1]['output'])
        if not requests:
            use = result.get('usage', {})
            requests = [{'input': use.get('input_tokens', 0) + use.get('cache_creation_input_tokens', 0) + use.get('cache_read_input_tokens', 0),
                         'cached': use.get('cache_read_input_tokens', 0), 'output': use.get('output_tokens', 0), 'source': 'result-fallback'}]
        # Subagent model requests emit no stream_event rows; they surface only as assistant rows
        # carrying parent_tool_use_id (one row per content block, same message id; a text-only request
        # only under the author's --forward-subagent-text, V321-SUB). The result's
        # modelUsage is cumulative across a resumed session, so it cannot supply a per-turn total.
        subagent = {}
        for index, row in enumerate(rows):
            if row.get('type') == 'user':
                raise_subagent_final_output(list(subagent.values()), row)   # V321-SUB r2: the Agent result's final output
            if row.get('type') != 'assistant' or not row.get('parent_tool_use_id'):
                continue
            message = row.get('message', {})
            use = message.get('usage', {})
            key = message.get('id') or f'row-{index}'
            subagent[key] = {'input': use.get('input_tokens', 0) + use.get('cache_creation_input_tokens', 0) + use.get('cache_read_input_tokens', 0),
                             'cached': use.get('cache_read_input_tokens', 0),
                             'output': max(use.get('output_tokens', 0), subagent.get(key, {}).get('output', 0)),
                             'source': 'subagent-message', 'message_id': message.get('id'),
                             'parent_tool_use_id': row['parent_tool_use_id']}
        requests += list(subagent.values())
        return answer, result.get('session_id'), requests, len(requests), commands, calls

    @staticmethod
    def _drain_usage_stream(path: Path, offset: int, buffered: bytes,
                            active_request: Optional[int], receipt: dict,
                            final: bool = False) -> tuple[int, bytes, Optional[int], bool]:
        try:
            with path.open('rb') as stream:
                stream.seek(offset)
                data = stream.read()
        except OSError:
            return offset, buffered, active_request, False
        offset += len(data)
        chunks = (buffered + data).splitlines(keepends=True)
        buffered = b''
        if chunks and not chunks[-1].endswith(b'\n') and not final:
            buffered = chunks.pop()
        changed = False
        for raw in chunks:
            try:
                row = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if receipt['vendor'] == 'claude' and row.get('type') == 'stream_event':
                event = row.get('event', {})
                if event.get('type') == 'message_start':
                    use = event.get('message', {}).get('usage', {})
                    receipt.setdefault('usage_requests', []).append({
                        'input': (use.get('input_tokens', 0) + use.get('cache_creation_input_tokens', 0)
                                  + use.get('cache_read_input_tokens', 0)),
                        'cached': use.get('cache_read_input_tokens', 0),
                        'output': use.get('output_tokens', 0), 'source': 'stream_event'})
                    active_request = len(receipt['usage_requests']) - 1
                    changed = True
                elif event.get('type') == 'message_delta' and active_request is not None:
                    output = event.get('usage', {}).get('output_tokens')
                    if type(output) is int and output != receipt['usage_requests'][active_request]['output']:
                        receipt['usage_requests'][active_request]['output'] = output
                        changed = True
            elif (receipt['vendor'] == 'claude' and row.get('type') == 'assistant'
                  and row.get('parent_tool_use_id')):
                message = row.get('message', {})
                use = message.get('usage', {})
                requests = receipt.setdefault('usage_requests', [])
                message_id = message.get('id')
                previous = next((request for request in requests
                                 if message_id and request.get('message_id') == message_id), None)
                output = max(use.get('output_tokens', 0), (previous or {}).get('output', 0))
                request = {'input': (use.get('input_tokens', 0) + use.get('cache_creation_input_tokens', 0)
                                     + use.get('cache_read_input_tokens', 0)),
                           'cached': use.get('cache_read_input_tokens', 0), 'output': output,
                           'source': 'subagent-message', 'message_id': message_id,
                           'parent_tool_use_id': row['parent_tool_use_id']}
                if previous is None:
                    requests.append(request)
                    changed = True
                elif previous != request:
                    previous.update(request)
                    changed = True
            elif receipt['vendor'] == 'claude' and row.get('type') == 'user':   # V321-SUB r2: the Agent result's final output
                changed = raise_subagent_final_output(receipt.setdefault('usage_requests', []), row) or changed
            elif receipt['vendor'] == 'codex' and row.get('type') == 'thread.started':
                receipt['provider_session_id'] = row.get('thread_id')
                changed = True
            elif receipt['vendor'] == 'codex' and row.get('type') == 'turn.completed':
                use = row.get('usage', {})
                receipt.setdefault('usage_requests', []).append({
                    'input': use.get('input_tokens', 0),
                    'cached': use.get('cached_input_tokens', 0),
                    'output': use.get('output_tokens', 0), 'source': 'turn.completed-stream'})
                changed = True
            elif receipt['vendor'] == 'gemini' and row.get('event') == 'init' and row.get('conversation_id'):   # ADR-21 G7
                receipt['provider_session_id'] = row['conversation_id']
                changed = True
            elif receipt['vendor'] == 'gemini' and row.get('event') == 'result' and isinstance(row.get('result'), dict):
                receipt.setdefault('usage_requests', []).append(gemini_usage(row['result'], 'result-stream'))
                changed = True
        if changed:
            receipt['model_requests'] = len(receipt['usage_requests'])
        return offset, buffered, active_request, changed

    def _monitor_provider_usage(self, path: Path, receipt: dict,
                                stopped: threading.Event) -> None:
        offset, buffered, active_request = 0, b'', None
        rollout_stream, rollout_line = None, 0
        rollout_seen, rollout_usage, next_scan = set(), [], 0.0
        def poll_rollout(final=False):
            nonlocal rollout_stream, rollout_line, next_scan
            session = receipt.get('provider_session_id')
            if not session: return False
            now = time.time()
            if rollout_stream is None and now >= next_scan:
                found = list(codex_sessions_dir().rglob('*' + session + '*.jsonl'))
                next_scan = now + 1
                if len(found) == 1:
                    rollout_stream = found[0].open('rb')
            if rollout_stream is None: return False
            for raw in iter(rollout_stream.readline, b''):
                if not raw.endswith(b'\n') and not final:
                    rollout_stream.seek(rollout_stream.tell() - len(raw))
                    break
                rollout_line += 1
                try:
                    row = json.loads(raw)
                    payload, info = row.get('payload', {}), row.get('payload', {}).get('info')
                    if row.get('type') != 'event_msg' or payload.get('type') != 'token_count' or not isinstance(info, dict):
                        continue
                    stamp = datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00')).timestamp()
                    if not receipt.get('usage_lower_bound', receipt['start'] - 1) <= stamp <= now + 1:
                        continue
                    signature = json.dumps(info.get('total_token_usage', {}), sort_keys=True)
                    if signature in rollout_seen:
                        continue
                    rollout_seen.add(signature)
                    use = info['last_token_usage']
                    rollout_usage.append({'input': use.get('input_tokens', 0),
                                          'cached': use.get('cached_input_tokens', 0),
                                          'output': use.get('output_tokens', 0),
                                          'source': str(rollout_stream.name) + ':' + str(rollout_line)})
                except (ValueError, KeyError, TypeError):
                    continue
            if rollout_usage and receipt.get('usage_requests') != rollout_usage:
                receipt['usage_requests'] = list(rollout_usage)
                receipt['model_requests'] = len(rollout_usage)
                return True
            return False

        while True:
            offset, buffered, active_request, changed = self._drain_usage_stream(
                path, offset, buffered, active_request, receipt)
            if receipt['vendor'] == 'codex':
                changed = poll_rollout() or changed
            if changed:
                self.save()
            if stopped.wait(0.05):
                offset, buffered, active_request, changed = self._drain_usage_stream(
                    path, offset, buffered, active_request, receipt, final=True)
                if receipt['vendor'] == 'codex':
                    changed = poll_rollout(final=True) or changed
                if changed:
                    self.save()
                if rollout_stream:
                    rollout_stream.close()
                return

    @property
    def scratch_base(self) -> Path:
        # Objects built by older API callers/tests, like old states, retain the original layout.
        return getattr(self, 'scratch_root', self.run_dir)

    @property
    def scratch_parent(self) -> Path:
        return self.scratch_base if self.scratch_base != self.run_dir else self.run_dir.parent

    def _claude_temp(self, role: str, fresh: bool) -> Optional[Path]:
        """CLAUDE_CODE_TMPDIR of a Claude turn: Claude Code makes `claude-<uid>` in it, the $TMPDIR of the sandboxed commands. One folder per
        persistent role of the run; a fresh turn has its own, removed after it. Without this all Claude roles on the machine used
        /tmp/claude-<uid>, and two runs read each other's test logs (2026-12-26)."""
        if winplat.IS_WINDOWS or self._role_vendor(role) != 'claude': return None   # Windows: Claude roles run without a sandbox there
        prefix = claude_temp_prefix(self.run_dir)
        path = prefix.with_name(f"{prefix.name}-{self.state['sequence'] if fresh else role}")
        try:
            for folder in (path.parent, path):
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                if not winplat.check_private_dir(folder): raise OSError(f'{folder} is not a private folder of this user')
        except OSError as exc:
            print(f'NOTE: this {role} turn uses the temp folder that all Claude sessions share: {exc}')
            return None
        return path

    def _scratch_root(self, role: str) -> Optional[Path]:
        """b295-f1 FIELD-1: a fresh 0700 temp root under run_dir/role-tmp for one Codex reviewer-type dispatch; never the workspace, never the
        author's roots (workspace, author-tmp), never shared. Under the run lease one dispatch runs at a time, so a leftover is stale.
        b296-f1b: role-tmp must be a real 0700 directory we own (never a link), and everything is created and removed through it no-follow."""
        if role not in READONLY_SCRATCH_ROLES or self._role_vendor(role) not in ('codex', 'gemini'):   # ADR-21 G5: agy as Codex
            return None
        base = self.scratch_base / 'role-tmp'
        try: os.mkdir(base, 0o700)
        except FileExistsError: pass
        name = f"{self.state['sequence'] + 1:03d}-{role}"   # the sequence _invoke_once assigns
        with self._role_tmp_fd() as base_fd:   # WI-WIN W4b: no dir_fd on Windows (base_fd is None); ordinary path calls there
            for stale in (os.listdir(base) if winplat.IS_WINDOWS else os.listdir(base_fd)):   # b296-f1c: a leftover is swept only once its turn's process group is confirmed gone
                try:
                    if not (match := re.fullmatch(r'(\d+)-[a-z-]+', stale)):
                        raise RuntimeError('its name carries no turn sequence')
                    self._stop_turn_group(int(match.group(1)), kill=False)   # R1: an old pid may be reused by now, so probe only, never kill
                except RuntimeError as exc:
                    reason = f'leftover read-only role scratch {base / stale} kept: {exc}; make sure no process of that turn is alive, remove it by hand, then resume'
                    self.hold(reason)
                    raise RuntimeError(reason) from exc
                self._drop_scratch(base / stale)
            if winplat.IS_WINDOWS:
                os.mkdir(base / name)
                if not winplat.real_dir(os.lstat(base / name)):
                    raise RuntimeError('the new read-only role scratch is not a directory we own: ' + str(base / name))
                return base / name
            os.mkdir(name, 0o700, dir_fd=base_fd)
            info = os.stat(name, dir_fd=base_fd, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise RuntimeError('the new read-only role scratch is not a directory we own: ' + str(base / name))
        return base / name

    def _stop_turn_group(self, sequence: int, kill: bool = True) -> None:
        """b296-f1b: no member of the read-only turn's CLI process group may outlive the turn into its scratch cleanup: kill what is left
        and wait (about 3 s) until killpg reports the group gone; otherwise refuse the cleanup (the scratch stays for the next sweep). A
        descendant that left the group (setsid, or a tool run in its own group) is not covered; the cleanup itself never follows a link,
        so it stays safe against one. Unlike resume / probe-retry (which HOLD on EPERM), EPERM here means gone: a group of our own uid
        answers EPERM on macOS only when the members left are unreaped zombies, which cannot act. kill=False (the sweep of a leftover from an
        earlier dispatch, whose pid may have been reused since) only probes and never signals: it returns only on ESRCH or a recorded
        never-started turn; no pid, EPERM or any other error is refused (b296-f1d)."""
        receipt = next((row for row in [*reversed(self.state['turns']), self.state.get('active') or {}, self.state.get('uncertain_active') or {},
                                        *reversed(self.state.get('abandoned_turns') or [])]   # an archived uncertain turn keeps its pid
                        if row.get('sequence') == sequence), {})
        pid, job = receipt.get('pid'), receipt.get('job')   # WI-WIN: Windows receipts also name the turn's Job Object
        if not kill:   # b296-f1d: the sweep deletes only on an explicit ESRCH or a recorded never-started turn; any unknown state keeps it
            if type(pid) is not int and any(row.get('sequence') == sequence and row.get('child_created') is False
                                            for row in self.state.get('spawn_failures', [])):
                return   # _invoke_once recorded that the CLI process was never created
            if type(pid) is not int or pid <= 1 or (winplat.IS_WINDOWS and not job):
                raise RuntimeError('no verifiable pid is recorded for that turn')
            try: probe_group(pid, job)   # a null-signal probe; no signal is ever sent on this path
            except ProcessLookupError: return
            except OSError as exc: raise RuntimeError(f'the process group of that turn cannot be verified gone ({exc}; its pid may be reused)') from exc
            raise RuntimeError('the process group of that turn still answers (alive, or its pid reused)')
        if type(pid) is not int or pid <= 1 or (winplat.IS_WINDOWS and not job):
            return   # no child was started
        deadline = time.monotonic() + 3
        while True:
            try: probe_group(pid, job)
            except ProcessLookupError: return
            except PermissionError: return   # macOS: a group of our own uid left only with unreaped zombies answers EPERM; a zombie cannot act
            except OSError as exc: raise RuntimeError('cannot verify that the read-only role process group stopped; scratch kept') from exc
            if time.monotonic() > deadline:
                raise RuntimeError('the read-only role process group outlived its turn; scratch kept')
            try: winplat.kill_group(pid, job)
            except OSError: pass
            time.sleep(0.05)

    @contextmanager
    def _role_tmp_fd(self):
        """b296-f1b: an O_NOFOLLOW handle on run_dir/role-tmp, refused unless it is a real directory owned by us with mode 0700."""
        base = self.scratch_base / 'role-tmp'
        if winplat.IS_WINDOWS:   # WI-WIN W4b: no O_DIRECTORY / O_NOFOLLOW / dir_fd; a real directory (no link, no reparse point)
            # instead of 0700 + uid, wherever the run dir lives (a run dir on another drive works); yields None, not an fd
            try: real = winplat.real_dir(os.lstat(base))
            except OSError as exc: raise RuntimeError(f'run_dir/role-tmp is not a real directory (a link or another type is refused): {exc}') from exc
            if not real:
                raise RuntimeError(f'run_dir/role-tmp is not a real directory (a link or another type is refused): {base}')
            yield None
            return
        try: fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_NOFOLLOW', 0))
        except OSError as exc: raise RuntimeError(f'run_dir/role-tmp is not a real directory (a link or another type is refused): {exc}') from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise RuntimeError(f'run_dir/role-tmp must be a 0700 directory owned by this user (mode {oct(stat.S_IMODE(info.st_mode))}); inspect it')
            yield fd
        finally:
            os.close(fd)

    def _drop_scratch(self, root: Path) -> None:
        """Remove one scratch root fd-relative and never following a link: a link inside is removed as a link; a leftover in role-tmp
        that is not a real directory we own is refused (b296-f1b)."""
        if root.parent != self.scratch_base / 'role-tmp':
            raise RuntimeError('refusing to remove a path outside role-tmp: ' + str(root))
        if not os.path.lexists(root.parent):
            return   # R1 LOW-1: no role-tmp, nothing to remove (a link or another type there is still refused below)
        try:
            with self._role_tmp_fd() as base_fd:
                if winplat.IS_WINDOWS:   # WI-WIN W4b: path-based; a link or reparse point inside is removed as itself, never entered
                    try: info = os.lstat(root)
                    except FileNotFoundError: return
                    if not winplat.real_dir(info):
                        raise RuntimeError(f'unexpected entry in run_dir/role-tmp, refused (never followed): {root.name}; inspect and remove it by hand')
                    winplat.remove_tree(root)
                    return
                try: info = os.stat(root.name, dir_fd=base_fd, follow_symlinks=False)
                except FileNotFoundError: return
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                    raise RuntimeError(f'unexpected entry in run_dir/role-tmp, refused (never followed): {root.name}; inspect and remove it by hand')
                remove_tree_nofollow(base_fd, str(root.parent), root.name)
        except (OSError, ValueError, NotImplementedError) as exc:   # R1 LOW-3: a platform without a no-follow primitive also fails closed
            raise RuntimeError(f'cannot remove the read-only role scratch {root}: {exc}; remove it by hand, then resume') from exc

    def _void_opv_unknown_turn(self, turn: dict) -> None:
        """v2.9.7 OPV: an author turn in this workspace that became uncertain (cut off with the coordinator, e.g. a hard kill,
        found by resume, run, abort or any hold) left an unknown tree."""
        if turn.get('role') == 'author' and turn.get('workspace') == str(self.workspace):
            opv.void_stale(self, None, atomic_json)

    def _carry_docs_only_author(self, result: dict) -> list:
        """v3.8.1: an EXEC author turn whose change since a recorded tree (EXEC convergence, DOCS approval, or the DOCS tree a
        docs review sent back to the author; their manifests are recorded) touched only docs paths carries the operator's records bound to that tree to the new tree, as the DOCS
        writer does; a code change, an older state or an unknown tree carries nothing (the records are voided as before)."""
        life = self.state.get('lifecycle') or {}
        if (not self.state.get('operator_verifications') or not worktree_lifecycle.is_worktree(self.state)
                or self.state['phase'] != 'EXEC' or life.get('stage') != 'EXEC' or self.state['config'].get('review_report')):
            return []
        tree, manifest = git_snapshot(self.workspace)
        if tree != result.get('snapshot'):
            return []
        current, from_trees, paths = dict(manifest), set(), set()
        for record in (life.get('exec_convergence'), life.get('docs_approval'), life.get('docs_revise')):
            approved = self._approval_manifest(record)
            changed = worktree_lifecycle.manifest_delta(approved, current) if approved is not None else []
            if changed and all(self._doc_path(path, current.get(path)) for path in changed):
                from_trees.add(record['tree'])
                paths.update(changed)
        carried = opv.carry_docs_only(self, from_trees, tree, sorted(paths), result['sequence'], atomic_json,
                                      by='author') if from_trees else []
        if carried:
            print(f"NOTE: {opv.actors(self, carried)} verification {', '.join(carried)} carried over to the author's docs-only change "
                  f"({', '.join(sorted(paths)[:10])})")
        return carried

    def _void_opv_observed(self, seq0: int, failed: bool = False) -> None:
        """OPV (v2.9.7): void on every tree the coordinator observed in the author turns after seq0 (start and end snapshot of
        each recorded turn; a missing end snapshot is an unknown tree), and on an unknown tree when a failed turn's child ran
        but left no recorded turn (an interrupted or uncertain dispatch)."""
        if not self.state.get('operator_verifications'): return
        turns = [t for t in self.state.get('turns', []) if t.get('sequence', 0) > seq0 and t.get('role') == 'author']
        for turn in turns:
            opv.void_stale(self, turn.get('snapshot_before'), atomic_json)
            opv.void_stale(self, turn.get('snapshot_after'), atomic_json)
        if failed and not turns and (self.state.get('active') or self.state.get('uncertain_active')):
            opv.void_stale(self, None, atomic_json)

    def _schedule_rate_limit(self, dispatch: dict, rejection: dict, retry: dict) -> None:
        now = time.time()
        waited = self.state.get('rate_limit_wait_used', 0)
        budget = self.args.max_rate_limit_wait
        count = (self.state.get('rate_limit_wait') or {}).get('backoff_count', 0)
        reset_delay = (rejection.get('reset_at') or 0) - now
        reason = None
        if budget == 0:
            reason = 'automatic waiting is disabled (--max-rate-limit-wait 0)'
        elif reset_delay > 0:
            seconds = max(reset_delay, RATE_LIMIT_MIN_RESET_WAIT)
        elif count >= len(RATE_LIMIT_BACKOFF):
            reason = 'automatic retry backoff exhausted'
        else:
            seconds = RATE_LIMIT_BACKOFF[count]
            count += 1
        if reason is None and waited + seconds > budget:
            reason = f'next wait needs {seconds:g} s but only {budget - waited:g} s of the run-wide wait budget remain'
        if reason:
            self.progress('quota-wait-exhausted', dispatch=f"{dispatch['phase']} {dispatch['role']}",
                          rejected_sequence=rejection['sequence'], reason=reason)
            raise RateLimitedTurn(rejection['error'] + '; ' + reason + '; resume after the quota clears')
        retry_at = now + seconds
        if issue := self._wi_deadline_issue(record=False, retry_at=retry_at):
            raise RateLimitDeadline(issue)
        wait = {'dispatch': dispatch, 'rejected_sequence': rejection['sequence'],
                'retry_at': datetime.fromtimestamp(retry_at, timezone.utc).isoformat(),
                'backoff_count': count, **retry}
        self.state.update(rate_limit_wait=wait, rate_limit_wait_used=waited + seconds)
        self.save()

    def _await_rate_limit(self, wait: dict, writer_guard) -> None:
        rejection = next(row for row in reversed(self.state['turns']) if row['sequence'] == wait['rejected_sequence'])
        if writer_guard:
            writer_guard(rejection['error'])
        detail = {'dispatch': f"{wait['dispatch']['phase']} {wait['dispatch']['role']}",
                  'rejected_sequence': wait['rejected_sequence'], 'retry_at': wait['retry_at']}
        retry_at = datetime.fromisoformat(wait['retry_at']).timestamp()
        if issue := self._wi_deadline_issue(record=False, retry_at=retry_at):
            raise RateLimitDeadline(issue)
        remaining = retry_at - time.time()
        if remaining > 0:
            self.progress('quota-wait', **detail, seconds=round(remaining, 3))
            sleep_rate_limit(remaining)
        if writer_guard:
            writer_guard(rejection['error'])
        if issue := self._wi_deadline_issue(record=False):
            raise RateLimitDeadline(issue)
        self.progress('quota-retry', **detail)

    def invoke(self, role: str, phase: str, prompt: Union[str, GatePromptParts], schema: dict, fresh=False,
               allow_mutation_report=False, workspace_override: Optional[Path] = None,
               env_overrides: Optional[dict] = None, evidence_retry: bool = True) -> dict:
        """evidence_retry=False (the gate, WI-GATE1 R2 F9): no evidence-contract retry here; a verified_claims error comes
        back as result['evidence_error'] and the caller's one retry budget covers it."""
        if role == 'author' and self.state['config'].get('review_report'):
            raise RuntimeError('report mode refuses every author dispatch')
        if self._role_vendor(role) == 'gemini' and (role, phase) not in GEMINI_ROLE_PHASES:   # WI-GEM B2a, before any provider turn
            raise RuntimeError(f'{role} {phase} turns cannot run gemini (ADR-21 G2, G4); gemini runs the author with its '
                               'lifecycle writers, the reviewer with its stage reviews, the shadow and the EXEC gate')
        life = self.state.get('lifecycle') or {}
        request = life.get('pending') or {}
        reservation = self.state.get('polish_reservation') or {}
        dispatch = {'next': self.state.get('next'), 'role': role, 'phase': phase, 'fresh': fresh,
                    'vendor': self._role_vendor(role), 'request_id': request.get('request_id')}
        if reservation.get('bucket') == 'specialist_counts':
            dispatch.update(specialist=reservation['name'], tool_attempt=reservation['tool_attempt'])
        writer_guard = None
        if fresh and role == 'author' and phase == request.get('stage') and (base := life.get('writer_git')):
            label = {'FINISH': 'finisher', 'DOCS': 'docs writer'}.get(phase, f"POLISH-Q {request.get('role')}")
            writer_guard = lambda cause: self._check_lifecycle_writer_git(phase, base, label, cause)
        pending = self.state.get('rate_limit_wait') or {}
        if pending and pending['dispatch'] != dispatch:
            raise RuntimeError('saved quota retry does not match the pending dispatch; inspect, then resume')
        redispatched = pending.get('redispatched', False)                 # D-EFF category A: one re-dispatch per invoke
        transient_retried = pending.get('transient_retried', False)        # V327-RETRY: one transient-provider retry per invoke
        restored_note = pending.get('restored_note', '')
        evidence_note = pending.get('evidence_note', '')
        if pending.get('evidence_attempt') and not evidence_note:   # a wait saved before v3.27.1 has no note
            evidence_note = '\nEvidence contract retry: ' + self.verified_claims_prompt()
        for attempt in range(pending.get('evidence_attempt', 0), 2):
            if not pending:
                restored_note = ''
            seq0 = self.state['sequence']
            try:
                while True:   # a void read-only turn whose change was undone is re-dispatched once, told why
                    if wait := self.state.get('rate_limit_wait'):
                        last = self.state['turns'][-1]
                        if last.get('error_kind') == 'rate_limited' and last['sequence'] > wait['rejected_sequence']:
                            if writer_guard:
                                writer_guard(last['error'])
                            self._schedule_rate_limit(dispatch, last, {
                                'evidence_attempt': attempt, 'redispatched': redispatched,
                                'transient_retried': transient_retried, 'restored_note': restored_note,
                                'evidence_note': evidence_note})
                            wait = self.state['rate_limit_wait']
                        self._await_rate_limit(wait, writer_guard)
                        if writer_guard and phase == 'DOCS':
                            self._docs_quota_retry(request, base['sequence'])
                        pending = {}
                    scratch = self._scratch_root(role)   # b295-f1: a fresh scratch root for each dispatch, re-dispatch included
                    overrides = ({**(env_overrides or {}), **{key: str(scratch) for key in ('TMPDIR', 'TMP', 'TEMP')},
                                  **winplat.role_env_extras()}
                                 if scratch else env_overrides)
                    dispatch_notes = evidence_note + restored_note   # rebuilt per dispatch; a saved quota wait restores the note
                    turn_prompt = prompt.append(dispatch_notes) if isinstance(prompt, GatePromptParts) else prompt + dispatch_notes
                    try:
                        result = self._progress_dispatch(role, phase, fresh, lambda: self._invoke_once(
                            role, phase, turn_prompt, schema, fresh, allow_mutation_report, workspace_override, overrides))
                    except BaseException as exc:
                        if scratch:   # also after a failed turn, without hiding its error (a leftover is retried at the next dispatch)
                            try:
                                self._stop_turn_group(int(scratch.name.split('-', 1)[0]))
                                self._drop_scratch(scratch)
                            except RuntimeError as cleanup_error:
                                if type(exc) is RateLimitedTurn:
                                    raise RuntimeError(f'{cleanup_error} (the turn failed: {exc})') from cleanup_error
                        if type(exc) is RateLimitedTurn:
                            if writer_guard:
                                writer_guard(exc)
                            self._schedule_rate_limit(dispatch, self.state['turns'][-1], {
                                'evidence_attempt': attempt, 'redispatched': redispatched,
                                'transient_retried': transient_retried, 'restored_note': restored_note,
                                'evidence_note': evidence_note})
                            continue
                        transient = exc.__cause__ if isinstance(exc, RuntimeError) else None
                        if isinstance(transient, TransientProviderError) and transient.retryable and not transient_retried:
                            transient_writer_guard = writer_guard if dispatch['vendor'] == 'gemini' else None
                            if transient_writer_guard:
                                transient_writer_guard(exc)
                            transient_retried = True   # V327-RETRY: the failed attempt is refunded; its receipt stays
                            print(f'NOTE: transient provider error ({transient.detail}); retrying the {role} turn once in '
                                  f'{TRANSIENT_RETRY_SECONDS:g} s')
                            time.sleep(TRANSIENT_RETRY_SECONDS)
                            if transient_writer_guard:
                                transient_writer_guard(exc)
                            continue
                        if not (isinstance(exc, RuntimeError) and isinstance(exc.__cause__, ReadOnlyTurnVoided)
                                and exc.__cause__.restored): raise
                        if redispatched: raise RuntimeError(f'{role} mutated workspace again after one re-dispatch; both changes were '
                                                            f'restored ({exc})') from exc
                        self._redispatch_budget(phase, exc)
                        redispatched = True
                        restored_note = ('\n\nNote from the coordinator: your previous answer to this request changed the workspace. That '
                                         'answer was discarded and the workspace was restored. Review the current tree again without '
                                         'creating, editing, staging, committing or deleting anything.')
                        print(f'NOTE: {exc}; re-dispatching the {role} turn once')
                        continue
                    if scratch:   # an uncertain turn's root is dropped on archive or at the next dispatch
                        self._stop_turn_group(result['sequence'])
                        self._drop_scratch(scratch)
                    break
            except BaseException:
                if role == 'author' and workspace_override is None:   # v2.9.7: a failed author turn may have changed the tree
                    try: self._void_opv_observed(seq0, failed=True)
                    except Exception: pass   # the turn's failure is the error to report; void_stale marks the row before it writes, so only a failed evidence write can leave it current on disk until the next save
                raise
            if role not in ('reviewer', 'shadow', 'gate'):
                if role == 'author' and workspace_override is None and phase != 'DOCS':   # a probe or candidate turn in another tree leaves the workspace alone
                    # v3.7.2: worktree_docs_turn carries a record over a docs-only change or voids it; a later call with the new tree voids it too
                    if not self._carry_docs_only_author(result):   # v3.8.1: a carried record is bound to the final tree, so
                        self._void_opv_observed(seq0)                # only the final tree's check below applies to it
                    opv.void_stale(self, result.get('snapshot'), atomic_json)   # OPV: a tree the author changed voids its records
                return result
            answer = result['answer']
            effective = answer
            scoped = bool(self._usage_context())
            context_error = review_context_error(answer) if scoped and role in ('reviewer', 'shadow') else ''
            if role == 'reviewer' and phase == 'PLAN' and answer.get('status') == 'REVISE' and not context_error:
                findings = answer.get('full_review', [])
                _, out_of_phase = self.normalize_plan_findings(findings)
                if findings and out_of_phase == len(findings):
                    effective = {**answer, 'status': 'APPROVE'}
            if role == 'gate' and scoped and not gate_answer_error(answer, scoped=True):
                effective = {**answer, 'verdict': gate_effective_verdict(answer, scoped=True)}
            error = context_error or verified_claims_error(effective)
            if not error:
                if role == 'reviewer' and phase in ('PLAN', 'EXEC'):
                    self.state['pending_reviewer_result_sequence'] = result['sequence']
                    self.save()
                return {**result, 'answer': self._assess_review(answer)} if role in ('reviewer', 'shadow') else result
            if role == 'reviewer' and phase in ('PLAN', 'EXEC'):
                self.state['pending_reviewer_result_sequence'] = None
            self.state['turns'][-1]['verified_claims_error'] = error
            prefix = self.evidence / f'{result["sequence"]:03d}-{phase.lower()}-{role}.receipt.json'
            atomic_json(prefix, self.state['turns'][-1])
            self.render(result, role + '-protocol-error', phase)
            self.save()
            if not evidence_retry:
                return {**result, 'evidence_error': error}
            evidence_note = self._protocol_retry_note(effective, context_error)
        protocol = 'review context' if context_error else 'verified_claims'
        raise RuntimeError(f'{role} {protocol} protocol error after one retry: {error}')

    def _invoke_once(self, role: str, phase: str, prompt: Union[str, GatePromptParts], schema: dict, fresh=False,
                     allow_mutation_report=False, workspace_override: Optional[Path] = None,
                     env_overrides: Optional[dict] = None) -> dict:
        issue = self._program_state(hold=True)[1]
        if issue: raise RuntimeError(issue)
        if self.state.get('config', {}).get('lifecycle_mode') == 'on':
            self._verify_frozen_role_dispatch()
        rejection = None
        operator_note = next((row for row in self.state.get('operator_notes', [])
                              if role == 'author' and row['id'] == self.state.get('pending_operator_note_id') and
                              ((phase in ('PLAN', 'EXEC') and not fresh) or   # v3.7.2: a queued note also reaches a lifecycle writer
                               (row.get('any_author_turn') and workspace_override is None and phase in NOTE_WRITER_PHASES))), None)
        if role == 'author' and phase == 'EXEC':
            rejection = next((row for row in self.state.get('rejections', [])
                              if row.get('id') == self.state.get('pending_rejection_id') and
                              row.get('status') != 'delivered'), None)
            if rejection:
                prompt += ('\n\n## Operator rejection for current EXEC scope\n'
                           'Address this in-scope acceptance feedback; do not expand scope.\n'
                           f"[{rejection['id']} sha256={rejection['sha256']}]\n{rejection['text']}")
        if operator_note:
            if operator_note['target_phase'] != phase and phase not in NOTE_WRITER_PHASES:
                raise RuntimeError('undelivered operator note targets another phase')
            repeat = 'Repeat: ' if operator_note.get('attempts') else ''
            handoff = ('If this clarification conflicts with an earlier operator note, follow this clarification on that point.\n'
                       if any(row['status'] == 'delivered' for row in self.state['operator_notes']) else '')
            prompt += (f"\n\n## {repeat}Operator in-scope clarification [{operator_note['id']}]"
                       + (f" supersedes {operator_note['replaces_id']}" if operator_note.get('replaces_id') else '')
                       + ('\nDo not expand the work item.\n' if phase == 'PLAN' else
                          '\nDo not expand the review scope.\n' if self.state.get('review_only') else '\nDo not expand the approved plan.\n')
                       + handoff + self._read_operator_note(operator_note))
            operator_note['attempts'] = operator_note.get('attempts', 0) + 1
        exec_author = role == 'author' and phase in ('EXEC', 'FINISH', 'DOCS')
        timeout_seconds = self.args.exec_turn_timeout if exec_author else self.args.timeout
        # Expand the shared rule only at dispatch, before scanning and recording the actual prompt.
        command_maximum = command_timeout_ms(timeout_seconds)
        command_rule = LONG_COMMAND_RULE.replace(
            f'gets {LONG_COMMAND_TIMEOUT_MS} for a long command.',
            f'gets {command_maximum} for a long command.')
        parts = prompt if isinstance(prompt, GatePromptParts) else GatePromptParts(prompt, '')
        if any(LONG_COMMAND_RULE in part for part in parts):
            parts = GatePromptParts(*(part.replace(LONG_COMMAND_RULE, command_rule) for part in parts),
                                    verbatim=parts.verbatim)
        elif command_maximum > LONG_COMMAND_TIMEOUT_MS:   # V319-RULE: its own heading, so it never reads as operator text above it
            parts = parts.append(LONG_COMMAND_RULE_HEADING + command_rule)
        if (host_mode := self._host_mode()) != 'off' and not (phase == 'PLAN' and role in ('reviewer', 'shadow')):
            parts = parts.append(HOST_TEST_PROMPTS[host_mode])
        prompt = ''.join(parts)
        if role in FRESH_ROLES:
            prompt = self._mask_fresh_inputs(role, prompt, parts.verbatim,
                                             (self.operator_rulings_prompt('fresh'), parts.matrix_excerpt))
        active_workspace = Path(workspace_override).resolve() if workspace_override else self.workspace
        capability = {}
        if self._role_vendor(role) == 'codex':
            capability = self.codex_capabilities(active_workspace)
            if capability['status'] != 'PASS':
                raise RuntimeError(codex_capability_guard.refusal(capability, self.global_codex_home))
        if role == 'author' and self._role_vendor(role) in ('codex', 'gemini'):   # WI-GEM2: agy as Codex
            self.author_temp_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            env_overrides = {**(env_overrides or {}), **winplat.temp_env(self.author_temp_dir)}   # WI-WIN W4b: + TMP/TEMP on Windows
        limit = self.invocation_limit() - self.state.get('q_reserved', 0)
        if self.state['config'].get('review_report'):
            limit = min(limit, self._report_budget())
        if self.state['invocations_used'] >= limit:
            raise RuntimeError('invocation limit reached' + (f' (report budget {limit})' if self.state['config'].get('review_report') else ''))
        if issue := self._wi_deadline_issue():
            raise (RateLimitDeadline if self.state.get('rate_limit_wait') else RuntimeError)(issue)
        self.state['sequence'] += 1
        seq = self.state['sequence']
        if claude_temp := self._claude_temp(role, fresh):
            env_overrides = {**(env_overrides or {}), 'CLAUDE_CODE_TMPDIR': str(claude_temp)}
        prefix = self.evidence / f'{seq:03d}-{phase.lower()}-{role}'
        schema_path = prefix.with_suffix('.schema.json')
        atomic_json(schema_path, schema)
        atomic_text(prefix.with_suffix('.prompt.txt'), prompt)
        snapshot_workspace = active_workspace
        control_dirs, control_before = git_control_state(snapshot_workspace) if role == 'author' else ([], {})
        if bad := control_before.get('!unreadable') or next((v for v in control_before.values() if v.startswith('UNAVAILABLE')), None): raise RuntimeError('git control state unreadable: ' + bad)   # no further git call in a workspace whose config cannot be read
        before, manifest = git_snapshot(snapshot_workspace)
        if role == 'gate':
            self._refuse_waiver_drift(before)
        recorded, keep = None, self.internal / 'readonly' / f'{seq:03d}-{role}'   # D-EFF category A, both modes
        if role in ('reviewer', 'gate', 'shadow') and not allow_mutation_report:
            try: marks = readonly_guard.marks(snapshot_workspace)   # apart from the tree, so a failed capture still compares them
            except (OSError, RuntimeError, subprocess.SubprocessError): marks = {}
            try: recorded = readonly_guard.capture(snapshot_workspace, keep)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc: recorded = {**marks, 'error': f'{type(exc).__name__}: {exc}'}
        head_before = git_head_state(snapshot_workspace) if role == 'author' else None   # D-EFF git guard (category B), both modes
        config_before = (ignored_config.inventory(snapshot_workspace, lambda names: self._ignored_paths(snapshot_workspace, names))
                         if role == 'author' and workspace_override is None else None)   # F3: report only, both modes
        context_before = directory_digest(self.context)
        atomic_json(prefix.with_suffix('.snapshot-before.json'), {'digest': before, 'manifest': manifest})
        command = self.command(role, schema_path, fresh, active_workspace)
        if not winplat.IS_WINDOWS:
            command[0] = self.state['operator_programs'][self._role_vendor(role) + '_bin']['path']
        if self._role_vendor(role) == 'codex' and ('-c', 'features.plugins=false') not in zip(command, command[1:]):   # rel210-fixCG:
            raise RuntimeError('Codex argv lacks -c features.plugins=false, so cached plugin bundles would not be inert')   # the guard's premise
        now = time.time()
        receipt = {'sequence': seq, 'role': role, 'phase': phase, 'vendor': self._role_vendor(role),
                   'model': self._model_effort(role)[0], 'command': command, 'snapshot_before': before,
                   'workspace': str(active_workspace), 'global_codex_home': str(self.global_codex_home), 'global_config_home': str(self.global_config_home),
                   **({'codex_plugin_bundles_inert': capability['plugin_bundles_inert']} if capability.get('plugin_bundles_inert') else {}),
                   'context_before': context_before,
                   'start': now, 'gap': now - self.state['last_end'].get(role, now), 'fresh': fresh,
                   'role_identity_sha256': self.state.get('role_dispatch_manifest_sha256'),
                   'timeout_seconds': timeout_seconds,
                   'invocation_budget_counted': False, 'usage_requests': [], 'model_requests': 0}
        # Reporting only: a continued session must not count the previous turn's last request again.
        receipt['usage_lower_bound'] = max(now - 1, self.state['last_end'].get(role, now - 1)) if (
            not fresh and self.state['sessions'].get(role)) else now - 1
        if role == 'reviewer':
            receipt['open_finding_ids'] = [row['id'] for row in self._reviewer_open_findings()]
        if rejection:
            receipt['rejection_id'] = rejection['id']
            receipt['rejection_sha256'] = rejection['sha256']
        if operator_note:
            receipt['operator_note_id'] = operator_note['id']
            receipt['operator_note_sha256'] = operator_note['sha256']
        if env_overrides:
            receipt['environment_overrides'] = dict(env_overrides)
        env = cli_env(timeout_seconds)
        self._note_env_names()
        self._leave_out_new_env_names(env)
        if env_overrides:
            env.update(env_overrides)
        if receipt['vendor'] == 'codex': env['CODEX_HOME'] = str(self.global_codex_home)
        vendor_config_before = global_config_snapshot(self.global_config_home, self.global_codex_home, gemini=receipt['vendor'] == 'gemini')
        vendor_prefix = vendor_entry({'codex': 'codex_', 'claude': 'claude_', 'gemini': 'gemini_'}, receipt['vendor'])
        receipt['global_' + receipt['vendor'] + '_before'] = {key: value['sha256'] for key, value in vendor_config_before.items() if key.startswith(vendor_prefix)}
        receipt['global_config_before'] = vendor_config_before   # every file, so a recovered turn is compared like a finished one
        if receipt['vendor'] == 'gemini':
            self._record_gemini_version(receipt)
        stdout_path, stderr_path = prefix.with_suffix('.stdout.jsonl'), prefix.with_suffix('.stderr.log')
        gemini_writer = role == 'author' and receipt['vendor'] == 'gemini'   # WI-GEM2: agy's shell is not kept out of the run dir
        watched = (run_dir_digests(self.run_dir, prefix)   # the coordinator's own files, by content
                   if gemini_writer or role in READONLY_SCRATCH_ROLES and (env_overrides or {}).get('TMPDIR') else None)
        process = job = None
        try:
            with stdout_path.open('wb') as out, stderr_path.open('wb') as err:
                # Count durably before entering Popen: a crash during Popen is
                # ambiguous and must fail closed. Preparation failures above
                # have not consumed the budget.
                self.state['invocations_used'] += 1
                receipt['invocation_budget_counted'] = True
                if rejection:
                    rejection.update(status='dispatched', dispatched_sequence=seq)
                self.state['active'] = receipt
                self.save()
                DETACH_TURN['spawning'] = True   # detach: a stop in this span waits until the group is known (no signal mask:
                try:                              # a child would inherit it and could not be terminated)
                    process, job = winplat.spawn_group(command, f'{self.run_dir.name}-{seq:03d}', cwd=active_workspace,
                                                       env=env, stdin=subprocess.PIPE, stdout=out, stderr=err)
                    DETACH_TURN['group'] = process.pid
                finally:
                    DETACH_TURN['spawning'] = False
                    if DETACH_TURN.pop('stop', False):   # a stop noted while spawning: kill the new group, unwind below
                        stop_turn_group()
                receipt['pid'] = process.pid
                if job: receipt['job'] = job   # WI-WIN: Windows only; resume finds the tree by this name
                self.state['active'] = receipt
                self.save()
        except BaseException as exc:
            if process is not None:
                # A child exists: retain its counted receipt, then stop/reap its
                # process group when possible. Never classify this as spawn failure.
                self.state['active'] = receipt
                try:
                    self.save()
                except BaseException:
                    pass
                try:
                    winplat.kill_group(process.pid, job)
                except OSError:
                    pass
                try:
                    process.wait()
                except BaseException:
                    pass
                DETACH_TURN['group'] = None
                raise
            if not isinstance(exc, (OSError, ValueError, subprocess.SubprocessError)):
                raise
            # These setup errors happen before Popen returns a child handle.
            # A persisted active receipt without a pid after a crash remains uncertain.
            if receipt['invocation_budget_counted']:
                self.state['invocations_used'] -= 1
            if rejection:
                rejection.update(status='pending')
                rejection.pop('dispatched_sequence', None)
                self.state['pending_rejection_id'] = rejection['id']
                atomic_json(Path(rejection['evidence']), rejection)
            self.state['active'] = None
            self.state.pop('rate_limit_wait', None)
            failure = {**receipt, 'error': type(exc).__name__ + ': ' + str(exc),
                       'invocation_budget_counted': False, 'child_created': False,
                       'failed_at': time.time()}
            self.state.setdefault('spawn_failures', []).append(failure)
            self.state.setdefault('usage_reconciliation', []).append({
                'sequence': seq, 'role': role, 'phase': phase, 'source': 'spawn_failure',
                'provider_usage': 'none', 'invocation_budget_counted': False,
            })
            self.save()
            raise RuntimeError('CLI process failed to start: ' + str(exc)) from exc
        usage_stop = threading.Event()
        usage_monitor = threading.Thread(target=self._monitor_provider_usage,
                                         args=(stdout_path, receipt, usage_stop), daemon=True)
        usage_monitor.start()
        try:
            wait_role_turn(process, gemini_stdin(prompt) if receipt['vendor'] == 'gemini' else prompt.encode(),
                           stdout_path, timeout_seconds, receipt, job)
        except subprocess.TimeoutExpired:
            try:
                winplat.kill_group(process.pid, job)
            except ProcessLookupError:
                pass
            except OSError:
                pass
            finally:
                process.wait()
            receipt['timed_out'] = True
        except BaseException:
            self.state['active'] = receipt
            try:
                self.save()
            except BaseException:
                pass
            try:
                winplat.kill_group(process.pid, job)
            except OSError:
                pass
            try:
                process.wait()
            except BaseException:
                pass
            raise
        finally:
            DETACH_TURN['group'] = None   # reaped (or being re-raised after its group was killed)
            usage_stop.set()
            usage_monitor.join()
            if claude_temp and fresh: shutil.rmtree(claude_temp, ignore_errors=True)
            # The child has been reaped on normal, timeout, completion-kill and exception paths.
            # Killing it releases any blocked writer before we close the pipe here.
            if getattr(process, 'stdin', None):
                try:
                    process.stdin.close()
                except OSError:
                    pass
        receipt['end'] = time.time()
        receipt['wall_seconds'] = receipt['end'] - receipt['start']
        receipt['returncode'] = process.returncode
        after_digests = run_dir_digests(self.run_dir, prefix) if watched is not None else None   # before the coordinator writes again
        control_after = git_control_state(snapshot_workspace, control_dirs)[1] if role == 'author' else {}
        control_changed = sorted(k for k in {*control_before, *control_after} if control_before.get(k) != control_after.get(k))
        unreadable = control_before.get('!unreadable') or control_after.get('!unreadable')
        control_problem = ('git control state unreadable: ' + unreadable if unreadable else
                           'author changed git control files: ' + ', '.join(control_changed) if control_changed else '')
        context_after = directory_digest(self.context)
        receipt['context_after'] = context_after
        snapshot_failure = ''
        if control_problem: after = None   # D1: no further git call in this workspace after the author touched its git control files
        else:
            try: after, after_manifest = git_snapshot(snapshot_workspace)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:   # eff-e: a read-only turn may have broken the index
                if recorded is None: raise
                after, after_manifest, snapshot_failure = None, [], f'the post-turn workspace snapshot failed ({type(exc).__name__}: {exc})'
            receipt['snapshot_after'] = after
            atomic_json(prefix.with_suffix('.snapshot-after.json'), {'digest': after, 'manifest': after_manifest})
            if config_before is not None:   # F3: only after the git control check, so no git call follows a changed control file
                self._record_ignored_config(receipt, config_before, ignored_config.inventory(
                    snapshot_workspace, lambda names: self._ignored_paths(snapshot_workspace, names)))
        voided = None   # D-EFF category A: set below when a read-only turn changed the workspace
        try:
            if control_problem: raise ValueError(control_problem)
            if head_before is not None and git_head_state(snapshot_workspace) != head_before:   # before any exit-code check: a failed turn too
                raise ValueError('author changed HEAD or the branch: a commit, reset or checkout is not allowed in a paired-session run')
            # D-EFF category A: undo first, so a failed or rejected read-only turn is undone too; raised after the other checks
            if snapshot_failure:   # unverifiable: record the pre-turn baseline; dispatch and accept refuse until it matches again
                voided = self._void_readonly_turn(role, receipt, snapshot_workspace, {**recorded, 'error': snapshot_failure}, keep, prefix, before)
            elif role != 'author' and not allow_mutation_report and self._readonly_changed(snapshot_workspace, recorded, before, after):
                voided = self._void_readonly_turn(role, receipt, snapshot_workspace, recorded, keep, prefix, before)
            if recorded and (note := recorded.get('ignored_note')): receipt['readonly_ignored'] = note
            touched = readonly_guard.ignored_changes(snapshot_workspace, recorded) if recorded and not snapshot_failure else []
            if touched: receipt['readonly_ignored_kept'] = touched[:50]   # ignored paths are free for a reviewer-type role
            if role in READONLY_SCRATCH_ROLES and (env_overrides or {}).get('TMPDIR'):   # b295-f1: listed in the receipt before it is removed
                receipt['scratch_entries'] = scratch_listing(Path(env_overrides['TMPDIR']))[0]
            if watched is not None and (run_dir_touched := sorted(path for path, mark in watched.items() if after_digests.get(path) != mark)):
                raise ValueError(f'{role} changed run-dir files during its turn: ' + ', '.join(run_dir_touched[:5]))   # a link made and removed within the turn
            config_after = global_config_snapshot(self.global_config_home, self.global_codex_home, gemini=receipt['vendor'] == 'gemini')
            receipt['global_config_changes'] = changes = config_changes(vendor_config_before, config_after)
            if changes['changed']:
                print(f'NOTE: global config changed during the {role} turn: ' +
                      ', '.join(f"{label} ({changes['after'][label]['path']})" for label in changes['changed']) +
                      '; the turn is kept and the next turn starts from the new content')
            completion_exit = receipt.get('exit_after_completion', {})
            cli_failed = process.returncode and not (completion_exit.get('killed') and
                                                       completion_exit.get('terminal_type') in ('turn.completed', 'result'))
            terminal = ((_agy_result(read_json_lines(stdout_path)) or {}) if receipt['vendor'] == 'gemini'
                        and not receipt.get('timed_out') else {})
            if cli_failed or terminal.get('status') == 'ERROR':
                error_text, output_text = read_text_tail(stderr_path), read_text_tail(stdout_path)
                limit = (None if (cli_failed and process.returncode < 0) or receipt.get('timed_out') else
                         classify_rate_limit_failure(process.returncode if cli_failed else 0, error_text, output_text,
                                                     vendor=receipt['vendor'], agy_result=terminal))
                if limit:
                    self.state['invocations_used'] -= 1
                    receipt['invocation_budget_counted'] = False
                    receipt['error_kind'] = limit['kind']
                    receipt['reset_hint'] = limit['reset_hint']
                    if 'reset_at' in limit:
                        receipt['reset_at'] = limit['reset_at']
                    reset = limit['reset_hint'] or 'reset time unavailable'
                    raise RateLimitError('rate_limited: provider rejected the call; it did not consume the invocation budget; '
                                         + reset)
            if cli_failed or receipt.get('timed_out'):
                failure_prefix = f'CLI exit {process.returncode}'
                if receipt.get('timed_out'):
                    message = failure_prefix + f' (timed out after {timeout_seconds:g} s)'
                    if exec_author:
                        message += (f'; resume --exec-turn-timeout {MAX_EXEC_TURN_TIMEOUT_SECONDS}'
                                    if timeout_seconds < MAX_EXEC_TURN_TIMEOUT_SECONDS else
                                    '; this is the maximum EXEC/FINISH/DOCS author timeout')
                    raise ValueError(message)
                message = cli_failure_reason(failure_prefix, output_text, error_text)
                if receipt['vendor'] == 'codex' and CODEX_UNAUTHORIZED_RE.search(message + '\n' + error_text):   # V327-RETRY: no retry
                    raise ValueError(message + f"; the Codex login in {env['CODEX_HOME']} is missing or stale: refresh that home's "
                                     'auth.json (copy a current login or log in there), then resume')
                if classify_transient_failure(process.returncode, error_text, output_text, agy_result=terminal):   # V327-RETRY
                    retryable = voided is None and after == before and not failed_turn_did_work(receipt['vendor'], stdout_path)
                    if receipt['vendor'] == 'gemini':
                        retryable = retryable and not receipt.get('readonly_ignored_kept') and context_before == context_after   # a kept ignored change is work too
                    if retryable:   # the provider failed before any work: refunded like a rate limit, retried once by invoke()
                        self.state['invocations_used'] -= 1
                        receipt['invocation_budget_counted'] = False
                        receipt['error_kind'] = 'transient'
                    raise TransientProviderError(message + TRANSIENT_HOLD_HINT, message.partition(': ')[2], retryable)
                raise ValueError(message)
            if terminal.get('status') == 'ERROR':
                _check_agy_result(terminal, output_text, error_text)
            answer, session, usage, requests, observed_commands, tool_calls = self._collect(receipt['vendor'], stdout_path, stderr_path)
            reported_model, model_source = reported_provider_model(receipt['vendor'], stdout_path)
            receipt['reported_model'] = reported_model
            receipt['reported_model_source'] = model_source
            receipt['model_identity'] = model_identity_status(receipt['model'], reported_model)
            if receipt['vendor'] == 'codex':
                per_request = codex_rollout_usage(session, receipt['start'], receipt['end'], receipt['usage_lower_bound'])
                if per_request:
                    usage, requests = per_request, len(per_request)
                attempts, code_calls = codex_rollout_attempts(session, receipt['start'], receipt['end'])
                native_commands = {row['command'] for row in observed_commands}
                observed_commands.extend(row for row in attempts if row['command'] not in native_commands)
                tool_calls.extend(code_calls)
            receipt['usage_requests'] = usage
            receipt['model_requests'] = requests
            receipt['observed_tool_calls'] = tool_calls
            receipt['observed_commands'] = observed_commands
            answer['observed_commands'] = observed_commands
            if context_before != context_after:
                raise ValueError(f'{role} mutated coordinator context outside workspace')
            if role == 'author' and phase == 'PLAN' and before != after:   # it may be the operator's change: noted, never undone
                names = sorted(worktree_lifecycle.manifest_delta(dict(manifest), dict(after_manifest)))
                self.state['plan_tree_changes'] = sorted({*self.state.get('plan_tree_changes', []), *names})
                print('NOTE: the workspace changed during the PLAN author turn (nothing is undone): ' +
                      ', '.join(names))
            if voided is not None:
                raise voided
            if recorded is not None: shutil.rmtree(keep, ignore_errors=True)   # a clean read-only turn needs no undo record
            if role != 'author':
                answer['reviewed_snapshot'] = before
            if receipt['model_identity'] == 'MISMATCH':
                raise ValueError(f'model identity mismatch: {role} configured {receipt["model"]}, '
                                 f'CLI reported {reported_model}')
            old = self.state['sessions'].get(role)
            if not fresh and old and session and old != session:
                raise ValueError(f'{role} resumed a different session')
            if role == 'reviewer' and phase == 'PLAN' and self._reduced_plan_status() == 'reviewer':
                if (answer.get('status') not in schema['properties']['status']['enum']
                        or any(not isinstance(answer.get(field), list)
                               or any(not isinstance(row, dict) for row in answer[field])
                               for field in ('prior_findings', 'full_review', 'self_run_evidence'))):
                    raise UnusableReply('invalid reduced PLAN review schema')
            scoped = bool(self._usage_context())
            gate_pass = role == 'gate' and not gate_answer_error(answer, scoped) and gate_effective_verdict(answer, scoped) == 'PASS'
            effective = {**answer, 'verdict': 'PASS'} if gate_pass else answer
            approves_exec = (phase == 'EXEC' and not verified_claims_error(effective) and
                             ((role in ('reviewer', 'shadow') and answer.get('status') == 'APPROVE') or
                              gate_pass) and
                             not (scoped and role in ('reviewer', 'shadow') and review_context_error(answer)))
            report_mode = self.state['config'].get('review_report')
            proof = {}
            if role in ('reviewer', 'shadow', 'gate') and phase in ('EXEC', 'DOCS', 'POLISH-Q', 'SECURITY'):
                candidate = {**receipt, 'answer': answer}
                proof = self._test_proof(before, candidate)
                receipt.update(self._test_provenance(proof, seq))
            if report_mode and (inherited := self._report_inherited(answer)):   # WI-KIF: noted for the REPORTED report
                receipt['inherited_failures'] = inherited
            if approves_exec and self.args.test_command is None and report_mode:   # LG2-b2
                receipt['static_untested_approval'] = True
            elif (approves_exec and self._host_mode() == 'off'   # otherwise the approval's consumer asks for the evidence
                    and not (self._report_test_passed(answer) if report_mode else proof)):
                cause, unfinished = configured_test_shortfall(observed_commands, self.args.test_command)
                failed = self._latest_completed_test_failure(observed_commands)
                if failed is None or not (role == 'reviewer' and not fresh and not report_mode):
                    if failed is not None:
                        # The test shortfall rejects approval, while the completed failure remains an observation.
                        receipt.update(answer=answer, error_kind='test_evidence_shortfall')
                    guidance = '. ' + REPORT_TEST_EVIDENCE_GUIDANCE if report_mode else TEST_EVIDENCE_GUIDANCE
                    raise TestEvidenceShortfall(f'{role} EXEC approval lacks an observed successful configured test command'
                                     + (cause or ('; the configured test was not observed to completion (no exit status when '
                                                    'the turn ended)' if unfinished else '')) + guidance)
            if not fresh:
                if session:
                    self.state['sessions'][role] = session
                self.state['started'][role] = True
                if role == 'author':
                    self.state.pop('replacement_author_session', None)
        except Exception as exc:   # any other exception is recorded here only after a failed undo, which must lead the hold
            if not isinstance(exc, (ValueError, KeyError, json.JSONDecodeError)) and (voided is None or voided.restored): raise
            receipt['error'] = str(exc)
            if (role == 'reviewer' and phase == 'PLAN' and self._reduced_plan_status() == 'reviewer'
                    and isinstance(exc, UnusableReply) and voided is None):
                receipt['unusable_reply'] = True
            if voided is not None and not voided.restored:   # the failed undo leads, whatever else this turn tripped
                receipt['error'] = (('' if readonly_guard.NEWLY_IGNORED in str(voided) else   # WI-ROR: nothing to restore by hand
                                     'read-only turn changed the workspace and it could not be restored; manual restore needed: ')
                                    + str(voided) + ('' if exc is voided else '; also: ' + str(exc)))
            self._rotate_failed_first_claude_session(role, receipt['vendor'], fresh)
            atomic_json(prefix.with_suffix('.receipt.json'), receipt)
            self.state['turns'].append(receipt)
            self.state['last_end'][role] = receipt['end']
            self.state['active'] = None
            quota_only = receipt.get('error_kind') == 'rate_limited' and voided is None
            if not quota_only:
                self.state.pop('rate_limit_wait', None)
            self.save()
            raise (RateLimitedTurn if quota_only else RuntimeError)(receipt['error']) from exc
        receipt['answer'] = answer
        atomic_json(prefix.with_suffix('.receipt.json'), receipt)
        self.state['turns'].append(receipt)
        self.state['last_end'][role] = receipt['end']
        self.state['active'] = None
        self.state.pop('rate_limit_wait', None)
        if role == 'reviewer' and phase in ('PLAN', 'EXEC'):
            self.state['pending_reviewer_result_sequence'] = seq
        if operator_note and answer.get('status') == 'READY':
            operator_note.update(status='delivered', delivered_sequence=seq)
            self.state.pop('pending_operator_note_id', None)
            if phase in ('PLAN', 'EXEC'):   # a lifecycle writer keeps its own stage flow
                self.state['pending_author_result_sequence'] = seq   # WI-GATE1: reviewed again, never re-gated
        if role == 'author' and phase in ('PLAN', 'EXEC'):
            scheduled_round = f"{phase} round {self.state[f'{phase.lower()}_rounds'] + 1}"
            automatic = scheduled_round in self.state.get('automatic_invocation_allowances', {})
            if ((phase == 'PLAN' and self._reduced_plan_status() == 'author') or
                    (answer['status'] == 'READY' and (automatic or (phase == 'PLAN' and self._fast_plan_draft(0))))):
                self.state['pending_author_result_sequence'] = seq
        self.save()
        return {'answer': answer, 'snapshot': after, 'sequence': seq, 'role': role,
                'open_finding_ids': receipt.get('open_finding_ids', [])}

    def render(self, result: dict, actor: str, phase: str) -> None:
        payload = result['answer']
        status = str(payload.get('status', payload.get('verdict', 'message'))).lower()
        path = self.rounds / f"{result['sequence']:02d}-{actor}-{status}.md"
        evidence_file = f"{result['sequence']:03d}-{phase.lower()}-{result.get('role', actor)}.receipt.json"
        atomic_text(path, render_markdown(actor, phase, payload, result['snapshot'], evidence_file))

    def _fast_plan_draft(self, rounds: int) -> bool:
        return (not self.state.get('replan') and self.state['config'].get('fast_plan', False) and self.state['plan_rounds'] == rounds
                and self.state['plan_reviews'] == 0)

    def _fast_plan_issue(self, draft: str) -> Optional[str]:
        workitem = (self.context / 'workitem.md').read_text(encoding='utf-8')

        def items(heading, *, top_level=False):
            section = re.search(rf'^ {{0,3}}##[ \t]+{heading}(?:[ \t]+#+)?[ \t]*$', workitem, re.I | re.M)
            if not section:
                return []
            body = re.split(r'^ {0,3}#{1,2}[ \t]+', workitem[section.end():], maxsplit=1, flags=re.M)[0]
            item = r'(?:[-+*]|\d+[.)])[ \t]+(\S[^\r\n]*)'
            if not top_level:
                return re.findall(r'^[ \t]*' + item, body, re.M)
            matches = re.findall(r'^([ \t]*)' + item, body, re.M)
            indentation = min((len(indent) for indent, _ in matches), default=0)
            return [entry for indent, entry in matches if len(indent) == indentation]

        files = items('Files to change', top_level=True)
        if not 1 <= len(files) <= 3 or any(char in item for item in files for char in '*?['):
            return 'Files to change must list 1–3 items without glob characters'
        if not items('Acceptance criteria'):
            return 'Acceptance criteria must list at least one item'
        return scenario_matrix.validation_error(scenario_matrix.section(draft))

    def _enter_exec_from_plan(self) -> bool:
        if inherited := self.state.pop('replan_pending_findings', []):
            self.state['finding_ledger'].extend(inherited)
        self.state.update(phase='EXEC', next='author', review_findings=[])
        note = next((row for row in self.state.get('operator_notes', [])
                     if row['id'] == self.state.get('pending_operator_note_id') and row['target_phase'] == 'PLAN'), None)
        if note:   # queued at a PLAN round-limit HOLD that was left without --add-rounds: the first EXEC author turn gets it
            note.update(target_phase='EXEC', retargeted_from='PLAN',
                        deliver_to=self._note_recipient('author', 'EXEC', worktree_lifecycle.is_worktree(self.state), False))
        if self.args.stop_after_plan and not self.state.get('plan_stop_done'):
            self.state.update(plan_stop_done=True, pending_reviewer_result_sequence=None)
            self.hold(PLAN_STOP_REASON)
            return True
        return False

    def author_turn(self) -> None:
        self._round_barred = False
        if self.state.get('acceptance_state') == 'PENDING': self.state['acceptance_state'] = 'IN_PROGRESS'
        phase = self.state['phase']
        reduced = phase == 'PLAN' and self._reduced_plan_status() == 'author'
        pending = self.state.get('pending_author_result_sequence')
        receipt = next((row for row in self.state['turns'] if row['sequence'] == pending), None)
        prompt = self._author_prompt()
        result = ({'answer': receipt['answer'], 'snapshot': receipt['snapshot_after'],
                   'sequence': pending, 'role': 'author'} if receipt else
                  self.invoke('author', phase, prompt, author_schema(reduced)))
        self.render(result, 'implementer', phase)
        answer = result['answer']
        if reduced:
            return self._record_reduced_plan(answer, result['sequence'])
        if answer['status'] == 'HOLD':
            self.hold('implementer: ' + answer['body'])
            return
        rejection = next((row for row in self.state.get('rejections', [])
                          if row.get('id') == self.state.get('pending_rejection_id') and
                          row.get('status') != 'delivered'), None)
        if self.rejected_tree(result['snapshot']): return self.hold('rejected-tree')
        if rejection:
            rejection.update(status='delivered', delivered_sequence=result['sequence'],
                             delivered_phase=phase)
            atomic_json(Path(rejection['evidence']), rejection)
            self.state.pop('pending_rejection_id', None)
            self.state['rejection_repair'] = rejection['id']   # R2 F5: the EXEC reviewer's until it approves
        key = f'{phase.lower()}_rounds'
        if self.state.get('next') not in ('polish-fix', 'security-fix'):
            self.state[key] += 1   # R5: a POLISH-Q fix
        # or (WI-POSTGATE E) a narrow SECURITY loop fix uses no EXEC round
            self.state.setdefault('author_rounds', []).append(
                {'phase': phase, 'round': self.state[key], 'sequence': result['sequence']})
        if phase == 'PLAN':
            atomic_text(self.run_dir / 'plan.md', answer['body'].rstrip() + '\n')
            atomic_text(self.run_dir / f"plan-{self.state[key]:02d}.md", answer['body'].rstrip() + '\n')
            atomic_text(self.context / 'plan.md', answer['body'].rstrip() + '\n')
        self.state['delivered_review'] = ''
        # R1/R2 F5: a rejection repair is the persistent EXEC reviewer's (with the rejection notes) until it approves
        self.state['next'] = 'reviewer' if self.state.get('rejection_repair') else self._post_author_next()
        self.state.pop('pending_author_result_sequence', None)
        if (phase == 'EXEC' and self._host_mode() != 'off'
                and (failed := self._failed_host_record(git_snapshot(self.workspace)[0]))):
            self.state['next'] = 'reviewer'
            return self.hold(TEST_EVIDENCE_HOLD + f". The coordinator's host run {failed['id']} failed on this tree and the "
                             f"author changed nothing; log: {failed['log_evidence']}")
        if phase == 'PLAN' and self._fast_plan_draft(1):
            issue = self._fast_plan_issue(answer['body'])
            self.state['fast_plan'] = {'outcome': 'fallback' if issue else 'skipped',
                                       'reason': issue or 'small work item with a valid first draft'}
            if not issue and self._enter_exec_from_plan():
                return
        self.save()

    def _save_approval_manifest(self, kind: str) -> dict:
        """v3.8.1: the manifest (path -> hash) at an approval point, so a later change can be scoped to the paths it touched."""
        tree, manifest = git_snapshot(self.workspace)
        path = self.evidence / f'approval-{kind}-{tree}.json'
        atomic_json(path, manifest)
        return {'tree': tree, 'manifest_file': str(path)}

    @staticmethod
    def _approval_manifest(record) -> Optional[dict]:
        """The recorded approval manifest as a dict, or None (a state saved before v3.8.1, an unreadable or foreign file):
        None always means today's full replay, never a HOLD."""
        if not isinstance(record, dict) or not record.get('manifest_file') or not record.get('tree'):
            return None
        try:
            manifest = json.loads(Path(record['manifest_file']).read_text(encoding='utf-8'))
            digest = hashlib.sha256(json.dumps(manifest, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
            return dict(manifest) if digest == record['tree'] else None
        except (OSError, ValueError, TypeError):
            return None

    def _doc_path(self, path: str, value) -> bool:
        """v3.8.1: a path a docs-only change may touch: in the DOCS allowlist or DOCS-owned, and not in the DOCS HOLD set."""
        docs = {*self._docs_allowlist(), *self._docs_owned()}
        return path in docs and not worktree_lifecycle.docs_denied(path, value)

    def _post_author_next(self) -> str:
        """v3.8.1: after an EXEC author turn of a later epoch whose every change since the EXEC convergence is a docs path,
        only the fresh docs review runs ('docs-review'); anything else, or an older state, replays the reviewer ('reviewer')."""
        life = self.state.get('lifecycle')
        if not (worktree_lifecycle.is_worktree(self.state) and self.state['phase'] == 'EXEC' and life.get('stage') == 'EXEC'
                and not self.state['config'].get('review_report')):
            return 'reviewer'
        advisory = self.state.get('advisory_fix') or {}
        if life.get('security_fix') or life.get('writer_replay') or (   # WI-POSTGATE E: a narrow loop fix is the reviewer's
                advisory.get('state') == 'ran' and advisory.get('epoch') == life.get('epoch')):
            return 'reviewer'   # the advisory fix round and a writer replay keep their own chain back to POLISH-Q
        approved = self._approval_manifest(life.get('exec_convergence'))
        if approved is None or self.blocking_open_findings():   # R2 F5: an open EXEC blocker is the reviewer's to close
            return 'reviewer'
        tree, manifest = git_snapshot(self.workspace)
        current = dict(manifest)
        changed = worktree_lifecycle.manifest_delta(approved, current)
        if not changed or not all(self._doc_path(path, current.get(path)) for path in changed):
            life.pop('docs_only', None)
            return 'reviewer'
        life['docs_only'] = {'paths': changed, 'tree': tree}
        return 'docs-review'

    def _docs_capture_dir(self, request: dict) -> Path:
        return self.internal / 'docs' / request['request_id']

    def _docs_writer_route(self, tree: str, rows: list[dict]) -> None:
        """WI-GATE1: a docs review REVISE in DOCS goes back to a new docs writer attempt on the reviewed tree (the DOCS
        stage cap bounds it); EXEC is not reopened."""
        self.state['lifecycle'].update(candidate_oid=tree, docs_feedback=[row['id'] for row in rows],
                                       docs_candidate=self._save_approval_manifest('docs-candidate'))   # WI-DOCSFIX
        self.state['next'] = 'docs'

    def _docs_feedback_prompt(self) -> str:
        ids = set((self.state.get('lifecycle') or {}).get('docs_feedback') or [])
        rows = [row for row in self.state['finding_ledger'] if row['id'] in ids and row['status'] == 'open']
        if not rows:
            return ''
        return ('\n\nThe fresh docs review of the current documentation requested changes. Fix them in the documentation '
                'paths you may write; a fresh docs review checks them again:\n'
                + worktree_lifecycle.delivered_findings('docs-review', rows))

    def _docs_revise_rows(self) -> list[dict]:
        blocking = self.blocking_open_findings()   # WI-POSTGATE: a docs row never blocks the run, but the docs writer
        return [row for row in self.open_findings() if row.get('source') == 'docs-reviewer' and blocks_by_severity(row)
                and not row.get('out_of_delta')] or blocking   # still gets every docs row that would have

    def _writer_git_state(self) -> dict:
        """HEAD, its branch and the staged entries: what a lifecycle writer must not change (doc 6, D8)."""
        digest = lambda text: hashlib.sha256(text.encode()).hexdigest()
        return {'head': self._head_commit(), 'branch': self._git(['symbolic-ref', '-q', 'HEAD'], ok=(0, 1)).strip(),
                'index': digest(self._git(['ls-files', '--stage']))}   # tags/other refs are shared across worktrees

    def _recorded_lifecycle_writer(self, request: dict) -> Optional[dict]:
        life = self.state['lifecycle']
        base = life.get('writer_git') if life['pending'] == request else None
        return next((turn for turn in reversed(self.state['turns'])
                     if turn.get('role') == 'author' and turn.get('phase') == request['stage'] and not turn.get('error')
                     and not turn.get('discarded') and turn.get('sequence', 0) > base['sequence']
                     and isinstance(turn.get('answer'), dict)), None) if base else None

    def _require_writer_git_restored(self) -> None:
        # A recorded writer violation needs restoration before a moved HEAD can become a replan base.
        reason = self.state.get('hold_reason', '')
        base = (self.state.get('lifecycle') or {}).get('writer_git')
        if self.state.get('status') == 'HOLD' and base and WRITER_GIT_RESTORE in reason:
            if self._writer_git_state() != {key: base[key] for key in ('head', 'branch', 'index')}:
                raise WriterGitGuard(reason)

    def _check_lifecycle_writer_git(self, phase: str, base: dict, label: str, cause=None) -> None:
        if self._writer_git_state() != {key: base[key] for key in ('head', 'branch', 'index')}:
            for turn in self.state['turns']:
                if turn.get('phase') == phase and turn.get('sequence', 0) > base['sequence']:
                    turn.setdefault('discarded', 'git guard')
            self.save()
            raise WriterGitGuard(f'{label} {WRITER_GIT_RESTORE}'
                                 + (f' (the turn failed: {cause})' if cause else ''))

    def _lifecycle_writer(self, request: dict, label: str, prompt) -> dict:
        """A fresh author session in the live worktree that must leave HEAD, its branch and the index unchanged
        (D8). The git baseline is persisted per attempt; a recorded turn since it is reused, never re-dispatched."""
        life, phase = self.state['lifecycle'], request['stage']
        if life['pending'] != request:   # new attempt: persist the git baseline before anything runs
            life['writer_git'] = {**self._writer_git_state(), 'sequence': self.state['sequence']}
        self.state['lifecycle'] = lifecycle_spine.begin(life, request)   # replay-stable on retry
        self.save()
        base = self.state['lifecycle'].get('writer_git')
        if not base:
            raise RuntimeError(f'{phase} request is in flight without a recorded git baseline; inspect, then abort')
        def check_git(cause=None):
            self._check_lifecycle_writer_git(phase, base, label, cause)
        check_git()   # also after a crash, an uncertain turn or a HOLD: the baseline is the persisted one
        recorded = self._recorded_lifecycle_writer(request)
        try:
            result = ({'answer': recorded['answer'], 'snapshot': recorded['snapshot_after'], 'sequence': recorded['sequence'],
                       'role': 'author'} if recorded else
                      self.invoke('author', phase, prompt(), author_schema(), fresh=True))
        except WriterGitGuard:
            raise
        except RuntimeError as exc:   # INT-2b: D-EFF's author HEAD guard (or any failure) first: the W writer guard still names a git
            check_git(exc)            # change, with the original error, and discards the turn; otherwise the original error stands
            raise
        check_git()
        return result

    def _finish_operator_evidence(self) -> str:
        """FIELD (poker-tools, v3.7.1): the operator's records for this exact tree, so a finisher whose sandbox cannot run the
        configured test (a database that cannot start there) does not HOLD on a check the operator already ran. '' without one."""
        tree = git_snapshot(self.workspace)[0]
        block = opv.prompt_block(self, tree, atomic_json)
        notice = self._live_test_waiver_notice()
        return (block and self._with_record_rule(tree, block, FINISH_OPERATOR_TEST_RULE)) + (notice and '\n' + notice)

    def _specialist_operator_evidence(self, tree: str) -> str:
        """v3.8.4 (poker-tools runs 4c1e6a6d, fe39d674): the operator's records for the reviewed tree, plus the FINISH-style
        rule, so a specialist whose sandbox cannot start the configured test's database does not report that as a blocker.
        '' without one (prompt bytes unchanged)."""
        block = opv.prompt_block(self, tree, atomic_json)
        return block and self._with_record_rule(tree, block, SPECIALIST_OPERATOR_TEST_RULE)

    def _exec_author_operator_evidence(self) -> str:
        """v3.8.3 (poker-tools run 9156fede): the operator's records for this exact tree, so an EXEC author whose sandbox cannot
        run the configured test (a local database that cannot start there) does not HOLD again after the operator attached a
        passing run; the next review settles the test-failure row from the same record. '' without one (prompt bytes unchanged)."""
        tree = git_snapshot(self.workspace)[0]
        block = opv.prompt_block(self, tree, atomic_json).strip()
        return '\n'.join(filter(None, [block and self._with_record_rule(tree, block, EXEC_AUTHOR_OPERATOR_TEST_RULE),
                                       self._live_test_waiver_notice()]))

    def _with_record_rule(self, tree: str, block: str, rule: str) -> str:
        """The block, with the rule about a passing record unless every current record of this tree is a failed host run."""
        rows = [row for row in self.state.get('operator_verifications', [])
                if row['status'] == 'current' and row['tree_sha256'] == tree]
        if rows and all(row.get('actor') == 'coordinator' and row['exit_code'] != 0 and not self._record_inherited(row)
                        for row in rows):
            return block
        return block + '\n' + rule

    def worktree_finish_turn(self) -> None:
        """ADR-11 FINISH: a fresh author session in the live worktree; a tree change reopens EXEC review + gate."""
        request = worktree_lifecycle.stage_request(self.state['lifecycle'], 'finisher')
        result = self._lifecycle_writer(request, 'finisher', lambda: worktree_lifecycle.finish_prompt(
            (self.context / 'plan.md').read_text(encoding='utf-8'), self.args.test_command,
            ' '.join(filter(None, [self._docs_reserved_note(), LONG_COMMAND_RULE])),
            bool(self.state.get('review_only')), host_only=self._host_mode() == 'only')
            + self.operator_rulings_prompt('author') + self._finish_operator_evidence())   # V317-B3
        self.render(result, 'finisher', 'FINISH')
        answer = result['answer']
        receipt = {**request, 'status': 'HOLD' if answer['status'] == 'HOLD' else 'READY',
                   'output_oid': git_snapshot(self.workspace)[0], 'sequence': result['sequence']}   # the tree now, not as recorded
        self.state['lifecycle'] = worktree_lifecycle.after_finish(
            lifecycle_spine.complete(self.state['lifecycle'], receipt), receipt)
        self.state['lifecycle'].pop('writer_git', None)
        if answer['status'] == 'HOLD':
            self.hold('finisher: ' + answer['body'])
        elif self.state['lifecycle']['stage'] == 'EXEC':   # FINISH wrote: new convergence, the reviewer only (the gate ran once)
            self.state.update(phase='EXEC', next='reviewer', delivered_review='')   # R5: a FINISH write uses no EXEC round
        elif self.state['lifecycle'].get('security_fix'):   # WI-POSTGATE E: the narrow loop skips POLISH-Q and the full DOCS
            self.state['lifecycle']['stage'] = 'DOCS'
            self.state['next'] = 'docs-touchup'
        else:
            self.state['next'] = 'polish-q'
        self.save()

    def worktree_docs_turn(self) -> None:
        """ADR-11 DOCS: a fresh docs writer; its allowlisted writes get a fresh docs review with an observed test, a
        protected path HOLDs. WI-GATE1: the docs writer never reopens EXEC: its write outside the allowlist is rolled back
        to the pre-DOCS tree and recorded (HOLD only when the rollback fails), and a docs review REVISE goes back to the docs
        writer (bounded by the DOCS stage cap). WI-DOCSFIX: only the writer turn's own write is rolled back (WI-DOCSFIX2:
        an errored or discarded writer turn's too, before the re-dispatch); an operator edit outside the docs paths goes to
        the EXEC reviewer (_docs_operator_route), and past the DOCS cap one docs review of a tree no docs review has seen may
        run (_docs_beyond_cap)."""
        life, workspace = self.state['lifecycle'], self.workspace
        allow = set(self._docs_allowlist())
        request = worktree_lifecycle.stage_request(life, 'docs-writer')
        if (life['pending'] != request or life.get('docs_skip') == request['request_id']) and self._docs_writer_skip(request):
            return   # v3.8.1: nothing but docs changed since the DOCS approval: no second writer
        base_file = self.evidence / f"{request['request_id']}-docs-base.json"
        if life['pending'] != request:
            tree, manifest = git_snapshot(workspace)
            previous = next((row for row in reversed(life['receipts'])
                             if row.get('stage') == 'DOCS' and row.get('epoch') == life['epoch']), None)
            continued = (previous and previous['status'] == 'HOLD' and tree == previous['output_oid']
                         and all(path in allow and not worktree_lifecycle.docs_denied(path, dict(manifest).get(path))
                                 for path in previous['docs_paths']))
            operator_docs = []
            if tree != life['candidate_oid'] and not continued:   # WI-DOCSFIX: an operator change since DOCS was handed the tree
                expected = self._docs_candidate_manifest()
                if expected is None or (previous and previous['status'] == 'HOLD' and tree == previous['output_oid']):
                    raise RuntimeError('DOCS tree differs from the POLISH-Q-approved tree; restore it or abort')
                if self._docs_operator_route(expected, dict(manifest), tree):
                    return   # a change outside the docs paths: the EXEC reviewer
                operator_docs = worktree_lifecycle.manifest_delta(expected, dict(manifest))
                manifest = [list(item) for item in expected.items()]   # the base (its saved form): the writer's delta and
                # the docs review include the operator's doc edits
            if continued:
                try:
                    manifest = json.loads((self.evidence / f"{previous['request_id']}-docs-base.json").read_text(encoding='utf-8'))
                except (OSError, ValueError) as exc:
                    raise RuntimeError(f'DOCS base manifest is unreadable: {exc}; abort') from exc
            owned = {**self._docs_owned(), **(previous['docs_written'] if continued else {}), **dict.fromkeys(operator_docs)}
            if touched := sorted(set(self._changed_paths(deleted=True)) & allow - set(owned)):   # DOCS reviews its own entries again
                raise RuntimeError('the EXEC-reviewed change already touches docs allowlist paths: ' + ', '.join(touched) +
                                   '; abort, or rerun with those paths outside --docs-file/--docs-allowlist')
            if bad := sorted(path for path in allow if (workspace / path).is_dir() or   # the config-time invariant again:
                             (workspace / path).resolve() != Path(os.path.normpath(workspace / path))):   # no symlink on the path
                raise RuntimeError('a docs allowlist path is now a directory or reached through a symlink: ' +
                                   ', '.join(bad) + '; restore it or abort')   # the writer would write through it
            self._writer_capture(self._docs_capture_dir(request))   # WI-GATE1: the restore point of an outside write,
            atomic_json(base_file, manifest)   # taken first, so a saved base always has one
        try:   # bound to the POLISH-Q-approved tree before the writer runs
            base = json.loads(base_file.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise RuntimeError(f'DOCS base manifest is unreadable: {exc}; abort') from exc
        if hashlib.sha256(json.dumps(base, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest() != request['candidate_oid']:
            raise RuntimeError('DOCS base manifest differs from the POLISH-Q-approved tree; abort')
        def writer_prompt():   # called only for a dispatch, never for a reused recorded turn
            self._docs_budget()
            return (worktree_lifecycle.docs_prompt(self.state['config'].get('docs_file'), sorted(allow),
                                                   self.run_dir.name, self.workitem.read_text(encoding='utf-8'))
                    + self.operator_rulings_prompt('author') + self._docs_feedback_prompt()
                    + opv.prompt_block(self, git_snapshot(workspace)[0], atomic_json))
        recheck = False
        pending = self.state['lifecycle']['pending'] == request
        if not (pending and self._recorded_lifecycle_writer(request)):
            if pending and (git_base := self.state['lifecycle'].get('writer_git')):   # the git guard HOLD comes first
                self._check_lifecycle_writer_git('DOCS', git_base, 'docs writer')
                self._docs_failed_writer_rollback(request, dict(base), git_base['sequence'])   # WI-DOCSFIX2: before the operator check
            tree, manifest = git_snapshot(workspace)   # WI-DOCSFIX: an operator change at a DOCS HOLD, before any dispatch
            if self._docs_operator_route(dict(base), dict(manifest), tree, request):
                return
            changed = worktree_lifecycle.manifest_delta(dict(base), dict(manifest))   # docs paths only (operator route above)
            recheck = self._docs_beyond_cap(request, tree, 2, bool(changed or self._docs_owned()))   # WI-POSTGATE: a writer
            if recheck == 'spent':   # only with room for its review; no room and nothing unreviewed: on to SECURITY
                return self._docs_spent(request, changed)
        if recheck:
            if self.state['lifecycle']['pending'] != request:   # the git baseline a later writer attempt of this request needs
                self.state['lifecycle']['writer_git'] = {**self._writer_git_state(), 'sequence': self.state['sequence']}
                self.state['lifecycle'] = lifecycle_spine.begin(self.state['lifecycle'], request)
            self.state['lifecycle']['docs_recheck'] = {'request_id': request['request_id'], 'tree': tree}
            self.save()
            result, own, writer_before, writer_after = None, [], {}, {}
        else:
            result = self._lifecycle_writer(request, 'docs writer', writer_prompt)
            self.render(result, 'docs-writer', 'DOCS')
        sequence = result['sequence'] if result else None
        tree, manifest = git_snapshot(workspace)
        before, after = dict(base), dict(manifest)
        if result:
            writer_before, writer_after = self._docs_writer_manifests(sequence, before, after, tree)
            own = worktree_lifecycle.manifest_delta(writer_before, writer_after)   # what this writer turn itself changed
        # WI-DOCSFIX (AC1): only the writer's own outside write is rolled back, while it is still there and the capture (the
        # DOCS base) holds what the writer started from; anything else outside the docs paths is the operator's (EXEC below)
        outside = [path for path in own if path not in allow and after.get(path) != before.get(path)
                   and after.get(path) == writer_after.get(path) and writer_before.get(path) == before.get(path)]
        rollback_error = None
        if outside:   # WI-GATE1: DOCS never reopens EXEC; the outside write is put back to the pre-DOCS tree and recorded
            try:
                rolled_back = self._revert_paths(outside, self._docs_capture_dir(request), sequence, 'docs-outside')
                print('NOTE: the DOCS writer changed paths outside the docs allowlist; they were rolled back: '
                      + ', '.join(outside[:10]))
                self.progress('docs-rollback', paths=outside[:20])
            except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
                rollback_error = f'DOCS writer changed paths outside the docs allowlist ({", ".join(outside[:10])}) and the rollback failed: {exc}; restore them or abort'
            if not rollback_error:
                tree, manifest = git_snapshot(workspace)
                after = dict(manifest)
                if left := [path for path in outside if after.get(path) != before.get(path)]:
                    rollback_error = 'DOCS rollback left paths outside the docs allowlist changed: ' + ', '.join(left[:10]) + '; restore them or abort'
        if not rollback_error and self._docs_operator_route(before, after, tree, request, sequence,
                                                            exempt={path for path in own if path in allow}):
            return
        changed = worktree_lifecycle.manifest_delta(before, after)
        denied = [path for path in changed if worktree_lifecycle.docs_denied(path, after.get(path))]
        receipt = {**request, 'status': 'READY', 'output_oid': tree, 'sequence': sequence, 'docs_paths': changed,
                   'docs_written': {path: after.get(path) for path in changed if path in allow},
                   **({'rolled_back_outside': outside, 'rollback_diff': rolled_back} if outside and not rollback_error else {})}
        reason = '; '.join([*(['docs writer: ' + result['answer']['body']] if result and result['answer']['status'] == 'HOLD' else []),
                            *([rollback_error] if rollback_error else []),
                            *(['DOCS writer changed protected paths: ' + ', '.join(denied) + '; restore them or abort']
                              if denied else [])]) or None
        outside = [path for path in changed if path not in allow]   # empty unless the rollback failed (then the run HOLDs)
        if result and changed and not denied and not outside:   # v3.7.2: a docs-only change keeps the operator's records for the tree it left
            writer = next((turn for turn in self.state['turns'] if turn.get('sequence') == sequence), {})
            from_trees = {request['candidate_oid'], *([writer['snapshot_before']] if writer.get('snapshot_before') else [])}
            if carried := opv.carry_docs_only(self, from_trees, tree, changed, sequence, atomic_json):
                receipt['opv_carried'] = carried
                print(f"NOTE: {opv.actors(self, carried)} verification {', '.join(carried)} carried over to the DOCS tree "
                      f"(docs-only change: {', '.join(changed[:10])})")
        opv.void_stale(self, tree, atomic_json)   # any other change voids them, as after every author turn
        owned = self._docs_owned()
        revise = False
        if not reason and (changed or owned or recheck):   # every DOCS-written doc gets a fresh docs review
            if not recheck and (beyond := self._docs_beyond_cap(request, tree)) == 'spent':   # an unchanged, reviewed tree
                self._docs_spent(request, changed, sequence, {key: receipt[key] for key in (
                    'rolled_back_outside', 'rollback_diff', 'opv_carried') if key in receipt})   # the writer's audit records
                return
            if not recheck and beyond:
                recheck = True
                self.state['lifecycle']['docs_recheck'] = {'request_id': request['request_id'], 'tree': tree}
                self.save()
            review = self._docs_review_turn(tree, sorted({*changed, *owned}), recheck=recheck)
            if review.get('test_failure') or review.get('tree_changed'):
                return self._docs_host_route(receipt, tree, [*changed, *owned], review)
            if recheck and result is None:
                review['operator_recheck'] = True   # legacy marker for the route with no recorded writer
            receipt['review'] = review
            if recheck:
                receipt['sequence'] = receipt['sequence'] or review['sequence']
                receipt['writer_skipped'] = result is None
            revise = review['status'] != 'APPROVE'   # WI-GATE1: its findings go back to the docs writer
        if not reason and not revise and (blocking := self.blocking_open_findings()):
            reason = 'DOCS cannot advance with open blocking findings: ' + ', '.join(row['id'] for row in blocking)
        receipt['route'] = 'HOLD' if reason else 'DOCS' if revise else 'SECURITY'
        self.state['lifecycle'] = lifecycle_spine.complete(
            self.state['lifecycle'], {**receipt, 'status': 'HOLD' if reason else 'READY'})
        self.state['lifecycle'].pop('writer_git', None)
        self.state['lifecycle'].pop('docs_feedback', None)
        self.state['lifecycle'].pop('docs_recheck', None)
        if not reason:   # reviewed (SECURITY) or about to be (a docs writer fix): DOCS owns what it wrote (values: audit only)
            self.state['lifecycle']['docs_owned'] = {**self.state['lifecycle'].get('docs_owned', {}), **receipt['docs_written']}
        if reason:
            self.hold(reason)
        elif revise:
            self._docs_writer_route(tree, self._docs_revise_rows())
        else:
            self.state['lifecycle'].update(stage='SECURITY', candidate_oid=tree,   # SECURITY binds the DOCS output
                                           docs_approval=self._save_approval_manifest('docs'))
            self.state['next'] = 'security'
        self.save()

    def _docs_candidate_manifest(self) -> Optional[dict]:
        """WI-DOCSFIX: the manifest of the tree DOCS was handed (candidate_oid): the POLISH-Q approval, the tree a docs review
        REVISE handed back, or an earlier DOCS base of the same candidate. None (an older state) keeps today's refusal."""
        life = self.state['lifecycle']
        rows = [*life['receipts'], *([life['pending']] if life['pending'] else [])]
        records = [life.get('docs_candidate'), life.get('polish_approval'),
                   *({'tree': row['candidate_oid'], 'manifest_file': str(self.evidence / f"{row['request_id']}-docs-base.json")}
                     for row in rows if row.get('stage') == 'DOCS')]
        return next((manifest for record in records if isinstance(record, dict) and record.get('tree') == life['candidate_oid']
                     and (manifest := self._approval_manifest(record)) is not None), None)

    def _docs_writer_manifests(self, sequence: int, base: dict, current: dict, tree: str) -> tuple[dict, dict]:
        """WI-DOCSFIX (AC1): the docs writer turn's own before/after manifests (its evidence snapshots), so a rollback is
        measured against the tree the writer actually started from, not the DOCS base. Without readable snapshots: the
        DOCS base and the current tree when the tree is still the one the writer left, else nothing counts as the
        writer's own (a change outside the docs paths then goes to the EXEC reviewer, never to a rollback)."""
        turn = next(row for row in self.state['turns'] if row.get('sequence') == sequence)
        if (sides := self._docs_turn_manifests(turn)) is not None:
            return sides
        return (base, current) if turn.get('snapshot_after') == tree else ({}, {})

    def _docs_turn_manifests(self, turn: dict) -> Optional[tuple[dict, dict]]:
        """A docs writer turn's before/after manifests from its evidence snapshots; None when unreadable or not this turn's."""
        prefix = self.evidence / f"{turn['sequence']:03d}-docs-author"
        try:
            sides = [json.loads(prefix.with_suffix(f'.snapshot-{side}.json').read_text(encoding='utf-8'))
                     for side in ('before', 'after')]
            if [side.get('digest') for side in sides] == [turn.get('snapshot_before'), turn.get('snapshot_after')]:
                return dict(sides[0]['manifest']), dict(sides[1]['manifest'])
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return None

    def _docs_quota_retry(self, request: dict, since: int) -> None:
        base_file = self.evidence / f"{request['request_id']}-docs-base.json"
        base = dict(json.loads(base_file.read_text(encoding='utf-8')))
        self._docs_failed_writer_rollback(request, base, since)
        current = dict(git_snapshot(self.workspace)[1])
        allow = set(self._docs_allowlist())
        if any(path not in allow or worktree_lifecycle.docs_denied(path, current.get(path))
               for path in worktree_lifecycle.manifest_delta(base, current)):
            self.state.pop('rate_limit_wait', None)
            self.save()
            raise RuntimeError('workspace changed outside the DOCS allowlist during quota recovery; inspect it and resume')

    def _docs_failed_writer_rollback(self, request: dict, base: dict, since: int) -> None:
        """WI-DOCSFIX2 (AC2): before a docs writer is dispatched again, an outside-the-allowlist write by an errored or
        discarded docs writer turn of this request (timeout, unusable answer, git guard) is the writer's own, so it is rolled
        back as WI-GATE1 does, not taken for an operator edit. A path counts only when the turns' evidence snapshots chain
        from the DOCS base to the current content (judged per path); with any snapshot missing nothing is the writer's, and a
        path edited between or after the turns is not the writer's: _docs_operator_route sends such changes to the EXEC
        reviewer (an operator edit is never reverted). `since` is the sequence of this writer attempt's git baseline."""
        turns = [turn for turn in self.state['turns'] if turn.get('role') == 'author' and turn.get('phase') == 'DOCS'
                 and turn.get('sequence', 0) > since and (turn.get('error') or turn.get('discarded'))]
        left, uncertain = {}, set()   # path -> the content the failed writer turns left there
        for turn in turns:
            if (sides := self._docs_turn_manifests(turn)) is None:
                return
            before, after = sides
            for path in worktree_lifecycle.manifest_delta(before, after):
                if before.get(path) != left.get(path, base.get(path)):
                    uncertain.add(path)
                left[path] = after.get(path)
            rollback = turn.get('docs_rollback') or {}
            if rollback.get('request_id') == request['request_id']:
                for path in rollback['paths']:
                    left[path] = base.get(path)
        current = dict(git_snapshot(self.workspace)[1])
        allow = set(self._docs_allowlist())
        if not (paths := sorted(path for path, value in left.items() if path not in uncertain
                                and (path not in allow or worktree_lifecycle.docs_denied(path, value))
                                and current.get(path) == value != base.get(path))):
            return
        try:
            diff = self._revert_paths(paths, self._docs_capture_dir(request), turns[-1]['sequence'], 'docs-failed-writer')
        except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
            raise RuntimeError(f'a failed DOCS writer turn changed paths outside the docs allowlist ({", ".join(paths[:10])}) '
                               f'and the rollback failed: {exc}; restore them or abort') from exc
        print('NOTE: a failed DOCS writer turn changed paths outside the docs allowlist; they were rolled back: '
              + ', '.join(paths[:10]))
        failed = turns[-1]
        failed['docs_rollback'] = {'request_id': request['request_id'], 'paths': paths, 'diff': diff}
        atomic_json(self.evidence / f"{failed['sequence']:03d}-docs-author.receipt.json", failed)
        self.save()
        self.progress('docs-rollback', paths=paths[:20], diff=diff)

    def _docs_operator_route(self, base: dict, current: dict, tree: str, request: Optional[dict] = None,
                             sequence: Optional[int] = None, exempt=frozenset()) -> bool:
        """WI-DOCSFIX (AC2): a change since the DOCS base on a path the DOCS writer may not edit (code, outside the docs
        allowlist or in the DOCS HOLD set) that the docs writer did not make is the operator's: it is never rolled back and
        never accepted by DOCS. EXEC review runs again (stage EXEC, a new epoch, the reviewer), as for the docs-only fix
        route with another open blocker; the docs allowlist paths changed since the base are owned by the next DOCS pass,
        which reviews them. A pending DOCS request is closed with route EXEC. False when there is no such change."""
        allow = set(self._docs_allowlist())
        delta = worktree_lifecycle.manifest_delta(base, current)
        paths = [path for path in delta if path not in exempt and
                 (path not in allow or worktree_lifecycle.docs_denied(path, current.get(path)))]
        if not paths:
            return False
        written = {path: current.get(path) for path in delta if path in allow}
        life = self.state['lifecycle']
        if request is not None and life['pending'] == request:
            life = lifecycle_spine.complete(life, {**request, 'status': 'READY', 'output_oid': tree, 'sequence': sequence,
                                                   'docs_paths': delta, 'docs_written': written, 'operator_paths': paths,
                                                   'route': 'EXEC'})
        for key in ('writer_git', 'docs_feedback', 'docs_recheck'):
            life.pop(key, None)
        life['docs_owned'] = {**life.get('docs_owned', {}), **written}
        self.state['lifecycle'] = {**life, 'stage': 'EXEC', 'epoch': life['epoch'] + 1, 'candidate_oid': None}
        self.state.update(phase='EXEC', next='reviewer', delivered_review='')
        self.save()
        print('NOTE: the workspace changed outside the docs paths since the DOCS stage began (' + ', '.join(paths[:10]) +
              '); these paths are preserved for EXEC review, then FINISH..SECURITY run again')
        self.progress('docs-operator-change', paths=paths[:20])
        return True

    def _docs_host_route(self, receipt: dict, tree: str, paths, review: dict) -> None:
        """Leave DOCS for EXEC (a new epoch): a failed host run goes to the author, never to the docs writer; a tree that
        changed during the wait goes to the reviewer. DOCS keeps the allowlist paths it wrote or had under review, so the
        author may repair them and the next DOCS pass accepts them."""
        manifest, allow = dict(git_snapshot(self.workspace)[1]), set(self._docs_allowlist())
        written = {**receipt.get('docs_written', {}), **{path: manifest.get(path) for path in paths if path in allow}}
        life = lifecycle_spine.complete(self.state['lifecycle'], {
            **receipt, 'status': 'READY', 'output_oid': tree, 'docs_written': written, 'route': 'EXEC',
            'review': {key: value for key, value in review.items() if key not in ('test_failure', 'tree_changed')}})
        for key in ('writer_git', 'docs_feedback', 'docs_recheck', 'docs_skip', 'docs_only'):
            life.pop(key, None)
        life['docs_owned'] = {**life.get('docs_owned', {}), **written}
        self.state['lifecycle'] = {**life, 'stage': 'EXEC', 'epoch': life['epoch'] + 1, 'candidate_oid': None}
        if review.get('test_failure'):
            return self._route_host_failure(review['test_failure'], review['sequence'])
        self.state.update(phase='EXEC', next='reviewer', pending_reviewer_result_sequence=None, delivered_review='')
        self.save()

    def _docs_beyond_cap(self, request: dict, tree: str, need: int = 1, docs: bool = True):
        """WI-DOCSFIX (AC3): False while the DOCS cap has room for the next `need` calls (WI-POSTGATE: a docs writer needs 2,
        itself and its review). Beyond it, no docs writer runs, but one docs review of a tree with docs to review that no
        docs review has seen may (once per tree; a replay of that recheck, marked by docs_recheck, continues it): an
        operator-changed tree, or the output of a docs writer recorded on the last DOCS slot (a v3.16.x state). Otherwise
        'spent' (WI-POSTGATE D): DOCS moves on to SECURITY with its open rows (_docs_spent) instead of the budget HOLD."""
        replay = self.state['lifecycle'].get('docs_recheck') == {'request_id': request['request_id'], 'tree': tree}
        if not replay and self._stage_calls('DOCS') + need <= self._worktree_run_cap('DOCS'):
            return False
        reviewed = any(turn.get('role') == 'reviewer' and turn.get('phase') == 'DOCS' and not turn.get('error')
                       and turn.get('snapshot_before') == tree for turn in self.state['turns'])
        if not replay and (reviewed or not docs):
            return 'spent'
        self._require_polish_invocations(1, 'the DOCS recheck')
        print(f'NOTE: the DOCS budget has no room for a docs writer; one docs review of the unreviewed tree {tree[:12]} runs')
        return True

    def _docs_spent(self, request: dict, paths: list[str], sequence: Optional[int] = None,
                    audit: Optional[dict] = None) -> None:
        """WI-POSTGATE D: the DOCS budget is spent. DOCS completes its request READY with route SECURITY, budget_spent and
        the open docs rows it leaves (leftover: reported for the owner's decision, never a HOLD), and SECURITY binds the tree.
        `paths`: the docs paths changed since the DOCS base. Callers reach it only without an outside or protected change
        (the operator route, the rollback and the protected-path HOLDs come first), so integrity HOLDs are unchanged.
        `audit`: a docs writer's rollback and carried-verification records, kept in the receipt."""
        tree, manifest = git_snapshot(self.workspace)
        current, allow = dict(manifest), set(self._docs_allowlist())
        life = self.state['lifecycle']
        if life['pending'] != request:
            life = lifecycle_spine.begin(life, request)
        leftover = [row['id'] for row in self.open_findings() if row.get('source') == 'docs-reviewer']
        written = {path: current.get(path) for path in paths if path in allow}
        reviewed = any(row.get('stage') == 'DOCS' and row.get('output_oid') == tree
                       and (row.get('review') or {}).get('status') in ('APPROVE', 'REVISE')
                       for row in life['receipts'])
        life = lifecycle_spine.complete(life, {**request, 'status': 'READY', 'output_oid': tree, 'sequence': sequence,
                                               'docs_paths': list(paths), 'docs_written': written, 'route': 'SECURITY',
                                               'budget_spent': True, 'leftover': leftover,
                                               **({'unreviewed_docs': sorted(paths)} if paths and not reviewed else {}), **(audit or {})})
        for key in ('writer_git', 'docs_feedback', 'docs_recheck', 'docs_skip', 'docs_only'):
            life.pop(key, None)
        life['docs_owned'] = {**life.get('docs_owned', {}), **written}
        self.state['lifecycle'] = life
        opv.void_stale(self, tree, atomic_json)
        life.update(stage='SECURITY', candidate_oid=tree, docs_approval=self._save_approval_manifest('docs'))
        self.state['next'] = 'security'
        self.save()
        print('NOTE: the DOCS budget is spent; DOCS moves on to SECURITY' + (
            ' with open docs findings for your decision: ' + ', '.join(leftover) if leftover else ''))
        self.progress('docs-budget-spent', leftover=leftover[:20])

    def _docs_writer_skip(self, request: dict) -> bool:
        """v3.8.1 DOCS skip: when no non-doc path changed since the last DOCS approval, the writer is not dispatched again:
        changed docs get the fresh docs review only, and an unchanged tree goes straight to SECURITY. False (an older state,
        an earlier DOCS HOLD in this epoch, a code change) keeps today's writer path."""
        life = self.state['lifecycle']
        replaying = life.get('docs_skip') == request['request_id'] and life['pending'] == request
        if life.get('docs_feedback') and not replaying:   # WI-GATE1: a docs review REVISE waits for the docs writer
            return False
        approved = self._approval_manifest(life.get('docs_approval'))
        previous = next((row for row in reversed(life['receipts'])
                         if row.get('stage') == 'DOCS' and row.get('epoch') == life['epoch']), None)
        if not replaying and (approved is None or (previous and previous.get('status') == 'HOLD')):
            return False
        tree, manifest = git_snapshot(self.workspace)
        if tree != life['candidate_oid']:
            if replaying:
                raise RuntimeError('DOCS tree differs from the POLISH-Q-approved tree; restore it or abort')
            return False
        current = dict(manifest)
        changed = worktree_lifecycle.manifest_delta(approved or {}, current) if approved is not None else []
        if not all(self._doc_path(path, current.get(path)) for path in changed):
            if replaying:
                raise RuntimeError('DOCS tree differs from the POLISH-Q-approved tree; restore it or abort')
            return False
        self.state['lifecycle'] = lifecycle_spine.begin(life, request)
        self.state['lifecycle']['docs_skip'] = request['request_id']
        self.save()
        receipt = {**request, 'status': 'READY', 'output_oid': tree, 'sequence': None, 'docs_paths': changed,
                   'docs_written': {}, 'writer_skipped': True}
        review = None
        if changed:   # the reviewed docs changed since the approval: a fresh docs review of exactly this tree
            try:
                review = receipt['review'] = self._docs_review_turn(tree, sorted({*changed, *self._docs_owned()}))
            except DocsBudgetSpent:   # WI-POSTGATE D: docs paths only (checked above): on to SECURITY, no HOLD
                self._docs_spent(request, changed)
                return True
            receipt['sequence'] = review['sequence']
            if review.get('test_failure') or review.get('tree_changed'):
                self._docs_host_route(receipt, tree, changed, review)
                return True
        revise = bool(review) and review['status'] != 'APPROVE'
        reason = (None if revise or not (blocking := self.blocking_open_findings()) else
                  'DOCS cannot advance with open blocking findings: ' + ', '.join(row['id'] for row in blocking))
        receipt['route'] = 'HOLD' if reason else 'DOCS' if revise else 'SECURITY'
        self.state['lifecycle'] = lifecycle_spine.complete(self.state['lifecycle'],
                                                           {**receipt, 'status': 'HOLD' if reason else 'READY'})
        self.state['lifecycle'].pop('docs_skip', None)
        if reason:
            self.hold(reason)
        elif revise:
            self._docs_writer_route(tree, self._docs_revise_rows())
        else:
            self.state['lifecycle'].update(stage='SECURITY', candidate_oid=tree,
                                           docs_approval=self._save_approval_manifest('docs'))
            self.state['next'] = 'security'
        self.save()
        return True

    def worktree_docs_review_only_turn(self) -> None:
        """v3.8.1 docs-only fix: an EXEC author change that touched only docs paths since the EXEC convergence skips the
        reviewer, shadow, gate, FINISH and POLISH-Q: the fresh docs review runs on that tree; APPROVE goes to SECURITY,
        REVISE to the DOCS writer (WI-GATE1 R1 F5), and any other open blocker replays EXEC in full. A rejection fix never
        takes this route (author_turn sends it to the reviewer)."""
        life = self.state['lifecycle']
        scope = life.get('docs_only') or {}
        tree = git_snapshot(self.workspace)[0]
        if life.get('stage') == 'EXEC':
            if not scope.get('paths') or tree != scope.get('tree'):   # the tree moved after the author turn: full replay
                life.pop('docs_only', None)
                self.state['next'] = 'reviewer'
                self.save()
                return
            life.update(stage='DOCS', candidate_oid=tree)
            self.save()
        elif tree != life.get('candidate_oid'):
            raise RuntimeError('DOCS tree differs from the tree the docs-only fix left; restore it or abort')
        paths = scope['paths']
        request = worktree_lifecycle.stage_request(self.state['lifecycle'], 'docs-reviewer')
        self.state['lifecycle'] = lifecycle_spine.begin(self.state['lifecycle'], request)
        self.save()
        try:
            review = self._docs_review_turn(tree, sorted({*paths, *self._docs_owned()}))
        except DocsBudgetSpent:   # WI-POSTGATE D: a docs-only change (scope): on to SECURITY, no HOLD; another role's
            if self.blocking_open_findings():   # open blocker keeps today's HOLD (it needs the EXEC reviewer, not DOCS)
                raise
            return self._docs_spent(request, paths)
        if review.get('test_failure') or review.get('tree_changed'):
            return self._docs_host_route({**request, 'status': 'READY', 'output_oid': tree, 'sequence': review['sequence'],
                                                  'docs_paths': paths, 'docs_written': {}, 'docs_only': True}, tree, paths, review)
        blocking = self.blocking_open_findings()
        route = ('DOCS' if review['status'] != 'APPROVE' else 'EXEC' if blocking else 'SECURITY')
        self.state['lifecycle'] = lifecycle_spine.complete(self.state['lifecycle'], {
            **request, 'status': 'READY', 'output_oid': tree, 'sequence': review['sequence'], 'docs_paths': paths,
            'docs_written': {}, 'docs_only': True, 'review': review, 'route': route})
        self.state['lifecycle'].pop('docs_only', None)
        if review['status'] != 'APPROVE':
            self._docs_writer_route(tree, self._docs_revise_rows())
        elif blocking:   # another role's blocker is open: the EXEC reviewer again
            life = self.state['lifecycle']
            self.state['lifecycle'] = {**life, 'stage': 'EXEC', 'epoch': life['epoch'] + 1, 'candidate_oid': None}
            self.state.update(phase='EXEC', next='reviewer', delivered_review='')
        else:
            allow = set(self._docs_allowlist())
            manifest = dict(git_snapshot(self.workspace)[1])
            life = self.state['lifecycle']
            life['docs_owned'] = {**life.get('docs_owned', {}), **{path: manifest.get(path) for path in paths if path in allow}}
            opv.void_stale(self, tree, atomic_json)   # records were carried at the author turn (_carry_docs_only_author)
            life.update(stage='SECURITY', candidate_oid=tree, docs_approval=self._save_approval_manifest('docs'))
            self.state['next'] = 'security'
        self.save()

    def _docs_review_turn(self, tree: str, paths: list[str], recheck: bool = False) -> dict:
        """Fresh docs reviewer over the full diff (a reviewer-only fast replay). A HOLD, an unusable review
        or a missing observed test raises before the DOCS receipt, so resume reuses the writer and reviews again.
        recheck (WI-DOCSFIX): the one review _docs_beyond_cap allows past the DOCS cap.
        v3.8.1: it disposes the open docs rows no other role owns (fixed, withdrawn or still_open), so a docs fix the
        EXEC author made is closed here without the EXEC reviewer."""
        owned = [row for row in self.open_findings() if row.get('source') == 'docs-reviewer' and not row.get('owner_role')]
        self.materialize_review_context()
        prompt = ('Role: docs reviewer, fresh. Phase: DOCS.\n'
                  f'Review the documentation of {self._change_noun("this uncommitted change")} against the full diff: '
                  'the docs must describe the implemented behavior, APIs and logic accurately, and the '
                  'changed code comments must match the code. A false or unsupported statement written by the DOCS stage '
                  '(in the paths listed below as Documentation written by the DOCS stage) is at least MAJOR. '
                  'Any claimed test, check or result that does not exist is also at least MAJOR, regardless of who '
                  'wrote it. Judge other inaccurate documentation with normal severity judgement. '
                  'A document that states false behavior a user would act on is category correctness; wording, style, '
                  'completeness and changelog phrasing are category other: reported, never a blocker, kept for the BACKLOG. '
                  'Do not modify any file. Documentation written by the '
                  'DOCS stage: ' + ', '.join(paths) + '\n' + self._review_protocol(self._changed_paths()) + '\n' +
                  self._test_instruction(tree) + '\n' + MISSING_HOST_TEST_RULE + '\n' +
                  (worktree_lifecycle.owned_ledger(owned) + 'Close an open docs row as fixed only when the current tree '
                   'fixes it; a row the tree does not fix stays still_open.\n' if owned else '') +
                  'Return only JSON matching the supplied schema.' + opv.prompt_block(self, tree, atomic_json) +
                  self.operator_rulings_prompt('fresh'))
        if not recheck:
            self._docs_budget()
        result = self.invoke('reviewer', 'DOCS', prompt, review_schema(scoped=bool(self._usage_context())), fresh=True)
        turn = next(t for t in self.state['turns'] if t['sequence'] == result['sequence'])
        if turn.get('snapshot_before') != tree:
            raise RuntimeError('docs reviewer reviewed a tree other than the one under review')
        answer = self._stage_review_answer(result['answer'], 'docs-reviewer')
        findings = worktree_lifecycle.normalized_findings('docs-reviewer', answer['full_review'], 'docs reviewer')
        if answer['status'] == 'HOLD' or (answer['status'] != 'APPROVE' and not findings and not any(
                row.get('disposition') == 'still_open' for row in answer.get('prior_findings') or [])):
            raise RuntimeError(unusable_review('docs reviewer', answer) + '; resume reviews again')
        manifest = dict(git_snapshot(self.workspace)[1])   # R1 F6: a path the DOCS writer cannot edit is no DOCS repair
        backlog = [row for row in findings if row.get('file') and not self._doc_path(row['file'], manifest.get(row['file']))]
        findings = [row for row in findings if row not in backlog]
        blocking = [row for row in findings if blocks_by_severity(row)]   # v3.8.1: the security tag alone does not block
        proof = self._test_proof(tree, turn, result=result)
        host_mode, host_failed, demanded = self._host_mode(), [], True
        if host_mode != 'off':
            disposed = {item.get('id') for item in answer.get('prior_findings') or []
                        if item.get('disposition') in ('fixed', 'withdrawn')} & {row['id'] for row in owned}
            demanded = not blocking and not any(row['source'] != 'test-failure' and row['id'] not in disposed
                                                for row in self.blocking_open_findings())   # H5
            if demanded and not proof:
                try:
                    proof, host_failed = self._host_evidence(tree, result, DOCS_TEST_SHORTFALL, current=turn, check_blocking=False)
                except HostTestTreeChanged as exc:
                    print(f'NOTE: {exc}')
                    return {'sequence': result['sequence'], 'status': 'REVISE', 'tree_changed': True, 'finding_ids': []}
        unproven = demanded and not proof and not host_failed
        if owned:
            ledger = copy.deepcopy(self.state['finding_ledger'])
            try:
                if missing := self.apply_dispositions(answer.get('prior_findings') or [], result['sequence'],
                                                      [row['id'] for row in owned], None, validate_only=unproven):
                    raise RuntimeError(', '.join(missing))
            except (RuntimeError, ValueError) as exc:
                self.state['finding_ledger'] = ledger   # a malformed answer leaves no partial disposition
                raise RuntimeError(f'docs reviewer omitted dispositions for open docs rows ({exc}); resume reviews again') from exc
        self._save_test_evidence(turn, proof, validated=True)
        if unproven:
            cause, unfinished = configured_test_shortfall(answer.get('observed_commands', []), self.args.test_command)
            raise RuntimeError(DOCS_TEST_SHORTFALL
                               + (cause or (' (the configured test was not observed to completion: no exit status when the '
                                              'turn ended)' if unfinished else '')) + '; resume reviews again')
        if proof and host_mode != 'off':   # a passing run of this tree, whoever ran it
            self._close_test_failures(result['sequence'], 'a passing run of the configured test on this tree')
        self.record_findings('docs-reviewer', 'DOCS', result['sequence'], findings)   # the EXEC reviewer or the next docs review disposes them
        self.add_run_backlog('docs-reviewer', 'DOCS', result['sequence'], backlog)
        self.render({**result, 'answer': answer}, 'docs-reviewer', 'DOCS')
        still = [row for row in self.open_findings() if row['id'] in {item['id'] for item in owned} and blocks_by_severity(row)]
        return {'sequence': result['sequence'], 'status': 'REVISE' if blocking or still or host_failed else 'APPROVE',
                **({'test_failure': host_failed} if host_failed else {}), 'observed_test': self._observed_test(answer),
                'finding_ids': [row['id'] for row in self.state['finding_ledger']
                                if row.get('source') == 'docs-reviewer' and row.get('origin_round') == result['sequence']],
                **({'budget_recheck': True} if recheck else {}), **self._test_provenance(proof, result['sequence'])}

    def _record_round_split(self, phase: str, trigger: str, sequence: int, rows: list[dict], scope: str,
                            **audit) -> None:
        splits = self.state.setdefault('round_splits', {})
        if phase in splits:
            return
        run_identity = uuid.uuid5(uuid.UUID(self.state['item_uuid']), str(self.run_dir)).hex[:12]
        target = f'WI-{phase}-{run_identity}'
        ids = [row['id'] for row in rows]
        gate_ids = [item for item in self.state.get('gate_fail_items', []) if item['id'] in ids]
        gate_record = (' Gate FAIL. ' + ' '.join(gate_item_text(item) for item in gate_ids)) if gate_ids else ''
        finding_details = ' '.join(f"{row['id']} {row['summary']}. {row['failure_scenario']}"
                                   for row in review_report.risk_first(rows))   # as the delivery report orders them
        summary = f'{target} — auto-split by rule. Scope and verification: {scope}.'
        if finding_details or gate_record:
            summary += f' Finding IDs and repair evidence: {finding_details}{gate_record}'
        splits[phase] = dict(phase=phase, trigger=trigger, sequence=sequence, target=target, ids=ids,
                             scope=scope, summary=' '.join(summary.split()), **audit)
        self.state.setdefault('backlog', []).append({
            'source': 'auto-split by rule', 'phase': phase, 'sequence': sequence, 'id': target,
            'severity': '', 'file': '', 'summary': splits[phase]['summary'], 'failure_scenario': ''})
        for row in rows:
            row['status'] = 'withdrawn'
            row['status_history'].append({'round': sequence, 'status': 'withdrawn', 'actor': 'coordinator',
                                          'reason': 'auto-split by rule', 'evidence': f'auto-split by rule → {target}'})

    def _render_round_splits(self) -> None:
        if (proposal := self.state.get('reduced_plan')) and proposal.get('status') == 'approved':
            atomic_text(self.run_dir / 'plan-reduced.md', proposal['plan'] + '\n')
            atomic_text(self.run_dir / 'plan.md', proposal['plan'] + '\n')
            if not (self.context / 'plan.md').is_file() or not (self.context / 'workitem.md').is_file():
                self._materialize_reduced_plan()
        self._write_run_backlog()
        self.write_ledger()
        self.write_open_findings()

    def add_run_backlog(self, source: str, phase: str, sequence: int, rows: list[dict],
                        note: str = 'observation(s) on paths the stage cannot edit', *, publish: bool = True) -> None:
        """WI-GATE1 R1 F6 / S3: non-blocking rows kept for later: the state's `backlog` list and backlog.md in the run dir;
        accept carries them to the repository BACKLOG.md (_append_repo_backlog). Never a repair. A row may name its own
        source, phase, origin round and ledger id (the open non-blocking ledger rows at DONE)."""
        entries = self.state.setdefault('backlog', [])
        known = {(row['source'], row['file'], row['summary']): row for row in entries}
        added, updated = [], False
        for row in rows:
            entry = {'source': row.get('source') or source, 'phase': row.get('phase') or phase,
                     'sequence': row.get('origin_round', sequence), 'severity': str(row.get('severity', '')).upper(),
                     'file': row.get('file', ''), 'summary': str(row.get('summary', '')),
                     'failure_scenario': str(row.get('failure_scenario', '')),
                     **({'id': row['id']} if row.get('id') else {}), **({'category': row['category']} if row.get('category') else {}),
                     **({'advisory_reason': row['advisory_reason']} if row.get('advisory_reason') else {}),
                     **({'priority': 'P1'} if self._post_gate_class(row) == 'decide' else {})}   # WI-POSTGATE F: owner decision
            if (kept := known.get((entry['source'], entry['file'], entry['summary']))) is None:
                known[(entry['source'], entry['file'], entry['summary'])] = entry
                entries.append(entry)
                added.append(entry)
            else:
                if entry.get('id') and entry['id'] not in (kept.get('id'), *kept.get('ids', ())):
                    updated = True
                    kept.setdefault('ids', []).append(entry['id'])   # WI-POSTFIX F022: accept writes it while any id is open
                if entry.get('priority') == 'P1' and kept.get('priority') != 'P1':
                    kept['priority'], updated = 'P1', True   # v3.18.2: an owner-decision duplicate lands under ## P1 at accept
        if not (added or updated) or not publish:
            return
        self._write_run_backlog()
        if added:
            print(f"NOTE: {len(added)} {source} {note} went to the run backlog "
                  f"({self.run_dir / 'backlog.md'}): " + ', '.join(row.get('id') or row['file'] for row in added[:10]))

    def _write_run_backlog(self) -> None:
        entries = self.state['backlog']
        atomic_text(self.run_dir / 'backlog.md', '# Run backlog (non-blocking)\n\n' + ''.join(
            f"- {'[P1] ' if row.get('priority') == 'P1' else ''}[{row['source']} {row['phase']} #{row['sequence']}] " + (
                ', '.join([row['id'], *row.get('ids', ())]) + ' ' if row.get('id') and row['source'] != 'auto-split by rule' else '')
            + f"{row['severity']} {row['file']}: {row['summary']}"
            + (f" ({row['failure_scenario']})" if row['failure_scenario'] else '')
            + (f" [{row['advisory_reason']}]" if row.get('advisory_reason') else '') + '\n' for row in entries))

    def _backlog_open_nonblocking(self) -> None:
        """WI-GATE1 S3: every non-blocking row still open at DONE (or at an accept) is listed in the run backlog."""
        if 'finding_ledger' not in self.state:   # a state without a ledger has no rows
            return
        self.add_run_backlog('ledger', 'DONE', self.state.get('sequence', 0), self.nonblocking_open_findings(),
                             'non-blocking open finding(s)')

    def _repo_backlog_plan(self) -> Optional[dict]:
        """WI-GATE1 S3 (owner Q1): at accept, the run backlog goes to the workspace BACKLOG.md (created with a '## P2' heading
        when missing), one line per row; a line already there is not written again (a replayed accept). WI-POSTGATE: only
        rows still open in the ledger at accept (any of the ledger ids a de-duplicated row stands for, or none) are written,
        the owner-decision rows under '## P1'
        and the others under '## P2', each section created before '## Done…' when missing (backlog_insert). Returns {path, text, rows} (the whole new text), or None. S3 R2 F4: a BACKLOG.md that is a symbolic
        link, not a regular file, or ignored by git is never written; the rows stay in the run backlog (state repo_backlog
        records why)."""
        self._backlog_open_nonblocking()
        status = {row['id']: row.get('status') for row in self.state.get('finding_ledger') or []}
        entries = [row for row in self.state.get('backlog') or []   # WI-POSTGATE: only rows still open at accept
                   if any(status.get(key, 'open') == 'open' for key in (row.get('id'), *row.get('ids', ())))]
        if not entries:
            return None
        tracked = self._git_names(['ls-files', '-z', '--', ':(icase,literal)BACKLOG.md'])
        name = 'BACKLOG.md' if 'BACKLOG.md' in tracked else next(iter(tracked), 'BACKLOG.md')
        path = self.workspace / name
        retained = ((self.state.get('replan') or {}).get('scope') or {}).get('excluded', [])
        problem = ('the operator retained this file outside the delivery' if name in retained else
                   'it is a symbolic link' if path.is_symlink() else
                   'it is not a regular file' if path.exists() and not path.is_file() else
                   'git ignores it' if self._git(['check-ignore', '--', name], ok=(0, 1)).strip() else None)
        if problem:
            self.state['repo_backlog'] = {'path': str(path), 'rows': 0, 'skipped': problem,
                                          'run_backlog': str(self.run_dir / 'backlog.md')}
            return None
        text = path.read_bytes().decode('utf-8') if path.is_file() else ''
        today = datetime.now().astimezone().strftime('%Y-%m-%d')
        lines = {'P1': [], 'P2': []}
        for row in entries:
            priority = 'P1' if row.get('priority') == 'P1' else 'P2'
            head = (f"- {'[P1 needs owner decision] ' if priority == 'P1' else ''}"
                    f"{' '.join(row['summary'].split())} (review-loop run {self.run_dir.name}"
                    + (f", {row['file']}" if row['file'] else '') + ')')
            if head not in text and head not in lines[priority]:
                lines[priority].append(head)
        if not any(lines.values()):
            return None
        text = text or '# Backlog\n\n## P2\n\n'
        for priority, heads in lines.items():
            if heads:
                text = backlog_insert(text, priority, [f'{line} (added {today})\n' for line in heads])
        return {'path': str(path), 'text': text, 'rows': sum(map(len, lines.values()))}

    def _append_repo_backlog(self, intent=None) -> bool:
        """An accept without a commit: the planned BACKLOG.md text is written to the working tree. Returns True when it was."""
        plan = self._repo_backlog_plan()
        if plan is None:
            return False
        if intent and (self.state.get('replan') or {}).get('scope'):
            atomic_json(self.evidence / 'scoped-backlog.json', {'intent': intent, 'backlog': plan})
        atomic_text(Path(plan['path']), plan['text'])
        self.state['repo_backlog'] = {'path': plan['path'], 'rows': plan['rows']}
        return True

    def _repo_backlog_note(self, committed: bool) -> Optional[str]:
        backlog = self.state.get('repo_backlog')
        if not backlog:
            return None
        if backlog.get('skipped'):
            return (f"NOTE: the non-blocking findings were not written to {backlog['path']} ({backlog['skipped']}); they "
                    f"stay in {backlog['run_backlog']}")
        return (f"NOTE: {backlog['rows']} non-blocking finding(s) appended to {backlog['path']} "
                + ('in the accepted commit' if committed else 'in the working tree (not committed)'))

    def _tree_is_intent_plus_backlog(self, intent: dict, journal: dict, *, normalize_missing=False) -> bool:
        """S3 R2 F3: a replayed accept also takes the tree whose only difference from the accepted one is the journaled
        BACKLOG.md text (written after the journal, before the ref moved)."""
        backlog = journal.get('backlog')
        if not backlog:
            return False
        path = Path(backlog['path'])
        if path.is_symlink() or not path.is_file():
            return False
        name = path.relative_to(self.workspace).as_posix()
        rest = lambda snapshot: [list(entry) for entry in snapshot if entry[0] != name
                                 and (not normalize_missing or entry[1] != 'missing')]
        return (path.read_bytes() == backlog['text'].encode('utf-8')
                and rest(git_snapshot(self.workspace)[1]) == rest(intent['tree_snapshot']))

    def _redispatch_budget(self, phase: str, voided: Exception) -> None:
        """INT-2c: a W read-only re-dispatch counts against its stage cap like any dispatch (the callers check room for their
        own dispatches only); one that does not fit holds with the workspace already restored. Each stage counts as its caller
        does: DOCS/SECURITY every row of the phase, POLISH-Q the counted ones (polish_calls, reconciled only after invoke).
        The evidence-contract retry after a re-dispatch is not checked, so one invoke may still pass the cap by one; the
        caller's next check refuses and max_invocations bounds the run."""
        if phase not in ('POLISH-Q', 'DOCS', 'SECURITY') or not worktree_lifecycle.is_worktree(self.state): return
        rows = [row for row in [*self.state['turns'], *self.state.get('spawn_failures', [])] if row.get('phase') == phase]
        used = sum(row.get('invocation_budget_counted') is not False for row in rows) if phase == 'POLISH-Q' else self._stage_calls(phase)
        if used + 1 > self._worktree_run_cap(phase) and not (phase == 'SECURITY' and self._security_review_fits()):
            way_out = 'change the workspace and resume (one more SECURITY review), or abort' if phase == 'SECURITY' else 'abort'
            raise RuntimeError(f'{phase} budget has no room to re-dispatch the void turn ({voided}); {way_out}') from voided

    def _stage_calls(self, phase: str) -> int:
        """DOCS/SECURITY calls against the stage cap: every row of the phase except a provider rate-limit rejection, which is
        refunded like the invocation budget (ratelimit), so a limited call never uses up the stage; a refunded transient provider
        failure likewise (V327-RETRY)."""
        return sum(row.get('phase') == phase and row.get('error_kind') not in ('rate_limited', 'transient')
                   for row in [*self.state['turns'], *self.state.get('spawn_failures', [])])

    def _docs_budget(self) -> None:
        used = self._stage_calls('DOCS')
        if used + 1 > self._worktree_run_cap('DOCS'):
            blocking = [row['id'] for row in self.blocking_open_findings()]
            raise DocsBudgetSpent(f'DOCS budget exhausted ({used} writer and review calls in this run)'
                               + (f"; open blocking findings: {', '.join(blocking)}" if blocking else '')
                               + '; fix the documentation in the workspace and resume: one docs review of the changed tree '
                               'runs beyond the cap, and a change outside the docs paths goes back to the EXEC reviewer; or abort')

    def _refuse_waiver_drift(self, live: str) -> None:
        """Every gate attempt, retries included: an EXEC approval or an automatic split that relied on a test waiver covers only
        the tree it reviewed. Evidence or a waiver of the live tree does not carry it over, so the one gate turn is not spent."""
        reviewed = self._last_exec_review_sequence()
        receipt = next((turn for turn in self.state.get('turns', []) if turn.get('sequence') == reviewed), None) or {}
        tree = receipt.get('snapshot_before')
        if live != tree and (receipt.get('operator_test_waiver') or (
                self.state.get('pending_exec_split') and self._test_proof(tree).get('operator_test_waiver'))):
            raise WaiverDrift(live)

    def _hold_waiver_drift(self, live: str) -> str:
        self.state.pop('pending_exec_split', None)
        self.state.update(next='reviewer', pending_reviewer_result_sequence=None)   # the approval was of another tree
        return self.hold(STALE_WAIVER_HOLD if self._test_proof(live) else TEST_EVIDENCE_HOLD)

    def _gate_lacks_test_proof(self, reviewed: int) -> bool:
        """S3 R2 F10: before dispatch, recheck the evidence used by an EXEC approval that reused a test result."""
        receipt = next((turn for turn in self.state.get('turns', []) if turn.get('sequence') == reviewed), None)
        return bool(self.args.test_command and (self.state.get('replan') or receipt and any(
                        receipt.get(key) for key in ('operator_test_evidence', 'coordinator_test_evidence', 'reused_test_evidence',
                                                     'operator_test_waiver')))
                    and not self._test_proof(git_snapshot(self.workspace)[0]))

    def _host_mode(self) -> str:
        """auto, only or off for this run; off for a report, without an explicitly configured test command (the built-in
        default is never run on the host) and for a run saved without the setting."""
        state = getattr(self, 'state', None) or {}
        config = state.get('config') or {}
        if config.get('review_report') or not self.args.test_command or not state.get('test_command_explicit'):
            return 'off'
        return config.get('host_tests', 'off')

    def _is_test_command(self, command: str) -> bool:
        return command == self.args.test_command or command_invokes_test(command, self.args.test_command)

    def _failed_host_record(self, tree) -> Optional[dict]:
        """The coordinator's run of this exact tree, when it failed and no later record of the test command replaced it."""
        rows = opv.current_test_records(self, tree, self._is_test_command)
        row = rows[-1] if rows else None
        if not row or row.get('actor') != 'coordinator' or row['exit_code'] == 0 or self._record_inherited(row):
            return None
        return row

    def _close_test_failures(self, sequence: int, evidence: str) -> None:
        opened = [row for row in self.open_findings() if row['source'] == 'test-failure']
        for row in opened:
            row['status'] = 'fixed'
            row['status_history'].append({'round': sequence, 'status': 'fixed', 'evidence': evidence})
            self._progress_finding(row)
        if opened:
            self.write_ledger()

    def _host_evidence(self, tree: str, result: dict, stop_prefix: str = TEST_EVIDENCE_HOLD, *, current: Optional[dict] = None,
                       check_blocking: bool = True, need_record: bool = False) -> tuple[dict, list]:
        """H1/H2/H5: a role read `tree` and would approve it. (passing proof, []) or ({}, the test-failure finding rows);
        ({}, []) when no host run applies. Raises HostTestUnavailable when the run did not finish. `need_record`: a role's
        sandbox run failed, so another role's sandbox pass alone does not settle an approval."""
        proof = self._test_proof(tree, current, result=result)
        if self._host_mode() == 'off' or not tree or (proof and not (need_record and 'reused_test_evidence' in proof)):
            return proof, []
        if git_snapshot(self.workspace)[0] != tree:
            return proof, []   # not the tree the role read
        records = opv.current_test_records(self, tree, self._is_test_command)
        if any(row.get('actor', 'operator') == 'operator' for row in records):
            return proof, []   # the operator's record takes precedence over a new host run
        if check_blocking and any(row['source'] != 'test-failure' for row in self.blocking_open_findings()):
            return proof, []
        record = records[-1] if records else self._run_host_test(tree, stop_prefix)   # once for this tree
        if record['exit_code'] != 0 and not self._record_inherited(record):
            return {}, self._host_failure_findings(record, result['sequence'])
        self._close_test_failures(result['sequence'], f"coordinator test run {record['id']}: the configured test passed on this tree")
        proof = self._test_proof(tree, current, result=result)
        if turn := next((row for row in self.state.get('turns', []) if row.get('sequence') == result['sequence']), None):
            self._save_test_evidence(turn, proof)
        return proof, []

    def _host_failure_findings(self, record: dict, sequence: int) -> list[dict]:
        marker = f"({record['id']})"
        opened = [row for row in self.open_findings() if row['source'] == 'test-failure']
        if same := [row for row in opened if marker in row['summary']]:
            return same
        self._close_test_failures(sequence, f"replaced by coordinator test run {record['id']} of the current tree")
        text = Path(record['log_evidence']).read_text(encoding='utf-8', errors='replace')
        tail = '\n'.join(text[-2000:].splitlines()[-10:])
        finding = {'severity': 'MAJOR', 'source': 'test-failure', 'file': '', 'category': 'correctness',
                   'reachability': 'the configured test command fails on this tree',
                   'summary': (f"the configured test command fails in the coordinator's host run {marker} "
                               f"(exit status {record['exit_code']})"),
                   'failure_scenario': ('the configured tests do not pass; repair the failure. Log of the run: '
                                        + record['log_evidence'] + known_failures.undeclared_text(text, self.known_failures)
                                        + (':\n' + tail if tail else ''))}
        index = sum(row['source'] == 'test-failure' and row['origin_round'] == sequence for row in self.state['finding_ledger'])
        return self._record_test_failure(finding, sequence, index, tuple(opened))

    def _route_host_failure(self, rows: list, sequence: int):
        """H2: a failed host run outside the reviewer's own verdict goes to the author in the ordinary round."""
        self.set_effective_verdict('REVISE')
        self.state.pop('pending_exec_split', None)
        self.state.update(phase='EXEC', next='author', pending_reviewer_result_sequence=None, delivered_review=json.dumps({
            'source': 'test-failure', 'status': 'REVISE',
            'findings': [{key: row.get(key, '') for key in ('id', 'severity', 'file', 'summary', 'failure_scenario')}
                         for row in rows]}, ensure_ascii=False))
        if self.state['exec_rounds'] >= self.exec_round_limit():   # an extra round repairs every open finding, not the test alone
            self._deliver_open_findings_to_author('test-failure', 'EXEC')
            if self._exec_limit_stops():
                return self.round_limit_hold(self._exec_limit_reason())
        self.save()

    def _run_host_test(self, tree: str, stop_prefix: str) -> dict:
        """H1/H6: run the configured test on the host for this tree, put back what it changed and store the record."""
        log = None
        def unavailable(why):
            raise HostTestUnavailable(f"{stop_prefix}. The coordinator's host run of the configured test did not finish: {why}"
                                      + (f'; log: {log}' if log else '') + '; resume runs it again')
        if issue := self._wi_deadline_issue():
            unavailable(issue)
        sequence = self.state['sequence']
        number = len(list(self.evidence.glob(f'{sequence:03d}-host-test-*.log'))) + 1
        with self._host_test_turn(unavailable):
            keep = self.internal / 'readonly' / f'{sequence:03d}-host-test-{number}'
            try: recorded = readonly_guard.capture(self.workspace, keep)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                unavailable(f'the workspace could not be recorded before the run ({type(exc).__name__}: {exc})')
            if git_snapshot(self.workspace)[0] != tree:   # H5: the wait is long; only the tree a role read is run
                shutil.rmtree(keep, ignore_errors=True)
                raise HostTestTreeChanged(HOST_TEST_TREE_CHANGED)
            log = self.evidence / f'{sequence:03d}-host-test-{number}.log'
            self.progress('host-test', state='running', log=str(log))
            try:
                code, reason = self._run_test_command(log, self.args.exec_turn_timeout, 'host')
            finally:   # an interrupt or `stop` too
                self._put_back_after_host_test(recorded, keep, tree, sequence)
        if not reason and code in (126, 127):
            reason = f'the command could not be started (exit {code})'
        elif not reason and code < 0:
            reason = f'the command was killed by signal {-code}'
        if reason:
            self.progress('host-test', state='did not finish', detail=reason)
            unavailable(reason)
        if git_snapshot(self.workspace)[0] != tree:   # H4: a result is only ever bound to the tree it ran on
            raise HostTestTreeChanged(HOST_TEST_TREE_CHANGED)
        record = opv.record_run(self, self.args.test_command, code, log, tree, atomic_json)
        self.progress('host-test', state=f"run by the coordinator: exit {code}", record=record['id'])
        return record

    def _put_back_after_host_test(self, recorded: dict, keep: Path, tree: str, sequence: int) -> None:
        diff = self.evidence / f'{keep.name}.workspace-change.diff'
        try:
            moved = (readonly_guard.moved(self.workspace, recorded)
                     or readonly_guard.state(self.workspace, keep)['tree'] != recorded['tree'])
            why = None
            if moved:
                readonly_guard.evidence(self.workspace, recorded, keep, diff)
                why = readonly_guard.restore(self.workspace, recorded, keep)
                if why is None and git_snapshot(self.workspace)[0] != tree: why = 'the tree still differs after the restore'
        except Exception as exc:
            moved, why = True, f'{type(exc).__name__}: {exc}'
        if why:
            self._record_unrestored({'sequence': sequence, 'role': 'host-test', 'snapshot': tree,
                                     'marks': {key: recorded[key] for key in ('head', 'branch', 'index')}},
                                    self.workspace, recorded, reason=why, evidence=str(diff))
            raise RuntimeError(f'the files the host test run changed could not be put back ({why}); restore them by hand, see {diff}')
        if moved:
            print(f'NOTE: the host test run changed the workspace; the files were put back (diff: {diff})')
            self.progress('host-test', state='workspace put back', diff=str(diff))
        shutil.rmtree(keep, ignore_errors=True)

    @contextmanager
    def _host_test_turn(self, unavailable):
        """H7: one host test at a time for this user on this machine, then the optional load limit; the wait is bounded."""
        bound = self.args.exec_turn_timeout
        deadline = time.monotonic() + bound
        try: fd = open_private_lock(host_test_lock_path(), 'host test lock')
        except RunLeaseError as exc: unavailable(str(exc))
        acquired = False
        def pause(waiting: list, state: str, why: str) -> None:
            if not waiting:
                self.progress('host-test', state=state)
                waiting.append(True)
            if (left := deadline - time.monotonic()) <= 0:
                unavailable(f'{why} after {bound} s')
            time.sleep(min(HOST_TEST_POLL_SECONDS, left))
        try:
            waiting = []
            while not acquired:
                try:
                    winplat.lock_exclusive(fd)
                    acquired = True
                except BlockingIOError:
                    pause(waiting, 'waiting for another host test to end', 'another host test still held the lock')
            if (limit := getattr(self.args, 'host_test_max_load', None)) is not None:
                if not hasattr(os, 'getloadavg'):
                    print('NOTE: this system reports no load average; host_test_max_load is ignored')
                else:
                    waiting = []
                    while os.getloadavg()[0] > limit:
                        pause(waiting, f'waiting for the load average to reach {limit} or less',
                              f'the load average stayed above {limit}')
            yield
        finally:
            if acquired:
                winplat.unlock(fd)
            os.close(fd)

    def _operator_test_record(self, tree):
        """The operator record that settles the EXEC configured-test check for this exact tree, or None (never in report mode)."""
        if self.state.get('config', {}).get('review_report') or not self.args.test_command:
            return None
        return opv.passing_test_record(self, tree, self._is_test_command,
                                       accepts=(lambda row: row['exit_code'] == 0 or bool(self._record_inherited(row)))
                                       if self.known_failures else None)

    def _record_inherited(self, row: dict) -> Optional[dict]:
        """WI-KIF: an operator record that failed only on declared known failures (its log copy is read only then)."""
        if row.get('exit_code') == 0 or not self.known_failures:
            return None
        try: text = Path(row['log_evidence']).read_text(encoding='utf-8', errors='replace')
        except OSError: return None
        return inherited_test_run({'command': row.get('command', ''), 'exit_code': row.get('exit_code'), 'output': text},
                                  self.args.test_command, self.known_failures)   # R2: the role classifier's completion and timeout guards

    def _record_superseded(self, record: dict, row: Optional[dict], turn: Optional[dict]) -> bool:
        """WI-KIF R3: an attached run that failed only on declared known failures does not settle a completed observation
        of the configured test on the same tree whose failing ids include an undeclared one, when the observing turn
        started after the attachment (attach needs an idle run); a turn without a start time counts as later. A passing
        record and an unparsed sandbox failure keep their v3.20 behaviour."""
        if not row or record.get('exit_code') == 0 or record.get('actor') == 'coordinator':
            return False   # the coordinator's host result is never replaced by a role's sandbox run
        failed = known_failures.failing_ids(row.get('output'), self.known_failures)
        if failed is None or failed <= set(self.known_failures):
            return False
        start = (turn or {}).get('start')
        try: attached = datetime.fromisoformat(record['time']).timestamp()
        except (KeyError, TypeError, ValueError): return True
        return not isinstance(start, (int, float)) or start > attached

    def _test_proof(self, tree: str, current: Optional[dict] = None, *, result: Optional[dict] = None) -> dict:
        """Passing proof for the exact tree and configured command. Only tool observations count. Without any, an operator
        waiver of this tree stands in for it; it is named as such and is never reported as a pass."""
        command = self.args.test_command
        if not tree or not command or self.state.get('config', {}).get('review_report'):
            return {}
        mode = self._host_mode()
        if mode != 'off' and self._failed_host_record(tree):   # a sandbox pass does not override a failed host run
            waiver = self._test_waiver(tree)
            return {'operator_test_waiver': waiver['id']} if waiver else {}
        record = self._operator_test_record(tree)
        turns = self.state.get('turns', [])
        if current is not None and not any(turn is current for turn in turns):
            turns = [*turns, current]
        current_sequence = current['sequence'] if current is not None else None
        if result is not None:
            current_sequence = result['sequence']
        observation, source, observer = None, None, None
        for turn in reversed(turns) if mode != 'only' else ():
            sequence = turn.get('sequence')
            # Qualify a review with the evidence available when it finished, including on replay.
            if type(sequence) is not int or (result is not None and sequence > current_sequence):
                continue
            result_matches = result is not None and sequence == current_sequence and result.get('snapshot') == tree
            # Older pending results can still use their own observation. They cannot supply proof to a later turn.
            legacy_current = result_matches and 'snapshot_after' not in turn
            answer = result['answer'] if legacy_current else turn.get('answer')
            if (turn.get('snapshot_before') != tree or (not legacy_current and turn.get('snapshot_after') != tree)
                    or turn.get('discarded') or turn.get('approval_blocked_reason')
                    or turn.get('verified_claims_error') or turn.get('gate_malformed')
                    or (turn.get('error') and turn.get('error_kind') != 'test_evidence_shortfall')
                    or not isinstance(answer, dict) or (not legacy_current and verified_claims_error(answer))):
                continue
            role, phase = turn.get('role'), turn.get('phase')
            scoped = bool(self._usage_context())
            if scoped and role in ('reviewer', 'shadow') and review_context_error(answer):
                continue
            if phase == 'EXEC':
                if role == 'gate':
                    if gate_answer_error(answer, scoped) or (scoped and verified_claims_error({
                            **answer, 'verdict': gate_effective_verdict(answer, scoped=True)})):
                        continue
                elif role not in ('reviewer', 'shadow') or answer.get('status') not in (
                        'APPROVE', 'REVISE', 'REVISE_NEEDS_OPERATOR', 'HOLD'):
                    continue
            elif (role != 'reviewer' or phase not in ('POLISH-Q', 'DOCS', 'SECURITY')
                  or not (turn is current or turn.get('test_evidence_validated'))):
                continue
            rows = (result['answer'] if result_matches else turn).get('observed_commands', [])
            if observation := self._latest_test_observation(rows):
                source, observer = sequence, turn
                break
        if (observation and observed_test_succeeded(observation, command, self.known_failures)
                and (not record or source == current_sequence)):
            inherited = observation['exit_code'] != 0 and inherited_test_run(observation, command, self.known_failures)
            return {'reused_test_evidence': source, **({'inherited_failures': inherited} if inherited else {})}
        if not record or self._record_superseded(record, observation, observer):
            waiver = self._test_waiver(tree)
            return {'operator_test_waiver': waiver['id']} if waiver else {}
        inherited = self._record_inherited(record)
        key = 'coordinator_test_evidence' if record.get('actor') == 'coordinator' else 'operator_test_evidence'
        return {key: record['id'], **({'inherited_failures': inherited} if inherited else {})}

    @staticmethod
    def _test_provenance(proof: dict, sequence: int) -> dict:
        if proof.get('reused_test_evidence') == sequence:   # WI-KIF: the turn's own inherited run is still noted
            return {key: value for key, value in proof.items() if key == 'inherited_failures'}
        return proof

    def _discard_reviewer_result(self, result: dict, reason: str) -> None:
        """Mark the result discarded and update its receipt. Callers must save state."""
        self._mark_reviewer_result(result, 'discarded', reason)

    def _mark_reviewer_result(self, result: dict, field: str, reason: str) -> None:
        turn = next((row for row in self.state['turns'] if row['sequence'] == result['sequence']), None)
        if turn is not None:
            turn[field] = reason
            atomic_json(self.evidence / f"{turn['sequence']:03d}-{turn['phase'].lower()}-reviewer.receipt.json", turn)

    def _save_test_evidence(self, turn: dict, proof: dict, *, validated=False) -> None:
        provenance = self._test_provenance(proof, turn['sequence'])
        if validated:
            provenance = {**provenance, 'test_evidence_validated': True}
        if all(turn.get(key) == value for key, value in provenance.items()):
            return
        for key in ('operator_test_evidence', 'coordinator_test_evidence', 'reused_test_evidence', 'operator_test_waiver',
                    'inherited_failures'):
            turn.pop(key, None)
        turn.update(provenance)
        atomic_json(self.evidence / f"{turn['sequence']:03d}-{turn['phase'].lower()}-{turn['role']}.receipt.json", turn)

    def _observed_test(self, answer: dict):
        return next((row['command'] for row in answer.get('observed_commands', [])
                     if observed_test_succeeded(row, self.args.test_command, self.known_failures)), None)

    def _capture_security_baseline(self) -> dict:
        """D-6: the W01 delivery baseline for scripts/security_preflight.py, captured when the W state is created,
        before any probe or turn; a failure refuses the run instead of surfacing at SECURITY."""
        path = self.evidence / f'delivery-baseline-{uuid.uuid4().hex[:8]}.json'
        try:
            base = self.state['config'].get('review_base')   # LG1-c: a review-only run's baseline is its base, not the live tree
            proc = self._security_script('delivery_scope.py', 'capture', '--scope', '.', '--output', str(path),
                                         *(['--from-commit', base] if base else []))
        except RuntimeError as exc:
            raise ValueError(f'worktree lifecycle cannot capture its delivery baseline: {exc}') from exc
        try:
            if proc.returncode == 0:
                return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
        except OSError as exc:
            raise ValueError(f'worktree lifecycle cannot read its delivery baseline: {exc}') from exc
        raise ValueError(f'worktree lifecycle cannot capture its delivery baseline (delivery_scope exit '
                         f'{proc.returncode}): {proc.stderr.strip()[-300:]}')

    def _security_script(self, script: str, *args: str) -> subprocess.CompletedProcess:
        try:
            return subprocess.run([sys.executable, str(HERE.parent / 'scripts' / script), '--repo', str(self.workspace),
                                   *args], cwd=self.workspace, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=600)
        except (OSError, subprocess.SubprocessError) as exc:   # a timeout or a missing interpreter HOLDs
            raise RuntimeError(f'{script} could not run: {exc}') from exc

    def _start_ignore_coverage(self) -> dict:
        """FIELD-19: when the W state is created, the .gitignore coverage SECURITY will credit (security_preflight.py
        start_coverage, the same ignore_coverage rules), so a gap is known before the run's cost. A warning only, in
        both modes (D-EFF adds no start gate); a failed check stays silent apart from a NOTE."""
        try:
            proc = self._security_script('security_preflight.py', '--ignore-coverage')
            missing = json.loads(proc.stdout)['uncovered'] if proc.returncode == 0 else None
        except (RuntimeError, ValueError, KeyError, TypeError):
            missing = None
        if not isinstance(missing, list):
            print('NOTE: .gitignore coverage could not be checked at start; SECURITY checks it at the end')
            return {'checked': False}
        if missing:
            print('WARNING: the tracked .gitignore does not cover ' + ', '.join(missing) + '; the delivery report will '
                  'list them')
        return {'checked': True, 'uncovered': missing}

    def worktree_security_turn(self) -> None:
        """ADR-11 SECURITY over the DOCS-approved tree: the sensitive path scan and scripts/security_preflight.py
        run every time, a no-op run included, then a fresh security reviewer (parity map W3a); any
        hit in a changed file or blocking reviewer finding HOLDs (a HOLD on the reviewer's findings alone opens the narrow
        SECURITY loop, WI-POSTGATE E), and DONE (acceptance pending) follows only this stage."""
        if self.state['config'].get('review_report'):
            return self._report_security_turn()
        life = self.state['lifecycle']
        request = worktree_lifecycle.stage_request(life, 'security')
        tree = git_snapshot(self.workspace)[0]
        if tree != life['candidate_oid']:   # the operator's fix after a SECURITY HOLD: the narrow loop (WI-POSTGATE E)
            self._grant_security_review(tree)
            return self._enter_security_fix('operator', life['candidate_oid'], self._last_security_request(), request, tree)
        if (head := self._head_commit()) != life['parent']:   # W writers never move HEAD; DONE would only HOLD at accept
            raise RuntimeError(f'HEAD moved since the run started ({life["parent"][:12]} -> {str(head)[:12]}); restore it and '
                               'resume, or abort')
        if (held := [row['id'] for row in self._security_owned() if blocks_by_severity(row)]) and (
                life.get('security_hold_tree') == tree):   # the tree its findings were raised or left open on
            self._close_security_fix('unchanged')   # a loop whose chain left the hold tree as it was
            if why := self._security_author_block():   # WI-POSTGATE E: otherwise the author fixes them (a resume on the hold tree)
                raise RuntimeError('security findings need a fix on a new tree, not a re-review: ' + self._security_hold_text(held, why))
            hold = self._last_security_request()
            if (self.state['lifecycle'].get('security_hold') or {}).get('tree') != tree:
                self._record_security_hold(hold, tree)
            return self._enter_security_fix('author', tree, hold, request, tree)
        self.state['lifecycle'] = lifecycle_spine.begin(life, request)
        self.save()
        all_sensitive = self._sensitive_paths()
        changed = set(self._changed_paths(deleted=True))
        base = self.state['config'].get('review_base') or 'HEAD'
        changed.update(filter(None, self._git(['diff', '--cached', '--name-only', '-z', '--no-renames', base]).split('\0')))
        preflight = self._security_preflight(request['request_id'])
        removed = set(preflight.get('removed_paths', []))
        sensitive = [row for row in all_sensitive if row['path'] in changed and row['path'] not in removed]
        preexisting = [dict(row, removed=True) if row['path'] in removed else row for row in all_sensitive
                       if row['path'] not in changed or row['path'] in removed]
        notes = []
        for gone, description in ((False, 'not changed by this run'), (True, 'removed by this run')):
            paths = [row['path'] for row in preexisting if bool(row.get('removed')) == gone]
            if paths:
                notes.append('pre-existing sensitive-looking paths, ' + description + ': ' +
                             self._security_note_paths(paths))
            paths = [row['path'] for row in preflight.get('preexisting_findings', [])
                     if row.get('line') is not None and bool(row.get('removed')) == gone]
            if paths:
                notes.append('pre-existing security content hits, ' + description + ': ' +
                             self._security_note_paths(paths))
        if preflight.get('preexisting_truncated'):
            notes.append(f"{preflight['preexisting_truncated']} more pre-existing scan hits omitted (see the SECURITY receipt)")
        if preflight.get('skipped_preexisting_files'):
            notes.append('content scan skipped oversized pre-existing files, unchanged or removed by this run: ' +
                         self._security_note_paths(preflight['skipped_preexisting_files']))
        self.state['lifecycle']['security_scan_notes'] = notes
        self._note_ignore_gaps(preflight)
        printed = self.state['lifecycle'].setdefault('security_notes', [])
        for note in notes:
            if note not in printed:
                print('NOTE: ' + note)
                printed.append(note)
        self.save()
        reasons = [*(['SECURITY sensitive paths: ' + ', '.join(f"{row['path']} ({row['category']})" for row in sensitive) +
                      ('; rename or remove the unclassifiable path and resume (the narrow security loop: EXEC review of '
                       'the change, FINISH, SECURITY, within the EXEC round limit), or abort'   # V319-HOLD: a working exit
                       if any(row['category'] == 'unclassifiable path' for row in sensitive) else '')]
                     if sensitive else []), *([preflight['reason']] if preflight['reason'] else [])]
        review = None
        if not reasons and git_snapshot(self.workspace)[0] == tree:   # the reviewer sees only the scanned tree
            review = self._security_review_turn(tree, request['request_id'])
            reasons += [review['reason']] if review['reason'] else []
        if not reasons and (blocking := self.blocking_open_findings()):
            reasons.append('SECURITY cannot reach DONE with open blocking findings: ' + ', '.join(row['id'] for row in blocking))
        if (after := git_snapshot(self.workspace)[0]) != tree:
            reasons.append('SECURITY tree changed during the stage; resume runs the narrow security loop (EXEC review of the '
                           'change, FINISH, SECURITY)')
        # WI-POSTGATE E (owner Q2): a HOLD on the security reviewer's findings alone gets the automatic author fix; scan hits,
        # the loop cap and anything else stay the operator's
        findings_only = review is not None and review['status'] != 'HOLD' and reasons == [review['reason']] and after == tree
        why = self._security_author_block() if findings_only else None
        if findings_only and why:
            held = [row['id'] for row in self._security_owned() if blocks_by_severity(row)]
            reasons = ['security reviewer findings: ' + self._security_hold_text(held, why)]
        route = 'SECURITY-FIX' if findings_only and not why else 'HOLD' if reasons else 'DONE'
        self.state['lifecycle'] = lifecycle_spine.complete(self.state['lifecycle'], {
            **request, 'status': 'HOLD' if reasons else 'READY', 'output_oid': after,
            'route': route, 'sensitive_paths': sensitive,
            'preexisting_sensitive_paths': preexisting, 'notes': notes, 'preflight': preflight, 'review': review})
        for key in ('security_turn', 'security_review'):
            self.state['lifecycle'].pop(key, None)
        self._close_security_fix('held' if reasons else 'passed')
        if reasons and after == tree:   # the fix delta of the next loop starts here
            self._record_security_hold(request['request_id'], tree)
        if route == 'SECURITY-FIX':
            self._enter_security_fix('author', tree, request['request_id'])
        elif reasons:
            self.hold('; '.join(reasons))
        else:   # acceptance pending: accept --expect (W3b) delivers it
            self.done(expected=after, lifecycle_stage='DONE')

    # --- WI-POSTGATE E: the narrow SECURITY loop -----------------------------------------------------------------------------
    # lifecycle['security_fix'] = {loop, by: author|operator, hold_request_id, hold_tree, hold_manifest (approval record),
    # mirror (a 'security-hold' workspace mirror of hold_tree exists), finding_ids}: open from the SECURITY HOLD until the next
    # SECURITY completes, then moved to security_fix_history with its outcome. While it is open the fix goes to the EXEC
    # reviewer as a delta review (no shadow, the gate verdict stands), FINISH runs, a docs touch-up replaces POLISH-Q and DOCS,
    # and SECURITY runs again. lifecycle['security_hold'] records the tree of the latest SECURITY HOLD for the next fix delta.

    def _security_fix_active(self) -> Optional[dict]:
        if not worktree_lifecycle.is_worktree(self.state) or self.state['config'].get('review_report'):
            return None
        return self.state['lifecycle'].get('security_fix')

    def _last_security_request(self) -> Optional[str]:
        return next((row['request_id'] for row in reversed(self.state['lifecycle']['receipts']) if row['stage'] == 'SECURITY'), None)

    def _security_author_block(self) -> Optional[str]:
        """None when the automatic author fix may run (owner Q2), else why the operator fixes: the loop cap
        (SECURITY_FIX_LOOPS, scaled by rejections like the stage caps), no SECURITY review left for the recheck, or too few
        invocations for the loop (author, reviewer, FINISH, docs touch-up, SECURITY)."""
        life = self.state['lifecycle']
        loops = [row for row in [*life.get('security_fix_history', []), *filter(None, [life.get('security_fix')])]
                 if row.get('by') == 'author']
        cap = SECURITY_FIX_LOOPS * (1 + self._counted_rejections())
        if len(loops) >= cap:
            return f'the automatic security fix ran {len(loops)} times (its cap is {cap})'
        if self._stage_calls('SECURITY') + 1 > self._worktree_run_cap('SECURITY'):
            return 'no SECURITY review is left for a recheck'
        need = 4 + bool(self._docs_allowlist())
        if need > (left := self.invocation_limit() - self.state.get('q_reserved', 0) - self.state['invocations_used']):
            return (f'the automatic security fix needs {need} more invocations ({left} left; a resume with a higher '
                    '--max-invocations lets the author fix them)')
        return None

    def _security_budget_spent(self) -> Optional[str]:
        """None while one more SECURITY review may run, else the HOLD wording."""
        used, cap = self._stage_calls('SECURITY'), self._worktree_run_cap('SECURITY')
        return None if self._security_review_fits() else (f'the SECURITY budget is spent ({used} of {cap} reviews): change the '
                                                          'workspace and resume (one more SECURITY review), or abort')

    def _security_review_fits(self) -> bool:
        """The stage budget, or an open extra review for a change the operator made."""
        return (self._stage_calls('SECURITY') + 1 <= self._worktree_run_cap('SECURITY')
                or any(row['open'] for row in self.state['lifecycle'].get('security_extra_reviews', [])))

    def _grant_security_review(self, tree: str) -> None:
        """An operator change always gets a SECURITY review: record an extra one when the budget is used up. It stays open
        until a review ends with a verdict, so a discarded or void turn does not use it up."""
        if not self._security_budget_spent():
            return
        self.state['lifecycle'].setdefault('security_extra_reviews', []).append(
            {'tree': tree, 'open': True, 'timestamp': datetime.now().astimezone().isoformat()})
        self.save()
        print("NOTE: the SECURITY budget is used up; the operator's change gets one more SECURITY review")
        self.progress('security-extra-review', by='operator change')

    def _security_hold_text(self, held: list[str], why: str) -> str:
        return (', '.join(held) + f'; {why}; ' + (self._security_budget_spent()
                                                   or 'fix them outside the run and resume (narrow security loop), or abort'))

    def _record_security_hold(self, request_id: Optional[str], tree: str) -> None:
        """The tree of a SECURITY HOLD (the workspace is still that tree): its manifest and a workspace mirror, so a later fix,
        the author's or the operator's, is reviewed as the delta since it."""
        try:
            self._capture_baseline('security-hold')
            mirror = True
        except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            mirror = False   # the reviewer gets the changed paths instead of the patch
            self.progress('security-hold-mirror-unavailable', error_type=type(exc).__name__)
            print('NOTE: SECURITY could not capture its comparison snapshot; the fix review will use changed paths')
        self.state['lifecycle']['security_hold'] = {'request_id': request_id, 'tree': tree, 'mirror': mirror,
                                                    'manifest': self._save_approval_manifest('security-hold')}
        self.save()

    def _open_security_fix(self, by: str, hold_tree: str, hold_request_id: Optional[str]) -> dict:
        life = self.state['lifecycle']
        hold = life.get('security_hold') if (life.get('security_hold') or {}).get('tree') == hold_tree else None
        approval = life.get('docs_approval') if (life.get('docs_approval') or {}).get('tree') == hold_tree else None
        fix = life['security_fix'] = {
            'loop': len(life.get('security_fix_history', [])) + 1, 'by': by, 'hold_request_id': hold_request_id,
            'hold_tree': hold_tree, 'hold_manifest': hold['manifest'] if hold else approval, 'mirror': bool(hold and hold['mirror']),
            'finding_ids': [row['id'] for row in self._security_owned() if blocks_by_severity(row)]}
        return fix

    def _close_security_fix(self, outcome: str) -> None:
        life = self.state['lifecycle']
        if fix := life.pop('security_fix', None):
            life.setdefault('security_fix_history', []).append({**fix, 'outcome': outcome})

    def _enter_security_fix(self, by: str, hold_tree: str, hold_request_id: Optional[str], request: Optional[dict] = None,
                            tree: Optional[str] = None) -> None:
        """Open the narrow loop: stage EXEC (a new epoch, no EXEC round); the author fixes the delivered findings
        ('security-fix'), or the EXEC reviewer reviews the operator's change. `request`: a SECURITY request to close first
        with route SECURITY-FIX (the operator's changed tree, or a resume on the hold tree)."""
        self._close_security_fix('superseded')
        fix = self._open_security_fix(by, hold_tree, hold_request_id)
        life = self.state['lifecycle']
        if request is not None:
            life = lifecycle_spine.complete(lifecycle_spine.begin(life, request),
                                            {**request, 'status': 'HOLD', 'output_oid': tree, 'route': 'SECURITY-FIX'})
        self.state['lifecycle'] = {key: value for key, value in life.items()
                                   if key not in ('security_base', 'security_turn', 'security_review')}
        self.state['lifecycle'].update(stage='EXEC', epoch=life['epoch'] + 1, candidate_oid=None)
        rows = [row for row in self.open_findings() if row['id'] in fix['finding_ids']]
        self.state.update(phase='EXEC', next='security-fix' if by == 'author' else 'reviewer',   # R5: no EXEC round
                          delivered_review=worktree_lifecycle.delivered_findings('security', rows) if by == 'author' else '')
        self.save()
        print(f"NOTE: narrow security loop {fix['loop']}: " + (
            f"the author fixes {', '.join(fix['finding_ids'])}; " if by == 'author' else "the operator's change since the "
            'SECURITY HOLD is reviewed; ') + 'then the EXEC reviewer (the fix delta), FINISH, a docs touch-up and SECURITY')
        self.progress('security-fix', loop=fix['loop'], by=by, findings=fix['finding_ids'][:20])

    def _security_fix_paths(self, current: dict) -> Optional[list[str]]:
        """The paths changed since the SECURITY hold, or None when its manifest is unknown."""
        before = self._approval_manifest((self.state['lifecycle'].get('security_fix') or {}).get('hold_manifest'))
        return None if before is None else worktree_lifecycle.manifest_delta(before, current)

    def _security_fix_prompt(self, fix: dict) -> str:
        """The EXEC reviewer's instructions in the narrow loop (post_gate_prompt): only the fix delta, only regressions block."""
        if fix.get('mirror'):
            where = f'the fix delta is {self.context / SECURITY_HOLD_PATCH} (from the tree SECURITY held on to the current tree)'
        elif (paths := self._security_fix_paths(dict(git_snapshot(self.workspace)[1]))) is not None:
            where = 'the fix changed these paths since the tree SECURITY held on: ' + (', '.join(paths[:50]) or 'none')
        else:
            where = 'the fix delta was not recorded; find it in the complete delta'
        rows = [row for row in self.state['finding_ledger'] if row['id'] in fix.get('finding_ids', [])]
        return ('## Narrow security loop\nThe adversarial gate ran once and its verdict stands. SECURITY held on the security '
                f"findings below and {'the author' if fix['by'] == 'author' else 'the operator'} fixed them; {where}. Review only "
                'this fix delta. Only a blocking regression introduced by it can keep this review from passing: start its '
                'reachability with "regression:". Report every other finding as usual; the coordinator keeps it for the '
                'BACKLOG. The security findings belong to the security reviewer, who rechecks them on the final tree; do not '
                'dispose or report them.\n' + ''.join(f"- security finding {row['id']} [{row['severity']}]: {row['summary']}\n"
                                                      for row in rows))

    def worktree_security_fix_turn(self) -> None:
        """WI-POSTGATE E(a): the persistent author fixes the delivered security findings (an EXEC author turn that uses no
        EXEC round); the EXEC reviewer reviews the fix delta next. An author HOLD leaves the fix to the operator: the resume
        after it goes to the EXEC reviewer."""
        self.author_turn()
        if self.state['status'] == 'ACTIVE' or self.state['next'] != 'security-fix':
            return
        last = next((turn for turn in reversed(self.state['turns']) if turn.get('role') == 'author'
                     and turn.get('phase') == 'EXEC' and not turn.get('error')), {})
        if (fix := self.state['lifecycle'].get('security_fix')) and (last.get('answer') or {}).get('status') == 'HOLD':
            fix['author_held'] = last['sequence']
            self.state.update(next='reviewer', delivered_review='')
            self.save()
            print('NOTE: the security fix author held; fix the findings outside the run and resume: the EXEC reviewer '
                  'reviews your change (narrow security loop)')

    def worktree_docs_touchup_turn(self) -> None:
        """WI-POSTGATE E(d): in the narrow SECURITY loop, one docs writer updates only the docs that the fix delta changed.
        No docs review runs (owner Q3): the delivery report lists the touch-up, and the security reviewer sees the final docs.
        Its writes outside the docs allowlist or to a protected path are rolled back; an operator change outside the docs paths
        goes to the EXEC reviewer (the loop stays open). Skipped (receipt `skipped`) without a docs path, when the delta
        changes only docs and tests, or without room in the DOCS cap or the invocations. The receipt (stage DOCS, touchup)
        routes to SECURITY."""
        life, fix = self.state['lifecycle'], self.state['lifecycle']['security_fix']
        allow = set(self._docs_allowlist())
        def guard_destinations():
            bad = []
            for path in sorted(allow):
                destination = self.workspace / path
                if (any(parent.is_symlink() for parent in (destination, *destination.parents)
                        if self.workspace in parent.parents)
                        or (destination.exists() and not destination.is_file())):
                    bad.append(path)
            if bad:
                raise RuntimeError('DOCS touch-up destination must be a regular file reached without symlinks: '
                                   + ', '.join(bad) + '; restore it or abort')

        request = worktree_lifecycle.stage_request(life, 'docs-writer')
        base_file = self.evidence / f"{request['request_id']}-docs-base.json"
        tree, manifest = git_snapshot(self.workspace)
        delta = self._security_fix_paths(dict(manifest))
        if life['pending'] != request:
            if tree != life['candidate_oid']:
                guard_destinations()
                raise RuntimeError('DOCS touch-up tree differs from the FINISH-approved tree; restore it or abort')
            docs = {*allow, *self._docs_owned()}
            left = self.invocation_limit() - self.state.get('q_reserved', 0) - self.state['invocations_used']
            skip = ('no docs path configured' if not allow else
                    'no change since the security hold' if delta == [] else
                    'only docs and tests changed since the security hold' if delta and all(
                        path in docs or worktree_lifecycle.is_test_path(path) or path.lower().endswith(worktree_lifecycle.DOC_SUFFIXES)
                        for path in delta) else
                    'the DOCS budget has no room' if self._stage_calls('DOCS') + 1 > self._worktree_run_cap('DOCS') else
                    'no invocation is left for it' if left < 2 else None)   # the writer and the SECURITY recheck
            if skip:
                print(f'NOTE: docs touch-up skipped: {skip}')
                return self._docs_touchup_done(request, tree, {'skipped': skip})
            guard_destinations()
            self._writer_capture(self._docs_capture_dir(request))   # the restore point of a rollback
            atomic_json(base_file, manifest)
        try:
            base = dict(json.loads(base_file.read_text(encoding='utf-8')))
        except (OSError, ValueError) as exc:
            raise RuntimeError(f'DOCS touch-up base manifest is unreadable: {exc}; abort') from exc
        if self.state['lifecycle']['pending'] == request and (writer_git := self.state['lifecycle'].get('writer_git')):
            self._check_lifecycle_writer_git('DOCS', writer_git, 'docs writer')
            self._docs_failed_writer_rollback(request, base, writer_git['sequence'])   # WI-DOCSFIX2: an errored writer's outside write

        def prompt():   # called only for a dispatch, never for a reused recorded turn
            guard_destinations()
            self.materialize_review_context()   # the fix delta patch the writer may read
            rows = [row for row in self.state['finding_ledger'] if row['id'] in fix.get('finding_ids', [])]
            return (worktree_lifecycle.docs_prompt(self.state['config'].get('docs_file'), sorted(allow), self.run_dir.name,
                                                   self.workitem.read_text(encoding='utf-8'))
                    + self.operator_rulings_prompt('author')
                    + '\n\nNarrow security fix: the documentation already matches the reviewed change. A security fix changed '
                    + (', '.join(delta[:50]) if delta else 'the change') + ' since then'
                    + (f' (patch: {self.context / SECURITY_HOLD_PATCH})' if fix.get('mirror') else '') + '. It fixes:\n'
                    + ''.join(f"- {row['id']}: {row['summary']}\n" for row in rows)
                    + 'Update only docs that describe behavior this fix changed and leave every other doc as it is; when '
                    'nothing needs changing, answer READY without edits.'
                    + opv.prompt_block(self, git_snapshot(self.workspace)[0], atomic_json))
        result = self._lifecycle_writer(request, 'docs writer', prompt)
        self.render(result, 'docs-writer', 'DOCS')
        sequence = result['sequence']
        tree, manifest = git_snapshot(self.workspace)
        after = dict(manifest)
        writer_before, writer_after = self._docs_writer_manifests(sequence, base, after, tree)
        own = worktree_lifecycle.manifest_delta(writer_before, writer_after)
        bad = [path for path in own if (path not in allow or worktree_lifecycle.docs_denied(path, after.get(path)))
               and after.get(path) != base.get(path) and after.get(path) == writer_after.get(path)
               and writer_before.get(path) == base.get(path)]   # only the writer's own write, while it is still there
        extra = {}
        if bad:
            try:
                extra = {'rolled_back': bad, 'rollback_diff': self._revert_paths(bad, self._docs_capture_dir(request), sequence,
                                                                                  'docs-touchup-outside')}
            except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
                raise RuntimeError(f'the docs touch-up writer changed paths outside the docs allowlist or protected paths '
                                   f'({", ".join(bad[:10])}) and the rollback failed: {exc}; restore them or abort') from exc
            print('NOTE: the docs touch-up writer changed paths it may not write; they were rolled back: ' + ', '.join(bad[:10]))
            tree, manifest = git_snapshot(self.workspace)
            after = dict(manifest)
        if self._docs_operator_route(base, after, tree, request, sequence, exempt={path for path in own if path in allow}):
            return   # an operator change outside the docs paths: the EXEC reviewer reviews it, the loop stays open
        changed = worktree_lifecycle.manifest_delta(base, after)
        extra.update(sequence=sequence, docs_paths=changed, docs_written={path: after.get(path) for path in changed if path in allow})
        if result['answer']['status'] == 'HOLD':   # a docs writer HOLD answer stays a HOLD (integrity, as in DOCS)
            self.state['lifecycle'] = lifecycle_spine.complete(self.state['lifecycle'], {
                **request, 'status': 'HOLD', 'output_oid': tree, 'touchup': True, 'route': 'HOLD', **extra})
            self.state['lifecycle'].pop('writer_git', None)
            self.hold('docs writer: ' + result['answer']['body'])
            return
        if changed:
            print('NOTE: the docs touch-up changed ' + ', '.join(changed[:10]) + '; no docs reviewer saw it (listed for your '
                  'decision in the delivery report); the security reviewer sees the final docs')
        self._docs_touchup_done(request, tree, extra)

    def _docs_touchup_done(self, request: dict, tree: str, extra: dict) -> None:
        life = self.state['lifecycle']
        if life['pending'] != request:
            life = lifecycle_spine.begin(life, request)
        receipt = {**request, 'status': 'READY', 'output_oid': tree, 'touchup': True, 'route': 'SECURITY',
                   'docs_paths': [], 'docs_written': {}, **extra}
        life = lifecycle_spine.complete(life, receipt)
        life.pop('writer_git', None)
        life['docs_owned'] = {**life.get('docs_owned', {}), **receipt['docs_written']}
        self.state['lifecycle'] = life
        opv.void_stale(self, tree, atomic_json)
        life.update(stage='SECURITY', candidate_oid=tree, docs_approval=self._save_approval_manifest('docs'))
        self.state['next'] = 'security'
        self.save()

    def _report_security_turn(self) -> None:
        """LG2-a3, report mode: the sensitive path scan and the preflight results become security findings, the
        security reviewer always runs, and the run ends at REPORTED. A preflight that could not scan, a failed security
        review or a tree change stays a HOLD (marking the report incomplete); nothing here blocks on a finding."""
        life = self.state['lifecycle']
        request = worktree_lifecycle.stage_request(life, 'security')
        tree = git_snapshot(self.workspace)[0]
        if tree != life['candidate_oid']:
            raise RuntimeError('SECURITY tree differs from the reviewed report tree; restore it and resume, or abort')
        self.state['lifecycle'] = lifecycle_spine.begin(life, request)
        self.save()
        sensitive = self._sensitive_paths()
        preflight = self._security_preflight(request['request_id'])
        self._note_ignore_gaps(preflight)
        if preflight.get('status') not in ('clean', 'blocked', 'review-required'):   # it could not scan: a HOLD class
            raise RuntimeError(preflight.get('reason') or 'security preflight did not complete')
        changed = set(self._changed_paths(deleted=True))   # spec §2.3: "a secret or a sensitive path in the PR"

        def row_for(kind: str, path: str, summary: str, what: str) -> dict:
            if path in changed and os.path.lexists(self.workspace / path):   # carried: in the change AND in the tree
                return {'severity': 'CRITICAL', 'security': True, 'file': path, 'summary': f'[class: {kind}] {summary}',
                        'body': f'The change carries {what}.', 'failure_scenario': 'Merging the change publishes it.',
                        'category': 'security', 'reachability': 'merging the change publishes it'}   # WI-GATE1 S3
            if path in changed:   # deleted or renamed away, staged or not: downgraded, not dropped (it stays in history)
                return {'severity': 'MINOR', 'security': True, 'file': path, 'summary': f'[class: {kind}-removed] {summary}',
                        'body': f'{what[0].upper() + what[1:]} is removed by this change; it stays in the repository history.',
                        'failure_scenario': 'None from this change; the history still holds it.'}
            return {'severity': 'MINOR', 'security': True, 'file': path,   # gate a3: downgraded, not dropped
                    'summary': f'[class: {kind}-preexisting] {summary}',
                    'body': f'{what[0].upper() + what[1:]} is already in the repository, not introduced by this change.',
                    'failure_scenario': 'None from this change; the repository already carries it.'}
        rows = [row_for('sensitive-path', row['path'], f"{row['path']} ({row['category']})",
                        f"a sensitive path: {row['path']} ({row['category']})") for row in sensitive]
        seen = set()   # gate a3: preflight reports a committed file twice (worktree and index); one finding each
        for row in preflight.get('findings', []):
            if (key := (row['rule'], row['path'], row['line'])) in seen:
                continue
            seen.add(key)
            where = f"{row['path']}" + (f":{row['line']}" if row['line'] else '')
            rows.append(row_for('secret', row['path'], f"{row['rule']} in {where}",
                                f"a secret matching security preflight rule {row['rule']} in {where} (value not shown)"))
        if any(Path(path).name == '.gitignore' for path in changed):   # repository-wide coverage, reported only then
            rows += [{'severity': 'MINOR', 'security': True, 'file': '.gitignore',
                      'summary': f'.gitignore does not cover {category}', 'body': f'.gitignore does not cover {category}.',
                      'failure_scenario': 'Such files could be committed later.'} for category in preflight.get('uncovered_ignore', [])]
        self.record_findings('security-preflight', 'SECURITY', life['epoch'], rows)
        self.write_ledger()
        review = self._security_review_turn(tree, request['request_id'])
        reason = review['reason'] if review['status'] == 'HOLD' else None   # findings are report content; a failed role HOLDs
        if (after := git_snapshot(self.workspace)[0]) != tree:
            reason = 'SECURITY tree changed during the stage; restore it and resume, or abort'
        self.state['lifecycle'] = lifecycle_spine.complete(self.state['lifecycle'], {
            **request, 'status': 'HOLD' if reason else 'READY', 'output_oid': after,
            'route': 'HOLD' if reason else 'REPORTED', 'sensitive_paths': sensitive, 'preflight': preflight, 'review': review})
        for key in ('security_turn', 'security_review'):
            self.state['lifecycle'].pop(key, None)
        if reason:
            self.hold(reason)
        else:
            self.reported()

    def reported(self) -> str:
        """LG2-a3: the terminal of a report run. Nothing is delivered, so nothing is accepted; findings stay findings."""
        self.state['lifecycle']['stage'] = 'REPORTED'
        self.state.update(status='REPORTED', next='reported', completed_at=time.time())
        self._report_mark(True)
        self.save()
        self._write_review_report()
        self.write_ledger()
        self.write_comparison()
        self.write_open_findings()
        self.write_usage()
        self._progress_terminal('REPORTED')
        return 'REPORTED'

    def _polish_specialists(self, paths: list[str]) -> tuple:
        """POLISH-Q's specialists; a report run uses its aspect subset and the two report-only analyzers (LG2-b1)."""
        config = self.state['config']
        if config.get('skip_quality_polish'):
            return ()
        if not config.get('review_report'):
            return worktree_lifecycle.specialists(paths)
        base = config.get('review_base') or 'HEAD'
        diff = self._git(['diff', '--no-ext-diff', '--no-textconv', '-U0', base, '--'])
        untracked = [path for path in self._git(['ls-files', '-z', '--others', '--exclude-standard']).split('\0') if path]
        added = ''.join('+' + line + '\n' for path in untracked if (self.workspace / path).is_file()
                        for line in (self.workspace / path).read_text(encoding='utf-8', errors='replace').splitlines())
        return worktree_lifecycle.report_specialists(paths, config.get('review_aspects') or worktree_lifecycle.REPORT_ASPECTS,
                                                     worktree_lifecycle.touches_comment_lines(diff + added))

    def _write_review_report(self) -> None:
        """LG2-b1: review-report.md in the run directory, at REPORTED and at every HOLD (marked incomplete)."""
        atomic_text(self.run_dir / 'review-report.md', review_report.render(self.state))

    def _report_mark(self, complete: bool, reason: Optional[str] = None) -> None:
        """LG2-a3: the report's completeness, for the report file (b2). A HOLD marks it incomplete and names the stages
        that did not complete."""
        receipts = (self.state.get('lifecycle') or {}).get('receipts', [])
        progress = self.state.get('report_progress') or {}   # set only when a stage's result moved the run on
        missing = [name for name, ran in (
            ('EXEC reviewer and shadow', bool(progress.get('exec_review'))),
            ('adversarial gate', bool(progress.get('gate'))),
            ('POLISH-Q specialists', any(r.get('stage') == 'POLISH-Q' and r.get('status') == 'READY' for r in receipts)),
            ('SECURITY', any(r.get('stage') == 'SECURITY' and r.get('route') == 'REPORTED' for r in receipts))) if not ran]
        self.state['report'] = {'complete': complete, 'hold_reason': reason, 'not_completed': [] if complete else missing}

    def _report_budget(self) -> int:
        """LG2-a3: a report run's invocation budget, set by its role count (reviewer, shadow, gate, the selected
        specialists, the security reviewer) plus the two former probe slots a2 kept (one, and a second when the gate vendor
        differs), each with one retry. Frozen at first use; the --max-invocations cap still applies."""
        if (budget := self.state.get('report_budget')) is None:
            if git_snapshot(self.workspace)[0] != (self.state.get('review_only') or {}).get('candidate_tree_sha256'):
                raise RuntimeError('the report tree changed since the run was created; restore it and resume, or abort')
            names = self._polish_specialists(self._changed_paths())
            roles = 1 + (self.args.shadow == 'on') + 1 + len(names) + 1
            probes = 1 + (self.args.gate_vendor != self.args.reviewer_vendor)
            budget = self.state['report_budget'] = 2 * (roles + probes)
            self.save()
        return budget

    @staticmethod
    def _security_note_paths(paths) -> str:
        paths = sorted(set(paths))
        return ', '.join(paths[:20]) + (f' and {len(paths) - 20} more (see the SECURITY receipt)' if len(paths) > 20 else '')

    def _security_scan_note_prompt(self) -> str:
        notes = self.state['lifecycle'].get('security_scan_notes')
        if self.state['config'].get('review_report') or not notes:
            return ''
        return ('The following sensitive paths and content hits were already committed and left unchanged by this run '
                '(or removed where marked):\n' + '\n'.join(notes) + '\n'
                "They are recorded as SECURITY notes, not findings of this run; review the run's change as before.\n")

    def _security_review_turn(self, tree: str, request_id: str) -> dict:
        """Fresh security reviewer over the clean scan: any open CRITICAL, MAJOR or SECURITY finding of its own HOLDs (no repair); on the new
        tree an operator fix produced, it disposes its earlier findings (owner only). Only a turn invoke returned
        (evidence contract checked) is recorded for reuse on a crash replay; a turn without tool calls, a HOLD, an
        unusable verdict or a malformed answer is discarded before any ledger write, so resume dispatches again
        under BUDGET_CAPS['SECURITY']."""
        life, owner = self.state['lifecycle'], 'security-reviewer'
        if (stored := life.get('security_review')) and stored['request_id'] == request_id:
            return stored['review']   # the ledger is already durable for this review
        owned = self._security_owned()   # WI-POSTGATE C: with the security rows forwarded from POLISH-Q and DOCS
        def discard(turn, reason):
            turn['discarded'] = reason
            life.pop('security_turn', None)
            self.save()
        recorded = life.get('security_turn') or {}
        turn = (next((row for row in self.state['turns'] if row['sequence'] == recorded.get('sequence')
                      and not row.get('discarded')), None) if recorded.get('request_id') == request_id else None)
        prompt = None
        for attempt in (1, 2):
            if turn is None:
                if prompt is None:
                    self.materialize_review_context()
                    prompt = ('Role: security reviewer, fresh. Phase: SECURITY.\n'
                              f'Review {self._change_noun("this uncommitted change")} for security defects: secrets or credentials in code, '
                              'configuration or docs; injection; unsafe deserialization; path traversal; missing '
                              'authorization or input validation; unsafe subprocess, file or network handling; '
                              'sensitive files that should be ignored. Do not modify any file. Report every finding '
                              'in full_review. CRITICAL, MAJOR and SECURITY findings stop delivery; report a MINOR or LOW '
                              'security concern as MINOR: it is listed in the delivery report but does not stop delivery. '
                              'A finding without a blocking category (threshold below) does not stop delivery either.\n' + self._security_scan_note_prompt() +
                              worktree_lifecycle.owned_ledger([row if row.get('owner_role') == owner else {
                                  **row, 'summary': f"(forwarded from {row['phase']}"
                                  + (f" {row['owner_role'].split(':', 1)[1]}" if row.get('owner_role') else '') + ') ' + row['summary']}
                                  for row in owned]) +
                              self._review_protocol(self._changed_paths()) + '\n' + MISSING_HOST_TEST_RULE +
                              (f'\n{test_instruction}' if (test_instruction := self._test_instruction(tree, reuse_only=True)) else '') +
                              '\nReturn only JSON matching the supplied schema.' + opv.prompt_block(self, tree, atomic_json) +
                              self.operator_rulings_prompt('fresh'))
                used = self._stage_calls('SECURITY')
                if not self._security_review_fits():
                    raise RuntimeError(f'SECURITY budget exhausted ({used} security reviews in this run); change the workspace '
                                       'and resume (one more SECURITY review), or abort')
                result = self.invoke('reviewer', 'SECURITY', prompt, review_schema(scoped=bool(self._usage_context())), fresh=True)
                turn = next(row for row in self.state['turns'] if row['sequence'] == result['sequence'])
                life['security_turn'] = {'request_id': request_id, 'sequence': turn['sequence']}
                self.save()
            if turn.get('observed_tool_calls'):
                break
            discard(turn, 'no tool calls')
            turn = None
        else:
            return {'status': 'HOLD', 'finding_ids': [], 'reason': 'security reviewer made no tool calls after one retry'}
        answer, sequence = turn['answer'], turn['sequence']
        try:
            if turn.get('snapshot_before') != tree:
                raise RuntimeError('security reviewer reviewed a tree other than the one under review')
            answer = self._stage_review_answer(answer, owner)
            findings = worktree_lifecycle.normalized_findings(owner, self._assess_review(answer)['full_review'], 'security reviewer')
            if answer['status'] == 'HOLD' or (answer['status'] != 'APPROVE' and not findings and not any(
                    row.get('disposition') == 'still_open' for row in answer.get('prior_findings') or [])):
                raise RuntimeError(unusable_review('security reviewer', answer))
            ledger = copy.deepcopy(self.state['finding_ledger'])
            try:
                if missing := self.apply_dispositions(answer.get('prior_findings') or [], sequence,
                                                      [row['id'] for row in owned], owner):
                    raise RuntimeError('security reviewer omitted dispositions for its findings: ' + ', '.join(missing))
            except (RuntimeError, ValueError):
                self.state['finding_ledger'] = ledger   # a malformed answer leaves no partial disposition
                raise
        except (RuntimeError, ValueError) as exc:
            discard(turn, str(exc)[:200])   # resume dispatches a fresh review
            raise RuntimeError(f'{exc}; resume reviews again') from exc
        self._save_test_evidence(turn, self._test_proof(tree, turn), validated=True)
        self.record_findings(owner, 'SECURITY', sequence, findings)
        self.render({'answer': answer, 'sequence': sequence, 'snapshot': turn.get('snapshot_after'), 'role': 'reviewer'},
                    owner, 'SECURITY')
        open_ids = [row['id'] for row in self._security_owned()]
        blocking_ids = [row['id'] for row in self._security_owned() if blocks_by_severity(row)]
        review = {'sequence': sequence, 'status': answer['status'], 'finding_ids': open_ids,   # every open row is listed;
                  'reason': ('security reviewer findings: ' + ', '.join(blocking_ids) + '; fix them outside the run and '
                             'resume (narrow security loop), or abort') if blocking_ids else None}   # v3.8.1: MINOR/LOW do not stop it
        life['security_hold_tree'] = tree if blocking_ids else None   # only a review that wrote the ledger moves it
        life['security_review'] = {'request_id': request_id, 'review': review}
        for row in life.get('security_extra_reviews', []):
            row['open'] = False
        self.save()
        return review

    def _sensitive_paths(self) -> list[dict]:
        """sensitive_policy over the tracked and non-ignored untracked paths (the rule set frozen in testdata/legacy-sensitive-3.7.1-v2.8.4.md)."""
        hits = []
        for name in sorted(set(filter(None, self._git(['ls-files', '-z', '-co', '--exclude-standard']).split('\0')))):
            try:   # V319-HOLD: a TAB or a backslash in a literal -z name is classified (a backslash read as a separator)
                category = sensitive_policy.sensitive_path_category(name.replace('\t', ' ').replace('\\', '/'))
            except ValueError:
                category = 'unclassifiable path'
            if category:
                hits.append({'path': name, 'category': category})
        return hits

    def _note_ignore_gaps(self, preflight: dict) -> None:
        """A missing .gitignore pattern is a line in the report, never a stop."""
        gaps = preflight.get('uncovered_ignore', [])
        self.state['lifecycle']['security_ignore_gaps'] = gaps
        if gaps:
            print('NOTE: .gitignore does not cover: ' + ', '.join(gaps))

    def _security_preflight(self, request_id: str) -> dict:
        """D-6: scripts/security_preflight.py over a fresh manifest; anything but exit 0 with a clean report HOLDs."""
        baseline = self.state['lifecycle'].get('security_baseline')
        if not baseline:
            return {'status': 'unavailable', 'reason': 'security preflight unavailable: no delivery baseline '
                                                       '(the run started before W3a); abort'}
        path = Path(baseline['path'])
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            digest = None
        if digest != baseline['sha256']:
            return {'status': 'unavailable', 'reason': 'security preflight unavailable: the delivery baseline changed; abort'}
        prefix = self.evidence / f'{request_id}-{uuid.uuid4().hex[:8]}'
        manifest, report = Path(f'{prefix}-manifest.json'), Path(f'{prefix}-preflight.json')
        proc = self._security_script('delivery_scope.py', 'manifest', '--baseline', str(path), '--output', str(manifest))
        if proc.returncode:
            return {'status': 'unavailable', 'reason': f'security preflight unavailable: delivery_scope manifest exited '
                                                       f'{proc.returncode}: {proc.stderr.strip()[-300:]}'}
        proc = self._security_script('security_preflight.py', '--manifest', str(manifest), '--output', str(report),
                                     *([] if self.state['config'].get('review_report') else ['--run-changes-only']))
        try:
            document = json.loads(report.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            document = {}
        result = {'exit': proc.returncode, 'status': document.get('status', 'unknown'), 'report': str(report),
                  'scanned_files': document.get('scanned_files'),
                  'scanned_bytes': document.get('scanned_bytes'),
                  'preexisting_truncated': document.get('preexisting_truncated', 0),
                  'removed_paths': document.get('removed_paths', []),
                  'preexisting_findings': document.get('preexisting_findings', []),
                  'skipped_preexisting_files': document.get('skipped_preexisting_files', []),
                  'findings': [{key: row.get(key) for key in ('rule', 'path', 'line')} for row in document.get('findings', [])],
                  'uncovered_ignore': [row['category'] for row in document.get('ignore_coverage', []) if not row.get('covered')]}
        clean = (proc.returncode in (0, 1) and result['status'] in ('clean', 'review-required') and not result['findings']
                 and document.get('coverage_complete') is True and isinstance(document.get('ignore_coverage'), list))
        display_findings = list(dict.fromkeys((row['path'], row['rule']) for row in result['findings']))
        result['reason'] = None if clean else (
            f"security preflight {result['status']} (exit {proc.returncode})" +
            (f"; {document['reason']}" if document.get('reason') else '') +
            ''.join(f'; {rule} in {path}' for path, rule in display_findings[:10]) +
            (f'; {proc.stderr.strip()[-300:]}' if proc.returncode not in (0, 1) and proc.stderr.strip() else ''))
        return result

    def _changed_paths(self, deleted: bool = False) -> list[str]:
        base = self.state['config'].get('review_base') or 'HEAD'   # LG1-a2: a review-only run's committed part too
        diff = (['diff', '--name-only', '-z', '--no-renames', base] if deleted else   # a rename lists both paths
                ['diff', '--name-only', '-z', '--diff-filter=d', base])
        return [path for path in (*self._git(diff).split('\0'),
                                  *self._git(['ls-files', '-z', '--others', '--exclude-standard']).split('\0')) if path]

    def _require_polish_invocations(self, need: int, what: str) -> None:
        if need > self.invocation_limit() - self.state.get('q_reserved', 0) - self.state['invocations_used']:
            raise RuntimeError(f'{what} needs at least {need} more invocations; resume with a higher --max-invocations, or abort')

    def worktree_polish_fix_turn(self) -> None:
        """POLISH-Q fix leg: the persistent author fixes the delivered specialist blockers (the EXEC author turn). R5: it uses no
        EXEC round; the POLISH-Q stage budgets bound it."""
        owners = self._blocker_owners()   # every owner's re-review must fit before the author writes
        life = self.state['lifecycle']
        if (not self.state['config'].get('review_report') and life['stage'] == 'POLISH-Q'
                and self.state['next'] == 'polish-fix' and (base := life.get('fix_base'))):
            counts = life.get('specialist_counts', {})
            exhausted = [name for name in owners if life.get('counts_epoch', life['epoch']) == life['epoch']
                         and counts.get(name, 0) + 2 > budget_policy.BUDGET_CAPS['specialist'][0]]
            can_recheck = exhausted and life.get('polish_calls', 0) + 2 * len(owners) <= self._worktree_run_cap('POLISH-Q')
            last_fix = (life.get('polish_fixes') or [{}])[-1]
            # An operator fix was rechecked this epoch and left blockers on the current fix base.
            operator_hold = last_fix.get('operator') and last_fix['tree'] == base and last_fix['epoch'] == life['epoch']
            if can_recheck or operator_hold:
                tree = git_snapshot(self.workspace)[0]
                if can_recheck and tree != base:
                    self._require_polish_invocations(len(owners), 'the POLISH-Q recheck')
                    life.setdefault('operator_fixes', []).append(
                        {'tree': tree, 'base': base, 'owners': owners, 'sequence': self.state['sequence']})
                    counts.update(dict.fromkeys(exhausted, 0))
                    self.state['next'] = 'polish-recheck'
                    self.save()
                    print(f"NOTE: re-dispatching POLISH-Q owners for operator edit {base[:12]} -> {tree[:12]}: "
                          + ', '.join(owners))
                    return
                if operator_hold and tree == base:
                    remaining = self.blocking_open_findings()
                    if remaining:
                        self.hold('POLISH-Q blockers remain after the fix: ' + ', '.join(row['id'] for row in remaining))
                        return
        for name in owners:
            self._specialist_budget(name)
        if life.get('polish_calls', 0) + len(owners) + 1 > self._worktree_run_cap('POLISH-Q'):
            raise RuntimeError('POLISH-Q call budget cannot cover the re-reviews of this fix; abort')
        self._require_polish_invocations(1 + len(owners), 'the POLISH-Q fix')
        self.author_turn()
        if self.state['status'] == 'ACTIVE':
            self.state['next'] = 'polish-recheck'
            self.save()

    def worktree_polish_recheck_turn(self) -> None:
        """The owning specialists re-review their blockers on the fixed tree before EXEC replays."""
        life, tree = self.state['lifecycle'], git_snapshot(self.workspace)[0]
        if tree == life['fix_base']:   # the tree the blockers were raised or left open on
            self.state.update(next='polish-fix', delivered_review=worktree_lifecycle.delivered_findings(
                'polish-q', self.blocking_open_findings()))   # author_turn cleared it; the next fix needs it
            self.hold('POLISH-Q fix left the tree unchanged; only a fix on a new tree may close a specialist blocker')
            return
        progress = life.get('recheck')
        if not progress or progress['tree'] != tree:   # a replay on the same tree keeps the owners already done
            progress = life['recheck'] = {'tree': tree, 'owners': self._blocker_owners(), 'done': {}}
            self.save()
        paths = self._changed_paths()
        self.materialize_review_context()
        for name in progress['owners']:
            if name not in progress['done']:
                progress['done'][name] = self._specialist_turn(name, paths, tree)
                self.save()
        author = next((turn['sequence'] for turn in reversed(self.state['turns']) if turn.get('role') == 'author'
                       and turn.get('phase') == 'EXEC' and not turn.get('error')), None)
        fix = {
            'epoch': life['epoch'], 'base_tree': life['fix_base'], 'tree': tree, 'author_sequence': author,
            'recheck_turns': [progress['done'][name] for name in progress['owners']]}
        operator_fix = (life.get('operator_fixes') or [{}])[-1]
        if (operator_fix.get('tree') == tree and operator_fix['base'] == life['fix_base']
                and (author is None or author <= operator_fix['sequence'])):
            fix.update(author_sequence=None, operator=True)
        life.setdefault('polish_fixes', []).append(fix)
        life.pop('recheck')
        if remaining := self.blocking_open_findings():
            life['fix_base'] = tree
            self.state.update(next='polish-fix', delivered_review=worktree_lifecycle.delivered_findings('polish-q', remaining))
            self.hold('POLISH-Q blockers remain after the fix: ' + ', '.join(row['id'] for row in remaining))
        else:   # the fix wrote: a new EXEC convergence (the reviewer), then FINISH and POLISH-Q again
            life.pop('fix_base')
            self.state['lifecycle'] = {**life, 'stage': 'EXEC', 'epoch': life['epoch'] + 1, 'candidate_oid': None}
            self.state.update(phase='EXEC', next='reviewer', delivered_review='')
        self.save()

    def worktree_polish_turn(self) -> None:
        """ADR-11 POLISH-Q: fresh report-only specialists over the FINISH-approved tree."""
        life = self.state['lifecycle']
        if git_snapshot(self.workspace)[0] != life['candidate_oid']:
            raise RuntimeError('POLISH-Q tree differs from the FINISH-approved tree; inspect, then abort')
        last = next((row for row in reversed(life['receipts']) if row['stage'] == 'POLISH-Q'), {})
        blockers = [row['id'] for row in self.blocking_open_findings() if row.get('owner_role', '').startswith('specialist:')]
        report_mode = self.state['config'].get('review_report')
        if not report_mode and blockers and last.get('status') == 'HOLD' and last.get('candidate_oid') == life['candidate_oid']:
            raise RuntimeError('POLISH-Q blockers need a fix on a new tree, not a re-review: ' + ', '.join(blockers))
        request = worktree_lifecycle.stage_request(life, 'specialists')
        full = self._changed_paths()
        if life['pending'] != request:   # a new attempt; a replay keeps the specialists it already completed
            life['specialist_done'] = {}
            life['polish_scope'] = self._polish_scope(request, full)   # beside the request: begin() compares requests
        self.state['lifecycle'] = lifecycle_spine.begin(life, request)
        self.save()
        scope = self.state['lifecycle'].get('polish_scope') or {}
        if scope.get('request_id') != request['request_id'] or report_mode:   # a pass a v3.8.0 state left in flight
            scope = {'base': None}
        paths = scope['paths'] if scope['base'] else full   # v3.8.1: only what changed since the last specialist pass
        names = self._polish_specialists(paths) if paths or not scope['base'] else ()   # an empty delta: no dispatch
        done = self.state['lifecycle']['specialist_done']
        if self.state['config'].get('skip_quality_polish'):
            names = tuple(done)
        self._require_polish_invocations(len([name for name in names if name not in done]), 'POLISH-Q')
        if names:
            self.materialize_review_context()
        for name in names:
            if name not in done:
                done[name] = self._specialist_turn(name, paths, request['candidate_oid'],
                                                   *([paths] if scope['base'] else []))   # the delta, after an earlier pass
                self.save()
        blocking = self.blocking_open_findings()
        tree = git_snapshot(self.workspace)[0]
        posted = {}   # WI-POSTGATE B: a delivery run's specialist blockers are reported (or go to SECURITY), never fixed here
        if not report_mode and not self.state.get('review_only'):
            kinds = [(row['id'], self._post_gate_class(row)) for row in self.open_findings() if row.get('phase') == 'POLISH-Q']
            posted = {key: ids for key, kind in (('report_only', 'decide'), ('to_security', 'security'))
                      if (ids := [finding_id for finding_id, found in kinds if found == kind])}
        receipt = {**request, 'status': 'HOLD' if (blocking and not report_mode) or tree != request['candidate_oid'] else 'READY',
                   'output_oid': tree, 'specialists': list(names), 'specialist_turns': [done[name] for name in names],
                   'skipped': not names,   # skip_quality_polish, or no path changed since the last pass: a no-op receipt
                   **({'delta_base': scope['base'], 'delta_paths': paths} if scope['base'] else {}), **posted}
        if posted:
            print('NOTE: POLISH-Q is report-only in a delivery run: ' + '; '.join(
                [*(['needs your decision (delivery report, BACKLOG P1): ' + ', '.join(posted['report_only'])]
                   if 'report_only' in posted else []),
                 *(['goes to the SECURITY reviewer: ' + ', '.join(posted['to_security'])] if 'to_security' in posted else [])]))
        self.state['lifecycle'] = lifecycle_spine.complete(self.state['lifecycle'], receipt)
        self.state['lifecycle'].pop('specialist_done', None)
        self.state['lifecycle'].pop('polish_scope', None)
        if not report_mode and tree == request['candidate_oid']:   # v3.8.1: the next pass reviews only what changes after this
            self.state['lifecycle']['polish_approval'] = self._save_approval_manifest('polish')
        if report_mode:   # LG2-a2: specialists only report; no fix leg, no blocker gate
            if tree != request['candidate_oid']:
                self.hold('POLISH-Q tree differs from the reviewed report tree; inspect, then abort')
            else:   # LG2-a3: on to the report SECURITY stage
                self.state['lifecycle']['stage'] = 'SECURITY'
                self.state['next'] = 'security'
        elif blocking and all(row.get('owner_role', '').startswith('specialist:') for row in blocking):
            self.state['lifecycle']['fix_base'] = tree
            self.state.update(phase='EXEC', next='polish-fix',
                              delivered_review=worktree_lifecycle.delivered_findings('polish-q', blocking))
        elif blocking:
            self.hold('POLISH-Q open blocking findings: ' + ', '.join(row['id'] for row in blocking))
        elif tree != request['candidate_oid']:
            self.hold('POLISH-Q tree differs from the FINISH-approved tree; inspect, then abort')
        elif self._advisory_fix_round(len(names)):   # ADVFIX: one author round for the advisory findings, before the writers
            pass
        elif queue := self._quality_writers_tail(full, len(names), request):   # D09 C1-b1: the writer legs, in order
            self.state['lifecycle']['writer_queue'] = queue
            self.state['next'] = 'polish-simplify' if queue[0] == 'simplifier' else 'polish-tests'
        else:
            self.state['lifecycle']['stage'] = 'DOCS'
            self.state['next'] = 'docs'
        self.save()

    def _polish_scope(self, request: dict, full: list[str]) -> dict:
        """v3.8.1 POLISH-Q delta: after a completed specialist pass, the next pass reviews only the paths changed since it
        (deleted paths dropped). base None (no readable earlier pass) means today's whole change."""
        record = self.state['lifecycle'].get('polish_approval')
        previous = self._approval_manifest(record)
        if previous is None:
            return {'request_id': request['request_id'], 'base': None, 'paths': None}
        current = dict(git_snapshot(self.workspace)[1])   # a path restored to the review base still changed since the pass
        return {'request_id': request['request_id'], 'base': record['tree'],
                'paths': [path for path in worktree_lifecycle.manifest_delta(previous, current)
                          if current.get(path, 'missing') != 'missing']}   # deleted paths dropped

    def _advisory_fix_round(self, specialists: int) -> bool:
        """ADVFIX (owner 2026-10-06, "加一轮修非阻塞"): at the first clean POLISH-Q exit of a run with
        --advisory-fix-round, the non-blocking findings still open (MINOR, LOW, a gate's MEDIUM/LOW; from the EXEC
        reviewers, the gate and the specialists alike) go to the author for ONE fix round, then the normal chain (EXEC
        reviewer, shadow, gate, FINISH, specialists) and back here, before the quality writers. Once per run; its round
        is credited outside --max-exec-rounds; no invocation headroom (one author call plus a replay) skips it with the
        reason. Findings still open afterwards stay advisory. True when the round was started."""
        if not self.state['config'].get('advisory_fix_round') or self.state.get('advisory_fix'):
            return False
        findings = self.nonblocking_open_findings()   # v3.8.1: MINOR/LOW security rows are advisory too
        detail = self._quality_writer_shortfall(1, specialists) if findings else None
        if not findings or detail:
            self.state['advisory_fix'] = {'state': 'skipped', 'reason': detail or 'no open non-blocking findings'}
            self.progress('advisory-fix', state='skipped', detail=self.state['advisory_fix']['reason'])
            return False
        life = self.state['lifecycle']
        self.state['advisory_fix'] = {'state': 'ran', 'findings': [row['id'] for row in findings], 'epoch': life['epoch'] + 1,
                                      'start': self.state['exec_rounds']}
        self.state['lifecycle'] = {**life, 'stage': 'EXEC', 'epoch': life['epoch'] + 1, 'candidate_oid': None}
        self.state.update(phase='EXEC', next='author',
                          delivered_review=self.advisory_message(findings, 'advisory-fix-round'))
        self.progress('advisory-fix', state='ran', detail=f'{len(findings)} non-blocking findings to the author')
        return True

    def _quality_writers_tail(self, paths: list[str], specialists: int, request: dict) -> list[str]:
        """D09 C1-a (d09-cap1-writer-passes.md §3): at a clean POLISH-Q exit, check each writer without a state against
        the skip rules and record a skip once per item. Returns the writers that pass every rule, in leg order (C1-b1)."""
        life, config = self.state['lifecycle'], self.state['config']
        marker = life.setdefault('quality_writers', {})
        if not any(writer in marker for writer in worktree_lifecycle.QUALITY_WRITERS['both']):   # §2: this exit's tree
            marker['base_oid'] = request['candidate_oid']
        wanted = worktree_lifecycle.QUALITY_WRITERS[config.get('quality_writers') or 'off']
        reasons = {}
        for writer in (w for w in worktree_lifecycle.QUALITY_WRITERS['both'] if w not in marker):
            reasons[writer] = ('skip-quality-polish' if config.get('skip_quality_polish') else 'off' if writer not in wanted else
                               'no-test-command' if not self.state.get('test_command_explicit') else
                               'small' if writer == 'simplifier' and self._code_lines_changed() < 20 else
                               'no-test-file' if writer == 'test-writer' and not any(map(worktree_lifecycle.is_test_path, paths))
                               else None)
        left = [writer for writer, reason in reasons.items() if reason is None]
        detail = self._quality_writer_shortfall(len(left), specialists) if left else None
        for writer, reason in reasons.items():
            if reason is None and not detail:
                self.progress('quality-writer', writer=writer, state='queued')
                continue
            self._writer_state(writer, {'state': 'skipped:' + (reason or 'budget'), **({'detail': detail} if reason is None else {}),
                                        'receipt': request['request_id'], 'digest': marker['base_oid']})
        return [] if detail else left

    def _writer_state(self, writer: str, row: dict) -> None:
        """D09 §3: a writer's state, written once per item, with one evidence record and a progress line."""
        row['evidence'] = str(self.evidence / f"{self.state['sequence']:03d}-polish-q-{writer}.json")
        atomic_json(Path(row['evidence']), {'writer': writer, **row})
        self.state['lifecycle']['quality_writers'][writer] = row
        self.progress('quality-writer', writer=writer, state=row['state'], detail=row.get('detail', ''))

    def worktree_writer_turn(self) -> None:
        """D09 (d09-cap1-writer-passes.md §2): one POLISH-Q writer leg through the FINISH writer path, bound to its
        input tree, judged by the tree, not the answer: a READY change that passes the local test run is kept (`wrote`,
        the replay follows), one that fails it is rolled back (`rolled-back:tests`), a HOLD with a change is rolled back
        (`rolled-back:hold`), and one that touches a reserved DOCS path or `.review-loop/` config is refused before the
        local run (`rolled-back:boundary`). A failed attempt is rolled back as `exhausted`; only a turn without tool calls
        is retried, once. Every rollback verifies."""
        life = self.state['lifecycle']
        marker, writer = life['quality_writers'], 'simplifier' if self.state['next'] == 'polish-simplify' else 'test-writer'
        if not (leg := life.get('writer_leg')) or leg['writer'] != writer:   # a new leg: bind and capture once
            input_oid = (marker.get('simplifier') or {}).get('output_oid') if writer == 'test-writer' else None
            input_oid = input_oid or marker['base_oid']
            if git_snapshot(self.workspace)[0] != input_oid:
                if marker.get('baseline_stopped') and 'baseline' not in marker:
                    raise LocalTestTreeChanged()   # a resume stays stopped until the edit is taken back
                raise RuntimeError(f'POLISH-Q {writer}: the tree differs from its input {input_oid[:12]}; inspect, then abort')
            if 'base_capture' not in marker:   # §2: the restore point of a whole-group rollback, taken before the baseline
                marker['base_capture'] = self._writer_capture(self.internal / 'writers' / f"{life['epoch']}-base")
            if 'baseline' not in marker and not self._green_baseline(marker):   # §3: once, before the first writer
                return
            leg = life['writer_leg'] = {'writer': writer, 'input_oid': input_oid, 'attempts': 0,
                                        'capture': self._writer_capture(self.internal / 'writers' / f"{life['epoch']}-{writer}"),
                                        **({'test_cases': self._test_case_count()} if writer == 'test-writer' else {})}
            self.save()
        request = worktree_lifecycle.stage_request(life, writer) if life['pending'] is None else life['pending']
        paths = self._changed_paths()
        paths = paths if writer == 'simplifier' else [path for path in paths if worktree_lifecycle.is_test_path(path)]
        prompt = lambda: (worktree_lifecycle.writer_prompt(writer, self._simplifier_body() if writer == 'simplifier' else '',
                                                           paths, self.args.test_command, self._docs_reserved_note(),
                                                           host_only=self._host_mode() == 'only')
                          + '\n' + LONG_COMMAND_RULE + self.operator_rulings_prompt('author')
                          + opv.prompt_block(self, git_snapshot(self.workspace)[0], atomic_json))
        result, state = None, None
        while state is None and result is None:
            life = self.state['lifecycle']   # lifecycle_spine.begin replaces the dict: count on the current one
            counts = life.setdefault('writer_counts', {})
            reserved = self._recorded_lifecycle_writer(request) is None
            if reserved:
                if (counts.get(writer, 0) + 1 > budget_policy.BUDGET_CAPS[writer][0] or
                        life.get('polish_calls', 0) + 1 > self._worktree_run_cap('POLISH-Q')):
                    state = 'exhausted'
                    break
            try:
                if reserved:
                    with self._reserve_polish_dispatch('writer_counts', writer):
                        result = self._lifecycle_writer(request, f'POLISH-Q {writer}', prompt)
                else:
                    result = self._lifecycle_writer(request, f'POLISH-Q {writer}', prompt)
            except (RateLimitedTurn, RateLimitDeadline, WriterGitGuard):
                raise
            except RuntimeError as exc:   # any other failure is a failed attempt
                self.progress('quality-writer', writer=writer, state='failed attempt', detail=brief_reason(str(exc)))
                state = 'exhausted'
            if state:
                break
            turn = next(t for t in self.state['turns'] if t['sequence'] == result['sequence'])
            if not turn.get('observed_tool_calls'):
                turn['discarded'] = 'no tool calls'
                result = None
                if leg['attempts'] >= 2: state = 'exhausted'
                elif git_snapshot(self.workspace)[0] != leg['input_oid']: state = 'exhausted'   # it wrote anyway: no retry
        output = git_snapshot(self.workspace)[0]
        if state is None:
            self.render(result, writer, 'POLISH-Q')
            # What is judged, and what the local test runs, is the tree the writer's turn ended with, also after a resume. Back at
            # the writer's input (a rollback that ended before its receipt was saved) nothing is left to judge: a no-op.
            if result['answer']['status'] != 'HOLD' and output not in (result['snapshot'], leg['input_oid']):
                raise LocalTestTreeChanged()
            state = ('no-op' if output == leg['input_oid'] else 'rolled-back:hold' if result['answer']['status'] == 'HOLD' else
                     'rolled-back:boundary' if self._writer_boundary(leg) else
                     'rolled-back:tests' if self._test_cases_dropped(leg) else   # F1: no test case may disappear
                     'wrote' if self._writer_local_check(writer, result['snapshot']) else 'rolled-back:tests')
        evidence = (self._writer_rollback(writer, leg, (result or {}).get('sequence'))
                    if output != leg['input_oid'] and state != 'wrote' else None)
        receipt = {**request, 'status': 'READY', 'output_oid': git_snapshot(self.workspace)[0], 'writer_state': state,
                   'sequence': (result or {}).get('sequence')}
        self.state['lifecycle'] = life = lifecycle_spine.complete(self.state['lifecycle'], receipt)
        life.pop('writer_git', None)
        life.pop('writer_leg', None)
        self._writer_state(writer, {'state': state, 'input_oid': leg['input_oid'], 'output_oid': receipt['output_oid'],
                                    'receipt': request['request_id'], 'digest': leg['input_oid'], 'sequence': receipt['sequence'],
                                    'attempts': leg['attempts'], **({'diff': evidence} if evidence else {}),
                                    **({'test': leg['test']} if leg.get('test') else {}),
                                    **({'boundary': leg['boundary']} if leg.get('boundary') else {}),
                                    **({'detail': leg['detail']} if leg.get('detail') else {}),
                                    **({'files': leg['files']} if state == 'wrote' else {})})
        queue = [name for name in life.get('writer_queue', []) if name not in life['quality_writers']]
        if queue:
            self.state['next'] = 'polish-tests'
        elif life.pop('writer_queue', None) is not None and git_snapshot(self.workspace)[0] != life['quality_writers']['base_oid']:
            self._writer_replay()   # §2: a kept write is reviewed before DOCS
        else:
            life['stage'] = 'DOCS'
            self.state['next'] = 'docs'
        self.save()

    def _writer_boundary(self, leg: dict) -> list[str]:
        """§2 write boundary, as for FINISH: a reserved DOCS path or `.review-loop/` config is outside the writer's grant,
        so such a change is refused before the local check and the review (`rolled-back:boundary`)."""
        keep = Path(leg['capture'])
        recorded = json.loads((keep / 'record.json').read_text(encoding='utf-8'))
        now = readonly_guard.state(self.workspace, keep)['tree']
        reserved = set(self._docs_allowlist()) - set(self._docs_owned())
        leg['files'] = sorted(self._git_names(['diff', '--name-only', '--no-renames', '-z', recorded['tree'], now]))   # F2
        leg['boundary'] = [path for path in leg['files'] if path in reserved or path.split('/', 1)[0] == '.review-loop']
        return leg['boundary']

    def _test_case_count(self, extra: tuple = ()) -> dict:
        """D09 F1: the test functions per changed test file (a plain pattern count, no discovery): Python `def test…`,
        Go `func Test…`, Rust `#[test]`, JS/TS `it(…)`/`test(…)`. A deleted file counts 0."""
        paths = sorted({*extra, *(p for p in self._changed_paths() if worktree_lifecycle.is_test_path(p))})
        read = lambda path: (self.workspace / path).read_text(encoding='utf-8', errors='replace') if (self.workspace / path).is_file() else ''
        return {path: len(TEST_CASE_RE.findall(read(path))) for path in paths}

    def _test_cases_dropped(self, leg: dict) -> bool:
        """D09 F1: consolidation may merge or parametrize but never drop a case; a lower count is a failed local test."""
        if 'test_cases' not in leg:
            return False
        now = self._test_case_count(tuple(leg['test_cases']))
        tree = json.loads((Path(leg['capture']) / 'record.json').read_text(encoding='utf-8'))['tree']   # the leg's input tree
        before = sum(leg['test_cases'].values()) + sum(self._tree_test_cases(tree, path) for path in now if path not in leg['test_cases'])
        after = sum(now.values())   # a test file the writer newly touched counts on both sides
        if after < before:
            leg['detail'] = f'test cases {before} -> {after} in the changed test files'
            self.progress('quality-writer', writer=leg['writer'], state='test cases dropped', detail=leg['detail'])
        return after < before

    def _tree_test_cases(self, tree: str, path: str) -> int:
        """D09 F1: the test cases of one path in a captured tree (0 when the path is not in it)."""
        if not (row := self._git(['ls-tree', '-z', tree, '--', path]).rstrip('\0')):
            return 0
        data = subprocess.run(candidate_tree.git_command('cat-file', 'blob', row.split('\t', 1)[0].split()[2], cwd=self.workspace),
                              cwd=self.workspace, capture_output=True, check=True).stdout
        return len(TEST_CASE_RE.findall(data.decode(errors='replace')))

    def _writer_local_check(self, writer: str, tree: str) -> Optional[bool]:
        """§2 local check after a changed READY turn: True keeps the write (the replay follows), False rolls it back
        (`rolled-back:tests`). The run is recorded on the leg and in the writer's marker row."""
        run = self.state['lifecycle']['writer_leg']['test'] = self._test_run(writer, tree)
        self.save()
        return run['passed']

    def _green_baseline(self, marker: dict) -> bool:
        """§3 green baseline: the test command runs once on base_oid before the first writer. A fail, a timeout or a
        changed tree (restored from base_capture first) skips every queued writer as `skipped:no-green-baseline`."""
        try: run = marker['baseline'] = self._test_run('baseline', marker['base_oid'])
        except LocalTestTreeChanged:
            marker['baseline_stopped'] = True
            raise
        if run['tree_changed']:
            self._writer_rollback('baseline', {'capture': marker['base_capture'], 'input_oid': marker['base_oid']}, None)
        if run['passed']:
            self.save()
            return True
        life = self.state['lifecycle']
        for writer in life.pop('writer_queue', []):
            self._writer_state(writer, {'state': 'skipped:no-green-baseline', 'detail': run['reason'], 'digest': marker['base_oid'],
                                        'receipt': (life['receipts'][-1] if life['receipts'] else {}).get('request_id')})
        life['stage'] = 'DOCS'
        self.state['next'] = 'docs'
        self.save()
        return False

    def _run_test_command(self, log: Path, timeout: int, tag: str,
                          started: Optional[list] = None) -> tuple[Optional[int], str]:
        """The configured test under /bin/sh -c (Git Bash -c on Windows) in the workspace with the operator's environment,
        output to `log`: (exit code, '') or (None or the code, why it did not finish). The whole process group ends with the
        run, on a time-out, an interrupt or `stop` too."""
        code, reason = None, ''
        try:
            with open(log, 'wb') as out:
                shell = '/bin/sh'
                if winplat.IS_WINDOWS:
                    shell = winplat.git_bash()
                    if not shell:
                        raise FileNotFoundError('Git for Windows is required for local tests; install it or set '
                                                'CLAUDE_CODE_GIT_BASH_PATH to its bash.exe')
                proc = None
                try:
                    DETACH_TURN['spawning'] = True
                    try:   # Non-login -c matches the Bash tool: do not source login profiles or replace the inherited PATH.
                        proc, job = winplat.spawn_group([shell, '-c', self.args.test_command], f'{self.run_dir.name}-test-{tag}',
                                                        cwd=self.workspace, stdout=out, stderr=subprocess.STDOUT,
                                                        stdin=subprocess.DEVNULL, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
                        DETACH_TURN['group'] = proc.pid
                        if started is not None: started.append(True)
                    finally:
                        DETACH_TURN['spawning'] = False
                        if DETACH_TURN.pop('stop', False):
                            stop_turn_group()
                    try:
                        code = proc.wait(timeout=timeout)
                    except subprocess.TimeoutExpired:
                        reason = f'timed out after {timeout}s'
                finally:   # before the snapshot: no leftover child of the command (a test server) may change the tree later
                    DETACH_TURN['group'] = None
                    if proc is not None:
                        try: winplat.kill_group(proc.pid, job)
                        except (ProcessLookupError, PermissionError): pass   # the group is already gone
                        proc.wait()
        except OSError as exc:
            reason = f'could not run: {exc}'
        return code, reason

    def _test_run(self, label: str, tree: Optional[str] = None) -> dict:
        """§2 local test executor (no model call, no invocation): the explicitly configured test command under /bin/sh -c (Git Bash -c on Windows)
        in the workspace, bounded by the run's --timeout, its output in evidence; only the exit code counts, and a run
        that changes the live tree (tracked or untracked non-ignored files) fails."""
        log = self.evidence / f"{self.state['sequence']:03d}-polish-q-{label}-test.log"
        before, code, reason, started = git_snapshot(self.workspace)[0], None, '', []
        if tree is not None and before != tree:
            raise LocalTestTreeChanged()
        def unavailable(why):
            raise HostTestUnavailable(why)
        try:
            waits = self._host_mode() != 'off'
            with self._host_test_turn(unavailable) if waits else nullcontext():
                if waits and git_snapshot(self.workspace)[0] != before:   # neither run nor rolled back: it may be your edit
                    raise LocalTestTreeChanged()
                code, reason = self._run_test_command(log, self.args.timeout, label, started)
        except HostTestUnavailable as exc:
            reason = f'could not run: {exc}'
        changed = git_snapshot(self.workspace)[0] != before
        if changed and not started:   # no command ran, so the change is not its own: keep it
            raise LocalTestTreeChanged()
        inherited = (self.known_failures and not reason and not changed and type(code) is int and code != 0   # WI-KIF
                     and inherited_test_run({'command': str(self.args.test_command), 'exit_code': code,
                                             'output': log.read_text(encoding='utf-8', errors='replace')},
                                            self.args.test_command, self.known_failures))
        reason = reason or ('changed the tree' if changed else '' if code == 0 or inherited else f'exit {code}')
        self.progress('quality-writer', writer=label, state='local test ' + ('passed' if not reason else 'failed'), detail=reason)
        return {'command': str(self.args.test_command), 'exit': code, 'tree_changed': changed, 'passed': not reason,
                'reason': reason, 'log': str(log), **({'inherited_failures': inherited} if inherited else {})}

    def _writer_replay(self) -> None:
        """§2: kept writes start a new EXEC convergence (the polish-fix transition, counted like a FINISH write): the EXEC
        reviewer and shadow, FINISH and fresh specialists review the writer diff before DOCS (the gate ran once)."""
        life, marker = self.state['lifecycle'], self.state['lifecycle']['quality_writers']
        replay = {'epoch': life['epoch'] + 1, 'from_epoch': life['epoch'], 'sequence': self.state['sequence'],
                  'writers': [w for w in worktree_lifecycle.QUALITY_WRITERS['both'] if (marker.get(w) or {}).get('state') == 'wrote'],
                  'statuses': {row['id']: row['status'] for row in self.state['finding_ledger']}}
        self.state['lifecycle'] = {**life, 'stage': 'EXEC', 'epoch': life['epoch'] + 1, 'candidate_oid': None, 'writer_replay': replay}
        self.state.update(phase='EXEC', next='reviewer', delivered_review='')   # R5: a writer replay uses no EXEC round
        self.progress('quality-writer', writer=', '.join(replay['writers']), state=f"replay epoch {replay['epoch']}")

    def _writer_review_rollback(self, source: str, sequence: int) -> bool:
        """§2 "one chance in review": a replay non-approval other than eligible advisory REVISE (the gate never reviews a
        replay: it ran once, before FINISH) rolls back the writers, marks each writer that wrote `rolled-back:review`, and reopens rows the replay closed
        except operator-withdrawn rows, which stay withdrawn.
        New blockers outside writer files stay open and take EXEC repair. Otherwise new open rows are withdrawn and a
        POLISH-Q READY receipt on base_oid cites the previous epoch's receipts on that digest; then DOCS."""
        life = self.state.get('lifecycle') or {}
        replay = life.get('writer_replay')
        if not replay or replay['epoch'] != life.get('epoch') or life.get('stage') != 'EXEC':
            return False
        marker, base = life['quality_writers'], life['quality_writers']['base_oid']
        if targets := self._writer_review_targets(replay, marker):   # F2: disjoint files, the findings name one writer
            diff = self._revert_paths(sorted({path for writer in targets for path in marker[writer]['files']}),
                                      Path(marker['base_capture']), sequence)
            self._revert_replay_findings(replay, sequence, f'the {", ".join(targets)} change was rolled back after the replay '
                                                           f'{source} (rolled-back:review); the other writer stays')
            for writer in targets:
                self._writer_state(writer, {**marker[writer], 'state': 'rolled-back:review', 'review': source, 'review_diff': diff})
            replay.update(writers=[w for w in replay['writers'] if w not in targets], partial=True, sequence=self.state['sequence'],
                          statuses={row['id']: row['status'] for row in self.state['finding_ledger']})
            # R5: a writer rollback uses no EXEC round; the kept writer change is reviewed again
            self.state.update(next='reviewer', delivered_review='', pending_reviewer_result_sequence=None)
            self.progress('quality-writer', writer=', '.join(targets), state='rolled-back:review', detail='the other writer is reviewed again')
            self.save()
            return True
        retained = self._writer_unrelated_findings(replay, marker)
        diff = self._writer_rollback('review', {'capture': marker['base_capture'], 'input_oid': base}, sequence)
        self._revert_replay_findings(replay, sequence, f'the writer change was rolled back to base_oid after the replay {source} '
                                                       '(rolled-back:review)', retain={row['id'] for row in retained})
        for writer in replay['writers']:
            self._writer_state(writer, {**marker[writer], 'state': 'rolled-back:review', 'output_oid': base, 'review': source,
                                        'review_diff': diff})
        if retained:
            life.pop('writer_replay')
            life['candidate_oid'] = None
            self.state.update(pending_reviewer_result_sequence=None)
            self.set_effective_verdict('REVISE')
            if self._exec_limit_stops():
                self.round_limit_hold(self._exec_limit_reason())
                return True
            self.state.update(next='author', delivered_review=self._writer_repair_review(retained))
            self.save()
            return True
        convergence = life.get('exec_convergence') or {}   # the previous epoch's EXEC approval and gate on this digest
        cites = {**({'exec_reviewer': convergence.get('reviewer_sequence'), 'gate': convergence.get('gate_sequence')}
                    if convergence.get('tree') == base else {}),
                 'receipts': [row['request_id'] for row in life['receipts'] if row.get('epoch') == replay['from_epoch'] and
                              row.get('role') in ('finisher', 'specialists') and row.get('status') == 'READY' and
                              row.get('output_oid') == base]}   # FINISH and the clean specialists
        life = {**{key: value for key, value in life.items() if key != 'writer_replay'}, 'stage': 'POLISH-Q', 'candidate_oid': base}
        request = worktree_lifecycle.stage_request(life, 'writer-rollback')
        life = lifecycle_spine.complete(lifecycle_spine.begin(life, request), {
            **request, 'status': 'READY', 'output_oid': base, 'writer_state': 'rolled-back:review', 'cites': cites})
        self.state['lifecycle'] = lifecycle_spine.advance(life)   # POLISH-Q -> DOCS
        self.state.update(next='docs', delivered_review='', pending_reviewer_result_sequence=None)
        self.save()
        return True

    def _revert_replay_findings(self, replay: dict, sequence: int, note: str, retain: set = frozenset()) -> None:
        """§2: restore replay-closed rows and withdraw new open rows unless retained; operator withdrawals stay closed."""
        withdrawn = {finding_id for ruling in self.state.get('operator_rulings', []) for finding_id in ruling['finding_ids']}
        for row in self.state['finding_ledger']:
            if row['id'] in retain or row['id'] in withdrawn:
                continue
            before = replay['statuses'].get(row['id'])
            if row['status'] != (before or 'withdrawn') and (before or row['status'] == 'open'):
                row['status'] = before or 'withdrawn'
                row['status_history'].append({'round': sequence, 'status': row['status'], 'evidence': note})
                self._progress_finding(row)
        self.write_ledger()

    def _writer_repair_review(self, rows: list[dict], source: Optional[str] = None) -> str:
        """Deliver retained findings with their original source and gate rubric after the writers were restored."""
        return json.dumps({
            'source': source or '+'.join(sorted({row['source'] for row in rows})), 'status': 'REVISE',
            'context': "The quality writers' change was rolled back; these findings are about the current tree.",
            'findings': [{**{key: row.get(key, '') for key in
                            (('id', 'severity', 'file', 'body') if row['source'] == 'adversarial-gate' else
                             ('id', 'severity', 'file', 'summary', 'failure_scenario'))},
                          'source': row['source'], **worktree_lifecycle.latest_review_fields(row)}
                         for row in rows],
        }, ensure_ascii=False)

    @staticmethod
    def _writer_finding_file(name) -> str:
        """Use the same relative path for writer ownership and rollback retention."""
        return re.sub(r':\d+.*$', '', str(name or '').strip()).removeprefix('./')

    def _writer_unrelated_findings(self, replay: dict, marker: dict) -> list[dict]:
        """New open blockers on code outside every writer's files survive a whole-group rollback."""
        files = {path for writer in worktree_lifecycle.QUALITY_WRITERS['both']
                 for path in (marker.get(writer) or {}).get('files', [])}
        return [row for row in self.blocking_open_findings() if row['id'] not in replay['statuses'] and
                self._writer_finding_file(row.get('file')) not in files]

    def _writer_review_targets(self, replay: dict, marker: dict) -> list[str]:
        """D09 F2 (owner 2026-10-06, "文件不重叠时分开回滚"): on the replay's first failure, when the two writers changed
        disjoint files and every blocking finding the replay raised names a file of exactly one of them, only that writer
        is rolled back. Otherwise (overlap, a finding with no file or outside both sets, one writer, the second failure)
        the answer is [] and both go back to base_oid."""
        writers = replay['writers']
        if replay.get('partial') or len(writers) != 2:
            return []
        files = {writer: set(marker[writer].get('files') or ()) for writer in writers}
        if not all(files.values()) or files[writers[0]] & files[writers[1]]:
            return []
        blocking = [row for row in self.blocking_open_findings() if row.get('origin_round', 0) > replay['sequence']]
        owners = [{writer for writer in writers if self._writer_finding_file(row.get('file')) in files[writer]} for row in blocking]
        named = set().union(*owners) if owners else set()
        return sorted(named) if blocking and all(owners) and len(named) == 1 else []

    def _revert_paths(self, paths: list[str], keep: Path, sequence: int, label: str = 'polish-q-review-partial') -> str:
        """F2: put these paths back to base_oid's content from base_capture's tree (a path absent there is deleted) and
        verify them; the other writer's files stay. The diff is kept as evidence."""
        recorded = json.loads((keep / 'record.json').read_text(encoding='utf-8'))
        base_tree, perms = recorded['tree'], recorded.get('perms') or {}
        for path in paths:
            if any(parent.is_symlink() for parent in (self.workspace / path).parents if self.workspace in parent.parents):
                raise RuntimeError(f'cannot restore {path} through a symbolic-link parent')
        diff = self.evidence / f"{self.state['sequence']:03d}-{label}.workspace-change.diff"
        now = readonly_guard.state(self.workspace, keep)['tree']
        winplat.write_text(diff, self._git(['diff', '--binary', '--no-ext-diff', '--no-textconv', base_tree, now, '--', *paths]))
        for path in paths:
            target = self.workspace / path
            if target.is_symlink() or target.exists():
                target.unlink()
            if row := self._git(['ls-tree', '-z', base_tree, '--', path]).rstrip('\0'):
                mode, _, oid = row.split('\t', 1)[0].split()
                data = subprocess.run(candidate_tree.git_command('cat-file', 'blob', oid, cwd=self.workspace),
                                      cwd=self.workspace, capture_output=True, check=True).stdout
                target.parent.mkdir(parents=True, exist_ok=True)
                if mode == '120000':
                    os.symlink(os.fsdecode(data), target)
                else:
                    target.write_bytes(data)   # the captured permission bits, as the full rollback restores them
                    os.chmod(target, perms.get(path, 0o755 if mode == '100755' else 0o644))
        if left := self._git_names(['diff', '--name-only', '-z', base_tree, readonly_guard.state(self.workspace, keep)['tree'],
                                    '--', *paths]):
            raise RuntimeError(f'{label} rollback: {", ".join(left)} could not be put back; restore by hand, see {diff}')
        return str(diff)

    def _writer_capture(self, keep: Path) -> str:
        """§2: the verified pre-writer record (RG.capture keeps the index copy, the permissions and the ignored set)."""
        record = readonly_guard.capture(self.workspace, keep)
        atomic_json(keep / 'record.json', record)
        return str(keep)

    def _writer_rollback(self, writer: str, leg: dict, sequence: Optional[int]) -> str:
        """§2: put the writer's input back from its capture and verify it; an unverified restore HOLDs through the
        existing unrestored path (resume refuses until the workspace is back)."""
        keep = Path(leg['capture'])
        recorded = json.loads((keep / 'record.json').read_text(encoding='utf-8'))
        diff = self.evidence / f"{self.state['sequence']:03d}-polish-q-{writer}.workspace-change.diff"
        try:
            readonly_guard.evidence(self.workspace, recorded, keep, diff)
            why = readonly_guard.restore(self.workspace, recorded, keep)
            if why is None and git_snapshot(self.workspace)[0] != leg['input_oid']: why = 'the tree still differs after the restore'
        except Exception as exc: why = f'{type(exc).__name__}: {exc}'
        if why:
            self._record_unrestored({'sequence': sequence, 'role': writer, 'snapshot': leg['input_oid'],
                                     'marks': {key: recorded[key] for key in ('head', 'branch', 'index')}},
                                    self.workspace, recorded, reason=why, evidence=str(diff))
            raise RuntimeError(f'POLISH-Q {writer}: its change could not be rolled back ({why}); restore it by hand, see {diff}')
        return str(diff)

    def _simplifier_body(self) -> str:
        path = HERE.parent / 'agents' / 'code-simplifier.md'
        raw = _read_role_source(path)
        if hashlib.sha256(raw).hexdigest() != self.state['role_dispatch_manifest']['agent_body_sha256'].get(path.name):
            raise RuntimeError('the code-simplifier body differs from the frozen role manifest')
        return worktree_lifecycle.agent_body(raw)

    def _quality_writer_shortfall(self, writers: int, specialists: int) -> Optional[str]:
        """D09 §3 headroom: one replay (W writers, reviewer, shadow, gate, finisher, S specialists) and POLISH-Q room for
        the last specialist's two dispatches. None when it all fits. The replay's rounds have their own budget (F3)."""
        room = self.invocation_limit() - self.state.get('q_reserved', 0) - self.state['invocations_used']
        if (need := writers + 4 + specialists) > room:
            return f'需要 {need} 次调用，剩余 {room} 次（约需再加 {need - room}）'
        if (used := self.state['lifecycle'].get('polish_calls', 0)) + writers + specialists + 1 > self._worktree_run_cap('POLISH-Q'):
            return f"POLISH-Q 调用 {used}/{self._worktree_run_cap('POLISH-Q')}，需要 {writers + specialists + 1}"
        return None

    def _code_lines_changed(self) -> int:
        """D09 §3 small change: added plus deleted lines in code files on the live tree, untracked files included."""
        base = self.state['config'].get('review_base') or 'HEAD'
        total = 0
        for field in self._git(['diff', '--numstat', '-z', '--no-renames', base, '--']).split('\0'):
            added, deleted, path = (field.split('\t', 2) + ['', '', ''])[:3]
            if added.isdigit() and deleted.isdigit() and worktree_lifecycle.is_code_path(path):
                total += int(added) + int(deleted)
        for name in self._git_names(['ls-files', '-z', '--others', '--exclude-standard']):
            if worktree_lifecycle.is_code_path(name) and (self.workspace / name).is_file() and not (self.workspace / name).is_symlink():
                data = (self.workspace / name).read_bytes()
                if b'\0' not in data[:8000]:   # binary is not code
                    total += len(data.splitlines())
        return total

    def _blocker_owners(self) -> list[str]:
        return sorted({row['owner_role'].split(':', 1)[1] for row in self.blocking_open_findings()
                       if row.get('owner_role', '').startswith('specialist:')})

    @contextmanager
    def _reserve_polish_dispatch(self, bucket: str, name: str, tool_attempt: int = 1):
        life = self.state['lifecycle']
        self.state['polish_reservation'] = {'bucket': bucket, 'name': name, 'before': self.state['sequence'],
                                           'tool_attempt': tool_attempt}
        counts = life[bucket]
        counts[name] = counts.get(name, 0) + 1
        life['polish_calls'] = life.get('polish_calls', 0) + 1
        if bucket == 'writer_counts':
            life['writer_leg']['attempts'] += 1
        self.save()
        try:
            yield
        finally:
            if self._reconcile_polish_reservation():
                self.save()

    def _reconcile_polish_reservation(self) -> bool:
        """Settle an interrupted dispatch from the same receipts used on normal return."""
        reservation = self.state.pop('polish_reservation', None)
        if reservation is None:
            return False
        bucket, name, before = (reservation[key] for key in ('bucket', 'name', 'before'))
        life = self.state['lifecycle']
        sequence = self.state['sequence']
        if bucket == 'specialist_counts' and self.state['config'].get('review_report'):
            life.setdefault('specialist_sequences', {}).update(
                {str(seq): name for seq in range(before + 1, sequence + 1)})
        refunded = sum(1 for row in [*self.state['turns'], *self.state.get('spawn_failures', [])]
                       if row.get('sequence', 0) > before and row.get('invocation_budget_counted') is False)
        delta = sequence - before - refunded - 1
        life[bucket][name] += delta
        life['polish_calls'] += delta
        if bucket == 'writer_counts':
            life['writer_leg']['attempts'] += delta
        return True

    def _specialist_budget(self, name: str) -> None:
        """Room for two dispatches (invoke may retry) per epoch."""
        life, caps = self.state['lifecycle'], budget_policy.BUDGET_CAPS
        if life.setdefault('counts_epoch', life['epoch']) != life['epoch']:
            life.update(counts_epoch=life['epoch'], specialist_counts={})
        counts = life.setdefault('specialist_counts', {})
        if life.get('polish_calls', 0) + 2 > self._worktree_run_cap('POLISH-Q') or counts.get(name, 0) + 2 > caps['specialist'][0]:
            raise RuntimeError('POLISH-Q specialist budget exhausted: ' + name)

    def _out_of_delta(self, file, delta: list[str]) -> bool:
        """v3.8.1: a finding's file outside the pass's delta; an empty file is in it. The value may name several paths
        or carry suffixes ('a.py:12:5', 'a.py, b.py', 'a.py (foo)'): it is in the delta when any of its path tokens is."""
        raw = str(file or '').strip()
        if not raw:
            return False
        for token in [raw, *re.split(r'[\s,;()]+', raw)]:
            path = re.sub(r'(?::\d+)+(?:-\d+)?$', '', token.strip())
            if not path:
                continue
            if os.path.isabs(path):
                try:
                    path = Path(path).relative_to(self.workspace).as_posix()
                except ValueError:
                    continue
            while path.startswith('./'):
                path = path[2:]
            if path in delta:
                return False
        return True

    def _specialist_location(self, file) -> Optional[tuple[str, str]]:
        """Find one unambiguous path and the first positive line in a specialist's file field."""
        drive, tail = os.path.splitdrive(str(file or '').strip())
        location = re.fullmatch(r'([^\s,;():]+)((?::[0-9]+(?:-[0-9]+)?)+)', tail)
        if location is None:
            return None
        path, suffix = location.groups()
        path = drive + path
        if os.path.isabs(path):
            try:
                path = Path(path).relative_to(self.workspace).as_posix()
            except ValueError:
                return None
        while path.startswith('./'):
            path = path[2:]
        if not path or path == '.' or '..' in Path(path).parts:
            return None
        line = next((number for match in re.finditer(r':([0-9]+)', suffix)
                     if (number := match.group(1).lstrip('0'))), None)
        return (path, line) if line is not None else None

    def _specialist_turn(self, name: str, paths: list[str], tree: str, delta_paths: Optional[list[str]] = None) -> dict:
        life = self.state['lifecycle']
        path = HERE.parent / 'agents' / (name + '.md')
        try:
            raw = _read_role_source(path)
            body = worktree_lifecycle.agent_body(raw)
        except (ValueError, UnicodeError) as exc:
            raise RuntimeError(f'specialist {name} body cannot be read: {exc}') from exc
        body_sha256 = hashlib.sha256(raw).hexdigest()
        if body_sha256 != self.state['role_dispatch_manifest']['agent_body_sha256'].get(path.name):
            raise RuntimeError('specialist body differs from the frozen role manifest: ' + name)
        owner = 'specialist:' + name
        owned = [row for row in self.open_findings() if row.get('owner_role') == owner]
        protocol = self._review_protocol(paths) + (
            '\nOnly these paths changed since the last specialist pass; the rest of delta.patch was covered already: '
            'review these paths only.' if delta_paths is not None else '')
        prompt = (worktree_lifecycle.specialist_prompt(name, body, self.args.test_command, owned,
                                                       protocol + '\n' + MISSING_HOST_TEST_RULE +
                                                       '\nUse a single path:line in the file field of each finding.', self._change_noun(),
                                                       test_instruction=self._test_instruction(tree)) +
                  self._guidance(QUALITY_GUIDANCE) + self._specialist_operator_evidence(tree) +
                  self.operator_rulings_prompt('fresh'))
        pending = (self.state.get('rate_limit_wait') or {}).get('dispatch', {})
        first_attempt = pending.get('tool_attempt', 1) if pending.get('specialist') == name else 1
        for attempt in range(first_attempt, 3):   # a turn without tool calls is discarded and retried once
            self._specialist_budget(name)
            with self._reserve_polish_dispatch('specialist_counts', name, attempt):
                result = self.invoke('reviewer', 'POLISH-Q', prompt, review_schema(scoped=bool(self._usage_context())), fresh=True)
            turn = next(t for t in self.state['turns'] if t['sequence'] == result['sequence'])
            if turn.get('snapshot_before') != tree:
                raise RuntimeError(f'specialist {name} reviewed a tree other than the one under review')
            if turn.get('observed_tool_calls'):
                break
            turn['discarded'] = 'no tool calls'
            self.save()
            if attempt == 2:
                raise RuntimeError(f'specialist {name} made no tool calls after one retry')
        answer = self._stage_review_answer(result['answer'], owner)
        if answer['status'] == 'HOLD' or (answer['status'] != 'APPROVE' and not answer['full_review'] and not any(
                row.get('disposition') == 'still_open' for row in answer.get('prior_findings') or [])):
            raise RuntimeError(unusable_review(f'specialist {name}', answer))
        findings = worktree_lifecycle.normalized_findings(name, answer['full_review'])   # validate before any ledger write
        if missing := self.apply_dispositions(answer.get('prior_findings') or [], result['sequence'],
                                              [row['id'] for row in owned], owner):
            raise RuntimeError(f'specialist {name} omitted dispositions for its findings: ' + ', '.join(missing))
        proof = self._test_proof(tree, turn)
        self._save_test_evidence(turn, proof, validated=True)
        self.record_findings(owner, 'POLISH-Q', result['sequence'], findings)
        if delta_paths is not None:   # v3.8.1: a new finding on a path this pass did not need to review is recorded as advisory
            marked = False
            for row in self.state['finding_ledger']:
                if (row.get('source') == owner and row.get('origin_round') == result['sequence'] and row['status'] == 'open'
                        and not row.get('out_of_delta') and self._out_of_delta(row.get('file'), delta_paths)):
                    row.update(out_of_delta=True, advisory=True)
                    row['status_history'].append({'round': result['sequence'], 'status': 'open', 'evidence':
                                                  'outside this POLISH-Q pass delta (unchanged since the last specialist '
                                                  'pass): recorded as advisory, not blocking'})
                    marked = True
            if marked:
                self.write_ledger()
        self.render({**result, 'answer': answer}, 'specialist-' + name, 'POLISH-Q')
        return {'name': name, 'sequence': result['sequence'], 'body_sha256': body_sha256, 'reviewed_snapshot': tree,
                'observed_test': self._observed_test(answer), 'status': answer['status'],
                **self._test_provenance(proof, result['sequence'])}   # W2a-1 L-3: recorded, not enforced

    def _transferred_scope_lines(self) -> list[str]:
        scopes = [split['scope'] for split in self.state.get('round_splits', {}).values()]
        return (['Transferred scope is out of scope, including under a new finding ID. Review new regressions within '
                 'the retained scope as usual. Deferred work: ' + ' | '.join(scopes)] if scopes else [])

    def _review_protocol(self, paths: list[str]) -> str:
        # The EXEC reviewer's protocol supplies program review views, permissions and evidence requirements.
        return '\n'.join([
            *self._transferred_scope_lines(),
            f'Workspace: {self.workspace}', f'Work item: {self.context / "workitem.md"}',
            self._plan_ref(f'Approved plan: {self.context / "plan.md"}'),
            f'Program-materialized review files: {self.context / "delta.patch"}, delta.stat and status.txt.',
            'Changed paths: ' + (', '.join(paths) or 'none'), self.inspection_prompt('reviewer'),
            REVIEW_SEVERITY_GUIDANCE + self._context_review_guidance(), self.verified_claims_prompt(), self.allowed_command_prompt(),
            'A command the instructions above ask for that is not in this list is unavailable here; that is not a '
            'failure and not a reason to HOLD. Analyse those concerns with '
            + ('your file reading and search tools' if self._role_vendor('reviewer') == 'gemini' else 'Read/Grep/Glob') + ' instead.',
            'Do not add cd, pipes, semicolons, &&, redirection, echo wrappers, or other text to a Bash call.',
            'Do not report exit codes; the coordinator reads tool results directly.'])

    def invocation_limit(self) -> int:
        return self.args.max_invocations + sum(self.state.get('automatic_invocation_allowances', {}).values())

    def _automatic_allowance(self, transition: str, amount: int) -> None:
        self.state.setdefault('automatic_invocation_allowances', {}).setdefault(transition, amount)

    def _automatic_initial_exec(self) -> bool:
        life = self.state.get('lifecycle') or {}
        return bool(self.state['config'].get('auto_split_rounds') and not self.state.get('review_only')
                    and not self.state['config'].get('review_report') and not self.state.get('initial_exec_converged')
                    and not self.state.get('rejections') and not life.get('exec_convergence') and not life.get('writer_replay'))

    def _exec_round_extra(self) -> int:
        """Rounds the operator or an opted-in stage granted on top of a cap: resume --add-rounds, a counted rejection, ADVFIX."""
        return (self._round_extensions('EXEC') + self._counted_rejections() +
                ((self.state.get('advisory_fix') or {}).get('state') == 'ran'))   # ADVFIX: its own one round

    def _exec_limits(self) -> tuple[int, str]:
        """WI-GATE1 S4 (research-rc round rules R1-R6, owner-approved 2026-11-19): the EXEC author-round limit and the rule
        that sets it. EXEC rounds count author turns that the reviewer reviews (FINISH, POLISH-Q, DOCS and SECURITY writes,
        writer replays and failed turns do not count, R5).
        R1: before the gate, --max-exec-rounds (default 3).
        R2: after a gate FAIL, one automatic fix round and at most one more (the round of the FAIL plus 2).
        R3: a hard cap of exactly 5 rounds in total, whatever --max-exec-rounds says; only an operator grant goes past it.
        Every operator grant (--add-rounds, a rejection, ADVFIX) lands on top of each."""
        extra = self._exec_round_extra()
        if self._automatic_initial_exec():
            return EXEC_HARD_ROUND_CAP + extra, 'R3'
        if fail := self.state.get('gate_fail_round'):
            limit, rule = fail['round'] + POST_GATE_FIX_ROUNDS + extra - fail['extra'], 'R2'   # grants after the FAIL only
        else:
            limit, rule = self.args.max_exec_rounds + extra, 'R1'
        hard = EXEC_HARD_ROUND_CAP + extra   # S3 R2 F6: not raised by --max-exec-rounds
        return (hard, 'R3') if hard < limit else (limit, rule)

    def exec_round_limit(self) -> int:
        return self._exec_limits()[0]

    def _exec_limit_reason(self) -> str:
        """The HOLD reason of the EXEC round rule that is exhausted (the printed NOTE names the rule)."""
        rule = self._exec_limits()[1]
        if rule == 'R2' and self.gate_fail_open_items():
            return GATE_SPLIT_REASON
        return HARD_CAP_REASON if rule == 'R3' else 'EXEC round limit reached'

    @staticmethod
    def _blocker_since(row: dict) -> int:
        """The sequence a blocker first appeared at; a test failure replaced by a later host run keeps its first one."""
        return row.get('first_origin_round') or row.get('origin_round') or 0

    def _auto_rounds_added(self) -> int:
        return sum(row['n'] for row in self.state.get('round_extensions', []) if row.get('by') == 'coordinator')

    def _auto_round_due(self) -> bool:
        """The last EXEC author turn made progress and a coordinator round is left: every open blocker appeared after that
        turn and none is an earlier one opened again. Auto split, when on, decides the initial EXEC by itself."""
        if (self.state['phase'] != 'EXEC' or self.state['config'].get('review_report') or self._automatic_initial_exec()
                or self._auto_rounds_added() >= self.state['config'].get('auto_exec_rounds', 0)):
            return False
        turn = next((row for row in reversed(self.state.get('author_rounds', [])) if row['phase'] == 'EXEC'), None)
        return bool(turn) and not any(self._blocker_since(row) < turn['sequence'] or row.get('regressed_finding_id')
                                      for row in self.blocking_open_findings())

    # set for the reviewer verdict being routed when it forbids an added round (ruling, secret, stop rule, repeated class,
    # reviewer HOLD), so a writer rollback or a split route cannot add one either; every author or review turn clears it
    _round_barred = False

    def _exec_limit_stops(self, may_add: bool = True) -> bool:
        """True when the EXEC round limit stops the next author turn. At the limit the coordinator first adds one round of its
        own when it is due; `may_add` is False where another rule already stops the run."""
        if self.state['exec_rounds'] < self.exec_round_limit():
            return False
        if (not may_add or self._round_barred or self.state['exec_rounds'] > self.exec_round_limit()
                or not self._auto_round_due()):
            return True
        number = self._auto_rounds_added() + 1
        self.state.setdefault('round_extensions', []).append({
            'phase': 'EXEC', 'n': 1, 'by': 'coordinator', 'sequence': self.state['sequence'],
            'timestamp': datetime.now().astimezone().isoformat()})
        self._automatic_allowance(f'auto EXEC round {number}', 4 if self.args.shadow == 'on' else 2)
        limit = self.exec_round_limit()
        self.progress('auto-round', added=f"by the coordinator ({number} of {self.state['config']['auto_exec_rounds']})",
                      exec_round_limit=f'EXEC limit {limit}')
        print(f"NOTE: the last author turn closed every earlier blocker; the coordinator adds EXEC round {number} of "
              f"{self.state['config']['auto_exec_rounds']} (limit now {limit})")
        return self.state['exec_rounds'] >= limit

    def _stop_rule_would_fire(self, sequence: int, answer: dict, blocking: list) -> bool:
        """Whether a stop rule would hold on this verdict, without recording anything."""
        had, saved = 'stop_rules' in self.state, copy.deepcopy(self.state.get('stop_rules'))
        try:
            if self._update_stop_rules(sequence, answer, 'REVISE'):
                return True
        finally:
            if had: self.state['stop_rules'] = saved
            else: self.state.pop('stop_rules', None)
        events = self.state.get('block_class_events', [])
        return bool(blocking) and bool(self._structural_match([*events, self._structural_event('reviewer', sequence, blocking)]))

    def at_round_limit_hold(self) -> bool:   # L100: the current HOLD is the one round_limit_hold recorded (writer passes too)
        return self.state.get('status') == 'HOLD' and (self.state.get('round_limit_hold') or {}).get('hold_reason') == self.state.get('hold_reason')

    def round_limit_hold_within_limit(self) -> bool:
        """V317-G2: the held phase's round count is within its limit, so plain resume re-reviews the same tree."""
        if self.state['round_limit_hold'].get('hold_reason', '').startswith(STOP_RULE_REASONS):
            return False   # WI-GATE1 R4: a stop rule asks the owner; only --add-rounds continues
        if self.state['round_limit_hold'].get('phase') == 'PLAN':
            return self.state['plan_rounds'] <= self.plan_round_limit()
        if self.state.get('next') == 'author':   # v3.8.1: a docs review REVISE at the cap waits for an author round
            return self.state['exec_rounds'] < self.exec_round_limit()
        return self.state['exec_rounds'] <= self.exec_round_limit()

    def plan_round_limit(self) -> int:
        return self.args.max_plan_rounds + self._round_extensions('PLAN')

    def _round_extensions(self, phase: str) -> int:   # L100: the operator's resume --add-rounds; the frozen cap stays as saved
        return sum(row['n'] for row in self.state.get('round_extensions', []) if row['phase'] == phase)

    def _add_rounds(self, n: int) -> None:
        """L100 (owner 2026-10-07): resume --add-rounds N at a PLAN or EXEC round-limit HOLD. The extension is recorded in
        the same save that leaves the HOLD, so a retried command finds no HOLD and is refused, never applied twice. A review or
        gate verdict that stopped before the author turn delivers the open findings to that author turn (no new review); a
        HOLD after a FINISH, DOCS, SECURITY or writer change keeps its next step (the review of that change); v3.8.1: a HOLD
        after a docs review REVISE on docs-only writes already waits for the author, so the extension dispatches the author."""
        held = self.state['round_limit_hold']
        self.state.setdefault('round_extensions', []).append({'phase': held['phase'], 'n': n, 'hold_reason': held['hold_reason'],
                                                               'timestamp': datetime.now().astimezone().isoformat()})
        if self.state.get('stop_rules'):   # WI-GATE1 R4: the streaks start again after the operator's extension
            self.state['stop_rules'].update(still_open=[], new_blocking_streak=0)
        withdrawn = {row['id'] for row in self.state['finding_ledger'] if row['status'] == 'withdrawn'}
        if (held['hold_reason'] in REVIEW_LIMIT_REASONS and self.state['next'] in ('reviewer', 'gate') or
                self.state['next'] == 'author' and withdrawn.intersection(held.get('open_ids', ()))):   # not the withdrawn rows
            self._deliver_open_findings_to_author('round-limit-extension', held['phase'])

    def _deliver_open_findings_to_author(self, source: str, phase: str) -> None:
        """A review or gate step that stopped before the author turn: the author runs next with the open findings
        (blocking first) as its delivered review (L100's extension; V319-B resume --to-author)."""
        blocking = self.blocking_open_findings()
        rows = blocking + [row for row in self.open_findings() if row not in blocking]
        writers = (self.state.get('lifecycle') or {}).get('quality_writers') or {}
        rolled_back = phase == 'EXEC' and any(
            (writers.get(writer) or {}).get('state') == 'rolled-back:review'
            for writer in worktree_lifecycle.QUALITY_WRITERS['both'])
        self.state.update(next='author', delivered_review=(self._writer_repair_review(rows, source)
                          if rolled_back else worktree_lifecycle.delivered_findings(source, rows)))

    def _to_author_refusal(self) -> Optional[str]:
        """V319-B: why resume --to-author cannot send the next turn to the EXEC author (None when it can). Plain resume's
        own preconditions still apply after this; every refusal names the command that fits."""
        state, status = self.state, self.state['status']
        prefix = 'resume --to-author needs an EXEC HOLD; '
        if status == 'DONE':
            return (prefix + 'this run is DONE: reject sends the queued note with the rejection to the next EXEC author '
                    '(reject --intent-only --text "<rejection feedback>", then reject --expect <digest> --text "<rejection feedback>")')
        if status in ('ACCEPTED', 'CLOSED', 'REPORTED', 'ABORTED'):
            return prefix + f'this run is {status} and runs no further author turn; start a new run'
        if status != 'HOLD':
            return prefix + f'this run is {status}; run plain resume'
        if state['config'].get('review_report'):
            return prefix + 'a report run has no author'
        stage = state['lifecycle'].get('stage') if worktree_lifecycle.is_worktree(state) else state['phase']
        if state['phase'] != 'EXEC' or stage != 'EXEC':
            return (prefix + f'this run holds in {stage}; plain resume delivers a queued note to its recipient '
                    '(status names it)')
        note = next((row for row in state.get('operator_notes', []) if row['id'] == state.get('pending_operator_note_id')
                     and row.get('status') == 'pending'), None)
        if not note or note.get('target_phase') != 'EXEC':
            return ('resume --to-author needs an undelivered EXEC operator note: run note --text "<what the author should do>" '
                    '(or note --file <path>) first, then resume --to-author')
        if state.get('active') or state.get('uncertain_active'):
            return ('an active or uncertain turn is recorded; settle it with plain resume first (resume --retry-uncertain after '
                    'confirming its process group has stopped)')
        if state.get('rate_limit_wait'):
            return 'a quota retry is pending; plain resume retries that turn first'
        if (state.get('pending_author_result_sequence') is not None or state.get('pending_reviewer_result_sequence') is not None
                or (state['next'] == 'gate' and self._unprocessed_gate_verdict())):
            return 'a recorded role result is still pending; plain resume settles it first'
        if state['next'] not in ('author', 'reviewer', 'gate'):
            return f"the run waits for {state['next']}; plain resume delivers the queued note to its recipient"
        limit, add = self.exec_round_limit(), getattr(self.args, 'add_rounds', None) or 0
        stop_rule = not add and self.at_round_limit_hold() and not self.round_limit_hold_within_limit()   # R4: only --add-rounds continues
        if state['exec_rounds'] >= limit + add or stop_rule:
            return (f"no EXEC round is left for the author ({state['exec_rounds']} of {limit} used"
                    + ('; a stop rule holds this run' if stop_rule else '') + '); '
                    + ('resume --to-author --add-rounds N (1-10) adds rounds for the author turn' if self.at_round_limit_hold() else
                       '--add-rounds needs a round-limit HOLD: plain resume continues the review, or note --scope-change starts '
                       'a successor run, or abort'))
        return None

    def _route_to_author(self) -> None:
        """V319-B: resume --to-author, after plain resume's checks: the EXEC author runs next and the pending note reaches it
        through the normal note delivery (_invoke_once); a review or gate step it skips hands its open findings over as the
        delivered review. The author's tree then goes through the normal EXEC review and the gate."""
        before = self.state['next']
        if before in ('reviewer', 'gate'):
            self._deliver_open_findings_to_author('operator-to-author', 'EXEC')
        note_id = self.state['pending_operator_note_id']
        self.state.setdefault('to_author_routes', []).append({'note_id': note_id, 'from': before,
                                                              'timestamp': datetime.now().astimezone().isoformat()})
        print(f'NOTE: resume --to-author: the EXEC author runs next with {note_id}'
              + (f' (instead of the {before})' if before != 'author' else ''))

    def _reduced_plan_status(self) -> Optional[str]:
        return (self.state.get('reduced_plan') or {}).get('status')

    def _proposed_plan_ids(self) -> set[str]:
        return set(self.state['reduced_plan']['transfer_ids']) if self._reduced_plan_status() == 'reviewer' else set()

    def _hold_reduced_plan(self, reason: str) -> None:
        exit_route = ('abort and start a new run (this run is already a scope-change successor)'
                      if self.state.get('scope_chain_depth', 0) >= 1
                      else 'use note --scope-change to start a successor run, or abort and start a new run')
        self.state['reduced_plan']['status'] = 'held'
        self.state.update(pending_author_result_sequence=None, pending_reviewer_result_sequence=None)
        self.hold(f'Reduced PLAN HOLD: {reason}. To change scope, {exit_route}. '
                  'Plain resume and ordinary notes leave the review closed')

    def _record_reduced_plan(self, answer: dict, sequence: int) -> None:
        proposal = self.state['reduced_plan']
        proposal.update(author_sequence=sequence, answer=copy.deepcopy(answer))
        if answer['status'] == 'HOLD':
            return self._hold_reduced_plan(answer['body'] + ' (' + ', '.join(proposal['blocker_ids']) + ')')
        workitem, plan, scope = (str(answer.get(key) or '').strip()
                                 for key in ('retained_workitem', 'body', 'deferred_scope'))
        ids = answer.get('transfer_ids')
        allowed = {row['id'] for row in self.open_findings() if row['phase'] == 'PLAN'
                   and row['source'] == 'persistent-reviewer' and not row.get('owner_role')}
        # WI-V3183 B: transfer_ids may be empty when the retained draft corrects every blocker (compass a288b6cd, 3c466545)
        if 'transfer_ids' not in answer:   # Sol R2: an explicit [] is required; an omitted field is not a correction claim
            issue = 'transfer_ids is missing'
        elif not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
            issue = 'transfer_ids is not a list of strings'
        elif len(set(ids)) != len(ids):
            issue = 'transfer_ids repeats an ID'
        elif unknown := sorted(set(ids) - allowed):
            issue = 'transfer_ids names IDs that are not open transferable PLAN findings: ' + ', '.join(unknown)
        elif not scope:
            issue = 'deferred_scope is empty'
        elif not plan:
            issue = 'the reduced plan body is empty'
        elif not re.search(r'^## Acceptance criteria[ \t]*\n\s*[^#\s]', workitem, re.M):
            issue = 'retained_workitem has no non-empty "## Acceptance criteria" section'
        else:
            issue = ''
        if issue:
            return self._hold_reduced_plan('invalid reduced plan: ' + issue)
        if issue := scenario_matrix.validation_error(scenario_matrix.section(plan)):
            return self._hold_reduced_plan('invalid retained scenario matrix: ' + issue)
        proposal.update(status='reviewer', workitem=workitem, plan=plan,
                        scope=' '.join(scope.split()), transfer_ids=ids)
        self.state.update(next='reviewer', delivered_review='', pending_author_result_sequence=None)
        self.save()

    def _reduced_review_failure(self) -> Optional[str]:
        last = (self.state['turns'] or [{}])[-1]
        if (last.get('role') == 'reviewer' and last.get('phase') == 'PLAN' and last.get('invocation_budget_counted')
                and last['sequence'] > self.state['reduced_plan']['author_sequence']):
            if last.get('unusable_reply'):
                return last['error']
            if isinstance(answer := last.get('answer'), dict):
                return last.get('verified_claims_error') or verified_claims_error(answer)
        return None

    def _materialize_reduced_plan(self) -> None:
        proposal = self.state['reduced_plan']
        atomic_text(self.context / 'workitem.md', proposal['workitem'] + '\n')
        atomic_text(self.context / 'plan.md', proposal['plan'] + '\n')

    def _plan_auto_transition(self, sequence: int, rows: list[dict], revising: bool) -> bool:
        if not self.state['config'].get('auto_split_rounds'):
            return False
        blockers = [row for row in rows if row['phase'] == 'PLAN']
        transferable = [row for row in blockers if row['source'] == 'persistent-reviewer' and not row.get('owner_role')]
        streak = self.state.setdefault('plan_blocker_streak', {'sequence': 0, 'count': 0})
        if sequence > streak['sequence']:
            count = streak['count'] + 1 if any(row['origin_round'] == sequence for row in blockers) else 0
            streak.update(sequence=sequence, count=count)
        rounds, limit = self.state['plan_rounds'], self.plan_round_limit()
        if not revising or rounds < limit or not transferable:
            return False
        if streak['count'] >= 2 or rounds >= limit + 2:
            self.state['reduced_plan'] = {
                'status': 'author', 'trigger': 'new-blocker streak' if streak['count'] >= 2 else 'round cap',
                'cut_sequence': sequence, 'blocker_ids': [row['id'] for row in blockers]}
            self._automatic_allowance('reduced PLAN', 2)
        else:
            self._automatic_allowance(f'PLAN round {rounds + 1}', 2)
        return True

    def _exec_split_rows(self) -> list[dict]:
        # Inspect owned lifecycle blockers too, including those excluded from ordinary EXEC convergence.
        blockers = [row for row in self.open_findings() if blocks_by_severity(row) and not row.get('out_of_delta')]
        if any(row['phase'] != 'EXEC' or row.get('owner_role') or row['source'] not in
               ('persistent-reviewer', 'fresh-shadow', 'adversarial-gate') for row in blockers):
            return []
        return blockers

    def _allow_next_exec_round(self) -> None:
        rounds = self.state['exec_rounds']
        if self._automatic_initial_exec() and EXEC_HARD_ROUND_CAP - 2 <= rounds < EXEC_HARD_ROUND_CAP:
            # Author and persistent review, plus a shadow and same-tree confirmation when enabled.
            self._automatic_allowance(f'EXEC round {rounds + 1}', 4 if self.args.shadow == 'on' else 2)

    def _allow_initial_gate(self) -> None:
        if self._automatic_initial_exec() and EXEC_HARD_ROUND_CAP - 2 < self.state['exec_rounds'] <= EXEC_HARD_ROUND_CAP:
            self._automatic_allowance('EXEC gate', 1)

    def _exec_split_test_failed(self, tree: str, *answers: dict) -> bool:
        """A role's latest sandbox run of the configured test failed, and no current passing operator record for this
        exact tree settles it (WI-V3183, token-meter 3b44c551). An operator waiver of this tree settles it too."""
        if self._test_waiver(tree):
            return False
        record = self._operator_test_record(tree)
        for answer in answers:
            row = self._latest_completed_test_failure(answer.get('observed_commands', []))
            turn = next((turn for turn in reversed(self.state.get('turns', [])) if turn.get('answer') is answer), None)
            if row and (not record or self._record_superseded(record, row, turn)):   # WI-KIF R3
                return True
        return False

    def _exec_split_lacks_shadow_proof(self, shadow: Optional[dict], tree: str) -> bool:
        answer = shadow['answer'] if shadow else {}
        return bool(self._exec_split_test_failed(tree, answer)
                    or (self.args.shadow == 'on' and (not answer.get('self_run_evidence')
                        or answer.get('reviewed_snapshot') != tree)))

    def _advisory_review(self, answer: dict, reviewer_findings_advisory: bool) -> bool:
        only_prior_open = not answer['full_review'] and any(
            row.get('disposition') in ('still_open', 'non_blocking') for row in answer['prior_findings'])
        return answer['status'] == 'REVISE' and (
            (reviewer_findings_advisory and self.findings_are_advisory(answer['full_review'])) or only_prior_open)

    def _has_earlier_exec_shadow(self, sequence: int) -> bool:
        return any(comparison.get('shadow') is not None and comparison['review_sequence'] < sequence
                   for comparison in self.state['exec_comparisons'])

    def _shadow_decision(self, result: dict, tree: str, limit: int, advisory: bool, ruling: bool) -> str:
        decisions = self.state.setdefault('shadow_decisions', {})
        sequence = str(result['sequence'])
        if (decision := decisions.get(sequence)) and decision['tree'] == tree:
            return decision['reason']
        rounds = self.state['exec_rounds']
        answer = result['answer']
        if self.state['config'].get('review_report'):
            reason = 'report'
        elif rounds == 1 and not self._has_earlier_exec_shadow(result['sequence']):
            reason = 'first-round'
        elif rounds >= limit:
            reason = 'round-cap'
        elif (not ruling and not self.blocking_open_findings() and answer['self_run_evidence']
              and self._test_proof(tree, result=result) and (answer['status'] == 'APPROVE' or advisory)):
            reason = 'final-candidate'
        else:
            reason = 'middle-round'
        decisions[sequence] = {'reason': reason, 'tree': tree}
        self.save()
        return reason

    def _classify_shadow(self, findings: list[dict], reviewer_sequence: int, reason: str, post_gate: bool) -> None:
        late = self._uses_converge() and reason != 'report' and self._has_earlier_exec_shadow(reviewer_sequence)
        for row in findings:
            if not blocks_by_severity(row):
                continue
            if not self._uses_converge():
                if post_gate:
                    row['needs_confirmation'] = True
            elif late and row.get('category') != 'security':
                if str(row.get('reachability') or '').strip().lower().startswith('regression:'):
                    row['needs_confirmation'] = True
                else:
                    row['advisory_reason'] = LATE_SHADOW_ADVISORY

    def _stage_exec_split(self, result: dict, answer: dict, rows: list[dict]) -> None:
        self.state['pending_reviewer_result_sequence'] = None
        if self.args.adversarial_gate == 'on' and not self.state['gate_ran']:
            self.state.update(next='gate', pending_exec_split={'review_sequence': result['sequence'],
                                                              'tree': answer['reviewed_snapshot']})
            self._allow_initial_gate()
            self.save()
        else:
            self._finish_exec_split(result['sequence'], rows)

    def _finish_exec_split(self, sequence: int, rows: list[dict], gate_sequence: Optional[int] = None) -> None:
        descriptions = [CLASS_LABEL_RE.sub('', row['summary']).removeprefix('[gate FAIL] ')
                        for row in review_report.risk_first(rows)]
        scope = ' | '.join(dict.fromkeys(' '.join(LEDGER_ID_RE.sub('', text).split()) for text in descriptions))
        self._record_round_split('EXEC', 'round cap', sequence, rows, scope,
                                 gate_sequence=gate_sequence or (self._gate_verdict_turn() or {}).get('sequence'))
        if fail := self.state.get('gate_fail_round'):
            if fail.get('closed_at') is None:
                fail['closed_at'] = gate_sequence or sequence
        verdict = next(row for row in self.state['review_verdicts'] if row['sequence'] == sequence)
        verdict.update(effective_verdict='APPROVE', round_split=True)
        self.set_effective_verdict('APPROVE')
        self.state.pop('pending_exec_split', None)
        self.start_polish_or_done()
        self._render_round_splits()

    def reviewer_turn(self) -> None:
        self._round_barred = False
        phase = self.state['phase']
        reduced = phase == 'PLAN' and self._reduced_plan_status() == 'reviewer'
        if reduced:
            self._materialize_reduced_plan()
        statuses = ('REVISE', 'APPROVE', 'HOLD')
        if phase == 'EXEC' and not self.state['config'].get('review_report'):
            statuses += ('REVISE_NEEDS_OPERATOR',)
        schema = review_schema(statuses=statuses, confirm_shadow=phase == 'EXEC' and any(
            row.get('needs_confirmation') for row in self._reviewer_open_findings()), scoped=bool(self._usage_context()))
        retry = self.state.get('reviewer_retry') or {}
        if retry and any(turn.get('role') == 'author' and turn['sequence'] > retry['rejected_sequence']
                         for turn in self.state['turns']):
            self.state.pop('reviewer_retry')
            retry = {}
        if retry.get('phase') != phase:
            retry = {}
        empty_evidence_reason = 'EXEC APPROVE rejected: empty self_run_evidence'
        result = self._recorded_reviewer_result(phase)
        if self._uses_converge() and phase == 'EXEC':
            tree = git_snapshot(self.workspace)[0]
            if result and result['snapshot'] != tree:
                self._discard_reviewer_result(result, 'stale pending EXEC review')
                if result['answer']['status'] == 'APPROVE':
                    self._record_exec_comparison(result['sequence'], 'STALE', 'APPROVE', result['answer']['full_review'])
                    return self._rereview_stale_exec_approval(tree, 'stale EXEC approval')
                self.state['pending_reviewer_result_sequence'] = None
                self.save()
                result = None
            if (parent := self.state.get('confirm_shadow_rows')) and (
                    self.state.get('shadow_decisions', {}).get(str(parent), {}).get('tree') != tree):
                for row in self.open_findings():
                    if row.pop('needs_confirmation', None):
                        row['advisory_reason'] = LATE_SHADOW_ADVISORY
                self.state.pop('confirm_shadow_rows')
                self.write_ledger()
                self.save()
        if reduced and result is None and (failure := self._reduced_review_failure()):
            return self._hold_reduced_plan(failure)
        for attempt in range(int(bool(retry)), 1 if reduced else 2):
            if result is None:
                if issue := self._review_only_start_issue():   # D-LG1: first review sees the frozen change
                    return self.hold(issue)
                self.materialize_review_context()
                snapshot, _ = git_snapshot(self.workspace)
                prompt = self._review_prompt('reviewer', snapshot) + retry.get('correction', '')
                try:
                    options = {'evidence_retry': False} if reduced else {}
                    result = self.invoke('reviewer', phase, prompt, schema, **options)
                except RuntimeError:
                    if reduced and (failure := self._reduced_review_failure()):
                        return self._hold_reduced_plan(failure)
                    raise
                if reduced and result.get('evidence_error'):
                    return self._hold_reduced_plan(result['evidence_error'])
            self.state['pending_reviewer_result_sequence'] = result['sequence']
            self.save()
            result['answer'] = copy.deepcopy(result['answer'])
            answer = result['answer']
            self._ignore_operator_dispositions(result)
            self._refuse_gate_item_withdrawals(answer)
            empty_approval = (phase == 'EXEC' and answer['status'] == 'APPROVE' and not answer['self_run_evidence']
                              and not (self.args.test_command is None and self.state['config'].get('review_report')))
            retry_empty = empty_approval and not attempt
            ignored_rows = []
            try:
                missing = self.apply_dispositions(answer['prior_findings'], result['sequence'],
                                                  result.get('open_finding_ids'), 'persistent-reviewer',
                                                  validate_only=retry_empty, ignored_rows=ignored_rows)
            except InvalidDispositionIDs as exc:
                reason = 'invalid finding dispositions'
                feedback = 'contained ' + str(exc)
                hold_reason = 'reviewer invalid finding dispositions after retry: ' + str(exc)
            except RuntimeError as exc:
                self._discard_reviewer_result(result, 'invalid finding dispositions')
                self.state['pending_reviewer_result_sequence'] = None
                self.state.pop('reviewer_retry', None)
                suffix = ' after retry' if attempt else ''
                if reduced:
                    return self._hold_reduced_plan(str(exc))
                self.hold(f'reviewer invalid finding dispositions{suffix}: ' + str(exc))
                return
            else:
                if missing:
                    reason = 'missing finding dispositions'
                    feedback = 'omitted dispositions for: ' + ', '.join(missing)
                    hold_reason = 'reviewer omitted open finding dispositions after retry: ' + ', '.join(missing)
                elif retry_empty:
                    reason = empty_evidence_reason
                    feedback = 'was rejected with this guard reason: ' + reason
                else:
                    self._audit_ignored_dispositions(result['sequence'], ignored_rows, 'closed-unrequested')
                    # Keep the spent attempt replayable while a second empty approval goes through normal routing.
                    if not empty_approval:
                        self.state.pop('reviewer_retry', None)
                    break
            self._discard_reviewer_result(result, reason)
            self.state['pending_reviewer_result_sequence'] = None
            if reduced:
                return self._hold_reduced_plan(feedback)
            if attempt:
                self.state.pop('reviewer_retry', None)
                self.hold(hold_reason)
                return
            if retry_empty and reason != empty_evidence_reason:
                feedback += ' and had empty self_run_evidence'
            correction = '\nYour previous response ' + feedback + '. This is the one allowed protocol retry'
            if reason == empty_evidence_reason:
                correction += '.'
            else:
                correction += '; return exactly the requested dispositions.'
            if retry_empty:
                correction += ' If you approve, list the checks you actually ran in self_run_evidence.'
                if self.args.test_command and self._host_mode() != 'only':
                    correction += ' Rerun the configured test command and report it in self_run_evidence.'
            retry = {'phase': phase, 'rejected_sequence': result['sequence'], 'correction': correction}
            self.state['reviewer_retry'] = retry
            self.save()
            result = None
        reviewer_raw_verdict = answer['status']
        ruling = answer['status'] == 'REVISE_NEEDS_OPERATOR'
        if ruling:
            answer['status'] = 'REVISE'
        post_gate = self._post_gate_review(phase, result['sequence'])
        if post_gate:   # R2 / owner 2026-11-20: after the gate only the gate items and regressions of the fix block
            self._mark_post_gate_findings(answer['full_review'], regression_marker=True)
        reviewer_findings_advisory = self.findings_are_advisory(answer['full_review'])
        if phase == 'PLAN':
            answer['full_review'], out_of_phase = self.normalize_plan_findings(answer['full_review'])
            if (answer['status'] == 'REVISE' and answer['full_review'] and
                    out_of_phase == len(answer['full_review'])):
                answer['status'] = 'APPROVE'
        persistent_verdict = reviewer_raw_verdict
        answer['full_review'] = self.record_findings('persistent-reviewer', phase,
                                                     result['sequence'], answer['full_review'])
        persistent_findings = list(answer['full_review'])
        self.render(result, 'supervisor', phase)
        shadow = None
        writer_replay = (self.state.get('lifecycle') or {}).get('writer_replay')   # D09 §2: the replay epoch, if any
        replaying = bool(writer_replay) and writer_replay['epoch'] == (self.state.get('lifecycle') or {}).get('epoch')
        secrets = self._secret_scan_findings(phase, result['sequence']) if phase == 'EXEC' else []   # V312-S: every route
        host_mode = self._host_mode()
        host_failed = []
        if (phase == 'EXEC' and host_mode != 'off' and not secrets and not ruling and answer['self_run_evidence']
                and (answer['status'] == 'APPROVE' or self._advisory_review(answer, reviewer_findings_advisory))):
            host_failed = self._host_evidence(answer.get('reviewed_snapshot'), result)[1]   # H1: the reviewer would approve
        failures = host_failed or (self._test_failure_findings(result)
                                   if phase == 'EXEC' and not self.state['config'].get('review_report') else [])
        if failures:
            answer['full_review'].extend(failures)
            answer['status'] = 'REVISE'
        if secrets:
            answer['full_review'].extend(secrets)
            if answer['status'] == 'APPROVE':
                answer['status'] = 'REVISE'
        converge = self._uses_converge()
        limit = self.plan_round_limit() if phase == 'PLAN' else self.exec_round_limit()
        confirm_after = (self.state.get('confirm_shadow_rows') if converge else
                         self.state.pop('confirm_shadow_rows', None)) if phase == 'EXEC' else None
        confirming = confirm_after is not None and result['sequence'] > confirm_after
        if converge and confirming:
            self.state.setdefault('shadow_confirmations', {})[str(result['sequence'])] = confirm_after
        shadow_reason = ''
        if (not failures and phase == 'EXEC' and self.args.shadow == 'on'   # R1 F8: a replay honors --shadow off
                and not confirming   # S3 R2 F2: a confirmation review of the same tree runs no new shadow
                and not self._security_fix_active()):   # WI-POSTGATE E: the narrow SECURITY loop runs no shadow
            shadow_snapshot, _ = git_snapshot(self.workspace)
            if converge and result['snapshot'] != shadow_snapshot:
                return self._rereview_stale_exec_approval(shadow_snapshot, 'stale EXEC review before shadow')
            last_limit = limit
            if (converge and reviewer_raw_verdict == 'REVISE' and not ruling and not secrets
                    and self.state['exec_rounds'] == limit and self._auto_round_due()
                    and (open_blockers := self.blocking_open_findings())
                    and not self._stop_rule_would_fire(result['sequence'], answer,
                                                       [row for row in answer['full_review'] if blocks_by_severity(row)])):
                last_limit = limit + 1   # an added round follows this review, so it is not the last one
            shadow_reason = self._shadow_decision(
                result, shadow_snapshot, last_limit, self._advisory_review(answer, reviewer_findings_advisory), ruling
            ) if converge else 'legacy'
        if shadow_reason and shadow_reason != 'middle-round':
            self.materialize_review_context()
            shadow = self._recorded_shadow_result(phase, result['sequence'])
            if shadow is None:
                shadow = self.invoke('shadow', phase, self._shadow_prompt_parts(shadow_snapshot),
                                     fresh_review_schema(scoped=bool(self._usage_context())), fresh=True)
            shadow['answer'] = copy.deepcopy(shadow['answer'])
            shadow_raw_verdict = shadow['answer']['status']
            if converge and shadow.get('snapshot') != shadow_snapshot:
                return self._rereview_stale_exec_approval(git_snapshot(self.workspace)[0], 'stale EXEC shadow')
            self._classify_shadow(shadow['answer']['full_review'], result['sequence'], shadow_reason, post_gate)
            shadow_rows = self.record_findings('fresh-shadow', phase, shadow['sequence'],
                                               shadow['answer']['full_review'])
            for row in shadow_rows:
                row['source'] = 'fresh-shadow'
            shadow['answer']['full_review'] = shadow_rows
            shadow_blocking = [row for row in shadow_rows if blocks_by_severity(row)]   # WI-GATE1 S3
            if shadow_blocking:
                answer['full_review'].extend(shadow_blocking)
                if answer['status'] == 'APPROVE':
                    answer['status'] = 'REVISE'
            self.render(shadow, 'shadow', phase)
            if (host_mode != 'off' and not ruling
                    and (answer['status'] == 'APPROVE' or self._advisory_review(answer, reviewer_findings_advisory))):
                row = self._latest_completed_test_failure(shadow['answer'].get('observed_commands', []))
                if rows := self._host_evidence(shadow_snapshot, shadow, need_record=bool(row))[1]:
                    answer['full_review'].extend(rows)
                    answer['status'] = 'REVISE'
                    failures = host_failed = rows
            if converge:
                shadow_answer = shadow['answer']
                shadow_proof = (self._report_test_passed(shadow_answer) if self.state['config'].get('review_report') else
                                self._test_proof(shadow_snapshot, result=shadow))
                if (self._latest_completed_test_failure(shadow_answer.get('observed_commands', []))
                        and not shadow_proof
                        and not (host_mode != 'off' and self.blocking_open_findings())):   # H5: the findings go to the author
                    self.state['pending_reviewer_result_sequence'] = None
                    return self.hold(TEST_EVIDENCE_HOLD)
                if (shadow_answer['status'] == 'HOLD' and shadow_rows and not shadow_blocking
                        and not any(row.get('needs_confirmation') for row in shadow_rows)
                        and shadow_answer['self_run_evidence'] and shadow_proof):
                    shadow_answer['status'] = 'REVISE'
            if self.state['config'].get('review_report') and shadow['answer']['status'] == 'HOLD':
                self.state.pop('reviewer_retry', None)
                self.state['pending_reviewer_result_sequence'] = None
                self.hold(hold_explanation('shadow HOLD', shadow_rows, shadow['answer'].get('self_run_evidence')))
                return
        if (phase == 'EXEC' and failures and not host_failed and reviewer_raw_verdict == 'APP' 'ROVE' and not secrets and not [
                row for row in self.blocking_open_findings() if row['source'] != 'test-failure']):
            # R5: the reviewer approved and only the configured test failed in its sandbox: no fix round is used; the
            # operator runs the test on the host and attaches the record (or fixes a real failure), then resume re-reviews
            self.record_review_verdict(result['sequence'], phase, reviewer_raw_verdict, 'REVISE')
            self.state.pop('reviewer_retry', None)
            self.state.update(pending_reviewer_result_sequence=None, next='reviewer')
            self.hold(TEST_EVIDENCE_HOLD)
            return
        # V316 (owner 2026-10-13): a REVISE without any finding that only reports earlier rows still_open takes the same exit;
        # WI-GATE1 S3 (owner 2026-11-19): a REVISE whose open rows are all below the blocking threshold is an approval with
        # advisory rows (no fix round; the V317 advisory repair round is gone); the rows go to the BACKLOG at DONE
        prior_open = [row for row in answer['prior_findings'] if row.get('disposition') in ('still_open', 'non_blocking')]
        only_prior_open = not answer['full_review'] and bool(prior_open)
        advisory_only = (self._advisory_review(answer, reviewer_findings_advisory)
                         and (phase != 'EXEC' or   # an EXEC approval still needs this tree and a passing test it observed
                              answer.get('reviewed_snapshot') == git_snapshot(self.workspace)[0]))
        matrix_findings = (self._plan_matrix_findings(result['sequence'], answer['status'] == 'APPROVE' or advisory_only)
                           if phase == 'PLAN' and answer['status'] != 'HOLD' else [])
        answer['full_review'].extend(matrix_findings)
        report_mode = self.state['config'].get('review_report')
        proof = self._test_proof(answer.get('reviewed_snapshot'), result=result) if phase == 'EXEC' else {}
        passing = (self.configured_test_succeeded(answer) and not self.configured_test_failed(answer)
                   if report_mode else bool(proof))
        tested = phase == 'PLAN' or (passing and bool(answer.get('self_run_evidence')))
        deferred = self._proposed_plan_ids() if reduced else set()
        blocking = [row for row in self.blocking_open_findings() if row['id'] not in deferred]
        advisory_exit = advisory_only and tested and not blocking
        if (phase == 'EXEC' and advisory_only and not tested and not self.blocking_open_findings()
                and not replaying and not self.state['config'].get('review_report')):
            # R5: the test evidence is the only obstacle; the operator can rerun the command or address a real failure.
            self.record_review_verdict(result['sequence'], phase, reviewer_raw_verdict, 'REVISE')
            self.state.pop('reviewer_retry', None)
            self.state.update(pending_reviewer_result_sequence=None, next='reviewer')
            reason = TEST_EVIDENCE_HOLD
            if failure := self._latest_completed_test_failure(answer.get('observed_commands', [])):
                reason += (f". The configured test command failed (exit status {failure['exit_code']})"
                           + known_failures.undeclared_text(failure.get('output'), self.known_failures) + '.')
                output = ' '.join(str(failure.get('output') or '')[-2000:].split())
                if output:
                    reason += f' Test output — {output}'
            self.hold(reason)
            return
        if (phase == 'EXEC' and host_mode != 'off' and answer['status'] == 'APPROVE' and answer['self_run_evidence']
                and not proof and not blocking and not report_mode):   # no approval without evidence, whatever skipped the run
            self.record_review_verdict(result['sequence'], phase, reviewer_raw_verdict, 'REVISE')
            self.state.pop('reviewer_retry', None)
            self.state.update(pending_reviewer_result_sequence=None, next='reviewer')
            self.hold(TEST_EVIDENCE_HOLD)
            return
        if advisory_exit:
            if phase == 'EXEC':
                turn = next((row for row in self.state['turns'] if row['sequence'] == result['sequence']), None)
                if turn is not None:
                    self._save_test_evidence(turn, proof)
            self.mark_advisory_findings(answer['full_review'] + prior_open)
            answer['status'] = 'APPROVE'
        new_rows = list(answer['full_review'])   # this verdict's own findings (incl. shadow blockers), before RF-5 merges older ones
        if converge and confirming:
            # The author has not received the blockers from the round that requested confirmation.
            delivered_ids = {row.get('id') for row in answer['full_review']}
            for row in blocking:
                confirmed = row.get('confirmed_regression') == result['sequence']
                if row['id'] not in delivered_ids and (confirmed or (row.get('origin_round') or 0) >= confirm_after):
                    answer['full_review'].append(row)
                    if confirmed:
                        new_rows.append(row)
        refusal = None
        if answer['status'] == 'APPROVE' and blocking:
            # RF-5: an APPROVE that leaves blocking findings open is a REVISE routed to the author (round limit and its HOLD apply), never DONE
            refusal = ('PLAN APPROVE rejected: ' + matrix_findings[0]['summary'] if matrix_findings else
                       'APPROVE rejected with open blocking findings: ' + ', '.join(finding['id'] for finding in blocking))
            answer['status'] = 'REVISE'
            answer['full_review'] = list(answer['full_review']) + [row for row in blocking if row['id'] not in {item.get('id') for item in answer['full_review']}]
            self.state.setdefault('approve_refusals', []).append({'sequence': result['sequence'], 'phase': phase, 'reason': refusal})
            for receipt in self.state.get('turns', []):
                if receipt.get('sequence') == result['sequence']: receipt['approve_refusal'] = refusal
        effective_verdict = 'APP' 'ROVE_WITH_ADVISORY' if advisory_exit else answer['status']
        self.record_review_verdict(result['sequence'], phase, reviewer_raw_verdict, effective_verdict, rf5=bool(refusal))
        new_blocking = [row for row in new_rows if blocks_by_severity(row)]   # WI-GATE1 S3
        auto_exec = phase == 'EXEC' and self._automatic_initial_exec()
        same_tree_confirmation = (converge and shadow is not None and not ruling and not (secrets or failures)
                                  and answer['status'] in ('APPROVE', 'REVISE')
                                  and not self.state['config'].get('review_report')
                                  and any(row.get('needs_confirmation') for row in shadow_rows))
        awaiting_confirmation = (same_tree_confirmation or phase == 'EXEC' and (answer['status'] == 'APPROVE' or
                                 (auto_exec and self.state['exec_rounds'] >= limit and not ruling and not secrets
                                  and not failures and answer['status'] == 'REV' 'ISE'))
                                 and any(row.get('needs_confirmation') for row in self.open_findings()))
        stop_rule = (self._update_stop_rules(result['sequence'], answer, effective_verdict)
                     if phase == 'EXEC' and not awaiting_confirmation and not self.state['config'].get('review_report') else None)
        structural = (self._structural_block_hold('reviewer', result['sequence'], new_blocking)   # FIELD-5: only NEW blockers form a BLOCK
                      if phase == 'EXEC' and answer['status'] == 'REVISE' and new_blocking else None)
        self._round_barred = bool(ruling or secrets or stop_rule or structural or answer['status'] == 'HOLD')
        if phase == 'EXEC':
            comparison = self._record_exec_comparison(result['sequence'], effective_verdict,
                                                      persistent_verdict, persistent_findings)
            if shadow:
                comparison['shadow'] = {'verdict': shadow_raw_verdict,
                                        'findings': self.comparison_findings(shadow['answer'])}
            elif converge and confirming:
                parent = next((row for row in self.state['exec_comparisons']
                               if row.get('review_sequence') == confirm_after), {})
                if 'shadow' in parent:
                    comparison['shadow'] = parent['shadow']
        if not reduced:
            self.capture_review_baseline(result['sequence'], phase)
        if converge and confirming:
            self.state.pop('confirm_shadow_rows', None)
        self.state.pop('reviewer_retry', None)
        if reduced and answer['status'] != 'APP' 'ROVE':
            reason = (hold_explanation('reviewer HOLD', persistent_findings, answer.get('self_run_evidence'))
                      if answer['status'] == 'HOLD' else
                      ('; '.join(f"{row['id']} {row['summary']}" for row in blocking) or 'reviewer requested changes'))
            return self._hold_reduced_plan(reason)
        if auto_exec and self.state['exec_rounds'] >= limit and shadow and shadow['answer']['status'] == 'HOLD':
            self.state['pending_reviewer_result_sequence'] = None
            left = max(self.invocation_limit() - self.state.get('q_reserved', 0) - self.state['invocations_used'], 0)
            raise_hint = (f'; the resume reviews again with the reviewer and shadow (2 invocations, {left} left): '
                          f'resume --max-invocations {self.args.max_invocations + 2 - left}' if left < 2 else '')
            return self.hold(hold_explanation('shadow HOLD', shadow['answer']['full_review'],
                                              shadow['answer'].get('self_run_evidence')) + raise_hint)
        auto_plan = (phase == 'PLAN' and not reduced
                     and self._plan_auto_transition(result['sequence'], blocking, answer['status'] == 'REVISE'))
        if answer['status'] == 'HOLD':
            if phase == 'EXEC' and self._writer_review_rollback('reviewer', result['sequence']):   # D09 §2: not APPROVE
                return
            self.state['pending_reviewer_result_sequence'] = None
            self.hold(hold_explanation('reviewer HOLD', persistent_findings, answer.get('self_run_evidence')))
            return
        if phase == 'EXEC' and answer['status'] == 'APPROVE' and not answer['self_run_evidence'] and not (
                self.args.test_command is None and self.state['config'].get('review_report')):   # LG2-b2: a static approval
            if empty_approval:
                self._mark_reviewer_result(result, 'approval_blocked_reason', empty_evidence_reason)
            self.state['pending_reviewer_result_sequence'] = None
            self.hold(empty_evidence_reason)
            return
        if phase == 'EXEC' and self.state['config'].get('review_report'):
            self.state['pending_reviewer_result_sequence'] = None
            self.state.setdefault('report_progress', {})['exec_review'] = True   # LG2-a3: a verdict that reached the gate route
            self.state['next'] = 'gate'
            self.save()
            return
        if same_tree_confirmation:
            self.state.update(delivered_review='', next='reviewer', confirm_shadow_rows=result['sequence'],
                              pending_reviewer_result_sequence=None)
            self.save()
            return
        if answer['status'] == 'REVISE':
            if phase == 'EXEC' and self._writer_review_rollback('reviewer', result['sequence']):   # D09 §2: no fix round
                return
            rounds = self.state[f'{phase.lower()}_rounds']
            if (phase == 'EXEC' and rounds >= limit and not (secrets or ruling or stop_rule or structural)
                    and not self._exec_limit_stops()):
                limit = self.exec_round_limit()   # the coordinator added a round
            split_rows = self._exec_split_rows() if auto_exec and not ruling and not structural else []
            if split_rows:
                stop_rule = None
                if rounds >= limit and not (secrets or failures):
                    tree = git_snapshot(self.workspace)[0]
                    if answer['reviewed_snapshot'] != tree or result.get('snapshot') != tree:
                        self.state.update(pending_reviewer_result_sequence=None, next='reviewer')
                        return self.hold('stale EXEC review at automatic split')
                    split_shadow = self._recorded_shadow_result(phase, confirm_after) if confirming else shadow
                    if host_mode != 'off' and answer['self_run_evidence']:   # the split approves this tree
                        rows = self._host_evidence(tree, result, check_blocking=False, need_record=self._exec_split_test_failed(
                            tree, answer, split_shadow['answer'] if split_shadow else {}))[1]
                        if rows:
                            return self._route_host_failure(rows, result['sequence'])
                        tested = bool(self._test_proof(tree, result=result))
                    if (not tested or self._exec_split_test_failed(tree, answer)
                            or self._exec_split_lacks_shadow_proof(split_shadow, tree)):
                        self.state.update(pending_reviewer_result_sequence=None, next='reviewer')
                        return self.hold(TEST_EVIDENCE_HOLD)
                    if awaiting_confirmation:
                        self.state.update(delivered_review='', next='reviewer', confirm_shadow_rows=result['sequence'],
                                          pending_reviewer_result_sequence=None)
                        self.save()
                        return
                    if not any(row.get('needs_confirmation') for row in split_rows):
                        self._stage_exec_split(result, answer, split_rows)
                        return
                elif rounds < limit:
                    self._allow_next_exec_round()
            if rounds >= limit and not auto_plan and (secrets or not stop_rule):   # a stop rule (R4) names the cause better than the cap
                self.state['pending_reviewer_result_sequence'] = None
                if secrets:
                    self._stop_hold(self._secret_scan_hold_reason(), 'remove the listed secret from the workspace')
                    return
                if ruling:
                    print(self._ruling_question('NOTE: the reviewer also requests an operator ruling', new_blocking[:1]))
                self.round_limit_hold(self._exec_limit_reason() if phase == 'EXEC' else f'{phase} round limit reached')
                return
            self.state['review_findings'] = answer['full_review']
            self.state['delivered_review'] = json.dumps({
                'source': 'persistent-reviewer+fresh-shadow' if any(
                    row.get('source') == 'fresh-shadow' for row in answer['full_review'])
                    else 'persistent-reviewer', 'status': answer['status'],
                'findings': [{**{key: row[key] for key in
                                 ('id', 'severity', 'file', 'summary', 'failure_scenario')},
                              'source': row.get('source', 'persistent-reviewer'),
                              **({'blocking': False} if not blocks_by_severity(row) else {})}   # WI-GATE1 S3: for the BACKLOG
                             for row in answer['full_review']],
                'prior_findings': [{'id': row['id'], 'fixed': row['disposition'] != 'still_open',
                                    'evidence': row['evidence']} for row in answer['prior_findings']],
            }, ensure_ascii=False)
            self.state['next'] = 'author'
            if ruling and (stop_rule or structural):
                print(self._ruling_question('NOTE: the reviewer also requests an operator ruling', new_blocking[:1]))
            if stop_rule:   # R4b / R4c (before the cap: it names the cause); --add-rounds dispatches the author
                self.state['pending_reviewer_result_sequence'] = None
                self.round_limit_hold(stop_rule)
                return
            if structural:   # FIELD-5, after the round-limit HOLD above (it keeps precedence); resume routes to the author
                self.state['pending_reviewer_result_sequence'] = None
                self._structural_hold(structural)
                return
            if ruling:
                self.state['pending_reviewer_result_sequence'] = None
                reason = self._ruling_question('reviewer requests an operator ruling', new_blocking)
                self.hold(reason + '; queue the ruling with note --text or note --file, then resume')
                return
        elif phase == 'PLAN':
            if reduced:
                proposal = self.state['reduced_plan']
                rows = [row for row in self.open_findings() if row['id'] in deferred]
                self._record_round_split('PLAN', proposal['trigger'], result['sequence'], rows, proposal['scope'],
                                         cut_sequence=proposal['cut_sequence'])
                proposal['status'] = 'approved'
                self.state['pending_reviewer_result_sequence'] = None
            advisory = self.nonblocking_open_findings()
            if reduced:
                self.add_run_backlog('persistent-reviewer', 'PLAN', result['sequence'],
                                     [row for row in advisory if row['phase'] == 'PLAN'], publish=False)
            self.state['delivered_review'] = self.advisory_message(advisory) if advisory else ''
            stopped = self._enter_exec_from_plan()
            if reduced:
                if not stopped:
                    self.save()
                self._render_round_splits()
                return
            if stopped:
                return
        elif answer['reviewed_snapshot'] != (live_tree := git_snapshot(self.workspace)[0]):
            self._rereview_stale_exec_approval(live_tree, 'stale EXEC approval')
            return
        elif awaiting_confirmation:
            # S3 R2 F2: the shadow's blockers in the gate repair wait for the persistent reviewer's confirmation, on the same
            # tree and without an author round
            self.state.update(delivered_review='', next='reviewer', confirm_shadow_rows=result['sequence'])
        elif self.args.adversarial_gate == 'on' and not self.state['gate_ran']:   # WI-GATE1: the gate runs once per work item
            advisory = self.nonblocking_open_findings()
            self.state['delivered_review'] = (self.advisory_message(advisory)
                                              if advisory else '')
            self.state['next'] = 'gate'
            self._allow_initial_gate()
        else:
            if post_gate and (fail := self.state.get('gate_fail_round')) and fail.get('closed_at') is None:
                fail['closed_at'] = result['sequence']   # S3 R2 F2: the gate repair review passed (a narrow SECURITY loop
                # review, WI-POSTGATE E, may follow no gate FAIL)
            self._structural_block_hold('reviewer', result['sequence'], [])   # FIELD-5: an approval that ends the review breaks the run
            self.state['pending_reviewer_result_sequence'] = None
            self.start_polish_or_done()
            return
        self.state['pending_reviewer_result_sequence'] = None
        self.save()

    def _recorded_reviewer_result(self, phase: str) -> Optional[dict]:
        """Reuse a durable verdict when a crash preceded reviewer state advancement."""
        turns = self.state.get('turns', [])
        pending = self.state.get('pending_reviewer_result_sequence')
        if pending is None:
            return None
        receipt = next((row for row in turns if row.get('sequence') == pending), None)
        if receipt is None:
            return None
        answer = receipt.get('answer')
        if (receipt.get('role') != 'reviewer' or receipt.get('phase') != phase or
                not isinstance(answer, dict) or receipt.get('error') or receipt.get('discarded') or
                receipt.get('approval_blocked_reason') or receipt.get('verified_claims_error')):
            return None
        effective = answer
        if phase == 'PLAN' and answer.get('status') == 'REVISE':
            findings, out_of_phase = self.normalize_plan_findings(answer.get('full_review', []))
            if findings and out_of_phase == len(findings):
                effective = {**answer, 'status': 'APPROVE'}
        if verified_claims_error(effective):
            return None
        return {'answer': self._assess_review(copy.deepcopy(answer)), 'snapshot': receipt['snapshot_before'],
                'sequence': receipt['sequence'], 'role': 'reviewer',
                'open_finding_ids': receipt.get('open_finding_ids')}

    @staticmethod
    def _is_accepted_shadow_receipt(receipt: dict, scoped: bool) -> bool:
        # A crash can leave a saved answer before invoke records its validation error.
        answer = receipt.get('answer')
        return (isinstance(answer, dict) and not receipt.get('error') and not receipt.get('discarded')
                and not receipt.get('verified_claims_error') and not verified_claims_error(answer)
                and not (scoped and review_context_error(answer)))

    def _recorded_shadow_result(self, phase: str, reviewer_sequence: int) -> Optional[dict]:
        scoped = bool(self._usage_context())
        tree = None
        if self._uses_converge():
            reviewer_sequence = self.state.get('shadow_confirmations', {}).get(str(reviewer_sequence), reviewer_sequence)
            decision = self.state.get('shadow_decisions', {}).get(str(reviewer_sequence))
            if not decision or decision['reason'] == 'middle-round':
                return None
            tree = decision['tree']
        candidate = None
        for receipt in reversed(self.state.get('turns', [])):
            if receipt.get('sequence', 0) <= reviewer_sequence:
                break
            if tree is not None and receipt.get('role') == 'reviewer' and receipt.get('phase') == phase:
                candidate = None
            if (receipt.get('role') == 'shadow' and receipt.get('phase') == phase and
                    (tree is None or receipt.get('snapshot_before') == tree) and
                    self._is_accepted_shadow_receipt(receipt, scoped)):
                candidate = {'answer': self._assess_review(copy.deepcopy(receipt['answer'])),
                             'snapshot': receipt['snapshot_before'],
                             'sequence': receipt['sequence'], 'role': 'shadow',
                             'open_finding_ids': receipt.get('open_finding_ids')}
                if tree is None:
                    break
        return candidate

    def _gate_turns(self) -> list[dict]:
        """WI-GATE1: the error-free EXEC gate turns, in order (a malformed answer is marked `gate_malformed`)."""
        return [turn for turn in self.state.get('turns', []) if turn.get('role') == 'gate' and turn.get('phase') == 'EXEC'
                and not turn.get('error') and not turn.get('verified_claims_error') and isinstance(turn.get('answer'), dict)]

    def _gate_verdict_turn(self) -> Optional[dict]:
        """The one gate turn whose answer is a verdict: a valid answer, or one an earlier version recorded (old schema)."""
        scoped = bool(self._usage_context())
        for turn in self._gate_turns():
            if turn.get('gate_malformed'):
                continue
            answer = turn['answer']
            if not scoped and 'findings' in answer:
                return turn
            if gate_answer_error(answer, scoped):
                continue
            if scoped and verified_claims_error({**answer, 'verdict': gate_effective_verdict(answer, scoped=True)}):
                continue
            return turn
        return None

    def _settle_saved_gate(self) -> None:
        """WI-GATE1 (owner 2026-11-19): the gate runs once per work item. A state an earlier version saved may have reset
        gate_ran after a gate turn (a FAIL, a repair, a reject, a note, an extension, a lifecycle change) or set
        force_gate_after_reject: both are settled here so no second gate runs. Its blocking gate rows become the FAIL items
        every later EXEC review carries."""
        self.state.pop('force_gate_after_reject', None)
        verdict = self._gate_verdict_turn()
        if verdict and not self.state.get('gate_ran') and self.state.get('next') != 'gate':
            self.state['gate_ran'] = True   # next == 'gate' is settled by gate_turn (an unprocessed or a legacy re-gate)
        if verdict and 'gate_fail_items' not in self.state:   # every legacy verdict's rows; else the blocking gate rows on record
            legacy = self._legacy_verdict_turns()   # R2 F1: a verdict after a repair or a rejection counts too
            rows = ([(turn['sequence'], row) for turn in legacy for row in self._legacy_gate_rows(turn)] if legacy else
                    [(row.get('origin_round'), row) for row in self.state.get('finding_ledger', [])
                     if row.get('source') == 'adversarial-gate' and blocks_by_severity(row)])
            items, seen = [], set()
            for sequence, row in rows:
                if row['id'] not in seen:
                    seen.add(row['id'])
                    items.append({'id': row['id'], 'basis': 'legacy', 'criterion': '', 'blocking_class': '',
                                  'evidence': row.get('body') or row.get('summary', ''), 'smallest_change': row.get('summary', ''),
                                  'proof': 'the reviewer confirms the defect described above is fixed', 'sequence': sequence})
            self.state['gate_fail_items'] = items

    def _settle_saved_rounds(self) -> None:
        """S3 R2 F5: a state an earlier version saved charged EXEC rounds for FINISH, DOCS and SECURITY writes, writer replays
        and POLISH-Q fixes, and has no gate FAIL baseline. Recount completed EXEC author turns that reach EXEC review
        (a POLISH-Q fix is followed by its specialists), plus a review-only run's existing change.
        A saved gate FAIL takes the round count before the gate as its baseline, and the grants made so far add no
        post-gate round (at most the 1 + 1 fix rounds). The count is never raised."""
        if self.state.get('round_rules'):
            return
        if self.state['phase'] != 'PLAN' and not self.state.get('review_only'):
            self.state['legacy_plan'] = True   # preserve the PLAN approval rules across subsequent resumes
        self.state['round_rules'] = ROUND_RULES_VERSION
        turns = sorted(self.state.get('turns', []), key=lambda turn: turn.get('sequence', 0))
        uncharged = {self.state.get('pending_author_result_sequence'),
                     ((self.state.get('rejected_tree_hold') or {}).get('rationale_evidence') or {}).get('turn_sequence')}

        def counted(before: Optional[int] = None) -> int:
            total = REVIEW_ONLY_EXISTING_CHANGE_ROUNDS if self.state.get('review_only') else 0
            for index, turn in enumerate(turns):
                if (turn.get('role') != 'author' or turn.get('phase') != 'EXEC' or turn.get('error')
                        or turn.get('answer', {}).get('status') == 'HOLD' or turn['sequence'] in uncharged
                        or (before is not None and turn['sequence'] >= before)):
                    continue
                # Another EXEC author before the review means this attempt was retried without charging a round.
                after = next((later for later in turns[index + 1:]
                              if later.get('role') != 'author' or later.get('phase') == 'EXEC'), None)
                total += after is None or (after.get('role') in ('reviewer', 'shadow') and after.get('phase') == 'EXEC')
            return total

        self.state['exec_rounds'] = min(self.state.get('exec_rounds', 0), counted())
        verdict = self._gate_verdict_turn()
        if verdict and self.state.get('gate_fail_items') and not self.state.get('gate_fail_round'):
            def after_gate(row: dict) -> bool:   # a rejection made after the FAIL still grants its round
                try:
                    return datetime.fromisoformat(row['timestamp']).timestamp() > float(verdict.get('start') or 0)
                except (KeyError, TypeError, ValueError):
                    return False
            later = len([row for row in self.state.get('rejections', []) if not row.get('over_limit') and after_gate(row)])
            self.state['gate_fail_round'] = {'round': counted(verdict['sequence']), 'extra': self._exec_round_extra() - later,
                                             'sequence': verdict['sequence']}
            if not self.gate_fail_open_items():   # the saved repair already passed: its scope (F2) is closed
                self.state['gate_fail_round']['closed_at'] = self.state.get('sequence', 0)

    def _legacy_verdict_turns(self) -> list[dict]:
        """The gate verdicts an earlier version saved (its old answer shape), in order."""
        return [turn for turn in self._gate_turns() if 'findings' in turn['answer'] and not turn.get('gate_malformed')]

    def _legacy_gate_rows(self, turn: dict) -> list[dict]:
        """R1 F1: the valid blockers (critical/high with the full rubric) of a gate verdict an earlier version saved, as
        ledger rows. Rows it already recorded keep their ids (record_findings matches the finding index); a verdict saved
        before its findings were recorded is recorded now, with the release's rule for a blocker without its rubric."""
        findings = [{key: value for key, value in finding.items() if key != 'id'}   # the release saved the recorded ids in it
                    for finding in turn['answer'].get('findings') or [] if isinstance(finding, dict)]
        recorded = self.record_findings('adversarial-gate', 'EXEC', turn['sequence'], findings)
        ledger = {row['id']: row for row in self.state['finding_ledger']}
        rows = []
        for finding, entry in zip(findings, recorded):
            if str(finding.get('severity', '')).lower() not in ('critical', 'high'):
                continue
            row = ledger[entry['id']]
            if not missing_rubric(str(finding.get('body', ''))):
                rows.append(row)
            elif row['status'] == 'open':
                row['status'] = 'withdrawn'
                row['status_history'].append({'round': turn['sequence'], 'status': 'withdrawn',
                                              'evidence': 'program rejected malformed blocking rubric'})
        self.write_ledger()
        return rows

    def gate_fail_open_items(self) -> list[dict]:
        """The gate FAIL items whose ledger row is still open (closed only as fixed)."""
        status = {row['id']: row['status'] for row in self.state.get('finding_ledger', [])}
        return [item for item in self.state.get('gate_fail_items') or [] if status.get(item['id']) == 'open']

    def gate_items_prompt(self) -> str:
        """WI-GATE1: every later EXEC reviewer round carries each open gate FAIL item in full as a mandatory check."""
        items = self.gate_fail_open_items()
        if not items:
            return ''
        rows = '\n'.join(f"- {item['id']} (gate FAIL item):\n  " + (
            gate_item_text(item) if item.get('basis') != 'legacy' else 'Evidence: ' + item['evidence']).replace('\n', '\n  ')
            for item in items)
        return ('## Mandatory gate checks\nThe adversarial gate ran once and failed this work item on the items below. Each is a '
                'blocking check in this review: verify the fix against its evidence and its proof. Dispose each as fixed only '
                'when the proof holds on the current tree, otherwise still_open; a gate FAIL item cannot be withdrawn (a '
                'withdrawn disposition is recorded as still_open). There is no second gate: your APPROVE with every item fixed '
                'ends EXEC review. A scenario matrix row the gate asks for lives alongside its test in the workspace (for '
                'example in a test description); plan.md stays as approved, so do not require the row there.\n' + rows + '\n')

    def _post_gate_review(self, phase: str, sequence: Optional[int] = None) -> bool:
        """R2 / owner ruling 2026-11-20 ("只复查门审没过的那几项，再加上这次修改本身弄坏的东西"): an EXEC review of the gate FAIL
        repair, from the FAIL until a repair review passes (S3 R2 F2: gate_fail_round.closed_at; a replay of the closing review
        stays in scope), outside a post-DONE rejection repair (Q4: the persistent reviewer reviews it in full) and report mode.
        A later FINISH or writer re-review keeps the ordinary threshold, so a writer's regression still blocks and rolls back."""
        if phase == 'EXEC' and self._security_fix_active():   # WI-POSTGATE E: the narrow SECURITY loop review
            return True
        fail = self.state.get('gate_fail_round')
        if phase != 'EXEC' or not fail or self.state.get('rejection_repair') or self.state['config'].get('review_report'):
            return False
        closed = fail.get('closed_at')
        return closed is None or (sequence is not None and sequence <= closed)

    @staticmethod
    def _mark_post_gate_findings(findings: list[dict], regression_marker: bool) -> None:
        """A post-gate finding of the persistent reviewer blocks only as a regression of the change since the gate: the
        reviewer says so by starting its reachability with 'regression:'; every other one is non-blocking."""
        for row in findings:
            regression = regression_marker and str(row.get('reachability') or '').strip().lower().startswith('regression:')
            if not regression:
                row['post_gate_nonblocking'] = True

    def post_gate_prompt(self) -> str:
        if self.state['phase'] == 'EXEC' and (fix := self._security_fix_active()):
            return self._security_fix_prompt(fix)
        if not self._post_gate_review(self.state['phase']):
            return ''
        return ('## Post-gate review\nThe gate has run once. Review the complete change since the gate, but only the open '
                'gate FAIL items above and blocking regressions introduced by the changes made since the gate can keep this '
                'review from passing: start the reachability of such a regression with "regression:". Report every other '
                'new finding as usual; the coordinator keeps it for the BACKLOG and it does not block. A row marked "shadow '
                'finding to confirm" came from an independent reviewer. Compare with the tree the gate reviewed. Use still_open '
                'for a regression caused by the fix, non_blocking for a valid finding outside the fix, and withdrawn only if '
                'the finding is wrong.\n')

    def _update_stop_rules(self, sequence: int, answer: dict, verdict: str) -> Optional[str]:
        """R4 (decided by the coordinator from the ledger), for one EXEC reviewer verdict: (b) the same blocking row marked
        still_open in two consecutive reviews; (c) after an approval, two consecutive reviews that each add a NEW blocking row
        (blocks_by_severity), the persistent reviewer's or the shadow's. Gate FAIL items stay with R2. A replayed verdict is counted once;
        --add-rounds restarts both streaks. Returns the HOLD reason, or None."""
        rules = self.state.setdefault('stop_rules', {'sequence': 0, 'still_open': [], 'new_blocking_streak': 0,
                                                     'approved': False})
        if sequence <= rules['sequence']:
            return None
        rules['sequence'] = sequence
        previous = rules.get('seen', 0)   # the newest ledger row an earlier review already counted (its shadow's included)
        rules['seen'] = max([sequence, *(row.get('origin_round') or 0 for row in self.state['finding_ledger'])])
        if verdict != 'REVISE':
            rules.update(approved=rules['approved'] or verdict.startswith('APPROVE'), still_open=[], new_blocking_streak=0)
            return None
        ledger = {row['id']: row for row in self.state['finding_ledger']}
        gate_ids = {item['id'] for item in self.state.get('gate_fail_items') or []}
        still = sorted(row['id'] for row in answer.get('prior_findings') or [] if row.get('disposition') == 'still_open'
                       and row['id'] in ledger and row['id'] not in gate_ids and blocks_by_severity(ledger[row['id']]))
        repeated = sorted(set(still) & set(rules['still_open']))
        rules['still_open'] = still
        new = sorted(row['id'] for row in ledger.values()
                     if ((row.get('origin_round') or 0) > previous or row.get('confirmed_regression') == sequence)
                     and row.get('source') in ('persistent-reviewer', 'fresh-shadow')
                     and row['status'] == 'open' and blocks_by_severity(row))
        if rules['approved']:
            rules['new_blocking_streak'] = rules['new_blocking_streak'] + 1 if new else 0
        if repeated:
            return f"{STILL_OPEN_REASON}: {', '.join(repeated)}; ask the owner how to proceed"
        if rules['approved'] and rules['new_blocking_streak'] >= 2:
            return f"{NEW_BLOCKERS_REASON}: {', '.join(new)}"
        return None

    def _ruling_question(self, prefix: str, findings: list) -> str:
        """WI-NOTE: the reviewer's ruling question: the given new blockers, else the first open blocker of any source."""
        findings = findings or self.blocking_open_findings()[:1]
        return hold_explanation(prefix, findings, None) if findings else prefix + ': see the review receipt'

    def rejection_notes_prompt(self) -> str:
        """WI-GATE1 Q4 (owner 2026-11-19): every operator rejection note reaches every later EXEC review round."""
        notes = [row for row in self.state.get('rejections', []) if row.get('text')]
        if not notes:
            return ''
        return ('## Operator rejection notes (acceptance feedback; check that the current tree addresses each)\n' +
                '\n'.join(f"[{row['id']}]\n{row['text'].strip()}" for row in notes) + '\n')

    def _refuse_gate_item_withdrawals(self, answer: dict) -> list[str]:
        """WI-GATE1: a reviewer `withdrawn` disposition of an open gate FAIL item is recorded as still_open."""
        ids = {item['id'] for item in self.gate_fail_open_items()}
        refused = []
        for row in answer.get('prior_findings') or []:
            if row.get('id') in ids and row.get('disposition') == 'withdrawn':
                row['disposition'] = 'still_open'
                row['evidence'] = 'withdrawal refused: a gate FAIL item closes only as fixed. ' + str(row.get('evidence', ''))
                refused.append(row['id'])
        return refused

    def _gate_answer(self) -> Optional[dict]:
        """The gate verdict to process: an unprocessed recorded one (a crash after the turn), else a new dispatch with one
        fresh re-dispatch after a malformed answer. None after a HOLD."""
        recorded = self._gate_verdict_turn()
        if recorded:
            return {'answer': copy.deepcopy(recorded['answer']), 'sequence': recorded['sequence'],
                    'snapshot': recorded.get('snapshot_before')}
        if not gate_queue.gate_dispatched(self.state) and not self._apply_queued_gate():
            return None
        start = self.state.get('gate_attempt_from', 0)   # R1 F2: a resume after the HOLD below starts a new bounded attempt
        malformed = [turn for turn in self.state.get('turns', []) if turn.get('role') == 'gate' and turn.get('phase') == 'EXEC'
                     and turn.get('gate_malformed') and turn['sequence'] > start]
        while len(malformed) < 2:   # R2 F9: one budget for an undecodable reply, a schema error and an evidence error
            self.materialize_review_context()
            snapshot, _ = git_snapshot(self.workspace)
            prompt = self._gate_prompt_parts(snapshot)
            if malformed:
                retry_note = ('\n\nNote from the coordinator: your previous answer was not a valid verdict ('
                              + malformed[-1]['gate_malformed'][:500] + '). Review again and answer with a complete verdict.')
                if malformed[-1].get('verified_claims_error'):   # the evidence contract, as other roles' one retry states it
                    retry_note += '\nEvidence contract retry: ' + self.verified_claims_prompt()
                prompt = prompt.append(retry_note)
            sequence = self.state['sequence']
            try:
                result = self.invoke('gate', 'EXEC', prompt, gate_schema(scoped=bool(self._usage_context())),
                                     fresh=True, evidence_retry=False)
            except RuntimeError as exc:   # a completed reply that does not decode (R3 F13: a timeout or failed turn HOLDs as before)
                cause = exc.__cause__
                receipt = self.state['turns'][-1] if self.state.get('turns') else {}
                if (not isinstance(cause, (UnusableReply, KeyError)) or receipt.get('timed_out')
                        or receipt.get('role') != 'gate' or receipt.get('sequence', 0) <= sequence or not receipt.get('error')):
                    raise
                result, error = None, 'unusable reply: ' + str(exc)
            else:
                receipt = next(turn for turn in self.state['turns'] if turn.get('sequence') == result['sequence'])
                error = gate_answer_error(result['answer'], bool(self._usage_context())) or result.get('evidence_error', '')
                if not error:
                    return result
            receipt['gate_malformed'] = error
            atomic_json(self.evidence / f"{receipt['sequence']:03d}-exec-gate.receipt.json", receipt)
            if result is not None:
                self.render(result, 'adversarial-malformed', 'EXEC')
            self.progress('verdict', verdict='MALFORMED', source='gate', open=self._progress_open())
            self.save()
            malformed.append(receipt)
        self.state['gate_attempt_from'] = self.state['sequence']   # the receipts stay; resume dispatches the gate afresh
        self.hold('malformed gate verdict: ' + malformed[-1]['gate_malformed'] + '; fix the gate model or prompt and resume '
                  '(a new attempt: one try and one re-dispatch), or abort')
        return None

    def _apply_queued_gate(self) -> bool:
        """Just before the gate's first dispatch: apply the latest queue-gate change as a resume gate switch, or HOLD. The
        queue lock is kept from the read to the save, so a later queue-gate is refused instead of being lost. False after a
        HOLD; the queued change then stays and the previous gate is never used in its place."""
        keys = ('gate_vendor', 'gate_model', 'gate_effort', 'gemini_bin', 'explicit_role_flags')
        before = {key: getattr(self.args, key, None) for key in keys}
        saved_keys = ('config', 'role_resume_changes', 'role_dispatch_manifest', 'role_dispatch_manifest_sha256', 'gemini_bin',
                      'gate_queue_settled', 'gate_dispatching', 'rate_limit_wait')   # everything the apply step changes
        unapplied = {key: copy.deepcopy(self.state[key]) for key in saved_keys if key in self.state}
        name, queued = '', None
        try:
            with gate_queue.lock(self.run_dir):
                if queued := gate_queue.pending(self.run_dir, self.state):
                    name = f' ({gate_queue.label(queued)})'
                    saved = self._saved_config()
                    flags = tuple(key for key in keys[:3] if queued.get(key) is not None)
                    for key in flags:
                        setattr(self.args, key, queued[key])
                    self.args.explicit_role_flags = flags
                    if queued['gate_vendor'] == 'gemini':
                        if queued.get('gemini_bin') is not None:
                            self.args.gemini_bin = queued['gemini_bin']
                        elif not getattr(self.args, 'gemini_bin_explicit', False):
                            self.args.gemini_bin = self._saved_gemini_bin()[0] or before['gemini_bin']
                    self._check_queued_gate(saved)
                    self._apply_resume_role_changes(f"queued by queue-gate at {queued['timestamp']}")
                    self._refresh_resumed_config_digest()
                    self._settle_gate_queue(queued['id'])
                self.state['gate_dispatching'] = True
                self.save()
                if queued:
                    gate_queue.settle(self.run_dir)
        except (OSError, RuntimeError, ValueError) as exc:
            for key, value in before.items():
                setattr(self.args, key, value)
            for key in saved_keys:   # a failed save must not leave the change in the state that hold() saves
                self.state.pop(key, None)
            self.state.update(unapplied)
            self.hold(f'queued gate change{name} was not applied and no gate turn was dispatched: {exc}; fix it and run resume to '
                      'apply it, or choose the gate with resume --gate-vendor VENDOR --gate-model MODEL (--gemini-bin PATH for gemini)')
            return False
        if queued:
            config = self.state['config']
            self.progress('queued-gate', change=f"{saved['gate_vendor']}/{saved['gate_model']} -> "
                          f"{config['gate_vendor']}/{config['gate_model']}" + (
                              f" ({self.args.gemini_bin})" if config['gate_vendor'] == 'gemini' else ''))
        return True

    def _check_queued_gate(self, saved: dict) -> None:
        """The checks of a gate switch on resume, against the run's current roles, and whether the queued CLI can start."""
        validate_role_models(self.args)
        refuse_foreign_changed_models(vars(self.args), saved)
        if issue := shared_role_model_issue(vars(self.args), saved):
            raise ValueError(issue)
        vendor = self.args.gate_vendor
        if vendor == 'gemini' and not self.args.gemini_bin.strip():
            raise ValueError(EMPTY_GEMINI_BIN)
        if vendor == 'gemini' and (slot := self._frozen_gemini_slot())[0] and saved.get('lifecycle_mode') == 'on' and (
                slot[1] != self.args.gemini_bin):
            raise ValueError(f'--gemini-bin {self.args.gemini_bin} differs from {slot[1]}, which the frozen {slot[0]} slot fixes')
        programs, issue = self._program_snapshot()
        if issue:
            raise ValueError(issue)
        program = programs[vendor + '_bin']
        if not winplat.IS_WINDOWS and not os.access(program['path'], os.X_OK):
            raise ValueError(f"the {vendor} CLI is not executable: {program['path']}")
        try:
            subprocess.run([*program_argv(program), '--version'], stdin=subprocess.DEVNULL, capture_output=True, env=cli_env(),
                           timeout=10 * timeout_scale.env_factor())
        except subprocess.SubprocessError:
            pass   # it started; only a CLI that cannot start is refused here
        except OSError as exc:
            raise ValueError(f"the {vendor} CLI cannot be started: {program['path']} ({exc.strerror or exc})") from exc
        self._switch_dispatch_manifest(saved)
        if vendor == 'codex' and not self.global_codex_home.is_dir():
            raise ValueError(f'CODEX_HOME {self.global_codex_home} is not an existing directory')
        if issue := login_preflight_issue([vendor], {vendor: program}, self.global_codex_home):
            raise ValueError(issue)

    def _settle_gate_queue(self, queue_id: Optional[str]) -> None:
        """Part of the save that records the gate's role change: the queue file with this id is done. A same-vendor change of the
        gemini path is recorded here too, since the role-change rows carry it only for a vendor change."""
        if queue_id:
            self.state['gate_queue_settled'] = queue_id
        if self.args.gate_vendor == 'gemini':
            self.state['gemini_bin'] = self.args.gemini_bin

    def _save_and_clear_gate_queue(self) -> None:
        """Explicit --gate-* flags on a continuing resume win over a queued change: save the resumed state and clear it."""
        with gate_queue.lock(self.run_dir):
            try: queued = gate_queue.pending(self.run_dir, self.state)
            except ValueError: queued = {}   # an unreadable queue is cleared too
            self._settle_gate_queue((queued or {}).get('id'))
            self.save()
            gate_queue.settle(self.run_dir)
        if queued is not None:
            self._operator_note('NOTE: the --gate-* flags of this resume win; the queued gate change'
                                + (f' ({gate_queue.label(queued)})' if queued else '') + ' was cleared')

    def _last_exec_review_sequence(self) -> int:
        return max((turn['sequence'] for turn in self.state.get('turns', []) if turn.get('role') == 'reviewer'
                    and turn.get('phase') == 'EXEC' and not turn.get('error')), default=0)

    def _unprocessed_gate_verdict(self) -> bool:
        """V319-B: a gate verdict recorded after the last EXEC review that gate_turn has not routed yet (a stop between the
        gate's receipt and its findings); plain resume settles it from the receipt."""
        verdict = self._gate_verdict_turn()
        return bool(self._pending_legacy_verdict()) or (bool(verdict) and not self.state.get('gate_ran')
                                                         and verdict['sequence'] > self._last_exec_review_sequence())

    def _pending_legacy_verdict(self) -> Optional[dict]:
        """An earlier version's last gate verdict on the reviewed tree, not yet routed (gate_turn settles it first)."""
        legacy = self._legacy_verdict_turns()
        return legacy[-1] if legacy and legacy[-1]['sequence'] > self._last_exec_review_sequence() else None

    def gate_turn(self) -> None:
        if scope := (self.state.get('replan') or {}).get('scope'):
            replan.check_source(scope, git_snapshot)
        verdict = self._gate_verdict_turn()
        reviewed = self._last_exec_review_sequence()
        if pending_legacy := self._pending_legacy_verdict():
            # R1/R2 F1: an earlier version's last verdict on the reviewed tree, not yet routed (a HOLD or a stop before
            # delivery); every legacy verdict's blockers are FAIL items, the open ones go to the repair
            self._settle_saved_gate()
            self.state['gate_ran'] = True
            if self.state['config'].get('review_report'):   # R2 F10: the report transition, as for a new verdict
                self._gate_report_transition(pending_legacy.get('snapshot_before') or git_snapshot(self.workspace)[0])
                return
            ids = {item['id'] for item in self.state.get('gate_fail_items') or []}
            rows = [row for row in self.state['finding_ledger'] if row['id'] in ids and row['status'] == 'open']
            if not rows:
                self.start_polish_or_done()
                return
            self._route_gate_fail(rows, pending_legacy['sequence'], None)
            return
        if self.state.get('gate_ran') or (verdict and verdict['sequence'] < reviewed):
            self.state['gate_ran'] = True   # WI-GATE1: a re-gate an earlier version queued; the reviewer approved this tree
            self.start_polish_or_done()
            return
        secrets = self._secret_scan_findings('EXEC', self.state['sequence'])   # V312-S: a tree that changed since the review
        if secrets and not self.state['config'].get('review_report'):   # the gate is not invoked: it stays pending
            self.set_effective_verdict('REVISE')
            if self.state['exec_rounds'] >= self.exec_round_limit():
                self._stop_hold(self._secret_scan_hold_reason(), 'remove the listed secret from the workspace')
                return
            self.state['delivered_review'] = json.dumps({
                'source': 'secret-scan', 'status': 'REVISE',
                'findings': [{key: row[key] for key in ('id', 'severity', 'file', 'summary', 'failure_scenario')}
                             for row in secrets]}, ensure_ascii=False)
            self.state['next'] = 'author'
            self.save()
            return
        pending = self.state.get('pending_exec_split')
        if pending and not verdict and (pending['review_sequence'] != reviewed or
                                        pending['tree'] != git_snapshot(self.workspace)[0]):
            self.state.pop('pending_exec_split')
            self.state['next'] = 'reviewer'
            return self.hold('stale EXEC review at automatic split')
        queued = not (verdict and verdict['sequence'] > reviewed)
        if self._host_mode() != 'off' and ((pending and not verdict and not self._test_proof(pending['tree']))
                                           or (queued and self._gate_lacks_test_proof(reviewed))):
            receipt = next((turn for turn in self.state['turns'] if turn.get('sequence') == reviewed), None)
            tree = git_snapshot(self.workspace)[0]
            if receipt and receipt.get('snapshot_before') == tree:   # H5: only the tree the reviewer read
                rows = self._host_evidence(tree, {'sequence': reviewed, 'snapshot': tree, 'answer': receipt['answer']},
                                           check_blocking=not pending)[1]
                if rows:
                    return self._route_host_failure(rows, reviewed)
        if pending and not verdict and not self._test_proof(pending['tree']):
            return self.hold(TEST_EVIDENCE_HOLD)
        if not (verdict and verdict['sequence'] > reviewed):
            try: self._refuse_waiver_drift(git_snapshot(self.workspace)[0])   # before a queued gate change is applied
            except WaiverDrift as drift: return self._hold_waiver_drift(drift.live)
        if not (verdict and verdict['sequence'] > reviewed) and self._gate_lacks_test_proof(reviewed):
            self.hold(TEST_EVIDENCE_HOLD)   # S3 R2 F10: the gate would end on the same missing record; it is not dispatched
            return
        try:
            result = self._gate_answer()
        except WaiverDrift as drift:   # the workspace changed later, for example during a quota wait
            return self._hold_waiver_drift(drift.live)
        finally:
            self.state.pop('gate_dispatching', None)
        if result is None:
            return
        answer = result['answer']
        snapshot = result.get('snapshot') or git_snapshot(self.workspace)[0]
        scoped = bool(self._usage_context())
        effective = gate_effective_verdict(answer, scoped)
        host_mode, host_failed = self._host_mode(), []
        if effective == 'PASS' and (scoped or host_mode != 'off'):
            if scoped and snapshot != git_snapshot(self.workspace)[0]:
                return self.hold('stale gate PASS: the gate did not review the current tree')
            report_mode = self.state['config'].get('review_report')
            if host_mode != 'off':
                proven, host_failed = self._host_evidence(snapshot, result)
            else:
                proven = (not self.args.test_command or self._report_test_passed(answer)) if report_mode else self._test_proof(snapshot, result=result)
            if not proven and not host_failed:
                return self.hold(TEST_EVIDENCE_HOLD)
        items = gate_items(answer, scoped)
        rows = [{'severity': 'high', 'file': gate_evidence_file(item['evidence']),
                 'category': item['blocking_class'] if item['basis'] != 'criterion' and item['blocking_class'] in BLOCKING_CATEGORIES
                 else 'correctness', 'reachability': item.get('reachability') or item['evidence'],
                 'summary': ('[gate advisory] ' if reason else '[gate FAIL] ') + ' '.join(
                     (item['criterion'] if item['basis'] == 'criterion'
                      else item['blocking_class'] + ': ' + item['smallest_change']).split())[:200],
                 'body': gate_item_text(item),
                 **({'context_reachability': item['context_reachability']}
                    if scoped and (item['basis'] == 'blocking-class' or (reason and item.get('context_reachability'))) else {}),
                 **({'advisory_reason': reason} if reason else {})} for item, reason in items]
        all_recorded = self.record_findings('adversarial-gate', 'EXEC', result['sequence'], rows)
        mandatory = [(row, item) for row, (item, reason) in zip(all_recorded, items) if not reason]
        recorded = [row for row, _ in mandatory]
        self.state['gate_fail_items'] = [{'id': row['id'], **{key: item[key] for key in
                                          ('basis', 'criterion', 'blocking_class', 'evidence', 'smallest_change', 'proof')},
                                          **({key: item[key] for key in ('context_reachability', 'reachability')}
                                             if scoped and item['basis'] == 'blocking-class' else {}),
                                          'sequence': result['sequence']} for row, item in mandatory]
        if scoped:
            receipt = next(turn for turn in self.state['turns'] if turn['sequence'] == result['sequence'])
            receipt.update(raw_verdict=answer['verdict'], effective_verdict=effective)
            atomic_json(self.evidence / f"{result['sequence']:03d}-exec-gate.receipt.json", receipt)
        self.render(result, 'adversarial', 'EXEC')
        self.progress('verdict', verdict=effective, source='gate', open=self._progress_open())
        self.state['gate_ran'] = True   # WI-GATE1: once per work item; never reset
        if self.state['exec_comparisons']:
            self.state['exec_comparisons'][-1]['gate'] = {
                'verdict': effective, 'findings': self.comparison_findings({'findings': all_recorded})}
        if host_failed:
            return self._route_host_failure(host_failed, result['sequence'])
        if self.state['config'].get('review_report'):
            self._gate_report_transition(snapshot)
            return
        structural = self._structural_block_hold('gate', result['sequence'], recorded) if recorded else None
        rows = self._exec_split_rows() if self._automatic_initial_exec() and not structural else []
        if rows and self.state['exec_rounds'] >= self.exec_round_limit():
            reviewer = next((turn for turn in self.state['turns'] if turn['sequence'] == reviewed), {})
            tree = git_snapshot(self.workspace)[0]
            review_answer = reviewer.get('answer') or {}
            if recorded:
                self.state['gate_fail_round'] = {'round': self.state['exec_rounds'],
                                                 'extra': self._exec_round_extra(), 'sequence': result['sequence']}
            if tree != snapshot or tree != reviewer.get('snapshot_before') or tree != review_answer.get('reviewed_snapshot'):
                self.state.update(next='reviewer', pending_exec_split=None)
                return self.hold('stale EXEC review at automatic split')
            shadow = self._recorded_shadow_result('EXEC', reviewed) if self.args.shadow == 'on' else None
            if host_mode != 'off' and review_answer.get('self_run_evidence'):
                failed = self._exec_split_test_failed(tree, review_answer, answer, shadow['answer'] if shadow else {})
                rows_failed = self._host_evidence(tree, {'sequence': reviewed, 'snapshot': tree, 'answer': review_answer},
                                                  check_blocking=False, need_record=failed)[1]
                if rows_failed:
                    return self._route_host_failure(rows_failed, result['sequence'])
            if (not review_answer.get('self_run_evidence') or not self._test_proof(tree)
                    or self._exec_split_test_failed(tree, review_answer, answer)
                    or self._exec_split_lacks_shadow_proof(shadow, tree)):
                self.state.update(next='reviewer', pending_exec_split=None)
                return self.hold(TEST_EVIDENCE_HOLD)
            if not any(row.get('needs_confirmation') for row in rows):
                return self._finish_exec_split(reviewed, rows, result['sequence'])
        self.state.pop('pending_exec_split', None)
        if not recorded:
            self.start_polish_or_done()
            return
        self._route_gate_fail(recorded, result['sequence'], structural)

    def _gate_report_transition(self, snapshot: str) -> None:
        """Report mode: the gate verdict is reported, never delivered; POLISH-Q runs next."""
        self.state.setdefault('report_progress', {})['gate'] = True
        self.state['next'] = 'polish-q'
        if worktree_lifecycle.is_worktree(self.state):
            self.state['lifecycle'].update(stage='POLISH-Q', candidate_oid=snapshot)
        self.save()

    def _route_gate_fail(self, recorded: list[dict], sequence: int, structural: Optional[dict]) -> None:
        """The post-gate repair: the FAIL items go to the author. R2 (supersedes Q3): from the round of the FAIL, one automatic
        fix round and at most one more, wherever the pre-gate cap stood; only the hard cap (R3) can stop it here."""
        self.set_effective_verdict('REVISE')
        if not self.state.get('gate_fail_round'):
            self.state['gate_fail_round'] = {'round': self.state['exec_rounds'], 'extra': self._exec_round_extra(),
                                             'sequence': sequence}
        if self._exec_limit_stops(may_add=not structural):
            self.round_limit_hold(self._exec_limit_reason())
            return
        advisory = self.nonblocking_open_findings()
        self.state['delivered_review'] = json.dumps({
            'source': 'adversarial-gate', 'status': 'FAIL',
            'findings': [{'id': row['id'], 'severity': 'HIGH', 'file': row['file'], 'body': row['body']} for row in recorded],
            'advisory': self.advisory_rows(advisory),
        }, ensure_ascii=False)
        self.state['next'] = 'author'
        if structural:   # FIELD-5, after the round-limit HOLD above (it keeps precedence)
            self._structural_hold(structural)
            return
        if self._automatic_initial_exec() and self._exec_split_rows():
            self._allow_next_exec_round()
        self.save()

    def _structural_block_hold(self, source: str, sequence: int, blocking: list) -> Optional[dict]:
        """FIELD-5: record one EXEC reviewer/gate verdict by the explicit [class: ...] labels of its NEW blocking findings.
        blocking = [] records a review-ending approval, which breaks the run; callers record nothing for neutral verdicts
        (an approval routed to the gate, a REVISE without new blockers, a refused approval). Returns the match when one
        class is in each of the last STRUCTURAL_BLOCK_STREAK consecutive BLOCKs; _structural_hold then HOLDs. Unlabeled
        blockers are only counted, never HOLD. No text similarity; the ledger is untouched."""
        events = self.state.setdefault('block_class_events', [])
        if not any(event['sequence'] == sequence for event in events):   # a replayed verdict is recorded once
            event = self._structural_event(source, sequence, blocking)
            events.append(event)
            unlabeled = event['unlabeled']
            self.state['unlabeled_blocking_findings'] = self.state.get('unlabeled_blocking_findings', 0) + unlabeled
            for receipt in self.state['turns']:
                if receipt.get('sequence') == sequence: receipt['unlabeled_blocking_findings'] = unlabeled
        return self._structural_match(events)

    @staticmethod
    def _structural_event(source: str, sequence: int, blocking: list) -> dict:
        classes, unlabeled = {}, 0
        for row in blocking:
            if match := CLASS_LABEL_RE.match(str(row.get('summary') or row.get('body') or '')):
                classes.setdefault(match.group(1), []).append(row['id'])
            else:
                unlabeled += 1
        return {'sequence': sequence, 'source': source, 'block': bool(blocking), 'classes': classes, 'unlabeled': unlabeled}

    @staticmethod
    def _structural_match(events: list) -> Optional[dict]:
        tail = []
        for event in reversed(events):
            if not event['block'] or len(tail) == STRUCTURAL_BLOCK_STREAK: break
            tail.insert(0, event)
        common = sorted(set.intersection(*(set(event['classes']) for event in tail))) if len(tail) == STRUCTURAL_BLOCK_STREAK else []
        return {'classes': common, 'events': tail} if common else None

    def _structural_hold(self, found: dict) -> str:   # FIELD-5: recorded only when the HOLD happens; the count then starts afresh
        history = '; '.join(f"{event['source']} #{event['sequence']}: " +
                            ', '.join(i for name in found['classes'] for i in event['classes'][name]) for event in found['events'])
        self.state.setdefault('structural_holds', []).append({**found, 'time': datetime.now().astimezone().isoformat()})
        self.state['block_class_events'].append({'sequence': None, 'source': 'structural-hold', 'block': False, 'classes': {}, 'unlabeled': 0})
        return self._stop_hold(f"structural fix / re-scope needed: finding class {', '.join(found['classes'])} blocked "
                               f'{STRUCTURAL_BLOCK_STREAK} consecutive reviews ({history}); all blockers stay open; '
                               'note a structural plan and resume, note --scope-change, or abort',
                               'queue a structural plan with note')

    def drive(self) -> str:
        refuse_removed_options(self.args)
        return self._drive_loop()

    def _drive_loop(self) -> str:
        self.state.pop('gate_dispatching', None)   # a claim left by a crash: no gate is being prepared now
        if self.state.get('uncertain_active'):
            return self.hold('uncertain CLI turn; inspect evidence, then use resume --retry-uncertain')
        if self.state['active']:
            self.state['uncertain_active'] = self.state['active']
            return self.hold('uncertain in-flight CLI turn; inspect evidence, then use resume --retry-uncertain')
        if self._reconcile_polish_reservation():
            self.save()
        before = copy.deepcopy(self.state)
        try:
            self._migrate_post_gate()
        except Exception as exc:   # WI-POSTGATE: a v3.16.x state the migration cannot read HOLDs unchanged, no traceback
            self.state.clear()
            self.state.update(before)
            return self.hold(f'post-gate migration failed ({type(exc).__name__}: {exc}); the state was left unchanged: '
                             'inspect the migration error; resume after correcting its cause, or abort')
        while self.state['status'] == 'ACTIVE':
            if self.state['config'].get('review_report'):
                record = self.state.get('review_only') or {}   # no writer: the frozen tree holds before EVERY dispatch
                if git_snapshot(self.workspace)[0] != record.get('candidate_tree_sha256'):
                    return self.hold('the report tree changed since the run was created; restore it from '
                                     + str(record.get('mirror')) + ' and resume, or abort')
                if self.state['next'] not in ('reviewer', 'gate', 'polish-q', 'security') or self.state['phase'] != 'EXEC':
                    return self.hold('report mode refuses a writer or unsupported phase')
                if self.state['next'] in ('polish-q', 'security') and not worktree_lifecycle.is_worktree(self.state):
                    return self.hold('report POLISH-Q requires --lifecycle-mode on; start a new run')
            if self.state['next'] != 'author': self.refuse_rejected_tree(stale_done=True)
            if (self.state['next'] == 'reviewer' and worktree_lifecycle.is_worktree(self.state) and
                    self.state['lifecycle']['stage'] == 'POLISH-Q'):   # the fix author saved before polish-recheck
                self.state['next'] = 'polish-recheck'
            try:
                if self.state['next'] == 'author':
                    self.author_turn()
                elif self.state['next'] == 'reviewer':
                    self.reviewer_turn()
                elif self.state['next'] == 'gate':
                    self.gate_turn()
                elif self.state['next'] == 'finish' and worktree_lifecycle.is_worktree(self.state):
                    self.worktree_finish_turn()
                elif self.state['next'] == 'polish-q' and worktree_lifecycle.is_worktree(self.state):
                    self.worktree_polish_turn()
                elif self.state['next'] == 'polish-fix' and worktree_lifecycle.is_worktree(self.state):
                    self.worktree_polish_fix_turn()
                elif self.state['next'] == 'polish-recheck' and worktree_lifecycle.is_worktree(self.state):
                    self.worktree_polish_recheck_turn()
                elif self.state['next'] in ('polish-simplify', 'polish-tests') and worktree_lifecycle.is_worktree(self.state):
                    self.worktree_writer_turn()   # D09 C1-b1
                elif self.state['next'] == 'docs' and worktree_lifecycle.is_worktree(self.state):
                    self.worktree_docs_turn()
                elif self.state['next'] == 'docs-review' and worktree_lifecycle.is_worktree(self.state):
                    self.worktree_docs_review_only_turn()   # v3.8.1: a docs-only author fix
                elif self.state['next'] == 'security' and worktree_lifecycle.is_worktree(self.state):
                    self.worktree_security_turn()
                elif self.state['next'] == 'security-fix' and worktree_lifecycle.is_worktree(self.state):
                    self.worktree_security_fix_turn()   # WI-POSTGATE E: the narrow SECURITY loop
                elif self.state['next'] == 'docs-touchup' and worktree_lifecycle.is_worktree(self.state):
                    self.worktree_docs_touchup_turn()
                else:
                    return self.hold('invalid next action')
            except HostTestTreeChanged as exc:
                print(f'NOTE: {exc}')
                self.state.pop('pending_exec_split', None)
                self._rereview_stale_exec_approval(git_snapshot(self.workspace)[0], str(exc))   # a repeat on one tree holds
            except RuntimeError as exc:
                return self.hold(str(exc), rate_limited=type(exc) is RateLimitedTurn)
        return self.state['status']

    def _migrate_post_gate(self) -> None:
        """WI-POSTGATE §3: a v3.16.x delivery state in the POLISH-Q fix leg (next polish-fix or polish-recheck, or
        reviewer saved by the fix author) whose blockers the post-gate rule no longer counts leaves the fix leg once. On the
        tree POLISH-Q reviewed it goes on to DOCS with no author turn; on a tree a fix already changed, the EXEC reviewer
        reviews that change (stage EXEC, a new epoch). Receipts, turns, ledger rows, verdicts and budgets are never
        rewritten; only the transient keys change, and state['post_gate_migration'] records the step. A --review-only run
        keeps its fix leg (owner Q1). The SECURITY rows (both kinds of run) are _migrate_security_loop."""
        life = self.state.get('lifecycle')
        if (not worktree_lifecycle.is_worktree(self.state) or self.state['config'].get('review_report')
                or self._migrate_security_loop() or self.state.get('review_only')
                or life.get('stage') != 'POLISH-Q' or life.get('pending')
                or self.state['next'] not in ('polish-fix', 'polish-recheck', 'reviewer') or self.blocking_open_findings()):
            return
        tree = git_snapshot(self.workspace)[0]
        record = {'from': self.state['next'], 'tree': tree, 'sequence': self.state['sequence'], 'epoch': life['epoch']}
        for key in ('fix_base', 'recheck'):
            life.pop(key, None)
        if tree == life['candidate_oid']:   # no fix was written: the POLISH-Q pass stands
            if (life.get('polish_approval') or {}).get('tree') != tree:
                life['polish_approval'] = self._save_approval_manifest('polish')
            life['stage'] = 'DOCS'
            self.state.update(next='docs', delivered_review='')
            record['to'] = 'DOCS'
        else:   # a fix the author or the operator wrote is reviewed like any code change
            self.state['lifecycle'] = {**life, 'stage': 'EXEC', 'epoch': life['epoch'] + 1, 'candidate_oid': None}
            self.state.update(phase='EXEC', next='reviewer', delivered_review='')
            record['to'] = 'EXEC'
        self.state.setdefault('post_gate_migration', []).append(record)
        self.save()
        print(f"NOTE: v3.17.0 post-gate rule: the POLISH-Q fix leg ({record['from']}) ends; the specialist findings are "
              + ('reported, DOCS runs next' if record['to'] == 'DOCS' else
                 'reported, and the EXEC reviewer reviews the change already made'))

    def _migrate_security_loop(self) -> bool:
        """WI-POSTGATE §3, SECURITY rows. A v3.16.x state (no security_hold record) at a SECURITY HOLD on the security
        reviewer's findings, on the tree they were raised on, goes into author loop 1 (the mirror is taken now: the tree is
        still the hold tree), unless the cap or the budgets leave it to the operator. A changed tree needs nothing here: the
        SECURITY turn opens the operator loop. EXEC reopened by the v3.16.x SECURITY operator route (the latest receipt is
        SECURITY route EXEC of the previous epoch, the EXEC reviewer is next) becomes an operator loop whose hold tree is that
        receipt's candidate (no mirror: the reviewer gets the changed paths). Records, never rewrites; True when it acted."""
        life = self.state['lifecycle']
        if life.get('security_fix') or 'security_hold' in life or life.get('pending'):
            return False
        receipts = life['receipts']
        if (life.get('stage') == 'SECURITY' and self.state['next'] == 'security'
                and life.get('security_hold_tree') == life['candidate_oid'] == (tree := git_snapshot(self.workspace)[0])
                and any(blocks_by_severity(row) for row in self._security_owned()) and not self._security_author_block()):
            hold = self._last_security_request()
            self._record_security_hold(hold, tree)
            self._enter_security_fix('author', tree, hold, worktree_lifecycle.stage_request(life, 'security'), tree)
            record = {'from': 'security-hold', 'to': 'SECURITY-FIX', 'by': 'author'}
        elif (life.get('stage') == 'EXEC' and self.state['next'] == 'reviewer' and receipts
              and receipts[-1]['stage'] == 'SECURITY' and receipts[-1].get('route') == 'EXEC'
              and receipts[-1]['epoch'] == life['epoch'] - 1):
            self._grant_security_review(git_snapshot(self.workspace)[0])
            self._open_security_fix('operator', receipts[-1]['candidate_oid'],
                                    next((row['request_id'] for row in reversed(receipts[:-1]) if row['stage'] == 'SECURITY'), None))
            record = {'from': 'security-exec', 'to': 'SECURITY-FIX', 'by': 'operator'}
        else:
            return False
        record.update(tree=git_snapshot(self.workspace)[0], sequence=self.state['sequence'], epoch=self.state['lifecycle']['epoch'])
        self.state.setdefault('post_gate_migration', []).append(record)
        self.save()
        print(f"NOTE: v3.17.0 narrow security loop: the saved SECURITY {'HOLD' if record['by'] == 'author' else 'fix'} "
              f"continues as loop 1 ({record['by']} fix, then the EXEC reviewer of the fix delta, FINISH, a docs touch-up, SECURITY)")
        return True

    def _apply_resume_role_changes(self, hold_reason: str = '') -> list[dict]:
        config = self.state['config']
        explicit = getattr(self.args, 'explicit_role_flags', ())
        changes = [{'key': key, 'old': config[key], 'new': getattr(self.args, key)}
                   for key in ROLE_RESUME_DESTS if key in explicit and config[key] != getattr(self.args, key)]
        if not changes:
            return changes
        switched = {change['key'][:-len('_vendor')]: change for change in changes if change['key'] in ROLE_VENDOR_DESTS}
        manifest = self.state.get('role_dispatch_manifest')
        patches = []
        slots = {'author': ('author',), 'reviewer': ('reviewer', 'shadow'), 'gate': ()}
        digest = lambda value: hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if manifest is not None or config.get('lifecycle_mode') == 'on':
            if (not isinstance(manifest, dict) or self.state.get('role_dispatch_manifest_version') != 1 or
                    digest(manifest) != self.state.get('role_dispatch_manifest_sha256') or
                    digest(config) != manifest.get('config_sha256') or
                    digest(manifest.get('role_flags')) != manifest.get('role_flags_sha256')):
                raise RuntimeError('frozen role dispatch changed; abort or start a new run')
            if switched and manifest_env_names(manifest):   # the kept slots deny the same names as the rebuilt ones
                self._note_env_names()
                manifest.update(with_env_names(manifest, self._env_names_now()))
            flags = manifest['role_flags']
            for change in changes:
                key = change['key']
                role, setting = key.split('_', 1)
                for slot in slots[role]:
                    field = setting if role == 'author' else key
                    if flags.get(slot, {}).get(field) != change['old']:
                        raise RuntimeError('frozen role dispatch changed; abort or start a new run')
                    if role not in switched:   # a switched role's slots are rebuilt whole below
                        patches.append((flags[slot], field, change['new']))
            for slot, field, value in patches:
                slot[field] = value
            candidate = getattr(self, '_switched_manifest', None)
            for role, change in switched.items():   # WI-SWITCH: the slot shape depends on the vendor
                change['slots'] = {}
                for slot in slots[role]:
                    change['slots'][slot] = {'old_sha256': digest(flags[slot]),
                                             'new_sha256': digest(candidate['role_flags'][slot])}
                    flags[slot] = copy.deepcopy(candidate['role_flags'][slot])
            if patches or switched:
                manifest['role_flags_sha256'] = digest(flags)
        timestamp = datetime.now().astimezone().isoformat()
        for change in changes:
            config[change['key']] = change['new']
            if change['key'] in ROLE_VENDOR_DESTS and change['new'] == 'gemini':   # kept for later commands without --gemini-bin
                change['gemini_bin'] = self.state['gemini_bin'] = self.args.gemini_bin
            change.update(timestamp=timestamp, hold_reason=hold_reason[:300])
        for role in ('author', 'reviewer'):
            if any(change['key'] in (role + '_model', role + '_vendor') for change in changes):
                self.state['started'][role] = False
                self.state['sessions'][role] = str(uuid.uuid4()) if config[role + '_vendor'] == 'claude' else None
                if role == 'author':
                    self.state['replacement_author_session'] = True
        wait = self.state.get('rate_limit_wait')
        if switched and wait and wait['dispatch'].get('vendor') != self._role_vendor(wait['dispatch']['role']):
            self.state.pop('rate_limit_wait')   # its dispatch carries the old vendor
        self.state.setdefault('role_resume_changes', []).extend(changes)
        if switched:
            before = {change['key']: change['old'] for change in changes}
            self.progress('role-switch', change='; '.join(
                f"{role} {change['old']}/{before.get(role + '_model', config[role + '_model'])} -> "
                f"{change['new']}/{config[role + '_model']}" for role, change in switched.items()))
        return changes

    def _check_resume_route(self) -> Optional[int]:
        if (pending := self.state.get('delivery_pending')) and self.state['status'] == 'HOLD':   # finishes only via accept
            raise ValueError(f'an auto_commit delivery is pending; restore HEAD and accept --expect {pending}')
        if (add := getattr(self.args, 'add_rounds', None)) is not None and (   # L100: only at the round-limit HOLD itself
                not self.at_round_limit_hold() or self.state['config'].get('review_report')):
            raise ValueError(f"--add-rounds needs a PLAN or EXEC round-limit HOLD (not report mode); this run is {self.state['status']}"
                             + (f": {self.state.get('hold_reason')}" if self.state['status'] == 'HOLD' else ''))
        if getattr(self.args, 'to_author', False) and (issue := self._to_author_refusal()):
            raise ValueError(issue)
        return add

    def resume(self, retry_uncertain=False) -> str:
        refuse_removed_options(self.args)
        add = self._check_resume_route()
        to_author = getattr(self.args, 'to_author', False)
        if self.state['status'] in ('ACCEPTED', 'CLOSED', 'REPORTED'):
            return self.state['status']
        self._require_writer_git_restored()
        if (self.state['status'] in ('HOLD', 'DONE') and self.state.get('base_commit')
                and not (self.state.get('review_only') or self.state.get('active') or self.state.get('uncertain_active')
                         or self.state.get('delivery_pending') or (self.evidence / 'delivery-commit.json').exists())):
            source = Path((self.state.get('replan') or {}).get('entry_workspace', self.workspace))
            if replan.git(source, 'rev-parse', '--verify', 'HEAD').decode().strip() != self.state['base_commit']:
                raise ValueError('HEAD moved since the run started; note --replan --text "<requirements>" and resume '
                                 'to review a new plan on the current base, or restore the original HEAD')
        self.refuse_rejected_tree(stale_done=True, allow_author=self.state.get('next') == 'author' or
                                  bool(self.state.get('uncertain_active') or self.state.get('active')))
        if self.state['status'] == 'ABORTED':
            raise ValueError('run was ABORTED by scope change; start its successor')
        if self.state['status'] == 'HOLD' and self.state.get('terminal_hold_kind') == 'rejection_limit':
            return self.rejection_limit_hold()
        if self.state['status'] == 'DONE':
            turn = self.state.get('active') or self.state.get('uncertain_active')
            if turn and turn.get('phase') in LEGACY_PROBE_PHASES:
                self._settle_legacy_probe_turn(turn, retry_uncertain)   # the run stays DONE and nothing is dispatched
            blocking = self.blocking_open_findings()
            if blocking:
                return self.hold('DONE state rejected with open blocking findings: ' +
                                 ', '.join(row['id'] for row in blocking))
            return 'DONE'
        if (self.state['status'] == 'HOLD' and self._reduced_plan_status() == 'held'
                and not self._reopen_word_search_reduced_plan()):
            return 'HOLD'
        self._settle_saved_gate()   # WI-GATE1: a state an earlier version saved never gates a second time
        self._settle_saved_rounds()   # S3 R2 F5: and its EXEC rounds are counted by R1-R5
        if not (self._resume_deadline_checked or self.state.get('active') or self.state.get('uncertain_active')
                or self.state.get('rate_limit_wait')):
            self._refuse_past_deadline('resume')   # F2b: before any state change, so the HOLD (and RLO) survives
        past_deadline = self._wi_deadline_issue(record=False)   # with an uncertain turn: settle it below, then HOLD instead of a dispatch
        reason = self.state.get('hold_reason', '')
        if self.state.get('active'):
            self.state['uncertain_active'] = self.state['active']
            self.state['active'] = None
            self._void_opv_unknown_turn(self.state['uncertain_active'])
            if not retry_uncertain:
                return self.hold('uncertain in-flight CLI turn; inspect evidence, then use resume --retry-uncertain')
            self.save()
        uncertain = self.state.get('uncertain_active')
        if uncertain and not retry_uncertain:
            if not reason:
                self.state['hold_reason'] = UNCERTAIN_TURN_HOLD
            elif reason.startswith(OBSOLETE_CONFIG_HOLDS):   # saved by an earlier release: its stated exit no longer exists
                self.state['hold_reason'] = UNCERTAIN_TURN_HOLD
            self.state['status'] = 'HOLD'
            self.save()
            self.write_usage()
            return 'HOLD'
        pid = uncertain.get('pid') if uncertain else None
        if uncertain and (type(pid) is not int or pid <= 1 or pid > 2**31 - 1 or (winplat.IS_WINDOWS and not uncertain.get('job'))):
            return self.hold('uncertain CLI receipt has no verifiable pid; process existence cannot be verified; operator/manual resolution is required')
        if type(pid) is int:
            try:
                # Each provider CLI starts a new session, so its pid is also the
                # process-group id. Check the group to catch surviving descendants.
                probe_group(pid, uncertain.get('job'))
            except ProcessLookupError:
                pass
            except (OSError, OverflowError):
                return self.hold('cannot verify uncertain CLI process group is stopped')
            else:
                return self.hold('uncertain CLI process group is still alive; refusing concurrent replay')
        if uncertain:
            self.archive_abandoned_turn(uncertain)
            self._rotate_failed_first_claude_session(
                uncertain.get('role', ''), uncertain.get('vendor') or
                self._role_vendor(uncertain.get('role', '')), uncertain.get('fresh', False))
        if past_deadline:   # F2b: the stopped turn is archived, so note --scope-change and abort work; no new dispatch
            self.state['active'] = self.state['uncertain_active'] = None
            return self.hold(past_deadline)
        if add is None and self.at_round_limit_hold() and (self.state['exec_rounds'] > self.exec_round_limit() or (
                (self.state.get('round_limit_hold') or {}).get('phase') == 'EXEC' and not self.round_limit_hold_within_limit())):
            return 'HOLD'   # stage writes already used the next round (or the author would start one past it); an extension must authorize it
        # Review replay can reach a proof check before a live prompt. Writers settle their own changes, including DOCS carry-over.
        if (self.state['phase'] == 'EXEC' and self.state['next'] in ('reviewer', 'gate')
                and any(row['status'] == 'current' for row in self.state.get('operator_verifications', []))):
            opv.void_stale(self, git_snapshot(self.workspace)[0], atomic_json)
        if add is not None: self._add_rounds(add)
        if to_author: self._route_to_author()
        self.state['status'] = 'ACTIVE'
        self.state['hold_reason'] = ''
        self.state.pop('waiver_awaiting_resume', None)
        self.state.pop('hold_kind', None); self.state.pop('rate_limit', None)
        self.state['active'] = None
        self.state['uncertain_active'] = None
        self.refuse_rejected_tree(stale_done=True, allow_author=self.state.get('next') == 'author')
        manifest = self.state.get('role_dispatch_manifest')   # gate R1 (AC2): never re-seal an invalid saved manifest
        sealed = lambda value: hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        manifest_intact = isinstance(manifest, dict) and sealed(manifest) == self.state.get('role_dispatch_manifest_sha256')
        role_changes = self._apply_resume_role_changes(reason) if self.args.action == 'resume' else []
        resume_config_changed = any(self.state['config'].get(key) != getattr(self.args, key)
                                    for key in ('timeout', 'exec_turn_timeout', 'max_invocations', 'max_rate_limit_wait',
                                                'skip_quality_polish'))
        self.state['config']['timeout'] = self.args.timeout
        self.state['config']['exec_turn_timeout'] = self.args.exec_turn_timeout
        self.state['config']['max_rate_limit_wait'] = self.args.max_rate_limit_wait
        old_cap = self.state['config']['max_invocations']
        if self.args.max_invocations > old_cap:
            cap_raise = {'old': old_cap, 'new': self.args.max_invocations,
                         'timestamp': datetime.now().astimezone().isoformat()}
            self.state.setdefault('invocation_cap_raises', []).append(cap_raise)
            self.state['config']['max_invocations'] = self.args.max_invocations
        skip_polish = self.args.skip_quality_polish and not self.state['config']['skip_quality_polish']
        if skip_polish:
            self.state['config']['skip_quality_polish'] = True
            self.state.setdefault('quality_polish_downgrades', []).append({
                'old': False, 'new': True, 'timestamp': datetime.now().astimezone().isoformat()})
            dispatch = (self.state.get('rate_limit_wait') or {}).get('dispatch', {})
            if dispatch.get('specialist') and dispatch.get('next') == 'polish-q':
                self.state.pop('rate_limit_wait')
        if (resume_config_changed or role_changes) and manifest_intact:
            self._refresh_resumed_config_digest()
        if self.args.action == 'resume' and explicit_gate_flags(self.args) and (self.run_dir / gate_queue.NAME).exists():
            self._save_and_clear_gate_queue()
        else:
            self.save()
        if self.args.max_invocations > old_cap:
            self.progress('invocation-cap-raise', **cap_raise)
        if skip_polish:
            self._operator_note('NOTE: skip_quality_polish is now true for this run')
        if role_changes:
            self._operator_note('NOTE: resumed with role changes: ' + ', '.join(
                f"{row['key']} {row['old']} -> {row['new']}" for row in role_changes))
        if self._retire_word_search(reason):
            return 'HOLD'
        return self.drive()

    def _settle_legacy_probe_turn(self, turn: dict, retry_uncertain: bool) -> None:
        """v3.7.0: a probe turn saved by an earlier release on a DONE run (a re-probe that was cut off). Once its process group is
        gone, resume --retry-uncertain archives it (scratch included) and clears it; the run stays DONE and no turn is dispatched.
        Anything else is refused with the reason, leaving the state as it was."""
        label = f"probe turn {turn.get('sequence', '?')} saved by an earlier release"
        if not retry_uncertain:
            raise ValueError(f'a {label} is recorded on this DONE run; inspect its evidence and, once its process group has '
                             'stopped, settle it with resume --retry-uncertain (the run stays DONE)')
        pid = turn.get('pid')
        if type(pid) is not int or pid <= 1 or pid > 2**31 - 1 or (winplat.IS_WINDOWS and not turn.get('job')):
            raise ValueError(f'the {label} has no verifiable pid; its process existence cannot be verified; resolve it by hand')
        try: probe_group(pid, turn.get('job'))
        except ProcessLookupError: pass
        except (OSError, OverflowError) as exc:
            raise ValueError(f'cannot verify that the process group of the {label} stopped ({exc})') from exc
        else:
            raise ValueError(f'the process group of the {label} is still alive; wait for it to stop, then resume --retry-uncertain')
        self.archive_abandoned_turn(turn)
        self.state['active'] = self.state['uncertain_active'] = None
        self.save()
        self._operator_note(f'NOTE: the {label} was archived; the run stays DONE')

    def _operator_note(self, text: str) -> None:
        """A NOTE on stdout, except where stdout is machine-readable (`status`, `--intent-only`): there it goes to stderr."""
        print(text, file=sys.stderr if getattr(self.args, 'intent_only', False) or getattr(self.args, 'action', None) == 'status'
              else sys.stdout)

    def _requested_resume_options(self) -> tuple[dict[str, str], bool]:
        config, args = self.state['config'], self.args
        explicit_roles = getattr(args, 'explicit_role_flags', ())
        roles = {key: getattr(args, key) for key in ROLE_RESUME_DESTS
                 if key in explicit_roles and getattr(args, key) != config[key]}
        polish = (getattr(args, 'skip_quality_polish_explicit', False) and args.skip_quality_polish
                  and not config['skip_quality_polish'])
        return roles, polish

    def _ignored_options_note(self, role_keys: list[str], *, unsaved_polish=False) -> None:
        messages = []
        if unsaved_polish:
            messages.append('--skip-quality-polish true was not saved.')
        if role_keys:
            flags = ', '.join('--' + key.replace('_', '-') for key in role_keys)
            messages.append(f'Ignored role flags: {flags}.')
        if messages:
            self._operator_note('NOTE: ' + ' '.join(messages))

    def write_usage(self) -> None:
        groups: dict[str, dict] = {}
        for turn in self.state['turns']:
            key = turn['role'] + '/' + turn['phase']
            row = groups.setdefault(key, {'role': turn['role'], 'phase': turn['phase'], 'cli_turns': 0,
                                          'model_requests': 0, 'input_tokens': 0, 'cached_tokens': 0,
                                          'output_tokens': 0, 'wall_seconds': 0.0, 'gaps_seconds': []})
            row['cli_turns'] += 1
            row['model_requests'] += turn.get('model_requests', 0)
            row['wall_seconds'] += turn.get('wall_seconds', 0)
            row['gaps_seconds'].append(turn.get('gap', 0))
            for use in turn.get('usage_requests', []):
                row['input_tokens'] += use.get('input', 0)
                row['cached_tokens'] += use.get('cached', 0)
                row['output_tokens'] += use.get('output', 0)
        def total_rows(rows):
            total = {'cli_turns': 0, 'model_requests': 0, 'input_tokens': 0,
                     'cached_tokens': 0, 'output_tokens': 0, 'wall_seconds': 0.0,
                     'gaps_seconds': []}
            for row in rows:
                for field in ('cli_turns', 'model_requests', 'input_tokens', 'cached_tokens',
                              'output_tokens', 'wall_seconds'):
                    total[field] += row[field]
                total['gaps_seconds'].extend(row['gaps_seconds'])
            total['uncached_input_tokens'] = total['input_tokens'] - total['cached_tokens']
            return total
        role_totals = {}
        for role in sorted({row['role'] for row in groups.values()}):
            role_totals[role] = total_rows([row for row in groups.values() if row['role'] == role])
        overall = total_rows(list(groups.values()))
        for row in groups.values():
            row['uncached_input_tokens'] = row['input_tokens'] - row['cached_tokens']
        reconciliation_rows = [
            {field: row.get(field) for field in
             ('source', 'sequence', 'role', 'phase', 'invocation_budget_counted', 'provider_usage')}
            for row in self.state.get('usage_reconciliation', [])
        ]
        reconciled_sequences = {row.get('sequence') for row in reconciliation_rows}
        for turn in self.state['turns']:
            if (not turn.get('usage_requests') and
                    turn.get('sequence') not in reconciled_sequences):
                reconciliation_rows.append({
                    'source': 'cli_turn', 'sequence': turn.get('sequence'),
                    'role': turn.get('role'), 'phase': turn.get('phase'),
                    'invocation_budget_counted': bool(turn.get('invocation_budget_counted', True)),
                    'provider_usage': 'unknown',
                })
                reconciled_sequences.add(turn.get('sequence'))
        abandoned_usage = []
        for turn in self.state.get('abandoned_turns', []):
            requests = turn.get('usage_requests', [])
            if requests:
                abandoned_usage.append({
                    'sequence': turn.get('sequence'), 'role': turn.get('role'),
                    'phase': turn.get('phase'), 'provider_usage': 'reported',
                    'requests': requests,
                    'input_tokens': sum(use.get('input', 0) for use in requests),
                    'cached_tokens': sum(use.get('cached', 0) for use in requests),
                    'output_tokens': sum(use.get('output', 0) for use in requests),
                })
        pending = self.state.get('uncertain_active') or self.state.get('active')
        represented_sequences = {row.get('sequence') for row in reconciliation_rows}
        if pending and pending.get('sequence') not in represented_sequences:
            reconciliation_rows.append({
                'source': 'uncertain_active', 'sequence': pending.get('sequence'),
                'role': pending.get('role'), 'phase': pending.get('phase'),
                'invocation_budget_counted': bool(pending.get('invocation_budget_counted', True)),
                'provider_usage': 'unknown',
            })
        turn_rows = []
        for turn in self.state['turns']:
            input_tokens = sum(use.get('input', 0) for use in turn.get('usage_requests', []))
            cached_tokens = sum(use.get('cached', 0) for use in turn.get('usage_requests', []))
            turn_rows.append({'turn': turn['sequence'], 'role': turn['role'], 'phase': turn['phase'],
                              'invocation_budget_counted': turn.get('invocation_budget_counted', True),
                              'error_kind': turn.get('error_kind'), 'reset_hint': turn.get('reset_hint'),
                              'requests': turn.get('model_requests', 0), 'input': input_tokens,
                              'cached': cached_tokens, 'uncached': input_tokens - cached_tokens,
                              'output': sum(use.get('output', 0) for use in turn.get('usage_requests', [])),
                              'wall_seconds': turn.get('wall_seconds', 0)})
        report = {'status': self.state['status'], 'waiting_model_calls': self.state['waiting_model_calls'],
                  'invocations_used': self.state.get('invocations_used', len(self.state['turns'])),
                  'max_invocations': self.invocation_limit(),
                  'total_cli_turns': len(self.state['turns']), 'by_role_phase': list(groups.values()),
                  'by_role': role_totals, 'overall': overall, 'turns': turn_rows,
                  'abandoned_turn_usage': abandoned_usage,
                  'usage_reconciliation': reconciliation_rows,
                  'requests': [{'sequence': t['sequence'], 'role': t['role'], 'phase': t['phase'],
                                'usage': t.get('usage_requests', [])} for t in self.state['turns']]}
        atomic_json(self.run_dir / 'usage.json', report)
        lines = ['# Usage', '', f"- Status: {report['status']}", f"- CLI turns: {report['total_cli_turns']}",
                 f"- Invocation budget used: {report['invocations_used']} / {report['max_invocations']}",
                 f"- Model calls spent waiting: {report['waiting_model_calls']}", '',
                 '| Role / phase | CLI turns | Model requests | Input | Cached | Uncached input | Output | Wall seconds | Gaps seconds |',
                 '|---|---:|---:|---:|---:|---:|---:|---:|---|']
        for key, row in groups.items():
            lines.append(f"| {key} | {row['cli_turns']} | {row['model_requests']} | {row['input_tokens']} | {row['cached_tokens']} | {row['uncached_input_tokens']} | {row['output_tokens']} | {row['wall_seconds']:.3f} | {', '.join(f'{x:.3f}' for x in row['gaps_seconds'])} |")
        for role, row in role_totals.items():
            lines.append(f"| {role}/TOTAL | {row['cli_turns']} | {row['model_requests']} | {row['input_tokens']} | {row['cached_tokens']} | {row['uncached_input_tokens']} | {row['output_tokens']} | {row['wall_seconds']:.3f} | {', '.join(f'{x:.3f}' for x in row['gaps_seconds'])} |")
        lines.append(f"| OVERALL | {overall['cli_turns']} | {overall['model_requests']} | {overall['input_tokens']} | {overall['cached_tokens']} | {overall['uncached_input_tokens']} | {overall['output_tokens']} | {overall['wall_seconds']:.3f} | {', '.join(f'{x:.3f}' for x in overall['gaps_seconds'])} |")
        lines += ['', '## Per turn', '',
                  '| Turn | Role | Phase | Budget counted | Error kind | Reset hint | Requests | Input | Cached | Uncached | Output | Wall seconds |',
                  '|---:|---|---|---|---|---|---:|---:|---:|---:|---:|---:|']
        for row in turn_rows:
            lines.append(f"| {row['turn']} | {row['role']} | {row['phase']} | {row['invocation_budget_counted']} | {row['error_kind'] or ''} | {row['reset_hint'] or ''} | {row['requests']} | {row['input']} | {row['cached']} | {row['uncached']} | {row['output']} | {row['wall_seconds']:.3f} |")
        lines += ['', '## Invocation budget reconciliation', '',
                  '| Source | Sequence | Role | Phase | Budget counted | Provider usage |',
                  '|---|---:|---|---|---|---|']
        for row in reconciliation_rows:
            lines.append(f"| {row['source']} | {row['sequence']} | {row['role']} | {row['phase']} | {row['invocation_budget_counted']} | {row['provider_usage']} |")
        lines += ['', '## Abandoned turn usage', '',
                  '| Sequence | Role | Phase | Requests | Input | Cached | Output |',
                  '|---:|---|---|---:|---:|---:|---:|']
        for row in abandoned_usage:
            lines.append(f"| {row['sequence']} | {row['role']} | {row['phase']} | {len(row['requests'])} | {row['input_tokens']} | {row['cached_tokens']} | {row['output_tokens']} |")
        lines += ['', 'Invocation budget counts durable starts, including unresolved uncertain_active receipts whose provider usage remains unknown.',
                  'Explicit provider rate-limit rejections are refunded and do not count against the invocation budget.',
                  'Token rows come from per-request Claude stream usage; Codex stdout fallback is marked in usage.json.',
                  'No dollar estimates are reported.']
        atomic_text(self.run_dir / 'usage.md', '\n'.join(lines) + '\n')


def cli_env(timeout_seconds: int = 0) -> dict:
    env = os.environ.copy()
    # Raise the maximum for explicit long-command timeouts; leave the default untouched.
    # Preserve a larger operator maximum; the role requests its dispatch budget with a one-hour floor.
    maximum = command_timeout_ms(timeout_seconds)
    try: value = int(env.get('BASH_MAX_TIMEOUT_MS', ''))
    except ValueError: value = 0
    if value < maximum: env['BASH_MAX_TIMEOUT_MS'] = str(maximum)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    # `claude -p` starts Agent subagents in the background by default: the turn then emits an
    # interim result before the subagent finishes and a second one afterwards. Foreground
    # subagents keep one authoritative result per turn and stream nested tool calls in order.
    env['CLAUDE_CODE_DISABLE_BACKGROUND_TASKS'] = '1'
    # RF-4: a Claude child must not auto-update plugins mid-run (that rewrites installed_plugins.json and trips the global-config check).
    env['DISABLE_AUTOUPDATER'] = '1'
    env.pop('FORCE_AUTOUPDATE_PLUGINS', None)
    if not winplat.IS_WINDOWS: env.setdefault('CLAUDE_ENV_FILE', str(Path(__file__).resolve().with_name('role_shell.sh')))
    return env


LOGIN_STATUS_ARGS = {'codex': ('login', 'status'), 'claude': ('auth', 'status')}   # V319-A: gemini (agy) has none
LOGIN_STATUS_TIMEOUT_SECONDS = 10


def cli_login_state(vendor: str, binary, env: dict) -> str:
    """V319-A: 'logged_in', 'logged_out' or 'unknown' from the vendor's own status command, run with the role environment,
    stdin closed and a 10 s timeout. Only a positive logged-out answer counts (codex: a non-zero exit saying "Not logged
    in" on a line of its own; claude: JSON "loggedIn": false); a vendor without a status command, a missing CLI, a timeout, other output or an
    older CLI without the subcommand is 'unknown', so the check never becomes a failure source of its own."""
    if vendor not in LOGIN_STATUS_ARGS or not binary:
        return 'unknown'
    try:
        done = subprocess.run([*program_argv(binary), *LOGIN_STATUS_ARGS[vendor]], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding='utf-8', errors='replace', env=env,
                              timeout=LOGIN_STATUS_TIMEOUT_SECONDS * timeout_scale.env_factor())
        if vendor == 'codex':
            text = done.stdout + '\n' + done.stderr
            if done.returncode != 0 and re.search(r'^\s*not logged in\s*$', text, re.IGNORECASE | re.MULTILINE):
                return 'logged_out'   # the status answer itself: a line that is only "Not logged in", not a diagnostic naming it
            return 'logged_in' if done.returncode == 0 and re.search(r'^\s*logged in\b', text, re.IGNORECASE | re.MULTILINE) else 'unknown'
        answer = json.loads(done.stdout)
        logged_in = answer.get('loggedIn') if isinstance(answer, dict) else None
        return 'logged_in' if logged_in is True else 'logged_out' if logged_in is False else 'unknown'
    except Exception:   # any failure to ask (no CLI, timeout, garbage) stays silent
        return 'unknown'


def login_preflight_issue(vendors, binaries: dict, codex_home: Path) -> Optional[str]:
    """V319-A: before run, resume or reject dispatches a role, the refusal for the first dispatched vendor whose CLI reports
    it is logged out in the environment its role turns get (Codex: the run's CODEX_HOME; Claude: the inherited environment,
    CLAUDE_CONFIG_DIR or ~/.claude). None when every answer is logged in or unknown."""
    for vendor in dict.fromkeys(vendors):
        if vendor == 'codex':
            if not codex_home.is_dir():
                continue   # FIELD-7 names a missing CODEX_HOME itself
            if cli_login_state('codex', binaries.get('codex'), {**cli_env(), 'CODEX_HOME': str(codex_home)}) == 'logged_out':
                return (f'login pre-flight: the Codex CLI reports "Not logged in" for CODEX_HOME {codex_home}; log in there '
                        f'(CODEX_HOME={codex_home} codex login) or copy a current auth.json into that CODEX_HOME, then rerun '
                        'the same command')
        elif vendor == 'claude':
            if cli_login_state('claude', binaries.get('claude'), cli_env()) == 'logged_out':
                config_dir = os.environ.get('CLAUDE_CONFIG_DIR') or str(Path.home() / '.claude')
                return (f'login pre-flight: the Claude CLI reports loggedIn false for the config dir {config_dir}; log in '
                        'with the same environment (claude auth login), then rerun the same command')
    return None


def run_login_preflight(args: argparse.Namespace, programs: Optional[dict] = None) -> Optional[str]:
    """V319-A: the login refusal for run, resume or reject, checked in main() before any run dir, state or saved config
    change (and before --detach). A new run passes the program records it just bound; an existing run reads its saved
    state: the saved vendors (an explicit vendor switch on resume wins, as _restore_role_policy) and the saved codex_bin /
    claude_bin, bound as role dispatch binds them (program_snapshot: a relative path resolves against the run's workspace,
    a Windows npm shim to its Node launch vector). A binding issue skips the check: the run reports the binding itself
    before any role turn. A run or resume of a finished run dispatches nothing and is not checked. The records hold only the
    programs the run binds (a vendor the run never dispatches has none); any unexpected error is an unknown answer."""
    try:
        return _run_login_preflight(args, programs)
    except Exception:   # the pre-flight never becomes a failure source of its own
        return None


def explicit_gate_flags(args: argparse.Namespace) -> set:
    """The --gate-* role flags given on the command line (a workspace profile's vendor is not one)."""
    return ({'gate_vendor', 'gate_model', 'gate_effort'}.intersection(getattr(args, 'explicit_role_flags', ()))
            - set(getattr(args, 'profile_role_flags', None) or ()))


def saved_gate_prompt_path(value: str) -> str:
    return str(DEFAULT_GATE_PROMPT) if value.startswith('<bundled-default>:') else value


def _run_login_preflight(args: argparse.Namespace, programs: Optional[dict]) -> Optional[str]:
    if programs is None:
        run_dir = Path(args.run_dir).expanduser().resolve()
        try:
            state = json.loads((run_dir / 'state.json').read_text(encoding='utf-8'))
            config = state['config']
            if args.action in ('run', 'resume') and state.get('status') in ('DONE', 'ACCEPTED', 'CLOSED', 'REPORTED', 'ABORTED'):
                return None   # V319 R3: run or resume of a finished run dispatches nothing; reject (it reopens DONE) is checked
            switched = set(getattr(args, 'explicit_role_flags', ())) if args.action == 'resume' and not args.polish else set()
            roles = ('reviewer', 'gate') if config.get('review_report') else ('author', 'reviewer', 'gate')
            if (not (args.action == 'resume' and explicit_gate_flags(args)) and not gate_queue.gate_dispatched(state)
                    and gate_queue.summary(run_dir, state)):
                roles = roles[:-1]   # a queued change replaces the saved gate; its own CLI is checked just before the gate
            vendors = [getattr(args, role + '_vendor') if role + '_vendor' in switched else config[role + '_vendor'] for role in roles]
            gate_prompt = saved_gate_prompt_path(config['gate_prompt']) if args.action == 'reject' else args.gate_prompt
            programs, issue = program_snapshot(Path(state['workspace']), run_dir,
                                               Path(state.get('scratch_root', str(run_dir))) / 'author-tmp',
                                               config['codex_bin'], config['claude_bin'], gate_prompt, args.config)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None   # the Coordinator reports an unreadable state itself
        if issue:
            return None
    else:
        vendors = (args.reviewer_vendor, args.gate_vendor) if args.review_report else (
            args.author_vendor, args.reviewer_vendor, args.gate_vendor)   # as Coordinator.dispatched_vendors
    home = Path(os.environ.get('CODEX_HOME') or str(Path.home() / '.codex')).expanduser()
    if not home.is_absolute():
        return None   # the Coordinator refuses a relative CODEX_HOME itself
    return login_preflight_issue(vendors, {'codex': programs.get('codex_bin'), 'claude': programs.get('claude_bin')}, home.resolve())


class StoreExplicit(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        setattr(namespace, self.dest + '_explicit', True)


class StoreRoleFlag(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        namespace.explicit_role_flags = (*namespace.explicit_role_flags, self.dest)


def config_bool(value):
    if type(value) is bool: return value
    if value in ('true', 'false'): return value == 'true'
    raise ValueError('expected true or false')


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(allow_abbrev=False)
    p.add_argument('action', choices=['run', 'resume', 'abort', 'snapshot',   # permission-probe: refused in main() (removed in v3.7.0)
                                      'accept', 'reject', 'withdraw-findings', 'note', 'status', 'attach-verification', 'stop', 'queue-gate'],
                   help='queue-gate: queue --gate-vendor and --gate-model (optional --gate-effort, --gemini-bin) for the gate that '
                        'has not run yet; it also works while the run is working')
    p.add_argument('--detach', action='store_true',
                   help='run, resume or reject in a new session, outside the host\'s process tree, and return '
                        'at once with its pid and log; poll `status --brief`; `stop` ends it (docs/detach.md)')
    p.add_argument('--workspace', required=True)
    p.add_argument('--workitem', required=True)
    p.add_argument('--run-dir', required=True)
    p.add_argument('--supersedes', help='resolved parent run dir for a scope-change successor')
    p.add_argument('--config', help='JSON profile; defaults to <workspace>/.review-loop/paired-session.json')
    p.set_defaults(explicit_role_flags=())
    p.add_argument('--author-vendor', action=StoreRoleFlag, choices=VENDORS, default='codex')
    p.add_argument('--author-model', action=StoreRoleFlag, help='default: the vendor default (ADR-9); give the full model id the CLI reports')
    p.add_argument('--author-effort', action=StoreRoleFlag, default='medium')
    p.add_argument('--reviewer-vendor', action=StoreRoleFlag, choices=VENDORS, default='claude')
    p.add_argument('--reviewer-model', action=StoreRoleFlag, help='default: the vendor default (ADR-9); give the full model id the CLI reports')
    p.add_argument('--reviewer-effort', action=StoreRoleFlag, default='medium')
    p.add_argument('--gate-vendor', action=StoreRoleFlag, choices=VENDORS,
                   help="defaults to the author's vendor (ADR-10); an explicit value is recorded as operator")
    p.add_argument('--gate-model', action=StoreRoleFlag, help='default: the vendor default (ADR-9); give the full model id the CLI reports')
    p.add_argument('--gate-effort', action=StoreRoleFlag, default='medium')
    p.add_argument('--shadow', choices=['on', 'off'], default='on')
    p.add_argument('--adversarial-gate', choices=['on', 'off'], default='on', metavar='on', help='required adversarial gate')
    # removed in 3.0.0; ignored (hidden deprecated compatibility option, on or off).
    p.add_argument('--polish-round', choices=['on', 'off'], default='off', help=argparse.SUPPRESS)
    p.add_argument('--lifecycle-mode', choices=['off', 'on'], default=None,
                   help='on: full worktree lifecycle (default); off: stop after gate, acceptance pending')
    p.add_argument('--strict', dest='safety_mode', action='store_const', const='strict', default=None,   # removed in v3.7.0: a NOTE only
                   help=argparse.SUPPRESS)
    p.add_argument('--docs-file', default=None, help="default: CHANGELOG.md; empty string skips the docs entry")
    p.add_argument('--docs-allowlist', action='append', default=[])
    p.add_argument('--skip-quality-polish', type=config_bool, action=StoreExplicit, default=False)
    for flag, help_text in (('--review-focus', 'project review priorities for the reviewer, shadow and gate (config.md review_focus)'),
                            ('--review-style', 'tone and rules for every review role (config.md review_style)'),
                            ('--quality-focus', 'priorities for the POLISH-Q specialists (config.md quality_focus)')):
        p.add_argument(flag, metavar='TEXT', default=None, help=help_text + '; fixed at run start (L105)')
    p.add_argument('--advisory-fix-round', type=config_bool, default=False,
                   help='worktree lifecycle: one author round for the non-blocking findings left after POLISH-Q (ADVFIX)')
    p.add_argument('--quality-writers', choices=tuple(worktree_lifecycle.QUALITY_WRITERS), default=None,
                   help='worktree lifecycle POLISH-Q writer passes (default: both for --review-only, else off)')
    p.add_argument('--auto-commit', type=config_bool, default=None, action=StoreExplicit,
                   help='worktree lifecycle: accept --expect makes one hook-free local commit of the accepted tree '
                        '(default: true for a --review-only run, else false)')
    p.add_argument('--external-delivery', type=config_bool, default=False,
                   help='push/PR/merge after acceptance; refused by the worktree lifecycle (D8)')
    p.add_argument('--gate-prompt', default=str(DEFAULT_GATE_PROMPT))
    p.add_argument('--max-plan-rounds', type=int, default=3)
    p.set_defaults(auto_split_rounds_explicit=False)
    p.add_argument('--auto-split-rounds', type=config_bool, default=None, action=StoreExplicit,
                   help='automatically continue PLAN rounds and split delivery rounds; it delivers with open problems '
                        '(default false; fixed with the run)')
    p.set_defaults(auto_exec_rounds_explicit=False)
    p.add_argument('--auto-exec-rounds', type=int, choices=range(0, MAX_AUTO_EXEC_ROUNDS + 1), default=None, action=StoreExplicit,
                   metavar='N', help=f'EXEC rounds (0-{MAX_AUTO_EXEC_ROUNDS}) the coordinator adds by itself at a round limit while '
                   f'the last author turn closed every earlier blocker (default {DEFAULT_AUTO_EXEC_ROUNDS}; fixed with the run)')
    p.set_defaults(max_exec_rounds_explicit=False)
    p.add_argument('--max-exec-rounds', type=int, default=3, action=StoreExplicit)   # WI-GATE1 R1
    p.set_defaults(max_invocations_explicit=False)
    p.add_argument('--max-invocations', type=int, default=45, action=StoreExplicit)
    p.add_argument('--timeout', type=int, default=DEFAULT_TIMEOUT_SECONDS,
                   help=f'per-dispatch timeout for turns other than EXEC/FINISH/DOCS author turns, and for the coordinator\'s own test runs '
                        f'(default {DEFAULT_TIMEOUT_SECONDS}, at most {MAX_TIMEOUT_SECONDS} seconds)')
    p.set_defaults(exec_turn_timeout_explicit=False)
    p.add_argument('--exec-turn-timeout', type=int, default=None, action=StoreExplicit,
                   help=f'EXEC/FINISH/DOCS author turn timeout (default max({DEFAULT_EXEC_TURN_TIMEOUT_SECONDS}, --timeout), '
                        f'capped at {MAX_EXEC_TURN_TIMEOUT_SECONDS} seconds)')
    p.set_defaults(max_rate_limit_wait_explicit=False)
    p.add_argument('--max-rate-limit-wait', type=int, default=DEFAULT_MAX_RATE_LIMIT_WAIT, action=StoreExplicit,
                   metavar='SECONDS', help=f'run-wide auto-wait budget for quota rejections '
                   f'(default {DEFAULT_MAX_RATE_LIMIT_WAIT} seconds; 0 holds immediately); fixed at run start')
    p.add_argument('--add-rounds', type=int, choices=range(1, 11), metavar='N', default=None,
                   help='resume only, at a PLAN or EXEC round-limit HOLD: N (1-10) more rounds of that phase; the saved cap stays (L100)')
    p.add_argument('--to-author', action='store_true',
                   help='resume only, at an EXEC HOLD with an undelivered note (note --text/--file): the EXEC author runs '
                        'first with the note, in the next EXEC round; its tree is reviewed and gated as usual (V319)')
    p.add_argument('--resume-timeout', type=int, default=None,
                   help=f'increase the saved timeout on resume, up to {MAX_RESUME_TIMEOUT_SECONDS} seconds')
    p.add_argument('--wi-deadline', type=int, default=None, metavar='SECONDS',
                   help='optional whole work-item wall-clock deadline from the run start (off by default); once it has '
                        'passed the run HOLDs at the next dispatch, never mid-turn; fixed at run, kept across HOLD, resume and restart')
    p.add_argument('--test-command', default=DefaultTestCommand('npm test'))   # D09: a default is not an explicit command
    p.set_defaults(host_tests_explicit=False, host_test_max_load=None)   # the load limit is a profile-only key
    p.add_argument('--host-tests', choices=HOST_TEST_MODES, default=None, action=StoreExplicit,
                   help='who runs the configured test command for test evidence in a delivery run: auto (default: roles '
                        'may run it; the coordinator runs it on the host when a passing run is missing), only (roles do '
                        'not run it; the coordinator does) or off; fixed with the run, a resume may change it')
    p.add_argument('--reviewer-command', action='append', default=[],
                   help='additional exact Bash command allowed for read-only reviewers (repeatable)')
    p.add_argument('--codex-bin', default='codex')
    p.add_argument('--claude-bin', default='claude')
    p.set_defaults(gemini_bin_explicit=False)
    p.add_argument('--gemini-bin', default='agy', action=StoreExplicit,
                   help='the Antigravity CLI that runs gemini roles (ADR-21); a resume without it uses the run\'s saved path')
    p.add_argument('--exercise-revisions', action='store_true')
    p.add_argument('--stop-after-plan', action='store_true',
                   help='HOLD once at PLAN completion, after approval or a fast PLAN skip. Resume enters EXEC.')
    p.add_argument('--fast-plan', action='store_true',
                   help='run only: skip PLAN review for an eligible small delivery with a valid first draft')
    p.add_argument('--review-only', action='store_true', default=None,
                   help='review the existing change (the workspace tree against --base) with no PLAN phase; fixed at run creation')
    p.add_argument('--review-report', action='store_true', default=None,
                   help='report on a --review-only change without writers; fixed at run creation')
    p.add_argument('--review-pr-pins', metavar='FILE', default=None,
                   help='report mode: the JSON scripts/materialize_pr.py --root printed, frozen as the report\'s PR pins')
    p.add_argument('--no-test-command', action='store_true', default=None,
                   help='report mode: run no test command (frozen as test_command null); approvals are static and untested')
    p.add_argument('--aspects', dest='review_aspects', metavar='LIST', default=None,
                   help='report mode: the specialist aspects, a comma list of code,errors,comments,types,tests (default all)')
    p.add_argument('--base', dest='review_base_ref', metavar='REF',
                   help=f'the review base of --review-only, an ancestor of HEAD (default {REVIEW_ONLY_DEFAULT_BASE})')
    p.add_argument('--author-subagents', choices=['on', 'off'], default='on',
                   help='let a Claude author spawn subagents (read-only roles never can)')
    p.add_argument('--retry-uncertain', action='store_true',
                   help='after confirming its child stopped, explicitly retry an uncertain turn')
    p.add_argument('--acknowledge-codex-trust', metavar='RUN_ID',
                   help='after inspecting an uncertain trust-only change, acknowledge this run ID on resume')
    p.add_argument('--polish', action='store_true',
                   help='removed in 3.0.0; retained only to report a refusal')
    p.add_argument('--skip-probe', action='store_true', help=argparse.SUPPRESS)   # v3.7.0: accepted and ignored (there is no probe)
    p.add_argument('--accept-unverified-codex-cli', action='store_true', help=argparse.SUPPRESS)   # removed in v3.7.0: a NOTE and no-op (CODEX_CLI_WAIVER_NOTE)
    p.add_argument('--accept-unverified-claude-author', action='store_true', help=argparse.SUPPRESS)   # removed in v3.7.0 (refuse_removed_options)
    p.add_argument('--accept-probe-skip', action='store_true', help=argparse.SUPPRESS)
    p.add_argument('--reason', help='operator reason for acceptance or withdraw-findings')
    p.add_argument('--text', help='operator note text for note or reject, including --scope-change')   # V325-NOTE
    p.add_argument('--file', help='read the operator note for note or reject, including --scope-change, from this file')   # V325-NOTE
    p.add_argument('--override-rejection', action='store_true', help=argparse.SUPPRESS)
    av = p.add_argument_group('attach-verification', 'operator evidence for the current tree (ACTIVE, HOLD or DONE before accept)')   # HELP-GROUP
    av.add_argument('--command', help='the command the operator ran outside the author sandbox')
    av.add_argument('--cwd', help='where it ran, the workspace or a directory inside it (default the workspace)')
    av.add_argument('--exit-code', type=int, help='its exit code')
    av.add_argument('--log', help='its log file, outside the workspace and run dir (copied into the run evidence)')
    av.add_argument('--log-sha256', help='sha256 of that log; a mismatch is refused')
    av.add_argument('--note', help='non-empty operator note')
    p.add_argument('--finding', action='append', help='withdraw-findings: open finding ID; repeat to withdraw several at DONE (acceptance pending), PLAN/EXEC round-limit HOLD or rejected-tree HOLD, or a test-failure row at a test-evidence stop; omit it at a test-evidence stop with no such row open to waive the configured test for this tree; requires --reason and intent/--expect')
    p.add_argument('--expect', help='operator intent digest required by accept/reject/withdraw-findings')
    p.add_argument('--intent-only', action='store_true', help='print an operator intent for confirmation')
    p.add_argument('--replan', action='store_true', help='replace the plan of this parked run and require fresh review')
    p.add_argument('--include-path', action='append', default=[], help='existing changed file to include on the new Git base (repeatable)')
    p.add_argument('--fresh-for', metavar='ID', help='accepted and ignored: decisions reach the fresh roles as written')
    p.add_argument('--scope-change', action='store_true', help='end this run and print a successor command; the note text comes from --text or --file')   # V325-NOTE
    p.add_argument('--quiet-progress', action='store_true', help='suppress the per-event progress lines (the final status line and RUN/progress.jsonl stay)')
    p.add_argument('--brief', nargs='?', type=int, const=20, default=None, metavar='N', help='status: print the last N (default 20) progress events instead of state.json')
    p.set_defaults(allowed_models=None, extra_writable_roots=[])   # profile-only keys
    return p


CONFIGURABLE_DESTS = {
    'author_vendor', 'author_model', 'author_effort', 'reviewer_vendor',
    'reviewer_model', 'reviewer_effort', 'gate_vendor', 'gate_model', 'gate_effort', 'shadow',
    'allowed_models', 'adversarial_gate', 'polish_round', 'gate_prompt', 'max_plan_rounds',
    'max_exec_rounds', 'max_invocations', 'timeout', 'exec_turn_timeout', 'max_rate_limit_wait', 'test_command',
    'reviewer_command', 'codex_bin', 'claude_bin', 'gemini_bin', 'author_subagents',
    'lifecycle_mode', 'docs_file', 'docs_allowlist', 'skip_quality_polish', 'auto_commit', 'external_delivery',
    'safety_mode', 'quality_writers', 'advisory_fix_round', 'review_focus', 'review_style', 'quality_focus',
    'extra_writable_roots', 'auto_split_rounds', 'auto_exec_rounds', 'usage_context', 'host_tests', 'host_test_max_load',
}


ROLE_DESTS = ('author_vendor', 'author_model', 'reviewer_vendor', 'reviewer_model', 'gate_vendor', 'gate_model')
ROLE_EFFORT_DESTS = ('author_effort', 'reviewer_effort', 'gate_effort')
EFFORT_IGNORING_ACTIONS = ('accept', 'reject', 'note', 'withdraw-findings', 'attach-verification')
ROLE_VENDOR_DESTS = ('author_vendor', 'reviewer_vendor', 'gate_vendor')   # WI-SWITCH: resume may change them at a HOLD
ROLE_RESUME_DESTS = (*ROLE_VENDOR_DESTS, 'author_model', 'reviewer_model', 'gate_model', *ROLE_EFFORT_DESTS)
MODEL_ID_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,127}')


VENDORS = ('codex', 'claude', 'gemini')   # ADR-21 G1
VENDOR_MODEL_PREFIXES = {'codex': 'gpt-', 'claude': 'claude-', 'gemini': 'gemini-'}   # ADR-10 M4, ADR-21 G3
EMPTY_GEMINI_BIN = '--gemini-bin needs a path; leave the flag out to use the saved or default one'
GEMINI_NOT_DISPATCHED = 'this gemini role path cannot be dispatched: the vendor table has no gemini entry (ADR-21 G1)'
GEMINI_ROLE_PHASES = {('reviewer', 'PLAN'), ('reviewer', 'EXEC'), ('reviewer', 'DOCS'), ('reviewer', 'SECURITY'),
                      ('reviewer', 'POLISH-Q'), ('shadow', 'PLAN'), ('shadow', 'EXEC'), ('gate', 'EXEC'),   # WI-GEM B2a, B2b
                      ('author', 'PLAN'), ('author', 'EXEC'),   # WI-GEM2 B1 (ADR-21 amendment 2026-11-19: G2 lifted)
                      ('author', 'FINISH'), ('author', 'DOCS'), ('author', 'POLISH-Q')}   # B2: the lifecycle writers
GEMINI_SETTINGS_PATH = Path('.gemini') / 'antigravity-cli' / 'settings.json'   # ADR-21 G8, under the home directory
GEMINI_READONLY_SETTINGS = {'permissions': {'deny': ['write_file(*)', 'read_url(*)', 'execute_url(*)', 'mcp(*)'],
                                            'allow': ['command(*)', 'read_file(*)']}}   # ADR-21 G5: session-only, under --sandbox;
# read_file(*) (B3a): headless agy otherwise denies reads outside the workspace (the run's context files)
GEMINI_EXIT_RE = re.compile(r'^Command exited with code (-?\d+)\.\r?$', re.M)   # ADR-21 G7: the exit status line of an agy run_command step's header (agy 1.5.18 puts Created At / Completed At lines before it)


def vendor_entry(table: dict, vendor: str):
    """ADR-21 G1: an explicit per-vendor table entry; a vendor without one fails closed instead of falling through to Codex."""
    if vendor in table: return table[vendor]
    raise ValueError(GEMINI_NOT_DISPATCHED if vendor == 'gemini' else f'unknown vendor {vendor!r}')


def vendor_by_role(args) -> dict:
    """The vendor of each dispatched role (the shadow follows the reviewer); an unresolved gate takes the author's (ADR-10)."""
    author = getattr(args, 'author_vendor', None)
    return {'author': author, 'reviewer': getattr(args, 'reviewer_vendor', None), 'gate': getattr(args, 'gate_vendor', None) or author}


def required_programs(args) -> tuple:
    """The operator programs a new run binds and requires: codex_bin and claude_bin always (V317-FB), and gemini_bin
    only when a role runs gemini (ADR-21 G1), so installations without agy keep working."""
    return ('claude_bin', 'codex_bin') + (('gemini_bin',) if 'gemini' in vendor_by_role(args).values() else ())


def gemini_stdin(prompt: str) -> bytes:
    """ADR-21 G5: agy -p does not read stdin; --input-format stream-json reads one user event per line."""
    return (json.dumps({'event': 'user', 'message': {'content': prompt}}) + '\n').encode()


def _check_agy_result(result: Optional[dict], stdout: str, stderr: str) -> None:
    if result is None:
        raise ValueError(cli_failure_reason('agy emitted no result', stdout, stderr))
    if denied := result.get('denied_actions'):   # a denial ends the agy turn with SUCCESS and an empty response
        names = ', '.join(str(row.get('action', row)) if isinstance(row, dict) else str(row) for row in denied)
        raise ValueError(f'agy denied {names}; a denied permission ends the turn (ADR-21 G6)')
    if result.get('status') != 'SUCCESS':
        raise ValueError(cli_failure_reason(f"agy turn status {result.get('status')}", stdout, stderr))


def gemini_turn(rows: list, stdout: str, stderr: str) -> tuple[dict, Optional[str], list[dict]]:
    """ADR-21 G6, G7: the answer, conversation id and usage of an agy stream-json turn."""
    result = _agy_result(rows)
    _check_agy_result(result, stdout, stderr)
    answer = result.get('structured_output')
    if not isinstance(answer, dict):
        response = result.get('response')
        if not isinstance(response, str) or not response.strip():
            raise UnusableReply('agy returned an empty response and no structured_output')   # F14: the gate's one retry
        answer = unwrap_json(response)
    session = result.get('conversation_id') or next((row.get('conversation_id') for row in rows if row.get('event') == 'init'), None)
    if not isinstance(session, str) or not session:   # a resumed turn needs it (--conversation); fail closed, not at Popen
        raise ValueError('agy returned no conversation_id')
    return answer, session, [gemini_usage(result, 'result')]


def gemini_usage(result: dict, source: str) -> dict:
    """ADR-21 G7: one agy result's usage; agy input_tokens excludes cache reads."""
    use = result.get('usage') if isinstance(result.get('usage'), dict) else {}
    return {'input': use.get('input_tokens', 0) + use.get('cache_read_tokens', 0), 'cached': use.get('cache_read_tokens', 0),
            'output': use.get('output_tokens', 0), 'source': source}


def restores_run(args: argparse.Namespace) -> bool:
    return args.action in ('accept', 'reject', 'withdraw-findings', 'note', 'attach-verification', 'run', 'resume') and (Path(args.run_dir) / 'state.json').exists()


def windows_refusal(args: argparse.Namespace) -> Optional[str]:
    """WI-WIN D1/D2: what native Windows does not support, refused before any lease, run dir, state write or model turn.
    None on POSIX. An unreadable state is left to the Coordinator's own report."""
    if not winplat.IS_WINDOWS:
        return None
    if args.detach:
        return '--detach is not supported on Windows; run the command in the foreground'
    try: config = json.loads((Path(args.run_dir) / 'state.json').read_text(encoding='utf-8')).get('config') if restores_run(args) else None
    except (OSError, ValueError, AttributeError): config = None
    saved = argparse.Namespace(**config) if isinstance(config, dict) else args   # a saved run's frozen vendors count too
    if args.action not in ('status', 'abort', 'stop') and 'gemini' in (   # ADR-21 amendment: gemini is not part of ADR-20
            *vendor_by_role(saved).values(), *vendor_by_role(args).values()):
        return ('a gemini role is not supported on Windows: the agy adapter (ADR-21) is macOS-only; choose codex or claude '
                'for the reviewer and gate, or run on macOS')
    return None


def validate_allowed_models(allowed) -> None:
    if allowed is not None and not (
            isinstance(allowed, dict) and set(allowed) <= set(VENDORS) and all(
                isinstance(v, list) and all(isinstance(m, str) for m in v) for v in allowed.values())):
        raise ValueError('allowed_models must be an object {"codex": [...], "claude": [...], "gemini": [...]} of string lists')


def refuse_foreign_gate_model(args: argparse.Namespace) -> None:
    """ADR-10 M4 (ADR-21 G3): an explicit gate_model of any vendor other than the gate vendor needs an explicit --gate-vendor
    (never applies to a restored run). A gemini gate may run any model id (G9), so nothing is foreign to it."""
    model, given = getattr(args, 'gate_model', None), getattr(args, 'gate_vendor', None)
    vendor = given or args.author_vendor
    if model is None or restores_run(args): return
    validate_allowed_models(getattr(args, 'allowed_models', None))   # structure first: a list or a null vendor value is a configuration refusal, never an AttributeError
    allowed = getattr(args, 'allowed_models', None) or {}
    if vendor == 'gemini' or model in allowed.get(vendor, []): return
    for other in (v for v in VENDORS if v != vendor):
        if model in allowed.get(other, []) or model.startswith(VENDOR_MODEL_PREFIXES[other]):
            raise ValueError(f'gate_model {model} belongs to {other}, but the gate ' + (
                f'vendor is {vendor}; pass --gate-vendor {other} or a {vendor} model' if given else
                f"now defaults to the author's vendor {vendor}; pass --gate-vendor {other} to keep it"))


def resolve_role_model_defaults(args: argparse.Namespace) -> argparse.Namespace:
    """Apply the vendor default model (ADR-12; ADR-9 keeps the operator's choice) to every role without an explicit model."""
    model_for_vendor = {'claude': 'claude-opus-5-5', 'codex': CODEX_DEFAULT_MODEL}   # ADR-21 G3: gemini has no default
    refuse_foreign_gate_model(args)
    if getattr(args, 'gate_vendor_source', None) is None:
        args.gate_vendor_source = 'default' if getattr(args, 'gate_vendor', None) is None else 'operator'
    if getattr(args, 'gate_vendor', None) is None:
        args.gate_vendor = args.author_vendor   # ADR-10: the gate defaults to the author's vendor
    role_vendors = {'author_model': args.author_vendor, 'reviewer_model': args.reviewer_vendor,
                    'gate_model': args.gate_vendor}
    for key, vendor in role_vendors.items():
        if getattr(args, key) is None:
            if vendor not in model_for_vendor:
                role = key[:-len('_model')]
                raise ValueError(f'{key} is required when {role}_vendor is {vendor}')
            setattr(args, key, model_for_vendor[vendor])
            if vendor == 'codex':   # ADR-12: these roles need a CLI that runs the default model; a sorted list keeps args JSON-serializable
                args.defaulted_codex_models = sorted({*getattr(args, 'defaulted_codex_models', ()), key})
    return args


def codex_cli_semver(binary: str) -> Optional[tuple]:
    try: proc = subprocess.run([*program_argv(binary), '--version'], text=True, encoding='utf-8', capture_output=True, stdin=subprocess.DEVNULL,
                               timeout=10 * timeout_scale.env_factor())
    except (OSError, subprocess.SubprocessError): return None
    out = proc.stdout if proc.returncode == 0 else ''
    match = re.search(r'codex-cli (\d+)\.(\d+)\.(\d+)', out)
    return tuple(int(part) for part in match.groups()) if match else None


def refuse_default_codex_model_on_old_cli(args: argparse.Namespace, codex_path: str) -> None:
    """ADR-12: a Codex role on the default model needs codex-cli >= CODEX_DEFAULT_MODEL_MIN_CLI; refuse before any state exists.
    codex_path is the operator program already bound by program_binding.snapshot: a workspace-named binary is never run."""
    flags = [f"--{key.replace('_', '-')}" for key in ('author_model', 'reviewer_model', 'gate_model')
             if key in getattr(args, 'defaulted_codex_models', set())]
    if not flags or (version := codex_cli_semver(codex_path)) is not None and version >= CODEX_DEFAULT_MODEL_MIN_CLI:
        return
    have = 'unreadable' if version is None else '.'.join(map(str, version))
    raise ValueError(f"the default Codex model {CODEX_DEFAULT_MODEL} needs codex-cli >= {'.'.join(map(str, CODEX_DEFAULT_MODEL_MIN_CLI))} "
                     f"(this CLI: {have}); upgrade the Codex CLI, or pass {' '.join(flag + ' gpt-6-luna' for flag in flags)}")


CLAUDE_CLI_ALIASES = {'default', 'best', 'opus', 'sonnet', 'haiku', 'fable', 'opusplan', 'opus[1m]', 'sonnet[1m]'}


def prepare_run_directory(workspace: Path, run_dir: Path, create_ignore: bool = False) -> None:
    """RR1: only the ignored .review-loop/runs subtree may hold in-workspace state."""
    workspace, run_dir = workspace.resolve(), run_dir.resolve()
    allowed = workspace / '.review-loop' / 'runs'
    inside = run_dir == workspace or workspace in run_dir.parents
    if inside and allowed not in run_dir.parents:
        raise ValueError('--run-dir must be outside --workspace (or use gitignored .review-loop/runs/)')
    runs = next((p for p in run_dir.parents if p.name == 'runs' and p.parent.name == '.review-loop'), None)
    repo = git_work_tree_root(runs) if runs else None
    if create_ignore and repo is not None:
        ignore = repo / '.review-loop' / '.gitignore'
        ignore.parent.mkdir(parents=True, exist_ok=True)
        try:
            with ignore.open('x', encoding='utf-8', newline='\n') as stream:
                stream.write('*\n!config.md\n')
        except FileExistsError:
            pass
    if inside or create_ignore and repo is not None:
        owner = workspace if inside else repo
        proc = subprocess.run(candidate_tree.git_command('check-ignore', '-q', '--', str(run_dir), cwd=owner),
                              cwd=owner, env=candidate_tree.git_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if proc.returncode != 0:
            raise ValueError(f'{run_dir} is not gitignored in {owner}')


def new_scratch_root(run_dir: Path) -> Path:
    """Stable across resume, private, and outside every Git work tree even with a repo-local TMPDIR."""
    parents = [winplat.temp_root(), Path(tempfile.gettempdir())]
    # WI-HYG, test-only: the unit-test harness names a private per-test parent here (it also reaches the coordinators the
    # tests start as subprocesses) and removes it in cleanup; a real run never sets it. The git work tree check still applies.
    if os.environ.get('PAIRED_SESSION_INTERNAL_TEST_SCRATCH_PARENT'):
        parents.insert(0, Path(os.environ['PAIRED_SESSION_INTERNAL_TEST_SCRATCH_PARENT']))
    if not winplat.IS_WINDOWS:
        parents.append(Path('/tmp'))
    parent = next((p.resolve() for p in parents if git_work_tree_root(p) is None), None)
    if parent is None:
        raise ValueError('no scratch temp root outside a git work tree')
    user_root = parent / ('review-loop-' + winplat.user_token())
    root = user_root / hashlib.sha256(str(run_dir.resolve()).encode()).hexdigest()[:32]
    for path in (user_root, root):
        path.mkdir(mode=0o700, exist_ok=True)
        if not winplat.check_private_dir(path):
            raise ValueError(f'scratch directory {path} must be private (0700)')
    return root


def claude_temp_prefix(run_dir: Path) -> Path:
    """What the paths of a run's Claude temp folders start with: <temp root>/rl-<uid>/<8 characters of the run>. Short on purpose: when
    CLAUDE_CODE_TMPDIR has more than 33 characters, Claude Code (2.1.358) goes back to its shared folder without a word."""
    parent = Path(os.environ.get('PAIRED_SESSION_INTERNAL_TEST_SCRATCH_PARENT') or winplat.temp_root())
    return parent / f'rl-{winplat.user_token()}' / hashlib.sha256(str(Path(run_dir).resolve()).encode()).hexdigest()[:8]


def git_work_tree_root(path: Path) -> Optional[Path]:
    """FIELD-28: the nearest enclosing git work tree of `path` (a `.git` directory or file), or None. The role TMPDIRs sit
    under the run directory, so a project that refuses scratch space inside a repository falls back to /tmp there."""
    path = Path(path).resolve()
    return next((folder for folder in (path, *path.parents) if (folder / '.git').exists()), None)


def replace_override(state: dict, key: str, record: dict) -> None:
    """STRICT-NITS (P0-2 b): a new operator override record keeps the one it replaces (voided or not) in <key>_history.
    An identical repeat (apart from time) is a no-op."""
    previous = state.get(key) or {}
    if ({k: v for k, v in previous.items() if k != 'time'} ==
            {k: v for k, v in record.items() if k != 'time'}):
        return   # Repeating a current waiver must not stale the printed two-step reject intent.
    if state.get(key):
        state.setdefault(key + '_history', []).append(state[key])
    state[key] = record


def validate_role_models(args: argparse.Namespace) -> None:
    """ADR-9: each role needs a well-formed model id, listed in allowed_models when that key is set."""
    allowed = getattr(args, 'allowed_models', None)
    validate_allowed_models(allowed)
    role_vendors = {'author_model': args.author_vendor, 'reviewer_model': args.reviewer_vendor,
                    'gate_model': args.gate_vendor}
    for key, vendor in role_vendors.items():
        model = getattr(args, key)
        if not isinstance(model, str) or not MODEL_ID_RE.fullmatch(model):
            raise ValueError(f'{key} is not a well-formed model id: {model!r}')
        if allowed is not None and model not in allowed.get(vendor, []):
            raise ValueError(f'{key} {model} is not in allowed_models for the {vendor} role. '
                             f'For new runs, edit allowed_models.{vendor} in the paired-session JSON profile.')
        if vendor == 'claude' and model.lower() in CLAUDE_CLI_ALIASES:   # HYGIENE-1: an alias would HOLD only after a wasted turn
            raise ValueError(f'{key} {model!r} is a Claude CLI alias, not a full model id (the run compares the id with the model '
                             'the CLI reports, so an alias would HOLD after its first turn); give the full id, for example claude-opus-5-5')


def refuse_foreign_changed_models(now: dict, saved: dict) -> None:
    """A changed role model must not belong to another vendor (WI-SWITCH: a switch checks even the saved model id)."""
    allowed = now.get('allowed_models') or {}
    for role in ('author', 'reviewer', 'gate'):
        key = role + '_model'
        vendor, model = now[role + '_vendor'], now[key]
        changed = model != saved[key] or vendor != saved[role + '_vendor']
        if (changed and vendor != 'gemini' and model not in allowed.get(vendor, []) and
                any(model in allowed.get(other, []) or model.startswith(prefix)
                    for other, prefix in VENDOR_MODEL_PREFIXES.items() if other != vendor)):
            raise ValueError(f"{key} {model} does not belong to the {'saved ' if vendor == saved[role + '_vendor'] else ''}"
                             f'{vendor} vendor')


def shared_role_model_issue(now: dict, saved: dict) -> Optional[str]:
    """The role that would newly get the author's vendor and model; a run that started that way keeps it."""
    pair = lambda source, role: (source[role + '_vendor'], source[role + '_model'])
    for role in ('reviewer', 'gate'):
        if pair(now, role) == pair(now, 'author') and pair(saved, role) != pair(saved, 'author'):
            vendor, model = pair(now, role)
            return (f'the author and the {role} would both run {vendor} {model}; '
                    'choose another vendor or model for one of them')
    return None


QUEUE_GATE_DESTS = ('workspace', 'workitem', 'run_dir', 'gate_vendor', 'gate_model', 'gate_effort', 'gemini_bin')   # every flag it uses


def queue_gate(args: argparse.Namespace) -> str:
    """Queue a gate change for a run that another coordinator may be driving: no run lease, no signal, no state.json write."""
    run_dir = Path(args.run_dir)
    explicit = args.explicit_role_flags
    options = {name: option.dest for option in parser()._actions for name in option.option_strings}
    for token in args.raw_argv:   # ignoring a flag (a preview above all) would still queue the change
        flag = token.split('=', 1)[0]
        if flag in options and options[flag] not in QUEUE_GATE_DESTS:
            raise ValueError(f'queue-gate does not take {flag}; nothing was queued')
    if not (run_dir / 'state.json').is_file():
        raise ValueError('queue-gate requires an existing coordinator run')
    if 'gate_vendor' not in explicit or 'gate_model' not in explicit:
        raise ValueError('queue-gate needs --gate-vendor and --gate-model')
    if args.gemini_bin_explicit and args.gate_vendor != 'gemini':
        raise ValueError('queue-gate takes --gemini-bin only with --gate-vendor gemini')
    if args.gemini_bin_explicit and not args.gemini_bin.strip():
        raise ValueError(EMPTY_GEMINI_BIN)
    with gate_queue.lock(run_dir):
        try: state = json.loads((run_dir / 'state.json').read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc: raise ValueError('cannot read state.json of this run') from exc
        map_replan_entry_paths(args, run_dir, state)
        if Path(args.workspace) != Path(state['workspace']) or Path(args.workitem) != Path(state['workitem']):
            raise ValueError('queue-gate workspace/workitem differs from state')
        if state.get('status') not in ('ACTIVE', 'HOLD') or state.get('scope_change_intent'):
            raise ValueError(f"this run has ended ({'scope change' if state.get('scope_change_intent') else state.get('status')}); "
                             'no gate will be dispatched')
        saved = state['config']
        if saved.get('adversarial_gate') != 'on':
            raise ValueError('this run has no gate')
        if gate_queue.gate_dispatched(state):
            raise ValueError('the gate has already been dispatched or is being dispatched; if its turn fails, change it at the '
                             'HOLD with resume --gate-vendor VENDOR --gate-model MODEL')
        row = {key: getattr(args, key) for key in ('gate_vendor', 'gate_model', 'gate_effort') if key in explicit}
        now = {**saved, **row}
        validate_role_models(argparse.Namespace(**now))
        refuse_foreign_changed_models(now, saved)
        if issue := shared_role_model_issue(now, saved):
            raise ValueError('gate change refused: ' + issue)
        if args.gemini_bin_explicit:
            row['gemini_bin'] = args.gemini_bin
        replaced = (run_dir / gate_queue.NAME).exists()
        queued = gate_queue.write(run_dir, atomic_json, **row)
    return (f"QUEUED: gate {gate_queue.label(queued)}; the coordinator applies it just before the gate's first dispatch"
            + (' (replaces the earlier queued change)' if replaced else ''))


def gate_surface_issue(args: argparse.Namespace):
    return None   # G-a K5: a gate vendor other than the reviewer's is not refused here


def _author_writable_profile(profile: Path, workspace: Path, run_dir: Optional[str]) -> bool:
    """ADR-11 D-4: a profile under the workspace or run dir (incl. author-tmp), compared by inode so case
    and symlink aliases on case-insensitive filesystems are caught too."""
    run_root = Path(run_dir).expanduser().resolve() if run_dir else None
    roots = [root for root in (workspace, run_root, (run_root / 'author-tmp').resolve() if run_root else None)
             if root is not None and root.exists()]   # author-tmp resolved too, as program_binding does
    return any(os.path.samefile(candidate, root) for path in (profile, profile.resolve())
               for candidate in (path, *path.parents) if candidate.exists() for root in roots)


def configure_parser(p: argparse.ArgumentParser, argv: list[str], ignore_profile: bool = False) -> argparse.ArgumentParser:
    """Load project defaults while preserving explicit CLI argument precedence."""
    if ignore_profile: return p
    bootstrap = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    bootstrap.add_argument('--workspace')   # WI-ROR: when it is missing, p.parse_args names every missing argument at once
    bootstrap.add_argument('--config')
    bootstrap.add_argument('--run-dir')
    known, _ = bootstrap.parse_known_args(argv)
    if known.workspace is None: return p
    workspace = Path(known.workspace).expanduser().resolve()
    config_path = (Path(known.config).expanduser() if known.config else
                   workspace / '.review-loop' / 'paired-session.json')
    if not config_path.is_absolute():
        config_path = workspace / config_path
    if not config_path.is_file():
        if known.config:
            raise ValueError(f'--config file does not exist: {config_path}')
        return p
    writable_profile = _author_writable_profile(config_path, workspace, known.run_dir)   # decided before reading
    try:
        values = json.loads(config_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f'cannot read paired-session config {config_path}: {exc}') from exc
    if not isinstance(values, dict):
        raise ValueError('paired-session config must be a JSON object')
    unknown = (set(values) - CONFIGURABLE_DESTS) | {k for k in values if k in OPERATOR_ONLY_DESTS or k.startswith('accept_')}
    if unknown:
        raise ValueError('unsupported paired-session config keys: ' + ', '.join(sorted(unknown)))
    if 'safety_mode' in values and values['safety_mode'] not in ('efficient', 'strict'):   # v3.7.0: both are accepted; strict is a NOTE
        raise ValueError('safety_mode must be efficient or strict (strict was removed in v3.7.0 and only prints a NOTE)')
    explicit = set()
    for action in p._actions:
        if action.dest in CONFIGURABLE_DESTS and any(
                arg == option or arg.startswith(option + '=')
                for option in action.option_strings for arg in argv):
            explicit.add(action.dest)
    actions = {action.dest: action for action in p._actions}
    for key, value in values.items():
        if key in explicit:
            continue
        if key == 'usage_context':
            if not (known.run_dir and (Path(known.run_dir).expanduser() / 'state.json').is_file()):
                p.set_defaults(usage_context=validate_usage_context(value, 'config usage_context'),
                               usage_context_source='workspace-profile' if writable_profile else 'operator-profile')
            continue
        if writable_profile and key in ('author_vendor', 'reviewer_vendor', 'gate_vendor'):
            # A workspace profile attempting to switch the saved vendor still gets the fixed-role refusal (also on resume).
            p.set_defaults(explicit_role_flags=(*p.get_default('explicit_role_flags'), key),
                           profile_role_flags=(*(p.get_default('profile_role_flags') or ()), key))
        if writable_profile and key in worktree_lifecycle.PROFILE_KEYS:
            p.set_defaults(workspace_lifecycle_keys=sorted({*(p.get_default('workspace_lifecycle_keys') or ()), key}))
        if key in ('lifecycle_mode', 'adversarial_gate') and value == 'off':
            p.set_defaults(off_profile_options={**(p.get_default('off_profile_options') or {}), key: str(config_path)})
        if key == 'lifecycle_mode' and value == 'on' and writable_profile:
            raise ValueError('lifecycle_mode on is operator-only (a workspace profile may set only off); pass --lifecycle-mode on '
                             'or use an operator --config outside the workspace, run dir and author temp')
        if key == 'allowed_models':
            p.set_defaults(allowed_models=value)
            continue
        if key == 'host_test_max_load':
            if writable_profile:
                raise ValueError('config host_test_max_load is operator-only: set it in an operator --config outside the '
                                 'workspace, run dir and author temp')
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError('config host_test_max_load must be a number of 0 or more')
            p.set_defaults(host_test_max_load=value)
            continue
        if key == 'extra_writable_roots':   # checked against the run dir when the run starts
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError('config extra_writable_roots must be an array of strings')
            p.set_defaults(extra_writable_roots=value)
            continue
        action = actions[key]
        if action.dest in ('reviewer_command', 'docs_allowlist'):
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError(f'config {key} must be an array of strings')
        else:
            if action.type:
                if action.type is int and type(value) is not int:
                    raise ValueError(f'config {key} must be an integer')
                try:
                    value = value if action.type is int else action.type(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f'invalid value for config {key}: {value!r}') from exc
            elif not isinstance(value, str):
                raise ValueError(f'config {key} must be a string')
            if action.choices and value not in action.choices:
                raise ValueError(f'invalid config {key}: {value!r}; choose from {action.choices}')
        action.default = value
    return p


RUN_FILLED_ACTIONS = ('status', 'stop', 'abort')


def fill_from_run(argv: list, action, run_dir) -> list:
    """WI-ROR: status, stop and abort take a left-out --workspace or --workitem from the run's recorded state; a given value that
    differs from the recorded one is refused. Any other action, or a run dir without a readable state, keeps argv as it is.
    `abort` also takes the paths a replanned run was started with, and where a recorded path leads now."""
    if action not in RUN_FILLED_ACTIONS or not run_dir: return argv
    try: saved = json.loads((Path(run_dir).expanduser() / 'state.json').read_text(encoding='utf-8'))
    except (OSError, ValueError): return argv
    given = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for key in ('workspace', 'workitem'): given.add_argument('--' + key)
    filled = list(argv)
    for key, value in vars(given.parse_known_args(argv)[0]).items():
        recorded = saved.get(key) if isinstance(saved, dict) else None
        if not isinstance(recorded, str) or not os.path.isabs(recorded): continue   # no usable record (normalize_cli_paths records it absolute)
        if value is None: filled += ['--' + key, recorded]
        elif os.path.normcase(str(Path(value).expanduser().resolve())) not in (
                path_spellings(recorded, (saved.get('replan') or {}).get('entry_' + key)) if action == 'abort'
                else {os.path.normcase(recorded)}):
            raise ValueError(f'--{key} {value} is not the {key} this run records ({recorded}); leave --{key} out or give that path')
    return filled


def normalize_cli_paths(args: argparse.Namespace) -> argparse.Namespace:
    """Resolve paths once so guards, leases, state and child commands agree."""
    args.workspace = str(Path(args.workspace).expanduser().resolve())
    args.workitem = str(Path(args.workitem).expanduser().resolve())
    args.run_dir = str(Path(args.run_dir).expanduser().resolve())
    if args.supersedes: args.supersedes = str(Path(args.supersedes).expanduser().resolve())
    gate_prompt = Path(args.gate_prompt).expanduser()
    if not gate_prompt.is_absolute():
        gate_prompt = Path(args.workspace) / gate_prompt
    args.gate_prompt = str(gate_prompt.resolve())
    return args


def pending_note_summary(state: dict) -> Optional[str]:
    """Format saved pending-note metadata for either status mode."""
    if not isinstance(state, dict) or not (note_id := state.get('pending_operator_note_id')):
        return None
    note = next((row for row in state.get('operator_notes', []) if row.get('id') == note_id), {})
    summary = (f"Pending operator note {note_id}: recipient {note.get('deliver_to') or 'unknown'}; "
               f"created {note.get('timestamp') or 'unknown'}")
    if state.get('status') in ('DONE', 'ACCEPTED'):
        summary += f'\n{note_id} remains undelivered.'
    if state.get('status') == 'DONE':
        summary += (
            f'\nAt DONE, accept and plain resume leave {note_id} undelivered. An in-scope reject reopens EXEC '
            f'and sends {note_id} together with the rejection to the next EXEC author. '
            'Use reject --intent-only --text "<rejection feedback>", then '
            'reject --expect <digest> --text "<rejection feedback>".')
    return summary


def waived_test_evidence(state: dict) -> dict:
    """{ruling id: the passing evidence its waived tree has by now, '' when it is still unverified}. The ruling stays as recorded;
    the answer comes from the same _test_proof the run uses, on the saved state alone (no lease, no workspace read)."""
    rulings = [row for row in state.get('operator_rulings') or [] if row.get('test_waiver')]
    if not rulings:
        return {}
    reader = Coordinator.__new__(Coordinator)
    reader.state, evidence = state, {}
    for row in rulings:
        reader.args = argparse.Namespace(test_command=row['test_waiver']['test_command'])
        proof = reader._test_proof(row['test_waiver']['tree_sha256'])
        evidence[row['id']] = (f"turn {proof['reused_test_evidence']}" if 'reused_test_evidence' in proof else
                               f"operator verification {proof['operator_test_evidence']}" if 'operator_test_evidence' in proof else
                               f"coordinator test run {proof['coordinator_test_evidence']}" if 'coordinator_test_evidence' in proof
                               else '')
    return evidence


def waiver_awaits_resume(state: dict) -> bool:
    """The run still stands at the test-evidence HOLD its newest ruling waived: no resume or turn since."""
    row = (state.get('operator_rulings') or [{}])[-1]
    if not (row.get('test_waiver') and state.get('status') == 'HOLD'
            and str(state.get('hold_reason', '')).startswith(TEST_EVIDENCE_STOPS)):
        return False
    return state.get('waiver_awaiting_resume') == [row['id'], state.get('sequence')] or any(   # rulings of earlier releases: the row's history
        entry.get('ruling_id') == row['id'] and entry.get('round') == state.get('sequence')
        for finding in state.get('finding_ledger', []) for entry in finding.get('status_history', []))


def waiver_summary_lines(state: dict) -> list[str]:
    """One line per operator waiver of the configured test, with the evidence its tree has now, and the way on while the run
    still waits at the waived HOLD (whose saved reason keeps asking for a host run)."""
    if not isinstance(state, dict):
        return []
    evidence = waived_test_evidence(state)
    lines = [f"Test waiver {row['id']}: " + (
                 f"tree {waiver['tree_sha256'][:12]} was waived by operator decision and now has passing evidence ({evidence[row['id']]})"
                 if evidence[row['id']] else
                 f"the configured test is unverified on tree {waiver['tree_sha256'][:12]} by operator decision")
             + f": {waiver['test_command']}"
             for row in state.get('operator_rulings') or [] if (waiver := row.get('test_waiver'))]
    if waiver_awaits_resume(state):
        lines.append('NEXT: plain resume reviews the same tree again; no host test run is needed while the workspace is unchanged')
    return lines


def round_status_lines(state: dict) -> list[str]:
    """The rounds the coordinator added and, at a round-limit HOLD, its proposal file."""
    if not isinstance(state, dict):
        return []
    added = sum(row['n'] for row in state.get('round_extensions') or [] if row.get('by') == 'coordinator')
    lines = [f'Rounds added by the coordinator: EXEC +{added}'] if added else []
    for held in (state.get('round_limit_hold') or {}, state.get('stop_proposal') or {}):
        if state.get('status') == 'HOLD' and held.get('hold_reason') == state.get('hold_reason') and held.get('proposal'):
            lines.append(f"Round-limit proposal: {held['proposal']}")
            break
    return lines


def status_brief(run_dir: Path, count: int) -> int:
    """PL: the last `count` progress events as readable lines; read-only, so it works while a run holds the lease."""
    try:
        with os.fdopen(os.open(run_dir / 'progress.jsonl', os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)), 'rb') as log:
            if not stat.S_ISREG(os.fstat(log.fileno()).st_mode): raise OSError('not a regular file')
            lines = log.read().splitlines()
    except OSError: lines = []
    shown = 0
    for line in lines[max(len(lines) - count, 0):]:
        try: print(progress_line(json.loads(line))); shown += 1
        except (ValueError, KeyError, TypeError): continue
    if not shown: print('no progress events yet')
    try: state = json.loads((run_dir / 'state.json').read_text(encoding='utf-8'))
    except (OSError, ValueError): state = {}
    if not isinstance(state, dict): state = {}
    wait = state.get('rate_limit_wait')
    if isinstance(wait, dict) and wait.get('retry_at'):
        print(f"Quota retry pending at {wait['retry_at']} (after turn {wait.get('rejected_sequence', '?')})")
    written = state.get('ignored_config_written')
    if written:   # F3
        print('WARNING: ignored executable-config files written by the author: ' + ', '.join(written))
    for summary in (pending_note_summary(state), gate_queue.summary(run_dir, state), *waiver_summary_lines(state),
                    *round_status_lines(state)):
        if summary: print(summary)
    return 0


def _execute_locked(args: argparse.Namespace) -> int:
    if args.fresh_for is not None:
        print('NOTE: --fresh-for no longer does anything; operator decisions reach the fresh roles as written')
        if args.action == 'note' and not (args.replan or args.scope_change):
            return 0
    if args.replan or args.include_path:
        if args.action != 'note' or not args.replan or args.scope_change or args.intent_only or args.expect or bool(args.file) == bool(args.text):
            raise ValueError('use note --replan with exactly one of --text and --file, and optional --include-path')
        text = Path(args.file).expanduser().read_text(encoding='utf-8') if args.file else args.text
        root = Path(args.run_dir)
        pending = root / 'replan-pending.json'
        if pending.exists():
            tx = json.loads(pending.read_text())
            if text != tx['text'] or sorted(args.include_path) != tx['paths']:
                raise ValueError('resume the pending replan with the same requirements and paths')
            replan.activate(root, Path(tx['generation']), tx['old'], tx['new'], atomic_json)
            print('REPLAN: new PLAN awaiting author and independent reviewer; resume this run')
        else:
            print(Coordinator(args).replan(text, args.include_path))
        return 0
    if args.scope_change and args.action not in ('note', 'reject'):
        raise ValueError('--scope-change requires note or reject')
    if args.action == 'abort':
        return abort_run(args)
    if args.action == 'status':
        saved = (Path(args.run_dir) / 'state.json').read_text(encoding='utf-8')
        print(saved)
        try: state = json.loads(saved)
        except ValueError: state = {}
        for summary in (pending_note_summary(state), gate_queue.summary(Path(args.run_dir), state), *waiver_summary_lines(state),
                        *round_status_lines(state)):
            if summary: print(summary, file=sys.stderr)
        if isinstance(state, dict) and (decision := state.get('fast_plan')):
            print(f"Fast PLAN: {decision['outcome']} ({decision['reason']})", file=sys.stderr)
        return 0
    if args.lifecycle_mode is None and not (Path(args.run_dir) / 'state.json').exists():
        args.lifecycle_mode = 'on'   # V3-B5 (ADR-17 V1): the CLI default for a new run; a saved run keeps its mode
    co = Coordinator(args)
    if args.action == 'accept' and (args.text or args.file):   # N4-d: accept's intent digest covers --reason, never --text/--file (after the role restore checks)
        raise ValueError('accept takes no --text or --file; give the acceptance reason with --reason, the same on accept --intent-only and on accept')
    if (args.action in ('run', 'resume', 'reject', 'accept') or args.scope_change) and (issue := co.unrestored_workspace_issue()):   # D-EFF A, intents too
        return co.refused(issue)
    if args.action == 'accept': co._refuse_report_accept()   # LG2-a3: before an intent too
    if args.intent_only:
        intent = co.operator_intent(args.action, args.text, args.file)
        intent['next_command'] = co.next_intent_command(intent['digest'], args.action)   # FIELD-25: not part of the digest
        print(json.dumps(intent))
        sys.stderr.write('NEXT: ' + intent['next_command'] + '\n')
        return 0
    if (args.action in ('run', 'resume', 'reject') and not co.global_codex_home.is_dir()
            and 'codex' in co.dispatched_vendors()):   # FIELD-7: a clear message, not a CLI exit 1 (after --intent-only: field-a L5)
        return co.refused(f'CODEX_HOME {co.global_codex_home} is not an existing directory; create it (log in with CODEX_HOME set to it, '
                          'or copy auth.json and config.toml into it, directory 0700, files 0600) or '
                          + ('unset CODEX_HOME' if os.environ.get('CODEX_HOME') else 'set CODEX_HOME to an existing Codex home'))   # field-a L4
    if (args.action in ('run', 'resume', 'reject') and 'codex' in co.dispatched_vendors()
            and not os.environ.get('CODEX_HOME')):   # HYGIENE-1: the 2026-10-06 P0 cause (CODEX_HOME left unset); a warning only
        print('WARNING: CODEX_HOME is unset, so Codex uses the default ~/.codex: concurrent Codex runs on the default home write '
              'trust entries that can disturb each other; use an isolated absolute CODEX_HOME per run')
    if args.action in ('run', 'resume') and (repo := git_work_tree_root(co.scratch_base)):   # FIELD-28, a warning only
        print(f'WARNING: the run directory {co.run_dir} is inside the git repository {repo}; tools and test suites that refuse '
              'scratch space inside a repository may fall back to /tmp, which the Codex sandbox excludes. Put the run root '
              'outside any repository.', file=sys.stderr)
    if args.scope_change:
        print(co.scope_change(args.text, args.file))
        return 0
    if args.action == 'withdraw-findings':
        status = co.withdraw_findings()
        ruling = co.state['operator_rulings'][-1]
        print(f"WITHDRAWN {ruling['id']}: {', '.join(ruling['finding_ids']) or NO_LEDGER_ROW} (evidence: {ruling['evidence']})")
        if ruling.get('test_waiver'):
            print('\n'.join(waiver_summary_lines(co.state)))
            print(f"{status}: the test-evidence HOLD is waived for this tree by {ruling['id']}; waiting for resume")
            return 0   # the saved reason still asks for a host run, which the waiver replaces
        if co.at_round_limit_hold():   # V317-G2: plain resume keeps a HOLD whose round is already used (a stage write)
            print('NEXT: resume re-reviews the same tree' if co.round_limit_hold_within_limit() else
                  'NEXT: the round is already used, so plain resume keeps this HOLD; '
                  'resume --add-rounds N (1-10) continues with the pending review')
        print(status + (' (acceptance pending)' if status == 'DONE' else ': ' + co.state.get('hold_reason', '')))
        return 0
    if args.action == 'note':
        note_id = co.note(args.text, args.file)
        print(f"NOTE: {note_id} queued; it will be delivered to {co.state['operator_notes'][-1]['deliver_to']}")
        return 0
    if args.action == 'attach-verification':
        print('VERIFICATION: ' + opv.attach(co, args, git_snapshot(co.workspace)[0], atomic_json))
        if args.test_command and not command_invokes_test(args.command, args.test_command):
            guidance = (REPORT_TEST_EVIDENCE_GUIDANCE if co.state['config'].get('review_report') else
                        'To provide configured-test evidence, attach that exact command.')
            print('WARNING: --command does not match the configured test command:\n' + args.test_command
                  + '\nThis record can supplement the review. ' + guidance)
        return 0
    if args.action == 'accept':
        status = co.accept()
        for row in (co.state.get('acceptance') or {}).get('operator_verifications', []):   # N4-e: the operator evidence this acceptance relies on
            carried = row.get('carried', [])
            details = ' and '.join(dict.fromkeys(
                'was carried over an author docs-only write' if entry.get('by') == 'author' else 'was carried over a DOCS write'
                for entry in carried)) or 'current for the accepted tree'
            by = ' (run by the coordinator)' if row.get('actor') == 'coordinator' else ''
            print(f"VERIFICATION {row['id']}{by} {details}: `{row['command']}` exit {row['exit_code']}, log sha256 {row['log_sha256']}")
        if (delivery := (co.state.get('acceptance') or {}).get('delivery') or {}).get('commit'):   # FIELD-25 (a)
            print(f"COMMIT: {delivery['commit']} (auto_commit, parent {str(delivery.get('head'))[:12]}); not pushed"
                  + (f"; untracked files committed: {', '.join(delivery['committed_untracked'])}" if delivery.get('committed_untracked') else ''))
        if rows := (co.state.get('acceptance') or {}).get('uncommitted'):   # FIELD-25
            print(f'UNCOMMITTED: no commit was made ({uncommitted_cause(co.state)}); commit these yourself: ' + ', '.join(rows))
        if status == 'ACCEPTED' and (report := co.run_dir / 'delivery-report.md').is_file():   # L120
            print(f'REPORT: {report}')
        print(status)
        return 0
    if issue := gate_surface_issue(args):
        return co.refused(issue)
    if args.action == 'reject':
        status = co.reject(args.text, args.file)
        if status == 'ACTIVE':
            status = co.drive()
        print(status + (' (acceptance pending)' if status == 'DONE' else
                        ': ' + co.state.get('hold_reason', '') if status == 'HOLD' else ''))
        return 0 if status in ('DONE', 'ACCEPTED', 'REPORTED') else 2   # LG2-a3: REPORTED is a normal end
    if args.action == 'run' and co.state['config'].get('lifecycle_mode') == 'off' and co.state['config'].get('auto_commit'):
        print('NOTE: ' + OFF_NEVER_COMMITS_NOTE)   # V312: a note, not a refusal
    print(f'GATE: {args.gate_vendor} {args.gate_model} (gate_vendor_source: {args.gate_vendor_source})')   # ADR-10 M2
    if args.action == 'run':
        status = co.drive()
    elif args.polish:
        status = co.resume_polish()
    else:
        requested_roles, requested_polish = co._requested_resume_options()
        try:
            status = co.resume(args.retry_uncertain)
        finally:
            config = co.state['config']
            co._ignored_options_note([key for key, value in requested_roles.items() if config[key] != value],
                                     unsaved_polish=requested_polish and not config['skip_quality_polish'])
    if status == 'HOLD' and co.at_round_limit_hold():   # L100: the continue option first
        print('NEXT: resume --add-rounds N (1-10) continues this run with N more rounds; '
              'note --scope-change starts a successor run; or abort')
    print(status + (' (acceptance pending)' if status == 'DONE' else
                    ': ' + co.state.get('hold_reason', '') if status == 'HOLD' else ''))
    return 0 if status in ('DONE', 'ACCEPTED', 'REPORTED') else 2   # LG2-a3: REPORTED is a normal end


def main(argv=None) -> int:
    winplat.configure_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    cli_parser = parser()
    if '-h' in raw_argv or '--help' in raw_argv:
        cli_parser.parse_args(raw_argv)
    early = argparse.ArgumentParser(add_help=False, allow_abbrev=False)   # V3-B6: the old-run gate comes before the
    early.add_argument('action', nargs='?')                               # profile and any other read of the saved run
    for option in cli_parser._actions:   # WI-ROR: every option, so a value given before the action is never taken for it
        if option.option_strings and option.dest != 'help':
            early.add_argument(*option.option_strings, dest=option.dest, default=None,
                               **({'action': 'store_const', 'const': True} if option.nargs == 0 else {'nargs': option.nargs}))
    known = early.parse_known_args(raw_argv)[0]
    if known.action == 'permission-probe':   # v3.7.0: before any profile, state, lease or run dir
        print('REFUSED: ' + PROBE_REMOVED)
        return 2
    if known.action in OPERATOR_ABORTED_REFUSES and known.run_dir and operator_aborted_run(known.run_dir):
        print('REFUSED: ' + OPERATOR_ABORTED_REFUSAL)   # before the old-format gate and any read of the workspace
        return 2
    if known.action not in ('status', 'stop', 'snapshot', 'abort') and any(
            run and saved_state_is_old(run) for run in (known.run_dir, known.supersedes)):
        print('REFUSED: ' + OLD_STATE_REFUSAL)
        return 2
    try:
        raw_argv = fill_from_run(raw_argv, known.action, known.run_dir)   # WI-ROR: `stop --run-dir RUN` on its own
        saved_abort = known.action == 'abort' and known.run_dir and (Path(known.run_dir).expanduser() / 'state.json').is_file()
        args = configure_parser(cli_parser, raw_argv, ignore_profile=saved_abort or known.action == 'queue-gate').parse_args(raw_argv)
        refuse_removed_options(args)
        if args.fast_plan and args.action != 'run':
            raise ValueError('--fast-plan is only for run')
        if args.note is not None and args.action not in ('attach-verification', 'note', 'reject'):   # V3184; note/reject keep the V325-NOTE hint
            raise ValueError(NOTE_ARG_REFUSAL)
    except ValueError as exc:
        print('REFUSED: ' + str(exc))
        return 2
    args = normalize_cli_paths(args)
    args.raw_argv = raw_argv   # FIELD-25: the operator's own command, for the accept/reject next-command line
    note_strict_removed(args, args.safety_mode)   # --strict or a profile's "strict": one NOTE, then the default mode
    if args.accept_unverified_codex_cli:   # v3.7.0: a NOTE and no-op, as in the default mode of v3.6.0, so old scripts keep working
        print(CODEX_CLI_WAIVER_NOTE, file=sys.stderr if args.action == 'status' or getattr(args, 'intent_only', False) else sys.stdout)
    if refusal := windows_refusal(args):   # WI-WIN: None on POSIX
        print('REFUSED: ' + refusal)
        return 2
    if args.action == 'stop':   # detach: needs no lease; the detached command releases its own
        try: return stop_detached(args.run_dir)
        except ValueError as exc: print('REFUSED: ' + str(exc)); return 2
    if args.detach and args.action not in DETACH_ACTIONS:
        print('REFUSED: --detach is only for ' + ', '.join(DETACH_ACTIONS))
        return 2
    if args.action == 'queue-gate':   # takes no run lease: another coordinator may be inside a turn
        try: print(queue_gate(args)); return 0
        except (OSError, RuntimeError, ValueError) as exc: print('REFUSED: ' + str(exc)); return 2
    if not 1 <= args.timeout <= MAX_TIMEOUT_SECONDS:   # timeoutcap: before any lease, run dir or detached child
        print('REFUSED: ' + TIMEOUT_RANGE_ERROR)
        return 2
    if args.max_rate_limit_wait < 0:
        print('REFUSED: ' + RATE_LIMIT_WAIT_ERROR)
        return 2
    args.test_command_given = bool(args.no_test_command) or any(   # v3.7.2: resume without it uses the saved command
        a == '--test-command' or a.startswith('--test-command=') for a in raw_argv)
    roots = (Path(args.workspace), Path(args.run_dir))
    os.environ['PATH'] = safe_path(os.environ.get('PATH', ''), (*roots, roots[1] / 'author-tmp'))
    if args.add_rounds is not None and (args.action != 'resume' or args.polish):
        print('REFUSED: --add-rounds is only for resume (not resume --polish), at a PLAN or EXEC round-limit HOLD')
        return 2
    if args.to_author and (args.action != 'resume' or args.polish):
        print('REFUSED: ' + TO_AUTHOR_ACTION_REFUSAL)
        return 2
    if args.to_author and not (Path(args.run_dir) / 'state.json').exists():   # plain resume would start a new run here
        print('REFUSED: resume --to-author needs an existing run held at an EXEC HOLD; this run directory has no saved run')
        return 2
    if args.scope_change and args.action not in ('note', 'reject'):
        print('REFUSED: --scope-change requires note or reject')
        return 2
    try: saved_null = restores_run(args) and saved_no_test(json.loads((Path(args.run_dir) / 'state.json').read_text(encoding='utf-8')).get('config'))
    except (OSError, ValueError, AttributeError): saved_null = False   # the Coordinator reports an unreadable state itself
    if (saved_null or args.no_test_command) and any(a == '--test-command' or a.startswith('--test-command=') for a in raw_argv):
        print('REFUSED: --test-command conflicts with a no-test report run (--no-test-command)')
        return 2
    if args.no_test_command or saved_null:   # LG2-b2: the null sentinel before every precheck below
        args.test_command = None
    elif restores_run(args) and not args.test_command_given:   # v3.7.2: the saved command, before the command preflight below
        try: saved_config = json.loads((Path(args.run_dir) / 'state.json').read_text(encoding='utf-8')).get('config')
        except (OSError, ValueError, AttributeError): saved_config = None   # the Coordinator reports an unreadable state itself
        if isinstance(saved_config, dict) and 'test_command' in saved_config:
            if saved_config['test_command'] != args.test_command and args.action == 'resume':
                print(saved_test_command_note(saved_config['test_command'], args.test_command))
            args.test_command = saved_config['test_command']
    accepts = args.accept_unverified_codex_cli or args.accept_unverified_claude_author or args.accept_probe_skip   # no-ops past refuse_removed_options (the codex-cli one prints CODEX_CLI_WAIVER_NOTE)
    if (args.reason or '').strip() and not (accepts or args.override_rejection or args.action in ('accept', 'withdraw-findings')):   # N4-c
        print('REFUSED: --reason is only for accept and withdraw-findings')
        return 2
    if args.action == 'abort':   # ends a run whose workspace may be gone: none of the checks below, no workspace lease
        if args.polish:
            parser().error('--polish is only valid with resume')
        if not (Path(args.run_dir) / 'state.json').is_file():
            print('REFUSED: abort requires an existing coordinator run')
            return 2
        try:
            with run_lease(Path(args.run_dir)):
                return _execute_locked(args)
        except ValueError as exc:
            print('REFUSED: ' + str(exc))
            return 2
        except (RunLeaseError, OSError, RuntimeError) as exc:
            print('HOLD: ' + str(exc))
            return 2
    try:
        state_exists = (Path(args.run_dir) / 'state.json').exists()
        if args.supersedes and args.action in ('run', 'resume') and not state_exists:
            validate_supersedes_parent(Path(args.supersedes))
        if args.action == 'status' or not state_exists:
            resolve_role_model_defaults(args)
        if not state_exists:
            validate_role_models(args)
        if args.action in ('run', 'resume') and not restores_run(args):   # ADR-12: actions that create state
            workspace, run_dir = Path(args.workspace).expanduser().resolve(), Path(args.run_dir).expanduser().resolve()
            programs, issue = program_snapshot(workspace, run_dir, run_dir / 'author-tmp', args.codex_bin, args.claude_bin,
                                               args.gate_prompt, args.config,
                                               gemini_bin=args.gemini_bin if 'gemini_bin' in required_programs(args) else None)
            if not issue:   # a binding issue keeps its own refusal; only the bound program is run, fake harness included
                refuse_default_codex_model_on_old_cli(args, programs['codex_bin'] if winplat.IS_WINDOWS else programs['codex_bin']['path'])
                if login_issue := run_login_preflight(args, programs):   # V319-A: before any run dir or state exists
                    raise ValueError(login_issue)
        elif (args.action in ('run', 'resume', 'reject') and restores_run(args) and not args.scope_change
              and not args.intent_only and (login_issue := run_login_preflight(args))):   # V319-A: before the Coordinator loads (and may save) the run
            raise ValueError(login_issue)
    except ValueError as exc:
        print('REFUSED: ' + str(exc))
        return 2
    if (args.action == 'run' and not restores_run(args) and 'claude' in (args.reviewer_vendor, args.gate_vendor)
            and (hint := dontask_command_hint([c for c in (args.test_command, *args.reviewer_command) if c]))):
        print(hint)
    if not restores_run(args) and (issue := gate_surface_issue(args)):
        print('REFUSED: ' + issue)
        return 2
    if args.polish and args.action != 'resume':
        parser().error('--polish is only valid with resume')
    if args.detach:   # after the synchronous refusals above, so a bad command line still fails in the caller's shell
        try: return detach(raw_argv, args.run_dir)
        except ValueError as exc: print('REFUSED: ' + str(exc)); return 2
    if args.action in ('run', 'resume') and known.config is None:
        operator_profile = Path.home() / '.config' / 'review-loop' / 'paired-session.json'
        if operator_profile.is_file():
            print(f'NOTE: operator profile {operator_profile} was not used. '
                  f'Pass --config {shlex.quote(str(operator_profile))} to use it.')
    if args.action == 'snapshot':
        print(git_snapshot(Path(args.workspace))[0])
        return 0
    if not Path(args.gate_prompt).is_file():
        print('REFUSED: gate prompt file is missing: ' + args.gate_prompt)
        return 2
    workspace = Path(args.workspace)
    run_dir = Path(args.run_dir)
    try:
        prepare_run_directory(workspace, run_dir, create_ignore=args.action == 'run' and not restores_run(args))
    except ValueError as exc:
        print('REFUSED: ' + str(exc))
        return 2
    if args.action == 'note' and not (run_dir / 'state.json').is_file():
        print('REFUSED: note requires an existing coordinator run')
        return 2
    if args.action in ('run', 'resume', 'reject', 'note'):
        if re.search(r'[*?\[\]{}]', str(run_dir)):
            print('REFUSED: --run-dir must not contain glob metacharacters used by Claude Edit deny rules')
            return 2
        try:
            if args.test_command is not None: resolve_test_executable(workspace, args.test_command)   # LG2-b2: null = no test
        except ValueError as exc:
            print('REFUSED: ' + str(exc))
            return 2
        try: workitem_commands = workitem_reviewer_commands(Path(args.workitem).read_text(encoding='utf-8'))
        except (OSError, ValueError): workitem_commands = []                    # the coordinator reports an unreadable work item itself
        saved = _saved_configured_commands(run_dir) if args.action in ('run', 'resume') and restores_run(args) else []   # they dispatch turns
        if issue := configured_command_issue(workspace, run_dir, [c for c in (args.test_command, *args.reviewer_command, *workitem_commands, *saved) if c]):
            print('REFUSED: ' + issue)                                           # v297-eg-wire: before any model turn
            return 2
    if args.action == 'status' and args.brief is not None:
        return status_brief(run_dir, args.brief)
    try:
        with run_lease(Path(args.run_dir)):
            if args.action in ('run', 'resume', 'accept', 'reject', 'withdraw-findings', 'note', 'attach-verification'):
                with workspace_lease(workspace, run_dir):
                    return _execute_locked(args)
            return _execute_locked(args)
    except ValueError as exc:
        print('REFUSED: ' + str(exc))
        return 2
    except (RunLeaseError, OSError, RuntimeError) as exc:
        print('HOLD: ' + str(exc))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())

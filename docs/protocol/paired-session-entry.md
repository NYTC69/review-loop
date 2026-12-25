# Paired-session entry (shared contract)

Both paired-session entry skills (`skills/paired-session/SKILL.md` for Claude Code,
`.agents/skills/paired-session/SKILL.md` for Codex) load this file through the
`entry-paired-session` stage, which leaves out the three route sections below; a
route's stage adds its section (`docs/protocol/loading.md`). It holds every rule the two hosts share. The host
skill adds its host rules, for example run-directory paths, shell form, how a
long coordinator command runs and is stopped, and the exit
codes of its own setup steps; a host rule is more specific and wins. Use the
paired-session coordinator shipped with this plugin. The coordinator owns reviewer
dispatch and limits.

## Entry and failure handling

How this skill was entered decides failure handling (stage A = everything before
the first command that runs `bin/paired-session`):
- Default entry (a review-loop, review-pr or code-quality-loop handoff with the
  `entry` key absent) and explicit entry (an `entry: paired-session` handoff from
  any of those entries, or the user asked for paired-session) fail alike: the
  legacy workflow was removed in v2.13.0, so nothing falls back. A failed stage A
  check is reported back as `stage A failure: <reason>` and refuses, except the
  host skill's long-command execution failure, which is reported as HOLD with the
  reason. Print refusals with the handing-off entry's own name (`review-loop`,
  `review-pr` or `code-quality-loop`) as
  `<entry>: paired-session entry refused (<reason>)`.
- Every host setup step before the first coordinator command (loading this
  contract, creating the run directory, writing `WORKITEM.md`, resolving the
  plugin) belongs to stage A. If one fails or is denied, stop and report
  `stage A failure: <reason>`. Do not retry in another location or improvise,
  and never start or continue another workflow from this skill (no legacy
  session file, lock or evidence snapshot).
- From the first `bin/paired-session` command on, every refusal or HOLD is
  reported verbatim and never falls back to legacy.

## Stage A checks

On every entry, first check the host and the CLIs. Supported hosts are macOS
(`uname -s` is `Darwin`) and native Windows (under Git Bash, which Claude Code's
Bash tool uses there, `uname -s` starts with `MINGW64_NT-` or `MSYS_NT-`;
in PowerShell `$env:OS -eq 'Windows_NT'`). Any other host, Linux and
WSL (`uname -s` is `Linux`) included, is refused with
`<entry>: paired-session needs macOS or native Windows; Linux (WSL included) and other hosts are not supported` (`<entry>` is the
handing-off entry's name, or `paired-session` when this skill was invoked directly),
and both `codex` and `claude` must be on PATH (`command -v`; PowerShell:
`Get-Command`), whatever vendors the
resolved roles use: the coordinator binds both binaries at run start (the
review-loop entry has already checked both on a handoff).
`agy` (`gemini_bin`) is needed only when a role runs gemini (ADR-21); on Windows the coordinator refuses a gemini role.
On Windows, invoke Python snippets and scripts with `python -X utf8` (or `py -3 -X utf8`) so piped paths and content use UTF-8.

On Windows the coordinator refuses `--detach`, so never choose it there, and report such a refusal verbatim. Git
for Windows (its Git Bash) is required, and the run directory and the workspace
must not be in a OneDrive-synced folder.
Identify the intended Git worktree. Use a dedicated task worktree; preserve
unrelated user changes and do not switch away from a dirty checkout. If a
dedicated worktree is unavailable, ask before creating one. Determine the
project's test command from its docs/manifests and ask only if it cannot be
established safely. When a Claude role (reviewer or gate) runs it, the command
must be one exact command without `$(`, backticks, `|`, `;`, `&&`, redirection
or loops; otherwise ask for a `/bin/bash /absolute/path/script.sh` form (on
Windows `bash ./script.sh`; there Codex roles run commands in PowerShell and
Claude roles and the coordinator's own test run in Git Bash, so prefer a command
that runs the same in both, such as `python -m pytest -q`). A
declined or unanswered question is a failed stage A check. Under `--handsfree`
or `handsfree: true` nobody answers, so any such question is a failed stage A
check, reported as `stage A failure: handsfree cannot answer (<question>)`.
Before `run`, entry-created files in the product worktree must be gitignored:
protocol bundles go to the temp root and persistent run output goes to
`<repo>/.review-loop/runs/<UUID>/`. Report any other untracked, non-ignored file in it (`git
status --porcelain --untracked-files=all`) in stage A or with the start line:
it becomes part of the reviewed change and, with `auto_commit`, of the
delivered commit.

## Profile and settings

Use the operator profile the user names; otherwise use
`~/.config/review-loop/paired-session.json` when it exists. Pass its absolute
path with `--config` on every call. `--config` replaces
`<workspace>/.review-loop/paired-session.json`, which may set non-program limits
only; copy any desired non-program limits into the operator profile.
Direct `run` and `resume` print one NOTE when this conventional profile exists
and `--config` was omitted. The coordinator uses the profile only when explicitly selected.
Role/vendor/program/test-command settings belong in the operator profile,
outside the workspace and run directory. CLI options override the profile.
When a role would approve a tree without passing test evidence, the coordinator runs the explicitly configured test
command itself on the host, outside the role sandboxes and with the operator's environment (`host_tests`: `auto` by
default, `only` or `off`; `--host-tests` or the profile key; paired_session/README.md "Host test runs"). Do not ask
the operator to run and attach a test that the coordinator can run.
At an EXEC round limit the coordinator adds up to two rounds by itself while the last author turn closed every earlier
blocker (`auto_exec_rounds` 0-2, default 2, `--auto-exec-rounds`; 0 stops at the limit). At a round-limit HOLD it prints
the path of a proposal file with the open findings, a follow-up draft and the choices: relay it and let the user choose.
The rules are in the [operator reference](../../paired_session/README.md#rounds-the-coordinator-adds-by-itself-v3310).
`auto_split_rounds` is off by default; switched on (`--auto-split-rounds true` or the profile key), the run delivers with
open problems.
With it on, PLAN uses the configured cap, grants and up to two automatic rounds, with an early cut at the cap after two reviews
with new blockers. The reduced PLAN gets one review. If the retained core remains blocked, plain resume
keeps the HOLD and ordinary notes are saved without dispatch. `note --scope-change` starts a successor run. For changed requirements or a moved baseline on a parked delivery run, use `note --replan --text "<requirements>"` and resume the same run for a fresh PLAN and approval. Pass `--include-path <file>` only for existing changed files the operator explicitly includes.
A scope-change successor must `abort` and start a new run.
With it on, the initial delivery EXEC uses round five regardless of `--max-exec-rounds`.
Models are operator-set (ADR-9); a role without one gets its vendor's default
(`claude-opus-5-5` for Claude; `gpt-6.1-sol` for Codex), and the gate defaults
to the author's vendor (ADR-10).
Gemini (`agy`, ADR-21) may run the author, the reviewer and the gate, in efficient mode, and has no default model:
its role needs `author_model` / `reviewer_model` / `gate_model`.
The keys in `.review-loop/config.md` that are set map to one-run options:
`docs_file` → `--docs-file`, `skip_quality_polish` → `--skip-quality-polish
true|false`, `soft_limit_plan` / `soft_limit_exec` → `--max-plan-rounds` /
`--max-exec-rounds`, and `review_focus` / `review_style` / `quality_focus` → `--review-focus` /
`--review-style` / `--quality-focus` (each value as one quoted argument in the `--review-focus=<value>`
form, so a value that starts with "-" is not read as an option; the run freezes them and gives
review focus and style to the reviewer, the shadow and the gate, quality focus and style to the POLISH-Q
specialists, never to the author). `auto_commit` applies to a review-only run only (whatever entry started
it): `auto_commit: false` becomes `--auto-commit false` (the review-loop and code-quality-loop entries hand it
over), and absent or `true` keeps the review-only default (one local commit at `accept` with lifecycle on; off returns the uncommitted tree), with no warning. On
the main pipeline do not apply, but print a warning for, `auto_commit: true`
(`review-loop: auto_commit in .review-loop/config.md is not applied by
paired-session; set it in the operator profile`), and for a `reviewer_model` /
`executor_model` set to anything other than empty or `inherit` (models come
from the operator profile, ADR-9). Never pass `--adversarial-gate off`.

Quality writers (`quality_writers`: `both`, `simplify`, `tests` or `off`; set by
`--quality-writers` or any profile, frozen at run start): after a clean POLISH-Q
a fresh author session may simplify the changed code, then consolidate the
changed tests. The default is `both` for a review-only run and `off` for the main
pipeline, whose delivery report then names `--quality-writers both` (about +10
invocations). A writer is skipped with a recorded reason: `no-test-command` (no
explicit `--test-command` or profile `test_command`), `small` (under 20 changed
code lines), `no-test-file`, `budget` (no invocation room for one replay) or
`no-green-baseline` (the test command fails before any writer). A kept change
(`wrote`) passed the test command and is reviewed again (EXEC reviewer, any scheduled shadow,
FINISH, specialists; the gate runs once per work item) before DOCS, without using an EXEC round (round rule R5);
otherwise the change is rolled
back: `rolled-back:tests` (the command failed, or the test writer lowered the
number of test cases), `rolled-back:boundary` (a reserved docs path or
`.review-loop/` config), `rolled-back:review` (a non-approval other than an eligible advisory-only replay REVISE,
only the named writer is rolled back when files are disjoint, and the other is reviewed again),
`rolled-back:hold`, or `exhausted` (a failed attempt). Report each writer's
outcome with the stage receipts. After a whole-group review rollback, new blockers outside every writer's changed
files stay open for EXEC repair with the usual round-limit HOLD; writer-file blockers and advisory rows are
withdrawn, and operator-withdrawn rows stay withdrawn.

The fresh gate records one PASS or FAIL per work item. Each FAIL item gives an unmet acceptance
criterion or blocking class, evidence, the smallest change, and proof it is fixed. With a declared usage
context, explicitly theoretical blocking-class observations enter the backlog. A raw FAIL based solely
on those observations can become PASS with every criterion met and passing proof on the gate's tree. Before dispatch, an
EXEC approval that relied on host verification HOLDs for `attach-verification` if the current tree has
no associated record. An earlier shadow counts toward the late-shadow threshold once it appears in an EXEC comparison.
After FAIL, the EXEC reviewer checks the open items and regressions introduced by
the repair. The automatic budget is one repair round and at most one more, within the 5-round hard cap; coordinator-added
rounds go on top.
Open gate items at the repair limit trigger a split recommendation. The
[operator reference](../../paired_session/README.md#acceptance-rejection-and-round-limits)
covers R1–R6, and its [finding rules](../../paired_session/README.md#minor-only-review-revisions)
cover the shared threshold and backlog at acceptance. Delivery plans use the
[scenario matrix](scenario-matrix.md).

## Work item

Write `WORKITEM.md` in `<repo>/.review-loop/runs/<UUID>/` with goal, acceptance criteria, scope, and verification.
Resolve `<repo>` with `git rev-parse --path-format=absolute --git-common-dir`, taking its parent
when it ends in `/.git`: this is the main checkout, including for lane worktrees.
Use `scripts/project_paths.py <workspace>` to resolve the root and create `.review-loop/.gitignore`
(`*`, `!config.md`) only when missing. When unresolved (not a Git repo, a bare repo or a submodule/separate-git-dir checkout), report
fallback to `${XDG_STATE_HOME:-$HOME/.local/state}/review-loop` (relative XDG uses `$HOME/.local/state`).
An explicit operator-chosen run dir wins. Resume existing runs at their original `--run-dir`; no migration.
Run directories belong in the repository's `.review-loop/runs/`, not in `~/paired-runs`, which only holds the pinned
release copies. When a run ends as `ACCEPTED`, `REPORTED` or `ABORTED`, its key log (metrics and decisions) is written
to `<repo>/.review-loop/keylog/<run-id>/` and its workspace snapshot archives are deleted, so it cannot restore them.
Everything else in the run directory is ordinary output; `scripts/clean_runs.py [--apply]` in the support root slims
finished runs.
With `--older-than-days N` it takes only runs that ended at least N times 24 hours ago (`--older-than-days 14` is two
weeks). The recorded end time counts, never a file time; for `ABORTED` it is the last recorded role turn end, or the abort
time without one. A more recent run, and a finished run without a usable recorded end time, is skipped and left
unchanged.
Persistent output is gitignored; scratch stays outside the repo. Do not run `git clean -x` on the
workspace while a run is active: it would delete the run.
The first line is the title, `# <one-line summary of the task>`: `accept` uses it as the commit title and the delivery report names the work item with it, so never a generic heading such as `# Work item`.
Add `usage-context: single-user local tool` as an unindented metadata line below the title and before the
first blank line to declare the supported usage context. It overrides the selected profile's `usage_context`.
The coordinator freezes the effective declaration and its source at creation.
A declaration in the opening metadata without a `# ` title prints a NOTE and leaves the selected profile fallback in effect.
Add a `secret-scan-allow: <path or glob>` line (one per path) only when the user says a secret-like literal under that path is a deliberate test fixture; the coordinator's secret scan otherwise blocks it.
Declare exemptions before starting the run. If a deliberate fixture or false positive appears later, start a new run with the exemption; resume uses the frozen work item.
Add a `known-failure: <test id>` line (one per test) only when the user says the base branch already fails that test; the coordinator then counts a configured-test run that fails only on declared tests as passing, and any other failure still blocks.
For an approved work item about tool-state directories, add a line such as `history-scan-subject: claude codex gemini` with only the applicable IDs.
The frozen declaration applies to the plan and added lines in both delta patches. For a held run, use `abort` and start a new run with the declaration in its work item.
On a dirty lane, the new run starts from HEAD, includes the earlier uncommitted edits in its change, and presents the already-implemented tree to the PLAN author.
Include only user-approved requirements; mark uncertainties as questions
instead of inventing acceptance criteria. Set the test command from the loaded
profile or the verified project command and pass it as one quoted argument;
never interpolate user text as shell code. Write launcher logs under the run
root's `logs/`, not next to the run dir. Read a launcher log only when a coordinator
command ends without its final line (DONE, HOLD, REFUSED, ACCEPTED or REPORTED), for example after a crash or a traceback: then read its last
lines for the error. Otherwise read `RUN_DIR/state.json` or `status --brief`, and
never stream a whole log into the conversation.

## Review-only entry

A review-only request (the review-loop entry hands off code already implemented,
or the user asks paired-session to review an existing change) runs
`run --review-only`. There is no PLAN phase: the run starts at the EXEC review of
the change, which counts as EXEC round 1, and the coordinator writes the review
scope itself. The change is the whole non-ignored worktree against the review
base, `HEAD` by default (the uncommitted work). Add `--base <ref>` only when the
user names a base (a branch review, for example `--base main`); it must be an
ancestor of `HEAD`. Do not stage, commit or stash anything to shape the change.
The workspace is the worktree that holds the change (normally the current checkout). Do not
create or switch to a dedicated worktree, and skip the Stage A dedicated-worktree question.
- Stage A: list the change (`git status --porcelain --untracked-files=all`, and
  with `--base` also `git diff --name-status <ref>`). Route only a task-related
  change: if a path is unrelated to the request, ask whether to review it too (a
  declined question is a failed stage A check). With `auto_commit`, every
  reviewed path is delivered. With lifecycle on, a review-only run defaults to `auto_commit: true`
  (owner 2026-10-06); `auto_commit: false` in `.review-loop/config.md` (as `--auto-commit false`, see Profile
  and settings), an explicit `--auto-commit false` or operator-profile
  `auto_commit: false` wins, and `accept` then lists the uncommitted files. Lifecycle off always returns the uncommitted tree. `--plan-only` does not apply: refuse it in stage A.
- `WORKITEM.md` starts with a title that names the change (`# <one-line summary
  of the change>`, see Work item), then states the review goal (one line such as
  "Review the change for correctness" is enough) and carries no review history
  (ledger ids or earlier findings).
- Pass `--review-only` (and `--base`) to `run`, with the lifecycle flag of any new run (The first command).
  Later commands read
  the entry and base from the saved state; never pass a different `--base`.
- `run` refuses before creating any state when the change is empty, the index
  has unmerged entries or partially staged paths, the base is not an ancestor of
  `HEAD`, or the work item carries review history; report the refusal verbatim.
  The change as created is the user's code (FIELD-26/27): its content and its
  paths pass the fresh shadow and gate scan even when they name a vendor or a
  review (`bin/codex-run`, `docs/gate-review-notes.md`); text or paths a later
  fix round adds are scanned as before. A changed path shaped like a ledger id
  or a verdict (`docs/F001.md`, `APPROVE.txt`) is still refused: tell the user
  to rename the path or review that change by hand.

## Code-quality-loop entry

A code-quality-loop handoff (`/review-loop:code-quality-loop` on its paired route,
`paired_session/docs/cql-retirement.md`) is a review-only run: everything in the review-only entry
above applies (the change is the whole non-ignored worktree against `HEAD`, the same stage A listing
and refusals). code-quality-loop takes no base, so no `--base` is passed.
- Notices: the code-quality-loop skill owns its entry line and loss notice (its Step 0). If they are not already in this conversation's visible output, print them verbatim as the first output after this contract is loaded, before any stage A check or coordinator command:
  `code-quality-loop: paired-session review-only run (entry set in .review-loop/config.md)` (key set) or
  `code-quality-loop: paired-session review-only run (the default entry)` (key absent), then
  `code-quality-loop: with lifecycle on, the paired route reviews, fixes, simplifies and consolidates tests. Acceptance normally makes one local commit (never a push; `auto_commit: false` in .review-loop/config.md keeps it uncommitted). With lifecycle off, it stops after the gate; acceptance returns the uncommitted tree. It does not reorganize, run static-analysis artifacts, load a design document or sweep project docs`.
- CLIs: the code-quality-loop skill checks nothing before it hands off, so run the direct-invocation CLI
  check of Stage A checks here; a missing CLI is a failed stage A check.
- Test command: as for any review-only run (profile `test_command`, else the verified project command).
  Pass it as `--test-command`: the quality writers need an explicit one (`skipped:no-test-command`).
- Quality writers: the review-only default `both`; do not pass `--quality-writers` (a profile value wins).
- Budget: pass `--max-invocations 45` unless the operator profile sets `max_invocations` (under the
  default 25 the writers are usually `skipped:budget`; 45 is a cap that leaves room for the non-blocking fix round
  and the writers on a typical run). Rounds: a handed-over N wins over `soft_limit_exec`;
  pass one `--max-exec-rounds` value to `run`.
- Commit: `auto_commit: false` in `.review-loop/config.md` is handed over as `--auto-commit false`; pass
  it. Otherwise the review-only default applies (`auto_commit: true` unless the profile says false; no
  warning for `auto_commit` on this handoff). With lifecycle on, `accept` normally makes one local commit and never pushes. Lifecycle off returns the uncommitted tree.
- `WORKITEM.md`: the first line is `# code-quality-loop: <one-line summary of the uncommitted change>` (the commit title), then
  the goal "Review and improve the quality of the uncommitted change: correctness, error
  handling, tests and simplicity; fix what the reviews find." No review history. `quality_focus` and
  `review_style` reach the review roles through the run flags of Profile and settings, not the work item.
- Non-blocking fix round: pass `--advisory-fix-round true` in both blocks (owner decision "加一轮修非阻塞"). After the first clean
  POLISH-Q the author gets one round for the open non-blocking findings: fix what is
  reasonable, dismiss the rest with a reason; then EXEC review, shadow, FINISH and the specialists run again, before
  the quality writers. It runs once, on its own round outside `--max-exec-rounds`, and is skipped with the reason when the
  invocation budget has no room; findings still open stay advisory.
- Result: DONE (or HOLD) as for any review-only run; report each quality writer's outcome and the fix
  round (state.json `lifecycle.quality_writers` and `advisory_fix`) with the stage receipts, then follow DONE and acceptance below. `accept` writes the delivery report (DONE and acceptance).

## Review-PR entry

A review-pr request (the review-pr skill's paired route, `paired_session/docs/review-pr-port.md`) reviews a
change and writes a report; it never fixes, commits, pushes or posts on its own. It runs report mode:
`run --review-only --review-report`, with no author and no writer (REPORTED is its terminal status).
- CLIs: the review-pr skill checks nothing before it hands off, so run the direct-invocation CLI check
  of Stage A checks here, plus `gh` for a PR input; a missing CLI is a failed stage A check.
- Input, resolved in stage A before any coordinator command:
  - none: the local change. Run on the current worktree as the review-only entry above (`--base`
    only when the user names one), with no materialization.
  - a PR number or GitHub PR URL, or a local or remote ref: run
    `python3 <support-root>/scripts/materialize_pr.py <input> --repo <operator repo> --root <run root>`,
    resolving `<run root>` from the operator project before switching to the clone. Omitting the
    value after `--root` uses that project default; omitting `--root` entirely only resolves pins.
    Add `-R <owner/repo>` or `--base <ref>` when the user gives them. It pins the head and base OIDs,
    clones them into `<run root>/pr/<UUID>/` (under the project's gitignored `.review-loop/pr/` by default) and prints one JSON object;
    its `workspace` is the clone and `merge_base` the review base. `REFUSED: <reason>` (exit 2) is a
    failed stage A check.
- Size (Q-R10): in the clone, `git diff --shortstat <merge_base> HEAD`. Above about 100 files or 5,000
  changed lines, ask before running; a declined or unanswered question is a failed stage A check.
- Aspects: `code errors comments types tests` select the specialists (`--aspects` with a comma list);
  `all` or none omits the flag. `simplify` is a writer and is not part of the paired review-pr: refuse
  it in stage A on every entry, with no fallback, as
  `review-pr: simplify is not part of the paired review-pr (a writer that edits the checkout); run /review-loop:code-quality-loop on the change (its POLISH-Q simplifier)`,
  never ignore it silently. `parallel` does not apply (the coordinator schedules its roles); say so in
  one line and continue.
- Tests: no test command is the default for every review-pr input (Q-R3): pass `--no-test-command`
  instead of `--test-command`. A test command runs only when the user confirms one for this review; a
  PR's test code then runs on this machine. Never ask about tests under handsfree; a declined or
  unanswered offer leaves the run without tests and never refuses the request.
- `WORKITEM.md` states the review goal and the pins (target repository, PR URL and number, head OID,
  pinned base OID, merge base), and no review history. Write the materializer's JSON object, unchanged, to
  `RUN_DIR/pr-pins.json`.
- `run` gets `--review-only --review-report --lifecycle-mode on
  --auto-commit false`, `--workspace` the clone (or the current worktree), `--base <merge_base>` and
  `--review-pr-pins RUN_DIR/pr-pins.json` for a materialized input (the run freezes them for the report
  and the post), `--no-test-command` and `--aspects` as above. Never `--adversarial-gate off`.
- REPORTED: show `RUN_DIR/review-report.md` in the conversation (Strengths only where a role gave
  them). A HOLD leaves the report marked incomplete; report the HOLD as usual. Never `accept`,
  `reject` or `note` a report run.
- Posting (off by default): only on the user's explicit request, never under handsfree. Run
  `python3 <support-root>/paired_session/review_post.py --run-dir RUN_DIR`: it scans the report for
  secrets (refusing names a rule and line, never the value; the report stays local) and prints the
  target, PR, reviewed head, the exact `gh pr review --comment` command and the full body with a
  digest. Show all of it and ask again; only on that second confirmation run it with
  `--confirm <digest>`. It refuses when the PR head moved since the review, and for a run without PR
  pins (the local change, or a ref); report a refusal verbatim. Never `--approve` or `--request-changes`.
- Cleanup: once the report has been shown and the run is terminal, ask before removing the clone, and
  remove it only with `materialize_pr.py --remove <workspace>`; otherwise name the clone. After a stage
  A failure that follows the materialization, name the clone the same way.
- Failures: a failed stage A check refuses on every entry and for every input, and never falls back to
  legacy (removed in v2.13.0; Entry and failure handling).
- Residual, stated: report mode does not narrow the Codex read root. Codex reviewer-type roles (the gate,
  with the default roles) can read the whole filesystem, credential files included; the efficient
  evidence guard only logs. A prompt injection in an untrusted PR could have a role quote such a file
  into a finding, which is why the post is scanned and confirmed. Narrowing it needs a verified Codex
  permissions profile (follow-up). An operator who wants the credential deny on every role uses Claude
  read-only roles (operator profile).

## The first command

For review-pr report mode, always pass `--lifecycle-mode on` to `run`. This overrides a profile's off value.
For other entries, pass `--lifecycle-mode on` only when no operator/workspace profile sets `lifecycle_mode`.
When a profile sets it, omit the flag (or pass the profile's value). The CLI value overrides the profile.
Do not pass `--skip-probe`, `--strict` or any `--accept-*` waiver: since v3.7.0 they do nothing or are refused.
For entries other than review-pr, when the user selects the stop-after-gate route, pass `--lifecycle-mode off`.
The removed `--adversarial-gate off`, `--override-rejection`, `--accept-unverified-claude-author` and
`--accept-probe-skip` options are refused; `--accept-unverified-codex-cli` prints a NOTE and is ignored.
If a fresh-review HOLD names a delivered note or rejection, ask the operator to restate the same behavior without the earlier verdict. Save their wording with `note --fresh-for <ID> --text "<requirement>"`, then resume the run.

For an operator-requested uncommitted acceptance, pass `--auto-commit false` on both the intent request and its matching accept command.

Use the enabled gate, and `resume --add-rounds N` or `note --scope-change` at HOLD.
`--lifecycle-mode off` is the supported stop-after-gate route: PLAN -> EXEC -> GATE -> DONE (acceptance pending). The operator then handles FINISH, POLISH-Q, docs, security review and merging. Accept never commits on this route: it hands back the uncommitted tree. New runs default to `on` (the full lifecycle); CLI, operator/workspace profiles and Python entry points may select `off`, and saved off runs resume, accept, reject, note and abort normally.
Every run uses one mode (`paired_session/docs/efficient-mode.md`): every sandbox applies, no permission probe is
needed and the evidence guard only logs. `permission-probe` and strict mode were removed in v3.7.0: `permission-probe`
is refused, and `--strict` or `"safety_mode": "strict"` in a profile only prints a NOTE (on Windows the Claude roles
run without the Claude Code Bash sandbox, which native Windows lacks). The first coordinator command is `run`. If
`run` ends before `RUN_DIR/state.json` exists, report its output verbatim as a refusal (a host setup step's stage A
exit stays a stage A failure).

Add the same `--config` and mapped options to every call except flags scoped to `run`. For plan-only
work (the Claude skill's `--plan-only`, or a request on either host to stop after the plan),
add `--stop-after-plan` only to `run`. The run HOLDs after PLAN approval or a successful fast plan.
Show `RUN_DIR/plan.md` and `resume` only on the user's request.

When the user opts in for a small delivery, pass `--fast-plan` only to `run`. The CLI freezes the
opt-in at run creation. The work item needs one to three nonempty top-level list items without
`*`, `?`, or `[` under `## Files to change`, and at least one nonempty list item under
`## Acceptance criteria`. Only file items at the smallest indentation count.
The PLAN author carries those declarations into a draft with a scenario matrix. The coordinator
enters EXEC directly if the first draft passes matrix validation and the history scan required by
a configured fresh shadow or pending gate. Otherwise it sends the draft to ordinary PLAN review.
EXEC review, the configured shadow, the gate and its matrix audit, and the selected lifecycle still run.
`status` shows the outcome and reason on stderr and returns state JSON on stdout. Review-only,
report, and code-quality routes refuse `--fast-plan`.

Every command that can
dispatch model turns (`run`, `resume`, `reject --expect`)
uses the host skill's long-command form. Wait for each such command to finish
before starting the next; do not start a second run while one is active.

## Start line and lifecycle-mode backstop

Once `RUN_DIR/state.json` exists, read
its frozen `config` and print one start line from it: author, reviewer and gate
vendor and model; plan and exec rounds, invocations and timeout; docs file and
skip-quality-polish; and which values came from `.review-loop/config.md`.
For review-pr, the selected mode is always `on`. Other entries use the profile's `lifecycle_mode`, or `on` by default; the user may select `off`.
While the run is active, do not call plain `status`: it needs the run lease
and, while the run holds it, prints
`HOLD: another coordinator currently owns this run` although the run is not on
HOLD. Read `RUN_DIR/state.json` directly or use `status --brief`. As a
backstop, if the running state shows `config.lifecycle_mode` different from the selected mode,
stop the running coordinator command (host skill), wait until the child in
`state.active` has exited, run `abort` with the run's saved options, and report
a plugin version mismatch.

## Existing runs and HOLD

`abort` is final. It ends the run as `ABORTED` (`abort_kind` `operator`), records the time, the status before and an
optional `--text` reason, and keeps the original `hold_reason`; new work needs a new run. It refuses while a coordinator
or the recorded CLI child is alive, or while an accept, delivery, replan or scope change is half done. To close an old
run whose workspace is gone, run `abort --run-dir RUN`. Its key log follows the run directory, never the workspace:
`<repo>/.review-loop/keylog/<run-id>/` for a run under `<repo>/.review-loop/runs/`, otherwise `keylog/<run-id>/` next
to the run directory.

Later commands on an existing run (`resume`, `abort`, `reject`, `accept`, `note`,
`attach-verification`, `withdraw-findings`) pass the saved `state.json` `config.lifecycle_mode`
value and the run's original workspace, work item, run directory, profile and
options, never the current default. Saved off runs use this release normally.
Rejection checks login with the bound binaries and saved gate prompt. Ordinary resume checks the deadline
and eligibility for `--add-rounds` and `--to-author` before saving a re-freeze.
Report DONE/HOLD and the run directory. On
HOLD, inspect its state, findings, and receipts before resuming. If `uncertain_active` is
present, do not resume automatically: check its pid and
receipts; if the child is still alive, wait for it to stop. Ask before
`resume --retry-uncertain` because this may replay a model turn (a `PROBE` or
`AUTHOR_PERMISSION_PROBE` turn saved by an earlier release is settled the same way and replays nothing). Use
`resume` on the existing run directory; do not use `run` again or start a new work item.

For coordinator HOLD, acceptance, rejection and round-limit rules, use
[the operator reference](../../paired_session/README.md#acceptance-rejection-and-round-limits).
At a round-limit HOLD, report the open findings and offer the documented exits.
Add rounds only on the user's request, with the number they choose; never on
your own initiative.

A run start that prints `WARNING: the tracked .gitignore does not cover ...`
will HOLD at SECURITY (`security preflight review-required`). Tell the user
then: committing a covering `.gitignore` before the run avoids it. At that
HOLD, the user adds the patterns to `.gitignore` in the worktree, neither
committed nor staged, and resumes (EXEC review replay; the edit ships
with the delivery). A commit moves HEAD and HOLDs: restore HEAD to the run's
parent keeping the edit. A `.gitignore` already modified at the start does not
count as the run's own coverage: restore it to HEAD if HEAD's version covers
the categories, otherwise abort and start a new run after committing it. A
review-only run is different: the reviewed change is the run's own (its
baseline is the review base), so a covering `.gitignore` edit in that change
counts at SECURITY; the start warning then needs no restore or abort.

## DONE and acceptance

With the saved `config.lifecycle_mode` `on`, DONE means the security stage
passed and acceptance is pending; with `off`, convergence goes straight to
DONE without finish, quality-polish, docs or security stages, so say so.
The old off-route POLISH round is removed in 3.0.0; the hidden CLI/profile
option `--polish-round on|off` remains an accepted deprecated no-op (removed in 3.0.0; ignored). Report
the stage receipts, open findings, operator verification records still valid
for the tree, and whether the run's frozen `config.auto_commit` (the operator
profile, the CLI or the review-only default) will make one local commit on
acceptance with lifecycle on. Off acceptance returns the uncommitted tree.

- **Default for routine skill and documentation changes.** At DONE, check the actual delivery diff
  against the approved scope. If it contains only routine skill instructions or documentation,
  the latest EXEC reviewer verdict is APPROVE and the gate recorded PASS for every work item,
  run `accept` without asking again. Judge the effect of the content, including commands a skill
  instructs an agent to run. Mixed or uncertain scope, high-impact changes, and changes affecting
  production, production database data, user assets or payments require the user's explicit decision.
  Honor any request for manual sign-off. If acceptance would create a local commit, check that the
  user's instructions authorize that commit. Without that authority, leave acceptance pending.
- For other DONE changes, offer `accept` or `reject` and wait for the user's decision. Under
  handsfree leave all DONE runs pending. Never reject or withdraw findings under handsfree.
- For default acceptance, give the reviewer and gate verdicts as the `--reason TEXT`. For explicit
  acceptance, use the user's reason if supplied. Run `accept --intent-only`, show the digest, then run
  `accept --expect <digest>` with the same reason arguments. Relay its `COMMIT:`
  (the local commit, never pushed) or `UNCOMMITTED:` (the files to commit
  yourself) line verbatim, and show the delivery report named by its
  `REPORT:` line (`RUN_DIR/delivery-report.md`, written only at ACCEPTED).
- Reject only on the user's explicit rejection with their note: run
  `reject --intent-only --text NOTE`, show the digest, then run
  `reject --expect <digest> --text NOTE` in the host's long-command form (it
  reopens EXEC and dispatches model turns) and inspect the final status.
- Withdraw findings only on the user's explicit decision naming the findings
  and a nonempty reason. At DONE (acceptance pending), a PLAN/EXEC round-limit
  HOLD, a rejected-tree HOLD or a POLISH-Q fix HOLD (blockers remain, tree
  unchanged, specialist budget exhausted; since v3.17.0 specialist rows
  block only in a review-only run), run `withdraw-findings --intent-only --finding ID
  --reason TEXT` (repeat `--finding` for each named id), show the digest, then run
  the same command with `--expect <digest>` instead of `--intent-only`. Relay
  the ruling/evidence, next-step hint and status. This dispatches no model turn
  and records no rejection. It is never the host's own decision or an action
  under handsfree. Use the operator reference for eligibility and reason rules.
- At the test-evidence HOLD of a delivery run, or an EXEC or DOCS HOLD for a configured test that was not observed to
  pass, `attach-verification` with a passing host run is the way to provide evidence. If the user explicitly decides to
  continue without it, use the same two `withdraw-findings` steps, then plain `resume`: with `--finding` for an open
  `test-failure` row, and with `--reason` alone when no such row is open. This waives the configured test for that exact
  tree only. Relay the
  `Test waiver` line and tell the user that the test is unverified on that tree. When reporting DONE, run `status --brief`
  and relay its current `Test waiver` line: it says either that the test is still unverified on that tree, or that the
  tree now has passing evidence and which. Do not repeat the earlier statement from memory.
- At a round-limit HOLD, relay the proposal file the run names; use `resume --add-rounds N` (or the split commands in
  that file) on the user's instruction; acceptance requires DONE.
- When the user wants to clarify a requirement for the plan author at a PLAN round-limit HOLD, queue it with
  `note --text "<clarification>"` before that `resume --add-rounds N`; the next PLAN author turn gets it.
- When the user wants another gate provider or model before the gate has run, run `queue-gate --gate-vendor VENDOR
  --gate-model MODEL` (`--gate-effort` optional, `--gemini-bin PATH` for gemini) with the run's workspace, work item and
  run directory, and no other flag (any other is refused). It is safe while the run works; do not stop the run for it. Relay a refusal verbatim. If the run later
  HOLDs because the queued change was not applied, relay the reason and continue only as the user decides.
- When the user wants the author to make a specific fix at an EXEC HOLD, queue it with
  `note --text "<what the author should do>"`, then run `resume --to-author` (with `--add-rounds N` at a round-limit
  HOLD) on the user's instruction; report a refusal verbatim, it names the command that fits.
- A `REFUSED: login pre-flight:` line from `run`, `resume` or `reject` means a dispatched vendor's CLI is logged
  out in the named home; relay it, and rerun the same command after the user logs in there.

Do not imply user acceptance or delivery authorization from DONE.
Do not raise the invocation cap on your own: use `resume --max-invocations N`
only when the user asks. After a raise, later commands pass the raised value.

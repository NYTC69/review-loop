# review-loop

A Claude Code and Codex plugin that drives a work item through the paired-session coordinator: an author and an
independent reviewer plan and implement it, an adversarial gate checks the result, then finish, quality polish, docs
and security run with lifecycle on, and acceptance produces a delivery report.

The plugin does not create `CODEX_HOME`. For an isolated home, provision
`<repo>/.review-loop/codex-home/<lane>/` and select it before starting the session.
Here `<repo>` is the main checkout: resolve `git rev-parse --path-format=absolute --git-common-dir`
and take its parent when it ends in `/.git` and its parent is a work tree. Persistent run output defaults to
`<repo>/.review-loop/runs/<UUID>/` (gitignored); transient scratch stays outside the repo. New-layout review baselines persist as
`internal/{last-review,review-start}.tar` archives and are extracted into
external `scratch_root/mirrors/` on demand; legacy runs retain their expanded internal mirrors.
When the main checkout cannot be resolved (not a Git repo, a bare repo or a submodule/separate-git-dir checkout), the run root
falls back to `${XDG_STATE_HOME:-$HOME/.local/state}/review-loop` with a notice.
Explicit run directories win, and existing runs resume in place. Do not run `git clean -x`
on the workspace while a run is active: it would delete the run.
Put run directories in the repository's `.review-loop/runs/`, not in `~/paired-runs`, which only holds the pinned
release copies.
A Claude author works with this in-repo run dir too: its Edit/Write deny rules and its Bash sandbox `denyWrite` cover the run dir.

For JS/TS projects, exclude retained review-pr checkouts under `.review-loop/pr/` from test discovery:
add `<rootDir>/.review-loop/` to Jest `testPathIgnorePatterns` and `modulePathIgnorePatterns`,
and `.review-loop/**` to Vitest `exclude` (relative to its project root). These clones are full checkouts.

## Quick Start

```
/plugin marketplace add NYTC69/review-loop
/plugin install review-loop@review-loop-marketplace
```

Start a new session. The `/review-loop` command is now available in all your projects.

**Requirements (default entry).** macOS or native Windows (Linux, WSL included, is not supported; ADR-15
amendment, ADR-20); `claude` and
`codex` on PATH (codex-cli 0.159.2 or later); a dedicated git worktree for the task and a test command; an
interactive session (a headless session needs `--detach`, macOS only); one absolute `CODEX_HOME` per run.

**Native Windows (v3.3.0, ADR-20).** Supported, with Claude Code on Windows as the
tested entry (the Codex skills' PowerShell commands are best effort). Prerequisites: Git for Windows (the coordinator
runs the local test command with its Git Bash; set `CLAUDE_CODE_GIT_BASH_PATH` if it is not found), Python 3 as
`python` or `py -3`, and Node.js when `claude` or `codex` is installed through npm. The skills run the coordinator as
`python -X utf8 <plugin>/bin/paired-session`. Refused on Windows: `--detach`. Claude Code has no Bash sandbox on native Windows, so the Claude roles
run without it: read-only roles keep their exact command allowlist, Edit/Write denies and the post-turn workspace
check, and Read deny rules cover the usual credential files (their Bash can still read them). Keep run directories
and workspaces out of OneDrive-synced folders. Windows setup notes:
- Git Bash: when Git is not under `C:\Program Files\Git` (a scoop install, say), set `CLAUDE_CODE_GIT_BASH_PATH` to
  its `bin\bash.exe` and fully quit the Claude desktop app from the tray before reopening it; otherwise the desktop
  session has no Bash tool.
- The Claude Code CLI does not share the desktop app's login: run `claude /login` in a terminal once. The native
  installer may not add `%USERPROFILE%\.local\bin` to PATH.
- A machine with the Codex desktop app has MCP servers and `notify` in `~/.codex/config.toml`, which the coordinator
  refuses: use a dedicated `CODEX_HOME` directory with its own `codex login`.
- The coordinator runs Codex with the elevated Windows sandbox (`windows.sandbox="elevated"`); its first use may ask
  for administrator approval. If Codex shell calls never return, its sandbox helper may be wedged; restart Windows to clear it.

From v2.10.0 a fresh `/review-loop <work item>` without an `entry` key in
`.review-loop/config.md` hands off to the paired-session coordinator (the default
entry; since v2.13.0 `entry: legacy` is refused and nothing falls back to legacy), and
`/review-loop:paired-session <work item>` is the explicit entry. See
[`docs/paired-session-migration.md`](docs/paired-session-migration.md).
The legacy workflow was removed in v2.13.0 (routing) and v2.13.1 (`/review-loop:legacy`, `/review-loop:plan`,
`/review-loop:execute`, the Codex plan and execute skills and the legacy protocol files): plan-only work is
`/review-loop:paired-session <work item> --plan-only`, and an existing plan or a review of existing code is
`/review-loop` (see the migration guide).
Workspace `.review-loop/paired-session.json` may contain non-program limits only.
Keep role, vendor, program and test-command settings in an operator-owned profile
outside the product workspace and run directory, then pass its absolute path with
`--config` to `run`; the paired-session skill uses
`~/.config/review-loop/paired-session.json` when it exists and you name no other
profile, and that profile replaces the workspace file. The plugin
ships `paired_session/paired-session-config.example.json` for that profile.

**One safety mode (D-EFF, v3.7.0).** Every role runs with the OS sandboxes (on native Windows the Claude roles have
no Claude Code Bash sandbox). No permission probe is needed before dispatch. `permission-probe` and strict mode were removed in v3.7.0: `permission-probe` is refused,
and `--strict` or `"safety_mode": "strict"` in a profile only prints a NOTE (a run saved strict resumes in the
default mode). A reviewer turn that changes HEAD, the branch, the index, a tracked file or a non-ignored
untracked file is voided. A verified restore allows one automatic re-dispatch. A second change or a failed
restore is a HOLD. Ignored paths are free for a reviewer-type role of every vendor (Codex, Claude and, since
v3.17.2, Gemini): a changed ignored entry is recorded in the receipt as `readonly_ignored_kept` and the verdict
stands. An author turn that changes HEAD or the branch is a HOLD. When an operator program or PATH changed since the run started, the run records the new state with a
NOTE and continues.
See [`paired_session/docs/efficient-mode.md`](paired_session/docs/efficient-mode.md).

**Optional** — copy the config template and uncomment only the keys you change (every key is commented out at its default):

```bash
mkdir -p .review-loop
cp ~/.claude/plugins/cache/review-loop-marketplace/review-loop/<version>/review-loop-config.example.md .review-loop/config.md
```

> **After updating the plugin** — Claude Code caches plugins at session
> start. After `/plugin update`, exit with Ctrl-C twice and `claude --resume`
> to reload plugins while keeping your conversation context. This is a
> Claude Code caching behavior, not a review-loop limitation.
> A paired-session run started by an older version whose bundled gate prompt differs continues with this
> version's gate prompt after one NOTE (v3.7.0; earlier versions refused to continue such a run).

## Codex

Codex installs the same plugin (below) with four skills under `.agents/skills/`: `review-loop`, `guide`,
`paired-session` and `review-pr`. They run the same coordinator and read the same `.review-loop/config.md` as
Claude Code. The rest of this README documents the Claude Code commands; on Codex, ask in natural language
("run review-loop on this branch", "review the pending changes", "use paired-session for this task").
The legacy Codex Stage 1 workflow (its plan and execute skills, the Claude CLI reviewer launcher and the
`codex_reviewer_backend` / `codex_reviewer_model` / `codex_executor_model` keys) was removed in v2.13.0-v2.13.1;
the paired-session coordinator dispatches every role.

Codex has no code-quality-loop or reorganize skill; ask review-loop to review an existing change (a review-only
run, quality writers on).

### Install in Codex CLI

review-loop ships a Codex marketplace manifest at
`.agents/plugins/marketplace.json` plus a `plugins/review-loop` symlink so
the repo installs as a first-class Codex plugin (visible in `/plugins`,
parallel to the Claude Code plugin install at the top of this README).

```bash
codex plugin marketplace add NYTC69/review-loop
codex plugin add review-loop@review-loop-marketplace
```

Then, inside a fresh Codex session:

```
/plugins
```

The CLI install command above is sufficient; `/plugins` is an optional UI for
inspecting the installed plugin and its skills.

The plugin is cached under `$CODEX_HOME/plugins/cache/` (default
`~/.codex/plugins/cache/`). The paired-session skill reads the installed plugin
version from `codex plugin list --json` rather than assuming a fixed versioned
path.

Once enabled, the four skills under `.agents/skills/` (`review-loop`,
`guide`, `paired-session`, `review-pr`) are exposed to the Codex agent and respond to
natural-language triggers like "run review-loop on this branch" or
"use paired-session for this task". Codex matches plugin skills by their
`SKILL.md` `description`, not by literal slash commands —
`/review-loop:paired-session` etc. are Claude-only and surface as `Unrecognized` in
Codex.

A fresh review-loop request hands off to the coordinator by default from
v2.10.0; ask Codex to "use paired-session for this task" to name it explicitly
(a request for "the legacy review-loop workflow" is refused: the legacy workflow was removed in v2.13.0).
It reads non-program workspace defaults from `.review-loop/paired-session.json`
when no `--config` is given; the skill passes `~/.config/review-loop/paired-session.json`
as `--config` when that file exists and you name no other profile. Program and role settings require an external operator
profile passed with `--config`, which replaces rather than layers onto the workspace profile.
Run artifacts stay outside the product workspace under
the user-level Codex state folder.

Full step-by-step + verification: [`docs/install-codex.md`](docs/install-codex.md).

## Reviewer isolation and invocation evidence

Report-only reviewers and specialists are dispatched by the paired-session coordinator as fresh
reviewer-role turns (the legacy launchers were removed in v2.13.1); see the
[reviewer runtime contract](docs/protocol/reviewer-runtime.md). The
[delivery manifest](docs/protocol/delivery-scope.md) identifies HEAD/index/worktree and pre-existing user
changes without staging or committing.

## Contributing: how the skills load their instructions

The entry skills load their instructions by action: the [loading contract](docs/protocol/loading.md) and its map
(`docs/protocol/loading.json`) select the exact shared-protocol text, which `scripts/read_protocol.py` emits. Within a
live context unchanged text is not delivered again; new agents and resumed or compacted contexts reload it. The
review-loop skills keep their entry procedures under `references/`.

## Skill Tests

The repository includes a first-version skill testing framework for
`review-loop` and `guide`.

- `scripts/run-skill-lint` runs static contract checks (the legacy smoke suite was removed in v2.13.1)

Test output uses `PASS`, `FAIL`, and `SKIP`.

- Aggregate results: `tests/skills/.last-run.json`

Script tests run with `python3 -m pytest tests`; explicitly naming `tests` avoids
recursively collecting the plugin's repository symlink. The coordinator's tests run with
`python3 -m unittest discover -s paired_session -p 'test_*.py'` (fake CLIs only; no provider is called).

## Claude Plugin Surface

The commands, configuration table and included agent list
below describe the current Claude Code plugin surface. `.review-loop/config.md` and the agents apply on Codex too,
through its four skills (`review-loop`, `guide`, `paired-session`, `review-pr`).

## The `/review-loop` entry

- **`/review-loop`** — the entry. Fresh work goes to the paired-session
  coordinator and code already implemented to a paired-session review-only run (`run --review-only`);
  an existing plan becomes the work item (PLAN drafts and reviews it again); resuming a legacy session is
  refused. `/review-loop:plan` and `/review-loop:execute` (with `--stop-after` and
  `--accept-external-state`) were deleted in v2.13.1: plan-only work is
  `/review-loop:paired-session <work item> --plan-only`.

## How a run goes

`--lifecycle-mode off` is the supported stop-after-gate route: PLAN -> EXEC -> GATE -> DONE (acceptance pending). The operator then handles FINISH, POLISH-Q, docs, security review and merging. Accept never commits on this route: it hands back the uncommitted tree. New runs default to `on` (the full lifecycle); CLI, operator/workspace profiles and Python entry points may select `off`, and saved off runs resume, accept, reject, note and abort normally.

```
/review-loop <work item>
│
├── PLAN       the author drafts a plan → an independent reviewer reviews it → revise until approved
├── EXEC       implement → persistent review each round, fresh shadow at first/final decisions → fix until approved
├── GATE       a fresh adversarial gate checks the approved change once against the acceptance criteria
├── FINISH     a fresh finisher runs the tests and fixes only what blocks delivery inside the plan
├── POLISH-Q   read-only specialists: language reviewers by file type, code-reviewer, silent-failure-hunter
│              (plus the simplifier and test consolidation when the quality writers are on)
├── DOCS       a docs writer brings the docs in line and adds the run's entry to the docs file, when that file exists
├── SECURITY   a secret and .gitignore scan, the configured test on the final tree, then a fresh security reviewer
└── DONE       apply the acceptance rules below
```

In PLAN a blocking finding goes back to the author for the next plan round. From EXEC on, a blocking finding of the
reviewer, the shadow or the gate goes back to the author; FINISH fixes what blocks delivery in its own session; a
FINISH or POLISH-Q write returns to EXEC review without using an EXEC round. The gate runs once per work item: it answers PASS
or FAIL, each FAIL item names an unmet acceptance criterion or a blocking-class defect (correctness, data loss, security,
money) with evidence, the smallest change and its proof, and every later EXEC review checks the open items until they are
fixed. When the review of that repair passes, the gate's model checks the failed items once
([the recheck](paired_session/README.md#the-recheck-of-the-gates-fail-items-v3340); `--gate-recheck off` turns it off).

After the gate, the stages report instead of reopening EXEC (v3.17.0). In a delivery run the POLISH-Q specialists report only
correctness, data loss, security and money problems, and a finding never goes back to the author: a blocking one flagged or
categorized as security goes to the SECURITY reviewer, a blocking one about correctness, data loss or money (or without a
category) is listed for your decision, and every other one stays in the report. A review-only run (code-quality-loop) keeps
the POLISH-Q fix leg. DOCS has no reviewer: a docs writer runs once (not at all when the docs file does not exist and no other docs path is
configured), a write outside the docs is rolled back, and the run goes
on to SECURITY. DONE needs a passing result of the configured test on the final tree (a passing run, one with only declared
known failures, or your waiver): the coordinator runs the command itself, or with `--host-tests off` the security reviewer
runs it. The findings for your decision are listed under `## 不阻塞、需要你决定` in the delivery report's details (and in `open-findings.md` at DONE);
at accept only these and the automatic-split follow-ups go to BACKLOG.md, under `## P1` and `## P2`.

SECURITY stops the run for sensitive-looking paths or content hits in files the run added or changed, including
additions left in the index after a rename or deletion, for added or changed files over 8 MiB, for content scans over
256 MiB, and for any blocking security reviewer finding, and when the scan itself cannot run. A `.gitignore`
coverage gap is a NOTE and a line in the delivery report. The same hits in files that were already
committed and left unchanged are printed once as a NOTE and recorded in the SECURITY receipt; a path the run removed
and that is still in the index is also named in a NOTE. Such a file over 8 MiB is not content-scanned and is named in the NOTE.
A file that passes through a Git filter, for example Git LFS, or an end-of-line conversion counts as changed.
When SECURITY stops only on the security reviewer's findings (forwarded POLISH-Q and DOCS rows included), the run
repairs them in a narrow loop: the author fixes them without using an EXEC round, the EXEC reviewer reviews only the fix
delta (no shadow; the gate verdict stands), FINISH runs, a docs writer updates the docs the fix affects, and SECURITY runs again. The author gets at most two such fixes per run, each only while
the SECURITY budget (3 reviews) and the invocations leave room. Scan hits, an author HOLD, an invocation shortage, and a
cap HOLD stay with you: fix it outside the run and resume, and your change takes the same
narrow chain. With the default caps the loop cap and the SECURITY budget run out together after two failed author
loops; a change you make then still gets one more SECURITY review, which is recorded. After an author HOLD where you change nothing, `resume` runs the delta reviewer
and FINISH, then starts the next author loop, which counts toward the cap.
A review of existing code (`run --review-only`) has no PLAN: its EXEC review of the change is round 1.

Use `run --fast-plan` to skip PLAN review for a small delivery. The work item must list one to three
top-level files without globs under `## Files to change` and at least one item under `## Acceptance criteria`.
Indented detail bullets do not count toward the file limit.
The author still drafts a plan and scenario matrix. If the first draft fails validation, ordinary PLAN
review takes over. `status` prints the decision and reason on stderr. Review-only routes refuse the flag.

Delivery plans include a [scenario matrix](docs/protocol/scenario-matrix.md) for blocking-class scenarios.
The per-round EXEC reviewer and each scheduled fresh shadow check the rows and own corner-case depth. The gate
makes one verdict and audits coverage and gaps, including blocking defects outside written criteria.
Non-blocking corner cases go to BACKLOG. Review-only, code-quality-loop, and review-pr skip the matrix.

None of the review roles shares the author's session: the reviewer keeps its own session across rounds, and the
shadow and stage reviewers start fresh on each dispatch. The gate uses a fresh session. Default roles: Codex is the author
and the gate (`gpt-6.1-sol`), Claude the reviewer and the shadow (`claude-opus-5-5`); the operator profile changes
roles and models.

The same flow as a diagram (every arrow back means the change is reviewed again; dotted arrows are optional steps):

```mermaid
flowchart TD
  U["your request"] --> E{"entry"}
  E -->|"new work / existing plan"| SA
  E -->|"code already written: review-only"| SA
  E -->|"review-pr: report only"| SA
  SA["Stage A: macOS or Windows, CLIs, worktree, test command, WORKITEM.md"] --> RUN["coordinator run"]
  RUN -->|"main pipeline"| PLAN["PLAN: author drafts, reviewer reviews; revise until approved"]
  RUN -->|"review-only / review-pr (see below)"| REV
  PLAN -.->|"--plan-only"| HP["HOLD: plan for you to read"]
  PLAN --> AUTH["EXEC: author implements or fixes"]
  AUTH --> REV["EXEC review: persistent reviewer and scheduled fresh shadow"]
  REV -->|"blocking finding"| AUTH
  REV -->|"first approval"| G["GATE: one fresh PASS/FAIL verdict"]
  G -->|"FAIL: repair and EXEC re-review"| AUTH
  G -->|"PASS"| F["FINISH: fresh finisher runs the tests"]
  REV -->|"approval after gate"| F
  F -->|"tree changed"| REV
  F --> Q["POLISH-Q: language + quality specialists"]
  Q -.->|"review-only: specialist blocker fix, then specialist re-reviews"| AUTH
  Q -.->|"code-quality-loop: optional advisory fix"| AUTH
  Q -.->|"optional: simplifier / test-writer (main: off; review-only: both by default)"| REV
  Q -->|"findings reported; security rows go to SECURITY"| D["DOCS: docs writer"]
  D --> S["SECURITY: secret + .gitignore scan, final-tree test, security reviewer"]
  S -->|"reviewer finding: the author fixes it"| SF["narrow loop: delta review, FINISH, docs touch-up"]
  S -->|"scan hit, cap or author HOLD: you fix it, then resume"| SF
  SF --> S
  S --> DONE["DONE: acceptance pending"]
  DONE -->|"accept"| ACC["ACCEPTED: local commit or UNCOMMITTED list + delivery report"]
  DONE -->|"reject with a note"| AUTH
```

A review-pr run follows EXEC review, shadow, GATE, POLISH-Q and SECURITY to REPORTED: no PLAN, author fixes, FINISH, quality writers, DOCS or acceptance.

## Ending a run

A run ends at **DONE** (acceptance pending) or at a **HOLD** (it stopped and says why). Nothing is delivered at DONE:
- **accept** — at DONE, after the EXEC reviewer's approval and the gate's pass, the agent accepts by itself and reports it.
  It waits for your decision on anything affecting production, production database data, user assets or payments,
  and when you asked for manual sign-off. It may raise the call cap and create a dedicated worktree without asking,
  and reports both. Lifecycle on requires SECURITY to pass; lifecycle off stops after the gate. It shows the delivery
  report it writes, `delivery-report.md` in the run directory (in Chinese: first four short answers for you — what was
  done, what the review caught and fixed, what is left, what you have to do — which `accept` also prints, then under
  `## 详情` the stages, the commit, the finding counts
  by severity and final status with the ids still open, the rounds, the verdicts and the token totals). A review-only run (`/review-loop`
  on existing code, code-quality-loop) with lifecycle on makes one local commit by default when its commit checks pass (otherwise the
  change stays uncommitted and `accept` lists the files to commit yourself); `auto_commit: false` in
  `.review-loop/config.md` keeps it uncommitted. The main pipeline commits only when the operator profile sets
  `auto_commit` and lifecycle is on. Lifecycle off always returns the uncommitted tree. Nothing is ever pushed.
- **reject** — with your note, the run reopens EXEC and the author works on it.
- **withdraw-findings** — overrule eligible open findings only on the user's explicit decision naming the findings and reason, never in handsfree mode; use `--finding`, `--reason`, then intent/`--expect` (see [operator commands](paired_session/README.md#acceptance-rejection-and-round-limits)). At a stop for missing test evidence (the test-evidence HOLD, an EXEC approval without an observed passing run, or the SECURITY stop without a passing result on the final tree) it takes only the open `test-failure` row, or `--reason` alone when no such row is open: `resume` then goes on from the same tree (at SECURITY the stored clean review is used), and the run reports the configured test as [unverified on that tree](paired_session/README.md#waiving-the-configured-test-on-one-tree) until that tree has passing evidence.
- Under `handsfree` the agent accepts by the DONE rule above and never rejects or withdraws findings.

## Run control

After `run`, every command on that run needs only the action, `--run-dir` and the action's own arguments
(`resume --run-dir RUN`, `status --run-dir RUN --brief`). The rest comes from the saved run; a profile changes nothing
on it, and the commands the coordinator prints are in this form.

The coordinator prints one progress line per event (the role, its verdict and the open finding ids) and logs it to
`progress.jsonl` in the run directory. Ask the agent at any time:
- for the run's status (`status --brief`: the latest progress lines, without disturbing the run);
- to see a queued operator note's ID, recipient and creation time in either status mode;
- to answer an EXEC reviewer's question at a ruling HOLD, queue the answer with `note --text` or
  `note --file`, then `resume` to send it to the repair author;
- to have the author make a specific fix at any other EXEC HOLD, queue it with `note --text` (or `--file`), then
  `resume --to-author`: the EXEC author runs first with the note in the next EXEC round, and its tree is reviewed
  and gated as usual (at a round-limit HOLD add `--add-rounds N`; at DONE use `reject`);
- to resume after a HOLD, once you have answered or fixed what it names; at a PLAN or EXEC round-limit HOLD,
  `resume --add-rounds N` (1-10) continues the same run with N more rounds of that phase (the run prints a proposal
  file with the open findings and the choices; at an EXEC limit it first adds up to two rounds by itself while each
  round closes the earlier blockers, see [round rules](paired_session/README.md#rounds-the-coordinator-adds-by-itself-v3310));
- to clarify a requirement for the plan author at a PLAN round-limit HOLD, queue it with `note --text` (or `--file`):
  `resume --add-rounds N` delivers it with the open findings in the next PLAN author turn. If the plan is approved
  another way, the first EXEC author turn gets it;
- to change a role on a continuing run, pass an explicit `--author-model`, `--reviewer-model`, `--gate-model` or
  corresponding `--*-effort` flag to `resume`. Omitted flags keep the saved values even when a profile supplies
  defaults. At a HOLD (or a quota wait interrupted by `stop`), `--author-vendor`, `--reviewer-vendor` or
  `--gate-vendor` with an explicit model for the new vendor moves that role to another provider (`--gemini-bin PATH`
  for gemini, macOS only; later resumes keep that path); the run keeps its phase, rounds, ledger and workspace. The model allowlist stays fixed.
  A persistent author or reviewer model or vendor change starts a new session for that role, while an effort change
  keeps its session. A saved gate verdict still applies.
  An install move can continue with identical agent and gate prompt contents and the original custom prompt path.
  See [resume settings and relocation](paired_session/README.md#changing-role-settings-or-moving-an-install).
- to change the gate's provider or model without interrupting a working run, run `queue-gate --gate-vendor VENDOR
  --gate-model MODEL` (optional `--gate-effort`, and `--gemini-bin PATH` for gemini; besides the workspace, work item and
  run directory, every other flag is refused). The run applies it just before the
  gate's first dispatch; if it cannot, the run goes to HOLD and never uses the previous gate instead. A later
  `queue-gate` replaces it, and `--gate-*` flags on a `resume` clear it. See
  [queued gate change](paired_session/README.md#queuing-a-gate-change-while-the-run-works).
- to abort the run (`abort`). This is final: the run ends as `ABORTED`, keeps its key log and drops its snapshots,
  and also works when the workspace is gone. See [Ending a run with abort](paired_session/README.md#ending-a-run-with-abort).

Before `run`, `resume` or `reject` dispatches a role, the coordinator asks the CLI of each vendor the run dispatches
whether it is logged in (`codex login status` with the run's `CODEX_HOME`, `claude auth status` with the inherited
environment). A logged-out answer refuses the command with exit 2 before any state change and names the home to
log in to; a missing CLI, a timeout or any other answer is ignored, and gemini has no such check.

At DONE, `accept` and plain `resume` leave a queued note undelivered. An in-scope `reject` reopens
EXEC and delivers the queued note together with the rejection feedback to the next EXEC author.

A headless session starts the run with `--detach` (the command returns at once with its pid and log; `stop` ends it;
macOS only, refused on Windows).

## Example: Rust repo

```
/review-loop add rate limiting to the upload endpoint using tower middleware
```

**PLAN** — The author drafts a plan using `tower::limit::RateLimitLayer`. The reviewer flags a missing per-IP bucket
strategy as blocking; the author revises and the reviewer approves on round 2.

**EXEC** — The author implements the plan. The reviewer catches that `RateLimitLayer` was applied globally instead of
per route, a deviation from the approved plan; the author fixes it, and the reviewer and the shadow approve.

**GATE to SECURITY** — The gate finds nothing blocking. In POLISH-Q, `rust-reviewer`, `code-reviewer` and
`silent-failure-hunter` check the change and report no correctness, data-loss, security or money problem. DOCS adds the run’s
entry to the existing `CHANGELOG.md`. SECURITY
finds no secret and confirms full `.gitignore` coverage.

**DONE** — The agent accepts and shows the delivery report (see Ending a run for the exceptions). The change stays uncommitted unless the operator profile
sets `auto_commit`.

## Standalone Tools

### `/review-loop:code-quality-loop`

A paired-session review-only run on the uncommitted change. With lifecycle on, it reviews, fixes,
runs one fix round for non-blocking findings, simplifies, consolidates tests, and runs the docs writer and security.
Acceptance normally makes one local commit unless `auto_commit: false`. With lifecycle off,
it stops after the gate; acceptance returns the uncommitted tree.
Argument: `[max-rounds]`, an integer of at least 2 (round 1 reviews the existing change), which becomes
`--max-exec-rounds` and wins over `soft_limit_exec`. `--skip-reorganize` is accepted and has no effect;
`--reorganize`, `--legacy` and `entry: legacy` are refused (run `/review-loop:reorganize <files>` after the run).

### `/review-loop:reorganize <file/dir or 'diff'>`

Restructure code files: rearrange module layout, extract shared logic, remove
redundancy, add section comments. Splits coupled files into focused modules.
Preserves all functionality — this is restructuring, not rewriting.

```
/review-loop:reorganize src/engine.go    # single file
/review-loop:reorganize src/core/        # directory
/review-loop:reorganize diff             # all uncommitted changes
```

### `/review-loop:review-pr [PR number|PR URL|ref] [aspects]`

Reviews a change and writes a report; it never fixes, commits, pushes or posts on its own. The input is optional:
none reviews the local change in the current worktree; a PR number or GitHub PR URL (needs `gh`) or a ref is
reviewed in a temporary clone under the run root (your checkout is never touched; the clone is removed only when
you agree). For a PR or ref input, Git LFS files are reviewed as their pointer files; the LFS
content is not fetched or reviewed. A repository with submodules cannot be reviewed in report mode yet.
No tests run unless you confirm a test command for this review. The EXEC reviewer, the shadow, the gate,
the language reviewers for the changed file types and the security stage run by default (`shadow: off` in the
operator profile skips the shadow, `skip_quality_polish: true` every specialist, the language reviewers included);
the aspects only choose the specialists below and never the language reviewers (`all` or none: every one that applies; `comments` runs when the change touches docs or comment
lines, `types` when it touches a type-bearing file). The result is `review-report.md` in the run directory, shown
when the run ends (REPORTED). Posting it as one `gh pr review --comment` is a separate request: the report is
scanned for secrets first, and the exact command and the full body are shown for a second confirmation.
`simplify` is a writer and is refused (run `/review-loop:code-quality-loop` on the change); `parallel` does not
apply. Available aspects:

| Aspect | Agent | What it checks |
|--------|-------|---------------|
| `code` | code-reviewer | Style, patterns, best practices |
| `errors` | silent-failure-hunter | Swallowed errors, silent fallbacks |
| `comments` | comment-analyzer | Comment accuracy, staleness |
| `types` | type-design-analyzer | Type design, encapsulation |
| `tests` | pr-test-analyzer | Test coverage, edge cases |

```
/review-loop:review-pr                      # the local change
/review-loop:review-pr 123 code tests       # PR #123 of this repository, two specialists
```

### `/review-loop:guide`

Show the usage guide — how it works, commands, configuration, and key features.

## Configuration

Project review settings live in `.review-loop/config.md` (every field optional; the table below). Operator
settings live in the operator profile (the one you name, else `~/.config/review-loop/paired-session.json`):
roles, vendors, models and efforts, the test command, `auto_commit` for the main pipeline,
`quality_writers`, `advisory_fix_round`, `auto_exec_rounds`, `auto_split_rounds`, `max_invocations` and timeouts.
The CLI option `--lifecycle-mode on|off` defaults to `on`; the JSON profile key
`lifecycle_mode` may select `off` in an operator or workspace profile. With off,
DONE follows EXEC convergence and `accept --auto-commit false` returns the uncommitted tree. The values in
`paired_session/paired-session-config.example.json` are examples, not the defaults (without a profile the gate
uses the author's vendor, and the test command is the one the skill confirms with you).

**Who runs the tests.** When a role would approve a tree without a passing test run of its own (its sandbox cannot
start a database, say), the coordinator runs your configured test command itself on the host, once for that tree,
after the role has read it, or before the review of a gate repair (`host_tests`: `auto` by default; `only` when roles should not try; `off` for the
behaviour before 3.30.0, from `--host-tests` or either profile). **Tests written by a role then run outside its
sandbox with your environment**, as they do when you run them by hand. Files the run changes in the workspace are put
back. See [host test runs](paired_session/README.md#host-test-runs-v3300).

If the workspace changes after EXEC approval, the run automatically requests a fresh review of the current
tree. A repeat stale approval on the same tree HOLDs. A completed gate verdict still applies.

| Key | Default | Description |
|-----|---------|-------------|
| `entry` | absent = `paired-session` | `paired-session` (exact value); `legacy` is refused since v2.13.0; anything else is warned about and treated as absent |
| `soft_limit_plan` | `3` | `--max-plan-rounds`: PLAN cap, with operator grants (and up to two automatic rounds with `auto_split_rounds` on) |
| `soft_limit_exec` | `3` | `--max-exec-rounds`: pre-gate EXEC cap, plus operator grants and up to two coordinator rounds (`auto_exec_rounds`) |
| `auto_commit` | `false` | Not applied on the main pipeline: paired-session reads `auto_commit` from the operator profile and prints a warning when `auto_commit: true` is set here. Review-only runs (`/review-loop` on existing code, code-quality-loop) default to `true`: one local commit at `accept` with lifecycle on, never a push; lifecycle off returns the uncommitted tree; both honour an explicit `auto_commit: false` here |
| `docs_file` | `CHANGELOG.md` | File to append delivery summary, when it exists (a run creates no changelog); `""` to skip |
| `handsfree` | `false` | Nobody answers questions: a stage A question fails the entry, `accept` follows the DONE rule, and `reject` / `withdraw-findings` are never run |
| `review_focus` | `""` | Project-specific review priorities (free text); paired-session: `--review-focus` (L105), frozen at run start, for the reviewer, shadow and gate |
| `usage_context` | absent | Paired-session reviewer scope, e.g. `"usage_context": "single-user local tool"`. A `usage-context:` work-item header takes precedence. The coordinator freezes the selected value at run creation. |
| `quality_focus` | `""` | Paired-session: `--quality-focus` (L105), frozen at run start, for the POLISH-Q specialists |
| `review_style` | `""` | Tone and rules for all reviews (free text); paired-session: `--review-style` (L105), frozen at run start, for every review role |
| `skip_quality_polish` | `false` | With lifecycle on, `true` skips the POLISH-Q specialists and the quality writers; docs and security still run |

At an EXEC round limit the coordinator adds up to two rounds by itself while the last author turn closed every
earlier blocker (`auto_exec_rounds` 0-2, default 2). PLAN gets no round this way.
`auto_split_rounds` is off by default for new runs. Switched on, it delivers with open problems: PLAN can be cut into a
reduced plan and the initial EXEC can deliver at round five, with a follow-up in the run backlog and delivery report
that acceptance carries to the repository backlog. Both settings are frozen at creation. See
[round limits and acceptance](paired_session/README.md#acceptance-rejection-and-round-limits).

`reviewer_model` and `executor_model` are not applied: set to anything other than empty or `inherit`, they
print a warning; models come from the operator profile. The legacy-only keys `reviewer`, `judgment_model`,
`cheap_model`, `codex_reviewer_backend`, `codex_reviewer_model`, `codex_executor_model`,
`commit_message_prefix`, `cross_vendor_review`, `adversarial_gate_skip_paths` and `context_persist_threshold`
were removed with the legacy workflow and have no effect.

### Gemini (agy) as an optional third vendor

`gemini` is an optional third vendor, driven by the Antigravity CLI `agy` (`--gemini-bin`, operator profile key
`gemini_bin`, default `agy`). Installing agy and signing in are yours: agy has no `login` subcommand, so sign in
on the first interactive `agy` run (over SSH agy stores the token in a file); the personal Gemini CLI OAuth login no
longer works. The defaults are unchanged (author Codex, reviewer Claude, gate = the author's vendor), so gemini runs
only where the operator profile or the CLI flags name it:

- Roles: `author_vendor: gemini` (the finisher, the docs writer and the POLISH-Q writers follow it, and so does the
  gate unless `gate_vendor` is set), `reviewer_vendor: gemini` (the shadow and the reviewer's stage reviews follow it)
  and `gate_vendor: gemini`, or `--author-vendor gemini` / `--reviewer-vendor gemini` / `--gate-vendor gemini` with
  `--author-model` / `--reviewer-model` / `--gate-model`.
- Models: gemini has no default model, so `author_model` / `reviewer_model` / `gate_model` is required for a gemini
  role (a gemini author with the default gate needs `gate_model` too), for example
  `gemini-3.8-flash` (with `author_effort` / `reviewer_effort` / `gate_effort`, default `medium`) or any id `agy models` lists. agy also serves `claude-*` and `gpt-oss` ids; the vendor
  is the CLI that runs the role, and the run records vendor and model. `allowed_models` accepts the key `gemini`.
- Programs: `codex` and `claude` are still bound and required at run start; `agy` is bound and required only when a
  role runs gemini.
- Read-only roles: agy runs with `--sandbox` and session-only settings that deny file writes, URLs and MCP and allow
  shell commands and file reads; a turn in which agy denies an action fails. agy 1.5.1 still lets a shell write inside
  the workspace through. A verified restore allows one automatic re-dispatch of a voided review. Since v3.17.2
  ignored paths are free for a gemini reviewer-type role as for Codex and Claude: a changed ignored entry (such as a
  configured test's gitignored temp dir) is recorded as `readonly_ignored_kept` and the verdict stands.
  The agy sandbox denies unix-socket connects, so a gemini reviewer cannot run tests that need a host-served database
  over a socket; record those with `attach-verification`.
- Author: agy runs with `--sandbox` and settings that allow file writes in the workspace only (never the run
  directory), file reads and shell commands, and deny URLs and MCP; it gets the post-turn checks of a Claude author
  (git HEAD and control files, plus refs and the index for the lifecycle writers; the coordinator context), plus a check of the coordinator's own files in the run directory, and the
  author's own `TMPDIR`, as a Codex author.
- agy's `~/.gemini/antigravity-cli/settings.json` is hashed around each gemini turn like the other vendors'
  global config: a change is a NOTE and the turn counts. A changed `agy --version` between turns is a NOTE (agy
  updates itself).
- Scratch: each read-only gemini turn gets its own `TMPDIR` under the run's external scratch root, as the Codex
  reviewer-type roles do.
- Windows: gemini is macOS-only. On Windows a gemini role (new or saved run) is refused before any state write;
  `status`, `abort` and `stop` stay usable.

### Natural language config examples

```yaml
review_focus: |
  - Security: auth checks, input validation, SQL injection
  - Performance: N+1 queries, missing indexes

quality_focus: "strict clippy lints, skip comment analysis"

review_style: "be terse, flag any unwrap() as CRITICAL"
```

## Included Agents

| Agent | Role |
|-------|------|
| `executor` | Implements plans and code changes as a sub-agent |
| `reviewer` | Independent adversarial reviewer (plan + code review) |
| `code-reviewer` | Style, patterns, and best-practice checks |
| `code-simplifier` | Removes unnecessary complexity while preserving behavior |
| `silent-failure-hunter` | Finds swallowed errors, silent fallbacks, inadequate error handling |
| `pr-test-analyzer` | Reviews test coverage quality and completeness |
| `comment-analyzer` | Checks comment accuracy, staleness, and maintainability |
| `type-design-analyzer` | Analyzes type design — encapsulation, invariants, usefulness |
| `go-reviewer` | Go static analysis (`go vet`, `staticcheck`, etc.) |
| `rust-reviewer` | Rust static analysis (`cargo clippy`, etc.) |
| `python-reviewer` | Python static analysis (`ruff`, `mypy`, etc.) |
| `frontend-security-reviewer` | Frontend security: XSS, CSRF, auth state, dependency risks |

## Key Design Features

**Live progress** — The coordinator prints one line per event (the role, its verdict and the open finding ids)
and logs it to `progress.jsonl` in the run directory; `status --brief` shows the latest.

**Provider quota waits** — Codex, Claude and Gemini quota rejections retry the same turn at the reported reset
when it fits the run-wide `--max-rate-limit-wait` budget (6 hours by default). Without a usable reset, the
pending dispatch uses backoff slots of 30, 60, 120 and 240 seconds, then HOLDs. A later dispatch starts at 30
seconds and shares the remaining run-wide wait budget. Set the budget to 0 for immediate HOLD.
`status --brief` shows the pending retry time, and plain `resume` continues a wait interrupted by `stop`.
A quota HOLD also names the other way out: `resume --<role>-vendor VENDOR --<role>-model MODEL` moves the limited
role to another provider and keeps the run.

**Plan Conformance** — In EXEC the reviewer and the shadow review the change against the approved plan, and an
EXEC approval needs their own run evidence (`self_run_evidence`; a review-pr report run without a test
command may approve statically).

**Secret scan** — On every route, `--lifecycle-mode off` included, the coordinator scans the lines the change adds
for hardcoded credentials (JWTs, `sk-` / `sk-ant-` / `sk-proj-` keys, AWS key ids, GitHub, Slack, Google and
Stripe live tokens, private-key blocks (a BEGIN marker followed by key material), and a key/secret/token/password
name given a long random-looking quoted literal that is not a publishable key)
before each EXEC review verdict and before the gate. A hit is a blocking finding for the author that names only
`path:line` and the rule, never the value; with no EXEC round left the run holds, and a review-pr report lists it.
The line is git's: a file with CR-only line endings is one line for git, so a hit anywhere in it is reported at line 1.
Exempt a deliberate test fixture with a `secret-scan-allow: <path or glob>` line in the work item (one per line).
Declare exemptions before starting the run. If a deliberate fixture or false positive appears later, start a new run with the exemption; resume uses the frozen work item.
The rules are one table (`scripts/content_rules.py`) with a scope per rule: the SECURITY stage scans the whole
delivery, files the run never touched included (a hit there is a NOTE, not a HOLD), with only the six rules it always had (private-key blocks, AWS key
ids, GitHub, Slack, Google and Stripe live tokens), and the marker does not exempt those; the JWT, `sk-` and
key-named-literal rules apply only to lines the run adds and to a review-pr post body.

**Known inherited failures** — When the base already fails some tests, declare each one with a `known-failure: <test id>` line in the work item (one per test).
To find the ids, run the configured test command on the base and copy the ids from its `FAILED`/`ERROR` lines (pytest) or its `FAIL:`/`ERROR:` headers (unittest, as `module.Class.method`).
The run freezes the lines at start; an edit takes effect at the next `resume`, which prints a NOTE and records the change.
Only the output of one complete pytest or unittest run is matched; anything else (another framework, a second test command, a truncated log, a collection error, `-x`) blocks as before. unittest `--failfast` cannot be detected, so do not combine it with known failures. The delivery report lists the declared failures the run accepted.

**Run Directory** — Each run's state, evidence, findings ledger, usage and reports live in its run
directory under `<repo>/.review-loop/runs/<UUID>/` (gitignored); legacy `.review-loop/sessions/` files are left on disk and never read.

**Problems found later** — `paired-session missed --run-dir RUN --text TEXT --stage plan|exec|gate|security|late|none`
records a problem that showed up after a delivery and the stage that missed it, in the run directory, its key log and
its report.

**Key logs** — A run directory mixes key files (metrics and decisions) with ordinary ones (prompts, transcripts,
stdout/stderr, tree snapshots, archives, contexts, temp files). When a run ends as `ACCEPTED`, `REPORTED` or `ABORTED`,
its key log is written to `<repo>/.review-loop/keylog/<run-id>/` and its `internal/*.tar` snapshots are deleted; an
ended run cannot restore them. `python3 scripts/clean_runs.py [--apply] [PATH ...]` slims finished runs, old ones
included. `--older-than-days N` takes only runs that ended at least N times 24 hours ago, by their recorded end time
(never file times; for `ABORTED`, the last recorded role turn end, or the abort time without one), for example
`--older-than-days 14` for two weeks. A more recent run, and a finished run without a usable recorded end time, is
skipped and left unchanged. Details: [key logs and slimming](paired_session/README.md#key-logs-and-slimming-finished-runs).

**Runs that are not finished** — `python3 scripts/list_runs.py` lists, over all repositories, the runs that are
stopped or waiting for acceptance, accepted but not on `main`, and in work. It reads only: it writes nothing, starts no
model and changes no run. Without a path it looks at the repositories beside this checkout, those in `~/Github`, and
`~/paired-runs/*/*/*`; a path is a repository, a folder of run folders or one run folder. A run is finished when it is
`ABORTED`, `REPORTED` or `CLOSED`, when its workspace is gone, or when it is `ACCEPTED` with nothing uncommitted and its
HEAD on `main` (or the repository has no `main`). An `ACTIVE` run whose lock nobody holds is shown as stopped. `--json`
prints one object per line. `--days N` leaves out runs without activity for N days and says how many (default 14; with
`--json` none unless given).

**Round Caps** — PLAN defaults to 3 rounds. Pre-gate EXEC defaults to 3, a gate FAIL gets up
to two fix rounds, the total is at most 5, and R4 can stop the run early. At an EXEC limit the coordinator adds up to
two rounds by itself while each author turn closes the earlier blockers
([rules](paired_session/README.md#rounds-the-coordinator-adds-by-itself-v3310)). At a round-limit HOLD the run writes a
proposal file, and `resume --add-rounds N` continues. With `auto_split_rounds` on (off by default) the run delivers
with open problems instead: the initial EXEC ships at round five with a follow-up. FINISH, POLISH-Q, DOCS and SECURITY writes, writer replay and rollback, and failed or timed-out
CLI turns use no EXEC round. Review findings block at CRITICAL, MAJOR or SECURITY
severity in correctness, data-loss, security or money. Findings carry a reachability statement. An empty
statement leaves an otherwise blocking finding blocking. With only non-blocking rows left and valid
evidence, a REVISE becomes `APPROVE_WITH_ADVISORY`. EXEC requires a passing configured test on the current tree
(or an operator [waiver for that exact tree](paired_session/README.md#waiving-the-configured-test-on-one-tree))
and the persistent reviewer's own evidence from checks they ran. Read-only roles can reuse the latest completed
tool-observed pass for the exact command and tree. A newer eligible failure supersedes that pass. An intact,
passing host record attached with `attach-verification` also supplies proof and still settles a sandbox-only
failure. A run that fails only on tests declared with `known-failure:` lines counts as passing; any other failing test still blocks.
The roles review independently, and missing host verification is never a finding. When test evidence
is the only obstacle, the run HOLDs without using a round: attach a passing host run, or waive the test for that tree
with `withdraw-findings` (naming the open `test-failure` row, if there is one), then run plain `resume`. The coordinator rechecks reused proof before the gate.
Open advisory rows go to the run's `backlog.md`. At `accept` the workspace `BACKLOG.md` (not when it is a symbolic link,
not a regular file or ignored by git; then the rows stay in `backlog.md`) gets only the open rows that need your decision
(under `## P1`) and the automatic-split follow-ups (under `## P2`), creating a missing section before `## Done`; the delivery
report lists every other open finding. See
[the advisory rules](paired_session/README.md#minor-only-review-revisions).

**Quality Polish (POLISH-Q)** — With lifecycle on, after the gate and FINISH, read-only specialists review the change: the language
reviewers for the changed file types (`go-reviewer`, `rust-reviewer`,
`frontend-security-reviewer`) plus `code-reviewer` and `silent-failure-hunter`; in a delivery run they report only
correctness, data-loss, security and money problems. A review-pr report run also has `python-reviewer` and
`pr-test-analyzer` and keeps every aspect. The quality
writers (a fresh simplifier, then test consolidation) are on by default for review-only runs and
code-quality-loop, and off on the main pipeline (turn them on with the operator setting `quality_writers` or
`--quality-writers both`, about +10 invocations); a writer's change is kept only when the tests pass and the reviews
approve it again, including an eligible advisory-only replay REVISE accepted as `APPROVE_WITH_ADVISORY`.
Other replay non-approvals roll it back with the reason. After a whole-group rollback,
new blockers outside every writer's changed files stay open for EXEC repair with the usual round-limit HOLD;
writer-file blockers and advisory rows are withdrawn, and operator-withdrawn rows stay withdrawn. The advisory fix round (`advisory_fix_round`,
`--advisory-fix-round true`; code-quality-loop turns it on, and a run without `--review-only` refuses it) gives the author one round for the open non-blocking
findings after the first clean POLISH-Q. Tune with `quality_focus` and `skip_quality_polish`.

Under quota pressure, keep the configured fresh shadow and drop specialists first with the one-way
`resume --skip-quality-polish true` on a lifecycle-on delivery run. This also skips POLISH-Q quality writers whose
batch is still unscheduled. A delivery run's specialist findings never block (v3.17.0). In a review-only run, existing
blockers still go through author fix and owner recheck, with one or two calls per owner, or eligible operator withdrawal
at the POLISH-Q fix HOLD. See the [resume details](paired_session/README.md#skipping-quality-polish-on-resume).

At a POLISH-Q specialist budget HOLD of a review-only run, apply the fix in the workspace and run plain `resume` on
v3.16.2 or later. If the run-wide POLISH-Q allowance can cover the owner rechecks, the owners review the edit before EXEC
replays. A delivery run held in the POLISH-Q fix leg by v3.16.x resumes under the v3.17.0 rule: on the tree POLISH-Q
reviewed it goes on to DOCS with no author turn, and a fix already in the workspace goes to the EXEC reviewer.
See [Recovering from a POLISH-Q specialist budget HOLD](paired_session/README.md#recovering-from-a-polish-q-specialist-budget-hold).

## File Structure

```
review-loop/
├── bin/paired-session            ← The coordinator CLI
├── paired_session/               ← The coordinator (coordinator.py and helpers), its tests, the operator reference
│   ├── README.md                 ← Operator reference for the coordinator CLI
│   ├── paired-session-config.example.json   ← Example operator profile
│   └── docs/                     ← Coordinator design notes
├── scripts/                      ← read_protocol.py, delivery_scope.py, security_preflight.py, materialize_pr.py,
│                                   the default gate prompt, run-skill-lint
├── docs/
│   ├── protocol/                 ← Shared protocol docs (single source of truth)
│   │   ├── loading.md / loading.json   ← Protocol loading contract and map
│   │   ├── paired-session-entry.md     ← Shared paired-session entry contract
│   │   └── reviewer-runtime.md / delivery-scope.md / loading-special-cases.md
│   ├── install-codex.md          ← Codex install and triggers
│   ├── paired-session-migration.md   ← From the legacy workflow to paired-session
│   └── history/                  ← Historical design and plan documents
├── .claude-plugin/               ← Claude Code plugin and marketplace manifests
├── .codex-plugin/plugin.json     ← Codex plugin manifest
├── .agents/
│   ├── skills/                   ← The four Codex skills
│   └── plugins/marketplace.json  ← Codex marketplace manifest
├── plugins/review-loop -> ..     ← Symlink the Codex marketplace resolves to the repo root
├── skills/
│   ├── review-loop/
│   │   └── SKILL.md              ← Entry: routes to paired-session
│   ├── paired-session/
│   │   └── SKILL.md              ← Paired-session coordinator entry
│   ├── code-quality-loop/
│   │   └── SKILL.md              ← Review-only paired run on the uncommitted change
│   ├── reorganize/
│   │   └── SKILL.md              ← Code file restructuring
│   ├── review-pr/
│   │   └── SKILL.md              ← Paired-session report mode (a PR, a ref or the local change)
│   └── guide/
│       └── SKILL.md              ← Usage guide
├── agents/
│   ├── executor.md                     ← Executor sub-agent
│   ├── reviewer.md                     ← Adversarial Reviewer
│   ├── code-reviewer.md                ← Code style + patterns
│   ├── code-simplifier.md              ← Complexity reduction
│   ├── silent-failure-hunter.md        ← Error handling review
│   ├── pr-test-analyzer.md             ← Test coverage review
│   ├── comment-analyzer.md             ← Comment quality review
│   ├── type-design-analyzer.md         ← Type design review
│   ├── go-reviewer.md                  ← Go static analysis
│   ├── rust-reviewer.md                ← Rust static analysis
│   ├── python-reviewer.md              ← Python static analysis
│   └── frontend-security-reviewer.md  ← Frontend security
├── review-loop-config.example.md ← Copy to .review-loop/config.md, uncomment what you change
├── .gitignore
├── LICENSE                       ← Apache 2.0
└── README.md
```

## License

Apache 2.0

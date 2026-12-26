# Migrating from `/review-loop` to paired-session (v2.10.0 default entry)

## What paired-session is
paired-session is a coordinator (`bin/paired-session`) that runs one author and one reviewer through PLAN and EXEC, applies fresh shadow/adversarial checks, and then, with `lifecycle_mode=on`, runs finish, quality polish, docs and security turns before DONE (acceptance pending). It owns gitignored run artifacts under `<repo>/.review-loop/runs/` and external private scratch, invocation limits. See [`paired_session/README.md`](../paired_session/README.md); the entry-switch design is [`paired_session/docs/v2.10-entry-switch.md`](../paired_session/docs/v2.10-entry-switch.md).

## Status in 3.0.0: runs saved by 2.13.x are refused
- The saved run format changed (state `version` 2). A run saved by review-loop 2.13.x or earlier is refused by every run command (`resume`, `accept`, `reject`, `note`, `abort`, ...) with one line: start a new run, or finish or abort it with review-loop 2.13.x (for example a pinned copy at `~/paired-runs/review-loop-v2.13.<n>`). `status` still reads it. Accept or abort open runs before upgrading. Since 3.28.1 `abort` also ends such a run directly.
- `skip_globs` / `--skip-globs` were removed; a profile that still sets `skip_globs` is refused as an unsupported key.

## Status in v2.13.0: legacy removed from routing
- Every `/review-loop` request (and the Codex review-loop request) hands off to paired-session: fresh work; an existing plan, used as the work item (PLAN drafts and reviews it again; `review-loop: an existing plan is used as the work item; paired-session drafts and reviews the plan again`); existing code as `run --review-only`.
- Refused, with one line saying what to do instead: `entry: legacy`, a legacy session resume, `--legacy` on review-pr and code-quality-loop, code-quality-loop `--reorganize` (run `/review-loop:reorganize` after the run), and a host that is not macOS (on every entry; since v3.3.0 native Windows is accepted too).
- A failed check before the coordinator starts refuses (or HOLDs) whether the `entry` key is set or not; nothing falls back to legacy.
- v2.13.1 deleted `/review-loop:legacy`, `/review-loop:plan`, `/review-loop:execute`, the Codex plan/execute skills, the Codex Stage 1 workflow and its agents, and the legacy protocol files, scripts and tests (ADR-16). The Codex "legacy review-loop workflow" request is refused with `review-loop: the legacy workflow was removed in v2.13.0; ask for review-loop without "legacy" (paired-session is the only entry)`. Plan-only work is `/review-loop:paired-session <work item> --plan-only`; an existing plan or a review of existing code is `/review-loop`. Legacy session files under `.review-loop/sessions/` are left on disk and never read.

## Status in v2.10.0
Superseded by "Status in v2.13.0" above; kept as history.
- **paired-session is the default entry.** A fresh `/review-loop <work item>` (Claude) or a fresh review-loop request (Codex) with no `entry` key in `.review-loop/config.md` hands off to the `paired-session` skill, which runs the coordinator with `--lifecycle-mode on`.
- A request to review code that already exists (code-exists) hands off as `run --review-only` (D-LG1): no PLAN phase; the EXEC review of the change against `HEAD`, or `--base <ref>` when you name a base, is round 1. Unrelated dirty work is not a code-exists signal.
- Plan-exists and existing-session states stay legacy, as do `/review-loop:plan` and `execute`. `/review-loop:review-pr` follows `entry` (see Review-pr below). Legacy `/review-loop:execute --review-only` is retired; its paired-session equivalent is `run --review-only`, and `--max-exec-rounds 1` sets the EXEC round cap while the default lifecycle and the required gate remain enabled (not a skill route).
- Nothing is removed: the legacy workflow stays available through `entry: legacy`, `/review-loop:legacy`, or (Codex) "use the legacy review-loop workflow".
- New runs need no permission probe (see Safety modes; since v3.7.0 there is no probe and no strict mode). A run started by another release continues: when the bundled gate prompt differs, the next dispatch prints one NOTE and uses this release's gate prompt. Saved off runs resume, accept, reject, note and abort normally (`--lifecycle-mode off` is the supported stop-after-gate route).

## Deprecation status (v2.12.0)
Superseded by "Status in v2.13.0" above ("Nothing is removed" no longer holds); kept as history.
The legacy workflow was deprecated in v2.12.0: the owner ruled the ADR-6 replacement gate met on field evidence (ADR-6 amendment D-READY, 2026-10-05, in `DECISIONS.md`). From v2.12.0 an explicit choice of legacy printed a one-line deprecation notice; since v2.13.0 every remaining way to choose it is refused with the removal sentence `<entry>: the legacy workflow was removed in v2.13.0; <what to do instead>`.

The legacy code is removed only after every precondition below holds, so that nothing only legacy can do is lost:

| Removal precondition | Status (2026-10-07) | Rows in the [legacy map](#legacy--paired-session-map-after-v2110) |
|---|---|---|
| `review-pr` ported to paired-session (D-LG2) | ported (LG2-a to LG2-d, entry routing LG2-c); closing check passed 2026-10-06 (PR NYTC69/review-loop#6: one real PR review through the default entry, REPORTED complete, no post) | `/review-loop:review-pr`; comment-analyzer, type-design-analyzer |
| `code-quality-loop` retired onto `run --review-only` + POLISH-Q (Q6) | retired onto the review-only entry (CQL-RETIRE: `/review-loop:code-quality-loop` runs the review-only entry; `--legacy` is refused since v2.13.0); capability 1 (the writers) shipped in v2.12.5, capability 3 (the analyzers) went with D-LG2, capabilities 2, 4, 5 and 6 are dropped | `/review-loop:code-quality-loop`; code-simplifier and test-consolidation writers |
| Every legacy-map row has a final owner answer | answered 2026-10-07 (ADR-15): 10 retire, 3 covered, 4 port (the owner moved L100 from covered to port the same day); L133 Linux dropped (macOS only for now) | the rows marked "(ADR-15)", and L100 |
| The port rows ship | L117 shipped (D09 POLISH-Q, v2.12.5-6), L120 shipped (v2.12.8), L100 `resume --add-rounds` and L105 shipped (v2.12.9) | the "port" rows |
| L133 Linux | dropped (owner 2026-10-07, ADR-15 amendment): macOS only for now; legacy removal does not wait for Linux, and after removal a non-macOS host gets a clear refusal instead of the legacy fallback | `Linux (legacy works today)` |

The owner answered the 18 legacy-map rows provisionally on 2026-10-05 (ADR-13, D-OWNER-1005) and finally on
2026-10-07 (`DECISIONS.md` ADR-15, D11-1006); the final answers replace the provisional ones.

All ADR-15 rows are settled as of v2.12.9: L105 `review_focus`, `review_style`, `quality_focus` and L100 `resume --add-rounds` shipped;
L107 `adversarial_gate_skip_paths` is retired (its paired-session key `skip_globs` / `--skip-globs` was removed in 3.0; a profile that still sets it is refused).
The removal itself follows ADR-16 (routing in 2.13.0, deletion in 2.13.1, loader and lint in 2.13.2).

L133 Linux is dropped (macOS only for now): no Linux run is planned.

The retired rows need no paired-session equivalent (the capability goes away with legacy); the covered rows and the
shipped port rows (L117, L120, L100, L105) need no further work.

M7, the seeded-defect comparison, no longer gates removal; it stays an optional cost and quality study.

## Status in v2.9.x (for reference)
In v2.9.x the legacy workflow was the default and `entry: paired-session` was an experimental opt-in; without the key `/review-loop` printed a one-line implicit-entry notice.

## The `entry` key (from v2.13.0)
`entry` is documented in `review-loop-config.example.md`. A missing key and `entry: paired-session` route the same way;
the explicit value only changes the entry notice. `entry: legacy` is refused since v2.13.0 (remove the line); any other
value, a duplicate key or an unreadable config prints a warning and routes as a missing key. A failed check before the
coordinator starts refuses with the reason, whatever the key says (unavailable background or outside-sandbox execution
is reported as HOLD); nothing falls back to legacy. `/review-loop:legacy <work item>`, `/review-loop:plan` and
`/review-loop:execute` (Claude) were deleted in v2.13.1; the Codex request "use the legacy review-loop workflow",
review-pr's `--legacy` and the Codex "legacy review-pr workflow" request are refused. The explicit entry `/review-loop:paired-session <work item>` (Claude) remains available and, like the default entry, follows the selected lifecycle mode (default `on`; `off` is supported). `--plan-only` on it maps to `run --stop-after-plan`.

## What is and is not routed
| Situation | Result |
|---|---|
| Fresh work item, `entry` absent or `paired-session` | paired-session |
| `entry: legacy` | refused (v2.13.0): remove the key |
| An invalid value, a duplicate key or an unreadable config | a warning, then as a missing key |
| Plan already exists | paired-session, with the plan as the work item (PLAN drafts and reviews it again) |
| Code already implemented (task-relevant changes; unrelated dirty work does not count) | paired-session `run --review-only` |
| Existing legacy session / explicit resume | refused (v2.13.0): start a new run with the session's plan or work item |
| `/review-loop:review-pr` (Claude) or a PR review request (Codex), `entry` absent or `paired-session` | paired-session report mode (Review-pr below) |
| review-pr with `entry: legacy`, `--legacy` or "the legacy review-pr workflow" | refused (v2.13.0) |

Before the handoff the entry checks the host (macOS on every entry), that both `codex` and `claude` are on PATH (whatever vendors the roles use), background or outside-sandbox execution and the Codex home; the paired-session skill then establishes a dedicated worktree for fresh work and a test command, asking only when it cannot. Review-only entries use the worktree that holds the existing change and skip the dedicated-worktree question. A failed check before the first `bin/paired-session` command refuses (or HOLDs), with the key set or absent; nothing falls back to legacy. From the first `bin/paired-session` command on, a refusal or HOLD is reported. Legacy sessions are not imported into paired-session; an existing plan enters as the work item. A paired run is resumed only with `paired-session resume` and its original options; the two workflows never cross.

## Notices and warnings you will see
Printed by the `/review-loop` skill text (from v2.13.0; Claude and Codex alike):
- No `entry` key: `review-loop: paired-session entry (the default entry)`
- `entry: paired-session`: `review-loop: paired-session entry (entry set in .review-loop/config.md)`
- `entry: legacy`: `review-loop: the legacy workflow was removed in v2.13.0; remove "entry: legacy" from .review-loop/config.md (paired-session is the only entry)`
- Any other value (quoted or differently cased included): `review-loop: entry "<v>" is not valid (paired-session is the only entry); using paired-session`
- Duplicate `entry` key or unreadable config: `review-loop: entry could not be read (<reason>); using paired-session`
- A plan already exists: `review-loop: an existing plan is used as the work item; paired-session drafts and reviews the plan again`
- A legacy session resume: `review-loop: the legacy workflow was removed in v2.13.0; legacy sessions cannot be resumed: start a new run with the session's plan or work item`
- A host that is neither macOS nor native Windows: `review-loop: paired-session needs macOS or native Windows; Linux (WSL included) and other hosts are not supported`
- A failed check before the coordinator starts: `review-loop: paired-session entry refused (<reason>)` (unavailable background or outside-sandbox execution: HOLD)
- Codex, a request for "the legacy review-loop workflow": `review-loop: the legacy workflow was removed in v2.13.0; ask for review-loop without "legacy" (paired-session is the only entry)`
- review-pr, no `entry` key: `review-pr: paired-session report mode (the default entry)`
- review-pr, `entry: paired-session`: `review-pr: paired-session report mode (entry set in .review-loop/config.md)`
- code-quality-loop, no `entry` key: `code-quality-loop: paired-session review-only run (the default entry)`
- code-quality-loop, `entry: paired-session`: `code-quality-loop: paired-session review-only run (entry set in .review-loop/config.md)`

## Review-pr
`/review-loop:review-pr` (Claude) and the Codex `review-pr` skill follow `entry` (owner answer Q-R8, which supersedes E-8 for
review-pr only). The paired route is report mode (`run --review-only --review-report`): a PR, a ref or the local change is
reviewed by the EXEC reviewer, the shadow, the gate, the selected specialists and the security stage, and the result is
`review-report.md` in the run directory. No role writes; nothing is fixed, committed or pushed. A PR or ref is reviewed in a
temporary clone under the run root, removed only when you agree. No tests run unless you confirm a test command for the
review. Posting the report as one `gh pr review --comment` is a separate request, after a secret scan and a second
confirmation of the full body. Differences from legacy review-pr: `simplify` (a writer) is refused with the pointer
`run /review-loop:code-quality-loop on the change (its POLISH-Q simplifier)`; `parallel` does not apply; findings arrive in the report at the end, not after each agent. The contract is the
Review-PR entry in `docs/protocol/paired-session-entry.md`; the design is `paired_session/docs/review-pr-port.md`.

## Author and reviewer roles are inverted
Legacy: Claude executes, Codex reviews. paired-session defaults to the reverse: Codex is the author and Claude is the reviewer. Roles come from an operator-owned profile outside the workspace: the one you name, otherwise `~/.config/review-loop/paired-session.json` when it exists (it then replaces `.review-loop/paired-session.json`); not from `reviewer` or `executor_model`; without one the defaults above apply. `.review-loop/paired-session.json` may hold non-program limits only (role/vendor/program keys there are refused), and `--config` replaces it rather than layering. Models are operator-set (ADR-9); a role without one gets its vendor's default (Claude `claude-opus-5-5`, Codex `gpt-6.1-sol`, ADR-12), and the Step 3.4 gate defaults to the author's vendor (ADR-10), so the default gate is Codex.

## Safety modes
Since v3.7.0 `efficient` is the only mode ([`paired_session/docs/efficient-mode.md`](../paired_session/docs/efficient-mode.md)): every sandbox and the secret checks apply, a global-config change is noted, and there is no permission probe and no waiver. `permission-probe` is refused ("permission-probe was removed in v3.7.0; runs do not need it (use resume to continue a held run)"). `--strict`, or `"safety_mode": "strict"` in a profile, prints one NOTE and the run continues in the default mode; a run saved strict resumes in the default mode with the same NOTE. `--accept-unverified-claude-author` and `--accept-probe-skip` are refused as removed options; `--accept-unverified-codex-cli` prints one NOTE and is ignored; `--skip-probe` is a no-op. Two HOLDs apply: a reviewer, gate or shadow turn that changes the workspace is void (the workspace is restored and the turn re-dispatched once; a second change or a failed restore is a HOLD), and an author turn that changes HEAD or the branch (a commit, reset or checkout) is a HOLD.

## Config mapping
Which `.review-loop/config.md` keys map to which run options, and which only warn, is defined once in
`docs/protocol/paired-session-entry.md` (Profile and settings); the table below lists every legacy key. What differs
from legacy: the caps are hard (a HOLD, continued with `resume --add-rounds N`), not a prompt, and unset defaults are
plan 3 / exec 4 rounds (legacy 3/3); `auto_commit` applies to review-only runs only (`false` keeps the accepted change
uncommitted; their default is one local commit at `accept`), while the main pipeline takes it from the operator
profile; `handsfree` only means that the paired-session skill cannot ask its stage A questions. It still accepts by
the [acceptance rules](protocol/paired-session-entry.md#done-and-acceptance) and never runs `reject`.

## Legacy → paired-session map (after v2.11.0)
History: the map as it stood when legacy was removed (v2.13.0/v2.13.1); nothing in it is pending.
Every legacy entry, flag, skill, config key and step, with its paired-session equivalent. Source: the legacy-gap inventory of 2026-10-05, updated for D-LG1 (review-only entry, v2.11.0), the D-LG2 design and the
final owner answers of 2026-10-07 (ADR-15).

Status values:
- **covered**: an equivalent exists, or none is needed once legacy is gone (marked "none needed").
- **planned**: designed or scheduled, under the named decision. M7 is the seeded-defect comparison.
- **(ADR-15)** marks the owner's final answer of 2026-10-07 for the 18 rows of the decision sheet. **retire**: the
  capability is not carried over; it goes away with legacy. **covered**: as above. **port**: paired-session gains an
  equivalent; the row names where it shipped. **dropped**: L133, Linux is not supported for now (macOS only).
  `Lnn` is the row's line at `57cb6cf`, from which the decision sheet was built.

**Entries and skills**

| Legacy | paired-session equivalent | Status |
|---|---|---|
| `/review-loop` with fresh work (Claude), a fresh review-loop request (Codex) | the paired-session skill runs `run` with the selected lifecycle mode (default `on`; `off` supported) | covered |
| Code-exists auto-route (review an existing change) | `run --review-only [--base <ref>]` (D-LG1) | covered |
| `/review-loop:execute --review-only` | `run --review-only` (the legacy command was deleted in v2.13.1) | covered |
| Plan-exists auto-route | none: the PLAN author drafts again, and legacy plans are not imported | covered (ADR-15) (L75) |
| `/review-loop:plan` (both hosts) | `run --stop-after-plan`: `/review-loop:paired-session <work item> --plan-only` (Claude), or a request to stop after the plan (Codex, PSE) | covered |
| `/review-loop:execute --session <uuid>` | `resume` of a paired run (after `--stop-after-plan`) | covered |
| `/review-loop:execute --plan <text\|path>` | plan text in `WORKITEM.md`, then drafted and reviewed again (no `plan_source` import) | covered (ADR-15) (L78) |
| `--stop-after exec-round` | operator CLI `--max-exec-rounds 1` (not a skill route): a HOLD when a second EXEC round would be needed | covered |
| `--stop-after before-polish` / `before-docs` / `before-security` | none; a HOLD plus `resume` partly substitutes | retire (ADR-15) (L80) |
| `--stop-after before-delivery` | DONE = acceptance pending | covered |
| `--accept-external-state` | none needed: external drift is a HOLD by design | covered |
| Resume of a legacy session | none needed: paired runs resume with `resume`; legacy sessions are not imported | covered |
| `/review-loop:review-pr` | report mode on a materialized PR copy (D-LG2; nothing is posted unless the operator opts in); `simplify` is refused with the pointer `run /review-loop:code-quality-loop on the change (its POLISH-Q simplifier)` | covered (LG2); closing check passed 2026-10-06 (PR NYTC69/review-loop#6) |
| `/review-loop:code-quality-loop` | `run --review-only` + POLISH-Q (D09 = A; `paired_session/docs/cql-retirement.md`) | covered (CQL-RETIRE); `--legacy` is refused since v2.13.0 |
| `/review-loop:reorganize` | none needed: a standalone tool without review-loop state | covered |
| `/review-loop:guide` (both hosts) | describes paired-session | covered |
| `/review-loop:legacy`, `entry: legacy`, the Codex "legacy review-loop workflow" request | none needed: they go away with legacy | covered |
| Stage A fallback to legacy (key absent) | none after retirement: the default entry must refuse, with new wording | retire (ADR-15) (L89) |
| Handsfree reviewer decisions (`DECISION:`) | every author question is a HOLD for a human | retire (ADR-15) (L90) |

**Config keys** (`.review-loop/config.md`)

| Key | paired-session equivalent | Status |
|---|---|---|
| `reviewer`, `codex_reviewer_backend` | role vendors from the operator profile or `--reviewer-vendor` | covered |
| `reviewer_model`, `executor_model` | `--reviewer-model` / `--author-model` or the operator profile; warned when set to anything other than empty or `inherit`, not applied | covered |
| `codex_reviewer_model`, `codex_executor_model` | `--reviewer-model` / `--author-model` or the operator profile; silently ignored | covered |
| `judgment_model`, `cheap_model` | per-role models only; no tiering of specialists | retire (ADR-15) (L99) |
| `soft_limit_plan`, `soft_limit_exec` | `--max-plan-rounds` / `--max-exec-rounds`: the caps HOLD; at an EXEC limit the coordinator first adds up to two rounds while each closes the earlier blockers (`auto_exec_rounds`). With `auto_split_rounds` on (off by default) the run delivers with open problems: PLAN gets up to two automatic rounds with an early cut, and the initial delivery EXEC uses round five. At an eligible HOLD, `resume --add-rounds N` (1-10) continues the same run with N more rounds of the phase. The saved cap stays and `round_extensions` records the grant. | port (owner 2026-10-07, after ADR-15's "covered"): `resume --add-rounds N` (L100) |
| `auto_commit` | review-only runs: `.review-loop/config.md` `auto_commit: false` keeps the accepted change uncommitted (default: one hook-free local commit on accept); main pipeline: operator-profile `auto_commit` | covered |
| `commit_message_prefix` | none: the commit message is fixed | retire (ADR-15) (L102) |
| `docs_file` | `--docs-file` | covered |
| `handsfree` | stage A questions fail; `accept` follows the DONE acceptance rule; `reject` and `withdraw-findings` are never run | retire (ADR-15) (L104) |
| `review_focus`, `review_style`, `quality_focus` | `--review-focus` / `--review-style` / `--quality-focus`, frozen at run start (L105) | port (ADR-15); shipped in v2.12.9 |
| `skip_quality_polish` | `--skip-quality-polish` | covered |
| `adversarial_gate_skip_paths` | none: `skip_globs` was removed in 3.0, so nothing skips the gate; the lifecycle refuses `--adversarial-gate off` | retire (ADR-15) (L107) |
| `cross_vendor_review` | the default roles are cross-vendor; no same-vendor detection | retire (ADR-15) (L108) |
| `context_persist_threshold` | none needed: state lives in the run directory | covered |
| `entry` | none needed: goes away with legacy | covered |

**Workflow steps and integrations**

| Legacy step | paired-session equivalent | Status |
|---|---|---|
| Plan drafting and review; implementation and execution review; stuck detection; terminal adversarial gate (3.4); quality-polish specialists (3.5: language reviewers, code-reviewer, silent-failure-hunter, pr-test-analyzer); docs (3.6); security (3.7); delivery gate and `auto_commit`; evidence and usage | PLAN / EXEC with shadow, FIELD-5 structural HOLD, gate, POLISH-Q, DOCS, SECURITY, accept, receipts and `usage.json` | covered |
| code-simplifier writer (3.5.4), test-consolidation writer (3.5.5) | POLISH-Q quality writers (D09 capability 1, v2.12.5) | port (ADR-15): shipped as D09 POLISH-Q, v2.12.5-6 (L117) |
| comment-analyzer, type-design-analyzer (review-pr, code-quality-loop only) | specialists of the review-pr report mode (D-LG2) | covered for review-pr (LG2); code-quality-loop: dropped from the fixing route under D09 (report mode keeps them) |
| Dispute / triage of a finding | owner-only disposition; operator `note` | retire (ADR-15) (L119) |
| Chinese delivery report with findings, rounds and token totals | `delivery-report.md` on both accept routes: findings per severity with their final status, rounds, verdicts, tokens per vendor; `accept` prints its path | port (ADR-15): shipped in v2.12.8 (L120) |
| Push / PR | none in either workflow; `accept` refuses external delivery | covered |
| Compass BACKLOG close | none needed: legacy never closed items either; no close stage (D-3) | covered |
| Compass checkpoint injection, MemPalace historical context | none | retire (ADR-15): MemPalace is no longer used (L123) |

**Runtimes and platforms**

| Legacy | paired-session equivalent | Status |
|---|---|---|
| Claude Code plugin; Codex Stage 1 (natural-language triggers) | `skills/paired-session` and `.agents/skills/paired-session` with the shared entry contract | covered |
| `reviewer: codex \| subagent`, `.codex/agents/*.toml`, `scripts/run_claude_reviewer.py` | the coordinator launches its own role CLIs | covered |
| Parallel reviewer fan-out | none needed: roles run in sequence (wall time only) | covered |
| macOS | the full path | covered |
| Linux (legacy works today) | since v2.13.0 a non-macOS host is refused on every entry; since v3.3.0 native Windows is accepted and Linux (WSL included) still refused (`paired-session needs macOS or native Windows; Linux (WSL included) and other hosts are not supported`); no real Linux run recorded | dropped (owner 2026-10-07, ADR-15 amendment): macOS only for now; legacy removal does not wait for Linux, and after removal a non-macOS host gets a clear refusal instead of the legacy fallback (L133) |
| Windows | unsupported in legacy; paired-session supports native Windows since v3.3.0 (ADR-20): `--detach` and gemini roles are refused, Git for Windows required | covered |
| CI and off-macOS tests | GitHub Actions runs the tests on Linux and macOS (D08; the workflow lives on the `ci/**` branches); the macOS-only tests are skipped on Linux | covered (ADR-15) (L135) |

**Owner answers:** the 18 rows marked (ADR-15) were answered provisionally on 2026-10-05 (D-OWNER-1005) and finally
on 2026-10-07 (ADR-15, D11-1006, with the owner's same-day changes: L100 moved from covered to port, a continue
command at the round-limit HOLD; L133 dropped, macOS only for now): 10 retire, 3 covered, 4 port, L133 dropped. The owner's note on L123: "mem palace早就被踢出去了, 我们现在完全不用他. 不用对齐这个."

Push and PR delivery stays an owner decision (D8).

**Must stay runnable for M7:** M7 is optional since the ADR-6 amendment D-READY (2026-10-05); if it is run, its legacy arm needs these from a pinned copy, even if the live plugin drops them:
- `execute --review-only` with `--stop-after exec-round` or `before-polish`;
- `reviewer: subagent`;
- `adversarial_gate_skip_paths`;
- `skip_quality_polish`;
- handsfree.

## Known gaps
Details and evidence: [`paired_session/docs/1c-safety-controls.md`](../paired_session/docs/1c-safety-controls.md) and ADR-11 in `DECISIONS.md` (added with the lifecycle in the same release).
- **1C remains an inventory, not a closure.** Owner decision E-12 (2026-10-04) means it no longer gates the default entry; it does not mean these gaps are fixed. The lifecycle runs with a sandboxed author, fresh reviewers and the adversarial gate on; no permission probe exists since v3.7.0.
- Several controls (for example the Codex author sandbox and the hook/credential flags) are verified only by offline tests of generated flags; their equivalence to a real `codex exec` is unverified.
- A headless `claude -p` session cannot drive a run the usual way: the skill starts `run` in the background and ends its turn to wait, and `-p` then exits and kills the background run mid-turn. Use an interactive session. If you must run headless (macOS only), say so in the prompt, so the agent starts the command with `--detach` and follows it with `wait`. A run cut off this way is recovered with `resume --retry-uncertain` (also for a probe turn cut off under an earlier release); the agent checks the cut-off turn and asks you first.
- The per-round change detection cannot see gitignored files or `.git`, ignored files are not inventoried on real runs, and Git hooks are neither run nor blocked.
- `accept` and `reject` have no operator authentication. At DONE, after the reviewer's approval and the gate's pass, the host accepts by itself and reports it, except as the [acceptance rules](protocol/paired-session-entry.md#done-and-acceptance) say. Rejection requires your explicit decision.
- The candidate-tree isolation track (separate candidate checkouts and coordinator-run test sandboxes) remains later hardening, not part of v2.10.0. There is no Compass BACKLOG close stage (owner decision D-3).
- External delivery (push, PR, merge) is not available; with `auto_commit` on, acceptance makes one local commit only.
- A workspace trust entry that the installed CLI writes into its home's `config.toml` (outside the worktree) is noted
  like any other global config change, never held on; the coordinator does not revert it.
- Concurrent runs need one absolute `CODEX_HOME` each; see [`paired_session/docs/concurrent-runs.md`](../paired_session/docs/concurrent-runs.md).

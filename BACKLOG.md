**Last updated**: 2026-12-15

## P0 — blocker / must-do-now

## P1 — high priority

- Reviewer guidance and validator disagree on an empty `reachability` (news-triton-data, poker-news-bot run f683da38, v3.26.0): guidance says it may be empty for category `other`, `context_reachability_error` rejects any empty `theoretical` row, and the protocol-error retry only repeats the verified-claims text, so POLISH-Q HOLDed 4 of 4 reviewer turns. Fix: make guidance and validator agree and put the actual error (row, field) in the retry note; check reviewer, shadow, gate and stage reviewers. Planned as v3.27.1. Details: .compass/results/field-reports/2026-12-15_reachability-empty.md (added 2026-12-15)

## P2 — normal

- Coordinator test harness puts scratch under the literal /tmp (`scratch_test_helpers.isolate_scratch` via `winplat.temp_root()`; `test_real_coordinator.py` roots under `paired_session/test-tmp`), so every reviewer sandbox run of this repo's configured tests fails in setUp and each WI needs a host attach-verification. Honour TMPDIR so the reviewer can run the tests itself. (Fable gate advisory, WI-TEWITHDRAW, 2026-12-15)

## P3 — nice to have / someday

- Operator controls follow-ups (poker-news-bot run d96cf0be, poker-tools run f618f99c, WI-OPQUEUE, WI-TEWITHDRAW). (added 2026-12-12, updated 2026-12-15)
  - `abort` ignores other explicit settings such as --max-plan-rounds without changing a later resume.
  - Test waiver: the same test-evidence HOLD can occur with no `test-failure` row to withdraw (an EXEC approval without an observed test run, or only the shadow's run failed). Real runs on 2026-12-14 (realrun-tewithdraw r1-r3) hit exactly this: the reviewer skipped the test and claimed it ran. The waiver cannot be used there; the way on is attach-verification.
  - Test waiver: with lifecycle on, a DOCS-stage write changes the tree and needs test evidence again, and that stop has no row to withdraw.
  - Waiver drift check: the gate can still dispatch on a changed tree when only the shadow relied on the waiver and the workspace changes during a gate quota wait (`_refuse_waiver_drift` checks only the reviewer receipt).

The detailed acceptance cases and original finding IDs for WI-P3-05 through WI-P3-08 are in `git show c1fdb33:BACKLOG.md`.

- WI-P3-05 — Vendor switching, Gemini retries and real-run validation. (added 2026-12-02)
  - Verify saved binary selection, switch-back and retry classification with offline fixtures. Close the real-run check after a paid agy turn with a working login.
- WI-P3-06 — Independence scans, frozen dispatch and host policy. (added 2026-12-02)
  - Cover vendor names in paths and logs, attributed verdicts, credential-name changes and saved dispatch. Check managed Claude policy if observed.
- WI-P3-07 — Quota-aware specialist selection (GR-7). (added 2026-12-02)
  - Define the quota source, stale or missing data behavior, and optional specialists. Preserve mandatory checks, shadow and resume decisions.
- WI-P3-08 — Native Windows evidence and platform scope (ADR-20). (added 2026-12-02)
  - Verify Git Bash paths on native Windows. Windows detach and official Linux/WSL support await an owner decision.

## Done (most recent five, oldest first)

- ~~WI-P3-04 — Operator notes, parked runs and acceptance controls.~~ (closed 2026-12-03, c1fdb33)
- ~~WI-E — Keep prior reviewer verdicts out of operator notes delivered to fresh roles.~~ (closed 2026-12-03, e4eb4d0)
  - Preserve the operator’s substantive decision and ordinary tool names. Cover new and previously saved notes. Rejection routing shipped in v3.20.0.
- ~~WI-FIELD — field reports: stale finding text after add-rounds, attach-verification command mismatch, abort needing every original flag, Gemini gate schema 400.~~ (closed 2026-12-12, v3.25.1)
- ~~WI-OPQUEUE — PLAN-author note at a PLAN round-limit HOLD; queued gate change without a HOLD (queue-gate).~~ (closed 2026-12-13, v3.26.0)
- ~~WI-TEWITHDRAW — operator waiver of a sandbox test failure at the test-evidence HOLD; queue-gate refuses unused flags, restores state on a failed apply, documents --gemini-bin precedence.~~ (closed 2026-12-15, v3.27.0)

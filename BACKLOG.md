**Last updated**: 2026-12-13

## P0 — blocker / must-do-now

## P1 — high priority

## P2 — normal

## P3 — nice to have / someday

- Operator controls follow-ups (poker-news-bot run d96cf0be, poker-tools run f618f99c, WI-OPQUEUE run a5badb1d). (added 2026-12-12, updated 2026-12-13)
  - Feature, needs owner OK: an operator escape hatch for a coordinator-raised test-failure row at TEST_EVIDENCE_HOLD (withdraw-findings is refused there).
  - `abort` ignores other explicit settings such as --max-plan-rounds without changing a later resume.
  - README: when queue-gate omits --gemini-bin, an explicit --gemini-bin of the running coordinator wins over the saved path; document that.
  - queue-gate does not refuse every flag of other actions (for example --resume-timeout), although the README says so; narrow the sentence or extend the list.
  - `_apply_queued_gate`: if the state save fails and the save inside hold() then succeeds, the HOLD text wrongly says the change was not applied (the next resume still runs the queued gate). Restore the pre-apply config, role changes, manifest and gate_queue_settled before hold().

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

- ~~WI-P3-03 — Post-gate recovery, audit records and backlog delivery.~~ (closed 2026-12-03, c1fdb33)
- ~~WI-P3-04 — Operator notes, parked runs and acceptance controls.~~ (closed 2026-12-03, c1fdb33)
- ~~WI-E — Keep prior reviewer verdicts out of operator notes delivered to fresh roles.~~ (closed 2026-12-03, e4eb4d0)
  - Preserve the operator’s substantive decision and ordinary tool names. Cover new and previously saved notes. Rejection routing shipped in v3.20.0.
- ~~WI-FIELD — field reports: stale finding text after add-rounds, attach-verification command mismatch, abort needing every original flag, Gemini gate schema 400.~~ (closed 2026-12-12, v3.25.1)
- ~~WI-OPQUEUE — PLAN-author note at a PLAN round-limit HOLD; queued gate change without a HOLD (queue-gate).~~ (closed 2026-12-13, v3.26.0)

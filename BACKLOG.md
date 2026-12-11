**Last updated**: 2026-12-12

## P0 — blocker / must-do-now

## P1 — high priority

## P2 — normal

## P3 — nice to have / someday

- Field-report follow-ups not in v3.25.1 (poker-news-bot run d96cf0be and poker-tools run f618f99c, 2026-12-11; features, need owner OK): a PLAN-author note at a PLAN round-limit HOLD, delivered with the next add-rounds turn; a queued gate-vendor change applied before the gate's first dispatch (today it needs a HOLD); an operator escape hatch for a coordinator-raised test-failure row at TEST_EVIDENCE_HOLD (withdraw-findings is refused there). Review notes: abort ignores other explicit settings such as --max-plan-rounds without changing a later resume. (added 2026-12-12)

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

- ~~WI-P3-02 — Review convergence, gate evidence and stale comparison records.~~ (closed 2026-12-03, c1fdb33)
- ~~WI-P3-03 — Post-gate recovery, audit records and backlog delivery.~~ (closed 2026-12-03, c1fdb33)
- ~~WI-P3-04 — Operator notes, parked runs and acceptance controls.~~ (closed 2026-12-03, c1fdb33)
- ~~WI-E — Keep prior reviewer verdicts out of operator notes delivered to fresh roles.~~ (closed 2026-12-03, e4eb4d0)
  - Preserve the operator’s substantive decision and ordinary tool names. Cover new and previously saved notes. Rejection routing shipped in v3.20.0.
- ~~WI-FIELD — field reports: stale finding text after add-rounds, attach-verification command mismatch, abort needing every original flag, Gemini gate schema 400.~~ (closed 2026-12-12, v3.25.1)

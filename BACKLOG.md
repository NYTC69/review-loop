**Last updated**: 2026-12-11

## P0 — blocker / must-do-now

## P1 — high priority

## P2 — normal

- attach-verification silently accepts a record whose `--command` differs from the configured test command, so the record never counts and the run keeps HOLDing with "EXEC APPROVE needs test evidence" (from poker-tools TEXT2 run f618f99c, v3.24.0, 2026-12-11): `command_invokes_test` needs an exact string match, the configured command was `/bin/bash <run>/test.sh` and the operator attached `bash <run>/test.sh`. `status` showed the records as `current` and `shown_to_reviewer: true`, and the reviewer even withdrew the sandbox `test-failure` finding citing the record, yet the coordinator kept converting APPROVE to REVISE + TEST_EVIDENCE_HOLD three times. Fix: refuse (or warn and print the configured command) at attach time when `--command` does not match, and name the mismatch in the TEST_EVIDENCE_HOLD reason when a current record exists for the tree but does not match. Also: `withdraw-findings` is refused at TEST_EVIDENCE_HOLD, so there is no operator escape hatch for a coordinator-raised `test-failure` row there. (added 2026-12-11)
- `resume --add-rounds N` at a PLAN/EXEC round-limit HOLD delivers stale finding text to the author (from poker-news-bot run d96cf0be, 84247da, 2026-12-11; report ~/3Cats/poker-news-bot/.compass/results/2026-12-10_review_leftovers/rl_issue_round_limit_extension.md): `worktree_lifecycle.delivered_findings` copies only id/severity/file/summary/failure_scenario, so the `round-limit-extension` delivery omits each finding's latest `status_history` still_open evidence; the author repeated wording-only edits for two extension rounds. Fix: carry the latest reviewer evidence per finding in every delivered_findings delivery. Same report, lower priority: terminal actions such as `abort` are refused with "resume configuration differs: max_invocations" unless every original CLI flag is repeated (read the frozen config); no PLAN-author note at a PLAN round-limit HOLD (feature); a queued gate-vendor change applied before the gate's first dispatch (feature). (added 2026-12-11)

## P3 — nice to have / someday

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

- ~~WI-P3-01 — Reconcile shipped fixes and close resume/header coverage gaps.~~ (closed 2026-12-02, c1fdb33)
- ~~WI-P3-02 — Review convergence, gate evidence and stale comparison records.~~ (closed 2026-12-03, c1fdb33)
- ~~WI-P3-03 — Post-gate recovery, audit records and backlog delivery.~~ (closed 2026-12-03, c1fdb33)
- ~~WI-P3-04 — Operator notes, parked runs and acceptance controls.~~ (closed 2026-12-03, c1fdb33)
- ~~WI-E — Keep prior reviewer verdicts out of operator notes delivered to fresh roles.~~ (closed 2026-12-03, e4eb4d0)
  - Preserve the operator’s substantive decision and ordinary tool names. Cover new and previously saved notes. Rejection routing shipped in v3.20.0.

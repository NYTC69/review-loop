**Last updated**: 2026-12-15

## P0 — blocker / must-do-now

## P1 — high priority

## P2 — normal

- Legacy-release test fixtures still need a writable literal /tmp: `test_gate_once.LegacyGateResumeTests` and `test_v319hold.HoldExitTests` run an older coordinator commit (e.g. `RELEASED = '31b6593'`) that takes the workspace lease and probe locks under /tmp, so in a sandbox that only allows TMPDIR they fail (17 of 2158 in a Claude-shaped sandbox-exec full run, 2026-12-15) and 3 empty `tmp*` dirs stay in TMPDIR. Skip them with a reason when /tmp is not writable, and find the leftover dirs. (WI-TMPDIR follow-up, 2026-12-15)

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

- ~~WI-OPQUEUE — PLAN-author note at a PLAN round-limit HOLD; queued gate change without a HOLD (queue-gate).~~ (closed 2026-12-13, v3.26.0)
- ~~WI-TEWITHDRAW — operator waiver of a sandbox test failure at the test-evidence HOLD; queue-gate refuses unused flags, restores state on a failed apply, documents --gemini-bin precedence.~~ (closed 2026-12-15, v3.27.0)
- ~~WI-REACH — reviewer guidance and validator agree on an empty `reachability`; the protocol retry names the actual error (news-triton-data field report).~~ (closed 2026-12-15, v3.27.1)
- ~~WI-TMPDIR — coordinator tests honour TMPDIR (outside git, probed, /tmp fallback), test leases follow the test parent, the fresh scan masks run paths below a /tmp/claude-<uid>/ prefix; reviewer sandboxes can run the tests.~~ (closed 2026-12-15, v3.27.2)
- ~~WI-DISPID — POLISH-Q specialists, DOCS and SECURITY reviewers drop a disposition row whose id is unknown to the ledger instead of stopping the run (news-triton-data and poker-tools field reports).~~ (closed 2026-12-16, v3.27.3)

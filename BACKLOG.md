**Last updated**: 2026-12-23

## P0 — blocker / must-do-now

## P1 — high priority

## P2 — normal

## P3 — nice to have / someday

- Operator controls follow-ups (poker-news-bot run d96cf0be, poker-tools run f618f99c, WI-OPQUEUE, WI-TEWITHDRAW). (added 2026-12-12, updated 2026-12-15)
  - `abort` ignores other explicit settings such as --max-plan-rounds without changing a later resume.
  - Waiver drift check: the gate can still dispatch on a changed tree when only the shadow relied on the waiver and the workspace changes during a gate quota wait (`_refuse_waiver_drift` checks only the reviewer receipt).
- Slimming limits left by WI-KEYLOG. (added 2026-12-23)
  - `state.json` keeps every turn: about 1.2 GB over 149 finished runs here, more than the ordinary files that were left.
  - `abort` leaves a run in HOLD, so `clean_runs.py` never slims it; 105 of 272 local runs are in HOLD.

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

- ~~WI-DISPID — POLISH-Q specialists, DOCS and SECURITY reviewers drop a disposition row whose id is unknown to the ledger instead of stopping the run (news-triton-data and poker-tools field reports).~~ (closed 2026-12-16, v3.27.3)
- ~~WI-LEGACYTMP — legacy-release resume tests probe /tmp and skip with a reason when a sandbox denies it; the dispatch temp-root test removes its fake CLI's inherited-TMPDIR dirs; no production change.~~ (closed 2026-12-16, v3.27.4)
- ~~WI-WAIVEGAP — `withdraw-findings` without `--finding` waives the configured test at the EXEC, shadow, gate and DOCS stops that have no `test-failure` row; those HOLD reasons name the option.~~ (closed 2026-12-22, v3.27.5)
- ~~WI-CACHESLIM — the Claude marketplace entry installs from the git URL, so a cached version is about 7 MB instead of the whole checkout; `clean_plugin_cache.py` and a pre-push hook prune old cache copies at each release.~~ (closed 2026-12-23, v3.27.6)
- ~~WI-KEYLOG — a run that ends writes its key log (metrics and decisions) to `.review-loop/keylog/<run-id>/` and drops its workspace snapshots; `clean_runs.py` slims finished runs, old ones included.~~ (closed 2026-12-23, v3.28.0)

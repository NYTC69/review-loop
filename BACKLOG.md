**Last updated**: 2026-12-26

## P0 — blocker / must-do-now

## P1 — high priority

Year-end review 2026-12-25, approved by the owner; built in this order. Evidence: `.compass/results/2026-12-25_yearend-feedback/` (local).

- WI-ROUND-LIMIT — after three EXEC reviews go on by itself for at most two rounds while each round closes the old blockers. (added 2026-12-25)
  - Then stop with a split proposal; open problems never count as passed. Separate this from shipping with open blockers. No automatic extra PLAN round: its stop offers withdraw, split or one more round.
  - Every stop has an exit besides abort: a changed tree gets one more SECURITY review.
- WI-NO-FALSE-STOPS — a check that only saw another process's change becomes a note, and limits and texts follow the owner's rules. (added 2026-12-25)
  - Notes instead of stops: global config of every vendor, added environment names, hard links inside the scratch folder, writes during PLAN, missing .gitignore patterns.
  - Call cap 45 by default. Entry text: accept after reviewer and gate, raise the cap and create worktrees without asking; production, database, user-asset and payment exceptions stay.
  - Delete `evidence_guard.py`, `author_write_guard.py` and the dead ignored-file branch with their tests (about 1,600 lines).
- WI-WORD-SCAN — the search for review-history words never stops a run or costs a round. (added 2026-12-25)
  - Mask this run's own finding ids in what a fresh role receives and print a note; drop the scan of the code, the rewrite-only PLAN turn, `--fresh-for` and `history-scan-subject`. One of 69 findings was real.

## P2 — normal

Same review; after the P1 items.

- WI-GATE-RECHECK — after a gate FAIL the gate's model checks once whether the items it failed now hold and whether the repair broke something. (added 2026-12-25)
  - The gate does not fail a delivery on the format of the plan (`## Scenario matrix`, `Trivial:`). That happened in 4 of 106 recorded gate verdicts and in a toy run of v3.30.1.
- WI-LATE-STAGES — drop pr-test-analyzer, python-reviewer and the docs review from the default stages; leftovers stay in the report instead of the repository's BACKLOG.md. (added 2026-12-25)
  - Blocking categories are reported whatever their severity. A changelog is written only where one exists. SECURITY stays.
- WI-WAITING-LIST — one read-only command over all repositories: what waits for the owner, what stopped (why, since when, who acts), what runs. (added 2026-12-25)
  - Shared with research-rc and compass: review-loop supplies the data, the hub shows it. Includes accepted trees that are not on main.
- WI-PLAN-QUESTIONS — PLAN review asks for a simpler design and for the source of each unusual requirement; at most one question to the operator, no extra round. (added 2026-12-25)
  - First a two-week trial through `review_focus` in two repositories, without code.
- WI-ONE-COMMAND — after `run`, later commands need only `--run-dir`; `wait` returns at a decision with at most ten lines; accept in one step. (added 2026-12-25)
  - A repository's own role profile wins over the global one, and the first line names the roles. Per-turn vendor, model, effort and cache-write tokens in usage.json.
- WI-RUN-SESSIONS — `metrics.json` names every model session of a run, the sessions that drove it and the work item, so that token-meter can show the cost per delivered work item. (added 2026-12-26)
  - Also one line per model request with the cache-write split: fresh Claude turns leave no transcript, so token-meter cannot see them.
- WI-REAL-DATA-REHEARSAL — a release that changes stored data runs first on copies of real runs. (added 2026-12-26)
  - The first `abort` could not end 494 of 502 unfinished runs; this was only found at the clean-up. Done when a quarter passes without a repeat.
- WI-PLAIN-REPORT — the delivery report says what was built, what the reviews caught and fixed, what is left and what the owner has to do. (added 2026-12-25)
  - One line per gate item with how it ended. Problems found after delivery are recorded with the stage that missed them.

## P3 — nice to have / someday

- Host test gaps left by WI-HOST-TESTS. (added 2026-12-26)
  - With `auto_split_rounds` on, a host test that fails at the split sends the author only that failure, not the other open blockers; a gate PASS whose own sandbox failed the test still stops for the operator.
  - After the last docs review that asks for changes, the tree goes on to SECURITY without passing test evidence and without a note.
- Operator controls follow-ups (poker-news-bot run d96cf0be, poker-tools run f618f99c, WI-OPQUEUE, WI-TEWITHDRAW). (added 2026-12-12, updated 2026-12-15)
  - `abort` ignores other explicit settings such as --max-plan-rounds without changing a later resume.
  - Waiver drift check: the gate can still dispatch on a changed tree when only the shadow relied on the waiver and the workspace changes during a gate quota wait (`_refuse_waiver_drift` checks only the reviewer receipt).
- Slimming limits left by WI-KEYLOG. (added 2026-12-23)
  - `state.json` keeps every turn: about 1.2 GB over 149 finished runs here, more than the ordinary files that were left.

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

- ~~WI-CACHESLIM — the Claude marketplace entry installs from the git URL, so a cached version is about 7 MB instead of the whole checkout; `clean_plugin_cache.py` and a pre-push hook prune old cache copies at each release.~~ (closed 2026-12-23, v3.27.6)
- ~~WI-KEYLOG — a run that ends writes its key log (metrics and decisions) to `.review-loop/keylog/<run-id>/` and drops its workspace snapshots; `clean_runs.py` slims finished runs, old ones included.~~ (closed 2026-12-23, v3.28.0)
- ~~WI-ABORTEND — `abort` ends a run as ABORTED from HOLD, an un-accepted DONE or a dead ACTIVE, also when its workspace is gone, and keeps the original hold reason; `clean_runs.py` can then slim it.~~ (closed 2026-12-24, v3.28.1)
- ~~WI-AGEFILTER — `clean_runs.py --older-than-days N` slims only finished runs that ended at least N x 24 hours ago, by their recorded end time.~~ (closed 2026-12-25, v3.29.0)
- ~~WI-HOST-TESTS — the coordinator runs the configured test itself on the host when a role would approve a tree without passing evidence; a failure goes to the author with its log (`host_tests` auto, only or off).~~ (closed 2026-12-26, v3.30.0)

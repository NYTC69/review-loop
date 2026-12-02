**Last updated**: 2026-12-03

## P0 — blocker / must-do-now

## P1 — high priority



## P2 — normal

- WI-E remaining — review-attribution phrases in operator notes shown to fresh roles. (added 2026-11-22)
  - E3 delivered-rejection routing shipped in v3.20.0 (fb890ee). Later writers, the reviewer and gate receive the delivered operator decision with masked finding IDs.
  - v3.15.5 note (Opus, WI-E plan/code review): fresh roles get finding ids masked in notes, but review-history or vendor-attribution phrases in a note (e.g. "Codex approved") still reach them; withdraw-findings refuses those. Low risk under the threat model. (2026-11-24)

## P3 — nice to have / someday

The original release notes and dogfood finding IDs are preserved in `2b55354:BACKLOG.md` (P3). The WIs below group the remaining work by the code and evidence needed to close it.

- WI-P3-05 — Vendor switching, Gemini retries and real-run validation. (added 2026-12-02)
  - WI-SWITCH / WI-AGYBIN: check saved binary precedence across a switch, a profile, a CLI override, a missing snapshot and lifecycle off. Cover switch-back, switched/unswitched slots, stopped waits, same-vendor model changes, report-only independence, drift diagnostics and the PATH test helper. Distinguish fixes already shipped in v3.18.1–v3.18.2 from residuals.
  - WI-AGYEXIT / WI-F / WI-V3182: cover the actual agy output header, its missing-marker case, context digest, writer Git guard, retained ignored edits and the corresponding HOLD hint. Reconcile the stale test name/docstring. Distinguish an unrelated stderr 401/403 suppressing a retryable Codex/Claude overload from a genuine authentication veto. Change agy retry parsing for nested 503s or alternate 401/403 wording only with representative evidence (F006/F010/F011).
  - Offline fixtures can run now. The real Gemini role needs a usable agy login and paid quota; record a real model turn on the current coordinator before closing that part.

- WI-P3-06 — Independence scans, frozen dispatch and host policy. (added 2026-12-02)
  - WI-SUBJDIR: cover relative path starts, dotted names, backslash paths and mixed-tool slash chains in delta.patch. Keep ordinary paths readable and genuine attributed review phrases blocked.
  - WI-V3183 / WI-V3184: reconcile the historical deny-list description with the built-in names; verify removed versus newly added credential names, the restore hint on vendor switch, and a lifecycle-on frozen dispatch. If managed Claude policy overriding filesystem isolation is observed, verify the effective setting on that host.
  - WI-DOCSFIX2: plain vendor names in attached test logs now pass. Keep sandbox timeouts on this repository's heavy modules distinct from an attribution refusal; use host evidence when the sandbox genuinely cannot run the test.

- WI-P3-07 — Quota-aware specialist selection (GR-7). (added 2026-12-02)
  - Specify the quota source, what to do when it is absent or stale, and which optional specialists may be skipped. Preserve mandatory reviewer/gate checks, the configured shadow and resumed-run decisions. Verify low/normal/unknown quota with fixtures; the existing quota_status.py is machine-local.

- WI-P3-08 — Native Windows evidence and platform scope (ADR-20). (added 2026-12-02)
  - Verify Git Bash drive-path operands in evidence_guard; cover PowerShell encoded commands if a real Codex sample requires it. Run on native Windows for platform acceptance.
  - Windows detach and official Linux/WSL support change the published platform contract. Keep them pending the owner's platform decision.

## Done (recent, trimmed quarterly)

- ~~WI-P3-04 — Operator notes, parked runs and acceptance controls.~~ (closed 2026-12-03, local verification)
  - An in-scope note warns about review-attribution wording. A sole last-round independence finding gets one author correction and another review within the existing EXEC cap. The separate P2 tracks what fresh roles see.
  - A parked delivery run can take `note --replan`. The same run archives its previous plan and evidence, carries open findings and requires a new PLAN review. A moved baseline or dirty checkout uses an isolated workspace with explicitly selected existing file changes. Gate and acceptance check the current source. Scoped publication preserves unrelated working and staged files, including staged-only children.
  - A committing delivery can be accepted without a commit using matching `--auto-commit false` intents. Regression coverage includes interrupted activation and delivery, deleted files, backlog replay, the Python successor-parent preflight, and the previously shipped return-to-author and login routes. E3's recorded delivery sequence has been present since the original writer.
- ~~WI-P3-03 — Post-gate recovery, audit records and backlog delivery.~~ (closed 2026-12-03, local fake-CLI and coordinator verification)
  - Failed and discarded DOCS turns record attributed rollback paths and their diff. Repeated writes and quota retries honor the Git guard. Missing evidence and intervening operator changes go to EXEC review. The last-budget review labels distinguish writer output from operator rechecks.
  - The narrow security-loop reviewer leaves forwarded security rows for SECURITY. Regression repair, advisory backlog routing, stage and invocation budgets, touch-up rollback and saved-state migrations have targeted regressions. Budget-spent receipts identify unreviewed docs even after a later touch-up. Merged backlog rows retain all IDs and skip all-fixed groups. P20 remains an ordinary heading and a newly inserted P2 follows it.
- ~~WI-P3-02 — Review convergence, gate evidence and stale comparison records.~~ (closed 2026-12-03, local verification against v3.24.0)
  - New pytest progress after a traceback separates runs; a quiet second run cannot borrow a same-named failure header from the first. Terse, ambiguous IDs stay unclassified; a later unparseable sandbox observation retains the established host-proof behavior. Comparison headings distinguish two review turns in the same EXEC round.
  - Scoped gates already retry a malformed mandatory repair and carry well-formed repairs. A raw PASS advisory stays advisory and appears in the finding/backlog records; no additional report section was needed. The unused-field type mismatch remains the accepted H2c scope cut. First/final shadow, HOLD, stale replay, and blocking-vs-advisory duplicate handling retain the current convergence rules.
- ~~WI-P3-01 — Reconcile previously shipped fixes and close the remaining resume/header coverage gaps.~~ (closed 2026-12-02, see v3.19.0 / v3.23.0 and the targeted regressions in test_v319.py and test_wi_converge.py)
  - Confirmed the saved reject gate prompt, preflight of the bound relative executable on both resume routes, refusal before reviewer-command refreeze, and the stale-shadow and misplaced-header fixes. A pure `--to-author` refusal preserves state, progress and the evidence directory entries. Deadline expiry can be reported before later refusal checks; the run remains refused.
  - Confirmed CRLF and adjacent backlog headings, DOCS destination preflight, clean reduced-PLAN follow-up wording, and host verification with bare vendor names. The usage-context documentation and regression now cover whitespace-only lines before the title. Overlapping feature requests and residuals are assigned to the WIs above.
- ~~Default host acceptance for routine skill and documentation changes after EXEC reviewer APPROVE and gate PASS.~~ High-impact and mixed changes still require an operator decision. (added 2026-12-01, closed 2026-12-02, see v3.24.0)
- ~~WI-HARDEN: hardening WI of P3 notes (H1-H8).~~ (added 2026-12-01, closed 2026-12-02, see v3.23.0)
  - December plan item 7 (D-DEC-PLAN). H1 closes the P2 compass profile report (NOTE only); H8 is the range-build-tool --supersedes field bug. Sol-high exec 3 rounds (R3 fixed a CI regression in test_v301 found on 8b24f8d); Opus-high review APPROVE; astra-high gate: all criteria met except AC8 pending CI attempt 3, which then passed (46688117685, 30/30 success on 3f2f698); real run realrun-harden r1 (no --config, real home) printed the H1 NOTE once and was ACCEPTED.
- ~~WI-CONVERGE: reachability-based severity under a declared usage context; fresh shadow only in the first and final EXEC rounds.~~ (added 2026-12-01, closed 2026-12-01, see v3.22.0)
  - December plan, inserted after KIF (D-CONVERGE, compass request). Sol-high exec 4 rounds; Opus-high review1-3 APPROVE; astra-high gate R1 FAIL (AC2 first-shadow retry), R2 FAIL (AC5 supported advisory converted a FAIL; AC9 evidence), R3 PASS on f908e62; CI success on 4665c62, dc33013, f908e62 (46641398822); real runs realrun-converge r1, r2 (first/final shadows 007/010; live gate theoretical item first rejected as MALFORMED, fixed in dc33013), r3 ACCEPTED with gate advisory F005 recorded theoretical-in-usage-context.
- ~~WI-KIF: a formal known-inherited-failures declaration (`known-failure:` work-item lines).~~ (added 2026-10-19, closed 2026-12-01, see v3.21.0)
  - December plan item 5 (D-DEC-PLAN; D-KIF-DEFAULTS for D1-D3). Opus exec 3 rounds; Sol R1 REQUEST_CHANGES (6), R2 REQUEST_CHANGES (2 + 3 false rejections), all fixed with real pytest 8.4.2 / unittest fixtures; R3 (cap) two items triaged non-blocking (D-KIF-TRIAGE, P3); CI success on 94801b7, 88011d2, a282754 (46591596700); real run realrun-kif r1 (declared unittest failure) ACCEPTED with inherited_failures on reviewer/shadow/gate receipts and the delivery-report section; Fable gate PASS (88011d2), astra-high gate PASS (a282754).
- ~~WI-E3: a delivered rejection reaches later writers and fresh roles as an operator decision.~~ (added 2026-11-22, closed 2026-12-01, see v3.20.0)
  - December plan item 4 (D-DEC-PLAN). The persistent EXEC reviewer already saw every rejection (WI-GATE1 Q4) and the gate never runs after a reject, so the change covers later writers and fresh roles. Opus exec 2 rounds; Sol R1 REQUEST_CHANGES (same-turn order, missing delivered_sequence; fixed), R2 REQUEST_CHANGES on a hand-edited state only (D-E3-TRIAGE, P3); CI 46575566508 success on ccda2fd; real run realrun-e3 r2: reject naming F001, shadow saw it masked, ACCEPTED; Fable gate PASS AC1-AC4.
- ~~WI-V319: login pre-flight before run/resume/reject dispatches a role (gg-pipeline WI-282a) and resume --to-author (gg-pipeline WI-266b).~~ (added 2026-10-24, closed 2026-12-01, see v3.19.0)
  - December plan item 3 (D-DEC-PLAN). Opus exec 3 rounds; Sol R1 REQUEST_CHANGES (6 blockers), R2 REQUEST_CHANGES (4; 1/3/4 fixed, 2 backlogged), R3 REQUEST_CHANGES on one pre-existing non-blocking item (D-V319-TRIAGE, below in P3); CI 46564066920 success on 5d197c9 (e3075dd failed: fake CLIs blocked on the status query, KeyError claude_bin; fixed); real run realrun-v319: logged-out CODEX_HOME refused run and resume with no write, r2 note + resume --to-author at an EXEC HOLD ACCEPTED; Fable gate PASS AC1-AC5.
- ~~WI-SPEED: fewer coordinator git calls (batched ignore-coverage check-ignore; filter-driver query cached within one composite operation) and in-process fake CLI wrappers; lifecycle-on test 1942 -> 1090 git calls, 25 -> 16 s.~~ (added 2026-12-01, closed 2026-12-01, see v3.18.5)
  - December plan item 2 (D-DEC-PLAN). Opus exec; Sol R1 REQUEST_CHANGES (record framing; wrapper exposed output early), R2 REQUEST_CHANGES (a wrapper test wrote into the caller's cwd, stray file committed), R3 APPROVE; CI 46542238065 success on d109337 (a7ceb13 failed on the runner's git-lfs global filter, test isolated); real run realrun-speed r1 lifecycle on (POLISH-Q/DOCS/SECURITY) ACCEPTED; Fable gate PASS. Not done: fake-gemini wrapper still double-hops; fsync knob and _index_path caching skipped.
- ~~WI-V3184: resume --note refused with a pointer to note --text; a sandboxed Claude author turn kept on a concurrent ~/.claude settings/plugin-registry change (gg-pipeline ft-replay WI-434).~~ (added 2026-12-01, closed 2026-12-01, see v3.18.4)
  - Field bug (patch rule). Opus exec; Sol R1 REQUEST_CHANGES (managed-policy isolation gap triaged non-blocking D-V3184-TRIAGE, backlogged; case-variant extra root fixed), R2 APPROVE, R3 APPROVE on the dogfood-harvested fix (symlinked settings.json into the workspace); CI 46526984016 success on 57dc250; real run realrun-v3184 r1 ACCEPTED (resume --note refused); Fable gate PASS on 9279432 and on 57dc250.
- ~~WI-V3183: EXEC round-cap split accepts a current host record over a sandbox test failure (token-meter 3b44c551); reduced PLAN may transfer no blocker, each invalid shape names its HOLD reason (compass a288b6cd, 3c466545); resume rebinds the frozen dispatch when denied credential env names only disappeared (range-build-tool f77fb3d2).~~ (added 2026-12-01, closed 2026-12-01, see v3.18.3)
  - Field bugs (patch rule). Opus exec A, B, C; Sol R1 APPROVE (A), R2 REQUEST_CHANGES (C added names on native Windows; B omitted transfer_ids), R3 APPROVE after the supervisor fix 3e96118; CI 46497216129 success (attempt 2 after a runner-capacity cancel); real run realrun-v3183 r1 DONE 6/25 ACCEPTED (lifecycle off: C and the round-cap paths are fake-CLI covered); Fable gate PASS; dogfood run in progress, non-blocking.
- ~~WI-V3182: Gemini 503 UNAVAILABLE / overload retried as transient; v3.18.0-run agy path fallback; failed-snapshot gemini binding kept; merged P1 duplicate backlog row under ## P1.~~ (added 2026-11-30, closed 2026-11-30, see v3.18.2)
  - Owner D-V3182 "Do all three". Opus exec (2 rounds), Sol review R1 REQUEST_CHANGES (incidental 503 made a 401 transient) then APPROVE, CI success, real run realrun-v3182 r1 ACCEPTED (captured 503 retried once; reviewer switched to claude because agy was logged out), Fable gate PASS AC1-AC5, dogfood run1 HOLD at the EXEC round cap on non-blocking format notes (above).

- ~~WI-POSTFIX: accept dropped a still-open duplicate backlog row (F022); SECURITY HOLD resume with scan hits (F018).~~ (added 2026-11-26, closed 2026-11-26, see v3.17.1)
  - F022 fixed (merged entries keep all ledger ids); F018 shown unreachable in normal use, regression test added. Opus review APPROVE, CI success, real run ACCEPTED, Fable gate PASS, dogfood run DONE.
- ~~WI-AGYEXIT: Gemini reviewer evidence and ignored-path field bugs (agy 1.5.18).~~ (added 2026-11-26, closed 2026-11-26, see v3.17.2)
  - The agy 1.5.18 exit-status header is parsed, so a gemini reviewer's configured test counts; ignored paths are free for gemini reviewer-type roles as for codex and claude (token-meter run 9cfa1025). Verified with a real run using a gemini-4-neon reviewer.
- ~~WI-SUBJDIR: a declared history-scan-subject vendor in any path component blocked PLAN approval.~~ (added 2026-11-26, closed 2026-11-26, see v3.17.3)
  - token-meter run 6b89f0b3 (codex-homes/, tests/fixtures/codex/). Reviewed by gemini-4-neon high (first Gemini review of our own code), CI success, real run ACCEPTED, Fable gate PASS, dogfood DONE.
- ~~WI-SWITCH: at a HOLD or stopped quota wait, resume moves a role to another vendor and keeps the run.~~ (added 2026-11-26, closed 2026-11-27, see v3.18.0)
  - token-meter request; owner Q1-Q3 "按建议". Opus exec, Opus review APPROVE, CI success, Fable gate PASS, real runs realrun-switch run2 (to gemini) and run3 (to claude) ACCEPTED, dogfood DONE (fixed 3 consistency issues after a switch).
- ~~WI-AGYBIN: the saved --gemini-bin path was lost after a gemini role was switched away.~~ (added 2026-11-27, closed 2026-11-28, see v3.18.1)
  - v3.18.0 dogfood MINOR cluster; owner "小补丁可以直接修掉 全部用claude系的model". Opus exec and review APPROVE, CI success, Fable gate PASS, real run realrun-agybin new2 ACCEPTED (old2 reproduced on v3.18.0), dogfood DONE 25/40 (lifecycle-off path order fixed).

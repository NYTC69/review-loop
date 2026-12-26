# DECISIONS — review-loop

ADR-style. Each entry is immutable once accepted. Supersede with a new
entry; never edit history.

---

### ADR-1: Refine BACKLOG P2 "dry-run Orchestrator mode" to lint+smoke assertions

<!-- synced: 2026-05-04 drawer-id=drawer_3cats_decisions_review-loop_3e0a26f2bcf937e6 sidecar-hash=b69e99880943e5e65fd67064869d11cc target=3cats/decisions_review-loop schema=v1 -->

- **Date**: 2026-05-02
- **Status**: Accepted
- **Context**: BACKLOG P2 (added 2026-04-19) proposed a "dry-run Orchestrator that executes /review-loop against a fixture repo and validates the Agent-call sequence without writing files," motivated by stall-class bugs (`tool_uses: 0` from plugin-defined `subagent_type`, `--output-format json` buffering hang). Recon during plan session b1e5ecca (2026-05-02) showed there is no orchestrator process to instrument: `skills/review-loop/SKILL.md` IS the orchestrator-as-prose, executed by Claude/Codex models. A dry-run process boundary doesn't exist.
- **Options considered**:
  - **(A) Static analysis only** — parse SKILL.md + agents/*.md for `subagent_type:` literals; cheap and CI-friendly but cannot catch runtime drift where the model dynamically constructs a wrong subagent_type.
  - **(B) Stream-json `tool_use` post-processor** — extract `tool_use` events from the smoke runner's stream-json capture and assert sequence/values; catches runtime drift but requires extending smoke contract schema.
  - **(C) Dryrun SKILL flag** — add `--dry-run` to SKILL.md telling the model to skip side-effect tools; requires model self-discipline; unreliable.
  - **(D) Separate orchestrator binary** — rejected as the orchestrator is prose, not a process.
- **Decision**: Implement (A) + (B) as complementary layers. Static lint + runtime smoke assertions cover both shapes (text drift and runtime drift). Reject (C) and (D).
- **Consequences**: Two new lint kinds (A1 `command_flag_co_occurrence`, A2 `agent_subagent_type_whitelist`) plus two new smoke kinds (B3 `tool_use_min_count`, B4 `tool_use_agent_subagent_type_whitelist`). Adds a new `lint_assertions` mapping section in `tests/skills/contracts/assertion-mapping.json` parallel to `smoke_assertions`. Closes BACKLOG P2[1] "dry-run Orchestrator" by replacing it with this concrete scope. Implementation tracked in plan session `.review-loop/sessions/b1e5ecca-6bc1-43cb-b6d3-c8b5174e60ca.md` (4-round codex-reviewed plan; APPROVE 2026-05-02).

---

### ADR-2: B3 wiring strategy — option (b) per-fixture min override

<!-- synced: 2026-05-04 drawer-id=drawer_3cats_decisions_review-loop_eadd66b47858b6df sidecar-hash=ebeb9d92dbd697c57ade2abc7e8dd0d4 target=3cats/decisions_review-loop schema=v1 -->

- **Date**: 2026-05-02
- **Status**: Accepted
- **Context**: B3 (`tool_use_min_count`) is meant to assert each smoke run dispatches at least one Agent/subagent call. Audit (2026-05-02 against `tests/skills/.artifacts/*/tool-use-events.json`) showed 1 of 8 tool-event-capturing smoke fixtures (`plan.fresh.smoke.claude`) actually reaches an Agent dispatch under the existing 120s timeout; the other 7 truncate before Agent is dispatched (0 Agent events each, all 8 with `schema_errors=1`). Wiring `min: 1` to all 8 would red 7 fixtures on first run.
- **Options considered**:
  - **(a) Narrow B3 to plan.fresh only** — assertion ID appears in 1 of 8 fixture files; violates AC #4 ("wired into all 8 smoke fixtures already capturing tool_use_events") textually.
  - **(b) Permissive `min: 0` overrides** — wire B3 to all 8 with the shared mapping defaulting to `min: 1` (real-catch on plan.fresh) and the 7 truncated fixtures using a per-fixture override `{"overrides": {"min": 0, "_comment": "<rationale>"}}` (vacuous-pass with named/traced rationale). Requires a new override-resolver mechanism in `run-skill-smoke`.
  - **(c) Bump per-fixture timeouts** — uniform timeout bump unproven; the 120s cap was set during the Apr 22 timeout fix for sound reasons; each fixture truncates for fixture-specific reasons.
  - **(d) Soft-skip on schema_errors > 0** — contradicts the existing repo-wide pattern at `run-skill-smoke:241-258` and 276-304 ("schema drift only blocks the assertion when no events were captured at all; with non-empty events evaluate content directly"); creates inconsistency with already-shipped smoke kinds.
- **Decision**: (b) — permissive override with new resolver. Test `test_fails_with_min_one_and_zero_agent_events_even_when_truncated` proves the default `min: 1` would catch the regression — only the explicit per-fixture override demotes to `min: 0`. (c) is encoded as one of three approaches in a P3 BACKLOG follow-up to fortify the truncated fixtures.
- **Consequences**: Adds an override-resolver shape `{"id": "<id>", "overrides": {<field>: <value>, …}}` to `scripts/run-skill-smoke` with shallow merge over the mapping entry. Override-key whitelist: `min`, `tool`, `artifact`, `requires_subagent_type`. Unwhitelisted non-`_`-prefixed keys → contract validation error (preserves invariant strength). New BACKLOG P3 entry: "Tighten B3 min from 0 to 1 on 7 truncated smoke fixtures by addressing pre-Agent stream truncation."

---

### ADR-3: `_`-prefix-as-ignored-metadata convention for override resolver

<!-- synced: 2026-05-04 drawer-id=drawer_3cats_decisions_review-loop_3556ec7bdd45bd1d sidecar-hash=0460c07f1362956b3be41ce9835e212f target=3cats/decisions_review-loop schema=v1 -->

- **Date**: 2026-05-02
- **Status**: Accepted
- **Context**: ADR-2 introduced per-fixture override wrappers carrying rationale (e.g. why a specific fixture demotes `min` to 0). The R3 codex reviewer flagged that putting this rationale on the **shared** mapping entry would be misleading because the shared entry's `min` is 1; only per-fixture overrides demote it. The rationale must live next to the override site itself, not on the shared mapping.
- **Options considered**:
  - **(I) Single named `_comment` key** — explicit list of one allowed metadata key in the resolver.
  - **(II) `_`-prefix-as-ignored-metadata convention** — any override key whose name starts with `_` (underscore) is silently dropped during merge and ignored before the override-key whitelist check. Generalizes to `_reason`, `_note`, `_todo`, `_owner`, etc. without further plumbing.
  - **(III) Schema-level `description` field per override-wrapper** — adds a typed field to the contract, requires schema migration.
- **Decision**: (II). Single underscore-prefix rule generalizes naturally and adds zero contract-schema surface.
- **Consequences**: Resolver in both `scripts/run-skill-lint` (lint side) and `scripts/run-skill-smoke` (smoke side) now silently drops any override key starting with `_` during merge, before the whitelist check. New unit test `test_underscore_prefixed_override_key_is_ignored_silently` pins behavior. Convention applies repo-wide for any future override metadata. `_comment` becomes the canonical rationale field but is not blessed in code — only the prefix rule is.

---

### ADR-4: ADR-2 follow-up — lock per-fixture B3 timeout bumps

<!-- synced: 2026-05-08 drawer-id=drawer_3cats_decisions_review-loop_e24abb02eeef3207 sidecar-hash=77ad81331dd7ff55280240212dd00dc7 target=3cats/decisions_review-loop schema=v1 -->

- **Date**: 2026-05-08
- **Status**: Accepted
- **Context**: ADR-2 introduced per-fixture `min: 0` overrides as a vacuous-pass shim for the 7 of 8 `tool_use_events`-capturing smoke fixtures that truncated before Agent dispatch under the 120s wall-clock cap, and recorded a P3 BACKLOG follow-up to "tighten B3 min from 0 to 1 by addressing pre-Agent stream truncation." The spike at `.compass/results/2026-05-08_b3-truncation-spike.json` (committed at 368210a) tabulates per-fixture truncation profiles (NEAR_DISPATCH / IN_DOC_RECON / full-pipeline) and identifies SKILL doc-recon as the bottleneck (NOT user-prompt size — `plan.fresh.smoke.claude` carries the largest user prompt at 1089 chars yet is the only fixture that already passes B3). The spike empirically proposed bumps of 180s / 240s / 480s by tier. Single-fixture re-measurement at v2.6.31 (`execute.session-resume.smoke.claude`, NEAR_DISPATCH tier) showed: 180s → returncode -15 / status skip; 240s → status pass with 1 Agent event (`subagent_type: general-purpose`). Branch B (linear scale-up) selected per the Approved Plan's deterministic Step 2 fork table. The pass/fail criterion under which Branch B was locked is `meta.status == "pass"` AND ≥1 Agent event with `subagent_type: general-purpose`, NOT literal `returncode == 0`: under `execution_policy: best_effort` the runner is by-design permitted to return SIGTERM at the timeout cap (`returncode == -15`) while still stamping `meta.status="pass"` if assertions hold on the captured partial event stream. `meta.status` is the runner's official assertion-completion signal; literal returncode is not. The runner branch this criterion relies on lives in `scripts/run-skill-smoke` lines 967–1002: on `TimeoutExpired`, `evaluate_mapping(...)` runs over the captured partial event stream (line 967), `meta["status"]` is initially stamped `"skip"` (line 976), then upgraded to `"pass"` at line 989 iff `assertion_status == "pass" and not missing_artifacts` — the `timed_out_with_passing_state` gate at line 987 — emitting `final_reason = "assertions passed after timeout cleanup"` (line 990).
- **Options considered**:
  - **(i) Trim user prompt** — rejected up-front per the spike's bottleneck-finding (doc-recon dominates; user-prompt size is not the constraint).
  - **(ii) Bump per-fixture `setup.timeout_seconds`** — chosen. Each fixture's `command` block, `setup.temp_config`, and assertion list preserve their distinct entry-point/stop-point/provenance signals. `min: 0 → 1` flip is atomic with the timeout bump in the same Edit.
  - **(iii) Agent-only stub fallback** — reserved as the uniform Branch C escalation path if Step 2 had double-failed at both 180s and 240s. Not adopted in the active Branch B; would have sacrificed 6 distinct non-B3 signals to recover B3.
- **Decision**: Branch B linear scale-up. Per-fixture lock table:

  | Fixture | Tier | timeout_seconds | B3 override min |
  |---|---|---|---|
  | execute.session-resume.smoke.claude | NEAR_DISPATCH | 240 | 1 |
  | execute.stop-after-before-security.smoke.claude | NEAR_DISPATCH | 240 | 1 |
  | execute.stop-after-polish.smoke.claude | NEAR_DISPATCH | 240 | 1 |
  | execute.from-plan.smoke.claude | IN_DOC_RECON | 360 | 1 |
  | execute.review-only.smoke.claude | IN_DOC_RECON | 360 | 1 |
  | execute.stop-after-before-polish.smoke.claude | IN_DOC_RECON | 360 | 1 |
  | review-loop.regression.smoke.claude | full-pipeline | 600 | 1 |

  `plan.fresh.smoke.claude` is unchanged (control fixture; already passes B3 with implicit shared `min: 1`). Each fixture's `_comment` is refreshed to `min: 1 enforced at <Ns> per ADR-4`.
- **Consequences**: Worst-case CI wall time per the active Branch B is approximately 41 minutes (plan-quoted figure). Branch A figure (29 min) and Branch C figure (10.5 min) are recorded for completeness but do not apply. The B3 shared-mapping default (`min: 1`) is unchanged (AC-5). AC-6 is mechanically pinned via JSON-parse verification: shared `min: 1`, every per-fixture B3 override has `min: 1`, NO fixture retains `min: 0`. Per Round-1 reviewer MINOR #2 explicit framing: 240s and 480s values are extrapolated from the spike's event-rate model, validated empirically only at the NEAR_DISPATCH tier (180s probe at v2.6.31, falsified; 240s probe at v2.6.31, confirmed). The IN_DOC_RECON 360s and full-pipeline 600s values (Branch B linear scale-up) remain best-guess until a future re-measurement falsifies them; this is recorded as an explicit consequence of single-probe scoping per HANDOFF Codex-hang practice. ADR-2 is NOT mutated (append-only).
- **Amendments**: (2026-10-05, smokefix SMOKE-TIMEOUT, commit 6af06ef) The smoke runner multiplies every case's `setup.timeout_seconds` by the paired-session test load factor `clamp(load1 / ncpu, 1, 6)` (`paired_session/timeout_scale.py`; `PAIRED_SESSION_TEST_TIMEOUT_SCALE` overrides it) and records `meta.effective_timeout_seconds`. The fixture values above are unchanged and still apply on an idle machine (factor 1). Under load, the worst-case wall time above grows by up to 6x (about 41 minutes becomes at most about 4 hours). It does not establish why `review-loop.regression.smoke.claude` SKIPped at 600 s on 2026-10-05; that cause is unknown.

---

### ADR-5: paired-session 各角色模型固定 — Claude 全用 claude-opus-5-5，Codex 全用 gpt-6-luna
- **Date**: 2026-09-23
- **Status**: Accepted
- **Context**: paired-session 协调程序的各次运行用过不同模型（run #1-#4 Codex 为 `gpt-6-astra`，run #5 为 `gpt-5.6-sol`；Claude 侧写的是 `claude-opus-5` 或别名），跨运行的成本与评审质量对比因此混入模型变量。Codex 侧曾用 `claude-opus-5.5` 调用失败（"model may not exist"），正确的 CLI 值需要固定下来。
- **Options considered**: (A) 每次运行按当时情况选模型 — 灵活，但运行之间不可比；(B) 按角色固定模型（实现方 / 持久 reviewer / 影子 / gate 各不同）— 可调优但组合多；(C) 按厂商固定：Claude 侧所有角色一个模型，Codex 侧所有角色一个模型 — 简单、可比。
- **Decision**: 选 (C)。今后 paired-session 的配置：Claude 侧所有角色（author、持久 reviewer、影子、adversarial gate，无论执行还是评审）都用 `--model claude-opus-5-5`（用连字符；`claude-opus-5.5` 无效；不用会漂移的别名 `opus`）；Codex 侧所有角色都用 `gpt-6-luna`。owner 2026-09-23 决定。
- **Consequences**: 运行之间的模型变量被消除，成本与质量可以直接对比。`claude-opus-5-5` 已于 2026-09-23 在本机 Claude Code 2.1.280 上用 `claude -p --no-session-persistence --model claude-opus-5-5 --effort medium` 实测可用；`gpt-6-luna` 在记录时尚未实测，第一次使用前需用 probe 轮确认。以后换模型要新开 ADR supersede 本条，并在报告中注明换模型前后的运行不可直接比较。run #5 及之前的数据属于旧配置。

---

### ADR-6: paired-session primary daily entry and replacement gate
- **Date**: 2026-09-24
- **Status**: Accepted
- **Context**: The 2026-09-21 owner decision in `BACKLOG.md` at `b61fa29` ("Replacement gate") says "until then the new architecture ships as a mode alongside the old one"; this ADR amends that sentence to allow paired-session to become the primary daily entry after 1A–1C readiness and an explicit go for 1D, while legacy remains the explicit control path.
- **Options considered**: (A) Keep the new architecture alongside the old one without changing the primary daily entry until all four replacement criteria pass; (B) after 1A–1C readiness and explicit authorization for 1D, allow paired-session to become the primary daily entry while retaining legacy as an explicit control until all four criteria pass.
- **Decision**: Adopt (B). Criterion (1) decides WHETHER; criteria (2)–(4) decide WHEN. (1) The fresh reviewing roles must catch most seeded regressions that keep the suite green; run the same seeded diffs through the old reviewer path as control; the new path must be no worse than the old. If both miss, that is a reviewer limit, not an architecture verdict; if only the new one misses, fix its review design first. (2) Three consecutive real runs with zero coordinator defects and an overseer limited to scoping the work item and verifying at the end; measure overseer steady-state token cost and include it in per-item cost. (3) A first-class user-acceptance feedback phase exists in the coordinator. (4) Coverage includes at least one repo other than poker-tools, one large task, and one real subscription-limit HOLD followed by a successful resume. Paired-session may become the primary daily entry only after 1A–1C readiness and an explicit owner go for 1D. 1D may not switch the default route until there is an owner decision or explicit mapping on parity with legacy polish, docs, security stages, and specialist reviewer agents; until then those stages remain reachable through the explicit legacy/control path. The old implementation may be retired only after all four criteria pass. owner 2026-09-24 decision.
- **Consequences**: After 1A–1C readiness and explicit go for 1D, the daily entry may switch to paired-session, subject to the parity decision or explicit mapping for legacy polish, docs, security stages, and specialist reviewer agents; until then those stages remain reachable through the explicit legacy/control path. This does not authorize retirement of the old implementation, which remains the explicit control until all four replacement criteria pass, or authorize starting a real task.
- **Amendments**: (2026-10-05, D-READY, owner) The owner, verbatim: "我觉得已经跑了很多了，bob和tools两个repo这两天一直在跑，也在ship 工作，而且一周前还遇到过额度用完 hold，reset了继续的情况，所以我觉得已经算ready了".
  - Supervisor reading, recorded as such: the replacement gate is treated as MET by field evidence.
    - poker-news-bot ("bob") and poker-tools ("tools") ran and shipped real work on paired-session over the preceding days.
    - The limit event the owner recalled was located after the ruling (`~/3Cats/poker-news-bot/.compass/results/2026-09-24_ab_pipeline/workitems/ADR_EVIDENCE_quota_resume_20261005.md`, searched 2026-09-20..10-05). It was a Codex usage limit; no Claude limit stop exists in that window.
      - paired-session recovered from interruptions and finished: WI-86 (v2.9.4, poker-news-bot) held on a Claude OAuth expiry at 10-03 21:32 JST, resumed 22:46, held again at 10-04 02:46 (14400 s timeout + claude_plugins), resumed 02:57 and was DONE at 05:05.
      - A real Codex limit stop on the pre-release spike coordinator (09-22 17:40) resumed at 09-23 10:37 JST after the owner's banked reset at 10:35 JST, and its exec rounds were approved, but 21 failed retries had spent the 30-call cap and the run was halted. v2.11.0 (`c70591d`) covers both lessons: it immediately HOLDs a provider rate-limit rejection with `hold_kind: rate_limited`, unless another guard wraps the error; rate-limited calls consume neither the invocation cap nor stage budgets.
      - A legacy run completed stop, reset and APPROVE (09-22/23). It is a control only, not evidence for paired-session.
    - The owner kept the ruling on this evidence (2026-10-05: "我的结论不变, ready to ship").
  - Criterion (1) (M7) no longer gates retirement; M7 stays an optional cost and quality study.
  - The evidence collected before the ruling is in `paired_session/docs/legacy-deprecation-readiness.md`: (3) and (4a) met; (2) and (4b) partial or open; (1) and the recorded part of (4c) not met.
  - Legacy is deprecated from v2.12.0: choosing it prints a one-line notice, and routing and behavior are unchanged.
  - Code removal waits for three things, so that nothing only legacy can do is lost:
    - the review-pr port (D-LG2; its design is parked for the owner's round 4);
    - code-quality-loop (the Q6 memo, owner);
    - the 18 owner rows of the legacy map (`docs/paired-session-migration.md`).

---

### ADR-7: paired-session Codex 角色模型改用 gpt-6-sol
- **Date**: 2026-09-27
- **Status**: Accepted
- **Context**: ADR-5 将 Codex 侧所有 paired-session 角色固定为 `gpt-6-luna`。Yuan 在 2026-09-27 的 D5 明确决定“换成 sol”；这改变产品角色模型，不只是当前执行会话的默认值。
- **Options considered**: (A) 维持 ADR-5 的 `gpt-6-luna` 固定值；(B) 依 D5 将 Codex 侧所有角色统一改为 `gpt-6-sol`，Claude 侧保持原值。
- **Decision**: 采用 (B)。Claude 侧所有 paired-session 角色仍用 `claude-opus-5-5`；Codex 侧所有角色统一用 `gpt-6-sol`。Yuan 2026-09-27 D5 决定。
- **Consequences**: 换模型前后的运行成本与评审质量不能直接比较。已安装 Codex 的 1C 权限探测必须用新模型重跑，且探测结果绑定当时的作者模型与 CLI 配置；这不授权 1D。
- **Supersedes**: ADR-5

---

### ADR-8: paired-session Codex 角色模型切回 gpt-6-luna
- **Date**: 2026-09-27
- **Status**: Accepted
- **Context**: Yuan 在 2026-09-27 的 D9 决定“都切回 luna 吧. 不然我怕做不完, token 就没了.” 当日的成本记录显示 ADR-7 所选模型每 token 约为 gpt-6-luna 的 7 倍。
- **Options considered**: (A) 继续使用 ADR-7 的 Codex 模型 pin；(B) 按 D9 将所有 paired-session Codex 角色恢复为 gpt-6-luna，Claude 角色保持不变。
- **Decision**: 采用 (B)。Codex author、reviewer、shadow、gate 的默认值与 enforcement 均固定为 gpt-6-luna；Claude 角色仍固定为 claude-opus-5-5。Yuan 2026-09-27 D9 决定。
- **Consequences**: ADR-7 (sol) 期间记录的运行与 ADR-8 期间的运行不可直接比较；M6 复查使用 ADR-8 模型。R21-1 的 D1(b) 合成权限证据与模型无关，继续有效。旧 DONE 且未 accept 的 run 通过 reject 重新派发时仍会使用冻结模型；该已知路径记录在 BACKLOG.md，修复前不能声称历史 run 的每条再派发路径均已切到 ADR-8。
- **Supersedes**: ADR-7

---

### ADR-9: paired-session role models are operator-configured
- **Date**: 2026-09-30
- **Status**: Accepted
- **Context**: poker-news-bot 于 2026-09-30 提交 bug 报告（`~/3Cats/poker-news-bot/.compass/results/2026-09-24_ab_pipeline/review_loop_290_bug_report.md`）：v2.9.0 的真实 CLI 路径把各角色模型按厂商写死（ADR-5/ADR-8：codex=gpt-6-luna，claude=claude-opus-5-5），并强制 gate 厂商与 author 相反，导致 `--reviewer-model gpt-6.1-sol --gate-model gpt-6.1-sol` 与“Claude author + Codex reviewer + Codex gate”无法配置；每次新模型发布都要改代码。Yuan 于 2026-09-30 13:15 JST 批准 P0 计划：“三件都同意，按计划推进 P0.”，其中包括 supersede ADR-8。
- **Options considered**: (A) 保持 ADR-8 的模型 pin，每次换模型开新 ADR 并发版；(B) 模型与 gate 厂商由运营者配置，pin 只保留为默认值，用可选 allowlist 和运行时身份检查兜底。
- **Decision**: 采用 (B)。(M1) 默认值不变：未显式指定模型的角色取厂商默认（claude→claude-opus-5-5，codex→gpt-6-luna）；gate 厂商默认取 author 的相反厂商。(M2) 新增 `--gate-vendor {codex,claude}`，可在 paired-session.json 配置；所有 gate 厂商推导点使用解析后的 `args.gate_vendor`；允许与 reviewer 同厂商。(M3) `validate_role_models` 不再 pin 模型，只要求：每个角色的模型 id 形如 `^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,127}$`；若配置了可选键 `allowed_models`（`{"codex": [...], "claude": [...]}`，字符串列表），则每个角色的模型必须在该角色厂商的列表中，格式错误的 allowlist 被拒绝，未设置即无 allowlist。(M4) CLI 上报的模型与该角色配置的模型不一致（`model_identity == MISMATCH`）时，run 进入 HOLD，原因含 “model identity mismatch”；未上报仍只记录为 UNREPORTED，不算错误。(M5) run state 记录每个角色解析后的厂商和模型（新增 `gate_vendor`）；run/resume/accept/reject/note 恢复时以保存值为准，显式给出不同的厂商或模型标志会被拒绝（“role models are fixed for this run”）；没有 `gate_vendor` 的旧 state 按旧规则推导。owner 2026-09-30 批准。
- **Consequences**: ADR-8 的模型 pin 失效，但其默认值保留。benchmark/M7 的可比性改由“每次运行在 state 与 usage ledger 中记录各角色模型，benchmark 运行通过配置固定模型”维持；不同配置下的运行不可直接比较。Claude author 拒绝（1C row 3b）不在本 ADR 范围内，由 P0-3 处理。ADR-5 中“按厂商固定模型”的强制部分同样由本 ADR 取代，其默认模型值保留。
- **Supersedes**: ADR-8

---

### ADR-10: paired-session 的 Step 3.4 gate 默认取 author 的厂商
- **Date**: 2026-10-01
- **Status**: Accepted
- **Context**: ADR-9 (M1) 规定 gate 厂商默认取 author 的相反厂商。owner 于 2026-09-30 决定改为“A 执行 B review，A 家最后终审”，并批准按 P 方案（先扩展 permission-probe，再翻转默认）实施：G-a（v2.9.2）已让 permission-probe 覆盖与 reviewer 不同厂商的 gate 面（`gate_flags_digest` + 第二个 `gate-probe` 回合），G-b（本 ADR，v2.9.3）翻转默认。BACKLOG 中“每个阻塞发现都来自新鲜的对立厂商 gate”这一观察仍然成立：paired-session 中 author ≠ reviewer，所以 author 厂商的 gate 仍与 reviewer 厂商不同，gate 提供的“另一家厂商的新鲜视角”保留下来，只是现在它对立于 reviewer 而不是 author；这个面由 G-a 的 gate probe 证明。
- **Options considered**: (A) 保持 ADR-9 M1（gate 取 author 的相反厂商）；(B) gate 默认取 author 的厂商，可显式覆盖并记录；(C) 只做运营者接受而不扩展 probe（已被 P 方案否决）。
- **Decision**: 采用 (B)。(M1) 未给 `--gate-vendor` 且配置无 `gate_vendor` 键时，`resolve_role_model_defaults` 令 gate 厂商 = author 厂商，gate 模型再按该厂商取默认（codex→gpt-6-luna，claude→claude-opus-5-5）。(M2) run state 的 `config.gate_vendor_source` 记录 `default` 或 `operator`（命令行 `--gate-vendor` 或 `--config` 中的 `gate_vendor` 键即 operator）；没有该键的已保存 run 恢复为 `legacy-derived`；run/resume 输出在 gate 厂商旁打印 `GATE: <vendor> <model> (gate_vendor_source: ...)`。(M3) 恢复绝不静默切换 gate 厂商：没有 `gate_vendor` 的已保存 run 保持旧的“author 的相反厂商”推导（`old_gate_vendor` 只留给这条路径和 M4），其 scope-change successor 的配置注入该推导值，successor 因而保持同一 gate 厂商。(M4) 在创建 state 之前（run、resume、permission-probe）拒绝显式的 `gate_model`：它是另一厂商的已知 id（该厂商 `allowed_models` 中的 id，或 `claude-` / `gpt-` 前缀）而 `gate_vendor` 未显式给出时，提示 `pass --gate-vendor <vendor> to keep it`；显式 `gate_vendor` 搭配另一厂商的模型同样被拒绝。已保存 run 的恢复不受此检查影响。(M5) 示例配置 `paired-session-config.example.json` 加 `gate_vendor: claude`，保持其原有行为（claude gate + claude-opus-5-5）。
- **Consequences**: 部分取代 ADR-9 的 M1（gate 默认取 author 的相反厂商）；ADR-9 其余各条（M2–M5，含“允许与 reviewer 同厂商”和旧 state 按旧规则推导）继续有效，ADR-8 的模型默认值也不变。真实 CLI 上默认配置（codex author + claude reviewer → codex gate）在没有覆盖该 gate 的 PASS gate probe 前被 probe 闸门拒绝，需要先跑一次 `permission-probe`。依赖旧默认的调用方（例如 poker-news-bot 的 Claude author + Codex reviewer + Codex gate）需要显式传 `--gate-vendor codex`。旧 legacy review-loop 协议不变，本 ADR 只适用于 paired-session。
- **Supersedes**: ADR-9 (M1)

---

### ADR-11: D12 legacy-parity lifecycle activation (worktree lifecycle W)
- **Date**: 2026-10-03
- **Status**: Accepted
- **Context**: paired-session 的真实 EXEC（v2.9.x）已经在专用 live worktree 中运行：permission probe PASS 绑定 author/reviewer/gate flags，author 受 sandbox 约束，reviewer 只读，Step 3.4 gate 开启，operator `accept` 不提交。lifecycle（FINISH/POLISH-Q/DOCS/SECURITY/DELIVERY/CLOSE）只在 fake harness 中通过；它是 candidate-tree 设计（scratch 候选根、独立文件系统、coordinator 测试 sandbox、C1/C2 发布、强制 Compass close），真实激活被 e2e-5 的 A1–A5 gate 和激活聚合器挡住。Yuan 于 2026-10-03 15:30 JST：“为什么 legacy 里的那些 doc/security/polish 的活接入新的 review-loop 要几周, 这明显不合理” → “同意，A 道按 legacy 对等路线改优先级”（D12）。lane A 的 parity map（2026-10-03，supervisor 验收）比较了两条路线，Yuan 于 18:02 JST 对 D-1..D-8 作出决定。
- **Options considered**: (A) 继续按 e2e-5 完成 A1–A5 与聚合器后激活 candidate-tree lifecycle；(B) 直接放开 candidate-tree lifecycle（其 writer 根不在 probe 覆盖范围内，还需独立文件系统、hook runner、按计划推导的写授权和强制 BACKLOG item，达不到真实 EXEC 的同一门槛）；(W) worktree lifecycle：FINISH → POLISH-Q → DOCS → SECURITY 作为真实 drive loop 在同一 worktree 中的后续 turn，复用真实 EXEC 的角色、flags、probe 与 gate。
- **Decision**: 采用 (W)（D-2）。(D-1) `auto_commit: true` 时，`accept --expect <digest>` 授权一次不触发 hooks 的本地提交，提交内容为被接受的 manifest；默认 `auto_commit: false`，不提交；push/PR/merge 保持关闭（D8）。(D-3) 不做 Compass close。(D-4) `lifecycle_mode=on` 只能来自 CLI 或 operator profile，workspace `.review-loop/paired-session.json` 仍被拒绝；v2.10.0 由 skill 开启。(D-5) 使用 coordinator 原生的无 hook 提交路径。(D-6) SECURITY 同时运行 `scripts/security_preflight.py`。(D-7) lifecycle run 拒绝 `--accept-unverified-claude-author` 与 `--accept-probe-skip`，允许经过验证的 probe-cache 复用。(D-8) 与真实 EXEC 一致，允许 author 与 reviewer 同厂商。沿用 legacy 默认值（D12 原文）：`auto_commit` false、`docs_file` CHANGELOG.md、`skip_quality_polish` false。设计见 `paired_session/docs/e2e-6-worktree-lifecycle.md`。
- **Consequences**: e2e-5 的 A1–A5 gate、激活聚合器、CW-b、A2C、A3、pending-dispatch 测试、candidate-tree 真实激活、hook runner（doc 4b）、SECURITY repair/ignore consent 与 Compass CLOSE 都转为 v2.10.0 之后的 hardening，不再阻塞默认入口切换。candidate-tree 路线保持 fake-only，其断言不变。author TMP 仍在 `run_dir/author-tmp`，与真实 EXEC 相同；TMP 隔离（A3）属于 hardening。实现分 W1a（激活）、W1b（FINISH）、W2a（POLISH-Q）、W2b（DOCS）、W3a（SECURITY）、W3b（DELIVERY）；W1a 之前真实路径仍拒绝 `lifecycle_mode=on`，W1b 之前 W run 在 EXEC 收敛后 HOLD。断言授权仅限 Round 49 原文点名的三项、仅用于 W1a：`test_lifecycle_on_and_old_done_are_refused_before_dispatch` 第一个子测试翻转、`test_fake_lifecycle_state_receipts_resume_idempotently_and_cli_stays_off` 中两条 plain-Coordinator 断言翻转、`test_lifecycle_role_manifest_drift_and_shared_tmp_fail_closed` 拆分；`test_lifecycle_project_config_enablement_is_refused` 与 `test_fake_lifecycle_guard_rejects_real_provider_path` 保持不变。doc 1 中“reviewer 与 author 同厂商时拒绝激活”的规定由 D-8 取代。本 ADR 意在满足 ADR-6 对 legacy polish/docs/security/specialist 对等决定的要求，由 owner 在 1D go 时确认；默认入口真正切换仍要等 W3b 落地以及 ADR-6 的其他条件。
- **Amendments**: (2026-10-04, D-EFF，`paired_session/docs/efficient-mode.md`) D-7 只适用于 strict run；默认的 efficient run 不需要 waiver，也不记录（打印 NOTE）。(2026-10-04, E-12，`paired_session/docs/v2.10-entry-switch.md` §8) D12 + D-2 + W2a 即 ADR-6 要求的对等决定；1C closure 与 M6 不再单独卡默认入口，由 E-1 加上 10-01 记下的 M6 残留项（干净的 Claude-author probe PASS；一次从普通 shell 启动、证据完整的 run）取代；E-1 于 2026-10-04 修订为 GitHub Actions 全绿 + 1 次经默认入口、lifecycle on、走到 ACCEPTED 的真实 run；默认入口不再标注 experimental。(2026-10-05, supervisor) 其中“干净的 Claude-author probe PASS”这一 M6 残留项按 D-EFF（owner 2026-10-04 18:35）属于 C 类，只适用于 strict，已被修订后的 E-1 取代，不是 v2.10.0 的发版条件。
- **Supersedes**: 无（部分取代 e2e-5 §Scope and authority 中的激活顺序与 doc 1 的同厂商拒绝）

---

### ADR-12: paired-session Codex 角色默认模型改为 gpt-6.1-sol
- **Date**: 2026-10-04
- **Status**: Accepted
- **Context**: ADR-9 (M1) 保留了按厂商的默认模型（codex→gpt-6-luna），ADR-10 沿用。Yuan 于 2026-10-04 09:15 JST 选择“改成 gpt-6.1-sol”（推荐项是保留 luna），09:20 补充“默认 claude 这边就是 opus5.5，codex 那边就是 6.1-sol”。gpt-6.1-sol 需要 codex-cli 0.159.2 及以上；更旧的 CLI 在第一次派发时才会失败，不能让默认值在 run 中途失败。监督者 2026-10-04 16:00 决定：测试 harness 的 fake codex 报告今天真实 CLI 上验证过的 0.160.0（v2.9.6 的 owner 真实 probe p296.sh P1/P2 PASS），版本拒绝在所有路径上生效，没有测试专用的绕过。
- **Options considered**: (A) 保持 gpt-6-luna 默认；(B) Codex 默认改为 gpt-6.1-sol，CLI 过旧时在创建 state 前拒绝并给出修法。
- **Decision**: 采用 (B)。(M1) 未显式指定模型的 Codex 角色（author、reviewer、gate）默认取 `gpt-6.1-sol`；Claude 默认不变（claude-opus-5-5）。(M2) 只要有 Codex 角色取了这个默认值，就在创建 run state 之前读取 `codex --version`；低于 0.159.2 或读不出版本时拒绝，消息写明 `upgrade the Codex CLI, or pass --author-model/--reviewer-model/--gate-model gpt-6-luna`（只列取了默认值的角色）。显式指定模型的角色不受此检查。(M3) 已保存的 run 恢复时沿用冻结在 state 里的模型（ADR-9 M5），不迁移，也不做版本检查。(M4) `VERIFIED_CODEX_CLI_VERSIONS` 增加 `codex-cli 0.160.0`，依据是上述真实 probe 的 PASS 记录（`.compass/results/2026-10-04_daily-report.md` T1）。owner 2026-10-04 决定，监督者 2026-10-04 16:00 记录 harness 决定。
- **Consequences**: 取代 ADR-9 (M1) 中 Codex 默认模型的取值，以及 ADR-10 (M1) 中 “codex→gpt-6-luna” 的默认值；ADR-9 的运营者配置、allowlist、身份检查和冻结规则（M2–M5）以及 ADR-10 的 gate 厂商规则不变。用 0.157.0 等旧 CLI 且依赖默认 Codex 模型的调用方，需要升级 CLI 或显式传 `gpt-6-luna`。permission-probe 绑定 author 模型，所以依赖默认值的运营者在升级后需要重跑一次 `permission-probe`（旧 PASS 和 probe 缓存不再命中）。版本检查只对已通过程序绑定（program_binding）的 codex 路径执行，绝不执行 workspace 指定的程序；只对会创建 state 的 run、resume、permission-probe 执行。默认改变前后的 run 成本与评审质量不能直接比较。示例配置、README 和 skills 中写死的旧默认值由 models-b 处理。
- **Supersedes**: ADR-9 (M1) Codex default value; ADR-10 (M1) Codex default value

---

### ADR-13: D-OWNER-1005 — owner answers to the 2026-10-05 decision sheet
- **Date**: 2026-10-05
- **Status**: Accepted. The D11 keep/retire answers are provisional; see Consequences.
- **Context**: After D-READY (ADR-6 Amendments), the supervisor put the open owner questions on one decision sheet:
  - 11 items, 59 radio questions;
  - input `decisions_input.json`, sha256 `6e003a6e…`, in the main checkout's `.compass/results/2026-10-05_owner-decisions/`.

  The owner answered all 59 (`owner_answers_v1.json`, received about 20:20 JST, `complete: true`). The owner's caveat,
  verbatim: "但是有一些是 keep legacy 还是 retire 的问题, 我其实不太确定. 我建议先按这个结论记下. 但是真到相关工作项的时候, 再单独和我确认一下. 反正每个 workitem 也不小. 但那个时候上下文更清晰. 我更能理解是什么问题."
- **Options considered**: Per question, the sheet's options. Every answer below is the owner's choice.
- **Decision**: The answers, by item.
  - **D01** (D-LG1 review-only entry, Q1–Q9): all nine confirmed. Q1–Q3, Q5 and Q7–Q9 are implemented in v2.11.0;
    Q4 is a documented mapping only (no code); Q6 defers to D09.
    - Q1 `run --review-only`; Q2 default base `HEAD`; Q3 full W lifecycle through the skill, lifecycle off only for
      CLI/harness.
    - Q4 `--stop-after exec-round` maps to `--max-exec-rounds 1 --lifecycle-mode off --adversarial-gate off`.
    - Q5 refuse a base that is not an ancestor of `HEAD`; Q6 code-quality-loop decided in D09.
    - Q7 the unrelated-dirty-work rule; Q8 pre-owned docs; Q9 the existing change is EXEC round 1.
  - **D02** (smokefix): Codex review round 4 authorized ("r4"); commit after APPROVE/APPROVE_WITH_FINDINGS.
  - **D03** (lg2-design, the review-pr port): round 4 authorized ("r4"). Q-R1..Q-R10 as recommended:
    - Q-R1 C: report mode only in v1.
    - Q-R2: GitHub PRs through read-only `gh`, plus any local or remote ref.
    - Q-R3: no test command unless the operator confirms one for the review.
    - Q-R4: off by default; one opt-in `gh pr review --comment` after a second confirmation; never approve or request
      changes; no inline comments in v1.
    - Q-R5: comment-analyzer and type-design-analyzer only in review-pr.
    - Q-R6: map the ledger severities to Critical/Security/Important/Suggestions.
    - Q-R7: a temporary self-contained clone (`--reference-if-able --dissociate`).
    - Q-R8: `/review-loop:review-pr` follows `entry` after LG2-c (supersedes E-8 for review-pr only).
    - Q-R10: pin the base tip and report it; ask the operator above about 100 files or 5,000 changed lines.
    - Q-R9: the owner chose "after_lg1" (decide code-quality-loop after the first real LG1 run). D09 = A now resolves
      it: code-quality-loop retires onto the review-only entry.
  - **D04** (m7-s3, the D-b1 transcript scanner): redesign. The redesign has three parts:
    - (a) bounded resolution of simple assignments and heredocs within one command, or a split between pinned-protocol
      commands and free model commands;
    - (b) the known tools `Skill` and `StructuredOutput`;
    - (c) m7-s4 real transcripts as a zero-false-positive regression corpus, plus the R3 wildcard fix.

    The new design then gets three review rounds.
  - **D05** (M7 arm login isolation): `claude setup-token`, one OAuth token for every arm's config directory; verify it
    in a rehearsal first. Pilot leftovers: clean. The supervisor removed the 4 m7-pilot directories under
    `~/.claude/projects` at 20:25 JST.
  - **D06** (M7 scored runs): authorize them after D04 and D05 are done. The provisional corpus decision is confirmed:
    keep the 4 zero-hit document cases and add cases from other repositories.
  - **D07** (F6, another vendor's global-config change): record only, accepted as a residual.
  - **D08**: add the `tests/` pytest suite to GitHub CI; the owner authorizes the workflow change.
  - **D09** (Q6, code-quality-loop): option A, retire onto `run --review-only` + POLISH-Q.
    - Capability 1 (the simplifier and test-consolidation writers): keep and port. The sheet recommended defer. This is
      the same question as D11 L117 and is provisional with it.
    - Capability 3 (comment-analyzer, type-design-analyzer): defer to D-LG2.
    - Capabilities 2 (reorganize), 4 (static analysis with artifacts), 5 (auto-loading design docs) and 6 (whole-project
      docs scan): drop.
  - **D10** (ADR-6 criteria (2) and (4), E-12). Recorded as given; D-READY already treats the gate as met, so these
    answers do not gate retirement:
    - criterion (2) is counted on the gate-run series;
    - supervisor-driven toy runs with the Codex trust cleanup do not count;
    - the driver-session overseer-cost measurement is accepted;
    - (4b) uses the proposed size floor (a real item, default entry, lifecycle on, ACCEPTED, at least 6 files and 400
      lines), and the owner names the next qualifying item;
    - (4c): amend ADR-6 to accept the offline evidence;
    - E-12: run one evidence-complete normal-shell run.
  - **D11** (the 18 owner rows of the legacy map in `docs/paired-session-migration.md`; `Lnn` = the row's line when the
    sheet was built). All answers are **provisional**.
    - Keep legacy (13): L75 plan-exists auto-route; L78 `execute --plan`; L80 intermediate `--stop-after` stops; L89
      the stage A fallback; L90 handsfree reviewer decisions; L99 `judgment_model`/`cheap_model` (add a mapping); L100
      soft limits (add a continue path); L102 `commit_message_prefix` (add a mapping); L108 `cross_vendor_review` (add
      a check); L117 the simplifier and test-consolidation writers (port); L119 dispute/triage (add a dispute flow);
      L120 the Chinese delivery report (bring paired-session up to it); L135 CI and off-macOS tests.
    - Retire (5): L104 `handsfree`; L105 `review_focus`/`review_style`/`quality_focus` (warn or drop); L107
      `adversarial_gate_skip_paths` (delete `skip_globs`); L123 Compass checkpoint and MemPalace injection; L133 Linux
      (open paired-session after a real Linux run).
    - Owner note on L123: "mem palace早就被踢出去了, 我们现在完全不用他. 不用对齐这个."
- **Amends**: ADR-6 criterion (4c): it accepts the offline test evidence (D10 `amend_offline`). D-READY had already
  treated the gate as met; this records the owner's choice for (4c).
- **Consequences**:
  - The D11 answers are recorded, not implemented. Before any work item implements a D11 row, the supervisor confirms
    that row with the owner again.
  - Until then the migration guide lists the 13 keep rows as removal work items, each needing a paired-session
    equivalent or a re-confirmed retire, and the 5 retire rows as pending re-confirmation.
  - D02 and D03 lift the 3-round review cap for those two units only, to one round 4. The supervisor's rule: if round
    4 still finds problems, stop and report; there is no round 5.
  - M7 stays optional (D-READY); D04–D06 order its preparation if it runs.
  - Removal preconditions: `docs/paired-session-migration.md` "Deprecation status".
- **Addendum (2026-10-05, owner answers in chat after the decision sheet)**:
  - (a) **Post-gate repair round = A.** The rule as the supervisor put it to the owner (the owner answered "A"),
    verbatim: "终审打回后，修复再过一轮审查，不占 3 轮上限，每次终审只给这一轮；这一轮还不过，就停下来问你".
    - After a failed final gate, the fixes get exactly one more review round by the per-round reviewer.
    - That round is outside the 3-round cap. It also follows an owner-authorized round 4. The basis is the
      supervisor's question to the owner, which the owner answered "A", verbatim:
      "smokefix 和 lg2-design 走这轮终审后的修复审查。审查工具现在最多只放行第 4 轮，会顺带改成允许这一轮。"
    - The review ledger numbers that round after the last one (`r5-postgate` for smokefix and lg2-design). It is not a
      general round 5: the "no round 5" rule under Consequences above still limits ordinary rounds.
    - There is one such round per final gate. If it does not approve, the unit stops and the owner is asked; there are
      no further rounds.
    - 2026-10-05: smokefix's post-gate round did not pass (REQUEST_CHANGES). The owner then ruled "监工复核后收下"
      (21:17 JST): the fix f9388b5 is accepted on supervisor review.
    - Supervisor-local tooling (untracked): `.compass/results/2026-09-23_self-audit-roadmap/review_round.py
      --post-gate-repair`; not part of the decision.
  - (b) **D12 = A:** the review-only `max_exec_rounds` stays 4; there is no code change. It answers the question from
    the ws12 run (`paired_session/docs/legacy-deprecation-readiness.md` §3.2b).
  - (c) **Review chain ABA/BAB, as in ADR-10.** The owner, verbatim:
    "如果 A 写, B review, 最后就 A 加自己做对抗性审查, 全新独立的 session, 不带作者上下文, 反之, 就是 BAB."
    - The other vendor reviews the rounds.
    - After its approval, the author's vendor runs an adversarial final review with no author context (a fresh,
      independent session).
    - Fixes from the final review go back to the round reviewer under (a).
    - This applies to lane units as well as to paired-session runs.
    - Owner 2026-10-06: ABA/BAB is the recommended default, not a requirement; per-role vendors stay freely configurable (e.g. AAB or BBA when quota is short).
  - (d) The D11 rows stay provisional and are re-confirmed with the owner per work item, as recorded under Consequences
    above (cross-reference only; nothing changes).

### ADR-14: the remaining 1C items close as accepted residuals
- **Date**: 2026-10-07
- **Status**: Accepted.
- **Context**: After the 2026-10-06 backlog triage, P1 held only five 1C safety items: R22-1 F1 (workspace config selects operator-executed tools), F3 (ignored files and .git outside the review snapshot), F4 (Codex global MCP/notify/profile), F6 (global config monitor coverage) and M6 (installed Codex writes workspace trust into the global config). All are class C hardening under D-EFF (2026-10-04), whose strict mode is optional and frozen.
- **Decision**: The owner, verbatim: "1C 那几项按残余关掉吧". The five items move to BACKLOG Done as accepted residuals; no further work is scheduled.
- **Consequences**: P0 and P1 are empty. The realistic M6 case stays covered by an isolated CODEX_HOME per acceptance run (owner P0 2026-10-06) and the HYGIENE-1/2 warnings. Reopening any of them needs a field report of normal-use harm, per the owner threat model (users and models are assumed not to act maliciously).

### ADR-15: D11-1006 — final owner answers to the 18 legacy-map rows
- **Date**: 2026-10-07
- **Status**: Accepted. Supersedes the provisional D11 answers in ADR-13; these are the confirmed answers.
- **Context**: ADR-13 recorded the D11 answers as provisional, to be re-confirmed per work item. On 2026-10-06 the supervisor rebuilt the sheet with usage evidence from the two consumer repositories and current paired-session coverage (sheet `scratchpad/d11-sheet.html`, published as a private artifact). Yuan answered all rows on 2026-10-07.
- **Decision** (owner answer block, verbatim):
  ```
  A: L89=retire; L108=retire; L75=covered; L78=covered; L80=retire; L90=retire; L99=retire; L102=retire; L119=retire
  B: L105=port; L117=port; L120=port; L100=covered; L135=covered
  C: L123=retire; L104=retire; L107=retire; L133=linux
  changed from recommendation: L133
  ```
  - Retire (10): L89 the stage A fallback, L108 `cross_vendor_review`, L80 intermediate `--stop-after`, L90 handsfree reviewer decisions, L99 `judgment_model`/`cheap_model`, L102 `commit_message_prefix`, L119 dispute/triage, L123 Compass/MemPalace injection, L104 `handsfree`, L107 `adversarial_gate_skip_paths` (delete the unused `skip_globs`).
  - Covered (4): L75 plan-exists auto-route, L78 `execute --plan`, L100 soft limits (amended 2026-10-07: lane B found no continue path at a round-limit HOLD — `reject` works only at DONE and the caps are frozen at creation; the owner chose to add one, `resume --add-rounds N`, so L100 becomes a port), L135 CI and off-macOS tests (GitHub Actions, D08).
  - Port (3): L105 `review_focus`/`review_style`/`quality_focus` into the reviewer, gate and specialist prompts (changed from the 10-05 retire: both consumers set them); L117 the quality writers (shipped as D09 POLISH-Q, v2.12.5-6); L120 the full delivery report (shipped in v2.12.8).
  - L133 Linux: **needed** (changed from the recommendation "macOS only"). The paired-session default entry opens to Linux after one real Linux run.
  - **Amended 2026-10-07 (owner)**: L133 is dropped; review-loop declares macOS only for now. Dot's Linux environment could not host a real run (task 23: no Claude CLI, no writable/persistent home, unstable API reachability, no 60-minute guarantee), and the owner, verbatim: "如果他那边不能做, 我就放弃这个 work item. 暂不支持 linux. 反正我自己用不上." Legacy removal does not wait for Linux; after removal a non-macOS host gets a clear refusal instead of the legacy fallback.
- **Consequences**: Work items: L105 (lane A), L107 and the migration-guide map update, L133 (a Linux readiness audit, then one real Linux run; the host for that run: a GitHub Actions Linux runner, owner 2026-10-07, with the Claude subscription OAuth token and the Codex auth of the isolated acceptance CODEX_HOME as repository secrets). Once L105, L107 and L133 land, the remaining legacy deletion has no open owner rows.

### ADR-16: LG-DEL — how legacy is removed
- **Date**: 2026-10-07
- **Status**: Accepted.
- **Context**: Lane A's design `.compass/results/2026-10-07_lgdel-design.md` (inventory of 24 Claude and 9 Codex paths that still reach legacy, a target per path, the deletion list, 478 legacy-only tests in 18 modules, a 3-unit split). The ADR-6 removal preconditions are met (review-pr LG2, code-quality-loop CQL-RETIRE, ADR-15 rows; L133 dropped).
- **Decision** (owner answers 2026-10-07):
  - Release: **ship the removal as 2.13.x first** (LG-DEL-1 routing 2.13.0, LG-DEL-2 deletion 2.13.1, LG-DEL-3 loader/lint 2.13.2), then the full docs review, then 3.0.0 (the supervisor had recommended holding everything for 3.0.0; the owner chose 2.13.x). User-facing refusal text therefore names the release that removed legacy (v2.13.0), not v3.0.0.
  - `entry: legacy` after removal: refused with one line telling the user to remove the key.
  - `/review-loop:plan`, `/review-loop:execute`, `/review-loop:legacy` and the Codex plan/execute skills: deleted; the guide and release notes name the replacements.
  - Deletion scope approved: the legacy-only tests listed in the design §4.1 (18 modules, 478 tests), the 22 legacy smoke cases and `run-skill-smoke`, the M7 comparison tooling; keep the `run-skill-lint` engine and the paired-session contracts. This is an owner-approved removal, not a regression-red-line edit.
  - Q5 (paired-session's own older formats, e.g. lifecycle off as the CLI default): not part of LG-DEL; the v3.0 review decides (supervisor default, per the design's recommendation).
  - Agents: all 12 `agents/` files stay (role manifests hash them; changing them would break resume of in-flight runs).
- **Consequences**: LG-DEL-1 starts after v2.12.9; each unit gets Codex review and a fresh Opus gate; each 2.13.x release needs CI + one real default-entry run like any release.

### ADR-17: V3-1008 — the v3.0.0 review decisions
- **Date**: 2026-10-08
- **Status**: Accepted.
- **Context**: After the legacy removal (v2.13.0-2.13.2), lanes A and B audited the whole repository read-only (`.compass/results/lanea/v3-audit-a.md`: ~75 findings on the live docs surface; `.compass/results/laneb/v3-audit-b.md`: historical docs and leftover code, incl. ADR-16 Q5). The 11 items that change behaviour, delete tests or delete files went on a decision sheet (`scratchpad/v3-sheet.html`, private artifact). Owner, 2026-10-08: "决策单全部按推荐走."
- **Decision** (all recommendations):
  - V1 `--lifecycle-mode` CLI default becomes `on` (the harness passes `off` explicitly; the one assertion pinning the old default changes).
  - V2 a state-format version gate: runs saved before 3.0 are refused on resume/accept with "finish or abort them on 2.13.x"; the old-state compatibility shims (old gate vendor default, missing safety_mode → strict, budget migration, `skip_globs`/`--skip-globs`, …) are deleted with their tests.
  - V3 the lifecycle-off route is deleted in 3.0 (polish round, `resume --polish`, FIELD-32 recheck, RLO hint), after V1 and V2.
  - V4 the test-only fake lifecycle (~2,450 lines, 19 modules, `descriptor_mutation.py`) is deleted with its ~136 tests.
  - V5 legacy branches in scripts are deleted (read_protocol `.review-loop/tmp`, delivery_scope `.review-loop/` output exception and `check`, the empty lint assertion `claude_reviewer_command_flags_present`), with the tests that pin them.
  - V6 `auto_commit: false` in `.review-loop/config.md` is honoured by the `/review-loop` review-only route too (both hosts' entries pass it).
  - V7 this repository's `.review-loop/config.md` drops `reviewer_model` (its contract becomes a not-contains).
  - V8 historical docs: the 13 unlinked ones move to `docs/history/` (3 M7 docs, v2.9.0 checklist, 6 superpowers spec/plans, `m6-first-real-run.md`, and 2 legacy-era `tasks/` docs: the orchestration-overhead problem statement and the protocol-slimming plan) with links fixed; `tasks/ideas.md` and `tasks/review-loop-orchestration-overhead-plan.md` are deleted.
  - V9 the 12 `## Migrated — README.md` snapshot blocks (CLAUDE.md, ARCHITECTURE.md, DESIGN.md) are dropped for pointers; the CLAUDE.md pitfall keeps only "move needle and text together".
  - V10 SSOT: `paired_session/README.md` owns the coordinator CLI rules (accept/reject/override/round limits/exit codes); PSE keeps host behaviour and links to it.
  - V11 all 12 `agents/*.md` are rewritten in 3.0 (drop `tier:`, report format "answer in the schema the caller gives", no orchestrator/session/launcher references); the release note says in-flight runs finish on 2.13.x.
- **Authorization (owner, 2026-10-08)**: when a lane session's own permissions block `git rm`/`git mv` for a deletion or move that ADR-17 approves, the supervisor checks the lane's exact list against ADR-17 and runs it in the lane's worktree ("ADR-17 范围内长期授权"); anything outside ADR-17 still goes to the owner.
- **Consequences**: Test deletions and rewrites listed in the two audits are owner-approved removals, not regression-red-line edits; every other previously passing test stays untouched. V2, V3 and V11 break resume of runs saved on 2.13.x, so they ship only in 3.0.0 with that release note.

- **Amendment 2026-10-08 (V3 scope)**: owner chose scope A — 3.0.0 deletes only the four named lifecycle-off features (polish round, `resume --polish`, FIELD-32 recheck, RLO hint); `--lifecycle-mode off` stays as a minimal route (the test harness runs on it; new runs default to `on` since V1). Deleting the whole off route and migrating ~450 off-route test methods to the worktree lifecycle is post-3.0 backlog (Codex plan `.compass/results/laneb/v3-plan.md`: option B, 9 slices, 13 test changes outside the approved list).

## ADR-18: staged lifecycle-off removal (owner 2026-10-09)

Decision: remove lifecycle-off in stages. OFF-2 is step 1: every public CLI and documented
Python entry point uses the worktree lifecycle. Explicit off, gate-off, held-tree override
acceptance and the Claude-author/probe-skip waivers receive explicit refusals with supported
alternatives. The separate Codex CLI version override remains supported. Saved off runs finish
on the pinned v3.0.4 copy at `~/paired-runs/review-loop-v3.0.4`; this release refuses their
continuation and acceptance/rejection, while status, stop and snapshot remain available.

Keep the existing off implementation solely as an internal test fixture behind one undocumented
switch set by shared test helpers. Owner-approved B assertions of removed user behavior may be
deleted or replaced with refusal assertions, with each old → new change listed in the OFF-2 report.
Step 2 migrates the 166 class A tests to on. Step 3 migrates the 530 class C tests opportunistically
when their modules change. Delete the internal off implementation once no test uses it.
The executed OFF-1b census provides the method inventory and reasons.

Threat model: reasonable protection for normal use, assuming users and models do not act
maliciously or cross boundaries. The internal fixture switch is not a security boundary;
absolute safety, adversarial switch use and worst-case hardening are outside this decision.


## ADR-19: lifecycle off is the supported stop-after-gate route (owner 2026-10-09 18:50 JST)

Supersedes ADR-18. Owner feedback relayed by the poker-news-bot PM: “我希望是gate 以后允许停下，其他返回给我们自己做。” The staged deletion plan is cancelled. Lifecycle off stays supported for CLI, operator/workspace profiles and documented Python entry points: PLAN -> EXEC -> GATE -> DONE, acceptance pending. With auto_commit false, accept hands back the uncommitted tree; the operator handles FINISH, POLISH-Q, documentation, security review and merging. New runs still default to on, the full lifecycle. Saved off runs continue normally. Tests may use either route; the OFF-3 class-A migrations to on stay.

The test-only `PAIRED_SESSION_INTERNAL_TEST_LIFECYCLE_OFF` remains solely as the shared Python-API test default, preserving the pre-existing off fixture meanings; it does not gate user access to off. Separate removed-option fixtures preserve unrelated old test coverage.

The separate removals of gate off, round-limit override acceptance, strict Claude-author opt-in and probe-skip acceptance stay approved and refused. The Codex CLI version override remains supported.

Threat model: reasonable safeguards within the task's scope, assuming users and models do not act maliciously or cross boundaries. The purpose is not absolute safety or exhaustive worst-case hardening; reviewers should assess this owner-approved scope.


## ADR-20: native Windows support (owner 2026-10-26)

Owner request (Yuan, 2026-10-26): "要支持在windows上跑这个插件 … 你直接开一个wi, 把这个支持加一下吧." Target host: native
Windows, Claude Code desktop, PowerShell; paired-session full runs and review-pr. Plan:
`.compass/results/2026-10-26_wi-win_plan.md` (WI-WIN, batches W1-W7, then W8-W9 from the windows-latest runs and the final gate). Every Windows change sits behind
`winplat.IS_WINDOWS`; the macOS code paths and bytes are unchanged.

Decisions:
- D1 Read-only Claude roles on Windows: Claude Code has no Bash sandbox on native Windows. They run with the sandbox
  off (`sandbox.enabled` and `failIfUnavailable` false), keep Edit/Write denied and the exact Bash allowlist, and keep
  the post-turn read-only workspace check (a change voids the turn, restores and HOLDs). Strict mode refuses on Windows.
- D2 `--detach` is not supported on Windows in v1 and refuses with a clear message. A turn's process tree is still
  killed on timeout, through a named Job Object per turn.
- D3 Minor version v3.3.0. Gate: cross-vendor review, green CI (the macOS/Linux jobs plus a windows-latest job with fake
  CLIs), one macOS real run and a real Windows run by Yuan.
- D4 Linux, WSL included, stays unsupported; only native Windows is added. `permission-probe` refuses on Windows too
  (it verifies the Bash sandbox that Windows lacks).

Accepted residuals (owner threat model below):
- No OS sandbox for Claude roles on Windows: the Claude author's Bash is unsandboxed and can write outside the
  workspace, the run dir included; read-only roles rely on the permission rules and the post-turn check.
- In `dontAsk` mode Claude Code may auto-approve its built-in read-only Bash commands beyond the exact allowlist; with
  no sandbox under them they run unconfined (read-only by design).
- Credential files stay readable by Bash: the Read deny rules added on Windows cover the Read tool only, and secret env
  vars are not hidden from Bash.
- Path-based scratch removal on Windows (lstat, then act; reparse points are removed as themselves, never followed),
  without the POSIX fd-relative walk.
- The Job Object launcher ends a turn's leftover processes when the turn's CLI exits (a POSIX author turn's leftovers
  keep running); a launcher killed from outside drops the job name, and a probe then reports the turn gone.

Verification plan: the windows-latest CI job runs the Windows test modules (`paired_session/windows-ci-modules.txt`)
and the W7 fake-CLI end-to-end runs (ACCEPTED and REPORTED); the macOS/Linux jobs stay green; one macOS real run is
ACCEPTED; Yuan's real Windows runs from PowerShell steps (one paired-session run ACCEPTED with a Claude author and a
Codex reviewer, one review-pr run REPORTED) are recorded as release evidence in the CHANGELOG.

Threat model (owner, verbatim): "你得和reviewer讲清楚，我们的目的不是做到绝对的安全，而是默认用户和模型不会做坏事。不会越界，所以只做合理范围内的防护，不能死磕边界情况，和最坏情况".
Where a POSIX hardening (0700 + uid ownership, O_NOFOLLOW fd walks, unlink-while-locked) has no cheap Windows
equivalent, Windows uses a simple reasonable check (a real directory, not a reparse point, under the user's profile or
temp directory) instead of an ACL/SID layer.

## ADR-21: WI-GEM — Gemini (Antigravity CLI `agy`) as a third paired-session vendor (owner 2026-10-29)

Context: Yuan has a Google AI Pro plan and wants a third agent that keeps a run going when the Codex or the Claude quota runs out, and a path to adopt future Gemini models by changing a model id. Gemini CLI personal OAuth is shut down; the client is `agy` (Antigravity CLI). A 2026-10-29 spike passed non-interactive auth, `--json-schema`, `--conversation <id>`, tool steps in stream-json and read-only under `--sandbox`. The coordinator hard-codes two vendors.

Decision (owner approved 2026-10-29, "通过，开始 B1"; Q1 and Q2 answered "允许"):

- G1 `gemini` is a third value for `author_vendor`, `reviewer_vendor` and `gate_vendor`, driven by `agy` (`--gemini-bin`, operator profile key `gemini_bin`). Vendor branches become explicit tables; an unknown vendor fails closed instead of falling through to Codex. Only the binaries of dispatched vendors are bound, so installations without agy keep working.
- G2 In v1 gemini may be reviewer (the shadow follows the reviewer vendor) and gate. `author_vendor: gemini` is refused until a later batch.
- G3 Defaults are unchanged (author codex, reviewer claude, ADR-10 gate default = author vendor); gemini is used only when the operator names it. ADR-10 M4 generalises from "the other vendor" to "any vendor other than the gate vendor", adding the `gemini-` prefix and consulting every vendor's `allowed_models`.
- G4 Gemini roles run in efficient mode only; `--strict` with a gemini role is refused before dispatch (no agy permission probe in v1). All post-turn guards apply unchanged.
- G5 Read-only roles run `agy` with `--sandbox` and session-only `--settings` permissions (deny `write_file(*)`, `read_url(*)`, `execute_url(*)`, `mcp(*)`; allow `command(*)`), a per-dispatch TMPDIR, cwd = workspace. Never `--dangerously-skip-permissions`, `--print-timeout` (it returns partial output as SUCCESS) or `--mode plan` (it does not confine the shell); the coordinator's own timeout ends the process.
- G6 A gemini turn succeeds only with status SUCCESS, a non-empty response or schema-valid `structured_output`, and no `denied_actions` (a denial ends the agy turn with SUCCESS and an empty response). Otherwise it fails with the reason named; unknown error text holds verbatim.
- G7 Answer = `structured_output`; session id = `conversation_id` (persistent reviewer via `--conversation`); model = `init.model`; usage = `result.usage`; tool calls = `step_update` tool steps, with the "Command exited with code N" line as the exit status.
- G8 agy has no documented home-isolation variable: v1 snapshots `~/.gemini/antigravity-cli/settings.json` (label `gemini_settings`) like the other vendors' global config, ignores per-conversation directories, and records `agy --version` per turn; a version change between turns is a NOTE (agy self-updates), not a HOLD.
- G9 A vendor is the CLI that runs the role. Under vendor gemini the profile may choose any model agy serves, including claude-* and gpt-oss; the run records vendor and model so a same-family pairing is visible. No new refusal.
- G10 A gemini gate with a gemini reviewer is allowed, like today's same-vendor combinations.
- G11 The work stays on branch `explore/gemini-vendor` during the stable trial and is released later as a minor version, gated by a cross-vendor review, CI and one real run with gemini as reviewer and gate that ends ACCEPTED. Batches: B1 plumbing and validation with a fake gemini CLI; B2 the agy adapter (argv, parsing, outcome classification, global config); B3 docs and the real run.

Threat model: reasonable safeguards within the task's scope, assuming users and models do not act maliciously or cross boundaries. The purpose is not absolute safety or exhaustive worst-case hardening; reviewers should assess this owner-approved scope.

Amendment 2026-10-29 (B1 fix 7902669, V317-FB contract): codex_bin and claude_bin stay always bound and required; gemini_bin is bound and required only when a role runs gemini or the saved run froze it.

Amendment 2026-11-28 (v3.18.1 WI-AGYBIN): gemini_bin is bound and required only while a role runs gemini; after the last gemini role is switched away on resume, the frozen gemini_bin binding is dropped at the next dispatch. The run keeps its agy path in state while any role runs gemini.

Amendment 2026-10-29 (B3a, live agy test): the read-only settings also allow read_file(*); headless agy denies reads outside the workspace otherwise, and reviews read run/context files there.

Amendment 2026-11-01 (GM1, merge onto v3.4.0): gemini is not part of ADR-20. On native Windows a gemini role, named on the command line, in the profile or frozen in a saved run, is refused before any lease or state write (`REFUSED: a gemini role is not supported on Windows ...`); `status`, `abort` and `stop` stay usable. Gemini read-only turns use the v3.4.0 scratch layout like the Codex read-only roles: the per-dispatch TMPDIR sits under the run's external `scratch_base` (legacy runs keep `run_dir/role-tmp`), and the INTERNAL_WORKSPACE_DIRS exclusions apply to them unchanged because the read-only checks key on the role, not the vendor.

Amendment 2026-11-01 (owner, v3.5.0 release gate): Codex quota is exhausted, so the owner had Opus review the whole release delta in place of the cross-vendor (Sol) review, and accepted runs 6f497f93 (ACCEPTED, af0cfc8) and 85f8ba20 (merged code: every gemini turn up to the DOCS reviewer succeeded, then the Gemini individual quota held the run) as the G11 real-run evidence. The agy exit status is read only from the first line of a run_command output (review finding).

Amendment 2026-11-19 (WI-GEM2, owner): G2 lifted — `author_vendor: gemini` runs the PLAN and EXEC author turns and the writers that follow the author's vendor (finisher, docs writer, POLISH-Q writers); the ADR-10 default gate is then gemini too. The author runs `agy --sandbox` with session-only settings that allow `write_file(<workspace>/*)`, `read_file(*)` and `command(*)` and deny `write_file(<run dir>/*)` (and a context dir outside it), `read_url(*)`, `execute_url(*)` and `mcp(*)`; it resumes by `--conversation`, a fresh writer never does, and it uses the author TMPDIR as a Codex author. Spike with agy 1.5.1: under `--sandbox` a shell write inside the workspace succeeds even with the read-only settings, and the author settings let a shell write leave the workspace. So the post-turn guards stay the check: a gemini author gets those of a Claude author (git HEAD and control files, plus refs and the index for the lifecycle writers; global config including `gemini_settings`, the context digest) plus a run-dir inode check. For a read-only gemini role, the role-keyed ReadOnlyTurnVoided guard permits one automatic re-dispatch after a verified restore. A detected edit to an existing ignored file voids the verdict and holds, leaving the edit on disk for manual inspection. Windows stays refused (GM1). Ships in v3.10.0, after v3.9.0 (owner 2026-11-21), to try the gemini author on small work items in real projects.

---

## ADR-22: Gate once per work item; shared blocking threshold; round rules; scenario matrix

**Date** 2026-11-19–20. **Status** Accepted by Yuan via main-rc and research-rc.

**Context**

Re-gating after FAIL repairs, later code changes and lifecycle writes made the independent
gate act as a second per-round reviewer. The earlier single-pass learning set the boundary
at EXEC convergence. In poker-tools (1b959a22 and 3812c747), runs with both approvals
already recorded reached an EXEC round-limit HOLD after DOCS, with only changelog wording
at issue. Another poker-tools run (S1c) spent 33 minutes in the gate before a HOLD for a
missing host record. In gg-pipeline WI-413, the fresh gate hit an independence-scan HOLD on
an already approved plan. These cases exposed the cost of late checks and repeated review.
[Single-pass convergence learning](LEARNINGS.md#L-review-loop-adversarial-gate-single-pass-convergence) · [v3.8.6 field report](CHANGELOG.md#v386plan-里由-work-item-用词组成的斜杠列表不再被当成路径)

**Options considered**

Keep the gate scoped to each EXEC convergence, or record one independent verdict per work
item and use the persistent reviewer for repair and later changes.

**Decision**

1. Record one gate verdict per work item on delivery and report routes. Keep `gate_ran` set
   through repairs, reject, resume and lifecycle writes. A scope-change successor is a new
   work item.
2. Give the fresh gate the goal, acceptance criteria, candidate diff and test evidence
   without review history. It returns PASS or FAIL, with results and evidence per criterion.
3. Every FAIL item gives the quoted unmet criterion or blocking class, evidence, the smallest
   change, and proof it is fixed. PASS requires all listed criteria met and an empty FAIL
   list. FAIL requires a complete item for every unmet criterion and at least one item.
   Completed unusable replies share one retry before HOLD. Resume after a malformed-verdict
   HOLD starts a new bounded attempt. A timeout or CLI failure follows its own HOLD path.
4. Persist open FAIL items as mandatory checks in every later EXEC review, with closure
   only as fixed. RF-5 keeps an approval from proceeding while an item remains open.
   An effective approval with all items fixed advances to the next stage.
5. Apply one review threshold across the persistent reviewer, shadow, specialists, DOCS and
   SECURITY. CRITICAL, MAJOR and SECURITY findings block in correctness, data-loss, security
   or money. Findings must state how normal use reaches the problem. An omitted or empty reachability statement
   leaves an otherwise blocking row blocking. Legacy rows without category keep their
   severity rule. Advisory-only revisions can pass when required evidence is valid. Under
   Q1, open non-blocking findings go to run `backlog.md`, then to workspace `BACKLOG.md` at
   accept, in the accepted commit when auto-commit is enabled. Under Q2, ADVFIX is an
   explicit option on code-quality-loop only.
6. Count EXEC author rounds that receive review under R1–R6 below. The invocation cap remains
   a separate runaway guard. The research-rc rules supersede the original Q3 allowance of
   one repair review at the EXEC cap.
7. Bind stale-tree checks to the latest EXEC review. Later writes that need EXEC review
   go to the reviewer, with shadow when enabled and applicable. DOCS rolls back out-of-allowlist
   writes, sends eligible blockers to the DOCS writer and backlogs out-of-scope findings.
   Under Q4, ordinary reject after DONE goes through author and EXEC review. Every later
   EXEC review receives the rejection notes.
8. Both `aba` (gate uses the author vendor by default) and `abb` (for the default
   Codex/Claude pair, `gate_vendor: claude`) remain configurable under ADR-10.
9. For delivery plans, require a [scenario matrix](docs/protocol/scenario-matrix.md) with
   scenario, expected behavior and test ID for each blocking-class scenario across seven
   dimensions, or a reason for N/A. Trivial changes may give a reason instead. The
   coordinator converts a PLAN approval with an invalid matrix to REVISE. The PLAN reviewer
   checks coverage, EXEC reviewer and shadow check handling and tests, and the gate audits
   coverage and looks for missing blocking scenarios. A gap requires a row, handling and
   test. Review-only, code-quality-loop and report mode are exempt.
10. Gate FAIL may cite blocking defects outside acceptance criteria. The per-round reviewer
    and fresh shadow own robustness depth. Non-blocking corner cases go to the backlog.

**Round rules** (research-rc, owner approved November 19, with the November 20 flag 1 ruling)

- **R1** Pre-gate EXEC defaults to three author/review rounds.
- **R2** FAIL gets one automatic repair round and at most one more within R3. Open gate
  items at the R2 limit HOLD with a recommendation to split them into a new work item.
  Under flag 1, the reviewer examines the whole delta since the gate. Only open gate
  items and blocking regressions introduced by that delta can block, until a repair
  review passes. The reviewer marks those regressions with `regression:` at the start of
  reachability and confirms shadow candidates on the same tree. Other valid new findings
  go to the backlog. Later lifecycle reviews and post-DONE rejection use the ordinary
  threshold.
- **R3** The automatic hard cap is five EXEC rounds even with a higher
  `--max-exec-rounds`. Operator extensions, counted rejections and opt-in ADVFIX carry their
  own allowances.
- **R4** With only non-blocking findings left, proceed with the backlog when the required
  evidence is valid. If the same non-gate blocker is marked `still_open` in two consecutive
  reviews, HOLD and ask the owner. If two consecutive reviews after an approval each
  introduce new blockers, including qualifying shadow findings, HOLD and recommend a split.
  `resume --add-rounds N` resets both streaks.
- **R5** FINISH, POLISH-Q, DOCS and SECURITY writes, writer replay and rollback, and failed
  or timed-out CLI turns use no EXEC round. If missing sandbox test evidence alone prevents
  approval, HOLD for `attach-verification` without charging a round. An advisory-only review
  whose configured test command fails also HOLDs for the operator without charging a round.
  Before gate dispatch,
  an approval that relied on host verification also HOLDs if the current tree has no
  bound record. Lifecycle stages retain their own budgets.
- **R6** A gate FAIL states the criterion or blocking issue, evidence, required change and
  proof, as in item 3.

**Consequences**

The gate contributes one independent verdict. The reviewer owns convergence on the current
tree. Resuming a compatible v3.8.x run preserves its gate verdict, carries forward valid
saved gate blockers, and recounts EXEC rounds once using R5. The saved pre-gate cap stays
in effect.

**Supersedes in part** ADR-13 addendum (a), for the paired-session repair allowance, and
the per-convergence re-gate rules in V319-HOLD R2/R3 ([v3.1.9](CHANGELOG.md#v319没过-gate-的代码不会再交出去长命令留出作答时间失败原因更好读))
and V3110-GATE ([v3.1.10](CHANGELOG.md#v3110旧版本存下的-gate-打回后修复中的-run-也要再过-gate环境变量变化的-hold-写明怎么恢复两步-reject-不再因重复豁免失效)). Clarifies the gate and lifecycle behavior
referenced by ADR-11. ADR-10 still permits both vendor pairings.

## ADR-23: the run adds EXEC rounds by itself while they make progress; automatic split off by default (owner 2026-12-25)

**Date** 2026-12-25. **Status** Accepted by Yuan.

**Context**

Stops asking for more rounds after three EXEC reviews were 207 of 1,163 stops in the field. The operator granted every
extra round found in the records; one more EXEC round led to approval in 20 of 46 cases, two in 22 of 29. One more PLAN
round led to approval in 4 of 20. `auto_split_rounds`, on by default, mixed more rounds with a delivery that has open
blockers. The owner does not want the second.

**Options considered**

Keep every limit a stop; keep automatic split on; or let the run repair further by itself, at most two rounds, only
while each round closes the earlier problems.

**Decision**

1. At an EXEC limit, before an author turn, the coordinator adds one round when every blocking finding open at the start
   of the last author turn is closed by the review after it. At most two per run (`auto_exec_rounds`, 0-2, default 2,
   frozen with the run; a saved run without it behaves as 0). The stop rules, secrets and a requested ruling still stop.
   An open blocking finding never counts as passed. PLAN gets no automatic round this way.
2. `auto_split_rounds` is off by default for new runs. Switched on, it works as before and delivers with open problems.
3. Every PLAN or EXEC round-limit HOLD writes a proposal file, with no model call.
4. A change the operator makes after a SECURITY stop always gets one more SECURITY review.

This replaces, in ADR-22, the rule that only an operator grant goes past the EXEC round limits (R1-R3), and the
default of `auto_split_rounds` (on for new delivery runs). The older entries stay as written.

## ADR-24: after a gate FAIL the gate's model checks its own items once (owner 2026-12-25)

**Date** 2026-12-25. **Status** Accepted by Yuan.

**Context**

After a gate FAIL the reviewer that had approved the same tree confirmed the repair. The gate's model was asked by hand
after nine such repairs and found items still not fixed in five. The gate also failed deliveries on the format of the
plan, which cannot change after its approval.

**Options considered**

Run the gate again; let the reviewer alone confirm, as before; or let the gate's model look once at the items it failed.

**Decision**

1. The gate still runs once. After a FAIL, when the review of the repair passes, one fresh turn of the gate role checks
   the failed items, and only what the repair itself broke can block besides them. There is no second recheck.
2. `gate_recheck` is on by default for new runs, frozen with the run; a saved run without it behaves as off.
3. The format of the plan is at most an advisory item of the gate.
4. A FAIL with a usable item is used when only a label is missing.
5. With host tests on, the configured test runs before the review of a gate repair; with no round left, the review runs
   first and the result of the same run is routed after it.

This adds to ADR-22 and ADR-23; the older entries stay as written.

## ADR-25: the stages after the gate keep what finds delivery problems (owner 2026-12-26)

**Date** 2026-12-26. **Status** Accepted by Yuan.

**Context**

The stages after the gate spent model turns on documents, style and missing tests, and accept copied every open row into
`BACKLOG.md`. The tool is a single-user local tool: it guards against reasonable mistakes, not against every edge case.

**Options considered**

Add settings that turn each stage off; or remove the stages that rarely change a delivery.

**Decision**

1. Delivery and review-only runs start no `pr-test-analyzer` and no `python-reviewer`. A delivery run's specialists
   report only correctness, data loss, security and money problems. Report runs keep every aspect.
2. There is no docs review. The docs writer keeps its permissions, rollback and guards, and the run goes to SECURITY.
3. DONE needs a passing result of the configured test on the final tree, or a waiver named in the report: the
   coordinator runs the command, or with host tests off the security reviewer does.
4. A run writes a changelog entry only into a configured file that exists. Without any docs path to write, the docs
   writer does not run (127 of the 202 saved runs with a docs writer would have been such a run).
5. Accept writes into `BACKLOG.md` only the findings that need the owner's decision, and the automatic-split
   follow-ups; the report lists the others.
6. No setting is added. A saved run goes on with plain `resume`.

This replaces the docs-review rules of the earlier entries; those entries stay as written.

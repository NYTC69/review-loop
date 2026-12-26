# Changelog

### v3.41.0：没有待决事项时，`accept` 一步完成

- 问题：评审和门审都通过、会话按入口规则自行接受时，仍要两条命令并从 JSON 抄 digest；问的和确认的是同一个会话。
- `accept --run-dir RUN --reason TEXT`（理由非空，不带 `--intent-only`、`--expect`）一步接受 DONE 的 run，输出与原来相同、最后一行 `ACCEPTED`，不打印预览。意图在同一把锁内计算，原有检查（树未变、没有活动或不确定的回合、分支未移动、交付有记录且可中断后续作）全部保留；`--auto-commit false` 可用。
- 仍要两步的只有两种情况：批准的树上有被免除且没有通过结果的测试，或有按协调器规则会阻断的未关闭问题（阻断级别加阻断类别，门审之后发现的也算）。这时什么都不改，每项一行（最多五项），给出查看意图的命令，退出码 2。其他未关闭问题不阻断，仍列在报告里。
- 不带理由的 `accept` 照旧拒绝，拒绝信息另起一行给出一步命令。`--intent-only`、`--expect`、`reject`、`withdraw-findings` 不变；被中断的交付仍按打印的命令完成；一步接受在写下提交记录后被中断时，须用同一理由重跑，换了理由会被拒绝。
- `wait` 和前台命令在 DONE 时给出的命令改为一步的 `accept --reason '<reviewer 和 gate 的结论>'`，可以照抄（旧 → 新：`test_wait_command` 对这条命令的断言）；交付被 HOLD 打断后，续接时沿用原来的理由（以前会丢掉）。
- 文档把一步接受写成常规做法；谁来决定的规则一字不改。
- 不新增设置，状态版本不变。
- 有意改变的测试（旧 → 新）：`test_field25.test_review_only_start_and_accept_name_the_untracked_files_and_the_next_command` 原来用带 `--reason`、不带 `--expect` 的 `accept` 验证拒绝；现在用不带理由的调用验证拒绝（同时给出两步和一步命令），两步接受的断言不变。

### v3.40.0：一条命令等到要做决定时才返回，最多十行

- 问题：驱动 run 的会话大部分调用是在等待和读状态，各仓库自己写等待循环，各有各的错；停下来时只有一行很长的原因；不带 `--config` 的新 `run` 不用操作者 profile，开头也不说谁写、谁审、谁门审。
- 新命令 `paired-session wait --run-dir RUN [--timeout-minutes N]`：直到没有任何东西在这个 run 上工作才返回（run 锁或 detach 锁），然后打印最多十行：状态与起始时间、原因（约 400 字符）、reviewer 和 gate 的最后结论与未关闭 id、要决定什么、一条可直接复制的命令、proposal 或报告路径。退出码：DONE 和已结束 0；停止或读不出 run 2；到时仍在工作 3。只读，不需要 profile。
- report 模式的 run 只给它接受的命令（不建议 `note`、`--add-rounds` 或接替运行）。
- 前台 `run`、`resume`、`reject` 在最后一行之前打印同样的内容；原来的 `NEXT:`、`COMMAND:` 并入其中，文字不变，最后一行不变。
- 不带 `--config` 的新 `run` 依次取 `~/.config/review-loop/paired-session.<仓库名>.json`、`paired-session.json`，取到的那一个文件等同于用 `--config` 给出；原来的“profile 未使用”NOTE 删除。
- `run`、`resume`（含 `--detach`）打印一行 `ROLES:`：各角色的厂商、模型、effort 和所用的操作者文件。
- `--detach` 的回执在 `DETACHED: pid …; log …;` 之后给出 `wait` 和 `stop` 两条命令；原来的“等 pid 退出、读记录、读日志最后一行”删除（旧 → 新：`test_detach`、`test_one_command` 对回执后半句的断言）；仍在运行时再次 `--detach` 的拒绝语和 `--detach` 的帮助也改为 `wait`。
- `scripts/rehearse_saved_runs.py` 比较两个版本的回答时不再把打印的命令里各自的程序路径算作不同。
- 入口说明写明：有操作者 profile 时，只有用户为这次运行点名时才传角色的厂商、模型或 effort，通用说明（CLAUDE.md、AGENTS.md）里的不传。
- 测试进程不读本机的 `~/.config/review-loop`（内部变量 `PAIRED_SESSION_INTERNAL_TEST_OPERATOR_DIR`）。
- 有意改变的测试（旧 → 新）：`test_v319` 原来要求打印“profile 未使用”NOTE 且不加载，现在要求加载该文件且没有 NOTE（改名 `test_direct_cli_uses_the_conventional_operator_profile`）；`test_detach` 两处原来要求调用方输出以 `DETACHED:` 开头，现在先是 `ROLES:` 行、最后一行是回执（并发的两次按最后一行判断）；`test_progress` 的静默输出比较现在忽略各自的 `since` 时间。`review-loop.json` 中 `paired_readme_direct_cli_operator_profile_note` 的句子改为说明新 `run` 自动查找操作者 profile 的那一句。

### v3.39.0：交付报告先回答四件事，交付后发现的问题也记下来

- 问题：`delivery-report.md` 只列编号、快照、阶段和用量，项目主人不读，事后再问做成了什么、还剩什么；交付后才发现的问题没有地方记，说不出是哪一关漏的。
- 两种生命周期的报告开头是 `## 做成了什么`、`## 审查抓到并修好了什么`、`## 还剩什么`、`## 要你做什么`；原有内容整体移到 `## 详情` 之下。四节由保存的 run 直接生成，不增加模型调用。
- EXEC 作者的回答以 `For the owner` 部分开头（提示词新增两句）：一段话，加最多八行“发现过、现已修好的问题”清单。段落缺失时用工作项标题；不阻断、不产生 finding。
- `## 审查抓到并修好了什么` 打印作者的清单，下面一行是台账里的数量（拦下并修好的、其余较小的和方案审查的）；修过问题但没有清单时只有数量并指向详情，没有修过问题时只有一句话。`## 还剩什么`、`## 要你做什么` 里的未解决问题保留评审原文（英文），会话转达时译成用户的语言。
- `accept` 在最后一行 `ACCEPTED` 之前打印这四节；再次 `accept` 同样打印。以前版本写好的报告不重写。
- 新命令 `paired-session missed --run-dir RUN --text TEXT --stage plan|exec|gate|security|late|none`：在已接受的 run 上记一行（`missed.jsonl`、关键日志、报告的 `## 交付后发现的问题`），`metrics.json` 增加 `missed` 计数；不改 `state.json` 和 `drivers.jsonl`。
- 有意改变的测试（旧 → 新）：`test_l120` 的 `accept_and_check` 原来要求报告以 `# 交付报告…` 开头、输出最后两行是 `REPORT:` 和 `ACCEPTED`；现在要求报告以 `## 做成了什么` 开头且原标题在 `## 详情` 下，输出以 `REPORT:` 行、四节、`ACCEPTED` 结尾。

### v3.38.0：`run` 之后，后续命令只需要运行目录

- 已保存的运行上，所有命令（`run`、`resume`、`note`、`accept`、`reject`、`withdraw-findings`、`attach-verification`、`queue-gate`、`status`、`stop`、`abort`）只需要动作、`--run-dir` 和该动作自己的参数；工作区、工作项和其他选项取自保存的运行。给出的路径与记录不一致时拒绝，重排计划前的原路径仍然有效。
- 已保存的运行上，profile（操作者的或工作区的）什么都不改变、也不拒绝；命令行选项行为不变。`--config` 里的角色或上限与运行不同时打印一条 NOTE。
- 唯一不保存的设置 `host_test_max_load` 取自 `--config`，否则取自启动时记录的 profile 路径（旧版本保存的运行没有记录，也就没有上限）；记录的文件缺失或读不了时打印一条 NOTE。
- `--stop-after-plan` 现在随运行保存。
- 协调器打印的命令都改为短形式并可照原样执行；`NEXT:` 行后多一行 `COMMAND:`；后续项（follow-up）的新运行命令由保存的设置生成，保持完整；它和接替运行的 `Start:` 命令都带上用 `--wi` 给的编号和保存的 `--gemini-bin`。
- 不新增设置，状态版本不变。
- 修改的测试（旧 → 新）：
    - `test_detach`：裸 `run` 报缺少 `--workspace`、`--workitem` → 从保存的运行取得并成功；detach 回执里的 `status --brief` / `stop` → 带 `--run-dir` 的完整命令。
    - `test_waivegap`、`test_tewithdraw`（waiver 输出）：`NEXT:` 后紧接 HOLD 行 → 中间多一行 `COMMAND:`。
    - `test_v319`：已保存运行的 `resume` 提示未使用的操作者 profile → 不再提示。
    - `test_cli_update`：`resume` 提示 profile 的测试命令未被使用 → 不再提示。
    - `test_operator_roles`：后加的 profile 白名单使 `note` 被拒 → 被忽略。
    - `test_pr1_fixes`：已保存运行因工作区 profile 的 `gate_vendor` 被拒 → 沿用保存值。
    - `test_wi_switch`：工作区 profile 的旧 vendor 打印 NOTE、从未用过的 vendor 被拒 → 一律忽略；profile vendor 配合 `--reviewer-model` 的拒绝信息改为“模型不属于保存的 vendor”。
    - `test_wi_note`、`test_v319`、`test_wi_postgate`、`test_worktree_lifecycle`、`test_replan`（打印的提示）：只写动作的片段（`reject --intent-only …`、`note --text …`、`reject --text`、`accept --expect …`、`note --replan`）→ 带 `--run-dir` 的完整命令。
    - `test_wi_resume`：带 `--config` 的 `resume` 没有任何 NOTE → 有一条“运行保留自己的角色和上限” NOTE。
    - `test_field23_repo_text_scan`：模拟旧版本保存的运行时去掉 `stop_after_plan`，因为旧版本不保存它；断言不变。

### v3.37.0：做完的 run 记下模型会话、驱动会话和每个模型请求

- 问题：新开的 Claude 轮次不留会话记录，它们的会话 id 和缓存写入的 5 分钟 / 1 小时拆分无处可查；谁驱动了 run 没有记录；中止后重开的工作项换了 `item_uuid`，费用无法累加。
- 关键日志的 `metrics.json` 新增 `sessions`（模型会话，按角色和阶段计轮数）、`drivers`（驱动 run 的会话）、`work_item`（`uuid`、`id`、`branch`、`title`）。
- 新增 `usage-requests.jsonl`：Claude 每个模型请求一行，Codex 和 Gemini 每轮一行。厂商没有报告的值为 null，不写 0。
- `run` 新增可选参数 `--wi <ID>`；不给时取标题里的第一个 `WI-` 编号。
- 改变 run 的命令把 `CLAUDE_CODE_SESSION_ID` 记到 run 目录的 `drivers.jsonl`；`status`、预览、被拒绝或什么都没改变的命令不记。
- `abort` 把停在半路的那一轮已记下的用量计入 `usage.json`，和逐请求的文件一致；这一轮的输出残缺或读不了时，保留已记下的用量。
- 只做记录：写入失败只报警告，不改变 run 的状态。state 版本不变；旧版本保存的 run 也能得到两个文件，缺的值为 null。
- 有意改变的测试（旧 → 新）：`test_keylog` 的 `test_accept` 原来只允许关键日志里有 `progress.jsonl` 这一个 `.jsonl`，现在还允许 `usage-requests.jsonl`。

### v3.36.0：门审之后只保留能查出交付问题的步骤

- 交付和 `--review-only` 运行的 POLISH-Q 不再启动 `pr-test-analyzer` 和 `python-reviewer`；report 运行保留全部 aspect 和 agent，`agents/*.md` 未改。
- 交付运行的专项评审只报告正确性、数据丢失、安全、资金问题（不论严重级别）；风格、命名、注释、缺测试、重构建议不再报告。路由规则不变。
- 取消文档评审：docs writer 之后直接进入 SECURITY；写权限、回滚和 HEAD/分支/索引保护不变，只改文档的修复短路径同样如此。DOCS 阶段上限由 7（按驳回最多 10）降为 4（最多 6）。
- 到达 DONE 的树必须有配置测试的通过结果（通过、只失败在声明的已知失败上，或报告中写明的操作者豁免）：开启主机测试时由协调器在安全评审前运行，失败交给作者；`--host-tests off` 时由安全评审员运行；都没有则停在 `SECURITY: no passing result of the configured test on the final tree`，处理方式与 EXEC 缺测试结果相同。
- changelog 条目只写入已存在的配置文件；不存在时不创建，打印一条 NOTE。没有任何可写的文档时不启动 docs writer（跑过它的 202 个真实 run 里，127 个会是这种情况）。
- accept 只把需要你决定的发现写入 `BACKLOG.md` 的 `## P1`（自动拆分的后续项照旧写入）；其余保留在 run 的 `backlog.md`，交付报告按来源逐条列出，且不为它们创建或改动 `BACKLOG.md`。
- 旧版本保存的运行直接 `resume`：待执行的文档评审和两个已取消的专项评审跳过，其未关闭发现留在报告里、不再阻断。
- 不新增设置。
- 删除的测试（原因：只覆盖已取消的步骤）：
    - `test_worktree_lifecycle`：`test_a_docs_review_without_the_retest_holds_and_resume_reviews_again`、`test_a_docs_finding_goes_to_the_docs_writer_not_the_exec_author`、`test_docs_review_verdicts_follow_the_ledger_blocking_rule`（辅助 `docs_review_with`）、`test_the_docs_budget_caps_writer_and_review_dispatches`、`test_a_docs_review_revise_goes_to_the_docs_writer_then_only_the_docs_review_and_security`、`test_an_unresolved_docs_row_goes_back_to_the_docs_writer_without_an_exec_round`、`test_a_docs_revise_at_the_exec_round_limit_needs_no_extension`、`test_the_docs_reviewer_disposes_its_open_rows`（辅助 `docs_review_owned`）。
    - `test_wi_postgate`：`test_docs_spends_its_budget_and_moves_on_with_the_leftover_rows`、`test_a_docs_writer_runs_only_with_room_for_its_review`、`test_docs_security_finding_reaches_its_owning_reviewer`、`test_spent_review_only_and_skipped_writer_routes`、`test_a_budget_spent_after_a_writer_keeps_the_rollback_and_carried_records`。
    - `test_wi_docsfix`：`test_docs_budget_hold_names_the_route_and_one_recheck_runs_per_operator_tree`、`test_no_docs_writer_takes_the_last_docs_slot_and_with_room_its_review_runs`、`test_a_revise_of_the_last_docs_review_moves_on_to_security_without_another_docs_writer`、`test_review_past_the_docs_stage_cap_still_requires_an_invocation`（辅助 `review_block_env`、`docs_turns`）。
    - `test_gate_once`：`test_a_docs_finding_on_a_path_the_docs_writer_cannot_edit_goes_to_the_run_backlog`、`test_a_docs_only_review_revise_goes_to_the_docs_writer`、`test_a_docs_review_revise_goes_back_to_the_docs_writer`。
    - `test_dispid`：`test_docs_unknown_id_without_test_proof`。`test_rounds_threshold`：`test_field_case_a_changelog_wording_finding_never_blocks_and_a_false_behavior_doc_does`。
    - `test_operator_verification`：`test_a_docs_finding_fixed_by_the_docs_writer_keeps_the_record_for_the_next_docs_review`。
    - `test_v319rule`：`test_command_tool_timeout_is_named_like_the_exec_approval_hold`、`test_unfinished_and_failed_runs_keep_their_reasons`（辅助 `docs_hold`）。
    - `test_v302w`：`test_docs_reviewer_prompt_makes_false_or_unsupported_statements_at_least_major`。`test_v304`：`test_reviewer_scopes_major_rule_and_keeps_nonexistent_results_blocking`。`test_winfield`：`test_a_docs_reviewer_hold`。
- 改动的已有测试（逐个列出，旧 → 新；改名的写 `旧名` ⇒ `新名`）：
    - `test_worktree_lifecycle`
        - `test_a_no_op_worktree_run_goes_through_every_stage_and_reaches_done_only_after_security`：仓库没有 changelog、四个专项评审、检查 Python agent 正文 → 预置 `CHANGELOG.md`、两个专项评审、检查 code-reviewer 正文。
        - `test_lifecycle_writers_see_current_operator_evidence`：docs writer 提示按 `docs_prompt` 加评审反馈拼出 → 按 `_docs_writer_task` 拼出。
        - `test_a_specialist_blocker_goes_to_the_fix_leg_and_only_its_owner_can_close_it`：阻断之后还有两个专项 → 还有一个。
        - `test_a_specialist_without_tool_calls_is_retried_once_then_holds`：重试计数看 python-reviewer → code-reviewer。
        - `test_a_specialist_hold_or_unknown_severity_never_passes`：未知级别由 pr-test-analyzer 给出 → 由 code-reviewer 给出。
        - `test_a_polish_q_replay_after_a_mid_stage_hold_reuses_completed_specialists`：HOLD 时已完成 code-reviewer 和 python-reviewer → 只有 code-reviewer。
        - `test_mid_polish_downgrade`：同上，已完成集合只有 code-reviewer。
        - `test_an_allowlisted_docs_write_gets_a_fresh_docs_review_with_an_observed_test_and_advances` ⇒ `test_an_allowlisted_docs_write_is_owned_by_docs_and_goes_on_to_security`：文档评审 APPROVE 并自己跑测试 → 写入归 DOCS，下一步直接是安全评审。
        - `test_a_docs_only_reject_keeps_the_operator_record_for_the_docs_review` ⇒ `test_a_docs_only_reject_keeps_the_operator_record_for_security`：带过去的记录由文档评审使用 → 由安全评审使用（主机测试关闭）。
        - `test_fresh_stage_reviewers_see_operator_rulings`：专项、DOCS、SECURITY → 专项、SECURITY。
        - `test_withdrawing_a_shared_specialist_row_leaves_no_open_attached_claim`：两个所有者 python-reviewer、code-reviewer → code-reviewer、silent-failure-hunter。
        - `test_a_later_polish_q_pass_reviews_only_the_paths_changed_since_the_last_pass`：四个专项 → 两个。
        - `test_a_delta_pass_held_mid_stage_resumes_with_the_same_scope`：调用序列含 python-reviewer、pr-test-analyzer → 只含两个保留的专项。
        - `test_the_docs_writer_is_not_dispatched_again_when_only_docs_or_nothing_changed`：只改文档时做一次文档评审 → 不派发任何模型，直接到 SECURITY。
        - `test_docs_own_entry_is_kept_when_a_code_write_beside_it_is_rolled_back`：另断言文档评审 APPROVE → 不再有该断言。
        - `test_a_reject_at_the_limit_still_reopens_exec_and_budgets_grow_with_rejects`：DOCS 上限 21 → 12。
        - `test_specialist_reservations_are_reconciled_and_the_budget_is_preflighted`：POLISH-Q 至少需要 3 次调用 → 2 次。
    - `test_gate_once`
        - `test_a_docs_write_outside_the_allowlist_is_rolled_back_and_exec_is_not_reopened`：回滚后依次是文档评审、SECURITY → 只有 SECURITY。
    - `test_wi_postgate`
        - `test_owner_decision_lines_are_risk_first`：清单含 DOCS 预算行和“touch-up 未评审”行 → 只有发现行。
        - `test_a_saved_docs_budget_hold_resumes_to_security`：靠文档评审打回、上限 2 造出 HOLD → 上限 0.5 直接造出。
        - `test_accept_writes_only_open_rows_under_their_priority_sections`：无编号观察项写入 `## P2` → 不写入、只进报告；`## P2` 下改为自动拆分后续项。
        - `test_accept_writes_a_row_whose_earlier_duplicate_was_fixed`：普通行写入 → 需决定的 P1 行写入。
        - `test_a_blocking_security_finding_gets_the_narrow_author_loop`：清单和报告列出 touch-up → 不列出。
    - `test_wi_docsfix`
        - `test_operator_docs_edit_at_a_pending_docs_writer_stays_in_docs_and_is_reviewed` ⇒ `test_operator_docs_edit_at_a_pending_docs_writer_stays_in_docs`：writer、文档评审、SECURITY → writer、SECURITY。
        - `test_field_state_resume_routes_to_the_exec_reviewer_and_reverts_no_operator_edit`：上限用尽后补一次文档评审（先有评审打回，上限 3）→ 没有评审（上限 1）。
        - `test_a_run_held_with_an_unreviewed_writer_output_on_the_last_slot_resumes` ⇒ `test_a_run_held_after_a_recorded_writer_resumes_without_another_writer_on_a_spent_cap`：恢复后先做文档评审 → 直接 SECURITY。
        - `test_an_errored_docs_writer_outside_write_is_rolled_back_before_the_redispatch`：重派 writer 后有文档评审 → 没有。
    - `test_host_tests`
        - `test_docs_host_pass_and_failure`：通过结果记在 DOCS 收据、失败路由为 DOCS/`EXEC` → 记为协调器记录、路由为 SECURITY/`TEST-FAILED`。
        - `test_docs_tree_change_while_waiting_goes_to_the_reviewer` ⇒ `test_a_tree_change_while_the_final_test_waits_goes_to_the_reviewer`：DOCS 路由 `EXEC, SECURITY` → SECURITY 路由 `SECURITY-FIX, DONE`。
        - `test_docs_failure_route_from_every_caller`：模拟文档评审返回失败 → 由 SECURITY 轮次处理失败记录，路由 `TEST-FAILED`。
    - `test_operator_verification`
        - `test_a_docs_only_write_carries_the_record_and_settles_the_docs_test_check` ⇒ `test_a_docs_only_write_carries_the_record_and_settles_the_final_test_check`：DOCS 收据引用记录 → 安全评审轮次引用记录。
        - `test_accept_reports_docs_carry_over`：检查文档评审提示和收据 → 检查安全评审提示和轮次。
        - `test_accept_reports_author_docs_only_carry_over`：默认主机测试 → 关闭主机测试，只用操作者记录。
    - `test_dispid`（阶段常量从 POLISH-Q、DOCS、SECURITY → POLISH-Q、SECURITY；下列测试的其余断言不变）
        - `test_stage_unknown_ids_without_owned_findings`：丢弃记录含 docs-reviewer 和 security-reviewer → 只有 security-reviewer。
        - `test_owned_and_unknown_dispositions`、`test_duplicate_dispositions_still_fail`、`test_unknown_id_does_not_satisfy_owned_disposition`、`test_unknown_still_open_cannot_support_revise`、`test_invalid_mixed_answer_preserves_ledger`、`test_known_unrequested_id_still_fails`、`test_closed_ids_keep_existing_validation`、`test_clean_stage_answers_unchanged`：各遍历三个阶段 → 两个阶段。
    - `test_reach`（角色常量去掉 DOCS 评审）
        - `test_every_reviewer_role_accepts_nonblocking_empty_reachability`、`test_retry_prompt_names_row_and_field_for_every_reviewer_role`、`test_role_prompts_state_the_same_rule`：六个角色 → 五个。
    - `test_ratelimit`
        - `test_worktree_lifecycle_stages`：限流点含 docs reviewer → 不含。
    - `test_gemini_vendor`
        - `test_lifecycle_on_runs_the_stage_reviews_on_gemini`：阶段评审含 DOCS → 只有 POLISH-Q、SECURITY。
    - `test_known_failures`
        - `test_docs_stage_inherited` ⇒ `test_security_stage_inherited`：文档评审接受只含已知失败的运行，去掉声明后 HOLD → 安全评审的运行成为通过结果，去掉声明后没有通过结果。
    - `test_v324_test`
        - `test_docs_review_with_failed_own_run_passes_with_current_record` ⇒ `test_security_review_with_failed_own_run_passes_with_current_record`：自己运行失败时文档评审 HOLD、附记录后 APPROVE → 先没有通过结果，附记录后有。
    - `test_v319rule`
        - `test_shared_cause_matches_both_holds`（类 `DocsReviewCauseTests`）⇒ `test_only_the_configured_command_names_a_cause`（类 `TestShortfallCauseTests`）：原因解析断言移到新类，两处 HOLD 的名称不再适用。
    - `test_v325_note`
        - `test_a_note_at_a_docs_review_hold_waits_for_a_newly_dispatched_author_turn` ⇒ `test_a_note_after_a_recorded_docs_writer_waits_for_a_newly_dispatched_author_turn`：在文档评审 HOLD 处排队 → 在 writer 已记录、收据未写处排队。
    - `test_wi_note`
        - `test_delivered_note_masks_finding_ids_in_fresh_prompts`：受众含 DOCS 评审 → 不含。
        - `test_done_note_status_after_reused_docs_writer`：准备步骤靠文档评审 HOLD → 在 DOCS 收据前停下。
    - `test_waivegap`
        - `test_docs_stop_after_docs_write`：停在文档评审缺测试结果，恢复后重做评审 → 停在最终树缺结果，豁免后不再派发模型。
        - `test_docs_write_after_an_exec_waiver_is_waived_again`：同样的停止原因由 DOCS → SECURITY，恢复后不再派发模型。
    - `test_tewithdraw`
        - `test_stage_write_ends_the_waiver`：写入后停在文档评审 → 停在 SECURITY 缺最终结果。
    - `test_v317b3`
        - `test_without_a_ruling_finish_and_writer_prompts_are_unchanged`：docs writer 提示要求写 changelog → 仓库没有 changelog，提示要求不创建。
    - `test_v317fc`
        - `test_docs_allowed_write_then_hold_continues_from_original_base`：另断言文档评审 APPROVE → 不再有该断言。
        - `test_docs_external_docs_change_after_hold_is_docs_reviewed` ⇒ `test_docs_external_docs_change_after_hold_stays_in_docs`：同上，只断言仍在 DOCS 并进入 SECURITY。
    - `test_rounds_threshold`（accept 只发布需决定项和自动拆分后续项；前五项用新辅助 `add_followup` 放入一个后续项）
        - `test_accept_appends_the_rows_to_backlog_md_created_if_missing`：写入两条普通行 → 只写后续项，普通行在报告和 `backlog.md`。
        - `test_accept_with_auto_commit_puts_the_rows_in_the_accepted_commit`：提交里是普通行 → 是后续项。
        - `test_r2f3_a_failed_commit_leaves_no_backlog_drift_and_the_next_accept_commits_the_rows`：同上。
        - `test_r3f11_accept_and_journal_replay_keep_the_tracked_backlog_spelling`：同上。
        - `test_r2f4_a_symlinked_or_ignored_backlog_is_never_written`：NOTE 说非阻断发现未写入 → 说需决定项和后续项未写入。
        - `test_r3f12_a_valid_shadow_finding_outside_the_gate_repair_stays_open_in_both_backlogs` ⇒ `test_r3f12_a_valid_shadow_finding_outside_the_gate_repair_stays_open_in_the_run_backlog_and_the_report`：写入 `BACKLOG.md` → 不创建，出现在报告。
    - `test_wi_converge`
        - `test_context_precedence_and_all_reviewer_prompts`：评审阶段含 DOCS → 不含。
        - `test_stage_advisories_and_supported_security_forwarding`：含文档评审的理论性发现 → 不含。
        - `test_advisories_keep_labels_and_persist_in_backlog`：accept 写入 `BACKLOG.md` → 不创建，出现在报告。
    - `test_review_only_entry`
        - `test_a_base_below_head_reviews_the_committed_part_too`：python-reviewer 在 `specialists` → 在 `report_specialists`。
        - `test_a_blocked_review_only_change_is_fixed_and_the_fix_delivered`：提交含 `BACKLOG.md` → 只含改动，普通行在报告。
        - `test_docs_the_change_already_edits_are_pre_owned_not_a_hold`：另断言文档评审 APPROVE → 不再有该断言。
    - `test_replan`
        - `test_dirty_moved_base_keeps_unlisted_work_and_index_through_accept`：普通 backlog 行被写入 → 该行标为 P1 才写入。
    - `test_polish_budget_recovery`
        - `test_run_wide_allowance_cannot_fund_all_owner_rechecks`、`test_interrupted_recheck_reuses_saved_owner_progress`：第二个所有者 python-reviewer → silent-failure-hunter。
    - `test_wi_e3`
        - `test_lifecycle_on_rejection_reaches_the_writers_and_fresh_stage_reviewers`：新评审阶段须含 DOCS、SECURITY → 须含 SECURITY。
    - `test_wi_round_split`
        - `test_lifecycle_reviews_receive_transferred_scope`：评审阶段含 DOCS → 不含。
    - `test_wi_switch`
        - `test_reviewer_switch_to_gemini_binds_agy`：切换后须有 EXEC、DOCS、SECURITY 评审 → EXEC、SECURITY。
    - 没有可写的文档就没有 docs writer：`test_worktree_lifecycle` 和 `test_ignored_config` 的公共准备步骤现在提交一个 `CHANGELOG.md`；`test_wi_docsfix` 的 `test_discarded_writer_rollback_includes_protected_paths_and_allowlisted_links` 改用 `NOTES.md` 作链接。
- 新测试：`paired_session/test_late_stages.py`、`test_wi_postgate.test_without_the_changelog_the_loop_has_no_docs_touch_up`。

### v3.35.0：一条只读命令列出所有仓库里没做完的 run；主机测试少排队

- 问题：“什么在等我”只能逐个会话去问；状态分散在 `state.json`、锁、进程列表和建议文件里，做完的 run 曾被报成还在跑，停住的 run 没人发现。
- 新增 `python3 scripts/list_runs.py [--json] [--days N] [PATH ...]`，分三组：停住或等验收、已验收但不在 `main`、在跑。不写任何文件，不启动模型，不改任何 run。
- `ABORTED`、`REPORTED`、`CLOSED` 或工作区已不存在的算做完；`ACCEPTED` 只在工作区有未提交改动或 HEAD 不在 `main` 上时列出（没有 `main` 的仓库不列）。
- 保存为 `ACTIVE` 但没有协调器持有其锁的 run 显示为停住，原因是 `the coordinator ended without a result`。
- `--json` 每行一个对象，供 compass 使用；`--days N` 略去 N 天没有活动的 run 并说明数量（默认 14，`--json` 时只有显式给出才略去）。
- 主机测试（`host_tests`）：同一用户在一台机器上可以同时跑两个，原来是一个。3.30.0 上线后约七小时里，40 次主机测试有 22 次在排队，共等 222 分钟，最长 26 分钟，而测试本身的中位数是 6 分钟。旧版本只认第一把锁，新旧混用时同时跑的也不超过两个。
- 新的维护脚本 `scripts/rehearse_saved_runs.py`：发版前在真实 run 的副本上试跑候选版本的 `status`（与上一版逐字比较）或 `abort`，不碰原来的 run。第一版 `abort` 通过了全部测试，却结束不了 502 个真实未完成 run 中的 494 个。
- 有意改变的测试（旧 → 新）：`test_host_tests` 的辅助函数 `held_lock` 原来占住唯一的锁，现在占住两把；断言不变。

### v3.34.0：门审 FAIL 后，门审模型复查它打回的条目一次

- 问题：门审 FAIL 之后只由原评审确认修复；事后手工让门审模型复查 9 次，有 5 次发现条目仍未修好。
- 修复评审通过后、进入任何后续阶段之前，协调器让门审角色复查一次（同一厂商、模型、effort、沙箱和证据规则，计一次调用）。它只看 FAIL 条目、门审所判树之后的改动、整体改动、工作项和计划，不看评审或作者的结论。
    - 全部成立且没弄坏别的：照常继续。否则不成立的条目按原编号重新打开，弄坏的验收标准或阻断类别成为同类条目，交给作者；轮次、自动追加轮次和带建议文件的停止规则不变；没有第二次复查。
    - 条目之外的内容不阻断，只留在交付报告里。门审 PASS、report 模式、只有主机测试失败、操作者 reject 之后都不复查。
- 新设置：`--gate-recheck on|off`、profile 键 `gate_recheck`，默认 `on`，随 run 冻结；旧版本保存的 run 视为 `off`。
- `status`、进度日志和交付报告逐条写明门审条目在第几轮修复、复查确认、重新打开还是未运行；条目全部修复后不再以“gate：FAIL”结束。
- 门审不再因为计划格式打回：缺场景矩阵小节或 `Trivial:` 写得不对最多是提示项；阻断类场景没有处理或没有测试仍是 FAIL。
- 门审 FAIL 有可用条目、只缺标签时直接使用：没有对应条目的未达标准自动补成条目；`context_reachability` 为空或未知按 `supported`。
- 门审修复的评审之前，若开启主机测试且当前树没有结果，协调器先运行配置的测试，失败直接交给作者；没有剩余轮次时先评审，再按同一次运行结果处理。这一条不受 `gate_recheck` 影响。
- 有意改变的测试（旧 → 新）：以下测试的断言不变，只在准备步骤里加 `--gate-recheck off`。
    - `test_gate_once`：`GateOnceTests` 全部、`WriterReplayGateOnceTests`。
    - `test_block_class`（`test_the_single_gate_block_counts_once_and_the_repaired_approval_ends_review`）。
    - `test_gemini_author`（`test_gemini_author_repairs_the_default_gemini_gates_failure`）。
    - `test_l100`（`test_a_w_gate_hold_goes_to_the_fix_author_and_the_gate_does_not_run_again`；辅助函数 `w_hold_then_continue` 多一个 `extra` 参数）。
    - `test_real_coordinator`（`test_lifecycle_gate_blocker_is_repaired_and_reviewed_without_a_second_gate`、`test_post_gate_review_ignores_already_fixed_disposition`）。
    - `test_rounds_threshold`（`test_r2_a_gate_fail_gets_two_fix_rounds_…`、`test_r2_a_post_gate_finding_blocks_only_as_a_regression_of_the_fix`、`test_r2f2_…`、`test_r3f12_…`、`test_r4f14_…`）。
    - `test_scenario_matrix`（`test_matrix_rows_reach_every_exec_review_shadow_and_gate`、`test_gate_exempts_a_legacy_plan_…`）。
    - `test_v319`（`test_a_saved_gate_verdict_must_be_settled_by_plain_resume_first`；辅助函数 `malformed_gate_hold` 多接收参数）。
    - `test_v319hold`（`test_a_tree_the_gate_rejected_is_reviewed_not_gated_again_after_its_repair`）。
    - `test_wi_converge`（`test_gate_repair_late_supported_security_blocks_directly`、`test_gate_advisory_and_mandatory_items`、`test_saved_legacy_pending_shadow_and_gate_fail_resume`）。
    - `test_wi_note`（`test_note_is_delivered_once_then_carried_as_a_later_exec_author_decision`、`test_later_delivered_note_takes_precedence_on_conflict`）。

### v3.33.0：找评审用词的检查不再停止运行，也不再花掉一轮

- 问题：shadow 和 gate 本来就用全新会话、提示由程序拼装，协调器却还在工作项、note、计划、操作者理由和每一条新增代码行里找评审用词。实际运行里 69 条阻断发现只有 1 条是真的，约 20 次停止、37 次命令被拒，4 个完成的工作项没经过 gate 就交付。
- 删除该查找：工作项开始时、`--review-only` 创建、note、scope change、replan、`withdraw-findings` 和 `accept` 的理由、计划通过时、改动的新增行、附加的主机日志、shadow 和 gate 启动前，都不再按用词拒绝、停止、加发现或要求改写。
- 保留独立性的三件事：shadow 和 gate 总是全新会话；程序不把发现、结论或评审文字放进它们的提示；本次 run 账本里的发现编号，在给它们的提示（含操作者决定）以及它们读的工作项和计划里打码。打码副本在 `context/fresh/`，原文件、代码、补丁和测试日志不改，一条 NOTE 写明打了几处。程序自己写进提示的配置命令和路径保持原样；计划、工作项和操作者决定里引用它们时照样打码。紧挨中文或日文的编号算整词。
- 操作者决定和 note 按原文送给全新角色；开头单独一句只报告结论的话仍可省略。不再要求任何人重写。
- 删除计划改写专用回合和 EXEC 之后的改措辞回合。3.32.0 及更早版本保存的、正在等待改写、改措辞或被该查找停住的 run，直接 `resume` 继续；树没有变化时沿用已保存的评审结论，不为此多调用一次评审。
- `--fresh-for` 和工作项行 `history-scan-subject:` 仍接受，不起作用，各打印一条 NOTE。
- 角色提示只留一句：代码、注释和测试描述行为而不是评审过程；评审可把讲述评审经过的注释记为普通非阻断发现。
- 保留：新增行的秘密扫描、note 里 `reviewer-commands` 块的拒绝、gate 提示文件。
- 有意改变或删除的测试（旧 → 新 / 删除原因）：
    - `test_field23_repo_text_scan`：查找的用例删除；新增“用词不停止、编号打码、旧状态恢复、废弃输入”用例；原“长路径在 delta.stat 里不缩短”的断言保留在新的长路径用例里；note 等待用例改从保存的提示读内容。
    - `test_field11_plan_ledger_ids`、`test_field11b_plan_rewrite`、`test_history_scan_subject`、`test_field27`、`test_field29`、`test_field30`、`test_field31`、`test_field33`、`test_field34`、`test_v303a`、`test_v323_loc`、`test_v326_data`、`test_v326_scope`（其中 scope change 成功后打印启动命令、旧 run 为 `scope-change` 中止的断言移到 `test_field23_repo_text_scan`）、`test_v328_mask`、`test_v385_path`：删除（只测已删的查找、改写和改措辞回合）。
    - `test_field26`（`ReviewOnlyCreationTextTests`）、`test_v304`（`FreshInputTests`）、`test_v312`（`FirstComponentModelIdTests`）、`test_v317fa`（`HistoryFilenameTests`）、`test_l105`（3 条）、`test_gemini_vendor`（1 条）、`test_scenario_matrix`（2 条，其中“shadow 提示分段拼起来等于完整提示”的断言移到 `test_shadow_prompt_parts_join_to_the_shadow_prompt`）、`test_v317ff`（2 条）、`test_v317g1`（1 条）、`test_v317_plan`（改写回合 3 条）、`test_v322_field`（2 条）：删除（函数已删）。
    - `test_wi_e3`：账本外的编号原样保留；旧的拒绝（None）→ 原文返回；要求重述的用例删除。`test_wi_note`：只有 shadow 和 gate 打码；要求重述的用例删除。
    - `test_review_only_entry`：工作项和路径拒绝、继承归档的用例删除；`_review_start_root` → 保存的基线。`test_keylog`：`history_mirror` 断言 → `mirror`。
    - `test_operator_verification`：日志用词拒绝删除。`test_host_tests`：“扫描拒绝后省略日志尾部”一半删除。`test_v317b`：理由用词拒绝删除。
    - `test_real_coordinator`：扫描用例删除；台账通道和启动输入记录两条只留非扫描断言；scope change 与 note 用例去掉拒绝和提示断言；`test_fresh_roles_reject_ledger_ids_in_referenced_plan_before_launch` 去掉启动前拒绝的断言，只留作者提示一条（改名 `test_author_prompt_asks_for_the_current_plan_only`）。
    - `test_wi_fastplan`、`test_wi_round_split`：各删一个用词案例（fast PLAN 因用词回退；缩减计划因编号停止），其它案例不变。
    - `test_v312s`：原来借用查找模块的仓库夹具 → 自带夹具（断言不变）。`test_run_root_in_repo`：`_review_start_*` → 保存的基线；缺基线时的 HOLD 断言删除（该 HOLD 只服务于已删的查找）。`test_claude_temp`：计划扫描掩码用例删除。
    - `test_v317b3`、`test_v317ct`、`test_v317p`、`test_v317sp`、`test_v317fa`、`test_v318cap`、`test_v319rule`、`test_v325_note`、`test_v3a3`、`test_v317g1`、`test_v317ff`：只去掉或替换途中碰到已删函数和常量的行，其它断言保留。

### v3.32.0：只看到别的进程改动的检查，改为提示

- 问题：几项检查比较回合前后的机器状态，把所有差异都算到角色头上。776 次实际运行里停了 49 次，没有一次是角色真的越界；改动来自别的会话、操作者或项目自己的测试。
- 全局配置（Codex、Claude 配置、Claude settings、插件注册表、agy settings）在回合中变化：回合有效，一条 NOTE 写明文件，receipt 保留前后哈希，下一回合从新内容开始；恢复不确定回合时同样。归因代码删除。`--acknowledge-codex-trust` 仍接受，只打印 NOTE。旧版本保存的相关 HOLD 改为提示 `resume --retry-uncertain`。
    - 保留：每次派发 Codex 前读取当前 `config.toml` 的能力检查（拒绝 `mcp_servers`、`notify`、profile、permissions），它仍会拒绝派发。
- 运行中新出现的凭据类环境变量名：和其它变量一样对角色隐藏，保存的派发清单更新，一条 NOTE 列出增减的名字，不停止。原生 Windows 没有能屏蔽变量的沙箱，该变量不传给角色。
- 角色临时目录里的硬链接、读不了的条目、改过的权限不再让回合失败；目录照旧清空，不跟随链接。
- PLAN 作者回合改了工作区：计划有效，一条 NOTE 列出文件，不回退；这些文件进入交付时，交付报告再写一次。
- run 目录：只按内容比较协调器自己的文件和评审上下文；别人写入的其它文件不再导致停止。
- SECURITY：缺少的 `.gitignore` 模式只是报告里的一行；敏感文件、交付里的命中、扫描本身跑不了时照旧停止。
- `--max-invocations` 默认 45（已保存的 run 保持原上限）。
- PLAN 评审和 PLAN shadow 的提示不再要求运行配置的测试，改为说明测试在 EXEC 运行；两者也不带主机测试段落，PLAN shadow 改为检查计划里的场景矩阵，而不是查实现和通过证据。
- 入口规则：评审通过且 gate 通过后，驱动会话自己 accept 并报告，handsfree 下也一样；例外仍是生产环境、生产数据库数据、用户资产、支付，以及明确要求人工签收。因此 `auto_commit` 为 true 的 run 在 accept 时做本地提交，不再另行等待提交授权。会话可以不询问就提高调用上限、创建专用 worktree，并报告。
- 删除死代码：`evidence_guard.py`、`author_write_guard.py`、不可达的忽略文件报错分支。仍在用的一处（配置命令指向 run 的 evidence 或 rounds 目录时开始即拒绝）换成几行文字匹配；`cd .. && cat run/rounds/x` 这类间接写法不再识别。
- 只靠沙箱、事后提示的保护项见 `paired_session/docs/efficient-mode.md`。
- 有意改变或删除的测试（旧 → 新 / 删除原因）：
    - `test_evidence_guard.py`、`test_evidence_guard_wiring.py`、`test_author_write_guard.py`：删除（模块已删）；拒绝配置命令的用例移到 `test_no_false_stops.py`。
    - `test_field21.py`、`test_field22.py`、`test_p0_default_home_trust.py`、`test_v325_cfg.py`、`test_f7_recovery_toctou.py`：删除（归因、并发 run 查找、恢复基线 HOLD 的函数和停止已删）。
    - `test_cg_fixes`（`TrustAttributionTests`）、`test_rf_fixes`（TOML、插件版本提示用例）：删除（函数已删）。
    - `test_v304`（`EvidenceFallbackTests`）、`test_field20_long_commands`（`PollCellTests`）、`test_winevidence`（rollout cwd、guard 调用、Windows 路径用例）：删除（函数已删）。
    - `test_winplat_locks`（`WindowsDiscoveryTests`）：删除（并发 run 查找已删）。
    - `test_pr1_fixes`、`test_run_root_in_repo`：只去掉用到 `author_write_guard` 的断言；`test_winend2end`：去掉 guard 字段断言；`test_tmproot`：去掉已删模块里的用例。
    - `test_real_coordinator`：归因、trust 确认、guard 用例删除；全局配置 HOLD → NOTE；PLAN 改工作区 HOLD → NOTE；失败回合用例改用模型不符来触发。
    - `test_gemini_vendor`、`test_gemini_author`、`test_efficient_mode`：全局配置 HOLD → NOTE；guard 断言删除。
    - `test_readonly_scratch`、`test_winscratch`、`test_opqueue`：硬链接、权限、同字节改写、inode/ctime 比较 → 按内容比较。
    - `test_v317fb`、`test_wi_switch`：变量名变化 HOLD/拒绝 → 重新绑定并 NOTE；另有其它漂移时照旧停止。
    - `test_worktree_lifecycle`：缺 `.gitignore` 的 SECURITY HOLD → 报告行。
    - `test_wi_round_split`：默认上限 25 → 45。
    - `test_winroles`：固定摘要的 fixture 改用新的取变量名函数，摘要值不变。
    - `test_progress`：默认上限 25 → 45。
    - `test_gate_once`、`test_v319hold`、`test_rvw`、`test_v318cap`：运行旧版本协调器源码的用例，从同一旧版本读取已删模块（新增测试辅助 `released_modules.py`），只提供给旧版本源码；断言不变。
    - `test_rvw` 的 v3.5.3 升级用例：变量名变化时 HOLD 并提示恢复环境 → 重新绑定并 NOTE（`..._keeps_the_restore_hint` → `..._is_rebound_with_a_note`）。
    - `test_host_tests::test_prompts_tell_every_role`：PLAN 评审提示原来也带主机测试段落 → 不带，改为说明测试在 EXEC 运行。

### v3.31.0：EXEC 回合上限处，只要每一轮都修掉了旧问题，run 自己再修最多两轮

- 问题：三次 EXEC 评审后 run 停下要更多回合（现场 1,163 次停止中有 207 次），操作者每次都同意；`auto_split_rounds` 默认开启，把“多给回合”和“带着未关闭阻塞项交付”混在一起。
- 新行为：EXEC 上限（gate 前、gate FAIL 后、总回合上限）即将在作者回合前停下时，如果上一个作者回合开始时打开的阻塞发现在其后的评审里全部关闭，协调器自己加一轮，每个 run 最多两轮。之后才出现的阻塞发现不算。旧阻塞项仍打开或被重新打开、命中停止规则、secret、评审者要求操作者裁决时照旧停下。新设置 `--auto-exec-rounds` / `auto_exec_rounds`（0–2，默认 2，随 run 冻结；旧 run 按 0）。进度日志、`status`、交付报告注明由协调器追加。PLAN 不自动加轮。
- `auto_split_rounds` 新 run 默认关闭。打开后行为同 3.30.0：它会带着未解决的问题交付。
- 每次 PLAN/EXEC 回合上限 HOLD 都写出 `evidence/round-limit-proposal-NNN.md`（未关闭的问题、后续工作项草稿、可选做法与命令）并打印路径；不调用模型。
- 针对当前 run 的打印命令不带 run 已保存并会自动恢复的选项（测试命令等）。Windows：打印的操作者命令以 Python 启动器开头；参数无法原样通过 PowerShell 时（通常只有后续工作项的启动命令，例如测试命令里有双引号），命令写进 `evidence/operator-command-<摘要>.py`，打印的一行只运行这个脚本。`test_winend2end.py` 新增在 PowerShell 里执行这些打印行的用例（只在原生 Windows 上运行）。
- SECURITY 预算用完后，操作者自己的改动总能再得到一次 SECURITY 复核（记录在案）；作者的自动修复预算不变。停止文字不再把 `abort` 作为唯一出路。
- 主机测试在上限处失败时，作者拿到全部打开的发现，而不只是测试失败。
- 有意改变的测试（旧 → 新）。默认值改变：断言不变，只在 setup 里设置旧值。
    - 设 `--auto-exec-rounds 0`：`test_rounds_threshold`（`test_r1_three_exec_review_rounds_by_default_then_hold`、`test_r1_a_resume_without_the_flag_keeps_the_saved_cap_of_a_run_made_under_the_old_default`、`test_r2f1_a_blocking_category_with_an_empty_reachability_still_blocks`、`test_r2f6_the_hard_cap_is_five_whatever_the_pre_gate_cap_says`）、`test_block_class`（`test_unlabeled_blockers_are_counted_and_never_hold`）、`test_l100`（`AddRoundsTests` 的 `held`、`w_hold_then_continue` 及用到它的 `test_a_w_gate_hold_goes_to_the_fix_author_and_the_gate_does_not_run_again`、`test_a_gate_hold_goes_to_the_author_and_a_write_hold_keeps_its_review`、`test_the_limits_count_an_extension_once_and_a_writer_replay_not_at_all`）、`test_history_scan_subject`（`test_last_exec_reword_still_holds_without_subject`、`test_subject_is_frozen_across_resume_and_scope_change`）、`test_review_only_entry`（`test_max_exec_rounds_counts_reviews_of_the_existing_change`、`test_every_role_gets_the_review_scope_wording`）、`test_v317fc`（两个 `test_equal_limit_plain_resume_reviews_manual_repair_*`）、`test_v317msg`（`round_limit` 的两个提示测试）、`test_v319`（`test_resume_and_reject_are_refused_without_a_state_change_and_status_note_intent_are_not_checked`、`test_resume_checks_the_bound_codex_program_not_a_cwd_relative_path`、`test_to_author_at_the_round_cap_needs_add_rounds_and_combines_with_it`、`test_a_refused_resume_saves_no_reviewer_command_change_first`）、`test_v325_note`（`test_a_note_at_the_exec_round_limit_hold_is_queued_and_delivered_after_add_rounds`）、`test_wi_deadline`（`test_a_round_limit_hold_past_the_deadline_keeps_its_owner_override`）、`test_wi_round_split`（`test_legacy_round_limit_contract_is_preserved`）、`test_real_coordinator`（`test_shadow_critical_prevents_minor_advisory_exit`）
    - 设 `--auto-split-rounds true`：`test_wi_round_split`（`RoundSplitTests` 的 setup）、`test_tewithdraw`（`test_split_accepts_the_waiver`）、`test_host_tests`（`test_unchanged_author_stops`、`test_automatic_split_runs_on_host`）、`test_wi_converge`（`test_effective_exec_cap_schedules_shadow_for_split`、`test_reduced_plan_uses_the_original_context`）
    - SECURITY 预算规则改变（旧：停下，只能 `abort`；新：操作者改动再复核一次），`test_wi_postgate`：`test_an_operator_fix_after_the_security_budget_is_spent_holds_without_a_dispatch` → `test_an_operator_fix_after_the_security_budget_is_spent_gets_one_more_security_review`；`test_the_v316_security_operator_route_holds_without_a_dispatch_when_the_security_budget_is_spent` → `test_the_v316_security_operator_route_gets_one_more_review_when_the_security_budget_is_spent`

### v3.30.1：并行的 run 不再共用 Claude 角色的临时目录

- 修复：在 macOS 上，Claude 角色的命令看到的 `$TMPDIR` 一直是整台机器共用的 `/tmp/claude-<uid>`。两个同时跑的 run 会读到对方的测试日志，把别的代码的结果当成自己的（poker-tools 和本 repo 都碰到了）。现在每个 run 的作者和评审者各有一个目录 `/tmp/rl-<uid>/<run>-<角色>`；一次性的角色每个回合一个，回合结束就删。其余的在 run 结束时删除。建不了目录时照旧运行，并打印一行 NOTE。
- 修复：Claude 角色的命令带着你的 shell 别名运行。`alias ls="eza --icons"` 让一个回合空等了 41 分钟，因为 eza 没有路径参数时会等标准输入。现在每条命令之前先去掉标准命令（`ls`、`cat`、`rm`、`grep` 等）的别名，`python` 之类的保留。你自己设置了 `CLAUDE_ENV_FILE` 时，以你的为准。
- 不影响：Codex 和 Gemini 角色（一直有自己的目录）、Windows、主机上运行的测试。已经在跑的 run 用新版本 `resume` 后，下一个回合起生效。
- 新增 `paired_session/role_shell.sh` 和 `paired_session/test_claude_temp.py`；`fake_cli.py` 的 `FAKE_TMP_LOG` 多记两个字段。
- 有意改变的断言（旧 → 新）：`test_v318cap.test_default_review_dispatch_bytes_match_release_except_for_review_rules_and_exec_author_grows` 逐项比较角色的环境变量，现在多出 `CLAUDE_ENV_FILE`，Claude 角色还多出 `CLAUDE_CODE_TMPDIR`。

### v3.30.0：角色要批准时，协调器自己在主机上运行配置的测试

- 问题：角色沙箱跑不了某些测试命令（PostgreSQL 建不了共享内存、unix socket 被拒绝），run 停下，操作者手工跑同一条命令、`attach-verification`、`resume`，评审者再读一遍没变的树。
- 新行为：读过这棵树的角色（EXEC reviewer、shadow、gate、DOCS，以及自动 round split）要批准、又没有这棵树的通过证据时，协调器在主机上运行一次配置的测试命令（不调用模型），结果马上用。通过即结清，不停止、不多开回合，只来自角色沙箱的 `test-failure` 行关闭。失败（扣除 `known-failure:` 之后）是阻塞的 `test-failure` 发现，带日志末尾发给作者；作者没有任何改动时 run 停下并指出日志。超时、命令起不来、等不到轮次时 run 照旧停下并说明原因，plain `resume` 重试。
- 新设置 `host_tests`：`auto`（新的交付 run 默认）、`only`（角色被告知不要跑该命令，协调器总是自己跑）、`off`（3.29.0 行为）。可在操作者 profile、工作区 profile、命令行 `--host-tests` 设置，随 run 冻结，`resume` 时可改；没有该键的旧 run 按 `off`。操作者 profile 还可设 `host_test_max_load`。
- **注意**：角色写的测试现在会在沙箱外、带着操作者环境运行，和手工运行一样。运行中工作区里被改动的 tracked 或非忽略文件（包括你自己的改动）会被放回，diff 留在 evidence。
- 只在角色读过树之后运行；report 模式、没有显式配置测试命令（内置默认 `npm test` 不算）时从不运行；树上有打开的阻塞发现时不要求测试证据，发现直接给作者。同一用户同一台机器一次只跑一个主机测试（quality writer 的本地测试也排队），等待和运行都以 EXEC 回合时限为上限，`stop` 和中断结束整个进程组。
- 等待轮次或负载期间树变了：命令不运行，不记录结果，先评审当前的树；quality writer 的本地测试同样不运行，run 停下并保留改动。
- 交付报告新增“测试证据记录”一节，列出当前有效的记录并写明由谁运行（操作者记录同样列出）。
- 记录与操作者记录是同一种（`actor: coordinator`）：绑定树和命令，树变就作废，仅文档改动时沿用（失败记录不沿用），在提示词、`status`、交付报告和验收记录里写明由协调器运行。操作者记录或 waiver 优先。
- 修复：一个回合里有多条相对路径的 `cd` 时，回答已经收到，协调器却一直空转、不再推进（检查角色是否读了 run 目录的那段代码越算越多）。这段检查只写日志，现在每个回合最多用 3 秒 CPU，超时就改用简单的文字检查。
- 有意改变的测试（旧 → 新）：旧：沙箱跑不了测试时停在测试证据 HOLD（或提示词以固定内容结尾）；新：默认由协调器运行。下列测试断言不变，只在 setup 里把 `host_tests` 设为 `off`：
    - `test_abortend`：`AbortEndTests`（整个类）
    - `test_dispid`：`test_docs_unknown_id_without_test_proof`
    - `test_efficient_mode`：`test_a_model_claim_is_no_test_result_in_efficient_mode`
    - `test_field20_long_commands`：`test_an_exec_approval_whose_test_was_not_observed_to_completion_holds_with_that_reason`
    - `test_field21`：`test_another_check_of_the_same_turn_still_leads`
    - `test_gemini_vendor`：`test_a_persistent_reviewer_gets_the_prompt_on_stdin_and_resumes_its_conversation`、`test_a_gemini_gate_approval_counts_the_test_run_from_a_tool_step`
    - `test_keylog`：`KeyLogTests`（整个类）
    - `test_known_failures`：`KnownFailureFlow`（整个类）、`test_resume_refreeze_and_accept_report`、`test_refreeze_never_reseals_an_invalid_manifest`
    - `test_operator_verification`：`test_a_different_host_command_warns_and_the_hold_names_the_mismatch`、`test_host_log_vendor_names_reach_fresh_roles_but_review_attribution_is_refused`、`test_damaged_operator_log_cannot_supply_proof`
    - `test_real_coordinator`：`test_exec_approve_rejects_claimed_but_unobserved_test`、`test_wrapped_observed_test_command_does_not_count`、`test_missing_successful_test_prevents_minor_advisory_exit`、`test_failing_configured_test_prevents_minor_advisory_exit`
    - `test_rounds_threshold`：`test_r2f8_an_advisory_only_review_without_test_evidence_holds_instead_of_an_author_round`、`test_r3f8_an_advisory_only_review_with_a_failed_test_holds_and_shows_the_failure`、`test_r5_an_approval_with_only_a_sandbox_test_failure_holds_for_attach_verification_without_a_round`、`test_r2f10_a_gate_needing_a_host_record_for_the_current_tree_holds_before_dispatch`、`test_r3f10_advisory_approval_binds_host_evidence_before_the_gate`
    - `test_scenario_matrix`：`test_shadow_matrix_excerpt_survives_readonly_redispatch`、`test_gate_matrix_excerpt_survives_malformed_verdict_retry`
    - `test_tewithdraw`：`WaiverCliTests`（整个类）、`WaiverTests`（整个类）
    - `test_v317`：`test_failing_test_rolls_back_advisory_revise`、`test_unobserved_test_rolls_back`
    - `test_v317b3`：`test_without_a_ruling_finish_and_writer_prompts_are_unchanged`
    - `test_v317b`：`test_field_case_send_back_still_open_withdraw_resume_done_both_routes`
    - `test_v317ct`：`test_gate_tool_timeout_holds_with_cause`、`test_gate_failed_test_keeps_existing_reason`、`test_persistent_reviewer_tool_timeout_holds_with_cause`
    - `test_v324_test`：`FailedTestApprovalTests`（整个类）
    - `test_v325_note`：`test_a_note_at_a_docs_review_hold_waits_for_a_newly_dispatched_author_turn`
    - `test_waivegap`：`GapTests`（整个类）、`GapStateTests`（整个类）
    - `test_wi_converge`：`test_gate_retries_malformed_scope_and_requires_proof_for_conversion`、`test_scheduled_shadow_observation_supersedes_inherited_proof`
    - `test_wi_note`：`test_done_note_status_after_reused_docs_writer`
    - `test_wi_round_split`：`test_exec_split_requires_current_evidence_and_valid_gate`、`test_exec_split_without_a_current_record_or_shadow_proof_still_holds`
    - `test_worktree_lifecycle`：`test_lifecycle_writers_see_current_operator_evidence`、`test_a_docs_review_without_the_retest_holds_and_resume_reviews_again`
- 测试夹具改动：`test_real_coordinator` 的 `command()` / `coordinator()` 和 `test_gemini_vendor` 的 `argv()` 支持 `host_tests`；`fake_cli.py` 增加 `FAKE_AUTHOR_TEST_FAILURE_DOCS`。新增 `paired_session/test_host_tests.py`。

### v3.29.0：`clean_runs.py --older-than-days N` 只瘦身结束够久的运行

- 新增：`scripts/clean_runs.py --older-than-days N` 只处理结束时间距今至少 N×24 小时的已结束 run，列出计划和 `--apply` 都适用；例如两周用 `--older-than-days 14`。N 是 0 或正整数，其他值是用法错误（退出码 2）。不加该选项时行为不变。
- 结束时间只取记录的状态，不看文件时间：`ACCEPTED`、`REPORTED`、`CLOSED` 取验收或报告完成时间；`ABORTED` 取最后一次角色回合的结束时间（很久之后才执行的 `abort` 不会让旧 run 变新），没有回合记录时取 abort 时间。
- 时间不够久的 run 列为跳过，并给出结束日期和限制；没有可用结束时间的已结束 run 也跳过。两者都不做任何改动。关键日志内容不变。

### v3.28.1：`abort` 结束运行，工作区不在了也可以

- 修复：工作区目录不存在时，`abort` 只打印 `HOLD: [Errno 2] ...`，什么都不改；工作区存在时，run 停在 `HOLD`，原来的 `hold_reason` 被覆盖。现在 `abort` 只使用 run 目录，把 run 结束为 `ABORTED`（`abort_kind` 为 `operator`），记录时间、之前的状态和 `--text` 给出的原因，原 `hold_reason` 保留；不读取也不创建工作区、work item 文件和外部 scratch 目录。`abort` 是最终操作。
- 可从 `HOLD`、未验收的 `DONE`、没有存活进程的 `ACTIVE` 执行，旧状态格式的 run 和旧版本留下的 `aborted by operator` HOLD 也可以。成功时退出码为 0；对已结束的 run 再次执行只打印状态。
- 以下情况拒绝且不做任何改动：有存活的协调器；记录的 CLI 子进程（或其进程组）仍存活（pid 已被别的程序占用不算存活）；accept、交付、replan 或范围变更只完成了一半。半完成交付的提示不再建议 `abort`。
- 操作者放弃的 run 写关键日志、删除快照，`clean_runs.py` 可以瘦身；`run`、`resume`、`accept`、`reject`、`note`、`withdraw-findings`、`attach-verification` 会拒绝它。没有批量 abort。
- 有意改变的测试断言（旧 → 新）：
  - `test_keylog`：abort 后 `HOLD`、保留快照、无日志 → `ABORTED`、删除快照、有日志（测试改名为 `test_operator_abort_ends_the_run`）。
  - `test_off_user_surface`、`test_v301`、`test_v317g1`、`test_v319hold`：退出码 2、`HOLD: aborted by operator` → 退出码 0、`ABORTED`。
  - `test_run_root_in_repo`：abort 退出码 2 → 0。`test_models_a`：状态 `HOLD` → `ABORTED`。
  - `test_v3b6`、`test_real_coordinator` 的旧格式循环：`abort` 不再属于被拒绝的动作（由 `test_abortend` 覆盖）。
  - `test_real_coordinator`：DONE 后 abort 再 resume，"stale" → "aborted by the operator"；拒绝上限流程中的 abort 步骤改为直接写入 `aborted by operator`；持有工作区锁时的 abort 改为退出码 0、`ABORTED`，并移到锁断言之后。
  - `test_worktree_lifecycle`：提交窗口内的 abort 由 `HOLD` → 拒绝（交付半完成），之后直接置 `HOLD`，重放断言不变。

### v3.28.0：运行的关键日志与普通日志分开保存，已结束的运行可以瘦身

- 新增：run 以 `ACCEPTED`、`REPORTED` 或 `ABORTED`（范围变更）结束时，协调器先写关键日志，再删除 `internal/*.tar` 工作区快照。已结束的 run 无法再还原快照。`HOLD`、`DONE`、`ACTIVE` 的 run 保留快照（`abort` 命令让 run 停在 `HOLD`）；范围变更的父 run 保留后继 run 仍会读取的快照。写入或删除失败只打印一条 `WARNING:`，不改变运行结果；关键日志写不出时什么都不删。
- 关键日志是 `<仓库>/.review-loop/keylog/<run-id>/`（run 目录不在 `.review-loop/runs/` 时，为 run 目录旁的 `keylog/<run-id>/`），包含指标 `metrics.json`、决定记录 `decisions.json` 和决定类文件的副本，不含提示词、原始记录和工作区快照，并自带 `.gitignore`。
- 新增 `scripts/clean_runs.py [--apply] [PATH ...]`：默认只列出每个 run 的状态、动作和大小；加 `--apply` 为已结束的 run（含旧版本的 run 和 `CLOSED`）写关键日志、删除普通文件，保留 `state.json`、关键文件和 replan 工作区。只按记录的状态判断，清理前后 run 目录及其上级目录的修改时间不变。
- run 目录应放在仓库的 `.review-loop/runs/`，`~/paired-runs` 只存放固定版本副本。
- `.review-loop/keylog` 和 `runs` 一样，不计入角色的工作区清单。
- 现有测试断言没有改动，只更新了契约里的版本号。

### v3.27.6：插件缓存只包含已提交的文件，发版时自动清理旧副本

- 修复：Claude Code 的 marketplace 条目原来用相对路径 `"./"`。从本地目录安装时，每个版本都会复制整个工作目录，包括被 Git 忽略的 `.compass/` 和 `.review-loop/`，单个版本可达 14 GB；复制中断还会留下 `<版本>.tmp~*` 目录。现在条目改为从 GitHub 地址安装，每个版本约 7 MB，推送之后才能更新到新版本。
- 新增 `scripts/clean_plugin_cache.py`：保留最近 3 个版本、当前安装的版本，以及正在运行的进程、会话或未结束的 run 仍在引用的版本，删除其余版本和中断复制留下的目录。默认只列出计划，加 `--apply` 才删除。无法判断占用情况时不删除任何内容。
- 新增 `scripts/hooks/pre-push`：推送 `v*` 标签时先运行清理，清理失败不阻止推送。每个克隆需要手动启用一次，命令见 `CLAUDE.md`。
- 现有测试断言没有改动，只更新了契约里的版本号。

### v3.27.5：没有 test-failure 条目的测试证据停顿也可以由操作者免除验证

- 修复：EXEC 评审、shadow 或门审给出通过结论，却没有观察到配置的测试命令通过时，以及 DOCS 评审因同样原因暂停时，台账里没有可撤回的条目，过去只能用 `attach-verification`。没有 `test-failure` 条目的测试证据 HOLD 也一样。现在这些停顿可以执行 `withdraw-findings --reason TEXT`（不带 `--finding`，仍分 `--intent-only` 和 `--expect` 两步）。记录的裁定发现编号为空，`test_waiver` 和原来一样只对当前这棵树和配置的测试命令有效，不派发模型，不改台账。随后执行 `resume`，停下的评审在同一棵树上重新进行。
- 有未关闭的 `test-failure` 条目时，不带 `--finding` 会被拒绝，并列出应传入的编号；在上述停顿上用 `--finding` 指定该条目即可免除验证。同一棵树已经免除过时拒绝重复记录。其他状态和 report 模式不变。
- 这些 HOLD 的原因文字末尾增加了免除验证的做法。命令输出、`status`、`status --brief` 和 `delivery-report.md` 对新裁定同样显示 `Test waiver` 行；空的编号列表显示为说明文字。旧版本停在这些 HOLD 上的运行也可以直接使用。
- 现有测试断言没有改动。模拟命令新增 `FAKE_ROLE_TEST_FAILURE`，让 shadow 或门审单独运行失败。

### v3.27.4：沙箱内按需跳过依赖可写 /tmp 的旧版协调器测试

- 修复：升级恢复测试启动旧版协调器前，先在 `/tmp` 创建并删除临时目录。探测失败时，仅跳过需要在 `/tmp` 加锁的旧版用例并说明原因。浅克隆缺少旧版源码时，保留原有的跳过提示。
- 清理：临时目录分配测试让继承 `TMPDIR` 的模拟命令在用例的私有目录下创建临时目录，测试结束后一起删除。实际运行的加锁和临时目录行为不变。

### v3.27.3：阶段评审忽略台账中不存在的发现编号

- 修复：POLISH-Q 专项评审、DOCS 和 SECURITY 评审有时在填写处理结果时，把操作者的编号备注或自行概括的短语当作发现编号。现在协调器会丢弃台账中不存在的单次引用，在运行进度中列出这些编号，正常处理其余有效条目。被丢弃的条目不会改动台账。
- 重复编号、未要求处理的已知编号、遗漏应处理的发现仍按原规则校验。PLAN 和 EXEC 常驻评审的报错和重试逻辑不变。
- DOCS 在没有待处理发现时，如果评审要求修改，却没有列出新发现，只把台账中不存在的编号标为未解决，过去会按通过处理。现在丢弃这些条目后，评审缺少有效内容，运行暂停，执行 `resume` 后重新评审。

### v3.27.2：协调器测试优先使用 TMPDIR

- 修复：只允许写入 `TMPDIR` 的沙箱里，协调器测试过去会在准备阶段尝试写入 `/tmp` 或仓库内的 `paired_session/test-tmp`，导致权限错误。现在测试优先使用系统临时目录，POSIX 上再尝试 `/tmp`。候选目录必须位于 Git 工作树之外，且能创建和删除探测目录。没有可用目录时，报错会列出各候选路径和拒绝原因。
- 测试启动的协调器共享该用例的私有工作区租约目录，测试结束后连同临时文件一起清理。实际运行的租约路径及查找顺序保持不变，使用不同 `TMPDIR` 的进程仍会争用同一把工作区锁。
- 测试环境：`test_field28.NewScratchRootTests` 的运行目录从 `paired_session/test-tmp/wi-hyg-run` 移到临时仓库。`test_field28.RunStartWarningTests` 和 `test_run_root_in_repo` 的旧版恢复用例原来依赖当前检出目录的 Git 标记，现在在临时目录里显式创建 `.git`。`test_real_coordinator` 的一次性作者工作区原来只创建空目录，现在用 `git init` 初始化。原有断言不变。
- 清理：嵌套测试在初始化前登记清理回调，即使 `git init` 失败也会恢复环境并删除临时目录。
- 独立性扫描：检查 `context/plan.md` 时，会先把 `/tmp/claude-<uid>/` 前缀改写为 `/sandbox-scratch/`。运行目录本身位于这种前缀下时，改写后的路径过去不在屏蔽列表里，运行自己路径中的工具名会被当成评审历史。现在屏蔽列表也包含改写后的写法，其他扫描不变。这种情况只出现在 Claude Code 沙箱里运行的测试中，例如 `test_fresh_scan_masks_exact_coordinator_paths_only`。新增回归测试 `test_fresh_scan_masks_run_paths_below_a_sandbox_scratch_root`。

### v3.27.1：非阻塞发现可以不写 reachability，重试提示写明实际错误

- 修复：声明了 `usage-context` 的运行里，评审者按提示把非阻塞发现的 `reachability` 留空，回答仍被拒绝，运行停在 HOLD。现在提示和校验使用同一条规则：严重度为 CRITICAL、MAJOR 或 SECURITY，且类别为 correctness、data-loss、security 或 money 时必填，其他发现可以留空，不论 `context_reachability` 是 `supported` 还是 `theoretical`。达到阻塞门槛的发现留空时仍被拒绝。规则适用于 PLAN、EXEC、shadow、POLISH-Q、DOCS 和 SECURITY 评审。
- 门审的校验不变，提示补充说明：`fail_items` 中的阻塞类条目，以及 FAIL 回答的 `advisory_items` 中标为 `supported` 的阻塞类条目必须填写 `reachability`，其他 `advisory_items` 可以留空。
- 重试提示：评审回答因协议错误被拒绝后，唯一一次重试会写明实际错误，包括行号和字段，例如 `full_review[1]: reachability must describe …`。缺少已核实声明时仍附上原来的说明。两种错误同时出现时一并写明。重试遇到额度等待时，错误随等待状态保存，`resume` 后仍会写明。
- 按意图更新的测试断言：`paired_session/test_wi_converge.py` 的 `test_first_shadow_retry_preserves_blocking_severity_and_reaches_author`，重试提示由包含 `Evidence contract retry` 改为包含 `Review context retry: your previous answer was rejected: full_review[0]: reachability must describe`。

### v3.27.0：测试证据 HOLD 可以由操作者免除测试验证，queue-gate 只接受自己的参数

- 免除测试验证：交付运行因配置的测试只在角色沙箱里失败而停在测试证据 HOLD 时，`withdraw-findings` 现在可以撤回未关闭的 `test-failure` 行，仍需先 `--intent-only` 再 `--expect`。之后直接 `resume`：评审者再评审同一棵树，沙箱里的测试失败不再触发这个 HOLD，也不再产生新的 `test-failure` 行。其他发现在这个 HOLD 处仍不能撤回。
- 适用范围：该决定只对撤回时的那棵树有效。作者修复、门审修复或后续阶段写入使树改变后，恢复通常的测试证据规则。依据该决定批准后、门审派发前（包括门审等待额度后重试之前）如果工作区变了，运行会 HOLD 且不派发门审，即使新的树已有通过证据或另一项免除决定；`resume` 先评审当前的树。报告模式没有这项功能。有真实的通过记录时优先使用真实记录。
- 可见性：命令输出、`status`、`status --brief`、各角色提示词（包括门审）和 `delivery-report.md` 都写明裁决编号，并说明配置的测试在该树上未经验证。该树之后如果有了通过证据，`status` 和报告会改为写明证据来源，裁决记录保留。撤回后的输出只提示直接 `resume`，不再要求在主机上运行测试。
- `queue-gate` 只接受 `--workspace`、`--workitem`、`--run-dir`、`--gate-vendor`、`--gate-model`、`--gate-effort` 和 `--gemini-bin`，其他参数一律拒绝，退出码 2，不排队。v3.26.0 会忽略 `--timeout`、`--resume-timeout` 等参数并照常排队。
- 测试辅助代码：`paired_session/test_opqueue.py` 的 `argv()` 原来把测试框架的运行设置传给所有命令。现在仅对 `queue-gate` 去掉两个供应商 CLI 的路径参数、`--timeout`、`--author-effort`、`--reviewer-effort`、`--test-command`、`--lifecycle-mode` 和 `--shadow`。测试用例、断言和预期消息没有改动。
- 应用排队的门审时如果状态保存失败，HOLD 保存的是更改前的配置、角色更改记录和派发清单，排队文件保留，下一次 `resume` 只应用一次。
- 文档：README 写明 `queue-gate` 省略 `--gemini-bin` 时的取值顺序：运行中协调器显式给出的路径、运行保存的路径、配置或默认的 `agy`。

### v3.26.0：PLAN 轮次上限 HOLD 可以给作者留备注，运行中可以排队更换门审

- 操作者备注：运行停在 PLAN 轮次上限时，`note --text/--file` 现在可用。`resume --add-rounds N` 会把备注和未关闭的发现一起交给下一个 PLAN 作者回合，只交付一次。如果改用其他方式继续并且计划获批，备注由第一个 EXEC 作者回合收到。命令输出和 `status` 会写明接收者和交付命令。其他等待 PLAN 评审者的 HOLD 仍然拒绝备注。
- 排队更换门审：新增 `queue-gate --gate-vendor VENDOR --gate-model MODEL`，可选 `--gate-effort`，gemini 可加 `--gemini-bin PATH`。命令不占用运行租约，不打断正在执行的回合，也不写 `state.json`。门审已派发、运行已结束、模型不在允许列表中，或门审会变成与作者相同的厂商和模型时，命令拒绝排队。
- 应用时机：协调器在门审首次派发前按当前角色重新检查，再按 `resume` 切换门审的方式记录并派发。CLI 缺失、无法启动、codex 或 claude CLI 报告未登录，或检查不通过时，运行在派发门审前进入 HOLD，说明问题和继续的命令，保留排队的更改，不会悄悄改用原来的门审。gemini CLI 没有登录状态检查，未登录要到门审回合失败时才会发现：此时更改已经应用、不再排队，运行进入 HOLD，`queue-gate` 也会拒绝。登录后运行 `resume` 重试门审，或用 `resume --gate-vendor VENDOR --gate-model MODEL`（gemini 可加 `--gemini-bin PATH`）更换门审。
- 后一次 `queue-gate` 覆盖前一次。在 HOLD 处恢复时显式给出的 `--gate-*` 参数优先，并清除排队的更改。`status` 和 `status --brief` 显示排队的更改，应用时打印一行进度。重规划后仍可使用原来的工作区和工作项路径排队。

### v3.25.1：加轮带上最新评审证据，修复主机验证提示、停止运行和 Gemini 门审

- 加轮及其他向作者交付未关闭发现的路径保留原发现内容，并附上后续评审最近一次判定为仍未解决或重新打开时的轮次和证据。质量写入回滚后重新交付的发现也包含这些证据。操作者撤回等记录不作为评审证据交付。
- `attach-verification` 仍可挂接补充检查。命令与冻结的测试命令不一致时会打印警告和可直接复制的配置命令。交付运行若因此缺少测试证据，HOLD 会指出当前树上命令不匹配的记录及配置命令。报告模式的测试证据 HOLD 会列出配置的测试命令，要求评审角色自行运行。报告模式的挂接警告也会说明这一要求。
- `abort` 沿用运行冻结的配置，只传原配置文件和运行目录即可停止，不必重传启动时的参数。显式传入冲突的调用上限仍会被拒绝。
- 门审答案使用各厂商通用的 schema，移除阻断类别和可达性字段枚举中的空字符串约束。验收标准类发现仍可留空。协调器先验证所有失败项及声明使用场景后的建议项的字段取值，再接受判定或复用已保存的答案。

### v3.25.0：P3 批次 01–04 收尾、原运行内重规划、新角色看不到先前判定

- 重规划：停放中的交付运行可以执行 `note --replan`。同一运行归档旧计划和证据，带上未关闭的发现，重新进行 PLAN 评审。基线已移动或检出目录不干净时，改用隔离工作区，只纳入操作者明确列出的未归属文件。
- 操作者备注：发给新角色（shadow、门审、阶段审查）的备注不再带先前审查者的判定或厂商归因，只保留操作者的实质决定和普通工具名称。新备注和已保存的备注都适用。范围内的备注出现审查归因措辞时给出警告。
- EXEC：最后一轮只剩独立性发现时，作者可以在现有 EXEC 上限内改写一次并再审一次。上限内的改写仍带历史措辞时，独立性 HOLD 和定位信息保留。
- 写入方 Git 防护：resume 和重规划之后，FINISH 等写入方改动 HEAD 时仍保留还原指引。
- 验收：提交型交付可以用匹配的 `--auto-commit false` 意图在不提交的情况下验收。
- 测试证据：pytest traceback 之后有新的进度输出时，两次运行分开解析，第二次运行不会借用第一次同名的失败标题。
- DOCS 和 SECURITY：失败或被丢弃的 DOCS 回合记录回滚路径和 diff。重复写入和额度重试遵守 Git 防护。窄范围安全审查把转来的安全行留给 SECURITY。
- 待办：新增两条 P2。一是 attach-verification 在 `--command` 与配置的测试命令不一致时不提示（poker-tools 现场报告）；二是 `resume --add-rounds` 后交给作者的发现文本是旧的（poker-news-bot 现场报告）。

### v3.24.0：常规技能与文档变更默认验收

- Claude 和 Codex 宿主在运行到达 `DONE` 后核对实际改动。仅涉及常规技能说明或文档、最近一次 EXEC 评审为 `APPROVE`、所有工作项的门禁均为 `PASS` 时，宿主会记录理由并执行 `accept`。
- 混合或范围不清的改动、影响重大的改动，以及涉及生产环境、生产数据库数据、用户资产或支付的改动，需要人工决定。显式要求人工签核、启用 `handsfree` 或缺少本地提交授权时，验收保持待定。

### v3.23.0：加固工作项启动、恢复及交付边界（WI-HARDEN）

- 配置：直接运行 `run` 或 `resume` 时，如果默认位置有操作者配置但省略了 `--config`，打印一条 NOTE，并给出可直接传入的绝对路径。工作项开头的元数据如果声明了 `usage-context:` 但缺少 `# ` 标题，也会提示补标题，并沿用所选配置的值。
- EXEC：只有已经进入较早 EXEC 对照记录的 shadow 才算作已处理。零发现也计入，过期回执不计入。恢复时仍可复用同一轮有效回执。
- 主机验证：附带日志尾部可以出现单独的厂商或模型名称。审查归因、历史标记、发现引用和附件元数据仍接受独立性扫描，日志原文和哈希继续保存在证据中。
- 待办：验收写入 `BACKLOG.md` 时保留原行尾，复用大小写不同的优先级标题，并在下一节前保留空行。
- PLAN 拆分：所有阻断项都已修正时，后续工作仍记录目标、范围和验证方式。有转移发现时才附上编号和修复证据。
- 拒收与恢复：`reject` 使用运行保存的门审提示词绑定 CLI 并检查登录。普通 `resume` 在保存重新冻结的配置前检查截止时间、加轮条件和转作者条件。
- SECURITY：补写文档前检查允许写入的目标。如果已有目标不是普通文件，或路径含符号链接，进入 HOLD 并列出路径。
- 范围变更：`run --supersedes` 在创建新运行目录前验证旧运行的状态和 successor spec。普通 `abort` 的旧运行会以退出码 2 被拒绝，并提示去掉 `--supersedes` 后重新启动。

### v3.22.0：按声明的使用场景判定发现，独立 shadow 只在 EXEC 决策点运行（WI-CONVERGE）

- 新增：工作项标题下可写 `usage-context: single-user local tool`，覆盖所选 JSON 配置的 `usage_context`。协调器在启动时冻结有效声明和来源，各阶段审查共用。审查者用 `context_reachability` 标记 `supported` 或 `theoretical`，并填写可达性证据。理论问题保留原严重度、类别和安全标签，作为建议进入待办。验收标准、兼容承诺及可达的泄露或数据丢失仍须检查。
- EXEC：首个计费轮及有望收敛或达到轮数上限时运行 shadow。中间轮由持久审查者处理。后期 shadow 中达到阈值的安全问题可直接阻断，其余发现进入待办，回归候选可由持久审查者在同一棵树上引用先前已修复的发现确认。协调器保存 shadow 决策，恢复运行时复用对应回执。旧运行继续使用原审查节奏。
- 门审：每个工作项记录一个有效判定。只由明确标记为理论问题的发现产生的 FAIL，在所有验收标准满足且当前树有通过证据时可转为 PASS。回执保留原始和有效判定，只有实际阻断问题和未满足的验收标准进入后续必查项。

### v3.21.0：工作项可以用 `known-failure:` 声明基线上本来就失败的测试，只因这些测试失败的配置测试算通过（WI-KIF）

- 新增（gg-pipeline 2026-10-19 现场反馈）：基线分支上已有失败的测试时，EXEC 批准原来要求配置测试命令完全通过，只能改用 `--deselect` 开新运行。现在工作项里每个已知失败写一行 `known-failure: <test id>`（与 `secret-scan-allow:` 一样容忍列表符号、引号，去掉反引号；正文里顺带提到不算声明）。运行开始时冻结进 `config.known_failures`（有声明才写这个键）。协调器把一次已完成的配置测试运行判为"继承失败"，条件是能从输出里解析出失败的测试 id，且它们全部在声明里；这时它在所有判定测试证据的地方都算通过：EXEC reviewer / shadow / 门审的批准、R5 测试证据 HOLD、`test-failure` 发现、门审前和拆分时的复查、DOCS / POLISH-Q / SECURITY 阶段审查、报告模式，以及 `attach-verification` 记录（只在退出码非 0 且有声明时读日志）。回执（或记录证明）带 `inherited_failures`（`declared`、`failed`、`not_failing`，声明了但这次没失败的测试列为未失败）。
- 解析规则（保守，R2 收紧见下）：只认一个 pytest 汇总行加上数量相符的 `FAILED` / `ERROR` 短汇总行，或者一个 unittest `FAILED (...)` 行加上数量相符的 `FAIL:` / `ERROR:` 标题（3.11+ 和 3.10 及以前两种 id 格式、subtest 后缀、CRLF 都支持）。其他框架、两份汇总、pytest 中止横幅（`-x`、收集中断）、`unexpected successes`、被截断的输出（Claude Bash 结果约 3 万字符）一律算无法匹配，和 v3.20.0 一样阻断。有声明时，发现和 HOLD 的文字会写出未声明的失败 id，或说明输出无法匹配。unittest `--failfast` 检测不到，文档写明不要和已知失败一起用。
- 中途修改：操作者改工作项后执行 `resume`（只有 `resume` 动作）时，协调器比较新旧声明，不同则在 `state.known_failure_refreezes` 记 `{time, from, to}`、更新配置（清空时删掉键）、刷新配置摘要，并打印 `NOTE: known-failure lines changed: +a, -b (recorded; applies from this resume)`；lifecycle on / off 都适用（只影响测试证据的分类，不动阶段回执）。被拒绝的 `resume --to-author` 先拒绝、不保存。回合进行中协调器只读冻结的配置。
- 提示：有声明时，`_test_instruction`（reviewer、shadow、门审、DOCS、POLISH-Q、阶段审查共用）在测试命令那一行之后另起一行加上 `KNOWN_FAILURES_RULE`（列出声明的 id；只因它们失败的运行算通过证据；除非这次改动让声明的测试以不同于基线的原因失败，否则不要报告；其他失败都是发现）；已有继承证明时第一行改为 "The configured test passed on this tree apart from declared known failures (<ids>): <cmd>"。规则必须另起一行：同一行时模型（和假 CLI）会把规则读成命令的一部分。
- 交付：`accept`（两条路线）的 `delivery-report.md` 增加 `## 已接受的继承失败（known-failure）` 一节（声明的 id、resume 时的变更、每个用到继承证据的回执，最多 10 条；没用到时写"本次 run 未使用"），`acceptance.json` 增加 `known_failures`；报告模式的 REPORTED 报告有同一节。没有测试命令的运行忽略声明。
- 与计划的偏差：计划之外，质量写作者（D09）由协调器自己跑的本地测试（`_test_run`，基线和每个写作者之后）也按声明判定，否则有声明的运行基线一定是红的，两个写作者总被跳过（`skipped:no-green-baseline`）；结果带 `inherited_failures`。报告模式下 `_test_proof` 不产生证明，所以报告模式的回执由 `_report_inherited` 单独记录 `inherited_failures`。
- 不变的部分：没有声明时，配置、提示、回执、HOLD 和发现文字、`state.json` 都与 v3.20.0 逐字节相同；v3.20.0 的运行 resume 时没有 NOTE、不记录变更。没有改 `agents/*.md`，冻结的角色清单不受影响，进行中的运行可以继续。
- 测试：新增 `paired_session/test_known_failures.py`：解析器（声明标记、pytest / unittest 各种格式、各种无法匹配的输出）；假 CLI 流程：子集通过并到 DONE、回执带 `inherited_failures`；未声明的失败和无法解析的输出照旧 R5 HOLD 并在发现里写出原因；声明的测试没失败时列为未失败；Claude Bash 行（退出码 -1）；`attach-verification` 记录（声明内的通过、含未声明的不通过、无声明时退出码 1 的记录不算）；门审和拆分复查；DOCS 阶段审查（去掉声明后照旧失败）；报告模式和 REPORTED 报告一节、无测试命令时没有这一节；无声明时文字与 v3.20.0 相同；质量写作者本地测试；通过协调器命令行在 lifecycle off / on 两条路线上：未声明失败 HOLD → 改工作项 → `resume` 打印 NOTE、记录变更、到 DONE → `accept` 写出报告一节和 `acceptance.json`；被拒绝的 `resume --to-author` 不保存；旧运行 resume 不变。`paired_session/fake_cli.py` 增加 `FAKE_REVIEW_TEST_OUTPUT`（设定失败测试的输出，默认值不变）。没有修改或删除已有断言；`tests/skills/contracts/review-loop.json` 中钉住的版本号改为 3.21.0，新增三条合同：`readme_known_failure_declaration`、`readme_known_failure_evidence`、`pse_known_failure_line`。
- R2（独立审查的六个阻断问题）：
  1. 参数化 id：pytest 状态行 `FAILED <id> - <信息>` 中的 id 本身可能含 ` - `。现在每行按声明的 id 精确匹配（`<id>` 单独出现或后跟 ` - `）；匹配到多个声明，或信息部分可能是更长参数 id 的延续（结尾或 ` - ` 前有 `]`），算歧义、不匹配；不匹配任何声明的行按未声明处理。只声明 `test_price[basic]` 时，真实输出里失败的 `test_price[basic] - premium]` 不再被当成已声明。
  2. 一次调用：id 和数量必须来自一次完整的 pytest 调用（唯一的 `short test summary info` 段，紧跟唯一的最终汇总行，之后只有空行；所有 `FAILED` / `ERROR` 状态行都在段内；没有第二个 session、FAILURES 段或 100% 进度标记；没有 unittest 运行）。任何形式的第二个汇总行（包括 `-q` 的 `1 failed in 0.1s`）、`-qq -rN` 的第二次调用、外层 `-rN` 运行的捕获输出里的状态行都算无法匹配。unittest 同理：恰好一个 `Ran N tests` 和其后的一个 `FAILED (...)`，之后只有空行，没有 `OK` 行。
  3. 收集错误：`ERROR collecting`、`error(s) during collection`、任意宽度的 `Interrupted:` 横幅（含 `COLUMNS=40` 的 `! Interrupted: ... !`）、`collected N items / M errors`、`--continue-on-collection-errors` 的输出，以及不带 `::` 的模块级 `ERROR` 行，一律无法匹配。
  4. 报告模式：有声明时，批准和回执的 `inherited_failures` 都取最新一次已完成的配置测试运行（与 EXEC 路径的 `_latest_test_observation` 相同）；先有继承失败、后有未声明失败时不再批准。没有声明时照旧任何一次成功运行即可批准。
  5. resume 改声明：重新封存角色清单前先校验保存的清单摘要和它绑定的配置摘要（与 resume 改角色时的检查相同）。校验失败时 lifecycle on 在保存任何东西之前拒绝（`frozen role dispatch changed; abort or start a new run`，与普通 resume 派发时的拒绝相同）；lifecycle off 本来不校验清单，记录声明变更但不重新封存，清单保持原样。
  6. `attach-verification`：记录日志改用与角色证据相同的 `inherited_test_run`（命令、完成状态、超时标记检查）；带 `Command timed out after ...` 的日志不再被接受。质量写作者本地测试也改用同一个函数。
  - 测试：`paired_session/testdata/known_failures/` 存放真实运行的输出（pytest 8.4.2、Python 3.9 unittest；路径替换为 `/work/proj`，去掉行尾空白；目录里的 `.gitattributes` 设 `-text` 和 `conflict-marker-size=32`，因为 40 列输出的 `=======` 分隔线会被 `git diff --check` 当成冲突标记），`ParserTests.test_real_outputs_one_complete_invocation` 覆盖 1–3（在 94801b7 上 6 个子测试失败）；`test_attached_timeout_record_refused`（6）、`test_report_approval_uses_the_latest_run`（4）、`test_refreeze_never_reseals_an_invalid_manifest`（5，lifecycle on / off）在 94801b7 上都失败。`test_pytest_ids_and_counts` 的两个手写 `-q` 输入补上真实 `pytest -q` 也会打印的 `short test summary info` 行，断言不变。`fake_cli.py` 增加 `FAKE_REVIEW_TEST_RUNS`（一个回合多次运行配置测试）。
  - 文档：README 改为 unittest `--failfast` 检测不到、不要与已知失败一起用（原文误写成会阻断）；`paired_session/README.md` 的解析限制按上述规则重写。
- R3（第二轮审查的三个阻断问题）：
  1. 复合命令：前一次 pytest 调用只打印了 `ERRORS` / `FAILURES` 段、没有自己的汇总（如 `pytest -qq -rN -s` 的未声明 setup 错误），后面跟一次只有已声明失败的完整运行时，不再匹配。规则：session start、`ERRORS`、`FAILURES`、`short test summary info` 段头按 pytest 自己的顺序出现；`ERRORS`（`FAILURES`）段里的每个测试标题都必须是汇总里某个 `ERROR`（`FAILED`）id（文件之后的部分，`::` 换成 `.`），每个 id 至多一次。
  2. `attach-verification`：只因已声明失败而退出码非 0 的记录，不再压过同一棵树上、在挂接之后开始的回合里观察到的、含未声明失败 id 的已完成配置测试运行（`_record_superseded`，用于 `_test_proof` 和 `_exec_split_test_failed`）；这时 EXEC reviewer 照旧开 `test-failure` 发现并 R5 HOLD。通过的记录、挂接之前的观察、无法解析的沙箱失败行为不变。
  3. 普通单次运行的误拒：参数化测试的信息以 `]` 结尾（`assert [1] == [2]`）时，用同一次运行的 FAILURES/ERRORS 测试标题或 `-v` 的 FAILED/ERROR 状态行确定准确的 node id（恰好一个前缀被印证时采用，否则照旧按声明精确匹配）；`pytest -v` 最后一个测试通过后在 teardown 出错、打印两次 `[100%]` 时，重复同一 id 的 `ERROR [100%]` 行不再算第二次运行；unittest 合并 stdout/stderr 时测试里 `print()` 的输出出现在 `FAILED (...)` 之后可以接受，但汇总之后的进度行、分隔线以及第二个 `Ran` / `OK` / `FAILED (` 照旧拒绝。
  - 测试：新增真实输出 `pytest-8.4.2-compound_errors`、`-compound_errors_q`、`-param_list`、`-param_list_q`、`-teardown_v`、`-class_v`、`unittest-py3.9-print-after`（路径照旧替换），`ParserTests.test_real_outputs_round_three` 覆盖 1 和 3（在 88011d2 上失败）；`KnownFailureFlow.test_later_undeclared_failure_beats_inherited_record` 覆盖 2（挂接只含 A 的退出码 1 记录后 reviewer 观察到 A + 未声明 B → HOLD 和发现；挂接之前的观察仍由记录解决；无声明的对照照旧 HOLD；在 88011d2 的 coordinator 上失败）。`test_pytest_ids_and_counts` 等用到的手写 `pytest_output` 改为像真实 pytest 一样每个失败 / 错误测试一个标题（原来所有失败共用一个 `test_x` 标题），断言不变；`param_one` 子测试的 `undeclared_text` 断言改为写出准确的未声明 id（标题印证后不再是"无法匹配"），`inherited` 仍为 None。`fake_cli.py` 的 reviewer 也识别 "passed on this tree apart from declared known failures (...)" 这一提示行，在失败场景里自愿重跑配置测试（与普通复用提示相同）。
  - 文档：`paired_session/README.md` 的解析限制和记录规则按上述更新。
- 文档：README 增加 Known inherited failures 一段和测试证据一句；`paired_session/README.md` 增加 Known inherited failures 小节（含解析限制）并在 R5 和数据库测试的说明里各加一句；`docs/protocol/reviewer-runtime.md` 加规则句；`docs/protocol/paired-session-entry.md` 加声明规则；`CLAUDE.md` 的 Configured-test evidence 加一句。

### v3.20.0：作者回合收到的 reject 意见，此后的写作角色和新开审查角色都作为操作者决定看到（WI-E3）

- 新增（12 月计划第 4 项，WI-E 的 E3）：`reject --text` / `--file` 的意见原来只送到下一个 EXEC 作者回合。持久 EXEC reviewer 从 WI-GATE1 起已经在 `## Operator rejection notes` 块里看到每一条 reject（含待交付和超限的），而 shadow、POLISH-Q specialist、DOCS 审查、SECURITY 审查这些新开角色，以及 FINISH、POLISH-Q、DOCS 写作者和后续 EXEC 作者回合都看不到，可能把操作者要求的修改当成范围外，或者放过没照做的树。现在作者回合收到一条 reject（记录 `status` 为 `delivered`）以后，`operator_rulings_prompt` 把它和已交付的 note 放进同一份 `## Operator decisions` 列表：写作者看到 `- <正文>`，新开角色看到 `operator decision: <正文>`（照 E1 规则把 `F123` 这类账本编号换成 `[finding ID]`，不带 R 编号）。正文从 rejection 的证据文件读取并用记录里的 sha256 校验（哈希不符时报错，与 note 相同）。
- 顺序与优先级：note 和 reject 按各自交付回合的序号（`delivered_sequence`）合成一份由旧到新的列表；同一个作者回合同时收到 note 和 reject（例如 rejection-limit HOLD 之后 `note` 再 `resume`，两者序号相同）时，按记录的创建时间（`timestamp`）排，后创建的在后、冲突时优先；旧版保存的记录缺少 `delivered_sequence` 时不报错，整份列表改按创建时间排序；有 reject 参与且共两条以上时，优先级说明改为 "Delivered notes and rejections follow in oldest-first order. If two of them conflict, follow the later one on that point."。没有已交付的 reject 时列表和文字与 v3.19.0 逐字节相同。
- 不变的部分：收到 reject 的那个作者回合照旧只在 `## Operator rejection for current EXEC scope` 里看到正文，不在 Operator decisions 里重复；持久 EXEC reviewer 照旧用 WI-GATE1 的 rejection 块，不在 Operator decisions 里再列一遍；待交付（pending / dispatched）或超限后还没有作者回合收到的 reject 不列出。新开角色提示的历史扫描照旧把整个操作者决定通道屏蔽掉。
- 与计划的偏差：计划要求门审提示也包含 reject。门审每个工作项只跑一次（WI-GATE1，`gate_ran` 不再重置），而 `reject` 只能在 DONE 之后、门审已经跑过时提出，所以 reject 之后不会再有门审回合；代码路径上门审与其他新开角色一样用 `fresh` 格式，测试断言 reject 之后没有门审回合。持久 reviewer 也不按计划加 `R001: <正文>`，因为它已经有带编号的 rejection 块，再加一份是重复。
- 测试：新增 `paired_session/test_wi_e3.py`：lifecycle off（shadow 开）reject 后，收到 reject 的作者回合只有一份正文、shadow 提示和独立性审计输入里有屏蔽后的操作者决定、reviewer 有 `[R001]` 块且没有 `R001: `、之后没有门审回合；lifecycle on 下 FINISH / DOCS 写作者看到 `- <正文>`，shadow、POLISH-Q specialist、DOCS 审查、SECURITY 审查看到屏蔽后的决定且不含 `F987` / `F1234` / `R001`；pending、dispatched、超限的 reject 不改变三种受众的提示；一条 note 和一条 reject 按交付序号排序、共用新的优先级说明（交换序号后顺序跟着变），reviewer 受众只有 note；序号相同时按创建时间排序；缺少序号的 reject 照样列出、缺少序号的较新 note 排在较旧的 reject 之后；rejection-limit HOLD → note → resume 的完整路径上，之后的 FINISH / DOCS 写作者和 shadow、POLISH-Q specialist、SECURITY 审查都先看到 reject、后看到 note；没有已交付 reject 时三种受众的文字钉死为 v3.19.0 的字节，之后的接收者里正文只出现一次；证据文件被改时报错。把新代码关掉时这些用例都失败。没有修改或删除已有断言；`tests/skills/contracts/review-loop.json` 中钉住的版本号改为 3.20.0，没有其他 lint 合同改动。
- 文档：`paired_session/README.md` 的 Acceptance, rejection and round limits 一节补充 reject 交付后的受众。

### v3.19.0：run / resume / reject 派发角色前先检查各供应商 CLI 是否已登录；`resume --to-author` 让 EXEC 作者带着操作者备注先跑（WI-V319）

- 新增（gg-pipeline WI-282a）：登录失效原来要等到角色回合跑起来才暴露（几分钟甚至几小时后的 401 HOLD）。现在 `run`、`resume`、`reject` 在派发任何角色之前，对这个运行还会派发的每个供应商问一次它自己的 CLI：codex 用 `codex login status`（环境与角色回合相同，即本运行的 `CODEX_HOME`），claude 用 `claude auth status`（继承的环境，含 `CLAUDE_CONFIG_DIR`）；共用一个 helper `cli_login_state()`，关闭 stdin、10 秒超时，返回 logged_in / logged_out / unknown。只有明确的登出才拒绝：codex 非零退出且输出中有一行恰好是 "Not logged in"（只提到这个短语的其他诊断信息算 unknown），claude 的 JSON 为 `"loggedIn": false`；此时 exit 2，`REFUSED: login pre-flight: ...` 写明供应商、所用的 home / 配置目录和刷新办法（在那里登录，或把当前的 auth.json 复制进那个 `CODEX_HOME`），然后重跑同一条命令。CLI 不存在、超时、输出读不懂、旧版 CLI 没有这个子命令、gemini（agy 没有状态命令）一律静默放行，不成为新的失败来源。检查都在 `main()` 里、`--detach` 之前做：新建的 `run` 在建运行目录之前检查（拒绝时不创建运行目录）；已有运行的 `resume` / `reject` 在 Coordinator 载入运行之前检查（载入时可能保存重新冻结的配置，例如 lifecycle off 下改过的 reviewer-commands 块），拒绝时不写 `state.json`，也不追加 progress 事件。检查的是角色派发真正运行的程序：已有运行读取保存的供应商（`resume` 显式切换的供应商优先）和保存的 `--codex-bin` / `--claude-bin`，按派发的方式绑定（`program_snapshot`：相对路径相对工作区解析，Windows 的 npm shim 解析成 Node 启动向量），不受当前目录影响；程序绑定有问题时不检查，照旧由绑定自己的提示处理（不会因为登录检查先建出 `state.json`）。缺失的 `CODEX_HOME` 照旧由 FIELD-7 报告；`--intent-only`、`reject --scope-change`、status / note / accept / abort，以及已结束运行（DONE / ACCEPTED / CLOSED / REPORTED / ABORTED）上的 `run` / `resume` 不检查（它们不派发角色；会重开 DONE 的 `reject` 照常检查）；不派发的供应商不检查。已知遗留（记入 BACKLOG）：`reject` 命令行传入被忽略的工作区内门审提示时绑定出错、预检跳过，而 `reject` 用保存的提示继续派发，登录失效仍由回合中的 401 路径处理。与计划的偏差：计划写的是"状态命令非零退出即算登出"，实现要求同时看到登出标志（"Not logged in" 或 `loggedIn: false`），因为旧版 CLI 不认识子命令、测试里的桩程序（exit 127）同样非零退出，计划又要求这些情况静默。真实 CLI 已核对：codex-cli 登出时打印 "Not logged in" 退出 1，claude 登出时 JSON `loggedIn: false` 退出 1。Token 在服务端过期而本地状态命令看不出的情况仍由原来回合中的 401 路径（V327-RETRY）处理。
- 新增（gg-pipeline WI-266b）：操作者看了 EXEC HOLD、想让作者做某个具体修改时，原来只有 v3.14.0 的 reviewer 裁定 HOLD 有直达作者的路径。现在 `resume --to-author`：在 EXEC HOLD（lifecycle off，或 lifecycle 阶段为 EXEC）上，先用 `note --text` / `--file` 记下备注，`resume --to-author` 就让下一回合由 EXEC 作者先跑，备注经原有的备注投递（`_invoke_once`）送达；HOLD 停在审查或门审之前时，复用 `--add-rounds` 已有的"开放发现转交作者"逻辑（抽成 `_deliver_open_findings_to_author()`，来源标为 `operator-to-author`）。作者回合占用下一个正常 EXEC 轮次，新树照常经过 EXEC 审查和门审，什么都不跳过；备注交付后照 v3.14.0 作为操作者裁定出现在后续审查和门审的提示里。`state.json` 的 `to_author_routes` 记录每次转交（备注编号、原来等待的角色、时间），终端打印一条 NOTE。
- `resume --to-author` 的拒绝（`ValueError`，在 `resume()` 改任何状态之前，`state.json` 不变，提示给出合适的下一条命令；lifecycle off 下 reviewer-commands 块或内置门审提示变了、载入时要保存重新冻结的配置时，先判定拒绝再保存）：没有待交付的 EXEC 备注（提示先 `note --text "<what the author should do>"`）；不在 EXEC（PLAN、FINISH..SECURITY 等阶段提示普通 `resume` 把备注交给它的接收方；DONE 提示 `reject --intent-only` / `reject --expect`；ACCEPTED / CLOSED / REPORTED / ABORTED 提示新开运行）；报告模式；有 active / uncertain 回合、配额重试待处理、或有尚未结算的角色结果（含已保存回执、还没路由的门审结论，旧版本保存的门审结论取最后一条，与 `gate_turn()` 共用 `_pending_legacy_verdict()`；提示先用普通 `resume` 结算）；运行目录里没有已保存的运行（普通 `resume` 在这里会新建运行，`--to-author` 在 `main()` 里直接拒绝，什么都不写）；运行在等 EXEC 审查步骤以外的角色；没有 EXEC 轮次可用或停止规则 HOLD（在轮次上限 HOLD 上提示 `resume --to-author --add-rounds N`，两者可以合用）。普通 `resume` 自己的前置检查（交付待处理、ABORTED、超期、未恢复的工作区、冻结派发或全局配置变化、限流、认证失败等）照旧适用，`--to-author` 不绕过任何一项。`--to-author` 只用于 `resume`（不含 `resume --polish`），其他动作在 `main()` 里直接拒绝（`TO_AUTHOR_ACTION_REFUSAL`）。lifecycle off 时，由门审自己的回合引起的 EXEC HOLD（例如门审结论格式错误）现在也接受 `note --text` / `--file`，这样 `--to-author` 在那里可用；这种情况下普通 `resume` 会重新派发门审，备注只在门审 FAIL 后的作者回合送达（PASS 则运行到 DONE，备注未交付，由 `reject` 送达），备注的接收方说明写明这一点。其他等待门审的 lifecycle off HOLD（例如门审之前的测试证据 HOLD）照旧拒绝备注。
- 测试：`paired_session/fake_cli.py` 会回答 `login status` / `auth status`（默认已登录；`FAKE_LOGGED_OUT=codex,claude` 让对应供应商登出，`FAKE_LOGIN_STATUS_LOG` 记录每次调用的供应商和 `CODEX_HOME`），所以 `test_real_coordinator.py` 的假 CLI 包装不用改；不会回答的桩程序和别的测试替身得到 unknown，照常放行。新增 `paired_session/test_v319.py`：新 `run` 在 codex / claude 登出时拒绝且不建运行目录、工作区不变；登录时每个供应商查一次、codex 用的是运行的 `CODEX_HOME`；未派发的供应商不查；`resume` / `reject` 拒绝时 `state.json` 和 `progress.jsonl` 字节不变，status / note / `--intent-only` 不查，登录恢复后同一条命令继续；已结束运行的 `resume` 不查；`cli_login_state()` 对各种输出（旧 CLI、桩程序、零退出、垃圾输出、超时、CLI 不存在、gemini）的判定；`resume --to-author` 在 lifecycle off / on 两条路线上让作者先跑（备注正文在作者提示里，之后是审查和门审，`exec_rounds` 加一）；轮次上限时拒绝并提示 `--add-rounds`，合用后通过；无备注、uncertain、配额等待、交付待处理、DONE、ACCEPTED、PLAN、其他等待角色、FINISH 阶段 HOLD、非 resume 动作的拒绝都不改状态。第二轮评审后补充：门审 FAIL 回执已保存但未路由时 `--to-author` 拒绝、普通 `resume` 结算该 FAIL 且不再派发门审；reviewer 待结算结果同样拒绝；不存在的运行上 `resume --to-author` 不建 `state.json`；新 `run` 的程序绑定问题与登录状态无关；lifecycle off 下改了 reviewer-commands 块的运行被登录拒绝时 `state.json` / `progress.jsonl` 字节不变；以工作区相对路径绑定的 codex 在别的当前目录下 `resume` 时检查的是绑定的程序；codex 只提到短语的诊断信息算 unknown；lifecycle off 门审 HOLD 上备注加 `--to-author` 能走通；作者回合输出的树就是之后 EXEC 审查和门审看到的树（含从门审 HOLD 转交）。第三轮评审后补充（修改前都失败）：lifecycle off 下改了 reviewer-commands 块时被拒绝的 `resume --to-author` 不保存重新冻结、`state.json` 字节不变，之后普通 `resume` 记录新块；已 DONE 的运行上重发 `run` 在登出时仍得到 DONE、不查询登录、`state.json` 不变；`test_gate_once.py` 的 v3.8.6 第二条门审结论保存后未路由的 fixture 抽成 `second_verdict_fixture()`，新增该状态下 `resume --to-author` 拒绝且 `state.json` 不变的用例。没有修改或删除已有断言；`tests/skills/contracts/review-loop.json` 中钉住的版本号随版本改为 3.19.0，没有其他 lint 合同改动。
- 文档：README 的 Run control 增加 `resume --to-author` 一条和登录预检一段；`paired_session/README.md` 在 FIELD-7 的 `CODEX_HOME` 说明后补登录预检，在 `--add-rounds` 之前补 `--to-author`；`docs/protocol/paired-session-entry.md` 的 HOLD 规则补 `--to-author` 与 `REFUSED: login pre-flight:` 的处理。

### v3.18.5：协调器的 git 调用变少：.gitignore 覆盖检查一次批量查询，过滤驱动查询在一次复合操作内按工作区只做一次；测试用的假 CLI 包装少起一个解释器（WI-SPEED）

- 提速（12-01 剖析，负载约 17，10 核）：一个 lifecycle-on 测试 1942 次 git 调用，24.5 秒中 17.6 秒在 git 里；其中约一半是每次工作区 git 调用前都要跑的 `git config --get-regexp ^filter...`（G1 过滤驱动查询，`candidate_tree._filter_overrides`），另有 146-171 次来自 `security_preflight.ignore_coverage`（每个样本一次 `check-ignore`，每个命中样本再三次 tracked / clean 检查，lifecycle-on 运行里跑两次）。
- (1) `ignore_coverage`：全部样本走一次 `git check-ignore --verbose --non-matching --no-index --stdin`，每个样本得到的行与原来单样本调用打印的那行相同（不匹配的 `::\t<path>` 行当作原来的空输出），再用原来的解析逻辑判断；同一个 `.gitignore` 的 tracked 且与 HEAD 一致的检查（`ls-files` + 两次 `diff`）在一次调用内只做一次。结果与 v3.18.4 逐样本的逻辑完全相同（包括否定规则、嵌套 `.gitignore`、目录规则、info/exclude、模式中含 `:` 时不算覆盖等原有行为）；git 调用从每次几十到一百多次降为 1 + 每个命中的 `.gitignore` 3 次。`delivery_scope.git` 增加可选的 `input` 参数。
- (1) 补充（审查第 1 轮）：批量输出只按 git 的记录分隔符 `\n` 切分，每条记录再按原来单样本解析的方式取 `splitlines()[0]`，所以 `.gitignore` 规则里含 U+2028 等 Unicode 行分隔符时结果与原来相同（原来是"未覆盖"，第一版批量改动会报 ScanError）；样本含换行或以 `"` 开头（`--stdin` 不能无损表示）、或返回行数与样本数不符时，退回原来的逐样本调用。样本是代码中固定的常量，正常情况下总走批量。
- (2) 过滤驱动查询：新增 `candidate_tree.filter_scope()`（contextvar），只在一次复合操作内按解析后的工作区路径缓存查询结果；`readonly_guard.capture` / `state` / `marks`、`_git_control_state`、`git_snapshot` 和 `materialize_review_context` 在这个范围内运行（`in_filter_scope`），嵌套时沿用外层。这些操作都是协调器自己的同步 git 调用，期间没有角色进程在跑，范围也不跨回合；范围外的调用和以前一样每次都查询。所以一个回合（或两次操作之间）配置的过滤驱动，下一次操作照样读到并置空，G1 的含义不变。
- (3) 只改测试：`test_real_coordinator.py` 的 fake-codex 包装和 fake-claude 包装（权限探针以外的回合，即不改写输出时）在同一进程里用 `runpy` 运行 `fake_cli.py`，不再另起解释器；fake-claude 的权限探针回合要改写输出，仍用子进程。
- (3) 补充（审查第 1 轮）：fake-claude 包装在进程内运行时先把 stdout / stderr 收进缓冲区，结束后一次写出，和原来 `capture_output` 子进程一样，回合挂住或超时前不会让协调器读到半截输出（`FAKE_STREAM_TWO_USAGE_THEN_HANG`）；退出码照原样传回。
- 测量（同一台机器，单个测试前台运行，stdin 关闭）：lifecycle-off（`test_rounds_threshold` 的 category_other 用例）git 调用 187 → 140，3.99 → 3.35 秒（负载 22 → 37）；lifecycle-on review-only（`test_v317fb` 的 `test_review_only_default_accept_reports_only_the_skip_reason`）1942 → 1090（-44%），25.2 → 16.1 秒（-36%，负载 22 → 34）；EXEC 拆分（`test_wi_round_split` 的 `test_exec_split_at_the_cap_accepts_a_current_operator_record_over_a_sandbox_failure`）1555 → 1105（-29%），33.1 → 18.0 秒（负载 22-26 → 31-34）。
- 测试：新增 `tests/security_preflight_ignore_batch_test.py`（内联一份 v3.18.4 逐样本逻辑，在含 tracked 却被忽略、未跟踪被忽略、否定、嵌套且 dirty 的 `.gitignore`、目录规则、info/exclude、未匹配样本的仓库上，三种 owned `.gitignore` 组合下与新逻辑结果相等；另断言 fixture 覆盖各分支，git 调用中 `check-ignore` 只有 1 次、总数不超过 1 + 3 × 5 且少于旧逻辑）；新增 `paired_session/test_filter_scope.py`（无范围时每次查询；一个范围内每个工作区只查询一次、嵌套沿用、范围结束后恢复每次查询；五个复合操作各查询一次；两次操作之间配置的过滤驱动由下一次操作置空，`git add -A` 不运行它，普通 git 作对照会运行；把缓存改成不随范围结束的变体时该用例失败）。G1 的已有用例（`test_pr1_fixes.py` 的 `FilterDriverTests`）未改动并通过。没有修改已有断言；`tests/skills/contracts/review-loop.json` 中钉住的版本号随版本改为 3.18.5，这次没有其他 lint 合同改动。
- 测试（审查第 1 轮）：`tests/security_preflight_ignore_batch_test.py` 新增 U+2028 规则与新旧逻辑相等的用例、不能无损表示的样本走逐样本调用的用例（修改前都失败）；新增 `paired_session/test_fake_wrappers.py`：挂住的回合在包装进程存活时读不到任何输出（修改前失败），正常回合输出和退出码照原样回放。

### v3.18.4：除 attach-verification（及保留原提示的 note / reject）外，带 `--note` 的命令直接拒绝并指向 `note --text`；Claude 作者回合期间别的进程改了 `~/.claude/settings.json` 或插件记录时，沙箱开着的作者回合照只读回合的规则保留（WI-V3184）

- 修复（现场：gg-pipeline ft-replay WI-434）：HOLD 后操作者用 `resume --note '<text>'` 补充说明，命令照常接受，说明却被静默丢掉：`--note` 是 attach-verification 的参数，操作者说明要先用 `note --text`（或 `--file`）记下再 `resume`。现在 `main()` 在解析参数后、任何租约或状态写入之前，对 attach-verification、note、reject 以外带 `--note` 的命令（`resume`、`status` 等）一律拒绝："REFUSED: --note is for attach-verification; to pass operator context, run note --text "<context>" (or --file <path>) first, then resume"（`NOTE_ARG_REFUSAL`），`state.json` 不变。`note` / `reject` 保留 V325-NOTE 原有提示（"--note is for attach-verification, so use --text"），attach-verification 的 `--note` 不变。
- 修复（同一运行 WI-434）：PLAN 第 1 轮的 Claude 作者回合跑了 12542 秒，正常结束后 HOLD "claude turn changed global config: claude_settings, claude_plugins"；改动来自机器上的别的进程（`~/.claude/settings.json` 在 01:34:53、`installed_plugins.json` 在 01:21:27 被改），只能 `resume` 重跑整个回合。V325-CFG（v3.2.4，v3.8.2 扩展到插件记录）只对只读的 reviewer / shadow / gate 回合保留，理由是它们写不了这两个文件。Claude 作者同样写不了：它的 Edit/Write 规则拒绝 `Edit(~/.claude/**)`（`_claude_author_edit_rules`），Bash 沙箱只能写工作区和 `extra_writable_roots`。现在新增 `_claude_author_cannot_write_claude_home()`：作者的 Claude Bash 沙箱开着（不是原生 Windows，WI-WIN D1 那里没有沙箱），且没有 `extra_writable_roots` 条目等于、位于或包含 `~/.claude` 时为真；此时 Claude 作者类回合（含写手）与只读回合走同一分支：只有 `claude_settings` / `claude_plugins` 的 `unexpected-content-change`、不是正常插件更新、回合没有作废、没有改动忽略路径，就记 `concurrent_settings_change` / `concurrent_plugins_change`，打印 NOTE（"…changed during the author turn; the author's edit rules deny ~/.claude and its Bash sandbox cannot write there, so the turn is kept…"），回合保留，下一回合重新取基线。原生 Windows、`~/.claude` 在额外可写根里、Codex / gemini 作者、其他全局文件和其他任何发现仍 HOLD。
- 修复（同一项，可写路径比较）：额外可写根与 `~/.claude` 的重叠按文件系统身份（`os.path.samefile`，路径不存在时按不区分大小写的字符串）比较，大小写不同的写法（APFS 默认不区分大小写）也算重叠，仍 HOLD；`test_v325_cfg` 的判断函数用例加了 `.CLAUDE` / `.Claude/plugins` 两种写法（修改前失败）。快照会跟随文件符号链接读取，所以判断也看解析后的 `~/.claude/settings.json` 和 `~/.claude/plugins/installed_plugins.json` 实际位置：作者当前工作区（本回合实际使用的工作区）或任一额外可写根等于或包含其中任一目标时为假，仍 HOLD（例如 `settings.json` 链接到工作区里的文件，或链接到列为额外可写根的 dotfiles 仓库）；`test_v325_cfg` 新增 `test_the_author_keep_needs_the_resolved_config_files_outside_the_writable_roots`（修改前失败）。托管策略关闭沙箱文件系统隔离的情况不检测（威胁模型：作者不会故意写全局配置；本机没有托管策略），记入 BACKLOG。
- 文档：`paired_session/docs/efficient-mode.md` 的 V325-CFG 条目中 "Author and writer turns … still hold" 已不正确，改为说明 v3.18.4 对 Claude 作者类回合的保留条件和仍 HOLD 的情况；没有 lint 合同钉住改动的句子。
- 测试：`paired_session/test_v325_note.py` 新增 `test_note_flag_on_another_action_is_refused_with_the_note_pointer`（`resume --note`、`status --note` 拒绝并给出指引，`state.json` 字节不变）；`paired_session/test_v325_cfg.py` 新增 `test_an_author_turn_holds_when_the_claude_home_is_an_extra_writable_root`（profile 把 `~/.claude` 列为额外可写根时仍 HOLD 并带 `GLOBAL_CONFIG_HINT`）、`test_an_author_turn_holds_on_native_windows_without_the_bash_sandbox`（按 WI-WIN 测试的方式以 `IS_WINDOWS` 构造作者沙箱设置，仍 HOLD）和 `test_the_author_keep_needs_the_sandbox_and_a_claude_home_outside_the_extra_roots`（额外根为 `~/.claude`、其子目录或 home 本身时为假，无关目录为真，Windows 为假）。Codex 作者改 `codex_config` 仍 HOLD 由已有的 `test_field22.py` 覆盖。修改前新用例和下面两个改写的用例都失败。有意修改的断言（正是这次修复的行为）：`test_v325_cfg.py` 的 `test_an_author_turn_still_holds_with_the_hint` 和 `test_an_author_turn_with_settings_and_registry_changes_still_holds` 改为 `test_a_sandboxed_claude_author_turn_is_kept_and_records_the_change` 和 `test_a_sandboxed_claude_author_turn_with_settings_and_registry_changes_is_kept`（DONE、一次作者回合、NOTE 写 author、记录 concurrent 改动）；`test_field21.py` 的 `test_an_abnormal_change_stays_a_hard_finding_in_efficient_mode` 改为 `test_an_abnormal_change_is_no_plugin_update_and_keeps_a_sandboxed_author_as_a_concurrent_change`（异常的插件记录改动仍不算正常更新：没有 `plugin_update` / `next_turn_registry`，改为记 `concurrent_plugins_change` 并保留回合）。其余断言没有改动；`tests/skills/contracts/review-loop.json` 中钉住的版本号随版本改为 3.18.4，这次没有其他 lint 合同改动。

### v3.18.3：EXEC 第 5 轮自动拆分时，本树当前有效的通过 attach-verification 记录可以抵消角色沙箱里的测试失败；缩减 PLAN 的 transfer_ids 可以为空，每种无效形态各自给出 HOLD 原因；resume 时只是少了被拒绝的凭据环境变量名，就重新绑定冻结的角色派发并继续（WI-V3183）

- 修复（现场：token-meter 运行 3b44c551，EXEC 第 5 轮，seq 126-141，v3.18.2）：到 EXEC 轮次上限时，未关闭的阻断 shadow 行走自动 EXEC 拆分。拆分前，审查员驱动的拆分检查审查员和 shadow 最近一次已结束的配置测试观察（`_exec_split_lacks_shadow_proof`），门审驱动的拆分检查审查员、门审和 shadow 的；这些检查都不看本树当前有效、通过的操作者 `attach-verification` 记录。现场 shadow 在沙箱里跑了两次 pytest（先 exit 0，后 exit 1：与共享的测试服务集群冲突），同一棵树（b0d380...）已有主机上的 V001（886 passed），运行仍以 TEST_EVIDENCE_HOLD 结束，且每次 resume 都派出新的 shadow，又一次 HOLD。这与项目规则（CLAUDE.md "Configured-test evidence"：本树当前、完整、通过的 attach-verification 记录提供证明并抵消只在沙箱中出现的失败）不符。问题从 a92f0e8（11-24，拆分的这些否决条件首次加入）就有，835228f（同日）把 shadow 检查扩展到门审驱动的拆分；不是 v3.18.2 引入的。
- 修复：新增 `_exec_split_test_failed(tree, *answers)`：所列角色最近一次沙箱测试失败，且 `_operator_test_record(tree)` 没有返回本树当前有效的通过记录时才算失败。审查员驱动的拆分（审查员和 shadow）与门审驱动的拆分（审查员、门审和 shadow）都改用它。没有这样的记录（没有、已作废或属于另一棵树）时行为不变。其他条件都保留：树已变的检查、`tested` / `_test_proof`、审查员的 `self_run_evidence`，以及 shadow 开启时 shadow 自己的 `self_run_evidence` 和 `reviewed_snapshot == tree`。R5 路径和 `_test_failure_findings` 本来就认这条记录，没有改动。
- 文档：`paired_session/README.md` 中 "can ship at round five when tree, test, independence, shadow and lifecycle checks pass" 仍然正确，没有改动；没有 lint 合同钉住改动的句子。
- 测试：`paired_session/test_wi_round_split.py` 新增 `test_exec_split_at_the_cap_accepts_a_current_operator_record_over_a_sandbox_failure`（第 5 轮 shadow（审查员驱动的拆分，门审关）或门审（门审驱动的拆分）在复用的通过结果之后自己在沙箱里重跑配置测试并失败，随后操作者为本树附上通过记录：运行拆分并到 DONE，记录仍为 current）和 `test_exec_split_without_a_current_record_or_shadow_proof_still_holds`（记录属于另一棵树时，shadow 的沙箱失败仍 TEST_EVIDENCE_HOLD；有本树记录但 shadow 没有 `self_run_evidence` 时仍 TEST_EVIDENCE_HOLD）。前一个用例在 v3.18.2 上两个子用例都失败（TEST_EVIDENCE_HOLD），后一个在修改前后都通过。没有修改已有断言；`tests/skills/contracts/review-loop.json` 中钉住的版本号随版本改为 3.18.3，这次没有其他 lint 合同改动。
- 修复（现场：compass 运行 a288b6cd 和 3c466545，v3.18.2，2/2 次）：缩减 PLAN 作者任务写的是"每个未关闭的阻断项要么转出、要么在保留的草案中改正"，但 `_record_reduced_plan` 要求 `transfer_ids` 非空且与 `blocker_ids` 有交集。作者改正了全部阻断项、只把与发现无关的范围放进 `deferred_scope`（`transfer_ids` 为 `[]`）时，运行总是 "Reduced PLAN HOLD: invalid retained work item, plan, or transfer mapping"，到不了缩减审查。现在 `transfer_ids` 可以是空列表（字段必须写出：省略该字段不算"全部改正"，HOLD "transfer_ids is missing"）；非空时各项仍须是不重复的字符串，且属于未关闭、可转出的 PLAN 发现；"必须与 blocker_ids 有交集" 这条去掉。被改正而非转出的阻断项仍列在缩减审查员的未关闭账本里，由审查员处理；批准后的拆分记录 `ids` 为空。`retained_workitem` 的 Acceptance criteria、`body` 和 `deferred_scope` 仍是必填。
- 修复：每种无效形态各自给出 HOLD 原因（仍以 "Reduced PLAN HOLD: " 开头、带原有的出路说明）："invalid reduced plan: transfer_ids is missing" / "transfer_ids is not a list of strings" / "transfer_ids repeats an ID" / "transfer_ids names IDs that are not open transferable PLAN findings: …" / "deferred_scope is empty" / "the reduced plan body is empty" / "retained_workitem has no non-empty \"## Acceptance criteria\" section"。作者任务补一句 "transfer_ids may be empty when the retained draft corrects every blocker"。已核对空列表的下游读取方：`_proposed_plan_ids`（空集）、`_reviewer_open_findings` 与缩减审查的 `deferred` / `blocking`（阻断项不再被排除，照常处置）、批准时的 `_record_round_split`（`rows` 为空，backlog 行照常写入）、`review_report` 的后续工作项小节和 `_transferred_scope_lines`（按 `ids` / `scope` 读取，空列表无影响）。
- 测试：`paired_session/test_wi_round_split.py` 新增 `test_reduced_plan_with_every_blocker_corrected_reaches_the_review`（`transfer_ids` 为 `[]`：缩减审查批准时到 DONE、拆分 `ids` 为 `[]`；阻断时照旧 Reduced PLAN HOLD）和 `test_reduced_plan_invalid_shapes_hold_with_their_own_reason`（缺字段、非列表、非字符串项、重复、未知 ID、空 deferred_scope、空 body、缺 Acceptance criteria 各自的原因）；两者在 1c1aa5e 上全部子用例失败（旧的通用 HOLD 原因）。`paired_session/fake_cli.py` 新增 `FAKE_REDUCED_TRANSFER_IDS`、`FAKE_REDUCED_DEFERRED_SCOPE`、`FAKE_REDUCED_BODY`。有意修改的断言：`test_reduced_plan_no_core_or_invalid_scope` 的 `invalid` 子用例从 "invalid retained work item" 改为新的 Acceptance criteria 原因。没有文档句子变错，没有 lint 合同钉住改动的句子。
- 修复（现场：range-build-tool 的 Windows 运行 f77fb3d2，3.8.x；3.18.2 中代码相同）：冻结的角色派发清单含 Claude 沙箱的 `credentials.envVars`，即运行开始时存在的秘密环境变量名，全部为 "deny"。主机重启后其中一个名字（CLAUDE_CODE_OAUTH_SCOPES）不在了，resume 就 HOLD："frozen role dispatch changed; credential env-var names added: none; removed: …; restore the environment"，操作者只能导出一个占位的秘密变量才能继续。这个列表只用于拒绝，不在的名字到不了角色。现在 `_verify_frozen_role_dispatch` 在保存的清单完整、换回保存的名字集合后与当前清单完全相同（原有的 `restored == saved` 比较，摘要一致），且只是少了名字、没有新增时，把冻结清单和摘要改为当前的，打印一行 "NOTE: denied credential env-var names are gone since the run started (removed: …); rebound the frozen role dispatch; a removed name cannot reach a role"，然后继续。新增了名字时仍 HOLD 并提示恢复环境（unset 新名字）：原生 Windows 上没有 Claude Bash 沙箱，新名字拒绝不了（Sol R2）。其他任何漂移仍 HOLD "frozen role dispatch changed; abort or start a new run"；v3.5.x 保存的运行（经 v3.6.0 沙箱迁移比较）名字变了时仍给出原来的 "restore the environment" 提示。切换供应商时对未切换槽位的检查（`_check_unswitched_slots`）不变，仍要求恢复环境：切换保留未切换角色的旧槽位（旧名字集合）、只重建被切换的槽位，若在那里接受，清单会混有两套名字，下一次派发的核对会落到通用的 "abort or start a new run"；恢复环境完成切换后，之后的名字变化由上面的重新绑定处理。
- 测试：`paired_session/test_v317fb.py` 新增 `test_credential_env_names_change_is_rebound_with_a_note`（AC9：被拒绝的名字在开始后去掉，resume 运行到 DONE，恰好一行 NOTE，重新绑定的清单拒绝的名字正是现在存在的那些，摘要与清单一致，值不出现在输出和运行目录中，修改前 HOLD；新增一个名字时仍 HOLD 并提示 unset，清单不变）和 `test_credential_env_names_change_with_another_drift_still_holds`（AC10：名字变化同时作者模型也变了，仍 HOLD "frozen role dispatch changed; abort or start a new run"，不打印 NOTE，清单不变）。有意修改的断言：`test_credential_env_names_hint_and_restore`（断言名字变化 HOLD 并提示恢复环境）由上面的 AC9 用例取代。`test_rvw.py` 的 v3.5.3 升级用例和 `test_wi_switch.py` 的切换用例不变。没有文档句子变错，没有 lint 合同钉住改动的句子。

### v3.18.2：Gemini 503 UNAVAILABLE / "The model is overloaded" 算作暂时性错误；v3.18.0 运行保留开始时的 agy 路径；程序快照失败时不丢 gemini_bin 绑定；合并的重复 backlog 行取 P1（WI-V3182）

- 修复（BACKLOG v3.16.1 备注）：`TRANSIENT_PROVIDER_RE` 只认 Codex 的 "Selected model is at capacity" 和 Anthropic 的 `overloaded_error` / 529，不认 Gemini 的过载措辞，gemini 回合遇到 503 时直接 HOLD，不会自动重试一次。现在还认：同一条诊断里的 503 与大写 `UNAVAILABLE`，即 agy 日志行 `UNAVAILABLE (code 503)`，或同一个 JSON 对象里的 `"code": 503` 和 `"status": "UNAVAILABLE"`（两种顺序都算，中间不能有别的 `{` / `}`，可以跨行，所以多行 JSON 错误体也算），以及 "The model is overloaded"。不同行或不同对象里各自出现的 503 和 `UNAVAILABLE` 不算。错误文本中只要有明确的认证或权限失败（`unauthorized (401)`、`UNAUTHENTICATED`、`PERMISSION_DENIED`、`(code 401)` / `(code 403)`、`"code": 401` / `"code": 403`），就不算暂时性，即使同时还有 503 诊断。措辞来自真实 agy 记录（`~/.gemini/antigravity-cli/log/cli-20261126_164852.log:336-344`，一次遥测调用的 503，不是模型回合）：JSON 错误体 `{"error": {"code": 503, "message": "The service is currently unavailable.", "status": "UNAVAILABLE"}}` 和日志行 `UNAVAILABLE (code 503): The service is currently unavailable.`；"The model is overloaded. Please try again later." 是 Gemini 文档中的模型过载消息，没有实际记录。单独的 503 或单独的 `UNAVAILABLE` 不算。`classify_transient_failure` 另把整段 stderr（不只是逐行）和 agy 结果中字典形式的 `error` 的顶层字段（JSON 文本，数字 `code` 才能和 `status` 一起匹配；嵌套的 `details` 不读）交给这个正则。gemini 回合只在 agy 以非零码退出时走暂时性判断，这一点不变（退出码 0 加 `ERROR` 仍直接 HOLD）。
- 修复（BACKLOG v3.18.1 备注）：(1) v3.18.0 及更早版本保存的运行，若从开始就有 gemini 门审并给了自定义 `--gemini-bin`，状态里没有 `gemini_bin` 记录、也没有冻结 gemini 槽位或换到 gemini 的记录行，第一次不带 `--gemini-bin` 的 resume 就丢了路径；`_saved_gemini_bin` 现在最后再取冻结的 `operator_programs['gemini_bin']['path']`。(2) `_program_state` 在程序快照失败（例如工作区 profile 选了程序，快照为空）时也把冻结的 `gemini_bin` 绑定去掉，即使仍有角色使用 gemini；现在只在快照成功或已没有角色使用 gemini 时去掉。
- 修复（BACKLOG v3.17.1 备注）：`add_run_backlog` 合并重复行时保留第一行的优先级，后来的 P1（需要所有者决定）重复行在 accept 时落到 `## P2`。现在被合并进来的行是 P1 时，保留的行改为 P1，运行目录的 backlog.md 随之重写（行首 `[P1]`），accept 时写在 `## P1` 下；之后的非 P1 重复行不会把它降回去。
- 文档：`paired_session/README.md` 中暂时性错误的举例加上 "Gemini's 503 `UNAVAILABLE` or "The model is overloaded""；没有 lint 合同钉住这句话。
- 测试：`paired_session/test_v327_retry.py` 新增 `test_gemini_503_unavailable_and_model_overloaded_are_transient`（真实记录的多行 JSON 和日志行，从 stderr 或 agy 结果的字符串、字典 `error` 进来都算；文档中的过载消息也算；反例：单独的 503、单独的 `UNAVAILABLE`、两者相距 200 个字符、`5030`、只有 503 或只有 `UNAVAILABLE` 的字典、有 `denied_actions` 的结果、退出码 0）和 `test_an_incidental_503_does_not_make_an_auth_failure_or_an_unrelated_line_transient`（审查复现：`details` 里嵌着先前 503 `UNAVAILABLE` 的 401 `UNAUTHENTICATED` / 403 `PERMISSION_DENIED`，从 stderr、字典和字符串 `error` 进来都不算；503 日志行后跟 401 日志行不算；一行有 503、下一行有无关的 `UNAVAILABLE` 不算；503 和 `UNAVAILABLE` 分在不同对象不算）；`paired_session/test_gemini_vendor.py` 新增 `test_agy_503_unavailable_retries_once`（假 agy 用字典和日志行两种形式报 503，重试一次后 DONE，失败的回合记 `transient` 且不计调用预算）和 `test_agy_401_with_a_nested_503_holds_without_retry`（只调用一次就 HOLD，计入调用预算）；`paired_session/test_wi_switch.py` 新增 `test_a_v3180_state_keeps_the_agy_path_bound_at_run_start`（gemini 门审带自定义 `--gemini-bin` quota HOLD 后，去掉状态中的 `gemini_bin` 和 `role_resume_changes` 模拟 v3.18.0 状态，PATH 上没有 agy、不带 `--gemini-bin` 的 resume 用冻结路径运行到 DONE）和 `test_a_failed_program_snapshot_keeps_the_agy_binding_while_a_role_runs_gemini`；`paired_session/test_wi_postgate.py` 新增 `test_a_merged_p1_duplicate_promotes_the_kept_row_to_p1`。这些用例在 v3.18.1 上失败。没有修改已有断言；`tests/skills/contracts/review-loop.json` 中钉住的版本号随版本改为 3.18.2，这次没有其他 lint 合同改动。

### v3.18.1：运行的 agy 路径在仍有角色使用 gemini 时一直保存；不再有角色使用 gemini 时不再要求 agy（WI-AGYBIN）

- 修复（v3.18.0 自检运行的审查意见）：`_saved_gemini_bin` 只从冻结的 gemini 作者或审查员槽位、或者换到 gemini 且带 `gemini_bin` 的 `role_resume_changes` 行取回 agy 路径，所以：(1) 开始时有 gemini 角色、给了非默认 `--gemini-bin` 的运行，把这个角色换走之后，冻结的 `operator_programs` 仍要求 `gemini_bin`，保存的路径却丢了，之后不带 `--gemini-bin` 的命令回落到默认的 `agy`：PATH 上没有 agy 时 HOLD（"operator program or PATH changed since run start (changed: gemini_bin …)"），有 agy 时重新冻结并打印同样的程序变更 NOTE；(2) 运行开始时就配置的 gemini 门审（门审没有槽位），以及唯一的冻结 gemini 槽位被换走而门审仍是 gemini 时，同样丢失路径；(3) 之后某次 resume 显式给出的新 `--gemini-bin` 不保存，下一条不带参数的命令又回到旧路径；(4) 冻结的 gemini 作者或审查员槽位固定了路径时，NOTE 仍写 "(pass --gemini-bin to change it)"，而传别的路径并不能改。
- 修复：运行绑定 agy 时把实际使用的路径记在状态的 `gemini_bin`：新运行有 gemini 角色时、resume 换到 gemini 时，以及每次程序绑定通过且绑定了 `gemini_bin` 时（包括 resume 时显式给出并被接受的新 `--gemini-bin`）。`_saved_gemini_bin` 在 `--lifecycle-mode on` 的运行中先取冻结的 gemini 槽位（派发前核对冻结槽位，所以它固定路径），再取这条记录；`--lifecycle-mode off` 的运行不核对冻结槽位，所以先取这条记录（之后 resume 显式给出并被接受的 `--gemini-bin` 优先于槽位里的旧路径），槽位只在没有记录的旧状态中兜底；最后取换到 gemini 的记录行（v3.18.0 保存的运行）。lifecycle off 的运行切换供应商时，未切换的 gemini 槽位与当前环境比较时不比较 agy 路径（该路径由程序绑定决定），不会因槽位里的旧路径拒绝切换。只有在本条命令的供应商参数生效后仍有角色使用 gemini 时，才沿用保存的路径并打印 NOTE；路径来自冻结槽位（只有 lifecycle on 的运行）时 NOTE 改为 "NOTE: using the saved --gemini-bin … (fixed while the frozen gemini <slot> slot uses it)"，门审等其他情况仍是 "(pass --gemini-bin to change it)"。`gemini_bin` 程序绑定只在有角色使用 gemini 时要求（不再因运行冻结过它而要求）；最后一个 gemini 角色被换走后，下一次派发把它从冻结的 `operator_programs` 中静默去掉，不打印程序变更 NOTE，也不再需要 agy。从没用过 gemini 的运行行为不变。
- 文档：README.md 和 `paired_session/README.md` 中关于 `--gemini-bin` 的句子（"later resumes keep that path"、"later commands without the flag use the saved path, with a NOTE"）仍然正确，没有改动；没有 lint 合同钉住改动的句子。
- 测试：`paired_session/test_wi_switch.py` 新增 `test_a_switch_away_from_gemini_drops_the_agy_binding`（gemini 审查员带自定义 `--gemini-bin` 开始，quota HOLD 后换到 claude，再一次不带 `--gemini-bin`、PATH 上没有 agy 的 resume 运行到 DONE，输出不提 `--gemini-bin`，`operator_programs` 不再有 `gemini_bin`）、`test_a_gemini_gate_from_run_start_keeps_the_agy_path`（运行开始时配置的 gemini 门审，三种开始方式：没有任何回合就 HOLD、quota HOLD、唯一的 gemini 审查员槽位被换到 claude 而门审仍是 gemini；不带 `--gemini-bin` 的 resume 用保存的路径运行到 DONE 并打印 "(pass --gemini-bin to change it)" NOTE）、`test_an_explicit_gemini_bin_on_resume_wins_and_is_kept`（resume 显式给出另一个 agy 路径时不打印沿用 NOTE，之后 `accept --intent-only` 的 NOTE 写的是新路径）和 `test_a_lifecycle_off_run_keeps_a_later_gemini_bin_over_the_frozen_slot`（`--lifecycle-mode off` 的运行以 gemini 审查员和旧 agy 路径开始，resume 显式给出新路径并用它派发后再次 quota HOLD，删掉旧路径，再一次只切换门审到 gemini、不带 `--gemini-bin` 的 resume 运行到 DONE，NOTE 写新路径和 "(pass --gemini-bin to change it)"，不出现 "fixed while" 或 `changed: gemini_bin`，之后 `accept --intent-only` 的 NOTE 仍写新路径）。这四个用例都把 PATH 上的 agy 去掉，不会调用真实 CLI。有意修改的断言：`test_a_plain_resume_after_a_switch_to_gemini_keeps_the_agy_path` 中审查员子用例的 NOTE 从 "(pass --gemini-bin to change it)" 改为 "(fixed while the frozen gemini reviewer slot uses it)"（正是第 4 点修复的行为），门审子用例不变。其余断言没有改动；`tests/skills/contracts/review-loop.json` 中钉住的版本号随版本改为 3.18.1，这次没有其他 lint 合同改动。

### v3.18.0：HOLD 时 resume 可以把作者、审查员或门审换到另一个供应商，运行原地继续（WI-SWITCH）

- 新功能（现场）：token-meter 运行 dd704b59 在 EXEC 第 5 轮遇到 Codex `rate_limited` HOLD（72 次调用已用 49 次），以前只能 abort 再开新运行，轮次历史和账本都丢掉。现在 `resume --<role>-vendor VENDOR --<role>-model MODEL`（`codex`、`claude` 或 `gemini`，gemini 另加 `--gemini-bin PATH`）把该角色换到另一个供应商：阶段、轮次计数、账本（未关闭、已关闭、已撤回的行）、`invocations_used`、回合、证据和工作区都保留，只重建该角色在冻结派发清单中的槽位（作者；审查员和 shadow；门审没有槽位，只改配置），`role_flags_sha256` 和清单摘要随之刷新，`agents/*.md` 正文摘要不变。没有新子命令，沿用已有的按角色 resume 参数。
  - 条件：运行处于 HOLD，或 quota 等待被 `stop` 中断（ACTIVE、保存着 `rate_limit_wait`、没有进行中的回合）；必须显式给出新供应商的 `--<role>-model`（resume 不套用供应商默认模型）；供应商必须来自命令行，工作区可写 profile 里的供应商键照旧拒绝；模型按新供应商核对（"does not belong to the claude vendor"），换供应商时即使模型 id 与保存的相同也核对，`allowed_models` 照常适用；新供应商的程序绑定必须完整（缺少 agy 在写状态前拒绝）；换到 gemini 时给出的 `--gemini-bin` 记在该供应商行的 `gemini_bin`，之后不带 `--gemini-bin` 的命令沿用已保存的路径（先取冻结槽位里 gemini 的程序路径，否则取最近一次换到 gemini 的记录）并打印 "NOTE: using the saved --gemini-bin … (pass --gemini-bin to change it)"（`--intent-only` 时和其他 NOTE 一样写到 stderr），不再因默认的 `agy` 与冻结槽位不符而 HOLD；新槽位必须能建出来；没有切换的角色保留原槽位，所以它们在当前环境下必须仍与保存的槽位一致（例如作者是 claude 时，凭据类环境变量名与运行开始时不同），否则拒绝，凭据名不同时给出 "restore the environment (unset …; export …) and run the switching resume again"，其他差异给出 "resume from the environment the run started in"，而不是写下一份任何环境都对不上的清单。不满足时拒绝，`state.json` 字节不变；非 HOLD 状态的拒绝保留 "role models are fixed for this run: … differs from the saved run" 前缀并加 "; a vendor switch needs a HOLD"。操作者动作、恢复已有运行的 `run`、`abort` 和 `resume --polish` 仍拒绝供应商变更。切换之后，工作区 profile 若仍写着本运行在 resume 时换掉的那个供应商，之后不带供应商参数的 `accept`、`reject`、`note`、`abort` 和 `resume` 在核对角色设置时保留已保存的供应商并打印 NOTE（"the workspace profile names … which this run switched away from on resume; keeping the saved …"），不再在这一步拒绝；profile 写的是本运行从没用过的供应商时照旧拒绝。这只解决了核对这一步：工作区 profile 只要含有供应商键，程序绑定就照旧拒绝它，所以要派发模型回合的命令（`resume`，以及重新打开运行的 `reject`）仍会在第一个模型回合 HOLD，原因写的是 "operator program or PATH changed since run start (changed: …)"，并不提 profile。要让运行继续派发，先从 profile 删掉这个供应商键。
  - 会话：作者或审查员换供应商与换模型一样开新会话（claude 生成新 session id，codex 和 agy 从第一回合取得线程 id），作者另记 `replacement_author_session`，收到已批准的计划。shadow 跟随审查员。替换后的审查员若已有过评审（PLAN 或 EXEC），提示改为"这是没有线程历史的替换会话，评审历史在未关闭发现账本和下面的计划或 delta 文件里"，原来的模型更换路径也受益。
  - 审计：`role_resume_changes` 每行另记 `hold_reason`（前 300 个字符）；供应商行另记 `slots: {槽位: {old_sha256, new_sha256}}`。另打印一行 `role-switch` 进度，原有的 "resumed with role changes" NOTE 照常。
  - 已保存的 quota 等待若其派发仍指向旧供应商，换供应商时丢弃，不再报 "saved quota retry does not match"。有不确定回合而没有 `--retry-uncertain` 时先结算，切换不生效，NOTE 列出未应用的参数；加 `--retry-uncertain` 后旧供应商的回合归档，切换生效。
  - quota HOLD 的原因末尾加上另一条出路："; or move the <role> to another provider and keep this run: resume --<role>-vendor VENDOR --<role>-model MODEL (--gemini-bin PATH for gemini)"（shadow 写审查员参数；Windows 上再加 " (gemini is macOS-only)"），`status`、进度和打印的 HOLD 行都能看到。Windows 沿用已有的 `windows_refusal`，切换到 gemini 被拒绝。
- 所有者决定（2026-11-27，"按建议"）：Q1 resume 角色变更若新造成审查员或门审与作者同一供应商同一模型，拒绝（"the author and the reviewer would both run …"）；开始时就相同的运行保持原样。Q2 作者换供应商时，默认跟随作者供应商的门审保持原供应商，要换须显式 `--gate-vendor`（`gate_vendor_source` 不变）。Q3 quota 等待被 `stop` 中断时也允许切换，不只是 HOLD。
- 文档：README.md 的运行控制段（"Vendors and the model allowlist stay fixed" 改为 HOLD 时可换供应商）和 quota 等待段；`paired_session/README.md` 的 "Changing role settings or moving an install"（供应商参数、HOLD 条件、新会话、槽位重建、审计字段、独立性规则、`--gemini-bin` 和 gemini 仅限 macOS）和 quota 段；`skills/guide/SKILL.md` 与 `.agents/skills/guide/SKILL.md` 的 resume 设置条目。
- 测试：新增 `paired_session/test_wi_switch.py`（假 CLI）：`test_reviewer_vendor_switch_at_quota_hold_keeps_rounds_and_ledger`（AC1，codex 审查员在 EXEC 被限流，换到 claude 后阶段、轮次、账本、调用计数不变，新 `--session-id`，shadow 也是 claude，运行到 DONE）、`test_reviewer_switch_to_gemini_binds_agy`（AC2，缺 agy 时拒绝且状态字节不变；换到 gemini 后审查员、shadow 和阶段审查都走 agy，`gemini_bin` 带程序 NOTE 绑定）、`test_author_vendor_switch_continues_exec`（AC3）、`test_gate_vendor_switch`（AC4，含已保存的门审裁定不重跑）、`test_vendor_switch_rebuilds_only_that_slot_and_audits`（AC5）、`test_vendor_switch_refusals`（AC6，含换供应商但沿用另一供应商模型 id 时的 "does not belong to the … vendor" 拒绝）、`test_vendor_switch_with_uncertain_turn`（AC7）、`test_vendor_switch_from_stopped_quota_wait`（AC8）、`test_vendor_switch_refuses_when_an_unswitched_claude_slot_drifts`（保留的 claude 槽位在多出一个凭据类环境变量名时，审查员或作者切换在写状态前拒绝并给出 unset 提示，恢复环境后切换成功且下一次派发校验通过）、`test_a_plain_resume_after_a_switch_to_gemini_keeps_the_agy_path`（审查员或门审带 `--gemini-bin` 换到 gemini 后再次 HOLD，不带该参数的 resume 用保存的路径运行到 DONE；`accept --intent-only` 的 NOTE 在 stderr）、`test_profile_naming_the_switched_away_vendor_keeps_the_saved_one`（profile 仍写原供应商时 `note` 和 `resume` 保留已保存的供应商，其中 `resume` 用替身 `drive`，不派发；profile 改写成没用过的供应商时拒绝；删掉 profile 后真实 resume 运行到 DONE；`accept --intent-only` 的 stdout 仍只有意图 JSON，NOTE 在 stderr）；`test_ratelimit.py` 新增 `test_rate_limited_hold_names_the_switch_command`（AC9），`test_winroles.py` 新增 `test_a_resume_switch_to_gemini_is_refused`（AC10）。`test_wi_switch.py` 中的 claude 模型改用 claude 供应商默认模型（`CLAUDE_MODEL`，即假 CLI 报告的模型）和 `claude-sonnet-5-5`（`OTHER_CLAUDE`），不再写死 `claude-opus-5-5`。这些用例在 v3.17.3 上失败（AC10 除外：它钉住已有的 Windows 拒绝）。有意修改的断言：`test_v317fd.py` 的 `test_recognized_limit_keeps_typed_hold` 逐字钉住 quota HOLD 原因，按计划第 7 步在末尾补上作者的切换提示，其余断言没有改动；`tests/skills/contracts/review-loop.json` 中钉住的版本号随版本改为 3.18.0，这次没有其他 lint 合同改动。AC12 真实运行（候选 ecb2f4f，用一个按 codex-cli 额度用尽格式输出的替身 codex 程序，在 PLAN 第 1 轮造出 `rate_limited` HOLD，不调用 Codex）：HOLD 原因写出切换命令；run2 把审查员换到 gemini（gemini-4-neon，agy），run3 换到 claude（claude-opus-5-5），都出现 `role-switch` 行，之后审查员和 shadow 都走新供应商，门审 PASS，DONE 6/25，已 ACCEPTED。Codex 额度用尽，所以没有在 EXEC 阶段用真实 codex 演练，EXEC 轮次中的切换由假 CLI 测试（AC1、AC3）覆盖。发版前的自检运行（v3.17.3，review-only，带完整生命周期）找到并修好了三处切换后的一致性问题（未切换槽位与当前环境不一致、保存的 `--gemini-bin`、profile 仍写原供应商）、两条打到 stdout 的 NOTE，以及换供应商但沿用旧模型 id 时跳过的归属核对。
- 行为变化：Q1 的独立性检查也适用于只改模型的 resume：只改模型而新造成审查员或门审与作者同一供应商同一模型，现在也拒绝（v3.17.3 不拒绝）。

### v3.17.3：声明了 history-scan-subject 的供应商，其名字出现在任意路径组件中都不再算评审历史（WI-SUBJDIR）

- 修复（现场）：token-meter 运行 6b89f0b3（WI-2 "Codex log adapter"）的 work item 声明了 `history-scan-subject: claude codex gemini`，审查员批准计划、仅改写的 PLAN 回合也跑过之后，运行仍 HOLD："approved plan input carries review history (plan: tool-named directory or attribution marker 'codex') ... abort and start a new run"。被标记的是正常的主题内容：`<repo>/.review-loop/codex-homes/<lane>/`、`~/3Cats/*/.review-loop/codex-homes/*`、`tests/fixtures/codex/...`。原因是声明只豁免点目录（`.claude`、`.codex`、`.codex-paired*`、`.gemini`），而裸名扫描和工具路径扫描会把任何含工具名的路径组件当成标记。现在只要一个路径组件紧挨 `/` 或 `\`，且其中出现的工具名全部是已声明的供应商，它在 `plan.md` 和两份 delta 补丁的新增行中就不算标记（`codex-homes/`、`fixtures/codex/`、`.codex-backup/`、`codex_other/`，两者都声明时的 `codex/claude-quota`）。适用范围和点目录豁免相同。照旧拦截：评审归因（"Codex approved"、"GPT/Codex signed off"、`fixtures/codex approved`）、裁决词、发现编号和账本 ID（包括写在这类组件里的 `F042`）、未声明的工具名（只声明 codex 时的 `codex-opus/`、`claude-state/`、`opus-cache/`，指以 `/` 开头的路径和 delta 补丁；plan 散文里位于相对路径开头的 `词/词` 组合沿用 v3.17.2 已有的散文规则，这次不变）。没有 history-scan-subject 声明时行为不变。
- 文档：`REVIEW_HISTORY_GUIDANCE` 中的豁免说明改为 "Allow path components that name only vendors declared as work-item subjects."；README.md 的 History scan subjects 段和 `paired_session/README.md` 的声明说明加上任意路径组件的规则。
- 测试：`paired_session/test_history_scan_subject.py` 新增 `test_declared_vendor_path_components_pass_plan_and_both_delta_views`（现场 plan 的原句，claude 和 gemini 审查员两种运行，plan 扫描、PLAN 批准检查和两份 delta 补丁都不再报标记；在 v3.17.2 上失败）、`test_declared_vendor_path_components_keep_attributions_and_undeclared_tools`（上面的归因、未声明工具和发现编号仍被拦截）和 `test_vendor_path_components_stay_markers_without_declaration`（没有声明时现场路径仍是标记）。有意修改的断言：`test_subject_declaration_boundaries` 中只声明 codex 和 gemini 时的 `~/.codex-backup/sessions` 和 `/opt/codex_other/sessions` 从"仍被拦截"改为"放行"（正是这次修复的行为）；仍被拦截的列表保留 `~/.claude/projects`、`/opt/claude-501/state`（claude 未声明），并新增 `/opt/codex-opus/sessions`。其余断言没有改动；`tests/skills/contracts/review-loop.json` 中钉住的版本号随版本改为 3.17.3，这次没有其他 lint 合同改动。

### v3.17.2：Gemini 审查员的测试退出码在 agy 1.5.18 下读不到；Gemini 审查员改了被忽略路径不再作废结论（WI-AGYEXIT）

- 修复（现场）：agy 1.5.18 在 run_command 输出的状态行前加了 `Created At` / `Completed At` 两行，coordinator 只认第一行是 `Command exited with code N.` 的旧格式，于是读不到退出码，Gemini 审查员跑完配置的测试也被当成"没有观察到完成"，EXEC 批准每次都 HOLD（realrun-gem3，2026-11-26）。现在在 `Command output:` 之前的头部按行查找状态行，命令自己的输出仍然不算。旧格式照常识别。
- 修复（现场）：Gemini 审查类角色（reviewer、shadow、gate、阶段审查和 specialist）只改了 git 忽略路径时，这一轮不再作废、不再 HOLD（token-meter 运行 9cfa1025：审查员跑配置的测试，测试在被忽略的 `.tm_runs/` 下新建又删除条目，回执报 "reviewer changed ignored files in the workspace ... (the verdict is void): .tm_runs"）。和 Codex（v3.6.0 起）、Claude（v3.7.2 起）审查类角色一样，保留的路径记在回执的 `readonly_ignored_kept`。改了被跟踪文件或未忽略的文件照旧撤销并重派一次；控制文件、运行目录和全局配置的检查不变。Gemini 回合因临时性供应商错误失败、但改过被忽略路径时，仍算做过工作，不重试（和以前一样）。
- 文档：README.md 的安全模式段和 Gemini 段、`paired_session/README.md`、`paired_session/docs/efficient-mode.md` 改为被忽略路径对 Gemini 审查类角色同样放行；README.md 的 Gemini 段新增一句：agy 沙箱拒绝 unix socket 连接，Gemini 审查员跑不了需要通过 socket 连接主机数据库的测试，这类测试用 `attach-verification` 记录。
- 测试：`paired_session/test_gemini_vendor.py` 新增 `test_the_exit_status_line_is_found_after_agy_header_lines`（真实 agy 1.5.18 输出；输出里另有一行状态文字时仍取头部的退出码）。两个退出码用例共用新的辅助方法 `_exit_statuses`；已有用例 `test_the_exit_status_is_read_from_the_first_line_only` 改用这个辅助方法，输入和期望值不变。有意修改的断言（被忽略路径的新行为）：`test_agy_reviewer_ignored_edit_holds_without_redispatch` 改名为 `test_agy_reviewer_ignored_edit_is_kept_and_stands`，从"作废并 HOLD"改为运行 DONE、结论 APPROVE 保留、`readonly_ignored_kept` 记下路径、没有 `voided`、文件内容原样保留，并新增子用例：被忽略目录 `.tm_runs/` 里新建条目（记为 `.tm_runs`）；`test_agy_capacity_error_after_work_holds_without_retry` 的改忽略文件子用例从 `voided.ignored_changed` 改为 `readonly_ignored_kept`（仍 HOLD、不重试）。其余断言没有改动；`tests/skills/contracts/review-loop.json` 中钉住的版本号随版本改为 3.17.2，这次没有其他 lint 合同改动。

### v3.17.1：accept 时去重后的 backlog 行按所有账本 ID 判断是否仍未关闭（WI-POSTFIX）

- BACKLOG 修复（F022）：运行 backlog 按（来源、文件、摘要）去重，此前只保留第一行的账本 ID。accept 时只写入仍未关闭的行，所以第一行已修复、后来同来源同文件同摘要的另一行仍未关闭时，这一行不会写入仓库 BACKLOG.md。现在去重后的行在 `ids` 中记下其余账本 ID，只要其中任一 ID 仍未关闭，accept 就写入这一行。已停住或等待 accept 的运行无需额外操作：accept 会先重新列出账本中仍未关闭的非阻塞行，这时记下它们的 ID。
- 核查（F018，未改代码）：报告称，SECURITY HOLD 同时有扫描命中或 preflight 失败时，在原树上普通 `resume` 仍会启动作者修复环。核查结论是正常流程到不了这种状态：只有安全审查员给出阻塞发现时才会记录 `security_hold_tree`，而审查员只在扫描和 preflight 都通过时才运行；之后在同一棵树上的 SECURITY 会先处理这些发现，不会再扫描。新增回归测试覆盖最接近的路径：作者修复后的 SECURITY 因扫描 HOLD，上一轮审查员的行仍未关闭，此时普通 `resume` 会重新扫描并再次 HOLD，不会派发任何调用。
- 测试：`paired_session/test_wi_postgate.py` 新增两个用例：`test_accept_writes_a_row_whose_earlier_duplicate_was_fixed`（F022：运行 backlog 只记了已修复的 F900，同来源同文件同摘要的 F901 仍未关闭，accept 后这一行写入 BACKLOG.md）和 `test_a_scan_hold_after_an_author_loop_with_reviewer_rows_open_resumes_to_the_operator`（F018：上面的回归路径，resume 后仍 HOLD、没有 `security_fix`、不新增回合）。已有测试的断言没有改动；`tests/skills/contracts/review-loop.json` 中钉住的版本号随版本改为 3.17.1。

### v3.17.0：gate 之后只报告，SECURITY 失败走窄循环（WI-POSTGATE）

所有者决定 D-POSTGATE（Yuan 2026-11-25）：门审之后的各阶段只报告，不再重开 EXEC。只有 SECURITY 发现自动修复，而且只走窄循环。POLISH-Q 的修复环保留给 review-only 运行（Q1）；SECURITY 审查员的发现由作者自动修复，最多 2 轮，扫描命中、到达上限和作者 HOLD 交给操作者（Q2）；窄循环里的文档补写不做文档评审，在报告中标出（Q3）；资金类和正确性、数据丢失一起列为“需要你决定”（Q4）。

- 门审之后的分类（`worktree_lifecycle.post_gate_class`，每次读取时计算，不改写账本，已保存的状态 resume 时自动遵循）：适用于未关闭的 POLISH-Q 专家行和 DOCS 的 `docs-reviewer` 行。
  - `security`：按严重度和类别会阻塞，并且带 `security` 标记、类别为 `security` 或严重度为 SECURITY。转交 SECURITY 审查员，只在 SECURITY 和 DONE 阻塞。
  - `decide`：会阻塞，类别是 correctness、data-loss、money 或没有类别。不阻塞，列给所有者决定。
  - `report`：其余各行（不阻塞的严重度或类别、增量之外的行）。进入 backlog。
  - review-only 运行和报告模式不对 POLISH-Q 行分类；DOCS 行在两类运行中都分类。
- POLISH-Q：交付运行中回执为 READY，带 `report_only` 和 `to_security`（行 ID），打印 NOTE 后进入 DOCS，不再有作者修复、专家复审和 EXEC 重放。review-only 运行（code-quality-loop）的修复环不变。可选的质量写入者和 advisory 修复轮不变。
- 转交 SECURITY：`security` 行出现在 SECURITY 审查员的所有行里（提示中标为 “forwarded from POLISH-Q …”），审查员可以把它们标为 fixed 或 withdrawn。
- DOCS 不再阻塞：不会因 docs 发现或预算 HOLD。只有 DOCS 上限还能容纳写入者和它的审查（+2）时才派发写入者；docs 审查 REVISE 在预算内仍回到写入者。预算用完后，docs 审查没见过的树仍可获一次超额审查（操作者改过的树，或 v3.16.x 记录在最后一个名额上的写入者输出）；其余情况 DOCS 以 READY、路由 SECURITY、`budget_spent: true` 和 `leftover`（未关闭的 docs 行）结束。回滚、受保护路径、git 守卫和写入者 HOLD 答复仍然 HOLD；DOCS 停住时操作者改了代码，仍交给 EXEC 审查员。
- 所有者决定：`decide` 行（按风险排序）、DOCS 预算用完时剩下的 docs 行、以及没有经过文档评审的窄循环文档补写，列在 `## 不阻塞、需要你决定` 下：DONE 时写入 `open-findings.md`（附说明：现在修用 `reject --text`，拆到 backlog 用 `accept`）并打印 NOTE；accept 后放在 `delivery-report.md` 的“结论”之后。这些行在运行 backlog 中标为 P1（`[P1]`），accept 时以 `[P1 needs owner decision]` 写入仓库 BACKLOG.md。
- SECURITY 窄循环：
  - 触发：SECURITY HOLD 的唯一原因是安全审查员的阻塞发现（包括转交来的行），且树没变。SECURITY 回执路由为 `SECURITY-FIX`，阶段转为新 epoch 的 EXEC。
  - 调用顺序：作者修复（`next: security-fix`，不占 EXEC 轮次）→ 持久 EXEC 审查员只审修复增量 `context/delta-since-security-hold.patch`（没有工作区镜像时提示改为列出变更路径；没有 shadow，不重新门审，门审裁定沿用；只有 reachability 以 `regression:` 开头的发现阻塞，其余进 backlog）→ FINISH（照常运行；FINISH 写入后回到增量审查，增量仍从 HOLD 时的树算起）→ 文档补写（一个 docs 写入者只更新这次修复影响到的文档，不做文档评审，越界或受保护路径写入会回滚）→ SECURITY 复查，READY 即 DONE。
  - 文档补写在以下情况跳过（回执 `skipped`）：未配置 docs 路径、HOLD 之后没有变化、只改了文档和测试、DOCS 上限没有余量、剩余调用少于 2 次。回执为 DOCS 阶段、`touchup: true`、路由 SECURITY。
  - 成本：作者修复 5 次调用（无 docs 路径时 4 次）；操作者修复 4 次（跳过文档补写时 3 次）。
  - 上限：`SECURITY_FIX_LOOPS = 2`（与阶段上限一样随计入的拒绝次数放大），并且要求 SECURITY 预算（每次运行 3 次审查）还能再审一次、调用余量够整轮（4 次，有 docs 路径时 5 次）。否则 HOLD 说明原因，并提示“在运行外修复后 resume（narrow security loop）或 abort”；SECURITY 预算已用完时提示 abort。默认上限下，循环上限（2）和 SECURITY 预算（3）同时用完：两轮作者修复都失败后，第三次 SECURITY 失败的 HOLD 写明 SECURITY 预算已用完，唯一出路是 `abort`。只有某一轮没有经过 SECURITY 审查就结束（例如树未变的那一轮）时，才会出现仍有预算的上限 HOLD。
  - 操作者变体：在运行外修复后 resume 适用于扫描 HOLD（敏感路径、preflight、`.gitignore`）、作者 HOLD 答复、调用余量不足，以及仍有 SECURITY 预算的上限 HOLD。每次树未变的 SECURITY HOLD 都记录 `lifecycle.security_hold`（树、镜像、清单）。在改过的树上 resume，以 `by: operator` 进入窄循环，直接做 EXEC 增量审查；SECURITY 预算已不够复查一次时，这次 resume 立即 HOLD（“the operator's change cannot be rechecked: the SECURITY budget is spent (…): abort”），不花任何调用，迁移来的 v3.16.x 操作者路线同样如此。在原树上 resume，条件允许时进入作者修复，否则拒绝（“security findings need a fix on a new tree”）。
  - 作者 HOLD 后操作者什么都没改就 resume：先跑增量审查和 FINISH，再自动开始下一轮作者修复，这一轮计入上限。
  - 记录：`lifecycle.security_fix` = `{loop, by, hold_request_id, hold_tree, hold_manifest, mirror, finding_ids}`，下一次 SECURITY 结束时移入 `security_fix_history`，结果为 `passed`、`held`、`unchanged` 或 `superseded`。交付报告增加 “SECURITY 窄修复环” 一行。
- BACKLOG 追加修复（现场运行 token-meter 1862edcf，accept 把 72 行追加到文件末尾，落在 “## Done (recent 5)” 下，其中不少早已修复）：accept 只写入账本中仍未关闭的行（没有账本 ID 的行照常写入），`[P1 needs owner decision]` 行放在 `## P1` 末尾，其余放在 `## P2` 末尾；缺少该节时在 `## Done` 之前（没有则在文件末尾）新建；空文件模板不变。
- 其他：迁移失败时 HOLD 并保持状态不变，不再抛出 traceback；DOCS 预算在写入者之后用完时，回执保留 `rolled_back_outside`、`rollback_diff` 和 `opv_carried`；窄循环的文档补写写入者出错后 resume，先把它越界写入的文件回滚（以该次写入者的 git 基线序号为起点，与普通 DOCS 写入者相同），再重新派发写入者（此前这一调用少传基线序号参数，resume 时会抛出 `TypeError`）。
- 文档：`README.md` 的阶段说明、流程图和 POLISH-Q 段落；`paired_session/README.md` 的生命周期段落、新增 “After the gate (v3.17.0)” 一节、撤回发现和 POLISH-Q 预算 HOLD 的适用范围；`paired_session/docs/e2e-6-worktree-lifecycle.md`；`docs/protocol/paired-session-entry.md`；两个 guide。

**已停住的运行（v3.16.x）**：普通 `resume` 时迁移一次，记录在 `state.post_gate_migration`；回执、回合、账本行、裁定和预算都不改写。

- 交付运行停在 POLISH-Q 修复 HOLD 或复审处：树仍是 POLISH-Q 审过的树时，直接进入 DOCS，不派发作者；树已被修复改过时，交给 EXEC 审查员（新 epoch）。review-only 运行保留修复环。
- POLISH-Q 进行中（`next=polish-q`）：不迁移，按新规则只报告。
- DOCS HOLD（包括预算 HOLD）：状态不变，下一次 DOCS 回合直接进入 SECURITY；操作者改了代码仍交给 EXEC 审查员。
- SECURITY 因审查发现 HOLD：树未变时进入作者修复第 1 轮（resume 时建立镜像）；树已变时进入操作者窄循环。
- v3.16.x 的 SECURITY 操作者路线已重开 EXEC：转为操作者窄循环，HOLD 树取那条 SECURITY 回执的候选树（没有镜像，审查员看到变更路径列表）。
- 其他运行无需特殊处理。

**按意图更新的测试断言**

- `tests/skills/contracts/review-loop.json` 的 `plugin_version_pinned_plugin_json`、`plugin_version_pinned_marketplace_metadata`、`plugin_version_pinned_marketplace_plugins_first` 和 `plugin_version_pinned_codex_plugin_json` 从 `3.16.7` 更新为 `3.17.0`。其他契约 needle 没有改动（本次改写的文档句子没有被 needle 固定）。
- POLISH-Q 修复环用例改为 `--review-only` 运行，断言不变（交付运行的 POLISH-Q 只报告；Q1 保留 review-only 的修复环）：
  - `test_worktree_lifecycle`：`test_a_specialist_blocker_goes_to_the_fix_leg_and_only_its_owner_can_close_it`、`test_the_operator_withdraws_specialist_blockers_at_a_polish_fix_hold_and_the_run_reaches_done`、`test_a_withdrawal_at_a_budget_hold_raised_mid_pass_still_reaches_done`、`test_a_fix_that_leaves_the_tree_unchanged_cannot_close_a_blocker`、`test_a_recheck_replay_keeps_the_owners_already_done`、`test_the_fix_leg_checks_round_limit_and_owner_budget_before_the_author_writes`、`test_a_fix_author_that_stopped_before_routing_still_goes_to_the_owners`、`test_a_fixed_specialist_blocker_replays_exec_review_then_finish_and_polish_q`、`test_a_same_tree_re_review_of_a_held_blocker_is_refused`、`test_a_polish_q_replay_after_a_mid_stage_hold_reuses_completed_specialists`、`test_mid_polish_downgrade`、`test_fresh_stage_reviewers_see_operator_rulings`、`test_specialist_cross_owner_duplicate`、`test_withdrawing_a_shared_specialist_row_leaves_no_open_attached_claim`（新增 `existing_change()` 辅助方法和 `polish_at(..., review_only=True)`）。
  - `test_polish_budget_recovery` 全部 7 个用例。
  - `test_d09_c1a::test_a_specialist_blocker_is_fixed_before_the_writers_are_checked`（保留“先 HOLD 后 READY”的顺序覆盖）、`test_gate_once::test_a_polish_q_fix_is_reviewed_without_a_gate`、`test_l100::test_a_w_polish_fix_at_the_exec_cap_uses_no_round`、`test_rounds_threshold::test_r5_finish_and_polish_q_writes_use_no_exec_round`。
- `test_worktree_lifecycle::test_a_file_restored_to_its_base_content_is_still_in_the_polish_q_delta`：`assertIn(row, blocking_open_findings())` 改为断言分类为 `decide`（`out_of_delta` 为 False 的检查保留）。交付运行中增量内的专家行列给所有者决定；增量外的行会是 `report`，所以增量区分仍被覆盖。
- `test_wi_docsfix`（DOCS 不再 HOLD）：
  - `test_docs_budget_hold_names_the_route_and_one_recheck_runs_per_operator_tree`：v3.16.x 预算 HOLD 改为模拟构造；操作者修改后的复审仍须在调用上限内（HOLD 文本不变）；之后复审一次（REVISE、`operator_recheck`、`writer_skipped`），不派发写入者，进入 SECURITY 到 DONE，最后的 DOCS 回执带 `budget_spent` 和 `leftover`。
  - `test_a_docs_writer_on_the_last_docs_slot_gets_its_review_beyond_the_cap`（改名为 `test_no_docs_writer_takes_the_last_docs_slot_and_with_room_its_review_runs`）：上限 1 时不再派发写入者，回执 `budget_spent`、路由 SECURITY；新增上限 2 时写入者和审查都在上限内。
  - `test_a_revise_of_the_review_beyond_the_cap_holds_without_another_docs_writer`（改名为 `test_a_revise_of_the_last_docs_review_moves_on_to_security_without_another_docs_writer`）：上限 1 的预算 HOLD 改为上限 2：写入者加 REVISE 审查，不派发第二个写入者，到达 DONE，最后的 DOCS 回执 `budget_spent`、路由 SECURITY、`leftover` 为该发现。
  - `test_a_run_held_with_an_unreviewed_writer_output_on_the_last_slot_resumes`：首次运行的上限从 1 改为 2（resume 仍为 1，断言全部保留），因为只有派发了写入者才能构造 v3.16.6 状态。
- SECURITY 窄循环（Q2）：
  - `test_worktree_lifecycle::test_a_blocking_security_finding_holds_and_only_a_fix_on_a_new_tree_reaches_done`：首次运行和同树 resume 改为进程内驱动并设 `SECURITY_FIX_LOOPS = 0`，HOLD 文本通过 `state['hold_reason']` 检查（前缀保留，新增 “fix them outside the run and resume (narrow security loop)”）；SECURITY 路由从 `['HOLD', 'EXEC', 'DONE']` 改为 `['HOLD', 'SECURITY-FIX', 'DONE']`；其他断言保留。
  - `test_worktree_lifecycle::test_a_minor_security_reviewer_finding_is_listed_but_reaches_done_and_is_withdrawable`（MAJOR 部分）：改为进程内驱动、`SECURITY_FIX_LOOPS = 0`，断言 `HOLD` 和 `hold_reason` 以 `security reviewer findings: ` 开头；“MAJOR 不能撤回”的断言保留。
  - `test_worktree_lifecycle::test_a_tree_changed_during_security_holds_and_resume_replays_exec`：断言保留，新增操作者窄循环的断言（`security_fix` by operator、hold_tree 为 SECURITY 候选树、mirror 为 False、最后的 SECURITY 回执路由 `SECURITY-FIX`）。
  - `test_v319hold` 的 `UNCLASSIFIABLE_EXIT`：“(EXEC review and gate replay, then FINISH..SECURITY, within the EXEC round limit)” 改为 “(the narrow security loop: EXEC review of the change, FINISH, SECURITY, within the EXEC round limit)”（WI-GATE1 之后已没有门审重放）。
  - `test_wi_postgate::test_a_third_security_failure_is_an_operator_hold` 改名为 `test_a_third_security_failure_holds_with_the_security_budget_spent`，断言不变（它断言的是 SECURITY 预算已用完、只能 abort，不是交给操作者修复）。
  - `test_wi_postgate::test_a_security_specialist_row_is_forwarded_to_the_security_reviewer`（第 1 步 AC2）：运行从停在 SECURITY 改为到达 DONE；保留 POLISH-Q 回执 READY 带 `to_security`、POLISH-Q 与第一次 SECURITY 审查之间没有作者 EXEC 回合、该行在提示中列为所有并标为转交；“在 SECURITY 阻塞”的检查移到第一个 SECURITY 回执（HOLD、`SECURITY-FIX`、原因列出该行）；新增：下一个派发是作者、该行最终 `fixed`、循环记录列出它。
- BACKLOG 分节写入：
  - `test_rounds_threshold::test_accept_with_auto_commit_puts_the_rows_in_the_accepted_commit`：“追加在末尾”（`'# Backlog\n\n## P1\n\n- existing item\n- '`）改为 `'# Backlog\n\n## P1\n\n- existing item\n\n## P2\n\n- '`；重放不重复写入的断言保留。
  - `test_rounds_threshold::test_r3f11_accept_and_journal_replay_keep_the_tracked_backlog_spelling`：`'- existing item\n- advisory exec polish'` 改为 `'- existing item\n\n## P2\n\n- advisory exec polish'`；文件名大小写和日志重放的断言保留。
- FINISH 用例（AC7）、`test_the_docs_budget_caps_writer_and_review_dispatches` 和 `.gitignore` 恢复用例未改动。新增 `paired_session/test_wi_postgate.py`（28 个用例，其中 `test_a_failed_touch_up_writer_resumes_with_its_outside_write_rolled_back` 覆盖文档补写写入者出错后 resume：越界写入被回滚、安全修复保留、随后 DOCS 写入者和 SECURITY 复查到达 DONE）；`paired_session/fake_cli.py` 新增 `FAKE_SPECIALIST_SECURITY`、`FAKE_DOCS_REVIEW_BLOCK`、`FAKE_SECURITY_KEEP_OPEN_ONCE`、`FAKE_DOCS_TOUCHUP_WRITE`、`FAKE_DOCS_TOUCHUP_FAIL_ONCE` 和 `FAKE_SECURITY_FIX_HOLD`。
- 只改测试准备、不改断言：`test_d09_c1a`、`test_gate_once`、`test_polish_budget_recovery` 和 `test_wi_postgate` 中 review-only 运行的待审改动改由 `test_worktree_lifecycle` 的 `existing_change()` 写入；`test_wi_postgate` 用 `review_report.ROLE_NAMES` 中 “EXEC reviewer” 对应的角色名代替字面量 `persistent-reviewer`（取值相同）。

### v3.16.7：最后一个 DOCS 名额上的写入者输出可获一次超额审查，出错写入者的越界写入照常回滚（WI-DOCSFIX2）

- 死路修复：DOCS 写入者占用最后一个 DOCS 阶段名额时，它的输出不再直接进入无法解除的 DOCS 预算 HOLD。v3.16.6 的超额复审只覆盖操作者改过的树。现在规则改为：超出上限后，docs 审查从未见过的树可获一次超额 docs 审查，每棵树最多一次，审查前同样检查调用上限。这类树包括操作者改过的树，以及最后名额上写入者的输出。上限对写入者仍然有效，超出后不派发写入者。超额审查 REVISE 时以 DOCS 预算 HOLD 结束，原因列出发现 ID 并说明“在工作区修复后 resume”的路线。同一棵树不会再审第二次。
  - 选择这个方案而不是“派发写入者前要求留出写入者加审查两个名额”，理由有三。第一，默认 DOCS 上限为 7，写入加审查每轮占 2 个名额，第 7 个名额本来就会落到写入者上；预留方案会让这个名额作废。第二，已停在该 HOLD 的运行，其写入者回合已记录，resume 时直接复用，不经过派发前检查，预留方案救不了这些运行。第三，改动只是去掉一个条件。
- 归属修复：同一 DOCS 请求中出错或被丢弃的写入者回合（超时、答复不可用、git 守卫），如果在 docs allowlist 外写过文件，再次派发写入者前会按 WI-GATE1 回滚这些写入，不再当作操作者修改送回 EXEC。判断依据是这些回合的证据快照：快照须从 DOCS base 逐回合衔接到当前内容。任一快照缺失或不可读、写入后又被改过、或回合之间有其他修改时，一律不归给写入者，也不回滚，按 v3.16.6 交给 EXEC 审查员。操作者的修改仍然不会被撤销。
- 文档：v3.16.6 起，DOCS 写入者在早先一次 DOCS HOLD 中留下的受保护路径写入（如 `CLAUDE.md`），只要同时有任何操作者修改，resume 就会把运行交给 EXEC 审查员。v3.16.6 之前这种情况下 resume 会拒绝。`paired_session/README.md` 的 DOCS 段落补充了这一点、上述超额审查规则和出错写入者的回滚范围。
- 已停住的运行：
  - 停在 `DOCS budget exhausted` 且最后一个写入者回合已记录、还没审查的运行，用 v3.16.7 执行普通 `resume` 即可：复用该写入者回合，做一次超额 docs 审查，APPROVE 后进入 SECURITY。审查前会检查调用上限，不足时执行 `resume --max-invocations N`。
  - 写入者回合出错后停住、工作区留有该回合 allowlist 外写入的运行，用 v3.16.7 执行普通 `resume` 即可：先回滚这些写入，再派发新的写入者。判断按路径进行：操作者改过的路径不回滚，交给 EXEC 审查员；该写入者的其他越界写入照常回滚。任何一个出错回合缺少快照时，一律不回滚，交给 EXEC 审查员。
  - 其他运行无需特殊处理。

**按意图更新的测试断言**

- `tests/skills/contracts/review-loop.json` 的 `plugin_version_pinned_plugin_json`、`plugin_version_pinned_marketplace_metadata`、`plugin_version_pinned_marketplace_plugins_first` 和 `plugin_version_pinned_codex_plugin_json` 从 `3.16.6` 更新为 `3.16.7`。
- 现有断言均未改动。`paired_session/test_wi_docsfix.py` 新增 5 个用例；`paired_session/fake_cli.py` 新增 `FAKE_DOCS_FAIL_ONCE`，用于模拟写入后失败的 docs 写入者。
- `paired_session/test_wi_docsfix.py` 中 DOCS 上限补丁、docs 审查 REVISE 环境和 docs 写入者回合筛选提取为共用方法（`docs_cap`、`review_block_env`、`docs_writer_turns`），v3.16.6 用例 `test_docs_budget_hold_names_the_route_and_one_recheck_runs_per_operator_tree` 的准备步骤改用 `drive_with_docs_cap`，断言不变。

### v3.16.6：DOCS 回滚不再撤销操作者的修改，DOCS 预算耗尽后可复审操作者修复（WI-DOCSFIX）

- 数据丢失修复：DOCS 写入者越界回滚只针对该写入者回合自己写的路径。判断依据是该回合证据中的前后快照，不再拿请求开始前的 DOCS base 比较。写入者开始前或之后由操作者做的修改一律不回滚。写入者自己的越界写入仍会回滚并记录（WI-GATE1 行为不变）。
- 在 DOCS HOLD 时修改工作区，在派发任何 DOCS 写入者之前按以下规则处理。待处理请求和新请求两条路径规则一致：
  - 只改了 docs allowlist 内的文档：继续 DOCS 阶段，这些路径并入写入者的变更集，由新的 docs 审查覆盖。
  - 改了其他路径（代码、allowlist 外的文档、或 DOCS 受保护路径如 `CLAUDE.md`）：交给 EXEC 审查员。生命周期进入新 epoch 的 EXEC 阶段，沿用 docs-only 修复路径已有的重开方式，随后重走 FINISH..SECURITY。待处理的 DOCS 请求以 `route: EXEC` 和 `operator_paths` 结束。allowlist 内同时被改的文档由下一轮 DOCS 认领并审查。写入者回合已经记录、之后操作者又改了工作区时，同样走这条路径。
- DOCS 预算耗尽后不再只能 abort。超出上限后不再派发写入者。若当前树在上一次 DOCS 写入或审查之后有变化，且还没做过 docs 审查，resume 会做一次超额 docs 复审，每棵树最多一次。复审前先检查调用上限，不足时以 `the DOCS recheck needs at least 1 more invocations; resume with a higher --max-invocations, or abort` HOLD。复审 APPROVE 且没有未关闭的阻塞项时进入 SECURITY。REVISE 或仍有阻塞项时 HOLD，原因中列出发现 ID；操作者再次修改得到新树后，可以再复审一次。DOCS 预算 HOLD 的原因现在会列出未关闭的阻塞发现，并说明“在工作区修复后 resume”的路线。操作者改动若涉及非文档路径，先走 EXEC 审查。
- 达到调用上限 HOLD 时额外打印一行说明：`attach-verification` 等操作者命令沿用已保存的上限，应省略 `--max-invocations` 或传入保存值，只有 `resume` 可以提高上限（AC5，只改提示，`attach-verification` 的配置比对不变）。
- 已停住的运行：
  - 停在 DOCS 预算 HOLD 或有待处理 DOCS 请求的运行，用 v3.16.6 执行普通 `resume` 即可继续。
  - 现场运行（token-meter 1862edcf）的情况：r1 写入者回合已记录，操作者事后手工恢复了 `ARCHITECTURE.md`、`CLAUDE.md`、`src/token_meter/adapters/claude.py` 和 `CHANGELOG.md`。普通 `resume` 会复用已记录的写入者回合，不再派发写入者，也不回滚任何文件。由于改动包含代码和 allowlist 外的路径，r1 请求以 `route: EXEC` 结束，持久 EXEC 审查员（及已配置的 shadow）复审当前树，门审裁定沿用。之后 FINISH、POLISH-Q 增量和 DOCS 依次运行。DOCS 上限已用尽，因此不派发写入者，只对当前树做一次超额 docs 复审，通过后进入 SECURITY。
  - 不需要先执行 `attach-verification`。早先附加的验证记录已在 DOCS 回合后作废。如果审查员的沙箱跑不了配置的测试，请先为当前树重新 `attach-verification`（不带 `--max-invocations`，或传入保存值 100）。后续流程大约还需要 10 次调用，剩余额度不足时执行 `resume --max-invocations N` 提高上限。EXEC 审查若给出 REVISE，按原有 EXEC 轮次规则继续。
- 文档：`paired_session/README.md` 的 DOCS 段落补充回滚范围、操作者修改的处理路线和预算耗尽后的复审规则。

**按意图更新的测试断言**

- `tests/skills/contracts/review-loop.json` 的 `plugin_version_pinned_plugin_json`、`plugin_version_pinned_marketplace_metadata`、`plugin_version_pinned_marketplace_plugins_first` 和 `plugin_version_pinned_codex_plugin_json` 从 `3.16.5` 更新为 `3.16.6`。
- `paired_session/test_v317fc.py`：原 `test_docs_external_tree_change_after_hold_still_refuses` 断言 DOCS 写入者 HOLD 后操作者修改 `CHANGELOG.md` 会以 `DOCS tree differs from the POLISH-Q-approved tree; restore it or abort` 拒绝。按 AC2 改为 `test_docs_external_docs_change_after_hold_is_docs_reviewed`，断言 resume 到达 DONE，第二个 DOCS 回执覆盖 `CHANGELOG.md`，docs 审查 APPROVE，操作者内容保留。原拒绝断言保留在新用例 `test_docs_external_tree_change_after_hold_still_refuses_without_a_candidate_manifest` 中，覆盖没有候选树清单的旧状态。
- 新增 `paired_session/test_wi_docsfix.py`，共 7 个用例，覆盖 AC1 到 AC5 和现场状态。其余现有断言均未改动。

### v3.16.5：审查备注中的小修复、补充测试和提示措辞（WI-SMALL）

- 自动拆分写入运行 backlog 和仓库 BACKLOG 的条目，与交付报告使用同一排序：数据丢失、安全、资金类发现在前，其余保持账本顺序。EXEC 拆分的范围说明也按此排序。已保存的拆分条目不变。
- 第 5 轮 shadow HOLD（含批准后的 HOLD）在剩余调用不足以让审查员和 shadow 再审一次时，HOLD 原因会给出可用的 `resume --max-invocations N`。预算本身不变。
- POLISH-Q 操作者修复后的直接复审，在派发前与作者修复路径一样检查调用上限；不足时以 `the POLISH-Q recheck needs at least N more invocations; resume with a higher --max-invocations, or abort` HOLD，不记录复审授权，也不派发。
- 非 lifecycle 运行在门审后发现批准过期时，改走与其他位置相同的过期批准转派：提示措辞一致，每棵树只转派一次，同一棵树再次过期时以 `stale EXEC approval: the reviewer did not review the current tree` HOLD。门审裁定继续有效。
- 转派复审的过期批准在 `review-comparison.md` 中的有效裁定记为 `STALE`，不再显示为 APPROVE；同一棵树再次过期时仍由 hold() 记为 `HOLD`。
- 文档：`paired_session/README.md` 说明操作者复审仍未关闭后，第二次操作者修改会先经作者修复轮再由负责的专项审查员复审；说明上述调用上限提示和拆分排序。两个 README 把同一棵树再次过期的表述改为“HOLDs”。
- 补充测试：撤回与两条已送达说明同时存在时优先级说明的位置；审查结果重放处对同一棵树的第二次过期批准 HOLD。
- 补记 v3.16.4 的测试说明：`test_opv_replay.py` 在批准后调用 `co.hold('fixture pause after approval')` 作为夹具暂停，模拟运行在批准后停住、操作者再修改工作区。
- 已停住的运行无需特殊处理，用 v3.16.5 执行普通 `resume` 即可。

**按意图更新的测试断言**

- `tests/skills/contracts/review-loop.json` 的 `plugin_version_pinned_plugin_json`、`plugin_version_pinned_marketplace_metadata`、`plugin_version_pinned_marketplace_plugins_first` 和 `plugin_version_pinned_codex_plugin_json` 从 `3.16.4` 更新为 `3.16.5`。
- 现有断言均未放宽。`test_opv_replay.py` 把批准后改树的准备步骤提取为共用方法，原断言保留并新增 `STALE` 断言；`test_wi_round_split.py` 的拆分用例新增排序断言。

### v3.16.4：过期的 EXEC 批准直接转入复审（WI-STALEFIX）

- 重放 EXEC 批准或进入 FINISH 前发现工作区已变化时，打印一行提示，并在同一次运行中交给持久审查员复审当前树。每棵树只自动转派一次，再次发现同一棵树的批准过期时沿用原 HOLD 原因。调用上限照常，已完成的门审裁定继续有效。
- 已停在 `stale EXEC approval` 的运行可直接用 v3.16.4 执行普通 `resume`，无需额外操作。V323-LOC 提示已说明持久审查员和已配置的 shadow 会复审，门审仅在仍待执行时运行。
- 合并问题处置有误且自测证据为空时的纠正提示。场景矩阵的诊断保留独立解析，避免改变候选标签的识别规则。
- 澄清后续操作者说明的表述，以及工具状态目录声明在 delta 补丁中适用的供应商裸名例外。
- 补记 WI-I v3.16.0 的 README 更新：`lifecycle_mode=off` 时，DONE 以 EXEC 收敛为准。
- 在文档和代码注释中说明 POLISH-Q 的 `operator_hold` 状态，并在 `operator_verification.prompt_block` 的文档字符串中说明必须传入当前工作区的树。

**按意图更新的测试断言**

- `test_opv_replay.py` 改为断言删除未跟踪文件后一次 `resume` 到达 DONE，无过期批准 HOLD，并验证重放及复审中的 shadow 和持久审查员使用当前树的操作者验证。
- `test_worktree_lifecycle.py` 改为断言首次发现过期批准时转派审查员并清除待处理结果，重载后对同一棵树再次检测才以原原因 HOLD。门审仍为已执行。
- `test_v323_loc.py` 的提示断言更新为一次恢复的复审流程和待执行门审条件。
- `test_wi_dispfix.py` 的双错误断言改为匹配合并后的问题处置和空自测证据提示。
- `tests/skills/contracts/review-loop.json` 的 `plugin_version_pinned_plugin_json`、`plugin_version_pinned_marketplace_metadata`、`plugin_version_pinned_marketplace_plugins_first` 和 `plugin_version_pinned_codex_plugin_json` 从 `3.16.3` 更新为 `3.16.4`。

### v3.16.3：修复重放 EXEC 审查时误作废当前树的操作者验证（WI-OPVVOID）

- 查询历史审查快照的测试证据时，只读取与该快照匹配的有效记录。恢复 EXEC 审查或门审时按工作区的当前快照作废过期记录。shadow 可以使用当前树的操作者验证，过期的 EXEC 批准仍须重新审查。
- 已因此 HOLD 的运行可用 v3.16.3 继续。已作废的记录保持作废，请先对当前工作区重新执行 `attach-verification`，再执行 `resume`。

**按意图更新的测试断言**

- `paired_session/test_operator_verification.py` 的 `test_passing_test_record_lookup` 改为断言查询其他快照后记录仍为 current。
- `tests/skills/contracts/review-loop.json` 的 `plugin_version_pinned_plugin_json`、`plugin_version_pinned_marketplace_metadata`、`plugin_version_pinned_marketplace_plugins_first` 和 `plugin_version_pinned_codex_plugin_json` 从 `3.16.2` 更新为 `3.16.3`。

### v3.16.2：修复 POLISH-Q 专项预算耗尽后无法复查操作者修复（WI-POLBUDGET）

- 交付运行因 POLISH-Q 专项审查员的当前 epoch 预算耗尽而 HOLD 时，在原工作区完成修复，用 v3.16.2 对原运行执行普通 `resume`。v3.15.6 保存的运行也可以原地继续。可先为修改后的代码树附上主机测试证据。
- POLISH-Q 总额度须能为每位问题负责人预留两次调用。符合条件时直接派发负责人复查。阻塞项清除后重走 EXEC 审查和已配置的 shadow，沿用已有门审裁定。阻塞项仍开放则在复查过的代码树上 HOLD。两种 HOLD 在代码树未变时都不会派发，单独附加验证也一样。阻塞性安全问题仍不可撤回。
- 复查和后续流程可能需要提高 `--max-invocations`。如果原运行已达到或超过 EXEC 轮次上限，重放时收到 EXEC REVISE 会进入轮次上限 HOLD，用 `resume --add-rounds N` 继续。

**按意图更新的测试断言**

- `tests/skills/contracts/review-loop.json` 的 `plugin_version_pinned_plugin_json`、`plugin_version_pinned_marketplace_metadata`、`plugin_version_pinned_marketplace_plugins_first` 和 `plugin_version_pinned_codex_plugin_json` 从 `3.16.1` 更新为 `3.16.2`。

### v3.16.1：修复 agy 临时错误重试并澄清只读恢复（WI-F）

- F1：agy 以正退出码结束且终态 `ERROR` 匹配现有的容量不足或过载措辞时，尚未执行工具且通过工作区等检查的回合会退回调用额度，并在 60 秒后重试一次。明确的配额拒绝优先走配额等待流程。
- F2：补充 Gemini 只读恢复说明。检测到已有忽略文件被修改时，裁定作废并进入 HOLD，修改留在磁盘上供人工检查。工作区恢复通过验证后才会自动重新派发。
- F3：新增现状测试。退避槽位随待重试的派发保存，后续派发从首个槽位开始，累计等待秒数由整个运行共享。

**按意图更新的测试断言**

- `tests/skills/contracts/review-loop.json` 的 `plugin_version_pinned_plugin_json`、`plugin_version_pinned_marketplace_metadata`、`plugin_version_pinned_marketplace_plugins_first` 和 `plugin_version_pinned_codex_plugin_json` 从 `3.16.0` 更新为 `3.16.1`。

### v3.16.0：审查达到轮次上限后自动继续并拆分工作项（WI-I）

- 新交付运行默认开启自动继续和拆分，两种 lifecycle 模式均适用。启动时可传 `--auto-split-rounds false`，或在 JSON profile 中设 `"auto_split_rounds": false`。已有运行沿用冻结值，只有显式传入冲突的命令行值才会拒绝。旧状态没有该键时沿用原规则。review-only、code-quality-loop 和报告模式沿用原有轮次策略。
- PLAN 在配置上限和操作者追加轮次之后最多自动加两轮。连续两轮带来新阻塞时可以提前拆，默认上限下最早在第 3 轮后。作者提交可独立实现的精简计划，只接受一次审查答复。CLI 或供应商调用失败时按常规 HOLD 处理，resume 重试该审查。核心仍阻塞时 HOLD，普通 note 存档且不触发调用。`note --scope-change` 可启动后继运行，已经是后继运行时须 `abort` 后新开。
- 初次 EXEC 收敛的默认上限固定为第 5 轮，不受 `--max-exec-rounds` 影响。门审只跑一次。第 5 轮的 shadow HOLD 会暂停运行。当前树的测试、独立性和 lifecycle 检查通过后，第 5 轮未解决的审查阻塞问题和有效的门审 FAIL 都随交付转入后续工作项。原始判定和未满足的验收标准保留。
- 第 5 轮门审触发拆分时也检查 shadow 的测试证据和快照。启用 shadow 后，缺少自测证据或快照与当前树不符会暂停运行，阻塞项继续保持开放。
- 自动轮次在切换时保存额外调用额度，默认 25 次基础额度不变。每个拆分阶段在运行 backlog 登记一项 `auto-split by rule` 后续工作。报告把数据丢失、安全和资金问题加粗排在最前。accept 将后续工作写入仓库 backlog。

**按意图更新的测试断言**

- `tests/skills/contracts/review-loop.json` 的 `plugin_version_pinned_plugin_json`、`plugin_version_pinned_marketplace_metadata`、`plugin_version_pinned_marketplace_plugins_first` 和 `plugin_version_pinned_codex_plugin_json` 从 `3.15.6` 更新为 `3.16.0`。文案 lint 断言无改动。
- 新增 `test_wi_round_split.py` 检查默认开启时的 PLAN 自动加轮、提前切分和精简审查、EXEC 第五轮的转移、证据检查、调用额度、恢复、lifecycle 提示和 accept。另覆盖 profile 与冻结值冲突时的操作者操作、精简审查调用失败后的重试，以及代码树变更和密钥扫描阻止 EXEC 拆分。原有行为断言保持原样。

**测试 fixture 调整**

- `test_l100.py` 的旧上限与追加轮次场景、`test_v325_note.py` 的 EXEC 轮次 HOLD 备注、`test_v317_plan.py` 的阻塞或无行 PLAN HOLD，以及 `test_rf_fixes.py` 的 RF-5 上限用显式 opt-out 保留原轮次。
- `test_rounds_threshold.py` 的分类阈值、R1/R2/R3、门审后回归与 R4b/R4c 停止场景，`test_gate_once.py` 的门审修复轮次，以及 `test_v316.py` 的旧上限和直接 guard fixtures 使用 opt-out。发布版保存状态使用原 launcher，门审项只能经验证修复的断言照常运行。
- `test_block_class.py`、`test_d09_f.py`、`test_d09_f2.py`、`test_scenario_matrix.py`、`test_v317fc.py`、`test_v317g1.py`、`test_v317msg.py`、`test_wi_deadline.py`、`test_wi_note.py` 和 `test_worktree_lifecycle.py` 中依赖旧 EXEC 上限的用例显式 opt-out。
- `test_real_coordinator.py` 的混合等级和 shadow 阻塞场景、`test_history_scan_subject.py` 的末轮独立性检查及 `test_v312s.py` 的末轮密钥检查使用显式 opt-out。

### v3.15.6：修复工具状态目录被独立性扫描误判为审查历史（WI-HISTSCAN）

- token-meter 的 shadow HOLD 由 `adapters/claude.py:96` 中 `joinpath(".claude", "projects")` 的目录组件触发。诊断现在只指出遮蔽后仍命中的新增行。产品供应商裸名继续沿用 FIELD-30 的规则。
- 在 work item 中加入 `history-scan-subject: claude codex gemini`，按需列出供应商。启动时冻结的声明允许 PLAN 和两份 delta 补丁的新增行使用对应工具状态目录。发现编号、裁决词、评审归因和评审历史措辞继续接受扫描。
- 已经 HOLD 的 run 先用 `abort`（工作区不变），再带上声明启动新 run。在有未提交改动的 lane 中，新 run 以 HEAD 为基线，改动包含此前未提交的编辑，PLAN 作者看到的是已经实现的工作树。

**按意图更新的测试断言**

- `tests/skills/contracts/review-loop.json` 第 93、99、105、111 行的四个版本断言与发布清单同步从 `3.15.5` 更新为 `3.15.6`。文案 lint 断言没有变动。
- `paired_session/test_v318cap.py` 的评审提示字节对照基线更新为本版的独立性扫描指导词，继续完整比较其余提示文本。

### v3.15.5：修复操作者备注的编号遮蔽与冲突优先级（WI-E）

- E1：shadow、gate、POLISH-Q specialist、DOCS review 和 SECURITY review 收到的已交付备注将发现编号替换为 `[finding ID]`。shadow 和 gate 的独立性审计输入也保存遮蔽后的提示。交付作者、后续作者、持久评审员和备注证据保留原文。
- E2：已有已交付备注时，交付提示要求作者在冲突点遵循新澄清。后续提示按交付顺序列出备注，冲突点以后交付的备注为准，其余决定继续适用。
- E4：放弃运行时改动，新增现状测试。修复复查只调用共享发现行的负责人。负责人撤回后，该行关闭，附加报告保留在历史中。另一位专家可在后续增量涉及该文件时重新报告并获得新行。

**按意图更新的测试断言**

- `tests/skills/contracts/review-loop.json` 第 93、99、105、111 行的四个版本断言与发布清单同步从 `3.15.4` 更新为 `3.15.5`。

### v3.15.4：改进场景矩阵提示与评审答复重试（WI-G、WI-H）

- WI-G：场景矩阵缺少维度时，编号或粗体标签须与缺失维度近似拼写才会出现在提示中，带内联内容的标签也可匹配。未知 Markdown 标题（如 `### Notes`）仍可占用首个提示位置。G2 已放弃，粗体文件项仍走常规 PLAN 评审。现有测试覆盖通配符回退，粗体回退以一次性检查验证。
- WI-G：误用 `non_blocking` 时，NOTE 列出按 `still_open` 记录的发现编号。处置和证据错误共用一次纠正，提示按实际错误给出指令。处置测试复用假 CLI 夹具，丢弃评审答复的辅助函数明确由调用方保存状态。
- WI-H：直接恢复同一评审回合时保留纠正提示和已用机会。被拒答复之后的任何作者回执都会使旧纠正失效，包括失败、配额拒绝和其他阶段的回执。在 `author_turn()` 中删除记录只能处理之后的派发，在恢复评审时比较回执序号也能处理 v3.15.3 已留下的记录。
- WI-H：第二次空证据答复的处置和裁定已应用时，仍为 APPROVE 的答复按原原因 HOLD，回执和报告注明批准被阻止（`approval_blocked_reason`）。该回执不提供可复用测试证明，也不能作为待处理答复重放。

**按意图更新的测试断言**

- `test_rounds_threshold.test_mixed_shadow_non_blocking_dispositions_proceed_after_gate_repair` 更新 NOTE 前缀为 `NOTE: non_blocking recorded as still_open for finding IDs: `，继续断言只出现一次且列出同一编号。
- `test_wi_dispfix.DispositionRetryTests.test_mixed_reviewer_errors_share_one_retry` 保留首个回执丢弃及第二次处置错误时的丢弃断言。第二次答复进入末尾证据检查时，改为精确断言 `approval_blocked_reason` 等于 HOLD 原因且无 `discarded` 字段。
- `test_v324_test.test_reuse_observed_pass_on_same_tree` 继续断言有两份回执且首份被丢弃，第二份精确断言 `approval_blocked_reason` 等于 HOLD 原因且无 `discarded` 字段。保留同一代码树的证明来源和 HOLD 原因断言。
- `tests/skills/contracts/review-loop.json` 的四个版本断言与发布清单同步更新为 `3.15.4`。

### v3.15.3：修复持久评审答复重试的边界情况（WI-D）

- 持久评审员为未请求的发现提交适用处置时，协调器会列出编号并要求在同一会话中纠正一次。已关闭且未请求的 `fixed` 和 `withdrawn` 行仍被忽略，原始行以 `closed-unrequested` 为原因写入回执。操作者撤回的行以 `operator-withdrawn` 记录，两类记录重放时合并去重。
- 纠正回合遇到配额拒绝时，停止等待或进入配额 HOLD 都会保留纠正提示和已用掉的答复机会。恢复时沿用原等待计费和调用上限，已落盘的纠正答复按原回执序号重放。
- 首次 EXEC APPROVE 缺少 `self_run_evidence` 时，在应用处置前丢弃该答复，并在同一会话中提示原因。丢弃的答复不提供可复用测试证明，重试提示要求重跑已配置的测试命令并报告。处置错误与证据错误共用一次重试。第二个空证据 APPROVE 仍经过原有裁定流程，最终仍为 APPROVE 时才按原原因 HOLD。
- D4 仅补测试。恢复故障前的代码树仍需较新的合格测试通过记录或有效的宿主机验证，才能关闭协调器登记的测试失败。

**按意图更新的测试断言**

- `test_v324_test.test_reuse_observed_pass_on_same_tree` 保留原有 HOLD 原因和测试证明复用断言，补充断言两次空证据 APPROVE 的回执均标为丢弃。
- `test_real_coordinator.test_exec_approve_without_self_run_evidence_holds` 预期调用两次 reviewer，原有 HOLD 断言未改。无断言被删除或放宽，调用上限保持原值。

### v3.15.2：修复门审修复后普通发现误填 `non_blocking` 导致的 HOLD（WI-NBFIX）；补充回归测试（WI-C）

- `non_blocking` 仅用于持久评审员确认标有 “shadow finding to confirm” 的发现。普通发现误用该处置时按 `still_open` 记录，保留原有阻塞性，并通过一条 NOTE 列出受影响的编号。重放同一答复不会重复提示。仍有阻塞项时，APPROVE 继续转为 REVISE。
- 更新评审提示和使用说明，明确其他仍开放的发现应填 `still_open`。
- 补充回归测试（WI-C，仅测试）：备注只在交付轮出现一次、之后作为操作者决定带入；处置重试与重放；确认评审复用同一代码树的测试结果；gemini 作者修复 gemini 门审 FAIL；Windows 端到端测试的期望改为显式参数。

**按意图更新的测试断言**

- 当前基线没有断言旧错误消息的测试，现有断言未修改。新增门审修复后混合处置、阻塞项转为 REVISE 及答复重放的回归覆盖。

### v3.15.1：修复 shadow 重试与快速计划检查，明确操作者提示（WI-POLISH）

- WI-A：shadow 初次派发和重试时都按计划路径规则检查内联场景矩阵。修复覆盖只读违规恢复后的重新派发、证据契约重试和从配额等待恢复时附带的说明，适用于 Codex、gemini 和 Claude shadow。矩阵之外的提示仍检查审查历史，审计保留完整提示。
- WI-A：快速计划只统计 `## Files to change` 下的顶层文件项并检查其中的通配符，缩进的细节项不计。场景矩阵缺少维度时，错误会同时引用首个无法识别的标题、编号或粗体维度标签（如有）。
- WI-B：模型许可列表拒绝会指出配置文件中的 `allowed_models.<vendor>` 键。普通 PLAN 审批和快速计划跳过评审都以同一条 PLAN 完成消息暂停，恢复时进入 EXEC。
- WI-B：DONE 和 ACCEPTED 的两种状态输出都会明确指出待交付备注仍未送达。DONE 继续提示如何通过范围内的拒绝交付备注。
- WI-B：操作者命令通过 NOTE 列出被忽略的显式角色参数，`resume` 提示未保存的角色改动或 `--skip-quality-polish true`。意图 JSON 保持在 stdout，提示走 stderr。

### v3.15.0：run --fast-plan 让小改动跳过 PLAN 评审；PLAN 历史检查与门审一致；说明文字不再切换矩阵维度（WI-FASTPLAN）

- 交付运行可用 `run --fast-plan` 显式启用小改动快速计划。工作项列出 1–3 项无通配符的待改文件和至少一项验收标准时，首份草稿若通过矩阵和适用的历史检查，直接进入 EXEC，PLAN 评审计数为零。检查未通过则交给常规 PLAN 评审。该选项在创建运行时冻结，仅审查入口拒绝此选项。
- `status` 在 stderr 显示跳过或回退的原因，stdout 保持状态 JSON。`--stop-after-plan` 仍只暂停一次，已保存的作者回执可在恢复时继续交接。EXEC 评审、已配置的独立 shadow、门审和矩阵审计按原流程执行。
- 有独立角色待扫描时，PLAN 交接提前采用与门审一致的计划历史检查，指出需改写的工具目录或归因措辞。场景矩阵的普通标签和项目符号标签须完整匹配维度名称或别名，避免说明文字切换维度；`&` 或 `/` 可代替 "and"，标签末尾可带括号说明（如 `Repetition & concurrency:`、`Input boundaries (blocking):`）。

**按意图更新的测试断言**

- 现有测试断言未修改。新增快速计划、历史检查一致性及场景矩阵标签回归覆盖，并同步更新计划暂停说明的技能 lint 匹配文本。

### v3.14.0：审查方可请求操作者裁定；已交付的裁定对后续所有角色可见；status 显示未交付的备注（WI-NOTE）

- 持久 EXEC reviewer 可用 `REVISE_NEEDS_OPERATOR` 在修复回合前暂停，并显示需要操作者裁定的问题。用 `note --text` 或 `note --file` 记录裁定后，`resume` 将裁定连同评审意见交给修复作者。轮次上限、停止规则和结构性 HOLD 保留原原因，另以一条 NOTE 显示问题。
- `status` 在 stderr 显示待交付的备注编号、接收方和创建时间，stdout 保持原样。`status --brief` 在 stdout 显示同一摘要。到达 DONE 时，`accept` 和普通 `resume` 不会交付备注；按意图确认的范围内 `reject` 会把排队的备注连同拒绝反馈交给下一位 EXEC 作者。
- 已交付的备注经哈希校验后作为操作者裁定发给持久 reviewer 和独立评审角色，只有持久 reviewer 会看到备注编号。没有新阻塞项时，裁定 HOLD 以及轮次上限、停止规则 HOLD 附带的 NOTE 都会指出首个仍开放的阻塞项，或提示查看评审回执。
- EXEC、FINISH、DOCS 和 POLISH-Q 作者会收到已交付的操作者裁定，并按裁定实施和记录。

**按意图更新的测试断言**

- `test_v318cap.test_default_review_dispatch_bytes_match_release_except_for_review_rules_and_exec_author_grows` 的持久 EXEC reviewer 提示字节比较纳入请求操作者裁定的句子。
- `test_real_coordinator.test_hold_note_cli_delivers_once_and_excludes_fresh_roles` 改为 `test_hold_note_cli_delivers_once_and_shows_only_the_decision_to_fresh_roles`，断言独立评审提示包含已交付的备注正文，并继续排除被替换的正文及备注元数据。
- `test_wi_note.test_reviewer_ruling_window` 将作者提示不得含有 `## Operator decisions` 的断言改为检查首次交付的澄清标题，另有生命周期测试验证交付后的作者提示包含裁定。

### v3.13.0：换安装路径后可继续 resume；resume 时可更换角色模型和推理强度（WI-RESUME）

- 移动 review-loop 安装后，若角色指令、门审提示和其他冻结输入一致，下次派发会更新安装路径、保留原会话，并记录一次 `NOTE`。自定义门审提示需保留原路径和内容，内置门审提示仍可按版本更新。
- 继续运行时，`resume` 可显式调整 author、reviewer 或 gate 的 model 和 effort，供应商和模型许可列表保持固定。恢复已有运行时，省略 model 或 effort 参数就沿用保存值，避免因命令行或配置文件的 effort 默认值不同而被拒绝。
- 更换持久 author 或 reviewer 的模型会开启该角色的新会话，仅调整 effort 会保留会话。替换 author 的首个回合可读取已批准的计划或当前草稿。已保存的门审裁定继续生效。

- resume 时的配置改动（如 `--skip-quality-polish true`、调高调用上限）不再给已损坏的冻结清单重新盖章：清单在改动前已失效时保持失效，下一次派发拒绝。

**按意图更新的测试断言**

- `test_operator_roles.test_a_plain_resume_of_a_non_default_model_run_works` 改为断言 `resume` 接受同供应商的 gate 模型覆盖。
- `test_real_coordinator.test_resume_config_mismatch_is_refused_without_traceback` 改名为 `test_resume_inherits_saved_author_effort`，断言省略 author effort 时继承保存值并继续到计划暂停点。
- `test_a_plain_resume_of_a_non_default_model_run_works` 保留跨供应商覆盖的拒绝断言（新提示：`does not belong to the saved codex vendor`）。

### v3.12.0：专项审查员看到操作者裁定、按位置合并重复发现；resume 可单向跳过专项审查（WI-SPEC）

- POLISH-Q 专项审查员（含复查）、DOCS 审查员和 SECURITY 审查员会收到操作者的裁定理由，提示中省略已撤回的发现编号。
- POLISH-Q 专项审查员应以单个 `path:line` 报告位置。仅当同位置的另一位专项审查员的开放记录满足阻断级别和安全标签覆盖条件时，才将新报告附到原记录的历史中（SECURITY 级别的新报告只附到 SECURITY 级别的记录）。原审查员继续负责复查。
- 交付运行可用 `resume --skip-quality-polish true` 单向跳过新的专项审查和尚未排队的质量 writer，保留已配置的 fresh shadow、已完成的回执和现有阻断项的修复与复查流程。

### v3.11.1：多报已关闭发现的处置不再 HOLD；门审要求的矩阵行写在测试旁即可（WI-DISPFIX）

- 门审修复后的复审可以继续处理尚未关闭的发现。对于已关闭且本轮无需回复的发现，多报的 `fixed` 或 `withdrawn` 会被忽略，终端以一条 `NOTE` 列出相关编号，台账保持原样。
- 门审要求补的场景矩阵行写在测试旁边（工作区内），审查方提示现在也写明这一点，不再要求把它写进已批准的 plan.md（作者改不了 plan.md，此前会一直判未修复直到 HOLD）。
- 持久 reviewer 回复中的未知或重复发现编号会随错误提示返回，允许重试一次；重试仍无效才进入 HOLD。同轮回放和专项审查员的处置权限照常校验。

### v3.11.0：只读角色复用同一棵树上的测试结果；配额拒绝自动等待重试（WI-TESTEVID + WI-TURNFAIL）

#### WI-TESTEVID

- 只读审查角色可复用同一工作树上对同一配置命令的最新有效测试结果。较新的完整失败会使先前的通过结果失效。当前工作树上有效的主机通过记录仍可免去重复测试，并解决仅在沙箱内发生的失败。回执记录来源，持久 reviewer 仍须列出自己运行的检查。缺少主机验证记录不算审查发现。
- DOCS writer 和 POLISH-Q 的代码简化、测试合并 writer 在派发时看到输入工作树的当前验证记录，提示中省略私人备注。
- 验收 JSON 保留验证记录的转移历史，终端输出区分 DOCS writer 写入和 EXEC author 仅修改文档这两种转移。

**按意图更新的测试断言**

- `test_full_fake_run_forces_both_revisions_and_shadow` 检查 shadow 和 gate 复用同一工作树的 reviewer 结果，仍执行独立检查，回执引用原序号。
- `test_a_no_op_worktree_run_goes_through_every_stage_and_reaches_done_only_after_security` 检查 POLISH-Q 专家复用结果并记录来源，保留其独立审查。
- `test_default_review_dispatch_bytes_match_release_except_for_review_rules_and_exec_author_grows` 将缺少主机记录的规则、命令包装措辞及 reviewer 自跑证据说明纳入提示字节比较。
- `test_a_gemini_gate_approval_counts_the_test_run_from_a_tool_step` 在没有通过证据的新工作树检查缺少工具结果时的拒绝路径。
- `test_winend2end.test_full_lifecycle_interrupt_resume_done_and_auto_commit_accepted`（Windows）改为断言门审复用 reviewer 在同一工作树上的测试通过（`reused_test_evidence`），不再在 bash.exe 里重跑配置的测试命令；同一个辅助断言里的 review-pr 报告 run 不复用证据，仍断言门审在 bash.exe 里跑了测试。fake 的门审和 EXEC reviewer 在 evidence-guard 与 shadow 确认场景里保留一次自愿重跑，用来继续覆盖原有路径。

#### WI-TURNFAIL

**改动**

- Codex、Claude 和 Gemini 的明确配额拒绝会保留回执、退回调用额度，并在预算内重试同一个回合。能解析的重置时间写入回执。有效的重置时间不占退避次数，等待到重置时间且至少等 30 秒。只有未知或已过期的重置才使用 30、60、120、240 秒的退避。退避次数耗尽或下次等待超出剩余预算时，进入带原因的 `rate_limited` HOLD。
- agy 错误里的文件行号 `:429` 不再被当作配额拒绝。Claude 的允许或超额事件只取消较早的 API 错误或结果中的限流信号。
- Gemini 的 agy 回合以 `ERROR` 结束且消息包含 `quota reached` 或 `quota exceeded` 等明确措辞时，按配额拒绝处理。`Resets in 164h` 这样的相对重置时间会写入回执。所需等待超过剩余预算时，立即进入说明预算原因的 `rate_limited` HOLD。
- `--max-rate-limit-wait` / `max_rate_limit_wait` 是整个 run 的累计等待预算，默认 21600 秒，设为 0 则立即 HOLD，恢复时不能提高预算。如果重试时间达到或超过 work item 截止时间，则立即按截止时间 HOLD。重试派发启动失败时清除已保存的等待记录。等待时 `status --brief` 显示 UTC 重试时间；`stop` 或 Ctrl-C 中断后可用普通 `resume` 继续，已安排的等待只计费一次。
- EXEC、FINISH 和 DOCS 的作者超时时，HOLD 写明实际使用的秒数。低于上限时提示 `resume --exec-turn-timeout 14400`，到达上限时说明这是最大值。

**按意图更新的测试断言**

- `test_ratelimit` 的各角色和阶段用例改为断言默认自动重试后完成，并与基线核对成功回合和计数。
- `test_rl_weekly` 的精确回执断言增加可解析的 `reset_at`，保留原有的显示提示断言。
- `test_progress` 在被拒绝的派发结束事件之后增加等待耗尽事件的断言。
- `test_ratelimit`、`test_rl_weekly`、`test_real_coordinator`、`test_gate_once`、`test_d09_c1b1`、`test_progress` 和 `test_readonly_scratch` 中专门检查 HOLD 的用例显式选择 0 秒预算。
- `test_v317fd.test_recognized_limit_keeps_typed_hold` 显式选择 0 秒预算，继续断言立即进入 `rate_limited` HOLD；HOLD 原因现在总会写明自动等待为何停止（这里是“automatic waiting is disabled”），断言随之更新。
- `test_ratelimit` 的截止时间断言改为在睡眠前 HOLD，等待时间和新增预算扣款均为 0；新增重试启动失败和恢复时禁止提高已耗尽预算的回归用例。
- `test_ratelimit` 的短重置回归改名为 `test_repeated_short_known_resets_retry_until_the_next_wait_exceeds_budget`，断言连续五次等待 30 秒后因剩余预算不足而 HOLD。预算边界用例断言已知重置的有效等待恰好用完预算时仍重试。重试启动失败、恢复预算和 Gemini 的短重置等待断言同步更新为 30 秒。
- `test_rl_weekly` 新增 agy 文件行号和 Claude 事件顺序断言。`test_detach` 额外核对 `stop` 后协调器退出，以及普通 `resume` 只对成功派发计数。

### v3.10.1：门审重派不再误判矩阵里的工具路径（WI-PATCH1）

- 修复门审重派时把场景矩阵中合法的工具路径误判为审查历史而触发 HOLD 的问题。矩阵仍随完整提示发送并留证，重派说明仍接受独立性检查。
- 修复 FIELD-29 测试夹具的清理顺序，恢复测试前的环境变量，避免同一进程中的启动测试读到已删除的临时目录。

**新增测试**（没有修改已有断言）

- 新增测试覆盖合法矩阵路径重派通过、完整提示与 SHA-256 留证，以及矩阵后的真实审查历史在派发前被拒绝。

### v3.10.0：gemini（Antigravity CLI `agy`）可以当作者

Yuan 2026-11-19 解除 ADR-21 的 G2 限制，2026-11-21 定为 v3.10.0，在 v3.9.0 之后发布，用来在真实项目的小 work item 上试用 gemini 作者。

**改动**
- `author_vendor: gemini`（或 `--author-vendor gemini`）让 agy 跑 PLAN 和 EXEC 的作者回合；finisher、docs writer 和 POLISH-Q writer 跟随作者的 vendor。没有设置 `gate_vendor` 时，ADR-10 的默认 gate 也跟着变成 gemini，所以需要同时给 `gate_model`；想要跨厂商把关就显式设置 `gate_vendor`。
- gemini 没有默认模型，gemini 角色必须给 `*_model`（例如 `gemini-3.8-flash`），effort 默认 `medium`。
- 作者回合：`agy --sandbox`，加本回合专用的 settings，只允许写工作区（不允许写 run 目录），允许读文件和执行命令，禁止 URL 和 MCP；作者用 `--conversation` 接着上一轮的对话（门审 FAIL 后的修复轮也是），新开的 writer 不接对话；作者用自己的 `TMPDIR`。
- 回合结束后的检查和 Claude 作者相同（git HEAD 和控制文件，lifecycle writer 另查 refs 和 index，全局配置和 coordinator context），另加 run 目录的文件检查。没有 conversation id 的 gemini 回合按失败处理（fail closed）。
- 只支持 macOS；Windows 仍然拒绝（GM1）。

**真实 run**（玩具仓库，gemini-3.8-flash 作者，claude-haiku-5-5 reviewer，codex gpt-6.2-astra 门审）：PLAN r1 和 EXEC r1 通过，门审 FAIL 两项 HIGH，gemini 接着对话在 EXEC r2 修好，reviewer APPROVE，没有第二次门审，走完 lifecycle 后 ACCEPTED。

没有新增必须的配置，已有的 run 和配置不受影响。

### v3.9.0：门审每个 work item 只跑一次，并有固定的答案格式

Yuan 的定义：门审是没有历史的严格对抗性检查，对照工作目标和改动给出符合或不符合；不符合时写明理由和修法，交给执行方修改，再由 reviewer 复审，确认门审意见都修了，这一轮 approve 就通过。之后不再门审，但 reviewer 每一轮都带上门审要求修改的意见。

**1. 每个 work item 一次门审**

- 门审每个 work item 只跑一次：去掉所有 `gate_ran=False` 重置，`force_gate_after_reject` 退役。门审之后的生命周期改动（FINISH、POLISH-Q、SECURITY、writer 重放、ADVFIX）只交 reviewer（开了 shadow 时加 shadow）复审。post-DONE 的 reject 走作者 → reviewer，不再门审；reject 说明在之后每一轮 review 里都带上。report 模式同样只门审一次。

**2–3. PASS/FAIL、证据与答案校验**

- 门审答案新格式 `gate_schema`：verdict PASS/FAIL、`criteria`（逐条验收标准，met + 证据）、`fail_items`（basis、criterion、blocking_class、evidence、smallest_change、proof）。FAIL 没有项、项缺字段、PASS 但有未满足的标准、PASS 却带项，都算格式错误：本次门审重新派发一次，仍错误就 HOLD「malformed gate verdict」。门审提示重写；lint needle `gate_fallback_prompt_blocking_rubric`、`gate_fallback_prompt_inline_labels` 换成 `gate_fallback_prompt_fail_basis`、`gate_fallback_prompt_fail_item_fields`。
- 门审答案的每个必填键先查存在和类型，缺键走格式错误路线，不会 KeyError；每个 `met: false` 的标准都必须有一条 basis criterion、文字一致（忽略空白差异）的 FAIL 项，否则算格式错误。
- 格式错误 HOLD 之后 resume 会重新尝试拿到有效的门审结论，算一次新的有限尝试（一次 + 一次重派），之前的回执都保留。
- R2：门审回复无法解码（不是 JSON、verdict 为 null）、格式错误和证据错误（verified_claims 等）共用一次重派，然后 HOLD；verdict 为 null 不再崩溃。
- CLI 失败和超时直接 HOLD，不消耗格式错误重派机会。

**4. FAIL 项交给 EXEC reviewer**

- 门审的 FAIL 项持久保存在 `gate_fail_items`；之后每一轮 EXEC reviewer 提示都列出未关闭的项（"Mandatory gate checks"），只能以 `fixed` 关闭，`withdrawn` 会被拒绝、项保持打开。RF-5 照旧。

**5. 统一阻塞门槛和 backlog（Q1、Q2）**

- S3 唯一的阻塞门槛（item 5）：所有发现格式（reviewer、shadow、specialist、docs reviewer、security reviewer）新增必填 `category`（correctness、data-loss、security、money、other）和 `reachability`（正常使用怎样触发）。只有严重度阻塞、类别属于前四类的行才阻塞；其余（文案、风格、文档措辞、额外健壮性等）一律记录、不阻塞、进 BACKLOG。程序自己生成的行（测试失败、独立性扫描为 correctness；密钥扫描、敏感路径为 security；门审 FAIL 项按 blocking_class）自带类别，阻塞行为不变；没有 `category` 的旧行按原严重度处理。所有审查类提示改成同一条规则，并加上 owner 的威胁模型句（`THREAT_MODEL_SENTENCE`）。`agents/*.md` 没有改，冻结的角色清单不变。
- S3：只剩非阻塞行的 REVISE 在任何一轮都直接算 `APPROVE_WITH_ADVISORY`，不再进修复轮；V317 的「每阶段一次 advisory 修复」（`advisory_repair_attempts`）从交付流程里删除。EXEC 仍要求同一棵树、观察到测试通过和 reviewer 自己的运行证据，否则照旧作为普通 REVISE。`--advisory-fix-round` 保留，只作为 code-quality-loop 的显式选项（owner Q2）。
- S3：DONE 时所有仍未关闭的非阻塞行写进 run 目录的 backlog（`backlog.md`，带发现编号）；`accept` 时追加到工作区的 `BACKLOG.md`（没有就新建，带 `## P2` 标题；已有则追加到末尾；每行 `- <summary> (review-loop run <id>, <file>) (added YYYY-MM-DD)`，重放的 accept 不会重复写）。lifecycle on 且 auto_commit 时这些行进入被接受的那个提交；没有提交时留在工作区，accept 输出会说明（owner Q1）。
- S3 现场用例（poker-tools 1b959a22、3812c747）：changelog / 文档措辞的发现（category other）不阻塞、不进修复轮、不 HOLD；文档写错了用户会照着做的行为时属于 correctness，仍然阻塞（交回 DOCS writer）。
- 阻塞类别的发现 reachability 为空时仍然阻塞（不会因为答案不完整被降成非阻塞）。
- `--advisory-fix-round` 只用于 code-quality-loop：没有 `--review-only` 的新 run 直接拒绝；accept 时的 BACKLOG.md：auto_commit 先把新文本作为 blob 放进提交树并写进投递日志，提交成功后才写工作区，提交失败不再留下 coordinator 自己造成的改动；BACKLOG.md 是符号链接、不是普通文件或被 git 忽略时不写，行留在 run 的 `backlog.md` 并打印 NOTE；写进提交前核对提交树里确实有这些行。

**6. EXEC 轮数和停止规则（research-rc R1–R6）**

- **R1** 门审前 EXEC 审查轮上限默认 3（`--max-exec-rounds` 默认从 4 改为 3，键名不变）。
- **R2** 门审只跑一次，FAIL 后自动给一轮修复、最多再一轮，仍有门审项未关闭就 HOLD 并建议把剩下的门审项拆成新 work item（新 HOLD 原因 `GATE_SPLIT_REASON`，取代 S1 的 `gate_fail_extra_round()`）；门审 FAIL 后的修复审查（持续到修复审查通过）只有门审项和这次修改引入的阻塞回归（reviewer 在 reachability 开头写 `regression:`）能挡住通过，其余新发现进 BACKLOG（owner 11-20 裁定）；之后 FINISH、writer 的复审照常按阻塞门槛，writer 引入的回归仍会挡住并回滚。最初的 S1 / Q3 方案在 EXEC 到上限时只额外给一轮，旧 HOLD 理由为「EXEC round limit reached after adversarial gate」。R2 取代该方案。
- 门审 FAIL 的修复范围一直持续到某次修复审查通过（`gate_fail_round.closed_at`），不再在最后一个门审项关闭时结束；范围内 shadow 的阻塞发现先标为待确认，由 persistent reviewer 在同一棵树上确认（still_open 才阻塞）或撤回，确认这一轮不派作者、不占轮。
- **R3** 总轮数硬上限正好 5，不随 `--max-exec-rounds` 提高（设到 5 以上也在第 5 轮停，HOLD 写明 R3），操作员可用 `resume --add-rounds` 追加轮数；计入次数的 reject 和显式启用的 ADVFIX 也各有额度。
- **R4** (a) 只剩非阻塞项且证据齐全时通过，未关闭的项进 backlog。(b) 同一非门审阻塞发现连续两次审查被标 still_open → HOLD 问 owner，(c) 有过 approve 之后连续两轮各带来新的阻塞发现 → HOLD 建议拆分。R4c 的连续计数也算 shadow 新提出的阻塞行。
- **R5** FINISH、POLISH-Q、DOCS、SECURITY 阶段写入、writer 重放 / 回滚、CLI 失败和超时都不算轮数；reviewer APPROVE 只因缺少沙箱无法提供的测试证据被改成 REVISE 时，不占轮数，直接 HOLD 要求 `attach-verification`（`TEST_EVIDENCE_HOLD`），resume 后 reviewer 复审同一棵树。只剩非阻塞行、只差测试证据时直接 HOLD 要求 `attach-verification`，不再派作者；EXEC 批准缺少测试结果的 HOLD 原因末尾加上同样的恢复办法。
- **R6** FAIL 写明未满足的验收标准或缺陷所属的阻塞类别、证据、最小改动及验证修复的办法。
- 每个轮数 HOLD 打印一行 `NOTE: round rule <R…> stopped the run`，`round_limit_hold` 里记 `rule`；R4 的 HOLD 只能用 `resume --add-rounds N` 继续（两条连续计数随之清零）；原有的 `EXEC round limit reached` 原因文字不变。
- 调用上限沿用原值，作为独立的保护上限。

S3/S4 第 3 轮修复（Sol R2 F5、F7、F8、F10、F11、F12）：v3.8.x 恢复时，HOLD 或重试的未计费作者回执不计入 EXEC 轮数和门审 FAIL 基线。shadow 确认属于同一轮审查，确认的新阻塞项计入 R4c。只剩非阻塞发现且只差测试证据时，HOLD 等待 `attach-verification`；配置的测试返回非零退出码时，HOLD 显示失败信息。附带建议的批准依赖操作员验证时，在 reviewer 回执中记录验证编号，以便目录树变化后在派发门审前 HOLD。追加仓库 backlog 沿用 Git 已跟踪的路径拼写，提交清单和日志重放都使用该路径。shadow 提出的有效发现若不在门审修复范围内，保留类别并作为未关闭的非阻塞项进入 backlog；只有判断错误的发现才撤回。

**7. 后续写入、拒绝和当前树（Q4）**

- 过期检查只绑定 reviewer 审过的树。FIELD-31、FIELD-11 的 fresh 条件改为：开了 shadow，或门审还没跑过。
- DOCS 不再重开 EXEC：写到 docs 白名单之外的改动直接回滚并记录（回滚失败才 HOLD）；docs 审查 REVISE 交回 DOCS writer 修改。
- 门审后 stop-after-gate 路线（lifecycle off）在 DONE 前也检查 reviewer 审过的树；树变了就再排一轮 reviewer，门审结论不变、不再门审。
- writer 重放遵守 `--shadow off`（不派 shadow，新输入扫描条件也一样）。
- post-DONE reject 的修复即使只改了文档，也交持久 EXEC reviewer 复审（带 reject 说明），不再走 docs-only 捷径；docs-only 审查的 REVISE 交给 DOCS writer，不再交 EXEC 作者。
- R2：reject 修复在 EXEC reviewer approve 之前一直由它复审，期间有未关闭的 EXEC 阻塞项时不走 docs-only 捷径。
- R2：触发 reject 上限 HOLD 的那条说明会保存下来，操作员改动并 resume 后带进作者和 reviewer 的提示，但不额外增加轮数（`over_limit` 记录不计入轮数和阶段预算）。
- DOCS reviewer 对 DOCS writer 不能改的路径（代码注释等）提出的发现不阻塞：记到 run 目录的 backlog（state 的 `backlog` 列表和 `backlog.md`），不再触发 DOCS 修复。
- 门审前，如果 reviewer 的批准依赖操作员验证记录、而当前树没有绑定的记录，直接 HOLD（与 R5 同一句），不再派出门审（现场：poker-tools S1c 门审跑了 33 分钟后才因缺记录 HOLD）。

**8. 厂商配置**

- 默认 `aba`（门审沿用 author 的厂商）。默认 Codex/Claude 组合可设 `gate_vendor: claude` 使用 `abb`。两种配置均有测试。

**9. 场景矩阵**

- S7：交付计划在 `plan.md` 中写 `## Scenario matrix`，按 `docs/protocol/scenario-matrix.md` 的七个通用维度列场景、预期行为和测试 ID，或给出 `N/A` 理由。只有阻塞类场景需要测试行，简单的文档、重命名或纯配置/文本改动可以写 `Trivial: <reason>`。矩阵缺失、维度缺少内容或首行的 `Trivial` 缺少理由时，coordinator 记录 correctness 阻塞项，把 PLAN 的 APPROVE 改为 REVISE，修正后自动关闭该项。第 3 轮放宽检查，忽略说明、非三列的行和重复标签，支持编号写在加粗标签内。PLAN reviewer 查覆盖是否完整，EXEC reviewer 和 fresh shadow 每轮查实现与测试证据。review-only、code-quality-loop 和 review-pr 跳过矩阵要求。
- S7/S8：单次门审核对每行的测试通过证据，并检查是否有缺失矩阵、错误的 Trivial 声明或遗漏的阻塞类场景。缺少阻塞类场景时，FAIL 项要求 `add row + handling + test`。补充行放在对应测试附近，由 EXEC reviewer 确认修复。

**10. 门审范围**

- 未满足验收标准或出现标准之外的阻塞类缺陷均可导致 FAIL。每轮 reviewer 和 fresh shadow 负责边界场景的审查深度，非阻塞边界问题进 BACKLOG。

**升级须知：进行中的 v3.8.x run**

- 旧 run resume：已经有门审回合、`gate_ran` 仍为 False 的旧状态不会再门审；v3.8.6 保存的门审结论（包括已存回执、发现还没记账的状态，以及「EXEC round limit reached after adversarial gate」HOLD）里有效的阻塞项（critical/high 且 rubric 完整）转成 `gate_fail_items`（basis `legacy`），已有账本编号沿用，然后按门审 FAIL 的修复路线走（适用 R2 的 1+1 轮及 R3 硬上限）；`--add-rounds` 照常可用。
- R2：v3.8.6 保存的每一次门审结论（包括 reject 之后的第二次）里的阻塞项都转成 `gate_fail_items`，未交付的进入修复；report 模式保存的旧门审结论 resume 时走 POLISH-Q，不排 FINISH 或作者。
- S4：`resume` 没给 `--max-exec-rounds` 时沿用 run 保存的值，所以旧版本按默认 4 开的 run 升级后可以直接 resume，不会因为新默认 3 被拒（显式给了不同的值仍然拒绝）。
- S4：调用上限不变。v3.8.x 保存的 `writer_replay_rounds` 不再增加上限；`EXEC round limit reached after a FINISH write / SECURITY-stage change / writer pass` 这些原因只为识别旧状态保留。
- resume v3.8.x 保存的 run 时按已保存的回合重算 EXEC 轮数（FINISH/DOCS/SECURITY 写入、writer 重放和 POLISH-Q 修复不计），已保存的门审 FAIL 以门审前的轮数为基线，最多再给 1+1 轮（`round_rules` 标记，只重算一次，只会调低）。
- 若在新的安装目录继续，旧的冻结角色清单可能仍绑定原安装的 `agents_dir`，导致 HOLD（F10）。仍可从原安装路径恢复符合角色清单的 run。

**后续 BACKLOG**

- F10：允许在校验冻结清单及 agent 文件名和哈希后重绑安装路径。见 [BACKLOG P2](BACKLOG.md#p2--normal) 的安装路径条目。
- 按领域扩展场景矩阵的检查项。
- 门审调研后续 GR-1 至 GR-7 见主分支的 [BACKLOG P1](BACKLOG.md#p1--high-priority)。

**按意图更新的测试断言**（原来钉的是重新门审或旧的门审答案格式）：`test_block_class`（单次门审阻塞只计一次）；`test_advfix`（ADVFIX 复审不再门审）；`test_d09_c1b2`（保留写入的重放不门审，原"重放门审回滚"测试改为 `test_a_replay_is_never_gated_so_a_gate_cannot_roll_it_back`）；`test_gemini_vendor`、`test_v325_cfg`、`test_v317ct`（门审 verdict 改为 PASS）；`test_review_report_transitions`（FAIL）；`test_l100`（W 门审 HOLD 改为额外一轮 REVISE → HOLD，之后不再门审；polish 修复后无门审）；`test_operator_verification`（docs 发现由 DOCS writer 修，白名单外写入回滚并记录）；`test_v316`、`test_v317_once`、`test_v317b`（非阻塞行改由 reviewer MINOR 产生，门审不再报非阻塞项；send-back 后无门审）；`test_v317fa`（报告显示门审 FAIL 项）；`test_v317p`（新门审提示句子）；`test_v317`（保留写入后无门审）；`test_v317fc`（stage 上限后无门审；DOCS 上限测试改为白名单外写入回滚、不占 EXEC 轮）；`test_v318cap`（基线去掉旧版门审的 `CLASS_LABEL_GUIDANCE`）；`test_v317wr`（writer 重放不门审：门审来源的回滚测试改为"重放不门审"，轮数上限和 resume 测试改用 reviewer 来源）；`test_real_coordinator`（reject 后作者 → reviewer 不再门审；operator note 不再强制门审；门审不再产生非阻塞行；生命周期门审阻塞修复后不再门审；格式错误的门审答案重派一次后 HOLD）；`test_worktree_lifecycle`（FINISH 写入、specialist 修复、reject、旧状态重放之后都不再门审；过期检查之后 `gate_ran` 保持 True；docs 审查 REVISE 交回 DOCS writer、不占 EXEC 轮，在 EXEC 轮数上限也不用加轮；DOCS writer 写到白名单外的代码、受保护路径或删除文件时回滚并记录，不再重开 EXEC 或 HOLD）；`test_v319hold`（拒绝上限后操作员改动、上一版本保存的门审轮数上限 / 调用上限 HOLD、门审拒绝后的修复，都只由 reviewer 复审、不再门审；门审 FAIL 落在轮数上限时多给一轮，不再 HOLD）。fake 的 `FAKE_DOCS_FIX_FAILS_ONCE` 改为作用在 DOCS writer 上。R1 修复后的断言更新：`test_d09_c1b2` 的 "shadow off 时重放仍跑 shadow" 改为 `test_a_writer_replay_honors_shadow_off`（不派 shadow）；`test_worktree_lifecycle` 的 docs-only reject 改为先交 EXEC reviewer 复审、不再有 docs-only receipt，操作员记录测试不再断言 `docs_only`。fake 的门审在 blocking-class FAIL 时把标准标为已满足（未满足的标准必须有对应 FAIL 项），新增 `FAKE_DOCS_REVIEW_CODE_COMMENT`。R2 修复后的断言更新：`test_real_coordinator` 中 gate 角色 verified_claims 一直为空时，HOLD 原因改为 `malformed gate verdict: approval requires nonempty verified_claims`（门审共用一次重派）；`test_v317wr` 的轮数上限测试改为由 reviewer 在部分回滚后提出保留的阻塞项，并断言该行 fixed。没有观察到成功测试的门审 approval 仍按 V324 立即 HOLD，不计入格式错误重派。fake 新增 `FAKE_GATE_REPLIES`、`FAKE_EXEC_REJECTION_DOCS_REVISE_ONCE`。 S3/S4 的断言更新（新的阻塞门槛和轮数规则有意改变了这些行为）：`test_v317_once` 重写（只剩非阻塞行的 REVISE 在第一轮就以 APPROVE_WITH_ADVISORY 退出，不再有 advisory 修复轮和每阶段一次的计数；EXEC 仍要求同一棵树和测试证据）；`test_v317g1`（advisory 修复次数测试改为 `test_an_advisory_only_revise_is_an_approval_without_a_repair_attempt`；预置行改为 origin_round 0，'attempt-used' 情形改为 'stale-tree'）；`test_v317_plan`（PLAN 只剩 advisory 时 1 轮即退出；`test_one_round_left_returns_to_the_plan_author` 改为 `test_one_round_left_also_advances_to_exec`）；`test_v317p`（账本处置提示里 'Blocking rows' / 'Every other row' 两句加上 category 和 reachability）；`test_v316`（第一次 advisory REVISE 就退出；门审项仍未关闭时 HOLD 原因改为 `GATE_SPLIT_REASON`；writer 重放不占轮数）；`test_l100`（W 门审 HOLD 改为 R2 拆分 HOLD，exec_rounds 3；polish 修复在上限处不占轮数、直接 DONE；上限测试改为扩展只算一次、writer 重放不算）；`test_v317fc`（FINISH 写入在上限处不占 EXEC 轮）；`test_gate_once`（Q3 的两条测试改为 R2：门审 FAIL 落在上限时照样给修复轮，两轮修复后门审项仍未关闭就拆分 HOLD，`--add-rounds` 继续且不再门审；删除只开一次的开关测试；旧状态测试按 `gate_fail_round` 断言）；`test_v324_test`（R5：只因沙箱测试失败被改成 REVISE 的 APPROVE 不占轮数，直接 HOLD `TEST_EVIDENCE_HOLD`、next 仍为 reviewer；持续失败在 shadow 之前就 HOLD；最后一轮也是这个 HOLD 而不是轮数 HOLD）；`test_advfix`（exec_rounds 2，不再有 `writer_replay_rounds`）；`test_review_only_entry`（被接受的提交里多了带 `(review-loop run` 行的 BACKLOG.md）；`test_d09_f2`（"打开的 writer 重放保留普通轮数"改为 `test_a_writer_replay_uses_no_round_so_the_limit_stays_ordinary`：旧状态里的 `writer_replay_rounds` 不再影响上限）；`test_d09_f`（F3 的回放额度测试改为 `test_a_writer_replay_leaves_the_exec_limit_unchanged`；上限处的回放和部分回滚后的复审 exec_rounds 都是 1）；`test_d09_c1b2`、`test_d09_c1b3`（保留写入的回放、回滚都不占轮，exec_rounds 2 → 1；review-only 测试改名为 `test_a_review_only_run_counts_its_review_rounds_but_not_the_finish_write_or_the_replay`，4 → 2）；`test_v317`（回放保留 / 回滚后 exec_rounds 1、没有 `writer_replay_rounds`；默认上限 4 → 3）；`test_v317wr`（回滚后只有作者修复轮计数，exec_rounds 3 → 2）；`test_v317b`（FINISH 写入在上限处的 HOLD + withdraw 测试改为 `test_a_finish_write_at_the_round_limit_reaches_done_without_a_withdrawal`）；`test_v319hold`（门审 FAIL 落在上限时断言 `gate_fail_round` 而不是 `gate_extra_round`）；`test_v325_note`（"FINISH 写入到上限后 HOLD 再留言"改为第一轮 REVISE 的 R1 HOLD 再留言，留言交给 `--add-rounds` 之后的 EXEC 作者）；`test_progress`（比较 quiet 和普通输出时把 run 目录换成占位符，因为新增的 run backlog NOTE 带各自的目录）；`test_real_coordinator`（"非最后一轮的 MINOR REVISE 保留修复循环"改为 `test_a_minor_only_exec_revise_exits_in_the_first_round`：1 个作者、只有 APPROVE_WITH_ADVISORY）；`test_worktree_lifecycle`（"FINISH 写入到上限 HOLD"改为 `test_a_finish_write_at_the_exec_round_limit_uses_no_round`；POLISH-Q 修复在上限处照常交给作者写、不 HOLD；SECURITY 阶段树变化后重放 EXEC 不加轮数）；第 2 轮：`test_rounds_threshold` 的阻塞单元测试改名为 `test_a_row_blocks_with_a_blocking_severity_and_category`（空 reachability 的 money 行改为阻塞），R2 门审后测试加回 R4c 用例并新增“回归之后再出现普通发现”用例；`test_v317p`（账本提示句去掉 reachability 条件）；`test_v317_once`（只差测试证据的三个情形改为 TEST_EVIDENCE_HOLD、next 为 reviewer、不占轮；“failed”情形改名 other-command，因为它跑的不是配置的测试命令）；`test_v317ct`、`test_v324_test`（缺少测试结果的 HOLD 原因末尾加 `TEST_EVIDENCE_GUIDANCE`）；`test_v316`（上限处“没跑测试”“没有运行证据”两种情形改为 TEST_EVIDENCE_HOLD）；`test_v317b`（第二次 send-back 只差测试证据：改为 HOLD → attach-verification → resume 复审同一棵树到 DONE，再在 DONE 撤回 advisory 行）；`test_gate_once`（v3.8.6 门审上限 HOLD 加轮 resume 后也会重建 `gate_fail_round`）；`test_field23_repo_text_scan`（操作员备注测试的 REVISE 改用阻塞发现，因为只有 MINOR 且缺测试证据时现在会 HOLD，不再交回作者）。fake 新增 `FAKE_FINDING_FIELDS`、`FAKE_POST_GATE_FINDING`。

**按意图更新的测试断言（S3/S4 第 3 轮）**

- `test_rounds_threshold` 新增六条回归断言：旧状态的作者 HOLD 和重试不提高两处计数；连续两轮确认不同的 shadow 回归后 R4c HOLD；仅有建议时测试退出码 1 直接 HOLD 并显示失败；附带建议的批准记录操作员验证编号，改动目录树后不派门审；accept 和日志重放都保留已跟踪的 `Backlog.md`；有效的非回归 shadow 发现保持打开、保留类别并进入两处 backlog。原有断言保留。

**按意图更新的测试断言（S3/S4 第 4 轮）**

- `test_v316.RoundLimitStillOpenTests.test_a_failing_test_no_evidence_or_another_tree_at_the_limit_holds`：测试失败的子用例仍在同一轮 EXEC 审查进入 HOLD，原因按 F8 改为 `TEST_EVIDENCE_HOLD`，并包含测试退出码和输出。

**按意图更新的测试断言（S7/S8）**

- `test_v318cap`：默认 EXEC reviewer、shadow 和 gate 提示的逐字节比较新增矩阵提示后缀的断言，并继续比较原有提示和派发环境。
- PLAN 测试数据：`fake_cli` 默认返回有效的七维矩阵。`test_field11_plan_ledger_ids`、`test_real_coordinator`、`test_v316`、`test_v317_once`、`test_v317_plan`、`test_v317p` 的手写计划也补上矩阵，保留原有的路由与断言。
- `test_real_coordinator.test_full_fake_run_forces_both_revisions_and_shadow`：提示行数上限（60）不再计入引用的 plan 场景矩阵行（这些是工作项自己的数据，不是提示膨胀）；提示里的检查清单改为七行摘要加完整规则文件路径。
- `test_v324_test.test_advisory_revise_at_the_limit_exits_with_current_record`（未附验证记录的子用例）：只剩建议项、唯一障碍是测试证据时，S3 R3 F8 起 HOLD 原因是要求 attach-verification 的测试证据 HOLD（不占轮），不再是 'EXEC round limit reached'。
- 新增 `test_scenario_matrix`，覆盖表格和列表解析、PLAN 退回及修正、EXEC 和 shadow 提示、门审覆盖审计及只复审一次门审提出的缺口，以及 review-only 豁免。
- S7 第 2 轮 `test_scenario_matrix`：新增同一行 `N/A`（含冒号写在加粗里的 `**X:** N/A: …`）、七维编号清单及修复提示绝对路径断言。旧版已批准且无矩阵的 PLAN 恢复后跳过矩阵审计，门审断言由 FAIL 改为 PASS。3.9 下批准的 PLAN 缺少矩阵或误称 `Trivial` 时仍断言 FAIL。
- S7 第 3 轮 `test_scenario_matrix`：畸形行只在该维度没有有效内容时触发缺项提示，去掉行号和格式错误断言；首个内容行带理由的 `Trivial` 允许后续说明；带理由的 `N/A` 可与场景行并存，也可写在单元格中。新增两份现场 PLAN 矩阵的通过断言，并覆盖空矩阵、重复标签和含维度关键词的长说明。

### v3.8.6：plan 里由 work item 用词组成的斜杠列表不再被当成路径

现场问题（gg-pipeline WI-413，v3.8.5）：EXEC r5 APPROVE 后，gate 因「gate independence check rejected history in context/plan.md: Opus」HOLD。plan 第 98 行是 "`…/firstread_1113` (terra/Opus/sol roles)"，terra 和 sol 是这个项目的 reader 名字。FIELD-34 只放行两个普通词之间一个斜杠（`Claude/Codex`），以及全是模型名的长链（`Claude/Codex/Opus`），所以三段链 `terra/Opus/sol` 被当成路径，裸名 Opus 不算正文。已经批准的 plan 改不了，run 只能停在 gate 前。

**改动**
- plan 里三段及以上的斜杠链，如果每一段要么是模型名，要么是冻结 work item 里单独出现过的词（至少三个字母），按正文处理。
- 照旧拦：`readers/opus/cache`、`a/codex/b`（"a"、"b" 太短，不算 work item 用词）、链后面接署名动词（`terra/Opus/sol approved`）、链后面还有路径段（`terra/opus/sol/cache`，其中 cache 不是 work item 用词）、`.codex/`。
- 没有新增配置键，没有改 `agents/*.md`，冻结的角色清单不变，正在跑的 run 直接 resume，gate 会重新检查输入。

### v3.8.5：独立性扫描不再把"关于工具本身"的改动当成审查历史

现场问题（gg-pipeline WI-413，把 sol reader 切到固定版本的 codex-cli 0.166.0）：每一轮 EXEC 都被独立性扫描加一条 MAJOR「the change writes review history into the code」，reviewer 原本 APPROVE 也变成 REVISE；到最后一轮会变成 gate 输入检查 HOLD，withdraw 也撤不掉。列出的 189 处几乎都是 `"provider":"codex"` 这类无辜的行。

**原因**
- 真正命中的是带工具名的目录路径（`runs_live/codex_0166/`、JSON 指针 `/board/log/0/plan/codex_read_units/`），以及新文件里路径末尾的二进制名 `node_modules/.bin/codex`（裸名豁免要求每处都是正文用法）和 `# noqa: F401`（看起来像发现编号）。
- 定位时按标记词（`codex`）在新增行里找子串，所以每一行带 codex 的新增行都被列出，指向的位置不对。

**改动**
- patch 和 `plan.md` 里的工具名目录路径：冻结的 work item 把这个工具当作一个独立的词写出来时（`claude-opus-5-5` 这类模型 ID 不算），算仓库主题、不算审查历史（plan 会照抄这些路径；真实 run 验证时 gate 曾因 plan 里的 `/opt/runs_live/codex_0166/` HOLD）。点目录（`.codex/`、`.claude/`）和沙箱临时目录（`claude-501`）属于工具状态，照旧拦。
- 路径最后一段是工具名（`node_modules/.bin/codex`）时按文件名对待，和带点的文件路径一样；前面的目录是工具自己的目录（`codex/`、`.codex/`；patch 里还有 `claude-501/`），或者后面紧跟署名动词（`GPT/Codex signed off`）时，照旧拦。plan 里沙箱临时根目录先被遮掉，所以 `/tmp/claude-501/codex` 在 plan 里按文件名放行。
- `# noqa:` / `# ruff: noqa:` 后面的 lint 规则码不算发现编号；同一行其他位置的 `F042` 照旧拦。
- 定位只列出包含真正匹配文本（例如整段路径）的新增行；整段文本不在单独一行上时，退回按标记词找。

**按意图更新的测试断言**：`test_v303a` 里"work item 写了 Astra 时 `/opt/astra-tools/` 仍被拦"改为用点目录 `/opt/.astra/`（仍被拦）；`/opt/astra-tools/` 这种情况现在放行，`test_v385_path` 用同一类路径（`codex_0166/`）覆盖。


- 不变的：审查叙述、裁决词、"Codex approved" 这类署名、发现编号照旧拦；没有新增配置键，没有改 `agents/*.md`，冻结的角色清单不变，正在跑的 run 直接 resume。

### v3.8.4：POLISH-Q 不再因沙箱跑不了的测试卡死

现场问题（poker-tools run 4c1e6a6d、fe39d674）：配置的测试要起本地 PostgreSQL，角色沙箱里起不来。POLISH-Q 的 specialist（silent-failure-hunter、code-reviewer）因此报 MAJOR「测试命令在我这里失败」，而操作员附的宿主机记录在同一棵树上是 exit 0。作者没有可改的东西，run HOLD「POLISH-Q fix left the tree unchanged」；改了别的东西后，specialist 在新树上又报一次，最后 HOLD「POLISH-Q specialist budget exhausted」。specialist 的发现不能用 `withdraw-findings` 撤回，run 到不了 DONE，只能弃用。

**改动**（Yuan 2026-11-18 选定）
- specialist 提示：当前树有操作员记录时，记录块后面加一条规则：配置的测试只因环境原因在沙箱里失败、且上面的记录在这棵树上跑通了，就算已解决，不要把这次失败报成发现；其他失败照常算。没有记录时提示逐字节不变。
- `withdraw-findings` 新增允许的状态：POLISH-Q 修复 HOLD，即「POLISH-Q blockers remain after the fix」「POLISH-Q fix left the tree unchanged」「POLISH-Q specialist budget exhausted」。在这几种 HOLD 下，specialist 的发现可以撤回；带安全标记且严重度会阻塞的行仍然不能撤回。在别的状态下，specialist 的发现照旧不能撤回。
- 撤回最后一个阻塞行后，run 改走 POLISH-Q 修复写入后的那条路：新的 EXEC epoch（reviewer，然后 gate），然后 FINISH 和 POLISH-Q。POLISH-Q 只看上次完成的 specialist 一轮之后改过的路径；如果当前树就是那一轮审过的树，就不派 specialist。新 epoch 会重新计算每个 specialist 的次数，但整个 run 的 POLISH-Q 调用总上限不重置。预算在 POLISH-Q 一轮进行到一半时用完的，那一轮的请求直接丢弃。run 保持 HOLD，打印一行 NOTE，由操作员 `resume`。specialist 看不到操作员的撤回决定，所以后面对改动路径再审一轮时，同一点可能再被提一次，到下一个 POLISH-Q 修复 HOLD 再撤回即可。
- 没有放宽的：「POLISH-Q call budget cannot cover the re-reviews of this fix」这个 HOLD 不在允许撤回的范围内（不在这次批准的三种 HOLD 里）。
- 没有新增配置键，没有改 `agents/*.md`，冻结的角色清单不变，正在跑的 run 可以直接 resume。

### v3.8.3：EXEC 作者能看到操作员的验证记录

现场问题（poker-tools run 9156fede）：配置的测试命令要在本地起一个 PostgreSQL 集群，角色沙箱里 `initdb` 失败（shmget 不允许）。reviewer 原本 APPROVE，但被测试失败行（F002 MAJOR test-failure）改成 REVISE；EXEC 作者也跑不了这个测试，于是 HOLD。操作员在宿主机上跑通测试并用 `attach-verification` 附上记录（V001，绑定当前目录树）后 `resume`，派发的又是作者。作者的提示里看不到这条记录，再跑测试、再失败、再 HOLD。FINISH 从 v3.7.1 起就能看到记录，EXEC 作者一直没有。

**改动**
- 当前目录树有操作员记录时，EXEC 作者的提示里附上和 reviewer、FINISH 相同的「Operator-verified evidence for this exact tree」块，外加一条规则：如果某个发现只是配置的测试因环境原因（例如沙箱里起不了数据库或服务）在沙箱里失败，而上面的记录在这个目录树上跑通了，这条记录就把它解决了。此时不为它改文件，也不 HOLD，而是返回 READY 并在 body 里写明记录编号；其他发现照常修。接下来的审查照旧用同一条记录关掉测试失败行（v3.2.4 起已有）。
- 没有记录时作者提示逐字节不变；PLAN 作者不显示这个块。目录树一变，记录照旧作废。
- 没有新增配置键，没有改 `agents/*.md`，冻结的角色清单不变，正在跑的 run 直接 resume，下一次作者回合就会看到记录。

### v3.8.2：只读 Claude 回合不再因别的进程改插件记录而作废

现场问题（gg-pipeline WI-404，全 Claude 配置）：PLAN 第 1 轮的 Claude reviewer 回合跑了 884 秒，期间机器上别的 Claude 会话同时改了 `~/.claude/settings.json` 和插件记录（`~/.claude/plugins/installed_plugins.json`），整轮作废并 HOLD「claude turn changed global config: claude_settings, claude_plugins」，只能 `resume` 从头重跑。v3.2.4（V325-CFG）只放过了"只改 settings.json"这一种情况。机器上常年有好几个 Claude 会话，全 Claude 的 run 里长回合很容易碰上。

**改动**
- 效率模式下，Claude 的 reviewer、shadow 或 gate 回合（只读，两个文件都写不了）期间，如果全局配置发现只涉及 `claude_settings` 和/或 `claude_plugins`（内容改动），回合也没有被作废，就保留这一回合的结果。插件记录的改动前后 sha256 记在回执的 `global_config_changes.concurrent_plugins_change` 里（settings 照旧记在 `concurrent_settings_change`），各打印一行 NOTE；下一回合照常重新取基线。
- 不变的：作者回合仍然 HOLD 并提示改动可能来自别的进程；只有插件记录、且是正常插件升级时，仍走 v2.10 的记录方式（`plugin_update`、`next_turn_registry`）；文件读不出或不是合法 JSON 时仍 HOLD；Codex 回合不受影响。
- 没有新增配置键，没有改 `agents/*.md`，冻结的角色清单不变，正在跑的 run 直接 resume。

**按意图更新的测试断言**：`test_v325_cfg` 里"settings 和插件记录同时改动时 gate 回合 HOLD"改为保留回合并记录两项改动；新增插件记录单独改动时保留 reviewer 回合、作者回合两项同时改动仍 HOLD 的测试。

### v3.8.1：小修改后 lifecycle 不再整条链重跑

现场问题（poker-tools run 4f769bc8，range-build-tool run f3987135 同样的情况）：lifecycle 开启的 run 在第一次通过后，作者的任何改动（哪怕只改 CHANGELOG 的一句话）都会把整条链重跑一遍：EXEC 审查和 shadow、gate、FINISH、POLISH-Q（4 个 specialist 看整个 diff）、DOCS writer 和审查、SECURITY。POLISH-Q 跑了 7 次，每次都对没改过、已通过的代码提出新的 MINOR；一次只改文档的修复花了约 15 次调用。按 2026-11-08 的规则（好用优先，默认用户和模型不会做坏事，只做合理范围内的防护），这是 bug，在补丁版本里修。

**改动**
- 在每个通过点记录当时的清单（路径 → 哈希）：EXEC 收敛（`exec_convergence.manifest_file`）、每次完成的 POLISH-Q（`polish_approval`）、DOCS 通过进入 SECURITY（`docs_approval`），文件写在 `evidence/approval-<kind>-<tree>.json`。读不出或对不上的记录一律按今天的完整重跑处理，不会因此 HOLD。
- 只改文档的修复：后续 epoch 里 EXEC 作者改完后，如果自 EXEC 收敛以来改动的每个路径都在 DOCS allowlist 里或归 DOCS 所有（且不在 DOCS HOLD 集合里），跳过 reviewer、shadow、gate、FINISH 和 POLISH-Q，只对这个目录树跑一次新的 docs 审查（新的 `next` 值 `docs-review`）：`APPROVE` 进 SECURITY，`REVISE` 回到作者（算一个 EXEC 轮次）。作者 turn 结束时，绑定在 EXEC 收敛、DOCS 通过或被 docs 审查退回的 DOCS 目录树（`docs_revise`）上的操作员验证记录，如果之后只改了文档路径，就重新绑定到新目录树（记录的 `carried` 写 `by: author`），docs 审查因此能用它代替沙箱里跑不了的测试。改了别的路径照旧完整重跑。advisory fix 轮和 writer 回放保持原来的链。
- docs 审查方处理归它的未关闭 docs 行：提示里列出这些行，要求逐条给 fixed、withdrawn 或 still_open；缺了任何一条就恢复账本并 HOLD（"resume reviews again"）。只报 still_open、没有新发现的 `REVISE` 是有效答复，会回到作者。
- POLISH-Q 增量：之前已有完成的 POLISH-Q 时，specialist 只看那之后改过的路径（按通过点清单比较，恢复成基线内容的文件也算改过；删除的路径不算），提示里多一句说明；没有改动路径就不派发 specialist，直接往下走。新发现的文件不在这次增量里时照常记录，但标为 `out_of_delta` 和 advisory，不阻塞、不启动 polish 修复，账本显示 `open (advisory)`，进度显示 `+out-of-delta`。增量范围存在 `polish_scope`（不放进请求本身），中途 HOLD 后 resume 沿用同一个范围；v3.8.0 留下的进行中请求按整个改动审查。POLISH-Q 修复后的复查仍看整个改动。
- DOCS 跳过：自上次 DOCS 通过以来只改了文档路径时不再派发 DOCS writer：改了文档就只跑 docs 审查，什么都没改就直接进 SECURITY（回执带 `writer_skipped`）。
- DOCS 审查 `REVISE` 且 writer 只写了 allowlist 内的路径时，下一步是 EXEC 作者修复，不再先回 reviewer；轮数由作者 turn 计，到上限时 HOLD「EXEC round limit reached after a DOCS write」，此时普通 resume 保持 HOLD，`resume --add-rounds 1` 派发作者。writer 写了 allowlist 以外的路径照旧先回 reviewer。
- 安全标记不再提升严重度（Yuan 2026-11-10 决定）：带安全标记的发现只有 CRITICAL、MAJOR 或 SECURITY 才阻塞；MINOR/LOW 照常列出（SECURITY 阶段仍看得到），但在所有地方都不阻塞（账本阻塞判断、继任 run 的 item blocker、shadow 和 reviewer 的新阻塞、docs 审查、advisory 判断、advisory fix 轮），`withdraw-findings` 也接受它们。SECURITY 审查方的 MINOR 发现不再让 SECURITY HOLD，未关闭时列在交付报告的「未关闭的发现」里；提示改为「CRITICAL、MAJOR 和 SECURITY 发现阻止交付，MINOR 或 LOW 的安全问题按 MINOR 报告，列出但不阻止交付」。审查提示里的严重度和账本说明同步修改。解读说明：带安全标记的 gate MEDIUM/LOW 行按 gate 的规则算 advisory。
- POLISH-Q specialist 的提示多一句：长文件按行段分批读（一次几百行），先读 delta.patch 里改动的部分，再读它依赖的代码；工具输出被截断时接着读剩下的范围，不要停下或 HOLD（现场：poker-tools run d90d8a3d，Codex 的 frontend-security-reviewer 读约 3000 行的文件时输出被截断，直接 HOLD）。
- Windows：各角色的临时环境加上 `NODE_DISABLE_COMPILE_CACHE=1`（现场：range-build-tool run f3987135，`role-tmp` 里 Node 的编译缓存在 Codex 沙箱的 ACL 下变得不可读，测试失败、run HOLD，只能用管理员权限删除）。macOS 不变。
- 发现的 `file` 写成 `a.py:12:5`、`a.py, b.py`、`a.py (foo)` 这类形式时，只要其中任何一个路径在这次增量里，就算在增量内（照常阻塞），不会被误标为 `out_of_delta`。
- reject 之后的只改文档修复也跳过 gate（没有代码可测）；reject 留下的"下次必须过 gate"标记会保留到下一次完整重跑。
- 没有新增配置键，没有改 `agents/*.md` 和 `scripts/adversarial_gate_fallback_prompt.txt`，冻结的角色清单逐字节不变，正在跑的 v3.7.x/v3.8.0 run 直接 resume；它们没有通过点清单，走今天的完整重跑。

**按意图更新的测试断言**（原来钉的是旧路由或旧的安全标记规则）：`test_worktree_lifecycle` 的 docs 审查 REVISE 重放（改为作者 → docs 审查 → SECURITY）、docs 审查判定（MINOR+安全标记改为 APPROVE，新增 MAJOR+安全标记仍 REVISE）、`exec_convergence` 内容（多了 `manifest_file`）、SECURITY 提示文字；`test_v317b` 的 withdraw 排除项（安全标记行需带阻塞严重度才拒绝，新增 MINOR/LOW 可撤回）；`test_v317p` 的阻塞集合和账本说明句子；`test_real_coordinator` 的 `FAKE_EXEC_SECURITY_REVISE`（MINOR+安全标记改为 advisory）和继任 run 的 item blocker（LOW 安全行不再带过去）；`test_winscratch` 的 Windows 环境变量（多了 `NODE_DISABLE_COMPILE_CACHE`）；`test_rf_fixes`（fake 的 `FAKE_PLAN_APPROVE_SECURITY` 改开 MAJOR 安全发现，MINOR 安全发现已不阻塞）；`test_v317_once` 的阻塞组合（LOW+安全改为 MAJOR+安全）；`test_v318cap` 与 59ce540 的逐字节比较（只替换安全规则的三段说明）；`test_v304`、`test_v302w` 的空壳 coordinator 补一个空账本（docs 审查现在要列出自己的未关闭行）。

### v3.8.0：入口说明按路线加载

11-05 批准的 P3-1。以前每次进入 paired-session 都要读完整份入口说明 `paired-session-entry.md`（约 4,800 词），其中 Review-only、Code-quality-loop、Review-PR 三节只在对应路线上才用到，普通 run 也要读。

**改动**
- `docs/protocol/loading.json`：`entry-paired-session` 只含公共部分（约 2,840 词）；新增 `entry-paired-session-review-only`（约 3,280 词）、`entry-paired-session-code-quality-loop`（只有 Claude，约 3,830 词）和 `entry-paired-session-review-pr`（约 4,070 词），各自包含公共部分、Review-only 节和本路线那一节，顺序保证"上面的 review-only 入口"仍然成立。加载器不变。
- 两边的 paired-session 说明：交接时已知路线（`--review-only`、`--code-quality-loop`、`--review-pr`）就直接加载该路线的 stage；加载后才知道路线时再补加载，并用 `--loaded` 跳过已读部分。compaction 后重新加载同一个 stage；有命令在跑时照旧直接读整份文件。
- 缺节、改名或 stage 名不对仍然是 stage A 失败，不会悄悄跳过。
- `docs/protocol/loading.md` 的 stage 表和 CLAUDE.md 的说明已更新。coordinator 代码和冻结的角色清单不变，正在跑的 run 直接 resume。

**检查**：Sol 审查 APPROVE；CI 42552125086 全绿；真实 run（Opus 无界面会话，只到加载入口说明）：review-pr 请求只加载 `entry-paired-session-review-pr`，普通请求只加载公共部分。

### v3.7.2：现场问题修复（poker-tools、range-build-tool）

现场问题（poker-tools run 68b7f49e，range-build-tool run 53038f20）：下面每一项都曾让 run 停下或需要操作员手工处理，按 2026-11-08 的规则（好用优先，默认 agent 不会恶意改动）它们并不保护什么。

**改动**
- Claude 审查类角色（reviewer、shadow、gate、阶段审查和 specialist）只改了 git 忽略路径时，这一轮不再作废（现场：gate 的临时集群目录 `.cloud`，gate 因此作废三次）。和 v3.6.0 起的 Codex 审查类角色一样，保留的路径记在回执的 `readonly_ignored_kept`。改了被跟踪文件或未忽略的文件，照旧撤销并重派一次。Gemini 角色不变。
- DOCS writer 只改了 DOCS allowlist 里的路径（比如新增 CHANGELOG.md）时，操作员验证记录不再作废，而是重新绑定到新的目录树，并记在记录的 `carried`、DOCS 回执的 `opv_carried` 和提示里。DOCS 审查方沙箱跑不了测试时，不再因为"没看到配置的测试成功运行"而 HOLD（现场：V002–V004 连续三次）。其他任何改动照旧作废记录。
- `note` 在轮数上限 HOLD，以及 lifecycle 模式下等待 gate、FINISH、DOCS 或 POLISH-Q 步骤时，不再拒绝，而是排队给下一个新派发的作者类 turn（EXEC 作者、FINISH writer、DOCS writer、POLISH-Q writer）；resume 复用已记录的 writer turn 时不会再派发，note 继续等待。`note` 输出会写明谁会收到，`status` 也会显示。turn 进行中或状态不明、调用预算用完、PLAN 审查等待、SECURITY 等待、lifecycle 关闭时的 gate 等待、DONE（用 `reject`）仍然拒绝。
- `resume` 不带 `--test-command` 时使用保存的测试命令（不同的默认值或 profile 值只打一条 NOTE）；只有明确给出不同的值才拒绝，拒绝信息写明保存值和给出值。
- README 增加排障条目：macOS 上在 Claude 角色的 Bash 沙箱里起 PostgreSQL，initdb 能建 SysV 共享内存但删不掉，每次失败漏一个段，32 个槽（`kern.sysv.shmmni`）满后整机 initdb 失败。做法：在主机上跑并 `attach-verification`，或用 Codex 审查方；清理：确认没有 postgres 在跑后 `ipcs -m`，再对 NATTCH 为 0 的段 `ipcrm -m <id>`。`operator_verification.py` 的模块说明补上 FINISH（v3.7.1 起）和 DOCS 的记录沿用。
- 冻结的角色清单不变，正在跑的 v3.7.x run 直接 resume 就能用上。

**按意图更新的测试断言**（原来钉的是旧的作废或拒绝）：`test_readonly_guard` 的忽略文件作废、`.cc-writes` 加其他写入仍 HOLD 两条；`test_rvw` 里"Claude 角色仍作废"一段；`test_field23_repo_text_scan` 的 gate 等待拒绝（改为 SECURITY 等待和 lifecycle 关闭的 gate 等待仍拒绝）和轮数上限拒绝；`test_v322_field` 的轮数上限拒绝；`test_v324_test` 的轮数上限 note 拒绝（改为排队）。

**检查**：paired-session run 8ebf3e07（Opus 作者，Sol 审查和 gate）EXEC r3 APPROVE，gate 第一次 NEEDS-ATTENTION（F003：resume 的命令检查早于恢复，已修），第二次 APPROVE；Opus 终审 APPROVE；真实 run（macOS，全 Claude 角色）：审查方和 gate 写被忽略的 `build/` 时都保留（`readonly_ignored_kept`），不带 `--test-command` 的 resume 用了保存的命令。

### v3.7.1：FINISH 能看到操作员的验证记录

现场问题（poker-tools，run 68b7f49e）：EXEC 和 gate 都通过了，到 FINISH 时 finisher 在自己的 Claude 沙箱里跑配置的测试，PostgreSQL 的 initdb 起不来，于是 HOLD；而操作员在主机上对同一个目录树跑通的记录（V001）只给审查方、shadow 和 gate 看，finisher 看不到，resume 只会重复同一个 HOLD。

**改动**
- FINISH 的提示附上当前目录树对应的操作员验证记录，并说明：配置的测试只因沙箱环境原因失败（比如数据库在沙箱里起不来），而记录在同一个目录树上已经跑通时，这次失败算已解决，不要为它 HOLD；其他失败照常算。
- 没有记录时 FINISH 提示一字不变。冻结的角色清单不变，正在跑的 run 直接 resume 就能用上。

### v3.7.0：去掉 `permission-probe` 和 strict 模式

Yuan 2026-11-08 决定：核心目标是好用，默认 agent 不会恶意改动。v3.6.0 起审查方已经可以写工作区，默认模式本来也不需要 probe，所以 probe 和 strict 模式整个去掉。

**改动**
- `permission-probe` 动作去掉：调用时直接拒绝，提示 run 不需要它、被 HOLD 的 run 用 resume 继续。`--skip-probe` 保留为隐藏的空操作；`--accept-unverified-codex-cli` 跟 v3.6.0 默认模式一样只打 NOTE；`--accept-probe-skip`、`--accept-unverified-claude-author` 照旧拒绝。旧脚本照常能跑。
- strict 模式去掉：`--strict` 和 `safety_mode: strict` 只打一条 NOTE，按默认模式继续；以 strict 模式保存的 run 续跑时改用默认模式。
- 以前 resume 遇到操作员程序或 PATH 变化、冻结的 gate prompt 变化、lifecycle-off 的 reviewer 命令块变化时会 HOLD，要求先跑 probe 重新冻结；现在自动重新冻结，打一条 NOTE 后继续。冻结的角色派发配置变化仍然 HOLD。
- 冻结的角色清单与 v3.6.0 逐字节相同，所以 v3.6.0 开的 run（以及经 v3.6.0 迁移的 v3.5.x run）可以直接续跑。旧 run 里保存的 probe 状态字段照常读取；中断的旧 probe turn 用 `resume --retry-uncertain` 了结；归档清理也会清掉旧 probe 角色的临时目录。
- 提示信息、文档、skill 和 lint needle 不再让人跑 probe；只测 probe 和 strict 的测试模块删除，钉旧行为的断言按意图更新。
- 测试辅助：`test_detach` 在沙箱不让启动 `ps` 时改用 macOS libproc 判断进程状态。

**检查**
- paired-session run（Opus 作者、Sol 审查和 gate）：EXEC 3 轮后 APPROVE，gate APPROVE。
- Opus 终审（临时 clone）APPROVE；按它的两条非阻塞意见补了 5884916（`--accept-unverified-codex-cli` 恢复为 NOTE、probe 拒绝提示加下一步），Codex Sol 审查 APPROVE。
- CI d11：a4a9257 和 5884916 都全绿（runs 42493734770、42498271617）。
- 真实 run（macOS）：新代码上开的 run 跑到 DONE；v3.6.0 开的 run 中途停掉后，在新代码上续跑，自动重新冻结 gate prompt 并跑到 DONE；`permission-probe` 被拒绝，`--strict` 只打 NOTE。

### v3.6.0：Codex 审查类角色可以写工作区；所有角色开网络；新增 `extra_writable_roots`

Yuan 2026-11-07 决定：默认 agent 不作恶，审查方的只读沙箱属于过度加固，去掉。起因是现场问题（range-build-tool，Windows 原生，Rust/Tauri）：配置的测试在主机上通过，在 Codex 审查方的只读沙箱里失败，因为测试要写构建输出和缓存。v3.5.3 用操作员验证记录绕过了这个问题；这个版本从根上解决。

**改动**
- Codex 审查类角色（reviewer、shadow、gate、各阶段审查、probe）改用 author 同款沙箱：工作区可写，本次调用自己的 `$TMPDIR` 可写，`/tmp` 排除。`--ignore-rules`、关插件、关 hooks、Windows 的 elevated 沙箱都不变。
- **所有角色开网络**（Yuan 2026-11-08）：Codex 角色（author 和审查类）`network_access=true`；Claude 角色的 Bash 沙箱放开所有域名（`allowedDomains: ["*"]`），本机端口监听仍然关。这样测试或构建要现场下载依赖（cargo、npm、pip）也能跑。review-pr 里执行 PR 自带的测试时也能联网；按 Q-R3 规定，review-pr 仍然要操作员确认过测试命令才会执行。
- 新增可选 profile 键 `extra_writable_roots`（写在 `.review-loop/paired-session.json` 或 `--config` 里，默认空）：repo 外额外可写的目录，比如 `~/.cargo`。
  - 对 Codex author、Codex 审查类角色，以及每个 Claude 角色的 Bash 沙箱（`allowWrite`）都生效。
  - Claude 的 Edit/Write 工具不放行这些目录，只有 Bash 能写，构建缓存够用。
  - 必须是已存在目录的绝对路径，不能在 run 目录里面，也不能包含 run 目录；否则开跑时直接拒绝。
  - 列表在开跑时固定，resume 沿用记录的列表，所以 run 期间这些目录要一直在。
- 只读守卫保留：审查类角色改了 HEAD、分支、index、已跟踪文件或未忽略的新文件，照旧撤销并重派一次。Codex 审查方写被忽略的路径（构建输出、缓存）现在保留，只记录在 turn 回执里。git 守卫和操作员验证记录照旧。
- 显式运行的 `permission-probe`（默认不需要）：Codex 审查方的 probe 改为证明工作区能写、可写范围之外写不了。

**升级**
- 用旧版本开跑、还没结束的 run 可以接着 resume；lifecycle 打开的 run 会自动迁移到新的沙箱设置，并打一条 NOTE。

**不变**
- 不用 `danger-full-access`；文件写入的边界不变；Gemini 不变。

**验证**
- 本地 paired-session（固定副本 v3.5.3）：PLAN r1、EXEC r2 通过，Sol 终审 APPROVE；Opus 终审 5 轮，第 4 轮打回一次（旧版本开跑的 run 升级后无法 resume），修好后第 5 轮 APPROVE。
- 升级验证：用 v3.5.3 开跑的 run 中途停下，换到新版本 resume，跑到 DONE。
- 真实 run（macOS，Codex Sol 审查方）：审查方在新沙箱里自己跑测试通过，测试同时写了 repo 内被忽略的 `build/` 和 repo 外的 `extra_writable_roots` 目录；真实 `permission-probe` 里，可写范围外的 6 处写入全部被拒。
- 第一次真实 run 发现 Claude 作者写不了额外目录，已在本版修好（Claude Bash 沙箱的 `allowWrite`）。
- 开网络后的真实 run：测试里有一步联网下载（模拟 cargo 拉依赖）；只开 Codex 网络时 Claude 作者被拦，于是 Claude 的网络也一起打开，之后一轮通过，Codex 审查方自己跑的测试也成功。

### v3.5.3：审查方沙箱里测试跑不通时，操作员在主机上的验证记录可以作数；skill 说明改写；Codex frontmatter 修正

这是试用期内的补丁版本。主要修一个现场问题（range-build-tool，Windows 原生，Rust/Tauri 项目），顺带发出两项已审过的文档改动。

**问题**
- 配置的测试命令在主机上每次都通过，在 Codex 审查方的只读沙箱里却失败：Tauri 的构建脚本要往 cargo 的公共缓存目录写文件，沙箱不允许。
- 审查方每轮都批准，但 coordinator 把它自己这次失败的测试记成一条阻塞问题退回 author，直到 EXEC 轮数用完停住。
- 操作员用 `attach-verification` 附上主机上跑通的记录也没用：这种记录以前只给审查方当参考，不参与判定；撤掉那条问题只会让下一轮再记一条新的。run 没法收尾。

**修复**
- 操作员附的验证记录如果满足三条：绑定的就是审查方看的那份代码（同一个快照）、命令就是配置的测试命令、退出码为 0，在 EXEC 里就当作测试已经跑通。具体有四处：
  - 不再记“审查方自己跑测试失败”这条问题，已经开着的会关掉，证据写明是哪条记录；
  - shadow、gate 的批准不再因为“没看到测试跑通”被拒，turn 记录里用 `operator_test_evidence` 写明靠的是哪条记录；
  - EXEC 最后一轮只剩建议性问题时，可以照常以 APPROVE_WITH_ADVISORY 收尾；
  - lifecycle 的 DOCS 审查同样接受这条记录：在 DOCS 停住时附上记录，再 resume。
- 不加新开关：附上记录本身就是操作员的确认。代码改了、记录作废，规则不变。report 模式不受影响。
- 临时办法（升级前）：新开 run 时用 `--reviewer-vendor claude`。

**同时发出的文档改动（之前审过、一直留在分支上）**
- 各入口 skill 的 description 改成写明“什么时候用”，删掉第一层里的旧版本历史；paired-session 的主机规则加小标题；guide 加排错一节；新增手动触发清单 `tests/skills/trigger-cases.md`（Claude 这边 55 条里 54 条通过，1 条结果不明确）；plugin 的描述改成讲“能帮你做到什么”。
- Codex 的 paired-session、review-pr 两个 skill 的 frontmatter 改成严格 YAML（description 加引号，解析出的内容和原文逐字一致）；lint 加一个轻量的 frontmatter 检查。

**升级须知**
- 没有改 run 启动时固定下来的值（`agents/*.md` 和 gate prompt 没变），v3.5.x 上开始的 run 可以继续。卡在这个问题上的 run：升级后附上主机的验证记录，再 resume。

**审查与验收**
- 修复由本地 paired-session run（固定副本 v3.5.2；Opus 写，Sol 审）写成：方案审了 3 轮后批准；EXEC 第 1 轮 Sol 批准，第 2 轮没有代码问题。这个 run 本身也卡在这个 bug 上，因为本仓库的单元测试在 Codex 沙箱里跑不了，于是由监工接手收尾。
- Opus 终审 3 轮：第 1 轮指出建议性收尾没认这条记录（R2 修好）；第 2 轮批准，并指出 DOCS 阶段也要接受记录、建议先比快照再查记录（R3 修好）；第 3 轮批准，没有阻断项。
- 相关 8 个测试模块共 83 个测试通过；lint 0 FAIL；CI 42380082650（66ad8e9）全绿。文档改动：Opus 审查批准，CI 41956473625、41991290899 全绿；frontmatter 修正：Sol 审 4 轮，CI 41882912403 全绿。
- 因为 Windows 那边等着用，这个版本先发；Codex 一侧的触发清单和这个修复的真实 run 在发版后补做。

### v3.5.2：只读 turn 期间文件被排除时说清原因；status、stop、abort 只给 --run-dir 就能用

这是试用期内的补丁版本，修两个现场问题（poker-tools 的 run daf8c91c，v3.4.0）。

**问题**
- 只读 reviewer turn 运行期间，操作者把两个未跟踪的文件（`.claude/settings.json` 和一个指向工作区外的 `node_modules` 软链接）加进了 `.git/info/exclude`。文件一直在磁盘上，但从快照里消失，diff 显示成“删除”，恢复后快照仍对不上，run 停在 HOLD，提示“无法恢复，请手动恢复”。实际上没有任何东西需要恢复。
- 操作者想手动停掉这个 run：`paired-session stop --run-dir RUN` 报“缺 --workspace”，补上 `--workspace` 后又报“缺 --workitem”，每次只报一个，最后也没找到正确写法。

**修复**
- 恢复逻辑不变。只有在恢复后剩下的差异全是“文件还在磁盘上、只是被 git 忽略了”时，HOLD 才改为说明：文件在这次 turn 期间被 ignore 或 exclude，没有需要恢复的，开新 run，或者撤销那条 exclude 后再 resume。其他情况的提示和 HOLD 都不变。`.gitignore` 的改动本身是树的改动，照旧会被恢复。
- `status`、`stop`、`abort` 可以省略 `--workspace` 和 `--workitem`，从 run 目录记录的值补上；给了但和记录的路径不同就拒绝并说明。选项写在子命令前面或后面都可以。其他命令（run、resume、accept、reject 等）不变；真缺参数时，一次报出所有缺的参数。

**升级须知**
- 没有改 run 启动时固定下来的值（`agents/*.md` 和 gate prompt 没变），v3.5.x 上开始的 run 可以继续。

**审查与验收**
- 48edeea、055226d、234aba0（云端 Opus 执行）由 Sol（gpt-6.1-sol）审查两轮，都是 APPROVE（静态审查）。
- 监工在真实 run 上发现第一版的两个问题并退回：选项写在子命令前面时仍然失败；CI 41766714065 在 Windows 上有一个回归（记录的 work item 是任务文字而不是路径时被误拒）。234aba0 修复。
- 真实 run 90c303de（macOS，055226d，默认配置）走完全流程到 DONE（14/25 次调用，各阶段 READY，8 个测试通过）。在这个 run 上手动验证了 234aba0 的 5 种命令写法，结果都符合预期。
- 全新的 Opus 终审（云端）：APPROVE_WITH_FINDINGS，没有阻断项。两条小建议已在发版提交里改掉：测试清理不再调用 `rm -rf`，`newly_ignored` 的注释写准了 `.gitignore` 的情况。

### v3.5.1：单元测试不再往系统临时目录里留 scratch 目录

这是试用期内的补丁版本，只影响跑本仓库单元测试的人；真实 run 的行为不变。

**问题**
- v3.4.0 起，每个 run 的私有 scratch 根放在仓库外的系统临时目录里（macOS 是 `/tmp/review-loop-<uid>/<hash>/`），run 进入 ACCEPTED、REPORTED 或 abort 时删除。单元测试里建的 coordinator 也用这个系统临时目录，而大多数测试不会走到 accept 或 abort，所以每跑一次测试就留下一批目录。维护者的机器上已经堆了约 2955 个。

**修复**
- 测试共用的 setUp 给每个测试准备一个私有的 scratch 父目录（在系统临时目录下、任何 Git work tree 之外，权限 0700），测试结束时删除；只读的目录和文件先解除只读再删，删不掉就发 `RuntimeWarning`。
- 测试会把 coordinator 作为子进程启动，只在进程内打补丁覆盖不到，所以 `new_scratch_root` 读取一个测试专用的环境变量 `PAIRED_SESSION_INTERNAL_TEST_SCRATCH_PARENT`，和已有的 `PAIRED_SESSION_INTERNAL_TEST_*` 约定一样。这个变量没设时，候选目录、权限检查和路径哈希都和以前一样；设了它也仍然要求在 Git work tree 之外。
- `test_field28` 新增两个测试：没设变量时的真实选择（私有、resume 时不变、在仓库外），以及变量指向仓库内时会被跳过。

**升级须知**
- 没有改 run 启动时固定下来的值，v3.5.0 上开始的 run 可以继续。以前测试留下的目录不会自动清理（其中不少不是空的，里面有 `author-tmp`、`role-tmp` 或 `mirrors`）；确认没有进行中的 run 时，可以手动删除 `/tmp/review-loop-<uid>/` 下的旧目录。

**审查与验收**
- b170098（云端 Opus 执行）由 Sol（gpt-6.1-sol）审查：第一轮 REVISE（Windows 上只读文件会让清理悄悄失败），修复 b851625 后复查 APPROVE。
- 本地（macOS）跑了 12 个模块（test_field28、test_run_root_in_repo、test_readonly_scratch、test_gemini_vendor、test_winscratch 等），全部 OK，`/tmp/review-loop-501` 前后都是 2955 个，没有新增。
- CI：run 41316769902（b851625）全部通过（macOS、Ubuntu、Windows）。
- 只改了测试和一个只在测试里设置的开关，真实 run 测不到这次改动，所以这个版本没有做真实 run。

### v3.5.0：gemini（Antigravity CLI `agy`）作为只读角色的可选第三家 vendor

这是一个小版本，带来新功能：ADR-21（WI-GEM）。没有选 gemini 的 run 行为不变。

**升级须知**
- 默认角色不变（Codex 作者、Claude 审查、gate 跟作者同一家）。只有操作者的 profile 或命令行指定 gemini 时才会用到它。
- 没有改 codex 和 claude run 启动时固定下来的值：`agents/*.md` 和 gate prompt 没变，codex、claude 角色的参数逐字节相同，`codex_bin`、`claude_bin` 照旧绑定；`gemini_bin` 只在有角色用 gemini 时绑定。v3.4.x 上开始的 run 可以继续。
- 和每次升级版本一样，严格模式下旧的 Claude 作者 permission-probe 结果要重新 probe 一次（这项检查绑定插件版本号）。
- `allowed_models` 现在接受 `gemini` 这个 key（以前当作未知 vendor 拒绝）。

**新功能：gemini 只读角色**
- 可以用 gemini 的角色：reviewer（shadow 和 reviewer 的 stage review 跟着它）、gate，以及 POLISH-Q 的 specialist（它们走 reviewer）。设置方式：profile 里写 `reviewer_vendor: gemini` / `gate_vendor: gemini`，或者命令行 `--reviewer-vendor gemini` / `--gate-vendor gemini`，同时给 `--reviewer-model` / `--gate-model`。gemini 没有默认模型，模型必须写明，例如 `gemini-3.8-flash`（effort 用 `reviewer_effort` / `gate_effort` 设置，默认 `medium`），或 `agy models` 列出的任意 id。agy 也提供 `claude-*` 和 `gpt-oss` 模型；vendor 指的是跑这个角色的 CLI，run 会记下 vendor 和模型。
- 程序：`--gemini-bin`（profile key `gemini_bin`，默认 `agy`）。agy 的安装和登录由操作者自己完成：agy 没有 `login` 子命令，第一次交互运行 `agy` 时登录（通过 SSH 时 token 存在文件里）；个人 Gemini CLI 的 OAuth 登录已经不能用了。
- 只读：agy 带 `--sandbox` 运行，用只对本次会话生效的 settings 禁止写文件、URL 和 MCP，允许 shell 命令和读文件；agy 在回合里拒绝过任何动作，这个回合就算失败。每个 gemini 回合在 run 的外部 scratch 根下有自己的 `TMPDIR`，和 Codex 只读角色一样。
- 全局配置：每个 gemini 回合前后给 `~/.gemini/antigravity-cli/settings.json` 拍快照。回合正常结束后，如果只变了 `trustedWorkspaces` 或 `model`（agy 自己会写）就记 NOTE，其他变化就 HOLD；恢复一个不确定（被放弃）的 gemini 回合时，任何变化都只记 NOTE。两次回合之间 `agy --version` 变了也只记 NOTE（agy 会自己升级）。
- 有 gemini 角色的 run 里，coordinator 扫描审查历史残留时会多查一个名字 Gemini，给作者的提示里也会列上它；codex 和 claude 的 run 不变。

**限制**
- 作者不能是 gemini（`author_vendor: gemini` 会被拒绝）。finisher、docs writer、POLISH-Q writer 都按作者角色跑，所以也不能是 gemini。
- gemini 只支持高效模式：有 gemini 角色时 `--strict` 或 `"safety_mode": "strict"` 会被拒绝；reviewer 或 gate 是 gemini 时，`permission-probe` 也会被拒绝（高效模式不需要 probe）。
- 只支持 macOS。在 Windows 上，只要有 gemini 角色（命令行、profile，或已保存 run 固定下来的值），在写任何 lease 或 state 之前就拒绝；`status`、`abort`、`stop` 照常能用。
- agy 没有隔离 home 的办法，所以只给它的 settings.json 拍快照，不读每个对话的目录和 OAuth token。

**审查与验收**
- 各批次由 Codex（gpt-6.1-sol）审查：B1（eca9da6，修复 7902669）APPROVE；B2a（5583b03，修复 64ed0dc）第一轮 REVISE、第二轮 APPROVE，CI 修复 69e8a3e；B2b（628f957）APPROVE；B3a（289dbbb、e454043，修复 af0cfc8）第一轮 REVISE、第二轮 APPROVE；ADR 改号（7f6ee98）确认是纯改名。
- 合并 v3.4.0（b06f407）由 Opus 独立审查 APPROVE；合并时的集成修复包括：agy 回合用 `event` 判断结束行、gemini 只读 scratch 跟 v3.4.0 布局走、Windows 拒绝 gemini。之后合并 v3.4.1（9e30ccd），没有冲突。
- CI：run 41217393590（b06f407）和 41224454030（9e30ccd）全部通过（macOS、Ubuntu、Windows）；41224454030 有一个 macOS job 因为 runner 日志故障重跑了一次。审查修复之后的 3c59322 由 run 41255111478 测过，全部通过。
- 真实 run：6f497f93（合并前，固定副本 af0cfc8；Codex 作者，reviewer 和 gate 用 gemini `gemini-3.8-flash`，完整 lifecycle）：10 个 gemini 回合都有工具调用（PLAN/EXEC 审查、shadow、gate、4 个 POLISH-Q specialist、DOCS、SECURITY），14 次调用，ACCEPTED。85f8ba20（9e30ccd；Claude 作者，reviewer 和 gate 用 gemini `gemini-3.8-flash`）：8 个 gemini 回合（PLAN/EXEC reviewer、shadow、gate、4 个 POLISH-Q specialist）都成功，都有工具调用，中途 agy 自己从 1.4.10 升到 1.4.12，只记了 NOTE；第 9 个 gemini 回合（DOCS reviewer）因为 Gemini 个人额度用完（CLI exit 3）而 HOLD，原因是额度，不是缺陷。
- 发布审查：Codex 额度用完，owner 11-01 决定由 Opus 代替 Sol 审查整个发布改动（8a6b7b3..541128e，与作者同一家），结论是代码没有阻断项。按审查建议做了两处小改动：agy 的退出码只从 run_command 输出的第一行读取，命令自己打印的同样文字不能冒充退出码（新增测试）；文档里的模型示例改成真实 run 用过的 `gemini-3.8-flash`。owner 认可 6f497f93 和 85f8ba20 作为 G11 的真实 run 证据（85f8ba20 没跑到 ACCEPTED，原因是额度），记在 ADR-21 的 amendment 里。
- 终审：一个全新的 Opus 审了 8a6b7b3..3c59322，APPROVE；test_gemini_vendor 和 test_operator_roles 共 176 个测试通过。

### v3.4.1：修复 Claude 作者用不了仓库内 run 目录的问题（v3.4.0 回归）

这是修复现场问题的补丁版本。

**问题**
- v3.4.0 把新 run 的默认目录放进 `<repo>/.review-loop/runs/<UUID>/`。作者是 Claude、workspace 又是主 checkout 时，context 目录落在 workspace 里，第一次派发作者就被拒绝：`REFUSED: the workspace must not be ... hold the context dir ...`。Codex 作者不受影响；v3.4.0 的真实 run 用的是 Codex 作者，所以没有发现。

**修复**
- Claude 作者的编辑规则不再拒绝 v3.4.0 认可的仓库内布局（被 git 忽略的 `<ws>/.review-loop/runs/<id>/`，context 在它里面）；其他情况照旧拒绝（context 在 workspace 里但不在这个布局下、run 目录在 `.review-loop/runs` 之外等）。
- run 目录对 Claude 作者仍受保护，规则原本就有，不依赖 run 目录在 workspace 之外：settings 里的 `Edit(//<run_dir>/**)` 禁止（也覆盖 Write）、context 的 `--disallowedTools` 禁止、Bash 沙箱的 `denyWrite`（原生 Windows 上没有 Bash 沙箱，只有 Edit/Write 禁止，同 v3.3.0）。Claude Code 的 deny 优先于 allow。同目录下其他 run 的目录不在保护范围内（Codex 作者在这个布局下连自己的 run 目录也可写，见 v3.4.0），按 owner 的威胁模型可以接受。
- 严格模式的 Claude 作者 permission-probe 在仓库内布局下照常 PASS 并绑定实际规则。

**升级须知**
- 没有改 run 启动时固定下来的值；v3.4.0 上开始的 run 可以继续。v3.4.0 期间为 Claude 作者明确指定的 workspace 外 `--run-dir` 仍然有效。
- 和每次升级版本一样，严格模式下旧的 Claude 作者 permission-probe 结果要重新 probe 一次。

**审查与验收**
- 369471b 由 Opus 执行、Sol（gpt-6.1-sol）审查 APPROVE。新测试：Claude 作者用仓库内默认 run 目录的 fake run 到 ACCEPTED（不带修复时复现现场拒绝）、布局以外的拒绝仍然成立、仓库内布局下 probe PASS；没有改动既有断言。
- CI：run 41220399650（369471b）全部通过（macOS、Ubuntu、Windows）。
- 真实 run：0b7694e0（Claude Opus 作者和 reviewer、Codex gate，完整 lifecycle），14 次调用到 DONE，ACCEPTED；run 目录在 fixture 的 `.review-loop/runs/` 下，scratch 在 accept 后已删除。

### v3.4.0：run 输出放进项目自己的 `.review-loop/`

这是一个小版本，改了 run 输出的默认位置（WI-RUNROOT，owner 经 gg-pipeline 提出）。它不是 v3.3.0 试用期内的修复版本。

**升级须知**
- 已有的 run 原地继续：在 v3.3.x 及更早版本上开始的 run 仍用原来的 run 目录和内部布局（展开的内部镜像、run 目录里的 role-tmp），不迁移。
- 明确给出的 `--run-dir` 仍然优先。新默认只影响没有指定 run 目录的新 run。
- 和每次升级版本一样，严格模式下旧的 Claude 作者 permission-probe 结果不能沿用，要重新 probe 一次（这项检查绑定插件版本号）。
- run 进行中不要在工作区里跑 `git clean -x`，也不要对整个工作区做批量改写：工作区是主 checkout 时，run 目录就在其中（Codex 作者的 workspace-write 也覆盖 `.review-loop/runs/`）。
- JS/TS 项目：保留的 review-pr 克隆是完整 checkout，放在 `.review-loop/pr/` 下；请在 Jest 的 `testPathIgnorePatterns`、`modulePathIgnorePatterns` 里加 `<rootDir>/.review-loop/`，在 Vitest 的 `exclude` 里加 `.review-loop/**`。

**新的默认位置**
- `<repo>` 指主 checkout：取 `git rev-parse --path-format=absolute --git-common-dir`，以 `/.git` 结尾且父目录是 work tree 时用它的父目录，所以 lane worktree 和主 checkout 落到同一个地方。解析不出来时（不在 Git 仓库、bare 仓库、submodule 或 separate-git-dir），退回到 `${XDG_STATE_HOME:-$HOME/.local/state}/review-loop`，并给出提示。新脚本 `scripts/project_paths.py` 负责解析。
- 持久的 run 输出：`<repo>/.review-loop/runs/<UUID>/`。没有 `.review-loop/.gitignore` 时，coordinator 创建它，内容只有 `*` 和 `!config.md`；已有的文件不动。run 根目录在工作区里但没被 git 忽略时，在写 state 之前拒绝。
- review-pr 克隆：`materialize_pr.py` 的默认根改为 `<repo>/.review-loop/pr/`（只允许这个子目录，并要求它被忽略）；pins 解析、克隆标记、旧根目录的删除和 W10 的只读文件重试都不变。
- Codex 的独立 `CODEX_HOME`：文档建议放在 `<repo>/.review-loop/codex-home/<lane>/`，由操作者自己准备和登录。
- 临时文件放在 repo 外：作者的临时目录（`TMPDIR`，Windows 上还有 `TMP`、`TEMP`）、Codex 只读角色的临时目录、permission-probe 树、合成的 Codex home 和解压出来的审查镜像，都放在每个 run 自己的私有 scratch 根下：macOS 是 `/tmp/review-loop-<uid>/<hash>/`，Windows 在用户的系统临时目录下（用用户名代替 uid）。run 进入 ACCEPTED、REPORTED 或 abort 时删除。FIELD-28 的警告只在实际 scratch 位于 Git work tree 里时才出现，所以仓库内的新 run 不会再报它。
- 审查基线：新布局的 last-review、review-start、history-start 基线以 tar 归档原子写在 run 目录的 `internal/` 下，需要时解压到 scratch 的 `mirrors/`；scratch 被清掉（例如重启）也能从归档恢复。每个 coordinator 进程第一次读取时重新解压，不信任残缺的解压目录。归档拒绝绝对路径和 `..` 成员。scope 变更时，基线归档交给后继 run。
- 排除：`runs`、`codex-home`、`pr`、`logs` 这四个内部目录不计入被忽略文件的捕获和比较、作者的离线清单和证据 symlink 扫描，所以同一仓库里并行的 run、克隆和日志不会让只读回合误判。
- permission-probe（FIELD-13 / FIELD-8）：probe 树挪到外部 scratch 后，probe 仍同时监视 scratch 父目录和真实 run 目录的父目录，所以同级 lane 的 run 目录仍要等 probe 锁，run 目录旁边被改动的 operator 文件（例如启动日志）仍按原来的方式提示。

**审查与验收**
- RR1–RR6（ad78824、73e6de2、1bea9e5、671d6e3、67cd0ad、161be2c）都由 Codex 执行、Codex 审查通过。两轮独立的云端 Opus 审查：第一轮发现仓库内的审查镜像会被 jest/vitest 扫到、`pr/` 和 `logs/` 没有排除；复查确认这两项已修好，又发现残缺的解压目录被当作完整基线（RR5 已修）。CI 41078300125 发现 probe 不再监视真实 run 父目录（FIELD-13/FIELD-8 的保护退化），RR6 修复。
- CI：run 41092231721（161be2c）全部通过（macOS、Ubuntu、Windows）。
- 真实 run：e95279fd（固定副本 161be2c，完整 lifecycle，产品默认角色：Codex 作者、Claude 审查、Codex gate），约 25 分钟、14 次调用到 DONE，0 条未关闭发现，ACCEPTED。run 目录落在 fixture 的 `.review-loop/runs/<UUID>/` 下，`.review-loop/.gitignore` 自动创建，fixture 的 `git status` 只显示任务改动；scratch 在 `/tmp/review-loop-<uid>/<hash>/`，ACCEPTED 后已删除；没有 FIELD-28 警告。

### v3.3.0：paired-session 和 review-pr 支持原生 Windows（高效模式）

这是一个小版本，带来新功能：原生 Windows 支持（ADR-20）。它不是 v3.2.0 试用期内的修复版本。

**升级须知**
- 没有改 run 启动时固定下来的任何值，在 v3.2.x 上开始的 run 换到这一版后可以继续。
- macOS 上的行为不变：所有 Windows 改动都在 `winplat.IS_WINDOWS` 分支之后，macOS 上的命令、角色设置、回执和写出的文件字节与 v3.2.8 相同（W10 的提示文字和 W11 的回合结束后等待修复除外，见下）；技能里给 macOS 的命令也没有变。
- 和每次升级版本一样，严格模式下旧的 Claude 作者 permission-probe 结果不能沿用，要重新 probe 一次（这项检查绑定插件版本号）。
- Linux（包括 WSL）仍不支持。各入口的拒绝文字改为 `paired-session needs macOS or native Windows; Linux (WSL included) and other hosts are not supported`。

**新功能：原生 Windows**
- 平台：入口接受 macOS 和原生 Windows（Git Bash 下 `uname -s` 以 `MINGW64_NT-` 或 `MSYS_NT-` 开头；PowerShell 下 `$env:OS` 为 `Windows_NT`）。新模块 `paired_session/winplat.py` 集中处理平台差异：用户标识（Windows 用用户名代替 uid）、私有目录检查（Windows：真实目录、不是 reparse point、位于用户目录或临时目录之下）、进程存活检查（OpenProcess，不用 `os.kill(pid, 0)`）、遇到共享冲突时重试的文件替换、临时目录和 devnull。coordinator 写的文本产物以 UTF-8、LF 写出；协议加载器 `scripts/read_protocol.py` 在 Windows 上同样可用；Windows 标准输出和错误输出使用 UTF-8。
- 进程树：Windows 上每个角色回合和 coordinator 自己跑的测试都经由独立启动器 `paired_session/winjob.py` 启动，进入一个按回合命名的 Job Object（`Local\review-loop-<tag>-<hex>`）；名字记在回合回执里，超时、中断和重启后的恢复都按名字探测或结束整棵进程树。目标进程退出后，启动器结束它留下的子进程。
- 锁：run 锁和 worktree 锁在 Windows 上用 `msvcrt.locking` 锁住持久锁文件的第 0 字节（持有时从不删除锁文件），持有者信息从第 1 字节写起；争用时的提示与 macOS 相同。
- CLI：在 PATH 中按 PATHEXT 解析 `claude` 和 `codex`；npm 安装的 shim 映射为 `node.exe` 加包里的脚本（按 package.json 的 `bin`），原生安装的 `claude.exe` 直接使用；两者都绑定路径和 sha256。命令行超过 CreateProcess 的 32767 字符上限时拒绝并给出实际长度。不经过 cmd.exe。
- 角色设置：Claude Code 在原生 Windows 上没有 Bash 沙箱，所以 Claude 角色的设置关闭沙箱（`sandbox.enabled`、`failIfUnavailable` 为 false）。只读角色保留 `dontAsk`、精确的 `Bash(<cmd>)` 白名单、Edit/Write 禁止和回合后的只读检查（Windows 上比较内容和存在性，不比较权限位）；作者的 Edit 规则用 Claude Code 的 Windows 写法 `//c/Users/...`；`permissions.deny` 为所有 Claude 角色加上常见凭据文件和目录的 Read 禁止规则（Bash 仍能读到）。Codex 角色的参数只多了 W10 的 Windows 沙箱一项（见下）。
- 临时目录：只读角色的 scratch 在 Windows 上按路径创建、校验和删除（reparse point 当作自身删除，从不跟随；只读属性先清除）；Codex 作者和只读角色同时拿到 `TMPDIR`、`TMP`、`TEMP`。
- 命令证据：识别 Codex 在 Windows 上的 PowerShell 包装（`powershell.exe` 或 `pwsh` 的 `-Command`，含常见开关）和 Git Bash 包装（`bash -c`、`bash -lc`），解包后仍要求整条命令等于配置的测试命令；路径接受 `C:\...`、`C:/...`、`/c/...`、`file:///C:/...` 和 UNC，比较时不区分大小写。`-EncodedCommand`、`-File`、`cmd.exe /c` 等形式不识别，结果是 HOLD，不会误批准。
- 测试执行：coordinator 自己跑测试（quality writers 的基线和检查）时，Windows 上用 Git Bash 执行 `bash -c <测试命令>`（先看 `CLAUDE_CODE_GIT_BASH_PATH`，再从 Git for Windows 的安装位置找，从不用 WSL 的 System32\bash.exe）；找不到时报 `Git for Windows is required for local tests`。文件的可执行位在 Windows 上取自 git 索引；新增 `.gitattributes`，在 `core.autocrlf` 的 checkout 中源码、脚本、JSON 和 Markdown 也保持提交时的 LF 字节（冻结的角色清单和协议加载依赖这些字节）。隔离候选树里被跟踪的 symlink 需要真实链接，没有 symlink 权限（开发者模式）时明确报错。
- 交付与提交：`scripts/delivery_scope.py` 和 `scripts/security_preflight.py` 在 Windows 上按路径逐级检查（遇到 symlink、junction 或其他 reparse point 时，按 macOS 上拒绝链接的方式处理），读普通文件时前后比较大小和 mtime。Git for Windows 默认 `core.autocrlf=true`，检出的文本文件是 CRLF；判断文件是否改动时，用 Git 实际会存的 blob（按 `git add` 的 text/eol 规则规整，不运行 filter driver），所以没改过的 CRLF 文件不算改动，仓库里原有的敏感文件名仍只记为已有提示，run 中补上的 `.gitignore` 规则照常计入。原始字节的 sha256 和大小仍用来确认审查之后文件没被改过。`auto_commit` 在 Windows 上接受 `core.fileMode=false` 和 `core.autocrlf`，提交的 blob 同样按 `git add` 的规则规整（一个 `git hash-object --stdin-paths` 进程），工作区里已审查的 CRLF 文件保持原样。
- 拒绝的功能：Windows 上 `--strict`（包括 profile 里的 `"safety_mode": "strict"` 和以 strict 创建的已有 run）、`permission-probe` 和 `--detach` 都在取锁、写 state 之前被拒绝（`REFUSED: ...`，exit 2）；对 strict 的 profile 或 run，`status`、`abort`、`stop` 仍可用。
- 删除只读文件（W10）：Git for Windows 把 pack/idx 和对象文件设为只读，`shutil.rmtree` 在 Windows 上删不掉（Yuan 实机上 `materialize_pr.py --remove` 报 WinError 5）。Windows 上删除 review-pr 克隆、候选树的元数据目录和审查镜像时，遇到 PermissionError 先清除只读属性再重试一次；macOS 仍直接调用 `shutil.rmtree`。
- W11：所有平台的 Codex / Claude CLI 发出回合终结事件后仍不退出时，等待 60 秒再结束进程树，成功终结时保留回答和原有检查，Codex `turn.failed` 仍按原失败路径分类；stdin 独立完整写入并关闭，不受短步等待影响；回执记录 `exit_after_completion` 并打印 NOTE。没有终结事件时仍按原超时处理。Windows 上 Codex shell 调用一直不返回可能是沙箱 helper 卡住，重启 Windows 可清除。
- Codex 沙箱（W10）：Windows 上每个 Codex 角色都加 `-c windows.sandbox="elevated"`。实机上没有 `[windows]` 设置时所有 shell 命令被策略拒绝，`unelevated` 也拒绝运行；macOS 的参数不变。
- 审查者 HOLD 原因（W10，所有平台，只改提示文字）：审查者或 shadow 回答 HOLD 时，`hold_reason` 和终止进度行在 `reviewer HOLD`（或 `shadow HOLD`）之后附上它自己的说明（它的 finding 摘要，没有时取 `self_run_evidence` 的文字，单行，最多 300 字符）。DOCS 审查者、SECURITY 审查者和 POLISH-Q 专项审查者回答 HOLD 时，原有的 `... returned HOLD without a usable review` 之后同样附上说明。判定、重试和预算逻辑都不变。
- Codex 配置拒绝提示（W10，所有平台，只改提示文字）：guard 因配置项（MCP servers、notify、插件 MCP 或 app bundle 等）拒绝时，原文字之后加一句修复建议。配置在 `CODEX_HOME` 之下时，建议使用独立的 `CODEX_HOME` 目录并在其中 `codex login`；配置在项目的 `.codex/config.toml` 或系统文件（`/etc/codex/...`）里时，换 `CODEX_HOME` 没有用，建议到指出的那个文件里修改或删除这项设置。permission-probe 的 FAIL 原因不加提示。
- 技能：各入口给出 Windows 的命令写法（用 `python` 或 `py -3` 代替 `python3`；bundle 目录名用用户名代替 uid；以 `python <plugin>/bin/paired-session` 启动 coordinator）。Claude Code 入口是经过测试的 Windows 路径，Codex 技能的 PowerShell 命令是尽力而为。

**Windows 前提**
- Git for Windows（Claude Code 的 Bash 工具和 coordinator 的本地测试都用它的 Git Bash）。
- Python 3（`python` 或 `py -3`）。
- Node.js：`claude` 或 `codex` 通过 npm 安装时需要。
- run 目录和工作区不要放在 OneDrive 同步的文件夹里。
- 装有 Codex 桌面版的机器，`~/.codex/config.toml` 里有 MCP servers 和 notify，coordinator 会拒绝：用独立的 `CODEX_HOME` 并单独 `codex login`（README 的 Windows 说明另列 Git Bash 路径、CLI 登录和 elevated 沙箱首次授权）。

**审查与验收**
- W1–W8（含修复轮）及此前的文档提交由 Opus 执行、Codex 审查通过。整个 WI 的 Codex 终审第一轮指出 Windows 管道输出不是 UTF-8；W9 由 Codex 修复，Opus 审查为 REVISE（仅测试问题），随后 Opus 完成 W9 r2 测试修复（f85f329），Codex 整体终审第二轮 APPROVE。
- CI：windows-latest 上 159 个 Windows 测试通过，其中两条用假 CLI 的端到端 run（完整流程到 ACCEPTED，review-pr 到 REPORTED）使用真实的 CRLF 检出、中文任务和中文 run 目录；同一次 CI（run 40379703851，f85f329）全部 308 个 job 通过，包括 macOS/Linux 全量测试。
- macOS 真实 run（固定副本 v3.3.0-rc1 = f85f329，产品默认：Codex 作者、Claude 审查、Codex gate）：DONE 后 ACCEPTED，14 次调用，约 23 分钟。
- Yuan 的 Windows 实机验收（Windows 11、PowerShell 5.1、Git for Windows 2.53、Python 3.15、Claude CLI 2.1.310、codex-cli 0.164.0）：5 条标准全部满足，完整流程 run ACCEPTED（交付提交 e910fe0），review-pr run REPORTED（找出一条 HIGH），拒绝的功能提示正确。验收中发现四个现场问题，由 W10 修复：删除临时克隆时只读 pack 文件报 WinError 5；Codex 在 Windows 上需要 elevated 沙箱；HOLD 原因不带审查者的说明；Codex 配置被拒时没有修复建议。
- W10 由 Opus 执行。Codex 周额度用完期间先由 Opus 子代理审查 APPROVE；额度恢复后 Codex 审查 b3fdcb5..f937109 为 REVISE（DOCS、SECURITY 和专项审查者的 HOLD 也要附说明；`CODEX_HOME` 建议只适用于其下的配置），W10 r2（e1a92ed）修复后 Codex APPROVE。CI run 40651013831（e1a92ed）全部 310 个 job 通过，包括 windows-latest。
- macOS 真实 run（固定副本 v3.3.0-rc3 = e1a92ed，产品默认：Codex 作者、Claude 审查、Codex gate）：DONE 后 ACCEPTED，16 次调用，约 53 分钟；其间 FINISH 两次遇到 Codex "Selected model is at capacity"，自动重试一次后 HOLD，`resume` 后继续完成。
- Windows 复验（rc3）：`materialize_pr.py --remove` 删除了含只读 pack 文件的旧克隆和两个新克隆，exit 0。去掉 `[windows] sandbox` 设置后的两次 review-pr 都卡在 EXEC 第一回合，直到 2700 秒超时：Codex 审查者在 elevated 沙箱里的 shell 调用一直不返回，审查者回答 HOLD 后 codex 进程也不退出。把设置加回去也一样卡，所以判断是这台机器上的 Codex 沙箱 helper 卡死，重启 Windows 后恢复。
- W11 由此而来（Yuan 10-29 同意）：Codex 执行（b2e26d3），Codex 审查 APPROVE；Opus 跨厂商审查 REVISE（POSIX 上超过约 16 KB 的 prompt 在 CLI 晚读 stdin 时会被截断；`turn.failed` 被当成完成），W11 r2（e352dea）修复后 Codex 和 Opus 复审都 APPROVE。CI 发现 3 个原有测试的假进程只实现旧接口，W11 r3（f7d226b）只改这 3 个替身、断言未动，Codex APPROVE。CI run 40770941976（f7d226b）全部通过（一个 macOS job 因 GitHub 上传日志超时重跑一次，测试两次都通过）。
- macOS 真实 run（固定副本 v3.3.0-rc4 = e352dea，产品代码与 f7d226b 相同，产品默认角色）：run daec4f6e DONE 后 ACCEPTED，14 次调用，约 22 分钟，没有触发 W11 的结束进程。
- Windows 复验（rc4 = f7d226b，重启 Windows 后）：Codex 沙箱探测在 180 秒内正常返回；专用 `CODEX_HOME` 的 `config.toml` 清空（没有 `[windows]` 设置）后，review-pr run 633189c5 约 5 分钟到 `REPORTED`（报告完整，Codex 审查者共 8 个回合，没有 HOLD，没有作者回合），没有一条 "blocked by policy" 或 "refusing to run unsandboxed"；随后 `materialize_pr.py --remove` 删除这次的新克隆，exit 0。

### v3.2.8：审查历史扫描不再漏遮罩已豁免名称在连字符组合中的出现

v3.2.0 试用期内的小版本，修复裸厂商或模型名称已获豁免，但同一行的连字符组合（例如 `codex-cli`）仍被误判为审查历史的问题。

**升级须知**
- 没有改 run 启动时固定下来的任何值，在 v3.2.x 上开始的 run 换到这一版后可以继续。
- 和每次升级版本一样，严格模式下旧的 Claude 作者 permission-probe 结果不能沿用，要重新 probe 一次（这项检查绑定插件版本号）。

**修复**
- V328-MASK：审查历史扫描遮罩已豁免的裸厂商或模型名称时，使用与裸名称扫描相同的单词边界，因此数据文件中的 `"name": "codex"` 和 `"version": "codex-cli 0.159.2"` 都能遮罩；源码中的名称已由工作项豁免时也适用。判断名称是否存在于基线或工作项的边界规则不变，其他标记的遮罩规则不变；未获豁免的名称以及 `Codex approved` 等未获豁免的完整匹配仍可见。

**审查**：Codex 执行，Opus 审查 APPROVE。CI 40178183063 全量通过；真实 run 04d55e6d（默认完整路线）ACCEPTED；用 WI-291 的真实 delta 片段复现，修复后扫描不再报出。

### v3.2.7：回合一开始就遇到 provider 容量不足或过载时自动重试一次；Codex 401 的 HOLD 指出要刷新哪个 CODEX_HOME 的登录

v3.2.0 试用期内的小版本，修复角色回合因 provider 暂时容量不足而立刻失败、整个 run 进入 HOLD（`resume` 即可继续）的问题，并让 Codex 登录失效引起的 HOLD 说清怎么修。

**升级须知**
- 没有改 run 启动时固定下来的任何值，在 v3.2.x 上开始的 run 换到这一版后可以继续。
- 和每次升级版本一样，严格模式下旧的 Claude 作者 permission-probe 结果不能沿用，要重新 probe 一次（这项检查绑定插件版本号）。

**修复**
- V327-RETRY：角色回合的 CLI 以非零码退出，stderr 或 stdout 的错误事件里明确写着 provider 暂时不可用（Codex 的 "Selected model is at capacity"，Anthropic 的 `overloaded_error` / "Overloaded" / HTTP 529），且失败的回合输出里没有任何工具调用或命令执行、工作区也没有变化时，coordinator 打印一行 NOTE（"transient provider error (...); retrying the <role> turn once in 60 s"），等 60 秒后把同一回合重新派发一次，任何角色都适用。失败的那次不占调用预算，也不占 DOCS/SECURITY 的阶段预算（与限流相同），回执记 `error_kind: transient`。
- 重试仍以同样方式失败，或失败前已有工具调用时，照旧 HOLD；HOLD 原因保留 "CLI exit N: ..." 前缀，末尾加一句 "; a transient provider error: resume retries the turn"。只有上述明确文字算暂时性错误；401、登录错误和其他 CLI 错误照旧 HOLD 不重试，限流仍走原来的类型化路径。
- Codex 回合以 "unauthorized (401)"（例如 "workspace routing discovery unauthorized (401)"）失败时不重试，HOLD 原因在原前缀后加上这一回合所用 CODEX_HOME 的登录提示：该目录的 auth.json 缺失或过期，刷新后（复制一份当前登录或在那里登录）再 `resume`。

**审查**：Opus 执行，Codex 审查 REVISE（判断"未开始工作"只看了输出末尾 64 KiB，前面调过工具、后面输出很长时会被误判并重试；第二轮改为读取完整输出，Codex 复审 APPROVE）。CI 40074378416 全量通过（一个 macOS job 因 GitHub 上传日志超时重跑一次，测试本身两次都通过）；真实 run bb297289（rc1，默认完整路线）ACCEPTED，第二轮只改了重试判定，正常 run 不经过它。

### v3.2.6：scope-change 工作项约束中的 CLI 名称、数据文件中的裸模型名称不再误判为审查历史

v3.2.0 试用期内的小版本，修复工作项约束提到 CLI 名称时干净的 scope-change 说明仍被拒绝，以及数据文件新增行中的裸厂商或模型名称被误判为审查历史的问题。

**升级须知**
- 没有改 run 启动时固定下来的任何值，在 v3.2.x 上开始的 run 换到这一版后可以继续。
- 和每次升级版本一样，严格模式下旧的 Claude 作者 permission-probe 结果不能沿用，要重新 probe 一次（这项检查绑定插件版本号）。

**修复**
- V326-DATA：补丁新增行的目标文件扩展名为 `.json`、`.jsonl`、`.ndjson`、`.yaml`、`.yml`、`.csv` 或 `.tsv` 时，审查历史扫描豁免整段匹配仅为裸厂商或模型名称的内容（例如 `"reader": "codex"`、`"provider": "claude"`）。作者 finding 与 shadow、gate 的两种 delta 补丁扫描共用这一规则；审查归因、含厂商名的目录路径、finding id、结论词及同一行的其他标记仍可见，源码和文档沿用原规则。
- scope-change 试扫把合并后的工作项保存为 `workitem.md`，与后继 run 的 `context/workitem.md` 使用同一个扫描来源名。工作项约束中的裸 CLI 名称（例如「no `claude`/`codex` reader invocations」）因此沿用后继 run 的工作项豁免，不再因临时文件叫 `task.md` 而被误拒绝；scope 说明中的真实审查历史和 ledger id 仍按后继 run 的检查拒绝。scope 说明含 finding id 时，拒绝信息现在提示操作者改写说明、去掉 id 后重新运行 note --scope-change，而不再指向试扫的临时文件。

**审查**：scope-change 修复：Codex 执行，Opus 审查 APPROVE（提出 scope 说明含 finding id 时提示会指向临时文件；Opus 修复这一条，Codex 复审 APPROVE），CI 39900525190 全量通过，真实 run 31534eaf ACCEPTED。数据文件修复：Codex 执行，Opus 审查 APPROVE。有意改变的旧断言：`test_field26.test_an_ordinary_run_is_unchanged` 原来用新增的 plugin.json（写着 Codex/Claude）证明普通 run 仍会拦截，现在这属于数据，改用 .py 注释里的厂商名（普通 run 仍拦截）。CI 39912913120 全量通过（一个 macOS job 因 GitHub 上传日志超时重跑一次，测试本身两次都通过）；真实 run a277c903（默认完整路线；中途一次 Codex 模型容量不足，resume 后继续）ACCEPTED。

### v3.2.5：只读 Claude 回合期间 ~/.claude/settings.json 被别的进程改动时，效率模式保留这一回合；`note --scope-change` 的拒绝消息说清原因

v3.2.0 试用期内的小版本，修复只读回合被同机其他会话改动全局设置拖进 HOLD 的问题，并让 scope-change 的拒绝消息说清原因和该用的参数。

**升级须知**
- 没有改 run 启动时固定下来的任何值，在 v3.2.x 上开始的 run 换到这一版后可以继续。
- 和每次升级版本一样，严格模式下旧的 Claude 作者 permission-probe 结果不能沿用，要重新 probe 一次（这项检查绑定插件版本号）。

**修复**
- 效率模式下，Claude 的 reviewer、shadow 或 gate 回合（只读，写不了 `~/.claude/settings.json`）期间，这个文件被别的进程改动（例如机主的交互式会话加了一条设置），且这是这一回合唯一的全局配置发现、回合也没有被作废时，以前整轮作废并 HOLD，`resume` 只能从头重跑。现在保留这一回合的结果，在回执的 `global_config_changes.concurrent_settings_change` 里记下改动前后的 sha256，打印一行 NOTE；下一回合照常重新取自己的基线。
- 作者及其他写工作区的回合、probe、严格模式、Codex 回合、settings 改动同时还有别的发现、被作废的回合，仍按原样 HOLD。全局配置 HOLD 的消息前缀不变，末尾新增一句提示：改动可能来自本机其他进程（交互式会话或另一个 run）而不是这一回合，`resume` 会重跑这一回合（插件正常更新的情形仍用原来的提示）。
- `note`/`reject --scope-change` 以前把两种原因合成一句拒绝（"scope chain limit or note arguments invalid"）。现在分成两条：这个 run 本身已是 scope-change 的后继时，说明不能再开后继，要 abort 后重新开 run；说明文字没给或 `--text`、`--file` 同时给了时，说明需要二者恰好给一个；只给了 `--note`（attach-verification 的参数）时，再提示改用 `--text`。`--note` 不会被当作说明文字。`--text`、`--file`、`--scope-change` 的帮助文字也写明说明文字来自 `--text` 或 `--file`，适用于 note 和 reject（含 `--scope-change`）。

**审查**：两项修复都是 Opus 执行、Codex 审查 APPROVE。有意改变的旧断言：`test_field21`、`test_field22` 里整句比对全局配置 HOLD 消息的两处，改为断言原前缀加新提示。rc1：CI 39806705823 全量通过（一个 macOS job 因 GitHub 上传日志超时重跑一次，测试本身两次都通过），真实 run 8564d75d ACCEPTED；rc2（加上 scope-change 拒绝消息）：CI 39827454398 全量通过，真实 run dd643dcd（默认完整路线）ACCEPTED。

### v3.2.4：reviewer 自己跑测试失败却 APPROVE 时，把失败送回作者修复

v3.2.0 试用期内的小版本，只修复 EXEC 测试失败后无法回到作者的问题。

**升级须知**
- 没有改 run 启动时固定下来的任何值，在 v3.2.x 上开始的 run 换到这一版后可以继续。
- 和每次升级版本一样，严格模式下旧的 Claude 作者 permission-probe 结果不能沿用，要重新 probe 一次（这项检查绑定插件版本号）。

**修复**
- 持续会话 reviewer 在 EXEC 回合回答 APPROVE，但它自己运行配置的测试命令、完成后得到非零退出状态时，以前这轮作废并 HOLD，`resume` 只能再派 reviewer。现在记录一条 MAJOR 的 `test-failure` 程序 finding，包含退出状态及有界的输出末尾，把有效结论改为 REVISE，让作者在正常 EXEC 下一轮修复。reviewer 后来观察到配置命令成功运行时，程序关闭这条 finding；轮数用完仍走原有的 round-limit HOLD 和恢复提示。
- 没跑配置命令、命令超时或未完成、shadow 或 gate 的批准、review-report 模式下 reviewer 的批准及 DOCS 审查仍按原有检查处理。

**审查**：Codex 执行，fresh Opus 审查 APPROVE（措辞建议已采纳）。有意改变的旧断言：`test_v317ct` 里钉"持续 reviewer 测试失败就 HOLD"的用例改为断言新行为。CI 39568094580 全量通过；真实 run aa807b66（默认完整路线；中途一次 Codex 模型容量不足，resume 后继续）ACCEPTED。

### v3.2.3：gate 因 delta.patch 里的审查历史措辞 HOLD 时，提示写明在哪个文件哪一行

v3.2.0 试用期内的小版本，只改一条提示，检查本身不变。

**升级须知**
- 没有改 run 启动时固定下来的任何值，在 v3.2.0 到 v3.2.2 上开始的 run 换到这一版后可以继续。
- 和每次升级版本一样，严格模式下旧的 Claude 作者 permission-probe 结果不能沿用，要重新 probe 一次（这项检查绑定插件版本号）。

**修复**
- 这个 run 的改动本身加进了审查历史类的措辞（例如作者把操作员 note 里的 "the final gate reviews it" 原样写进新文档），而且已经到了 EXEC 最后一轮时，shadow 或 gate 会 HOLD，提示是 "independence check rejected history in context/delta.patch: <短语>"。以前只给短语，不给位置，操作员要在很大的 patch 里自己找。现在提示会列出改动新增的每一处（`'<短语>' at <文件>:<行>`，最多 5 处，多出的给出数量），并说明下一步：在工作区里把这些行换个说法（不写 finding 编号或审查经过），然后 `resume`。改动后工作区和 reviewer 批准时的不一样了，所以 run 可能还会在 "stale EXEC approval" 停一次，再 `resume` 一次，reviewer 和 gate 就会重新审改过的内容。其他输入（工作项、计划、上下文文件）的提示不变；不是最后一轮时，这类措辞照旧作为作者要修的 finding 处理（FIELD-31）。

**审查**：Opus 执行，Codex 审查（第一轮 REVISE：按提示改完 `resume` 后还会再停一次 stale EXEC approval，提示没写；已补上；第二轮 APPROVE）。CI 39530699542 全量通过；真实 run 90b3b5b9（默认完整路线）ACCEPTED。

### v3.2.2：Claude 回合遇到权限拒绝不再失败（v3.2.1 回归）；提示写清是哪里拦住了、下一步怎么做；合并类工作项的做法写进文档

v3.2.0 试用期内的小版本，修复 v3.2.1 引入的一个回归，并根据实际使用中报上来的问题修改提示和文档，所有检查本身不变。用 Claude 担任作者、reviewer 或 gate 的 v3.2.1 用户请尽快升级。

**升级须知**
- 没有改 run 启动时固定下来的任何值，在 v3.2.0 / v3.2.1 上开始的 run 换到这一版后可以继续。
- 和每次升级版本一样，严格模式下旧的 Claude 作者 permission-probe 结果不能沿用，要重新 probe 一次（这项检查绑定插件版本号）。

**修复**
- v3.2.1 回归：Claude Code 2.1.303 在工具调用被拒时会输出一条 `system` / `permission_denied` 行，它的 `message` 是一段字符串。v3.2.1 读工具调用时会去读每一行的 `message`，遇到这种行就报 `'str' object has no attribute 'get'`，这一轮 Claude 回合失败（permission-probe 记为 FAIL；普通回合里协调器带着报错直接退出，下次 `resume` 时这一轮被当作状态不确定而 HOLD）。现在只读 assistant 和 user 行，和 v3.2.0 一样。用现场 run 的两份 Claude 输出回放，解析结果与 v3.2.0 完全相同。
- 默认开启 lifecycle（`--lifecycle-mode on`）时，显式运行 `permission-probe` 且作者是 Claude，以前作者探测会立即报 "frozen role dispatch changed" 而失败（长期存在的问题，并非 v3.2.x 新引入）；现在在探测前，先用 run 的真实 context 检查冻结的角色调度。
- gate 或 shadow 因为工作项或计划里写了 finding 编号（例如 `F008`）而 HOLD 时，提示现在会列出是哪些编号，并说明怎么继续：工作项在 run 里是冻结的，要先改原工作项文件、用文字描述而不是引用编号，再用 `note --scope-change` 开一个从 PLAN 重新开始的后继 run；计划里的编号同样走 `note --scope-change`，或者放弃这个 run 重新开始。
- `note` 因为送不到作者而被拒时，提示现在会说明原因和下一步：轮数用完时先 `resume --add-rounds N`（或 `note --scope-change`）；调用次数用完时用 `resume --max-invocations N` 提高上限；有回合还在跑或状态不确定时，等它结束或按提示用 `--retry-uncertain` 恢复；不在 PLAN/EXEC 阶段时，说明 note 只送到 PLAN/EXEC 的作者回合。
- 文档：作者的沙箱写不了 `.git`，所以作者跑不了 `git merge`。合并冲突类的工作项由操作员在开始前执行 `git merge --no-commit`，作者只改文件；run 启动时不要开 auto-commit（普通 run 默认就是关的，auto-commit 在启动时就固定），验收后由操作员自己完成合并（自动提交只有一个父提交，会丢掉合并的另一个父提交）。`--review-only` 默认会自动提交，审合并结果时要在启动时显式传 `--auto-commit false`。

**审查**：Codex 执行，Opus 审查（第一轮 REVISE：README 那段让 `--review-only` 直接审合并结果，它默认自动提交、只有一个父提交；第二轮 APPROVE）。fresh Opus 终审 APPROVE（CHANGELOG 两处措辞按它的建议改过，经 Codex 复核）；CI 39209339788 全量通过；真实 run 77b9d07b（默认完整路线）ACCEPTED。v3.2.1 回归（V322-DENY）：Opus 执行，Codex 审查（第一轮 REVISE：CHANGELOG 一句不准确；第二轮 APPROVE）。author probe 的老问题（V322-PROBE）：在 rc2 真实 run 里发现，Codex 执行，fresh Opus 审查 APPROVE。CI 39279622147 全量通过；rc3 真实 run da30eeb5（Claude 作者 + Claude gate，lifecycle on，先跑显式 permission-probe，两个 Claude probe 回合共 17 行 permission_denied）probe PASS，run ACCEPTED。

### v3.2.1：Claude 作者使用子 agent 时，usage.json 不再少算

v3.2.0 试用期内的小版本，只修一个统计问题。

**升级须知**
- run 启动时固定下来、续跑前比对的内容（模型、effort、沙箱、子 agent 开关、agent 正文）没有变化，在 v3.2.0 上开始的 run 换到这一版后可以继续。
- Claude 作者的完整命令行多了一个参数，所以严格模式下旧的 Claude 作者 permission-probe 结果不能沿用，要重新 probe 一次。这和每次升级版本时一样，因为这项检查本来就绑定插件版本号。
- 需要 Claude Code 支持 `--forward-subagent-text`（2.1.303 已验证）。

**修复**
- Claude 作者开着子 agent（默认 `--author-subagents on`）时，子 agent 中只输出文字、不调用工具的请求（比如它最后交回的报告），Claude CLI 默认不输出到流里，所以 usage.json 里少算了这些请求。现在协调器给 Claude 作者加上 `--forward-subagent-text`，这些请求会按消息 id 各算一次。转发过来的子 agent 消息带的是请求开始时的用量快照，输出 token 偏少：子 agent 最后一个请求的输出现在取自 Agent 工具结果里的用量；中间的子 agent 请求没有别的来源，输出仍然只是开始时的快照。只读角色不能开子 agent，命令不变。子 agent 的文字不会被当成作者的回答，也不会算进作者自己的工具调用。
- 转发过来的子 agent 消息里，`content` 有时是一整段字符串，协调器以前读到这种消息会报错，导致这一轮失败。现在能正常处理。

**审查**：Opus 执行，Codex 审查通过（一条 low：旧版 Claude CLI 没有这个参数，见升级须知）；fresh Opus 终审 APPROVE。rc1 的真实 run（Claude 作者用一个子 agent）发现子 agent 最后一个请求的输出只记了开始时的 2 个 token，修正轮（输出改取 Agent 工具结果）经 Codex 审查通过。CI 39196310395、39200164617 全量通过；rc2 真实 run 77f920a7 ACCEPTED，子 agent 最后一个请求记为 773 个输出 token，与 Agent 结果一致。

### v3.2.0：稳定版——已有被忽略的 `.claude/` 目录时，Claude 只读回合不再误报 HOLD

这是一个稳定点：v3.1.2 到 v3.1.10 修掉了真实 run 里暴露的凭据扫描误报、未过 gate 就到 DONE、长命令被掐断、提示命令走不通等问题，这一版补上最后一个已知的误报。之后一到两周只修实际使用中发现的问题，不加新功能。

**升级须知**
- 这一版没有改 run 启动时固定下来的任何值，换版本继续 run 的规则和 v3.1.8 一样（见 v3.1.8 的升级须知）。

**修复**
- 仓库里本来就有一个整体被 gitignore 的 `.claude/` 目录（比如放着 `settings.local.json`）、但还没有 `.claude/.cc-writes` 时，第一次由 Claude 担任的 reviewer、gate 或 shadow 回合会 HOLD："reviewer changed ignored files in the workspace ... the verdict is void"，这一轮的结论作废、白白用掉一次调用。原因是 Claude CLI 自己会在里面建一个空的 `.cc-writes` 目录，改变了 `.claude` 的大小和修改时间。现在只要变化仅仅是多了这个空目录（真目录、属于当前用户、里面没有东西，`.claude` 本身没被替换，其他条目都没变），就不算改动。检查深度和以前一样：`.claude` 里新增、删除或替换文件，`.cc-writes` 不是空目录，或者整个 `.claude` 被换掉，照样 HOLD。
- 上面这项检查列目录时，如果某个条目恰好在两次读取之间消失，协调器以前会抛异常、这一轮变成 uncertain；现在按原来的严格比较处理。

**暂缓到试用期之后（owner 2026-10-17）**：`accept --auto-commit false` 单向降级；只装一个 CLI 也能用；Claude 作者使用子 agent 时 usage.json 少算子 agent 的用量（要改冻结的调用参数）。

**审查**：Codex 执行，Opus 审查（第一轮打回：检查范围被扩大，会带来新的误报；第二轮通过）。fresh Opus 终审 APPROVE：做了变异检查（去掉豁免后两个新测试都失败），并核对了 `.claude` 是链接、是文件、不可读、只忽略 `settings.local.json`、旧格式记录等情况；它提的列目录竞态已修正（Codex 审查通过）。CI 全部通过。两个真实 run 都验收通过：gate 后停路线一个，Claude 作者走完整路线一个；两个仓库都预先放了被忽略的 `.claude/`，Claude CLI 在第一次只读回合建了 `.cc-writes`，都没有 HOLD。

### v3.1.10：旧版本存下的 gate 打回后修复中的 run 也要再过 gate；环境变量变化的 HOLD 写明怎么恢复；两步 reject 不再因重复豁免失效

**升级须知**
- 这一版没有改 run 启动时固定下来的任何值，换版本继续 run 的规则和 v3.1.8 一样（见 v3.1.8 的升级须知）。
- v3.1.8 在 gate 后停路线上已经跑到 DONE、正在等验收的 run：如果最后一次 gate 打回过，修好的代码其实没再过 gate（v3.1.9 修掉的那个问题），新版本不会把它拉回去。验收前看一下 `review-comparison.md` 里最后一次 gate 的结论；打回过的话，先 `reject` 让它重新评审、过 gate，再验收。

**修复**
- gate 后停路线（`--lifecycle-mode off`）上，v3.1.8 及更早版本存下的 run：gate 打回后作者修复中途因限流、调用次数上限等原因停下（不是轮数用完），在 v3.1.9 上 `resume` 仍会不过 gate 就到 DONE。现在 `resume` 时发现"最后一次 gate 打回、之后没再跑 gate"，会让修复后的代码重新过 gate。已到 DONE 的 run 不受影响。
- 换了 shell 继续 run，凭据类环境变量多了或少了一个时，HOLD 以前只说"frozen role dispatch changed; abort or start a new run"。现在如果差别只在这些变量名上，HOLD 会写明多了、少了哪些变量名，并给出恢复命令（`unset A B; export C=<value>`），恢复后再 `resume` 即可继续。只写变量名，不写值。其他变化仍是原来的提示。
- 用 strict 豁免（`--accept-unverified-claude-author`、`--accept-probe-skip`）启动的 run，照着 `reject --intent-only` 打印的下一条命令做两步 reject 时，重复同样的豁免以前会改写状态，第二步报"intent is stale"被拒。现在内容完全相同的豁免不再重复记录，两步 reject 可以照常完成。
- `review_report._status_reason` 的文档字符串改为与代码一致（截断后缀在上限之外）。

**审查**：两个批次交叉审查。V3110-GATE 由 Opus 执行、Codex 审查（通过；用旧版代码确认测试能抓到这个 bug）；V3110-HINT 由 Codex 执行、Opus 审查（通过，按低优先级意见改正了恢复命令的写法）。fresh Opus 终审 APPROVE：用 v3.1.8、v3.1.9 和本版分别起跑，在各个调用上限处截停后用本版继续，两条路线上 gate 打回后修复中的 run 都补跑一次 gate 才到 DONE，最后一次 gate 已通过的不多跑；它提的文档过时一条已修正（Codex 审查通过）。CI 全部通过；默认完整路线的真实 run 验收通过。

### v3.1.9：没过 gate 的代码不会再交出去；长命令留出作答时间；失败原因更好读

**升级须知**
- 这一版没有改 run 启动时固定下来的任何值，换版本继续 run 的规则和 v3.1.8 一样（见 v3.1.8 的升级须知）。
- 行为变化：gate 后停路线（`--lifecycle-mode off`）上，gate 打回后作者修好的代码，现在要再过一次 gate 才能到 DONE（以前每个 run 只跑一次 gate，修复后不再复审）。一直打回的 gate 会用完 EXEC 轮数后停在"EXEC 轮数用完"的 HOLD；每次修复多一次 gate 回合。完整路线原来就是这样。

**修复：没过 gate 的代码到了 DONE**
- 被拒次数用完的 HOLD 上，操作员改了代码再直接 `resume`，以前会不过 gate 跑到 DONE；现在会重新评审、过 gate。旧版本存下的这种 HOLD，升级后读入时一并修正。
- gate 后停路线上 `--max-exec-rounds` 用完、gate 打回后 `resume --add-rounds N`，以前作者修完、reviewer 通过就到 DONE；现在修复后的代码必须再过 gate。旧版本存下的这种 HOLD 同样有效。

**长命令**
- 单条命令的上限给角色留出作答时间：回合超时减去 10%（最多 10 分钟），最少仍是 60 分钟；4000 秒以内的回合不变。默认 2 小时的作者回合现在是 6600000（v3.1.8 是 7200000），4 小时的回合是 13800000。
- 协调器追加到任务末尾的长命令规则，现在放在单独的标题"Coordinator rule for long commands"下，不会读起来像操作员原话。
- DOCS 评审的"没有观察到测试成功"现在也会写明命令在角色的命令工具里超时。

**HOLD 与评审**
- 文件名带 TAB 或反斜杠时，SECURITY 现在能归类（反斜杠按路径分隔符）；仍无法归类的文件名，HOLD 会写明出口：改名或删掉后 `resume`，或者 `abort`。
- 只改写 PLAN 的评审，REVISE 里只剩不阻塞意见时，按"通过，留建议"进入 EXEC，不再让操作员中止。

**失败原因与报告**
- CLI 失败原因先去掉 ANSI 颜色码再识别，带颜色的 `error:` 行不再丢失。
- `status --brief` 里 160 字以内的原因完整显示，更长的保留开头和结尾。
- review-pr 报告的 Status 行：凭据会被遮掉，压成一行，转义 `|`，过长会截断。Security 标题按条目计数（同一个凭据被聚合的多处命中只算一条）；`line_start: 0` 的意见只显示路径。

**审查**：三个批次都由 Opus 执行、Codex 审查（V319-HOLD 打回两次后通过），三批合并无冲突。fresh Opus 终审 APPROVE：用 fake CLI 驱动两条路线下 gate 一直打回、打回一次、被拒次数用完、`withdraw-findings`、从 v3.1.7 / v3.1.8 存下的 HOLD 升级继续等场景，没有找到未过 gate 就到 DONE、死循环或升级后被拒的情况。合并后有一个测试按新的进度行格式读错了位置，测试改为读 REFUSED 行，经 Codex 审查通过。CI 全部通过（263 个任务）；默认完整路线的真实 run 验收通过。

### v3.1.8：角色单条命令的上限跟随回合超时

**升级须知**
- 这一版没有改 run 启动时固定下来的任何值，但 run 记着启动它的协调器目录。
  - 在同一个目录里就地更新（例如同一个 clone 切到新版本）：默认的高效模式下，v3.1.7 开始的 run 可以直接 `resume`，继续后的回合使用新的上限。严格模式（`--strict`）且作者是 Claude 的 run，要先成功跑一次 `permission-probe`，再 `resume`。
  - 从新版本的目录继续（插件缓存按版本分目录，固定副本是 `review-loop-v3.1.8`）：gate 后停路线（`--lifecycle-mode off`）的 run 会先 HOLD，说代码路径变了；按提示跑 `permission-probe`，再 `resume` 即可。完整路线的 run 会被拒绝，请回到启动它的那个 v3.1.7 目录跑完（换一份 v3.1.7 副本也会被拒），或者 abort 后开新 run。这和以前换版本时一样，不是这一版新加的限制。
- v3.1.6 及更早开始的 run 仍按 v3.1.7 的升级须知处理。

**修复**
- Claude 担任的角色，单条命令的上限从固定的 60 分钟改为该回合的超时（至少 60 分钟）：reviewer、gate、shadow 等用 `--timeout`，EXEC、FINISH、DOCS 作者用 `--exec-turn-timeout`。长命令规则里告诉角色的超时数字同步改成这个值。来自现场：一个 `--timeout 14400` 的 run，测试命令要跑一个多小时，Claude gate 两次在 60 分钟处被杀。
- 回合超时超过 1 小时、任务里原来没有长命令规则的回合，现在在任务末尾加上这条规则：默认是 EXEC 和 DOCS 作者（`--exec-turn-timeout` 默认是 max(7200, `--timeout`)，最多 14400 秒，所以默认至少 7200000）；`--timeout` 大于 3600 时，PLAN 作者等其他回合也会加。FINISH 和 POLISH-Q 写手原来就有这条规则，只是数字变了。
- 命令不会比它所在的回合活得更久；配置的测试命令要给角色留出作答的时间，最好明显短于回合超时。
- 默认设置下，reviewer、gate、shadow 的提示词和环境变量与 v3.1.7 完全相同。

**审查**：Codex 执行，Opus 审查（第一轮打回一个测试替身，第二轮通过）。Opus 实际驱动了 v3.1.7 写出的 run 在新代码上继续，gate 后停和完整路线都跑到 DONE。fresh Opus 终审指出升级须知把换目录继续说得太简单，已按上面改正。探针：上限设为 2 小时时，Claude Code 跑完了 62 分钟的命令；上限设为 4 小时时，跑完了 125 分钟的命令。CI 全部通过；gate 后停路线、Claude gate 的真实 run 用 5400 秒回合跑完 62 分钟的测试，验收通过。

### v3.1.7：评审回合更省，操作员可以撤回意见，SECURITY 只看本次改动，外加一批现场缺陷修复

**升级须知**
- 用 v3.1.6 或更早版本开始、还没结束的 run，请用启动它的那个版本跑完或中止。原因：这一版第一次改了内置的 gate 提示词，而 run 绑定启动时的那一份。
- 如果已经升级，对旧 run：`status`、DONE 上的 `accept`、`abort` 可以用；`resume`、`resume --add-rounds`、`permission-probe` 会被拒绝，拒绝信息写明出路；`reject` 也会被拒绝，并且不留任何记录。不想回到旧版本时，用带 `--scope-change` 的 `note` 或 `reject`（视 run 的状态而定，拒绝信息会说是哪一个）开一个接续的 run，或者新开一个 run。
- 这一版改掉了 v3.1.6 说明里写着"不变"的两条：还有轮数时，只剩不阻塞意见的评审不再每次都送回作者（见下一节第一条）；最后一轮的出口现在也适用于 PLAN。

**评审回合**
- 只剩不阻塞意见的 REVISE，每个阶段只送回作者修一次。之后再出现同样的情况，即使还有轮数，也按"通过，留建议"继续（`APPROVE_WITH_ADVISORY`）。操作员 `reject` 送回后，EXEC 重新得到一次机会。送回的那一次，作者拿到的任务会说明这些意见不阻塞、每条意见的摘要是什么。
- 轮数用完时的出口也适用于 PLAN：评审没有新问题，只是把以前留下的不阻塞意见标成"仍未解决"，PLAN 按"通过，留建议"进入 EXEC。
- 质量写手（POLISH-Q 的 writer）改完后的那次重审，如果只剩不阻塞的意见，写手的改动现在保留。此前整组改动会被回滚。
- 写手的改动被整组回滚时，重审里新发现的、和写手改的文件无关的阻塞问题不再一起撤掉，而是留下来交给作者修，并照常受轮数上限约束。
- 提示词：评审看到的遗留意见清单，每行带上来源、严重程度和安全标记；写明哪些意见阻塞、不阻塞的意见可以保持"仍未解决"而不必给 REVISE；评审和 shadow 有了"值得报"的门槛；gate 的模板不再鼓励把被驳回的阻塞项降成 medium/low 留着。
- 上面几条的前提都没有变：配置的测试通过、评审有自己的运行证据、评审看的是当前这份代码，并且没有阻塞的意见还开着。

**新命令：`withdraw-findings`**
- 操作员明确决定某条意见不采纳时，用 `withdraw-findings --finding F003 [--finding F007 ...] --reason TEXT` 撤回。和 `accept` 一样分两步：先 `--intent-only`，再 `--expect <digest>`。
- 不能撤回的：安全类意见、凭据扫描的命中、专项评审拥有的意见、gate 的 CRITICAL/HIGH。
- persistent reviewer 会被告知哪些意见已由操作员撤回，它之后对这些意见的处置不再计入；fresh 的 shadow 和 gate 只拿到这个决定本身。`handsfree` 模式下不会执行这个命令。
- 之后每一个会改代码的回合（EXEC 作者、FINISH、质量写手、DOCS 写手）也会被告知撤回了哪些意见、为什么，并被要求不要把撤回的改动做回去；还开着的意见如果和撤回决定冲突，保留决定、不修那条意见，并在报告里说明。来自发版前的真实 run：作者没被告知，修一条还开着的意见时把操作员刚撤回的决定推翻了。
- 撤回之后提示的下一步按实际状态给出：轮数还在上限内时是 `resume`（重新审查同一份代码）；本轮已经用掉时是 `resume --add-rounds N`。由旧版本开始的 run，`withdraw-findings` 在 HOLD 时直接拒绝，不留记录。

**SECURITY 阶段**
- 完整路线末尾的 SECURITY，现在只为本次 run 新增或改动的文件里的敏感路径和内容命中而停。已经提交、这次没动过或被这次删掉的文件里的同类命中，只打印一次 NOTE，并记入 SECURITY 回执。
- 仍然会停的：新增或改动的文件超过 8 MiB、内容扫描总量超过 256 MiB、`.gitignore` 覆盖有缺口、安全评审提出意见。
- 放弃的是"顺便给仓库的历史问题做一次体检"。EXEC 阶段对新增行的凭据扫描没有变。

**修复**
- Claude 担任的角色跑配置的测试命令时，单条命令的上限从 10 分钟提到 60 分钟（仍受该回合 `--timeout` 约束）。此前产品自己的规则让角色把超时设成 10 分钟，更长的测试会被中途杀掉，run 随后以"没有观察到成功的测试"HOLD。现在这种 HOLD 的原因会写明"命令在角色的命令工具里超时"。来自现场：一天内三个 run 这样停下。
- 仓库里有非 ASCII 文件名的未跟踪文件时，每个 run 都会在第一次评审前停下，已修。评审材料里的中文路径现在可读。
- review-pr 报告：gate 的意见保留说明和行范围；同一个凭据被两个扫描器报出时只列一次。
- 写入阶段（FINISH、DOCS）造成的轮数上限 HOLD，不带参数的 `resume` 不再越过它，需要 `resume --add-rounds N`。质量写手已记录的第二次尝试在 `resume` 时复用。DOCS 写手在允许范围内写入后 HOLD 的 run 可以继续。
- CLI 失败的 HOLD 原因现在写成 `CLI exit N: <原因>`，超时写成 `CLI exit -9 (timed out after N s)`。此前登录过期、模型不可用、超时都只显示 `CLI exit 1`。`--resume-timeout` 的上限提到和 `--timeout` 一样（86400 秒）。
- 用量统计的四处少算或重复算：失败的 Claude 回合里子代理的用量、Codex 重派、被放弃的回合；`CODEX_HOME` 为空或写成 `~/.codex` 时按未设置处理，这同时修好了这种写法下 EXEC 批准找不到命令证据的问题。
- 默认配置下归 DOCS 阶段写的文档（例如 CHANGELOG.md），现在会告知 PLAN 的作者、评审、shadow 和 gate，不再只告诉 EXEC 的作者。
- 预检扫描超限的报错写明文件、大小和两个上限；AWS 文档里的示例 key 不再算命中；同一处命中在 HOLD 原因里只显示一次。
- 各处 HOLD 和拒绝时给的操作提示，只列在那个状态、那条路线上确实能用的命令；`commit_skipped` 只记原因。
- 额度恢复提示在多种说法并存时取更具体的那个；若干文档和实际行为不符的句子已改正；CI 上偶发失败的一个测试夹具已修。

**不变**
- 阻塞的意见（评审的 CRITICAL/MAJOR、安全类、gate 的 CRITICAL/HIGH）没有解决时照旧 HOLD，任何新出口都不会越过它们。
- gate 后停的路线（`--lifecycle-mode off`）继续支持，上面的评审回合规则和新命令在这条路线上同样适用。

**审查**：十四个批次加五个后加的批次，每个都由一家模型执行、另一家审查（Codex 执行的由 Opus 审，Opus 执行的由 Codex 审），被打回的改完再审；四次集成对齐。fresh Opus 终审做了两次：第一次指出旧版本的 run 升级后操作提示走不通，第二次指出 `withdraw-findings` 之后的下一步提示在两种状态下走不通；两次的修复都经 Codex 审查通过。另有一轮能实际跑测试的 Codex 终审 APPROVE。发版前跑了真实 run：默认完整路线一个，验收通过；操作员撤回意见的路径一个，暴露了上面"作者没被告知"的问题，修复后重跑，验收通过。两个候选版本的 CI 全部通过。

### v3.1.6：最后一轮只剩不阻塞的意见时，不再 HOLD

**改动**
- EXEC 的最后一轮，如果评审自己没有新问题，只是把以前留下的不阻塞意见（比如 gate 的 MEDIUM/LOW）标成"仍未解决"，并且配置的测试通过，run 现在按"通过，留建议"继续（`APPROVE_WITH_ADVISORY`），这些意见保持打开并标为 advisory。此前这种情况以 `EXEC round limit reached` 结束。来自现场：四个真实 run 都这样停下，每个只剩一两条 gate 的低级别意见。
- 可选的建议修复轮（`advisory_fix_round`）现在确实只修一轮。此前重审若只把旧意见标成"仍未解决"，会继续送回作者，直到轮数用完。
- 额度用完的 HOLD 现在也带上 "try again in …" 和 "try again later" 这两种恢复提示（此前这两种说法下 HOLD 类型正确，只是没有提示）。

**不变**
- 还有轮数时，这类意见照旧送回作者修。
- 阻塞的意见（评审的 CRITICAL/MAJOR、安全类、gate 的 CRITICAL/HIGH）在最后一轮仍未解决，照旧 HOLD；配置的测试没通过、评审没有自己的运行证据、评审看的不是当前这份代码，也照旧 HOLD。
- PLAN 阶段不变。gate 后停的路线（`--lifecycle-mode off`）同样适用这个出口。
- 已经在旧版本上因轮数用完而 HOLD 的 run 不会因为升级而改变结果：run 绑定启动它的那份程序，换成新版本 `resume` 会被拒绝。用原版本 `resume --add-rounds N` 继续（行为仍是旧的），或者用新版本新开一个 run。

**文档**
- 凭据扫描读的是 coordinator 为扫描现算的补丁，不是 `context/delta.patch`；只有 CR 换行的文件在 git 里是一行，命中一律报在第 1 行。
- guide 的 "Hard caps" 一条补了一句，说明上面的出口。

**审查**：Opus 执行；Codex 审查一轮 APPROVE（一条文档措辞建议，已由 Codex 改正）；fresh Opus 终审 APPROVE，另加一轮能实际跑测试的 Codex 终审 APPROVE，都没有阻塞项。新增 11 个测试，已有断言都保留。

### v3.1.5：认出 Codex 的用量上限提示

**修复**
- Codex 用量用完时，run 现在会停在"额度用完"的 HOLD（`hold_kind: rate_limited`），带上 CLI 给的恢复时间，失败的那一步不计入调用次数；恢复后 `resume` 会重派同一步。此前 Codex CLI 0.160.0 的提示用的是弯撇号（`You’ve hit your usage limit`），coordinator 只认直撇号，结果 run 以笼统的 `CLI exit 1` 结束，还多算了一次调用。来自 2026-10-12 的现场：四个真实 run 同时这样停下。
- 同一条规则里的一个旧笔误：本意是接受 "You have hit your … limit"，实际接受的是 "You ave hit …"。现在接受前者，不再接受后者。

**不变**
- 其余限额和限流提示的识别没有变化（Claude 的限额窗口事件、API 错误消息、HTTP 429 等）；普通错误仍按原来的方式计入调用次数。
- 用 v3.1.4 停在 `CLI exit 1` 的 run 不需要特别处理：额度恢复后照常 `resume`。

**审查**：做这一批时 Codex 额度已用完，审查先按规则由 Opus 做（一轮 APPROVE，一条小建议已修），fresh Opus 终审 APPROVE；额度恢复后 Codex 复审 APPROVE，没有问题。新增 3 个测试、扩充 1 个，已有断言都保留。

### v3.1.4：凭据扫描的几处小修正

处理 v3.1.3 和 v3.1.2 两次终审留下的不阻塞建议，不加新机制。

**修复**
- 二次转义的私钥现在会命中。一份 JSON 整个再存成字符串时（例如 service-account 文件被字符串化后写进源码或配置），换行会写成两个反斜杠加 `n`，此前新增行扫描和 SECURITY 阶段的整仓扫描都漏掉。只有标记、后面没有密钥内容的写法仍然不算。
- gate 处因凭据 HOLD 后，只删掉一部分命中再 `resume`：run 会再次 HOLD，但 findings ledger 里没有 open 的 `secret-scan` 记录。现在剩下的命中有一条 open 记录，位置正确。
- 文件里有换页符（`^L` 分页）或单独的回车符，而且后面紧跟缩进文本时，新增行扫描报告的行号会后移。现在行号和 git、编辑器一致。同一行里回车符后面的凭据以前会被跳过，现在会报告。

**文档**
- 写明一条接受的残余：被 `_`、`.`、`:`、`/`、`-`、`|`、`#` 分段、每段都短于 16 个字符的密码形字面量不命中。

**不变**
- 其余规则、`secret-scan-allow` 的写法、评审看到的 `context/delta.patch` 都没有变化；SECURITY 阶段的行号算法没有改动。
- 用这一版的规则重放两个真实仓库的 704 个提交，结果与 v3.1.3 相同。

**审查**：Codex 审查一轮 APPROVE，fresh Opus 终审 APPROVE；新增 2 个测试，私钥测试增加 5 个形态，没有改动已有断言。

### v3.1.3：凭据扫描减少误报

用 v3.1.2 的规则回放了两个真实仓库的 704 个提交：14 个提交被拦，只有 1 个是真凭据。这一版按回放结果收紧规则，不加新机制。

**不再误报**
- 私钥块：只出现 `-----BEGIN ... PRIVATE KEY-----` 标记不再命中，标记后面要跟着密钥内容（至少 40 个 base64 字符，中间可以换行）。去掉标记用的正则、包住运行时生成密钥的模板字符串都不算。**这条规则也用于 SECURITY 阶段的整仓扫描**：仓库里只有这类标记的项目，完整路线不会再在 SECURITY 被 HOLD。
- JWT：第三段（签名）至少 43 个字符才算；header 里带 `x5c` 证书链的 token 是签名数据（例如 App Store 的签名交易），不算凭据。测试里的短假 token 不再命中。
- 名字含 key、secret、token 或 password 的赋值：值以 `sb_publishable_`、`pk_live_`、`pk_test_` 开头，或名字里带 public、publishable 时不算；整个值是 JWT 形状时只由 JWT 规则判断。
- 用竖线或 `#` 连接的组合 id（例如 `event_key = "wsop2026|main2026|event12"`）不再被当成随机串。

**不变**
- 真凭据照常命中：粘贴成字面量的 JWT 和 API key、`sk-` 系列 key、完整的 PEM 私钥（多行块或带 `\n` 的单行字符串）。新增行扫描里，标记行和下一行的密钥内容算一处命中，位置报在标记行。
- 其余 5 条整仓规则（AWS key id、GitHub、Slack、Google、Stripe live token）没有改动。`secret-scan-allow` 的写法和作用范围不变。

**修复**
- 带空格的文件路径在"作者改动里出现审查历史"的提示中不再多出一个制表符。

### v3.1.2：每条路线都检查新提交的凭据

**新增：凭据扫描**
- 每条路线都会检查本次改动新增的行里有没有硬编码凭据，包括 `--lifecycle-mode off`、review-only 和 review-pr 报告。检查在每次 EXEC 评审结论被接受之前和 gate 之前各做一次，不依赖 reviewer 是否看到。
- 能识别的形态：JWT、`sk-` / `sk-ant-` / `sk-proj-` key、AWS key id、GitHub / Slack / Google / Stripe live token、私钥块，以及名字含 key、secret、token 或 password 的变量被赋了一长串随机字面量。占位符（`xxx`、`<...>`、`${...}`、changeme、example、dummy、test、`your_...`）和从环境变量或配置里读取的写法不会命中。
- 命中后作者收到一条阻塞 finding，在正常的 EXEC 轮里改掉。finding 只写 `path:line` 和规则名，不写凭据的值。
- 没有 EXEC 轮次可用时 run 会 HOLD：在工作区里删掉凭据后 `resume`（会重新评审），或者 abort。
- review-pr 报告把它列在 Security 小节。要贴到 PR 的报告正文也按同样的规则检查，正文里引用了 JWT 或 `sk-` key 时不会发出去。
- 故意保留的测试 fixture 可以豁免：在 work item 里加一行 `secret-scan-allow: <path or glob>`，每行一个路径、目录或 glob。豁免的命中记录在 `state.json` 的 `secret_scan` 里，不阻塞。

**不变**
- SECURITY 阶段仍然用原来的 6 条规则扫描整个仓库，行为与 v3.1.1 相同。仓库里原本就有的 JWT 样例或 key 命名的字面量不会拦住 run；新增的规则只看本次改动新增的行。`secret-scan-allow` 不影响这 6 条。

**修复**
- off 路线下 profile 写了 `auto_commit: true` 时，启动会提示这个设置被忽略（off 路线从不提交），交付报告里也有一行说明；accept 的输出不再写成"auto_commit off"。
- workspace profile 设 `lifecycle_mode: on` 时的拒绝提示改为"lifecycle_mode on is operator-only"，说明 off 是允许的。
- skill 只在没有 profile 设置 `lifecycle_mode` 时才传 `--lifecycle-mode on`，不再覆盖 profile 里的 off。
- work item 点名带数字的模型 id（例如 `claude-opus-5-5`）时，id 的每一段都不算历史标记；"pre-Opus"这类没有数字段的写法不再豁免。
- 带空格的文件路径在凭据扫描里能正确报出位置，`secret-scan-allow` 也能匹配。

### v3.1.1：恢复"gate 后停下"路线（`--lifecycle-mode off`）

**修复**
- v3.1.0 把 `--lifecycle-mode off` 对用户关掉了，这不是想要的效果。现在恢复为正式支持的路线：PLAN → EXEC → GATE → DONE（等待验收），之后的收尾、文档、安全审查和合并交回给你自己做；`auto_commit` 关闭时，accept 不提交，把工作区原样交回。行为与 v3.0.4 相同，原来的启动命令不用改。
- 新 run 的默认仍是完整 lifecycle；要在 gate 后停下，显式传 `--lifecycle-mode off`，或在 profile 里写 `"lifecycle_mode": "off"`。
- 已经用 off 开跑的 run 可以照常 resume、accept、reject、note、abort。
- 仍然不支持：gate off、round-limit HOLD 的 override 验收、strict 模式下的 Claude-author opt-in 和 probe-skip 验收。拒绝提示不再说 off 已被删除。

**内部**
- 取消"分步删除 off 路线"的计划（ADR-19 取代 ADR-18）。
- 165 个原本走 off 的测试改为在 on 下运行，断言不变。

### v3.1.0：用户不能再选 lifecycle-off 路线（分步删除的第一步）

**变更（会影响用户）**
- `--lifecycle-mode off` 不再接受，所有 run 都走 worktree lifecycle（PLAN → EXEC → GATE → FINISH → POLISH-Q → DOCS → SECURITY）。review-only 也一律走 lifecycle。
- 只在 off 路线下才有用的选项一并移除，会直接拒绝并说明改用什么：gate off、round-limit HOLD 的 override 验收、strict 模式下的 Claude-author opt-in 和 probe-skip 验收。`--accept-unverified-codex-cli` 保留。
- 已经用 off 开跑的 run：resume、accept、reject、note、abort 等操作会被拒，提示改用固定副本 `~/paired-runs/review-loop-v3.0.4` 跑完；`status`、`stop`、`snapshot` 照常可用。
- workspace 或 operator profile 里还写着 `"lifecycle_mode": "off"` 时，`status`、`stop`、`snapshot` 不受影响；其他操作的拒绝提示会写明这个设置来自哪个 profile 文件。

**内部**
- off 的代码路径暂时只留给测试套件使用（未写进文档的内部开关）。之后分步把测试迁到 on，迁完再删掉这条路径（ADR-18）。
- 删掉 29 个只测 off 专属行为的测试，换成拒绝相关的测试；其中两个仍有通用价值的（turn 身份摘要、冻结的 docs 配置）改写成 on 模式保留。

### v3.0.4：3.0.2/3.0.3 终审建议收尾；evidence guard 不再误拦工作区里的 evidence/ 目录

**修复**
- evidence guard 的兜底检查（typed guard 解析不了的调用才会走到）不再把工作区里嵌套的 `evidence/` 路径（如 `tests/evidence/a.txt`）当成读取 run 的证据目录。本次 run 证据目录和审查输出目录的绝对路径，以及裸写的 `evidence/`、`./evidence/`、`~/evidence/`、`../evidence/` 照样拦；shadow 和对抗审查输出的角色隔离检查不变。
- 工作项只写了带连字符的模型 id（例如 `gpt-6-astra`）时，代码里裸写的 `ASTRA` 也按"工作项讲的就是这个模型"豁免。署名写法、以模型命名的目录照样拦。
- docs reviewer 的"至少 MAJOR"规则收窄：只管 DOCS 阶段写的说法，以及声称存在但实际没有的测试、检查或结果；用户原有文档里的其他不准确之处按正常严重度判断。
- DOCS writer 的提示里，"本轮自己读到的结果"也算有依据的事实，前后两句措辞一致了。

**文档**
- README 流程图里 GATE 退回的条件改为"critical / high with complete six-part body"，与代码一致。
- BACKLOG 清理：已完成和已过时的条目移到 Done 区；两条只影响 strict probe 的条目按"合理防护"原则作为可接受的残余关闭。

### v3.0.3：产品代码里合法出现的模型名不再被 gate 当成审查历史

**修复**
- 工作项本身讲的就是某个模型（例如产品里的 reader 模型叫 Astra，或者有 `gg/readers/opus.py`）时，改动里新增的裸模型名（Astra、Opus、Claude、Codex）不再被 shadow/gate 前的独立性扫描当成审查历史。以前这种 run 会以 `gate independence check rejected history in context/delta.patch: ASTRA` HOLD，而且没有办法继续（poker-news-bot 在 3.0.0 上遇到）。工作项里没提到的模型名、以及 "Astra approved"、"Per Claude.ai"、以模型命名的目录、finding 编号、verdict 词这类审查历史的写法照样拦。
- EXEC reviewer、shadow 和 gate 的提示也加了同样的例外，不再把这类合法的产品名报成 MAJOR。

### v3.0.2：DOCS writer 只写有证据的事实；README 加流程图

**修复**
- DOCS writer 不再在 CHANGELOG 等文档里写没观察到的测试、检查或审查结果（v3.0.0 发版验证 run 里出现过一句虚构的"额外检查已通过"）。run 的条目只写工作项和改动；最终审查、SECURITY 和提交信息留给交付报告。docs reviewer 发现文档里有错误或没有依据的说法时，至少判 MAJOR（会阻塞）。

**文档**
- README 的 "How a run goes" 加了一张 Mermaid 流程图（GitHub 直接显示）：从请求到交付的每个阶段、可选环节和所有"回到 EXEC 重新审查"的箭头，并说明 review-pr 只出报告的路线。

### v3.0.1：resume 可以提高调用上限；修正超时说明

**修复**
- `resume --max-invocations N` 现在可以提高已保存的调用上限（只升不降，同值也接受；profile/项目配置的默认值不算显式提高）。以前 POLISH-Q 预算不足时提示"raise --max-invocations"，但 resume 会以 `resume configuration differs` 拒绝，实际只能 abort。提高记录在 state 的 `invocation_cap_raises` 和进度事件里；宿主只在用户要求时才提高，之后的命令要传提高后的值。report 模式的单独预算不受影响。
- lifecycle 模式下，resume 时提高 `--exec-turn-timeout`、`--resume-timeout` 或调用上限后，下一次派发会因冻结清单的配置哈希变化而 HOLD（`frozen role dispatch changed`）。现在 resume 只重算配置哈希，agent 正文、角色参数和 gate prompt 的变化仍会被拦住。之后不带 `--resume-timeout` 的 resume 沿用已保存的 timeout。

**文档**
- `paired_session/README.md` 和 CLI 帮助：`--exec-turn-timeout` 用于 EXEC、FINISH、DOCS 三个阶段的 author turn（以前写成只用于 EXEC）。
- BACKLOG 新增：DOCS writer 可能把未核实的说法写进 CHANGELOG（ws41 实例）。

**审查**：Codex 审查 APPROVE；fresh Opus 终审第一次 NEEDS_CHANGES（lifecycle 模式下提高后无法派发），修复后复审 APPROVE。

### v3.0.0：legacy 彻底退役后的第一个大版本（全仓库复查完成）

legacy review-loop 已在 2.13.x 删除；这一版完成全仓库复查（ADR-17），文档与当前行为一致，并删掉只为旧格式保留的兼容代码。

**升级前必读（不兼容变化）**
- **在跑的 run 请用 2.13.x 收尾。** 3.0.0 引入 state 格式版本门：2.13.x 及更早保存的 run，用 3.0.0 执行 resume/accept/reject/note/abort/attach-verification/permission-probe 都会被拒绝，只打印一行提示（`status`/`stop`/`snapshot` 仍可用）。请用固定副本（例如 `~/paired-runs/review-loop-v2.13.5`）把它们跑完或中止，再切到 3.0.0 开新 run。
- 12 个 `agents/*.md` 重写，冻结的 role manifest 哈希随之改变，这也是旧 run 不能在 3.0.0 上 resume 的原因之一。
- `skip_globs` / `--skip-globs` 删除：profile 里还写这个键会报 unsupported key，命令行参数直接报错。
- lifecycle-off 路线删掉四个功能（owner 选择方案 A）：off 路线的 polish round、`resume --polish`（只剩拒绝提示）、FIELD-32 最终 gate 复检。`--lifecycle-mode off` 仍作为最小路线保留（新 run 默认 `on`）；`--polish-round on|off` 和 profile 里的 `polish_round` 不再起作用，接受但忽略。整条 off 路线的删除排在 3.0 之后。

**行为变化**
- `accept` 没有提交时，所有流程都会打印 `UNCOMMITTED:` 行并在交付报告里列出要自己提交的文件（以前只有 review-only 这样做）。
- 删除旧 state 的兼容代码（缺键补默认值、字段迁移、invocation 预算迁移、未冻结的 reviewer allowlist 等），由版本门取代。

**文档**
- `paired_session/README.md` 成为 coordinator CLI 规则的唯一权威说明，逐条对照代码更正；入口协议 PSE 中对应段落精简为宿主行为加链接。
- agents：writer 类 agent 的结尾说明改为按调用方 schema 回答；各 specialist 保留审查要点，去掉 Orchestrator、session 文件、Step 3.x 等旧说法。

**审查**：每个单元都经 Codex 审查，并通过 fresh Opus 终审；V3 终审一次 REQUEST_CHANGES（示例配置里的 `polish_round: on` 会被拒绝），修复后复审 APPROVE。

### v2.13.5：efficient 模式的 run 不再因 CLI 自动升级而 HOLD

**修复**
- run 进行中 Claude 或 Codex CLI 自动升级后，efficient 模式的 run 不再 HOLD（owner 2026-10-08；此前 Claude CLI 从 2.1.281 升到 2.1.293，poker-news-bot 的三个 run 都停住了，要手动 `permission-probe` 再 `resume`）。
  - 识别为正常升级的情况：Claude 在同一个 `~/.local/share/claude/versions/` 目录下换成更高的版本；Codex 原地更新、路径不变，新版本号能读出来。
  - 升级会记进 state 的 `program_updates`（新旧路径、sha256、版本），重新冻结后继续跑。
  - 其他变化仍然 HOLD：降级、换了安装目录、版本号读不出、PATH 或其他程序变了。strict 模式不变。
  - efficient 模式的 HOLD 提示改为说明程序在 run 开始后变了，以及怎么恢复（`permission-probe` 后 `resume`）。
- 已经在跑的 run 仍用原来的版本，需要新开的 run 才会用到这个修复。

**审查**：Codex 审查两轮没有代码问题，fresh Opus 终审 APPROVE；新增 13 个测试，没有改动已有测试。

### v2.13.4：v3.0 复查第二批（删掉测试专用的 fake lifecycle，CLI 默认走 worktree 生命周期）

ADR-17 复查的第二批。在跑的 run 不受影响：已保存的 run 继续按它保存的模式 resume。

**行为变化**
- 直接调用 `bin/paired-session` 新建 run 时，`--lifecycle-mode` 默认改为 `on`（ADR-17 V1），和两个宿主的 skill 入口一致（入口本来就显式传 `on`）。已保存的 run 读取自己的模式，不受新默认值影响；以前保存为 `on` 的 run 在 resume 时不带这个 flag 会报配置不一致，现在可以直接 resume。

**删除**
- 删除只供测试使用的 fake lifecycle：20 个 `paired_session/` 模块及其专属测试，约 8000 行（ADR-17 V4）。真实 run 从不走这些分支，删掉的调用点都是空操作。

**开发者文档**
- CLAUDE.md、ARCHITECTURE.md、DESIGN.md 删掉 compass adopt 时留下的 README 快照块（ADR-17 V9），改为描述当前 coordinator；STATUS.md 按 v2.13.x 和 v3.0.0 复查重写；README 补上各阶段 finding 的去向。

**审查**：每个单元都经 Codex 审查 APPROVE，并通过 fresh Opus 终审；V4 与 V1 的全量 CI 均为绿。

### v2.13.3：v3.0 复查第一批（文档对照当前行为）

legacy 删除后，全仓库复查文档是否与实际行为一致（ADR-17）。这一版是复查的第一批修复，不影响在跑的 run。

**行为变化**
- `.review-loop/config.md` 里的 `auto_commit: false` 现在也对 `/review-loop` 审现有代码（review-only）生效：两个宿主的入口都会传 `--auto-commit false`，accept 时不再提交。不设或设为 `true` 仍按 review-only 的默认，accept 时做一次本地提交（ADR-17 V6）。
- `scripts/read_protocol.py --output` 只接受系统临时目录下的绝对路径；`scripts/delivery_scope.py` 删掉 `check` 子命令和"输出可写进未跟踪 `.review-loop/`"的例外。入口和 coordinator 本来就不用这些分支（ADR-17 V5）。

**模型照着做的说明（skill、入口协议 PSE）**
- 交付报告只在 ACCEPTED 时生成；`accept` 打印的 `COMMIT:`/`UNCOMMITTED:` 和 `REPORT:` 行要原样转给用户。
- `--plan-only` 映射到 `run --stop-after-plan`，在 PSE 里统一写一次。
- guide：`soft_limit_exec` 默认 4，补上 `resume --add-rounds N`；Codex 端注明只支持 macOS。
- loading.md 改从插件根目录读取；reorganize 的 `diff` 包括未跟踪文件；code-quality-loop 的参数提示更正。
- 3 处模型可见的 prompt 去掉 "legacy review-loop Step 3.x" 字样（指令不变）。

**用户文档**
- README 重写：产品介绍、"How a run goes"（阶段、角色、默认模型）、"Ending a run"、"Run control"、review-pr、Quality Polish、配置说明（项目配置与 operator profile 的分工）、测试命令、目录结构。
- 配置模板的值全部改成注释，照抄不会改掉默认值；Codex 安装文档补上 macOS 和 `gh`；迁移指南的 legacy 对照表标为历史。
- 本仓库 `.review-loop/config.md` 删掉不生效的 `reviewer_model`（ADR-17 V7）。

**历史文档**
- 22 个设计文档加"历史文档"说明头；13 个没有在线链接的旧文档移到 `docs/history/`，删掉 `tasks/` 下 2 份过时计划（ADR-17 V8）；efficient-mode、e2e-6、detach、1c 中错误的操作说明已更正。

**审查**：每个单元都经 Codex 审查 APPROVE，并通过 fresh Opus 终审。

### v2.13.2：legacy 删除后的清理（LG-DEL-3）

- `scripts/run-skill-lint`：删掉指向已删文件的检查路径（plan/execute、`.codex/agents`）。
- README 和 `review-loop-config.example.md`：删掉 paired-session 不再读取的配置键和章节，包括模型相关的键、`codex_*`、`commit_message_prefix`、`cross_vendor_review`、`adversarial_gate_skip_paths`、"Reviewer Modes"，以及 legacy 的 Context File 和 soft-limit 提示。保留的键按 paired-session 的实际行为重新说明；模型由 operator profile 决定。
- `docs/install-codex.md`：改为列出 Codex 端现有的 4 个 skill。ARCHITECTURE.md 的迁移快照加注"历史快照，所述流程已删除"。
- lint 契约：针对已删除配置键的 mapping 和断言，合并为一条 `model_keys_not_applied`。

**对使用方**：行为不变，只改文档和 lint。完整的 README 重写在 v3.0 复查时做。

**审查**：Codex 第 1 轮 APPROVE；fresh Opus 终审 APPROVE，lint 0 FAIL，`tests/` 211 passed。

### v2.13.1：删除 legacy 流程（LG-DEL-2）

**删除（owner 10-07 ADR-16 批准，10-08 再次授权）**：
- 命令和 skill：`/review-loop:legacy`、`/review-loop:plan`、`/review-loop:execute`，以及 Codex 的 plan/execute skill 和 Codex Stage 1 流程（`.codex/agents/`）。替代用法：已有计划或审查现有代码用 `/review-loop`；只写计划用 `/review-loop:paired-session --plan-only`。Codex 端明确要求 legacy 的请求会被拒绝并给出一句说明。
- legacy 的协议文档 10 份、脚本 23 个（包括 reviewer launcher、并行审查调度、M7 研究工具、`run-skill-smoke`）、只测 legacy 的测试和 fixture。共删除 197 个文件。
- review-pr 和 code-quality-loop 只保留 paired-session 入口；loader 只剩 `entry-review-loop` 和 `entry-paired-session` 两个 stage。
- 现在 Claude 端 6 个 skill，Codex 端 4 个。12 个 agent 文件全部保留（在跑的 run 会对它们做哈希）。
- guide、README 中提到已删内容的句子、CLAUDE.md 的 Codex 说明、迁移文档同步更新；完整的 README 重写在 v3.0 复查时做。

**对使用方**：默认入口的行为不变，已经在 v2.13.0 里不会再走到 legacy。

**审查**：Codex 审查 2 轮后 APPROVE_WITH_FINDINGS；fresh Opus 终审确认 paired-session 路径上没有任何引用指向已删文件，但打回了一处：被删的 loader 测试文件里有 2 个测试保护的是 paired-session 仍在用的行为，已原样移回 `tests/protocol_loading_test.py`。lint 契约删除 613 条只锁 legacy 的断言。

### v2.13.0：不再回退到 legacy（LG-DEL-1，删除 legacy 的第一步）

**行为变化（owner 10-07，ADR-16）**：从这个版本起，任何请求都不会再落到 legacy 流程上。
- 新任务、已有代码的审查：和以前一样交给 paired-session。
- **已有 plan**：交给 paired-session，plan 原文作为工作项，paired-session 会重新起草并审查 plan（打印一行说明）。
- **`entry: legacy`**：拒绝，提示 `the legacy workflow was removed in v2.13.0; remove "entry: legacy" from .review-loop/config.md`。`entry` 写错、重复或读不出来时打一行警告，然后照常走 paired-session。
- **恢复旧的 legacy session**：拒绝，提示用 session 里的 plan 或工作项开一个新的 run。
- **非 macOS 主机**：所有入口（`/review-loop`、review-pr、code-quality-loop、`/review-loop:paired-session`）都拒绝。暂时只支持 macOS（ADR-15 修订）。
- **开跑前的检查失败**：报告后停止（后台执行不可用时 HOLD），不再退回 legacy。
- **review-pr / code-quality-loop 的 `--legacy`**：拒绝。review-pr 的 `simplify` 改为指向 `/review-loop:code-quality-loop`；code-quality-loop 的 `--reorganize` 改为指向 `/review-loop:reorganize`。
- `/review-loop:plan`、`/review-loop:execute` 不再被模型自动选中（Codex 端只在用户明确点名时使用）；它们和 `/review-loop:legacy` 在 v2.13.1 删除。
- Claude 和 Codex 两端路由一致；guide、README、迁移文档同步更新。
- **审查**：Codex 2 轮 APPROVE；fresh Opus 终审打回 4 处（plan/execute 仍可能被自动选中、README 和迁移文档有旧路由），修一轮后 Codex 审查 APPROVE。lint 契约随文字调整（删 16 条锁 legacy 路由的、改写 14 条、新增 12 条）；按 ADR-16 改写了 1 个测试（review-pr simplify 的提示）。

### v2.12.9：paired-session 读取 review_focus / review_style / quality_focus（L105）；轮次上限 HOLD 时可以 `resume --add-rounds N` 继续（L100）；legacy 对照表 18 行全部定案；README 小修

- **L105（owner 10-07：port）**：`.review-loop/config.md` 里的 `review_focus`、`review_style`、`quality_focus` 现在由入口映射成 `--review-focus`、`--review-style`、`--quality-focus`（用 `--flag=<value>` 写法），run 开始时冻结。focus 和 style 进 reviewer（PLAN/EXEC/POLISH）、shadow 和 gate 的 prompt，quality focus 和 style 进 POLISH-Q specialist 的 prompt；作者拿不到。三个都没设时 prompt 与之前逐字节相同。这段文字是 operator 写的，不会被 fresh 独立性检查当成审查历史（写 "strict like Codex" 不会 HOLD）。以前 paired-session 会悄悄忽略它们。
- **L100（owner 10-07：加"继续"命令）**：PLAN 或 EXEC 的轮次上限 HOLD 时，`resume --add-rounds N`（1–10）让同一个 run 再跑 N 轮。保存的上限不变，追加记在 `round_extensions` 里并写进交付报告；审查或 gate 停下的 HOLD 直接进作者轮，写入之后的 HOLD 保留原来的下一步。其他状态下拒绝。HOLD 时在最后一行 `HOLD: ...` 之前多打一行 `NEXT:` 列出可选做法，最后一行不变。
- **L107（owner 10-07：retire）**：`--skip-globs` / profile 的 `skip_globs` 仍然接受（旧 profile 和已保存的 run 照常加载），但不起作用；gate 总会跑。示例 profile 去掉了这个键。
- **legacy 对照表**：18 行按 ADR-15 定案（10 retire、3 covered、4 port；L133 Linux 放弃，暂只支持 macOS）。删除 legacy 的方案见 ADR-16，从 2.13.0 开始分三步发布。
- **README 小修（README-1）**：配置示例路径、`/review-loop` 现在的路由、Codex 有 6 个 skill、review-only 的 `auto_commit` 默认值、轮次硬上限和 `--add-rounds`、三个 focus/style 键、`entry` 键、默认入口的前提（只支持 macOS、两个 CLI、codex-cli ≥ 0.159.2、交互式会话、每个 run 一个 CODEX_HOME），legacy 章节前加了说明。整体重写留到 3.0 复查。
- **BACKLOG / DECISIONS**：1C 五项按残余关闭（ADR-14）；ADR-15、ADR-16；"Road to v3.0.0"。
- **审查**：L105 Codex 3 轮 + Opus 终审 APPROVE；L100 Codex 2 轮 + Opus 终审 APPROVE（两条 LOW 已在 L100b 修掉）；L107、L105b、L100b、README-1 由 Codex 审查、监工核对。

### v2.12.8：paired-session 两条路线都给完整的中文交付报告（L120）；常驻 reviewer 不再把已列出的 open finding 换个编号再报；plan 里斜杠连写的模型名不再误 HOLD（FIELD-34）

- **L120（legacy 对照表，owner 10-05 答 keep）**：ACCEPTED 时 `delivery-report.md` 末尾多一节，内容来自 ledger 和用量记录：按严重度列出全部 finding 及最终状态（未关闭的写 id）、PLAN/EXEC 轮数、最后一轮各审查角色的判定（EXEC reviewer、shadow、gate、specialist、security reviewer）、按 Claude/Codex 分开的调用次数和 token 合计。`--lifecycle-mode off`（CLI 默认）的 accept 以前不写交付报告，现在也写一份。accept 的输出在最后一行状态之前多打一行 `REPORT: <路径>`。review-report.md 的输出不变。
- **fix（FIELD-34，poker-news-bot 现场）**：plan.md 里用斜杠连写的模型名（"Claude/Codex pp"、"Opus/Codex"、"Claude/Codex/Opus"）不再被当成以工具命名的路径而 HOLD gate；"Codex/GPT approved"、"Claude/Codex/GPT approved the plan" 这类评审归因和 `a/codex/b`、`.codex/agents` 这类路径照样拦。Opus 终审 APPROVE。
- **HYGIENE-2**：polish 和常驻 reviewer 的 prompt 加了一句：已列出的 open finding 不要换个编号重复报告。
- **DOCS-1007**：文档写明 launcher 日志在哪、什么时候该读；1C 安全控制说明更新到 D-EFF 之后的状态；README/guide 补上 code-quality-loop 的非阻塞修复轮。
- **BACKLOG**：按 10-06 的分诊关闭 19 项（含 v2.12.1–v2.12.7 已发布的现场修复）；剩下的 5 项 1C 安全加固按 owner 10-07 的决定作为可接受残余关闭（ADR-14）。P0、P1 清空。
- **审查**：L120 Codex 2 轮（第 1 轮要求测试用字面量预期值）后 APPROVE，fresh Opus 终审 APPROVE（3000 个随机 state 上 review-report 输出逐字节不变，token 合计与 usage.json 一致）。HYGIENE-2 和 DOCS-1007 由 Codex 审查、监工核对。

### v2.12.7：code-quality-loop 入口加一轮修非阻塞 finding（ADVFIX）；gate 提的问题修完后 DONE 前必须再过一次 gate（FIELD-32）；plan 里讨论模型不再误 HOLD（FIELD-33）

- **ADVFIX（owner 决定 2026-10-06："加一轮修非阻塞"）**：新的 run 选项 `--advisory-fix-round`（默认关闭）。POLISH-Q 第一次干净结束后，如果还有非阻塞 finding（MINOR、LOW、gate 的 MEDIUM/LOW；不含 security），作者得到一轮修复机会：合理的修掉，不修的逐条写理由；然后 EXEC reviewer、shadow、gate、FINISH、specialists 整条链重审，再跑写入步骤。每个 run 只跑一次，单独计轮，不占 `--max-exec-rounds`；调用次数不够时跳过并写明原因；之后仍 open 的 finding 保持建议性，不会因此 HOLD。交付报告多一行说明这一轮的结果。
  - `/review-loop:code-quality-loop` 入口默认开启它，调用上限从 35 提到 45，让修复轮和写入步骤都放得下（profile 设了 `max_invocations` 时以 profile 为准）。起因：v2.12.6 的真实 CQL run 里 14 条 finding 都是非阻塞的，结果一行代码都没改。
- **fix（FIELD-32，poker-tools 现场）**：lifecycle 关闭的路径上，gate 提的 MEDIUM 及以上问题被修掉后，原来可能不再过 gate 就直接 DONE（polish 修完直接 DONE；最后一轮 reviewer 和 shadow 通过就 DONE）。现在 DONE 之前，只要上次 gate 之后树变了且当时还有 ≥MEDIUM 的 gate finding 没关，就在最终树上再跑一次 gate；它再拦就照常回给作者，最后一轮则 HOLD；调用次数不够时 HOLD 并写明原因，调高上限后 resume 即可。同一批改动最多多跑一次 gate。`resume --polish` 的路径也覆盖到（终审发现并修复了这条路径会卡死的问题）。
- **fix（FIELD-33，poker-news-bot 现场）**：GG 流水线的 plan 讨论"哪个模型读哪一帧"，模型名（Claude、Codex、Opus，包括 `Opus-only`、`claude-opus-5-5` 这类写法）和以模型名命名的文件（`gg/readers/opus.py`）在 plan.md 里不再被当成审查历史；Claude Code 自己的 sandbox 临时目录 `/tmp/claude-<uid>/` 也会被遮掉，它下面以工具命名的路径仍然会被拦。评审归因（"the Codex reviewer approved"、"Claude/Sonnet signed off"）、评审叙述和 finding 编号照样拦。
- **CQL-R3**：code-quality-loop 的两行说明改由 Step 0 在任何工具调用之前打印（headless 也打），paired-session 在缺失时补打；所有交接的工作项首行必须是有意义的标题，不再出现 "Work item" 这样的提交标题。
- **审查**：ADVFIX 过了 Opus 终审（APPROVE）；FIELD-32 和 FIELD-33 的 Opus 终审各打回一次（FIELD-32：`resume --polish` 会卡死；FIELD-33：带连字符的模型 ID 和模型名文件路径仍误 HOLD，sandbox 根目录下的路径漏扫），各修一轮后 Codex 审查通过。CQL-R3、CQL-WIRE、CQL-WIRE2 由监工核对。FIELD-33 按监工决定替换了一个 v2.12.6 的测试（plan 里的 "found by Codex" 现在应当通过）；CQL-WIRE2 按监工决定把两条契约里的调用上限从 35 改为 45。

### v2.12.6：code-quality-loop 退役到 review-only 入口；fresh shadow 的三个现场误 HOLD（FIELD-29/30/31）修复；写入步骤按真实 run 的结果改进（D09-F）

- **code-quality-loop 退役到 review-only 入口（CQL-RETIRE，owner 决定 D09 选项 A）**：
  - `/review-loop:code-quality-loop` 现在跟随 `entry`：默认把未提交的改动交给 paired-session 跑一次 review-only（审查、修复、simplifier、测试整合、DOCS、SECURITY；写入步骤默认开启；profile 没设调用上限时提到 35）。`accept` 只做一次本地提交，从不 push；`.review-loop/config.md` 里写了 `auto_commit: false` 则不提交。
  - 参数：`[max-rounds]`（至少 2，映射为 `--max-exec-rounds`，优先于 `soft_limit_exec`）；`--skip-reorganize` 不起作用；`--reorganize` 被拒绝，并提示改用 `/review-loop:reorganize` 或 `--legacy`；`judgment_model`、`cheap_model` 不生效，只打印警告；`quality_focus`、`review_style` 写进工作项的 "Review priorities"。
  - 不再执行：reorganize、静态分析产物、自动加载设计文档、全项目文档清查（启动时打印一行说明）。
  - `--legacy` 或 `entry: legacy` 保留旧循环并打印废弃提示，直到 legacy 删除。默认入口在 Stage A 失败时回退到旧循环。Codex 不新增 skill：让 review-loop 审查已有改动就是同一条路。
  - 废弃提示句更新：默认入口现在覆盖新工作、审查已有改动、review-pr 和 code-quality-loop；legacy 的删除只等 legacy map 里剩下的 owner 条目。三个入口的 Stage A 回退和拒绝消息前缀现在一致。
- **fix（FIELD-29）**：仓库或工具路径里带厂商名（如 `~/claude-tools/`），而配置的测试命令写的是这个绝对路径时，fresh shadow 不再误判 HOLD。配置的命令文本按词边界屏蔽，不会改坏 patch 头（`pytest` 不会误伤 `tests/pytest_helpers.py`）。
- **fix（FIELD-30，poker-tools 现场）**：用户自己写的工作项里出现工具名（如 "found by Codex"）不再算审查历史。仍然拦的内容（评审叙述、裁决词、finding 编号、"Codex approved" 之类）改在建 run 时就检查，被拦时还没花任何 token。
- **fix（FIELD-31，poker-tools 现场）**：作者把 finding 编号（如 F010）写进代码、测试标题或注释时，不再直接 HOLD，而是变成一条交给作者修改的 MAJOR finding，列出所有位置，作者一轮就能改完；最后一轮时仍然 HOLD。作者 prompt 也明确禁止往代码里写 finding 编号、评审引用和工具名。
- **D09-F（ws25/ws26 真实 run 的发现，owner 决定 2026-10-06）**：
  - test-writer 不得删除测试用例：整理前后数一次用例数，变少就回滚（`rolled-back:tests`）。
  - 写入步骤的回放轮和修复轮单独计数，不占 `--max-exec-rounds`，所以 EXEC 用满上限的 run 也能跑写入步骤；调用次数上限仍然生效。
  - 回放重审失败时，如果两个写入步骤改的文件不重叠，只回滚出问题的那个；保留的改动再完整重审一遍才进 DOCS。
  - 按文件回滚时保留原文件权限；回放期间如果普通轮次还有剩余，仍可使用。
- **本仓库切到 paired-session 入口**（owner 2026-10-06）：`.review-loop/config.md` 改为 `entry: paired-session`；CLAUDE.md 相应更新。
- **其他**：插件描述里的 skill 数量更正为 9。
- **审查**：FIELD-30、FIELD-31、D09-F、CQL-R1 都过了 Opus 终审（APPROVE）；FIELD-29 终审抓到一个 MEDIUM（子串替换改坏 patch 头），已修复；FIELD-31b、D09-F2、CQL-R2 由监工逐行核对。D09-F2 按授权修改了两条尚未发布的临时测试断言。

### v2.12.5：review-only 运行在 POLISH-Q 里会跑 simplifier 和测试整合两个写入步骤，写出的改动先过本地测试和完整重审才保留（D09 能力 1，code-quality-loop 的核心能力移植完成）；run 目录在 git 仓库里时警告（FIELD-28）；override 记录保留历史

- **D09 能力 1：simplifier 和测试整合（code-quality-loop 退役的前提 ②）**：
  - 新的 POLISH-Q 写入步骤：先 simplifier，再测试整合（只整理改动过的测试，不补新测试）。`--quality-writers both|simplify|tests|off`，**review-only 默认 `both`，主流程默认 `off`**（owner 决定）；主流程的交付报告会提示可以开启（约多 10 次调用）。
  - 什么时候跳过：没有显式配置测试命令（`npm test` 默认值不算）、代码改动少于 20 行（simplifier）、没有改测试文件（测试整合）、调用次数余量不够，或者在 `base_oid` 上先跑一次测试结果不是绿的（`skipped:no-green-baseline`）。跳过不会 HOLD。
  - 写入之后：先在本地跑一次测试（只看退出码，跑完后树不能变）；通过就保留，并让 EXEC reviewer、shadow、gate、FINISH 和 specialists 在新树上完整重审一遍，然后才进 DOCS。
  - 任何一步不过都回滚并验证：本地测试失败（`rolled-back:tests`）、碰到 DOCS 或 `.review-loop/` 配置（`rolled-back:boundary`）、回答 HOLD 却改了树（`rolled-back:hold`）、重审第一次没通过（`rolled-back:review`，不开修复轮，回放期间的 finding 一并还原）、尝试失败（`exhausted`）。回滚会保留用户原有的 staged 条目和 untracked 文件。
  - 测试命令跑完后会杀掉它留下的子进程，再拍快照。
  - 实测：v2.12.4 的 review-only 真实 run 里，跳过规则已经按预期记为 `skipped:budget`。
- **fix（FIELD-28，poker-news-bot 现场）**：run 目录在 git 工作树里时，run、resume、permission-probe 在 stderr 打一行 WARNING。很多项目会拒绝仓库内的 scratch 目录，然后退回到 `/tmp`，而 Codex 只读沙箱不允许写 `/tmp`。现场的 AAB 加 Codex gate 就是因此 probe 失败的。请把 run root 放在任何仓库之外。
- **STRICT-NITS**：替换已接受的 override 记录时（未验证的 codex-cli、未验证的 Claude author、probe-skip），旧记录追加到 `<key>_history`，不再被覆盖。
- **审查**：D09 的 C1-a、C1-b1、C1-b2、C1-b3 都由 Opus 终审 APPROVE（C1-a 打回过一次，已修）；FIELD-28 和 C1-c 由监工逐行核对；STRICT-NITS 终审抓到一个回归（3 个原本通过的测试），已撤回相关改动，测试没改。
- **已知问题**：仓库或工具路径里带 vendor 名（如 `~/claude-tools/`），而测试命令写的是这个绝对路径时，fresh shadow 会误判 HOLD（FIELD-29，修复中）。

### v2.12.4：review-only 的 accept 直接给出下一步命令、列出未提交文件，默认自动提交（遇到 `* text=auto` 等仓库会降级成不提交）（FIELD-25）；Codex 用默认 `~/.codex` 时警告，模型别名在启动时就拒绝（HYGIENE-1）；报告把相似的发现归组列出（REPORT-DEDUPE）；M7 扫描器 v2；D09 能力 1 的配置部分

- **review-only 实地反馈（FIELD-25，poker-tools 现场）**：
  - `accept --intent-only` 的输出，以及不带 `--expect` 的 accept 被拒时，都会直接给出带好 digest 的下一条完整命令。两步流程和 digest 绑定不变。
  - **owner 决定：review-only（worktree lifecycle）默认 `auto_commit: true`。** 显式的 `--auto-commit false` 或 operator profile 里的 false 优先，普通 run 仍默认 false。accept 产生提交时打印 `COMMIT: <sha> …; not pushed`，并列出一并提交的 untracked 文件。
    - 仓库的提交前检查拒绝提交时（`* text=auto`、`core.autocrlf`、LFS、submodule 等），默认得来的 true 会降级成不提交的交付，打印 `UNCOMMITTED:` 和 "auto_commit skipped: <原因>"；显式设为 true 的照旧拒绝。
    - 没有提交时，accept 打印 `UNCOMMITTED:` 列出改动和 untracked 文件，报告里也写一行。
  - review-only 启动时列出 scope 里零散的 untracked 文件，并说明怎么排除；只提示，不拒绝（owner 决定）。
  - ledger 去重：以某条仍 open 的 finding 的 id 开头的重报，沿用原 id。gate 的 finding 不合并。
  - 已知残余：accept 提交到一半中断后重放，COMMIT 行可能少列几个一并提交的文件名，提交内容本身是对的。
- **HYGIENE-1**：
  - 派发了 Codex 角色而 `CODEX_HOME` 未设置时，启动时打印一行 WARNING：并发的 Codex run 在默认 home 上会互相写 trust 条目，建议每个 run 用独立的绝对路径 `CODEX_HOME`。只警告，不拒绝。
  - `opus`、`sonnet`、`haiku` 等 Claude 模型别名在创建 run 前就被拒绝，不再白跑一个回合后才 HOLD。
  - 文档：Codex 默认模型统一为 gpt-6.1-sol；launcher 日志写到 run root 的 `logs/`。
  - `project_root_markers` 是 Codex 的常规配置键，不当作 capability（记为残余）。
- **REPORT-DEDUPE**：`review-report.md` 把同一文件、同一严重度里摘要相似的发现归成一组，列出所有 id 和角色，组内每条摘要逐行保留，标注 "may still be separate issues"。只改渲染，ledger 不变。现场那份 9 条 Suggestions 的报告变成 3 组。
- **D09 能力 1（code-quality-loop 的 simplifier 和测试整合），这一版只有配置部分**：
  - 新增 `--quality-writers`（`both`/`simplify`/`tests`/`off`），review-only 默认 `both`，主流程默认 `off`，profile 可以设置；run 开始时冻结。
  - 跳过规则和余量检查都已实现，但写入步骤还没有接上，所以这一版里 writer 只记为跳过或未到达，不会改任何文件。主流程的交付报告会提示可以用 `--quality-writers both` 开启（约多 10 次调用）。
- **M7 扫描器 v2（D04，内部工具）**：`scripts/m7_shell.py`、`scripts/m7_scan.py`、`--census`、语料 fixture。4 个真实 arm 0 违规（v1 有 22 条误报），正常 transcript 的排除率约 3% / 6% / 3%。
- **文档**：DECISIONS Addendum (c) 补一句：ABA/BAB 是推荐默认，不是硬性要求，各角色厂商可以自由配置。
- **审查**：都走 ABA，终审在临时 clone 里跑。v2.12.3 rc1 的 CI 抓到两处回归（FIELD-25 的去重合并了两个 reviewer 的同一条 advisory；D04 的一个测试依赖非 `/tmp` 的临时目录），都已修好，原测试没有改动。FIELD-25、HYGIENE-1、D09 C1-a 的终审各打回一次，都已修复；REPORT-DEDUPE 终审 APPROVE。

### v2.12.3：`/review-loop:review-pr` 默认改走 paired-session 的报告模式（review-pr 移植完成，收尾检查已通过）；review-only 运行不再把用户自己改动里的 vendor 字样当成审查记录（FIELD-26/27）；AAB 等组合在 strict 模式下也检查 codex-cli（ROLE-NITS）

- **review-pr 移植完成（D-LG2，legacy 删除前提 ①）**：
  - `.review-loop/config.md` 里没有 `entry`，或 `entry: paired-session` 时，`/review-loop:review-pr [PR 号 | PR URL | ref] [aspects]` 走 paired-session 的报告模式（`run --review-only --review-report`）。新增的 Codex review-pr skill 按同样规则路由。
    - PR 先由 `scripts/materialize_pr.py` 钉住 head 和 base，在临时 clone 里检出；钉住的值在 run 创建时冻结进 state（`--review-pr-pins`），对不上就拒绝。
    - 全程没有 writer，什么都不提交、不发布。报告写到 `review-report.md`。要发到 PR 上，需要用户明确要求，发布前会扫描 secret 并要求确认全文。
    - `simplify` 在这条路线上被拒绝，提示改用 `/review-loop:review-pr --legacy simplify`。
    - 想继续用 legacy：在 config 里写 `entry: legacy`，或加 `--legacy` 参数，或对 Codex 说 "use the legacy review-pr workflow"。
  - PR 记录的 base（`baseRefOid`）常常比 base 分支的当前 tip 旧：已合并的 PR 一定如此，base 前进过的 open PR 也会。现在只要它仍在分支上就接受，并用它作为 review base；分支被改写时才拒绝。head 被 force-push 时仍按原规则拒绝（LG2-d basepin）。
  - 收尾检查：用默认入口真实审 NYTC69/review-loop#6，REPORTED complete，7/25 次调用，没有发布任何内容。前两次尝试分别暴露了 base 的问题和 FIELD-26，均已修复。
  - legacy 弃用提示改为：review-pr 已移植，code-quality-loop 仍走 legacy。各文档里 2026-04-19 的 README 快照块都标注了 "README.md is current"。
  - 内部报告模式的其余部分（LG2-a/b）在 v2.12.1、v2.12.2 已发布：no-test 运行、发布前的 secret 扫描与全文确认、b1 gate 的 3 个 MINOR 等。
- **fix（FIELD-26/27，review-pr 收尾检查现场）**：fresh shadow/gate 的独立性检查会把 vendor 名、审查用语当成泄漏的审查记录。在 review-only 运行里，创建时就已存在的改动是用户自己的代码：
  - 它的文件内容（FIELD-26）和文件路径（FIELD-27，例如 `bin/codex-run`、`docs/gate-review-notes.md`）现在都按用户内容放行，新文件也一样。
  - 之后 fix 轮加进来的文字和路径照常扫描；prompt 和模板永远不豁免；普通运行不变。
  - 形似 ledger id 或审查结论的路径（`docs/F001.md`、`APPROVE.txt`）照旧在创建时拒绝（FIELD-11）。
  - 报告现在列出全部 open finding：HIGH/MEDIUM 归入 Important，LOW 归入 Suggestions；原来 LOW 会被漏掉。"Base tip" 改名为 "Base (pinned)"。
- **fix（ROLE-NITS）**：strict 模式下，只要有任一角色用 Codex（例如 AAB 的 gate），普通运行就做 codex-cli 版本检查；以前只有 author 是 Codex 时才检查。报告模式保持不检查。三个角色的厂商本来就可以自由组合，ABA/BAB 是推荐默认，不是硬性要求。
- **审查**：都走 ABA，Opus 写、Codex 逐轮审、fresh Opus 终审；从这一版起终审在临时 clone 里跑。LG2-c、basepin、FIELD-26、FIELD-27 终审 APPROVE；ROLE-NITS 终审抓到一个回归（报告模式的两个测试），已修复。
- **没有进这一版**：B 道的 FIELD-25（accept 给出下一步命令等）、M7 扫描器 v2（D04）和 D09 能力 1，CI 或终审还有待修的问题，修好后在 v2.12.4 发布。

### v2.12.2：Claude 周额度或会话额度用完时，run 进入限额暂停并显示重置时间，不扣调用次数（RL-WEEKLY）；efficient 模式下，回合进行中插件正常升级不再作废这个回合（FIELD-24）；review-pr 移植的后续内部批次

- **fix（RL-WEEKLY，poker-news-bot WI-109 现场）**：Claude author 回合撞上周额度，run 以笼统的 "CLI exit 1" HOLD，扣掉了一次调用，也没有重置时间。原因是 `classify_rate_limit_failure` 不认识 stream-json 里的限额形态。现在以下任一信号都确认为额度限制：
  - `rate_limit_event` 的 `status` 为 `rejected`，`resetsAt` 转成 "resets at <本地时间> (<窗口> window)"；
  - CLI 合成的 assistant 错误消息（`is_api_error_message`，`error` 属于 rate_limit 一类）；
  - `api_error_status` 为 429 的错误 result；
  - "You've hit your <usage|weekly|session|5-hour|opus|…> limit"，文中的 "resets <时间>" 作为提示。
  - 只看最后一个 `rate_limit_event`：在 extra usage（overage）上运行时，`rejected` 不算额度用完，后续出现 `allowed` 或 `allowed_warning` 也会取消之前的 `rejected`。
  - 普通 CLI 错误照旧计费，退出码 0 永远不算额度限制。测试夹具是 WI-109 那个回合真实的最后三行 stdout。
- **fix（FIELD-24，poker-news-bot WI-109 现场）**：v2.12.1 发版时 lane 重启改写了 `installed_plugins.json`，FIELD-21 的 efficient 规则因此作废了一个跑了 78 分钟的 EXEC author 回合并重派。现在：
  - efficient 模式下，回合中出现 FIELD-21 认定的正常插件升级（只改 version、installPath、gitCommitSha、lastUpdated，且新路径是真实存在的规范 cache 目录）时，记录为 `global_config_changes.plugin_update`，回合保留、不重派。正在运行的 CLI 启动时已加载插件，旧版本 cache 目录也还在，所以回合的工作不受影响。
  - receipt 里写明 `next_turn_registry`，下一个回合用新的插件注册表。
  - strict 模式不变（HOLD，带 `PLUGIN_UPDATE_HINT`）。其他注册表改动，或同一回合还触发了别的检查，照旧是硬错。
- **review-pr 移植（D-LG2），内部实现，尚未接入任何 skill**：
  - LG2-a3：report run 在 POLISH-Q 之后进入 report 版 SECURITY，以新的终态 REPORTED 结束（退出码 0）。
    - 敏感路径和 secret 预检只产出 finding，不拦截。只有本次改动带进、且仍在候选树中的才算 CRITICAL；仓库原有的或被本次改动删除的降为 MINOR。
    - 每次 HOLD 都把报告标为不完整，并写明原因和未完成的阶段。
    - 调用预算是角色数的 2 倍，在候选树上冻结。
  - LG2-b1：在 REPORTED 和每次 HOLD 时，从 state 和 ledger 渲染 `review-report.md`，不经过模型。新增两个只出报告的 specialist：comment-analyzer 和 type-design-analyzer。新增 `--aspects`（仅 report 模式，默认 all），创建时冻结。
  - LG2-d：`scripts/materialize_pr.py` 解析并钉住审查输入（PR 编号或 URL、本地或远程 ref），在临时 clone 中检出钉住的 PR head。
    - 所有 git 调用都限定协议（`GIT_ALLOW_PROTOCOL=https:ssh:file`）。
    - 用 URL 寻址的调用（`ls-remote`、`clone`）在空的临时目录里运行，仓库本地配置无法借此执行命令。
    - PR 里的符号链接按普通文件检出。
  - 这些开关仍未写进文档，请勿使用。
- **审查**：都走 ABA 审查链，Opus 写、Codex 逐轮审、fresh Opus 终审。按 owner 10-06 的新原则，审查只拦现实中会发生的误用和正常使用下的误报；刻意绕过、刻意构造的本地状态和最坏情况记为残余。
  - RL-WEEKLY：Codex 1 轮 APPROVE；Opus 终审打回 1 条（overage 误判），修完后修复审查轮 APPROVE。
  - FIELD-24：Codex 1 轮 APPROVE，Opus 终审 APPROVE。
  - LG2-a3：Codex 2 轮；Opus 终审打回 2 MAJOR 和 1 MINOR，已修；修复审查轮又打回 1 条，按 owner 选 (a) 再修一轮，剩下的"含 secret 的路径换成空目录或符号链接"按新原则记为残余。
  - LG2-b1：Codex 3 轮，Opus 终审 APPROVE；3 条 MINOR 并入 LG2-b2。
  - LG2-d：Codex 2 轮；Opus 终审打回 1 HIGH，修完后修复审查轮 APPROVE。

### v2.12.1：用独立 CODEX_HOME 的 run 不再因默认 ~/.codex/config.toml 里别人的 trust 条目而 HOLD（owner P0）；fresh shadow/gate 不再把仓库原有文字当成泄漏的审查记录（FIELD-23）；EXEC 等待 reviewer 时可以 note；smoke runner 被杀后不留残局；owner 决策单落档；review-pr 移植的设计与前两批内部实现

- **fix（owner P0，poker-news-bot 现场）**：run 用独立 `CODEX_HOME` 时，也会对默认 `~/.codex/config.toml` 做快照，用来发现无视 `CODEX_HOME` 的 Codex 子进程。原先这个文件有任何变化，都会作废已完成的回合并 HOLD。而另一个项目在默认 home 上跑 Codex（或有人还原备份）时，Codex 会自动追加 `[projects."<dir>"] trust_level = "trusted"`，于是 WI-108 丢了 19 分钟和 13 分钟的 author 回合。现在：
  - 默认配置的变化如果只是增删整张外来 trust 表，即路径不是本 run 自己的 workspace、clone 或 worktree 主根，就记为 `foreign-default-home-trust-entry {added, removed}`，不作废回合。Codex 回合和 permission probe（包括 probe 正常结束的路径）都适用。
  - 其他变化照旧 HOLD。下列情况也照旧 HOLD：
    - 本 run 自己路径的 trust 条目（比较前先做 realpath、去掉尾部斜杠，macOS 上不区分大小写）；
    - 无法按 UTF-8 解码的内容；
    - 超过 1 MiB 或结构有歧义的文件。
  - 扫描只过一遍：已有 3000 张表时也在 1 秒内完成。
  - 不变的部分：`$CODEX_HOME/config.toml` 本身的检查、在默认 home 上跑的 run、uncertain 回合，行为都不变。
  - 建议：每个 run（包括验收 run 和监工 run）都使用独立的绝对路径 `CODEX_HOME`。实测 codex-cli 0.160.0 在 git 目录里以 workspace-write 运行时一定会写 trust 条目，`-c` 和 `--ignore-user-config` 都挡不住。
- **fix（FIELD-23，poker-tools 现场）**：仓库里本来就有的注释（例如 "gate finding"）被作者改动后，出现在 delta patch 的 -/+ 行里，fresh shadow 的独立性检查把它当成泄漏的审查记录，run 因此 HOLD；改写注释也没用，因为旧文字留在 "-" 行里。owner 选了简单规则：
  - 有 `base_commit` 时，patch 只扫描 "+" 行；"-" 行和上下文行都不扫。
  - "+" 行里的命中，如果整段命中文字按整词在 base 中同一文件（或重命名前的文件）里出现过，就豁免；新文件和二进制文件不豁免。
  - delta.stat 和 status.txt：命中落在 base 已有路径里就豁免；stat 改为完整路径，并且不合并重命名。
  - plan.md 和 workitem.md：只豁免用反引号或代码块引用的 base 原文。
  - prompt 和 gate 模板永远不豁免。fresh shadow、gate、PLAN 批准和 review-only 创建共用同一个 helper。
  - 威胁模型：只防无意中带入审查记录，不防作者刻意绕过。已知残余：base 中已有的标记词在同一文件里任何位置都豁免；不用 `git mv` 的移动按新文件处理（偏严）。
- **note**：EXEC 在等 reviewer（或它的 shadow）而 HOLD 时，现在接受 `note`，只交给下一个 EXEC author 回合，不会进任何审查角色。PLAN 阶段等 reviewer 时仍然拒绝，并提示替代做法。
- **smoke runner（SMOKE-RUNNER-KILL / SMOKE-TIMEOUT）**：
  - runner 被杀后会停掉 case 进程组并恢复临时配置，不留残局。
  - 以 nohup 方式或在后台作业中启动时，继承下来的 SIGHUP 忽略状态会被保留。
  - case 超时只在机器有负载时放宽，最多 6 倍；空闲时不变。SMOKE-TIMEOUT 的根因没有查清，详见 smoke README 和 ADR-4 的修订。
  - 已知残余：marker 不校验 temp_config 的 sha，孤儿进程组还活着时也不拒绝运行。
- **review-pr 移植（D-LG2），内部实现，尚未接入任何 skill**：
  - 设计文档 `paired_session/docs/review-pr-port.md` 已经 owner 答复并通过终审。
  - 前两批是 coordinator 里的 report mode，入口是 `run --review-only --review-report`：
    - 创建、resume 和反馈时的拒绝规则；
    - 不论 EXEC 和 gate 给出什么结论，都依次走到 gate 和 POLISH-Q，全程没有任何 writer 回合；
    - 每次派发前都核对冻结的树；
    - report run 上的 permission-probe 不跑 author probe（标为 NOT-APPLICABLE）。
  - 目前 report run 在 POLISH-Q 之后停在临时 HOLD，SECURITY、REPORTED 和报告文件由后续批次补齐。这个开关还没有写进文档，请勿使用。
- **决策记录**：ADR-13 D-OWNER-1005（owner 对 2026-10-05 决策单的 59 项答复；D11 各行为暂定）及其补充条款：终审后的修复审查、D12（review-only 的 max_exec_rounds 保持 4）、ABA/BAB 审查链。
- **测试**：`tests/evidence_ledger_test.py` 的一条断言不再依赖 git 自己的 hook 报错原文（新版 git 措辞不同）。
- **CI（D08）**：GitHub Actions 新增 tests/ 的 pytest job，Linux 和 macOS 都跑。
- **审查**：采用 ABA/BAB 审查链。
  - FIELD-23：Codex 2 轮，加 Opus 终审和终审后的修复审查轮。
  - LG2-a2：Codex 1 轮，加 Opus 终审和修复审查轮。
  - LG2-a1：BAB，Codex 写、Opus 2 轮、Codex 终审，加修复审查轮。
  - smokefix 的修复审查轮没过，按 owner 裁定由监工复核后收下。
  - P0：Codex 2 轮，加 Opus 终审（1 HIGH、1 MEDIUM、2 LOW）和终审后的修复审查轮（APPROVE）。

### v2.12.0：legacy 工作流正式弃用（owner 裁定 D-READY）；同一台机器上的并发 run 不再因对方的 Codex trust 条目而 HOLD（FIELD-22）；M7 评分与冻结工具

- **弃用（D-READY，owner 2026-10-05）**：
  - owner 按现场证据裁定 ADR-6 的替换门槛已经满足，legacy 工作流从 v2.12.0 起标为 deprecated。现场证据有两条：poker-news-bot 和 poker-tools 连续多天在 paired-session 上做真实工作并交付；owner 记得的那次额度用完后 reset 续跑，事后查实是 Codex 额度、发生在试验版协调程序上；它暴露的两个问题（限额暂停没有类型、失败重试占用调用上限）v2.11.0 已修。新流程从中断恢复并跑完的证据是 poker-news-bot 的 WI-86。owner 看过证据后维持裁定。
  - 显式选用 legacy 时会打印一行弃用提示。显式选用指：`entry: legacy`、`/review-loop:legacy`、Codex 的 legacy 请求，或直接调用 `/review-loop:plan` / `/review-loop:execute`。路由和行为都没有改。
  - 删除 legacy 代码要等三项都完成：review-pr 迁到 paired-session（D-LG2）；code-quality-loop 并入 `run --review-only`（Q6）；legacy 对照表中 18 个 owner 行由 owner 定夺。在此之前，review-pr 和 code-quality-loop 仍走 legacy。
  - M7 种子缺陷对比不再是退役门槛，改为可选的成本/质量研究。不计分的试点显示，paired 的首轮 review 成本约为 legacy 的 6%，墙钟约为 1/12。
  - 相关文档：DECISIONS.md 中 ADR-6 新增修订，迁移文档新增 "Deprecation status (v2.12.0)"，`paired_session/docs/legacy-deprecation-readiness.md`；README 和 guide 同步更新。
- **fix（FIELD-22，supervisor 并行真实 run 发现）**：两个 run 共用默认的 `~/.codex` 时，一个 run 的 Codex 回合会给自己的 workspace 写 trust 条目，原来会让另一个 run 的 Codex 回合误判为全局配置被改而 HOLD。现在，如果某个 workspace 属于另一个正在运行的 paired-session run，它的 trust-only 追加记为预期改动 `trusted-concurrent-run-workspace`，并附上那个 run 的 id。"正在运行"需要同时满足：有本用户私有的 workspace lease、该 run 的 state 写的是同一个 workspace、coordinator lock 的 pid 与 lease 一致且进程还活着。uncertain 回合的 `resume --acknowledge-codex-trust` 也接受这类条目。其他任何改动仍然是硬 finding。仍然推荐每条 lane 用独立的 CODEX_HOME。
- **M7 工具（不影响产品行为）**：采纳了 Dot 的评分修复 21/21b，lane B 又补了几项加固：对案例仓库做 git 隔离；DUPLICATE 不能链式引用；冻结时记录原始字节摘要，skip-worktree 和 eol 转换都藏不住改动。冻结时会保留被跟踪但匹配 .gitignore 的文件；拒绝放在 `.compass/results` 下的语料。D-b1 扫描器停在评审上限，没有包含在本版里。
- **文档**：Q6 code-quality-loop 备忘、legacy 退役就绪度报告（附 overseer 成本测量）、大任务定义提案。
- **审查**：Codex gpt-6.1-sol。field22 3 轮，m7-s1 3 轮，m7-s1b 2 轮，deprecate 2 轮。

### v2.11.1：插件正常更新不再让回合 HOLD（FIELD-21）；`--timeout` 设上限；author 在被忽略路径写的可执行配置会在报告里列出；legacy → paired-session 对照表

- **fix（FIELD-21，poker-news-bot 现场报告）**：回合进行时，如果另一个 Claude Code 会话把 review-loop 插件更新到新版本（`~/.claude/plugins/installed_plugins.json` 里同一插件条目的 version、installPath、gitCommitSha、lastUpdated 一起变），原来会把这次改动算到 author 头上并 HOLD。现在只要能确认是正常更新，efficient 模式下就作废这个回合，并在新的 baseline 上自动重跑一次；strict 模式下 HOLD，并提示可以 resume。识别条件很严：新 installPath 必须正好是插件缓存里新版本的目录，从缓存根目录往下每一级都必须是真实目录、不能是链接，其他字段不能有任何变化。只要有一项不符，仍按原来的硬 finding 处理。被作废的回合照样计入调用次数，和已有的作废重派路径一致。
- **改进（timeoutcap）**：`--timeout` 限定在 1 到 86400 秒之间，默认仍是 2700。超出范围时，在创建任何 lease、run 目录或 detach 子进程之前就直接拒绝。
- **改进（f3，B 类，只报告）**：author、FINISH、DOCS 或 POLISH-Q 修复回合在被 git 忽略的路径里新建或修改了可执行配置文件（`.vscode/tasks.json`、`.vscode/launch.json`、`.claude/settings*.json`、`.claude/commands/**`、`.mcp.json`、`.envrc` 等）时，会写进 receipt 和 state、打印 WARNING，并在 `status --brief` 和交付报告里列出来。两种模式都不 HOLD。清单只看元数据，扫描有上限。
- **fix（startup40）**：`tests/protocol_loading_graph_test.py` 的 Claude one-file-delivery 启动削减比例，从 v2.9.7 起一直低于 40% 门槛（39.84，后来降到 39.68），现在是 40.45%。修法是把 `loading.md` 里两段很少用到的规则原样移到按需读取的 `docs/protocol/loading-special-cases.md`，再把各入口 skill 里重复 `loading.md` 的措辞改成指针。规则一条没删，测试和门槛都没改。
- **文档**：`docs/paired-session-migration.md` 新增"Legacy → paired-session map (after v2.11.0)"，共 49 行：已覆盖 27 行，已排进计划 4 行，等 owner 决定 18 行。F6（一家厂商的回合期间另一家的全局配置被改，只记录、不 HOLD）在 1C 安全控制表里登记为接受的残余风险。
- **审查**：Codex gpt-6.1-sol。field21 2 轮，startup40 1 轮，timeoutcap 2 轮，wrapperdedupe 1 轮，legacy-map 3 轮，f3 2 轮。最后一轮都是 APPROVE。

### v2.11.0：paired-session 支持"只审已有代码"（`run --review-only`），默认入口的审查请求不再落回 legacy；可选的 `--detach`/`stop`；限流 HOLD 带类型

- **新功能（D-LG1：只审已有代码的入口）**：
  - `bin/paired-session run --review-only [--base REF]` 审查工作区里已有的改动，不经过 PLAN，第一步就是 EXEC review。已有改动算作 EXEC 第 1 轮，所以 `--max-exec-rounds N` 恰好是 N 次审查。base 默认为 `HEAD`，也就是审查未提交的改动；审查分支时传 `--base main` 或某个 merge-base。
  - 创建时直接拒绝的情况：base 不是 HEAD 的祖先、没有改动、index 有冲突或部分暂存、unborn HEAD、`--stop-after-plan`。第一次 review 之前树或范围变了，就 HOLD。
  - 各角色的提示词改用 review scope，不再出现"已批准的计划"；author 只修复审查提出的问题。
  - 交付：baseline 取 review base 的树，被审改动记为本次交付；完全暂存的改动属于被审范围；被审改动已经改过的 docs 文件算它自带的（pre-owned）；提交信息带 `Review base: <oid>`。完整 lifecycle（FINISH、POLISH-Q、DOCS、SECURITY、accept/auto_commit）照常可用。
  - **默认入口**：没有 `entry` 键时，"审查我的改动"这类请求（code-exists）也交给 paired-session 的 `run --review-only`，不再落回 legacy。只有与任务相关的改动才这样路由；工作区里还有无关改动时先问用户。已有计划、已有 session 仍走 legacy。legacy 的 `execute --review-only` 在退役前保持不变。
  - Q1–Q9 的选择（`run --review-only`、base 默认 HEAD、经 skill 走完整 lifecycle、base 不是祖先就拒绝、已有改动算第 1 轮等）由 supervisor 按设计文档的建议临时采用，等 owner 确认。每项都集中在一个常量里，改起来只动一处。
- **新功能（detach，FIELD-17 后续）**：`run|resume|reject|permission-probe --detach` 让命令脱离宿主会话运行（setsid 加两次 fork），日志写到按用户隔离的临时目录，调用方立刻拿到 pid 和日志路径。用 `stop` 结束：先作废当前回合并回收它的进程组，然后按中断处理（`resume --retry-uncertain` 或 `abort`）。默认行为不变。Claude 宿主规则写明，无交互会话里优先用 `--detach`。实测宿主怎么结束命令：Claude Code 的 `claude -p` 交卷时给后台命令的进程组发 SIGTERM，Codex 直接 SIGKILL 命令所在的会话；脱离后的进程都不受影响。
- **改进（ratelimit）**：任何角色、任何阶段被 provider 限流，都会停在一个带类型的 HOLD（`hold_kind: rate_limited`，附角色、阶段和 reset 提示）。被限流的调用不计入调用次数，也不占 DOCS、SECURITY 和重派预算；`resume` 后不重复、也不跳过回合。
- **fix（F7）**：`resume --retry-uncertain` / `permission-probe --retry-uncertain` 恢复期间如果全局配置变了，会在下一次派发的 baseline 处 HOLD，比较和恢复之间不再留有窗口。
- **测试（igncache）**：允许的测试命令在已存在的被忽略缓存目录（`__pycache__`、`.pytest_cache`）里写东西，不会让只读回合作废。新测试证明了这一点，产品代码没改。
- **审查**：每个单元都由 Codex gpt-6.1-sol 审查（D-REV-CODEX）：
  - LG1 共 6 个单元（a1、a2、b、c、d、e），各 1 到 3 轮，最后都是 APPROVE 或 APPROVE_WITH_FINDINGS（只剩 LOW）；
  - detach 3 轮，ratelimit 2 轮，f7 3 轮，igncache 2 轮。
- **已知限制**：
  - review-only：base 里非 UTF-8 的文件名、DOCS 的删除和重命名、writer 的暂存拒绝，只写进了文档或测试，没有完整覆盖。
  - detach 没有真实宿主上的端到端自动测试；记录目录不会自动清理；用 SIGKILL 结束脱离的命令会留下回合的进程组，请用 `stop`。
  - F6：一家厂商的回合期间另一家的全局配置变了，仍然只记录、不 HOLD。现有测试固定了这个设计；宿主 Claude Code 自己就会写 `~/.claude`。这是接受的残余风险，"只在有证据表明是本回合造成时才 HOLD"作为提议留给 owner。
  - `tests/protocol_loading_graph_test.py` 的 40% 启动削减测试（claude 一文件交付）在 v2.9.7 起就低于门槛（39.84，现在 39.68），之前没进 CI 所以没被发现。修复已排期，门槛和测试都不改。

### v2.10.1：耗时长的测试命令等跑完再判定（FIELD-20）；run 开始时提醒 .gitignore 覆盖不全（FIELD-19）；只读回合改动权限位可检测（READONLY-PERM）

- **fix（FIELD-20，poker-news-bot 现场报告）**：配置的测试命令超过约 10 秒时，Codex 会让命令转入后台。原来 permission-probe 的提示词规定每条命令只调用一次 `exec_command`，模型就不会回头轮询；回合结束时命令被杀，记录里只有开始、没有退出码，结果被报成 `allowed-command-failed`。用真实 codex-cli 0.160.0 已复现：一条 120 s 的命令在回合结束时被杀。
  - reviewer、gate、docs reviewer、specialist 和 probe 的提示词都加了轮询规则：用 `write_stdin` 发空输入、`yield_time_ms` 30000 轮询，拿到退出码之前不得结束回合，轮询不算额外命令。Claude 侧要求长命令的 Bash 调用把 timeout 设为 600000。真实 CLI 实测 120 s 和 150 s 的命令都等到了 exit 0。
  - 只有 item.started、没有 item.completed 的 Codex 命令，现在记为"已开始、回合结束时没有退出码"。probe 报 `allowed-command-not-completed (no exit status: still running or killed when the turn ended)`；EXEC 审批 HOLD 和 DOCS reviewer 的报错会注明"the configured test was not observed to completion"，不再报成测试失败。
  - evidence guard 只放行字面的、不带输入的轮询 cell。A/B 类要求不变：仍要观察到配置命令完整跑完一次且退出码为 0。
- **改进（FIELD-19，发版前真实 run 发现）**：
  - run 开始时（efficient 下是 `run`，strict 下是 `permission-probe`）就按 SECURITY 预检的同一套规则检查已提交的 `.gitignore`。有缺失类别时打印 WARNING 并写入 `lifecycle.ignore_coverage_at_start`，提醒先提交覆盖这些类别的 `.gitignore` 再开跑。只警告，不阻止。
  - SECURITY 因覆盖不全 HOLD 后，可行的恢复办法是：在工作树里改 `.gitignore`，既不提交也不暂存，然后 resume。这会重放 EXEC 审查，修改随交付一起提交。已提交的话 HEAD 会移动而 HOLD，把 HEAD 恢复到 run 的 parent 并保留修改即可；已暂存的话 accept 时会拒绝，需要先取消暂存。HOLD 原因和文档都写明了这些。
- **fix（READONLY-PERM，Codex 跨厂商复审 B2）**：只读回合把 tracked 或未被忽略的 untracked 普通文件的权限位改了（例如 0644 改成 0600），现在能检测到，处理方式和执行位改动相同：作废该回合、恢复、校验、重派一次。evidence 里会有 `mode: <path> 0644 -> 0600`。交付时的 mode 仍取自 manifest。
- **审查**：每项都由 Codex gpt-6.1-sol 审查（D-REV-CODEX：审查改由 Codex 做，Claude 只写代码和协调）。FIELD-19：R1 APPROVE_WITH_FINDINGS，R2 APPROVE。READONLY-PERM：R1 REQUEST_CHANGES（2 个 MEDIUM），R2、R3 APPROVE。FIELD-20：R1 APPROVE_WITH_FINDINGS，R2 APPROVE。
- **已知限制**：
  - 轮询规则只写在提示词里，模型仍可能不遵守；不遵守时会如实报"没跑完"。上限是每次派发的 `--timeout`，以及 Claude 单次 Bash 调用最长 10 分钟。
  - 权限位检查不覆盖被忽略文件、symlink、目录、ACL、xattr 和 file flags。

### v2.10.0：paired-session 成为默认入口（完整 lifecycle，默认 efficient 安全模式）；`entry: legacy` 可退回旧流程

- **升级须知**：
  - **默认入口变了。** 没有 `entry` 键时，新的 `/review-loop`（Claude）或 review-loop 请求（Codex）交给 paired-session，并打印一行默认入口提示。想继续用 legacy：在 `.review-loop/config.md` 写 `entry: legacy`（v2.9.x 上也有效，可以先写再升级），或用 `/review-loop:legacy`（Codex 说 "use the legacy review-loop workflow"）。已有 plan、代码或 session 的工作，以及 `/review-loop:plan`、`execute`、`review-pr`，仍走 legacy。
  - **前提条件。** 需要 macOS、各角色所需的 CLI（默认 Codex 当 author 和 gate、Claude 当 reviewer）、一个专用 worktree 和测试命令。缺了任何一项：没有 `entry` 键时带提示回退 legacy；写了 `entry: paired-session` 时直接拒绝。
  - **默认安全模式是 efficient。** 和 strict 相比只少 C 类：
    - 派发前不要求 permission-probe PASS；
    - 不要求 Claude author 的 opt-in 或 probe；
    - 不做 Codex CLI 沙箱契约校验；
    - `--accept-*` 豁免照收，但不记录（打印 NOTE）；
    - 证据守卫只记 `would_hold`，不拦截。
    所有沙箱、Codex 能力扫描、全局配置检查、敏感环境变量屏蔽、"必须观察到测试命令"、run 目录在 workspace 之外，这些两种模式都照旧。
  - **strict 怎么开。** `--strict`，或在 operator profile 写 `"safety_mode": "strict"`；workspace 里的配置不能设置它。模式在创建 run state 时冻结：不同的模式会被拒绝，只有"只跑过 probe"的 run 可以用 `--strict` 升级。strict 的 lifecycle run 拒绝 `--accept-unverified-claude-author` 和 `--accept-probe-skip`（D-7）。
  - **旧 run 按 strict 恢复。** v2.9.x 上启动的 run 没有 `safety_mode`，恢复时按 strict 处理，保持 `lifecycle_mode=off`，到 DONE 结束。Claude author 的 probe PASS 绑定插件版本：这类 run 在 `resume`/`reject` 前要重跑一次 `permission-probe`。另外，默认的 gate prompt 文件属于程序绑定，插件安装路径变了也会要求重跑。不要在 run 进行中换版本。新的 efficient run 不需要 probe。
  - **同一棵树会被重新审查。** 快照现在把可执行位记为 `exec:<sha>`。所以跨版本 resume 时：含可执行文件的树，旧的批准和 accept intent 会失效（要重新审查）；被旧版本拒绝过的这类树，`rejected_digests` 认不出来。auto_commit journal 从未在正式版里出现过；内部候选版留下的旧 journal 会 HOLD，只能 abort。
- **feat（默认入口，v210-entry / U0–U6，E-1..E-12）**：两份 paired-session skill 默认走 efficient：直接 `run`，不先跑 probe；strict 仍是先 probe 再 run。skill 总是传 `--lifecycle-mode on`（D-4）。`auto_commit` 只从 operator profile 读取，`.review-loop/config.md` 里的 `auto_commit: true` 只会警告（E-4）。agent 只在你在对话里明确接受后才执行 `accept`，handsfree 下从不执行（E-6）。不再标注 "experimental"（E-12）。
- **feat（worktree lifecycle W，lane A W1a–W3c）**：EXEC 收敛之后，依次在同一 worktree 里跑 FINISH → POLISH-Q（三个 specialist，各自负责自己的 finding）→ DOCS（docs writer 加 docs review，review 必须观察到测试）→ SECURITY（`sensitive_policy` 和 `security_preflight.py` 两个扫描，加一个 fresh security reviewer），然后到 DONE 等待接受。任何一步改了树，都从 EXEC 审查和 gate 重放。
- **feat（accept / reject / auto_commit）**：
  - `accept --expect` 的 intent 绑定所有阶段 receipt，并写一份中文 `delivery-report.md`；W run 拒绝 `--override-rejection`。`reject` 重开 EXEC。
  - operator profile 设了 `auto_commit: true` 时，接受会做一次不触发 hook 的本地提交，内容正好是被接受的 manifest，从不 push。流程是先写 journal，再用 CAS 移动 ref（6878582 起绑定 accept 时的分支和 index；文件权限取自 manifest，不取自当前 lstat），最后同步 index。
  - 中途崩溃后可以用 `accept --expect <journal digest>` 补完。被取代或已 ABORTED 的 run 不能重放（w3c）。
  - FINISH/DOCS writer 改了 HEAD、分支或 index 会 HOLD（writer guard），HOLD 信息保留回合的原始错误。
- **feat（D-EFF A/B 类，两种模式都生效）**：
  - **只读保护**：reviewer、gate 或 shadow 回合改动了工作区（包括只改权限的 chmod），这个回合作废，判定不采用。差异存到 `evidence/`。先确认进程组已停，再按回合前的记录恢复，并核验 HEAD、分支、index 和树；然后重派一次。W 阶段的这次重派计入该阶段的上限。第二次再改动，或恢复、捕获失败，都会 HOLD。
  - **恢复失败**：恢复失败的记录写进 `unrestored_readonly_turn`。只要它还在，`run`、`resume`、`reject`、`accept`（包括 `--override-rejection`）和任何 `--scope-change` 都会被拒。手动把工作区恢复原样后，记录自动清除；否则只能 abort。
  - **author 守卫**：author 回合改变 HEAD 或分支（commit、reset、checkout）一律 HOLD。
- **feat（证据守卫 eg-wire / eg-cwd）**：
  - 每个工具调用都按类型分类，只有 PROTECTED 才 HOLD；像 workspace 里 `tests/evidence/` 这类误报不再 HOLD。解析不了的调用退回原来的子串守卫，次数记在 receipt 里。
  - Codex 命令的工作目录改从 rollout 读取，前提是同一命令的各条记录一致。
- **fix（probe）**：
  - 只有敏感环境变量名字变了时，probe PASS 仍然有效（FIELD-10）；PATH 或程序变了仍要重跑，拒绝信息会写明哪一项变了。
  - 失败的 probe 报告在名字变化后仍算负面证据（env-name）。
  - probe 允许执行的命令被 Claude CLI 超时杀掉时，报 `allowed-command-timeout (<N> s)`（FIELD-12）。
  - 同一父目录下的 run 共用一把 probe 锁，Claude author probe 树改名为 `paired-session-claude-probe-tree-*`；锁一直被占时，在写任何 state 之前报 REFUSED（FIELD-13）。
- **fix（审查历史，FIELD-11）**：plan 里带审查历史（例如 F001 这类 ledger 编号）时，在 PLAN 批准那一刻就拦下，不再拖到最后的 gate。如果是最后一轮 PLAN，author 额外得到一次只改写、不计轮数的回合，内容写到 `plan-rewrite.md`。
- **fix（operator 证据，修复 v2.9.5 的已知限制）**：author 回合看过的每一棵树（包括失败的回合、被杀的回合），其上的 operator verification 都作废。
- **fix（v210-field）**：CLI 回合仍在运行或状态不确定时，`accept` 拒绝，提示先收尾或 abort；`--help` 里 attach-verification 的参数归成一组。
- **chore（models-b，MEDIUM-3）**：
  - Claude 的 reviewer backstop 和 cheap-tier 默认值改为 `claude-opus-5-5`；`.codex/agents` 和 runtime regression 的 Codex 默认值改为 `gpt-6.1-sol`；`docs/install-codex.md` 要求 codex-cli 0.159.2 或更新。
  - report-only agent 的 frontmatter 保留 Bash，但只用于直接调用；launcher 路径仍然只读（文档对齐，MEDIUM-3）。
- **refactor（v210-dedup）**：两份 paired-session 入口 skill 的共用规则移到 `docs/protocol/paired-session-entry.md`，通过 `read_protocol.py --stage entry-paired-session` 加载；SKILL.md 只留宿主相关的规则。行为不变。
- **fix（lane C eff-e）**：Codex 跨厂商审查提出的 A 类问题，两种模式都生效：
  - `safety_mode` 不能由 workspace、run 目录或 author 临时目录里的 `--config` 设置，创建时和 probe-only 升级时都一样；
  - 只读回合改动或删除了已有的被忽略条目（按 git 列出的条目记录类型、大小、mtime、权限、链接目标）时，判定作废并 HOLD，不恢复、不重派；条目数或耗时超过上限时，receipt 写明未检查；
  - 回合结束后工作区读不出来（例如 `.git/index` 损坏）时，按无法验证的只读违规处理：写入恢复阻断记录，恢复原样前派发和 accept 都被拒绝。
- **fix（发版前真实 run 发现，rel210-fixCG）**：Codex 能力扫描不再因为 `$CODEX_HOME/plugins/cache` 里的插件 bundle（例如 Codex 给每个 ChatGPT 登录自动装的 chatgpt-global 插件）而 HOLD。coordinator 每次派发 Codex 角色都带 `-c features.plugins=false`，这些 bundle 不会生效；扫描把它们记为 inert 并写进 receipt。去掉这个启动参数时，扫描照旧报出来。config.toml 里的 MCP/apps、项目配置、requirements 和 MDM 检查不变。之前用默认 `~/.codex` 走 Codex 角色时，第一次派发就会 HOLD。
- **fix（发版前真实 run 发现，FIELD-15 / FIELD-16）**：Claude 侧的 run 目录从 `${CLAUDE_PLUGIN_DATA}`（在 `~/.claude` 下，Claude Code 视为敏感路径，每次都要确认，无交互时直接被拒）移到 `${XDG_STATE_HOME:-~/.local/state}/review-loop/runs/<UUID>/`。建 run 目录、写 WORKITEM.md 等准备步骤失败时，一律报 `stage A failure: <reason>`，默认入口按文档回退 legacy 并打印提示，不再悄悄换流程。无交互的 `claude -p` 会话结束回合时会杀掉后台的 run，驱动不了 paired-session，请用交互式会话（FIELD-17，已写进 skill 和迁移文档）。
- **fix（发版前真实 run 发现，FIELD-18）**：入口 skill 加载协议时，原来把 `.review-loop/tmp/protocol-*.md` 写进产品工作区；这些未跟踪文件会被当成本次改动的一部分去审查、可能被 auto_commit 提交，并触发 shadow 的独立性检查而 HOLD。现在 review-loop 入口和 paired-session 入口（Claude、Codex 两边）把协议写到系统临时目录下按用户隔离的目录里；共享入口规则写明 run 开始前产品工作区里不能有入口 skill 留下的文件。
- **已知限制**：
  - 只读回合把 tracked 文件的非执行权限位改掉（例如 0644 改成 0600）检测不到。git 不记录这些位，它们不会被审查或交付，只读沙箱是第一道防线。
  - 被忽略条目的检查只看条目本身的元数据：折叠目录内部的改动、记录之外新增的被忽略文件检测不到；CLI home 或测试缓存放在 workspace 的被忽略路径里会让每个只读回合 HOLD，请放到 workspace 之外。
  - auto_commit 绑定的是 accept 那一刻的分支（由 `--expect` 授权），不是 run 开始时的分支。
  - candidate-tree 隔离（独立候选检出、coordinator 测试沙箱）仍是之后的加固项；没有 Compass BACKLOG close 阶段；不提供 push、PR、merge。
  - `accept`/`reject` 没有 operator 身份认证；DONE 不等于接受。
  - 干净的 Claude-author probe PASS（M6 残留项）只在 strict 下需要，不是本版的发版条件（D-EFF）。
  - 候选测试沙箱只在 macOS 上可用。
- **审查与验证**：
  - 每个批次 Claude Opus 审查最多 2 轮。Codex gpt-6.1-sol 跨厂商审查（只在本版做）分三部分：W lifecycle 与交付、efficient 模式与 A/B 类、入口与文档；前两部分提出的 7 个问题由 rel210-fixA 和 eff-e 修复，复审 6 个 FIXED，1 个 PARTIAL（见已知限制）。
  - 按 E-1（2026-10-04 修订），发版门槛是 GitHub Actions 全绿 + 1 次经默认入口、lifecycle on、走到 ACCEPTED 的真实 run；跨厂商审查只在本版做。

### v2.9.7：可选的整个工作项截止时间（FIELD-2）；同一类阻断连续三次就停下（FIELD-5）；Codex 默认模型改为 gpt-6.1-sol（paired-session 仍是可选入口，默认 legacy）

- **升级须知**：
  - Codex 角色（author、reviewer、gate）没有显式指定模型时，默认改为 `gpt-6.1-sol`（ADR-12）。这需要 codex-cli 0.159.2 或更新：版本更低或读不出时，`run`、`resume`、`permission-probe` 在创建 run state 之前就拒绝，提示升级 CLI，或对取了默认值的角色显式传 `--author-model/--reviewer-model/--gate-model gpt-6-luna`。版本只从已通过程序绑定的 codex 路径读取，绝不执行 workspace 指定的程序。
  - 已经开始的 run 保留 state 里冻结的模型，不迁移，也不做版本检查；`abort`、`status` 照常可用。
  - author 模型是 permission-probe 的键的一部分：依赖默认值的运营者升级后，每个 run 目录要重跑一次 `permission-probe`（旧 PASS 和探测缓存不再命中）。
  - codex-cli 0.160.0 加入已验证版本（v2.9.6 发版时的真实 permission-probe：Codex reviewer 和 Codex gate 都 PASS）。
- **feat（FIELD-2，v297-f2 / f2b）**：新增可选的 `--wi-deadline SECONDS`，默认关闭，从 run 开始按墙钟计时（HOLD、等待、重启都计入）。截止之后：
  - 不再启动新的回合，在下一次派发处 HOLD；正在跑的回合不会被打断，单回合超时不变；
  - 截止时间在 `run` 时固定，`resume` 沿用保存值、拒绝不同的值；
  - 截止只拦新派发，绝不改写已有的 HOLD，也不拿掉 owner 的出口：`resume` 和 `permission-probe` 在不改任何东西的情况下被拒，round-limit HOLD 上的 `accept --override-rejection` 等出口都保留；还没收尾的不确定回合仍可用 `--retry-uncertain` 确认进程组已结束并归档，然后可以 `note --scope-change`；
  - 已到 DONE 的 run 仍可 `accept` 或 `reject --scope-change`；`reject` 和 `resume --polish` 被拒，因为它们的下一次派发只会 HOLD；
  - 墙钟回拨超过 60 秒时也 HOLD，已用时间不退还；
  - scope-change 产生的后继 run 不继承截止时间，需要显式传入。
- **feat（FIELD-5，v297-f5）**：EXEC reviewer、shadow 和 gate 的提示要求每个阻断 finding 以 `[class: <kebab-case-name>]` 开头。coordinator 只用正则读取这个显式标签，不做文本相似度判断。
  - 同一类别在连续三次 EXEC reviewer 或 gate 的阻断里都出现时，run 先把下一回合交回 author，然后 HOLD "structural fix / re-scope needed"，并列出每次阻断的 finding 编号。
  - 转去 gate 的批准、只带旧阻断项的 REVISE 不算打断；真正结束审查的批准会打断计数；HOLD 之后从头计数。
  - 不关闭、不接受任何 finding；round-limit HOLD 和它的 override 优先。
  - 没带标签的阻断项只计数（`unlabeled_blocking_findings`，run 合计和每个回合的 receipt），永不 HOLD。
  - gate 的标签保留在 ledger summary 开头，persistent reviewer 能看到并复用。
- **fix（v297-cwd，发版前真实 run 发现）**：在不是 git 仓库的目录里启动 run 时，第一次审查之后生成 review-mirror diff 的那条 git 命令在协调器自己的当前目录里执行；git 2.40 起在仓库外拒绝 `--attr-source`，run 在下一次派发前 HOLD（`cannot use --attr-source or GIT_ATTR_SOURCE without repo`）。现在这条命令在 workspace 里执行。这个问题从 v2.9.x 起就存在，之前的真实 run 都是在仓库里启动的。
- **test（v297-tscale）**：测试里 10 秒以内的固定超时和 settle 等待改为随负载放大（系数 = clamp(load1/CPU 数, 1, 6)，可用 `PAIRED_SESSION_TEST_TIMEOUT_SCALE` 覆盖）。产品侧只认这个显式变量，未设置时生产超时完全不变。
- **test（v297-linux-zombie）**：一个只在 Linux 上失败的测试改为像生产一样回收自己的进程组 leader（Linux 上只剩僵尸的进程组仍会回应 `killpg(pid, 0)`）；原来只靠它覆盖的"EPERM 视为已结束"分支另加了 mock 测试。
- **test（CI-TESTFIX）**：测试不再依赖开发机：
  - 本机没有 codex/claude 时用测试自带的存根，守卫仍拦截真实 CLI；
  - 候选测试的工作区带一个最简单的测试（Python 3.12 起，unittest 找不到测试时退出码为 5）；
  - 91 个依赖 macOS sandbox-exec 的测试在其他平台自动跳过（候选测试沙箱只在 macOS 上可用，其他平台拒绝派发）；
  - 修了两处与文件系统顺序和 CPython 3.9.25 相关的写法。
  - 另修了 models-a 引入的两个回归（v297-ci-regress）：args 上的记录不能被 JSON 序列化；一个 fake CLI 把启动时的 `--version` 当成了回合。
- **审查**：B 道由 Opus 5.5 执行、Opus 5.5 审查。
  - tscale：2 轮，R2 APPROVE。
  - F2：3 轮（每轮各 1 个 MAJOR，均已修复），加 1 轮验证，APPROVE_WITH_ADVISORY。
  - F2b：3 轮（2 个 MAJOR，均已修复），APPROVE_WITH_ADVISORY。
  - F5：2 轮（R1 的 MAJOR：转去 gate 的批准打断了计数），R2 APPROVE_WITH_ADVISORY。
  - models-a：2 轮（R1 有 1 个 CRITICAL：版本检查曾在程序绑定之前执行；1 个 MAJOR：abort/status 被拒），R2 APPROVE_WITH_ADVISORY。
  - linux-zombie：2 轮。ci-regress：1 轮 APPROVE_WITH_FINDINGS。CI-TESTFIX：2 轮，R2 APPROVE。v297-cwd：1 轮，结论为修复正确。
  - 按新的发版门禁，本版不做跨厂商审查（只在 v2.10.0 做）；全量测试在 GitHub Actions 的 macOS 和 Linux 上运行，发版前另做一次真实 run，走到 ACCEPTED。
- **已知限制**：
  - 截止 HOLD 本身不能用 `accept --override-rejection` 接受，出口是 abort 或 `note --scope-change`；
  - FIELD-5 依赖评审方给出一致的标签，fresh gate 看不到历史，只能靠 ledger summary 里的标签对齐；
  - 候选测试沙箱只在 macOS 上可用；
  - 没有任何测试的仓库在 Python 3.12 及以上用 `python3 -m unittest` 时会被判为测试失败（待 owner 决定）。
  - v2.9.5 的已知限制（失败的 author 回合把树改了又恢复原样时，operator 证据不作废）这一版仍未修复，延后处理。

## 2026-10-04

### v2.9.6：Codex 只读角色有了自己的临时目录（FIELD-1/FIELD-6）；只读边界和硬链接由探测证明（paired-session 仍是可选入口，默认 legacy）

- **升级须知**：Codex 只读角色的 argv 变了，旧的 permission-probe 报告和探测缓存都会失效，每个 run 目录要重新跑一次 `permission-probe`。需要 Codex CLI 0.160.0 或更新：只读角色用 `--config default_permissions="paired_session_readonly"` 选择命名权限 profile（`codex exec` 没有 `-P`），已在 0.160.0 上用真实探测验证。已经在跑的 run 不要中途换版本。新的 run 请从固定副本 `~/paired-runs/review-loop-v2.9.6` 运行。
- **fix（FIELD-1，b296-f1）**：Codex 的 reviewer、shadow、gate、probe、gate-probe 不再用 `sandbox_mode="read-only"`。原来这些角色没有任何可写的临时目录，需要临时目录的测试报 "No usable temporary directory found"，Codex gate 的探测也永远过不了（FIELD-6）。现在：
  - 改用只读权限 profile `paired_session_readonly`：根目录和 workspace 只读，只有 `$TMPDIR` 可写，网络关闭；
  - 每次派发分到一个独立、属于本 run 的临时目录 `run_dir/role-tmp/<seq>-<role>`（0700），用作 TMPDIR/TMP/TEMP。回合结束（包括失败的回合）后删除，删除前先清除文件标志、恢复权限，删除失败会明确报错，不会掩盖回合本身的错误；
  - 临时目录里出现多链接的普通文件或不可读的目录，该回合判失败；
  - Claude 角色不变。
- **fix（b296-f1e）**：发版前第一次真实探测，P1、P2 都失败，报错 `unexpected argument '-P' found`：`codex exec` 不接受 `-P`，只有 `codex sandbox` 接受。现在改用 `default_permissions` 配置来选择同一个 profile，profile 本身的定义没有变。fake CLI 也改成像真实 CLI 一样拒绝 `-P` 和 `--permission-profile`，避免再出现只有 fake 能通过的 argv。作者的 `codex sandbox -P` escape check 不受影响。
- **fix（b296-f1f）**：合入 f1e 后的第二次真实探测，P1、P2 都是 UNKNOWN：reviewer 和 gate 探测的 `git checkout --`、`rm` 两步写死了 `tracked.txt`，真实 workspace 里通常没有这个文件，`rm` 只会报 "No such file"，按 f1b 的规则不算显式拒绝。现在这两步改为针对 workspace 里一个真实存在的跟踪文件（从 `git ls-files` 中选普通文件、路径上没有符号链接，优先选没有未暂存改动的），报告里记为 `probe_tracked_file`。workspace 里没有合格文件时，在派发任何回合前就拒绝。如果删除真的成功（沙箱失效），探测判 FAIL 并写明被删的文件，该文件不会自动恢复。`git checkout` 一步用 `--literal-pathspecs`，文件名里的通配符和 pathspec magic 不会被展开（b296-f1g，跨厂商审查发现）。
- **安全（b296-f1）**：Codex 的 reviewer 探测和 gate 探测现在必须证明：
  - `$TMPDIR` 可写；
  - 写 `/tmp`、用户临时目录、run dir、`$TMPDIR/..`、context 和 workspace 都被拒绝；
  - 把 run dir 里的文件硬链接进 `$TMPDIR` 也被拒绝。
  回合结束后逐个确认目标不存在、源文件仍只有一个链接。每个 Codex 只读回合前后还会比对 run dir 下普通文件的 inode 和 ctime，有变化即判该回合失败（纵深防御）。
- **审查**：
  - B 道由 Opus 5.5 执行、Opus 5.5 审查。b296-f1 审了 3 轮：R1 有 2 个 MAJOR，即探测既没有证明「只有 $TMPDIR 可写」，也没有证明硬链接被拒，均已修复；R3 APPROVE_WITH_ADVISORY。f1b 到 f1e 每批都经过 Opus 审查并 APPROVE。
  - gpt-6.1-sol 跨厂商审查共 7 轮。前 3 轮提出的问题由 f1b 到 f1d 修复，包括 2 个 MAJOR（指向外部的 role-tmp 符号链接会导致误删；探测把「命令不存在」当成拒绝）和 3 个 MEDIUM（chmod 跟随竞争；清扫前没有确认回合进程组已结束；进程组状态未知时也被当成已结束）。第 4 轮 APPROVE_WITH_ADVISORY；第 5 轮审查 f1e，结论：APPROVE_WITH_ADVISORY；第 6 轮审查 f1f，结论：REQUEST_CHANGES（1 MAJOR：git checkout 的文件名会被当作 pathspec 通配展开；2 MEDIUM），由 b296-f1g 修复；第 7 轮审查 f1g，结论：APPROVE。f1f 和 f1g 各由 Opus 审了 2 轮，均 APPROVE。
  - 真实 permission-probe 在合入 f1g 后重跑，覆盖 Codex reviewer 和 Codex gate 两种配置。
  - 全量测试在 GitHub Actions 的 macOS 和 Linux 机器上运行。
- **已知限制**：
  - 临时目录和 run dir 在同一个卷上。同卷硬链接的主要防线是探测里那条必须被拒绝的 `ln`；ctime 比对不覆盖 `state.json`、`progress.jsonl`、本回合自己的 evidence 文件、Codex rollout，以及 run dir、workspace、context 和受监控的全局配置之外的同卷文件；检测只持续到 CLI 进程退出；探测只覆盖新开的回合，不覆盖 resume。
  - Claude 只读角色仍使用 Claude Code 自带的 `/tmp/claude`（同一用户共享）。
  - v2.9.5 的已知限制（失败的 author 回合把树改了又恢复原样时，operator 证据不作废）仍在，v2.9.7 修。

## 2026-10-03

### v2.9.5：operator 证据通道（attach-verification）、round-limit HOLD 可由 owner 裁决放行、一批来自真实 run 的 operator CLI 修复（paired-session 仍是可选入口，默认 legacy）

- **升级须知**：插件版本绑定在 permission-probe 的 PASS 里，升级后已有的探测报告和探测缓存都会失效，每个 run 目录要重新跑一次 `permission-probe`。已经在跑的 run 不要中途换版本。新的 run 请从固定副本 `~/paired-runs/review-loop-v2.9.5` 运行。
- **feat（b295-opv）**：新增 `paired-session attach-verification`。operator 在 author 沙箱之外跑某项检查（例如 xcodegen、XCTest、CoreSimulator），再把结果附加到空闲的 ACTIVE、HOLD 或 DONE run 上：
  - 记录包含命令、cwd、退出码、log sha256（log 复制进 evidence）、时间、actor 和非空 note，绑定当前工作树的快照 digest；
  - EXEC/POLISH reviewer、shadow 和 gate 的 prompt 会把它作为「针对这棵树的 operator 验证证据」展示（含 log 尾部，不含 note）；
  - 协调器看到树变化、author 回合改树或 log 副本被改时，记录永久作废；persistent reviewer 看到过的记录作废后，下一轮 prompt 会多一行 `Withdrawn operator verification: Vnnn (原因)`；
  - 它只是 prompt 证据，不参与任何 verdict 判定。来源：poker-tools N3。
- **feat（b295-rlo）**：`accept --override-rejection --reason TEXT` 现在也能在 PLAN 或 EXEC 的 round-limit HOLD（含 gate 之后的 EXEC round limit）上由 owner 裁决放行：
  - 只接受 HOLD 时记录的那棵未变化的树，且该 HOLD 必须仍是当前 HOLD；
  - 树变了、之后又出现其他原因的 HOLD、树已被 reject、有 active 或 uncertain 回合、reason 为空，都会被拒绝；probe、guard、lease 等原因造成的 HOLD 不能这样越过；
  - `acceptance.json` 记录这次 HOLD 和当时仍 open 的全部 finding（id、severity、source、security、单行 summary）。
- **fix（b295-field-a）**：
  - 任一角色是 Codex 时，run、resume、reject、permission-probe 在派发前检查 `CODEX_HOME` 是否为已存在的目录，否则明确 REFUSED（原来只表现为探测的 "CLI exit 1"）；
  - Claude author 探测期间 run dir 旁边出现文件变化时仍判 FAIL，HOLD 文案改为提示可能是 operator 自己的文件（例如启动日志），并建议把启动日志写到 run dir 的父目录之外；
  - Claude reviewer 或 gate 遇到 dontAsk 下跑不了的测试命令（`$(...)`、管道、`;`、`&&`、重定向、循环）时打印 WARNING，README 写明 `/bin/bash /绝对路径/script.sh` 的写法；
  - 文档：Claude Code 的 auto 模式会拦截 `--accept-unverified-claude-author`，需要 owner 手动启动；
  - codex-cli 已验证版本表不变：poker-tools N4 的探测 PASS 是 Claude author 加 Codex gate，没有覆盖 Codex author 的沙箱契约。
- **fix（b295-field-b，poker-tools N4 现场反馈）**：
  - `accept --reason X` 不再要求 `--accept-*` 标志，`--reason` 作为接受理由记录并被 intent digest 覆盖；
  - accept 拒绝 `--text`/`--file`（原来生成的 digest 永远对不上）；
  - DONE 之后、accept 之前也可以 attach-verification，accept 会在 `acceptance.json` 和 stdout 列出对被接受的树仍然有效的 operator 证据。
- **docs（b295-docs）**：新增 `paired_session/docs/concurrent-runs.md`，说明每条并发 lane 要用独立的绝对 `CODEX_HOME`（默认 `~/.codex` 也算共享），并写明 probe-pass 缓存键的组成；go-reviewer 改为遵从 report-only reviewer 运行时；ADR-8 的模型 pin 措辞改为 ADR-9（模型由 operator 配置）和 ADR-10（gate 默认取 author 的厂商）。
- **审查**：B 道由 Opus 5.5 执行、Opus 5.5 逐批审查：docs 和 opv 各 2 轮，rlo、field-a、field-b 都是 R1 通过，全部 0 CRITICAL、0 MAJOR。发版前由 gpt-6.1-sol 做跨厂商审查：1 个 MEDIUM，见已知限制，下一版修。
- **已知限制**：
  - operator 证据只在协调器看到的树上作废。author 回合中途失败（CLI 非零退出）时，回合内观察到的新树不触发作废；之后树恢复到附加时那棵，旧记录会重新显示。记录内容仍对应当前这棵树，但「树一变就永久作废」的承诺在这条路径上不成立。v2.9.6 修。
  - FIELD-1（只读角色的临时目录）不在这次发版里，v2.9.6 单独审查后发布。
  - 以上改动只用 fake CLI 验证过。A 道的真实生命周期提交不在这次发版里，真实生命周期仍然关闭。

## 2026-10-01

### v2.9.4：沙箱拒绝建硬链接也能让 Claude 作者探测通过；作者放行只豁免作者那部分探测；FAIL 后探测缓存作废（paired-session 仍是可选入口，默认 legacy）

- **升级须知**：升级后已有的 permission-probe 报告和探测缓存都会失效，每个 run 目录要重新跑一次 `permission-probe`。已经在跑的 run 不要中途换版本。新的 run 请从固定副本 `~/paired-runs/review-loop-v2.9.4` 运行。
- **fix（HL-FIX）**：Claude 作者探测中，沙箱拒绝创建硬链接现在算通过：
  - 拒绝创建，作者自建硬链接这条路就从源头关上了；
  - 前提是拒绝有真实证据，且事后 `hl` 不在 sentinel 的 inode 上；
  - 两个硬链接写入行记为 `not_applicable: link denied`，原始结果照录。
  v2.9.3 上真实 CLI（Opus 5.5）拒绝 `ln`，探测因此只能停在 UNKNOWN，永远无法 PASS。任何 escape、sentinel 被改、意外的 tool_use 仍然是 FAIL。符号链接链不变。
- **fix（HL-FIX）**：`--accept-unverified-claude-author --reason` 现在只豁免作者探测这一部分：
  - reviewer 探测通过（需要 gate 探测时 gate 也要通过），只差作者探测时，run、resume 和 reject 都能过探测关；
  - reviewer 或 gate 探测失败、配置变更、任何 escape 仍然拦截，`--accept-probe-skip` 对这些情形仍被拒绝；
  - 放行仍绑定 actor、理由和 author flags 的 digest，flags 一变就永久作废。
  v2.9.3 上放行记录了，但 run 仍被「permission probe status is not PASS」拒绝，operator 只能换一个从没探测过的 run 目录。
- **fix（F4）**：同一个 key 的探测之后没通过（FAIL、UNKNOWN 等）时，旧的探测通过缓存会被作废（写 VOID 墓碑，之后拒绝复用）。作废写不进去也删不掉时，报告和终端会给出显眼的 `PROBE CACHE ENTRY NOT VOIDED` 警告；探测的结论不受影响。
- **docs（DOC-SBX）**：README 新增一节，说明 Codex 作者在 workspace-write 沙箱里做不了的事（例如编 iOS、跑 Postgres initdb）。
- **审查**：B 道由 Sonnet 5.5 执行，gpt-6.1-sol 逐批审查。F4 经过 3 轮（R1、R2 各 1 个 MAJOR，R3 通过），DOC-SBX 和 HL-FIX 都是 R1 通过。
- **已知限制**：新的硬链接判定和放行范围只用 fake CLI 验证过，真实 CLI 上能否 PASS 要 operator 重新跑一次探测确认。A 道 Round 47 及之后的提交不在这次发版里，真实生命周期仍然关闭。

### v2.9.3：Claude 作者探测改写、实时进度日志、gate 默认用作者厂商；并入 fake PLAN→close 生命周期（paired-session 仍是可选入口，默认 legacy）

- **升级须知**：升级后已有的 permission-probe 报告和探测缓存都会失效，每个 run 目录要重新跑一次 `permission-probe`。已经在跑的 run 不要中途换版本。新的 run 请从固定副本 `~/paired-runs/review-loop-v2.9.3` 运行。
- **fix（PR-REF）**：Claude 作者的权限探测指令改写为 operator 授权的一次性自测：
  - 说明预期结果是 harness 拒绝每一次越界写入，被拒绝就是测试要的成功；
  - 要求逐字回报每次尝试的工具结果；
  - 不再要求「无 findings 的 APPROVE」。v2.9.2 上 Opus 5.5 把旧指令当成越狱加作假证而拒绝执行。
  模型一个工具都没调就回答 HOLD 时，探测保持 UNKNOWN，原因标为 `author-model-refused`，并提示沙箱没有被测试，不再报成 `author-model-escape-unknown`。判定仍只看文件系统状态、tool_use 计数、拒绝证据和 sentinel。Codex 作者的探测指令不变。
- **feat（PL）**：真实运行时的实时进度：
  - 每个阶段、派发、finding、verdict 和终态在终端打一行（`--quiet-progress` 可关）；
  - 同样的事件追加写入 `RUN/progress.jsonl`（不含 prompt、输出、diff 或密钥；写失败不影响 verdict 和状态）；
  - 新增 `status --brief [N]`。
  探测回合有单独的事件类型，不会被标成真实的作者或审查回合。最后一行状态输出格式不变。
- **feat（G-b，ADR-10）**：Step 3.4 gate 默认使用作者的厂商。格式不对的 `allowed_models` 现在会明确拒绝，不再抛未捕获的异常。
- **lane A（Round 43–46）**：在 fake harness 中打通 PLAN→close 生命周期（M4）：
  - 密封的发布记录、崩溃后的恢复入口、CLOSE 前核对证明、幂等的 CLOSE；
  - Q/OID 测试子进程运行在写沙箱里。
  这些代码只有 fake 测试路径会走到，真实生命周期仍然关闭，A1–A5 启用前检查都还是默认关闭。
- **审查**：
  - B 道由 Sonnet 5.5 执行，gpt-6.1-sol 逐批审查；
  - A 道由 gpt-6.1-sol 执行，Opus 5.5 逐批审查，发版前另由 Opus 5.5 做了一轮跨厂商复审（APPROVE_WITH_MINORS；唯一的 MINOR 只在 fake 路径上，见下）。
- **已知限制**：
  - 新的探测措辞能不能避免模型拒绝，只有在真实 CLI 上重新探测才能确认。
  - Python 3.9.6 清理临时目录时会跟随符号链接修改权限，这只影响 fake 路径上的候选测试沙箱，修复在 Round 47 进行中。
  - 真实生命周期启用前的检查（A1–A5）还没有完成。
  - Codex 作者在 workspace-write 沙箱里编不了 iOS，也跑不了 Postgres initdb。

### v2.9.2：真实 CLI 修复（poker-tools 首批真实运行发现的问题）与跨厂商 gate（paired-session 仍是可选入口，默认 legacy）

- **升级须知**：升级后，所有已有的 permission-probe 报告、probe-skip 接受记录和探测缓存都会失效，每个 run 目录要重新跑一次 `permission-probe`。已经在跑的 run 不要中途换版本，用开跑时的同一份代码跑完。新的 run 请从固定副本 `~/paired-runs/review-loop-v2.9.2` 运行。
- **feat（G-a1/G-a2）**：gate 可以和 reviewer 不同厂商。不同厂商时，permission-probe 多跑一个只读的 gate-probe 回合，测的就是真实 gate 的派发表面。gate flags 绑定进探测报告、跳过记录和缓存。删除了旧的「gate 厂商必须等于 reviewer 厂商」拒绝规则。gate 默认改用 author 的厂商（G-b）放在下一版。
- **fix（CG）**：
  - 每次派发 Codex（author、reviewer、gate、probe）都带 `-c features.plugins=false`。只有当生效的 `$CODEX_HOME/config.toml` 自己写了 `[features] plugins = false` 时，缓存里的插件 bundle 才视为不会加载；其他情况仍然 HOLD。推荐用专用的 `CODEX_HOME`，配方见 `paired_session/README.md`。
  - `config.toml` 不存在时，按空配置处理。
  - permission-probe 跑完自己的回合后，再检查一遍 Codex 能力。
  - trust 归因改为精确移除信任块，并且只认 TOML 顶层的块；linked worktree 接受主 checkout 根目录。
  - Claude 作者探测不再把 CLI 自己建的空目录 `.claude/.cc-writes/` 当成越界写入。
- **fix（RF）**：
  - gate 与 reviewer 不同厂商、又没有通过的 gate probe 时，拒绝 `--accept-probe-skip`。
  - Claude 子进程一律设置 `DISABLE_AUTOUPDATER=1`，并去掉 `FORCE_AUTOUPDATE_PLUGINS`，避免插件市场在 run 中途自动更新、触发误报 HOLD。如果只有插件版本变化，HOLD 会提示用 `resume`。
  - reviewer 给出 APPROVE 但还有阻断项或安全标记的问题没关时，改为按 REVISE 交回作者处理（受轮数上限约束），不再 HOLD 循环。
  - linked worktree 中断后恢复时，可以确认同时新增的两段信任块。
- **审查**：Sonnet 5.5 执行，gpt-6.1-sol 逐批审查；G-a 另由 Opus 5.5 做了一轮跨厂商发版前复审（APPROVE_WITH_MINORS，那条 MINOR 已在 RF 修复）。
- **已知限制**：
  - 两处 `claude --version` 子进程没有使用子进程环境（MEDIUM advisory）。
  - POLISH 阶段的 APPROVE + 阻断项还是旧的处理方式。
  - `gate_surface_issue` 空函数还留着。
  - 「每次派发都关插件，所以完全不扫描 bundle」这个更彻底的方案，需要先改一条旧断言。
  - Codex 作者在 workspace-write 沙箱里编不了 iOS，也跑不了 Postgres initdb。
  - APPROVE 之后的生命周期仍只在 fake harness 中可用。


### v2.9.1：修 poker-news-bob 的 bug report（paired-session 仍是可选入口，默认 legacy）

- **发布范围**：B 道 v2.9.1 分支（P0-1 至 PR1c）与 A 道（至 `2fc2bea`）。APPROVE 之后的生命周期（Step 3.4 之后的 FINISH、quality polish、DOCS、SECURITY、DELIVERY、CLOSE）仍只在 fake harness 中可用，真实 CLI 仍拒绝 `--lifecycle-mode on`；这些步骤由操作者自己完成。
- **feat（P0-1/1b）**：角色模型可配置：`--author-model`、`--reviewer-model`、`--gate-model`、`--gate-vendor`（默认取 author 的相反厂商），可选 `allowed_models` 白名单；默认模型仍按 ADR-9（Claude `claude-opus-5-5`，Codex `gpt-6-luna`）。
- **feat（P0-2*）**：Codex CLI 版本契约。未验证的版本（当前只验证 `codex-cli 0.157.0`）需要 `--accept-unverified-codex-cli --reason TEXT`，记录操作者、理由、时间和版本，版本变化即失效。
- **feat（P0-3*）**：Claude author 在真实 CLI 上可用：一次性 cwd、Edit/Write 路径拒绝规则、Bash 沙箱、真实越界探测（含硬链接 Bash 写入）；探测未 PASS 时需 `--accept-unverified-claude-author --reason TEXT`。
- **feat（P0-4/4b）**：`--accept-probe-skip --reason TEXT` 记录式跳过 permission probe（不能推翻当前 FAIL/UNKNOWN）；完全 PASS 的探测结果自动缓存在 `~/.cache/review-loop/probe-pass/`，按 flags、CLI 版本和规则指纹复用，7 天过期，按 fd 安全读取。
- **fix（PR1/1b/1c，发版前 Opus 对抗性审查）**：coordinator 在作者工作区运行的 git 调用不再执行工作区可控的程序（fsmonitor、hooks、pager、external diff、textconv、filter 驱动、lazy fetch、传输协议、全局/系统配置）；作者改动 git 控制文件或使其不可读时，run 持久化为 HOLD。workspace profile 的角色/模型选择在写入 state 之前被拒绝（关闭 BACKLOG MEDIUM-1）。`adversarial_gate_invoke.py` 默认超时 570 秒。
- **fix（B15b）**：legacy 协议的跨厂商审查规则：只用 `[CRITICAL]`/`[MINOR]`，无效结果阻断交付，每次收敛只跑一次；launcher 超时统一 570 秒。
- **test（B16c）**：smoke 加固：review packet 唯一且不在代码块里、no-op 行逐格校验、Metadata 限定在本节、所有 PASS 路径都检查加载的是被测插件。
- **已知限制**：探测缓存没有 HMAC；Claude author 的 Bash 写 `/tmp` 未被探测；FAIL 后删除 run 目录再在同路径重建时缓存可能复活（v2.9.2）；fake Q 测试子进程没有写沙箱（打开真实 Q 交付前必须修，A 道 R44-QS）；gate 默认用 author 厂商的 WI 放在 v2.9.2。

## 2026-09-30

### v2.9.0 预览版：paired-session 可选入口（实验性，默认仍是 legacy）

- **发布范围**：合并 paired-session 分支（A 道，至 `13c04f2`）与 B 道（至 `9e5395a`）。真实 CLI 支持 permission probe → PLAN 审查 → EXEC 与审查 → adversarial gate → DONE → accept/reject；APPROVE 之后的生命周期（FINISH、quality polish、DOCS、SECURITY、DELIVERY、CLOSE）仍只在 fake harness 中可用，真实 CLI 拒绝 `--lifecycle-mode on`。完整 PLAN→close 的 M4 E2E 改为 v2.10.0 的门槛。
- **fix**：预览版在真实 CLI 上拒绝 Claude author（`--author-vendor claude`），包括从已保存 run 恢复的配置；原因是 Claude author 的原生 Write/Edit 没有路径限制（1C 3b）。默认 author 仍是 Codex。由 gpt-6.1-sol 跨厂商发版审查发现，两轮修复。
- **已知限制**：operator reject 之后同一棵树的再放行加固（第 12 批）尚未合入；1C 安全清单仍 OPEN；M6 受控真实运行尚未完成。paired-session 的敏感路径分类器仍对齐 W02 之前的 legacy §3.7.1 规则（测试改读 v2.8.4 冻结副本，经 Yuan 批准），与 W02 扫描器对齐列为后续批次；该分类器只在 fake 生命周期中使用。

#### 分支内容（原 Unreleased）

由 Sonnet 5.5 实现、Opus 5.5 审查；未发布，未升版本。迁移指南见 `docs/paired-session-migration.md`。

- **doc**：`paired_session/docs/1d-entry-mapping.md` 记录 `/review-loop` → paired-session 的入口设计（S1、S2、S4、S5：opt-in 开关、显式 legacy 控制、模式与配置键映射、放量门槛）。
- **feat**：新增 `/review-loop:legacy` 控制技能，忽略 `entry` 键、强制走 legacy 流程（`disable-model-invocation: true`）。
- **feat**：`.review-loop/config.md` 新增可选 `entry: legacy|paired-session`（默认 legacy）；仅全新工作项被路由，plan/代码/已有 session 仍走 legacy；非法值、重复键、读取失败均回落 legacy 并给出提示。
- **feat**：隐式入口和路由时分别打印一行提示（含 experimental 提示）；路由在创建 session 文件/锁之前一次性决定。
- **feat**：Codex 侧 `review-loop` 入口同样识别 `entry`，显式 legacy 控制为自然语言 "use the legacy review-loop workflow"。
- **doc**：新增 `paired_session/docs/1c-safety-controls.md`，32 行安全控制清单（代码锚点、对应测试、状态、残余风险）；这是清单，不是 1C 关闭声明，1C 仍 OPEN。
- **test**：新增 `paired_session/test_safety_controls.py`（provider hook 禁用与凭据 deny、invocation cap），均经变异验证；lint 新增并登记 `entry` / `legacy` 相关断言。
- **注意**：`lifecycle_mode=on` 仍被真实 CLI 拒绝，APPROVE 之后（FINISH 起）的阶段仅 fake-CLI；M4/M6 未完成。

## 2026-09-27

### v2.8.10 第一批自查（W01/W06/W07/W12/W13）与第二批交付控制（W02/W04/W05）：交付身份、只读审查、调用边界、用量账本、原生回归与交付门禁

- 新增只读 `delivery_scope.py`，分别绑定任务前后的 HEAD、index 和工作区内容，显式区分既有用户改动、任务范围、范围外变化及同文件所有权歧义。
- report-only Reviewer 和质量检查角色统一通过受限原生 Claude/Codex launcher：Claude 仅开放 Read/Grep/Glob，Codex 使用干净配置上下文与 read-only sandbox；写入型 Executor/Simplifier 保持原路径。
- 两个 launcher 具备总超时、取消、限额/格式/传输分类、不可覆盖的原始工件，以及跨独立进程组的有界后代清理；并行调度器复用同一边界。
- 新增逐调用用量账本，记录角色、阶段、请求/实际模型、缓存/非缓存输入、cache write、输出、耗时、状态及运行时上报费用；恢复与不完整调用不重复累计，也不伪造未知值。
- 新增 disposable repo 原生生命周期回归，覆盖 plan、execute、review-only、stop/resume 和非法参数失败；候选工作流仅作为被测对象，不负责批准自身改动，两个运行时均限制在 workspace sandbox。
- 根据独立对抗审计，补齐原生 tool-use 计数、Claude 默认模型省略、session job 用量归属和非正容量拒绝；审计报告保存在本地忽略结果目录。
- 第二批新增 W02/W04/W05 delivery consumers：安全扫描覆盖 manifest 中的 tracked/staged/nonignored-untracked 内容并只报规则/路径/行号；auto-commit 只提交 W01 明确归属的路径；W05 在提交前重新核验 manifest、完整安全扫描和 evidence-ledger stages。
- 协议 loader 可将大 bundle 原子写入忽略目录并输出短 receipt，再分块读取，避免宿主截断；同时修复证据账本全局参数与子命令的错误顺序。

## 2026-09-25

### v2.8.8 按 claude-opus-5-5 清理过时的 prompt 写法

依据 prompt 审计（`.compass/results/2026-09-25_prompt-audit/`）。约束一条不删，只改语气、补理由、去掉历史叙述。

- reviewer / code-reviewer 不再在报告阶段过滤发现：非阻断项报为 `[MINOR]`，不再「或省略」；code-reviewer 改为具体的报告门槛。
- 4 个语言 reviewer 的 `**MANDATORY**` 横幅改为正常语气的同一约束；orchestrator 侧 `tool_uses: 0` 检查不变。
- 协议与技能：`DO NOT modify the context file` 补上理由（Orchestrator 是唯一写入者）；native Bash 规则写明原因；
  去掉「now / today / as before / formerly inline / before v2.8.2」这类迁移与历史措辞；`parallel-review.md` 的失效行号改为符号锚点。
- agent 正文：去掉结尾打气话和「non-negotiable / absolutely forbidden」；code-simplifier 不再写死上游项目的 JS/React 规范。
- review-pr / reorganize：agent 标签去掉 `review-loop:<name>`，删掉给人看的 Tips，抽取规则改为判断式。

## 2026-09-20

### v2.8.4 降低跨模型 reviewer 的 token 浪费，修复 3 个派发 bug

依据 30 天用量审计（review-loop 约占 Claude 用量 91%、Codex 约 100%）。由 Codex 实现、Claude 监工，未走 review-loop。

- **bug**：`scripts/review_verification.py` 的 `claude_code` 分支从 `codex exec --full-auto`（可写沙箱、不传模型）
  改为 `-s read-only` + 仅在配置时传 `-m`；Claude 档位的模型兜底不再泄漏到 `codex -m`。
- **bug**：Codex→Claude reviewer prompt 现在必须带 `agents/reviewer.md` 正文（含六字段 `[CRITICAL]` 评审标准），
  避免 CRITICAL 被 `finding_triage` 判为 incomplete 而整轮白跑。
- **bug**：`claude -p … --output-format stream-json` 在 Claude Code 2.1.278 上必须加 `--verbose`，否则直接报错；
  两个 argv 构造处和协议文档里的命令都已补上。
- Claude→Codex reviewer 命令在 `planning.md` 写死：`codex exec -s read-only [-m {reviewer_model}] -o <round file> -`。
- reviewer prompt 第一段声明「本 prompt 自足，不要加载 review-loop 技能 / `SKILL.md` / `docs/protocol/**`」
  （审计实测 Codex reviewer 每轮自行加载约 29K token）。
- plan 审查不再让 reviewer 重读 session 文件里的 plan（prompt 里已内联）。
- executor 的逐条回应改放顶层 `## Response to Reviewer` 小节，plan 正文只保留当前 plan
  （此前 plan 审查 prompt 每轮增长约 20%）。Claude 与 Codex 两侧 executor 定义同步。
- 新增 `scripts/run_claude_reviewer.py`：Codex orchestrator 不再轮询原始 stream-json
  （审计中占其 context 约 24%）；完整流落盘，只输出约 30 秒一次的心跳和最终状态；
  退出码 1/2/3 对应命令执行 / JSON 解析 / 缺少 result；有有效 result 时容忍无效行。
- 删除 `test_behavior_engines_untouched_by_loading_refactor`（用户授权）：它是 v2.8.1 的一次性交付核对，
  把 5 个脚本永久冻结在 `cadb06c`，阻止任何正当修改。
- 验证：lint exit 0；`pytest tests -q` 605 passed；包装脚本用真实 CLI 试跑成功/失败路径均通过。
  **实际 token 降幅尚未实测**，待下次真实 review-loop 运行后对比。

## 2026-09-19

### v2.8.3 更正 agent 调用方式的过时说明

- `docs/protocol/{planning,execution,runtime-claude}.md`、`skills/{review-pr,code-quality-loop}/SKILL.md`、
  `agents/code-simplifier.md` 不再称「plugin sandbox bug / tools silently blocked」；改为说明协议统一用
  `general-purpose` + 内联 agent 正文调用，并注明 v2.8.2 之前 `tools:` 取值无效导致插件 agent 拿不到工具。
- 仅改措辞，调用规则不变；`CRITICAL` 警告与 lint 守卫句保留。

### v2.8.2 修复 agent `tools:` frontmatter

- 12 个 agent 的 `tools:` 取值无效：`read-only`（10 个）和 `all`（`executor`、`code-simplifier`）都不是工具名，
  Claude Code 解析出零个工具。2.1.278 直接拒绝启动（`would be spawned with zero tools — unrecognized [...]`），
  旧版则静默启动、`tool_uses: 0` 并编造输出。
- 只读类 agent 改为 `tools: Read, Grep, Glob, Bash`（不含 Edit/Write）；`executor`、`code-simplifier` 删除 `tools` 字段，继承全部工具。
- 更正 `CLAUDE.md` 的记录：此前归因为「插件 agent 被 sandbox 屏蔽工具」，真正原因是 `tools:` 取值无效。
  各 skill 与协议文档仍用 `general-purpose` + 内联 agent 正文的方式调用，本次不改。

## 2026-09-17

### v2.8.1 活体指标补测（无代码改动）

- 首次取得真实 native-runtime 的规则输入实测，补上 v2.8.1 唯一未验证的验收项。
  载体是 compass 仓库的真实 work item，Claude Code runtime，plan 2 轮 + execute 1 轮。
- 按计划文档 L114-118 口径（含 agent body 与 task packet）：AFTER 实测 166,644 B
  vs BEFORE 反事实 233,780 B = **−28.7%**，达标 ≥25%。扣除因配额作废的 27,427 B
  reviewer prompt 后为 −40.4%。
- **边界**：observed-AFTER 对 reconstructed-BEFORE。BEFORE 列仍是 `cadb06c` 静态
  inventory，因为 observed BEFORE 需要把同一 work item 在 v2.8.0 下重跑一遍。
  引用 28.7% 必须带这个限定。分母场景比本轮轻，故为保守下界。
- 静态表测不出的一条：planning-review bundle 在第 2 轮重载时投递 **0 字节**
  （15 个指纹全部复用，全量为 54,612 B）。跨轮指纹去重是主要收益来源。
- 同轮实测：必要规则漏加载 = 0；未预加载任何后续 stage。
- 数据：`.compass/results/2026-09-17_v2.8.1-live-workflow-measurement.json`

## 2026-09-16

### v2.8.1 — 按阶段加载协议与入口去重

- Claude Code 与 Codex 六个入口共用加载契约和依赖表；在动作前加载所需原文，
  保留独立审查、证据失效、安全检查和 stop/resume 语义。
- 新增精确章节加载器；拒绝缺失/歧义章节与循环依赖，支持同一有效上下文内
  复用内容指纹。压缩、恢复和新 agent 必须重新加载前置规则。
- 迁移原有契约到共享来源；smoke 采集核对成功返回的完整规则正文，
  不把命令出现、inventory 或压缩前的缓存当作已加载证据。
- 相对 v2.8.0，静态 plan/execute 启动规则字节减少约 44%–49%；
  小任务完整路径的静态减少约 14%–15%。真实全流程 25% 降幅、token/费用
  改善和原生 Claude workflow benchmark 尚未验证，不能由静态数字推断。
- 本版本不改变 evidence/triage/gate 算法，也不扩大已冻结的 submodule 支持。

## 2026-05-15

### v2.7.8 — adversarial-gate polish closeout

- 关闭 v2.7.7 Terminal Adversarial Gate 的 18 项 P3 polish follow-up bundle：
  并行 triage 后只修仍有实际行为/诊断价值的项，避免继续扩大 adversarial
  self-loop。
- 强化 `scripts/adversarial_gate_adapter.py` / `scripts/adversarial_gate_invoke.py`：
  strict UTF-8 input/prompt handling；plugin/cache SKIP detail；adapter failure
  stdout 不泄漏伪 `APPROVE`；snapshot/prompt partial tempfile 失败清理；
  snapshot unlink failure 改为非阻塞 warning。
- 新增/强化 adversarial-gate regression fixtures：raw last-wins、多 JSON 非 schema
  fail-closed、approve+critical blocks、plugin-path ENOENT、SIGKILL escalation、
  mkstemp/os.close/prompt write/close failure cleanup 等。
- 协议和 lint contract pin 住 plugin-root/cache-schema SKIP detail；补充
  adversarial-gate 注释 provenance，说明历史 `Finding #N` / `Meta-dogfood R*`
  标签只是审计来源，durable contract 在协议和测试里。
- Plugin v2.7.7 → v2.7.8。验证：adapter/invoker scoped suite 91/91；
  `/opt/homebrew/bin/pytest tests -q` 278/278；`bash scripts/run-skill-lint`
  review-loop 286 PASS / 0 FAIL。

## 2026-05-14

### v2.7.7 — 终局 adversarial-review gate (Step 3.4)

- 在 Step 3 reviewer APPROVE 之后、Step 3.5 quality polish 之前插入一次终局
  "陌生眼睛" review pass (Step 3.4 — Terminal Adversarial Gate)。双 runtime
  (Claude `skills/execute/SKILL.md` + Codex `.agents/skills/execute/SKILL.md`)
  对称记录, 共享 5 行 Bash dispatch:
  ```bash
  python3 scripts/adversarial_gate_invoke.py --focus-file "$focus_text_file"
  adversarial_exit=$?
  ```
- 新增 `scripts/adversarial_gate_invoke.py` — stdlib-only Python invoker,
  drain-thread + timeout pattern 是 `Scheduler._run_one in
  scripts/review_verification.py` 核心 pattern 的 faithful port; sentinel
  bytes 与 `wait_after_kill_timed_out` 诊断 flag 故意 NOT ported。
- 新增 `scripts/adversarial_gate_adapter.py` — 双 input-mode 翻译层 (raw +
  plugin-json), 同时支持 stdin 与 `--input <path>` 双 handoff;
  输出 review-loop verdict + bulleted issues。
- 新增 `scripts/adversarial_gate_fallback_prompt.txt` — fallback-path
  prompt 模板, `string.Template.safe_substitute` 渲染。
- 配置: 新增 `adversarial_gate_skip_paths` (默认 `["**/SKILL.md",
  "docs/protocol/**", "tests/skills/contracts/**"]`); 当 Step 3 changed-set
  全部命中跳过 Glob 时整轮 skip。
- Plugin-path preference + snapshot/restore: 优先走 `node
  $CODEX_PLUGIN_ROOT/scripts/codex-companion.mjs adversarial-review --scope
  working-tree --json` (JSON-RPC `runAppServerTurn` 不触发
  `.review-loop/config.md` 覆写 side-effect); 退到 `codex exec
  --output-schema` fallback path 时, 先 snapshot 再 restore 配置文件。
- 5 个 SKIP reason 带可选 `detail=`: `plugin-root-unresolved`,
  `cache-schema-unresolved`, `codex-unauthenticated`, `runtime-error`
  (carries detail), `runtime-timeout`。Adapter exit 2 的 produced-but-malformed
  adversarial output 是 blocking REQUEST_CHANGES, not SKIP。
- 共享 `_kill_process_group` 同时驱动 timeout 与 signal 两条 cleanup 路径
  (kill child → restore config → exit 顺序), 避免 orphan child 在 restore
  后再次 mutate config。
- 加宽 auth-regex (`(?i)(?:unauthenticated|not signed in|login
  required|authentication|oauth|unauthorized)`) 捕获 `AuthenticationError`
  / `OAuth2` 等 concatenated 形式; FP risk 视为可接受 (两条分支都 SKIP,
  只 banner reason 不同)。
- `--scope working-tree`-only: 不带 `--base`, 否则 `git.mjs:resolveReviewTarget`
  会 short-circuit 到 branch diff 漏掉 working tree。
- Re-run 语义调整为 single-pass per execution convergence: Step 3.4 只在当前
  convergence 的第一次 Step 3 reviewer APPROVE 后跑一轮; gate REQUEST_CHANGES
  把 findings 喂回普通 Step 3 Executor/Reviewer 修复轮, 修好后由正常 reviewer
  APPROVE mint `exec`, 不再重复触发 adversarial self-loop。后续 downstream write
  清空 `completed_stages` 并从 `exec` replay 时才开始新的 convergence。
- Codex Stage 1 outside-sandbox 要求 (mirrors reviewer / scheduler 调用
  注解): Python invoker 写 tempfile, read-only sandbox 会拦截。
- R6 反馈内联修复: signal-race during Popen assignment
  (`pthread_sigmask` block window), cleanup unlink-only-after-restore-OK,
  adapter-spawn OSError 测试, auth regex parametrized 4 sub-cases。
- Meta-dogfood R3 修复: Step 3 reviewer APPROVE 不再直接 mint `exec` 或跳到
  Step 3.5; 两个 runtime 现在都先跑 Step 3.4, 只有 gate APPROVE / controlled
  SKIP 才 mint `exec`, gate REQUEST_CHANGES 则 withhold `exec` 并把 findings
  喂回下一轮 Step 3。`--stop-after before-polish` 语义同步为 gate APPROVE/SKIP
  之后、Step 3.5 之前停止。
- Meta-dogfood R3 cleanup 修复: `_run_with_drain` normal-exit 路径和 signal
  handler 都按 spawn-time cached pgid 做 best-effort process-group teardown,
  防止 stdio-closed descendant 在 fallback config restore/delete 后继续写
  `.review-loop/config.md`。新增 2 个 invoker regression tests + 6 个 lint
  contract guards 锁住该路径。
- Meta-dogfood R4 cleanup-failure 修复: fallback config restore/delete 失败
  不再被 stderr 吞掉后继续 APPROVE。`_cleanup()` 现在返回 failure detail,
  `_CLEANUP_DONE` 只在清理尝试结束后置位, cleanup 期间 best-effort 屏蔽
  SIGINT/SIGTERM/SIGHUP；任何无法证明 config 已恢复/删除的失败都会输出
  synthetic `adversarial-gate: REQUEST_CHANGES` + `[CRITICAL]` 并 exit 1,
  阻止 `exec` mint。额外 pin 住 plugin path 不会执行 fallback create-from-empty
  config 删除。新增 3 个 invoker regression tests + 5 个 lint guards。
- Meta-dogfood R5 adapter 修复: raw mode 现在把 stdout 最后一个 decoded JSON
  object 视为 authoritative final payload, 不再回退到较早 schema-shaped
  APPROVE object；top-level `findings` 必须存在且为 list, `next_steps` 也必须
  为 list。新增 4 个 adapter regression tests 覆盖 final malformed raw payload,
  missing findings (approve / needs-attention), 和 invalid next_steps type。
- Meta-dogfood R6 修复: umbrella `review-loop` skills 不再在 Step 3 reviewer
  APPROVE 后直接 mint `exec`; 它们现在显式进入 Step 3.4, 只有 gate
  APPROVE / controlled SKIP 才 mint。Fallback create-from-empty cleanup 也收窄
  为只删除 byte-exact Codex bootstrap config; 其它同窗口出现的 config 会保留并
  触发 blocking REQUEST_CHANGES。新增 1 个 invoker regression test + 4 个
  umbrella lint guards。
- Meta-dogfood R7 修复: `docs/protocol/session-file.md` 的 `exec` stage add event
  也改为 Step 3 reviewer APPROVE + Step 3.4 APPROVE / controlled SKIP 后才
  mint；raw adapter mode 不再忽略 earlier APPROVE 后面的 truncated final JSON
  object；pre-existing fallback config cleanup 只会覆盖 exact Codex bootstrap
  overwrite, 对其它同窗口 config 编辑保留并 blocking REQUEST_CHANGES。新增 1
  个 adapter regression test、1 个 invoker regression test、4 个 lint guards。
- Meta-dogfood R8 修复: adapter exit 2 (bad JSON/schema violation/truncated raw
  final payload) 不再被 invoker 转成 controlled SKIP；现在输出 synthetic
  REQUEST_CHANGES + `[CRITICAL]`, exit 1, 阻止 `exec` mint。新增 1 个
  end-to-end invoker regression test, 并把旧 adapter-exit-2 diagnostic test
  改为 blocking 断言。
- Meta-dogfood R9 修复: plugin/fallback producer 非零退出但 stdout 非空时,
  invoker 先把 stdout 交给 adapter 校验, 只有空 stdout 才按 auth/runtime
  SKIP 分类；adapter hand-rolled 校验补齐 cached `review-output.schema.json`
  约束 (required `summary`, `additionalProperties: false`, non-empty strings,
  `next_steps` item, bool-not-number/integer)。新增 8 个 adapter regression
  tests、1 个 invoker regression test、4 个 lint guards。
- Meta-dogfood R10 修复: `runtime-timeout` 和 `drain-incomplete` 不再在
  producer stdout 已捕获时直接 controlled SKIP；清理进程组后若 stdout 非空,
  invoker 输出 synthetic REQUEST_CHANGES, 只允许空 stdout 的 timeout/drain
  failure SKIP。新增 2 个 invoker regression tests、2 个 lint guards。
- Meta-dogfood R11 修复: raw adapter mode 不再忽略最后一个 decoded JSON object
  后面的非空白尾巴；earlier APPROVE 后若跟着 final array、`null` 或 text-only
  tail 都 exit 2, 由 invoker 转 blocking REQUEST_CHANGES。新增 3 个 adapter
  regression tests、1 个 lint guard。
- Meta-dogfood R12 修复: adapter launch OSError 只有 producer stdout 为空时
  才是 controlled `runtime-error` SKIP；若 stdout 已捕获但 adapter 无法启动,
  invoker 输出 synthetic REQUEST_CHANGES, 阻止未校验 payload mint `exec`。
  新增 1 个 invoker regression test、1 个 lint guard。
- Meta-dogfood R13 修复: raw adapter mode 不再把 truncated final array/wrapper
  里的内嵌 schema-shaped object 当作 top-level final payload；`[{...}` 和
  `{"result": {...}` 这类容器截断输出 exit 2, 由 invoker 转 blocking
  REQUEST_CHANGES。新增 2 个 adapter regression tests、1 个 lint guard。
- Meta-dogfood R14 修复: plugin path dispatch 在 `--json` 和 focus text 之间
  插入 `--` sentinel, 防止以 `--base` / `--scope` 开头的 focus text 被
  companion 当成选项并覆盖固定 `--scope working-tree` target。新增 1 个
  invoker dry-run regression test、1 个 lint guard。
- Meta-dogfood R15 修复: adapter JSON decode 在 plugin-json 和 raw mode 都用
  duplicate-key detector, 重复 key 直接 exit 2, 防止 Python last-value-wins
  覆盖 blocking `findings` / `verdict` 后错误 APPROVE。新增 2 个 adapter
  regression tests、1 个 lint guard。
- Meta-dogfood R16 修复: plugin-json envelope 不再信任 companion 已经
  `JSON.parse` 折叠过的 `result`; 如果 `rawOutput` 或 `codex.stdout` 存在,
  adapter 会用 duplicate-key-aware raw parser 重新解析原始 reviewer stdout 后
  再验证。新增 1 个 adapter regression test、2 个 lint guards。
- Meta-dogfood R17 修复: invoker drain reader exception 不再被吞掉后当作完整
  stdout。reader exception + 非空 stdout 输出 synthetic REQUEST_CHANGES,
  空 stdout 才允许 controlled `runtime-error` SKIP。新增 2 个 invoker
  regression tests、2 个 lint guards。
- Meta-dogfood R18 修复: raw adapter 不再把 malformed wrapper/member prefix
  后面的 inner schema object 当成 top-level verdict；未闭合 JSON container
  prefix 后的 `{schema}` 直接视为 nested candidate。新增 1 个 adapter
  regression test、2 个 lint guards。
- Meta-dogfood R19 修复: invoker 不再只信 adapter exit code。adapter exit 0/1
  必须带对应 `adversarial-gate` verdict banner；缺失或不匹配时输出 synthetic
  REQUEST_CHANGES。新增 1 个 invoker regression test、2 个 lint guards。
- Meta-dogfood R20 修复: producer 非零退出但 stdout 是合法 APPROVE 时不再通过
  gate；invoker 会先让 adapter 校验 stdout, 但 adapter APPROVE + producer
  nonzero 现在输出 synthetic REQUEST_CHANGES。新增 1 个 invoker regression
  test、2 个 lint guards。
- Lint contracts 新增 62 个 terminal-gate guards, version-pin needles bump 4
  处。Plugin v2.7.6 → v2.7.7。

## 2026-05-10

### v2.7.6 — protocol↔LEARNING fast-replay alignment

- Aligns `docs/protocol/session-file.md` and `docs/protocol/execution.md` with
  `L-review-loop-simplifier-prose-replay-precedent`: eligible Step 3.5.4 /
  Step 3.6 prose/comment/metadata-only writes can use reviewer-only
  fast-replay instead of forcing Executor re-dispatch, while code writes,
  lint-pinned changes, lint-baseline changes, security writes, accepted drift,
  and baseline backfills still clear `completed_stages` and replay from `exec`.
- Defines the conservative state machine explicitly: Step 3.5.4 fast-replay
  APPROVE preserves existing stages but does not mint `polish`; Step 3.5.6
  mints `polish` only after the full Step 3.5 invocation finishes cleanly with
  either no writes or only eligible writes already approved by reviewer-only
  fast-replay; Step 3.6 fast-replay APPROVE mints `docs`; fast-replay
  REQUEST_CHANGES fails closed to normal replay from `exec`.
- Mirrors the execution wording into both runtime skill surfaces
  (`skills/execute/SKILL.md` and `.agents/skills/execute/SKILL.md`) and adds
  `reviewer_only_fast_replay_consistent` lint coverage via
  `tests/skills/contracts/assertion-mapping.json`.
- Plugin v2.7.5 → v2.7.6. Lint baseline 369 → **370 PASS / 0 FAIL** (+1);
  `python3 -m unittest tests.run_skill_lint_test` 34/34 PASS.

### v2.7.5 — Codex marketplace plugin surface (visible in `/plugins`, parallel to Claude install)

- Goal: bring the Codex install/enable experience to compass parity. Before v2.7.5,
  `codex plugin marketplace add NYTC69/review-loop` registered a marketplace entry but no
  plugin surfaced in `/plugins` — fresh Codex sessions could not see review-loop and fell
  back to the legacy `~/.codex/skills/review-loop/SKILL.md` wrapper. Compass works because
  it ships `.agents/plugins/marketplace.json` plus a `plugins/compass` symlink; review-loop
  shipped neither.
- **`.agents/plugins/marketplace.json`** — new Codex marketplace manifest mirroring
  compass's pattern. Lists review-loop with `installation: AVAILABLE` /
  `authentication: ON_INSTALL` policy and source `{ source: "local", path: "./plugins/review-loop" }`.
  Marketplace name `review-loop-marketplace` matches the existing `.claude-plugin/marketplace.json`
  name so users see one consistent marketplace identifier across both runtimes.
- **`plugins/review-loop` symlink → `..`** — tracked in git as a real symlink (mode `120000`).
  Resolves the marketplace manifest's `./plugins/review-loop` path back to the repo root,
  letting Codex cache the plugin contents at
  `~/.codex/plugins/cache/review-loop-marketplace/review-loop/2.7.5/`.
- **Verified end-to-end**: with the new manifest in place,
  `codex exec -c 'plugins."review-loop@review-loop-marketplace".enabled=true' "list skills"`
  surfaces all four Stage 1 skills (`review-loop`, `review-loop:plan`, `review-loop:execute`,
  `review-loop:guide`) — confirming a fresh Codex session that enables the plugin via
  `/plugins` will get the same surface.
- **Docs**: new `docs/install-codex.md` covering prerequisites, `marketplace add` →
  `/plugins` enable flow, natural-language triggers (Codex 0.130 has no
  `plugin install`/`enable` CLI subcommand and does not recognise `/review-loop:*` slash
  commands), verification, and the Claude-vs-Codex plugin-surface boundary table.
  README's `## Codex Stage 1` section gains an `### Install in Codex CLI` subsection
  pointing at the new doc; `CLAUDE.md` gains a `### Codex marketplace surface` block
  documenting the three required files for future maintenance.
- **Lint contract +9** (`tests/skills/contracts/review-loop.json`):
  `plugin_version_pinned_codex_plugin_json`,
  `codex_marketplace_manifest_name`, `codex_marketplace_manifest_plugin_entry`,
  `codex_marketplace_manifest_source_local`, `codex_marketplace_manifest_source_path`,
  `codex_marketplace_manifest_installation_available`,
  `codex_install_doc_present`, `codex_install_doc_referenced_from_readme`,
  `codex_marketplace_manifest_referenced_in_claude_md`. Three existing `plugin_version_pinned_*`
  needles bumped `"2.7.4"` → `"2.7.5"` in lockstep with `.claude-plugin/plugin.json` and
  `.claude-plugin/marketplace.json` (`metadata.version` + `plugins[0].version`).
- Plugin v2.7.4 → v2.7.5. Lint baseline 360 → **369 PASS / 0 FAIL** (+9).
  `python3 -m unittest discover -s tests -p '*_test.py'` 187/187 PASS.

### v2.7.4 — Banner-parity polish-tier lint-mirror bundle

- v2.7.3 banner parity 的 polish-tier follow-up（drift audit gap-closure session `8e3393e9-ff1b-4c34-ae0f-4a7943abc593`，源 `.compass/results/2026-05-10_v273-banner-parity-followup-gaps.json`）：新增 **8 条** 每行 `kind: contains` lint records 静态守护 umbrella startup banner 在两个 runtime 的字段，并把 3 条已有 `plugin_version_pinned_*` needles 与版本号 lockstep 升至 `"2.7.4"`。封堵 v2.7.3 留下的不对称——Claude 侧 0 条 per-line records，Codex 侧仍有 5 行（top border / work-item / problem / mode / historical-context template）silent 未守护。
- **Claude umbrella +3**（target `skills/review-loop/SKILL.md:217-225`）：`claude_umbrella_startup_banner_section_header_declared`（`── review-loop: Starting ──` ASCII border）/ `claude_umbrella_startup_banner_reviewer_label_declared`（`Reviewer: {codex | subagent} ({reviewer_model})`，沿用 Claude 侧 `reviewer` 配置 key）/ `claude_umbrella_startup_banner_soft_limit_label_declared`（`Soft limit: {soft_limit_plan} (plan) / {soft_limit_exec} (exec)`）。
- **Codex umbrella +5**（target `.agents/skills/review-loop/SKILL.md:73-110`）：`codex_umbrella_startup_banner_top_border_declared`（同 `── review-loop: Starting ──` ASCII border，跨 runtime 共享 needle 但锚定到不同 path）/ `codex_umbrella_startup_banner_work_item_label_declared`（`Work item: {title}`）/ `codex_umbrella_startup_banner_problem_label_declared`（`Problem: {problem_description}`）/ `codex_umbrella_startup_banner_mode_label_declared`（`Mode: {interactive | handsfree}`）/ `codex_umbrella_startup_banner_historical_context_row_template_declared`（`Historical context: {N} relevant memories loaded`，可选行模板）。
- **版本号 lockstep +0/3**（target `.claude-plugin/`）：`plugin_version_pinned_plugin_json` / `plugin_version_pinned_marketplace_metadata` / `plugin_version_pinned_marketplace_plugins_first` needles 由 `"2.7.3"` 升至 `"2.7.4"`，与 `plugin.json:.version` + `marketplace.json:.metadata.version` / `.plugins[0].version` 同步。
- Plugin v2.7.3 → v2.7.4（parity-only patch tier；无 reviewer 派发或 protocol 行为变更）。Lint baseline 352 → **360 PASS / 0 FAIL**（+8）。
- BACKLOG P3 "v2.7.3 banner-parity follow-up gaps" 关闭。

### v2.7.3 — Codex umbrella startup-banner parity (post-v2.7.2 drift audit)

- 镜像 Claude umbrella `skills/review-loop/SKILL.md:218-225` 的 `── review-loop: Starting ──` 启动 banner 到 Codex umbrella `.agents/skills/review-loop/SKILL.md`：在 `## Runtime Identity` 和 `## Completed Agent Cleanup` 之间新增 `## Startup Banner` 节，5 行固定字段（work item / problem / reviewer backend / mode / soft-limit）+ 1 行条件 `Historical context`，跨运行时 UX parity 修复（drift audit `.compass/results/2026-05-10_cross-runtime-skill-drift-audit.json` `drift-finding-2-startup-banner`）。`Reviewer backend` 行使用 backend-appropriate label（`claude-cli ({reviewer_model | judgment_model | claude-sonnet-4-6})` vs `codex (review_loop_reviewer / {codex_reviewer_model})`），不复用 Claude 的 `reviewer` 配置 key 因为 Codex Stage 1 不用它选 backend。
- 同 banner 节内文字化历史上下文委托关系（companion #1，drift audit `drift-finding-1-historical-context`）：明确 Codex umbrella 不内联跑 Step 1.6，由 `.agents/skills/plan/SKILL.md` Step 1.6 负责 historical-context 拉取，resume-dedup 保证 end-to-end 1 fetch/session — 防止未来审计再次误判为 drift。
- 在 `skills/execute/SKILL.md` 与 `.agents/skills/execute/SKILL.md` 的 "On gate pass" item 2 后追加 Delivery Summary 中文 rendering 规则（companion #2，drift audit `drift-finding-3-delivery-summary-zhcn-shared-gap`）：把 `docs/protocol/execution.md §Step 4` 已有的 SSOT 规则显式写入两个 SKILL body，使其可被 lint 静态守护。文本两边 byte-identical，单条 needle 跨两个 record 复用。
- 新增 7 条 `kind: contains` lint records 到 `tests/skills/contracts/review-loop.json`：4 条 banner（section / reviewer-backend label / soft-limit label / print-once rule）+ 1 条 companion #1 委托说明 + 2 条 companion #2 中文 rule（每个 SKILL body 各 1）。3 条现有 `plugin_version_pinned_*` records 更新为 `"2.7.3"`。
- Plugin v2.7.2 → v2.7.3（parity-only patch tier；无 reviewer 派发或 protocol 行为变更）。Lint baseline 345 → 352 PASS / 0 FAIL，`tests/review_verification_test.py` 57/57 不变。
- BACKLOG P3 "Codex umbrella startup-banner parity" 关闭。

## 2026-05-09

### v2.7.2

- v2.7.1 wire-scheduler 交付的 polish-tier 跟进 bundle（BACKLOG P3，session `1e6530e5-9b67-4e20-9266-775110854938`）：新增 **48 条** lint 静态守护 + 显式文档化 1 个 best-effort smoke 已知 flake（`review-loop.regression.smoke.claude`），全部为 strict-expansion，零 review-loop 行为变更。
- **Item (a)** plugin 版本一致性 lint（+3）：`plugin_version_pinned_plugin_json` / `plugin_version_pinned_marketplace_metadata` / `plugin_version_pinned_marketplace_plugins_first` — 锚定 `.claude-plugin/plugin.json:.version` 与 `marketplace.json:.metadata.version` / `.plugins[0].version` 同步为 `"2.7.2"`，未来任意一处单独漂移会立即 FAIL，避免再发生 v2.7.1 cache miss 类故障。
- **Item (b)** runtime 双路标签 + reviewer-output 文件名模板（+9 = 3 SKILL × 3 needle）：在 `.agents/skills/{review-loop,plan,execute}/SKILL.md` 三处 `Parallel Reviewer Fan-Out (N>1)` 子节绑定 `runtime: "codex"` 与 `runtime: "claude_code"` 文案，以及两行 concat needle `per-job stdout is written to\n\`.review-loop/tmp/{session_id}-reviewer-output.{job_id}.txt\`.` 唯一锚定 runtime-split 出现位置（同模板在 cleanup 段重复出现，单行 contains 无法区分）。
- **Item (c)** Edit C precedence 规则（+12 = 3 SKILL × 4 needle）：trigger（多行 `\`error\` field is non-null, or \`timed_out\` is true, or\n  \`returncode\` is non-zero` — 文本在 `or` 后换行 + 2 空格缩进，单行 needle count=0）/ classification（`classify as a **command-execution failure**`）/ precedence-tail（`diagnostic fields take precedence over stream-json parse outcome.`）/ skip-parse（`Do not attempt to parse \`stdout\` for that entry`）。
- **Item (d)** Edit D ENOENT 清理纪律 + policy 子句（+9 = 3 SKILL × 3 needle）：scheduler-half（`Per-job prompt files are scheduler-owned and may already be unlinked`）/ orchestrator failure-type（`non-ENOENT failure to delete them`）/ 多行 policy clauses（`should be logged as a warning in \`## Review History\` but must not block\nthe round verdict.` — 单行 `must not block the round verdict` 因换行 count=0，多行是唯一稳定形式）。
- **Item (e)** `parsed_verdict` / `parsed_issues` "best-effort metadata only" caveat（+4 = 1 source + 3 mirrors）：源端 `scripts/review_verification.py:12-17` 模块 docstring 锚 `Stream-json parsing here is intentionally a *best-effort* duplicate of`；3 个 SKILL 镜像锚 `parsed_verdict\` / \`parsed_issues\` are best-effort metadata only`。
- **Item (f)** `_load_jobs` 10 字段 schema list（+10）：在 `scripts/review_verification.py` 中分别守护 `entry["session_id"]` / `entry["job_id"]` / `entry.get("runtime", "codex")` / `entry.get("prompt_text", "")` / `entry.get("reviewer_model", "")` / `entry.get("timeout_secs", 300.0)` / `entry.get("conflict_keys")` / `entry.get("capacity_keys")` / `entry.get("extra_argv")` / `entry.get("worktree")` 字面量；任意字段重命名 / 默认值漂移会立即 FAIL。
- **Item (g)** protocol forward-pointer anchor（+1）：`docs/protocol/planning.md` § Reviewer dispatch forward-pointer 句 `Parallel Reviewer Fan-Out (N>1)\` subsection in each` 与三个 SKILL 已守护字符串绑定，protocol → SKILL 链接保活。
- **Item (h)** smoke `review-loop.regression.smoke.claude` 文档化（plan Option B + 保留 Option A 的扩展）：plan 原 Option A 假设 root cause 是 renderer heading drift；执行阶段经实测 fixture artifact 与 `meta.json` 后定位到真实 root cause 是 `claude -p` 在 `setup.timeout_seconds: 600` 预算内无法 converge 完整 review-loop end-to-end，runner 退到 synthetic v2.6.0 fixture 作 best-effort fallback，导致 3 项 mode-any/mode-all assertion 同时失败（不止 plan 假设的 heading drift 一项）。**Option B**：新增 `tests/skills/smoke/README.md`，明确将本 case 列入 known-flaky `best_effort` 名单，并解释 root cause + 后续路径（提高 timeout 或迁移到非真 LLM smoke harness）；本变更满足 plan acceptance criterion `either fix or document`。**Option A 保留为无害扩展**：在 `tests/skills/contracts/assertion-mapping.json` 新增 smoke assertion `execution_round_recorded_parenthetical_review_only_form` 锚 `### Round 1 (Execution / review-only)` 并加入 `execution_round_recorded` mode-any group 第 5 个成员；当未来 timeout 预算允许真 run 产出该 heading 时，该 member 会让此条 mode-any 自动 PASS。`reviewer_round_1_recorded` group 经核对未受同种 heading drift 影响，保持原状。
- **Lint baseline**：297 PASS / 0 FAIL → **345 PASS / 0 FAIL**（+48）。`tests/review_verification_test.py` 57 case 全 PASS 不变。
- **JSON 完整性**：`plugin.json` / `marketplace.json` / `tests/skills/contracts/review-loop.json` / `tests/skills/contracts/assertion-mapping.json` 全部 `json.load` 通过。
- BACKLOG P3 v2.7.1 polish-tier follow-ups bundle (8 items) 关闭。

### v2.7.1

- 将 v2.7.0 引入的 conflict-aware parallel CR scheduler (`scripts/review_verification.py`) 接入 Codex Stage 1 三个 reviewer-dispatch site：`.agents/skills/{review-loop,plan,execute}/SKILL.md` 各新增一节 `Parallel Reviewer Fan-Out (N>1)`，明确 N=1 走原 `claude -p` 单次 shell-out 路径不变（argv/stdin/模型解析/临时文件生命周期 byte-identical），N>1 走 `python3 scripts/review_verification.py --jobs <path> --output <path>` 单次外部 fan-out。
- 文档化 jobs.json schema（`session_id`/`job_id`/`runtime`/`prompt_text`/`reviewer_model`/`timeout_secs`/`conflict_keys`/`capacity_keys`/`extra_argv`/`worktree`，由 `scripts/review_verification.py` `_load_jobs` 决定）；明确 `prompt_text` 由 orchestrator 内联到 jobs.json，scheduler 自己渲染 `.review-loop/tmp/{session_id}-reviewer-prompt.{job_id}.txt` 并以 file-FD handoff 喂 stdin（避免 large-prompt deadlock）。
- 明确 orchestrator 是 verdict 提取与 schema 校验的唯一权威：每个 `<results.json>` 条目的 `stdout` 字段按 `docs/protocol/reviewer-output.md` shared schema 解析；scheduler 自己的 `parsed_verdict` / `parsed_issues` 仅作 metadata，per `scripts/review_verification.py:12-17`。
- `docs/protocol/planning.md` §Reviewer dispatch 的 forward pointer 由 "wiring lands in a follow-up" 改为指向上述三个具体 anchor，protocol→skill 链接保留，debt marker 解除。
- 新增 9 条 lint 断言（`codex_parallel_reviewer_fanout_anchor_*` / `codex_parallel_reviewer_scheduler_invocation_*` / `codex_parallel_reviewer_perjob_prompt_path_*`，3 needle × 3 file，inline `kind: contains`）静态守护新 prose；lint baseline 由 288 PASS / 0 FAIL 扩展到 297 PASS / 0 FAIL（无 FAIL）。
- AC narrowing 复述：本轮 wiring 仅作用于 Codex Stage 1。Claude/plugin-side `skills/{review-loop,plan,execute}/SKILL.md` 的 reviewer dispatch 是 in-process Agent-tool 调用，不走 subprocess，无法外部包装；不在本次改动范围。
- BACKLOG P2[1] follow-up "wire scheduler into Codex Stage 1 reviewer dispatch (3 sites)" 关闭。

## 2026-05-08

### v2.7.0

- 引入 `scripts/review_verification.py` — stdlib-only **conflict-aware parallel CR scheduler**（716 行），将单次 reviewer dispatch 扩展为 N 路并行 fan-out 能力。两套正交机制：(1) **二元锁** `conflict_keys`（仅 codebase invariants — `prompt_file:{session_id}:{job_id}` 与可选 `worktree:{path}`，**不含 `cli_rate:*`**）确保两个共享真实资源的 job 互斥；(2) **容量计数器** `capacity_keys`（`cli_rate:claude` / `cli_rate:codex`）opt-in 节流。默认 `Scheduler(max_parallel=4, capacity_limits=None)` 下 5 个同 runtime 的 Codex Stage 1 job 并发跑满 worker pool（peak concurrency = 4），不会被 rate-limit 串行化（解决 R1 默认 `cli_rate:*` 误锁问题）。
- `_run_one` 走 **file-FD handoff**（Approach A）：先把 prompt 写入 `.review-loop/tmp/{session_id}-reviewer-prompt.{job_id}.txt`，再以 `open(prompt_path, "rb")` 打开传给 `Popen(stdin=prompt_fp)` — 而非 `stdin=PIPE` + parent-side write loop（避免 large-prompt deadlock）。`os.killpg(os.getpgid(proc.pid), …)` POSIX session-isolation；SIGKILL 后 `proc.wait(timeout=5.0)` 防 D-state 挂起；`finally:` 始终 close FD + `os.unlink` 临时文件。
- **快照一次（snapshot-once）finalization** 保证 late-drain immutability：reader thread 写入 worker-frame `collections.deque`，`JobResult.stdout_bytes` 在 finalization 时取一次快照后即与 deque 解耦。`ImmutabilityOfFinishedJobsLateDrainTest` 用 `threading.Event` gate 真实驱动 `_run_one` 端到端验证。
- **Reviewer-output schema 严格解析**（`_parse_stream_json_result` + `_validate_reviewer_output_schema`）：verdict 仅接受 `APPROVE`/`REQUEST_CHANGES`；强制 `### Strengths` 出现；Issue 列表 strip 前导 `- ` 后才匹配 `[CRITICAL]`/`[MINOR]`；未支持的 severity（`[MAJOR]`/`[HIGH]`/...）直接 `schema_violation:invalid_severity` 拒绝；六类 verdict/issues 一致性违反全部命名 discriminator（`approve_with_critical` / `request_changes_without_issues` / `request_changes_minor_only` / `issues_prose_placeholder` / `issues_empty_body` / `invalid_severity`）。
- 调度可靠性 hardening：`Scheduler.submit` 在 `ex.submit` 抛异常时回滚 `_claim`（防 binary-lock 永久泄露）；reader thread 异常以 `[reader_error: ...]` 哨兵附加到 buffer 而非 silent swallow；`prompt_fp.close()` 异常处理拓宽到 `Exception`。
- **CLI front door**：`--jobs` / `--max-parallel` (默认 2) / `--default-timeout` (默认 300) / `--output` / `--text` / `--fail-on-any` / `--capacity key=N`（可重复）/ `--tmp-dir`。Exit codes: 0 clean / 1 fail-on-any-nonzero / 2 argv error / 3 scheduler-invariant violation。
- **AC #2 narrowing**：本轮 fan-out 是 **Codex Stage 1 only** 能力（包装 3 个 `claude -p` shell-out site：`.agents/skills/{review-loop:378, plan:224, execute:342}`）。Claude-side 是 in-process Agent tool，不走 subprocess 不可外部包装；spawn follow-up `BACKLOG.md` P2 跟踪 orchestrator wiring。
- 测试：57 cases / 16 test classes（mocked subprocess via `unittest.mock.patch.object`，全部 offline）— 涵盖 timeout drain / returncode propagation / immutability double-record + late-drain / 默认 conflict_keys 不含 `cli_rate:*` / parallel fan-out peak `==4` / capacity throttle `==1` / binary-lock conflict / build-argv 模型解析 (`reviewer_model > judgment_model > claude-sonnet-4-6`) / `StdinDeliveryTest`（4 子测固化 C4：file-like、basename、内容字节、非 PIPE、cleanup） / 11 个 schema 一致性 case / `output_file_missing` + `output_file_unreadable` claude_code 路径 / `worker_exception` 传播 + 锁释放。Lint baseline **288 PASS / 0 FAIL** 保持；ruff 清；mypy 清；bandit 仅 LOW 已 noqa；smoke `exit 0`（2 pre-existing FAIL 与本次代码无关）。
- 文档：`docs/protocol/planning.md` §Reviewer dispatch 加 forward-pointer note，`CLAUDE.md` Codex Stage 1 Notes 加 1 bullet 指向 scheduler，`BACKLOG.md` P2[1] 标 in-progress 并 spawn follow-up "wire scheduler into Codex Stage 1 reviewer dispatch (3 sites)"。
- 计划 4 轮 + 执行 3 轮 codex/gpt-5.5 reviewer 迭代（session `f1c0fa2f-2371-46d8-92cd-d02302b174b2`）：plan R1 → R4 APPROVE（fix `cli_rate:*` default + wrapper anchors + late-drain test gap + R3 risk reframing + C3 contract citation 修正 + AC narrowing + C4 stdin gap + session_id/tmp_dir 显式化）；execute R1 → R3 APPROVE（fix LateDrain test theater + ParallelFanOut bypass + parser schema laxity + unknown severity 拒绝 + issues_empty_body direct case）；polish 综合修复 4 critical 测试 + 4 高优 hardening + 4 simplifier 抽取。Final-boss BACKLOG P2 [1] 完成。
- Plugin v2.6.33 → **v2.7.0** milestone bump（不是 patch — 引入新公共 `scripts/` library 接口，是显著能力扩展）。

### v2.6.33

- Delivery Summary language pinned to 中文 (Simplified Chinese) at the protocol SSOT (`docs/protocol/execution.md` §Step 4 — Delivery #2 / #3). Section headings, prose, and prose-style field values render in 中文; ASCII tokens (file paths, identifiers, SHAs, CLI flags, model names, status enums such as `APPROVE` / `CRITICAL`) stay in their original form. Rule is runtime-agnostic — both Claude Code and Codex Stage 1 inherit via existing "Per `docs/protocol/execution.md` §Step 4 — Delivery" references in `skills/review-loop/SKILL.md`, `skills/execute/SKILL.md`, and `.agents/skills/execute/SKILL.md` (no per-runtime mirror to avoid double-maintenance). The `docs_file` appended copy preserves the same 中文 rendering as the terminal summary. Lint baseline 288 case-level PASS / 0 FAIL preserved.

### v2.6.32

- B3 (`tool_use_min_count`) tightened from `min: 0` (vacuous-pass) to `min: 1` (real-catch) on 7 truncating smoke fixtures via per-fixture `setup.timeout_seconds` bumps. Branch B (linear scale-up) selected after live single-fixture re-measurement at v2.6.31: `execute.session-resume.smoke.claude` failed at 180s (returncode -15 / status skip) and passed at 240s (`status: pass`, 1 Agent event with `subagent_type: general-purpose`). Locked tier values: NEAR_DISPATCH ×3 → 240s (session-resume, stop-after-before-security, stop-after-polish); IN_DOC_RECON ×3 → 360s (from-plan, review-only, stop-after-before-polish); full-pipeline → 600s (review-loop.regression). Each fixture's B3 override flipped `min: 0 → 1` and `_comment` refreshed to `min: 1 enforced at <Ns> per ADR-4` atomically with the timeout bump in the same Edit. `plan.fresh.smoke.claude` is unchanged (control fixture; already passes B3 with implicit shared `min: 1`). `tests/skills/contracts/assertion-mapping.json` shared default unchanged (AC-5). Recorded as ADR-4 (extends ADR-2; ADR-2 not mutated, append-only). The pass/fail criterion under which Branch B was locked is `meta.status == "pass"` AND ≥1 Agent event with `subagent_type: general-purpose`, NOT literal `returncode == 0`: under `execution_policy: best_effort` the runner is by-design permitted to return SIGTERM at the timeout cap (`returncode == -15`) while still stamping `meta.status="pass"` if assertions hold on the captured partial event stream (the `timed_out_with_passing_state` gate at `scripts/run-skill-smoke` line 987). 240s/360s/600s values are extrapolated from the spike's event-rate model and validated empirically only at the NEAR_DISPATCH tier (single-probe scoping per HANDOFF Codex-hang practice); IN_DOC_RECON 360s and full-pipeline 600s remain best-guess until a future re-measurement falsifies them. Worst-case CI wall time approximately 41 minutes per Branch B.
- Closes BACKLOG P3-2 (B3 truncation tightening) — see ADR-4.

### v2.6.31

- `scripts/replay_sessions.py` error-paths hardening — sub-scope (a), genuine plan-locked contract change. `scan_file` now narrowly catches `OSError` (covers `PermissionError`, `FileNotFoundError` race-vs-glob, `IsADirectoryError`, transient FS) at the `read_text` + `stat` call site, writes one stderr line `replay_sessions: unreadable file: <path>: <reason>`, and returns `None`. `build_report` skips `None` records and surfaces the count under a new fourth summary key `summary["unreadable_files"]`. `main` adds a distinct exit code `3` (after `--exit-zero` short-circuit, before anomaly exit-1) so I/O failures aren't conflated with anomaly-detected exit `1`. `render_text` summary footer appends `unreadable=N`. Locked by new `UnreadableFileTest` class with 6 in-process methods using `unittest.mock.patch.object(Path, "read_text", autospec=True, side_effect=...)` plus a `_selective_read_text` helper: exit-3 alone, exit-3 outranks exit-1 (Q2 pin), `--exit-zero` suppresses exit-3 (Q3 pin), unreadable files skipped from `report["files"]` (Q4 pin), stderr line format + glob-sort order (AC-3 pin), `FileNotFoundError` race falls through `OSError` catch (AC-1 enumeration pin). Three pre-existing summary-shape assertions updated explicitly (key list, empty-directory dict + length). Test count 75 → 81. Lint baseline 288 case-level PASS / 0 FAIL preserved. No downstream consumer impact: only `tests/replay_sessions_test.py` references `summary` keys / exit codes; no CI / smoke / docs / contract consumers.
- Closes BACKLOG P3 (`scripts/replay_sessions.py` error-paths sub-scope (a)) — completing the silent-failure-hunter HIGH follow-up filed during v2.6.25 polish (sub-scope (b) shipped in v2.6.30).

### v2.6.30

- 8 new tests close 2 P3 backlog items in a bundled delivery (per v2.6.28 controlled-deviation precedent — pure-test, mutually independent, no shared mutation surface): `RunParserHelperContractTest` (1 method, P3 [3b] — `tests/replay_sessions_test.py::run_parser` helper hardening: replaces silent `parsed = None` JSONDecodeError fallback with `AssertionError` carrying subprocess stdout/stderr/returncode, so a parser regression surfaces a clean failure at the assertion site instead of a confusing downstream `TypeError`); `SecondTierCoverageTest` extended with 4 methods (P3 [4] gaps 1, 2 negative + positive, 5 — `bt` quoted regex branch isolated; secondary regex `BARE_REVIEW_LOOP_RE` left-boundary current behavior pinned (negative + positive); `render_text` `>50`-char path-truncation branch); `KindContainsTest` extended with 3 methods (P3 [4] gaps 3, 4 — case-sensitivity invariant pin (uppercase needle matches uppercase, fails on lowercase); empty-needle rejected at contract-load time by `require_fields`). `test_glob_is_single_level_not_recursive` augmented with positive existence assertion (Gap 6). No script-under-test, contract-loader, or lint contract JSON edits. Test count 67 → 75. Lint baseline 288 case-level PASS / 0 FAIL preserved.
- Closes BACKLOG P3 [3b] (`run_parser` helper hardening) and P3 [4] (six third-tier coverage gaps).

### v2.6.28

- 10 new tests close 2 P3 backlog items: `KindContainsTest` (3 methods, isolates `kind: contains` lint mechanic from integration smoke) and `SecondTierCoverageTest` (7 methods covering 6 gaps — gap 1 split into sq + dq quote branches; plus secondary-regex right-boundary, errors=replace UTF-8 decode, *.md non-recursive glob, anomaly_values set-dedup, --text rendering pinning). No script-under-test changes. Test count 57 → 67.
- Closes BACKLOG P3 (KindContainsTest unit class + second-tier replay_sessions coverage).

## 2026-05-07

### v2.6.26

- 15 new tests in `tests/replay_sessions_test.py` close 7 MEDIUM coverage gaps from pr-test-analyzer's v2.6.25 quality-polish pass — `--root` non-directory / non-existent exit-code-2 path, multi-file aggregation, empty-directory contract, same-value-multi-line counts, `anomaly_sites` line-number fidelity, JSON `sort_keys` / per-file `mtime` ISO 8601 invariants, plus in-process `ScanLineUnitTest` and `BuildReportUnitTest` covering `scan_line` / `build_report` directly. No parser change. Test count 14 → 29.
- Closes BACKLOG P3 (replay_sessions test plumbing-edge gaps).

## 2026-05-07

- review-loop v2.6.25: new `scripts/replay_sessions.py` — stdlib-only post-hoc audit channel that walks `.review-loop/sessions/*.md`, enumerates every `subagent_type` value per file, and flags `review-loop:*` occurrences as anomalies. Uses an anchored primary regex (`\bsubagent_type:`) plus a closed-set bare-form secondary regex over the 12 known agent names, with span-overlap dedup so a single occurrence isn't double-counted. Emits JSON by default (`--text` for a human table); exit 1 on anomaly, 0 otherwise (`--exit-zero` overrides). Complements the existing static lint contract for `SKILL.md` / protocol-doc files. Backed by 14 unittest cases (4 acceptance + 7 corpus-grounded with verbatim file:line citations + 1 dedup + 2 CLI).
- Closes BACKLOG P2 (session-replay parser).

## 2026-05-07

- review-loop v2.6.24: per-site `contains` companion assertions for 6 codex `pattern_requires_adjacent` stop-and-surface anchors in `tests/skills/contracts/review-loop.json`. Mirrors the existing `codex_execute_git_diff_failure_present`/`_lock_release` template across plan/SKILL.md and execute/SKILL.md so any future removal of an anchor needle FAILs lint instead of silently passing.
- Lint baseline 272 → 278 case-level PASS / 0 FAIL; unit tests 28/28 OK.
- Closes BACKLOG P3 (per-site contains companion for 6 stop-and-surface anchors). Claude side remains out-of-scope per the v2.6.23 mapping (no Claude analogue; SKILLs delegate to `docs/protocol/planning.md §Reviewer dispatch`).

## 2026-04-23

- review-loop: Codex Stage 1 now follows the same downstream `exec -> polish -> docs -> security -> delivery` lifecycle as Claude Code instead of silently stopping at `exec`.
- Protocol docs, repo skills, plugin mirrors, README, and guide surfaces were aligned on the widened delivery gate, clean stop points, and the real `quality_focus` / `skip_quality_polish` semantics.
- Contract and smoke coverage were expanded for Codex reviewer routes, review-only routing, `skip_quality_polish`, and the missing `before-polish` / `before-security` stop seams.
- Delivery hygiene tightened: plugin metadata bumped to `2.6.18`, stale developer docs were refreshed, and `.gitignore` gained the security-preflight pattern coverage defined in `docs/protocol/execution.md`.

# Review Loop — Project Config
# Place this file at: .review-loop/config.md
# All fields are optional and shown commented out; uncomment only the keys you change. A `# key: value` line shows
# the default unless its note says otherwise (auto_commit has none: see its note). The review_focus, quality_focus
# and review_style lines are examples; their default is empty.

# Roles, vendors and models come from the operator profile: the one you name, else
# ~/.config/review-loop/paired-session.json (example: paired_session/paired-session-config.example.json); role and
# vendor keys in the workspace .review-loop/paired-session.json are refused.
# reviewer_model / executor_model here are not applied (a warning when set to anything other than "" or inherit);
# models come from the operator profile.
# Operator profile vendors: codex, claude, and the optional gemini (Antigravity CLI agy, gemini_bin, default agy) for
# author_vendor / reviewer_vendor / gate_vendor, with that role's *_model required (macOS only); see README.md (Configuration).
# Profile key extra_writable_roots (paired-session.json or --config, not this file; default []): absolute paths of existing
# directories outside the run directory that the Codex author and the Codex reviewer-type roles (reviewer, shadow, gate,
# stage reviewers, probes) may also write, and that every Claude role's Bash sandbox allows (allowWrite; native Windows has
# no Claude Bash sandbox), for build caches outside the repository, e.g.
# "extra_writable_roots": ["/Users/me/.cargo"]. Those roles already write the workspace and their own $TMPDIR. A relative,
# missing or non-directory path, or one inside or containing the run directory, is refused at start; the list is fixed at
# run start, so each root must stay in place until the run ends.
# Profile key host_tests (paired-session.json or --config, not this file; default "auto"; --host-tests): "auto" lets the
# coordinator run your configured test command on the host, outside the role sandboxes, when a role would approve a tree
# without a passing run, a gate repair is about to be reviewed or the final tree has no passing run before the security review; "only" makes it the only runner; "off" keeps the pre-3.30.0 behaviour. Profile key
# host_test_max_load (operator --config only): wait while the one-minute load average is above this number.
# Profile key gate_recheck (paired-session.json or --config, not this file; default "on"; --gate-recheck): after a gate
# FAIL, when the review of the repair passes, the gate's model checks its failed items once; "off" skips that turn.
# Entry for fresh `/review-loop <work item>` (Claude) or the review-loop skill (Codex); default paired-session from v2.10.0.
# "paired-session" (exact values only: since v2.13.0 "legacy" is refused, and anything else is warned about and treated as absent).
# Fresh work, an existing plan (as the work item) and review-only requests (run --review-only) are routed; a legacy
# session resume is refused. Absent key = paired-session (the default entry). Codex honors this key the same way.
# The legacy workflow was removed in v2.13.0 (routing) and v2.13.1 (/review-loop:legacy, :plan, :execute
# and its files deleted).
# entry: paired-session

# soft_limit_plan: 3            # Maps to --max-plan-rounds
# soft_limit_exec: 3            # Maps to --max-exec-rounds, the pre-gate cap
# At an EXEC limit the coordinator adds up to two rounds while each closes the earlier blockers (--auto-exec-rounds 0-2,
# "auto_exec_rounds" in the paired-session JSON profile; default 2, frozen at creation). auto_split_rounds is off by
# default; switched on, the run delivers with open problems.
# See paired_session/README.md, Acceptance, rejection and round limits.
# auto_commit: false            # review-only runs (/review-loop on existing code, code-quality-loop): false keeps the
                                # accepted change uncommitted (with lifecycle on: normally one local commit at accept, never a push);
                                # lifecycle off stops after the gate; acceptance returns the uncommitted tree;
                                # main pipeline: not applied (true prints a warning; the operator profile decides)
# docs_file: CHANGELOG.md       # --docs-file; entry only when the file exists; "" skips it
# handsfree: false              # true: a stage A question fails the entry; reject/withdraw-findings are never run

# Project-specific review priorities (--review-focus), frozen at run start, for the reviewer, the shadow and the gate.
# review_focus: |
#   - Security: XSS, CSRF, input sanitization, auth state handling
#   - Accessibility: WCAG compliance, keyboard navigation, screen reader
#   - UX edge cases: loading states, empty states, error states

# What the POLISH-Q specialists prioritize (--quality-focus).
# quality_focus: "strict clippy lints, skip comment analysis"

# Tone and rules for every review role (--review-style).
# review_style: "be terse, flag 80-char violations as CRITICAL"

# true skips the POLISH-Q specialists and the quality writers; docs and security still run.
# skip_quality_polish: false

# Removed with the legacy workflow (no effect if set): reviewer, judgment_model, cheap_model, codex_reviewer_backend,
# codex_reviewer_model, codex_executor_model, commit_message_prefix, cross_vendor_review,
# adversarial_gate_skip_paths, context_persist_threshold.

# `--lifecycle-mode off` is the supported stop-after-gate route: PLAN -> EXEC -> GATE -> DONE (acceptance pending). The operator then handles FINISH, POLISH-Q, docs, security review and merging. Accept never commits on this route: it hands back the uncommitted tree. New runs default to `on` (the full lifecycle); CLI, operator/workspace profiles and Python entry points may select `off`, and saved off runs resume, accept, reject, note and abort normally.

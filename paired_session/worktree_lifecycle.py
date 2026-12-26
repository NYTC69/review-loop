"""Worktree lifecycle W (ADR-11, docs/e2e-6): activation preconditions, receipts and stage routing."""
import json
from pathlib import Path

try:
    from paired_session import docs_policy, lifecycle_spine, review_report
except ModuleNotFoundError:
    import docs_policy
    import lifecycle_spine
    import review_report

FORMAT = 'worktree'
DOCS_HOLD_PARTS = {*docs_policy.PROTECTED_PARTS, '.claude-plugin', '.codex-plugin', 'plugin.json', 'marketplace.json'}
LANGUAGE_AGENTS = {'.go': 'go-reviewer', '.rs': 'rust-reviewer', '.py': 'python-reviewer',
                   **dict.fromkeys(('.ts', '.tsx', '.js', '.jsx', '.html', '.vue', '.svelte'),
                                   'frontend-security-reviewer')}
QUALITY_AGENTS = ('code-reviewer', 'silent-failure-hunter')
REPORT_ONLY_AGENTS = ('pr-test-analyzer', 'python-reviewer')   # only a report run (review-pr) dispatches these
SEVERITY = {'CRITICAL': 'CRITICAL', 'HIGH': 'MAJOR', 'MAJOR': 'MAJOR', 'MEDIUM': 'MAJOR', 'SECURITY': 'SECURITY',
            'MINOR': 'MINOR', 'LOW': 'MINOR'}   # doc 1 taxonomy: MEDIUM maps to MAJOR, unknown labels HOLD; WI-GATE1 S3: a
                                                # MAJOR blocks only with a blocking category and reachability (category_blocks)
PROFILE_KEYS = ('docs_file', 'docs_allowlist', 'skip_quality_polish',   # E-4: operator-only
                'auto_commit', 'external_delivery')


def refuse_waivers(args):
    """D-4/E-4: lifecycle keys come from the CLI or an operator profile, never an author-writable one."""
    if (keys := getattr(args, 'workspace_lifecycle_keys', None)) and getattr(args, 'action', 'run') in (
            'run', 'resume'):   # abort/status/note/accept/reject never read these keys
        raise ValueError('worktree lifecycle refuses lifecycle keys from a workspace profile: ' + ', '.join(keys) +
                         '; set them on the command line or in an operator --config')


def initial(item_uuid, parent):
    return {**lifecycle_spine.initial(item_uuid, parent), 'format': FORMAT}


def is_worktree(state):
    life = state.get('lifecycle')
    return isinstance(life, dict) and life.get('format') == FORMAT


def refuse_saved(state, args):
    """Only W-format state resumes on the real path; fake, legacy and pre-lifecycle states stay refused."""
    if not is_worktree(state):
        if 'on' in (state.get('config', {}).get('lifecycle_mode'), getattr(args, 'lifecycle_mode', None)):
            raise ValueError('saved lifecycle run cannot resume: it is not a worktree-lifecycle run')
        return
    refuse_waivers(args)   # also on reject/accept/note, whose lifecycle_mode comes from the saved config
    # v3.7.0: a recorded claude_author_override or probe_skip_override (saved by an earlier release) is ignored


def reviewed_turns(turns):
    """The last error-free EXEC reviewer and gate turns; their snapshot_before is the tree they inspected."""
    return tuple(next((turn for turn in reversed(turns)
                       if turn.get('role') == role and turn.get('phase') == 'EXEC' and not turn.get('error')
                       and not turn.get('gate_recheck')), {})
                 for role in ('reviewer', 'gate'))


def stage_request(life, role):
    """Spine request for the current stage; attempts in one epoch get distinct, replay-stable IDs."""
    attempt = sum(row['stage'] == life['stage'] and row['epoch'] == life['epoch'] for row in life['receipts'])
    request = {key: life[key] for key in ('item_uuid', 'stage', 'epoch', 'candidate_oid', 'parent')}
    request.update(request_id=f"w-{life['stage']}-{life['epoch']}-{attempt}", role=role)
    return request


def after_finish(life, receipt):
    """W router: a READY FINISH that changed the tree opens a new EXEC convergence, else POLISH-Q."""
    if receipt['status'] != 'READY':
        return life
    if receipt['output_oid'] != life['candidate_oid']:
        return {**life, 'stage': 'EXEC', 'epoch': life['epoch'] + 1, 'candidate_oid': None}
    return {**life, 'stage': 'POLISH-Q'}


def finish_prompt(plan, test_command, reserved, review_only=False, host_only=False):
    subject, label = (('The change described by the review scope below', 'Review scope (no plan was approved)') if review_only
                      else ('The approved plan below', 'Approved plan'))   # LG1-b
    return ('Role: finisher, fresh. Phase: FINISH.\n'
            f'{subject} is implemented and has passed review in this worktree. Check that it is '
            'ready to deliver: '
            + (f'the coordinator runs the test command ({test_command}), so do not run it; fix only defects inside the ' if host_only
               else f'run the test command ({test_command}) and fix only defects inside the ') +
            f'{"review scope" if review_only else "approved plan"} that block delivery. Do not commit, stage, push or change branches, refs or the index. Do not '
            f'expand the scope, edit outside the workspace or edit run state or review files. {reserved} '
            'Do not load review-loop skills and do not invoke or wait for '
            'another model. Answer READY when nothing needed changing or your fixes are complete; answer HOLD '
            'only when a decision is missing or the environment cannot recover, with the reason. Return only '
            'JSON matching the supplied schema.\n\n'
            f'{label}:\n' + plan)


def writer_prompt(writer, body, paths, test_command, reserved, host_only=False):
    """D09 §2: the POLISH-Q writer passes. The simplifier inlines agents/code-simplifier.md; the test writer only
    consolidates the changed tests (CQL Step 3, narrowed: no new tests for uncovered logic)."""
    if writer == 'simplifier':
        head, task = 'Role: simplifier, fresh. Phase: POLISH-Q.\n', (
            body + '\n\nSimplify only the changed code in these paths, preserving its behavior: ' + ', '.join(paths) + '. ')
    else:
        head, task = 'Role: test consolidator, fresh. Phase: POLISH-Q.\n', (
            'Consolidate the changed test files only: ' + ', '.join(paths) + '. Keep every test case and every assertion: '
            'you may merge duplicated setup, share helpers and make the test comments clear, but never delete, skip or '
            'fold away a distinct test, and keep the number of test functions (a lower count is rolled back). Do not add '
            'tests for uncovered logic. ')
    run = (f'The coordinator runs the test command ({test_command}); do not run it. ' if host_only
           else f'You may run the test command ({test_command}). ')
    return (head + 'The change in this worktree has passed review. ' + task + run +
            'Do not commit, stage, push or change branches, refs or the index. Do not edit outside the workspace or edit '
            f'run state or review files. {reserved} Do not load review-loop skills and do not invoke or wait for another '
            'model. Answer READY when your edits are complete or nothing needed changing; answer HOLD only when a '
            'decision is missing or the environment cannot recover, with the reason. Return only JSON matching the '
            'supplied schema.')


def docs_prompt(docs_file, allowlist, run_id, workitem, missing=None):
    return ('Role: docs writer, fresh. Phase: DOCS.\n'
            'The reviewed change in this worktree is ready for delivery. Bring the documentation in line with it: '
            'update docs that describe changed behavior, APIs or logic. Documentation paths you may write: ' +
            (', '.join(allowlist) or 'none') +
            '. Any other write (a comment or code fix) is rolled back and recorded; name a stale comment in your answer '
            'body instead. Agent, skill, protocol, config, manifest and Git files and symlinks are refused. ' +
            (f'Add one entry for run {run_id} to {docs_file} with the work item and the changes, '
             'replacing an earlier entry for this run. Do not state test, check, review or security results unless '
             'you ran or read them yourself in this turn and can name them; final review, security and commit facts '
             'belong to the delivery report, not the docs. ' if docs_file else '') +
            (f'This repository has no {missing}: do not create a changelog and write no changelog entry. ' if missing else '') +
            'Write only facts supported by the diff, the worktree, a command you ran or results you read yourself in this turn; never claim '
            'tests, checks or results that were not observed. '
            'Do not commit, stage, push or change branches, refs or the index. Do not edit outside the workspace or '
            'edit run state or review files. Do not load review-loop skills and do not invoke or wait for another '
            'model. Answer READY when the docs are consistent; answer HOLD only when a decision is missing or the '
            'environment cannot recover. Return only JSON matching the supplied schema.\n\nWork item:\n' + workitem)


def manifest_delta(before, after):
    """The sorted paths whose manifest value differs between two path->value maps: added, removed or changed."""
    return sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))


def docs_denied(path, value):
    """The DOCS HOLD set (doc 6): protected names at any depth, docs/protocol, and any symlink write."""
    parts = tuple(part.casefold() for part in path.split('/'))
    return str(value).startswith('link:') or bool(DOCS_HOLD_PARTS & set(parts)) or parts[:2] == ('docs', 'protocol')


REPORT_ASPECTS = ('code', 'errors', 'comments', 'types', 'tests')   # LG2-b1: legacy review-pr's aspect names
TYPE_SUFFIXES = ('.ts', '.tsx', '.py', '.rs', '.go', '.java', '.kt', '.swift')
COMMENT_MARKERS = ('#', '//', '/*', '*', '"""', "'''", '<!--', '--')


def report_specialists(paths, aspects=REPORT_ASPECTS, comment_lines=False):
    """LG2-b1 (review-pr-port.md §2.4): a report run's specialists. Language reviewers by suffix always run; the
    aspects select code-reviewer, silent-failure-hunter and pr-test-analyzer, and the two report-only analyzers:
    comment-analyzer when a changed path is docs-like or the change touches comment lines, type-design-analyzer when
    a changed path has a type-bearing suffix (deterministic, no model judgment)."""
    languages = sorted({LANGUAGE_AGENTS[ext] for ext in (Path(path).suffix for path in paths) if ext in LANGUAGE_AGENTS})
    docs_like = any(path.endswith('.md') or path.startswith('docs/') or '/docs/' in path for path in paths)
    chosen = {'code': 'code-reviewer', 'errors': 'silent-failure-hunter', 'tests': 'pr-test-analyzer',
              'comments': 'comment-analyzer' if docs_like or comment_lines else None,
              'types': 'type-design-analyzer' if any(Path(path).suffix in TYPE_SUFFIXES for path in paths) else None}
    return (*languages, *(chosen[aspect] for aspect in REPORT_ASPECTS if aspect in aspects and chosen[aspect]))


def touches_comment_lines(diff_text):
    """True when an added or removed line of a unified diff is a comment line (by its leading marker)."""
    return any(line[:1] in '+-' and not line.startswith(('+++', '---')) and line[1:].lstrip().startswith(COMMENT_MARKERS)
               for line in diff_text.splitlines())


QUALITY_WRITERS = {'both': ('simplifier', 'test-writer'), 'simplify': ('simplifier',), 'tests': ('test-writer',), 'off': ()}
WRITER_HINT = '`--quality-writers both` enables the simplifier and test consolidation (about +10 invocations)'
DOC_SUFFIXES, CONFIG_SUFFIXES = ('.md', '.rst', '.adoc', '.txt'), ('.json', '.toml', '.yaml', '.yml', '.ini', '.cfg', '.conf', '.lock', '.xml', '.env')


def is_test_path(path):
    """D09 §3: a test file by its directory (tests/, __tests__/, spec/) or name (test_x.py, x_test.go, x.test.ts, x.spec.js)."""
    parts = path.lower().split('/')
    return (any(part in ('test', 'tests', '__tests__', 'spec', 'specs') for part in parts[:-1]) or parts[-1].startswith('test_')
            or any(parts[-1].rsplit('.', 1)[0].endswith(mark) for mark in ('_test', '.test', '_spec', '.spec')))


def is_code_path(path):
    """D09 §3 small-change count: code = not docs, tests, config or dot files (binary is left out by the caller)."""
    lower = path.lower()
    return not (is_test_path(path) or lower.endswith(DOC_SUFFIXES + CONFIG_SUFFIXES) or lower.startswith('docs/')
                or '/docs/' in lower or lower.rsplit('/', 1)[-1].startswith('.'))


def advisory_report_line(state):
    """ADVFIX: the advisory fix round's one delivery-report line: ran (N of M addressed) / skipped (reason) / off."""
    record = state.get('advisory_fix') or {}
    if not state['config'].get('advisory_fix_round'):
        return '- 非阻塞修复轮（advisory fix round）：未开启'
    if record.get('state') != 'ran':
        return f"- 非阻塞修复轮（advisory fix round）：已跳过（{record.get('reason', '未到达')}）"
    status = {row['id']: row.get('status') for row in state['finding_ledger']}
    done = sum(status.get(finding_id) != 'open' for finding_id in record['findings'])
    return f"- 非阻塞修复轮（advisory fix round）：已运行（{len(record['findings'])} 条中 {done} 条已处理）"


def writer_report_lines(state):
    """D09 §4: one delivery-report line per writer, or the hint when the writers are off."""
    config, marker = state['config'], state['lifecycle'].get('quality_writers') or {}
    if (config.get('quality_writers') or 'off') == 'off' and not config.get('skip_quality_polish'):
        return ['- 质量 writer：未开启；' + WRITER_HINT]
    lines = []
    for name in QUALITY_WRITERS['both']:
        row = marker.get(name) or {'state': '未执行'}
        reason = row['state'].split(':', 1)[1] if row['state'].startswith('skipped:') else None
        lines.append(f'- 质量 writer {name}：' + (f"已跳过（{reason}{'，' + row['detail'] if row.get('detail') else ''}）"
                                                  if reason else row['state']))
    if rounds := state.get('writer_replay_rounds'):   # D09 F3: the replay's own rounds, outside --max-exec-rounds
        lines.append(f"- 质量 writer 回放：{rounds.get('used') or '进行中'} 轮（单独计数，不占 --max-exec-rounds）")
    return lines


def specialists(paths):
    """A delivery or review-only run's specialists: language reviewers for the changed paths, then the code reviewers."""
    languages = sorted({LANGUAGE_AGENTS[ext] for ext in (Path(path).suffix for path in paths) if ext in LANGUAGE_AGENTS}
                       - set(REPORT_ONLY_AGENTS))
    return (*languages, *QUALITY_AGENTS)


def normalized_findings(name, findings, label=None):
    rows = []
    for finding in findings:
        severity = SEVERITY.get(str(finding.get('severity', '')).upper())
        if severity is None:
            raise RuntimeError(f'{label or "specialist " + name} returned an unknown severity: {finding.get("severity")!r}')
        rows.append({**finding, 'severity': severity})
    return rows


def agent_body(raw):
    """The agent body without its YAML front matter, as legacy review-loop inlines it."""
    text = raw.decode('utf-8')
    if text.startswith('---\n') and '\n---\n' in text[4:]:
        text = text[4:].split('\n---\n', 1)[1]
    return text.strip()


DECISION_HEADING = '## 不阻塞、需要你决定'
POST_GATE_DECIDE = ('correctness', 'data-loss', 'money')   # WI-POSTGATE Q4: money joins correctness and data loss


def post_gate_class(row, review_only, blocks):
    """WI-POSTGATE (v3.17.0): how an open POLISH-Q specialist row or DOCS docs-reviewer row counts after the gate. It is
    computed on every read, so a saved state follows it without a ledger rewrite. `blocks`: the row blocks by severity and
    category and is inside its pass's delta. Returns 'security' (a blocking security row: the SECURITY reviewer owns it and
    only SECURITY blocks on it), 'decide' (a blocking correctness, data-loss or money row, or one without a category: listed
    for the owner's decision, never a blocker), 'report' (any other row: BACKLOG), or None: another row, or a POLISH-Q row of
    a --review-only run, which keeps its fix leg (owner Q1)."""
    if row.get('status') != 'open':
        return None
    if retired := row.get('retired'):   # a dropped role's row of an earlier release: fixed class, never a blocker
        return retired
    if row.get('phase') == 'POLISH-Q' and str(row.get('owner_role') or '').startswith('specialist:'):
        if review_only:
            return None
    elif not (row.get('phase') == 'DOCS' and row.get('source') == 'docs-reviewer'):
        return None
    if not blocks:
        return 'report'
    if row.get('security') is True or row.get('category') == 'security' or str(row.get('severity')).upper() == 'SECURITY':
        return 'security'
    return 'decide' if 'category' not in row or row['category'] in POST_GATE_DECIDE else 'report'


RETIRED_OWNERS = tuple('specialist:' + name for name in REPORT_ONLY_AGENTS)


def is_retired_row(row):
    """An open row of a role a delivery or review-only run no longer dispatches (saved by an earlier release)."""
    return row.get('status') == 'open' and (row.get('owner_role') in RETIRED_OWNERS
                                            or (row.get('source') == 'docs-reviewer' and row.get('phase') == 'DOCS'))


def retired_class(row, blocks):
    """The class a retired row keeps: 'decide' when it would have blocked on correctness, data loss, security or money
    (or without a category), else 'report'."""
    decides = row.get('security') is True or 'category' not in row or row['category'] in (*POST_GATE_DECIDE, 'security')
    return 'decide' if blocks and decides else 'report'


def owner_decision_lines(state, classes):
    """WI-POSTGATE F: the lines of `## 不阻塞、需要你决定`: the 'decide' rows (classes: finding id -> post_gate_class),
    risk-first."""
    rows = review_report.risk_first([row for row in state['finding_ledger'] if classes.get(row['id']) == 'decide'])
    lines = []
    for row in rows:
        label = review_report.SPLIT_RISKS.get(row.get('category'))
        lines.append(f"- {f'**{label}** ' if label else ''}{row['id']} [{row['severity']}"
                     + (f", {row['category']}" if row.get('category') else '')
                     + f"; {str(row.get('owner_role') or row.get('source')).replace('specialist:', 'specialist ')}, {row.get('phase')}] "
                     + f"{row.get('file') or '-'}: {' '.join(str(row.get('summary', '')).split())}")
    return lines


def delivery_report(state, run_id, workitem, delivery, decisions=()):
    """The Chinese delivery report (doc 6): stage outcomes, SECURITY, delivery and totals, never secrets. WI-POSTGATE F:
    `decisions` (owner_decision_lines) follow the 结论 line as `## 不阻塞、需要你决定`."""
    life = state['lifecycle']
    last = {row['stage']: row for row in life['receipts']}
    security = last.get('SECURITY', {})
    preflight, review = security.get('preflight') or {}, security.get('review') or {}
    content_hit_count = len({(row['rule'], row['path'], row['line'])
                             for row in preflight.get('preexisting_findings') or []
                             if row.get('line') is not None and not row.get('removed')})
    open_ids = [row['id'] for row in state['finding_ledger'] if row.get('status') == 'open']
    minutes = (state.get('completed_at') or state['started_at']) - state['started_at']
    title = next((line.lstrip('# ').strip() for line in workitem.splitlines() if line.strip()), '')
    lines = ['# 交付报告（worktree lifecycle）', '',
             f'- 运行：`{run_id}`；工作项：{title}',
             f"- 结论：已接受（ACCEPTED），{state.get('accepted_at', '')}",
             *(['', DECISION_HEADING, *decisions, '', '## 详情'] if decisions else []),
             ('- 交付：auto_commit 开启，本地提交 `' + str(delivery.get('commit')) + '`（父提交 `' + str(delivery.get('head'))
              + '`），未推送。' if delivery.get('auto_commit') else
              f"- 交付：auto_commit 已跳过（{delivery['commit_skipped']}），没有改动任何 ref 或 index。" if delivery.get('commit_skipped')
              else '- 交付：auto_commit 关闭，没有改动任何 ref 或 index。'),
             *(['- auto_commit 一并提交的未跟踪文件：' + '、'.join(delivery['committed_untracked'])]
               if delivery.get('committed_untracked') else []),   # FIELD-25 gate MINOR
             *(['- 未提交的文件（请自行提交）：' + '、'.join(rows)] if (rows := (state.get('acceptance') or {}).get('uncommitted')) else []),   # FIELD-25
             *([f"- review-only：review base `{state['config']['review_base']}`，开始时 HEAD `{state['review_only']['head_at_start']}`；"
                f"审查的已有提交：{', '.join(delivery.get('reviewed_commits') or []) or '无（只有未提交的改动）'}"]
               if state.get('review_only') else []),
             '- 外部交付（push、PR、merge）：未执行（D8）。',
             '- 各阶段（最后一条 receipt）：' + '；'.join(
                 f"{stage} {row.get('status')}/{row.get('route', '-')}（epoch {row.get('epoch')}）"
                 for stage, row in last.items()),
             f"- SECURITY：敏感路径 {len(security.get('sensitive_paths') or [])} 个；preflight {preflight.get('status')}，"
             f"扫描 {preflight.get('scanned_files')} 个文件；安全评审 {review.get('status')}；"
             f"已提交且未改动：敏感路径 {sum(not row.get('removed') for row in security.get('preexisting_sensitive_paths') or [])} 个，"
             f"内容命中 {content_hit_count} 条，"
             f"因大小未扫描 {len(preflight.get('skipped_preexisting_files') or [])} 个文件"
             + (f"；另有 {preflight['preexisting_truncated']} 条已有命中未列出" if preflight.get('preexisting_truncated') else ''),
             *(['- SECURITY 窄修复环（WI-POSTGATE）：' + '；'.join(   # E: who fixed which findings, and how it ended
                 f"第 {row['loop']} 轮 {'作者' if row['by'] == 'author' else '操作者'}修复 {'、'.join(row['finding_ids']) or '-'}，"
                 + {'passed': 'SECURITY 通过', 'held': 'SECURITY 仍 HOLD', 'unchanged': '树未改变'}.get(row.get('outcome'), str(row.get('outcome')))
                 for row in life['security_fix_history'])] if life.get('security_fix_history') else []),
             *writer_report_lines(state),   # D09 C1-a
             advisory_report_line(state),   # ADVFIX
             f"- 未关闭的发现：{len(open_ids)} 条" + (f"（{', '.join(open_ids)}）" if open_ids else ''),
             f"- 用量：调用 {state.get('invocations_used')} 次，epoch {life.get('epoch')}，用时约 {minutes / 60:.0f} 分钟", '']
    if written := state.get('ignored_config_written'):   # F3: outside the review snapshot, so no reviewer saw them
        lines += ['## Ignored executable-config files written by the author', '',
                  '被 git 忽略、不在审查快照里的可执行配置文件（编辑器任务、MCP、shell hook 等）；在任何工具运行它们之前先检查：',
                  *(f'- `{name}`' for name in written), '']
    return '\n'.join(lines)


def owned_ledger(owned):
    if not owned:
        return ''
    return (f'Open finding ledger ({len(owned)} open, owned by you): give each a prior_findings disposition '
            '(fixed, withdrawn or still_open) with evidence from the current tree, and do not repeat these '
            'findings in full_review.\n' + ''.join(f"- {row['id']}: [severity={row['severity']}] {row['summary']}\n" for row in owned))


DELIVERY_SPECIALIST_SCOPE = (
    '\nScope of this pass: report only problems in correctness, data loss, security or money, whatever their severity, a '
    'MINOR one included. Leave out style, naming, comments, missing tests and ideas for a refactoring. This scope overrides '
    'the agent body, the shared severity guidance and the operator quality guidance wherever they ask for other findings.\n')


def specialist_prompt(name, body, test_command, owned, protocol, change='the uncommitted change in this worktree',
                      *, test_instruction=None):
    ledger = owned_ledger(owned)
    if test_instruction is None:
        test_instruction = (f'Run this test command exactly as written in one Bash call: {test_command}' if test_command else
                            'No test command is configured for this review: do not run tests; mark any claim that needs a test run as '
                            'unverified.')
    return (body + '\n\n'
            f'Role: specialist {name}, fresh. Phase: POLISH-Q.\n'
            'You are a report-only quality specialist. Review only the changed paths of '
            f'{change}, with the instructions above. Do not modify any file. Report '
            'every finding in full_review using only the schema severities: report HIGH and MEDIUM as MAJOR and LOW '
            'as MINOR; a CRITICAL or MAJOR finding blocks delivery only with a blocking category (correctness, '
            'data-loss, security, money; say how normal use reaches it); everything else is category other and goes to '
            'the BACKLOG.\n'
            'Read a long file in line ranges (a few hundred lines per read), the changed hunks of delta.patch first and '
            'then the code they depend on; when a tool output is truncated, read the remaining range instead of '
            'stopping or answering HOLD.\n' + protocol + '\n' +
            test_instruction + '\n' + ledger +
            'Return only JSON matching the supplied schema.')


def latest_review_fields(row: dict) -> dict:
    """Select the latest reviewer evidence after the finding opened, if any."""
    for entry in reversed(row.get('status_history', [])[1:]):
        if (entry.get('status') in ('still_open', 'reopened') and entry.get('evidence')
                and entry.get('actor') not in ('operator', 'coordinator')):
            return {'latest_review': {'round': entry['round'], 'evidence': entry['evidence']}}
    return {}


def delivered_findings(source, rows):
    """The delivered review for an author repair turn (same shape as the gate's)."""
    fields = ('id', 'severity', 'file', 'summary', 'failure_scenario')
    findings = [{**{key: row.get(key, '') for key in fields}, **latest_review_fields(row),
                 **({'body': row.get('body', '')} if row.get('source') == 'adversarial-gate' else {})}   # the item in full
                for row in rows]
    return json.dumps({'source': source, 'status': 'REVISE', 'findings': findings}, ensure_ascii=False)

"""LG2-b1: review-report.md of a report run, rendered from the run state and the findings ledger (never model-written).

Sections follow review-pr-port.md §2.5: one per ledger severity (CRITICAL -> Critical, SECURITY -> Security,
MAJOR -> Important, MINOR -> Suggestions), each finding with its role, file and phase; the pinned review inputs;
the roles that ran with their tool-use counts and the stages that did not complete; whether tests ran; and a fixed
Recommended Actions list. "Strengths" is not invented: the ledger has none. REPORT-DEDUPE: similar reports from several
roles (same file, severity and security flag, near-duplicate summary) share one row with every id and role, labelled as
similar reports (not claimed to be one issue); every other report's summary stays listed below it. The two deterministic
credential scanners share one line for an identical path, line and rule, even across severity sections. A section heading
counts the ledger findings listed in it: each id once (an aggregate secret-scan finding shown as one line per hit too), and
a credential both scanners report once. The HOLD reason on the Status line is provider text: one line, credentials
redacted, table pipes escaped, bounded.
"""
import re
from collections import Counter
from pathlib import Path
from typing import Optional

try:
    from paired_session import known_failures
    from paired_session import leak_scan
except ModuleNotFoundError:
    import known_failures
    import leak_scan

SECTIONS = (('CRITICAL', 'Critical'), ('SECURITY', 'Security'), ('MAJOR', 'Important'), ('MINOR', 'Suggestions'))
# FIELD-26: as WL normalizes specialist severities (HIGH/MEDIUM -> MAJOR, LOW -> MINOR); the EXEC reviewer and the gate keep
# theirs in the ledger. Anything else goes to "Other", so no open finding is dropped.
ALIASES = {'HIGH': 'MAJOR', 'MEDIUM': 'MAJOR', 'LOW': 'MINOR'}
ROLE_NAMES = {'persistent-reviewer': 'EXEC reviewer', 'fresh-shadow': 'shadow', 'adversarial-gate': 'gate',
              'security-reviewer': 'security reviewer', 'security-preflight': 'security preflight'}
RECOMMENDED = ('Fix every Critical and Security finding first.', 'Then fix the Important findings.',
               'Re-run review-pr on the updated change.')


STOP = frozenset({'the', 'and', 'but', 'not', 'for', 'its', 'this', 'that', 'with', 'are', 'was', 'has', 'only', 'own', 'any',
                   'all', 'under', 'from', 'into', 'than', 'then', 'there', 'which', 'what', 'does', 'new', 'still', 'also', 'even'})


def _words(text) -> set:
    """A summary's words for near-duplicate detection: lower case, without the [class: ...] label, ledger ids and stopwords."""
    text = re.sub(r'\bf\d{3,}\b', ' ', re.sub(r'\[class:[^\]]*\]', ' ', str(text).lower()))
    return {word for word in re.findall(r'[a-z0-9]+', text) if word not in STOP and (len(word) > 2 or word.isdigit())}


def _same_issue(a: set, b: set) -> bool:
    """Conservative: most of the shorter summary's words and a quarter of all words are shared (PR #6: the same issue
    scored >= 0.65 / 0.31 against its first report, the closest different issue 0.52 / 0.28)."""
    shared = len(a & b)
    return bool(a and b) and shared / min(len(a), len(b)) >= 0.6 and shared / len(a | b) >= 0.25


def _merged(rows: list) -> list:
    """REPORT-DEDUPE: one section's rows, grouped when several roles file similar reports: the same file, severity and
    security flag, and a summary close to the group's first row (never by chaining). Every id is kept; the ledger is not changed."""
    groups = []
    for row in rows:
        key, words = (row.get('file'), str(row.get('severity')).upper(), bool(row.get('security'))), _words(row.get('summary', ''))
        group = next((g for g in groups if g[0] == key and _same_issue(g[1], words)), None)
        group[2].append(row) if group else groups.append((key, words, [row]))
    return [group[2] for group in groups]


def _location(row: dict) -> str:
    """path:start[-end]; a finding without a line, or with line 0 (a gate's whole-file finding), shows the path alone."""
    path = row.get('file') or '-'
    start, end = row.get('line_start'), row.get('line_end')
    return f'{path}:{start}' + (f'-{end}' if end is not None and end != start else '') if start else path


def _explanation(row: dict, indent: str) -> list:
    text = str((row.get('body') if row.get('source') == 'adversarial-gate' else row.get('failure_scenario')) or '').strip()
    summary = str(row.get('summary', '')).strip()
    if row.get('source') == 'adversarial-gate':
        label = re.match(r'\[class:[^\]]*\]', text)
        if label and summary.startswith(label[0]):
            text = text[len(label[0]):].lstrip()
            summary = summary[len(label[0]):].lstrip()
    return [indent + line for line in text.splitlines()] if text and text != summary else []


def _credential_key(row: dict):
    """The two deterministic scanners' per-hit display formats: path, line and rule, never a credential value."""
    summary = str(row.get('summary', ''))
    if row.get('source') == 'secret-scan':
        match = re.fullmatch(r'the change adds a hardcoded credential at (.+):(\d+) \(([^()]+)\)', summary)
        return match.groups() if match else None
    if row.get('source') == 'security-preflight':
        match = re.fullmatch(r'\[class: secret\] (\S+) in (.+):(\d+)', summary)
        return (match[2], match[3], match[1]) if match else None
    return None


def _credential_rows(rows: list) -> list:
    """Expand aggregate scanner summaries into display rows, each still referring to the original ledger ID."""
    expanded = []
    prefix = 'the change adds a hardcoded credential at '
    for row in rows:
        summary = str(row.get('summary', ''))
        if row.get('source') != 'secret-scan' or not summary.startswith(prefix):
            expanded.append(row)
            continue
        text = summary[len(prefix):]
        hits = list(re.finditer(r'(?:^|, )(.+?):(\d+) \(([^()]+)\)(?=, |$)', text))
        if len(hits) <= 1:
            expanded.append(row)
            continue
        for hit in hits:
            path, line, rule = hit.groups()
            expanded.append({**row, 'file': f'{path}:{line}',
                             'summary': prefix + f'{path}:{line} ({rule})', 'aggregate_scan': True})
        tail = text[hits[-1].end():].lstrip(', ')
        if tail:
            expanded.append({**row, 'file': '', 'summary': 'Additional credentials in aggregate scan: ' + tail,
                             'aggregate_scan': True})
    return expanded


def _report_groups(rows: list) -> list:
    # Merge scanners before severity sections: preflight's Critical severity determines the section.
    rows = _credential_rows(rows)
    scans = {_credential_key(row): row for row in rows if row.get('source') == 'secret-scan' and _credential_key(row)}
    paired, consumed = {}, set()
    for row in rows:
        scan = scans.get(_credential_key(row)) if row.get('source') == 'security-preflight' else None
        if scan and (scan['id'], _credential_key(scan)) not in consumed:
            paired[row['id']] = scan
            consumed.add((scan['id'], _credential_key(scan)))
    groups = []
    for severity, _ in (*SECTIONS, ('OTHER', 'Other')):
        found = [row for row in rows if (row['id'], _credential_key(row)) not in consumed and _section(row) == severity]
        groups.extend((severity, [row, paired[row['id']]]) for row in found if row['id'] in paired)
        groups.extend((severity, group) for group in _merged([row for row in found if row['id'] not in paired]))
    return groups


def _same_credential(group: list) -> bool:
    return len(group) == 2 and _credential_key(group[0]) is not None and _credential_key(group[0]) == _credential_key(group[1])


def _line(group: list, section: str) -> str:
    """Every row keeps its own location and explanation, including in merged groups."""
    first, own = group[0], str(group[0].get('severity')).upper()
    roles = '; '.join(dict.fromkeys(f"{_role(row)}, {row.get('phase')}" for row in group))
    credential = _same_credential(group)
    more = (' (same credential, both sources)' if credential else
            f' ({len(group)} similar reports, each listed; they may still be separate issues)' if len(group) > 1 else '')
    if any(row.get('aggregate_scan') for row in group):
        more += ' (per-hit view of aggregate secret-scan finding)'
    lines = [f"- **{', '.join(row['id'] for row in group)}** [{roles}{'' if own == section else ', ' + own}] "
             f"`{_location(first)}`: {first.get('summary', '')}{more}"]
    lines += _explanation(first, '  ')
    for row in group[1:]:
        if not credential:
            location = f" `{_location(row)}`:" if row.get('line_start') else ''
            lines.append(f"  - {row['id']} [{_role(row)}, {row.get('phase')}]:{location} {row.get('summary', '')}")
        lines += _explanation(row, '    ' if not credential else '  ')
    return '\n'.join(lines)


def _role(row: dict) -> str:
    source = row.get('owner_role') or row.get('source') or 'unknown'
    return ROLE_NAMES.get(source, source.replace('specialist:', 'specialist '))


def _section(row: dict) -> str:
    severity = str(row.get('severity')).upper()
    return ALIASES.get(severity, severity if severity in dict(SECTIONS) else 'OTHER')


def gate_item_outcomes(state: dict) -> list:
    """How each item of the gate FAIL ended: the EXEC round in which it was fixed (None when it is not fixed) and what the
    recheck said (confirmed, reopened, added by the recheck, or did not run)."""
    ledger = {row.get('id'): row for row in state.get('finding_ledger') or []}
    recheck = state.get('gate_recheck') or {}
    results = recheck.get('results') or {} if recheck.get('status') == 'done' else {}
    authored = sorted((row.get('sequence') or 0, row.get('round')) for row in state.get('author_rounds') or []
                      if row.get('phase') == 'EXEC')
    outcomes = []
    for item in state.get('gate_fail_items') or []:
        row = ledger.get(item.get('id')) or {}
        status, fixed_round = row.get('status', 'open'), None
        if status == 'fixed':
            when = next((entry.get('round') or 0 for entry in reversed(row.get('status_history') or [])
                         if entry.get('status') == 'fixed'), 0)
            fixed_round = next((number for sequence, number in reversed(authored) if sequence < when), None)
        if item.get('added_by_recheck'):
            checked = 'added by the recheck'
        elif item.get('id') in results:
            checked = 'recheck confirmed' if results[item['id']].get('holds') else 'recheck reopened it'
        else:
            checked = 'recheck did not run'
        ended = (('fixed in EXEC round ' + str(fixed_round) if fixed_round is not None else 'fixed')
                 if status == 'fixed' else 'withdrawn by the operator' if status == 'withdrawn' else 'open')
        outcomes.append({'id': item.get('id'), 'status': status, 'round': fixed_round, 'recheck': checked,
                         'text': f'{ended}; {checked}'})
    return outcomes


def gate_item_lines(state) -> list:
    """The status lines of the gate FAIL items."""
    if not isinstance(state, dict):
        return []
    return [f"Gate item {row['id']}: {row['text']}" for row in gate_item_outcomes(state)]


def _gate_item_section(state: dict) -> list:
    """The delivery report's list of the gate FAIL items and what the recheck noted beside them."""
    rows = gate_item_outcomes(state)
    if not rows:
        return []
    words = {'recheck confirmed': '复查确认', 'recheck reopened it': '复查重新打开过', 'added by the recheck': '复查新增',
             'recheck did not run': '复查未运行'}
    lines = ['', '## 门审条目']
    for row in rows:
        ended = ((f"第 {row['round']} 轮 EXEC 修复" if row['round'] is not None else '已修复') if row['status'] == 'fixed'
                 else '操作者撤回' if row['status'] == 'withdrawn' else '未关闭')
        lines.append(f"- {row['id']}：{ended}；{words[row['recheck']]}")
    if observations := (state.get('gate_recheck') or {}).get('observations'):
        lines += ['', '复查的其它记录（不阻断）：', *('- ' + ' '.join(leak_scan.redact(str(text)).split()) for text in observations)]
    return lines


def _verdicts(state: dict) -> list:
    """The last EXEC round's reviewer, shadow and gate verdicts, the last POLISH-Q specialists' and every SECURITY review's."""
    life = state.get('lifecycle') or {}
    items = gate_item_outcomes(state)
    repaired = bool(items) and all(row['status'] == 'fixed' for row in items)
    polish = [receipt for receipt in life.get('receipts', []) if receipt.get('stage') == 'POLISH-Q']
    comparison = (state.get('exec_comparisons') or [{}])[-1]
    raw = (comparison.get('persistent') or {}).get('verdict')   # its turn's effective verdict, e.g. RF-5 APPROVE -> REVISE
    effective = next((row.get('effective_verdict') for row in state.get('review_verdicts', [])
                      if row.get('sequence') == comparison.get('review_sequence')), None)
    return [('EXEC reviewer', f'{raw} → {effective}' if raw and effective and effective != raw else raw),
            *(('specialist ' + str(turn.get('name')), turn.get('status')) for turn in (polish[-1:] or [{}])[0].get('specialist_turns') or []),
            ('shadow', (comparison.get('shadow') or {}).get('verdict')),
            ('gate', (lambda verdict: verdict + ' → 全部条目已修复' if repaired and verdict == 'FAIL' else verdict)(
                next((turn['effective_verdict'] for turn in state.get('turns', [])
                      if turn.get('role') == 'gate' and 'effective_verdict' in turn),
                     (comparison.get('gate') or {}).get('verdict')) or ('FAIL' if items else None))),
            *(('security reviewer', (receipt.get('review') or {}).get('status')) for receipt in life.get('receipts', [])
              if receipt.get('stage') == 'SECURITY')]


KNOWN_FAILURES_HEADING = '## 已接受的继承失败（known-failure）'
SPLIT_RISKS = {'data-loss': 'Data loss', 'security': 'Security', 'money': 'Money'}


def risk_first(rows: list) -> list:
    """Auto-split rows with data loss, security and money first (in that order), the rest after; ledger order within each."""
    order = list(SPLIT_RISKS)
    return sorted(rows, key=lambda row: order.index(row.get('category')) if row.get('category') in SPLIT_RISKS else len(order))


def open_backlog(state: dict) -> list:
    """The run-backlog rows still open: any ledger id a row stands for is open, or the ledger does not know it."""
    status = {row['id']: row.get('status') for row in state.get('finding_ledger') or []}
    return [row for row in state.get('backlog') or []
            if any(status.get(key, 'open') == 'open' for key in (row.get('id'), *row.get('ids', ())))]


def _other_open_lines(state: dict) -> list:
    """The open findings accept leaves out of BACKLOG.md, by source, one line each."""
    by_source = {}
    for row in open_backlog(state):
        if row.get('priority') != 'P1' and row['source'] != 'auto-split by rule':
            ids = ', '.join(filter(None, [row.get('id'), *row.get('ids', ())]))
            by_source.setdefault(row['source'], []).append(
                '- ' + ' '.join(filter(None, [ids, row['severity'], row['file']])) + ': ' + ' '.join(row['summary'].split()))
    lines = []
    for source, rows in by_source.items():
        lines += ['', f'### {source}', *rows]
    return ['', '## 其余未关闭的发现（按来源；不写入 BACKLOG.md）', *lines] if lines else []


def delivery_section(state: dict, waived_evidence: Optional[dict] = None) -> str:
    """L120: the legacy Step 4 summary fields for both accept routes' delivery-report.md: every ledger finding per severity
    with its final status, the PLAN/EXEC rounds, the verdicts and the token totals per vendor (usage.md has the detail).
    `waived_evidence`: per test-waiver ruling id, the passing evidence its tree has by now."""
    lines = ['## 发现（按严重度，最终状态）']
    for severity, title in (*SECTIONS, ('OTHER', 'Other')):
        found = [row for row in state.get('finding_ledger', []) if _section(row) == severity]
        statuses = Counter(row.get('status') for row in found)
        open_ids = [row['id'] for row in found if row.get('status') == 'open']
        if found or severity != 'OTHER':
            lines.append(f'- {title}：{len(found)} 条' + ('（' + '，'.join(f'{s} {n}' for s, n in statuses.items()) + '）' if found else '')
                         + (f"；未关闭：{', '.join(open_ids)}" if open_ids else ''))
    lines += _other_open_lines(state)
    splits = state.get('round_splits', {})
    if splits:
        lines += ['', '## Follow-up work items (auto-split by rule)']
        targets = {finding_id: split['target'] for split in splits.values() for finding_id in split['ids']}
        for row in risk_first([row for row in state.get('finding_ledger', []) if row['id'] in targets]):
            label = SPLIT_RISKS.get(row.get('category'))
            lines.append(f"- {f'**{label}** ' if label else ''}{row['id']} → {targets[row['id']]}: {row['summary']}")
        lines.extend(f"- {split['summary']}" for split in splits.values())
        criteria = [item['criterion'] for item in state.get('gate_fail_items', [])
                    if item['id'] in targets and item['basis'] == 'criterion']
        if criteria:
            lines += ['', '### Unmet criteria (gate FAIL)', *[f"- {criterion}" for criterion in criteria]]
    lines += _gate_item_section(state)
    if known := known_failures.report_lines(state):   # WI-KIF
        lines += ['', KNOWN_FAILURES_HEADING, *known]
    if records := [row for row in state.get('operator_verifications', []) if row.get('status') == 'current']:
        lines += ['', '## 测试证据记录', *[
            f"- {row['id']}（{'协调器在主机上运行' if row.get('actor') == 'coordinator' else '操作者运行'}）："
            f"`{' '.join(row['command'].split())}`，退出码 {row['exit_code']}，日志 {row['log_evidence']}" for row in records]]
    if state.get('operator_rulings'):
        lines += ['', '## 操作者撤回（operator rulings）', *[
            f"- {row['id']} (operator): {', '.join(row['finding_ids']) or '（无台账条目，仅免除配置测试）'}: {row['reason']}"
            for row in state['operator_rulings']]]
    if waived := [row for row in state.get('operator_rulings', []) if row.get('test_waiver')]:
        lines += ['', '## 配置测试的免除验证（操作者决定）']
        for row in waived:
            waiver, proof = row['test_waiver'], (waived_evidence or {}).get(row['id'])
            final = waiver['tree_sha256'] == state.get('approved_snapshot')
            lines.append(f"- {row['id']}：操作者决定在树 {waiver['tree_sha256'][:12]} 上不要求配置的测试命令 "
                         f"`{waiver['test_command']}` 的通过证据；"
                         + (f'该树之后已有通过证据（{proof}）' if proof else '该树上的配置测试未经验证')
                         + ('；该树就是最终批准的树。' if final else '；最终批准的树与该树不同，该决定不适用于最终批准的树。'))
    if gaps := (state.get('lifecycle') or {}).get('security_ignore_gaps'):
        lines += ['', f"- SECURITY：.gitignore 未覆盖：{'、'.join(gaps)}"]
    if changed := (state.get('acceptance') or {}).get('plan_tree_changes'):
        lines += ['', '- PLAN 作者回合期间工作区有变化，且这些文件在本次交付里（可能是操作者的改动，请核对）：' + '、'.join(changed)]
    verdicts = [f'- {who}：{verdict}' for who, verdict in _verdicts(state) if verdict] or ['- 无']
    added = '，'.join(f"{row['phase']} +{row['n']}" for row in state.get('round_extensions', [])
                     if row.get('by') != 'coordinator')   # L100
    auto = sum(row['n'] for row in state.get('round_extensions', []) if row.get('by') == 'coordinator')
    extra_security = len((state.get('lifecycle') or {}).get('security_extra_reviews', []))
    lines += ['', '## 轮次', f"- PLAN {state.get('plan_rounds', 0)} 轮，EXEC {state.get('exec_rounds', 0)} 轮"
              + (f'；操作员追加轮次（resume --add-rounds）：{added}' if added else '')
              + (f'；协调器自动追加轮次：EXEC +{auto}' if auto else ''),
              *([f'- 操作员改动后额外增加的 SECURITY 复核：{extra_security} 次'] if extra_security else []),
              '', '## 判定（最后一轮）', *verdicts, '', '## Token 用量（按供应商，明细见 usage.md）']
    vendors = {}
    for turn in state.get('turns', []):
        row = vendors.setdefault(turn.get('vendor') or 'unknown', {'turns': 0, 'input': 0, 'cached': 0, 'output': 0, 'unknown': 0})
        row['turns'] += 1
        row['unknown'] += not turn.get('usage_requests')
        for use in turn.get('usage_requests') or []:
            for key in ('input', 'cached', 'output'):
                row[key] += use.get(key, 0)
    lines += [f"- {vendor}：{row['turns']} 次调用，输入 {row['input']}（其中缓存 {row['cached']}），输出 {row['output']}"
              + (f"；{row['unknown']} 次无用量记录" if row['unknown'] else '') for vendor, row in vendors.items()] or ['- 无']
    return '\n'.join(lines) + '\n'


OWNER_HEADINGS = ('## 做成了什么', '## 审查抓到并修好了什么', '## 还剩什么', '## 要你做什么')
DETAIL_HEADING = '## 详情'
OWNER_LINES = 8
# What the owner's four sections never show: class labels, ids, hashes and the names of internal stages and roles.
_INTERNAL = re.compile(
    r'\[class:[^\]]*\]|\[out-of-phase\]|\[gate [^\]]*\]|\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b'
    r'|\b(?=[0-9a-fA-F]*[a-fA-F])(?=[0-9a-fA-F]*[0-9])[0-9a-fA-F]{7,}\b|\b[FO]\d{3,}\b'
    r'|\b(?:PLAN|EXEC|GATE|SHADOW|POLISH-Q|DOCS|FINISH|SECURITY|DELIVERY)\b'
    r'|\b(?:adversarial-gate|persistent-reviewer|fresh-shadow|security-reviewer|security-preflight|docs-reviewer)\b'
    r'|\bspecialist:[\w.-]+', re.ASCII)
_WORK_ITEM = re.compile(r'(\bWI-[A-Za-z0-9._-]+)', re.ASCII)   # a work item's name is printed as it is
# Program rows: their summaries carry record ids and log paths, so the owner reads these words instead.
_PROGRAM_OPEN = {'test-failure': '配置的测试没有通过', 'secret-scan': '改动里有疑似密钥'}
_ITEM = re.compile(r'\s*(?:[-*+•]\s+|\d{1,2}(?:[.)]\s+|、\s*))(.*)')


def _plain(text, limit: int = 200) -> str:
    """Model or operator text as one line of an owner section: redacted, without internal names, bounded."""
    parts = _WORK_ITEM.split(' '.join(leak_scan.redact(str(text or '')).split()))
    text = ''.join(part if index % 2 else _INTERNAL.sub('', part) for index, part in enumerate(parts))
    text = ' '.join(re.sub(r'\(\s*[,;:]?\s*\)|\[\s*\]|（\s*）|``', '', text).split()).lstrip(' ,;:.，；：。')
    return text if len(text) <= limit else text[:limit].rstrip() + '…'


def _owner_answer(body) -> tuple:
    """The `For the owner` part of an author answer: its first paragraph (at most five sentences) and the items of the
    list that follows it. A heading, or text that is no list item after the paragraph, ends the part."""
    lines = str(body or '').strip().splitlines()
    if not lines or not re.match(r'\s*(?:#{1,6}\s*)?\**\s*For the owner\s*\**\s*[:：]?\s*\**\s*$', lines[0], re.I):
        return '', []
    part, items, ended = [], [], False   # ended: a blank line closed the paragraph or the last item
    for line in lines[1:]:
        if line.lstrip().startswith('#'):
            break
        if not line.strip():
            ended = bool(part or items)
        elif match := _ITEM.match(line):
            items.append(match[1].strip())
            ended = False
        elif items and not ended and line[:1].isspace():   # a wrapped item
            items[-1] += ' ' + line.strip()
        elif not items and not ended:
            part.append(line.strip())
        else:
            break
    text = re.sub(r'(?<=[。！？，、；]) ', '', ' '.join(part))
    return ''.join(re.findall(r'.+?(?:[。！？]|[.!?](?=\s|$)|$)', text)[:5]).strip(), items


def _last_answer(state: dict) -> tuple:
    turn = next((row for row in reversed(state.get('turns') or [])
                 if row.get('role') == 'author' and row.get('phase') == 'EXEC' and isinstance(row.get('answer'), dict)
                 and not any(row.get(key) for key in ('error', 'discarded', 'voided'))), {})
    return _owner_answer((turn.get('answer') or {}).get('body'))


def _fixed_section(state: dict, blocks, items: list) -> list:
    """The author's list of the problems fixed, then one line of counts taken from the ledger."""
    ledger = state.get('finding_ledger') or []
    fixed = [row for row in ledger if row.get('status') == 'fixed']
    blocking = [row for row in fixed if row.get('phase') != 'PLAN' and not row.get('out_of_delta') and blocks(row)]
    # A failed test run replaces the row of the run before it, so the test failures are one problem, fixed when none is open.
    tests = [row for row in blocking if row.get('source') == 'test-failure']
    still_failing = any(row.get('source') == 'test-failure' and row.get('status') == 'open' for row in ledger)
    count = len(blocking) - len(tests) + bool(tests and not still_failing)
    lines = ['- ' + text for item in items if (text := _plain(item))][:OWNER_LINES]
    smaller = len(fixed) - len(blocking)
    counts = ([f'{count} 个需要拦下的问题'] if count else []) + ([f'{smaller} 个较小的或在方案审查中提出的问题'] if smaller else [])
    if not counts:   # nothing was fixed, or a test failure whose tests still fail
        return ['这次审查没有抓到需要拦下再修的问题。']
    return [*lines, *([''] if lines else []),   # the blank line keeps the counts out of the last list item
            '共修好 ' + '，以及 '.join(counts) + ('。' if lines else '；具体内容见下面的详情。')]


def _described(row: dict, text, limit: int = 200) -> str:
    """One problem in the owner's words. A gate row of an acceptance criterion carries the criterion as its text, so it is
    introduced as a requirement that was not met; a gate row of a blocking class loses the class name."""
    if row.get('source') != 'adversarial-gate':
        return _plain(text, limit) or '见详情'
    if str(row.get('body', '')).startswith('Basis: acceptance criterion'):
        return '没有达到验收要求：' + (_plain(text, limit) or '见详情')
    return _plain(re.sub(r'^(\[gate [^\]]*\] )?(correctness|data-loss|security|money): ', '', str(text or '')), limit) or '见详情'


def _effect(row: dict, limit: int = 200) -> str:
    return _PROGRAM_OPEN.get(row.get('source')) or _described(row, row.get('failure_scenario') or row.get('summary'), limit)


def _left_lines(state: dict, run_dir, inherited: bool) -> list:
    ledger = state.get('finding_ledger') or []
    known_ids = {row.get('id') for row in ledger}
    unlisted = [row for row in open_backlog(state) if row.get('source') != 'auto-split by rule'
                and not known_ids.intersection((row.get('id'), *row.get('ids', ())))]   # observations without a ledger row
    rows = [row for row in ledger if row.get('status') == 'open'] + unlisted
    order = [name for name, _ in SECTIONS]
    problems = risk_first(sorted((row for row in rows if _section(row) != 'MINOR'),
                                 key=lambda row: order.index(_section(row)) if _section(row) in order else len(order)))
    smaller = len(rows) - len(problems)
    lines = [f"- 一部分没做完的问题移交给了后续工作项 {split['target']}" for split in (state.get('round_splits') or {}).values()]
    lines += ['- ' + _effect(row) for row in problems]
    if inherited:
        lines.append('- 改动之前就失败、已声明接受的测试仍然保留（见详情）')
    hidden = max(0, len(lines) - OWNER_LINES)
    counts = ([f'{hidden} 条没有列出的问题'] if hidden else []) + ([f'{smaller} 条较小的问题'] if smaller else [])
    if counts:
        paths = [f"`{Path(run_dir) / 'findings-ledger.md'}`"] + ([f"`{Path(run_dir) / 'backlog.md'}`"] if unlisted else [])
        return [*lines[:OWNER_LINES], *([''] if lines else []), f"另有 {'、'.join(counts)}，完整清单：{' 和 '.join(paths)}"]
    return lines or ['没有']


def _names(names: list) -> str:
    return '、'.join(f'`{name}`' for name in names[:5]) + (f' 等共 {len(names)} 个' if len(names) > 5 else '')


def _action_lines(state: dict, run_dir, waived: dict) -> list:
    """What the run already knows somebody has to do: one line per kind, five kinds."""
    record = state.get('acceptance') or {}
    lines = []
    if decide := [row for row in open_backlog(state) if row.get('priority') == 'P1']:   # the rows accept files under P1
        where = ('已记在 BACKLOG.md' if (state.get('repo_backlog') or {}).get('rows')
                 else f"见 `{Path(run_dir) / 'backlog.md'}`")
        shown = '；'.join(_effect(row, 80) for row in decide[:3]) + ('；……' if len(decide) > 3 else '')
        lines.append(f'- 决定这 {len(decide)} 个问题修不修（{where}）：{shown}')
    if names := record.get('uncommitted'):
        lines.append('- 提交还没提交的文件：' + _names(names))
    if record.get('commit_in_main') is False:
        lines.append(f"- 把分支 `{record['branch']}` 合并进 main，本次的提交还不在里面" if record.get('branch')
                     else '- 本次的提交不在任何分支上，也不在 main 里，请处理（提交号见详情）')
    if written := state.get('ignored_config_written'):
        lines.append('- 在任何工具运行它们之前，先检查这些被 git 忽略的可执行配置文件：' + _names(written))
    delivered = {state.get('approved_snapshot'), (record.get('intent') or {}).get('tree_sha256')}
    if commands := [row['test_waiver']['test_command'] for row in state.get('operator_rulings') or []
                    if row.get('test_waiver') and row['test_waiver'].get('tree_sha256') in delivered
                    and not waived.get(row.get('id'))]:
        lines.append(f"- 配置的测试被免除，交付的版本没有通过记录，请自己运行：`{' '.join(commands[-1].split())}`")
    return lines or ['没有']


def owner_sections(state: dict, run_dir, title: str, blocks, waived: dict, inherited: bool = False) -> str:
    """The four answers that head delivery-report.md, rendered from the saved state (no model call). `blocks`: whether a
    ledger row is of a blocking severity and category; `waived`: the later evidence of each waived test; `inherited`:
    declared known failures still fail."""
    done, fixes = _last_answer(state)
    bodies = ([_plain(done, 1000) or _plain(title) or '见详情'], _fixed_section(state, blocks, fixes),
              _left_lines(state, run_dir, inherited), _action_lines(state, run_dir, waived))
    return ''.join('\n'.join([heading, '', *body, '', '']) for heading, body in zip(OWNER_HEADINGS, bodies))


def report_summary(report: str) -> str:
    """The four sections of a written delivery report; '' for a report of an earlier release."""
    if not report.startswith(OWNER_HEADINGS[0] + '\n'):
        return ''
    return report.split(f'\n{DETAIL_HEADING}\n', 1)[0].rstrip()


STATUS_REASON_LIMIT = 1000


def _status_reason(text) -> str:
    """A HOLD reason (it can carry provider text) as one Status line: whitespace collapsed, credentials redacted, `|`
    escaped; a longer reason keeps its first STATUS_REASON_LIMIT characters (trailing backslashes dropped) and then
    ` ... (truncated)`, so it can exceed the limit by that suffix."""
    text = ' '.join(leak_scan.redact(str(text)).split()).replace('|', '\\|')
    return text if len(text) <= STATUS_REASON_LIMIT else text[:STATUS_REASON_LIMIT].rstrip('\\') + ' ... (truncated)'


def render(state: dict) -> str:
    report = state.get('report') or {}
    complete = bool(report.get('complete'))
    record, config = state.get('review_only') or {}, state.get('config') or {}
    lines = ['# Review report', '',
             'Status: ' + ('REPORTED (complete)' if complete else
                           'incomplete, the run is on HOLD: '
                           + _status_reason(report.get('hold_reason') or state.get('hold_reason') or 'unknown'))]
    if not complete and report.get('not_completed'):
        lines.append('Not completed: ' + ', '.join(report['not_completed']))
    pinned = [('Review base', config.get('review_base')), ('Head at start', record.get('head_at_start')),
              ('Reviewed tree', record.get('candidate_tree_sha256'))]
    pinned += [(label, value) for label, value in (state.get('review_pr') or {}).items()]   # LG2-d adds the PR pins
    lines += ['', '## Reviewed', *(f'- {label}: `{value}`' for label, value in pinned if value)]
    if config.get('review_aspects'):
        lines.append('- Aspects: ' + ','.join(config['review_aspects']))
    test_command = config.get('test_command')
    static = sum(1 for turn in state.get('turns', []) if turn.get('static_untested_approval'))
    lines.append('- Tests: ' + (f'roles were asked to run `{test_command}`' if test_command else 'tests not run') +
                 (f'; {static} approvals are static and untested' if static else ''))
    life = state.get('lifecycle') or {}
    if gaps := life.get('security_ignore_gaps'):
        lines.append('- .gitignore does not cover: ' + ', '.join(gaps))
    # every specialist dispatches as role reviewer in POLISH-Q: name each sequence it used (retries and failures too)
    names = {int(seq): 'specialist ' + str(name) for seq, name in (life.get('specialist_sequences') or {}).items()}
    for receipt in life.get('receipts', []):
        for turn in receipt.get('specialist_turns') or []:
            names[turn.get('sequence')] = 'specialist ' + str(turn.get('name'))
    for turn in (life.get('specialist_done') or {}).values():
        names[turn.get('sequence')] = 'specialist ' + str(turn.get('name'))
    phase_names = {('reviewer', 'EXEC'): 'EXEC reviewer', ('reviewer', 'SECURITY'): 'security reviewer'}
    lines += ['', '## Roles']
    for turn in state.get('turns', []):
        if turn.get('role') in ('probe', 'gate-probe'):
            continue
        label = names.get(turn.get('sequence')) or phase_names.get((turn.get('role'), turn.get('phase'))) or turn.get('role')
        status = (' (discarded: ' + str(turn['discarded']) + ')' if turn.get('discarded') else
                  ' (approval blocked: ' + str(turn['approval_blocked_reason']) + ')' if turn.get('approval_blocked_reason') else
                  ' (voided)' if turn.get('voided') else
                  ' (static, untested approval)' if turn.get('static_untested_approval') else '')
        lines.append(f"- {label} ({turn.get('phase')}): {len(turn.get('observed_tool_calls') or [])} tool calls{status}")
    for failure in state.get('spawn_failures', []):
        label = names.get(failure.get('sequence')) or failure.get('role')
        lines.append(f"- {label} ({failure.get('phase')}): failed to start: {failure.get('error')}")
    for receipt in life.get('receipts', []):
        if receipt.get('stage') == 'POLISH-Q' and receipt.get('skipped'):
            reason = ('skip_quality_polish' if config.get('skip_quality_polish') else
                      'no specialist selected for aspects ' + ','.join(config.get('review_aspects') or ()))
            lines.append(f'- POLISH-Q specialists: skipped ({reason})')
    lines += ['', '## Verdicts', *(f'- {who}: {verdict}' for who, verdict in _verdicts(state) if verdict)]
    rows = [row for row in state.get('finding_ledger', []) if row.get('status') not in ('withdrawn', 'fixed')]
    groups = _report_groups(rows)
    for severity, title in (*SECTIONS, ('OTHER', 'Other')):
        found = [group for section, group in groups if section == severity]
        if severity == 'OTHER' and not found:
            continue
        count = len({row['id'] for group in found for row in (group[:1] if _same_credential(group) else group)})
        lines += ['', f'## {title} ({count})']
        lines += [_line(group, severity) for group in found] or ['- none']
    if known := known_failures.report_lines(state):   # WI-KIF
        lines += ['', KNOWN_FAILURES_HEADING, *known]
    lines += ['', '## Recommended Actions', *(f'{index}. {text}' for index, text in enumerate(RECOMMENDED, 1)), '']
    return '\n'.join(lines)

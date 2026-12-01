"""WI-KIF (v3.21.0): known inherited failures.

A work item may declare tests that already fail on the base with `known-failure: <test id>` lines (one per line, the
same leading-bullet/quote tolerance and backtick/quote stripping as `secret-scan-allow:`). The coordinator freezes the
ids into `config['known_failures']` at run start (only when there are any); the operator may change them only at
`resume`, which records the change in `state['known_failure_refreezes']`.

A completed configured-test run whose only failing tests are declared counts as passing evidence. The failing ids are
read conservatively from one pytest or one unittest summary; any other output (another framework, a truncated log, two
summaries, a pytest stop banner, unexpected successes) is unknown and never matches, so it blocks as before.
"""
import re
from typing import Optional

DECLARE_RE = re.compile(r'(?m)^[ \t>*-]*known-failure:[ \t]*(\S.*?)[ \t]*$')

_PYTEST_PART = r'\d+ (?:failed|passed|skipped|deselected|xfailed|xpassed|errors?|warnings?)'
PYTEST_SUMMARY_RE = re.compile(rf'^=*\s*({_PYTEST_PART}(?:, {_PYTEST_PART})*) in [\d.]+s.*?=*$')
PYTEST_ID_RE = re.compile(r'^(FAILED|ERROR) (.+?)(?: - .*)?$')
PYTEST_STOP_RE = re.compile(r'^!{3,} .* !{3,}$')
UNITTEST_SUMMARY_RE = re.compile(r'^FAILED \((.*)\)$')
UNITTEST_HEADER_RE = re.compile(r'^(FAIL|ERROR): (\S+) \((\S+)\)(?:\s.*)?$')
UNITTEST_PART_RE = re.compile(r'^(failures|errors|skipped|expected failures)=(\d+)$')
REPORT_RECEIPTS = 10


def declared(text: str) -> list[str]:
    """The sorted, unique `known-failure:` ids of a work item; an inline mention in prose is not a marker."""
    return sorted({value for match in DECLARE_RE.finditer(text) if (value := match.group(1).strip('`"\'').strip())})


def _pytest(lines: list[str]) -> Optional[frozenset]:
    summaries = [match for line in lines if (match := PYTEST_SUMMARY_RE.match(line.strip()))]
    if len(summaries) != 1 or any(PYTEST_STOP_RE.match(line.strip()) for line in lines):
        return None
    counts = {}
    for part in summaries[0].group(1).split(', '):
        number, word = part.split(' ', 1)
        word = 'error' if word.startswith('error') else word
        counts[word] = counts.get(word, 0) + int(number)
    expected = counts.get('failed', 0) + counts.get('error', 0)
    pairs = {(match.group(1), match.group(2).strip()) for line in lines if (match := PYTEST_ID_RE.match(line.rstrip()))}
    if expected == 0 or len(pairs) != expected:
        return None
    return frozenset(test for _, test in pairs)


def _unittest(lines: list[str]) -> Optional[frozenset]:
    summaries = [match for line in lines if (match := UNITTEST_SUMMARY_RE.match(line.strip()))]
    if len(summaries) != 1:
        return None
    expected = 0
    for part in summaries[0].group(1).split(', '):
        match = UNITTEST_PART_RE.match(part.strip())
        if match is None:   # unexpected successes or anything unknown
            return None
        expected += int(match.group(2)) if match.group(1) in ('failures', 'errors') else 0
    headers = [match for line in lines if (match := UNITTEST_HEADER_RE.match(line.rstrip()))]
    if expected == 0 or len(headers) != expected:
        return None
    ids = set()
    for match in headers:
        method, owner = match.group(2), match.group(3)
        ids.add(owner if owner.endswith('.' + method) else f'{owner}.{method}')   # 3.11+ prints the full id; <=3.10 the class
    return frozenset(ids)


def failing_ids(output: str) -> Optional[frozenset]:
    """The failing test ids of one pytest or unittest run, else None (unknown: no match)."""
    lines = str(output or '').splitlines()
    pytest_seen = any(PYTEST_SUMMARY_RE.match(line.strip()) for line in lines)
    unittest_seen = any(UNITTEST_SUMMARY_RE.match(line.strip()) for line in lines)
    if pytest_seen == unittest_seen:   # neither, or both formats
        return None
    return _pytest(lines) if pytest_seen else _unittest(lines)


def inherited(row: dict, declared_ids) -> Optional[dict]:
    """{'declared', 'failed', 'not_failing'} when a completed run failed only on declared tests, else None. The exit code
    value is not checked (Claude Bash rows carry -1); the caller checks the command and the timeout marker."""
    known = set(declared_ids or ())
    if (not known or type(row.get('exit_code')) is not int
            or str(row.get('evidence_kind') or '').startswith('started')):
        return None
    failed = failing_ids(row.get('output'))
    if not failed or not failed <= known:
        return None
    return {'declared': sorted(known), 'failed': sorted(failed), 'not_failing': sorted(known - failed)}


def undeclared_text(output, declared_ids) -> str:
    """The sentence a test-failure finding or HOLD appends when a declaration exists ('' without one)."""
    if not declared_ids:
        return ''
    failed = failing_ids(output)
    if failed is None:
        return ('; the output could not be matched to the declared known failures (a single pytest or unittest summary '
                'is needed)')
    extra = sorted(failed - set(declared_ids))
    return '; failing tests not declared as known failures: ' + ', '.join(extra) if extra else ''


def _receipts(state: dict) -> list[dict]:
    return [turn for turn in state.get('turns', []) if isinstance(turn.get('inherited_failures'), dict)]


def _ever_declared(state: dict) -> bool:
    config = state.get('config') or {}   # a run without a test command ignores the declaration
    return bool(config.get('test_command') and (config.get('known_failures') or state.get('known_failure_refreezes')))


def report_lines(state: dict) -> list[str]:
    """The delivery/report section lines ([] when the run never had a declaration)."""
    if not _ever_declared(state):
        return []
    ids = list((state.get('config') or {}).get('known_failures') or [])
    lines = ['- 声明：' + ('、'.join(f'`{test}`' for test in ids) if ids else '无（已在 resume 时清空）')]
    for change in state.get('known_failure_refreezes', []):
        lines.append(f"- resume 时变更（{change.get('time')}）：{', '.join(change.get('from') or []) or '无'} → "
                     f"{', '.join(change.get('to') or []) or '无'}")
    receipts = _receipts(state)
    for turn in receipts[:REPORT_RECEIPTS]:
        found = turn['inherited_failures']
        lines.append(f"- {turn.get('phase')} #{turn.get('sequence')} {turn.get('role')}：失败 "
                     f"{', '.join(found.get('failed') or [])}（均已声明）"
                     + (f"；未失败（已修复或未运行） {', '.join(found['not_failing'])}" if found.get('not_failing') else ''))
    if len(receipts) > REPORT_RECEIPTS:
        lines.append(f'- 另有 {len(receipts) - REPORT_RECEIPTS} 个回执')
    if not receipts:
        lines.append(f'- 声明 {len(ids)} 个 known-failure，本次 run 未使用（配置测试均通过）')
    return lines


def summary(state: dict) -> Optional[dict]:
    """acceptance.json's `known_failures` (None when the run never had a declaration)."""
    if not _ever_declared(state):
        return None
    return {'declared': list((state.get('config') or {}).get('known_failures') or []),
            'refreezes': list(state.get('known_failure_refreezes', [])),
            'receipts': [{'sequence': turn.get('sequence'), 'phase': turn.get('phase'), 'role': turn.get('role'),
                          **{key: list(turn['inherited_failures'].get(key) or []) for key in ('failed', 'not_failing')}}
                         for turn in _receipts(state)]}

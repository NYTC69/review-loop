"""WI-KIF (v3.21.0): known inherited failures.

A work item may declare tests that already fail on the base with `known-failure: <test id>` lines (one per line, the
same leading-bullet/quote tolerance and backtick/quote stripping as `secret-scan-allow:`). The coordinator freezes the
ids into `config['known_failures']` at run start (only when there are any); the operator may change them only at
`resume`, which records the change in `state['known_failure_refreezes']`.

A completed configured-test run whose only failing tests are declared counts as passing evidence. The failing ids are
read conservatively from one complete pytest or unittest invocation; any other output (another framework, a truncated
log, a second invocation in any form, a status line outside the short test summary section, a stop banner, a collection
error, unexpected successes, a line that matches a declared id only ambiguously) is unknown and never matches, so it
blocks as before.
"""
from collections import Counter
import re
from typing import Optional

DECLARE_RE = re.compile(r'(?m)^[ \t>*-]*known-failure:[ \t]*(\S.*?)[ \t]*$')

_PYTEST_PART = r'\d+ (?:failed|passed|skipped|deselected|xfailed|xpassed|errors?|warnings?)'
PYTEST_SUMMARY_RE = re.compile(rf'^=*\s*({_PYTEST_PART}(?:, {_PYTEST_PART})*) in [\d.]+s.*?=*$')
# R2: any pytest final line, strict or not ('no tests ran', '1 failed, 1 rerun', quiet or banner form): exactly one is allowed
PYTEST_ANY_SUMMARY_RE = re.compile(r'^=*\s*(?:\d+ [a-z]+(?:, \d+ [a-z ]+?)*|no tests ran) in [\d.]+s\b')
PYTEST_SECTION_RE = re.compile(r'^=+ short test summary info =+$')
PYTEST_STATUS_RE = re.compile(r'^(FAILED|ERROR) (.+)$')
PYTEST_ONCE_RE = re.compile(r'^=+ (?:test session starts|FAILURES|ERRORS|warnings summary) =+$')
PYTEST_PROGRESS_RE = re.compile(r'\[\s*(\d+)%\]$')
# R3: a -v status line (`<node id> FAILED   [ 50%]`), a traceback section and its per-test headers, in pytest's order
PYTEST_VERBOSE_RE = re.compile(r'^(\S.*?) (PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\s+\[\s*\d+%\]$')
PYTEST_TRACEBACK_RE = re.compile(r'^=+ (ERRORS|FAILURES) =+$')
PYTEST_TEST_HEADER_RE = re.compile(r'^_+ (?:ERROR at (?:setup|teardown) of )?(.*?[^_ ].*?) _+$')
PYTEST_ORDER_RE = re.compile(r'^=+ (test session starts|ERRORS|FAILURES|short test summary info) =+$')
PYTEST_ORDER = ('test session starts', 'ERRORS', 'FAILURES', 'short test summary info')
# R2: collection errors (pytest stops, or with --continue-on-collection-errors never ran the module) and stop banners in any width
PYTEST_ABORT_RE = re.compile(r'(?:ERROR collecting |errors? during collection|Interrupted: |^!+ .* !+$|^collected .* / \d+ errors?$)')
UNITTEST_RAN_RE = re.compile(r'^Ran \d+ tests? in ')
UNITTEST_SUMMARY_RE = re.compile(r'^FAILED \((.*)\)$')
UNITTEST_OK_RE = re.compile(r'^OK(?: \(.*\))?$')
UNITTEST_HEADER_RE = re.compile(r'^(FAIL|ERROR): (\S+) \((\S+)\)(?:\s.*)?$')
# R3: after the summary, a line that could start or belong to a second run (progress, separator) is never test output
UNITTEST_TRAILER_RE = re.compile(r'^(?:[.FEsxu]+|={70}|-{70})$')
UNITTEST_PART_RE = re.compile(r'^(failures|errors|skipped|expected failures)=(\d+)$')
REPORT_RECEIPTS = 10


def declared(text: str) -> list[str]:
    """The sorted, unique `known-failure:` ids of a work item; an inline mention in prose is not a marker."""
    return sorted({value for match in DECLARE_RE.finditer(text) if (value := match.group(1).strip('`"\'').strip())})


def _head(test: str) -> str:
    """The name pytest prints in a FAILURES/ERRORS test header: the node id after the file, '::' joined by '.'."""
    return test.split('::', 1)[-1].replace('::', '.')


def _status_id(rest: str, declared, named=frozenset()) -> Optional[str]:
    """The test id of a pytest `FAILED|ERROR <node id>[ - <message>]` line (R2). A node id may itself contain ' - ' (a
    parameter id). R3: when exactly one prefix of the line ending before a ' - ' (or the whole line) is corroborated by the
    same run's own output (`named`: its traceback test headers and -v FAILED/ERROR status-line ids), that prefix is the id. Otherwise
    the line is matched against the declared ids exactly: `<declared>` alone or followed by ' - '. One match is that id
    unless the message could continue a longer parameterized id (it has a ']' at its end or before ' - '); more than one
    match, or such a message, is ambiguous (None). A line that matches no declared id is undeclared whatever its exact
    id; the text before the first ' - ' names it."""
    cuts = [index for index in range(len(rest)) if rest.startswith(' - ', index)]
    corroborated = {test for test in [rest[:index] for index in cuts] + [rest] if test in named or _head(test) in named}
    if len(corroborated) == 1:
        return corroborated.pop()
    matches = [test for test in declared if rest == test or rest.startswith(test + ' - ')]
    if len(matches) > 1:
        return None
    if not matches:
        return rest.split(' - ', 1)[0].strip()
    test = matches[0]
    message = rest[len(test) + 3:]
    if rest != test and (('[' in test and re.search(r'\](?: - |\s*$)', message))
                         or ('::' not in test and '::' in message)):
        return None
    return test


def _pytest(lines: list[str], declared) -> Optional[frozenset]:
    """R2: the ids and counts come from one complete invocation: one short test summary section followed by its single
    final summary line, every FAILED/ERROR status line inside that section, nothing but blank lines after it, no second
    session, FAILURES/ERRORS section or 100% progress mark, no unittest run, no collection error and no stop banner.
    R3: the session start, ERRORS, FAILURES and short-summary headers appear in pytest's own order, and every test header
    in the ERRORS (FAILURES) section names an ERROR (FAILED) id of the summary, each at most once per such id (an earlier
    invocation's traceback never belongs to it). A -v `ERROR [100%]` line repeating the previous line's test id is that
    test's teardown error, not a second run."""
    stripped = [line.strip() for line in lines]
    finals = [index for index, line in enumerate(stripped) if PYTEST_ANY_SUMMARY_RE.match(line)]
    sections = [index for index, line in enumerate(stripped) if PYTEST_SECTION_RE.match(line)]
    if len(finals) != 1 or len(sections) != 1 or not sections[0] < finals[0]:
        return None
    start, end = sections[0], finals[0]
    summary = PYTEST_SUMMARY_RE.match(stripped[end])
    progress, verbose, previous = [], set(), None
    # A new progress line after pytest has started reporting tracebacks can belong to a
    # second invocation. Its short summary cannot corroborate the earlier traceback.
    reporting = False
    for line in stripped:
        if PYTEST_TRACEBACK_RE.match(line):
            reporting = True
        status = PYTEST_VERBOSE_RE.match(line)
        if status and status.group(2) in ('FAILED', 'ERROR'):
            verbose.add(status.group(1))
        if (match := PYTEST_PROGRESS_RE.search(line)) and not (status and status.group(2) == 'ERROR'
                                                                and status.group(1) == previous):
            if reporting and (status or re.search(r'(?:^|\s)[.EFsxXu]+\s+\[\s*\d+%\]$', line)):
                return None
            progress.append(int(match.group(1)))
        previous = status.group(1) if status else (previous if not line else None)
    once = [line for line in stripped if PYTEST_ONCE_RE.match(line)]
    order = [PYTEST_ORDER.index(match.group(1)) for line in stripped if (match := PYTEST_ORDER_RE.match(line))]
    headers, section = Counter(), None   # (status kind, test name) of each traceback header
    for line in stripped:
        if line.startswith('=') and line.endswith('='):
            section = (match := PYTEST_TRACEBACK_RE.match(line)) and {'ERRORS': 'ERROR', 'FAILURES': 'FAILED'}[match.group(1)]
        elif section and (match := PYTEST_TEST_HEADER_RE.match(line)):
            headers[(section, match.group(1))] += 1
    if (summary is None or order != sorted(order) or any(stripped[end + 1:]) or len(once) != len(set(once))
            or progress != sorted(progress) or progress.count(100) > 1
            or any(PYTEST_ABORT_RE.search(line) or UNITTEST_RAN_RE.match(line) for line in stripped)
            or any(PYTEST_STATUS_RE.match(line.rstrip()) for index, line in enumerate(lines) if not start < index < end)):
        return None
    counts = {}
    for part in summary.group(1).split(', '):
        number, word = part.split(' ', 1)
        word = 'error' if word.startswith('error') else word
        counts[word] = counts.get(word, 0) + int(number)
    expected = counts.get('failed', 0) + counts.get('error', 0)
    pairs = set()
    for line in lines[start + 1:end]:
        if not (match := PYTEST_STATUS_RE.match(line.rstrip())):
            continue
        test = _status_id(match.group(2).strip(), declared, frozenset({name for _, name in headers} | verbose))
        if test is None or (match.group(1) == 'ERROR' and '::' not in test):   # ambiguous, or a module-level error
            return None
        pairs.add((match.group(1), test))
    if expected == 0 or len(pairs) != expected or headers - Counter((kind, _head(test)) for kind, test in pairs):
        return None
    return frozenset(test for _, test in pairs)


def _unittest(lines: list[str]) -> Optional[frozenset]:
    """R2: one invocation: one `Ran N tests` line followed by one FAILED (...) line, no OK line, every FAIL/ERROR
    header before `Ran`. R3: a test's own output may follow the summary (merged stdout/stderr flushes late), but no
    progress line or separator of a second run. (`--failfast` cannot be detected and must not be combined with a declaration.)"""
    stripped = [line.strip() for line in lines]
    summaries = [match for line in stripped if (match := UNITTEST_SUMMARY_RE.match(line))]
    ran = [index for index, line in enumerate(stripped) if UNITTEST_RAN_RE.match(line)]
    if len(summaries) != 1 or len(ran) != 1 or any(UNITTEST_OK_RE.match(line) for line in stripped):
        return None
    final = next(index for index, line in enumerate(stripped) if UNITTEST_SUMMARY_RE.match(line))
    if not ran[0] < final or any(UNITTEST_TRAILER_RE.match(line) for line in stripped[final + 1:]):
        return None
    if any(UNITTEST_HEADER_RE.match(line.rstrip()) for line in lines[ran[0]:]):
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


def failing_ids(output: str, declared=()) -> Optional[frozenset]:
    """The failing test ids of one pytest or unittest run, else None (unknown: no match). `declared`: the run's
    known-failure ids, against which a pytest status line is matched exactly (R2)."""
    lines = str(output or '').splitlines()
    pytest_seen = any(PYTEST_ANY_SUMMARY_RE.match(line.strip()) or PYTEST_SECTION_RE.match(line.strip()) for line in lines)
    unittest_seen = any(UNITTEST_SUMMARY_RE.match(line.strip()) or UNITTEST_RAN_RE.match(line.strip()) for line in lines)
    if pytest_seen == unittest_seen:   # neither, or both formats
        return None
    return _pytest(lines, tuple(declared or ())) if pytest_seen else _unittest(lines)


def inherited(row: dict, declared_ids) -> Optional[dict]:
    """{'declared', 'failed', 'not_failing'} when a completed run failed only on declared tests, else None. The exit code
    value is not checked (Claude Bash rows carry -1); the caller checks the command and the timeout marker."""
    known = set(declared_ids or ())
    if (not known or type(row.get('exit_code')) is not int
            or str(row.get('evidence_kind') or '').startswith('started')):
        return None
    failed = failing_ids(row.get('output'), sorted(known))
    if not failed or not failed <= known:
        return None
    return {'declared': sorted(known), 'failed': sorted(failed), 'not_failing': sorted(known - failed)}


def undeclared_text(output, declared_ids) -> str:
    """The sentence a test-failure finding or HOLD appends when a declaration exists ('' without one)."""
    if not declared_ids:
        return ''
    failed = failing_ids(output, sorted(set(declared_ids)))
    if failed is None:
        return ('; the output could not be matched to the declared known failures (one complete pytest or unittest run '
                'with unambiguous test ids is needed)')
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

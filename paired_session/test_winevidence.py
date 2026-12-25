"""W4c: provider command evidence on Windows (PowerShell / Git Bash wrappers, Windows paths); every POSIX form pinned.

The samples under testdata/windows/ are modeled on the Codex exec JSONL, the Codex rollout and the Claude stream-json formats;
they are to be replaced by (or confirmed against) samples captured on a real Windows machine.
"""
import json
import os
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

from paired_session import scratch_test_helpers as sth
from paired_session import coordinator as rc, winplat

DATA = Path(__file__).resolve().parent / 'testdata' / 'windows'
TEST = 'python -m unittest -q'
PS = 'C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe'
PWSH = 'C:\\Program Files\\PowerShell\\7\\pwsh.exe'
GIT_BASH = 'C:\\Program Files\\Git\\bin\\bash.exe'


def rows_of(name: str) -> list:
    return [json.loads(line) for line in (DATA / name).read_text(encoding='utf-8').splitlines() if line.strip()]


def codex_rows(*ids) -> list:
    """The exec stream with only the command items `ids` (thread, turn, agent message and usage rows kept)."""
    return [row for row in rows_of('codex-exec-powershell.jsonl')
            if row.get('item', {}).get('type') != 'command_execution' or row['item']['id'] in ids]


def collect(vendor: str, rows: list) -> tuple:
    """The coordinator's own collector over a stdout file holding `rows`: (answer, observed commands, tool calls)."""
    with tempfile.TemporaryDirectory(dir=sth.test_temp_root()) as tmp:
        path = Path(tmp) / 'stdout.jsonl'
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        answer, _, _, _, commands, calls = rc.Coordinator.__new__(rc.Coordinator)._collect(vendor, path)
    return answer, commands, calls


def approves(commands: list) -> bool:
    """The EXEC approval condition of _invoke_once: an observed successful run of the configured test."""
    return any(rc.observed_test_succeeded(row, TEST) for row in commands)


# --- the code before W4c, verbatim, for the POSIX pins -----------------------------------------------------------------------
def old_unwrap(raw_command: str) -> str:
    command = raw_command
    try:
        outer = shlex.split(raw_command)
        if len(outer) == 3 and outer[0].endswith(('sh', 'bash', 'zsh')) and outer[1] in ('-c', '-lc'):
            command = outer[2]
    except ValueError:
        pass
    return command


@patch.object(winplat, 'IS_WINDOWS', True)
class CodexWindowsEventTests(unittest.TestCase):
    """The modeled Codex exec stream: the reviewer's own PowerShell-wrapped test run is self-run evidence; nothing else is."""

    def test_the_reviewers_wrapped_run_of_the_configured_test_is_recognized(self):
        for item in ('item_1', 'item_2', 'item_3'):   # powershell.exe -Command; pwsh -NoProfile + bash -lc; Windows quoting + & bash.exe
            with self.subTest(item=item):
                answer, commands, calls = collect('codex', codex_rows(item))
                self.assertEqual(answer['self_run_evidence'], [TEST])
                self.assertEqual([(row['command'], row['exit_code'], row['error']) for row in commands], [(TEST, 0, False)])
                self.assertNotEqual(commands[0]['raw_command'], TEST)   # the receipt keeps the wrapper as observed
                self.assertEqual(calls, [{'tool': 'command_execution', 'input': {'command': TEST}, 'error': False}])
                self.assertTrue(approves(commands))

    def test_a_different_command_or_an_unrecognized_wrapper_is_not(self):
        for item, command in (('item_0', 'Get-ChildItem -Name'), ('item_4', TEST + ' tests.test_one'),
                              ('item_8', TEST + '; echo done')):
            with self.subTest(item=item):
                commands = collect('codex', codex_rows(item))[1]
                self.assertEqual(commands[0]['command'], command)
                self.assertFalse(approves(commands))
        for item in ('item_6', 'item_7'):   # cmd.exe /c, powershell -EncodedCommand: kept raw, so never the configured test
            with self.subTest(item=item):
                commands = collect('codex', codex_rows(item))[1]
                self.assertEqual(commands[0]['command'], commands[0]['raw_command'])
                self.assertFalse(approves(commands))
                self.assertEqual(rc.configured_test_shortfall(commands, TEST), ('', False))

    def test_a_failed_run_keeps_its_exit_code_and_output_and_is_a_completed_failure(self):
        commands, calls = collect('codex', codex_rows('item_5'))[1:]
        row = commands[0]
        self.assertEqual((row['command'], row['exit_code'], row['error'], row['source']), (TEST, 1, True, 'command_execution'))
        self.assertIn('FAILED (failures=1)', row['output'])
        self.assertTrue(calls[0]['error'])
        self.assertFalse(approves(commands))
        self.assertFalse(rc.command_not_completed(row))
        self.assertIs(rc.completed_test_failure(commands, TEST), row)

    def test_a_started_run_without_completion_is_unfinished_evidence(self):
        commands = collect('codex', codex_rows('item_9'))[1]
        self.assertEqual((commands[0]['command'], commands[0]['exit_code']), (TEST, None))
        self.assertFalse(approves(commands))
        self.assertEqual(rc.configured_test_shortfall(commands, TEST), ('', True))
        self.assertIsNone(rc.completed_test_failure(commands, TEST))

    def test_one_success_among_failures_and_other_commands_approves_as_on_posix(self):
        commands = collect('codex', codex_rows(*(f'item_{n}' for n in range(10))))[1]
        self.assertEqual(len(commands), 10)
        self.assertTrue(approves(commands))

class ClaudeWindowsStreamTests(unittest.TestCase):
    """Claude Code on Windows runs Bash through Git Bash: the tool_use input is the raw command, as on macOS."""

    def test_the_bash_tool_pair_is_self_run_evidence_on_both_platforms(self):
        for flag in (True, False):
            with self.subTest(windows=flag), patch.object(winplat, 'IS_WINDOWS', flag):
                answer, commands, calls = collect('claude', rows_of('claude-stream-bash.jsonl'))
                self.assertEqual(answer['self_run_evidence'], [TEST])
                self.assertEqual([(row['command'], row['exit_code'], row['error']) for row in commands],
                                 [(TEST, 0, False), (TEST + ' tests.test_one', 0, False), (TEST, -1, True)])
                self.assertTrue(rc.observed_test_succeeded(commands[0], TEST))
                self.assertFalse(any(rc.observed_test_succeeded(row, TEST) for row in commands[1:]))
                self.assertEqual([call['tool'] for call in calls], ['Read', 'Grep', 'Bash', 'Bash', 'Bash'])
                self.assertEqual(calls[0]['input']['file_path'], 'C:\\Users\\Yuan\\work\\review loop\\paired_session\\winplat.py')


class WrapperTests(unittest.TestCase):
    """winplat.windows_wrapped_command and its two tokenizers (pure: every OS)."""

    def test_powershell_and_git_bash_wrappers(self):
        for argv, inner in (
                ([PS, '-Command', TEST], TEST),
                (['powershell', '-c', TEST], TEST),
                (['pwsh.exe', '-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', TEST], TEST),
                (['/usr/bin/pwsh', '-noprofile', '-COMMAND', TEST], TEST),
                ([PWSH, '-Command', f"bash -lc '{TEST}'"], TEST),
                ([PS, '-Command', f'bash -c "{TEST}"'], TEST),
                ([PS, '-Command', f"& '{GIT_BASH}' -lc '{TEST}'"], TEST),
                ([PS, '-Command', 'bash -c "pytest -k `"a b`""'], 'pytest -k "a b"'),
                ([PS, '-Command', "bash -lc 'it''s'"], "it's"),
                ([PS, '-Command', f'bash -lc "{TEST}" 2>&1'], f'bash -lc "{TEST}" 2>&1'),   # not a plain nested call: kept whole
                ([PS, '-Command', 'bash -lc "pytest $env:ARGS"'], 'bash -lc "pytest $env:ARGS"'),
                ([GIT_BASH, '-lc', TEST], TEST),
                (['C:/Program Files/Git/usr/bin/sh.exe', '-c', TEST], TEST)):
            with self.subTest(argv=argv):
                self.assertEqual(winplat.windows_wrapped_command(argv), inner)

    def test_anything_else_stays_unrecognized(self):
        for argv in ([], [PS], [PS, '-Command'], [PS, '-Command', TEST, 'extra'], [PS, '-EncodedCommand', 'cAB5AA=='],
                     [PS, '-File', 'run.ps1'], [PS, '-WindowStyle', 'Hidden', '-Command', TEST], [PS, '-ExecutionPolicy', '-Command'],
                     ['cmd.exe', '/c', TEST], [GIT_BASH, '-x', TEST], [GIT_BASH, '-lc', TEST, 'extra'], ['fish', '-c', TEST],
                     [PS, '-Command', None], 'powershell -Command x', None):
            with self.subTest(argv=argv):
                self.assertIsNone(winplat.windows_wrapped_command(argv))

    def test_windows_command_line_split(self):
        self.assertEqual(winplat.windows_split(f'{PS} -Command "& \'{GIT_BASH}\' -lc \\"{TEST}\\""'),
                         [PS, '-Command', f'& \'{GIT_BASH}\' -lc "{TEST}"'])
        self.assertEqual(winplat.windows_split('a\\\\b "c d" e\\\\"f g" h\\"i "" "j""k"'),
                         ['a\\\\b', 'c d', 'e\\f g', 'h"i', '', 'j"k'])
        self.assertEqual(winplat.windows_split('  '), [])
        self.assertEqual(winplat.windows_split(None), [])

    def test_powershell_words(self):
        self.assertEqual(winplat.powershell_words("& 'C:\\a b\\bash.exe' -lc 'x y'"), ['&', 'C:\\a b\\bash.exe', '-lc', 'x y'])
        self.assertEqual(winplat.powershell_words('a`"b "c`td" ""'), ['a"b', 'c\td', ''])
        for text in ('bash -lc "x', "bash -lc 'x", 'a; b', 'a | b', '$x', 'a&b', 'a\nb', 'x`', None):
            with self.subTest(text=text):
                self.assertIsNone(winplat.powershell_words(text))


@patch.object(winplat, 'IS_WINDOWS', False)
class PosixPinTests(unittest.TestCase):
    """On POSIX every unwrapping and path decision is the pre-W4c code's, Windows samples included."""

    RAW = ["/bin/zsh -lc 'python3 -m unittest -v'", 'bash -c "a b"', 'sh -lc x', '/bin/bash -lc x y', 'pwsh -c x', 'zsh -x x',
           "bash -lc 'unclosed", '', 'python3 -m unittest', 'env A=1 bash -lc x', '/bin/fish -c x', 'xbash -c y',
           f'"{PS}" -Command "{TEST}"', f'{PS} -Command "{TEST}"', f'"{PWSH}" -NoProfile -Command "bash -lc \'{TEST}\'"']

    def test_command_unwrapping_is_unchanged(self):
        raws = self.RAW + [row['item']['command'] for row in rows_of('codex-exec-powershell.jsonl')
                           if row.get('item', {}).get('type') == 'command_execution']
        for raw in raws:
            with self.subTest(raw=raw):
                self.assertEqual(rc.unwrap_command(raw), old_unwrap(raw))
                rows = [{'type': 'item.completed', 'item': {'type': 'command_execution', 'command': raw, 'exit_code': 0}},
                        {'type': 'item.started', 'item': {'id': 'x', 'type': 'command_execution', 'command': raw}}]
                commands, calls = rc.observed_events('codex', rows)
                self.assertEqual([row['command'] for row in commands], [old_unwrap(raw)] * 2)
                self.assertEqual([call['input']['command'] for call in calls], [old_unwrap(raw)] * 2)

@unittest.skipUnless(winplat.IS_WINDOWS, 'native Windows only')
class NativeWindowsEvidenceTests(unittest.TestCase):
    """windows-latest: the same samples without patching, with real WindowsPath comparisons."""

    def test_a_wrapped_test_run_approves(self):
        self.assertTrue(approves(collect('codex', codex_rows('item_1', 'item_2', 'item_3'))[1]))
        self.assertFalse(approves(collect('codex', codex_rows('item_4', 'item_5', 'item_6', 'item_7', 'item_8'))[1]))


if __name__ == '__main__':
    unittest.main()

"""V325-CFG (gg-pipeline WI-266h, v3.2.4): a 598 s Claude gate turn held "claude turn changed global config: claude_settings"
because the owner's interactive Claude Code session added an "env" entry to ~/.claude/settings.json meanwhile; `resume` re-ran
the gate from scratch. Efficient mode now keeps a read-only Claude turn (reviewer, shadow, gate) whose only finding is that
change, records it and prints a NOTE; author turns and any other finding still hold, with a hint that the change
may come from another process. v3.8.2 (gg-pipeline WI-404, an 884 s Claude reviewer turn): a change to the Claude plugin
registry, alone or with the settings change, is kept the same way for a read-only turn. v3.18.4 (gg-pipeline ft-replay
WI-434, a 12542 s Claude author turn): a Claude author turn is kept the same way while its Bash sandbox is on (not native
Windows) and no extra_writable_roots entry reaches ~/.claude; otherwise it still holds."""
import hashlib
import json
import os
import subprocess
import unittest
from unittest.mock import patch

from paired_session import test_real_coordinator as trc

rc = trc.rc
NEW_SETTINGS = '{\n  "env": {"OWNER_FLAG": "1"}\n}\n'
GATE = 'You are an adversarial reviewer'
REVIEWER = 'whole-delta reviewer. Phase: EXEC.'
AUTHOR = 'implementer. Phase: EXEC.'
HOLD = 'claude turn changed global config: claude_settings'


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class ConcurrentSettingsChangeTests(unittest.TestCase):
    def setUp(self):
        self.h = trc.RealCoordinatorTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.addCleanup(self.h.tearDown)
        self.settings = self.h.test_home / '.claude' / 'settings.json'
        self.old_settings = self.settings.read_text()

    def launch(self, match, *extra, env=None):
        source = self.h.root / f'settings-{self.h.run_dir.name}.json'
        source.write_text(NEW_SETTINGS)
        command = self.h.command('--author-vendor', 'claude', '--reviewer-vendor', 'claude', '--gate-vendor', 'claude', '--shadow', 'off', *extra)
        result = subprocess.run(command, cwd=self.h.root, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={
            **os.environ, 'FAKE_CLAUDE_SETTINGS_WRITE': str(source), 'FAKE_CLAUDE_SETTINGS_MATCH': match, **(env or {})})
        state = json.loads((self.h.run_dir / 'state.json').read_text())
        self.assertEqual(self.settings.read_text(), NEW_SETTINGS)   # the change did happen during the run
        return result, state

    def turns(self, state, role):
        return [t for t in state['turns'] if t.get('role') == role and t.get('phase') == 'EXEC']

    def test_efficient_keeps_a_read_only_turn_and_records_the_change(self):
        result, state = self.launch(GATE, '--adversarial-gate', 'on')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state['status'], 'DONE')
        self.assertIn('NOTE: ~/.claude/settings.json changed during the gate turn; the read-only turn cannot write it, so the '
                      'turn is kept and the next turn starts from the new settings', result.stdout)
        [gate] = self.turns(state, 'gate')   # one gate turn: kept, not re-run
        self.assertNotIn('error', gate)
        self.assertEqual(gate['answer']['verdict'], 'PASS')
        changes = gate['global_config_changes']
        self.assertEqual((changes['status'], changes['findings']), ('PASS', []))
        self.assertEqual(changes['concurrent_settings_change'], {'before': sha(self.old_settings), 'after': sha(NEW_SETTINGS)})

    def test_a_sandboxed_claude_author_turn_is_kept_and_records_the_change(self):
        # V3184 (gg-pipeline ft-replay WI-434): a 12542 s Claude author turn held on a settings.json change made by another
        # process; the author's edit rules deny ~/.claude and its Bash sandbox writes only the workspace, so it is kept
        result, state = self.launch(AUTHOR, '--adversarial-gate', 'off')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state['status'], 'DONE')
        self.assertIn('NOTE: ~/.claude/settings.json changed during the author turn; ' + rc.AUTHOR_CANNOT_WRITE + ', so the '
                      'turn is kept and the next turn starts from the new settings', result.stdout)
        [author] = self.turns(state, 'author')   # one author turn: kept, not re-run
        self.assertNotIn('error', author)
        changes = author['global_config_changes']
        self.assertEqual((changes['status'], changes['findings']), ('PASS', []))
        self.assertEqual(changes['concurrent_settings_change'], {'before': sha(self.old_settings), 'after': sha(NEW_SETTINGS)})

    def test_an_author_turn_holds_when_the_claude_home_is_an_extra_writable_root(self):
        profile = self.h.root / 'profile.json'
        profile.write_text(json.dumps({'extra_writable_roots': [str(self.h.test_home / '.claude')]}))
        result, state = self.launch(AUTHOR, '--adversarial-gate', 'off', '--config', str(profile))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(state['hold_reason'], HOLD + rc.GLOBAL_CONFIG_HINT)
        self.assertIn('may come from another process on this machine', state['hold_reason'])
        self.assertNotIn('concurrent_settings_change', self.turns(state, 'author')[0]['global_config_changes'])

    def test_an_author_turn_holds_on_native_windows_without_the_bash_sandbox(self):
        co = self.h.coordinator('--author-vendor', 'claude')
        original = co._claude_sandbox_settings

        def windows_settings(role):   # WI-WIN D1: the settings native Windows builds (Bash sandbox off)
            with patch.object(rc.winplat, 'IS_WINDOWS', True):
                return original(role)
        source = self.h.root / 'settings-windows.json'
        source.write_text(NEW_SETTINGS)
        with patch.object(co, '_claude_sandbox_settings', side_effect=windows_settings), \
                patch.dict(os.environ, {'FAKE_CLAUDE_SETTINGS_WRITE': str(source), 'FAKE_CLAUDE_SETTINGS_MATCH': AUTHOR}), \
                self.assertRaisesRegex(RuntimeError, HOLD):
            co._invoke_once('author', 'EXEC', 'Role: persistent claude implementer. Phase: EXEC.', {})
        self.assertNotIn('concurrent_settings_change', co.state['turns'][-1]['global_config_changes'])

    def test_the_author_keep_needs_the_sandbox_and_a_claude_home_outside_the_extra_roots(self):
        co = self.h.coordinator('--author-vendor', 'claude')
        self.assertTrue(co._claude_author_cannot_write_claude_home())
        claude_home = self.h.test_home / '.claude'
        claude_home.mkdir(parents=True, exist_ok=True)
        (claude_home / 'plugins').mkdir(exist_ok=True)
        variants = [claude_home, claude_home / 'plugins', self.h.test_home]   # the home itself, inside it, an ancestor
        if os.path.exists(str(self.h.test_home / '.CLAUDE')):   # a case-insensitive volume (macOS default)
            variants += [self.h.test_home / '.CLAUDE', self.h.test_home / '.Claude' / 'plugins']
        for root in variants:
            with self.subTest(root=root), patch.object(co, '_extra_writable_roots', return_value=[str(root)]):
                self.assertFalse(co._claude_author_cannot_write_claude_home())
        with patch.object(co, '_extra_writable_roots', return_value=[str(self.h.root / 'elsewhere')]):
            self.assertTrue(co._claude_author_cannot_write_claude_home())
        with patch.object(rc.winplat, 'IS_WINDOWS', True):
            self.assertFalse(co._claude_author_cannot_write_claude_home())

    def test_the_author_keep_needs_the_resolved_config_files_outside_the_writable_roots(self):
        co = self.h.coordinator('--author-vendor', 'claude')
        claude_home = self.h.test_home / '.claude'
        (claude_home / 'plugins').mkdir(parents=True, exist_ok=True)
        dotfiles = self.h.root / 'dotfiles'
        dotfiles.mkdir()
        settings, registry = claude_home / 'settings.json', claude_home / 'plugins' / 'installed_plugins.json'
        for path in (settings, registry):
            path.unlink(missing_ok=True)
        (dotfiles / 'settings.json').write_text('{}')
        (co.workspace / 'linked-settings.json').write_text('{}')
        settings.symlink_to(co.workspace / 'linked-settings.json')   # settings stored in the author workspace
        self.assertFalse(co._claude_author_cannot_write_claude_home())
        settings.unlink()
        settings.symlink_to(dotfiles / 'settings.json')   # settings in a dotfiles repo that is an extra writable root
        self.assertTrue(co._claude_author_cannot_write_claude_home())
        with patch.object(co, '_extra_writable_roots', return_value=[str(dotfiles)]):
            self.assertFalse(co._claude_author_cannot_write_claude_home())
        settings.unlink()
        (dotfiles / 'installed_plugins.json').write_text('{}')
        registry.symlink_to(dotfiles / 'installed_plugins.json')   # the plugin registry the same way
        with patch.object(co, '_extra_writable_roots', return_value=[str(dotfiles)]):
            self.assertFalse(co._claude_author_cannot_write_claude_home())
        with patch.object(co, '_extra_writable_roots', return_value=[str(self.h.root / 'elsewhere')]):
            self.assertTrue(co._claude_author_cannot_write_claude_home())

    def registry_queue(self, match):   # another process rewrites the plugin registry (not a normal plugin update) in that turn
        queue = self.h.root / 'plugins-queue.json'
        queue.write_text(json.dumps([{'plugins': [], 'unexpected': True}]))
        return {'FAKE_PLUGIN_UPDATES': str(queue), 'FAKE_PLUGIN_UPDATES_MATCH': match}

    def test_a_settings_and_plugin_registry_change_keeps_a_read_only_turn(self):
        # v3.8.2 (gg-pipeline WI-404): settings and registry changed together during a read-only turn; it used to hold
        result, state = self.launch(GATE, '--adversarial-gate', 'on', env=self.registry_queue(GATE))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state['status'], 'DONE')
        self.assertIn('NOTE: the Claude plugin registry changed during the gate turn; the read-only turn cannot write it, '
                      'so the turn is kept and the next turn starts from the new registry', result.stdout)
        [gate] = self.turns(state, 'gate')
        self.assertNotIn('error', gate)
        changes = gate['global_config_changes']
        self.assertEqual((changes['status'], changes['findings']), ('PASS', []))
        self.assertEqual(changes['concurrent_settings_change'], {'before': sha(self.old_settings), 'after': sha(NEW_SETTINGS)})
        self.assertEqual(set(changes['concurrent_plugins_change']), {'before', 'after'})
        self.assertNotEqual(changes['concurrent_plugins_change']['before'], changes['concurrent_plugins_change']['after'])

    def test_a_plugin_registry_change_alone_keeps_a_read_only_turn(self):
        queue_env = self.registry_queue(REVIEWER)
        command = self.h.command('--author-vendor', 'claude', '--reviewer-vendor', 'claude', '--gate-vendor', 'claude',
                                 '--shadow', 'off', '--adversarial-gate', 'off')
        result = subprocess.run(command, cwd=self.h.root, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env={**os.environ, **queue_env})
        state = json.loads((self.h.run_dir / 'state.json').read_text())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state['status'], 'DONE')
        first = self.turns(state, 'reviewer')[0]
        changes = first['global_config_changes']
        self.assertEqual((changes['status'], changes['findings']), ('PASS', []))
        self.assertIn('concurrent_plugins_change', changes)
        self.assertNotIn('concurrent_settings_change', changes)

    def test_a_sandboxed_claude_author_turn_with_settings_and_registry_changes_is_kept(self):   # V3184
        result, state = self.launch(AUTHOR, '--adversarial-gate', 'off', env=self.registry_queue(AUTHOR))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state['status'], 'DONE')
        self.assertIn('NOTE: the Claude plugin registry changed during the author turn; ' + rc.AUTHOR_CANNOT_WRITE + ', '
                      'so the turn is kept and the next turn starts from the new registry', result.stdout)
        [author] = self.turns(state, 'author')
        changes = author['global_config_changes']
        self.assertEqual((changes['status'], changes['findings']), ('PASS', []))
        self.assertEqual(changes['concurrent_settings_change'], {'before': sha(self.old_settings), 'after': sha(NEW_SETTINGS)})
        self.assertNotEqual(changes['concurrent_plugins_change']['before'], changes['concurrent_plugins_change']['after'])

    def test_the_next_turn_takes_a_fresh_baseline(self):
        result, state = self.launch(REVIEWER, '--adversarial-gate', 'off', '--exercise-revisions')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state['status'], 'DONE')
        first, second = self.turns(state, 'reviewer')[:2]
        self.assertEqual(first['global_config_changes']['concurrent_settings_change']['after'], sha(NEW_SETTINGS))
        self.assertEqual(second['global_claude_before']['claude_settings'], sha(NEW_SETTINGS))
        changes = second['global_config_changes']
        self.assertEqual((changes['status'], changes['findings']), ('PASS', []))
        self.assertNotIn('concurrent_settings_change', changes)


if __name__ == '__main__':
    unittest.main()

import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""0.5.4: Discord's own start at login, in its old and new form. Runs on every system with a fake registry;
the real registry, Discord and the real state folder are never read. All paths are synthetic."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import integration
from test_v020 import FakeRegistry

LOCAL = r'C:\Users\Ad Soyad\AppData\Local'
ROOT = LOCAL + r'\Discord'
OLD = '"%s\\Update.exe" --processStart Discord.exe' % ROOT
NEW = '"%s\\Discord.exe" --processStart Discord.exe --process-start-args "--start-inactive"' % ROOT
EXE = LOCAL + r'\DTunnel\DTunnel.exe'
BACKUP = 'discord-autostart-backup.json'


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.reg = FakeRegistry({(integration.RUN_KEY, 'Steam'): 'steam.exe -silent'})

        def delete(key, name):
            return self.reg.values.pop((key, name), None) is not None
        for name, target in (('WINDOWS', True), ('_reg_get', self.reg.get), ('_reg_set', self.reg.set),
                             ('_reg_delete', delete), ('state_root', lambda: self.folder),
                             ('discord_root', lambda: ROOT)):
            p = patch.object(integration, name, target)
            p.start()
            self.addCleanup(p.stop)

    def run_value(self, name='Discord'):
        return self.reg.get(integration.RUN_KEY, name)

    def set_run(self, value, name='Discord'):
        self.reg.set(integration.RUN_KEY, name, value)


class RecognitionTests(Base):
    def test_both_forms_of_discord(self):
        for value in (OLD, NEW, OLD.upper(), NEW.lower(), '"%s\\Discord.exe"' % ROOT,
                      OLD.replace('\\', '/'), '  ' + NEW,
                      '"%s\\Update.exe" --processStart "Discord.exe" --process-start-args "--start-inactive"' % ROOT):
            with self.subTest(value=value):
                self.assertTrue(integration._is_discord_autostart(value))

    def test_no_quotes_are_fine_only_without_a_space_in_the_path(self):
        for root, expected in ((ROOT, False), (r'C:\Users\ad\AppData\Local\Discord', True)):
            with self.subTest(root=root), patch.object(integration, 'discord_root', lambda: root):
                for tail in (r'\Update.exe --processStart Discord.exe', r'\Discord.exe --processStart Discord.exe',
                             r'\Discord.exe'):
                    self.assertIs(integration._is_discord_autostart(root + tail), expected)

    def test_everything_else_stays(self):
        for value in (None, 5, b'x', '', '   ', '"', '"%s' % ROOT, ROOT,
                      'Discord.exe --processStart Discord.exe',  # no folder: not proven to be Discord's
                      OLD.replace(r'\Discord\U', r'\DiscordPTB\U').replace('Discord.exe', 'DiscordPTB.exe'),
                      OLD.replace(r'\Discord\U', r'\DiscordCanary\U'),
                      NEW.replace(r'\Discord\D', r'\DiscordPTB\D'),
                      '"%s\\Update.exe" --processStart Other.exe' % ROOT,
                      '"%s\\Update.exe" --processStart Discord.exe.bak' % ROOT,
                      '"%s\\Update.exe" --uninstall' % ROOT,
                      '"%s\\Discord.exe.bak"' % ROOT, '"%s\\old\\Discord.exe"' % ROOT,
                      '"%s\\..\\Other\\Discord.exe"' % ROOT,
                      '"%s" --launch --autostart' % EXE,
                      '"%s\\DiscordTunnelPilot\\DiscordTunnel.exe" --launch --autostart' % LOCAL,
                      r'"%LOCALAPPDATA%\Discord\Discord.exe" --processStart Discord.exe', NEW + ' %EXTRA%',
                      r'"C:\Tools\Update.exe" --for discord',
                      r'"C:\Tools\helper.exe" "%s\Discord.exe"' % ROOT):
            with self.subTest(value=value):
                self.assertFalse(integration._is_discord_autostart(value))


class TakeOverTests(Base):
    def test_take_over_and_give_back_exactly_the_same_value(self):
        for value in (OLD, NEW):
            with self.subTest(value=value):
                self.set_run(value)
                integration.enable_autostart(EXE)
                self.assertIsNone(self.run_value())
                self.assertIn('--autostart', self.run_value('DTunnel'))
                integration.disable_autostart()  # switched off in the menu, or uninstall
                self.assertEqual(self.run_value(), value)
                self.assertIsNone(self.run_value('DTunnel'))
                self.assertFalse((self.folder / BACKUP).exists())
                self.assertEqual(self.run_value('Steam'), 'steam.exe -silent')

    def test_discord_installed_later_is_taken_over_at_the_next_check(self):
        integration.enable_autostart(EXE)
        self.set_run(NEW)
        self.assertTrue(integration.suppress_discord_autostart())
        self.assertIsNone(self.run_value())
        self.assertFalse(integration.suppress_discord_autostart())  # nothing left, the backup stays
        integration.disable_autostart()
        self.assertEqual(self.run_value(), NEW)

    def test_nothing_happens_while_our_autostart_is_off(self):
        self.set_run(NEW)
        self.assertFalse(integration.suppress_discord_autostart())
        self.assertEqual(self.run_value(), NEW)

    def test_foreign_value_is_neither_removed_nor_saved(self):
        for value in (NEW.replace(r'\Discord\D', r'\DiscordPTB\D'), r'"C:\Tools\Update.exe" --for discord'):
            with self.subTest(value=value):
                self.set_run(value)
                integration.enable_autostart(EXE)
                integration.disable_autostart()
                self.assertEqual(self.run_value(), value)
                self.assertFalse((self.folder / BACKUP).exists())

    def test_a_value_discord_wrote_meanwhile_wins_over_the_backup(self):
        self.set_run(OLD)
        integration.enable_autostart(EXE)
        self.set_run(NEW)
        integration.disable_autostart()
        self.assertEqual(self.run_value(), NEW)


class NameTakenTests(Base):
    def test_backup_survives_while_another_program_uses_the_name(self):
        canary = OLD.replace(r'\Discord\U', r'\DiscordCanary\U').replace('Discord.exe', 'DiscordCanary.exe')
        for other in (r'"C:\Tools\other.exe"', canary):
            with self.subTest(other=other):
                self.set_run(NEW)
                integration.enable_autostart(EXE)
                self.set_run(other)
                integration.disable_autostart()
                self.assertEqual(self.run_value(), other)
                self.reg.values.pop((integration.RUN_KEY, 'Discord'))
                self.assertTrue(integration.restore_discord_autostart())
                self.assertEqual(self.run_value(), NEW)


class UpgradeTests(Base):
    """State left by 0.5.3: our entry is on, the old value may be in the backup file."""

    def left_by_053(self, saved=None, current=None):
        self.set_run('"%s" --launch --autostart' % EXE, 'DTunnel')
        if saved is not None:
            (self.folder / BACKUP).write_text(json.dumps({'name': 'Discord', 'value': saved}), encoding='utf-8')
        if current is not None:
            self.set_run(current)

    def test_old_backup_is_given_back(self):
        # The second one passed the looser check of 0.5.3 (Discord was in another folder then).
        for saved in (OLD, r'"D:\Eski\Discord\Update.exe" --processStart Discord.exe'):
            with self.subTest(saved=saved):
                self.reg.values.pop((integration.RUN_KEY, 'Discord'), None)
                self.left_by_053(saved=saved)
                integration.disable_autostart()
                self.assertEqual(self.run_value(), saved)

    def test_new_form_that_053_left_on_is_taken_over_by_the_update(self):
        self.left_by_053(saved=OLD, current=NEW)
        integration.enable_autostart(EXE)  # what the in-app update does when start at login was on
        self.assertIsNone(self.run_value())
        integration.disable_autostart()
        self.assertEqual(self.run_value(), NEW)  # the current form, not the outdated one

    def test_damaged_or_foreign_backup_writes_nothing(self):
        for text in ('', '{', '{"value": 5}', '{"value": null}', json.dumps({'value': r'C:\Tools\other.exe'})):
            with self.subTest(text=text):
                self.left_by_053()
                (self.folder / BACKUP).write_text(text, encoding='utf-8')
                integration.disable_autostart()
                self.assertIsNone(self.run_value())


if __name__ == '__main__':
    unittest.main()

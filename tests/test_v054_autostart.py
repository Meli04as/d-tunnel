import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""0.5.4: Discord's own start at login, in its old and new form. Runs on every system with a fake registry;
the real registry, Discord and the real state folder are never read. All paths are synthetic."""
import json
import os
import subprocess
import tempfile
import threading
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
EXPAND = NEW.replace(LOCAL, '%LOCALAPPDATA%')
VARIABLES = {'LOCALAPPDATA': LOCAL, 'OTHER': r'C:\Other'}


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.reg = FakeRegistry({(integration.RUN_KEY, 'Steam'): 'steam.exe -silent'})

        def delete(key, name):
            return self.reg.values.pop((key, name), None) is not None
        for name, target in (('WINDOWS', True), ('_reg_read', self.reg.read), ('_reg_set', self.reg.set),
                             ('_reg_delete', delete), ('state_root', lambda: self.folder),
                             ('discord_root', lambda: ROOT), ('verified_root', lambda: Path(ROOT)),
                             ('signed_by_discord', lambda path: True),
                             ('verified_starter', lambda root: Path(root) / 'Discord.exe')):
            p = patch.object(integration, name, target)
            p.start()
            self.addCleanup(p.stop)

    def run_value(self, name='Discord'):
        return self.reg.get(integration.RUN_KEY, name)

    def set_run(self, value, name='Discord', kind=integration.REG_SZ):
        self.reg.set(integration.RUN_KEY, name, value, kind)

    def run_entry(self):
        return self.reg.read(integration.RUN_KEY, 'Discord')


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
                      r'"%OTHER%\Discord\Discord.exe"', r'"%UNKNOWN%\Discord\Discord.exe"',
                      r'%LOCALAPPDATA%\Discord\Discord.exe',  # no quotes, and a space once expanded
                      r'"%LOCALAPPDATA%\DiscordPTB\Discord.exe" --processStart Discord.exe',
                      r'"C:\Tools\Update.exe" --for discord',
                      r'"C:\Tools\helper.exe" "%s\Discord.exe"' % ROOT):
            with self.subTest(value=value), patch.dict(os.environ, VARIABLES):
                self.assertFalse(integration._is_discord_autostart(value))

    def test_variables_are_recognised(self):
        for value in (EXPAND, EXPAND.replace('LOCALAPPDATA', 'LocalAppData'), NEW + ' %EXTRA%',
                      r'"%LOCALAPPDATA%\Discord\Update.exe" --processStart Discord.exe'):
            with self.subTest(value=value), patch.dict(os.environ, VARIABLES):
                self.assertTrue(integration._is_discord_autostart(value))
        odd = r'C:\100%real%'  # a folder that really has such a name is compared as written
        with patch.dict(os.environ, {'real': 'x'}), patch.object(integration, 'discord_root', lambda: odd):
            self.assertTrue(integration._is_discord_autostart('"%s\\Discord.exe"' % odd))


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

    def test_another_apps_updater_in_discords_folder_is_left_on(self):
        with patch.object(integration, 'signed_by_discord', lambda path: False):
            self.set_run(OLD)
            integration.enable_autostart(EXE)
            self.assertEqual(self.run_value(), OLD)
            self.set_run(NEW)  # Discord.exe itself was verified with the folder
            integration.enable_autostart(EXE)
            self.assertIsNone(self.run_value())

    def test_another_apps_updater_never_replaces_the_saved_entry(self):
        self.set_run(NEW)
        integration.enable_autostart(EXE)
        self.set_run(OLD)
        with patch.object(integration, 'signed_by_discord', lambda path: False):
            integration.disable_autostart()
        self.assertEqual(self.run_value(), OLD)
        self.assertTrue((self.folder / BACKUP).exists())

    def test_an_entry_whose_program_is_not_proven_stays_and_the_saved_one_too(self):
        def no_answer(root):
            raise subprocess.TimeoutExpired('synthetic', 8)
        self.set_run(OLD)
        integration.enable_autostart(EXE)
        saved = (self.folder / BACKUP).read_text(encoding='utf-8')
        for name, starter in (('replaced client', lambda root: None), ('no answer', no_answer),
                              # rolled back Discord update: only the old Update.exe is there and in order
                              ('missing program', lambda root: Path(root) / 'Update.exe')):
            with self.subTest(name), patch.object(integration, 'verified_starter', starter):
                self.set_run(NEW)
                integration.enable_autostart(EXE)  # never fails halfway
                self.assertEqual(self.run_value(), NEW)
                self.assertEqual((self.folder / BACKUP).read_text(encoding='utf-8'), saved)

    def test_a_value_discord_wrote_meanwhile_wins_over_the_backup(self):
        self.set_run(OLD)
        integration.enable_autostart(EXE)
        self.set_run(NEW)
        integration.disable_autostart()
        self.assertEqual(self.run_value(), NEW)


class RegistryTypeTests(Base):
    def setUp(self):
        super().setUp()
        p = patch.dict(os.environ, VARIABLES)
        p.start()
        self.addCleanup(p.stop)

    def test_text_and_type_come_back_unchanged(self):
        for value, kind in ((EXPAND, integration.REG_EXPAND_SZ), (NEW, integration.REG_EXPAND_SZ),
                            (EXPAND, integration.REG_SZ), (NEW + ' 100% %1', integration.REG_SZ),
                            (NEW, integration.REG_SZ)):
            with self.subTest(value=value, kind=kind):
                self.set_run(value, kind=kind)
                integration.enable_autostart(EXE)
                self.assertEqual(self.run_entry(), (None, None))
                integration.disable_autostart()
                self.assertEqual(self.run_entry(), (value, kind))

    def test_other_types_are_left_alone(self):
        for value, kind in ((NEW, 7), (NEW, 0), (NEW.encode(), 3), (5, 4), ([NEW], 7), (None, 0)):
            with self.subTest(kind=kind, value=value):
                self.set_run(value, kind=kind)
                integration.enable_autostart(EXE)
                self.assertEqual(self.run_entry(), (value, kind))
                self.assertFalse((self.folder / BACKUP).exists())

    def test_other_type_written_meanwhile_is_not_overwritten(self):
        for value, kind in ((None, 0), (NEW, 7)):
            with self.subTest(kind=kind):
                self.set_run(NEW)
                integration.enable_autostart(EXE)
                self.set_run(value, kind=kind)
                integration.disable_autostart()
                self.assertEqual(self.run_entry(), (value, kind))
                self.assertTrue((self.folder / BACKUP).exists())


class SafeTakeOverTests(Base):
    def test_unverified_discord_is_not_taken_over(self):
        self.set_run(NEW)
        with patch.object(integration, 'verified_root', lambda: None):
            integration.enable_autostart(EXE)
            self.assertFalse(integration.suppress_discord_autostart())
        self.assertEqual(self.run_value(), NEW)
        self.assertFalse((self.folder / BACKUP).exists())

    def test_old_backup_needs_no_verified_discord(self):
        (self.folder / BACKUP).write_text(json.dumps({'name': 'Discord', 'value': OLD}), encoding='utf-8')
        with patch.object(integration, 'verified_root', lambda: None):
            integration.disable_autostart()
        self.assertEqual(self.run_value(), OLD)

    def test_switching_off_during_a_take_over_loses_nothing(self):
        integration.enable_autostart(EXE)
        self.set_run(NEW)
        replace, waiting = os.replace, []

        def switch_off_now(*names):
            replace(*names)  # the backup is there, the entry not removed yet
            thread = threading.Thread(target=integration.disable_autostart)
            thread.start()
            thread.join(.3)
            waiting.append((thread, thread.is_alive()))
        with patch.object(integration.os, 'replace', switch_off_now):
            self.assertTrue(integration.suppress_discord_autostart())
        waiting[0][0].join(5)
        self.assertTrue(waiting[0][1])  # had to wait for the take-over
        self.assertEqual(self.run_value(), NEW)
        self.assertIsNone(self.run_value('DTunnel'))

    def test_entry_changed_after_the_backup_is_not_removed(self):
        integration.enable_autostart(EXE)
        for value, kind in ((r'"C:\Tools\other.exe"', integration.REG_SZ), (NEW, integration.REG_EXPAND_SZ)):
            with self.subTest(value=value):
                self.set_run(NEW)
                replace = os.replace

                def change(*names):
                    replace(*names)
                    self.set_run(value, kind=kind)
                with patch.object(integration.os, 'replace', change):
                    self.assertFalse(integration.suppress_discord_autostart())
                self.assertEqual(self.run_entry(), (value, kind))

    def test_failed_backup_keeps_the_old_one_and_the_entry(self):
        self.set_run(OLD)
        integration.enable_autostart(EXE)
        before = (self.folder / BACKUP).read_bytes()
        self.set_run(NEW)
        with patch.object(integration.os, 'replace', side_effect=OSError('synthetic')), self.assertRaises(OSError):
            integration.suppress_discord_autostart()
        self.assertEqual(self.run_value(), NEW)
        self.assertEqual([item.name for item in self.folder.iterdir()], [BACKUP])
        self.assertEqual((self.folder / BACKUP).read_bytes(), before)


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

    def test_type_missing_in_an_old_backup_follows_the_text(self):
        for saved, kind in ((OLD, integration.REG_SZ), (OLD.replace(LOCAL, '%LOCALAPPDATA%'), integration.REG_EXPAND_SZ),
                            (OLD + ' 100%', integration.REG_SZ),
                            (OLD.replace('"', ''), integration.REG_SZ)):  # 0.5.3 took unquoted ones over too
            with self.subTest(saved=saved):
                self.reg.values.pop((integration.RUN_KEY, 'Discord'), None)
                self.left_by_053(saved=saved)
                integration.disable_autostart()
                self.assertEqual(self.run_entry(), (saved, kind))

    def test_backup_is_given_back_after_discord_moved(self):
        self.set_run(NEW)
        integration.enable_autostart(EXE)
        with patch.object(integration, 'discord_root', lambda: r'D:\Programs\Discord'):
            integration.disable_autostart()
        self.assertEqual(self.run_value(), NEW)

    def test_saved_value_of_another_edition_or_program_is_not_written(self):
        for saved in (NEW.replace(r'\Discord\D', r'\DiscordPTB\D'), OLD.replace(r'\Discord\U', r'\DiscordCanary\U'),
                      '"%s\\DiscordPTB.exe" --processStart Discord.exe' % ROOT,
                      r'"%EDITION%\Discord.exe"', OLD.replace('Start Discord', 'Start DiscordPTB'),
                      r'"C:\Tools\Update.exe" --for discord', '"C:\\Tools\\helper.exe" ' + NEW,
                      r'C:\Tools\helper.exe \x\Update.exe --processStart Discord.exe'):
            with self.subTest(saved=saved), patch.dict(os.environ, {'EDITION': LOCAL + r'\DiscordPTB'}):
                self.left_by_053(saved=saved)
                integration.disable_autostart()
                self.assertIsNone(self.run_value())

    def test_new_form_that_053_left_on_is_taken_over_by_the_update(self):
        self.left_by_053(saved=OLD, current=NEW)
        integration.enable_autostart(EXE)  # what the in-app update does when start at login was on
        self.assertIsNone(self.run_value())
        integration.disable_autostart()
        self.assertEqual(self.run_value(), NEW)  # the current form, not the outdated one

    def test_damaged_or_foreign_backup_writes_nothing(self):
        for text in ('', '{', '{"value": 5}', '{"value": null}', '[]', '5', json.dumps({'value': r'C:\Tools\other.exe'})):
            with self.subTest(text=text):
                self.left_by_053()
                (self.folder / BACKUP).write_text(text, encoding='utf-8')
                integration.disable_autostart()
                self.assertIsNone(self.run_value())


if __name__ == '__main__':
    unittest.main()

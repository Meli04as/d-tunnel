"""0.5.0 internal rename (DiscordTunnelPilot -> DTunnel, DiscordTunnel.exe -> DTunnel.exe, registry and
LaunchAgent names): migration of an old install. Synthetic data only; the real state folders, registry and
LaunchAgents are never touched (state_root, the registry helpers and Path.home are patched)."""
import json
import os
import plistlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import integration
import portable_app as app

OLD_LABEL = 'local.discordtunnel.pilot'
NEW_LABEL = 'app.dtunnel'
OLD_RUN = 'DiscordTunnel'
DISCORD = '"C:\\Users\\synthetic\\AppData\\Local\\Discord\\Update.exe" --processStart Discord.exe'


class FakeRegistry:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.kinds = {}  # registry type, where it is not REG_SZ

    def get(self, key, name):
        return self.values.get((key, name))

    def read(self, key, name):
        if (key, name) not in self.values:
            return None, None
        return self.values[(key, name)], self.kinds.get((key, name), integration.REG_SZ)

    def set(self, key, name, value, kind=None):
        self.values[(key, name)] = value
        self.kinds[(key, name)] = integration.REG_SZ if kind is None else kind

    def delete(self, key, name):
        return self.values.pop((key, name), None) is not None

    def delete_key(self, key):
        found = [item for item in self.values if item[0] == key]
        for item in found:
            del self.values[item]
        return bool(found)

    def keys(self):
        return {key for key, _ in self.values}


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.old = self.root / 'DiscordTunnelPilot'
        self.new = self.root / 'DTunnel'
        self.running = {}
        self.sent = []
        for target, value in (('portable_app.state_root', self.new),):
            started = patch(target, return_value=value)
            started.start()
            self.addCleanup(started.stop)
        for target, effect in (('portable_app.tunnel_running', lambda f: self.running.get(f, False)),
                               ('portable_app.app_running', lambda f: self.running.get(f, False)),
                               ('portable_app.send_request', self.fake_send)):
            started = patch(target, side_effect=effect)
            started.start()
            self.addCleanup(started.stop)
        started = patch('portable_app.time.sleep')
        started.start()
        self.addCleanup(started.stop)

    def fake_send(self, folder, what):
        self.sent.append((folder, what))
        self.running[folder] = False

    def make_old(self, version='0.4.9', exe=True, updates=False):
        self.old.mkdir()
        (self.old / 'installation.json').write_text(json.dumps({'product': 'DiscordTunnelPilot', 'version': version}))
        (self.old / 'ayarlar.json').write_text('{"synthetic": 1}')
        (self.old / 'tunnel.log').write_text('log line')
        (self.old / 'tunnel.log.1').write_text('older log line')
        (self.old / 'discord-autostart-backup.json').write_text('{"name": "Discord"}')
        (self.old / 'tarayici-profili' / 'Default').mkdir(parents=True)
        (self.old / 'tarayici-profili' / 'Default' / 'Prefs').write_text('profile')
        for name in ('istek-kapat.alindi', 'app.lock', 'status.json'):
            (self.old / name).write_text('runtime')
        if updates:
            (self.old / 'guncelleme').mkdir()
            (self.old / 'guncelleme' / 'DTunnel-9.9.9.exe').write_text('download')
        if exe:
            (self.old / 'DiscordTunnel.exe').write_text('old program')

    def tree(self, folder):
        return sorted(str(p.relative_to(folder)) for p in folder.rglob('*'))


class WindowsMigrationTests(Base):
    def setUp(self):
        super().setUp()
        started = patch('portable_app.WINDOWS', True)
        started.start()
        self.addCleanup(started.stop)
        started = patch('portable_app.autostart_enabled', return_value=False)
        started.start()
        self.addCleanup(started.stop)

    def test_everything_is_moved_not_deleted_and_old_folder_goes_when_empty(self):
        self.make_old()
        result = app.migrate_old_install()
        self.assertTrue(result['migrated'])
        self.assertFalse(self.old.exists())
        self.assertEqual((self.new / 'ayarlar.json').read_text(), '{"synthetic": 1}')
        self.assertEqual((self.new / 'tunnel.log').read_text(), 'log line')
        self.assertEqual((self.new / 'tunnel.log.1').read_text(), 'older log line')
        self.assertEqual((self.new / 'tarayici-profili/Default/Prefs').read_text(), 'profile')
        for name in ('istek-kapat.alindi', 'app.lock', 'status.json'):  # runtime files are not carried over
            self.assertFalse((self.new / name).exists())
        self.assertTrue((self.new / 'discord-autostart-backup.json').is_file())  # autostart backup survives
        self.assertEqual((self.new / 'onceki-surumler/DiscordTunnel.exe').read_text(), 'old program')
        self.assertFalse((self.new / 'DiscordTunnel.exe').exists())
        self.assertEqual(app.read_marker(self.new)['version'], '0.4.9')  # old marker accepted as ours

    def test_a_failing_move_rolls_everything_back_and_the_old_exe_stays_put(self):
        self.make_old()
        real = shutil.move

        def flaky(src, dst, *args, **kwargs):
            if Path(src).name == 'installation.json':  # the very last step fails: all earlier moves must undo
                raise PermissionError('synthetic lock')
            return real(src, dst, *args, **kwargs)
        with patch('portable_app.shutil.move', side_effect=flaky):
            with self.assertRaises(RuntimeError) as caught:
                app.migrate_old_install()
        self.assertIn('silinmedi', str(caught.exception))
        self.assertEqual((self.old / 'DiscordTunnel.exe').read_text(), 'old program')  # still runnable
        for name, text in (('tunnel.log', 'log line'), ('ayarlar.json', '{"synthetic": 1}'),
                           ('tarayici-profili/Default/Prefs', 'profile')):
            self.assertEqual((self.old / name).read_text(), text)
        self.assertTrue((self.old / 'installation.json').is_file())
        self.assertFalse((self.new / 'ayarlar.json').exists())
        self.assertFalse((self.new / 'onceki-surumler/DiscordTunnel.exe').exists())
        app.migrate_old_install()  # the retry works
        self.assertEqual((self.new / 'tunnel.log').read_text(), 'log line')
        self.assertEqual((self.new / 'ayarlar.json').read_text(), '{"synthetic": 1}')

    def test_preflight_blocks_before_anything_moves_when_a_file_is_in_use(self):
        self.make_old()
        real = os.rename

        def locked(src, dst):
            if Path(src).name == 'DiscordTunnel.exe':
                raise PermissionError('in use')
            return real(src, dst)
        with patch('portable_app.os.rename', side_effect=locked):
            with self.assertRaises(RuntimeError) as caught:
                app.migrate_old_install()
        self.assertIn('DiscordTunnel.exe', str(caught.exception))
        self.assertTrue((self.old / 'ayarlar.json').is_file())
        self.assertFalse((self.new / 'ayarlar.json').exists())

    def test_installer_folder_is_never_moved(self):
        self.make_old(updates=True)
        installer = self.old / 'guncelleme' / 'DTunnel-9.9.9.exe'
        app.migrate_old_install(update=True, keep=[installer])
        self.assertEqual(installer.read_text(), 'download')
        self.assertTrue((self.old / 'guncelleme').is_dir())  # old folder stays (not empty)
        self.assertTrue((self.new / 'ayarlar.json').is_file())

    def test_item_holding_the_running_installer_or_mount_stays(self):
        self.make_old()
        (self.old / 'mount' / 'x').mkdir(parents=True)
        app.migrate_old_install(update=True, keep=[self.old / 'mount' / 'x'])
        self.assertTrue((self.old / 'mount' / 'x').is_dir())
        self.assertFalse((self.new / 'mount').exists())

    def test_old_settings_win_over_a_fresh_new_folder_and_the_old_log_is_kept_aside(self):
        self.make_old()
        self.new.mkdir()  # setup_logging() creates this before install runs
        (self.new / 'tunnel.log').write_text('fresh log')
        (self.new / 'ayarlar.json').write_text('{"fresh": 1}')
        app.migrate_old_install()
        self.assertEqual((self.new / 'ayarlar.json').read_text(), '{"synthetic": 1}')
        self.assertEqual((self.new / 'eski-kurulum/ayarlar.json').read_text(), '{"fresh": 1}')  # parked, not lost
        self.assertEqual((self.new / 'tunnel.log').read_text(), 'fresh log')
        self.assertEqual((self.new / 'tunnel.log.eski').read_text(), 'log line')

    def test_completed_new_install_keeps_its_own_settings(self):
        self.make_old()
        self.new.mkdir()
        (self.new / 'installation.json').write_text(json.dumps({'product': 'DTunnel', 'version': '0.5.0'}))
        (self.new / 'ayarlar.json').write_text('{"mine": 1}')
        app.migrate_old_install()
        self.assertEqual((self.new / 'ayarlar.json').read_text(), '{"mine": 1}')
        self.assertEqual((self.new / 'eski-kurulum/ayarlar.json').read_text(), '{"synthetic": 1}')

    def test_existing_new_folder_is_not_overwritten(self):
        self.make_old()
        self.new.mkdir()
        (self.new / 'ayarlar.json').write_text('{"newer": true}')
        (self.new / 'installation.json').write_text(json.dumps({'product': 'DTunnel', 'version': '0.5.0'}))
        app.migrate_old_install()
        self.assertEqual((self.new / 'ayarlar.json').read_text(), '{"newer": true}')
        self.assertEqual((self.new / 'eski-kurulum/ayarlar.json').read_text(), '{"synthetic": 1}')
        self.assertEqual(app.read_marker(self.new)['version'], '0.5.0')
        self.assertEqual(json.loads((self.new / 'eski-kurulum/installation.json').read_text())['version'], '0.4.9')
        self.assertEqual((self.new / 'tunnel.log').read_text(), 'log line')  # no clash: moved normally
        self.assertFalse(self.old.exists())

    def test_second_conflict_does_not_overwrite_the_first_leftover(self):
        self.make_old()
        self.new.mkdir()
        (self.new / 'ayarlar.json').write_text('new')
        (self.new / 'installation.json').write_text(json.dumps({'product': 'DTunnel', 'version': '0.5.0'}))
        (self.new / 'eski-kurulum').mkdir()
        (self.new / 'eski-kurulum/ayarlar.json').write_text('first leftover')
        app.migrate_old_install()
        self.assertEqual((self.new / 'eski-kurulum/ayarlar.json').read_text(), 'first leftover')
        self.assertEqual((self.new / 'eski-kurulum/ayarlar.json.1').read_text(), '{"synthetic": 1}')

    def test_second_run_and_missing_old_install_are_noops(self):
        self.assertFalse(app.migrate_old_install()['migrated'])
        self.assertFalse(self.new.exists())  # nothing created without an old install
        self.make_old()
        self.assertTrue(app.migrate_old_install()['migrated'])
        before = self.tree(self.new)
        self.assertFalse(app.migrate_old_install()['migrated'])
        self.assertEqual(self.tree(self.new), before)
        self.assertEqual(self.sent, [])

    def test_foreign_or_unmarked_old_folder_is_left_alone(self):
        self.old.mkdir()
        (self.old / 'installation.json').write_text(json.dumps({'product': 'SomethingElse'}))
        (self.old / 'data.txt').write_text('not ours')
        self.assertFalse(app.migrate_old_install()['migrated'])
        self.assertEqual((self.old / 'data.txt').read_text(), 'not ours')
        (self.old / 'installation.json').unlink()
        self.assertFalse(app.migrate_old_install()['migrated'])
        self.assertTrue((self.old / 'data.txt').is_file())
        self.assertFalse(self.new.exists())

    def test_running_old_app_is_asked_to_close_in_its_own_folder(self):
        self.make_old()
        self.running[self.old] = True
        result = app.migrate_old_install(update=True)  # update: no question
        self.assertEqual(self.sent, [(self.old, 'kapat')])
        self.assertTrue(result['was_running'] and result['was_app'])
        self.assertTrue((self.new / 'ayarlar.json').is_file())

    def test_running_old_app_that_will_not_close_blocks_with_a_clear_message(self):
        self.make_old()
        self.running[self.old] = True
        with patch('portable_app.send_request'), patch('portable_app.wait_until', return_value=False), \
                patch('portable_app.stop_other_copies'):
            with self.assertRaises(RuntimeError) as caught:
                app.migrate_old_install(update=True)
        self.assertIn('kapanmadı', str(caught.exception))
        self.assertTrue((self.old / 'ayarlar.json').is_file())  # nothing moved
        self.assertFalse(self.new.exists())

    def test_manual_install_asks_before_closing_a_running_old_tunnel(self):
        self.make_old()
        self.running[self.old] = True
        with patch('portable_app.ask', return_value=False) as ask:
            with self.assertRaises(RuntimeError):
                app.migrate_old_install()
        ask.assert_called_once()
        self.assertEqual(self.sent, [])
        self.assertTrue((self.old / 'ayarlar.json').is_file())


@unittest.skipUnless(sys.platform == 'win32', 'Windows install flow')
class WindowsUpdateFromOldNamesTests(Base):
    def run_update(self, running=True, autostart=True, version='0.4.9'):
        self.make_old(version=version, updates=True)
        self.running[self.old] = running
        setup = self.old / 'guncelleme' / 'DTunnel-9.9.9.exe'  # the in-app updater starts it from here
        setup.write_text('new build')
        calls = {}
        with patch('portable_app.discord_root', return_value=self.root), patch('portable_app.byedpi_path'), \
                patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', str(setup)), \
                patch('portable_app.autostart_enabled', return_value=autostart), \
                patch('portable_app.enable_autostart') as enable, \
                patch('portable_app.shortcut_paths', return_value=[self.root / 'D-Tunnel.lnk']), \
                patch('portable_app.old_shortcut_paths', return_value=[self.root / 'Discord Tunnel.lnk']), \
                patch('portable_app.make_shortcut') as make, patch('portable_app.remove_shortcut') as remove, \
                patch('portable_app.register_uninstall') as register, \
                patch('portable_app.ask') as ask, patch('portable_app.show'), \
                patch('portable_app.spawn_detached') as spawn:
            app.install(update=True)
            calls.update(enable=enable, make=make, remove=remove, register=register, ask=ask, spawn=spawn)
        return calls

    def test_update_from_a_running_old_named_copy_closes_it_and_renames_everything(self):
        calls = self.run_update()
        self.assertEqual(self.sent, [(self.old, 'kapat')])  # the OLD copy listens in its own folder
        calls['ask'].assert_not_called()
        exe = self.new / 'DTunnel.exe'
        self.assertEqual(exe.read_text(), 'new build')
        self.assertEqual((self.new / 'onceki-surumler/DiscordTunnel.exe').read_text(), 'old program')
        self.assertEqual((self.new / 'ayarlar.json').read_text(), '{"synthetic": 1}')
        self.assertEqual(json.loads((self.new / 'installation.json').read_text())['product'], 'DTunnel')
        self.assertEqual((self.old / 'guncelleme/DTunnel-9.9.9.exe').read_text(), 'new build')  # left in place
        calls['enable'].assert_called_once_with(exe)  # autostart re-created under the new name
        self.assertEqual(calls['spawn'].call_args[0][0], [str(exe), '--launch'])
        make_args = calls['make'].call_args[0]
        self.assertEqual(make_args[1], exe)
        self.assertIn(self.old / 'DiscordTunnel.exe', make_args[3])  # a shortcut to the old exe is re-pointed
        removed = {call[0][1] for call in calls['remove'].call_args_list}
        self.assertIn(self.old / 'DiscordTunnel.exe', removed)  # old-named shortcut to the old exe goes
        calls['register'].assert_called_once()

    def test_update_that_is_not_newer_is_refused_before_anything_moves(self):
        with self.assertRaises(RuntimeError):
            self.run_update(version='9.9.9')
        self.assertTrue((self.old / 'ayarlar.json').is_file())
        self.assertEqual(self.sent, [])
        self.assertFalse(self.new.exists())

    def test_failed_exe_swap_restores_the_old_install(self):
        with patch('portable_app.replace_file', side_effect=RuntimeError('Eski program dosyası hâlâ kullanımda')):
            with self.assertRaises(RuntimeError):
                self.run_update()
        self.assertEqual((self.old / 'DiscordTunnel.exe').read_text(), 'old program')
        self.assertEqual(json.loads((self.old / 'installation.json').read_text())['product'], 'DiscordTunnelPilot')
        self.assertEqual((self.old / 'ayarlar.json').read_text(), '{"synthetic": 1}')
        self.assertFalse((self.new / 'ayarlar.json').exists())

    def test_idle_old_copy_update_does_not_start_the_app(self):
        calls = self.run_update(running=False, autostart=False)
        self.assertEqual(self.sent, [])
        calls['spawn'].assert_not_called()
        calls['enable'].assert_not_called()
        self.assertTrue((self.new / 'DTunnel.exe').is_file())


@unittest.skipUnless(sys.platform == 'win32', 'Windows registry module')
class RegistryNameTests(unittest.TestCase):
    def setUp(self):
        self.reg = FakeRegistry({(integration.RUN_KEY, 'Discord'): DISCORD,
                                 (integration.RUN_KEY, OLD_RUN): '"C:/old/DiscordTunnel.exe" --launch --autostart',
                                 (integration.OLD_UNINSTALL_KEY, 'DisplayName'): 'D-Tunnel'})
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for name, target in (('_reg_read', self.reg.read), ('_reg_set', self.reg.set),
                             ('_reg_delete', self.reg.delete), ('_reg_delete_key', self.reg.delete_key)):
            started = patch('integration.' + name, side_effect=target)
            started.start()
            self.addCleanup(started.stop)
        started = patch('integration.state_root', return_value=Path(self.temp.name))
        started.start()
        self.addCleanup(started.stop)
        root = Path('C:\\Users\\synthetic\\AppData\\Local\\Discord')
        for name, value in (('verified_root', root), ('signed_by_discord', True)):  # no real query
            started = patch('integration.' + name, return_value=value)
            started.start()
            self.addCleanup(started.stop)
        started = patch('integration.discord_root', return_value='C:\\Users\\synthetic\\AppData\\Local\\Discord')
        started.start()
        self.addCleanup(started.stop)

    def test_names(self):
        self.assertEqual(integration.OUR_RUN, 'DTunnel')
        self.assertTrue(integration.UNINSTALL_KEY.endswith('\\Uninstall\\DTunnel'))
        self.assertTrue(integration.OLD_UNINSTALL_KEY.endswith('\\Uninstall\\DiscordTunnelPilot'))

    def test_autostart_is_repointed_and_discord_backup_keeps_working(self):
        self.assertTrue(integration.autostart_enabled())  # the old value counts as "was on"
        integration.enable_autostart(Path('C:/new/DTunnel.exe'))
        self.assertIn('DTunnel.exe', self.reg.get(integration.RUN_KEY, 'DTunnel'))
        self.assertIsNone(self.reg.get(integration.RUN_KEY, OLD_RUN))
        self.assertIsNone(self.reg.get(integration.RUN_KEY, 'Discord'))  # Discord's entry taken over, as before
        backup = Path(self.temp.name) / 'discord-autostart-backup.json'
        self.assertTrue(backup.is_file())
        integration.disable_autostart()
        self.assertEqual(self.reg.get(integration.RUN_KEY, 'Discord'), DISCORD)  # restored from the moved backup
        self.assertFalse(integration.autostart_enabled())

    def test_a_foreign_value_under_the_old_run_name_is_left_alone(self):
        self.reg.set(integration.RUN_KEY, OLD_RUN, 'C:/other/tool.exe')
        self.assertFalse(integration.autostart_enabled())
        integration.enable_autostart(Path('C:/new/DTunnel.exe'))
        integration.disable_autostart()
        self.assertEqual(self.reg.get(integration.RUN_KEY, OLD_RUN), 'C:/other/tool.exe')

    def test_disable_removes_a_left_over_old_value_too(self):
        integration.disable_autostart()
        self.assertIsNone(self.reg.get(integration.RUN_KEY, OLD_RUN))
        self.assertIsNone(self.reg.get(integration.RUN_KEY, 'DTunnel'))

    def test_uninstall_entry_moves_to_the_new_key(self):
        integration.register_uninstall(Path('C:/new/DTunnel.exe'), '0.5.0', 100)
        self.assertEqual(self.reg.get(integration.UNINSTALL_KEY, 'DisplayName'), 'D-Tunnel')
        self.assertIn('DTunnel.exe', self.reg.get(integration.UNINSTALL_KEY, 'UninstallString'))
        self.assertNotIn(integration.OLD_UNINSTALL_KEY, self.reg.keys())
        integration.register_uninstall(Path('C:/new/DTunnel.exe'), '0.5.0', 100)  # twice: still one entry
        self.assertEqual(self.reg.keys() & {integration.UNINSTALL_KEY, integration.OLD_UNINSTALL_KEY},
                         {integration.UNINSTALL_KEY})

    def test_unregister_removes_both_keys_only(self):
        self.reg.set(integration.UNINSTALL_KEY, 'DisplayName', 'D-Tunnel')
        self.reg.set(r'Software\Microsoft\Windows\CurrentVersion\Uninstall\Other', 'DisplayName', 'Other')
        integration.unregister_uninstall()
        self.assertEqual(self.reg.keys() & {integration.UNINSTALL_KEY, integration.OLD_UNINSTALL_KEY}, set())
        self.assertIn(r'Software\Microsoft\Windows\CurrentVersion\Uninstall\Other', self.reg.keys())


class MacNameTests(Base):
    """Mac behaviour, exercised with the Mac branch forced on (works on any host)."""

    def setUp(self):
        super().setUp()
        self.home = self.root / 'home'
        (self.home / 'Library/LaunchAgents').mkdir(parents=True)
        for started in (patch('portable_app.WINDOWS', False), patch('integration.WINDOWS', False),
                        patch.object(Path, 'home', return_value=self.home)):
            started.start()
            self.addCleanup(started.stop)

    def plist(self, label):
        return self.home / 'Library/LaunchAgents' / (label + '.plist')

    def test_old_bundle_executable_names_are_still_ours(self):
        for name, ours in (('DiscordTunnelPilot', True), ('DiscordTunnel', True), ('DTunnel', True), ('Other', False)):
            bundle = self.root / ('B-' + name + '.app')
            (bundle / 'Contents/MacOS').mkdir(parents=True)
            (bundle / 'Contents/MacOS' / name).write_text('x')
            self.assertEqual(app.is_our_bundle(bundle), ours, name)

    def test_copy_over_an_old_bundle_keeps_the_old_one_as_backup(self):
        source, target = self.root / 'src.app', self.root / 'apps/D-Tunnel.app'
        for path, name, text in ((source, 'DTunnel', 'new'), (target, 'DiscordTunnelPilot', 'old')):
            (path / 'Contents/MacOS').mkdir(parents=True)
            (path / 'Contents/MacOS' / name).write_text(text)
        app.copy_mac_bundle(source, target, True, self.root / 'backup')
        self.assertEqual((target / 'Contents/MacOS/DTunnel').read_text(), 'new')
        kept = list((self.root / 'backup').iterdir())
        self.assertEqual((kept[0] / 'Contents/MacOS/DiscordTunnelPilot').read_text(), 'old')

    def test_old_launch_agent_becomes_the_new_label(self):
        self.plist(OLD_LABEL).write_bytes(plistlib.dumps({'Label': OLD_LABEL, 'ProgramArguments': ['/old']}))
        self.assertTrue(integration.autostart_enabled())
        exe = Path('/Applications/D-Tunnel.app/Contents/MacOS/DTunnel')
        integration.enable_autostart(exe)
        data = plistlib.loads(self.plist(NEW_LABEL).read_bytes())
        self.assertEqual(data['Label'], NEW_LABEL)
        self.assertEqual(data['ProgramArguments'][0], str(exe))
        self.assertFalse(self.plist(OLD_LABEL).exists())
        integration.disable_autostart()
        self.assertFalse(self.plist(NEW_LABEL).exists())

    def test_disable_cleans_a_left_over_old_agent_but_not_a_foreign_one(self):
        self.plist(OLD_LABEL).write_bytes(plistlib.dumps({'Label': OLD_LABEL}))
        integration.disable_autostart()
        self.assertFalse(self.plist(OLD_LABEL).exists())
        self.plist(OLD_LABEL).write_bytes(plistlib.dumps({'Label': 'someone.else'}))
        with self.assertRaises(RuntimeError):
            integration.disable_autostart()
        self.assertTrue(self.plist(OLD_LABEL).exists())

    def test_mac_state_folder_moves_and_no_exe_goes_to_previous_versions(self):
        self.make_old(exe=False)
        (self.old / 'ayarlar.json').write_text('{"dock_gizle": true, "tam_disk_soruldu": "0.5.0"}')
        (self.old / 'onceki-surumler.noindex').mkdir()
        (self.old / 'onceki-surumler.noindex/D-Tunnel.app.previous-1').mkdir()
        with patch('portable_app.autostart_enabled', return_value=True):
            result = app.migrate_old_install()
        self.assertTrue(result['migrated'] and result['was_autostart'])
        self.assertFalse(self.old.exists())
        self.assertTrue((self.new / 'onceki-surumler.noindex/D-Tunnel.app.previous-1').is_dir())
        self.assertFalse((self.new / 'onceki-surumler').exists())
        # New bundle id = macOS forgets Full Disk Access: the once-per-version question must come again.
        self.assertEqual(json.loads((self.new / 'ayarlar.json').read_text()), {'dock_gizle': True})

    def test_state_root_names(self):
        import platform_support
        with patch('platform_support.WINDOWS', False), patch.object(Path, 'home', return_value=self.home):
            self.assertEqual(platform_support.state_root(), self.home / 'Library/Application Support/DTunnel')

    def test_spec_uses_new_names(self):
        text = (Path(__file__).resolve().parents[1] / 'DTunnel-mac.spec').read_text(encoding='utf-8')
        self.assertIn("name='DTunnel'", text)
        self.assertIn("bundle_identifier='app.dtunnel'", text)
        self.assertNotIn("name='DiscordTunnelPilot'", text)


class MiscNameTests(Base):
    def test_marker_accepts_both_products_and_writes_the_new_one(self):
        self.new.mkdir()
        marker = self.new / 'installation.json'
        for product in ('DiscordTunnelPilot', 'DTunnel'):
            marker.write_text(json.dumps({'product': product, 'version': '0.4.0'}))
            self.assertEqual(app.read_marker(self.new)['version'], '0.4.0')
        marker.write_text(json.dumps({'product': 'Other'}))
        with self.assertRaises(RuntimeError):
            app.read_marker(self.new)
        app.write_marker(marker)
        self.assertEqual(json.loads(marker.read_text())['product'], 'DTunnel')

    def test_old_state_root_is_the_sibling_with_the_old_name(self):
        self.assertEqual(app.old_state_root(), self.old)

    def test_tray_icon_id_is_new(self):
        text = (Path(__file__).resolve().parents[1] / 'src/tray.py').read_text(encoding='utf-8')
        self.assertIn("pystray.Icon('DTunnel'", text)
        self.assertNotIn('DiscordTunnel', text)

    def test_shortcut_script_repoints_shortcuts_to_the_old_exe_only(self):
        with patch('portable_app.powershell') as ps:
            app.make_shortcut(Path('C:/d/D-Tunnel.lnk'), Path('C:/n/DTunnel.exe'), Path('C:/n/DTunnel.exe'),
                              (Path('C:/o/DiscordTunnel.exe'),))
        script = ps.call_args[0][0]
        self.assertIn('DiscordTunnel.exe', script)
        self.assertIn('-notcontains', script)  # a foreign target is still refused
        self.assertIn('Foreign shortcut preserved', script)

    def test_stop_other_copies_looks_for_both_exe_names(self):
        with patch('portable_app.powershell', return_value=[]) as ps:
            app.stop_other_copies(self.new)
        self.assertIn('DTunnel.exe', ps.call_args[0][0])
        self.assertIn('DiscordTunnel.exe', ps.call_args[0][0])


class UninstallBothTests(Base):
    def test_uninstall_cleans_new_and_old_names_but_only_named_files(self):
        self.make_old()
        self.new.mkdir()
        (self.new / 'installation.json').write_text(json.dumps({'product': 'DTunnel'}))
        with patch('portable_app.WINDOWS', True), patch('portable_app.ask', return_value=True), \
                patch('portable_app.disable_autostart') as disable, \
                patch('portable_app.shortcut_paths', return_value=[]), \
                patch('portable_app.unregister_uninstall') as unreg, \
                patch('portable_app.subprocess.Popen') as popen, patch('portable_app.show'):
            self.assertTrue(app.uninstall())
        disable.assert_called_once()
        unreg.assert_called_once()
        script = popen.call_args[0][0][-1]
        self.assertIn(str(self.new), script)
        self.assertIn(str(self.old), script)
        self.assertIn("'DiscordTunnel.exe'", script)
        self.assertIn("'DTunnel.exe'", script)
        self.assertNotIn('recurse', script.lower())
        self.assertNotIn('discord-autostart-backup', script)
        self.assertIn("DiscordTunnel*.exe", script)  # our own old program copies in onceki-surumler
        self.assertNotIn("eski-kurulum", script)  # user data is never touched
        self.assertTrue((self.old / 'ayarlar.json').is_file())  # the script runs later; nothing deleted here

    def test_uninstall_also_cleans_an_old_folder_that_only_keeps_our_installer(self):
        self.old.mkdir()
        (self.old / 'guncelleme').mkdir()
        self.new.mkdir()
        (self.new / 'installation.json').write_text(json.dumps({'product': 'DTunnel'}))
        with patch('portable_app.WINDOWS', True), patch('portable_app.ask', return_value=True), \
                patch('portable_app.disable_autostart'), patch('portable_app.shortcut_paths', return_value=[]), \
                patch('portable_app.unregister_uninstall'), \
                patch('portable_app.subprocess.Popen') as popen, patch('portable_app.show'):
            app.uninstall()
        self.assertIn(str(self.old), popen.call_args[0][0][-1])

    def test_uninstall_ignores_an_old_folder_that_is_not_ours(self):
        self.old.mkdir()
        (self.old / 'installation.json').write_text(json.dumps({'product': 'Other'}))
        self.new.mkdir()
        (self.new / 'installation.json').write_text(json.dumps({'product': 'DTunnel'}))
        with patch('portable_app.WINDOWS', True), patch('portable_app.ask', return_value=True), \
                patch('portable_app.disable_autostart'), patch('portable_app.shortcut_paths', return_value=[]), \
                patch('portable_app.unregister_uninstall'), \
                patch('portable_app.subprocess.Popen') as popen, patch('portable_app.show'):
            app.uninstall()
        self.assertNotIn(str(self.old), popen.call_args[0][0][-1])


if __name__ == '__main__':
    unittest.main()

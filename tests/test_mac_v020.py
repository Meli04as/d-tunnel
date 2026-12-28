import os; os.environ['DT_HEADLESS'] = '1'  # never open windows or close the real Discord
"""0.2.0 macOS flows with a synthetic HOME: LaunchAgent, install prompts, uninstall to Trash, report.
Never touches the real ~/Library/LaunchAgents, ~/Applications, Discord or the network."""
import json
import plistlib
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import integration
import platform_support as ps
import portable_app as app
import report

LABEL = 'app.dtunnel'


@unittest.skipIf(sys.platform != 'darwin', 'macOS only')
class MacV020Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve() / 'home'
        self.home.mkdir()
        env = patch.dict(os.environ, {'HOME': str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        # 0.2.4: install() prefers the real /Applications when writable. Tests must never touch it:
        # fake system dir under the temp folder, and /Applications reported as not writable.
        real_access = os.access
        for p in (patch('portable_app.mac_app_dirs', return_value=[Path(self.temp.name) / 'system-Applications',
                                                                 self.home / 'Applications']),
                  patch('portable_app.os.access', side_effect=lambda path, mode, *a, **k:
                        False if str(path) == '/Applications' else real_access(path, mode, *a, **k))):
            p.start()
            self.addCleanup(p.stop)
        self.discord = Path(self.temp.name) / 'Discord.app'
        self.discord.mkdir()
        self.binary = Path(self.temp.name) / 'ciadpi'
        self.binary.write_text('x')
        for target, value in (('portable_app.discord_root', self.discord),
                              ('portable_app.byedpi_path', self.binary)):
            p = patch(target, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def bundle(self):
        bundle = Path(self.temp.name) / 'src' / 'DTunnel.app'
        (bundle / 'Contents/MacOS').mkdir(parents=True)
        exe = bundle / 'Contents/MacOS/DTunnel'
        exe.write_text('bin')
        return bundle, exe

    def agent(self):
        return self.home / 'Library/LaunchAgents' / (LABEL + '.plist')

    def install(self, answers):
        bundle, exe = self.bundle()
        with patch.object(sys, 'frozen', True, create=True), \
                patch.object(sys, 'executable', str(exe)), \
                patch('portable_app.ask', side_effect=answers) as ask, \
                patch('portable_app.subprocess.Popen') as popen:
            app.install()
        return ask, popen

    def test_launch_agent_enable_disable_roundtrip(self):
        exe = self.home / 'Applications/D-Tunnel.app/Contents/MacOS/DTunnel'
        self.assertFalse(integration.autostart_enabled())
        integration.enable_autostart(exe)
        data = plistlib.loads(self.agent().read_bytes())
        self.assertEqual(data['Label'], LABEL)
        self.assertEqual(data['ProgramArguments'], [str(exe), '--launch', '--autostart'])
        self.assertTrue(data['RunAtLoad'])
        self.assertTrue(integration.autostart_enabled())
        integration.disable_autostart()
        self.assertFalse(self.agent().exists())
        integration.disable_autostart()  # idempotent

    def test_foreign_launch_agent_is_preserved(self):
        self.agent().parent.mkdir(parents=True)
        self.agent().write_bytes(plistlib.dumps({'Label': 'com.example.other', 'ProgramArguments': ['/bin/true']}))
        with self.assertRaises(RuntimeError):
            integration.disable_autostart()
        self.assertTrue(self.agent().exists())

    def test_install_yes_autostart_no_launch(self):
        ask, popen = self.install([True, False])
        self.assertEqual(ask.call_count, 2)
        data = plistlib.loads(self.agent().read_bytes())
        target = self.home / 'Applications/D-Tunnel.app/Contents/MacOS/DTunnel'
        self.assertEqual(data['ProgramArguments'][0], str(target))
        self.assertTrue(target.is_file())
        popen.assert_not_called()  # nothing launched (no Discord quit/open)

    def test_install_no_autostart_writes_no_agent(self):
        self.install([False, False])
        self.assertFalse(self.agent().exists())
        self.assertTrue((app.state_root() / 'installation.json').is_file())

    def test_install_launch_uses_open_of_our_app_only(self):
        _, popen = self.install([False, True])
        args = popen.call_args[0][0]
        self.assertEqual(args[:2], ['/usr/bin/open', '-n'])
        self.assertTrue(args[2].endswith('D-Tunnel.app'))
        self.assertEqual(args[-2:], ['--args', '--launch'])

    def test_missing_discord_asks_and_never_installs(self):
        with patch('portable_app.discord_root', return_value=self.home / 'absent'), \
                patch('portable_app.ask', return_value=False), patch('portable_app.open_url') as opened:
            with self.assertRaises(RuntimeError):
                app.install()
        opened.assert_not_called()
        self.assertFalse((app.state_root() / 'installation.json').exists())

    def seed_installed(self):
        self.install([True, False])
        self.assertTrue(self.agent().exists())
        (self.home / 'Library/Application Support/DTunnel/tunnel.log').write_text('x')

    def test_uninstall_trashes_app_removes_agent_and_state_only(self):
        self.seed_installed()
        for name in ('hata-raporu.json', 'discord-dock.txt', 'dock-gizle.js', 'tunnel.log.eski'):
            (app.state_root() / name).write_text('x')
        self.keep_version()
        (app.state_root() / 'tarayici-profili').mkdir()  # the browser profile is user data: kept
        keep = self.home / 'Applications/Other.app'
        keep.mkdir(parents=True)
        trashed = []
        with patch('portable_app.ask', return_value=True), patch('portable_app._trash', side_effect=lambda p: (trashed.append(p), shutil.move(p, self.temp.name))), \
                patch('portable_app.show'), patch('portable_app.quit_discord') as quit_:
            self.assertTrue(app.uninstall())
        self.assertEqual([p.name for p in trashed], ['D-Tunnel.app', 'D-Tunnel.app.previous-1'])
        self.assertEqual([p.name for p in app.state_root().iterdir()], ['tarayici-profili'])
        self.assertFalse(self.agent().exists())
        self.assertFalse((app.state_root() / 'installation.json').exists())
        self.assertTrue(keep.exists() and self.discord.exists())
        quit_.assert_not_called()

    def test_install_and_uninstall_stop_leftover_helpers_first(self):
        # Before the old bundle moves: afterwards its helper cannot be identified any more.
        helper = self.home / 'Applications/D-Tunnel.app' / app.helper_guard.BUNDLED
        steps, copy = [], app.copy_mac_bundle
        with patch('portable_app.stop_orphan_helpers', side_effect=lambda path: steps.append(path)), \
                patch('portable_app.copy_mac_bundle', side_effect=lambda *a: (steps.append('copy'), copy(*a))):
            self.install([False, False])
            self.assertEqual(steps, [helper, 'copy'])
            steps.clear()
            with patch('portable_app.ask', return_value=True), patch('portable_app.show'), \
                    patch('portable_app._trash', side_effect=lambda path: steps.append(path.name)):
                app.uninstall()
        self.assertEqual(steps, [helper, 'D-Tunnel.app'])

    def test_uninstall_from_the_menu_leaves_no_folder(self):
        for browser_profile in (False, True):
            with self.subTest(browser_profile=browser_profile):
                folder = app.state_root()
                folder.mkdir(parents=True)
                app.write_marker(folder / 'installation.json')
                if browser_profile:
                    (folder / 'tarayici-profili').mkdir()
                actions = {}

                class FakeTray:
                    state = text = ''

                    def __init__(self, version, menu, *_):
                        actions.update(menu)

                    def set(self, *_): pass

                    def notify(self, *_): pass

                    def run(self, worker): worker()

                async def tunnel(autostart, ui, stop):
                    app.status_write(folder, 'running')
                    actions['uninstall']()  # the menu item, while the tunnel runs
                    self.assertTrue(stop.is_set())
                    app.status_write(folder, 'closed')  # what supervise() does last
                with patch('portable_app.Tray', FakeTray), patch('portable_app.supervise', tunnel), \
                        patch('portable_app.error_report.init'), patch('portable_app.error_report.install_hooks'), \
                        patch('portable_app.threading.Thread'), patch('portable_app.restore_dock_patch'), \
                        patch('portable_app.installed_browsers', return_value=[]), \
                        patch('portable_app.ask', return_value=True), patch('portable_app.show'):
                    app.run_app()
                self.assertEqual([p.name for p in folder.iterdir()] if folder.exists() else None,
                                 ['tarayici-profili'] if browser_profile else None)

    def test_uninstall_that_cannot_move_the_app_says_so_and_can_be_repeated(self):
        self.seed_installed()
        with patch('portable_app.ask', return_value=True), patch('portable_app.show') as show, \
                patch('portable_app._trash', side_effect=RuntimeError('synthetic')):
            with self.assertRaises(RuntimeError) as caught:
                app.uninstall()
        self.assertIn('tamamlanmadı', str(caught.exception))
        show.assert_not_called()
        self.assertTrue((app.state_root() / 'installation.json').exists())

    def test_uninstall_reports_kept_versions_that_cannot_be_moved(self):
        self.seed_installed()
        self.keep_version()

        def trash(path):
            if '.previous-' in path.name:
                raise RuntimeError('synthetic')
        with patch('portable_app.ask', return_value=True), patch('portable_app.show') as show, \
                patch('portable_app._trash', side_effect=trash):
            with self.assertRaises(RuntimeError) as caught:
                app.uninstall()
        self.assertIn('eski sürümler', str(caught.exception))
        self.assertNotIn('silin', str(caught.exception))  # the folder may hold other files
        show.assert_not_called()
        self.assertTrue((app.state_root() / 'installation.json').exists())

    def keep_version(self, name='D-Tunnel.app.previous-1', bundle_id='app.dtunnel'):
        kept = app.state_root() / 'onceki-surumler.noindex' / name
        (kept / 'Contents').mkdir(parents=True)
        (kept / 'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': bundle_id}))
        return kept

    def test_uninstall_leaves_other_things_next_to_kept_versions(self):
        self.seed_installed()
        ours, other = self.keep_version(), self.keep_version('Other.app', 'example.other')
        (ours.parent / 'notlarim.txt').write_text('x')
        trashed = []
        with patch('portable_app.ask', return_value=True), patch('portable_app.show'), \
                patch('portable_app._trash', side_effect=trashed.append):
            app.uninstall()
        self.assertEqual([p.name for p in trashed], ['D-Tunnel.app', ours.name])
        self.assertTrue(other.is_dir() and (ours.parent / 'notlarim.txt').is_file())

    def test_uninstall_does_not_follow_a_linked_download_folder(self):
        self.seed_installed()
        elsewhere = self.home / 'baska'
        elsewhere.mkdir()
        (elsewhere / 'DTunnel-Mac-9.9.9.dmg').write_text('x')
        (app.state_root() / 'guncelleme').symlink_to(elsewhere)
        with patch('portable_app.ask', return_value=True), patch('portable_app.show'), patch('portable_app._trash'):
            app.uninstall()
        self.assertTrue((elsewhere / 'DTunnel-Mac-9.9.9.dmg').is_file())

    def test_uninstall_removes_only_our_downloads(self):
        self.seed_installed()
        updates = app.state_root() / 'guncelleme'
        for foreign in (False, True):
            updates.mkdir(parents=True, exist_ok=True)
            app.write_marker(app.state_root() / 'installation.json')
            for name in ('DTunnel-Mac-9.9.9.dmg', 'DTunnel-Mac-9.9.9.dmg.part') + (('notlarim.txt',) if foreign else ()):
                (updates / name).write_text('x')
            with patch('portable_app.ask', return_value=True), patch('portable_app.show'), patch('portable_app._trash'):
                app.uninstall()
            self.assertEqual([p.name for p in updates.iterdir()] if updates.exists() else None,
                             ['notlarim.txt'] if foreign else None)

    def test_uninstall_without_our_marker_stops_no_process(self):
        with patch('portable_app.ask', return_value=True), patch('portable_app.show'), \
                patch('portable_app.stop_orphan_helpers') as stop:
            app.uninstall()
        stop.assert_not_called()

    def test_uninstall_declined_changes_nothing(self):
        self.seed_installed()
        with patch('portable_app.ask', return_value=False), patch('portable_app._trash') as trash:
            self.assertFalse(app.uninstall())
        trash.assert_not_called()
        self.assertTrue(self.agent().exists())

    def test_uninstall_refuses_foreign_marker(self):
        folder = app.state_root()
        folder.mkdir(parents=True)
        (folder / 'installation.json').write_text(json.dumps({'product': 'Other'}))
        with patch('portable_app.ask', return_value=True), patch('portable_app._trash') as trash:
            with self.assertRaises(RuntimeError):
                app.uninstall()
        trash.assert_not_called()

    def test_quit_and_ask_are_inert_in_headless_mode(self):
        with patch('platform_support.run') as run:
            self.assertFalse(ps.ask('x'))
            with self.assertRaises(RuntimeError):
                ps.quit_discord(self.discord)
        run.assert_not_called()

    def test_quit_uses_official_bundle_id(self):
        with patch.dict(os.environ, {'DT_HEADLESS': '0'}), patch('platform_support.run') as run, \
                patch('platform_support.discord_running', return_value=False):
            ps.quit_discord(self.discord)
        self.assertIn('tell application id "com.hnc.Discord" to quit', run.call_args[0][0])

    def test_quit_also_ends_a_stuck_official_updater(self):
        # 0.3.1: a plain-started Discord can leave its updater (own process and window) hanging; Quit misses it.
        with patch.dict(os.environ, {'DT_HEADLESS': '0'}), patch('platform_support.WINDOWS', False), \
                patch('platform_support.run') as run, \
                patch('platform_support.discord_running',
                      side_effect=lambda root: not any('-TERM' in c[0][0] for c in run.call_args_list)), \
                patch('platform_support.mac_updater_pids', return_value=[4242]):
            self.assertTrue(ps.quit_discord(self.discord, timeout=2))
        commands = [call[0][0] for call in run.call_args_list]
        self.assertIn(['/bin/kill', '-TERM', '4242'], commands)

    def test_updater_pids_only_match_verified_official_updater(self):
        class Result:
            returncode = 0
            stdout = '11 12 13 x'
        paths = {11: str(self.discord / 'Contents/Helpers/updater_bootstrap'),
                 12: '/tmp/elsewhere/updater_bootstrap',
                 13: str(self.discord / 'Contents/MacOS/Discord')}
        with patch('platform_support.run', return_value=Result()), \
                patch('platform_support.mac_process_path', side_effect=lambda pid: paths.get(pid)), \
                patch('platform_support.owned_discord', side_effect=lambda root, path: path.startswith(str(root))):
            self.assertEqual(ps.mac_updater_pids(self.discord), [11])

    def test_problem_report_has_no_secrets_and_lands_in_target(self):
        folder = app.state_root()
        folder.mkdir(parents=True)
        (folder / 'status.json').write_text('{"state":"running"}')
        (folder / 'tunnel.log').write_text('event ok\n')
        out = report.build_report(folder, self.home / 'Desktop', {'version': app.VERSION})
        self.assertTrue(out.parent == self.home / 'Desktop' and out.suffix == '.zip')
        with zipfile.ZipFile(out) as z:
            names = set(z.namelist())
        self.assertEqual(names, {'ozet.json', 'status.json', 'tunnel.log', 'OKU.txt'})



# Isolate from the real ~/Library/Application Support/discord on the test machine.
_bases_patch = None


def setUpModule():
    global _bases_patch
    from unittest.mock import patch as _patch
    _bases_patch = _patch.multiple('platform_support', mac_discord_bases=lambda root: [root],
                                    mac_updated_bundle=lambda item: None)
    _bases_patch.start()


def tearDownModule():
    _bases_patch.stop()

if __name__ == '__main__':
    unittest.main()

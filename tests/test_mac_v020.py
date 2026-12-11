import os; os.environ['DT_HEADLESS'] = '1'  # never open windows or close the real Discord
"""0.2.0 macOS flows with a synthetic HOME: LaunchAgent, install prompts, uninstall to Trash, report.
Never touches the real ~/Library/LaunchAgents, ~/Applications, Discord or the network."""
import json
import plistlib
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

LABEL = 'local.discordtunnel.pilot'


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
        bundle = Path(self.temp.name) / 'src' / 'DiscordTunnelPilot.app'
        (bundle / 'Contents/MacOS').mkdir(parents=True)
        exe = bundle / 'Contents/MacOS/DiscordTunnelPilot'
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
        exe = self.home / 'Applications/D-Tunnel.app/Contents/MacOS/DiscordTunnelPilot'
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
        target = self.home / 'Applications/D-Tunnel.app/Contents/MacOS/DiscordTunnelPilot'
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
        (self.home / 'Library/Application Support/DiscordTunnelPilot/tunnel.log').write_text('x')

    def test_uninstall_trashes_app_removes_agent_and_state_only(self):
        self.seed_installed()
        keep = self.home / 'Applications/Other.app'
        keep.mkdir(parents=True)
        trashed = []
        with patch('portable_app.ask', return_value=True), patch('portable_app._trash', side_effect=trashed.append), \
                patch('portable_app.show'), patch('portable_app.quit_discord') as quit_:
            self.assertTrue(app.uninstall())
        self.assertEqual([p.name for p in trashed], ['D-Tunnel.app'])
        self.assertFalse(self.agent().exists())
        self.assertFalse((app.state_root() / 'installation.json').exists())
        self.assertTrue(keep.exists() and self.discord.exists())
        quit_.assert_not_called()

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

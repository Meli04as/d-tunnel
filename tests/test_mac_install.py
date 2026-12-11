import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""Synthetic macOS installer tests: synthetic HOME, no GUI, no real processes or paths.
Set DT_BUILT_APP to a built .app to also exercise the frozen copy path on the real bundle."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import portable_app as app
import platform_support as ps


@unittest.skipIf(sys.platform != 'darwin', 'macOS only')
class MacInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name).resolve() / 'home'
        self.home.mkdir()
        self.discord = Path(self.temp.name) / 'Discord.app'
        self.discord.mkdir()
        self.binary = Path(self.temp.name) / 'ciadpi'
        self.binary.write_text('x')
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
        self.shown = []
        for target, value in (('portable_app.discord_root', self.discord),
                              ('portable_app.byedpi_path', self.binary)):
            p = patch(target, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        p = patch('portable_app.show', side_effect=lambda *a, **k: self.shown.append(a))
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.temp.cleanup)

    def fake_bundle(self):
        bundle = Path(self.temp.name) / 'src' / 'DiscordTunnelPilot.app'
        (bundle / 'Contents/MacOS').mkdir(parents=True)
        exe = bundle / 'Contents/MacOS/DiscordTunnelPilot'
        exe.write_text('bin')
        (bundle / 'Contents/MacOS/link').symlink_to('DiscordTunnelPilot')
        return bundle, exe

    def install_frozen(self, bundle, exe):
        with patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', str(exe)):
            app.install()

    def test_state_root_under_synthetic_home(self):
        self.assertTrue(str(app.state_root()).startswith(str(self.home)))

    def test_frozen_install_copies_bundle_preserving_symlink_and_marker(self):
        bundle, exe = self.fake_bundle()
        self.install_frozen(bundle, exe)
        target = self.home / 'Applications/D-Tunnel.app'
        self.assertTrue((target / 'Contents/MacOS/link').is_symlink())
        marker = json.loads((app.state_root() / 'installation.json').read_text())
        self.assertEqual(marker['product'], 'DiscordTunnelPilot')
        # 0.2.0: no completion alert; headless ask() declines autostart, so no LaunchAgent is written.
        self.assertFalse((self.home / 'Library/LaunchAgents/local.discordtunnel.pilot.plist').exists())
        # Reinstall over own product is allowed.
        self.install_frozen(bundle, exe)

    def test_frozen_install_preserves_foreign_app(self):
        bundle, exe = self.fake_bundle()
        foreign = self.home / 'Applications/D-Tunnel.app'
        foreign.mkdir(parents=True)
        (foreign / 'keep.txt').write_text('mine')
        with self.assertRaises(RuntimeError):
            self.install_frozen(bundle, exe)
        self.assertEqual((foreign / 'keep.txt').read_text(), 'mine')
        self.assertFalse((app.state_root() / 'installation.json').exists())

    def test_marker_present_but_foreign_app_is_preserved(self):
        bundle, exe = self.fake_bundle()
        foreign = self.home / 'Applications/D-Tunnel.app'
        foreign.mkdir(parents=True)
        (foreign / 'keep.txt').write_text('mine')
        folder = app.state_root()
        folder.mkdir(parents=True)
        (folder / 'installation.json').write_text(json.dumps({'product': 'DiscordTunnelPilot'}))
        with self.assertRaises(RuntimeError):
            self.install_frozen(bundle, exe)
        self.assertEqual((foreign / 'keep.txt').read_text(), 'mine')

    def test_dragged_install_is_in_place_and_retires_older_copy(self):
        # 0.2.4: app already inside an Applications folder -> no copy; marker records its path;
        # an older own copy in the other Applications folder moves to onceki-surumler.noindex.
        system = Path(self.temp.name) / 'system-Applications'
        dragged = system / 'D-Tunnel.app'
        (dragged / 'Contents/MacOS').mkdir(parents=True)
        exe = dragged / 'Contents/MacOS/DiscordTunnelPilot'
        exe.write_text('new')
        old = self.home / 'Applications/D-Tunnel.app'
        (old / 'Contents/MacOS').mkdir(parents=True)
        (old / 'Contents/MacOS/DiscordTunnelPilot').write_text('old')
        folder = app.state_root()
        folder.mkdir(parents=True)
        (folder / 'installation.json').write_text(json.dumps({'product': 'DiscordTunnelPilot', 'version': '0.2.3'}))
        self.install_frozen(dragged, exe)
        marker = json.loads((folder / 'installation.json').read_text())
        self.assertEqual(Path(marker['app']).resolve(), dragged.resolve())
        self.assertEqual(exe.read_text(), 'new')
        self.assertFalse(old.exists())
        self.assertEqual(len(list((folder / 'onceki-surumler.noindex').iterdir())), 1)
        self.assertFalse((self.home / 'Library/LaunchAgents/local.discordtunnel.pilot.plist').exists())

    def test_foreign_marker_blocks_install(self):
        bundle, exe = self.fake_bundle()
        folder = app.state_root()
        folder.mkdir(parents=True)
        (folder / 'installation.json').write_text(json.dumps({'product': 'Other'}))
        with self.assertRaises(RuntimeError):
            self.install_frozen(bundle, exe)
        self.assertFalse((self.home / 'Applications/D-Tunnel.app').exists())

    def test_corrupt_marker_blocks_install(self):
        bundle, exe = self.fake_bundle()
        folder = app.state_root()
        folder.mkdir(parents=True)
        (folder / 'installation.json').write_text('{not json')
        with self.assertRaises(RuntimeError):
            self.install_frozen(bundle, exe)

    def test_source_install_is_refused_on_mac_and_writes_nothing(self):
        # 0.2.0: Mac installs only from the compiled bundle (the source launcher path was removed).
        with patch.object(sys, 'frozen', False, create=True):
            with self.assertRaises(RuntimeError):
                app.install()
        self.assertFalse((self.home / 'Applications/D-Tunnel.app').exists())
        self.assertFalse((app.state_root() / 'installation.json').exists())

    def test_source_install_preserves_foreign_app_without_partial_state(self):
        foreign = self.home / 'Applications/D-Tunnel.app'
        foreign.mkdir(parents=True)
        (foreign / 'keep.txt').write_text('mine')
        with patch.object(sys, 'frozen', False, create=True):
            with self.assertRaises(RuntimeError):
                app.install()
        self.assertEqual((foreign / 'keep.txt').read_text(), 'mine')

    def test_real_built_bundle_copy(self):
        built = os.environ.get('DT_BUILT_APP')
        if not built:
            self.skipTest('DT_BUILT_APP not set')
        bundle = Path(built).resolve()
        exe = bundle / 'Contents/MacOS/DiscordTunnelPilot'
        self.install_frozen(bundle, exe)
        self.install_frozen(bundle, exe)  # reinstall over own copy with symlinks
        copy = self.home / 'Applications/D-Tunnel.app'
        links = [p for p in copy.rglob('*') if p.is_symlink()]
        src_links = [p for p in bundle.rglob('*') if p.is_symlink()]
        self.assertEqual(len(links), len(src_links))

    def test_ciadpi_lookup_prefers_resources_bin(self):
        with tempfile.TemporaryDirectory() as t:
            home = Path(t).resolve()
            exe = home / 'Applications/SplitWire-Turkey.app/Contents/Resources/bin/ciadpi'
            exe.parent.mkdir(parents=True)
            exe.write_text('x')
            with patch.object(Path, 'home', return_value=home), patch.object(ps, 'WINDOWS', False), \
                    patch.object(Path, 'is_file', lambda self: self == exe):
                self.assertEqual(ps.byedpi_path().name, 'ciadpi')

    def test_native_proc_pidpath_of_self(self):
        path = ps.mac_process_path(os.getpid())
        self.assertTrue(path and path.startswith('/') and Path(path).is_file())
        self.assertIsNone(ps.mac_process_path(0))
        self.assertIsNone(ps.mac_process_path(-5))
        self.assertIsNone(ps.mac_process_path('1'))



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

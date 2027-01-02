import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""0.2.0 behaviour: restart consent, update watchdog, autostart takeover, report, uninstall.
All synthetic: no real Discord, registry, network or windows are touched."""
import asyncio
import itertools
import json
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import integration
import platform_support as ps
import portable_app as app
import report

SLEEP = asyncio.sleep


def lifecycle_patches(stack, running, proxied=None, clock=None, ask=False, quit_ok=True):
    if running[0] is False:
        running = [False] + running  # Discord is still closed on the post-proof reading
    running = itertools.chain(running, itertools.repeat(running[-1]))  # the last state stays
    child = Mock(); child.poll.return_value = None
    server = Mock(); server.sockets = [Mock()]; server.sockets[0].getsockname.return_value = ('x', 54321)
    server.wait_closed = AsyncMock()
    proxy = Mock(); proxy.close = AsyncMock(); proxy.connected = proxy.external = proxy.rejected = 0

    async def yield_to_watch_task(_):
        await SLEEP(0)

    mocks = {}
    for name, value in (('state_root', dict(return_value=Path('synthetic'))),
                        ('discord_root', dict(return_value=Path('synthetic/Discord'))),
                        ('byedpi_path', dict(return_value=Path('synthetic/ciadpi'))),
                        ('SingleInstance', {}),
                        ('discord_running', dict(side_effect=running)),
                        ('discord_proxied', dict(side_effect=proxied or [True] * 50)),
                        ('ask', dict(return_value=ask)),
                        ('quit_discord', dict(return_value=quit_ok)),
                        ('discord_absent', dict(return_value=False)),
                        ('running_distribution', dict(return_value=None)),  # no real process query
                        ('suppress_discord_autostart', dict(return_value=False)),
                        ('test_transport', dict(new_callable=AsyncMock, return_value=True)),
                        ('start_owned_upstream', dict(new_callable=AsyncMock, return_value=(child, 55555))),
                        ('OwnedBridge', dict(return_value=proxy)),
                        ('asyncio.start_server', dict(new_callable=AsyncMock, return_value=server)),
                        ('launch_discord', {}),
                        ('clock', dict(side_effect=clock or range(0, 10000, 1))),
                        ('asyncio.sleep', dict(new_callable=AsyncMock, side_effect=yield_to_watch_task)),
                        ('status_write', {}),
                        ('stop_owned', {})):
        mocks[name] = stack.enter_context(patch('portable_app.' + name, **value))
    mocks['child'] = child
    return mocks


class ExistingDiscordTests(unittest.IsolatedAsyncioTestCase):
    async def test_declined_restart_leaves_discord_alone(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[True], ask=False)
            with self.assertRaises(RuntimeError):
                await app.supervise()
            m['quit_discord'].assert_not_called()
            m['start_owned_upstream'].assert_not_awaited()

    async def test_accepted_restart_closes_then_tunnels(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[True, True, True] + [False] * 10, ask=True,
                                  clock=range(0, 1000, 7))
            await app.supervise()
            m['quit_discord'].assert_called_once()
            m['launch_discord'].assert_called_once_with(Path('synthetic/Discord'), 54321, None)

    async def test_autostart_switches_without_question(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[True, True, True] + [False] * 10, ask=False,
                                  clock=range(0, 1000, 7))
            await app.supervise(autostart=True)
            m['ask'].assert_not_called()
            m['quit_discord'].assert_called_once()

    async def test_discord_that_will_not_close_ends_the_proven_tunnel(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[True], ask=True, quit_ok=False)
            with self.assertRaises(RuntimeError):
                await app.supervise()
            m['stop_owned'].assert_called_once_with(m['child'])
            m['launch_discord'].assert_not_called()


class WatchdogTests(unittest.IsolatedAsyncioTestCase):
    # 0.4.6: Discord without the tunnel is never closed on our own; the user is asked (friends were
    # dropped from voice in a restart loop by 0.4.5).
    async def test_discord_without_tunnel_is_restarted_only_after_yes(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False] + [True] * 60 + [False] * 10, ask=True,
                                  clock=range(0, 100000, 7))
            # Without the tunnel until we close it ourselves; the answer arrives from a thread.
            m['discord_proxied'].side_effect = lambda *_: m['quit_discord'].called
            await app.supervise()
            m['ask'].assert_called_once()
            m['quit_discord'].assert_called_once()
            self.assertEqual(m['launch_discord'].call_count, 2)

    async def test_no_means_discord_is_left_alone_and_not_asked_again(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False] + [True] * 30 + [False] * 10,
                                  proxied=[False] * 40, ask=False, clock=range(0, 100000, 30))
            await app.supervise()
            m['ask'].assert_called_once()
            m['quit_discord'].assert_not_called()
            m['launch_discord'].assert_called_once()

    async def test_unknown_proxy_state_never_restarts(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False, True, True, True] + [False] * 10,
                                  proxied=[None] * 10,
                                  clock=range(0, 1000, 7))
            await app.supervise()
            m['launch_discord'].assert_called_once()
            m['quit_discord'].assert_not_called()
            m['ask'].assert_not_called()

    async def test_tray_close_quits_discord_and_tunnel(self):
        from contextlib import ExitStack
        stop = threading.Event()
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False])
            m['launch_discord'].side_effect = lambda *_: stop.set()  # a stop before the launch: test_v054_recovery
            await app.supervise(stop=stop)
            m['quit_discord'].assert_called_once()
            m['stop_owned'].assert_called_with(m['child'])


class WatchdogQuitFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_quit_is_not_followed_by_launch(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False] + [True] * 60, proxied=[False] * 80,
                                  quit_ok=False, ask=True, clock=range(0, 1000, 7))
            with self.assertRaises(RuntimeError):
                await app.supervise()
            m['launch_discord'].assert_called_once()


class MacUpdatedDiscordTests(unittest.TestCase):
    def test_updated_app_in_application_support_counts_only_if_signed(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            root = home / 'Applications/Discord.app'; root.mkdir(parents=True)
            exe = home / 'Library/Application Support/discord/app-0.0.425/Discord.app/Contents/MacOS/Discord'
            exe.parent.mkdir(parents=True); exe.write_text('x')
            other = home / 'Library/Application Support/other/Discord.app/Contents/MacOS/Discord'
            other.parent.mkdir(parents=True); other.write_text('x')
            with patch.object(ps, 'WINDOWS', False), patch.object(Path, 'home', return_value=home):
                with patch('platform_support.mac_signed_discord', return_value=True):
                    self.assertTrue(ps.owned_discord(root, exe))
                    self.assertFalse(ps.owned_discord(root, other))
                with patch('platform_support.mac_signed_discord', return_value=False):
                    self.assertFalse(ps.owned_discord(root, exe))

    def test_updated_app_found_from_process_path_when_listing_is_denied(self):
        # 0.3.1: apps started from Finder cannot list ~/Library/Application Support/discord (EPERM).
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve()
            root = home / 'Applications/Discord.app'; root.mkdir(parents=True)
            exe = home / 'Library/Application Support/discord/app-0.0.425/Discord.app/Contents/MacOS/Discord'
            helper = home / 'Library/Application Support/discord/app-0.0.425/Discord.app/Contents/Frameworks/Discord Helper.app/Contents/MacOS/Discord Helper'
            wrong = home / 'Library/Application Support/discord/notapp/Discord.app/Contents/MacOS/Discord'
            for item in (exe, helper, wrong):
                item.parent.mkdir(parents=True); item.write_text('x')
            with patch.object(ps, 'WINDOWS', False), patch.object(Path, 'home', return_value=home), \
                    patch.object(Path, 'glob', side_effect=PermissionError(1, 'Operation not permitted')):
                self.assertEqual(ps.mac_discord_bases(root), [root])
                with patch('platform_support.mac_signed_discord', return_value=True):
                    self.assertTrue(ps.owned_discord(root, exe))
                    self.assertTrue(ps.owned_discord(root, helper))
                    self.assertFalse(ps.owned_discord(root, wrong))
                with patch('platform_support.mac_signed_discord', return_value=False):
                    self.assertFalse(ps.owned_discord(root, exe))

class UpdaterThroughTunnelTests(unittest.TestCase):
    """0.3.1 measurement: Discord's updater (Rust/reqwest) honours HTTPS_PROXY / ALL_PROXY and speaks
    HTTP CONNECT, so the tunnel's single loopback listener must hand it those variables and allow its hosts."""

    def test_child_environment_feeds_updater(self):
        env = ps.child_environment({'PATH': 'synthetic', 'NO_PROXY': '*', 'no_proxy': '*'}, 54321)
        for key in ('HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy'):
            self.assertEqual(env[key], 'http://' + ps.LOOPBACK + ':54321')
        for key in ('ALL_PROXY', 'all_proxy'):
            self.assertEqual(env[key], 'socks5://' + ps.LOOPBACK + ':54321')
        self.assertNotIn('NO_PROXY', env)
        self.assertNotIn('no_proxy', env)

    def test_updater_hosts_allowed_but_lookalikes_are_not(self):
        from endpoint_policy import allowed_target
        self.assertTrue(allowed_target('updates.discord.com', 443))
        self.assertFalse(allowed_target('updates.discord.com', 80))
        self.assertFalse(allowed_target('updates.discord.com.example.org', 443))
        self.assertFalse(allowed_target('evildiscord.com', 443))


class MacLaunchThroughLaunchServicesTests(unittest.TestCase):
    def test_discord_is_started_by_launchservices_not_as_our_child(self):
        class Ok:
            returncode = 0
        root = Path('/synthetic/Discord.app')
        with patch.object(ps, 'WINDOWS', False), patch('platform_support.run', return_value=Ok()), \
                patch('platform_support.mac_signed_discord', return_value=True), \
                patch('platform_support.subprocess.Popen') as popen:
            ps.launch_discord(root, 54321)
        argv = popen.call_args[0][0]
        self.assertEqual(argv[:5], ['/usr/bin/open', '-n', '-a', str(root), '--env'])
        self.assertNotIn('env', popen.call_args[1])  # nothing inherited from the tunnel process
        pairs = [argv[i + 1] for i, item in enumerate(argv) if item == '--env']
        loop = ps.LOOPBACK
        self.assertIn('HTTPS_PROXY=http://' + loop + ':54321', pairs)
        self.assertIn('https_proxy=http://' + loop + ':54321', pairs)
        self.assertIn('ALL_PROXY=socks5://' + loop + ':54321', pairs)
        self.assertEqual(argv[argv.index('--args') + 1:], [ps.proxy_argument(54321)])

    def test_unsigned_discord_is_never_launched(self):
        class Bad:
            returncode = 1
        with patch.object(ps, 'WINDOWS', False), patch('platform_support.run', return_value=Bad()), \
                patch('platform_support.subprocess.Popen') as popen:
            with self.assertRaises(RuntimeError):
                ps.launch_discord(Path('/synthetic/Discord.app'), 54321)
        popen.assert_not_called()


class UnattendedAndBackupTests(unittest.TestCase):
    def test_assume_yes_answers_without_window(self):
        with patch.dict(os.environ, {'DT_HEADLESS': '0', 'DT_ASSUME_YES': '1'}), \
                patch('platform_support.run') as run:
            self.assertTrue(ps.ask('synthetic?'))
            ps.show('synthetic')
            run.assert_not_called()
        if sys.platform == 'win32':
            with patch.dict(os.environ, {'DT_HEADLESS': '0', 'DT_ASSUME_YES': '1'}), \
                    patch('ctypes.windll.user32.MessageBoxW') as box:
                ps.ask('synthetic?'); ps.show('synthetic')
                box.assert_not_called()

    def test_previous_version_goes_to_backup_dir(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def bundle(path, value):
                (path / 'Contents/MacOS').mkdir(parents=True)
                (path / 'Contents/MacOS/DTunnel').write_text(value)
                return path
            source = bundle(root / 'src/Source.app', 'new')
            apps = root / 'Applications'; target = bundle(apps / 'Discord Tünel.app', 'old')
            backup = root / 'state/onceki-surumler.noindex'
            app.copy_mac_bundle(source, target, True, backup)
            self.assertEqual((target / 'Contents/MacOS/DTunnel').read_text(), 'new')
            self.assertEqual([p.name for p in apps.iterdir()], ['Discord Tünel.app'])
            kept = list(backup.glob('Discord Tünel.app.previous-*'))
            self.assertEqual(len(kept), 1)
            self.assertEqual((kept[0] / 'Contents/MacOS/DTunnel').read_text(), 'old')


class WindowedNoConsoleTests(unittest.TestCase):
    def test_show_without_stderr_does_not_crash(self):
        with patch.dict(os.environ, {'DT_HEADLESS': '0', 'DT_ASSUME_YES': '1'}), \
                patch.object(sys, 'stderr', None):
            ps.show('synthetic', error=True)

    def test_mac_updater_inside_verified_bundle_counts_as_discord(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve() / 'Discord.app'
            updater = root / 'Contents/Helpers/updater_bootstrap'
            updater.parent.mkdir(parents=True); updater.write_text('x')
            with patch.object(ps, 'WINDOWS', False), patch('platform_support.mac_discord_bases', return_value=[root]):
                self.assertTrue(ps.owned_discord(root, updater))
                self.assertFalse(ps.owned_discord(root, Path(temp) / 'Other.app/Contents/MacOS/Discord'))


class DragInstallTests(unittest.TestCase):
    def test_dragged_copy_keeps_one_visible_app(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            system, user, state = root / 'Applications', root / 'home/Applications', root / 'state'
            def bundle(path):
                (path / 'Contents/MacOS').mkdir(parents=True)
                (path / 'Contents/MacOS/DTunnel').write_text('x')
                return path
            dragged = bundle(system / app.APP_NAME); old = bundle(user / app.APP_NAME)
            foreign = user / 'Other.app'; foreign.mkdir(parents=True)
            with patch('portable_app.mac_app_dirs', return_value=[system, user]):
                self.assertTrue(app.in_applications(dragged))
                self.assertFalse(app.in_applications(root / 'Volumes/DMG' / app.APP_NAME))
                app.retire_other_copies(dragged, state)
            self.assertTrue(dragged.exists()); self.assertFalse(old.exists()); self.assertTrue(foreign.exists())
            self.assertEqual(len(list((state / 'onceki-surumler.noindex').iterdir())), 1)

    def test_marker_records_app_path(self):
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / 'installation.json'
            app.write_marker(marker, Path('/Applications') / app.APP_NAME)
            data = json.loads(marker.read_text(encoding='utf-8'))
            self.assertEqual(data['version'], app.VERSION); self.assertTrue(data['app'].endswith(app.APP_NAME))
            with patch('portable_app.state_root', return_value=Path(temp)):
                self.assertEqual(app.installed_app(Path(temp)), Path(data['app']))


class UnicodeNormalizationTests(unittest.TestCase):
    def test_nfd_running_copy_is_not_retired(self):
        import unicodedata
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve(); system = root / 'Applications'
            nfc = system / app.APP_NAME
            (nfc / 'Contents/MacOS').mkdir(parents=True)
            (nfc / 'Contents/MacOS/DTunnel').write_text('x')
            nfd = Path(unicodedata.normalize('NFD', str(nfc)))
            self.assertTrue(app.same_path(nfd, nfc))
            with patch('portable_app.mac_app_dirs', return_value=[system, root / 'home/Applications']):
                self.assertTrue(app.in_applications(nfd))
                app.retire_other_copies(nfd, root / 'state')
            self.assertTrue(nfc.exists())
            self.assertFalse((root / 'state/onceki-surumler.noindex').exists())


class RenameMigrationTests(unittest.TestCase):
    def test_old_turkish_named_app_is_retired(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve(); system, user = root / 'Applications', root / 'home/Applications'
            def bundle(path):
                (path / 'Contents/MacOS').mkdir(parents=True)
                (path / 'Contents/MacOS/DTunnel').write_text('x'); return path
            new = bundle(system / 'D-Tunnel.app'); old = bundle(user / 'Discord Tünel.app')
            older = bundle(system / 'Discord Tunnel.app')  # 0.4.x name
            with patch('portable_app.mac_app_dirs', return_value=[system, user]):
                app.retire_other_copies(new, root / 'state')
            self.assertTrue(new.exists()); self.assertFalse(old.exists()); self.assertFalse(older.exists())
            self.assertEqual(len(list((root / 'state/onceki-surumler.noindex').iterdir())), 2)  # kept, not deleted
            self.assertEqual(app.APP_NAME, 'D-Tunnel.app')


class StopTunnelOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_stop_tunnel_keeps_discord(self):
        from contextlib import ExitStack
        stop = threading.Event(); stop.keep_discord = True
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False])
            m['launch_discord'].side_effect = lambda *_: stop.set()
            await app.supervise(stop=stop)
            m['quit_discord'].assert_not_called()
            m['stop_owned'].assert_called_with(m['child'])


class TunnelBrowserTests(unittest.TestCase):
    def test_browser_routes_only_discord_through_tunnel(self):
        import base64
        from endpoint_policy import allowed_target
        self.assertTrue(allowed_target('newassets.hcaptcha.com', 443))
        with tempfile.TemporaryDirectory() as temp, \
                patch('platform_support.installed_browsers', return_value=[('Edge', Path('browser.exe'))]), \
                patch('platform_support.subprocess.Popen') as popen:
            ps.open_tunnel_browser(5555, Path(temp))
        args = popen.call_args[0][0]
        pac = base64.b64decode(next(a for a in args if a.startswith('--proxy-pac-url=')).split(',', 1)[1]).decode()
        self.assertIn('SOCKS5 ' + ps.LOOPBACK + ':5555', pac)
        self.assertIn("'discord.com'", pac); self.assertIn('return "DIRECT"', pac)
        self.assertTrue(any(a.startswith('--user-data-dir=') for a in args))


class BrowserChoiceTests(unittest.TestCase):
    def test_chosen_browser_is_used_and_firefox_gets_pac_profile(self):
        browsers = [('Edge', Path('msedge.exe')), ('Firefox', Path('firefox.exe'))]
        with tempfile.TemporaryDirectory() as temp, \
                patch('platform_support.installed_browsers', return_value=browsers), \
                patch('platform_support.subprocess.Popen') as popen:
            self.assertEqual(ps.open_tunnel_browser(5555, Path(temp), choice='Firefox'), 'Firefox')
            args = popen.call_args[0][0]
            self.assertEqual(args[0], 'firefox.exe'); self.assertIn('-profile', args)
            self.assertIsNone(ps._browser_kind(Path('Safari')))
            self.assertEqual(ps._browser_kind(Path('zen.exe')), 'gecko')
            prefs = (Path(temp) / 'tarayici-profili/Firefox/user.js').read_text(encoding='utf-8')
            self.assertIn('network.proxy.autoconfig_url', prefs)
            self.assertEqual(ps.open_tunnel_browser(5555, Path(temp), choice='Yok'), 'Edge')


class GeneralBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def test_general_listener_web_ports_only_and_stops(self):
        port = await app.start_general()
        self.assertTrue(port)
        with self.assertRaises(ValueError):
            await app.GENERAL['bridge'].connect('example.com', 22)
        await app.stop_general()
        self.assertIsNone(app.GENERAL['server'])

    def test_everything_pac(self):
        import base64
        with tempfile.TemporaryDirectory() as temp, \
                patch('platform_support.installed_browsers', return_value=[('Edge', Path('msedge.exe'))]), \
                patch('platform_support.subprocess.Popen') as popen:
            ps.open_tunnel_browser(6000, Path(temp), 'https://www.google.com', everything=True)
        args = popen.call_args[0][0]
        pac = base64.b64decode(next(x for x in args if x.startswith('--proxy-pac-url=')).split(',', 1)[1]).decode()
        self.assertNotIn('DIRECT', pac); self.assertIn(':6000', pac)
        self.assertTrue(any(x.endswith('-genel') for x in args if x.startswith('--user-data-dir=')))


class BoundedRunTests(unittest.TestCase):
    def test_stuck_thread_does_not_block_exit(self):
        import time as _t
        async def main():
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, _t.sleep, 8)  # a helper that never finishes in time
            return 'done'
        start = _t.monotonic()
        self.assertEqual(app.run_bounded(main()), 'done')
        self.assertLess(_t.monotonic() - start, 6)


class DockHideTests(unittest.TestCase):
    def test_dock_hide_only_when_enabled_and_script_fixed(self):
        with tempfile.TemporaryDirectory() as temp:
            ps.LAUNCH.update(folder=temp, dock_hidden=True)
            path = ps.dock_hide_script()
            self.assertEqual(path.read_text(encoding='utf-8'), ps.DOCK_HIDE_JS)
            self.assertIn('app.dock.hide()', ps.DOCK_HIDE_JS)
            with patch.object(ps, 'WINDOWS', False), patch('platform_support.run', return_value=Mock(returncode=0)), \
                    patch('platform_support.mac_signed_discord', return_value=True), \
                    patch('platform_support.subprocess.Popen') as popen:
                ps.launch_discord(Path(temp) / 'Discord.app', 5000)
                args = popen.call_args[0][0]
                self.assertTrue(any(x.startswith('NODE_OPTIONS=--require=') for x in args))
                ps.LAUNCH['dock_hidden'] = False
                ps.launch_discord(Path(temp) / 'Discord.app', 5000)
                self.assertFalse(any('NODE_OPTIONS' in x for x in popen.call_args[0][0]))
            ps.LAUNCH.update(folder=None, dock_hidden=False)


class DockPatchTests(unittest.TestCase):
    def test_patch_only_original_and_restore_exactly(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            core = home / 'Library/Application Support/discord/app-0.0.427/modules/discord_desktop_core-1/discord_desktop_core'
            core.mkdir(parents=True); loader = core / 'index.js'; loader.write_text(ps.DOCK_ORIG, encoding='utf-8')
            other = home / 'Library/Application Support/discord/app-0.0.428/modules/discord_desktop_core-1/discord_desktop_core'
            other.mkdir(parents=True); (other / 'index.js').write_text('changed by someone', encoding='utf-8')
            with patch.object(Path, 'home', return_value=home):
                self.assertEqual(ps.apply_dock_patch(home / 'state'), 1)
                self.assertTrue(loader.read_text(encoding='utf-8').startswith(ps.DOCK_MARK))
                self.assertTrue(loader.read_text(encoding='utf-8').endswith(ps.DOCK_ORIG))
                self.assertEqual((other / 'index.js').read_text(encoding='utf-8'), 'changed by someone')
                self.assertEqual(ps.apply_dock_patch(home / 'state'), 1)  # re-apply is idempotent
                self.assertEqual(ps.restore_dock_patch(), 1)
                self.assertEqual(loader.read_text(encoding='utf-8'), ps.DOCK_ORIG)
            ps.set_dock_state(home / 'state', True)
            self.assertEqual(ps.dock_state_file(home / 'state').read_text(encoding='utf-8'), 'hide')


class ProxyDetectionTests(unittest.TestCase):
    def test_proxy_states(self):
        arg = ps.proxy_argument(5000)
        with patch('platform_support._discord_mains', return_value=[(1, 'Discord.exe ' + arg, 'x/app-1/Discord.exe')]):
            self.assertTrue(ps.discord_proxied(Path('x'), 5000))
        with patch('platform_support._discord_mains', return_value=[(1, 'Discord.exe', 'x/app-1/Discord.exe')]):
            self.assertFalse(ps.discord_proxied(Path('x'), 5000))
        with patch('platform_support._discord_mains', return_value=[(1, 'Discord.exe ' + ps.proxy_argument(5001), 'x/app-1/Discord.exe')]):
            self.assertFalse(ps.discord_proxied(Path('x'), 5000))
        with patch('platform_support._discord_mains', return_value=[(1, None, 'x/app-1/Discord.exe')]):
            self.assertIsNone(ps.discord_proxied(Path('x'), 5000))
        with patch('platform_support._discord_mains', return_value=[]):
            self.assertIsNone(ps.discord_proxied(Path('x'), 5000))

    def test_headless_never_asks_or_kills(self):
        self.assertFalse(ps.ask('synthetic?'))
        with self.assertRaises(RuntimeError):
            ps.quit_discord(Path('synthetic'))


class FakeRegistry:
    def __init__(self, values):
        self.values = dict(values)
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


@unittest.skipUnless(sys.platform == 'win32', 'Windows registry logic')
class AutostartTests(unittest.TestCase):
    DISCORD = '"C:\\Users\\synthetic\\AppData\\Local\\Discord\\Update.exe" --processStart Discord.exe'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.reg = FakeRegistry({(integration.RUN_KEY, 'Discord'): self.DISCORD,
                                 (integration.RUN_KEY, 'Steam'): 'steam.exe -silent'})
        for name, target in (('_reg_read', self.reg.read), ('_reg_set', self.reg.set), ('_reg_delete', self.reg.delete)):
            p = patch('integration.' + name, side_effect=target); p.start(); self.addCleanup(p.stop)
        p = patch('integration.state_root', return_value=Path(self.temp.name)); p.start(); self.addCleanup(p.stop)
        p = patch('integration.discord_root', return_value='C:\\Users\\synthetic\\AppData\\Local\\Discord')
        p.start(); self.addCleanup(p.stop)
        root = Path('C:\\Users\\synthetic\\AppData\\Local\\Discord')
        for name, value in (('verified_root', root), ('signed_by_discord', True)):  # no real query
            p = patch('integration.' + name, return_value=value); p.start(); self.addCleanup(p.stop)

    def test_enable_takes_over_and_disable_restores(self):
        integration.enable_autostart(Path('C:/synthetic/DTunnel.exe'))
        self.assertIn('--autostart', self.reg.get(integration.RUN_KEY, 'DTunnel'))
        self.assertIsNone(self.reg.get(integration.RUN_KEY, 'Discord'))
        self.assertEqual(self.reg.get(integration.RUN_KEY, 'Steam'), 'steam.exe -silent')
        # Discord re-adds itself on start; we remove it again while ours is on.
        self.reg.set(integration.RUN_KEY, 'Discord', self.DISCORD)
        self.assertTrue(integration.suppress_discord_autostart())
        integration.disable_autostart()
        self.assertEqual(self.reg.get(integration.RUN_KEY, 'Discord'), self.DISCORD)
        self.assertIsNone(self.reg.get(integration.RUN_KEY, 'DTunnel'))

    def test_foreign_discord_named_value_is_not_removed(self):
        self.reg.set(integration.RUN_KEY, 'Discord', 'C:/other/tool.exe')
        integration.enable_autostart(Path('C:/synthetic/DTunnel.exe'))
        self.assertEqual(self.reg.get(integration.RUN_KEY, 'Discord'), 'C:/other/tool.exe')

    def test_failed_restore_keeps_backup(self):
        integration.enable_autostart(Path('C:/synthetic/DTunnel.exe'))
        with patch('integration._reg_set', side_effect=OSError('synthetic')):
            with self.assertRaises(OSError):
                integration.restore_discord_autostart()
        self.assertTrue((Path(self.temp.name) / 'discord-autostart-backup.json').exists())

    def test_suppress_does_nothing_when_our_autostart_is_off(self):
        self.assertFalse(integration.suppress_discord_autostart())
        self.assertEqual(self.reg.get(integration.RUN_KEY, 'Discord'), self.DISCORD)


class ReportTests(unittest.TestCase):
    def test_report_contains_only_expected_files(self):
        with tempfile.TemporaryDirectory() as temp:
            folder, out = Path(temp) / 'state', Path(temp) / 'desk'
            folder.mkdir()
            (folder / 'status.json').write_text('{"state": "closed"}', encoding='utf-8')
            (folder / 'tunnel.log').write_text('line\n' * 1000, encoding='utf-8')
            (folder / 'unrelated.txt').write_text('private', encoding='utf-8')
            path = report.build_report(folder, out, {'version': 'synthetic'})
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
                self.assertEqual(names, {'ozet.json', 'status.json', 'tunnel.log', 'OKU.txt'})
                self.assertLessEqual(len(archive.read('tunnel.log').splitlines()), 400)
                self.assertEqual(json.loads(archive.read('ozet.json'))['version'], 'synthetic')


@unittest.skipUnless(sys.platform == 'win32', 'Windows uninstall')
class UninstallTests(unittest.TestCase):
    def test_uninstall_removes_only_own_names(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'DTunnel'; folder.mkdir()
            (folder / 'installation.json').write_text(json.dumps({'product': 'DTunnel'}), encoding='utf-8')
            with patch('portable_app.state_root', return_value=folder), \
                    patch('portable_app.ask', return_value=True), \
                    patch('portable_app.disable_autostart') as disable, \
                    patch('portable_app.shortcut_paths', return_value=[]), \
                    patch('portable_app.unregister_uninstall') as unreg, \
                    patch('portable_app.subprocess.Popen') as popen, patch('portable_app.show'):
                self.assertTrue(app.uninstall())
            disable.assert_called_once(); unreg.assert_called_once()
            script = popen.call_args[0][0][-1]
            self.assertTrue(popen.call_args.kwargs['creationflags'] & 0x01000000)  # breakaway from job
            self.assertNotIn('recurse', script.lower())  # never a recursive delete
            self.assertIn("'DTunnel.exe'", script)
            self.assertIn('Wait-Process -Id', script)  # waits until our exe is unlocked
            self.assertNotIn('discord-autostart-backup', script)

    def test_uninstall_declined_changes_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            with patch('portable_app.state_root', return_value=folder), \
                    patch('portable_app.ask', return_value=False), \
                    patch('portable_app.disable_autostart') as disable, patch('portable_app.subprocess.Popen') as popen:
                self.assertFalse(app.uninstall())
            disable.assert_not_called(); popen.assert_not_called()

    def test_foreign_marker_blocks_uninstall(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / 'installation.json').write_text('{"product": "Other"}', encoding='utf-8')
            with patch('portable_app.state_root', return_value=folder), patch('portable_app.subprocess.Popen') as popen:
                with self.assertRaises(RuntimeError):
                    app.uninstall()
            popen.assert_not_called()


if __name__ == '__main__':
    unittest.main()

import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""0.5.4: finding the official Discord. Runs on every system: files, registry, processes, shortcuts and
LaunchServices are all replaced, nothing real is read. All paths are synthetic."""
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import client_identity
import discord_locator as locator
import platform_support as ps

LOCAL = r'C:\Users\Ad Soyad\AppData\Local'
USUAL = LOCAL + r'\Discord'
CUSTOM = r'D:\Programs\Discord'
SUBJECT = 'CN=Discord Inc., O=Discord Inc., L=San Francisco, S=California, C=US, OID.2.5.4.15=Private Organization'
HKCU, HKLM = 'HKEY_CURRENT_USER', 'HKEY_LOCAL_MACHINE'
VIEW64, VIEW32 = 'KEY_WOW64_64KEY', 'KEY_WOW64_32KEY'


class WindowsBase(unittest.TestCase):
    """A synthetic Windows: self.files, self.registry, self.processes and self.links are all there is."""

    def setUp(self):
        self.files, self.registry, self.processes, self.links = {}, {}, [], {}
        self.checked = []
        for target, name, value in (
                (ps, 'WINDOWS', True), (ps, 'headless', lambda: False),
                (ps, 'powershell', Mock(side_effect=AssertionError('real query'))),
                (locator, '_FOUND', {'root': None}),
                (locator, '_is_file', lambda path: path in self.files),
                (locator, '_is_folder', lambda path: any(item.startswith(path + '\\') for item in self.files)),
                (locator, '_app_folders', self.app_folders),
                (locator, '_process_paths', lambda: self.processes),
                (locator, '_reg_text', self.reg_text),
                (locator, '_shortcut_target', lambda folder: self.links.get(folder)),
                (locator, '_file_facts', self.facts)):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.dict(os.environ, {'LOCALAPPDATA': LOCAL, 'DT_TEST_DIR': r'D:\Programs'})
        p.start()
        self.addCleanup(p.stop)

    def reg_text(self, hive, key, name, view=''):
        value = self.registry[(hive, key, name, view)]  # KeyError stands for a missing value
        if isinstance(value, Exception):
            raise value
        return value

    def app_folders(self, root):
        names = {item[len(root) + 1:].split('\\')[0] for item in self.files if item.startswith(root + '\\app-')}
        return sorted(names, reverse=True)

    def facts(self, path):
        self.checked.append(path)
        facts = self.files[path]
        if isinstance(facts, Exception):
            raise facts
        return facts

    def add(self, root, name='Discord.exe', status='Valid', subject=SUBJECT, product='Discord'):
        self.files[root + '\\' + name] = {'status': status, 'subject': subject, 'product': product}

    def uninstall(self, name, value, hive=HKCU, view=''):
        self.registry[(hive, locator.UNINSTALL_KEY, name, view)] = value

    def handler(self, value, hive=HKCU):
        self.registry[(hive, locator.HANDLER_KEY, '', '')] = value

    def assertFound(self, root, kind):
        with self.assertLogs('discord_tunnel', 'INFO') as logs:
            self.assertEqual(ps.discord_root(), Path(root))
        self.assertEqual([record.getMessage() for record in logs.records], ['Discord found through: ' + kind])

    def assertNothing(self):
        self.assertEqual(ps.discord_root(), Path(LOCAL) / 'Discord')
        self.assertIsNone(locator._FOUND['root'])


class SourceTests(WindowsBase):
    def test_running_process(self):
        self.add(CUSTOM)
        for tail in (r'\app-1.0.9275\Discord.exe', r'\phoenix-2.0.1\Discord.exe', r'\Discord.exe'):
            with self.subTest(tail=tail):
                locator._FOUND['root'] = None
                self.processes = [CUSTOM + tail]
                self.assertFound(CUSTOM, 'running process')

    def test_uninstall_entry(self):
        self.add(CUSTOM)
        for name, value in (('InstallLocation', CUSTOM), ('InstallLocation', '"%s\\"' % CUSTOM),
                            ('InstallLocation', r'%dt_test_dir%\Discord'),
                            ('DisplayIcon', CUSTOM + r'\app.ico'), ('DisplayIcon', '"%s\\Discord.exe",0' % CUSTOM),
                            ('DisplayIcon', CUSTOM + r'\app-1.0.9\Discord.exe,-1'),
                            ('DisplayIcon', r'"%DT_TEST_DIR%\Discord\app.ico"')):
            for hive, view in ((HKCU, ''), (HKLM, VIEW64), (HKLM, VIEW32)):
                with self.subTest(name=name, value=value, hive=hive, view=view):
                    locator._FOUND['root'] = None
                    self.registry = {}
                    self.uninstall(name, value, hive, view)
                    self.assertFound(CUSTOM, 'uninstall entry')

    def test_discord_link_handler(self):
        self.add(CUSTOM)
        for hive in (HKCU, HKLM):
            for value in ('"%s\\Discord.exe" --url -- "%%1"' % CUSTOM, CUSTOM + r'\app-1.0.9\Discord.exe --url -- "%1"',
                          r'"%DT_TEST_DIR%\Discord\Discord.exe" --url -- "%1"'):
                with self.subTest(hive=hive, value=value):
                    locator._FOUND['root'] = None
                    self.registry = {}
                    self.handler(value, hive)
                    self.assertFound(CUSTOM, 'discord:// handler')

    def test_start_menu_shortcut(self):
        self.add(CUSTOM)
        for folder in ('Programs', 'CommonPrograms'):
            with self.subTest(folder=folder):
                locator._FOUND['root'] = None
                self.links = {folder: CUSTOM + r'\Update.exe'}
                self.assertFound(CUSTOM, 'Start menu shortcut')

    def test_usual_folder(self):
        self.add(USUAL)
        self.assertFound(USUAL, 'usual folder')

    def test_order(self):
        roots = ['D:\\%d\\Discord' % number for number in range(11)] + [USUAL]
        for root in roots:
            self.add(root)
        self.processes = [roots[0] + r'\Discord.exe']
        number = 1
        for hive, view in ((HKCU, ''), (HKLM, VIEW64), (HKLM, VIEW32)):
            self.uninstall('InstallLocation', roots[number], hive, view)
            self.uninstall('DisplayIcon', roots[number + 1] + r'\app.ico', hive, view)
            number += 2
        self.handler('"%s\\Discord.exe"' % roots[7])
        self.handler('"%s\\Discord.exe"' % roots[8], HKLM)
        self.links = {'Programs': roots[9] + r'\Discord.exe', 'CommonPrograms': roots[10] + r'\Discord.exe'}
        for root in roots:  # each time the winner disappears, the next source has its turn
            with self.subTest(root=root):
                self.assertEqual(ps.discord_root(), Path(root))
                del self.files[root + r'\Discord.exe']
        self.assertNothing()


class VerificationTests(WindowsBase):
    def test_ptb_and_canary_behind_the_link_handler(self):
        for edition in ('PTB', 'Canary'):
            for program in ('Discord%s.exe' % edition, 'Discord.exe'):  # also when the file was renamed
                with self.subTest(edition=edition, program=program):
                    root = LOCAL + r'\Discord' + edition
                    self.files = {}
                    self.add(root, program, product='Discord ' + edition)
                    self.add(root, 'Update.exe', product='Update')
                    self.add(root, 'app-1.0.1\\' + program, product='Discord ' + edition)
                    self.handler('"%s\\%s" --url -- "%%1"' % (root, program))
                    self.assertNothing()

    def test_wrong_signature(self):
        for facts in (dict(status='NotSigned', subject=''), dict(status='HashMismatch'), dict(status='UnknownError'),
                      dict(subject='CN=Discord Inc., O=Other Ltd, C=US'), dict(subject='CN=Discord Inc.'),
                      dict(subject='CN=x, O=Discord Inc. Tools, C=US'), dict(subject='CN=x, O="Discord Inc., Ltd", C=US'),
                      dict(subject='CN="x, O=Discord Inc.", O=Other Ltd, C=US'),
                      dict(subject='CN="x, O=Discord Inc., y"'), dict(subject='CN=x, FOO=Discord Inc.'),
                      dict(subject='O=Discord Inc., O=Other Ltd'), dict(subject='O=discord inc.')):
            with self.subTest(facts=facts):
                self.add(CUSTOM, **facts)
                self.uninstall('InstallLocation', CUSTOM)
                self.assertNothing()

    def test_wrong_product_name(self):
        for product in ('', 'Update', 'Discord PTB', 'Discord Canary', 'discord', 'Discord 2'):
            with self.subTest(product=product):
                self.add(CUSTOM, product=product)
                self.uninstall('InstallLocation', CUSTOM)
                self.assertNothing()

    def test_older_layout_needs_both_programs(self):
        self.uninstall('InstallLocation', CUSTOM)
        self.add(CUSTOM, 'Update.exe', product='Update')
        self.assertNothing()
        self.add(CUSTOM, r'app-1.0.9\Discord.exe')
        self.assertFound(CUSTOM, 'uninstall entry')
        self.assertEqual(self.checked, [CUSTOM + r'\Update.exe', CUSTOM + r'\app-1.0.9\Discord.exe'])
        for name, facts in (('Update.exe', dict(subject='O=Other Ltd', product='Update')),
                            (r'app-1.0.9\Discord.exe', dict(subject='O=Other Ltd')),
                            (r'app-1.0.9\Discord.exe', dict(product='Discord PTB'))):
            with self.subTest(name=name, facts=facts):
                locator._FOUND['root'] = None
                self.add(CUSTOM, 'Update.exe', product='Update')
                self.add(CUSTOM, r'app-1.0.9\Discord.exe')
                self.add(CUSTOM, name, **facts)
                self.assertNothing()
        self.files = {}
        self.add(CUSTOM, r'app-1.0.9\Discord.exe')
        self.assertNothing()

    def test_only_full_local_folders(self):
        for root in (r'\\server\share\Discord', '//server/share/Discord', r'\\?\C:\Discord', 'Discord', r'..\Discord',
                     r'C:Discord', r'\Discord', 'C:\\', 'C:', r'C:\Discord\..', '', '   '):
            with self.subTest(root=root):
                self.assertIsNone(locator._clean_root(root))
                self.uninstall('InstallLocation', root)
                self.assertNothing()
        self.assertEqual(self.checked, [])
        self.assertEqual(locator._clean_root('C:/Apps/x/../Discord/'), r'C:\Apps\Discord')

    def test_a_folder_is_checked_once_per_search(self):
        self.add(CUSTOM, product='Discord PTB')
        self.processes = [CUSTOM + r'\Discord.exe', CUSTOM + r'\app-1\Discord.exe']
        self.uninstall('InstallLocation', CUSTOM.upper())
        self.handler('"%s\\Discord.exe"' % CUSTOM)
        self.assertNothing()
        self.assertEqual(len(self.checked), 1)


class FailureTests(WindowsBase):
    def test_a_failing_source_is_skipped(self):
        self.add(CUSTOM)
        self.links = {'CommonPrograms': CUSTOM + r'\Discord.exe'}
        for value in (PermissionError('synthetic'), OSError('synthetic'), 5, None, '', '"', '%', 'x' * 5000):
            for name in ('InstallLocation', 'DisplayIcon'):
                self.uninstall(name, value)
            self.handler(value)
            with self.subTest(value=str(value)[:20]), \
                    patch.object(locator, '_process_paths', side_effect=TimeoutError('synthetic')):
                locator._FOUND['root'] = None
                self.assertFound(CUSTOM, 'Start menu shortcut')

    def test_a_failing_check_is_skipped(self):
        self.add(CUSTOM)
        self.files[r'E:\Discord\Discord.exe'] = RuntimeError('synthetic')
        self.files[r'F:\Discord\Discord.exe'] = None  # the query gave nothing
        self.processes = [r'E:\Discord\Discord.exe', r'F:\Discord\Discord.exe', CUSTOM + r'\Discord.exe']
        self.assertFound(CUSTOM, 'running process')

    def test_everything_fails(self):
        broken = Mock(side_effect=RuntimeError('synthetic'))
        with patch.multiple(locator, _process_paths=broken, _reg_text=broken, _shortcut_target=broken,
                            _is_file=broken):
            self.assertNothing()


class CacheTests(WindowsBase):
    def test_found_folder_is_kept_until_it_disappears(self):
        self.add(CUSTOM)
        self.uninstall('InstallLocation', CUSTOM)
        self.assertFound(CUSTOM, 'uninstall entry')
        with self.assertNoLogs('discord_tunnel', 'INFO'):
            self.assertEqual(ps.discord_root(), Path(CUSTOM))
        self.assertEqual(len(self.checked), 1)
        self.files = {}
        self.add(USUAL)
        self.assertFound(USUAL, 'usual folder')

    def test_not_found_is_not_kept(self):
        self.assertNothing()
        self.add(CUSTOM)
        self.processes = [CUSTOM + r'\Discord.exe']
        self.assertFound(CUSTOM, 'running process')

    def test_threads_share_one_search(self):
        self.add(USUAL)
        results, barrier = [], threading.Barrier(5)

        def work():
            barrier.wait()
            results.append(ps.discord_root())
        threads = [threading.Thread(target=work) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results, [Path(USUAL)] * 5)
        self.assertEqual(len(self.checked), 1)

    def test_connection_check_uses_the_found_folder_and_never_searches(self):
        owner = {'state': 5, 'local': (ps.LOOPBACK, 5), 'remote': (ps.LOOPBACK, 6), 'pid': 7}
        with patch.object(client_identity, 'connection_rows', lambda: [owner]), \
                patch.object(client_identity, 'process_path', lambda pid: 'synthetic'), \
                patch.object(client_identity, 'owned_discord', return_value=True) as owned:
            check = lambda: client_identity.verified_discord_connection(owner['local'], owner['remote'])
            with patch.object(locator, '_search_windows', side_effect=AssertionError('searched')):
                self.assertTrue(check())
            self.assertEqual(owned.call_args[0][0], Path(LOCAL) / 'Discord')
            self.add(CUSTOM)
            self.processes = [CUSTOM + r'\Discord.exe']
            ps.discord_root()
            self.assertTrue(check())
            self.assertEqual(owned.call_args[0][0], Path(CUSTOM))

    def test_headless_asks_nothing(self):
        touched = Mock(side_effect=AssertionError('asked'))
        names = ('_process_paths', '_reg_text', '_shortcut_target', '_file_facts', '_is_file', '_is_folder',
                 '_app_folders', '_launch_services', '_mac_usual')
        with patch.multiple(locator, **{name: touched for name in names}), \
                patch.object(ps, 'headless', lambda: True):
            self.assertEqual(ps.discord_root(), Path(LOCAL) / 'Discord')
            with patch.object(ps, 'WINDOWS', False):
                self.assertEqual(ps.discord_root(), Path('/Applications/Discord.app'))
        touched.assert_not_called()


class QueryTests(unittest.TestCase):
    """The small functions that would touch Windows, with the system call itself replaced."""

    def test_paths_are_quoted_for_powershell(self):
        with patch.object(ps, 'powershell') as query:
            locator._file_facts("D:\\it's \u2019;x\\Discord.exe")
        self.assertIn("$f='D:\\it''s \u2019\u2019;x\\Discord.exe';", query.call_args[0][0])

    def test_unreadable_process_path_is_asked_natively(self):
        rows = [{'ExecutablePath': None, 'ProcessId': 7}, {'ExecutablePath': None, 'ProcessId': 8},
                {'ExecutablePath': 'a', 'ProcessId': 9}]
        with patch.object(ps, 'powershell', return_value=rows), \
                patch.object(client_identity, 'process_path', {7: 'b'}.get):
            self.assertEqual(locator._process_paths(), ['b', 'a'])
        for answer, expected in ((None, []), ({'ExecutablePath': 'a', 'ProcessId': 9}, ['a'])):
            with patch.object(ps, 'powershell', return_value=answer):
                self.assertEqual(locator._process_paths(), expected)

    def test_registry_view_and_type(self):
        handle = _Handle()
        fake = types.SimpleNamespace(HKEY_LOCAL_MACHINE='hklm', KEY_READ=1, KEY_WOW64_32KEY=512,
                                     OpenKey=Mock(return_value=handle), QueryValueEx=Mock(return_value=('text', 1)))
        with patch.dict(sys.modules, winreg=fake):
            self.assertEqual(locator._reg_text(HKLM, 'key', 'name', VIEW32), 'text')
            fake.OpenKey.assert_called_once_with('hklm', 'key', 0, 513)
            fake.QueryValueEx.assert_called_once_with(handle, 'name')
            fake.QueryValueEx.return_value = (5, 4)
            self.assertEqual(locator._reg_text(HKLM, 'key', 'name'), '')

    def test_newest_version_folder_first(self):
        with patch.object(locator.os, 'listdir', return_value=['app-1.0.9', 'packages', 'app-1.0.10', 'app-1.0.2']):
            self.assertEqual(locator._app_folders('x'), ['app-1.0.10', 'app-1.0.9', 'app-1.0.2'])


class _Handle:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None


class MacTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / 'home'
        self.usual = (self.home / 'system/Discord.app', self.home / 'Applications/Discord.app')
        self.services = Mock(return_value=[])
        self.signed = Mock(return_value=True)
        for target, name, value in ((ps, 'WINDOWS', False), (ps, 'headless', lambda: False),
                                    (ps, 'mac_signed_discord', self.signed), (locator, '_FOUND', {'root': None}),
                                    (locator, '_mac_usual', lambda: self.usual),
                                    (locator, '_launch_services', self.services),
                                    (locator.Path, 'home', lambda: self.home)):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def add(self, path):
        path.mkdir(parents=True, exist_ok=True)
        return path

    def test_usual_places_first(self):
        self.add(self.usual[1])
        self.assertEqual(ps.discord_root(), self.usual[1])
        self.add(self.usual[0])
        self.assertEqual(ps.discord_root(), self.usual[0])
        self.services.assert_not_called()

    def test_launchservices_answer_is_checked_and_kept(self):
        first, second = self.add(self.home / 'a/Discord.app'), self.add(self.home / 'b/Discord.app')
        self.services.return_value = [first, second]
        self.signed.side_effect = lambda item: item == second
        for _ in range(2):
            self.assertEqual(ps.discord_root(), second)
        self.services.assert_called_once()

    def test_nothing_found(self):
        fallback = Path('/Applications/Discord.app')
        self.assertEqual(ps.discord_root(), fallback)
        self.services.side_effect = RuntimeError('synthetic')
        self.assertEqual(ps.discord_root(), fallback)
        self.assertIsNone(locator._FOUND['root'])

    def test_copies_that_are_not_installations(self):
        for item in (self.home / 'Library/Application Support/discord/app-1.0.9/Discord.app',
                     Path('/Volumes/Discord/Discord.app'), self.home / '.Trash/Discord.app',
                     Path('/Volumes/Disk/.Trashes/501/Discord.app'), self.home / '.Trashes/501/Discord.app',
                     Path('/private/var/folders/x/T/AppTranslocation/1/d/Discord.app')):
            with self.subTest(item=item):
                self.services.return_value = [item]
                self.assertEqual(ps.discord_root(), Path('/Applications/Discord.app'))
        self.signed.assert_not_called()


class AbsentMessageTests(unittest.TestCase):
    def test_windows(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(ps, 'WINDOWS', True), \
                patch.object(ps, 'powershell', return_value={'status': 'NotSigned', 'subject': ''}):
            for root in (Path(temp), Path(temp) / 'absent'):
                with self.assertRaisesRegex(RuntimeError, 'bulunamadı.*PTB ve Canary'):
                    ps.launch_discord(root, 54321)
            (Path(temp) / 'Update.exe').write_bytes(b'synthetic')
            with self.assertRaisesRegex(RuntimeError, 'imzası'):
                ps.launch_discord(Path(temp), 54321)

    def test_mac(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(ps, 'WINDOWS', False), \
                patch.object(ps, 'run', return_value=Mock(returncode=1)):
            with self.assertRaisesRegex(RuntimeError, 'bulunamadı.*PTB ve Canary'):
                ps.launch_discord(Path(temp) / 'Discord.app', 54321)
            with self.assertRaisesRegex(RuntimeError, 'imzası'):
                ps.launch_discord(Path(temp), 54321)


if __name__ == '__main__':
    unittest.main()

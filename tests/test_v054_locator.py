import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""0.5.4: finding the official Discord. Runs on every system: files, registry, processes, shortcuts and
LaunchServices are all replaced, nothing real is read. All paths are synthetic."""
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

import client_identity
import discord_locator as locator
import platform_support as ps
import portable_app as app
from test_v020 import lifecycle_patches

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
        self.checked, self.now = [], 1000
        same = lambda path: path.replace('/', '\\')  # os.path.join on a Mac
        for target, name, value in (
                (ps, 'WINDOWS', True), (ps, 'headless', lambda: False),
                (ps, 'powershell', Mock(side_effect=AssertionError('real query'))),
                (locator, '_FOUND', {'root': None}), (locator, '_NOTHING', {'until': 0, 'stamps': None}),
                (locator, '_clock', lambda: self.now),
                (locator, '_stamp', lambda path: repr(self.files.get(same(path)))),
                (locator, '_is_file', lambda path: same(path) in self.files),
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
        root = root.replace('/', '\\')
        names = {item[len(root) + 1:].split('\\')[0] for item in self.files if item.startswith(root + '\\app-')}
        return sorted(names, reverse=True)

    def facts(self, path):
        path = path.replace('/', '\\')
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
        locator._NOTHING['until'] = 0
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

    def test_only_version_folders_are_stripped(self):
        for folder in ('app-discord', 'phoenix-', 'application-1'):
            with self.subTest(folder=folder):
                locator._FOUND['root'] = None
                root = 'D:\\' + folder
                self.add(root)
                self.processes = [root + r'\Discord.exe']
                self.assertFound(root, 'running process')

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
        locator._NOTHING['until'] = 0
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

    def test_not_found_is_kept_only_for_a_moment(self):
        self.assertNothing()
        self.add(CUSTOM)
        self.processes = [CUSTOM + r'\Discord.exe']
        self.now += 29
        self.assertEqual(ps.discord_root(), Path(LOCAL) / 'Discord')
        self.assertEqual(self.checked, [])
        self.now += 2
        self.assertFound(CUSTOM, 'running process')

    def test_a_fresh_installation_in_the_usual_folder_is_seen_at_once(self):
        self.assertNothing()
        self.add(USUAL)
        self.assertFound(USUAL, 'usual folder')
        locator._FOUND['root'], self.files = None, {}  # the same for the older layout
        self.add(USUAL, 'Update.exe', product='Update')
        self.assertNothing()
        self.add(USUAL, r'app-1.0.9\Discord.exe')
        self.assertFound(USUAL, 'usual folder')

    def test_left_over_folder_is_not_a_discord(self):
        self.add(CUSTOM)
        self.processes = [CUSTOM + r'\Discord.exe']
        self.assertFound(CUSTOM, 'running process')
        self.files = {}
        self.add(CUSTOM, r'app-1.0.9\Discord.exe')
        self.assertNothing()

    def test_deadline_for_the_whole_search_never_costs_the_usual_folder(self):
        self.add(USUAL)
        asked = []

        def slow(*args):
            asked.append(args)
            self.now += 6
            raise TimeoutError('synthetic')
        with patch.multiple(locator, _process_paths=slow, _reg_text=slow, _shortcut_target=slow):
            self.assertEqual(locator.verified_root(), Path(USUAL))
        self.assertEqual(len(asked), 3)  # after 15 s the other sources are skipped

    def test_usual_folder_gets_another_try_when_its_first_check_had_no_answer(self):
        self.add(USUAL)
        self.processes = [USUAL + r'\Discord.exe']
        answers = iter([TimeoutError('synthetic')])

        def facts(path):
            for error in answers:
                self.now += 20
                raise error
            return self.facts(path)
        with patch.object(locator, '_file_facts', facts):
            self.assertEqual(locator.verified_root(), Path(USUAL))

    def test_a_starter_that_arrives_during_the_check_is_not_started_unchecked(self):
        lists = iter([[USUAL + r'\Update.exe'], [USUAL + r'\Discord.exe']])
        with patch.object(locator, 'programs', lambda root: next(lists)), \
                patch.object(locator, '_file_facts', return_value={'status': 'Valid', 'subject': SUBJECT, 'product': 'Update'}):
            self.assertEqual(locator.verified_starter(USUAL), Path(USUAL + r'\Update.exe'))

    def test_a_query_gets_only_the_time_that_is_left(self):
        with patch.object(ps, 'powershell') as query:
            locator._ask('x')
            self.assertEqual(query.call_args[1], {'timeout': 8})
            with patch.object(locator._SEARCH, 'until', self.now + 3, create=True):
                locator._ask('x')
                self.assertEqual(query.call_args[1], {'timeout': 3})
                self.now += 3
                with self.assertRaises(TimeoutError):
                    locator._ask('x')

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
                 '_app_folders', '_launch_services', '_mac_usual', '_stamp')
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
        with patch.object(locator.os, 'listdir',
                          return_value=['app-1.0.9', 'packages', 'app-1.0.10', 'app-x', 'app-1.0.2']):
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
                                    (locator, '_NOTHING', {'until': 0, 'stamps': None}),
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
        self.signed.side_effect = Path.is_dir
        self.assertEqual(ps.discord_root(), self.usual[1])
        self.add(self.usual[0])
        locator._FOUND['root'] = None
        self.assertEqual(ps.discord_root(), self.usual[0])
        self.services.assert_not_called()

    def test_foreign_app_in_the_usual_place_does_not_hide_the_official_one(self):
        self.add(self.usual[0])
        official = self.add(self.home / 'a/Discord.app')
        self.signed.side_effect = lambda item: item == official
        self.assertEqual(ps.discord_root(), self.usual[0])  # nothing verified: the usual place, as before
        self.assertIsNone(locator.verified_root())
        locator._NOTHING['until'] = 0
        self.services.return_value = [official]
        self.assertEqual(ps.discord_root(), official)
        self.assertEqual(locator.known_root(), official)

    def test_launchservices_answer_is_checked_and_kept(self):
        self.signed.side_effect = lambda item: item == second
        first, second = self.add(self.home / 'a/Discord.app'), self.add(self.home / 'b/Discord.app')
        self.services.return_value = [first, second]
        for _ in range(2):
            self.assertEqual(ps.discord_root(), second)
        self.services.assert_called_once()

    def test_nothing_found(self):
        self.signed.return_value = False
        fallback = Path('/Applications/Discord.app')
        self.assertEqual(ps.discord_root(), fallback)
        locator._NOTHING['until'] = 0
        self.services.side_effect = RuntimeError('synthetic')
        self.assertEqual(ps.discord_root(), fallback)
        self.assertIsNone(locator._FOUND['root'])

    def test_copies_that_are_not_installations(self):
        for item in (self.home / 'Library/Application Support/discord/app-1.0.9/Discord.app',
                     Path('/Volumes/Discord/Discord.app'), self.home / '.Trash/Discord.app',
                     Path('/Applications/Discord Stable.app'), Path('/Applications/discord.app'),  # its processes would not be recognised
                     Path('/Volumes/Disk/.Trashes/501/Discord.app'), self.home / '.Trashes/501/Discord.app',
                     Path('/private/var/folders/x/T/AppTranslocation/1/d/Discord.app')):
            with self.subTest(item=item):
                locator._NOTHING['until'] = 0
                self.signed.side_effect = lambda bundle: bundle not in self.usual
                self.services.return_value = [item]
                self.assertEqual(ps.discord_root(), Path('/Applications/Discord.app'))


class MacSignatureTests(unittest.TestCase):
    GOOD = 'Executable=x\nIdentifier=com.hnc.Discord\nTeamIdentifier=%s\n' % ps.DISCORD_TEAM_ID

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app = Path(temp.name) / 'Discord.app'
        (self.app / 'Contents/_CodeSignature').mkdir(parents=True)
        (self.app / 'Contents/_CodeSignature/CodeResources').write_text('x')
        for p in (patch.object(ps, 'WINDOWS', False), patch.object(ps, '_signed_bundles', {})):
            p.start()
            self.addCleanup(p.stop)

    def codesign(self, text, code=0):
        return patch.object(ps, 'run', return_value=Mock(returncode=code, stdout='', stderr=text))

    def test_publisher_and_identifier_are_both_needed(self):
        for text, code, expected in (
                (self.GOOD, 0, True), (self.GOOD, 1, False), ('', 0, False),
                (self.GOOD.replace('com.hnc.Discord', 'com.hnc.DiscordPTB'), 0, False),
                (self.GOOD.replace('com.hnc.Discord', 'com.hnc.DiscordCanary'), 0, False),
                (self.GOOD.replace(ps.DISCORD_TEAM_ID, 'OTHER12345'), 0, False),
                (self.GOOD.replace('\nIdentifier=', '\nOther=Identifier='), 0, False)):
            with self.subTest(text=text, code=code), self.codesign(text, code):
                ps._signed_bundles.clear()
                self.assertIs(ps.mac_signed_discord(self.app), expected)

    def test_every_start_checks_again(self):  # a changed file inside need not change the time stamp
        with patch.object(ps.subprocess, 'Popen') as popen:
            with self.codesign(self.GOOD) as run:
                self.assertTrue(ps.mac_signed_discord(self.app))
                self.assertTrue(ps.mac_signed_discord(self.app))
                self.assertEqual(sum('--verify' in call[0][0] for call in run.call_args_list), 1)
                ps.launch_discord(self.app, 54321)
            popen.assert_called_once()
            with self.codesign('', 1), self.assertRaisesRegex(RuntimeError, 'imzası'):
                ps.launch_discord(self.app, 54321)
            popen.assert_called_once()

    def test_launch_refuses_another_publisher(self):
        with self.codesign(self.GOOD.replace(ps.DISCORD_TEAM_ID, 'OTHER12345')), \
                patch.object(ps.subprocess, 'Popen') as popen:
            with self.assertRaisesRegex(RuntimeError, 'imzası'):
                ps.launch_discord(self.app, 54321)
        popen.assert_not_called()

    def test_a_no_is_checked_again_later(self):
        now = [1000]
        with patch.object(ps.time, 'monotonic', lambda: now[0]):
            with self.codesign('', 1) as run:
                self.assertFalse(ps.mac_signed_discord(self.app))
                self.assertFalse(ps.mac_signed_discord(self.app))
                run.assert_called_once()
            now[0] += 31
            with self.codesign(self.GOOD):
                self.assertTrue(ps.mac_signed_discord(self.app))


class OwnershipTests(unittest.TestCase):
    """Windows: which programs in Discord's folder are Discord itself."""

    def test_only_discords_own_places(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(ps, 'WINDOWS', True):
            root = Path(temp) / 'Discord'
            for path, expected in (('Discord.exe', True), ('Update.exe', True), ('app-1.0.9/Discord.exe', True),
                                   ('phoenix-2.0.1/Discord.exe', True), ('APP-1.0.9/DISCORD.EXE', True),
                                   ('app-1.0.9/Update.exe', False), ('app-1.0.9/x/Discord.exe', False),
                                   ('x/Discord.exe', False), ('app-discord/Discord.exe', False),
                                   ('x/app-1.0.9/Discord.exe', False), ('Other.exe', False),
                                   ('../Discord.exe', False), ('app-1.0.9', False), ('', False)):
                with self.subTest(path=path):
                    self.assertIs(ps.owned_discord(root, root / path, Path(path).name), expected
                                  if Path(path).name.lower().endswith('.exe') else False)
            self.assertFalse(ps.owned_discord(root, root / 'Discord.exe', 'Update.exe'))

    def test_quitting_ends_only_discords_own_processes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'Discord'

            def row(pid, path, line=''):
                return {'Name': Path(path).name, 'ExecutablePath': str(root / path), 'ProcessId': pid,
                        'CommandLine': line}
            rows = [row(1, 'app-1.0.9/Discord.exe', '--type=renderer'), row(2, 'app-1.0.9/Discord.exe'),
                    row(3, 'Update.exe', None), row(4, 'x/Discord.exe'), row(5, '../Other/Discord.exe'),
                    dict(row(6, 'Discord.exe'), ExecutablePath=None), dict(row(7, 'Discord.exe'), ExecutablePath=None)]
            native = {6: str(root / 'Discord.exe'), 7: None}  # Windows left both out of the query
            for gone, calls in (([False], 1), ([True] * 3 + [False], 2)):  # still there: a second round
                clock = iter(range(0, 1000, 3))
                with self.subTest(gone=gone), patch.object(ps, 'WINDOWS', True), \
                        patch.object(ps, 'headless', lambda: False), \
                        patch.object(ps, 'powershell', return_value=rows), \
                        patch.object(client_identity, 'process_path', native.get), \
                        patch.object(locator, 'official_program', return_value=True), \
                        patch.object(ps, 'run') as run, patch.object(ps, 'discord_running', side_effect=gone), \
                        patch.object(ps.time, 'monotonic', lambda: next(clock)), patch.object(ps.time, 'sleep'):
                    self.assertTrue(ps.quit_discord(root))
                self.assertEqual([call[0][0] for call in run.call_args_list],
                                 [['taskkill.exe', '/F', '/PID', '2', '/PID', '3', '/PID', '6', '/PID', '1']] * calls)

    def test_another_apps_updater_in_the_same_folder_is_left_alone(self):
        with tempfile.TemporaryDirectory() as temp:
            rows = [{'Name': name, 'ExecutablePath': str(Path(temp) / name), 'ProcessId': pid, 'CommandLine': ''}
                    for pid, name in ((1, 'Update.exe'), (2, 'Discord.exe'))]
            other = {'status': 'Valid', 'subject': 'CN=Other, O=Other', 'product': 'Update'}
            for facts in (Mock(return_value=other), Mock(side_effect=RuntimeError('synthetic')),
                          Mock(side_effect=TypeError('synthetic'))):
                with self.subTest(facts=facts), patch.object(ps, 'WINDOWS', True), \
                        patch.object(ps, 'powershell', return_value=rows), \
                        patch.object(locator, '_ANSWERS', {}), \
                        patch.object(locator, '_file_facts', facts), patch.object(ps, 'run') as run:
                    ps._end_discord_windows(Path(temp))
                    # Afterwards only that updater runs: it must not look like Discord, or no restart follows.
                    with patch.object(ps, 'powershell', return_value=rows[:1]):
                        if facts.side_effect:
                            self.assertRaises(RuntimeError, ps.discord_running, Path(temp))  # unknown, not "closed"
                        else:
                            self.assertIs(ps.discord_running(Path(temp)), False)
                self.assertEqual(run.call_args[0][0], ['taskkill.exe', '/F', '/PID', '2'])


    def test_a_reading_without_an_answer_does_not_stop_the_closing(self):
        late = subprocess.TimeoutExpired('synthetic', 8)
        for readings, sweeps, expected in (([late, False], [None], True), ([late] * 3 + [False], [None, late], True),
                                           ([late] * 50, [None, None], False)):
            clock = iter(range(0, 1000, 3))
            with self.subTest(readings=len(readings)), patch.object(ps, 'WINDOWS', True), \
                    patch.object(ps, 'headless', lambda: False), \
                    patch.object(ps, '_end_discord_windows', side_effect=sweeps) as sweep, \
                    patch.object(ps, 'discord_running', side_effect=readings), \
                    patch.object(ps.time, 'monotonic', lambda: next(clock)), patch.object(ps.time, 'sleep'):
                self.assertIs(ps.quit_discord(Path('x')), expected)
            self.assertEqual(sweep.call_count, len(sweeps))

    def test_one_certain_discord_outweighs_an_unanswered_updater(self):
        with tempfile.TemporaryDirectory() as temp:
            rows = [{'Name': name, 'ExecutablePath': str(Path(temp) / name), 'ProcessId': 1}
                    for name in ('Update.exe', 'Discord.exe')]
            with patch.object(ps, 'WINDOWS', True), patch.object(locator, '_ANSWERS', {}), \
                    patch.object(locator, '_file_facts', side_effect=subprocess.TimeoutExpired('synthetic', 8)):
                for order in (rows, rows[::-1]):
                    with patch.object(ps, 'powershell', return_value=order):
                        self.assertIs(ps.discord_running(Path(temp)), True)
                with patch.object(ps, 'powershell', return_value=rows[:1]):
                    self.assertRaises(subprocess.TimeoutExpired, ps.discord_running, Path(temp))


class SuperviseTests(unittest.IsolatedAsyncioTestCase):
    async def test_tray_actions_stay_with_the_discord_of_this_tunnel(self):
        seen = []
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False, True] + [False] * 20, clock=range(0, 1000, 7))
            m['launch_discord'].side_effect = lambda *_: seen.append(app.session_discord())
            stack.enter_context(patch('portable_app.discord_root', side_effect=[Path('first'), Path('second')]))
            await app.supervise()
            self.assertEqual((seen, app.session_discord()), ([Path('first')], Path('second')))

    async def test_absent_discord_is_reported_before_the_network_test(self):
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False])
            m['discord_absent'].return_value = True
            m['test_transport'].return_value = False
            with self.assertRaisesRegex(RuntimeError, 'bulunamadı.*PTB ve Canary'):
                await app.supervise()
            m['start_owned_upstream'].assert_not_awaited()

    async def test_autostart_check_never_blocks_the_bridge(self):
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False, True] + [False] * 10, clock=range(0, 1000, 7))
            threads = []
            m['suppress_discord_autostart'].side_effect = lambda: threads.append(threading.get_ident())
            m['suppress_discord_autostart'].__name__ = 'suppress'
            await app.supervise()
        self.assertEqual(len(threads), 2)  # when Discord was seen, and at the end
        self.assertNotIn(threading.get_ident(), threads)


class AbsentMessageTests(unittest.TestCase):
    def test_windows(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(ps, 'WINDOWS', True), \
                patch.object(ps, 'powershell', return_value={'status': 'NotSigned', 'subject': ''}):
            for root in (Path(temp), Path(temp) / 'absent'):
                with self.assertRaisesRegex(RuntimeError, 'bulunamadı.*PTB ve Canary'):
                    ps.launch_discord(root, 54321)
            (Path(temp) / 'Update.exe').write_bytes(b'synthetic')  # stays behind when Discord is removed
            with self.assertRaisesRegex(RuntimeError, 'bulunamadı.*PTB ve Canary'):
                ps.launch_discord(Path(temp), 54321)
            (Path(temp) / 'app-1.0.9').mkdir()
            (Path(temp) / 'app-1.0.9/Discord.exe').write_bytes(b'synthetic')
            with self.assertRaisesRegex(RuntimeError, 'imzası'):
                ps.launch_discord(Path(temp), 54321)

    def test_windows_starts_only_the_supported_edition(self):
        ptb = {'status': 'Valid', 'subject': SUBJECT, 'product': 'Discord PTB'}  # the right signer
        for files in (['Discord.exe', 'Update.exe'], ['Update.exe', 'app-1.0.9/Discord.exe']):
            with self.subTest(files=files), tempfile.TemporaryDirectory() as temp, patch.object(ps, 'WINDOWS', True), \
                    patch.object(ps, 'powershell', return_value=ptb), \
                    patch.object(ps.subprocess, 'Popen') as popen:
                for name in files:
                    (Path(temp) / name).parent.mkdir(exist_ok=True)
                    (Path(temp) / name).write_bytes(b'synthetic')
                with self.assertRaisesRegex(RuntimeError, 'imzası'):
                    ps.launch_discord(Path(temp), 54321)
                popen.assert_not_called()

    def test_mac(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(ps, 'WINDOWS', False), \
                patch.object(ps, 'run', return_value=Mock(returncode=1)):
            with self.assertRaisesRegex(RuntimeError, 'bulunamadı.*PTB ve Canary'):
                ps.launch_discord(Path(temp) / 'Discord.app', 54321)
            with self.assertRaisesRegex(RuntimeError, 'imzası'):
                ps.launch_discord(Path(temp), 54321)


if __name__ == '__main__':
    unittest.main()

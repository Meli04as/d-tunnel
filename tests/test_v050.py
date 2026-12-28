import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""0.5.0: in-app updates sealed by the owner, release notes page, D-Tunnel name and old-name migration.
Only synthetic data: the signing key is the public RFC 8032 test vector, never a real seal."""
import hashlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ed25519
import portable_app as app
import updater

# RFC 8032 section 7.1, TEST 1 and TEST 2 (public test data)
RFC = [('9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60',
        'd75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a', '',
        'e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b'),
       ('4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb',
        '3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c', '72',
        '92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00')]
SEED = bytes.fromhex(RFC[0][0])
PUBLIC = bytes.fromhex(RFC[0][1])
PAYLOAD = b'synthetic installer bytes'


def manifest(version='9.0.0', payload=PAYLOAD, **extra):
    entry = {'ad': 'DTunnel-Setup-' + version + '.exe', 'sha256': hashlib.sha256(payload).hexdigest(),
             'boyut': len(payload)}
    data = {'urun': 'D-Tunnel', 'surum': version,
            'dosyalar': {'windows': entry, 'mac': dict(entry, ad='DTunnel-Mac-' + version + '.dmg')},
            'notlar': [{'surum': version, 'tarih': '2030-01-01', 'yeni': ['Sentetik özellik'],
                        'duzeltilen': ['Sentetik düzeltme']}]}
    data.update(extra)
    return json.dumps(data).encode()


def sealed(body, seed=SEED):
    return ed25519.sign(seed, body).hex().encode()


class Ed25519Tests(unittest.TestCase):
    def test_rfc8032_vectors(self):
        for secret, public, message, signature in RFC:
            secret, public, message, signature = map(bytes.fromhex, (secret, public, message, signature))
            self.assertEqual(ed25519.public_key(secret), public)
            self.assertEqual(ed25519.sign(secret, message), signature)
            self.assertTrue(ed25519.verify(public, message, signature))
            self.assertFalse(ed25519.verify(public, message + b'x', signature))

    def test_bad_inputs_are_rejected_without_errors(self):
        good = ed25519.sign(SEED, b'm')
        for public, signature in ((PUBLIC, good[:63]), (PUBLIC[:31], good), (b'\xff' * 32, good),
                                  (PUBLIC, good[:32] + b'\xff' * 32), ('text', good), (PUBLIC, None)):
            self.assertFalse(ed25519.verify(public, b'm', signature))


class ManifestTests(unittest.TestCase):
    def test_sealed_manifest_is_accepted(self):
        body = manifest()
        self.assertEqual(updater.verify_manifest(body, sealed(body), PUBLIC)['surum'], '9.0.0')

    def test_changed_manifest_or_other_key_is_refused(self):
        body = manifest()
        changed = body.replace(b'9.0.0', b'9.0.1')
        other = bytes.fromhex(RFC[1][0])
        for data, seal, key in ((changed, sealed(body), PUBLIC), (body, sealed(body, other), PUBLIC),
                                (body, b'not hex', PUBLIC), (body, sealed(body), None)):
            with self.assertRaises(updater.UpdateError):
                updater.verify_manifest(data, seal, key)

    def test_unsafe_contents_are_refused_even_when_sealed(self):
        bad = [json.loads(manifest()) for _ in range(5)]
        bad[0]['dosyalar']['windows']['ad'] = '../../evil.exe'
        bad[1]['dosyalar']['windows']['sha256'] = 'abc'
        bad[2]['urun'] = 'Other'
        bad[3]['dosyalar']['windows']['boyut'] = True
        bad[4]['surum'] = '9.0.0; rm'
        for data in bad:
            body = json.dumps(data).encode()
            with self.assertRaises(updater.UpdateError):
                updater.verify_manifest(body, sealed(body), PUBLIC)

    def test_versions(self):
        self.assertTrue(updater.is_newer('0.5.10', '0.5.9'))
        self.assertFalse(updater.is_newer('0.5.0', '0.5.0'))
        self.assertFalse(updater.is_newer('0.4.9', '0.5.0'))


class CheckTests(unittest.TestCase):
    def fetch(self, body):
        files = {updater.MANIFEST: body, updater.SEAL: sealed(body)}
        return patch('updater._read_small', side_effect=lambda url, limit, timeout=20: files[url.rsplit('/', 1)[1]])

    def test_newer_version_is_offered_same_or_older_is_not(self):
        with patch('update_key.PUBLIC_KEY_HEX', PUBLIC.hex()):
            with self.fetch(manifest('9.0.0')):
                self.assertEqual(updater.check('0.5.0')['surum'], '9.0.0')
            with self.fetch(manifest('0.5.0')):
                self.assertIsNone(updater.check('0.5.0'))
            with self.fetch(manifest('0.4.0')):  # a replayed old sealed release never downgrades
                self.assertIsNone(updater.check('0.5.0'))

    def test_no_seal_in_app_means_no_update(self):
        with patch('update_key.PUBLIC_KEY_HEX', None), self.fetch(manifest()) as read:
            with self.assertRaises(updater.UpdateError):
                updater.check('0.5.0')
            read.assert_not_called()

    def test_shipped_app_has_no_test_key(self):
        import update_key
        self.assertNotEqual(update_key.PUBLIC_KEY_HEX, PUBLIC.hex())


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class DownloadTests(unittest.TestCase):
    def run_download(self, payload, data):
        folder = Path(self.temp.name) / 'guncelleme'
        with patch('updater._open', return_value=FakeResponse(payload)) as opened:
            path = updater.download(json.loads(data), folder)
        return folder, path, opened

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def test_good_download_lands_and_url_is_fixed(self):
        folder, path, opened = self.run_download(PAYLOAD, manifest())
        self.assertEqual(path.read_bytes(), PAYLOAD)
        url = opened.call_args[0][0]
        self.assertTrue(url.startswith('https://github.com/' + updater.REPO + '/releases/download/v9.0.0/'))

    def test_changed_or_bigger_file_is_thrown_away(self):
        for payload in (b'synthetic installer bytez', PAYLOAD + b'extra'):
            folder = Path(self.temp.name) / 'guncelleme'
            with patch('updater._open', return_value=FakeResponse(payload)):
                with self.assertRaises(updater.UpdateError):
                    updater.download(json.loads(manifest()), folder)
            self.assertEqual([p.name for p in folder.iterdir()], [])

    def test_only_https(self):
        with self.assertRaises(updater.UpdateError):
            updater._open('http://github.com/x', 5)


class NotesTests(unittest.TestCase):
    def test_bundled_notes_cover_this_version(self):
        notes = updater.bundled_notes()
        self.assertEqual(notes[0]['surum'], app.VERSION)
        self.assertTrue(notes[0]['yeni'] or notes[0]['duzeltilen'])

    def test_page_escapes_text_and_marks_new_version(self):
        entries = updater.merge_notes(
            [{'surum': '0.5.0', 'tarih': '', 'yeni': ['eski'], 'duzeltilen': []}],
            [{'surum': '0.6.0', 'tarih': '', 'yeni': ['<script>x</script>'], 'duzeltilen': ['ok']}])
        self.assertEqual([e['surum'] for e in entries], ['0.6.0', '0.5.0'])
        page = updater.notes_html(entries, '0.5.0', '0.6.0')
        self.assertNotIn('<script>', page)
        self.assertIn('&lt;script&gt;', page)
        self.assertIn('henüz kurulu değil', page)
        self.assertIn('Kurulu sürüm', page)

    def test_bad_note_entries_are_dropped(self):
        self.assertEqual(updater.clean_notes([{'surum': 'x'}, 'text', {'surum': '1.0', 'yeni': [1, 'a']}]),
                         [{'surum': '1.0', 'tarih': '', 'yeni': ['a'], 'duzeltilen': []}])


@unittest.skipIf(sys.platform != 'win32', 'Windows only')
class WindowsUpdateInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / 'state'
        self.folder.mkdir()
        (self.folder / 'installation.json').write_text(json.dumps({'product': 'DTunnel'}))
        self.exe = Path(self.temp.name) / 'DTunnel-Setup.exe'
        self.exe.write_text('new build')

    def install(self, running, autostart):
        state = {'running': running}
        calls = {}
        with patch('portable_app.state_root', return_value=self.folder), \
                patch('portable_app.discord_root', return_value=Path(self.temp.name)), \
                patch('portable_app.byedpi_path'), \
                patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', str(self.exe)), \
                patch('portable_app.tunnel_running', side_effect=lambda f: state['running']), \
                patch('portable_app.app_running', side_effect=lambda f: state['running']), \
                patch('portable_app.send_request', side_effect=lambda f, w: state.update(running=False)) as send, \
                patch('portable_app.autostart_enabled', return_value=autostart), \
                patch('portable_app.enable_autostart') as enable, \
                patch('portable_app.shortcut_paths', return_value=[]), \
                patch('portable_app.old_shortcut_paths', return_value=[]), \
                patch('portable_app.register_uninstall'), patch('portable_app.time.sleep'), \
                patch('portable_app.ask') as ask, patch('portable_app.show') as show, \
                patch('portable_app.spawn_detached') as spawn:
            app.install(update=True)
            calls.update(send=send, enable=enable, ask=ask, show=show, spawn=spawn)
        return calls

    def test_update_closes_old_copy_replaces_and_reopens_without_questions(self):
        calls = self.install(running=True, autostart=True)
        calls['send'].assert_called_once_with(self.folder, 'kapat')
        calls['ask'].assert_not_called()
        self.assertEqual((self.folder / 'DTunnel.exe').read_text(), 'new build')
        calls['enable'].assert_called_once_with(self.folder / 'DTunnel.exe')
        self.assertEqual(calls['spawn'].call_args[0][0], [str(self.folder / 'DTunnel.exe'), '--launch'])

    def test_idle_update_only_says_done(self):
        calls = self.install(running=False, autostart=False)
        calls['send'].assert_not_called()
        calls['spawn'].assert_not_called()
        calls['enable'].assert_not_called()
        self.assertIn('güncellendi', calls['show'].call_args[0][0])

    def test_update_without_installation_is_refused(self):
        (self.folder / 'installation.json').unlink()
        with patch('portable_app.state_root', return_value=self.folder), \
                patch('portable_app.discord_root', return_value=Path(self.temp.name)), \
                patch('portable_app.byedpi_path'):
            with self.assertRaises(RuntimeError):
                app.install(update=True)


class NameTests(unittest.TestCase):
    def test_visible_name_is_d_tunnel_and_old_shortcuts_are_cleaned(self):
        self.assertEqual(app.APP_NAME, 'D-Tunnel.app')
        self.assertIn('Discord Tunnel.app', app.OLD_APP_NAMES)
        with patch('portable_app.shortcut_paths', return_value=[Path('Desk/D-Tunnel.lnk')]):
            names = {p.name for p in app.old_shortcut_paths()}
        self.assertEqual(names, {'Discord Tunnel.lnk', 'Discord Tünel.lnk'})

    def test_main_routes_update_flag(self):
        with patch.object(sys, 'argv', ['x', '--update']), patch('portable_app.install') as install, \
                patch('portable_app.setup_logging'):
            app.main()
        install.assert_called_once_with(update=True, dmg_mount=None)


class ReviewFixTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_versions_strict_and_padded(self):
        self.assertFalse(updater.is_newer('0.5', '0.5.0'))
        for bad in ('0.6.0\n', '0.\u0665.0', ' 0.6.0'):
            with self.assertRaises(updater.UpdateError):
                updater.parse_version(bad)

    def test_locked_target_is_left_intact_and_stage_removed(self):
        source, target = self.root / 'new.exe', self.root / 'DTunnel.exe'
        source.write_text('new'); target.write_text('old')
        with patch('portable_app.os.replace', side_effect=PermissionError), patch('portable_app.time.sleep'):
            with self.assertRaises(RuntimeError):
                app.replace_file(source, target, attempts=3)
        self.assertEqual(target.read_text(), 'old')
        self.assertFalse((self.root / 'DTunnel.exe.new').exists())
        app.replace_file(source, target)
        self.assertEqual(target.read_text(), 'new')

    def test_changed_download_is_not_started(self):
        data = json.loads(manifest())
        path = self.root / data['dosyalar']['windows']['ad']
        path.write_bytes(PAYLOAD + b'!')
        with patch('updater._detached') as start, patch('updater.platform_key', return_value='windows'), \
                patch.object(updater.sys, 'platform', 'win32'):  # Windows branch on every OS
            with self.assertRaises(updater.UpdateError):
                updater.start_install(path, data)
            start.assert_not_called()
            path.write_bytes(PAYLOAD)
            updater.start_install(path, data)
            start.assert_called_once_with([str(path), '--update'])

    def test_only_two_backups_kept(self):
        import os, time
        backup = self.root / 'onceki-surumler.noindex'
        for i in range(4):
            item = backup / ('D-Tunnel.app.previous-' + str(i)); item.mkdir(parents=True)
            os.utime(item, (time.time() + i, time.time() + i))
        app.prune_backups(self.root)
        self.assertEqual(sorted(p.name for p in backup.iterdir()),
                         ['D-Tunnel.app.previous-2', 'D-Tunnel.app.previous-3'])

    def test_update_refuses_same_or_older_than_installed(self):
        (self.root / 'installation.json').write_text(json.dumps({'product': 'DTunnel',
                                                                 'version': app.VERSION}))
        with patch('portable_app.state_root', return_value=self.root), \
                patch('portable_app.discord_root', return_value=self.root), patch('portable_app.byedpi_path'), \
                patch('portable_app.send_request') as send:
            with self.assertRaises(RuntimeError):
                app.install(update=True)
        send.assert_not_called()


class ClearDownloads(unittest.TestCase):
    def test_removes_files_keeps_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'guncelleme'
            (folder / 'mnt').mkdir(parents=True)
            (folder / 'DTunnel-Setup-9.0.0.exe').write_bytes(b'x')
            self.assertEqual(updater.clear_downloads(folder), 1)
            self.assertEqual([p.name for p in folder.iterdir()], ['mnt'])

    def test_missing_folder_is_fine(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(updater.clear_downloads(Path(tmp) / 'yok'), 0)


class ReadmeDownloadLinks(unittest.TestCase):
    def test_download_buttons_point_at_the_newest_released_version(self):
        # The source may be ahead of the last release; a button to an unreleased version would be a dead link.
        root = Path(__file__).resolve().parents[1]
        readme = (root / 'README.md').read_text(encoding='utf-8')
        changelog = (root / 'CHANGELOG.md').read_text(encoding='utf-8')
        v = re.search(r'^## \[([\d.]+)\] - \d{4}-\d\d-\d\d$', changelog, re.M).group(1)
        if v != app.VERSION:
            self.assertIn('\n## ' + app.VERSION + ' - not released yet\n', changelog)
        self.assertEqual(set(re.findall(r'/releases/download/v([\d.]+)/', readme)), {v})
        for name in ('DTunnel-Setup-' + v + '.exe', 'DTunnel-Mac-' + v + '.dmg'):
            self.assertIn('/releases/download/v' + v + '/' + name, readme)
        self.assertIn('Version ' + v + ' ', readme)


if __name__ == '__main__':
    unittest.main()


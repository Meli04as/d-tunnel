import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""Error reports: synthetic data only, the network opener is always mocked."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import error_report as er
import portable_app as app
import report_config

REAL_OPENER = er._opener
REAL_SPAWN = er._spawn
UNATTENDED = er._unattended
DSN = 'https://examplekey@o0.ingest.de.sentry.io/1'
USER = 'ornekkullanici'


class FakeResponse:
    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, status=200, fail=False):
        self.requests, self.status, self.fail = [], status, fail

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        if self.fail:
            raise OSError('synthetic network down')
        return FakeResponse(self.status)


def raise_here():
    raise RuntimeError(r'Dosya C:\Users\%s\AppData\x.log açılamadı?token=abc' % USER)


def captured_exc():
    try:
        raise_here()
    except RuntimeError:
        import sys
        return sys.exc_info()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.settings = {}
        self.clock = [1_000_000.0]
        self.opener = FakeOpener()
        self.questions = []
        er.reset()
        er.init('9.9.9', lambda: self.folder, self.settings.get,
                lambda k, v: self.settings.__setitem__(k, v), self.ask)
        self.answer = True
        for p in (patch.object(report_config, 'REPORT_DSN', DSN), patch.object(er, '_opener', lambda: self.opener),
                  patch.object(er, '_now', lambda: self.clock[0]),
                  patch.object(er, '_spawn', self.run_now), patch.object(er, '_unattended', lambda: False),
                  patch.object(Path, 'home', classmethod(lambda cls: Path('C:/Users/' + USER)))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(er.reset)

    def ask(self, text):
        self.questions.append(text)
        return self.answer

    @staticmethod
    def run_now(function):
        function()

        class Done:
            def join(self, timeout=None):
                pass
        return Done()

    def sent(self):
        return len(self.opener.requests)

    def body(self, index=-1):
        return self.opener.requests[index][0].data


class DsnAndEnvelope(Base):
    def test_parse_dsn(self):
        url, key = er.parse_dsn(DSN)
        self.assertEqual(url, 'https://o0.ingest.de.sentry.io/api/1/envelope/')
        self.assertEqual(key, 'examplekey')

    def test_http_and_broken_dsn_refused(self):
        for bad in ('http://k@host/1', '', 'https://host/1', 'https://k@host/', 'ftp://k@host/1'):
            with self.assertRaises(ValueError):
                er.parse_dsn(bad)
        with patch.object(report_config, 'REPORT_DSN', 'http://k@host/1'):
            self.assertFalse(er.send_envelope(b'x', '1'))
        self.assertEqual(self.sent(), 0)

    def test_request_header_timeout_and_direct_opener(self):
        self.assertTrue(er.send_envelope(b'x', '9.9.9'))
        request, timeout = self.opener.requests[0]
        self.assertEqual(request.full_url, 'https://o0.ingest.de.sentry.io/api/1/envelope/')
        self.assertEqual(request.get_header('X-sentry-auth'),
                         'Sentry sentry_version=7, sentry_key=examplekey, sentry_client=d-tunnel/9.9.9')
        self.assertEqual(timeout, 15)

    def test_real_opener_has_empty_proxy_and_https_only_redirects(self):
        import urllib.request
        opener = REAL_OPENER()
        proxies = [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
        # ProxyHandler({}) has no handler methods, so build_opener drops it and also skips the default
        # environment-reading ProxyHandler: no proxy of any kind is used.
        self.assertEqual(proxies, [])
        with self.assertRaises(ValueError):
            er._HttpsOnly().redirect_request(None, None, 302, 'x', {}, 'http://evil.example/')

    def test_failure_is_swallowed(self):
        self.opener.fail = True
        self.assertFalse(er.send_envelope(b'x', '1'))
        self.opener.status = 500
        self.opener.fail = False
        self.assertFalse(er.send_envelope(b'x', '1'))

    def test_event_and_envelope_shape(self):
        event, key = er.build_event('tunnel_error', 'error', '9.9.9', exc_info=captured_exc())
        self.assertEqual(event['platform'], 'python')
        self.assertEqual(event['release'], 'd-tunnel@9.9.9')
        self.assertEqual(event['environment'], 'production')
        self.assertEqual(event['tags'], {'kind': 'tunnel_error', 'os': er.os_name(), 'app_version': '9.9.9'})
        self.assertEqual(event['fingerprint'], [key])
        value = event['exception']['values'][0]
        self.assertEqual(value['type'], 'RuntimeError')
        frame = value['stacktrace']['frames'][-1]
        self.assertEqual(frame['function'], 'raise_here')
        self.assertEqual(frame['filename'], 'test_error_report.py')
        self.assertNotIn('server_name', event)
        self.assertNotIn('user', event)
        self.assertNotIn('vars', json.dumps(event))
        data = er.build_envelope(event, ('D-Tunnel-Sorun-Raporu-1.zip', b'PK-synthetic'))
        lines = data.split(b'\n')
        self.assertEqual(json.loads(lines[0])['event_id'], event['event_id'])
        head = json.loads(lines[1])
        self.assertEqual(head['type'], 'event')
        self.assertEqual(head['length'], len(lines[2]))
        self.assertEqual(json.loads(lines[2])['event_id'], event['event_id'])
        attach = json.loads(lines[3])
        self.assertEqual((attach['type'], attach['filename'], attach['content_type'], attach['attachment_type'],
                          attach['length']),
                         ('attachment', 'D-Tunnel-Sorun-Raporu-1.zip', 'application/zip', 'event.attachment', 12))
        self.assertEqual(lines[4], b'PK-synthetic')

    def test_message_event_and_fingerprint(self):
        event, key = er.build_event('tunnel_error', 'error', '1', message='Bir şey bozuldu')
        self.assertEqual(event['message']['formatted'], 'Bir şey bozuldu')
        self.assertEqual(key, er.fingerprint('tunnel_error', '', None, 'Bir şey bozuldu'))
        self.assertNotEqual(key, er.fingerprint('crash', '', None, 'Bir şey bozuldu'))

    def test_username_and_paths_never_in_envelope(self):
        (self.folder / 'tunnel.log').write_text(
            'x INFO C:\\Users\\%s\\AppData\\Local\\D-Tunnel\\a.exe started\nINFO /Users/%s/Library/x ok\n'
            % (USER, USER), encoding='utf-8')
        event, _ = er.build_event('tunnel_error', 'error', '9.9.9', exc_info=captured_exc())
        data = er.build_envelope(event).decode('utf-8')
        self.assertNotIn(USER, data)
        self.assertNotIn('AppData', data)
        self.assertNotIn('log_tail', data)  # automatic events carry no log
        self.assertNotIn('abc', data.split('token')[-1][:6])  # query/token value removed
        self.assertNotIn('C:\\\\Users', data)
        self.assertIn('x.log', data)  # base name stays
        other, _ = er.build_event('x', 'error', '1', message=r'C:\Users\%s\Desktop\x.zip and https://discord.com/a?id=5' % USER)
        text = other['message']['formatted']
        self.assertNotIn(USER, text)
        self.assertIn('https://discord.com/a', text)

    def test_attachment_over_2mb_skipped(self):
        event, _ = er.build_event('manual_report', 'info', '1', message='m')
        small = er.build_envelope(event, ('a.zip', b'x' * 10))
        big = er.build_envelope(event, ('a.zip', b'x' * (er.MAX_ATTACHMENT + 1)))
        self.assertIn(b'"attachment"', small)
        self.assertNotIn(b'"attachment"', big)
        zip_path = self.folder / 'big.zip'
        zip_path.write_bytes(b'x' * (er.MAX_ATTACHMENT + 1))
        self.assertEqual(er.send_manual(zip_path), 'ok')
        self.assertNotIn(b'"attachment"', self.body())


class Adversarial(Base):
    def check(self, text, *forbidden):
        out = er.scrub(text)
        for bad in forbidden:
            self.assertNotIn(bad.lower(), out.lower(), (text, out))
        return out

    def test_home_and_users_paths(self):
        self.check(r'open C:\Users\ornekkullanici\AppData\x.log', 'ornekkullanici', 'Users')
        self.check('open c:/users/ORNEKKULLANICI/x', 'ornekkullanici')
        self.check('open /Users/ornekkullanici/Library/x', 'ornekkullanici')
        self.check(r'C:\Users\Baska Kisi\Desktop\x.txt', 'Baska', 'Kisi')
        self.check('/Users/Baska Kisi/Desktop/x.txt', 'Baska', 'Kisi')
        self.check('/Users/baskasi failed', 'baskasi')
        self.check('/Users/ornekkullanici on a Windows box', 'ornekkullanici')

    def test_username_inside_a_word_and_spaced_home(self):
        self.check('ornekkullanici123 and xornekkullanicix', 'ornekkullanici')
        with patch.object(Path, 'home', classmethod(lambda cls: Path('C:/Users/Ornek Kisi'))):
            self.check(r'C:\Users\Ornek Kisi\AppData\a.log and c:/users/ornek kisi/b', 'Ornek', 'Kisi')

    def test_unc_tilde_env_hostname(self):
        self.check(r'\\SUNUCU01\paylasim\gizli\a.txt', 'SUNUCU01', 'paylasim')
        self.check('read ~/Documents/gizli.txt now', 'Documents')
        self.check(r'%USERPROFILE%\Desktop\x and %APPDATA%\y', 'Desktop', 'APPDATA')
        with patch('socket.gethostname', lambda: 'OrnekBilgisayar'):
            self.check('host ornekbilgisayar and ORNEKBILGISAYAR.local', 'ornekbilgisayar')

    def test_ips(self):
        self.check('connect 192.168.1.20 failed, 10.0.0.1:443', '192.168', '10.0.0.1')
        self.check('to 2001:db8::1 and fe80::1ff:fe23:4567:890a and 2001:db8:85a3:0:0:8a2e:370:7334',
                   '2001:db8', 'fe80', '8a2e')
        self.assertIn('12:30:45', er.scrub('time 12:30:45 ok'))  # a clock is not an address

    def test_tokens_and_bearer(self):
        token = 'A' * 24 + '.' + 'b' * 6 + '.' + 'C' * 27
        self.check('t ' + token + ' end', token)
        out = self.check('Authorization: Bearer abc123SECRETvalue', 'abc123SECRETvalue')
        self.assertIn('Bearer', out)

    def test_oserror_reduced_to_type_and_errno(self):
        import socket
        for exc in (ConnectionRefusedError(111, r'refused 192.168.0.5 C:\Users\ornekkullanici\x'),
                    socket.gaierror(11001, 'getaddrinfo failed for secret.example')):
            try:
                raise exc
            except OSError:
                import sys
                info = sys.exc_info()
            event, _ = er.build_event('tunnel_crash', 'error', '1', exc_info=info)
            value = event['exception']['values'][0]['value']
            self.assertEqual(value, type(exc).__name__ + ' errno=' + str(exc.errno))

    def test_build_report_zip_has_no_user_data(self):
        import zipfile
        import report
        (self.folder / 'tunnel.log').write_text(
            'x INFO C:\\Users\\ornekkullanici\\a.exe 192.168.1.2\nINFO /Users/ornekkullanici/Applications/D-Tunnel.app\n',
            encoding='utf-8')
        (self.folder / 'installation.json').write_text(json.dumps(
            {'product': 'D-Tunnel', 'version': '9', 'platform': 'darwin',
             'app': '/Users/ornekkullanici/Applications/D-Tunnel.app'}), encoding='utf-8')
        (self.folder / 'status.json').write_text(json.dumps(
            {'version': '9', 'state': 'running', 'proxy_port': 5, 'extra': r'C:\Users\ornekkullanici\z'}),
            encoding='utf-8')
        target = self.folder / 'out'
        path = report.build_report(self.folder, target, {'discord_layout': r'C:\Users\ornekkullanici\AppData\Discord',
                                                         'ok': True})
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            self.assertIn('installation.json', names)
            for name in names:
                data = archive.read(name).decode('utf-8')
                self.assertNotIn('ornekkullanici', data.lower(), name)
                self.assertNotIn('Users', data, name)
                self.assertNotIn('192.168', data, name)
            self.assertEqual(json.loads(archive.read('installation.json')),
                             {'product': 'D-Tunnel', 'version': '9', 'platform': 'darwin'})
            self.assertNotIn('extra', json.loads(archive.read('status.json')))


class Throttle(Base):
    def test_same_fingerprint_once_per_24h(self):
        self.settings[er.CONSENT_KEY] = True
        self.assertTrue(er.report_auto('tunnel_error', message='Aynı hata'))
        self.assertEqual(self.sent(), 1)
        er._state['tried'].clear()  # a new run of the app
        self.clock[0] += 23 * 3600
        er.report_auto('tunnel_error', message='Aynı hata')
        self.assertEqual(self.sent(), 1)
        self.clock[0] += 2 * 3600
        er.report_auto('tunnel_error', message='Aynı hata')
        self.assertEqual(self.sent(), 2)

    def test_five_automatic_sends_per_process(self):
        self.settings[er.CONSENT_KEY] = True
        for number in range(8):
            er.report_auto('tunnel_error', message='Hata numarası %d' % number)
        self.assertEqual(self.sent(), 5)

    def test_failed_send_is_not_retried_in_same_process(self):
        self.settings[er.CONSENT_KEY] = True
        self.opener.fail = True
        er.report_auto('tunnel_error', message='Çevrimdışı')
        er.report_auto('tunnel_error', message='Çevrimdışı')
        self.assertEqual(self.sent(), 1)

    def test_manual_two_minute_limit_and_bypass_of_daily_rule(self):
        self.settings[er.CONSENT_KEY] = True
        er.report_auto('tunnel_error', message='Aynı hata')  # sets the 24 h entry
        self.assertEqual(er.send_manual(), 'ok')
        self.clock[0] += 60
        self.assertEqual(er.send_manual(), 'limit')
        self.clock[0] += 61
        self.assertEqual(er.send_manual(), 'ok')
        self.assertEqual(self.sent(), 3)

    def test_manual_failure_does_not_lock_user_out(self):
        self.opener.fail = True
        self.assertEqual(er.send_manual(), 'fail')
        self.opener.fail = False
        self.assertEqual(er.send_manual(), 'ok')

    def test_corrupt_state_file_tolerated_and_old_entries_pruned(self):
        (self.folder / er.STATE_NAME).write_text('{kaput', encoding='utf-8')
        self.settings[er.CONSENT_KEY] = True
        er.report_auto('tunnel_error', message='Bozuk dosya')
        self.assertEqual(self.sent(), 1)
        saved = json.loads((self.folder / er.STATE_NAME).read_text(encoding='utf-8'))
        self.assertEqual(len(saved), 1)
        (self.folder / er.STATE_NAME).write_text(json.dumps({'old': self.clock[0] - 8 * 86400, 'bad': 'x', 'new': self.clock[0]}))
        er._record(self.folder, 'another')
        saved = json.loads((self.folder / er.STATE_NAME).read_text(encoding='utf-8'))
        self.assertEqual(sorted(saved), ['another', 'new'])
        (self.folder / er.STATE_NAME).write_text('[1, 2]')
        self.assertEqual(er._load(self.folder), {})


class Consent(Base):
    def test_none_asks_once_and_yes_sends(self):
        self.answer = True
        er.report_auto('tunnel_error', message='İlk hata')
        self.assertEqual(len(self.questions), 1)
        self.assertIn('kendiliğinden gönderilsin mi', self.questions[0])
        self.assertIs(self.settings[er.CONSENT_KEY], True)
        self.assertEqual(self.sent(), 1)
        er.report_auto('tunnel_error', message='İkinci hata')
        self.assertEqual(len(self.questions), 1)
        self.assertEqual(self.sent(), 2)

    def test_no_means_false_and_nothing_sent(self):
        self.answer = False
        er.report_auto('tunnel_error', message='İlk hata')
        self.assertIs(self.settings[er.CONSENT_KEY], False)
        self.assertEqual(self.sent(), 0)
        er.report_auto('tunnel_error', message='İkinci hata')
        self.assertEqual(len(self.questions), 1)
        self.assertEqual(self.sent(), 0)

    def test_no_second_question_while_first_is_open(self):
        er._state['asking'] = True
        self.assertFalse(er.report_auto('tunnel_error', message='Başka hata'))
        self.assertEqual(self.questions, [])

    def test_unattended_never_asks_or_sends(self):
        with patch.object(er, '_unattended', lambda: True):
            self.assertFalse(er.report_auto('tunnel_error', message='x'))
        self.assertEqual((self.questions, self.sent()), ([], 0))

    def test_keyboardinterrupt_and_systemexit_ignored(self):
        self.settings[er.CONSENT_KEY] = True
        for exc in (KeyboardInterrupt, SystemExit):
            self.assertFalse(er.report_auto('crash', exc_info=(exc, exc(), None)))
        self.assertEqual(self.sent(), 0)


class ConsentAndGuards(Base):
    def test_send_manual_under_assume_yes_does_not_send(self):
        with patch.object(er, '_unattended', UNATTENDED), \
                patch.dict(os.environ, {'DT_HEADLESS': '0', 'DT_ASSUME_YES': '1'}):
            self.assertEqual(er.send_manual(), 'off')
        self.assertEqual(self.sent(), 0)

    def test_real_unattended_checks_assume_yes(self):
        with patch.dict(os.environ, {'DT_HEADLESS': '0', 'DT_ASSUME_YES': '1'}):
            self.assertTrue(UNATTENDED())
        with patch.dict(os.environ, {'DT_HEADLESS': '0', 'DT_ASSUME_YES': '0'}):
            self.assertFalse(UNATTENDED())

    def test_single_consent_question_under_real_concurrency(self):
        import threading
        release, started = threading.Event(), threading.Event()
        asked = []

        def blocking_ask(text):
            asked.append(text)
            started.set()
            release.wait(5)
            return True
        er._ctx['ask'] = blocking_ask
        with patch.object(er, '_spawn', REAL_SPAWN):
            first = er.report_auto('tunnel_error', message='Bir')
            self.assertTrue(started.wait(5))
            results = []
            workers = [threading.Thread(target=lambda n=n: results.append(
                er.report_auto('tunnel_error', message='Eşzamanlı %d' % n))) for n in range(4)]
            for w in workers:
                w.start()
            for w in workers:
                w.join(5)
            self.assertTrue(first)
            self.assertEqual(results, [False] * 4)
            release.set()
            for _ in range(100):
                if self.settings.get(er.CONSENT_KEY) is True and self.sent():
                    break
                time.sleep(0.05)
        self.assertEqual(len(asked), 1)
        self.assertIs(self.settings[er.CONSENT_KEY], True)

    def test_consent_reread_inside_lock(self):
        reads = []

        def get(key):
            reads.append(er._lock.locked())
            return False
        er._ctx['get'] = get
        er.report_auto('tunnel_error', message='x')
        self.assertEqual(reads, [True])


class Disabled(Base):
    def test_empty_dsn_is_fully_off(self):
        with patch.object(report_config, 'REPORT_DSN', ''):
            self.assertFalse(er.enabled())
            self.settings[er.CONSENT_KEY] = True
            self.assertFalse(er.report_auto('tunnel_error', message='x'))
            self.assertEqual(er.send_manual(), 'off')
            self.assertEqual((self.questions, self.sent()), ([], 0))

    def test_shipped_dsn_is_empty_or_public_eu(self):
        # Only a public client DSN in the EU region may ship (never a secret key or a US host).
        import re
        source = Path(report_config.__file__).read_text(encoding='utf-8')
        value = re.search(r"^REPORT_DSN = '([^']*)'", source, re.M).group(1)
        self.assertTrue(value == '' or re.fullmatch(r'https://[0-9a-f]{32}@o\d+\.ingest\.de\.sentry\.io/\d+', value))

    def test_menu_checkbox_hidden_without_dsn(self):
        import tray
        if tray.pystray is None:
            self.skipTest('pystray not available')
        flag = {'on': False}
        calls = {'report_on': lambda: flag['on'], 'auto_report_on': lambda: True}
        actions = {k: (lambda: None) for k in ('report', 'autostart', 'start', 'stop', 'browser', 'close_all',
                                               'copied', 'choose_browser', 'general', 'general_off', 'show_discord',
                                               'hide_discord', 'dock', 'quit', 'uninstall', 'update_check',
                                               'update_install', 'notes', 'auto_update', 'auto_report')}
        actions.update(dock_on=lambda: False, general_on=lambda: False, chosen_browser=lambda: None,
                       auto_update_on=lambda: True, update_available=lambda: None, browsers=[], mac=False, **calls)
        ui = tray.Tray('9.9.9', actions, lambda: False, lambda: False)
        if ui.icon is None:
            self.skipTest('no tray icon in this environment')

        def entries():
            return {(i.text if isinstance(i.text, str) else i.text(i)): i for i in ui.icon.menu.items}
        names = entries()
        self.assertIn('Sorun raporu oluştur', names)
        self.assertFalse(names['Hata olunca rapor gönder'].visible)
        flag['on'] = True
        names = entries()
        self.assertIn('Sorun raporu gönder', names)
        self.assertTrue(names['Hata olunca rapor gönder'].visible)
        self.assertTrue(names['Hata olunca rapor gönder'].checked)


    def test_dock_item_says_when_permission_is_missing(self):
        import tray
        if tray.pystray is None:
            self.skipTest('pystray not available')
        need = {'v': False}
        actions = {k: (lambda: None) for k in ('report', 'autostart', 'start', 'stop', 'browser', 'close_all',
                                               'copied', 'choose_browser', 'general', 'general_off', 'show_discord',
                                               'hide_discord', 'dock', 'quit', 'uninstall', 'update_check',
                                               'update_install', 'notes', 'auto_update', 'auto_report')}
        actions.update(dock_on=lambda: True, general_on=lambda: False, chosen_browser=lambda: None,
                       auto_update_on=lambda: True, update_available=lambda: None, browsers=[], mac=True,
                       report_on=lambda: True, auto_report_on=lambda: False, dock_needs_permission=lambda: need['v'])
        ui = tray.Tray('9.9.9', actions, lambda: False, lambda: False)
        if ui.icon is None:
            self.skipTest('no tray icon in this environment')
        texts = lambda: [i.text if isinstance(i.text, str) else i.text(i) for i in ui.icon.menu.items]
        self.assertIn("Discord'u Dock'tan gizle (deneysel)", texts())
        need['v'] = True
        self.assertIn("Discord'u Dock'tan gizle (izin gerekli)", texts())

class Wiring(Base):
    def test_expected_user_choice_not_reported_but_real_error_is(self):
        self.settings[er.CONSENT_KEY] = True
        app.report_tunnel_error(RuntimeError('x'), 'Discord açık bırakıldı; tünel başlatılmadı.')
        self.assertEqual(self.sent(), 0)
        app.report_tunnel_error(RuntimeError('x'), 'Discord açılamadı; yalnız kendi tüneli kapanıyor.')
        self.assertEqual(self.sent(), 1)
        self.assertIn('tunnel_error', self.body().decode('utf-8'))

    def test_other_exception_reported_with_stack(self):
        self.settings[er.CONSENT_KEY] = True
        try:
            raise_here()
        except RuntimeError:
            pass
        try:
            {}['x']
        except KeyError as error:
            app.report_tunnel_error(error, 'KeyError')
        self.assertIn('tunnel_crash', self.body().decode('utf-8'))

    def test_hooks_chain_to_previous_and_report(self):
        import sys
        import threading
        previous = (sys.excepthook, threading.excepthook)
        called = []
        sys.excepthook = lambda *a: called.append('sys')
        threading.excepthook = lambda a: called.append('thread')
        er._state['hooks'] = False
        try:
            er.install_hooks()
            self.settings[er.CONSENT_KEY] = True
            exc = captured_exc()
            sys.excepthook(*exc)
            self.assertEqual(called, ['sys'])
            self.assertEqual(self.sent(), 1)
            args = type('A', (), {'exc_type': exc[0], 'exc_value': exc[1], 'exc_traceback': exc[2]})
            threading.excepthook(args)
            self.assertEqual(called, ['sys', 'thread'])
            sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
            self.assertEqual(self.sent(), 2)  # the thread crash was a different kind; the interrupt is skipped
        finally:
            sys.excepthook, threading.excepthook = previous
            er._state['hooks'] = False

    def test_manual_report_flow(self):
        zip_path = self.folder / 'rapor.zip'
        zip_path.write_bytes(b'PK-synthetic')
        self.assertEqual(er.send_manual(zip_path), 'ok')
        self.assertIn(b'rapor.zip', self.body())
        self.assertIn(b'manual_report', self.body())


if __name__ == '__main__':
    unittest.main()


class SpawnedAppIsNotUnattended(unittest.TestCase):
    def test_spawn_detached_drops_assume_yes(self):
        import portable_app
        from unittest import mock
        with mock.patch.dict(os.environ, {'DT_ASSUME_YES': '1'}), \
                mock.patch.object(portable_app.subprocess, 'Popen') as popen:
            portable_app.spawn_detached(['x', '--launch'], 0)
        self.assertNotIn('DT_ASSUME_YES', popen.call_args.kwargs['env'])

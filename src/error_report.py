"""Private error reports to the developer through Sentry's envelope endpoint, without the Sentry SDK.

Stdlib only. Nothing is sent while report_config.REPORT_DSN is empty. An event carries only: app version,
OS name, error type + short scrubbed message (OSError: type + errno only) and the last frames (file base
name + function + line). Automatic events carry no log; the manual zip carries the scrubbed event log. Never: user/host name, full paths, local variables, environment variables, messages.
Sending runs on daemon threads, never blocks the UI or the tunnel, goes directly (no proxy, no tunnel),
HTTPS only, and every failure is swallowed (logged without the DSN key or payload).
"""
import datetime
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid

import report_config
from report import log, scrub
from tls_trust import trusted_context

CONSENT_KEY = 'hata_raporu_otomatik'  # missing/None = not asked yet, True, False
STATE_NAME = 'hata-raporu.json'
AUTO_INTERVAL = 24 * 3600      # same fingerprint at most once a day (automatic)
MANUAL_INTERVAL = 120          # manual reports: at most one per 2 minutes
KEEP = 7 * 24 * 3600           # throttle entries older than this are pruned
MAX_AUTO_PER_PROCESS = 5
MAX_ATTACHMENT = 2 * 1024 * 1024
TIMEOUT = 15
MANUAL_KEY = '_manuel'

ASK_AUTO = ("D-Tunnel'da bir hata oldu. Hata olduğunda, sorunu çözebilmemiz için kısa bir hata raporu "
            "kendiliğinden gönderilsin mi? Raporda şifre, hesap bilgisi, Discord mesajı ya da kullanıcı adı yoktur; "
            "yalnız sürüm, işletim sistemi, hatanın yeri ve hatanın kısa açıklaması vardır; rapor hizmeti yaklaşık konumu (şehir) görebilir. Bu ayarı menüden istediğiniz zaman "
            "değiştirebilirsiniz.")
ASK_MANUAL = ("Sorun raporu geliştiriciye gönderilsin mi? İçinde şifre, hesap bilgisi ya da Discord mesajı yoktur; "
              "yalnız sürüm, işletim sistemi ve tünel olay kayıtları vardır; rapor hizmeti yaklaşık konumu (şehir) görebilir. Bir kopyası masaüstüne de "
              "kaydedildi.")
SENT_TEXT = 'Rapor gönderildi, teşekkürler.'
LIMIT_TEXT = 'Az önce bir rapor gönderildi; birkaç dakika sonra yeniden deneyin.'


def failed_text(zip_name):
    return ('Rapor gönderilemedi (internet?). Masaüstündeki ' + zip_name +
            " dosyasını D-Tunnel'i size veren kişiye elle gönderin.")


_lock = threading.Lock()
_file_lock = threading.RLock()  # the throttle file: load/save/record never interleave
_state = {'attempts': 0, 'tried': set(), 'asking': False, 'hooks': False}
_ctx = {}


def init(version, folder, get_setting, set_setting, ask=None):
    """folder, get_setting(key) and set_setting(key, value) are callables; ask(text) -> bool."""
    _ctx.update(version=version, folder=folder, get=get_setting, set=set_setting, ask=ask)


def reset():
    """Tests only."""
    with _lock:
        _state.update(attempts=0, tried=set(), asking=False)
    _ctx.clear()


def dsn():
    return getattr(report_config, 'REPORT_DSN', '') or ''


def enabled():
    return bool(dsn())


def _unattended():
    return os.environ.get('DT_HEADLESS') == '1' or os.environ.get('DT_ASSUME_YES') == '1'


def _now():
    return time.time()


def _spawn(function):
    thread = threading.Thread(target=function, daemon=True)
    thread.start()
    return thread


# ---- DSN and transport -------------------------------------------------------------------------------

def parse_dsn(value):
    """-> (envelope_url, public_key). HTTPS only."""
    parts = urllib.parse.urlsplit((value or '').strip())
    if parts.scheme != 'https' or not parts.hostname or not parts.username:
        raise ValueError('DSN geçersiz (yalnız https)')
    segments = [s for s in parts.path.split('/') if s]
    if not segments or not segments[-1].isdigit():
        raise ValueError('DSN proje kimliği yok')
    host = parts.hostname + (':' + str(parts.port) if parts.port else '')
    prefix = ''.join('/' + s for s in segments[:-1])
    return 'https://' + host + prefix + '/api/' + segments[-1] + '/envelope/', parts.username


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith('https://'):
            raise ValueError('Güvensiz yönlendirme reddedildi.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener():
    """Direct connection: an empty ProxyHandler keeps it out of any proxy (and out of the Discord tunnel)."""
    return urllib.request.build_opener(_HttpsOnly(), urllib.request.HTTPSHandler(context=trusted_context()),
                                       urllib.request.ProxyHandler({}))


def send_envelope(body, version):
    """True when Sentry accepted it. Never raises, never logs the key or payload."""
    try:
        url, key = parse_dsn(dsn())
        request = urllib.request.Request(url, data=body, method='POST', headers={
            'Content-Type': 'application/x-sentry-envelope',
            'X-Sentry-Auth': 'Sentry sentry_version=7, sentry_key=' + key + ', sentry_client=d-tunnel/' + version,
            'User-Agent': 'd-tunnel/' + version})
        with _opener().open(request, timeout=TIMEOUT) as response:
            return 200 <= response.status < 300
    except Exception as error:
        log.info('error report not sent (%s)', type(error).__name__)
        return False


# ---- event content -----------------------------------------------------------------------------------

def _base(name):
    return (re.split(r'[\\/]', str(name))[-1] or '?')[:80]


def os_name():
    return {'win32': 'windows', 'darwin': 'macos'}.get(sys.platform, sys.platform)


def _frames(tb):
    frames = []
    while tb is not None and len(frames) < 50:
        code = tb.tb_frame.f_code
        frames.append({'filename': _base(code.co_filename), 'function': scrub(code.co_name, 80),
                       'lineno': tb.tb_lineno})
        tb = tb.tb_next
    return frames  # oldest first, innermost last (Sentry order); no source lines, no locals


def fingerprint(kind, type_name='', frame=None, message=''):
    where = (frame['filename'] + ':' + frame['function']) if frame else scrub(message, 80)[:80]
    return hashlib.sha256('|'.join((kind, type_name or '', where)).encode('utf-8')).hexdigest()


def _exception_value(evalue):
    """OSError/socket errors can carry host names, IPs and paths: keep only the type and errno."""
    if isinstance(evalue, OSError):
        return type(evalue).__name__ + ' errno=' + str(evalue.errno)
    return scrub(evalue)


def build_event(kind, level, version, message=None, exc_info=None):
    """-> (event dict, fingerprint hex)."""
    now = _now()
    event = {'event_id': uuid.uuid4().hex,
             'timestamp': datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
             'platform': 'python', 'level': level, 'release': 'd-tunnel@' + version,
             'environment': 'production', 'sdk': {'name': 'd-tunnel.stdlib', 'version': version},
             'tags': {'kind': kind, 'os': os_name(), 'app_version': version}}
    type_name, frame, text = '', None, scrub(message or '')
    if exc_info and exc_info[0] is not None:
        etype, evalue, tb = exc_info
        frames = _frames(tb or getattr(evalue, '__traceback__', None))
        type_name = getattr(etype, '__name__', 'Exception')
        frame = frames[-1] if frames else None
        event['exception'] = {'values': [{'type': type_name, 'value': _exception_value(evalue),
                                          'stacktrace': {'frames': frames}}]}
    else:
        event['message'] = {'formatted': text}
    print_fp = fingerprint(kind, type_name, frame, text)
    event['fingerprint'] = [print_fp]
    return event, print_fp


def build_envelope(event, attachment=None):
    """attachment = (filename, bytes) or None; skipped above MAX_ATTACHMENT."""
    def line(obj):
        return json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'
    payload = json.dumps(event, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    body = line({'event_id': event['event_id'], 'sent_at': event['timestamp']})
    body += line({'type': 'event', 'length': len(payload)}) + payload + b'\n'
    if attachment and len(attachment[1]) <= MAX_ATTACHMENT:
        name, data = attachment
        body += line({'type': 'attachment', 'length': len(data), 'filename': _base(name),
                      'content_type': 'application/zip', 'attachment_type': 'event.attachment'})
        body += data + b'\n'
    return body


# ---- throttle ----------------------------------------------------------------------------------------

def _load(folder):
    try:
        with _file_lock:
            data = json.loads((folder / STATE_NAME).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items()
            if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool)}


def _save(folder, data):
    try:
        with _file_lock:
            folder.mkdir(parents=True, exist_ok=True)
            temp = folder / (STATE_NAME + '.' + uuid.uuid4().hex[:8] + '.tmp')
            temp.write_text(json.dumps(data), encoding='utf-8')
            os.replace(temp, folder / STATE_NAME)
    except OSError as error:
        log.info('error report state not saved (%s)', type(error).__name__)


def _recent(folder, key, interval):
    data = _load(folder)
    return _now() - data.get(key, 0) < interval


def _record(folder, key):
    now = _now()
    with _file_lock:
        data = {k: v for k, v in _load(folder).items() if now - v < KEEP}
        data[key] = now
        _save(folder, data)


# ---- automatic reports -------------------------------------------------------------------------------

def _dispatch_auto(event, key):
    """Runs on a background thread. Throttle, send, remember."""
    try:
        folder, version = _ctx['folder'](), _ctx['version']
        with _lock:
            if key in _state['tried'] or _state['attempts'] >= MAX_AUTO_PER_PROCESS:
                return False
            if _recent(folder, key, AUTO_INTERVAL):
                return False
            _state['tried'].add(key)
            _state['attempts'] += 1
        if send_envelope(build_envelope(event), version):
            _record(folder, key)
            return True
    except Exception as error:
        log.info('error report failed (%s)', type(error).__name__)
    return False


def report_auto(kind, level='error', message=None, exc_info=None, wait=0):
    """Fire-and-forget. Returns True when a send or a consent question was started."""
    try:
        if not enabled() or _unattended() or not _ctx:
            return False
        if exc_info and issubclass(exc_info[0] or Exception, (KeyboardInterrupt, SystemExit)):
            return False
        event, key = build_event(kind, level, _ctx['version'], message, exc_info)
        ask = _ctx.get('ask')
        with _lock:
            # Consent is read inside the lock: two threads can never both see "not asked yet" and both ask.
            consent = _ctx['get'](CONSENT_KEY)
            if consent is False:
                return False
            asking = consent is None
            if asking and (ask is None or _state['asking'] or key in _state['tried']):
                return False
            if asking:
                _state['asking'] = True
        if not asking:
            thread = _spawn(lambda: _dispatch_auto(event, key))
        else:
            def question():
                try:
                    # A closed dialog counts as "No" (False): privacy-safe, and the menu switch turns it on later.
                    yes = bool(ask(ASK_AUTO))
                    _ctx['set'](CONSENT_KEY, yes)
                    if yes:
                        _dispatch_auto(event, key)
                except Exception as error:
                    log.info('error report question failed (%s)', type(error).__name__)
                finally:
                    with _lock:
                        _state['asking'] = False
            thread = _spawn(question)
        if wait:
            thread.join(wait)
        return True
    except Exception as error:
        log.info('error report skipped (%s)', type(error).__name__)
        return False


def install_hooks():
    """Chain to the previous sys/threading excepthook; KeyboardInterrupt and SystemExit are never reported."""
    if _state['hooks']:
        return
    _state['hooks'] = True
    previous_sys, previous_thread = sys.excepthook, threading.excepthook

    def sys_hook(exc_type, exc_value, tb):
        report_auto('crash', 'fatal', exc_info=(exc_type, exc_value, tb), wait=5)
        previous_sys(exc_type, exc_value, tb)

    def thread_hook(args):
        report_auto('thread_crash', 'error', exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        previous_thread(args)
    sys.excepthook = sys_hook
    threading.excepthook = thread_hook


# ---- manual report -----------------------------------------------------------------------------------

def send_manual(zip_path=None):
    """-> 'ok', 'limit' (one per 2 minutes), 'fail' or 'off'. Blocking; call from the menu action thread."""
    try:
        if not enabled() or not _ctx or _unattended():
            return 'off'
        folder, version = _ctx['folder'](), _ctx['version']
        if _recent(folder, MANUAL_KEY, MANUAL_INTERVAL):
            return 'limit'
        event, _ = build_event('manual_report', 'info', version, 'Kullanıcı sorun raporu gönderdi.')
        attachment = None
        if zip_path is not None:
            try:
                data = zip_path.read_bytes() if zip_path.stat().st_size <= MAX_ATTACHMENT else None
            except OSError:
                data = None
            attachment = (zip_path.name, data) if data is not None else None
        if send_envelope(build_envelope(event, attachment), version):
            _record(folder, MANUAL_KEY)
            return 'ok'
    except Exception as error:
        log.info('manual error report failed (%s)', type(error).__name__)
    return 'fail'

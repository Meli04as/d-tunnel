"""Activity log and one-click problem report. No passwords, tokens, cookies or messages.

The log holds only events and counters (no host names, no user content).
"""
import datetime
import json
import logging
import logging.handlers
import platform
import re
import sys
import zipfile
from pathlib import Path

LOG_NAME = 'tunnel.log'
log = logging.getLogger('discord_tunnel')


def setup_logging(folder):
    if log.handlers:
        return log
    folder.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(folder / LOG_NAME, maxBytes=200_000,
                                                   backupCount=1, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    return log


_SEG = r'[^\\/\r\n"\'<>|:*?]'
_USERS = re.compile(r'(?i)(?:[A-Za-z]:)?[\\/]+(?:users|home)[\\/]+(?:%s+(?=[\\/])|[^\s\\/"\'<>|:]+)' % _SEG)
_UNC = re.compile(r'\\\\[^\s\\/"\'<>|]+(?:\\[^\s"\'<>|]*)?')
_TILDE = re.compile(r'(?<![\w~])~[\\/][^\s"\']*')
_ENVPATH = re.compile(r'(?i)%(?:userprofile|appdata|localappdata|homepath|homedrive|username|computername)%[^\s"\']*')
_TOKEN = re.compile(r'[\w-]{24,}\.[\w-]{6}\.[\w-]{27,}')
_BEARER = re.compile(r'(?i)\b(bearer|basic)\s+[^\s"\',}]+')
_IPV4 = re.compile(r'(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w])')
_H = r'[0-9A-Fa-f]{1,4}'
_IPV6 = re.compile(r'(?<![\w:.])(?:(?:%s:){7}%s|(?:%s:){1,7}:(?:%s(?::%s){0,6})?|:(?::%s){1,7})(?![\w:])'
                   % ((_H,) * 6))
_ABSPATH = re.compile(r'(?:(?<![\w])[A-Za-z]:[\\/]|\\\\|(?<![\w.])/(?:Users|home|Library|private|var|tmp|opt|'
                      r'Applications|Volumes)/)[^\s"\'<>|]*')


_AFTER_HOME = re.compile(r'<ev>([\\/][^\s"\'<>|]*)?')


def _own_names():
    import socket
    names = []
    try:
        host = socket.gethostname()
    except OSError:
        host = ''
    for name in (host, host.split('.')[0] + '.local' if host else ''):
        if len(name) >= 3:
            names.append(name)
    return names


def redact(text):
    """Remove the user name/home path (any case, either slash, spaces allowed), other users' folders, UNC
    paths, ~ and %USERPROFILE% paths, host name, IP addresses, tokens, web query strings, ids and e-mails."""
    text = str(text)
    home = str(Path.home())
    parts = [p for p in re.split(r'[\\/]+', home) if p]
    if len(parts) >= 2:
        pattern = r'(?:[\\/]+)?'.join(re.escape(p) for p in parts)
        text = re.sub('(?i)' + pattern, '<ev>', text)
    text = _USERS.sub('<ev>', text)
    text = _UNC.sub('<ag-yolu>', text)
    text = _TILDE.sub('<ev>', text)
    text = _ENVPATH.sub('<ev>', text)
    text = _TOKEN.sub('<gizli>', text)
    text = _BEARER.sub(r'\1 <gizli>', text)
    name = Path.home().name
    if len(name) >= 2:
        text = re.sub(re.escape(name), '<kullanici>', text, flags=re.IGNORECASE)
    for host in _own_names():
        text = re.sub(re.escape(host), '<bilgisayar>', text, flags=re.IGNORECASE)
    text = _IPV4.sub('<ip>', text)
    text = _IPV6.sub('<ip>', text)
    text = re.sub(r'\?[^\s"\')]*', '?<gizli>', text)  # URLs keep host and path only
    text = re.sub(r'(?i)(install_id|token|id|key|secret)(["\']?\s*[:=]\s*["\']?)[^\s"\',}&]+', r'\1\2<gizli>', text)
    text = re.sub(r'[\w.+-]+@[\w-]+\.[\w.-]+', '<eposta>', text)
    return text


def _path_base(match):
    parts = [p for p in re.split(r'[\\/]+', match.group(0)) if p]
    return parts[-1] if parts else '<yol>'


def scrub(text, limit=1000):
    """redact(), then any remaining full path shrinks to its last name."""
    text = _AFTER_HOME.sub(lambda m: _path_base(m) if m.group(1) else '<ev>', redact(text))
    return _ABSPATH.sub(_path_base, text)[:limit]


def _scrub_value(value):
    if isinstance(value, str):
        return scrub(value, 400)
    if isinstance(value, dict):
        return {str(k): _scrub_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub_value(v) for v in value]
    return value


def _tail(path, lines=400):
    try:
        # Older versions logged raw paths; every line is scrubbed before it leaves the computer.
        return '\n'.join(scrub(line, 600) for line in
                         path.read_text(encoding='utf-8', errors='replace').splitlines()[-lines:])
    except OSError:
        return '(yok)'


# Only these fields go into the zip; the Mac marker also stores the app path (it contains the user name).
SAFE_FIELDS = {'status.json': ('version', 'state', 'proxy_port', 'elapsed', 'connections', 'external', 'rejected'),
               'installation.json': ('product', 'version', 'platform')}


def _safe_json(path, fields):
    try:
        data = json.loads(path.read_text(encoding='utf-8', errors='replace'))
    except (OSError, ValueError):
        return '{}'
    if not isinstance(data, dict):
        return '{}'
    return json.dumps({k: _scrub_value(data[k]) for k in fields if k in data}, indent=2, ensure_ascii=False)


def build_report(folder, target_dir, facts):
    """Write a small zip to target_dir and return its path."""
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / ('D-Tunnel-Sorun-Raporu-' + stamp + '.zip')
    summary = _scrub_value(dict(facts))
    summary.update({'os': platform.platform(), 'machine': platform.machine(),
                    'python': sys.version.split()[0], 'frozen': bool(getattr(sys, 'frozen', False)),
                    'created': stamp})
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('ozet.json', json.dumps(summary, indent=2, ensure_ascii=False, default=str))
        for name in ('status.json', 'installation.json'):
            item = folder / name
            if item.is_file():
                archive.writestr(name, _safe_json(item, SAFE_FIELDS[name]))
        archive.writestr(LOG_NAME, _tail(folder / LOG_NAME))
        archive.writestr('OKU.txt', 'Bu dosyayı D-Tunnel\'i size veren kişiye gönderin.\n'
                                    'İçinde şifre, hesap bilgisi veya mesaj yoktur; yalnız sürüm, '
                                    'işletim sistemi ve tünel olay kayıtları vardır.\n')
    return path

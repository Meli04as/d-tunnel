"""Activity log and one-click problem report. No passwords, tokens, cookies or messages.

The log holds only events and counters (no host names, no user content).
"""
import datetime
import json
import logging
import logging.handlers
import platform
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


def redact(text):
    """Remove the user name/home path (any case, either slash), web query strings and ids from a log line."""
    import re
    name = Path.home().name
    if len(name) >= 2:
        text = re.sub(re.escape(name), '<kullanici>', text, flags=re.IGNORECASE)
    text = re.sub(r'\?[^\s"\')]*', '?<gizli>', text)  # URLs keep host and path only
    text = re.sub(r'(?i)(install_id|token|id|key|secret)(["\']?\s*[:=]\s*["\']?)[^\s"\',}&]+', r'\1\2<gizli>', text)
    text = re.sub(r'[\w.+-]+@[\w-]+\.[\w.-]+', '<eposta>', text)
    return text


def _tail(path, lines=400):
    try:
        # Older versions logged raw paths; every line goes through redact() before leaving the computer.
        return '\n'.join(redact(line) for line in
                         path.read_text(encoding='utf-8', errors='replace').splitlines()[-lines:])
    except OSError:
        return '(yok)'


def build_report(folder, target_dir, facts):
    """Write a small zip to target_dir and return its path."""
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / ('DiscordTunel-Sorun-Raporu-' + stamp + '.zip')
    summary = dict(facts)
    summary.update({'os': platform.platform(), 'machine': platform.machine(),
                    'python': sys.version.split()[0], 'frozen': bool(getattr(sys, 'frozen', False)),
                    'created': stamp})
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('ozet.json', json.dumps(summary, indent=2, ensure_ascii=False, default=str))
        for name in ('status.json', 'installation.json'):
            item = folder / name
            if item.is_file():
                archive.writestr(name, item.read_text(encoding='utf-8', errors='replace'))
        archive.writestr(LOG_NAME, _tail(folder / LOG_NAME))
        archive.writestr('OKU.txt', 'Bu dosyayı D-Tunnel\'i size veren kişiye gönderin.\n'
                                    'İçinde şifre, hesap bilgisi veya mesaj yoktur; yalnız sürüm, '
                                    'işletim sistemi ve tünel olay kayıtları vardır.\n')
    return path

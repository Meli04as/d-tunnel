"""In-app updates from GitHub releases, protected by a release signature.

1. Look at the latest GitHub release of the project for guncelleme.json and its seal (.sig).
2. Accept the description only if the seal matches the public key built into the app (update_key.py):
   a stolen GitHub account alone cannot push a fake update. Older versions are never offered.
3. On the user's yes: download the installer for this platform, check its size and SHA-256 against the
   sealed description, then start it with --update. The installer closes the running app, replaces it
   and opens Discord through the tunnel again.
"""
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

import ed25519
from tls_trust import trusted_context

PRODUCT = 'D-Tunnel'
REPO = 'Meli04as/d-tunnel'
RELEASES = 'https://github.com/' + REPO + '/releases'
MANIFEST, SEAL = 'guncelleme.json', 'guncelleme.json.sig'
MAX_MANIFEST = 256 * 1024
MAX_INSTALLER = 300 * 1024 * 1024
SAFE_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,80}', re.ASCII)
VERSION_TEXT = re.compile(r'[0-9]{1,4}(\.[0-9]{1,4}){1,3}', re.ASCII)
HEX64 = re.compile(r'[0-9a-f]{64}', re.ASCII)


class UpdateError(RuntimeError):
    pass


def parse_version(text):
    if not isinstance(text, str) or not VERSION_TEXT.fullmatch(text):
        raise UpdateError('Geçersiz sürüm numarası.')
    parts = [int(part) for part in text.split('.')]
    return tuple(parts + [0] * (4 - len(parts)))  # 0.5 == 0.5.0


def is_newer(candidate, current):
    return parse_version(candidate) > parse_version(current)


def platform_key():
    return 'windows' if sys.platform == 'win32' else 'mac'


def public_key():
    import update_key
    value = update_key.PUBLIC_KEY_HEX
    if not value:
        return None
    key = bytes.fromhex(value)
    if len(key) != 32:
        raise UpdateError('Gömülü mühür anahtarı bozuk.')
    return key


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith('https://'):
            raise UpdateError('Güvensiz yönlendirme reddedildi.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url, timeout):
    if not url.startswith('https://'):
        raise UpdateError('Yalnız güvenli bağlantı kullanılır.')
    opener = urllib.request.build_opener(_HttpsOnly(), urllib.request.HTTPSHandler(context=trusted_context()),
                                         urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, headers={'User-Agent': PRODUCT + '-updater'})
    return opener.open(request, timeout=timeout)


def _read_small(url, limit, timeout=20):
    with _open(url, timeout) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise UpdateError('Güncelleme bilgisi beklenenden büyük.')
    return data


def _clean_lines(items):
    if not isinstance(items, list):
        return []
    return [str(item)[:400] for item in items[:30] if isinstance(item, str) and item.strip()]


def clean_notes(entries):
    """Release notes from the bundle or the sealed description: strings only, bounded, bad entries dropped."""
    result = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        try:
            parse_version(entry.get('surum'))
        except UpdateError:
            continue
        result.append({'surum': entry['surum'], 'tarih': str(entry.get('tarih') or '')[:20],
                       'yeni': _clean_lines(entry.get('yeni')), 'duzeltilen': _clean_lines(entry.get('duzeltilen'))})
    return result


def parse_manifest(body):
    try:
        data = json.loads(body.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        raise UpdateError('Güncelleme bilgisi okunamadı.') from None
    if not isinstance(data, dict) or data.get('urun') != PRODUCT:
        raise UpdateError('Güncelleme bilgisi bu programa ait değil.')
    parse_version(data.get('surum'))
    files = data.get('dosyalar')
    if not isinstance(files, dict) or not files:
        raise UpdateError('Güncelleme dosyası listesi yok.')
    for key, entry in files.items():
        if key not in ('windows', 'mac') or not isinstance(entry, dict):
            raise UpdateError('Güncelleme dosyası listesi bozuk.')
        size = entry.get('boyut')
        if (not isinstance(entry.get('ad'), str) or not SAFE_NAME.fullmatch(entry['ad']) or
                not isinstance(entry.get('sha256'), str) or not HEX64.fullmatch(entry['sha256']) or
                not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= MAX_INSTALLER):
            raise UpdateError('Güncelleme dosyası listesi bozuk.')
    data['notlar'] = clean_notes(data.get('notlar'))
    return data


def verify_manifest(body, seal_text, key):
    try:
        seal = bytes.fromhex(seal_text.decode('ascii').strip())
    except (UnicodeDecodeError, ValueError):
        seal = b''
    if key is None or not ed25519.verify(key, body, seal):
        raise UpdateError('Güncellemenin mührü tutmuyor; güvenlik için kurulmadı.')
    return parse_manifest(body)


def fetch_manifest(timeout=20):
    key = public_key()
    if key is None:
        raise UpdateError('Bu sürümde güncelleme mührü yok; güncellemeyi elle kurun.')
    base = RELEASES + '/latest/download/'
    body = _read_small(base + MANIFEST, MAX_MANIFEST, timeout)
    seal = _read_small(base + SEAL, 1024, timeout)
    return verify_manifest(body, seal, key)


def check(current, timeout=20):
    """The sealed description of a newer version for this platform, or None when up to date."""
    manifest = fetch_manifest(timeout)
    if not is_newer(manifest['surum'], current) or platform_key() not in manifest['dosyalar']:
        return None
    return manifest


def download(manifest, folder, progress=None, timeout=60):
    entry = manifest['dosyalar'][platform_key()]
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():  # our own download folder: only earlier downloads live here
        if old.is_file():
            try:
                old.unlink()
            except OSError:
                pass
    target = folder / entry['ad']
    part = folder / (entry['ad'] + '.part')
    url = RELEASES + '/download/v' + manifest['surum'] + '/' + entry['ad']
    digest, done = hashlib.sha256(), 0
    try:
        with _open(url, timeout) as response, open(part, 'wb') as out:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                done += len(chunk)
                if done > entry['boyut']:
                    raise UpdateError('İndirilen dosya beklenenden büyük; kurulmadı.')
                digest.update(chunk)
                out.write(chunk)
                if progress:
                    progress(done * 100 // entry['boyut'])
        if done != entry['boyut'] or digest.hexdigest() != entry['sha256']:
            raise UpdateError('İndirilen dosya mühürlü bilgiyle aynı değil; kurulmadı.')
        os.replace(part, target)
    except BaseException:
        try:
            part.unlink()
        except OSError:
            pass
        raise
    return target


def clear_downloads(folder):
    """After a finished update: drop the installer we downloaded (files only; the Mac 'mnt' folder stays)."""
    removed = 0
    try:
        items = list(Path(folder).iterdir())
    except OSError:
        return 0
    for item in items:
        if item.is_file():
            try:
                item.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def _detached(args):
    if sys.platform == 'win32':
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        try:
            return subprocess.Popen(args, creationflags=flags | 0x01000000)  # break away from our job
        except OSError:
            return subprocess.Popen(args, creationflags=flags)
    return subprocess.Popen(args, start_new_session=True, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def file_matches(path, entry):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return path.stat().st_size == entry['boyut'] and digest.hexdigest() == entry['sha256']


def start_install(installer, manifest):
    """Start the verified installer; it closes this app itself (same request as uninstall)."""
    installer = Path(installer)
    if not file_matches(installer, manifest['dosyalar'][platform_key()]):  # checked again right before use
        raise UpdateError('İndirilen dosya değişmiş; kurulmadı.')
    if sys.platform == 'win32':
        return _detached([str(installer), '--update'])
    mount = installer.parent / 'mnt'
    if mount.exists():
        subprocess.run(['/usr/bin/hdiutil', 'detach', str(mount), '-force'], capture_output=True, timeout=60)
    mount.mkdir(exist_ok=True)
    attached = subprocess.run(['/usr/bin/hdiutil', 'attach', '-nobrowse', '-readonly', '-noautoopen',
                               '-mountpoint', str(mount), str(installer)], input=b'Y\n', capture_output=True,
                              timeout=120)
    if attached.returncode != 0:
        raise UpdateError('Güncelleme dosyası açılamadı.')
    apps = [app for app in mount.glob('*.app') if (app / 'Contents/MacOS').is_dir()]
    if len(apps) != 1:
        subprocess.run(['/usr/bin/hdiutil', 'detach', str(mount), '-force'], capture_output=True, timeout=60)
        raise UpdateError('Güncelleme dosyasında uygulama bulunamadı.')
    return _detached(['/usr/bin/open', '-n', str(apps[0]), '--args', '--update', '--dmg-mount', str(mount)])


def detach_later(mount, pid):
    """Mac: unmount the update image after the installer (running from it) has exited."""
    script = 'while kill -0 "$2" 2>/dev/null; do sleep 1; done; sleep 2; /usr/bin/hdiutil detach "$1" -force'
    return _detached(['/bin/sh', '-c', script, 'sh', str(mount), str(pid)])


def bundled_notes():
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
    try:
        return clean_notes(json.loads((base / 'surum_notlari.json').read_text(encoding='utf-8')))
    except (OSError, ValueError):
        return []


def merge_notes(*sources):
    by_version = {}
    for entries in sources:
        for entry in clean_notes(entries):
            by_version[entry['surum']] = entry  # later source (the sealed description) wins
    return sorted(by_version.values(), key=lambda e: parse_version(e['surum']), reverse=True)


def notes_html(entries, current, available=None, logo=None):
    """The "Neler yeni" page: one card per version, new features and fixes, newest first."""
    esc = html.escape
    cards = []
    for entry in entries:
        newer = is_newer(entry['surum'], current)
        badge = ('<span class="badge next">Yeni sürüm, henüz kurulu değil</span>' if newer else
                 '<span class="badge now">Kurulu sürüm</span>' if entry['surum'] == current else '')
        lists = ''
        for key, title, cls in (('yeni', 'Yeni özellikler', 'add'), ('duzeltilen', 'Düzeltilen hatalar', 'fix')):
            if entry[key]:
                lists += ('<h3 class="' + cls + '">' + title + '</h3><ul>' +
                          ''.join('<li>' + esc(line) + '</li>' for line in entry[key]) + '</ul>')
        cards.append('<section class="card' + (' upcoming' if newer else '') + '"><header><h2>' +
                     esc(PRODUCT) + ' ' + esc(entry['surum']) + '</h2>' + badge +
                     ('<time>' + esc(entry['tarih']) + '</time>' if entry['tarih'] else '') + '</header>' +
                     lists + '</section>')
    if available:
        banner = ('<div class="banner"><strong>' + esc(PRODUCT) + ' ' + esc(available) +
                  ' hazır.</strong> Kurmak için simge menüsünde <b>Güncellemeler → Güncellemeyi kur</b> deyin.</div>')
    else:
        banner = '<div class="banner ok">En güncel sürümü kullanıyorsunuz: ' + esc(current) + '</div>'
    image = '<img src="' + esc(logo) + '" alt="" width="56" height="56">' if logo else ''
    return ('<!doctype html><html lang="tr"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>' + esc(PRODUCT) + ' – Neler yeni</title><style>' + _STYLE + '</style></head><body><main>'
            '<div class="top">' + image + '<div><h1>Neler yeni</h1><p>' + esc(PRODUCT) +
            ' sürüm notları: her sürümde neyin eklendiği ve neyin düzeldiği.</p></div></div>' + banner +
            ''.join(cards) + '<footer>Güncellemeler GitHub\'daki ' + esc(PRODUCT) +
            ' sayfasından gelir ve kurulmadan önce dijital mühürle doğrulanır.</footer></main></body></html>')


_STYLE = """
:root{--bg:#f5f6fa;--card:#fff;--ink:#1d1f27;--soft:#5c6070;--line:#e3e5ee;--accent:#5865f2;--add:#1f9d55;--fix:#3b6fd8}
@media (prefers-color-scheme:dark){:root{--bg:#15161c;--card:#1f2129;--ink:#eceef5;--soft:#a3a8b8;--line:#2e313c;--accent:#7983f5;--add:#3fc47a;--fix:#6f9bf0}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 -apple-system,"Segoe UI",system-ui,sans-serif}
main{max-width:760px;margin:0 auto;padding:40px 16px 56px}.top{display:flex;gap:16px;align-items:center;margin-bottom:20px}
.top img{border-radius:14px}h1{margin:0;font-size:30px;letter-spacing:-.02em}.top p{margin:2px 0 0;color:var(--soft)}
.banner{background:var(--accent);color:#fff;border-radius:14px;padding:14px 18px;margin:0 0 22px}
.banner.ok{background:var(--card);color:var(--ink);border:1px solid var(--line)}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px 22px;margin:0 0 16px}
.card.upcoming{border:2px solid var(--accent)}header{display:flex;flex-wrap:wrap;align-items:center;gap:10px}
h2{margin:0;font-size:20px}time{margin-left:auto;color:var(--soft);font-size:14px}
.badge{font-size:12px;font-weight:600;border-radius:999px;padding:3px 10px}.badge.now{background:var(--line)}
.badge.next{background:var(--accent);color:#fff}h3{font-size:14px;text-transform:uppercase;letter-spacing:.06em;margin:16px 0 6px}
h3.add{color:var(--add)}h3.fix{color:var(--fix)}ul{margin:0;padding-left:20px}li{margin:4px 0}
footer{color:var(--soft);font-size:14px;margin-top:28px;text-align:center}
"""

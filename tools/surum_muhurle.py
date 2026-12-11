"""Owner's update seal for D-Tunnel. Run by the project owner, never by an assistant.

  olustur   create the seal once: the secret half goes to a folder outside the repository,
            the public half is written into src/update_key.py (that one is safe to publish).
  muhurle   seal a release: reads the installers in yayin/, writes yayin/guncelleme.json and its seal.

The secret file is never printed or logged. Keep a backup of it (USB stick or password manager):
without it no future update can be sealed, and friends would have to install by hand once.
"""
import hashlib
import json
import os
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
import ed25519  # noqa: E402

KEY_DIR = Path(os.environ.get('USERPROFILE') or Path.home()) / 'D-Tunnel-muhur'
KEY_FILE = KEY_DIR / 'muhur-gizli.key'
KEY_MODULE = ROOT / 'src' / 'update_key.py'
RELEASE_DIR = ROOT / 'yayin'
NAMES = {'windows': 'DTunnel-Setup-{}.exe', 'mac': 'DTunnel-Mac-{}.dmg'}


def version():
    text = (ROOT / 'src' / 'portable_app.py').read_text(encoding='utf-8')
    return re.search(r"^VERSION = '([\d.]+)'", text, re.M).group(1)


def create():
    if KEY_FILE.exists():
        print('Mühür zaten var, yenisi oluşturulmadı:', KEY_FILE)
        return 1
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    seed = secrets.token_bytes(32)
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='ascii') as out:
        out.write(seed.hex() + '\n')
    public = ed25519.public_key(seed).hex()
    text = KEY_MODULE.read_text(encoding='utf-8')
    KEY_MODULE.write_text(re.sub(r'^PUBLIC_KEY_HEX = .*$', "PUBLIC_KEY_HEX = '" + public + "'", text, flags=re.M),
                          encoding='utf-8', newline='')
    print('Mühür oluşturuldu.')
    print('Gizli yarısı (kimseye verme, yedekle):', KEY_FILE)
    print('Herkese açık yarısı programa yazıldı:', public)
    return 0


def seal():
    if not KEY_FILE.exists():
        print('Önce mühür oluşturun (1-Muhur-olustur).')
        return 1
    seed = bytes.fromhex(KEY_FILE.read_text(encoding='ascii').strip())
    import update_key
    public = ed25519.public_key(seed)
    if update_key.PUBLIC_KEY_HEX != public.hex():
        print('Programdaki mühür bu gizli dosyayla eşleşmiyor; mühürlenmedi.')
        return 1
    current = version()
    files = {}
    for key, pattern in NAMES.items():
        path = RELEASE_DIR / pattern.format(current)
        if path.is_file():
            data = path.read_bytes()
            files[key] = {'ad': path.name, 'sha256': hashlib.sha256(data).hexdigest(), 'boyut': len(data)}
    windows = RELEASE_DIR / NAMES['windows'].format(current)
    if windows.is_file() and sys.platform == 'win32':
        # The installer itself must be this version and carry this seal, or it could never update again.
        import subprocess, tempfile
        report = Path(tempfile.mkdtemp()) / 'self-test.json'
        subprocess.run([str(windows), '--self-test', '--report', str(report)], timeout=120,
                       env=dict(os.environ, DT_HEADLESS='1'))
        result = json.loads(report.read_text(encoding='utf-8')) if report.is_file() else {}
        if result.get('version') != current or result.get('update_seal') is not True:
            print('Kurulum dosyası', current, 'değil ya da mühür olmadan derlenmiş; önce yeniden derleyin.')
            return 1
    if not files:
        print('yayin klasöründe', current, 'kurulum dosyası yok.')
        return 1
    notes = json.loads((ROOT / 'src' / 'surum_notlari.json').read_text(encoding='utf-8'))
    if not any(n.get('surum') == current for n in notes):
        print('surum_notlari.json içinde', current, 'notu yok; mühürlenmedi.')
        return 1
    manifest = {'urun': 'D-Tunnel', 'surum': current, 'dosyalar': files, 'notlar': notes}
    body = json.dumps(manifest, ensure_ascii=False, indent=1).encode('utf-8')
    signature = ed25519.sign(seed, body)
    assert ed25519.verify(public, body, signature)
    (RELEASE_DIR / 'guncelleme.json').write_bytes(body)
    (RELEASE_DIR / 'guncelleme.json.sig').write_text(signature.hex() + '\n', encoding='ascii')
    print('Mühürlendi: D-Tunnel', current, '(' + ', '.join(files) + ')')
    return 0


if __name__ == '__main__':
    command = sys.argv[1] if len(sys.argv) > 1 else ''
    sys.exit(create() if command == 'olustur' else seal() if command == 'muhurle' else
             print(__doc__) or 2)

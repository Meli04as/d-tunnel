# -*- mode: python ; coding: utf-8 -*-
# macOS build: put a universal2 ByeDPI binary at vendor/byedpi/ciadpi and the icon at vendor/app.icns, then
#   pyinstaller --noconfirm DTunnel-mac.spec
# Build the DMG in a folder outside the home directory: Finder's .DS_Store records the build path.
import os, re
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

ROOT = os.path.abspath(SPECPATH)
VERSION = re.search(r"^VERSION = '([\d.]+)'", open(os.path.join(ROOT, 'src', 'portable_app.py'),
                                                 encoding='utf-8').read(), re.M).group(1)
datas = [(os.path.join(ROOT, 'vendor', 'byedpi', 'LICENSE.txt'), 'licenses/byedpi'),
         (os.path.join(ROOT, 'src', 'surum_notlari.json'), '.')]
datas += collect_data_files('certifi') + copy_metadata('certifi')
icon = os.path.join(ROOT, 'vendor', 'app.icns')

a = Analysis(
    [os.path.join(ROOT, 'src', 'portable_app.py')],
    pathex=[os.path.join(ROOT, 'src')],
    binaries=[(os.path.join(ROOT, 'vendor', 'byedpi', 'ciadpi'), 'byedpi')],
    datas=datas,
    hiddenimports=['pystray._darwin'],
)
pyz = PYZ(a.pure)
# 0.5.0 renamed the executable (was DiscordTunnelPilot); is_our_bundle() still accepts the old names.
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='DTunnel', upx=True, console=False,
          target_arch='universal2')
coll = COLLECT(exe, a.binaries, a.datas, upx=True, name='DTunnel')
app = BUNDLE(coll, name='D-Tunnel.app', icon=icon if os.path.exists(icon) else None,
             bundle_identifier='app.dtunnel', version=VERSION,
             info_plist={'CFBundleDisplayName': 'D-Tunnel', 'CFBundleName': 'D-Tunnel',
                         'CFBundleShortVersionString': VERSION, 'CFBundleVersion': VERSION,
                         'LSUIElement': True})

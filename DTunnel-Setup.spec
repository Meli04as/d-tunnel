# -*- mode: python ; coding: utf-8 -*-
# Windows build: pyinstaller --noconfirm DTunnel-Setup.spec --distpath dist --workpath build
import os, re
from PyInstaller.utils.hooks import collect_data_files, copy_metadata
from PyInstaller.utils.win32.versioninfo import (VSVersionInfo, FixedFileInfo, StringFileInfo, StringTable,
                                                 StringStruct, VarFileInfo, VarStruct)

ROOT = os.path.abspath(SPECPATH)
VERSION = re.search(r"^VERSION = '([\d.]+)'", open(os.path.join(ROOT, 'src', 'portable_app.py'),
                                                 encoding='utf-8').read(), re.M).group(1)
numbers = tuple(int(x) for x in (VERSION + '.0.0.0').split('.')[:4])
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[StringFileInfo([StringTable('041f04b0', [
        StringStruct('FileDescription', 'D-Tunnel'), StringStruct('ProductName', 'D-Tunnel'),
        StringStruct('FileVersion', VERSION), StringStruct('ProductVersion', VERSION),
        StringStruct('CompanyName', 'D-Tunnel'), StringStruct('LegalCopyright', 'MIT License')])]),
          VarFileInfo([VarStruct('Translation', [0x041f, 1200])])])

datas = [(os.path.join(ROOT, 'vendor', 'byedpi', 'LICENSE.txt'), 'licenses/byedpi'),
         (os.path.join(ROOT, 'src', 'surum_notlari.json'), '.')]
datas += collect_data_files('certifi') + copy_metadata('certifi')

a = Analysis(
    [os.path.join(ROOT, 'src', 'portable_app.py')],
    pathex=[os.path.join(ROOT, 'src')],
    binaries=[(os.path.join(ROOT, 'vendor', 'byedpi', 'ciadpi.exe'), 'byedpi')],
    datas=datas,
    hiddenimports=['pystray._win32'],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='DTunnel-Setup', upx=True, console=False,
          icon=[os.path.join(ROOT, 'vendor', 'app.ico')], version=version_info)

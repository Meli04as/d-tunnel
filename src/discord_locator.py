"""Finds the official Discord where it really is. Read-only: nothing is written, started or closed.

Every place that may know the folder is asked in turn; none of them is trusted. A folder counts only when the
programs in it carry Discord Inc.'s signature and call themselves "Discord" (PTB and Canary do not).
"""
import functools
import logging
import ntpath
import os
import re
import threading
from pathlib import Path

import platform_support as ps

log = logging.getLogger('discord_tunnel')

SIGNER = 'Discord Inc.'
PRODUCT = 'Discord'  # PTB and Canary have the same signer: "Discord PTB", "Discord Canary"
BUNDLE_ID = 'com.hnc.Discord'
UNINSTALL_KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\Discord'
HANDLER_KEY = r'Software\Classes\discord\shell\open\command'

_LOCK = threading.Lock()
_FOUND = {'root': None}  # only a verified folder; "not found" is never kept, Discord may be installed later


# ---------- text helpers (no system access) ----------

_VARIABLE = re.compile(r'%([^%\s"\\/:=]+)%')
# Without quotes a path with a space is ambiguous for Windows, so it does not count.
_COMMAND = re.compile(r'\s*(?:"([^"]+)"|([^\s"]+))(?=\s|$)(.*)', re.DOTALL)
_VERSION_FOLDER = re.compile(r'(?:app|phoenix)-', re.IGNORECASE)
_NAME_PART = re.compile(r'\s*([A-Za-z][\w.-]*|\d+(?:\.\d+)+)\s*=\s*("(?:[^"]|"")*"|[^",+]*)\s*(?:[,+]|$)')


def has_variable(text):
    return _VARIABLE.search(text) is not None


def expand_variables(text):
    """%NAME% as Windows does it: any letter case, unknown names stay. Own helper: os.path has none on a Mac."""
    known = {name.upper(): value for name, value in os.environ.items()}
    return _VARIABLE.sub(lambda match: known.get(match[1].upper(), match[0]), text)


def split_command(text):
    """(program, rest) of a command line, or None when the program is not certain."""
    match = _COMMAND.match(text) if isinstance(text, str) else None
    return (match[1] or match[2], match[3]) if match else None


def organisation(subject):
    """The O= field of a certificate subject; None when it is missing, repeated or the text is malformed.
    Read field by field: another field may contain the text "O=Discord Inc."."""
    found, position = [], 0
    while isinstance(subject, str) and position < len(subject):
        match = _NAME_PART.match(subject, position)
        if match is None:
            return None
        value = match[2].strip()
        if value.startswith('"'):
            value = value[1:-1].replace('""', '"')
        if match[1].upper() in ('O', '2.5.4.10', 'OID.2.5.4.10'):
            found.append(value)
        position = match.end()
    return found[0] if len(found) == 1 else None


def _quoted(text):
    """A PowerShell string that is taken literally. PowerShell also ends it at typographic single quotes."""
    return "'" + re.sub("(['\u2018-\u201b])", r'\1\1', text) + "'"


def _clean_root(text):
    """Normal form of a full local folder path, or None (network, relative, bare drive)."""
    if not isinstance(text, str) or not text.strip():
        return None
    path = ntpath.normpath(text.strip().strip('"'))
    return path if re.match(r'[A-Za-z]:\\[^\\]', path) else None


def _root_of(program):
    folder = ntpath.dirname(program)
    return ntpath.dirname(folder) if _VERSION_FOLDER.match(ntpath.basename(folder)) else folder


# ---------- Windows: system access (replaced in tests) ----------

_is_file, _is_folder = os.path.isfile, os.path.isdir


def _app_folders(root):
    """app-* folder names, newest version first."""
    names = [name for name in os.listdir(root) if name.lower().startswith('app-')]
    return sorted(names, key=lambda name: [int(part) for part in re.findall(r'\d+', name)], reverse=True)


def _process_paths():
    rows = ps.powershell("@(Get-CimInstance Win32_Process -Filter \"Name='Discord.exe'\" | "
                         'Select-Object ExecutablePath,ProcessId) | ConvertTo-Json -Compress') or []
    paths = []
    for row in [rows] if isinstance(rows, dict) else rows:
        path = row.get('ExecutablePath')
        if not path:
            from client_identity import process_path
            path = process_path(row.get('ProcessId'))
        if path:
            paths.append(path)
    return paths


def _reg_text(hive, key, name, view=''):
    import winreg
    access = winreg.KEY_READ | (getattr(winreg, view) if view else 0)
    with winreg.OpenKey(getattr(winreg, hive), key, 0, access) as handle:
        value = winreg.QueryValueEx(handle, name)[0]
    return value if isinstance(value, str) else ''


def _shortcut_target(folder):
    link = r"[IO.Path]::Combine([Environment]::GetFolderPath('%s'),'Discord Inc','Discord.lnk')" % folder
    return ps.powershell('$p=' + link + ';if(Test-Path -LiteralPath $p){[string](New-Object -ComObject '
                         'WScript.Shell).CreateShortcut($p).TargetPath | ConvertTo-Json -Compress}')


def _file_facts(path):
    return ps.powershell('$f=' + _quoted(path) + ';$s=Get-AuthenticodeSignature -LiteralPath $f;'
                         '@{status=[string]$s.Status;subject=[string]$s.SignerCertificate.Subject;'
                         'product=[string][Diagnostics.FileVersionInfo]::GetVersionInfo($f).ProductName}'
                         ' | ConvertTo-Json -Compress')


# ---------- Windows: where to look ----------

def _running():
    return [_root_of(path) for path in _process_paths()]


def _uninstall_folder(hive, view):
    return [expand_variables(_reg_text(hive, UNINSTALL_KEY, 'InstallLocation', view))]


def _uninstall_icon(hive, view):
    text = _reg_text(hive, UNINSTALL_KEY, 'DisplayIcon', view)
    return [_root_of(expand_variables(re.sub(r',\s*-?\d+\s*$', '', text).strip().strip('"')))]


def _handler(hive):
    command = split_command(_reg_text(hive, HANDLER_KEY, ''))
    return [_root_of(expand_variables(command[0]))] if command else []


def _shortcut(folder):
    target = _shortcut_target(folder)
    return [_root_of(target)] if target else []


def _sources():
    """(kind for the log, function returning folders). One value per entry: a damaged one costs only itself."""
    part = functools.partial
    yield 'running process', _running
    for hive, view in (('HKEY_CURRENT_USER', ''), ('HKEY_LOCAL_MACHINE', 'KEY_WOW64_64KEY'),
                       ('HKEY_LOCAL_MACHINE', 'KEY_WOW64_32KEY')):
        yield 'uninstall entry', part(_uninstall_folder, hive, view)
        yield 'uninstall entry', part(_uninstall_icon, hive, view)
    for hive in ('HKEY_CURRENT_USER', 'HKEY_LOCAL_MACHINE'):
        yield 'discord:// handler', part(_handler, hive)
    for folder in ('Programs', 'CommonPrograms'):
        yield 'Start menu shortcut', part(_shortcut, folder)
    yield 'usual folder', lambda: [str(_usual())]


def _official(facts):
    return facts['status'] == 'Valid' and organisation(facts['subject']) == SIGNER


def signed_by_discord(path):
    return _official(_file_facts(path))


def _verified(root):
    main = ntpath.join(root, 'Discord.exe')
    files = [main]
    if not _is_file(main):  # older installs: only Squirrel's Update.exe next to the version folders
        apps = [ntpath.join(root, name, 'Discord.exe') for name in _app_folders(root)]
        files = [ntpath.join(root, 'Update.exe')] + [path for path in apps if _is_file(path)][:1]
        if len(files) < 2 or not _is_file(files[0]):
            return False
    for path in files:
        facts = _file_facts(path)
        if not _official(facts):
            return False
        # Update.exe calls itself "Update" in every edition, so only the client can tell which one this is.
        if ntpath.basename(path) == 'Discord.exe' and facts['product'] != PRODUCT:
            return False
    return True


def _search_windows():
    seen = set()
    for kind, source in _sources():
        try:
            roots = [_clean_root(item) for item in source()]
        except Exception:  # missing, damaged, denied or too slow: the next source may still know
            continue
        for root in roots:
            if root is None or ntpath.normcase(root) in seen:
                continue
            seen.add(ntpath.normcase(root))
            try:
                if _verified(root):
                    return kind, Path(root)
            except Exception:
                continue
    return None


# ---------- macOS ----------

def _mac_usual():
    return Path('/Applications/Discord.app'), Path.home() / 'Applications/Discord.app'


def _mac_present():
    return next((item for item in _mac_usual() if item.exists()), None)


def _launch_services():
    """Every copy of Discord that macOS knows, its first choice first."""
    from AppKit import NSWorkspace
    workspace = NSWorkspace.sharedWorkspace()
    if workspace.respondsToSelector_('URLsForApplicationsWithBundleIdentifier:'):  # macOS 12 and newer
        urls = workspace.URLsForApplicationsWithBundleIdentifier_(BUNDLE_ID) or []
    else:
        urls = [workspace.URLForApplicationWithBundleIdentifier_(BUNDLE_ID)]
    return [Path(str(url.path())) for url in urls if url is not None]


def _mac_installed(item):
    """False for copies that are not an installation: Discord's own updates, disk images, Trash, quarantine."""
    updates = Path.home() / 'Library/Application Support/discord'
    lower = lambda path: [part.lower() for part in path.parts[1:]]
    for path, own in ((item, updates), (item.resolve(), updates.resolve())):
        parts, inside = lower(path), lower(own)
        if parts[:len(inside)] == inside or parts[:1] == ['volumes'] or 'apptranslocation' in parts or \
                any(part.startswith('.trash') for part in parts):
            return False
    return True


def _search_mac():
    try:
        items = _launch_services()
    except Exception:
        return None
    for item in items:
        try:
            if _mac_installed(item) and ps.mac_signed_discord(item):
                return 'LaunchServices', item
        except Exception:
            continue
    return None


# ---------- entry points ----------

def _usual():
    """Where Discord normally is; also the answer when nothing was found, so callers can test .exists()."""
    if ps.WINDOWS:
        return Path(os.environ['LOCALAPPDATA']) / 'Discord'
    return (None if ps.headless() else _mac_present()) or Path('/Applications/Discord.app')


def _remembered():
    root = _FOUND['root']
    return root if root is not None and _is_folder(str(root)) else None


def known_root():
    """The folder found earlier, or the usual one. Never searches: for checks that must answer at once."""
    return _remembered() or _usual()


def find_root():
    if ps.headless():
        return _usual()
    present = None if ps.WINDOWS else _mac_present()
    if present:
        return present
    with _LOCK:
        root = _remembered()
        if root is None:
            found = _search_windows() if ps.WINDOWS else _search_mac()
            _FOUND['root'] = root = found[1] if found else None
            if found:
                log.info('Discord found through: %s', found[0])
    return root or _usual()

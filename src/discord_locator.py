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
import time
from pathlib import Path

import platform_support as ps

log = logging.getLogger('discord_tunnel')

SIGNER = 'Discord Inc.'
PRODUCT = 'Discord'  # PTB and Canary have the same signer: "Discord PTB", "Discord Canary"
BUNDLE_ID = 'com.hnc.Discord'
UNINSTALL_KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\Discord'
HANDLER_KEY = r'Software\Classes\discord\shell\open\command'

_LOCK = threading.Lock()
_FOUND = {'root': None}  # only a verified folder
SEARCH_SECONDS = 15  # for all sources together; one query alone may take 8
USUAL_SECONDS = 8  # kept free for the usual folder, however slow the other sources were
QUIET_SECONDS = 30  # after a search that found nothing: tray actions and the watch loop would repeat it
_NOTHING = {'until': 0, 'stamps': None}
_SEARCH = threading.local()  # .until: deadline of the search running in this thread
_clock = time.monotonic


# ---------- text helpers (no system access) ----------

_VARIABLE = re.compile(r'%([^%\s"\\/:=]+)%')
# Without quotes a path with a space is ambiguous for Windows, so it does not count.
_COMMAND = re.compile(r'\s*(?:"([^"]+)"|([^\s"]+))(?=\s|$)(.*)', re.DOTALL)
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
    return ntpath.dirname(folder) if ps.VERSION_FOLDER.match(ntpath.basename(folder)) else folder


# ---------- Windows: system access (replaced in tests) ----------

_is_file, _is_folder = os.path.isfile, os.path.isdir


def _stamp(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def _ask(script):
    left = getattr(_SEARCH, 'until', float('inf')) - _clock()
    if left <= 0:
        raise TimeoutError('search deadline')
    return ps.powershell(script, timeout=min(8, left))


def _app_folders(root):
    """app-<version> folder names, newest version first."""
    names = [name for name in os.listdir(root) if re.match(r'app-\d', name, re.IGNORECASE)]
    return sorted(names, key=lambda name: [int(part) for part in re.findall(r'\d+', name)], reverse=True)


def _process_paths():
    rows = _ask("@(Get-CimInstance Win32_Process -Filter \"Name='Discord.exe'\" | "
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
    return _ask('$p=' + link + ';if(Test-Path -LiteralPath $p){[string](New-Object -ComObject '
                'WScript.Shell).CreateShortcut($p).TargetPath | ConvertTo-Json -Compress}')


def _file_facts(path):
    return _ask('$f=' + _quoted(path) + ';$s=Get-AuthenticodeSignature -LiteralPath $f;'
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


def programs(root):
    """The starter in this folder and, when that is not the client itself, the client it starts. [] = no Discord."""
    main, update = os.path.join(root, 'Discord.exe'), os.path.join(root, 'Update.exe')
    if _is_file(main):
        return [main]
    if not _is_file(update):
        return []
    # Older installs: only Squirrel's Update.exe next to the version folders; it starts the newest one.
    clients = [os.path.join(root, name, 'Discord.exe') for name in _app_folders(root)]
    clients = [path for path in clients if _is_file(path)][:1]
    return [update] + clients if clients else []


_ANSWERS = {}  # program -> (its time stamp, official): asked again and again while an updater runs


def official_program(path):
    """Whether Discord Inc. signed this program. Raises when Windows gives no answer."""
    stamp = _stamp(path)
    if stamp is None or _ANSWERS.get(path, (None,))[0] != stamp:
        try:
            _ANSWERS[path] = stamp, _official(_file_facts(path))
        except (KeyError, TypeError, ValueError):  # a damaged answer is no answer
            raise RuntimeError('Program imzası okunamadı.') from None
    return _ANSWERS[path][1]


def signed_by_discord(path):
    try:
        return official_program(path)
    except Exception:  # not readable is not proven
        return False


def _checked(root):
    """programs(root) when all of them pass, else []. The list is read once: Discord may be updating itself."""
    files = programs(root)
    for path in files:
        facts = _file_facts(path)
        if not _official(facts):
            return []
        # Update.exe calls itself "Update" in every edition, so only the client can tell which one this is.
        if os.path.basename(path) == 'Discord.exe' and facts['product'] != PRODUCT:
            return []
    return files


def _verified(root):
    return bool(_checked(root))


def verified_starter(root):
    """The program that starts the official Discord in this folder, or None when it does not pass the check."""
    files = _checked(root)
    return Path(files[0]) if files else None


def _search_windows():
    _SEARCH.until = _clock() + SEARCH_SECONDS
    try:
        return _ask_sources()
    finally:
        del _SEARCH.until


def _ask_sources():
    seen = set()
    for kind, source in _sources():
        if kind == 'usual folder':
            _SEARCH.until = max(_SEARCH.until, _clock() + USUAL_SECONDS)
        elif _clock() >= _SEARCH.until:
            continue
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
            except Exception:  # no answer: the usual folder gets another try with its own time
                seen.discard(ntpath.normcase(root))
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
    if item.name != 'Discord.app':  # its processes are recognised by this name
        return False
    for path, own in ((item, updates), (item.resolve(), updates.resolve())):
        parts, inside = lower(path), lower(own)
        if parts[:len(inside)] == inside or parts[:1] == ['volumes'] or 'apptranslocation' in parts or \
                any(part.startswith('.trash') for part in parts):
            return False
    return True


def _search_mac():
    for kind, source, fits in (('usual folder', _mac_usual, lambda item: True),
                               ('LaunchServices', _launch_services, _mac_installed)):
        try:
            items = source()
        except Exception:
            continue
        for item in items:
            try:
                if fits(item) and ps.mac_signed_discord(item):
                    return kind, item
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
    if root is None:
        return None
    if ps.WINDOWS:  # an uninstalled Discord can leave its folder behind
        there = any(_is_file(os.path.join(str(root), name)) for name in ('Discord.exe', 'Update.exe'))
    else:
        there = _is_folder(str(root))
    return root if there else None


def _usual_stamps():
    """Changes as soon as something is installed in the usual place."""
    if ps.WINDOWS:
        root = str(_usual())
        try:
            found = programs(root)  # older installs: the client arrives in a version folder
        except Exception:  # not readable: the search itself deals with that
            found = []
        return [(path, _stamp(path)) for path in [root, os.path.join(root, 'Discord.exe'),
                                                  os.path.join(root, 'Update.exe')] + found]
    return [_stamp(str(item / 'Contents/_CodeSignature/CodeResources')) for item in _mac_usual()]


def known_root():
    """The folder found earlier, or the usual one. Never searches: for checks that must answer at once."""
    return _remembered() or _usual()


def verified_root():
    """The official Discord, or None."""
    if ps.headless():
        return None
    with _LOCK:
        root = _remembered()
        if root is not None:
            return root
        stamps = _usual_stamps()  # before the search: an installation during it must count as a change
        if _clock() < _NOTHING['until'] and stamps == _NOTHING['stamps']:
            return None
        found = _search_windows() if ps.WINDOWS else _search_mac()
        _FOUND['root'] = found[1] if found else None
        if found:
            log.info('Discord found through: %s', found[0])
        else:
            _NOTHING.update(until=_clock() + QUIET_SECONDS, stamps=stamps)
        return _FOUND['root']


def find_root():
    return verified_root() or _usual()

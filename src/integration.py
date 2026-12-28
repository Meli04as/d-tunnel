"""Per-user OS integration: start at login, uninstall entry, Discord's own autostart.

Only per-user locations are touched (HKCU / ~/Library/LaunchAgents). Discord's own
autostart value is backed up before removal and restored on uninstall.
"""
import functools
import json
import ntpath
import os
import plistlib
import re
import sys
import threading
from pathlib import Path

from discord_locator import expand_variables, has_variable, signed_by_discord, split_command, verified_root, verified_starter
from platform_support import WINDOWS, discord_root, state_root

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
UNINSTALL_BASE = r'Software\Microsoft\Windows\CurrentVersion\Uninstall'
UNINSTALL_KEY = UNINSTALL_BASE + '\\DTunnel'
OUR_RUN = 'DTunnel'
DISCORD_RUN = 'Discord'
AGENT_LABEL = 'app.dtunnel'
# Names used before 0.5.0. Still recognised (and cleaned up / migrated) for several versions:
# an install from 0.4.x, or from an earlier 0.5.0 build, may still carry them.
OLD_UNINSTALL_KEY = UNINSTALL_BASE + '\\DiscordTunnelPilot'
OLD_RUN = 'DiscordTunnel'
OLD_AGENT_LABEL = 'local.discordtunnel.pilot'


def _backup_file():
    return state_root() / 'discord-autostart-backup.json'


def agent_path(label=AGENT_LABEL):
    return Path.home() / 'Library/LaunchAgents' / (label + '.plist')


# ---------- Windows registry helpers ----------

REG_SZ, REG_EXPAND_SZ = 1, 2  # as in winreg, which a Mac does not have


def _reg_read(key, name):
    """(value, registry type); the type is None only when there is no such value."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            return winreg.QueryValueEx(handle, name)
    except FileNotFoundError:
        return None, None


def _reg_get(key, name):
    return _reg_read(key, name)[0]


def _reg_set(key, name, value, kind=None):
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
        winreg.SetValueEx(handle, name, 0, kind if kind is not None else winreg.REG_SZ, value)


def _reg_delete(key, name):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.DeleteValue(handle, name)
        return True
    except FileNotFoundError:
        return False


def _reg_delete_key(key):
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        return True
    except FileNotFoundError:
        return False


def _is_our_run(value):
    """A Run value under our old or new name counts (and may be removed) only if it starts our exe."""
    text = (value or '').lower()
    return 'discordtunnel.exe' in text or 'dtunnel.exe' in text


_STARTS_DISCORD = re.compile(r'--processStart\s+"?Discord\.exe"?(?=\s|$)', re.IGNORECASE)
_OTHER_EDITION = re.compile(r'[\\/]Discord(?:PTB|Canary|Development)[\\/]', re.IGNORECASE)
# Up to 0.5.3 an unquoted Update.exe path with a space was taken over too; only its own backup may use this.
_UNQUOTED_UPDATE = re.compile(r'\s*([A-Z]:\\(?:(?!\.exe\s)[^":])*\\Update\.exe)(?=\s)(.*)', re.IGNORECASE | re.DOTALL)


def _discord_program(value, root=None):
    """'Discord.exe' or 'Update.exe' when this is Discord's own Run value, else None: a program in Discord's install folder, not just a text that mentions Discord.
    Until Dec 2026: "<root>\\Update.exe" --processStart Discord.exe
    Newer installs: "<root>\\Discord.exe" --processStart Discord.exe --process-start-args "--start-inactive"
    The path may contain variables (%LOCALAPPDATA%): it is compared as written and expanded.
    """
    if not isinstance(value, str):
        return None
    same = lambda path: ntpath.normcase(ntpath.normpath(str(path)))
    root = str(root or discord_root())
    for text in (value, expand_variables(value)):
        program, rest = split_command(text) or ('', '')
        if program and same(program) == same(ntpath.join(root, 'Discord.exe')):
            return 'Discord.exe'
        if program and same(program) == same(ntpath.join(root, 'Update.exe')) and _STARTS_DISCORD.search(rest):
            return 'Update.exe'
    return None


def _is_discord_autostart(value):
    return _discord_program(value) is not None


def _is_verified_autostart(value, root):
    """The same, and exactly the program it names is there and official right now (a failed Discord update can
    take it away, another client or another app's updater can replace it). Needed before the live entry is
    removed or replaces the saved one. No answer from Windows counts as no."""
    program = _discord_program(value, root)
    if program == 'Update.exe':
        return signed_by_discord(str(root / program))
    try:
        return program is not None and verified_starter(str(root)) == root / program
    except Exception:
        return False


def _is_saved_discord_autostart(value):
    """A value from our own backup file. Discord may have moved since, so the folder does not matter here,
    only the program: Discord.exe, or Update.exe that starts it. Never another edition."""
    if not isinstance(value, str):
        return False
    commands = []
    for text in (value, expand_variables(value)):
        old = _UNQUOTED_UPDATE.match(text)
        commands.append(old.groups() if old else split_command(text) or ('', ''))
    if any(_OTHER_EDITION.search(program) for program, _ in commands):
        return False
    for program, rest in commands:
        name = ntpath.basename(program).lower()
        if name == 'discord.exe' or (name == 'update.exe' and _STARTS_DISCORD.search(rest)):
            return True
    return False


# ---------- autostart ----------

_LOCK = threading.RLock()  # the tray menu and the tunnel's watch loop change the same entry and backup file


def _exclusive(function):
    @functools.wraps(function)
    def locked(*args):
        with _LOCK:
            return function(*args)
    return locked


def autostart_enabled():
    if WINDOWS:
        return _reg_get(RUN_KEY, OUR_RUN) is not None or _is_our_run(_reg_get(RUN_KEY, OLD_RUN))
    return agent_path().is_file() or agent_path(OLD_AGENT_LABEL).is_file()


def _remove_old_agent():
    """Mac: drop the pre-0.5.0 LaunchAgent, but only if the file really is ours."""
    path = agent_path(OLD_AGENT_LABEL)
    if path.is_file() and plistlib.loads(path.read_bytes()).get('Label') == OLD_AGENT_LABEL:
        path.unlink()


@_exclusive
def enable_autostart(executable):
    """Start our app at login and take over Discord's own autostart (backed up)."""
    if WINDOWS:
        _reg_set(RUN_KEY, OUR_RUN, '"%s" --launch --autostart' % executable)
        if OLD_RUN != OUR_RUN and _is_our_run(_reg_get(RUN_KEY, OLD_RUN)):
            _reg_delete(RUN_KEY, OLD_RUN)  # re-pointed under the new name; a foreign value of that name stays
        suppress_discord_autostart()
        return
    path = agent_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps({
        'Label': AGENT_LABEL, 'ProgramArguments': [str(executable), '--launch', '--autostart'],
        'RunAtLoad': True, 'ProcessType': 'Interactive'}))
    _remove_old_agent()


@_exclusive
def disable_autostart():
    if WINDOWS:
        _reg_delete(RUN_KEY, OUR_RUN)
        if OLD_RUN != OUR_RUN and _is_our_run(_reg_get(RUN_KEY, OLD_RUN)):
            _reg_delete(RUN_KEY, OLD_RUN)
        restore_discord_autostart()
        return
    for label in (AGENT_LABEL, OLD_AGENT_LABEL):
        path = agent_path(label)
        if path.is_file():
            data = plistlib.loads(path.read_bytes())
            if data.get('Label') != label:
                raise RuntimeError('Başlangıç kaydı bu ürüne ait değil; korunuyor.')
            path.unlink()


@_exclusive
def suppress_discord_autostart():
    """Windows: Discord re-adds its Run value on each start; remove it again while ours is on."""
    if not WINDOWS or not autostart_enabled():
        return False
    value, kind = _reg_read(RUN_KEY, DISCORD_RUN)
    # Only for a verified Discord: discord_root() alone may be just the usual folder.
    root = verified_root() if kind in (REG_SZ, REG_EXPAND_SZ) else None
    if root is None or not _is_verified_autostart(value, root):
        return False
    backup = _backup_file()
    backup.parent.mkdir(parents=True, exist_ok=True)
    # Always the latest Discord value, so a restore matches Discord's current setting.
    # The text is saved as written, never expanded, together with its registry type.
    temp = backup.with_name(backup.name + '.tmp')
    try:
        temp.write_text(json.dumps({'name': DISCORD_RUN, 'value': value, 'kind': kind}), encoding='utf-8')
        os.replace(temp, backup)
    finally:
        temp.unlink(missing_ok=True)
    if _reg_read(RUN_KEY, DISCORD_RUN) != (value, kind):
        return False  # changed meanwhile: what is there now was not saved
    return _reg_delete(RUN_KEY, DISCORD_RUN)


@_exclusive
def restore_discord_autostart():
    if not WINDOWS:
        return False
    backup = _backup_file()
    if not backup.exists():
        return False
    try:
        data = json.loads(backup.read_text(encoding='utf-8'))
    except (ValueError, OSError):
        return False
    value = data.get('value') if isinstance(data, dict) else None
    # No verified Discord needed here: a backup from 0.5.3 gives back what 0.5.3 itself took from this name.
    if not _is_saved_discord_autostart(value):
        return False
    kind = data.get('kind')
    if kind not in (REG_SZ, REG_EXPAND_SZ):  # written by 0.5.3 or earlier, which did not note the type
        kind = REG_EXPAND_SZ if has_variable(value) else REG_SZ
    current, current_kind = _reg_read(RUN_KEY, DISCORD_RUN)
    if current_kind is None:
        _reg_set(RUN_KEY, DISCORD_RUN, value, kind)  # raises -> backup kept for next try
    elif current_kind not in (REG_SZ, REG_EXPAND_SZ) or not _is_verified_autostart(current, Path(discord_root())):
        return False  # another program uses the name: leave it alone and keep the user's value in the backup
    backup.unlink()
    return True


# ---------- Windows "Apps & features" entry ----------

def register_uninstall(executable, version, size_kb=0):
    if not WINDOWS:
        return
    import winreg
    values = {'DisplayName': 'D-Tunnel', 'DisplayVersion': version,
              'Publisher': 'D-Tunnel (topluluk deneme sürümü)',
              'DisplayIcon': '"%s"' % executable,
              'UninstallString': '"%s" --uninstall' % executable,
              'InstallLocation': str(Path(executable).parent)}
    for name, value in values.items():
        _reg_set(UNINSTALL_KEY, name, value)
    for name in ('NoModify', 'NoRepair'):
        _reg_set(UNINSTALL_KEY, name, 1, winreg.REG_DWORD)
    if size_kb:
        _reg_set(UNINSTALL_KEY, 'EstimatedSize', int(size_kb), winreg.REG_DWORD)
    _reg_delete_key(OLD_UNINSTALL_KEY)  # moved to the new key; the old entry would show twice


def unregister_uninstall():
    if not WINDOWS:
        return
    for key in (UNINSTALL_KEY, OLD_UNINSTALL_KEY):
        _reg_delete_key(key)


def current_executable():
    """Path the OS should start: the .exe on Windows, the bundle's main binary on Mac."""
    return Path(sys.executable).resolve()


def promote_tray_icon(executable):
    """Windows 11 hides new tray icons under the ^ arrow. Show ours next to the clock once,
    unless the user already chose to hide it (IsPromoted=0 is left alone)."""
    if not WINDOWS:
        return False
    import winreg
    changed = False
    base = r'Control Panel\NotifyIconSettings'
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, base)
    except OSError:
        return False
    with root:
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
                    path = winreg.QueryValueEx(key, 'ExecutablePath')[0]
                    if str(path).lower() != str(executable).lower():
                        continue
                    try:
                        winreg.QueryValueEx(key, 'IsPromoted')
                        continue  # user (or we, earlier) already decided
                    except OSError:
                        winreg.SetValueEx(key, 'IsPromoted', 0, winreg.REG_DWORD, 1)
                        changed = True
            except OSError:
                continue
    return changed

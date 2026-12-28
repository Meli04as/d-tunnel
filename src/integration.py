"""Per-user OS integration: start at login, uninstall entry, Discord's own autostart.

Only per-user locations are touched (HKCU / ~/Library/LaunchAgents). Discord's own
autostart value is backed up before removal and restored on uninstall.
"""
import json
import ntpath
import plistlib
import re
import sys
from pathlib import Path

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

def _reg_get(key, name):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            return winreg.QueryValueEx(handle, name)[0]
    except FileNotFoundError:
        return None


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


# Without quotes a path with a space is ambiguous for Windows, so it does not count.
_COMMAND = re.compile(r'\s*(?:"([^"]+)"|([^\s"]+))(?=\s|$)(.*)', re.DOTALL)
_STARTS_DISCORD = re.compile(r'--processStart\s+"?Discord\.exe"?(?=\s|$)', re.IGNORECASE)


def _is_discord_autostart(value):
    """Discord's own Run value: a program in Discord's install folder, not just a text that mentions Discord.
    Until Dec 2026: "<root>\\Update.exe" --processStart Discord.exe
    Newer installs: "<root>\\Discord.exe" --processStart Discord.exe --process-start-args "--start-inactive"
    """
    match = _COMMAND.match(value) if isinstance(value, str) else None
    if not match or '%' in value:  # a value with variables could not be given back exactly: leave it alone
        return False
    same = lambda path: ntpath.normcase(ntpath.normpath(str(path)))
    program, root = same(match[1] or match[2]), str(discord_root())
    if program == same(ntpath.join(root, 'Discord.exe')):
        return True
    return program == same(ntpath.join(root, 'Update.exe')) and _STARTS_DISCORD.search(match[3]) is not None


def _is_saved_discord_autostart(value):
    """A value from our own backup file. Up to 0.5.3 the check before saving was looser: still give those back."""
    text = (value or '').lower() if isinstance(value, str) else ''
    return bool(text) and (_is_discord_autostart(value) or ('update.exe' in text and 'discord' in text))


# ---------- autostart ----------

def autostart_enabled():
    if WINDOWS:
        return _reg_get(RUN_KEY, OUR_RUN) is not None or _is_our_run(_reg_get(RUN_KEY, OLD_RUN))
    return agent_path().is_file() or agent_path(OLD_AGENT_LABEL).is_file()


def _remove_old_agent():
    """Mac: drop the pre-0.5.0 LaunchAgent, but only if the file really is ours."""
    path = agent_path(OLD_AGENT_LABEL)
    if path.is_file() and plistlib.loads(path.read_bytes()).get('Label') == OLD_AGENT_LABEL:
        path.unlink()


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


def suppress_discord_autostart():
    """Windows: Discord re-adds its Run value on each start; remove it again while ours is on."""
    if not WINDOWS or not autostart_enabled():
        return False
    value = _reg_get(RUN_KEY, DISCORD_RUN)
    if value is None or not _is_discord_autostart(value):
        return False
    backup = _backup_file()
    backup.parent.mkdir(parents=True, exist_ok=True)
    # Always the latest Discord value, so a restore matches Discord's current setting.
    backup.write_text(json.dumps({'name': DISCORD_RUN, 'value': value}), encoding='utf-8')
    return _reg_delete(RUN_KEY, DISCORD_RUN)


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
    if not _is_saved_discord_autostart(data.get('value')):
        return False
    current = _reg_get(RUN_KEY, DISCORD_RUN)
    if current is None:
        _reg_set(RUN_KEY, DISCORD_RUN, data['value'])  # raises -> backup kept for next try
    elif not _is_discord_autostart(current):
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

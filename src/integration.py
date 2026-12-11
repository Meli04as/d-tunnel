"""Per-user OS integration: start at login, uninstall entry, Discord's own autostart.

Only per-user locations are touched (HKCU / ~/Library/LaunchAgents). Discord's own
autostart value is backed up before removal and restored on uninstall.
"""
import json
import plistlib
import sys
from pathlib import Path

from platform_support import WINDOWS, state_root

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
UNINSTALL_KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\DiscordTunnelPilot'
OUR_RUN = 'DiscordTunnel'
DISCORD_RUN = 'Discord'
AGENT_LABEL = 'local.discordtunnel.pilot'


def _backup_file():
    return state_root() / 'discord-autostart-backup.json'


def agent_path():
    return Path.home() / 'Library/LaunchAgents' / (AGENT_LABEL + '.plist')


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


def _is_discord_autostart(value):
    text = (value or '').lower()
    return 'update.exe' in text and 'discord' in text


# ---------- autostart ----------

def autostart_enabled():
    if WINDOWS:
        return _reg_get(RUN_KEY, OUR_RUN) is not None
    return agent_path().is_file()


def enable_autostart(executable):
    """Start our app at login and take over Discord's own autostart (backed up)."""
    if WINDOWS:
        _reg_set(RUN_KEY, OUR_RUN, '"%s" --launch --autostart' % executable)
        suppress_discord_autostart()
        return
    path = agent_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps({
        'Label': AGENT_LABEL, 'ProgramArguments': [str(executable), '--launch', '--autostart'],
        'RunAtLoad': True, 'ProcessType': 'Interactive'}))


def disable_autostart():
    if WINDOWS:
        _reg_delete(RUN_KEY, OUR_RUN)
        restore_discord_autostart()
        return
    path = agent_path()
    if path.is_file():
        data = plistlib.loads(path.read_bytes())
        if data.get('Label') != AGENT_LABEL:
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
    if not _is_discord_autostart(data.get('value')):
        return False
    if _reg_get(RUN_KEY, DISCORD_RUN) is None:
        _reg_set(RUN_KEY, DISCORD_RUN, data['value'])  # raises -> backup kept for next try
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


def unregister_uninstall():
    if not WINDOWS:
        return
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except FileNotFoundError:
        pass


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

"""Only for a throw-away Windows (GitHub runner): D-Tunnel's code against the real, official Discord.

Not a unit test (the name keeps it out of discovery). It changes the registry and moves Discord's folder, so it
refuses to run anywhere else. Discord is installed by the workflow; nobody signs in.
"""
import os
import shutil
import subprocess
import sys
import time
import winreg
from pathlib import Path

if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
    sys.exit('Only on a GitHub-hosted runner.')

import discord_locator as locator
import integration
import platform_support as ps

USUAL = Path(os.environ['LOCALAPPDATA']) / 'Discord'
MOVED = Path('C:/Moved here/Discord')
PTB = Path(os.environ['LOCALAPPDATA']) / 'DiscordPTB'
RENAMED = Path('C:/Renamed PTB/Discord')
OUR_EXE = r'C:\synthetic\DTunnel\DTunnel.exe'
failures = []


def check(name, ok, detail=''):
    print('%s  %s  %s' % ('ok  ' if ok else 'FAIL', name, detail), flush=True)
    if not ok:
        failures.append(name)


def same(a, b):
    return os.path.normcase(str(a)) == os.path.normcase(str(b))


def search():
    locator._FOUND['root'], locator._NOTHING['until'] = None, 0
    start = time.monotonic()
    found = locator._search_windows()
    return found, '%s in %.1f s' % (found, time.monotonic() - start)


def set_text(key, name, value, kind=winreg.REG_SZ):
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as handle:
        winreg.SetValueEx(handle, name, 0, kind, value)


def end_discord():
    for name in ('Discord.exe', 'DiscordPTB.exe', 'Update.exe', 'updater_bootstrap.exe'):
        subprocess.run(['taskkill.exe', '/IM', name, '/T', '/F'], capture_output=True)
    time.sleep(3)


def sources():
    """Every place on its own: what it says, and whether that folder passes the check."""
    result = {}
    for kind, source in locator._sources():
        try:
            roots = [locator._clean_root(item) for item in source()]
        except Exception as error:
            roots = []
            print('      %s: %s' % (kind, type(error).__name__))
        for root in filter(None, roots):
            result.setdefault(kind, []).append((root, locator._verified(root)))
    return result


def round_trip(title):
    before = integration._reg_read(integration.RUN_KEY, 'Discord')
    integration.enable_autostart(OUR_EXE)
    gone = integration._reg_read(integration.RUN_KEY, 'Discord') == (None, None)
    integration.disable_autostart()
    after = integration._reg_read(integration.RUN_KEY, 'Discord')
    check(title + ': taken over', before[0] is not None and gone, before)
    check(title + ': given back with the same text and type', after == before, after)


def observe():
    """Does the started client carry our setting? And a measurement without a verdict: does it write its
    start-at-login entry again, and when?"""
    integration._reg_delete(integration.RUN_KEY, 'Discord')
    ps.launch_discord(USUAL, 9)  # a port nobody listens on
    start, seen, written, carried = time.monotonic(), None, None, False
    while time.monotonic() - start < 45:
        try:
            mains = ps._discord_mains(USUAL)
            kinds = sorted(ps._discord_kind(path) + (' tunnel' if line and ps.proxy_argument(9) in line else ' none')
                           for _, line, path in mains)
            # The starter carries it only as text for the client, so it does not count.
            carried = carried or any(line and ps.proxy_argument(9) in line and ps._discord_kind(path) != 'root'
                                     for _, line, path in mains)
        except Exception as error:
            kinds = [type(error).__name__]
        helpers = subprocess.run(['tasklist.exe', '/FO', 'CSV', '/NH'], capture_output=True, text=True).stdout.lower()
        kinds += [name for name in ('update.exe', 'updater_bootstrap.exe') if '"' + name + '"' in helpers]
        if kinds != seen:
            seen = kinds
            print('      %5.1f s  %s' % (time.monotonic() - start, ', '.join(kinds) or 'no Discord'), flush=True)
        if written is None and integration._reg_get(integration.RUN_KEY, 'Discord') is not None:
            written = time.monotonic() - start
            print('      %5.1f s  start-at-login entry is back' % written, flush=True)
        time.sleep(1)
    if written is None:
        print('      start-at-login entry not written within 45 s')
    check('the started client carries our setting', carried)


def main_pids(name):
    """Electron's helpers come and go by themselves, so only the main process says something."""
    rows = ps.powershell("@(Get-CimInstance Win32_Process -Filter \"Name='" + name + "'\" | "
                         'Select-Object ProcessId,CommandLine) | ConvertTo-Json -Compress') or []
    return {row['ProcessId'] for row in ([rows] if isinstance(rows, dict) else rows)
            if '--type=' not in (row['CommandLine'] or '')}


def quitting():
    control = subprocess.Popen(['cmd.exe', '/c', 'ping -n 120 ' + ps.LOOPBACK + ' >NUL'])
    subprocess.Popen([str(PTB / 'DiscordPTB.exe'), '--processStart', 'DiscordPTB.exe'])
    try:
        time.sleep(15)
        before = main_pids('DiscordPTB.exe')
        check('PTB runs before Discord is closed', bool(before))
        check('Discord runs before it is closed', ps.discord_running(USUAL))
        start = time.monotonic()
        closed = ps.quit_discord(USUAL)
        check('closing Discord succeeds', closed is True, '%.1f s' % (time.monotonic() - start))
        left = subprocess.run(['tasklist.exe', '/FO', 'CSV', '/NH'], capture_output=True, text=True).stdout.lower()
        check('no Discord.exe is left', '"discord.exe"' not in left)
        check('PTB survives', bool(before & main_pids('DiscordPTB.exe')))
        check('an unrelated process survives', control.poll() is None and '"ping.exe"' in left)
    finally:
        subprocess.run(['taskkill.exe', '/PID', str(control.pid), '/T', '/F'], capture_output=True)


def other_edition():
    check('PTB is installed', (PTB / 'DiscordPTB.exe').is_file())
    if not (PTB / 'DiscordPTB.exe').is_file():
        return
    set_text(locator.HANDLER_KEY, '', '"%s" --url -- "%%1"' % (PTB / 'DiscordPTB.exe'))  # what PTB itself writes
    check('PTB is refused', not locator._verified(str(PTB)))
    result, text = search()
    check('Discord is still found next to PTB', bool(result) and same(result[1], USUAL), text)
    # Under the normal name and with a valid signature only the product name can tell.
    RENAMED.mkdir(parents=True)
    shutil.copyfile(PTB / 'DiscordPTB.exe', RENAMED / 'Discord.exe')
    facts = locator._file_facts(str(RENAMED / 'Discord.exe'))
    check('renamed PTB still has the official signature', locator._official(facts), facts['product'])
    check('renamed PTB is refused', not locator._verified(str(RENAMED)))
    try:
        ps.discord_launcher(RENAMED)
        check('renamed PTB is never started', False)
    except RuntimeError as error:
        check('renamed PTB is never started', str(error) != ps.DISCORD_ABSENT)


def main():
    found = sources()
    for kind in ('uninstall entry', 'discord:// handler', 'Start menu shortcut', 'usual folder'):
        check('source: ' + kind, any(same(root, USUAL) and good for root, good in found.get(kind, [])), found.get(kind))
    result, text = search()
    check('search finds the installed Discord', bool(result) and same(result[1], USUAL), text)
    check('its starter passes the signature check', same(ps.discord_launcher(USUAL), USUAL / 'Discord.exe'))

    original = integration._reg_read(integration.RUN_KEY, 'Discord')
    round_trip('entry written by Discord')
    set_text(integration.RUN_KEY, 'Discord',
             r'"%LocalAppData%\Discord\Discord.exe" --processStart Discord.exe', winreg.REG_EXPAND_SZ)
    round_trip('entry with a variable')
    if original[0] is not None:
        set_text(integration.RUN_KEY, 'Discord', *original)

    print('--- start through a (dead) tunnel port')
    observe()
    running = sources().get('running process', [])
    check('source: running process', any(same(root, USUAL) and good for root, good in running), running)
    quitting()
    end_discord()  # whatever else could still hold the folder that is moved below
    other_edition()

    MOVED.parent.mkdir(parents=True)
    os.rename(USUAL, MOVED)
    set_text(locator.UNINSTALL_KEY, 'InstallLocation', str(MOVED))
    result, text = search()
    check('found in another folder', bool(result) and same(result[1], MOVED), text)
    set_text(locator.UNINSTALL_KEY, 'InstallLocation', r'C:\nowhere\Discord')
    result, text = search()
    check('nothing is found when no entry is right', result is None, text)
    check('then the usual, missing folder is the answer', same(locator.find_root(), USUAL) and not USUAL.exists())
    print('%d problem(s)' % len(failures))
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())

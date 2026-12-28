"""Platform operations. No system proxy, DNS, service, or account changes."""
import ctypes
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

WINDOWS = sys.platform == 'win32'
LOOPBACK = '127.0.0.1'


def run(args, timeout=8):
    return subprocess.run(args, capture_output=True, text=True, encoding='utf-8',
                          errors='replace', timeout=timeout,
                          creationflags=0x08000000 if WINDOWS else 0)


def powershell(script, timeout=8):
    result = run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                  '[Console]::OutputEncoding=[Text.UTF8Encoding]::new();'
                  "$ErrorActionPreference='Stop';" + script], timeout=timeout)
    if result.returncode:
        raise RuntimeError('Windows sorgusu tamamlanamadı.')
    try:
        return json.loads(result.stdout) if result.stdout.strip() else None
    except json.JSONDecodeError:
        raise RuntimeError('Windows sorgusu tamamlanamadı.') from None


def discord_root():
    """Folder (Windows) or app (Mac) of the official Discord; the usual place when none was found."""
    from discord_locator import find_root  # imported here: the locator uses this module
    return find_root()


STATE_NAME = 'DTunnel'
# Folder name used before 0.5.0. Still recognised (and migrated) for several versions.
OLD_STATE_NAME = 'DiscordTunnelPilot'


def state_root():
    if WINDOWS:
        return Path(os.environ['LOCALAPPDATA']) / STATE_NAME
    return Path.home() / 'Library/Application Support' / STATE_NAME


def bundled_byedpi():
    """ByeDPI shipped inside the frozen app (MIT, hufrea/byedpi), or None."""
    base = getattr(sys, '_MEIPASS', None)
    if not base:
        return None
    item = Path(base) / 'byedpi' / ('ciadpi.exe' if WINDOWS else 'ciadpi')
    return item if item.is_file() else None


def byedpi_path():
    bundled = bundled_byedpi()
    if bundled:
        return bundled.resolve()
    if WINDOWS:
        candidates = [Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / name /
                      'res/byedpi/ciadpi.exe' for name in ('SplitWire-Turkey', 'SplitWire')]
    else:
        candidates = []
        for parent in (Path('/Applications'), Path.home() / 'Applications'):
            app = parent / 'SplitWire-Turkey.app/Contents'
            for folder in (app / 'Resources', app / 'MacOS', app / 'Resources/byedpi', app / 'Resources/bin'):
                candidates += [folder / name for name in ('ciadpi', 'ciadpi-universal')]
    for item in candidates:
        if item.is_file():
            return item.resolve()
    raise RuntimeError('Tünel parçası (ByeDPI) bulunamadı. D-Tunnel kurulum dosyasını '
                       'yeniden indirip çalıştırın.')


DISCORD_TEAM_ID = '53Q6R32WPB'
_signed_bundles = {}  # bundle and its time stamp -> (official, when a "no" is checked again)


def mac_signed_discord(bundle, fresh=False):
    """True if bundle is official Discord (strict signature, Discord Inc. team, not PTB or Canary). Cached;
    a "no" only for a short time, it may have been read while the app was still being copied.
    fresh: check again now, as before every start (a changed file need not change the time stamp)."""
    try:
        key = (str(bundle), (bundle / 'Contents/_CodeSignature/CodeResources').stat().st_mtime_ns)
    except OSError:
        return False
    ok, until = _signed_bundles.get(key, (False, 0))
    if fresh or not ok and time.monotonic() >= until:
        ok = run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(bundle)], timeout=60).returncode == 0
        if ok:
            info = run(['/usr/bin/codesign', '-dv', str(bundle)], timeout=20)
            lines = (info.stdout + info.stderr).splitlines()
            ok = 'TeamIdentifier=' + DISCORD_TEAM_ID in lines and 'Identifier=com.hnc.Discord' in lines
        _signed_bundles[key] = ok, time.monotonic() + 30
    return ok


def mac_discord_bases(root):
    """/Applications/Discord.app is only a small launcher on macOS; after updates the real
    app runs from ~/Library/Application Support/discord/app-*/Discord.app."""
    bases = [root]
    updates = Path.home() / 'Library/Application Support/discord'
    try:
        candidates = sorted(updates.glob('app-*/Discord.app'))
    except OSError:  # listing may be denied (see mac_updated_bundle)
        candidates = []
    for bundle in candidates:
        if mac_signed_discord(bundle):
            bases.append(bundle)
    return bases


def mac_updated_bundle(item):
    """The self-updated official Discord that owns this process path, or None.

    Found from the process path, never by listing ~/Library/Application Support/discord:
    macOS refuses that listing (EPERM) to apps started from Finder/LaunchServices, so a
    glob there silently finds nothing (0.3.0 bug: running Discord was not recognised)."""
    updates = (Path.home() / 'Library/Application Support/discord').resolve()
    for parent in Path(item).parents:
        if parent.name == 'Discord.app':
            if parent.parent.name.startswith('app-') and parent.parent.parent == updates \
                    and mac_signed_discord(parent):
                return parent
            return None
    return None


VERSION_FOLDER = re.compile(r'(?:app|phoenix)-\d', re.IGNORECASE)


def owned_discord(root, path, name='Discord.exe'):
    """Whether this program belongs to the Discord in root. Windows: only the places Discord itself uses."""
    try:
        item = Path(path).resolve()
        bases = [root]
        if not WINDOWS:
            bases = mac_discord_bases(root)
            updated = mac_updated_bundle(item)
            if updated is not None:
                bases = bases + [updated]
        if not any(item.is_relative_to(base.resolve()) for base in bases):
            return False
        if WINDOWS:
            *folders, program = item.relative_to(root.resolve()).parts
            if program.lower() != name.lower():
                return False
            if folders:
                return len(folders) == 1 and program.lower() == 'discord.exe' and \
                    VERSION_FOLDER.match(folders[0]) is not None
            return program.lower() in ('discord.exe', 'update.exe')
        # Any program inside a verified Discord bundle counts (main app, helpers and the
        # updater_bootstrap that runs while Discord updates itself).
        return True
    except (ValueError, OSError, TypeError):
        return False


def _program_of(row):
    """Program path of a process row; Windows sometimes leaves it out of the query."""
    if row.get('ExecutablePath'):
        return row['ExecutablePath']
    from client_identity import process_path
    return process_path(row['ProcessId'])


def _is_discord_process(root, path, name):
    """One answer for "is it running" and "end it". Many apps have an "Update.exe": that one must prove itself."""
    from discord_locator import official_program  # imported here: the locator uses this module
    return owned_discord(root, path, name) and (name.lower() != 'update.exe' or official_program(path))


def discord_running(root):
    if WINDOWS:
        rows = powershell("@(Get-CimInstance Win32_Process -Filter \"Name='Discord.exe' OR "
                          "Name='Update.exe'\" | Select-Object Name,ExecutablePath,ProcessId)"
                          ' | ConvertTo-Json -Compress') or []
        if isinstance(rows, dict):
            rows = [rows]
        unknown = None
        for row in rows:  # one certain Discord is enough, whatever could not be read next to it
            try:
                path = _program_of(row)
                if path and _is_discord_process(root, path, row['Name']):
                    return True
                if not path and process_alive(row['ProcessId']):
                    raise RuntimeError('Uygulama kimliği okunamadı; çalışan uygulama korunuyor.')
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                unknown = error
        if unknown is not None:
            raise unknown
        return False
    result = run(['/usr/bin/pgrep', '-f', r'/Discord[.]app/Contents/'])
    if result.returncode not in (0, 1):
        raise RuntimeError('macOS süreç kimliği okunamadı.')
    for pid in result.stdout.split():
        if pid.isdigit():
            path = mac_process_path(int(pid))
            if path and owned_discord(root, path):
                return True
    return False


def process_alive(pid):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        # Invalid PID is genuinely absent; access denied remains unknown.
        if ctypes.get_last_error() == 87:
            return False
        raise RuntimeError('Süreç durumu okunamadı.')
    try:
        code = ctypes.c_uint32()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            raise RuntimeError('Süreç durumu okunamadı.')
        return code.value == 259
    finally:
        kernel.CloseHandle(handle)


def mac_process_path(pid):
    if not isinstance(pid, int) or pid <= 0:
        return None
    lib = ctypes.CDLL('/usr/lib/libproc.dylib')
    lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    lib.proc_pidpath.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(4096)
    return buffer.value.decode('utf-8') if lib.proc_pidpath(pid, buffer, len(buffer)) > 0 else None


def mac_connections():
    result = run(['/usr/sbin/lsof', '-nP', '-iTCP', '-sTCP:ESTABLISHED', '-Fpn'], timeout=2)
    if result.returncode not in (0, 1):
        raise RuntimeError('macOS bağlantı sahipliği okunamadı.')
    rows, pid = [], None
    for line in result.stdout.splitlines():
        if line.startswith('p') and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith('n') and pid:
            match = re.fullmatch(r'n(127\.0\.0\.1):(\d+)->(127\.0\.0\.1):(\d+)', line)
            if match:
                rows.append({'state': 5, 'local': (match[1], int(match[2])),
                             'remote': (match[3], int(match[4])), 'pid': pid})
    return rows


def listener_owned(port, pid):
    if WINDOWS:
        # Read-only native listener table, no service operations.
        from tcp_owner import bounded_lookup
        rows = bounded_lookup(port, timeout=1)
        return rows == [{'LocalAddress': '127.0.0.1', 'LocalPort': port, 'OwningProcess': pid}]
    result = run(['/usr/sbin/lsof', '-nP', '-a', '-p', str(pid), '-iTCP:' + str(port),
                  '-sTCP:LISTEN', '-Fpn'], timeout=2)
    lines = result.stdout.splitlines()
    return result.returncode == 0 and 'p' + str(pid) in lines and 'n127.0.0.1:' + str(port) in lines


def child_environment(source, port):
    env = {k: v for k, v in source.items()
           if k.upper() not in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY')}
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        env[key] = 'http://127.0.0.1:' + str(port)
    for key in ('ALL_PROXY', 'all_proxy'):
        env[key] = 'socks5://127.0.0.1:' + str(port)
    return env


def ensure_shortcut_available(target):
    result = powershell("$p=[IO.Path]::Combine([Environment]::GetFolderPath('Desktop'),'D-Tunnel.lnk');"
                        "if(Test-Path -LiteralPath $p){$s=(New-Object -ComObject WScript.Shell).CreateShortcut($p);"
                        "@{exists=$true;target=$s.TargetPath;arguments=$s.Arguments}|ConvertTo-Json -Compress}"
                        "else{@{exists=$false}|ConvertTo-Json -Compress}")
    if result.get('exists') and (Path(result.get('target', '')).resolve() != target.resolve()
                                 or result.get('arguments') != '--launch'):
        raise RuntimeError('Masaüstündeki D-Tunnel kısayolu başka bir programa ait; korunuyor.')


LAUNCH = {'dock_hidden': False, 'folder': None, 'dock_patch': False}  # experimental Mac option, off by default

DOCK_HIDE_JS = ("try{const {app}=require('electron');"
                "app.whenReady().then(()=>{try{if(app.dock)app.dock.hide();}catch(e){}});}catch(e){}\n")


def dock_hide_script():
    """Write our tiny Dock-hiding preload fresh (fixed content, owner-only) and return its path."""
    folder = Path(LAUNCH['folder'] or state_root())
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'dock-gizle.js'
    path.write_text(DOCK_HIDE_JS, encoding='utf-8')
    os.chmod(path, 0o600)
    return path


DOCK_ORIG = "module.exports = require('./core.asar');\n"  # exact 41-byte original (with newline)
DOCK_MARK = '/*discord-tunnel-dock*/'


def dock_state_file(folder):
    return Path(folder) / 'discord-dock.txt'


def dock_patch_text(folder):
    """Small preload placed in Discord's own (unsigned, per-version) core module loader.
    It reads 'hide'/'show' from our state file and follows changes live."""
    f = json.dumps(str(dock_state_file(folder)))
    return (DOCK_MARK + "try{const e=require('electron'),fs=require('fs');let q=0,m=null;const f=" + f + ";"
            "const st=()=>{try{return fs.readFileSync(f,'utf8').trim()}catch(x){return 'show'}};"
            "const ap=()=>{try{if(e.app.dock){st()==='hide'?e.app.dock.hide():e.app.dock.show()}}catch(x){}};"
            "e.app.on('before-quit',()=>{q=1});"
            "e.app.whenReady().then(()=>{ap();try{fs.watchFile(f,{interval:1000},ap)}catch(x){}});"
            "e.app.on('browser-window-created',(_,w)=>{if(!m){m=w;w.on('close',v=>{if(!q&&st()==='hide'){v.preventDefault();w.hide()}})}});"
            "e.app.on('second-instance',()=>{if(!m||m.isDestroyed())return;if(m.isMinimized())m.restore();m.show();m.focus()})"
            "}catch(x){}\n" + DOCK_ORIG)


def discord_core_loaders():
    base = Path.home() / 'Library/Application Support/discord'
    try:
        return sorted(base.glob('app-*/modules/discord_desktop_core-*/discord_desktop_core/index.js'))
    except OSError:
        return []


def discord_data_readable():
    """macOS protects other apps' data; without Full Disk Access a Finder-started app cannot list it."""
    try:
        os.listdir(Path.home() / 'Library/Application Support/discord')
        return True
    except PermissionError:
        return False
    except OSError:
        return True  # folder missing: nothing to protect, nothing to patch


def open_full_disk_access_settings():
    run(['/usr/bin/open', 'x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles'])


def apply_dock_patch(folder):
    """Patch only an untouched loader (exact original text). Returns how many were patched."""
    done = 0
    for path in discord_core_loaders():
        try:
            text = path.read_text(encoding='utf-8')
        except OSError:
            continue
        if text == DOCK_ORIG or text.startswith(DOCK_MARK):
            path.write_text(dock_patch_text(folder), encoding='utf-8')
            done += 1
    return done


def restore_dock_patch():
    """Put Discord's original loader back wherever our patch is present."""
    done = 0
    for path in discord_core_loaders():
        try:
            if path.read_text(encoding='utf-8').startswith(DOCK_MARK):
                path.write_text(DOCK_ORIG, encoding='utf-8')
                done += 1
        except OSError:
            continue
    return done


def set_dock_state(folder, hidden):
    path = dock_state_file(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('hide' if hidden else 'show', encoding='utf-8')


def running_distribution(root):
    """Windows: 'phoenix' while Discord's new 2.0 client runs (phoenix-<version> folder), else None."""
    if not WINDOWS:
        return None
    try:
        mains = discord_main_processes(root)
    except (OSError, RuntimeError, ValueError):
        return None
    for pid, _ in mains:
        from client_identity import process_path
        path = process_path(pid)
        if path and Path(path).parent.name.lower().startswith('phoenix-'):
            return 'phoenix'
    return None


DISCORD_ABSENT = ("Discord bu bilgisayarda bulunamadı. Discord'u discord.com adresinden kurup bir kez açın, "
                  "sonra D-Tunnel'ı yeniden açın. (Discord PTB ve Canary desteklenmiyor.)")


def discord_absent(root):
    if not WINDOWS:
        return not root.exists()
    from discord_locator import programs  # imported here: the locator uses this module
    return not programs(str(root))


def discord_launcher(root):
    """Windows: Discord's own starter. Since Dec 2026 its shortcuts run <root>/Discord.exe (a new launcher that
    picks the classic 1.0 app or the new 2.0 'phoenix' client); older installs only have Squirrel's Update.exe."""
    if discord_absent(root):
        raise RuntimeError(DISCORD_ABSENT)
    from discord_locator import verified_starter
    starter = verified_starter(str(root))  # the same check as in the search: signer and edition
    if starter is None:
        raise RuntimeError('Discord güncelleyicisinin resmî imzası doğrulanamadı.')
    return starter


def launch_discord(root, port, distribution=None):
    if WINDOWS:
        starter = discord_launcher(root)
        args = [str(starter)]
        if distribution == 'phoenix' and starter.name.lower() == 'discord.exe':
            # Discord had switched itself to the 2.0 client: start that one again, now through the tunnel.
            args.append('--distribution=phoenix')
        args += ['--processStart', 'Discord.exe', '--process-start-args', proxy_argument(port)]
    else:
        if not mac_signed_discord(root, fresh=True):
            if discord_absent(root):
                raise RuntimeError(DISCORD_ABSENT)
            raise RuntimeError('Discord uygulama imzası doğrulanamadı.')
        # 0.3.1: never exec the launcher as our own child. A child inherits the tunnel app as its "responsible"
        # process, and macOS then refuses it ~/Library/Application Support/discord (com.apple.macl): the launcher
        # thinks Discord is not installed and its updater stops at "Installation paused" without a single
        # connection. LaunchServices starts Discord as its own app; `open --env` hands over the proxy variables.
        env = child_environment({}, port)
        if LAUNCH['dock_hidden']:
            env['NODE_OPTIONS'] = '--require=' + str(dock_hide_script())
        args = ['/usr/bin/open', '-n', '-a', str(root)]
        for key in sorted(env):
            args += ['--env', key + '=' + env[key]]
        args += ['--args', proxy_argument(port)]
        return subprocess.Popen(args, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return subprocess.Popen(args, cwd=root, env=child_environment(os.environ, port),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=0x08000000 if WINDOWS else 0)


def proxy_argument(port):
    return '--proxy-server=socks5://'+LOOPBACK+':' + str(port)


def discord_main_processes(root):
    """Main (non-helper) official Discord processes as [(pid, command line or None)]."""
    return [(pid, line) for pid, line, _ in _discord_mains(root)]


def _discord_mains(root):
    """As above, with the program path."""
    found = []
    if WINDOWS:
        rows = powershell("@(Get-CimInstance Win32_Process -Filter \"Name='Discord.exe'\" | "
                          'Select-Object ExecutablePath,ProcessId,CommandLine) | ConvertTo-Json -Compress') or []
        if isinstance(rows, dict):
            rows = [rows]
        for row in rows:
            path, line = row.get('ExecutablePath'), row.get('CommandLine')
            if not path or not owned_discord(root, path):
                continue
            if line is not None and '--type=' in line:
                continue
            found.append((int(row['ProcessId']), line, path))
        return found
    result = run(['/usr/bin/pgrep', '-f', r'/Discord[.]app/Contents/MacOS/Discord'])
    if result.returncode not in (0, 1):
        raise RuntimeError('macOS süreç kimliği okunamadı.')
    for pid in result.stdout.split():
        if not pid.isdigit():
            continue
        path = mac_process_path(int(pid))
        if not path or Path(path).name != 'Discord' or not owned_discord(root, path):
            continue
        line = run(['/bin/ps', '-ww', '-o', 'command=', '-p', pid])
        found.append((int(pid), line.stdout.strip() if line.returncode == 0 else None, path))
    return found


# What the last discord_proxied() saw, for the log: kinds and switch names only, no paths, pids or values.
SEEN = {'text': ''}
_SWITCHES = ('--url', '--processStart', '--process-start-args', '--distribution', '--start-minimized',
             '--squirrel-firstrun')


def _discord_kind(path):
    """'app' / 'phoenix': the client itself (per-version folder). 'root': the starter next to those folders."""
    for part in reversed(re.split(r'[\\/]+', str(path))[:-1]):
        if part.lower().startswith(('app-', 'phoenix-')):
            return part.lower().split('-')[0]
    return 'root'


def discord_proxied(root, port):
    """True: Discord uses our tunnel. False: it certainly runs without it. None: absent or uncertain.

    Up to 0.5.3 every main process had to carry our setting, so a second Discord.exe next to the tunnelled one
    (Discord's starter, or a copy that hands over to the running one) looked like "Discord without tunnel".
    The starter is not a client, and a tunnelled client next to another one is uncertain, not "without"."""
    SEEN['text'] = 'unreadable'  # stays so when the query fails
    mains = [(_discord_kind(path), line) for _, line, path in _discord_mains(root)]
    states = []
    for kind, line in mains:
        state = ('unreadable' if line is None else 'tunnel' if re.search(re.escape(proxy_argument(port)) + r'(?!\d)', line)
                 else 'other-port' if '--proxy-server=' in line else 'none')
        states.append((kind, state, ''.join(' ' + name for name in _SWITCHES if line and name in line)))
    clients = [state for kind, state, _ in states if kind != 'root']
    if not clients and not WINDOWS:  # a Mac Discord that never updated itself runs from /Applications
        clients = [state for _, state, _ in states]
    SEEN['text'] = ', '.join(sorted(kind + ':' + state + switches for kind, state, switches in states)) or 'no client'
    if not clients or 'unreadable' in clients or ('tunnel' in clients and len(set(clients)) > 1):
        return None
    return clients[0] == 'tunnel'


def _end_discord_windows(root):
    """End every process of this Discord by its own number, main ones first. Never the whole process tree (/T):
    a browser that Discord opened from a link belongs to that tree too."""
    rows = powershell("@(Get-CimInstance Win32_Process -Filter \"Name='Discord.exe' OR Name='Update.exe'\" | "
                      'Select-Object Name,ExecutablePath,ProcessId,CommandLine) | ConvertTo-Json -Compress') or []
    found = []
    for row in [rows] if isinstance(rows, dict) else rows:
        path = _program_of(row)
        try:
            if path and _is_discord_process(root, path, row['Name']):
                found.append(row)
        except Exception:  # an updater without an answer is not proven to be Discord's
            continue
    rows = found
    rows.sort(key=lambda row: '--type=' in (row.get('CommandLine') or ''))
    if rows:
        run(['taskkill.exe', '/F'] + [part for row in rows for part in ('/PID', str(row['ProcessId']))], timeout=10)


def quit_discord(root, timeout=20):
    """Close only verified official Discord. Mac: normal Quit; Windows: end its own processes."""
    if headless():
        raise RuntimeError('Test modunda gerçek Discord kapatılmaz.')
    if WINDOWS:
        _end_discord_windows(root)
    else:
        run(['/usr/bin/osascript', '-e', 'tell application id "com.hnc.Discord" to quit'], timeout=15)
    end = time.monotonic() + timeout
    swept = False
    while time.monotonic() < end:
        try:
            if not discord_running(root):
                return True
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            pass  # unknown is not "closed": ask again until the time is up, Discord may already be gone
        if not swept and time.monotonic() > end - timeout / 2:
            swept = True
            if WINDOWS:  # one that was just being started when the list was read
                try:
                    _end_discord_windows(root)
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    pass
                continue
            # A Discord started without the tunnel can leave its own updater (separate process and window,
            # not covered by "Quit") hanging on an unreachable update server; end that one as well.
            for pid in mac_updater_pids(root):
                run(['/bin/kill', '-TERM', str(pid)], timeout=5)
        time.sleep(.5)
    return False


def mac_updater_pids(root):
    """Official, signed Discord updater_bootstrap processes (Mac). Never matches anything else."""
    result = run(['/usr/bin/pgrep', '-f', r'/Discord[.]app/Contents/Helpers/updater_bootstrap'])
    found = []
    for pid in result.stdout.split() if result.returncode == 0 else []:
        path = mac_process_path(int(pid)) if pid.isdigit() else None
        if path and Path(path).name == 'updater_bootstrap' and owned_discord(root, path):
            found.append(int(pid))
    return found


def headless():
    """Tests and CI set DT_HEADLESS=1: never open a window on the user's screen."""
    return os.environ.get('DT_HEADLESS') == '1'


TUNNEL_DOMAINS = ('discord.com', 'discord.gg', 'discordapp.com', 'discordapp.net', 'discord.media',
                  'discordsays.com', 'hcaptcha.com')


GECKO = ('firefox', 'librewolf', 'waterfox', 'zen', 'floorp', 'mullvadbrowser')
UNSUPPORTED = ('safari', 'iexplore', 'tor')


def _browser_kind(path):
    stem = Path(path).stem.lower()
    if any(x in stem for x in UNSUPPORTED):
        return None
    return 'gecko' if any(x in stem for x in GECKO) else 'chromium'


def _registered_browsers_windows():
    """Every browser Windows knows about (Settings > Default apps list), from the registry."""
    import winreg
    found = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for base in (r'Software\Clients\StartMenuInternet', r'Software\WOW6432Node\Clients\StartMenuInternet'):
            try:
                root = winreg.OpenKey(hive, base)
            except OSError:
                continue
            with root:
                i = 0
                while True:
                    try:
                        key = winreg.EnumKey(root, i)
                    except OSError:
                        break
                    i += 1
                    try:
                        with winreg.OpenKey(root, key) as k:
                            name = winreg.QueryValueEx(k, '')[0] or key
                        with winreg.OpenKey(root, key + r'\shell\open\command') as k:
                            cmd = winreg.QueryValueEx(k, '')[0]
                    except OSError:
                        continue
                    exe = cmd.split('"')[1] if cmd.startswith('"') else cmd.split(' ')[0]
                    found.append((str(name), Path(exe)))
    # The user's default browser first.
    try:
        key = r'Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice'
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            prog = winreg.QueryValueEx(k, 'ProgId')[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog + r'\shell\open\command') as k:
            cmd = winreg.QueryValueEx(k, '')[0]
        exe = Path(cmd.split('"')[1] if cmd.startswith('"') else cmd.split(' ')[0])
        found.sort(key=lambda item: 0 if str(item[1]).lower() == str(exe).lower() else 1)
    except OSError:
        pass
    return found


MAC_BROWSER_IDS = ('com.google.chrome', 'com.microsoft.edgemac', 'com.brave.browser', 'com.operasoftware.',
                   'com.vivaldi.vivaldi', 'org.mozilla.', 'org.chromium.chromium', 'app.zen-browser.',
                   'ru.yandex.desktop.yandex-browser', 'io.gitlab.librewolf', 'net.waterfox.', 'one.ablaze.floorp')


def _registered_browsers_mac():
    """Real web browsers among the apps macOS can open links with; the system default comes first.
    Apps that only register https for sign-in (chat/AI/dev apps, Chrome for Testing) are skipped."""
    from AppKit import NSWorkspace
    from Foundation import NSURL, NSBundle
    ws, link = NSWorkspace.sharedWorkspace(), NSURL.URLWithString_('https://discord.com')
    default = ws.URLForApplicationToOpenURL_(link)
    urls = list(ws.URLsForApplicationsToOpenURL_(link))
    if default is not None:
        urls = [default] + [u for u in urls if str(u.path()) != str(default.path())]
    found = []
    for url in urls:
        bundle = NSBundle.bundleWithURL_(url)
        if bundle is None or bundle.executablePath() is None:
            continue
        ident = str(bundle.bundleIdentifier() or '').lower()
        if 'fortesting' in ident.replace('.', '') or not ident.startswith(MAC_BROWSER_IDS):
            continue
        name = bundle.objectForInfoDictionaryKey_('CFBundleDisplayName') or \
            bundle.objectForInfoDictionaryKey_('CFBundleName') or Path(str(url.path())).stem
        found.append((str(name), Path(str(bundle.executablePath()))))
    return found


def installed_browsers():
    """[(name, path)] of this user's own browsers that can get a tunnel profile (Safari cannot)."""
    try:
        found = _registered_browsers_windows() if WINDOWS else _registered_browsers_mac()
    except Exception:
        found = []
    result, seen = [], set()
    for name, path in found:
        clean = name.replace('Microsoft ', '').replace('Google ', '').strip()
        if clean.lower() in seen or not path.is_file() or _browser_kind(path) is None:
            continue
        result.append((clean, path)); seen.add(clean.lower())
    return result


def tunnel_pac(port):
    cond = '||'.join("dnsDomainIs(host,'%s')||host=='%s'" % ('.' + d, d) for d in TUNNEL_DOMAINS)
    return ('function FindProxyForURL(url,host){if(%s)return "SOCKS5 %s:%d";return "DIRECT";}'
            % (cond, LOOPBACK, port))


def open_tunnel_browser(port, folder, url='https://discord.com/login', choice=None, everything=False):
    """Separate browser window with its own profile: only Discord/hCaptcha go through the tunnel."""
    import base64
    browsers = installed_browsers()
    if not browsers:
        raise RuntimeError('Bilgisayarda tünelle açılabilen bir tarayıcı bulunamadı (Safari desteklenmiyor). '
                           'Chrome, Edge, Brave, Opera, Firefox gibi bir tarayıcı kurun.')
    name, path = next(((n, p) for n, p in browsers if n == choice), browsers[0])
    pac = ('function FindProxyForURL(url,host){return "SOCKS5 %s:%d";}' % (LOOPBACK, port)) if everything \
        else tunnel_pac(port)
    pac_url = 'data:application/x-ns-proxy-autoconfig;base64,' + base64.b64encode(pac.encode()).decode()
    profile = general_profile(folder, name) if everything else Path(folder) / 'tarayici-profili' / name.replace(' ', '-')
    profile.mkdir(parents=True, exist_ok=True)
    if _browser_kind(path) == 'gecko':
        (profile / 'user.js').write_text(
            'user_pref("network.proxy.type", 2);\n'
            'user_pref("network.proxy.autoconfig_url", "%s");\n'
            'user_pref("browser.shell.checkDefaultBrowser", false);\n' % pac_url, encoding='utf-8')
        args = [str(path), '-profile', str(profile), '-no-remote', url]
    else:
        args = [str(path), '--user-data-dir=' + str(profile), '--proxy-pac-url=' + pac_url,
                '--no-first-run', '--new-window', url]
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return name


def general_profile(folder, name):
    return Path(folder) / 'tarayici-profili' / (name.replace(' ', '-') + '-genel')


def close_general_browsers(folder):
    """Close only the browser windows we opened with the general-tunnel profile."""
    marker = str(Path(folder) / 'tarayici-profili')
    if WINDOWS:
        rows = powershell("@(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*-genel*' } | "
                          "Select-Object ProcessId,CommandLine) | ConvertTo-Json -Compress") or []
        if isinstance(rows, dict):
            rows = [rows]
        for row in rows:
            if marker in (row.get('CommandLine') or ''):
                run(['taskkill.exe', '/PID', str(row['ProcessId']), '/T', '/F'], timeout=10)
    else:
        run(['/usr/bin/pkill', '-f', marker + '/.*-genel'])


def _discord_windows(root):
    """Visible top-level windows of the official Discord (Windows)."""
    import ctypes.wintypes as wt
    pids = {pid for pid, _ in discord_main_processes(root)}
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        pid = wt.DWORD(); user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.GetWindowTextLengthW(hwnd) > 0:
            cls = ctypes.create_unicode_buffer(64); user32.GetClassNameW(hwnd, cls, 64)
            title = ctypes.create_unicode_buffer(256); user32.GetWindowTextW(hwnd, title, 256)
            # Only Discord's own app window, never its helper windows (DDE, IME).
            if cls.value == 'Chrome_WidgetWin_1' and title.value.endswith('Discord'):
                found.append(hwnd)
        return True
    user32.EnumWindows(cb, 0)
    return found


def show_discord(root, port=None):
    if not WINDOWS and LAUNCH.get('dock_patch') and port:
        args = ['/usr/bin/open', '-n', '-a', str(root), '--args', proxy_argument(port)]
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    return _show_discord_plain(root)


def _show_discord_plain(root):
    if WINDOWS:
        for hwnd in _discord_windows(root):
            ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            ctypes.windll.user32.SetForegroundWindow(hwnd)
        return
    from AppKit import NSRunningApplication, NSApplicationActivateAllWindows
    for a in NSRunningApplication.runningApplicationsWithBundleIdentifier_('com.hnc.Discord'):
        a.unhide(); a.activateWithOptions_(NSApplicationActivateAllWindows)


def hide_discord(root):
    if WINDOWS:
        for hwnd in _discord_windows(root):
            ctypes.windll.user32.ShowWindow(hwnd, 0)  # SW_HIDE (Discord keeps running in the tray)
        return
    from AppKit import NSRunningApplication
    for a in NSRunningApplication.runningApplicationsWithBundleIdentifier_('com.hnc.Discord'):
        a.hide()


def clipboard_text():
    if WINDOWS:
        result = run(['powershell.exe', '-NoProfile', '-Command', 'Get-Clipboard -Raw'])
    else:
        result = run(['/usr/bin/pbpaste'])
    return (result.stdout or '').strip()


def ask(message, title='D-Tunnel'):
    """Yes/No question. Returns True only for an explicit yes."""
    if headless():
        return False
    if assume_yes():
        return True
    if WINDOWS:
        return ctypes.windll.user32.MessageBoxW(None, message, title, 0x4 | 0x20 | 0x40000) == 6
    script = ('on run argv\ndisplay dialog (item 1 of argv) with title (item 2 of argv) '
              'buttons {"Hayır", "Evet"} default button "Evet"\nend run')
    result = run(['/usr/bin/osascript', '-e', script, message, title], timeout=600)
    return result.returncode == 0 and 'Evet' in result.stdout


def open_url(url):
    if WINDOWS:
        os.startfile(url)
    else:
        run(['/usr/bin/open', url])


def reveal(path):
    if WINDOWS:
        subprocess.Popen(['explorer.exe', '/select,', str(path)])
    else:
        run(['/usr/bin/open', '-R', str(path)])


def desktop_dir():
    if WINDOWS:
        result = powershell("[Environment]::GetFolderPath('Desktop') | ConvertTo-Json -Compress")
        return Path(result)
    return Path.home() / 'Desktop'


def assume_yes():
    """--yes: unattended install/uninstall. Every question is answered yes, no windows."""
    return os.environ.get('DT_ASSUME_YES') == '1'


def show(message, error=False):
    if headless() or assume_yes():
        if sys.stderr is not None:  # windowed exe has no console stream
            sys.stderr.write(('ERROR: ' if error else '') + message + '\n')
        return
    if WINDOWS:
        ctypes.windll.user32.MessageBoxW(None, message, 'D-Tunnel', (0x10 if error else 0x40) | 0x40000)
    else:
        # Message is an argument, never interpolated into AppleScript source.
        script = 'on run argv\ndisplay alert "D-Tunnel" message (item 1 of argv)\nend run'
        run(['/usr/bin/osascript', '-e', script, message], timeout=600)

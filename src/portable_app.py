"""D-Tunnel. Own processes only; no system proxy/DNS/service writes.

Per-user integration (opt-in start at login, uninstall entry, status icon) lives in
integration.py / tray.py; Discord itself is only closed after the user agrees (or at
its own autostart) and is always relaunched through its official, signature-checked launcher.
"""
import asyncio
import contextvars
import json
import os
import plistlib
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import time
import tempfile
import threading
from pathlib import Path

import bridge
import error_report
import helper_guard
from bridge import Bridge
from client_identity import valid_https_destination, verified_discord_connection
from endpoint_policy import allowed_target
from tls_trust import bundled_cafile, trusted_context
from platform_support import (LOOPBACK, WINDOWS, ask, bundled_byedpi, byedpi_path, child_environment,
                              desktop_dir, DISCORD_ABSENT, discord_absent, discord_proxied, discord_root, discord_running,
                              launch_discord,
                              listener_owned, installed_browsers, running_distribution, show_discord, hide_discord, LAUNCH, discord_data_readable, open_full_disk_access_settings, apply_dock_patch, restore_dock_patch, set_dock_state, clipboard_text, close_general_browsers, open_tunnel_browser, open_url, powershell, quit_discord, reveal, show, state_root, OLD_STATE_NAME, SEEN)
from integration import (promote_tray_icon, autostart_enabled, disable_autostart, enable_autostart, register_uninstall,
                         suppress_discord_autostart, unregister_uninstall)
from report import build_report, log, redact, setup_logging
import tray as tray_module
import updater
from tray import Tray

VERSION = '0.5.4'
clock = time.monotonic
PRESETS = [('-s', '2', '--tlsrec', '1+s'),
           ('--split', '1', '--disorder', '3+s', '--mod-http=h,d', '--auto=torst', '--tlsrec', '1+s')]


class SingleInstance:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open('a+b')
        self.file.seek(0, 2)
        if self.file.tell() == 0:
            self.file.write(b'0')
            self.file.flush()
        self.file.seek(0)
        try:
            if WINDOWS:
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise RuntimeError('D-Tunnel zaten çalışıyor.') from None
        return self

    def __exit__(self, *args):
        if WINDOWS:
            import msvcrt
            self.file.seek(0)
            msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
        self.file.close()


class OwnedBridge(Bridge):
    def __init__(self):
        super().__init__()
        self.peer = contextvars.ContextVar('discord_tunnel_client', default=None)
        self.connected = 0
        self.external = 0
        self.rejected = 0

    async def handle(self, reader, writer):
        token = self.peer.set(writer)
        try:
            await super().handle(reader, writer)
        finally:
            self.peer.reset(token)

    async def connect(self, host, port):
        if not allowed_target(host, port):
            writer, trusted = self.peer.get(), False
            if writer is not None and valid_https_destination(host, port):
                try:
                    trusted = await asyncio.wait_for(asyncio.to_thread(
                        verified_discord_connection, writer.get_extra_info('peername'),
                        writer.get_extra_info('sockname')), 3 if not WINDOWS else 1)
                except (OSError, RuntimeError, asyncio.TimeoutError):
                    trusted = False
            if not trusted:
                self.rejected += 1
                raise ValueError('Unverified external client')
            self.external += 1
        result = await super().connect(host, port)
        self.connected += 1
        return result


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


GUARDS = {}  # helper process -> its guard (ends the helper if this app dies without cleaning up)


def stop_owned(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=3)
    guard = GUARDS.pop(child, None)
    if guard is not None:
        _quiet(guard.release)


def stop_orphan_helpers(binary):
    """macOS: helpers left behind when an older version was ended from outside (up to 0.5.3)."""
    count = helper_guard.stop_orphans(binary, state_root() / 'onceki-surumler.noindex', PRESETS)
    if count:
        log.info('stopped %d leftover tunnel helper(s) of an app that is gone', count)


async def start_owned_upstream(binary, preset):
    port = free_port()
    child = subprocess.Popen([str(binary), '-i', '127.0.0.1', '-p', str(port), *preset],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=0x08000000 if WINDOWS else 0)
    guard = _quiet(helper_guard.attach, child, binary)  # without it the tunnel still works
    if guard is not None:
        GUARDS[child] = guard
    try:
        for _ in range(20):
            if child.poll() is not None:
                raise RuntimeError('ByeDPI başlatılamadı.')
            if await asyncio.to_thread(listener_owned, port, child.pid):
                return child, port
            await asyncio.sleep(.15)
        raise RuntimeError('Yardımcı bağlantının sahibi doğrulanamadı.')
    except BaseException:
        stop_owned(child)
        raise


HELPER = {'starts': True}  # did the helper start at the last try? If not, waiting for the internet is not the point


async def find_working_upstream(binary, first=0, quiet=False):
    """Try connection methods; return (helper, port, index) or None, without changing the active port."""
    HELPER['starts'] = False
    order = [first] + [i for i in range(len(PRESETS)) if i != first]
    for index in order:
        upstream, ok = None, False
        try:
            upstream, port = await start_owned_upstream(binary, PRESETS[index])
            answered = await test_transport(port)
            alive = upstream.poll() is None
            HELPER['starts'] |= alive
            ok = bool(answered) and alive
            if ok:
                log.info('transport ok with preset %d', index)
                return upstream, port, index
            if not quiet:
                log.info('preset %d failed: no answer', index)
        except Exception as error:  # a captive portal or odd reply must never end the tunnel
            if upstream is not None and upstream.poll() is None:
                HELPER['starts'] = True
            if not quiet:
                log.info('preset %d failed: %s', index, type(error).__name__)
        finally:
            if not ok and upstream is not None:
                stop_owned(upstream)
    return None


async def test_transport(upstream_port=None):
    # Read-only public endpoint; no login, account, cookie or user data.
    connection = Bridge(upstream_port=upstream_port)
    writer = None
    try:
        async with asyncio.timeout(20):
            reader, writer = await connection.connect('updates.discord.com', 443)
            await writer.start_tls(trusted_context(), server_hostname='updates.discord.com')
            writer.write(b'HEAD / HTTP/1.1\r\nHost: updates.discord.com\r\nConnection: close\r\n\r\n')
            await writer.drain()
            return (await reader.readline()).startswith(b'HTTP/')
    finally:
        if writer is not None:
            writer.close()
        await connection.close()


def status_write(folder, state, **fields):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / 'status.json'
    temp = folder / 'status.tmp'
    temp.write_text(json.dumps(dict(version=VERSION, state=state, **fields), indent=2), encoding='utf-8')
    temp.replace(target)


CURRENT = {'port': None, 'loop': None, 'root': None}  # while the tunnel runs: its port, loop and Discord


def session_discord():
    """The Discord this tunnel was started for; a new search could name another copy in the meantime."""
    return CURRENT['root'] or discord_root()


SETTINGS_LOCK = threading.Lock()
DIRECT_READS = 5  # certain readings in a row (about half a minute) before Discord counts as untunnelled
REASK = threading.Event()  # icon clicked again: the "Discord without tunnel" question may come back
FULL_DISK_HELP = ("Sistem Ayarları > Gizlilik ve Güvenlik > Tam Disk Erişimi'ni açın. Listede D-Tunnel zaten "
                  "varsa anahtarını açıp kapatmak yetmez (eski sürüme aittir): D-Tunnel'ı seçip - ile silin, "
                  "sonra + ile Uygulamalar'dan yeniden ekleyin. Bir güncellemeden sonra izin düşerse aynısını yapın. "
                  "Ardından D-Tunnel'ı kapatıp yeniden açın.\n\nAyarlar sayfası açılsın mı?")
UNTUNNELED_STATUS = 'Discord tünelsiz açık (düzeltmek için Tüneli durdur, sonra Tüneli başlat)'
UNTUNNELED_QUESTION = ("Discord tünelsiz açıldı (büyük ihtimalle kendini güncelleyip yeniden başlattı). "
                       "Tünelsiz Discord bağlanamayabilir.\n\n"
                       "Discord'u tünelle yeniden açayım mı?\n\n"
                       "Sesli görüşmedeysen birkaç saniye kesilir. İstersen 'Hayır' de; sonra D-Tunnel "
                       "simgesine yeniden basınca tekrar sorarım.")


# The clock also counts the time the computer sleeps (Windows: QueryPerformanceCounter). One pass of the watch
# loop therefore adds at most this much to a wait that ends the tunnel: a little more than a slow pass takes, so
# "Discord closed" (20 s) needs at least 3 readings in a row.
MAX_STEP = 10

WAITING_STATUS = 'Bağlantı bekleniyor; internet gelince kendiliğinden açılır'
HELPER_STATUS = 'Tünel parçası başlatılamıyor (virüs koruması engelliyor olabilir); yeniden denenecek'
RETRY_PAUSES = (5, 10, 20, 30, 60)  # seconds between tries without a connection; the last one repeats
STOP_POLL = 1  # a running try looks this often (seconds) whether the user stopped
LONG_WAIT = 60  # after a longer wait an open Discord may already be in use (voice call)
CLOSED_AFTER = 20  # Discord must be away this long before it counts as closed ...
CLOSED_AFTER_EARLY, EARLY = 90, 180  # ... and longer if it went away early: it updates itself and comes back
HEALTH_CHECK, HEALTH_RETRY = 300, 30  # connection check; sooner after a failed one, to notice that it is back
UNREADABLE_LONG, SLOW_READ = 60, 10  # unreadable for longer than this: read only this often


def ask_in_background(message):
    """Ask without pausing the tunnel loop; the answer appears as box['yes']."""
    box = {}

    def run_question():
        box['yes'] = bool(_quiet(ask, message))
    threading.Thread(target=run_question, daemon=True).start()
    return box


REQUEST_KINDS = ('kapat', 'ac')  # 'kapat' (uninstall) wins over 'ac' (icon clicked again)


def send_request(folder, what):
    """One file per kind, created by rename: never half-written, never overwritten by another kind."""
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / ('istek-' + what + '.' + str(os.getpid()) + '.tmp')
    temp.write_text(what, encoding='utf-8')
    os.replace(temp, folder / ('istek-' + what + '.txt'))


def take_request(folder, since=None):
    """Claim a waiting request (rename first, so it is handled once). Requests older than `since` are dropped."""
    for kind in REQUEST_KINDS:
        path = folder / ('istek-' + kind + '.txt')
        claimed = folder / ('istek-' + kind + '.alindi')
        try:
            os.replace(path, claimed)
        except OSError:
            continue
        try:
            stale = since is not None and claimed.stat().st_mtime < since
            claimed.unlink()
        except OSError:
            stale = False
        if not stale:
            return kind
    return None


def app_running(folder):
    try:
        with SingleInstance(folder / 'app.lock'):
            return False
    except RuntimeError:
        return True


def wait_until(check, seconds):
    end = clock() + seconds
    while clock() < end:
        if check():
            return True
        time.sleep(1)
    return check()


def stop_other_copies(folder):
    """Windows, uninstall fallback for an older copy that ignores requests: end only our own exe."""
    targets = {str(folder / name).lower() for name in (EXE_NAME, OLD_EXE_NAME)}
    mine = {os.getpid(), os.getppid()}
    rows = powershell("@(Get-CimInstance Win32_Process -Filter \"Name='" + EXE_NAME + "' OR Name='" + OLD_EXE_NAME + "'\" | "
                      'Select-Object ExecutablePath,ProcessId) | ConvertTo-Json -Compress') or []
    if isinstance(rows, dict):
        rows = [rows]
    for row in rows:
        pid = int(row.get('ProcessId') or 0)
        if (row.get('ExecutablePath') or '').lower() in targets and pid and pid not in mine:
            log.info('uninstall: ending an older running copy')
            subprocess.run(['taskkill.exe', '/PID', str(pid), '/T', '/F'], capture_output=True,
                           timeout=10, creationflags=0x08000000)
GENERAL = {'server': None, 'bridge': None}  # optional all-sites listener for the general tunnel browser


class GeneralBridge(Bridge):
    """All public web sites (ports 80/443 only) for the general tunnel browser. Local and private
    addresses stay blocked by the resolver; Discord's own listener keeps its narrow policy."""
    async def connect(self, host, port):
        if port not in (80, 443):
            raise ValueError('Only web ports')
        return await super().connect(host, port)


async def start_general():
    if GENERAL['server'] is None:
        bridge_ = GeneralBridge()
        GENERAL['server'] = await asyncio.start_server(bridge_.handle, LOOPBACK, 0, limit=16384)
        GENERAL['bridge'] = bridge_
        log.info('general browser tunnel on')
    return GENERAL['server'].sockets[0].getsockname()[1]


async def stop_general():
    server, bridge_ = GENERAL['server'], GENERAL['bridge']
    GENERAL['server'] = GENERAL['bridge'] = None
    for step in ((server.close(), server.wait_closed()) if server else ()) + ((bridge_.close(),) if bridge_ else ()):
        if asyncio.iscoroutine(step):
            try:
                await asyncio.wait_for(step, 3)
            except (asyncio.TimeoutError, TimeoutError):
                pass
    if server or bridge_:
        log.info('general browser tunnel off')


async def unless_stopped(coro, stopped):
    """Result of `coro`; None if the user stops first (it is cancelled then and cleans up after itself)."""
    task = asyncio.ensure_future(coro)
    try:
        while not task.done() and not stopped():
            await asyncio.wait({task}, timeout=STOP_POLL)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
    # It may have finished just before the cancel: its helper must reach the caller then.
    return None if task.cancelled() else task.result()


async def pause(seconds, stopped):
    for _ in range(seconds):
        if stopped():
            return
        await asyncio.sleep(1)


def retry_pause(failed):
    return RETRY_PAUSES[min(failed, len(RETRY_PAUSES) - 1)]


async def wait_for_upstream(binary, note, stopped):
    """Try until a connection method works or the user stops."""
    failed = 0
    while not stopped():
        candidate = await unless_stopped(find_working_upstream(binary, quiet=bool(failed)), stopped)
        if candidate is not None:
            return candidate
        if stopped():
            break
        if not failed:
            log.info('no connection; waiting for it')
        note('starting', WAITING_STATUS if HELPER['starts'] else HELPER_STATUS)
        await pause(retry_pause(failed), stopped)
        failed += 1


class DiscordRead:
    def __init__(self):
        self.since = None
        self.read_at = 0

    async def read(self, root, now):
        try:
            alive = await asyncio.to_thread(discord_running, root)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            if self.since is None:
                self.since = now
                log.info('Discord state unreadable (%s); trying again', type(error).__name__)
            if now - self.since >= UNREADABLE_LONG:
                if not self.read_at:
                    log.info('Discord state still unreadable; keeping the tunnel, reading less often')
                self.read_at = now + SLOW_READ
            return None
        self.since, self.read_at = None, 0
        return alive


async def discord_open_now(root, stopped):
    """A certain answer: an unreadable state is neither "open" nor "closed". None if the user stops first."""
    reading = DiscordRead()
    while not stopped():
        opened = await unless_stopped(reading.read(root, clock()), stopped)
        if opened is not None or stopped():
            return opened
        delay = max(0, round(reading.read_at - clock())) if reading.read_at else 2
        await pause(delay, stopped)


class WatchConnection:
    """The watch loop owns one check or replacement task, and only publishes a proven helper."""

    def __init__(self, binary, upstream, method, now):
        self.binary, self.upstream, self.method = binary, upstream, method
        self.task, self.trying = None, False
        self.replace = False  # the last check failed again: look for another helper now
        self.next_at, self.failures, self.attempts = now + HEALTH_CHECK, 0, 0
        self.restarts = []
        self.helper_status, self.last_status = WAITING_STATUS, None

    def note(self, note, tunnelled):
        if self.upstream is None:
            status = ('starting', self.helper_status)
        elif self.failures:
            status = ('error', 'Tünel şu an bağlanamıyor (internet kesik olabilir)')
        elif tunnelled:
            status = ('running', 'Açık — Discord tünelle çalışıyor')
        else:
            status = ('error', UNTUNNELED_STATUS)
        if status != self.last_status:
            note(*status)
            self.last_status = status

    async def check(self):
        try:
            ok = bool(await test_transport())
        except Exception:  # e.g. a Wi-Fi login page answering instead of Discord
            ok = False
        return ok, clock()

    def tick(self, now):
        if self.upstream is not None and self.upstream.poll() is not None:
            log.info('tunnel helper exited (code %s); restarting it', self.upstream.poll())
            old, self.upstream = self.upstream, None
            _quiet(stop_owned, old)
            self.restarts = [t for t in self.restarts if now - t < 600]
            if len(self.restarts) >= 3:
                raise RuntimeError('Tünel yardımcısı durdu ve yeniden başlatılamadı. Bir virüs programı '
                                   'onu engelliyor olabilir. D-Tunnel simgesini yeniden açın; '
                                   'olmazsa Sorun raporu gönderin.')
            self.restarts.append(now)
            if self.failures < 2:
                self.next_at = now
        if self.task is not None:
            if not self.task.done():
                return
            task, self.task = self.task, None
            if self.trying:
                self.finish_attempt(task.result(), now)
            elif self.upstream is not None:
                ok, ended = task.result()
                if ok and self.failures:
                    log.info('tunnel connection is back')
                self.failures = 0 if ok else self.failures + 1
                self.next_at = ended + (HEALTH_CHECK if ok else HEALTH_RETRY)
                if self.failures == 2:
                    log.info('tunnel check failed twice; trying the connection methods again')
                if self.failures >= 2:
                    self.replace, self.next_at = True, now
                if ok:
                    self.attempts = 0
            else:
                task.result()
        if now >= self.next_at:
            self.trying = self.upstream is None or self.replace
            self.replace = False
            action = (find_working_upstream(self.binary, self.method, bool(self.attempts)) if self.trying
                      else self.check())
            self.task = asyncio.create_task(action)

    def finish_attempt(self, candidate, now):
        if candidate is not None:
            child, port, method = candidate
            if child.poll() is None:
                old, self.upstream, self.method = self.upstream, child, method
                bridge.UPSTREAM_PORT = port
                self.failures = self.attempts = 0
                self.helper_status = WAITING_STATUS
                self.next_at = now + HEALTH_CHECK
                if old is not None:
                    _quiet(stop_owned, old)
                return
            _quiet(stop_owned, child)
        self.helper_status = WAITING_STATUS if candidate is None and HELPER['starts'] else HELPER_STATUS
        # If the old helper still runs, it is checked before the next attempt: once the internet is back Discord
        # reconnects through it by itself, and replacing it then would cut the call a second time.
        self.next_at = now + retry_pause(self.attempts)
        self.attempts += 1

    async def close(self):
        try:
            if self.task is not None:
                self.task.cancel()
                result, = await asyncio.gather(self.task, return_exceptions=True)
                if self.trying and isinstance(result, tuple):
                    _quiet(stop_owned, result[0])
        finally:
            if self.upstream is not None:
                stop_owned(self.upstream)


async def supervise(autostart=False, ui=None, stop=None):
    began = clock()
    folder, root, binary = state_root(), discord_root(), byedpi_path()
    note = ui.set if ui is not None else (lambda *_: None)

    def stopped():
        return stop is not None and stop.is_set()

    with SingleInstance(folder / 'runtime.lock'):
        opened = await discord_open_now(root, stopped)
        if opened is None or stopped():
            return
        if opened and not autostart:
            try:
                yes = await unless_stopped(asyncio.to_thread(
                    ask, "Discord şu an tünelsiz açık.\n\nDiscord'u kapatıp tünelle yeniden açayım mı? "
                    "(Açık sesli görüşme varsa birkaç saniye kesilir.)"), stopped)
            except (OSError, subprocess.TimeoutExpired):
                if stopped():
                    return
                raise
            if stopped():
                return
            began = clock()
            if not yes:
                raise RuntimeError('Discord açık bırakıldı; tünel başlatılmadı.')
        if not opened:
            absent = await unless_stopped(asyncio.to_thread(discord_absent, root), stopped)
            if stopped():
                return
            if absent:  # a failed network test would hide it
                raise RuntimeError(DISCORD_ABSENT)
        may_close = autostart or opened
        if not WINDOWS:
            await asyncio.to_thread(_quiet, stop_orphan_helpers, bundled_byedpi())
        upstream = connection = server = distribution = None
        proxy = OwnedBridge()
        try:
            note('starting', 'Bağlantı yöntemi deneniyor…')
            while not stopped():
                candidate = await wait_for_upstream(binary, note, stopped)
                if candidate is None:
                    return
                upstream, upstream_port, method = candidate
                opened = await discord_open_now(root, stopped)
                if stopped():
                    return
                if server is None:
                    server = await asyncio.start_server(proxy.handle, LOOPBACK, 0, limit=16384)
                    port = server.sockets[0].getsockname()[1]
                # A long wait can make an earlier yes stale. Let the watch loop ask.
                adopted = opened and (not may_close or clock() - began > LONG_WAIT)
                if opened and not adopted:
                    distribution = await unless_stopped(asyncio.to_thread(running_distribution, root), stopped)
                    if stopped():
                        return
                    adopted = clock() - began > LONG_WAIT
                    if not adopted:
                        log.info('existing Discord closing for tunnel restart (autostart=%s)', autostart)
                        note('starting', 'Discord yeniden başlatılıyor…')
                        if stopped():
                            return
                        if upstream.poll() is None and not await asyncio.to_thread(quit_discord, root):
                            if stopped():
                                return
                            raise RuntimeError("Discord kapanmadı. Discord'u tepsiden kapatıp D-Tunnel'ı yeniden açın.")
                if stopped():
                    return
                if upstream.poll() is None:
                    break
                _quiet(stop_owned, upstream)
                upstream = None
                note('starting', HELPER_STATUS)
                await pause(retry_pause(0), stopped)
            else:
                return
            if stopped():
                return
            bridge.UPSTREAM_PORT = upstream_port
            CURRENT['port'], CURRENT['root'] = port, root
            CURRENT['loop'] = asyncio.get_running_loop()
            if adopted:
                log.info('tunnel ready; Discord was opened during the wait and stays open')
                await asyncio.to_thread(_quiet, suppress_discord_autostart)
            else:
                if stopped():
                    return
                await asyncio.to_thread(launch_discord, root, port, distribution)
                log.info('Discord launched through tunnel%s', ' (2.0)' if distribution else '')
            start, absent, seen, last = clock(), None, adopted, 0
            connection = WatchConnection(binary, upstream, method, start)
            upstream = None  # the watch loop now owns it
            awake, previous = 0, start
            launched_at = None if adopted else 0
            reading = DiscordRead()
            checked, direct = 0, 0
            seen_text, seen_lines = None, 0
            # Discord without the tunnel (e.g. it restarted itself for an update) is never closed on our own: 0.4.5
            # did, which dropped friends from voice in a loop. Ask once per session; the icon brings it back.
            question, asked, warned = None, False, adopted

            REASK.clear()
            while True:
                now = clock()
                awake, previous = awake + min(now - previous, MAX_STEP), now
                if stopped():
                    keep = getattr(stop, 'keep_discord', False)
                    log.info('user stopped the tunnel (keep Discord open: %s)', keep)
                    note('starting', 'Kapanıyor…')
                    if not keep:
                        await asyncio.to_thread(quit_discord, root)
                    break
                connection.tick(now)
                connection.note(note, not warned)
                if now - last >= 10:
                    status_write(folder, 'running', proxy_port=port, elapsed=round(now-start),
                                 connections=proxy.connected, external=proxy.external, rejected=proxy.rejected)
                    last = now
                if awake < reading.read_at:
                    await asyncio.sleep(2)
                    continue
                alive = await reading.read(root, awake)
                if alive is None:
                    # Both "closed" and "without tunnel" need readings in a row.
                    absent, direct = None, 0
                    await asyncio.sleep(2)
                    continue
                if alive:
                    if not seen:
                        await asyncio.to_thread(_quiet, suppress_discord_autostart)
                    seen, absent = True, None
                    if now - checked >= 6:
                        checked = now
                        proxied = await asyncio.to_thread(_proxied_or_none, root, port)
                        direct = direct + 1 if proxied is False else 0
                        if SEEN['text'] != seen_text and seen_lines < 40:
                            seen_text, seen_lines = SEEN['text'], seen_lines + 1
                            log.info('Discord processes: %s', seen_text)
                        if proxied and warned:
                            warned = False
                            connection.note(note, not warned)
                        if direct >= DIRECT_READS and not warned:
                            warned = True
                            log.info('Discord running without tunnel')
                            connection.note(note, not warned)
                        wanted = REASK.is_set()  # the user clicked the icon: ask again, but only if it is certain
                        if wanted and question is None and proxied is not False:
                            REASK.clear()
                        if question is None and direct >= DIRECT_READS and (wanted or not asked):
                            asked = True
                            REASK.clear()
                            log.info('asking about Discord without tunnel (icon clicked: %s)', wanted)
                            question = ask_in_background(UNTUNNELED_QUESTION)
                    if (question is not None and 'yes' in question
                            and (not question['yes'] or connection.upstream is not None)):
                        yes = question['yes']
                        state = await asyncio.to_thread(_proxied_or_none, root, port) if yes else None
                        if yes and state is None and SEEN['text'] == 'unreadable' and question.get('tries', 0) < 5:
                            question['tries'] = question.get('tries', 0) + 1  # the answer counts; read again
                            await asyncio.sleep(2)
                            continue
                        question = None
                        REASK.clear()  # an icon click while the window was open is answered by this answer
                        if not yes:
                            log.info('user kept Discord without tunnel')
                        elif state is not False:
                            # The window may have been open for hours; Discord is fine by now.
                            log.info('user agreed, but nothing to repair (%s)', SEEN['text'])
                        else:
                            distribution = await asyncio.to_thread(running_distribution, root)
                            if stopped():
                                continue
                            if connection.upstream.poll() is not None:
                                question = {'yes': True}
                                continue
                            log.info('user agreed; restarting Discord through tunnel%s',
                                     ' (2.0)' if distribution else '')
                            note('starting', 'Discord tünelle yeniden açılıyor…')
                            connection.last_status = None
                            if stopped():
                                continue
                            if not await asyncio.to_thread(quit_discord, root):
                                if stopped():
                                    continue
                                raise RuntimeError("Discord kapanmadı. Discord'u tepsiden kapatıp "
                                                   "D-Tunnel simgesinden yeniden açın.")
                            if stopped():
                                continue
                            await asyncio.to_thread(launch_discord, root, port, distribution)
                            launched_at, seen, direct, warned = awake, False, 0, False
                else:
                    absent, direct = awake if absent is None else absent, 0
                    early = launched_at is not None and absent - launched_at < EARLY
                    if not seen:
                        # Also needs readings in a row: the first one after an unreadable hour proves nothing.
                        if awake - launched_at >= 90 and awake - absent >= CLOSED_AFTER:
                            raise RuntimeError('Discord açılamadı; yalnız kendi tüneli kapanıyor.')
                    elif awake - absent >= (CLOSED_AFTER_EARLY if early else CLOSED_AFTER):
                        log.info('Discord closed; tunnel stopping')
                        break
                await asyncio.sleep(2)
        finally:
            try:
                try:
                    if server:
                        server.close()
                        try:
                            await asyncio.wait_for(server.wait_closed(), 3)
                        except (asyncio.TimeoutError, TimeoutError):
                            pass  # Discord may still hold connections; they are closed below
                finally:
                    CURRENT['port'] = CURRENT['loop'] = CURRENT['root'] = None
                    await stop_general()
                    try:
                        await asyncio.wait_for(proxy.close(), 3)
                    except (asyncio.TimeoutError, TimeoutError):
                        pass
            finally:
                try:
                    if connection is not None:
                        await connection.close()
                    elif upstream is not None:
                        stop_owned(upstream)
                finally:
                    status_write(folder, 'closed')
                    # Last and bounded: it may have to look for Discord, and the helper must not wait for that.
                    try:
                        await asyncio.wait_for(asyncio.to_thread(_quiet, suppress_discord_autostart), 3)
                    except (asyncio.TimeoutError, TimeoutError):
                        pass


def _quiet(action, *args):
    try:
        return action(*args)
    except Exception as error:  # integration helpers must never break the tunnel
        log.info('%s skipped: %s', getattr(action, '__name__', 'action'), type(error).__name__)


def _proxied_or_none(root, port):
    try:
        return discord_proxied(root, port)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        return None


def copy_mac_bundle(source_app, app, owns_marker, backup_dir=None):
    """Stage in a newly created directory; preserve previous and unrelated data."""
    if app.is_symlink():
        raise RuntimeError('Hedef uygulama bağlantı dosyası; korunuyor.')
    if app.exists() and (not owns_marker or not any(
            (app/'Contents/MacOS'/name).is_file()
            for name in MAC_EXE_NAMES)):
        raise RuntimeError('Aynı adlı uygulama bu ürüne ait değil; korunuyor.')
    app.parent.mkdir(parents=True, exist_ok=True)
    container = Path(tempfile.mkdtemp(prefix='.DTunnel-install-', dir=app.parent))
    staging = container/'DTunnel.app'
    previous = None
    try:
        shutil.copytree(source_app, staging, symlinks=True)
        if app.exists():
            # Keep the old version, but outside Applications so it never shows up as a
            # second "D-Tunnel" in Launchpad/Spotlight (.noindex is skipped).
            parent = Path(backup_dir) if backup_dir else app.parent
            parent.mkdir(parents=True, exist_ok=True)
            previous = parent / (app.name + '.previous-' + container.name)
            if previous.exists() or previous.is_symlink():
                raise RuntimeError('Yedek hedefi dolu; dosyalar korunuyor.')
            app.rename(previous)
        try:
            staging.rename(app)
        except BaseException:
            if previous is not None and not app.exists() and not app.is_symlink():
                previous.rename(app)
            raise
    finally:
        try:
            container.rmdir()  # Only our freshly created, empty directory.
        except OSError:
            pass  # Preserve staged data if copy or replacement failed.


def spawn_detached(args, flags):
    """Windows: the PyInstaller onefile bootloader keeps us in a job object that is killed when we
    exit, taking every child with it (0.3.1 bug: the uninstall cleanup never ran). Break away.
    The child never inherits the installer's "--yes" mode: an app started by `setup --yes` must still ask
    before it sends a problem report (0.5.0 bug)."""
    env = {k: v for k, v in os.environ.items() if k != 'DT_ASSUME_YES'}
    try:
        return subprocess.Popen(args, creationflags=flags | 0x01000000, env=env)  # CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        return subprocess.Popen(args, creationflags=flags, env=env)


def _ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def shortcut_paths():
    if not WINDOWS:
        return []
    found = powershell("@([Environment]::GetFolderPath('Desktop'),[Environment]::GetFolderPath('Programs'))"
                       ' | ConvertTo-Json -Compress')
    return [Path(folder) / 'D-Tunnel.lnk' for folder in found]


def old_shortcut_paths():
    return [path.with_name(name) for path in shortcut_paths() for name in ('Discord Tunnel.lnk', 'Discord Tünel.lnk')]


def make_shortcut(path, target, icon, replaces=()):
    """Create or refresh our shortcut; a same-named shortcut of another program is preserved.
    `replaces`: older paths of our own exe (pre-0.5.0 name); a shortcut pointing there is re-pointed."""
    ours = '@(' + ','.join(_ps_quote(item) for item in (target,) + tuple(replaces)) + ')'
    script = ('$s=(New-Object -ComObject WScript.Shell).CreateShortcut(' + _ps_quote(path) + ');'
              '$o=' + ours + ';'
              'if($s.TargetPath -and (($o -notcontains $s.TargetPath) -or '
              "($s.Arguments -ne '--launch'))){throw 'Foreign shortcut preserved'};"
              '$s.TargetPath=' + _ps_quote(target) + ";$s.Arguments='--launch';"
              '$s.IconLocation=' + _ps_quote(icon) + ";$s.Description='D-Tunnel';"
              '$s.Save();@{ok=$true}|ConvertTo-Json -Compress')
    try:
        powershell(script)
    except RuntimeError:
        raise RuntimeError('Aynı adlı başka bir kısayol var; korunuyor: ' + str(path)) from None


def remove_shortcut(path, target):
    if not Path(path).exists():
        return
    script = ('$s=(New-Object -ComObject WScript.Shell).CreateShortcut(' + _ps_quote(path) + ');'
              'if($s.TargetPath -eq ' + _ps_quote(target) + '){Remove-Item -LiteralPath ' +
              _ps_quote(path) + '};@{ok=$true}|ConvertTo-Json -Compress')
    _quiet(powershell, script)


# Names used before 0.5.0 (0.4.x and early 0.5.0 builds). Still recognised for several versions so an
# install over an old one can find, close, move and clean up everything of the old install.
PRODUCT, OLD_PRODUCT = 'DTunnel', 'DiscordTunnelPilot'
EXE_NAME, OLD_EXE_NAME = 'DTunnel.exe', 'DiscordTunnel.exe'
MAC_EXE_NAMES = ('DTunnel', 'DiscordTunnelPilot', 'DiscordTunnel')


def old_state_root():
    """Pre-0.5.0 state folder: the sibling of the new one (so tests that patch state_root stay in a temp dir)."""
    return state_root().with_name(OLD_STATE_NAME)


def read_marker(folder):
    marker = folder / 'installation.json'
    if not marker.exists():
        return None
    try:
        data = json.loads(marker.read_text(encoding='utf-8'))
        if data.get('product') not in (PRODUCT, OLD_PRODUCT):
            raise ValueError('Foreign product')
        return data
    except (ValueError, OSError):
        raise RuntimeError('Hedef klasör bu ürüne ait değil; dosyalar korundu.') from None


def tunnel_running(folder):
    try:
        with SingleInstance(folder / 'runtime.lock'):
            return False
    except RuntimeError:
        return True


def write_marker(marker, app=None):
    data = {'product': PRODUCT, 'version': VERSION, 'platform': sys.platform}
    if app is not None:
        data['app'] = str(app)
    marker.write_text(json.dumps(data), encoding='utf-8')


APP_NAME = 'D-Tunnel.app'
OLD_APP_NAMES = ('Discord Tunnel.app', 'Discord Tünel.app')  # names before 0.5.0


def same_path(a, b):
    """macOS may hand us "Tünel" decomposed (NFD) when opened from Finder/`open`,
    while our own strings are NFC. Compare normalized, resolved paths."""
    import unicodedata
    try:
        norm = lambda p: unicodedata.normalize('NFC', str(Path(p).resolve()))
        return norm(a) == norm(b)
    except (OSError, TypeError, ValueError):
        return False


def mac_app_dirs():
    return [Path('/Applications'), Path.home() / 'Applications']


def current_bundle():
    return next((p for p in Path(sys.executable).resolve().parents if p.suffix == '.app'), None)


def in_applications(bundle):
    try:
        return bundle is not None and any(same_path(bundle.parent, d) for d in mac_app_dirs())
    except OSError:
        return False


def is_our_bundle(path):
    return (path.is_dir() and not path.is_symlink() and
            any((path / 'Contents/MacOS' / name).is_file() for name in MAC_EXE_NAMES))


def retire_other_copies(app, folder):
    """Dragged to /Applications but an older copy sits in ~/Applications (or the reverse):
    keep only one visible app; the other goes to the hidden backup folder (not deleted)."""
    import datetime
    for directory in mac_app_dirs():
        for name in (APP_NAME,) + OLD_APP_NAMES:
            other = directory / name
            try:
                if same_path(other, app) or not is_our_bundle(other):
                    continue
            except OSError:
                continue
            backup = folder / 'onceki-surumler.noindex'
            backup.mkdir(parents=True, exist_ok=True)
            stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
            _quiet(other.rename, backup / (name + '.previous-' + stamp))


def installed_app(folder):
    data = _quiet(read_marker, folder) or {}
    if data.get('app'):
        return Path(data['app'])
    return Path.home() / 'Applications' / APP_NAME


def autostart_target():
    if WINDOWS:
        target = state_root() / EXE_NAME
    else:
        target = installed_app(state_root()) / 'Contents/MacOS' / Path(sys.executable).name
    if not target.is_file():
        raise RuntimeError('Önce D-Tunnel kurulumunu tamamlayın.')
    return target


def replace_file(source, target, attempts=10):
    """Copy next to the target, then swap in one step: a failed or slow unlock never leaves a
    half-written program behind (antivirus or the closing process may hold the file a while)."""
    staged = target.with_name(target.name + '.new')
    shutil.copy2(source, staged)
    for attempt in range(attempts):
        try:
            os.replace(staged, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                _quiet(staged.unlink)
                raise RuntimeError('Eski program dosyası hâlâ kullanımda; güncelleme yapılmadı. '
                                   'Bilgisayarı yeniden başlatıp tekrar deneyin.') from None
            time.sleep(1.5)


def prune_backups(folder, keep=2):
    """Mac: each update keeps the previous app in onceki-surumler.noindex; keep only the newest few."""
    backup = folder / 'onceki-surumler.noindex'
    if not backup.is_dir():
        return
    entries = sorted((p for p in backup.iterdir() if '.previous-' in p.name and not p.is_symlink()),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    for old in entries[keep:]:
        _quiet(shutil.rmtree, old)


def close_running_app(folder, why):
    """Ask the running copy (tray app and tunnel) to close, as uninstall does; force it on Windows."""
    log.info('%s: asking the running app to close', why)
    _quiet(send_request, folder, 'kapat')
    idle = lambda: not tunnel_running(folder) and not app_running(folder)
    if not wait_until(idle, 30):
        if WINDOWS:
            _quiet(stop_other_copies, folder)
        if not wait_until(idle, 15):
            return False
    time.sleep(2)  # the exe/bundle is unlocked a moment after the process ends
    return True


def _free_name(directory, name):
    candidate, number = directory / name, 1
    while candidate.exists() or candidate.is_symlink():
        candidate = directory / ('%s.%d' % (name, number))
        number += 1
    return candidate


def _marker_product(folder):
    try:
        return json.loads((folder / 'installation.json').read_text(encoding='utf-8')).get('product')
    except (ValueError, OSError, AttributeError):
        return None


def _contains(item, path):
    try:
        Path(path).resolve().relative_to(item.resolve())
        return True
    except (ValueError, OSError):
        return False


def _is_runtime_file(name):
    """Lock, status and request files of the old app: runtime state, not user data."""
    return name in ('app.lock', 'runtime.lock', 'status.json', 'status.tmp', 'ayarlar.tmp') or name.startswith('istek-')


def _can_move(item):
    """Preflight: a rename to another name and back fails while the file or folder is in use (Windows)."""
    probe = item.with_name(item.name + '.dt-deneme')
    try:
        os.rename(item, probe)
    except OSError:
        return False
    try:
        os.rename(probe, item)
    except OSError:
        return False
    return True


def _rollback(moved):
    """Put everything moved so far back where it was, so the old install stays runnable."""
    for source, target in reversed(moved):
        try:
            source.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(target), str(source))
        except OSError:
            log.info('rollback could not restore %s', source.name)
    del moved[:]


def _move_old_data(old, folder, keep=()):
    """Move (never delete) the old state folder's data into the new one; returns the list of moves.
    - 'guncelleme' and anything holding a path in `keep` (the running installer / mounted image) stay put.
    - Runtime files (locks, status, requests) are not carried over.
    - Settings: the old ayarlar.json wins over a new one unless the new folder already holds a completed
      0.5.0 install (its marker is the new product); the displaced new file goes to eski-kurulum/.
    - A new tunnel.log (created at startup) is kept; the old log becomes tunnel.log.eski.
    - Any other name that exists in the new folder is not overwritten: the old copy goes to eski-kurulum/.
    - All items are checked first; the old exe moves last, then the marker. A failure rolls everything back."""
    folder.mkdir(parents=True, exist_ok=True)
    leftovers = folder / 'eski-kurulum'
    completed = _marker_product(folder) == PRODUCT
    exe_names = (OLD_EXE_NAME, OLD_EXE_NAME + '.new')
    items = [item for item in old.iterdir() if not _is_runtime_file(item.name) and item.name != 'guncelleme'
             and not any(_contains(item, path) for path in keep)]
    items.sort(key=lambda path: 2 if path.name == 'installation.json' else 1 if path.name in exe_names else 0)
    blocked = [item.name for item in items if not _can_move(item)]
    if blocked:
        raise RuntimeError('Eski D-Tunnel dosyaları kullanımda olduğu için taşınamadı (' + ', '.join(blocked) +
                           '); hiçbir şey taşınmadı ve silinmedi. Bilgisayarı yeniden başlatıp kurulumu '
                           'tekrar çalıştırın.')
    moved = []
    try:
        for item in items:
            target = folder / item.name
            if WINDOWS and item.name in exe_names:
                # The old program file is kept as a previous version, not deleted.
                (folder / 'onceki-surumler').mkdir(exist_ok=True)
                target = _free_name(folder / 'onceki-surumler', item.name)
            elif target.exists() or target.is_symlink():
                if item.name == 'ayarlar.json' and not completed:
                    leftovers.mkdir(exist_ok=True)
                    parked = _free_name(leftovers, item.name)
                    shutil.move(str(target), str(parked))
                    moved.append((target, parked))
                elif item.name == 'tunnel.log':
                    target = _free_name(folder, 'tunnel.log.eski')
                else:
                    leftovers.mkdir(exist_ok=True)
                    target = _free_name(leftovers, item.name)
            shutil.move(str(item), str(target))
            moved.append((item, target))
    except OSError:
        _rollback(moved)
        raise RuntimeError('Eski D-Tunnel dosyaları yeni klasöre taşınırken bir sorun çıktı; taşınanlar geri '
                           'konuldu, eski kurulum çalışır durumda ve hiçbir şey silinmedi. Bilgisayarı yeniden '
                           'başlatıp kurulumu tekrar çalıştırın.') from None
    for item in old.iterdir():
        if _is_runtime_file(item.name):
            _quiet(item.unlink)  # our own runtime files of the closed old app
    try:
        old.rmdir()  # only succeeds when it is empty
    except OSError:
        pass
    return moved


def migrate_old_install(update=False, keep=()):
    """0.5.0 renamed the state folder, program file, registry entries and LaunchAgent. Bring an older
    install (0.4.x or an earlier 0.5.0 build) over before the new files are written. Safe to repeat:
    without an old install it does nothing. Returns what the install step needs to know."""
    result = {'migrated': False, 'was_running': False, 'was_app': False, 'was_autostart': False, 'moved': []}
    folder, old = state_root(), old_state_root()
    if old == folder or not old.is_dir():
        return result
    try:
        if read_marker(old) is None:
            return result  # no marker: not (or no longer) an install of ours; leave it alone
    except RuntimeError:
        return result
    result['was_running'] = tunnel_running(old)
    result['was_app'] = result['was_running'] or app_running(old)
    result['was_autostart'] = bool(_quiet(autostart_enabled))
    if result['was_app']:
        # The old copy listens for the close request in its own (old) folder.
        if result['was_running'] and not update and not ask(
                'Eski D-Tunnel şu an açık.\n\nKapatıp yeni sürümü kurayım mı? Discord birkaç '
                'saniyeliğine kapanır; kurulumdan sonra tünelle yeniden açabilirsiniz.'):
            raise RuntimeError("D-Tunnel şu an çalışıyor. Discord'u kapatın, 20 saniye bekleyip "
                               'kurulumu yeniden çalıştırın.')
        if not close_running_app(old, 'rename'):
            raise RuntimeError('Eski D-Tunnel kapanmadı; yeni sürüm kurulmadı ve hiçbir dosya taşınmadı. '
                               'Bilgisayarı yeniden başlatıp kurulumu tekrar çalıştırın.')
    result['moved'] = _move_old_data(old, folder, keep)
    if not WINDOWS and (old / 'ayarlar.json', folder / 'ayarlar.json') in result['moved']:
        # The bundle id changed (app.dtunnel), so macOS forgets the Full Disk Access grant. Forget that
        # the permission was already asked this version: the dock setting then prompts once again at start.
        def forget_ask():
            path = folder / 'ayarlar.json'
            data = json.loads(path.read_text(encoding='utf-8'))
            if data.pop('tam_disk_soruldu', None) is not None:
                path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        _quiet(forget_ask)
    log.info('migrated the old install to %s', folder.name)
    result['migrated'] = True
    return result


def install(update=False, dmg_mount=None):
    """First install, or with update=True the silent in-app update: same steps, no questions;
    the old copy is closed first and Discord is opened through the tunnel again if it was."""
    root, folder = discord_root(), state_root()
    if not root.exists():
        if ask('Bu bilgisayarda Discord bulunamadı.\n\nÖnce resmî Discord uygulaması gerekli. '
               'İndirme sayfasını açayım mı?'):
            open_url('https://discord.com/download')
        raise RuntimeError("Discord'u kurduktan sonra bu kurulum dosyasını yeniden çalıştırın.")
    byedpi_path()  # All preconditions before writing installation files.
    if update:  # refuse before anything is closed or moved
        current = _quiet(read_marker, folder) or _quiet(read_marker, old_state_root())
        if current is None:
            raise RuntimeError('Güncellenecek D-Tunnel kurulumu bulunamadı.')
        if current.get('version') and _quiet(updater.is_newer, VERSION, current['version']) is not True:
            raise RuntimeError('Bu güncelleme kurulu sürümden (' + str(current['version']) + ') yeni değil; kurulmadı.')
    # Paths of the running installer (it may live in the old guncelleme folder, or on a mounted image) are
    # computed first and never moved.
    keep = [Path(sys.executable)] + ([Path(dmg_mount)] if dmg_mount else []) + [p for p in [_quiet(current_bundle)] if p]
    migration = migrate_old_install(update, keep)
    marker = folder / 'installation.json'
    old = read_marker(folder)
    owned = old is not None
    was_running = was_autostart = False
    if update:
        if not owned:
            raise RuntimeError('Güncellenecek D-Tunnel kurulumu bulunamadı.')
        installed = old.get('version')
        if installed and _quiet(updater.is_newer, VERSION, installed) is not True:
            raise RuntimeError('Bu güncelleme kurulu sürümden (' + str(installed) + ') yeni değil; kurulmadı.')
        was_running = tunnel_running(folder) or migration['was_running']
        was_app = was_running or app_running(folder) or migration['was_app']
        was_autostart = bool(_quiet(autostart_enabled)) or migration['was_autostart']
        if (tunnel_running(folder) or app_running(folder)) and not close_running_app(folder, 'update'):
            raise RuntimeError('Eski D-Tunnel kapanmadı; güncelleme yapılmadı. Bilgisayarı yeniden başlatıp '
                               'D-Tunnel menüsünden Güncellemeler > Güncellemeyi kur deyin.')
    if folder.exists() and not tunnel_running(folder) and app_running(folder):
        # Idle tray app (tunnel stopped) still holds its exe: ask it to close before copying the new one.
        _quiet(send_request, folder, 'kapat')
        wait_until(lambda: not app_running(folder), 15)
        time.sleep(2)
    if folder.exists() and tunnel_running(folder):
        # 0.4.x users install 0.5.0 by hand while the old copy runs: offer to close it instead of failing.
        if not (owned and ask('Eski D-Tunnel şu an açık.\n\nKapatıp yeni sürümü kurayım mı? Discord birkaç '
                              'saniyeliğine kapanır; kurulumdan sonra tünelle yeniden açabilirsiniz.')
                and close_running_app(folder, 'install')):
            raise RuntimeError("D-Tunnel şu an çalışıyor. Discord'u kapatın, 20 saniye bekleyip "
                               'kurulumu yeniden çalıştırın.')
    folder.mkdir(parents=True, exist_ok=True)
    if WINDOWS:
        if not getattr(sys, 'frozen', False):
            raise RuntimeError('Windows için derlenmiş kurulum dosyasını kullanın.')
        target = folder / EXE_NAME
        if target.exists() and not owned:
            raise RuntimeError('Hedefte başka dosya var; üzerine yazılmadı.')
        if Path(sys.executable).resolve() != target.resolve():
            try:
                replace_file(Path(sys.executable), target)
            except BaseException:
                _rollback(migration['moved'])  # the old install (exe, marker, data) works again
                raise
        write_marker(marker)
        old_exes = (old_state_root() / OLD_EXE_NAME, folder / OLD_EXE_NAME)  # shortcuts made before 0.5.0
        for path in shortcut_paths():
            make_shortcut(path, target, target, old_exes)
        for path in _quiet(old_shortcut_paths) or []:
            for exe in (target,) + old_exes:
                remove_shortcut(path, exe)
        register_uninstall(target, VERSION, target.stat().st_size // 1024)
        start_target = target
    else:
        if not getattr(sys, 'frozen', False):
            raise RuntimeError('Mac için derlenmiş uygulamayı kullanın.')
        source_app = current_bundle()
        if source_app is None:
            raise RuntimeError('Mac uygulama paketi bulunamadı.')
        if in_applications(source_app):
            app = source_app  # dragged into Applications: install in place, no copy
        else:
            # Opened straight from the DMG/ZIP (or an update image): copy into Applications ourselves,
            # next to the copy that is already installed when there is one.
            system = Path('/Applications') / APP_NAME
            use_system = os.access('/Applications', os.W_OK) and (not system.exists() or is_our_bundle(system))
            app = system if use_system else Path.home() / 'Applications' / APP_NAME
            previous = Path(old['app']) if old and old.get('app') else None
            if previous is not None and any(same_path(previous.parent, d) for d in mac_app_dirs()) \
                    and os.access(previous.parent, os.W_OK):
                beside = previous.parent / APP_NAME
                if not beside.exists() or is_our_bundle(beside):
                    app = beside
            if app.exists() and not (owned or is_our_bundle(app)):
                raise RuntimeError('Aynı adlı uygulama var; üzerine yazılmadı.')
            app.parent.mkdir(parents=True, exist_ok=True)
            # Before the old bundle moves away and old backups are pruned: afterwards they cannot be identified.
            _quiet(stop_orphan_helpers, app / helper_guard.BUNDLED)
            try:
                copy_mac_bundle(source_app, app, True, folder / 'onceki-surumler.noindex')
            except BaseException:
                _rollback(migration['moved'])
                raise
        if owned or is_our_bundle(app):
            retire_other_copies(app, folder)
        write_marker(marker, app)
        start_target = app / 'Contents/MacOS' / Path(sys.executable).name
    log.info('installed %s%s', VERSION, ' (update)' if update else '')
    if migration['migrated'] and migration['was_autostart'] and not update:
        _quiet(enable_autostart, start_target)  # was on under the old name: keep it, under the new one
    if update:
        if was_autostart:
            _quiet(enable_autostart, start_target)  # the Mac app may have a new name/place now
        if dmg_mount and not WINDOWS:
            _quiet(updater.detach_later, dmg_mount, os.getpid())
        if not WINDOWS:
            _quiet(prune_backups, folder)
        if was_running:
            if WINDOWS:
                spawn_detached([str(start_target), '--launch'], 0x00000008 | 0x00000200)
            else:
                subprocess.Popen(['/usr/bin/open', '-n', str(Path(start_target).parents[2]), '--args', '--launch'])
        else:
            show('D-Tunnel ' + VERSION + ' sürümüne güncellendi.' +
                 (" Discord'u yine D-Tunnel simgesinden açın." if was_app else ''))
        return
    if migration['migrated'] and migration['was_autostart']:
        pass  # already re-created above; the user chose it before, no need to ask again
    elif ask('Kurulum tamam.\n\nBilgisayar açılınca Discord kendiliğinden tünelle başlasın mı? (Önerilir)\n\n'
             "Evet derseniz Discord'un kendi otomatik açılması bu ayarla değiştirilir; "
             'kaldırınca eski haline döner.'):
        enable_autostart(start_target)
    else:
        _quiet(disable_autostart)
    where = ('Masaüstündeki ve Başlat menüsündeki' if WINDOWS else 'Uygulamalar klasörünüzdeki')
    if ask("Discord'u şimdi tünelle açayım mı?\n\nBundan sonra Discord'u her zaman " + where +
           ' "D-Tunnel" simgesinden açın.'):
        if WINDOWS:
            spawn_detached([str(start_target), '--launch'], 0x00000008 | 0x00000200)
        else:
            subprocess.Popen(['/usr/bin/open', '-n', str(Path(start_target).parents[2]), '--args', '--launch'])


def uninstall(from_tray=False):
    """Remove only our own files, shortcuts and entries. Discord itself is not touched."""
    folder = state_root()
    data = read_marker(folder)
    # An install from before 0.5.0 may still be there (names kept for several versions): clean it too,
    # but only when its marker proves it is ours.
    old_folder = old_state_root()
    old_data = _quiet(read_marker, old_folder) if old_folder != folder and old_folder.is_dir() else None
    # After a migration the old folder may only keep our downloaded installer (guncelleme/).
    old_left = old_data is not None or (old_folder != folder and (old_folder / 'guncelleme').is_dir())
    folders = [folder] + ([old_folder] if old_left else [])
    running = [item for item in folders if item.exists() and (tunnel_running(item) or app_running(item))]
    busy = not from_tray and bool(running)
    if not ask('D-Tunnel kaldırılsın mı?\n\nDiscord uygulamasına ve hesabınıza dokunulmaz. '
               + ('Discord kapatılacak; sonra normal Discord simgesinden açabilirsiniz.'
                  if from_tray or busy else '')):
        return False
    for item in (running if busy else []):
        # Before 0.4.6 this refused ("önce Discord'u kapatın") and friends could not uninstall.
        log.info('uninstall: asking the running app to close')
        _quiet(send_request, item, 'kapat')
        idle = lambda: not tunnel_running(item) and not app_running(item)
        if not wait_until(idle, 30):
            if WINDOWS:
                _quiet(stop_other_copies, item)
            if not wait_until(idle, 15):
                raise RuntimeError('D-Tunnel kapanmadı. Bilgisayarı yeniden başlatıp tekrar kaldırmayı deneyin.')
    _quiet(disable_autostart)
    if WINDOWS:
        exes = {folder / EXE_NAME, folder / OLD_EXE_NAME, old_folder / OLD_EXE_NAME}
        for path in (_quiet(shortcut_paths) or []) + (_quiet(old_shortcut_paths) or []):
            for exe in exes:
                remove_shortcut(path, exe)
        _quiet(unregister_uninstall)
        names = [EXE_NAME, OLD_EXE_NAME, 'installation.json', 'status.json', 'status.tmp', 'tunnel.log',
                 'tunnel.log.1', 'runtime.lock', 'app.lock', 'istek-ac.txt', 'istek-kapat.txt', 'istek-ac.alindi',
                 'istek-kapat.alindi', 'ayarlar.json', 'ayarlar.tmp', 'neler-yeni.html', 'hata-raporu.json',
                 'tunnel.log.eski', EXE_NAME + '.new',
                 OLD_EXE_NAME + '.new', 'onceki-surumler\\' + OLD_EXE_NAME]
        # Runs after this process exits (files are unlocked then). Only named files; the folder
        # is removed only if empty, so a kept autostart backup survives.
        script = ('try{Wait-Process -Id ' + str(os.getpid()) + ' -Timeout 300 -ErrorAction Stop}catch{};'
                  'Start-Sleep -Seconds 1;foreach($f in @(' + ','.join(_ps_quote(item) for item in folders) + ')){'
                  'if(-not(Test-Path -LiteralPath $f)){continue};foreach($n in @(' +
                  ','.join(_ps_quote(n) for n in names) + ')){for($i=0;$i -lt 10;$i++){'
                  '$p=Join-Path $f $n;if(-not(Test-Path -LiteralPath $p)){break};'
                  'try{Remove-Item -LiteralPath $p -Force -ErrorAction Stop;break}catch{Start-Sleep 1}}};'
                  # The kept previous-version folder, only if it is now empty.
                  '$o=Join-Path $f \'onceki-surumler\';if(Test-Path -LiteralPath $o){'
                  # Only our own old program copies; eski-kurulum/ (user data) is never touched.
                  'Get-ChildItem -LiteralPath $o -File -Filter \'DiscordTunnel*.exe\' | Remove-Item -Force;'
                  'if(-not(Get-ChildItem -LiteralPath $o -Force)){Remove-Item -LiteralPath $o -Force}};'
                  # Update downloads: only our installer files, one by one; the folder only if then empty.
                  '$u=Join-Path $f \'guncelleme\';if(Test-Path -LiteralPath $u){'
                  'Get-ChildItem -LiteralPath $u -File -Filter \'DTunnel-*\' | Remove-Item -Force;'
                  'if(-not(Get-ChildItem -LiteralPath $u -Force)){Remove-Item -LiteralPath $u -Force}};'
                  'if(-not(Get-ChildItem -LiteralPath $f -Force)){Remove-Item -LiteralPath $f -Force}}')
        spawn_detached(['powershell.exe', '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden',
                        '-Command', script], 0x08000000)  # no DETACHED_PROCESS: PowerShell needs a (hidden) console
    else:
        data = data or old_data
        app = Path(data['app']) if data and data.get('app') else Path.home() / 'Applications' / APP_NAME
        if data is not None:
            _quiet(stop_orphan_helpers, app / helper_guard.BUNDLED)
        if data is not None and app.exists() and not app.is_symlink():
            try:
                _trash(app)
            except Exception as error:  # keep the marker, so uninstalling can be tried again
                log.info('uninstall: app not moved to the Trash (%s)', type(error).__name__)
                raise RuntimeError("D-Tunnel Çöp Sepeti'ne taşınamadı; kaldırma tamamlanmadı. Yeniden deneyin ya da "
                                   "D-Tunnel'ı kapatıp Uygulamalar klasöründen Çöp Sepeti'ne sürükleyin.") from None
        for item in folders:
            backups = item / 'onceki-surumler.noindex'
            if backups.is_dir() and not backups.is_symlink():
                try:  # kept old versions of the app go to the Trash as well; anything else in there stays
                    for kept in list(backups.iterdir()):
                        if not kept.is_symlink() and helper_guard.our_bundle(kept):
                            _trash(kept)
                except Exception as error:
                    log.info('uninstall: kept versions not moved to the Trash (%s)', type(error).__name__)
                    raise RuntimeError("D-Tunnel'ın sakladığı eski sürümler Çöp Sepeti'ne taşınamadı; kaldırma "
                                       "tamamlanmadı. Yeniden deneyin.") from None
                try:
                    backups.rmdir()  # only succeeds when it is empty
                except OSError:
                    pass
        for item in folders:
            for name in ('installation.json', 'status.json', 'status.tmp', 'tunnel.log', 'tunnel.log.1',
                         'tunnel.log.eski', 'runtime.lock', 'app.lock', 'istek-ac.txt', 'istek-kapat.txt',
                         'istek-ac.alindi', 'istek-kapat.alindi', 'ayarlar.json', 'ayarlar.tmp',
                         'neler-yeni.html', 'hata-raporu.json', 'discord-dock.txt', 'dock-gizle.js'):
                try:
                    (item / name).unlink()
                except OSError:
                    pass
            updates = item / 'guncelleme'
            if updates.is_dir() and not updates.is_symlink():  # never follow a link into another folder
                if (updates / 'mnt').is_dir():
                    _quiet(subprocess.run, ['/usr/bin/hdiutil', 'detach', str(updates / 'mnt'), '-force'],
                           capture_output=True, timeout=60)
                remove_downloads(updates)
            remove_status_and_empty_folder(item)
    show('D-Tunnel kaldırıldı.' + ('' if WINDOWS else ' Uygulama Çöp Sepeti\'ne taşındı.'))
    return True


def remove_downloads(folder):
    """macOS uninstall: only the installers we downloaded; anything else in the folder stays."""
    for path in list(folder.glob('DTunnel-*.dmg')) + list(folder.glob('DTunnel-*.dmg.part')):
        _quiet(path.unlink)
    for path in (folder / 'mnt', folder):
        try:
            path.rmdir()  # only succeeds when it is empty
        except OSError:
            pass


def remove_status_and_empty_folder(folder):
    """macOS uninstall. From the menu it runs once more after the tunnel closed, which writes status.json again.
    A folder that still holds user data (the tunnel browser's profile) stays."""
    for name in ('status.json', 'status.tmp'):
        try:
            (folder / name).unlink()
        except OSError:
            pass
    try:
        folder.rmdir()  # only succeeds when it is empty
    except OSError:
        pass


def _trash(path):
    from Foundation import NSFileManager, NSURL
    ok = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(
        NSURL.fileURLWithPath_(str(path)), None, None)
    if not (ok[0] if isinstance(ok, tuple) else ok):
        raise RuntimeError('Çöp Sepeti\'ne taşınamadı.')


def discord_layout(root):
    """Names only: which Discord pieces are installed (classic 1.0, new 2.0, launchers)."""
    if not root.exists():
        return []
    keep = ('app-', 'phoenix-', 'discord.exe', 'update.exe', 'updater_bootstrap.exe', 'contents')
    return sorted(item.name for item in root.iterdir() if item.name.lower().startswith(keep))[:20]


def discord_update_errors(limit=6):
    """Last errors of Discord's own updater, with ids and user paths removed (no account data is in there)."""
    import re
    if WINDOWS:
        logs = Path(os.environ.get('APPDATA', '')) / 'discord' / 'logs'
    else:
        logs = Path.home() / 'Library' / 'Application Support' / 'discord' / 'logs'
    path = logs / 'Discord_updater_rCURRENT.log'
    if not path.is_file():
        return []
    with path.open('rb') as handle:
        handle.seek(max(0, path.stat().st_size - 400000))
        lines = handle.read().decode('utf-8', 'replace').splitlines()
    found = [line for line in lines if ' ERROR ' in line][-limit:]
    return [redact(line)[:600] for line in found]


def problem_report():
    folder = state_root()
    facts = {'version': VERSION}
    for name, probe in (('discord_installed', lambda: discord_root().exists()),
                        ('byedpi', lambda: 'bundled' if bundled_byedpi() else 'splitwire' if byedpi_path() else 'yok'),
                        ('autostart', autostart_enabled),
                        ('discord_running', lambda: discord_running(discord_root())),
                        ('discord_tunnelled', lambda: discord_proxied(discord_root(), CURRENT['port'])
                         if CURRENT['port'] else 'tünel kapalı'),
                        ('discord_processes', lambda: SEEN['text']),  # what the line above was based on
                        ('discord_layout', lambda: discord_layout(discord_root())),
                        ('discord_update_errors', discord_update_errors),
                        ('self_test', lambda: self_test()['offline_self_test'])):
        try:
            facts[name] = probe()
        except Exception as error:
            facts[name] = 'hata: ' + type(error).__name__
    try:
        target = desktop_dir()
    except Exception:
        target = Path.home()
    path = build_report(folder, target, facts)
    log.info('problem report created')
    if error_report.enabled():
        # The zip stays on the desktop as a fallback; sending is only done after an explicit yes.
        if ask(error_report.ASK_MANUAL):
            result = error_report.send_manual(path)
            if result == 'off':
                pass  # unattended run: nothing is sent, same message as without a report address
            elif result == 'ok':
                show(error_report.SENT_TEXT)
                return
            elif result == 'limit':
                show(error_report.LIMIT_TEXT)
                return
            else:
                reveal(path)
                show(error_report.failed_text(path.name), error=True)
                return
    reveal(path)
    show('Sorun raporu masaüstüne kaydedildi:\n' + path.name +
         '\n\nBu dosyayı size D-Tunnel\'i veren kişiye gönderin. Şifre veya hesap bilgisi içermez.')


# Messages that are the user's own choice, not a bug: never reported.
EXPECTED_ERRORS = ('Discord açık bırakıldı', "D-Tunnel zaten çalışıyor", 'Discord bu bilgisayarda bulunamadı')


def report_tunnel_error(error, text):
    """Automatic report for a tunnel that stopped with an error (only if the user allowed it)."""
    if isinstance(error, RuntimeError):
        if not text.startswith(EXPECTED_ERRORS):
            error_report.report_auto('tunnel_error', 'error', message=text)
    else:
        error_report.report_auto('tunnel_crash', 'error',
                                 exc_info=(type(error), error, error.__traceback__))


def run_bounded(coro, teardown=3):
    """Like asyncio.run, but a stuck helper thread or connection can never keep the app alive:
    leftover tasks get `teardown` seconds, the thread pool is not waited for."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        try:
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.wait(pending, timeout=teardown))
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception:
            pass
        executor = getattr(loop, '_default_executor', None)
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
        loop.close()


def run_app(autostart=False):
    folder = state_root()
    try:
        app_lock = SingleInstance(folder / 'app.lock').__enter__()
    except RuntimeError:
        # Already open (icon clicked again): no error window, bring Discord forward instead.
        if not autostart:
            log.info('already running; bringing Discord forward')
            if tunnel_running(folder):
                _quiet(show_discord, discord_root())  # this click owns the foreground right
            _quiet(send_request, folder, 'ac')
        return
    stop = threading.Event()

    def toggle_autostart():
        if autostart_enabled():
            disable_autostart()
        else:
            enable_autostart(autostart_target())

    app = {'stop': None, 'exit': False, 'running': False, 'lock': app_lock}
    wake = threading.Event()

    def end_tunnel(keep_discord):
        ev = app['stop']
        if ev is not None and app['running']:
            ev.keep_discord = keep_discord
            ev.set()

    def do_uninstall():
        if uninstall(from_tray=True):
            app['uninstalled'] = True
            app['exit'] = True; end_tunnel(False); wake.set()

    def start_tunnel():
        if not app['running']:
            wake.set()

    def stop_tunnel():
        end_tunnel(True)

    def close_all():
        app['exit'] = True; end_tunnel(False); wake.set()

    def quit_app():
        app['exit'] = True; end_tunnel(True); wake.set()

    def settings(update=None):
        path = state_root() / 'ayarlar.json'
        with SETTINGS_LOCK:  # menu, tunnel loop and update thread write different keys
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                data = {}
            if update:
                data.update(update)
                temp = path.with_name('ayarlar.tmp')
                temp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
                os.replace(temp, path)
            return data

    error_report.init(VERSION, state_root, lambda key: settings().get(key),
                      lambda key, value: settings({key: value}), ask)
    error_report.install_hooks()

    def toggle_auto_report():
        # Switching on/off is an explicit choice; it also ends the "not asked yet" state.
        settings({error_report.CONSENT_KEY: settings().get(error_report.CONSENT_KEY) is not True})

    def tunnel_browser(url='https://discord.com/login'):
        if not CURRENT['port']:
            raise RuntimeError('Önce tüneli başlatın.')
        used = open_tunnel_browser(CURRENT['port'], state_root(), url, settings().get('browser'))
        log.info('tunnel browser opened (%s)', used)

    def general_browser():
        loop = CURRENT['loop']
        if loop is None:
            raise RuntimeError('Önce tüneli başlatın.')
        if GENERAL['server'] is None and not ask(
                'Genel tünelli tarayıcı açılsın mı?\n\nBu ayrı pencerede TÜM siteler tünelden geçer; normal '
                'tarayıcınız etkilenmez. Erişim engeli olan sitelere girmenin sorumluluğu size aittir.'):
            return
        port = asyncio.run_coroutine_threadsafe(start_general(), loop).result(10)
        used = open_tunnel_browser(port, state_root(), 'https://www.google.com', settings().get('browser'),
                                   everything=True)
        app['general_window'] = True
        ui.set(ui.state, ui.text)  # refresh menu: "close" item becomes active
        log.info('general tunnel browser opened (%s)', used)

    def general_off():
        _quiet(close_general_browsers, state_root())
        app['general_window'] = False
        loop = CURRENT['loop']
        if loop is not None:
            asyncio.run_coroutine_threadsafe(stop_general(), loop).result(10)
        ui.set(ui.state, ui.text)

    def toggle_dock_hidden():
        folder = state_root()
        if settings().get('dock_gizle'):
            settings({'dock_gizle': False})
            set_dock_state(folder, False)  # running patched Discord shows its Dock icon at once
            log.info('dock hiding off')
            return
        if not settings().get('dock_onay') and not ask(
                "DENEYSEL: Discord'u Dock'tan gizle\n\nDiscord'un kendi modül dosyasına küçük bir satır eklenir "
                "(Discord.app ve imzası değişmez; Discord kapanınca dosya eski haline döner). Discord'un kuralları "
                "istemciyi değiştirmeyi yasaklar; tespit edilirse hesap kapatılabilir. Riski kabul ediyor musunuz?"):
            return
        settings({'dock_gizle': True, 'dock_onay': True})
        set_dock_state(folder, True)
        log.info('dock hiding on')
        if not WINDOWS and not discord_data_readable():  # without the permission a restart cannot help
            log.info('dock patch needs Full Disk Access')
            if ask("Discord'u Dock'tan gizlemek için D-Tunnel'a 'Tam Disk Erişimi' izni gerekiyor.\n\n" + FULL_DISK_HELP):
                _quiet(open_full_disk_access_settings)
            return
        if app['running'] and not LAUNCH.get('dock_patch'):
            if ask("Discord şu an bu ayar olmadan açık. Dock'tan gizlemek için Discord tünelle yeniden açılsın mı?"):
                app['restart'] = True
                end_tunnel(False)
                wake.set()

    def open_copied_link():
        text = clipboard_text()
        if not text.lower().startswith(('https://', 'http://')) or any(c.isspace() for c in text):
            raise RuntimeError('Panoda bir bağlantı yok. Maildeki doğrulama bağlantısına sağ tıklayıp '
                               '"Bağlantıyı kopyala" deyin, sonra tekrar deneyin.')
        tunnel_browser(text)

    def choose_browser(name):
        settings({'browser': name})

    update = {'available': None, 'busy': False}

    def check_updates(manual=False):
        if update['busy']:
            if manual:
                show('Güncellemeler şu an zaten denetleniyor ya da indiriliyor; biraz sonra tekrar bakın.')
            return
        update['busy'] = True
        try:
            found = updater.check(VERSION)
        except Exception as error:
            log.info('update check failed: %s: %s', type(error).__name__, redact(str(error))[:160])
            if manual:
                reason = str(error) if isinstance(error, updater.UpdateError) else 'İnternet bağlantısını kontrol edin.'
                show('Güncellemeler denetlenemedi.\n\n' + reason, error=True)
            return
        finally:
            update['busy'] = False
        update['available'] = found
        ui.set(ui.state, ui.text)  # menu shows/hides "Yeni sürüm hazır"
        if found is None:
            log.info('update check: up to date')
            if manual:
                show('En güncel sürümü kullanıyorsunuz (D-Tunnel ' + VERSION + ').')
            return
        log.info('update available: %s', found['surum'])
        if manual:
            install_update()
        elif settings().get('bildirilen_surum') != found['surum']:
            _quiet(settings, {'bildirilen_surum': found['surum']})  # one notice per new version, never a window
            ui.notify('D-Tunnel ' + found['surum'] + ' hazır. Kurmak için simge menüsü > Güncellemeler.')

    def install_update():
        found = update['available']
        if found is None:
            check_updates(manual=True)
            return
        notes = next((e for e in found['notlar'] if e['surum'] == found['surum']), None)
        lines = ((notes['yeni'] + notes['duzeltilen']) if notes else [])[:6]
        summary = ''.join('\n• ' + line for line in lines)
        if not ask('D-Tunnel ' + found['surum'] + ' hazır (şu an ' + VERSION + ').' +
                   ('\n\nYenilikler:' + summary if summary else '') +
                   "\n\nŞimdi kurayım mı? Discord birkaç saniyeliğine kapanıp tünelle yeniden açılır. "
                   "Sesli sohbetteyseniz önce 'Hayır' deyip sonra kurabilirsiniz."):
            return
        if update['busy']:
            return
        update['busy'] = True
        note = {'text': None, 'before': ui.text}

        def status(text):
            note['text'] = text
            ui.set(ui.state, text)

        def body():  # own thread: the menu (quit, uninstall…) stays usable during the download
            try:
                last = [-1]

                def progress(percent):
                    if percent // 10 != last[0]:
                        last[0] = percent // 10
                        status('Güncelleme indiriliyor… %' + str(min(percent, 100)))
                status('Güncelleme indiriliyor…')
                path = updater.download(found, state_root() / 'guncelleme', progress)
                status('Güncelleme kuruluyor…')
                log.info('update %s downloaded and verified; starting installer', found['surum'])
                updater.start_install(path, found)  # the installer closes this app with the 'kapat' request
                for _ in range(90):
                    if app['exit']:
                        return
                    time.sleep(1)
                log.info('update installer did not take over')
                raise RuntimeError('Güncelleme başlatılamadı (virüs koruması engellemiş olabilir). '
                                   'Daha sonra tekrar deneyin.')
            except Exception as error:
                log.info('update failed: %s: %s', type(error).__name__, redact(str(error))[:160])
                show(str(error) or 'Güncelleme yapılamadı.', error=True)
            finally:
                update['busy'] = False
                if not app['exit'] and ui.text == note['text']:
                    ui.set(ui.state, 'Açık — Discord tünelle çalışıyor' if ui.state == 'running' else note['before'])
        threading.Thread(target=body, daemon=True).start()

    def show_notes():
        found = update['available']
        entries = updater.merge_notes(updater.bundled_notes(), found['notlar'] if found else [])
        import base64
        import io

        def logo_uri():  # embedded: the page works wherever the browser opens it
            buffer = io.BytesIO()
            tray_module.make_logo(112).save(buffer, 'PNG')
            return 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')
        page = state_root() / 'neler-yeni.html'
        page.write_text(updater.notes_html(entries, VERSION, found['surum'] if found else None,
                                           _quiet(logo_uri)), encoding='utf-8')
        open_url(str(page))

    def toggle_auto_update():
        settings({'oto_guncelleme': not settings().get('oto_guncelleme', True)})

    def chosen_browser():
        names = [b[0] for b in _quiet(installed_browsers) or []]
        choice = settings().get('browser')
        return choice if choice in names else (names[0] if names else None)

    ui = Tray(VERSION, {'report': problem_report, 'autostart': toggle_autostart, 'start': start_tunnel,
                        'stop': stop_tunnel, 'browser': tunnel_browser, 'close_all': close_all,
                        'copied': open_copied_link, 'choose_browser': choose_browser,
                        'general': general_browser, 'general_off': general_off,
                        'show_discord': lambda: show_discord(session_discord(), CURRENT['port']),
                        'hide_discord': lambda: hide_discord(session_discord()),
                        'dock': toggle_dock_hidden, 'dock_on': lambda: bool(settings().get('dock_gizle')),
                        'dock_needs_permission': lambda: (not WINDOWS and bool(settings().get('dock_gizle'))
                                                          and _quiet(discord_data_readable) is False),
                        'mac': not WINDOWS,
                        'general_on': lambda: GENERAL['server'] is not None,
                        'chosen_browser': chosen_browser,
                        'browsers': [b[0] for b in _quiet(installed_browsers) or []],
                        'quit': quit_app, 'uninstall': do_uninstall,
                        'update_check': lambda: check_updates(manual=True), 'update_install': install_update,
                        'notes': show_notes, 'auto_update': toggle_auto_update,
                        'report_on': error_report.enabled, 'auto_report': toggle_auto_report,
                        'auto_report_on': lambda: settings().get(error_report.CONSENT_KEY) is True,
                        'auto_update_on': lambda: bool(settings().get('oto_guncelleme', True)),
                        'update_available': lambda: (update['available'] or {}).get('surum')},
              lambda: _quiet(autostart_enabled) or False, lambda: app['running'])

    def worker():
        if WINDOWS and getattr(sys, 'frozen', False):
            # Windows registers the icon a moment after it appears; then show it next to the clock.
            def promote():
                for _ in range(10):
                    time.sleep(3)
                    if _quiet(promote_tray_icon, Path(sys.executable).resolve()):
                        log.info('tray icon shown next to the clock')
                        return
            threading.Thread(target=promote, daemon=True).start()

        def listen():
            # Wishes from another copy of the app: icon clicked again, or uninstall from Settings.
            started = time.time() - 5  # a wish left by an earlier run does not count; one sent at startup does
            while not app['exit']:
                time.sleep(1.5)
                what = _quiet(take_request, folder, started)
                if what == 'ac':
                    if app['running']:
                        REASK.set()
                        if not WINDOWS:
                            _quiet(show_discord, session_discord(), CURRENT['port'])
                    else:
                        wake.set()
                elif what == 'kapat':
                    log.info('closing on request (update or uninstall)')
                    close_all()
                    return
        threading.Thread(target=listen, daemon=True).start()

        def updates_in_background():
            # Only while the app runs (no separate watcher): shortly after start, then once a day.
            previous = settings().get('son_surum')
            if previous != VERSION:
                _quiet(settings, {'son_surum': VERSION})
                if previous:
                    ui.notify('D-Tunnel ' + VERSION + ' sürümüne güncellendi. Yenilikler: Güncellemeler > Neler yeni.')
            time.sleep(60)
            if previous and previous != VERSION:  # the installer that started us has exited by now
                _quiet(updater.clear_downloads, state_root() / 'guncelleme')
            while not app['exit']:
                if settings().get('oto_guncelleme', True):
                    _quiet(check_updates)
                for _ in range(24 * 60):
                    if app['exit']:
                        return
                    time.sleep(60)
        threading.Thread(target=updates_in_background, daemon=True).start()
        first = True
        while not app['exit']:
            if not first:
                ui.set('stopped', 'Kapalı — tünel durduruldu')
                wake.wait(); wake.clear()
                if app['exit']:
                    break
            LAUNCH['folder'] = state_root()
            LAUNCH['dock_hidden'] = False  # Discord ignores NODE_OPTIONS (tested 0.4.1 on Mac)
            LAUNCH['dock_patch'] = False
            if not WINDOWS:
                _quiet(restore_dock_patch)  # never leave a patch from a crash behind
                if settings().get('dock_gizle'):
                    if not discord_data_readable():
                        log.info('dock patch needs Full Disk Access')
                        # Ask once per version (a new build needs the permission again); never nag every start.
                        first_time = settings().get('tam_disk_soruldu') != VERSION
                        if first_time:
                            _quiet(settings, {'tam_disk_soruldu': VERSION})
                        if first_time and ask("Discord'u Dock'tan gizlemek için D-Tunnel'a 'Tam Disk Erişimi' izni gerekiyor.\n\n" +
                               FULL_DISK_HELP):
                            _quiet(open_full_disk_access_settings)
                    set_dock_state(state_root(), True)
                    LAUNCH['dock_patch'] = bool(_quiet(apply_dock_patch, state_root()))
                    log.info('dock patch applied: %s', LAUNCH['dock_patch'])
            ev = threading.Event(); ev.keep_discord = False
            app['stop'], app['running'] = ev, True
            wake.clear()  # a click that arrived before this start is already served by it
            ui.set('starting', 'Bağlanıyor…')
            natural = False
            try:
                run_bounded(supervise(autostart=autostart and first, ui=ui, stop=ev))
                natural = not ev.is_set()  # Discord was closed by the user
            except Exception as error:
                log.info('stopped with error: %s: %s', type(error).__name__, redact(str(error))[:200])
                ui.set('error', 'Hata — tünel kapalı')
                text = str(error) or ('Bağlantı zaman aşımına uğradı.' if isinstance(error, TimeoutError)
                                      else 'Beklenmeyen hata (' + type(error).__name__ + ').')
                show(text + '\n\nTünel kapalı. Simge menüsünden "Tüneli başlat" ile yeniden deneyin.', error=True)
                report_tunnel_error(error, text)
            finally:
                app['running'] = False
                if not WINDOWS and LAUNCH.get('dock_patch'):
                    _quiet(restore_dock_patch)  # loader file back to original; running Discord keeps its state
                if app.get('general_window'):
                    # The general listener closed with the tunnel; close its browser window too.
                    _quiet(close_general_browsers, state_root())
                    app['general_window'] = False
            first = False
            if app.pop('restart', False):
                wake.set()  # dock setting changed: start again so Discord loads with it
            if natural:
                break  # Discord closed: the app closes with it, as before
        if app.get('uninstalled') and not WINDOWS:  # Windows: the clean-up script runs after we exit
            remove_status_and_empty_folder(folder)
    ui.run(worker)
    # Leftover daemon threads (a slow process query) must not keep a closed app in memory.
    if getattr(sys, 'frozen', False):
        os._exit(0)


def self_test():
    # No network, processes, GUI, installation, or state writes.
    assert allowed_target('123456789012345678.discordsays.com',443)
    assert allowed_target('test.discord.media',2096)
    assert not allowed_target('example.invalid',443)
    assert not valid_https_destination(LOOPBACK,443)
    env = child_environment({'PATH':'synthetic','ALL_PROXY':'old'},54321)
    assert env['PATH']=='synthetic' and env['ALL_PROXY']=='socks5://'+LOOPBACK+':54321'
    # CA proof without host trust: only the bundled public roots, nothing from the host.
    bundle = bundled_cafile()
    frozen = getattr(sys, 'frozen', False)
    if frozen:
        home = next((p for p in Path(sys.executable).resolve().parents if p.suffix == '.app'),
                    Path(getattr(sys, '_MEIPASS', sys.executable)).resolve())
        assert bundle and Path(bundle).is_file() and Path(bundle).resolve().is_relative_to(home), \
            'CA bundle must ship inside the app'
        assert bundled_byedpi() is not None, 'ByeDPI must ship inside the app'
        assert (updater.bundled_notes() or [{}])[0].get('surum') == VERSION, 'release notes must ship inside the app'
    only_bundle = trusted_context(use_default=False)
    assert only_bundle.verify_mode == ssl.CERT_REQUIRED and only_bundle.check_hostname
    roots = only_bundle.cert_store_stats()['x509_ca']
    names = {part[0][1] for cert in only_bundle.get_ca_certs() for part in cert['subject']
             if part[0][0] == 'commonName'}
    assert roots >= 50 and 'ISRG Root X1' in names, 'bundled public roots missing'
    default = trusted_context()
    assert default.verify_mode == ssl.CERT_REQUIRED and default.check_hostname
    return {'version':VERSION,'offline_self_test':'PASS','platform':sys.platform,
            'network_tested':False,'installed':False,
            'byedpi_bundled': bundled_byedpi() is not None,
            'notes_bundled': bool(updater.bundled_notes()), 'update_seal': updater.public_key() is not None,
            'tray_available': tray_module.pystray is not None,
            'ca_bundled_roots':roots,'ca_default_plus_bundle_roots':default.cert_store_stats()['x509_ca'],
            'tls_verify':'CERT_REQUIRED+check_hostname'}


def main():
    if '--yes' in sys.argv:  # unattended: answer every question "Evet", no dialogs
        os.environ['DT_ASSUME_YES'] = '1'
    if '--self-test' in sys.argv:
        value = json.dumps(self_test())
        if '--report' in sys.argv:
            Path(sys.argv[sys.argv.index('--report')+1]).write_text(value,encoding='utf-8')
        elif sys.stdout:
            print(value)
        return
    try:
        setup_logging(state_root())
    except OSError:
        pass
    try:
        installed_mac = False
        if not WINDOWS and getattr(sys, 'frozen', False):
            bundle, data = current_bundle(), _quiet(read_marker, state_root()) or {}
            # Installed = running from Applications and already set up for this copy/version.
            installed_mac = (in_applications(bundle) and data.get('version') == VERSION and
                             bool(data.get('app')) and same_path(data['app'], bundle))
        if '--uninstall' in sys.argv:
            uninstall()
        elif '--update' in sys.argv:
            mount = sys.argv[sys.argv.index('--dmg-mount') + 1] if '--dmg-mount' in sys.argv[:-1] else None
            try:
                install(update=True, dmg_mount=mount)
            except Exception:
                if mount and not WINDOWS:
                    _quiet(updater.detach_later, mount, os.getpid())
                raise
        elif '--launch' in sys.argv or installed_mac:
            run_app(autostart='--autostart' in sys.argv)
        else:
            install()
    except Exception as error:
        show(str(error), error=True)


if __name__ == '__main__':
    main()

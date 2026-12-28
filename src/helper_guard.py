"""The tunnel helper (ByeDPI) must never outlive the app.

Up to 0.5.3 the helper was only stopped by the app's own clean-up code. That code does not run when the app
is ended from outside: macOS "Quit & Reopen" (after a permission change), logout, Force Quit, a crash. Each
time one helper stayed behind. Now the operating system tells us that the app is gone:

- macOS: a tiny /bin/sh guard waits on a pipe held by the app. The pipe closes however the app ends.
- Windows: the helper sits in a job object that Windows closes together with the app.

`stop_orphans` ends helpers left behind by older versions. Only our own bundled file, started with our own
arguments, by this user, and without a parent app qualifies; anything uncertain is left alone.
"""
import os
import plistlib
import re
import signal
import subprocess
import time
from pathlib import Path

from platform_support import LOOPBACK, WINDOWS, headless, mac_process_path, run

# $1 = helper pid, $2 = helper program. A line on stdin means "stopped normally"; end of file means the app died.
# The helper is only ended while it still is that program and has no parent any more (a reused pid is safe).
GUARD_SCRIPT = r'''
trap '' HUP INT TERM
IFS= read -r word && exit 0
same() { [ "$(/bin/ps -ww -o comm= -p "$1" 2>/dev/null)" = "$2" ]; }
orphan() { same "$1" "$2" && [ "$(/bin/ps -o ppid= -p "$1" 2>/dev/null | /usr/bin/tr -d ' ')" = 1 ]; }
n=0
until orphan "$1" "$2"; do
  same "$1" "$2" || exit 0
  n=$((n+1)); [ $n -ge 20 ] && exit 0
  /bin/sleep 0.2
done
kill -TERM "$1"
n=0
while orphan "$1" "$2"; do
  n=$((n+1)); [ $n -ge 15 ] && { kill -KILL "$1"; exit 0; }
  /bin/sleep 0.2
done
'''


class _MacGuard:
    def __init__(self, child, binary):
        self.process = subprocess.Popen(['/bin/sh', '-c', GUARD_SCRIPT, 'dtunnel-guard', str(child.pid), str(binary)],
                                        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, start_new_session=True)

    def release(self):
        try:
            self.process.stdin.write(b'ok\n')
            self.process.stdin.close()
        except OSError:
            pass  # the guard is already gone
        self.process.wait(timeout=3)


class _WindowsGuard:
    def __init__(self, child, binary):
        import ctypes
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                        ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                        ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
                        ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD),
                        ('SchedulingClass', wintypes.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [('BasicLimitInformation', Basic), ('IoInfo', ctypes.c_uint64 * 6),
                        ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                        ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel = kernel
        self.job = kernel.CreateJobObjectW(None, None)
        if not self.job:
            raise OSError(ctypes.get_last_error(), 'job object')
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        # Only the helper goes into the job: the app itself and the update installer stay outside.
        if not (kernel.SetInformationJobObject(self.job, 9, ctypes.byref(info), ctypes.sizeof(info))
                and kernel.AssignProcessToJobObject(self.job, int(child._handle))):
            error = ctypes.get_last_error()
            self.release()
            raise OSError(error, 'job object')

    def release(self):
        job, self.job = self.job, None
        if job:
            self.kernel.CloseHandle(job)


def attach(child, binary):
    """Tie the helper's life to ours. Call `release()` on the result after the helper was stopped normally."""
    return (_WindowsGuard if WINDOWS else _MacGuard)(child, binary)


BUNDLED = 'Contents/Frameworks/byedpi/ciadpi'
BUNDLE_IDS = ('app.dtunnel', 'local.discordtunnel.pilot')  # now, and before 0.5.0


def _our_bundle(bundle):
    """The package names itself D-Tunnel in its Info.plist; a similar folder or file name is not enough."""
    try:
        with open(bundle / 'Contents/Info.plist', 'rb') as source:
            return plistlib.load(source).get('CFBundleIdentifier') in BUNDLE_IDS
    except Exception:  # missing, unreadable or damaged: not proven to be ours
        return False


def _ours(path, binary, backup_dir):
    """The real program file (asked from the kernel) is our bundled helper: installed copy or a kept old version."""
    if not path or not str(path).endswith('/' + BUNDLED):
        return False
    try:
        path = Path(path).resolve()
        if not _our_bundle(path.parents[3]):
            return False
        if binary is not None and path == Path(binary).resolve():
            return True
        # Kept old versions are named 'D-Tunnel.app.previous-…' (see copy_mac_bundle, retire_other_copies).
        return (backup_dir is not None and '.app.previous-' in path.parents[3].name
                and path.parents[4] == Path(backup_dir).resolve())
    except (OSError, IndexError):
        return False


def find_orphans(binary, backup_dir, presets):
    """Pids of our own helpers whose app is gone. macOS only."""
    result = run(['/bin/ps', '-axww', '-o', 'pid=,ppid=,uid=,command='])
    shape = re.compile(r'\s*(\d+)\s+1\s+' + str(os.getuid()) + r'\s+.*/ciadpi -i ' + re.escape(LOOPBACK) +
                       r' -p \d+ (.+?)\s*')
    found = []
    for line in result.stdout.splitlines():
        match = shape.fullmatch(line)
        if match and tuple(match[2].split()) in presets and _ours(mac_process_path(int(match[1])), binary, backup_dir):
            found.append(int(match[1]))
    return found


def stop_orphans(binary, backup_dir, presets):
    """End helpers left behind by an app that is gone; returns how many. Never runs in tests (DT_HEADLESS)."""
    if WINDOWS or headless():
        return 0
    return _stop(lambda: find_orphans(binary, backup_dir, presets))


def _stop(find, wait=2.0):
    first = find()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in set(find()) & set(first):  # looked up again right before each signal
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
        end = time.monotonic() + wait
        while time.monotonic() < end and set(find()) & set(first):
            time.sleep(.1)
    return len(first)

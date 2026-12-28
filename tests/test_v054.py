import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""0.5.4: the tunnel helper never outlives the app. Real processes, but only ones these tests start:
a small stand-in for ByeDPI in a temp folder. The installed app, its helpers and Discord are never looked at."""
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import helper_guard as hg
import portable_app as app
from platform_support import LOOPBACK

SRC = str(Path(app.__file__).resolve().parent)
FAKE_HELPER = r'''
#include <arpa/inet.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
int main(int argc, char **argv) {
  if (getenv("FAKE_STUBBORN")) signal(SIGTERM, SIG_IGN);
  for (int i = 1; i + 1 < argc; i++) if (!strcmp(argv[i], "-p")) {
    struct sockaddr_in a = {0}; int s = socket(AF_INET, SOCK_STREAM, 0);
    a.sin_family = AF_INET; a.sin_port = htons(atoi(argv[i + 1])); a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(s, (void *)&a, sizeof a) || listen(s, 5)) return 1;
  }
  alarm(60); for (;;) pause();
}
'''
# The "app": starts the helper through the real start function, says its pid, then waits to be ended.
FAKE_APP = '''
import asyncio, sys, time
sys.path.insert(0, sys.argv[1])
import portable_app as app
child, port = asyncio.run(app.start_owned_upstream(sys.argv[2], app.PRESETS[0]))
print(child.pid, flush=True)
if sys.argv[3] == 'normal':
    guard = app.GUARDS[child].process
    app.stop_owned(child)
    print('released', guard.returncode, len(app.GUARDS), flush=True)
elif sys.argv[3] == 'macquit':
    from AppKit import NSApplication
    ns = NSApplication.sharedApplication(); ns.setActivationPolicy_(2)
    ns.terminate_(None)
time.sleep(60)
'''


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def gone(pid, seconds=8):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not alive(pid):
            return True
        time.sleep(.05)
    return False


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('cc'), 'macOS with a C compiler only')
class MacHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        source = cls.root / 'fake.c'
        source.write_text(FAKE_HELPER)
        cls.binary = cls.root / 'D-Tunnel.app' / hg.BUNDLED
        cls.binary.parent.mkdir(parents=True)
        subprocess.run(['cc', '-o', str(cls.binary), str(source)], check=True, capture_output=True, timeout=60)
        cls.backups = cls.root / 'onceki-surumler.noindex'
        cls.name(cls.binary, 'app.dtunnel')

    @staticmethod
    def name(helper, bundle_id):
        (helper.parents[2] / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier': bundle_id}))

    def copy(self, relative):
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.binary, target)
        return target

    def fake_app(self, how, **env):
        process = subprocess.Popen([sys.executable, '-c', FAKE_APP, SRC, str(self.binary), how],
                                   stdout=subprocess.PIPE, text=True, env={**os.environ, **env})
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        helper = int(process.stdout.readline())
        self.addCleanup(lambda: alive(helper) and os.kill(helper, signal.SIGKILL))
        return process, helper

    def orphan(self, binary, *args):
        """A helper whose parent is gone, as 0.5.3 left it behind (no guard)."""
        out = subprocess.run([sys.executable, '-c',
                              'import subprocess,sys;print(subprocess.Popen(sys.argv[1:],stdout=subprocess.DEVNULL,'
                              'stderr=subprocess.DEVNULL).pid)', str(binary), *args],
                             capture_output=True, text=True, timeout=20)
        pid = int(out.stdout)
        self.addCleanup(lambda: alive(pid) and os.kill(pid, signal.SIGKILL))
        return pid

    def ours(self):
        return ('-i', LOOPBACK, '-p', str(app.free_port()), *app.PRESETS[0])

    def test_helper_ends_when_the_app_is_killed(self):
        process, helper = self.fake_app('wait')
        self.assertTrue(alive(helper))
        process.kill()
        self.assertTrue(gone(helper))

    def test_helper_ends_when_macos_quits_the_app(self):
        try:
            import AppKit  # noqa: F401
        except ImportError:
            self.skipTest('pyobjc missing')
        process, helper = self.fake_app('macquit')
        self.assertEqual(process.wait(timeout=10), 0)
        self.assertTrue(gone(helper))

    def test_helper_that_ignores_the_request_is_still_ended(self):
        process, helper = self.fake_app('wait', FAKE_STUBBORN='1')
        process.kill()
        self.assertTrue(gone(helper, 12))

    def test_normal_stop_lets_the_guard_go(self):
        process, helper = self.fake_app('normal')
        self.assertEqual(process.stdout.readline().split(), ['released', '0', '0'])
        self.assertFalse(alive(helper))

    def test_guard_leaves_another_program_alone(self):
        # The pid now belongs to something else: same pid, different program name.
        other = self.orphan(self.copy('baska/ciadpi'), *self.ours())
        guard = hg.attach(Mock(pid=other), self.binary)
        guard.process.stdin.close()  # as if the app died
        guard.process.wait(timeout=10)
        self.assertTrue(alive(other))

    def test_leftovers_of_installed_and_older_copies_are_stopped(self):
        old = self.copy('onceki-surumler.noindex/D-Tunnel.app.previous-.DTunnel-install-ab12cd34/' + hg.BUNDLED)
        self.name(old, 'local.discordtunnel.pilot')
        pids = [self.orphan(self.binary, *self.ours()), self.orphan(old, *self.ours())]
        find = lambda: hg.find_orphans(self.binary, self.backups, app.PRESETS)
        self.assertEqual(sorted(find()), sorted(pids))
        self.assertEqual(hg._stop(find), 2)
        self.assertFalse(any(alive(pid) for pid in pids))

    def test_leftover_that_ignores_the_request_is_ended(self):  # the real ByeDPI ignores SIGTERM
        with patch.dict(os.environ, {'FAKE_STUBBORN': '1'}):
            pid = self.orphan(self.binary, *self.ours())
        self.assertEqual(hg._stop(lambda: hg.find_orphans(self.binary, self.backups, app.PRESETS), wait=.5), 1)
        self.assertTrue(gone(pid, 2))

    def test_only_our_own_orphans_are_found(self):
        foreign = self.orphan(self.copy('SplitWire-Turkey.app/' + hg.BUNDLED), *self.ours())
        other = self.copy('onceki-surumler.noindex/Other.app.previous-1/' + hg.BUNDLED)
        self.name(other, 'example.other')
        (other.parents[2] / 'MacOS').mkdir()
        (other.parents[2] / 'MacOS/DTunnel').write_text('x')  # a matching file name proves nothing
        unknown = self.orphan(other, *self.ours())
        by_hand = self.orphan(self.binary, '-i', LOOPBACK, '-p', str(app.free_port()), '--split', '9')
        process, in_use = self.fake_app('wait')  # its app is still running
        self.assertTrue(all(alive(pid) for pid in (foreign, unknown, by_hand, in_use)))
        self.assertEqual(hg.find_orphans(self.binary, self.backups, app.PRESETS), [])
        self.assertEqual(hg.find_orphans(other, None, app.PRESETS), [])  # not even at the installed place

    def test_clean_up_is_inert_in_tests(self):
        with patch('helper_guard.run') as run:
            self.assertEqual(hg.stop_orphans(self.binary, self.backups, app.PRESETS), 0)
        run.assert_not_called()


@unittest.skipUnless(sys.platform == 'win32', 'Windows only')
class WindowsHelperTests(unittest.TestCase):
    CODE = ('import subprocess,sys,time;sys.path.insert(0,sys.argv[1]);import helper_guard as hg;'
            'c=subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"]);'
            'g=hg.attach(c,sys.executable) if sys.argv[2]=="guard" else None;print(c.pid,flush=True);time.sleep(60)')

    def child_after_kill(self, mode):
        from platform_support import process_alive
        process = subprocess.Popen([sys.executable, '-c', self.CODE, SRC, mode], stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.stdout.close)
        pid = int(process.stdout.readline())
        self.assertTrue(process_alive(pid))
        process.kill()
        process.wait()
        end = time.monotonic() + 5
        while time.monotonic() < end and process_alive(pid):
            time.sleep(.05)
        left = process_alive(pid)
        if left:
            subprocess.run(['taskkill.exe', '/PID', str(pid), '/F'], capture_output=True)
        return left

    def test_helper_ends_with_the_app(self):
        self.assertFalse(self.child_after_kill('guard'))

    def test_without_the_guard_it_would_stay(self):
        self.assertTrue(self.child_after_kill('none'))


class GuardFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_tunnel_still_starts_without_a_guard(self):
        child = Mock(); child.pid = 777; child.poll.return_value = None
        with patch('portable_app.free_port', return_value=55555), \
                patch('portable_app.subprocess.Popen', return_value=child), \
                patch('portable_app.listener_owned', return_value=True), \
                patch('portable_app.helper_guard.attach', side_effect=OSError('synthetic')), \
                patch('portable_app.bridge.UPSTREAM_PORT', 1):
            self.assertEqual(await app.start_owned_upstream(Path('synthetic/ciadpi'), ()), (child, 55555))
        self.assertNotIn(child, app.GUARDS)


if __name__ == '__main__':
    unittest.main()

import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
import tempfile
import unittest
from pathlib import Path

import portable_app as app


class SecondCopyTests(unittest.TestCase):
    def test_request_round_trip_and_single_use(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            self.assertIsNone(app.take_request(folder))
            app.send_request(folder, 'ac')
            self.assertEqual(app.take_request(folder), 'ac')
            self.assertIsNone(app.take_request(folder))
            app.send_request(folder, 'ac'); app.send_request(folder, 'kapat')
            self.assertEqual(app.take_request(folder), 'kapat')  # uninstall wins
            self.assertEqual(app.take_request(folder), 'ac')
            app.send_request(folder, 'kapat')
            import time
            self.assertIsNone(app.take_request(folder, since=time.time() + 60))  # stale: dropped
            self.assertIsNone(app.take_request(folder))

    def test_app_running_follows_the_app_lock(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            self.assertFalse(app.app_running(folder))
            with app.SingleInstance(folder / 'app.lock'):
                self.assertTrue(app.app_running(folder))
            self.assertFalse(app.app_running(folder))

    def test_wait_until(self):
        self.assertTrue(app.wait_until(lambda: True, 0))
        self.assertFalse(app.wait_until(lambda: False, 0))



class WindowsLauncherTests(unittest.TestCase):
    """Dec 2026: Discord's shortcuts run <root>/Discord.exe (new launcher); Update.exe is the old way."""

    def launch(self, files, distribution=None):
        import platform_support as ps
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for name in files:
                (root / name).parent.mkdir(exist_ok=True)
                (root / name).write_bytes(b'synthetic')
            signed = {'status': 'Valid', 'subject': 'CN=Discord Inc., O=Discord Inc., C=US', 'product': 'Discord'}
            with patch.object(ps, 'WINDOWS', True), patch('platform_support.powershell', return_value=signed), \
                    patch('platform_support.subprocess.Popen') as popen:
                ps.launch_discord(root, 54321, distribution)
            argv = popen.call_args[0][0]
            env = popen.call_args[1]['env']
            return [Path(argv[0]).name] + argv[1:], env

    def test_new_launcher_is_preferred_and_gets_tunnel_settings(self):
        argv, env = self.launch(['Discord.exe', 'Update.exe'])
        self.assertEqual(argv[0], 'Discord.exe')
        self.assertEqual(argv[1:4], ['--processStart', 'Discord.exe', '--process-start-args'])
        self.assertIn('54321', argv[4])
        self.assertIn('54321', env['HTTPS_PROXY'])  # Discord's updater reads this, not --proxy-server

    def test_old_install_falls_back_to_update_exe(self):
        argv, _ = self.launch(['Update.exe', 'app-1.0.9/Discord.exe'])
        self.assertEqual(argv[0], 'Update.exe')

    def test_new_client_is_kept_only_when_it_was_running(self):
        argv, _ = self.launch(['Discord.exe'], 'phoenix')
        self.assertEqual(argv[1], '--distribution=phoenix')
        argv, _ = self.launch(['Discord.exe'])
        self.assertNotIn('--distribution=phoenix', argv)
        argv, _ = self.launch(['Update.exe', 'app-1.0.9/Discord.exe'], 'phoenix')
        self.assertNotIn('--distribution=phoenix', argv)

    def test_unsigned_launcher_is_refused(self):
        import platform_support as ps
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'Discord.exe').write_bytes(b'synthetic')
            for facts in ({'status': 'NotSigned', 'subject': ''},
                          {'status': 'Valid', 'subject': 'CN=x, O=Other, OU="a, O=Discord Inc."'}):  # a lookalike
                with self.subTest(facts=facts), patch.object(ps, 'WINDOWS', True), \
                        patch('platform_support.powershell', return_value=facts):
                    with self.assertRaises(RuntimeError):
                        ps.discord_launcher(root)


if __name__ == '__main__':
    unittest.main()

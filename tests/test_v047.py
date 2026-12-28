import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
import unittest
from contextlib import ExitStack
from unittest.mock import Mock

import portable_app as app
from test_v020 import lifecycle_patches

def helper(exits_after=None):
    child = Mock()
    calls = {'n': 0}

    def poll():
        calls['n'] += 1
        return 1 if exits_after is not None and calls['n'] > exits_after else None
    child.poll.side_effect = poll
    return child


class SelfRepairTests(unittest.IsolatedAsyncioTestCase):
    async def test_dead_helper_is_restarted_without_touching_discord(self):
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False] + [True] * 20 + [False] * 10,
                                  clock=range(0, 100000, 7))
            first, second = helper(exits_after=3), helper()
            m['start_owned_upstream'].side_effect = [(first, 1), (second, 2)]
            await app.supervise()
            self.assertEqual(m['start_owned_upstream'].await_count, 2)
            m['stop_owned'].assert_any_call(first)  # its guard is let go
            m['quit_discord'].assert_not_called()
            m['launch_discord'].assert_called_once()

    async def test_adopted_helper_that_keeps_dying_stops_with_a_clear_message(self):
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False] + [True] * 60, clock=range(0, 100000, 7))
            m['start_owned_upstream'].side_effect = lambda *_: (helper(exits_after=3), 1)
            with self.assertRaises(RuntimeError) as caught:
                await app.supervise()
            self.assertIn('virüs', str(caught.exception))
            self.assertEqual(m['start_owned_upstream'].await_count, 4)
            m['quit_discord'].assert_not_called()

    async def test_tunnel_that_stops_working_switches_method(self):
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False] + [True] * 40 + [False] * 10,
                                  clock=range(0, 100000, 100))
            first, second = helper(), helper()
            m['start_owned_upstream'].side_effect = [(first, 1), (second, 2)]
            answers = iter([True, False, False, True] + [True] * 50)
            m['test_transport'].side_effect = lambda *_: next(answers)
            await app.supervise()
            self.assertEqual(m['start_owned_upstream'].await_count, 2)
            m['stop_owned'].assert_any_call(first)
            m['quit_discord'].assert_not_called()


class ReportPrivacyTests(unittest.TestCase):
    def test_redact_removes_user_name_ids_and_queries(self):
        from pathlib import Path
        name = Path.home().name
        line = ('C:\\Users\\' + name.upper() + '\\x "https://updates.discord.com/m?install_id=11-22&c=s" '
                '"install_id": "33" token=abc synthetic@example.com')
        clean = app.redact(line)
        if len(name) >= 2:
            self.assertNotIn(name.lower(), clean.lower())
        for secret in ('11-22', '"33"', 'abc', 'synthetic@example.com'):
            self.assertNotIn(secret, clean)
        self.assertIn('updates.discord.com/m', clean)

    def test_report_log_is_redacted(self):
        import tempfile, zipfile, report
        from pathlib import Path
        name = Path.home().name
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            (folder / report.LOG_NAME).write_text('debug C:\\Users\\' + name + '\\x token=zz synthetic@example.com\n',
                                                  encoding='utf-8')
            path = report.build_report(folder, folder / 'out', {'version': 'test'})
            text = zipfile.ZipFile(path).read(report.LOG_NAME).decode('utf-8')
        if len(name) >= 2:
            self.assertNotIn(name, text)
        self.assertNotIn('zz', text)
        self.assertNotIn('synthetic@example.com', text)


if __name__ == '__main__':
    unittest.main()

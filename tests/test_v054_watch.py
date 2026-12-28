import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""0.5.4: no false "Discord without tunnel" alarm, one question per session, and sleep is not a failure.
All process lists, times and versions are synthetic; no real process is queried."""
import subprocess
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

import platform_support as ps
import portable_app as app
from test_v020 import lifecycle_patches


def row(folder, *args):
    """One Discord.exe as Windows reports it."""
    path = 'C:\\synthetic\\Discord\\' + (folder + '\\' if folder else '') + 'Discord.exe'
    return {'ExecutablePath': path, 'ProcessId': 7, 'CommandLine': ' '.join((path,) + args)}


OURS = ps.proxy_argument(54321)  # the port used by lifecycle_patches
TUNNELLED = row('app-1.0.1', OURS)
PLAIN = row('app-1.0.2')
STARTER = row('')


class DiscordStateTests(unittest.TestCase):
    def state(self, *rows):
        with patch.object(ps, 'WINDOWS', True), patch.object(ps, 'powershell', return_value=list(rows)), \
                patch.object(ps, 'owned_discord', return_value=True):
            return ps.discord_proxied(Path('x'), 54321)

    def test_table(self):
        unreadable = dict(PLAIN, CommandLine=None)
        helper = row('app-1.0.1', '--type=renderer')
        for rows, expected in (([TUNNELLED], True), ([PLAIN], False), ([TUNNELLED, helper], True),
                               ([TUNNELLED, STARTER], True),  # the starter is not a client
                               ([STARTER], None), ([], None), ([unreadable], None),
                               ([TUNNELLED, PLAIN], None),  # a second copy: uncertain, not "without"
                               ([row('phoenix-2.0.1')], False), ([row('phoenix-2.0.1', OURS)], True),
                               # the starter carries our setting only as text for the client
                               ([row('', '--process-start-args', OURS), PLAIN], False),
                               ([row('app-1.0.1', ps.proxy_argument(5432))], False),
                               ([row('app-1.0.1', OURS + '0')], False)):
            with self.subTest(rows=rows):
                self.assertIs(self.state(*rows), expected)

    def test_log_text_has_kinds_and_switch_names_only(self):
        self.state(TUNNELLED, row('app-1.0.2', '--url', 'discord://secret/123'),
                   row('', '--processStart', 'Discord.exe'))
        self.assertEqual(ps.SEEN['text'], 'app:none --url, app:tunnel, root:none --processStart')

    def test_failed_query_leaves_no_old_result(self):
        self.state(TUNNELLED, PLAIN)
        with patch.object(ps, '_discord_mains', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            ps.discord_proxied(Path('x'), 54321)
        self.assertEqual(ps.SEEN, {'text': 'unreadable'})


class UntunnelledQuestionTests(unittest.IsolatedAsyncioTestCase):
    async def watch(self, rows, passes, answer=False, ui=None, transport=None, running=None):
        """The real watch loop and detection on synthetic process lists: rows(n) = list at the n-th reading."""
        self.addCleanup(app.REASK.clear)
        real_ask, readings = app.ask_in_background, iter(range(10**6))

        def ask_now(message):  # the loop does not really pause here, so wait for the question's thread
            box = real_ask(message)
            end = time.monotonic() + 5
            while 'yes' not in box and time.monotonic() < end:
                time.sleep(.001)
            return box
        with ExitStack() as stack:
            m = lifecycle_patches(stack, clock=range(0, 10**6, 7),
                                  running=running or [False] + [True] * passes + [False] * 10)
            m['discord_proxied'].side_effect = ps.discord_proxied
            if transport:
                m['test_transport'].side_effect = transport
            m['ask'].side_effect = answer if callable(answer) else lambda *_: answer
            for item in (patch.object(ps, 'WINDOWS', True), patch.object(ps, 'owned_discord', return_value=True),
                         patch.object(ps, 'powershell', side_effect=lambda *_: rows(next(readings))),
                         patch('portable_app.ask_in_background', side_effect=ask_now)):
                stack.enter_context(item)
            logs = stack.enter_context(self.assertLogs('discord_tunnel', 'INFO'))
            await app.supervise(ui=ui)
            return m, [record.getMessage() for record in logs.records]

    async def test_passing_second_copy_raises_no_alarm(self):
        # A tunnelled Discord all along; again and again something else next to it for a while.
        for extra in (STARTER, PLAIN):
            with self.subTest(extra=extra['ExecutablePath']):
                m, logs = await self.watch(lambda n: [TUNNELLED, extra] if n % 20 >= 12 else [TUNNELLED], 170)
                m['ask'].assert_not_called()
                m['quit_discord'].assert_not_called()
                self.assertNotIn('Discord running without tunnel', logs)

    async def test_short_gap_during_a_discord_update_raises_no_alarm(self):
        m, _ = await self.watch(lambda n: [PLAIN] if n % 20 < 3 else [TUNNELLED], 100)
        m['ask'].assert_not_called()

    async def test_really_untunnelled_again_and_again_asks_once(self):
        # Readings are 7 synthetic seconds apart, so 10 minutes pass several times.
        m, logs = await self.watch(lambda n: [PLAIN] if n % 200 >= 100 else [TUNNELLED], 900, answer=True)
        m['ask'].assert_called_once()
        self.assertGreater(logs.count('Discord running without tunnel'), 1)

    async def test_yes_repairs_once_and_does_not_ask_again(self):
        m, _ = await self.watch(lambda n: [PLAIN], 300, answer=True)
        m['ask'].assert_called_once()
        m['quit_discord'].assert_called_once()
        self.assertEqual(m['launch_discord'].call_count, 2)

    async def test_late_yes_leaves_a_repaired_discord_alone(self):
        fixed = []
        m, logs = await self.watch(lambda n: [TUNNELLED] if fixed else [PLAIN], 60,
                                   answer=lambda *_: fixed.append(1) or True)
        m['quit_discord'].assert_not_called()
        self.assertTrue(any('nothing to repair' in line for line in logs))

    async def test_yes_survives_one_failed_reading(self):
        answered = []

        def rows(n):
            if len(answered) == 1:
                answered.append(1)
                raise RuntimeError('synthetic')
            return [PLAIN]
        m, _ = await self.watch(rows, 60, answer=lambda *_: answered.append(1) or True)
        m['quit_discord'].assert_called_once()

    async def test_icon_click_brings_the_question_back(self):
        def rows(n):
            if n == 40:
                app.REASK.set()
            return [PLAIN]
        m, _ = await self.watch(rows, 80)
        self.assertEqual(m['ask'].call_count, 2)

    async def test_icon_click_next_to_a_second_copy_or_in_a_short_gap_asks_nothing(self):
        for name, during in (('second copy', [TUNNELLED, PLAIN]), ('short gap', [PLAIN])):
            with self.subTest(name):
                def rows(n):
                    if n == 10:
                        app.REASK.set()
                    return during if 9 <= n < 12 else [TUNNELLED]
                m, _ = await self.watch(rows, 60)
                m['ask'].assert_not_called()
                self.assertFalse(app.REASK.is_set())

    async def test_a_failed_or_empty_reading_between_starts_the_count_again(self):
        for between in (subprocess.TimeoutExpired('synthetic', 8), False):
            with self.subTest(between=between):
                running = [False] + ([True] * 4 + [between]) * 8 + [False] * 10
                m, logs = await self.watch(lambda n: [PLAIN], 0, running=running)
                m['ask'].assert_not_called()
                self.assertNotIn('Discord running without tunnel', logs)

    async def test_icon_click_while_the_question_is_open_does_not_ask_twice(self):
        for answer in (False, True):
            with self.subTest(answer=answer):
                m, _ = await self.watch(lambda n: [PLAIN], 100, answer=lambda *_: app.REASK.set() or answer)
                m['ask'].assert_called_once()

    async def test_status_stays_untunnelled_after_the_connection_recovers(self):
        for repaired in (True, False):  # another method works / the old one works again by itself
            with self.subTest(repaired=repaired):
                notes, checks = [], iter([True] + [False, False] + [repaired] * 2 + [True] * 100)
                ui = Mock()
                ui.set.side_effect = lambda state, text: notes.append((state, text))
                m, _ = await self.watch(lambda n: [PLAIN], 400, ui=ui, transport=lambda *_: next(checks))
                last = notes[-1]
                self.assertEqual(last, ('error', app.UNTUNNELED_STATUS))
                first = notes.index(last)
                self.assertNotIn('running', [state for state, _ in notes[first:]])  # not even for a moment

    async def test_icon_click_with_a_tunnelled_discord_asks_nothing(self):
        def rows(n):
            if n == 10:
                app.REASK.set()
            return [TUNNELLED]
        m, _ = await self.watch(rows, 60)
        m['ask'].assert_not_called()
        self.assertFalse(app.REASK.is_set())


class SleepTests(unittest.IsolatedAsyncioTestCase):
    FAIL = subprocess.TimeoutExpired('synthetic', 8)

    async def run_loop(self, running, clock):
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=running, clock=clock)
            await app.supervise()
            return m

    async def test_one_failed_read_before_and_after_sleep_keeps_the_tunnel(self):
        night = [0, 0, 2, 4] + list(range(30000, 60000, 7))
        m = await self.run_loop([False, True, self.FAIL, self.FAIL] + [True] * 5 + [False] * 10, night)
        self.assertGreater(m['discord_running'].call_count, 9)

    async def test_failures_with_good_reads_between_do_not_add_up(self):
        await self.run_loop([False] + [True, self.FAIL, self.FAIL, True] * 5 + [False] * 10, range(0, 10**7, 5000))

    async def test_discord_restarting_around_sleep_keeps_the_tunnel(self):
        m = await self.run_loop([False, True, False, False, False] + [True] * 5 + [False] * 20,
                                [0, 0, 2, 4] + list(range(30000, 60000, 2)))
        self.assertGreater(m['discord_running'].call_count, 10)

    async def test_failed_reads_between_two_absences_do_not_close_the_tunnel(self):
        m = await self.run_loop([False, True, False] + [self.FAIL] * 4 + [False] + [True] * 5 + [False] * 20,
                                range(0, 10**4, 7))
        self.assertGreater(m['discord_running'].call_count, 13)

    @unittest.skipIf(app.WINDOWS, 'macOS clean-up')
    async def test_leftover_helpers_are_stopped_at_start_before_a_new_one(self):
        steps = []
        with ExitStack() as stack:
            m = lifecycle_patches(stack, running=[False, True] + [False] * 20, clock=range(0, 1000, 7))
            stack.enter_context(patch('portable_app.stop_orphan_helpers', side_effect=lambda *_: steps.append('clean')))
            result = m['start_owned_upstream'].return_value
            m['start_owned_upstream'].side_effect = lambda *_: steps.append('start') or result
            await app.supervise()
        self.assertEqual(steps, ['clean', 'start'])

    async def test_long_unreadable_keeps_the_tunnel(self):
        # Until 0.5.3 this ended a working tunnel after a minute.
        m = await self.run_loop([False, True] + [self.FAIL] * 50 + [True] * 5 + [False] * 20, range(0, 10**6, 10))
        self.assertGreater(m['discord_running'].call_count, 57)

    async def test_sleep_right_after_launch_is_not_a_failed_launch(self):
        await self.run_loop([False, False, False] + [True] * 5 + [False] * 10,
                            [0, 0, 2] + list(range(30000, 60000, 7)))

    async def test_discord_that_never_opens_still_ends_the_tunnel(self):
        with self.assertRaises(RuntimeError) as caught:
            await self.run_loop([False] * 60, range(0, 10**6, 10))
        self.assertIn('açılamadı', str(caught.exception))


if __name__ == '__main__':
    unittest.main()

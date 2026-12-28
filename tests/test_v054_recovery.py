import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""0.5.4: the tunnel recovers by itself instead of giving up.
Time, processes, connections and Discord are synthetic; nothing here waits for real."""
import asyncio
import selectors
import subprocess
import threading
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

import bridge
import portable_app as app
from test_v020 import lifecycle_patches

UNREADABLE = subprocess.TimeoutExpired('synthetic', 8)
RUNNING = ('running', 'Açık — Discord tünelle çalışıyor')


class World:
    """One clock for everything: a pause moves it, and Discord is a function of the time.

    `online(t)`: does a try at t work? `discord(t)`: True, False or an error, until we launch or close it
    ourselves; after a launch `later(seconds since the launch)` says it."""

    def __init__(self, online=lambda t: True, discord=lambda t: False, later=lambda s: s < 600, try_takes=0):
        self.now, self.online, self.discord, self.later, self.try_takes = 0, online, discord, later, try_takes
        self.launched, self.closed, self.reads, self.pauses = [], [], [], []
        self.helpers, self.ended, self.notes, self.logs = [], [], [], []
        self.stop, self.events = threading.Event(), {}

    def at(self, seconds, action):
        self.events[seconds] = action

    async def sleep(self, seconds):
        self.pauses.append(seconds)
        self.move(seconds)

    def move(self, seconds):
        self.now += seconds
        if self.now > 50000:
            raise AssertionError('the synthetic day is over and the loop still runs')
        for when in sorted(t for t in self.events if t <= self.now):
            self.events.pop(when)()

    def running(self, root):
        self.reads.append(self.now)
        state = (self.later(self.now - self.launched[-1]) if self.launched else
                 False if self.closed else self.discord(self.now))
        if isinstance(state, Exception):
            raise state
        return state

    async def helper(self, *_):
        child = Mock()
        child.poll.return_value = None
        self.helpers.append(child)
        return child, 1

    async def transport(self):
        self.move(self.try_takes)
        return self.online(self.now)

    async def run(self, autostart=False, answer=True, **changes):
        with ExitStack() as stack:
            self.m = m = lifecycle_patches(stack, running=[False], ask=answer)
            if callable(answer):
                m['ask'].side_effect = answer
            m['clock'].side_effect = lambda: self.now
            m['asyncio.sleep'].side_effect = self.sleep
            m['discord_running'].side_effect = self.running
            m['discord_proxied'].side_effect = lambda *_: bool(self.launched)
            m['launch_discord'].side_effect = lambda *_: self.launched.append(self.now)
            m['quit_discord'].side_effect = lambda *_: self.closed.append(self.now) or True
            m['start_owned_upstream'].side_effect = self.helper
            m['test_transport'].side_effect = self.transport
            m['stop_owned'].side_effect = self.ended.append
            for name, value in changes.items():
                m[name].side_effect = value
            ui = Mock()
            ui.set.side_effect = lambda *note: self.notes.append(note)
            logs = stack.enter_context(unittest.TestCase().assertLogs('discord_tunnel', 'INFO'))
            try:
                await app.supervise(autostart=autostart, ui=ui, stop=self.stop)
            finally:
                self.logs = [record.getMessage() for record in logs.records]
        return self


class WaitingTests(unittest.IsolatedAsyncioTestCase):
    async def test_connection_on_a_later_try_launches_discord_once(self):
        world = await World(online=lambda t: t >= 60).run()
        self.assertEqual(world.launched, [65])  # tries after 5, 10, 20 and 30 s
        self.assertIn(('starting', app.WAITING_STATUS), world.notes)
        self.assertIn(RUNNING, world.notes)
        self.assertNotIn('error', [state for state, _ in world.notes])
        self.assertEqual(world.logs.count('no connection; waiting for it'), 1)

    async def test_pauses_grow_and_then_stay_at_a_minute(self):
        tries = []
        await World(online=lambda t: tries.append(t) or t > 240).run()
        self.assertEqual(sorted(set(tries))[:8], [0, 5, 15, 35, 65, 125, 185, 245])

    async def test_a_night_without_internet_does_not_fill_the_log(self):
        world = await World(online=lambda t: t >= 28800).run(autostart=True)
        self.assertEqual(len(world.launched), 1)
        self.assertLess(len(world.logs), 10)

    async def test_open_discord_is_closed_only_after_the_connection_is_there(self):
        for autostart in (True, False):
            with self.subTest(autostart=autostart):
                world = await World(online=lambda t: t >= 15, discord=lambda t: True).run(autostart)
                self.assertEqual((world.closed, world.launched), ([15], [15]))
                self.assertEqual(world.m['ask'].call_count, 0 if autostart else 1)

    async def test_the_question_comes_before_the_first_try(self):
        world = World(discord=lambda t: True)
        with self.assertRaisesRegex(RuntimeError, 'açık bırakıldı'):
            await world.run(answer=False)
        self.assertEqual((world.helpers, world.closed), ([], []))

    async def test_stop_during_the_wait_leaves_discord_alone(self):
        for keep in (True, False):  # "stop" and "quit" keep Discord, uninstall and "close all" do not
            with self.subTest(keep=keep):
                world = World(online=lambda t: False, discord=lambda t: True)
                world.stop.keep_discord = keep
                world.at(100, world.stop.set)
                await world.run(autostart=True)
                self.assertLessEqual(world.now, 102)
                self.assertEqual((world.closed, world.launched), ([], []))
                self.assertCountEqual(world.ended, world.helpers)

    async def test_stop_during_a_hanging_try_ends_its_helper(self):
        world = World(discord=lambda t: True)

        async def hang():
            world.stop.set()
            await asyncio.Event().wait()
        with patch('portable_app.STOP_POLL', .001):
            await asyncio.wait_for(world.run(autostart=True, test_transport=hang), 5)
        self.assertEqual(len(world.helpers), 1)
        self.assertEqual(world.ended, world.helpers)
        self.assertEqual((world.closed, world.launched), ([], []))

    async def test_stop_together_with_a_working_try_launches_nothing(self):
        world = World(discord=lambda t: True)
        world.online = lambda t: world.stop.set() or True
        await world.run(autostart=True)
        self.assertEqual(world.ended, world.helpers)
        self.assertEqual((world.closed, world.launched), ([], []))

    async def test_failed_tries_leave_no_helper_behind(self):
        world = World(online=lambda t: t >= 60)
        left = []
        await world.run(launch_discord=lambda *_: (
            left.extend(h for h in world.helpers if h not in world.ended), world.launched.append(world.now)))
        self.assertGreater(len(world.helpers), 4)
        self.assertEqual(left, world.helpers[-1:])  # only the one that works
        self.assertCountEqual(world.ended, world.helpers)  # and that one at the end

    async def test_long_wait_at_autostart_hands_an_open_discord_to_the_watch_loop(self):
        world = World(online=lambda t: t >= 100, discord=lambda t: 30 <= t < 1000)
        await world.run(autostart=True, answer=False)
        self.assertEqual((world.closed, world.launched), ([], []))
        world.m['ask'].assert_called_once_with(app.UNTUNNELED_QUESTION)
        self.assertNotIn(RUNNING, world.notes)  # it never ran through the tunnel
        self.assertIn(('error', app.UNTUNNELED_STATUS), world.notes)
        self.assertLess(world.now, 1030)  # closed by the user: 20 s, not the time after a launch of ours

    async def test_yes_after_a_long_wait_restarts_discord_through_the_tunnel(self):
        world = await World(online=lambda t: t >= 100, discord=lambda t: t >= 30).run(autostart=True)
        self.assertEqual((len(world.closed), len(world.launched)), (1, 1))
        self.assertEqual(world.notes[-1], RUNNING)

    async def test_slow_tries_count_as_waiting_too(self):
        world = World(online=lambda t: t >= 70, discord=lambda t: 30 <= t < 1000, try_takes=20)
        await world.run(autostart=True, answer=False)
        self.assertEqual((world.closed, world.launched), ([], []))

    async def test_short_wait_at_autostart_switches_discord_over(self):
        world = await World(online=lambda t: t >= 30, discord=lambda t: t >= 10).run(autostart=True)
        self.assertEqual((world.closed, world.launched), ([35], [35]))
        world.m['ask'].assert_not_called()

    async def test_long_wait_at_autostart_without_discord_launches_it(self):
        world = await World(online=lambda t: t >= 3000).run(autostart=True)
        self.assertEqual((world.closed, len(world.launched)), ([], 1))

    async def test_discord_opened_by_the_user_during_the_wait_is_not_closed_unasked(self):
        world = World(online=lambda t: t >= 10, discord=lambda t: 5 <= t < 500)
        await world.run(answer=False)
        self.assertEqual((world.closed, world.launched), ([], []))
        world.m['ask'].assert_called_once_with(app.UNTUNNELED_QUESTION)

    async def test_unreadable_discord_after_the_wait_is_read_again(self):
        world = World(online=lambda t: t >= 10, discord=lambda t: UNREADABLE if 0 < t < 40 else False)
        await world.run()
        self.assertEqual(len(world.launched), 1)
        self.assertGreaterEqual(world.launched[0], 40)


    async def test_yes_does_not_count_after_a_long_wait(self):
        # Agreed at the start, but ten minutes later the user may be in a call.
        world = World(online=lambda t: t >= 600, discord=lambda t: t < 2000)
        await world.run(answer=lambda message, *_: message != app.UNTUNNELED_QUESTION)
        self.assertEqual((world.closed, world.launched), ([], []))
        self.assertIn(('error', app.UNTUNNELED_STATUS), world.notes)

    async def test_unreadable_discord_at_a_slow_login_is_read_again(self):
        for autostart in (True, False):
            with self.subTest(autostart=autostart):
                world = await World(discord=lambda t: UNREADABLE if t < 40 else False).run(autostart)
                self.assertEqual((world.closed, world.launched), ([], [40]))

    async def test_stop_while_discord_is_unreadable_at_the_start(self):
        world = World(discord=lambda t: UNREADABLE)
        world.at(50, world.stop.set)
        await world.run(autostart=True)
        self.assertLessEqual(world.now, 52)
        self.assertEqual((world.helpers, world.launched), ([], []))

    async def test_a_helper_that_cannot_start_is_not_called_missing_internet(self):
        blocked = World()

        async def start(*_):
            if blocked.now < 60:
                raise OSError('synthetic: blocked')
            return await blocked.helper()
        await blocked.run(start_owned_upstream=start)
        self.assertIn(('starting', app.HELPER_STATUS), blocked.notes)
        self.assertNotIn(('starting', app.WAITING_STATUS), blocked.notes)
        self.assertEqual(len(blocked.launched), 1)


class LostConnectionTests(unittest.IsolatedAsyncioTestCase):
    def dies(self, world, when):
        world.at(when, lambda: setattr(world.helpers[-1].poll, 'return_value', 1))

    async def test_helper_that_dies_without_internet_waits_for_it(self):
        world = World(online=lambda t: not 100 <= t < 1500, later=lambda s: s < 3000)
        self.dies(world, 200)
        await world.run()
        self.assertGreater(world.now, 3000)
        self.assertEqual((world.closed, len(world.launched)), ([], 1))  # Discord is never touched
        self.assertIn(('starting', app.WAITING_STATUS), world.notes)
        self.assertEqual(world.notes[-1], RUNNING)

    async def test_stop_while_waiting_for_a_new_helper(self):
        world = World(online=lambda t: t < 100, later=lambda s: True)
        world.stop.keep_discord = True
        self.dies(world, 200)
        world.at(1000, world.stop.set)
        await world.run()
        self.assertLessEqual(world.now, 1004)
        self.assertEqual(world.closed, [])

    async def test_status_is_right_again_soon_after_the_internet_is_back(self):
        world = World(online=lambda t: not 290 <= t < 2000, later=lambda s: s < 5000)
        seen = {}
        world.notes = type('Notes', (list,), {'append': lambda self, note: (
            seen.setdefault(world.now, note), list.append(self, note))[1]})()
        await world.run()
        lost = [t for t, note in seen.items() if 'bağlanamıyor' in note[1]]
        back = [t for t, note in seen.items() if note == RUNNING and t >= 2000]
        self.assertLessEqual(min(lost), 340)
        self.assertLessEqual(min(back), 2040)
        self.assertLess(len(world.logs), 15)  # half an hour offline does not fill the log
        self.assertEqual((world.closed, len(world.launched)), ([], 1))


class UnreadableTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_unreadable_hour_keeps_the_tunnel_and_a_real_close_ends_it(self):
        def later(s):
            return UNREADABLE if 300 <= s < 3900 else s < 5000
        world = await World(later=later).run()
        self.assertTrue(5020 <= world.now < 5030, world.now)
        hour = [t for t in world.reads if 400 <= t < 3900]
        self.assertTrue(300 <= len(hour) <= 360, len(hour))  # about every 10 s
        self.assertEqual(sum('still unreadable' in line for line in world.logs), 1)
        self.assertGreaterEqual(sum(5000 <= t for t in world.reads), 3)
        self.assertEqual((world.closed, len(world.launched)), ([], 1))

    async def test_stop_is_still_quick_while_unreadable(self):
        world = World(later=lambda s: UNREADABLE)
        world.stop.keep_discord = True
        world.at(1001, world.stop.set)
        await world.run()
        self.assertLessEqual(world.now, 1003)

    async def test_first_closed_reading_after_an_unreadable_start_proves_nothing(self):
        # Never seen since the launch, then one "closed" reading while it restarts itself.
        world = await World(later=lambda s: UNREADABLE if s < 1000 else 1012 <= s < 2000).run()
        self.assertGreater(world.now, 2000)


class EarlyRestartTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_minute_away_soon_after_the_launch_is_an_update(self):
        for gone in (30, 170):
            with self.subTest(gone=gone):
                world = await World(later=lambda s: not gone <= s < gone + 60 and s < 1000).run()
                self.assertTrue(1020 <= world.now < 1030, world.now)
                self.assertEqual(len(world.launched), 1)

    async def test_closed_early_for_good_ends_after_ninety_seconds(self):
        world = await World(later=lambda s: s < 30).run()
        self.assertTrue(120 <= world.now < 130, world.now)

    async def test_later_in_the_session_twenty_seconds_are_enough(self):
        world = await World(later=lambda s: s < 200 or s >= 260).run()
        self.assertTrue(220 <= world.now < 230, world.now)

    async def test_sleep_does_not_use_up_the_early_minutes(self):
        # Launched, eight hours asleep, then Discord updates itself.
        night = 28800
        world = World(later=lambda s: not night + 20 <= s < night + 80 and s < night + 1000)
        world.at(10, lambda: world.move(night))
        await world.run()
        self.assertGreater(world.now, night + 1000)

    async def test_later_away_on_both_sides_of_sleep_keeps_the_tunnel(self):
        world = World(later=lambda s: s < 400 or 30004 <= s < 31000)
        world.at(402, lambda: world.move(29600))
        await world.run()
        self.assertGreater(world.now, 31000)


class SkippingSelector(selectors.DefaultSelector):
    """Instead of waiting for a timer the loop's clock jumps to it."""
    skipped = 0

    def select(self, timeout=None):
        ready = super().select(0)
        if not ready and timeout:
            self.skipped += timeout
        return ready


def run_skipping(main):
    selector = SkippingSelector()

    def factory():
        loop = asyncio.SelectorEventLoop(selector)
        loop.time = lambda: selector.skipped
        return loop
    with asyncio.Runner(loop_factory=factory) as runner:
        return runner.run(main())


class RelayTests(unittest.TestCase):
    def relay(self, feed, limit=300):
        """Relay between two silent ends while `feed(left, right)` runs; returns (seconds, received by left)."""
        async def main():
            loop, received = asyncio.get_running_loop(), []
            left, right = asyncio.StreamReader(), asyncio.StreamReader()

            async def drain():
                pass
            to_left, to_right = Mock(drain=drain), Mock(drain=drain)
            to_left.write.side_effect = received.append
            feeding = asyncio.create_task(feed(left, right))
            before = asyncio.all_tasks()
            try:
                await bridge.Bridge().relay(left, to_left, right, to_right)
            except asyncio.TimeoutError:
                received.append('idle')
            self.assertLessEqual(asyncio.all_tasks(), before)  # both directions are gone
            feeding.cancel()
            return loop.time(), received
        with patch('bridge.IDLE_LIMIT', limit):
            return run_skipping(main)

    def test_transfer_in_one_direction_outlives_the_limit(self):
        for down in (True, False):
            with self.subTest(down=down):
                async def feed(left, right):
                    for _ in range(100):
                        await asyncio.sleep(20)
                        (right if down else left).feed_data(b'x')
                    (right if down else left).feed_eof()
                seconds, received = self.relay(feed)
                self.assertEqual(seconds, 2000)
                self.assertEqual(received, [b'x'] * 100 if down else [])

    def test_silence_in_both_directions_ends_the_connection(self):
        async def feed(left, right):
            await asyncio.sleep(200)
            right.feed_data(b'x')
        for limit in (300, 1000):
            seconds, received = self.relay(feed, limit)
            self.assertAlmostEqual(seconds, 200 + limit, delta=1)
            self.assertEqual(received, [b'x', 'idle'])

    def test_a_receiver_that_takes_nothing_still_ends_it(self):
        async def main():
            left, right = asyncio.StreamReader(), asyncio.StreamReader()
            right.feed_data(b'x')
            stuck = Mock(drain=lambda: asyncio.Event().wait())
            with self.assertRaises(asyncio.TimeoutError):
                await bridge.Bridge().relay(left, stuck, right, stuck)
            return asyncio.get_running_loop().time()
        self.assertAlmostEqual(run_skipping(main), bridge.TIMEOUT, delta=1)


if __name__ == '__main__':
    unittest.main()

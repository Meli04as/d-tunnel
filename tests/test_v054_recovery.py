import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""0.5.4: the tunnel recovers by itself instead of giving up.
Time, processes, connections and Discord are synthetic; nothing here waits for real."""
import asyncio
import selectors
import subprocess
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import bridge
import platform_support as ps
import portable_app as app
from test_v020 import lifecycle_patches

UNREADABLE = subprocess.TimeoutExpired('synthetic', 8)
RUNNING = ('running', 'Açık — Discord tünelle çalışıyor')
SLEEP = asyncio.sleep


class World:
    """One clock for everything: a pause moves it, and Discord is a function of the time.

    `online(t)`: does a try at t work? `discord(t)`: True, False or an error, until we launch or close it
    ourselves; after a launch `later(seconds since the launch)` says it."""

    def __init__(self, online=lambda t: True, discord=lambda t: False, later=lambda s: s < 600, try_takes=0):
        self.now, self.online, self.discord, self.later, self.try_takes = 0, online, discord, later, try_takes
        self.launched, self.closed, self.reads, self.pauses = [], [], [], []
        self.helpers, self.ended, self.notes, self.logs = [], [], [], []
        self.statuses, self.checks = [], []
        self.stop, self.events = threading.Event(), {}

    def at(self, seconds, action):
        self.events[seconds] = action

    async def sleep(self, seconds):
        self.pauses.append(seconds)
        self.move(seconds)
        await SLEEP(0)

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
        return child, 10000 + len(self.helpers)

    async def transport(self, port=None):
        self.checks.append((self.now, port))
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
            m['status_write'].side_effect = lambda _, state, **fields: self.statuses.append((self.now, state))
            stack.enter_context(patch.object(bridge, 'UPSTREAM_PORT', 9999))
            for name, value in changes.items():
                m[name].side_effect = value
            ui = Mock()
            ui.set.side_effect = lambda *note: self.notes.append(note)
            stack.enter_context(patch.object(app.log, 'info', side_effect=lambda text, *args: self.logs.append(text % args)))
            await app.supervise(autostart=autostart, ui=ui, stop=self.stop)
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

        async def hang(_):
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

    async def test_opened_during_a_successful_first_try_is_read_again(self):
        for autostart in (False, True):
            with self.subTest(autostart=autostart):
                world = await World(discord=lambda t: 1 <= t < 100, try_takes=2).run(autostart, answer=False)
                self.assertEqual((world.closed, world.launched), ([2], [2]) if autostart else ([], []))
                if not autostart:
                    world.m['ask'].assert_called_once_with(app.UNTUNNELED_QUESTION)

    async def test_autostart_counts_the_unreadable_time_before_the_first_try(self):
        world = await World(discord=lambda t: UNREADABLE if t < 75 else t < 150).run(True, answer=False)
        self.assertEqual((world.closed, world.launched), ([], []))
        world.m['ask'].assert_called_once_with(app.UNTUNNELED_QUESTION)

    async def test_manual_wait_starts_when_the_user_answers(self):
        world = World(discord=lambda _: True)
        await world.run(answer=lambda *_: world.move(80) or True)
        self.assertEqual((world.closed, world.launched), ([80], [80]))

    async def test_dead_after_proof_is_replaced_before_close_or_launch(self):
        for opened in (False, True):
            with self.subTest(opened=opened):
                world = World()

                def discord(_):
                    if len(world.helpers) == 1:
                        world.helpers[0].poll.return_value = 1
                    return opened

                world.discord = discord
                launch_helpers = []
                await world.run(autostart=True, launch_discord=lambda *_: (
                    launch_helpers.extend(world.helpers), world.launched.append(world.now)))
                self.assertEqual(len(launch_helpers), 2)
                self.assertIn(('starting', app.HELPER_STATUS), world.notes)
                self.assertEqual(world.closed, world.launched if opened else [])
                self.assertCountEqual(world.ended, world.helpers)

    async def test_stop_during_distribution_lookup_leaves_discord_alone(self):
        world = World(discord=lambda _: True)
        await world.run(autostart=True, running_distribution=lambda *_: world.stop.set())
        self.assertEqual((world.closed, world.launched), ([], []))
        self.assertEqual(world.ended, world.helpers)

    async def test_stop_during_quit_prevents_launch(self):
        world = World(discord=lambda _: True)
        await world.run(autostart=True, quit_discord=lambda *_: world.stop.set() or True)
        self.assertEqual(world.launched, [])

    async def test_stop_does_not_wait_for_a_slow_read_or_open_question(self):
        for operation in (app.discord_running, app.ask):
            with self.subTest(operation=operation.__name__):
                world = World(discord=lambda _: True)
                real_to_thread = asyncio.to_thread
                cancelled = []

                async def to_thread(action, *args):
                    if action is world.m[operation.__name__]:
                        world.stop.set()
                        try:
                            await asyncio.Event().wait()
                        finally:
                            cancelled.append(action)
                    return await real_to_thread(action, *args)

                with patch.object(asyncio, 'to_thread', to_thread), patch.object(app, 'STOP_POLL', 0):
                    await asyncio.wait_for(world.run(), 2)
                self.assertEqual(cancelled, [world.m[operation.__name__]])
                self.assertEqual((world.closed, world.launched, world.helpers), ([], [], []))

    async def test_no_after_stopping_with_the_question_open_is_quiet(self):
        for timed_out in (False, True):
            with self.subTest(timed_out=timed_out):
                world = World(discord=lambda _: True)

                def answer(*_):
                    world.stop.set()
                    if timed_out:
                        raise subprocess.TimeoutExpired('synthetic', 600)
                    return False

                await world.run(answer=answer)
                self.assertEqual((world.closed, world.launched, world.helpers), ([], [], []))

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

    async def test_a_helper_that_works_again_is_kept(self):
        # Discord has reconnected through it by then; a new helper would cut the call once more.
        for offline in (400, 2000):
            with self.subTest(offline=offline):
                world = World(online=lambda t: not 290 <= t < 290 + offline, later=lambda s: s < 5000)
                alive = []
                world.at(4500, lambda: alive.extend(h for h in world.helpers if h not in world.ended))
                await world.run()
                self.assertEqual(alive, world.helpers[:1])
                self.assertEqual(world.notes[-1], RUNNING)

    async def test_stop_while_waiting_for_a_new_helper(self):
        world = World(online=lambda t: t < 100, later=lambda s: True)
        world.stop.keep_discord = True
        self.dies(world, 200)
        world.at(1000, world.stop.set)
        await world.run()
        self.assertLessEqual(world.now, 1004)
        self.assertEqual(world.closed, [])

    async def test_discord_close_ends_a_running_replacement_and_its_helper(self):
        for died in (False, True):
            with self.subTest(died=died):
                world = World(later=lambda t: UNREADABLE if 330 <= t < 345 else t < 350)
                if died:
                    self.dies(world, 320)
                cancelled = []

                async def transport(port=None):
                    if port == 10001:
                        return True
                    if port is None:
                        return False
                    try:
                        await asyncio.Event().wait()
                    finally:
                        cancelled.append(port)

                await asyncio.wait_for(world.run(test_transport=transport), 2)
                self.assertTrue(370 <= world.now <= 380, world.now)
                self.assertIn(10002, cancelled)
                self.assertTrue(any(t >= 350 and state == 'running' for t, state in world.statuses))
                self.assertIn('Discord state unreadable (TimeoutExpired); trying again', world.logs)
                self.assertCountEqual(world.ended, world.helpers)

    async def test_stop_cleans_up_a_finished_replacement_before_adoption(self):
        world = World(later=lambda _: True)
        world.stop.keep_discord = True
        self.dies(world, 200)

        async def transport(port=None):
            if port == 10002:
                world.stop.set()
            return True

        await world.run(test_transport=transport)
        self.assertCountEqual(world.ended, world.helpers)
        self.assertEqual(len(world.helpers), 2)

    async def test_health_recovery_keeps_the_old_helper_until_a_candidate_is_adopted(self):
        world = World(later=lambda t: t < 500)
        observations = []
        adopted = 10002 + len(app.PRESETS)

        async def transport(port=None):
            if port == 10001:
                return True
            if port is None:
                return False
            observations.append((bridge.UPSTREAM_PORT, world.helpers[0] in world.ended))
            return port == adopted

        def discord(t):
            if len(world.helpers) == adopted - 10000 and bridge.UPSTREAM_PORT == adopted:
                self.assertIn(world.helpers[0], world.ended)
            return t < 500

        world.later = discord
        published = []
        await world.run(test_transport=transport, status_write=lambda *_args, **_fields: published.append(bridge.UPSTREAM_PORT))
        self.assertEqual(observations, [(10001, False)] * (len(app.PRESETS) + 1))
        self.assertIn(adopted, published)
        self.assertCountEqual(world.ended, world.helpers)

    async def test_next_check_waits_thirty_seconds_from_the_end_and_attempts_pause(self):
        world = World(later=lambda t: t < 480)
        starts, ends, attempts = [], [], []

        async def transport(port=None):
            if port == 10001:
                return True
            if port is None:
                starts.append(world.now)
                done = asyncio.Event()
                world.at(world.now + 18, done.set)
                await done.wait()
                ends.append(world.now)
            else:
                attempts.append(world.now)
            return False

        await world.run(test_transport=transport)
        self.assertTrue(30 <= starts[1] - ends[0] <= 34, (starts, ends))
        groups = sorted(set(attempts))
        self.assertGreaterEqual(len(groups), 4)
        for failed, attempt in zip(ends[1:], groups):  # only right after the running helper failed once more
            self.assertTrue(0 <= attempt - failed <= 4, (ends, groups))
        for attempt, check, delay in zip(groups, starts[2:], app.RETRY_PAUSES):
            self.assertTrue(delay <= check - attempt <= delay + 4, (groups, starts))

    async def test_tunnelled_discord_does_not_turn_the_status_green_during_an_outage(self):
        world = World(online=lambda t: t < 300 or t >= 700, later=lambda t: t < 820)
        notes = []
        world.notes = Mock(append=lambda note: notes.append((world.now, note)))
        await world.run(discord_proxied=lambda *_: not 150 <= world.now < 400)
        self.assertIn(('error', app.UNTUNNELED_STATUS), [note for t, note in notes if 150 <= t < 300])
        down = [note for t, note in notes if 300 <= t < 700]
        self.assertTrue(down)
        self.assertTrue(all('bağlanamıyor' in note[1] for note in down), down)
        self.assertTrue(any(note == RUNNING for t, note in notes if t >= 700))

    async def test_status_is_right_again_soon_after_the_internet_is_back(self):
        world = World(online=lambda t: not 290 <= t < 2000, later=lambda s: s < 5000)
        seen = {}
        world.notes = type('Notes', (list,), {'append': lambda self, note: (
            seen.setdefault(world.now, note), list.append(self, note))[1]})()
        await world.run()
        lost = [t for t, note in seen.items() if 'bağlanamıyor' in note[1]]
        back = [t for t, note in seen.items() if note == RUNNING and t >= 2000]
        self.assertLessEqual(min(lost), 340)
        self.assertLessEqual(min(back), 2070)  # a check at least once a minute
        self.assertLess(len(world.logs), 15)  # half an hour offline does not fill the log
        self.assertEqual((world.closed, len(world.launched)), ([], 1))


class UnreadableTests(unittest.IsolatedAsyncioTestCase):
    async def test_eight_unreadable_hours_at_start_use_sparse_reads_and_two_logs(self):
        world = World(discord=lambda t: UNREADABLE if t < 28800 else False)
        await world.run(autostart=True)
        reads = [t for t in world.reads if t < 28800]
        self.assertEqual(reads[:4], [0, 2, 4, 6])
        self.assertTrue(2800 < len(reads) < 3000, len(reads))
        self.assertEqual(sum('unreadable' in line for line in world.logs), 2)
        self.assertEqual(len(world.launched), 1)

    async def test_slow_unreadable_queries_fit_inside_the_ten_second_interval(self):
        world = World()
        started = []

        def read(root):
            if world.now < 120:
                started.append(world.now)
                world.move(8)
                raise UNREADABLE
            return world.running(root)

        await world.run(discord_running=read)
        self.assertEqual([t for t in started if t >= 60], list(range(60, 120, 10)))

    async def test_damaged_powershell_json_is_an_unreadable_state(self):
        world = World()

        def read(_):
            with patch.object(ps, 'run', return_value=Mock(returncode=0, stdout='{')):
                if world.now < 4:
                    ps.powershell('synthetic')
            return world.running(None)

        await world.run(discord_running=read)
        self.assertEqual(world.launched, [4])
        self.assertIn('Discord state unreadable (RuntimeError); trying again', world.logs)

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


class CandidatePortTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_failed_candidate_never_publishes_its_port(self):
        child = Mock()
        child.poll.return_value = None
        probes = []

        async def transport(port):
            probes.append((bridge.UPSTREAM_PORT, port))
            return False

        with patch.object(bridge, 'UPSTREAM_PORT', 1111), patch.object(app, 'free_port', return_value=2222), \
                patch.object(app, 'PRESETS', [()]), patch.object(app.subprocess, 'Popen', return_value=child), \
                patch.object(app, 'listener_owned', return_value=True), patch.object(app.helper_guard, 'attach'), \
                patch.object(app, 'stop_owned', side_effect=lambda child: app.GUARDS.pop(child)), \
                patch.object(app, 'test_transport', side_effect=transport):
            self.assertIsNone(await app.find_working_upstream(Path('synthetic')))
            self.assertEqual(bridge.UPSTREAM_PORT, 1111)
        self.assertEqual(probes, [(1111, 2222)])

    async def test_dns_and_connect_both_use_the_candidate_port(self):
        active = bridge.Bridge()
        reader, writer = AsyncMock(), AsyncMock()
        body = b'{"Status":0,"Answer":[{"type":1,"data":"1.1.1.1","TTL":1}]}'
        reader.readuntil.return_value = b'HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n' % len(body)
        reader.readexactly.return_value = body
        reader.readline.return_value = b'HTTP/1.1 200 OK\r\n'
        opened = AsyncMock(return_value=(reader, writer))
        writer.close = Mock()
        writer.write = Mock()
        with patch.object(bridge, 'UPSTREAM_PORT', 1111), patch.object(asyncio, 'open_connection', opened), \
                patch.object(bridge, 'socks_connect', new_callable=AsyncMock):
            self.assertTrue(await app.test_transport(2222))
            await active.connect('1.1.1.1', 443)
        self.assertEqual([call.args[1] for call in opened.await_args_list], [2222, 2222, 1111])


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

    def test_bytes_read_at_second_299_keep_the_relay_alive_during_a_slow_write(self):
        async def main():
            left, right = asyncio.StreamReader(), asyncio.StreamReader()
            to_left = Mock(drain=lambda: asyncio.sleep(5))
            to_right = Mock(drain=lambda: asyncio.sleep(0))
            relay = asyncio.create_task(bridge.Bridge().relay(left, to_left, right, to_right))
            await asyncio.sleep(299)
            right.feed_data(b'x')
            await asyncio.sleep(6)
            left.feed_data(b'y')
            await asyncio.sleep(1)
            right.feed_eof()
            await relay
            to_left.write.assert_called_once_with(b'x')
            to_right.write.assert_called_once_with(b'y')

        run_skipping(main)


if __name__ == '__main__':
    unittest.main()

"""Synthetic encrypted notifications through the real parser and board collector."""

import asyncio
import os
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace

from ecoflow_ble.board import collect_board
from ecoflow_ble.board_view import BoardState
from ecoflow_ble.type7 import Inbox, NOTIFY, SERVICE, WRITE, parse_identity, session
from ecoflow_ble.type7_auth import encrypted_session
from fixtures.display import numeric, varint
from test_soc import display_frame
from test_type7 import advertisement_record
import test_type7_auth as protocol_fixtures


def state_field(value):
    return varint(282 << 3) + varint(value)


class EndOfSyntheticInput(Exception):
    pass


@unittest.skipUnless(os.environ.get("ECOFLOW_TEST_UPSTREAM"), "optional pinned checkout not supplied")
class DischargeProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_disconnect_freezes_at_callback_before_receive_task_resumes(self):
        for delay, log_failure in ((0, False), (6, False), (6, True)):
            with self.subTest(delay=delay, log_failure=log_failure):
                f = protocol_fixtures.SessionProtocolTests.fixture(self)
                frame = await f.encrypt_raw(display_frame(f.codecs, state_field(1)))
                f.hooks.auth_chunks = [frame]
                state, clock, callbacks, immediate = BoardState(), [0.0], {}, []
                callback_errors = []
                record = advertisement_record()
                service = SimpleNamespace(uuid=SERVICE, handle=1, description="", characteristics=[
                    SimpleNamespace(uuid=WRITE, handle=2, description="", properties=["write"], descriptors=[]),
                    SimpleNamespace(uuid=NOTIFY, handle=3, description="", properties=["notify"], descriptors=[])])

                async def discover(_):
                    return object(), record

                async def subscribe(_, notify):
                    callbacks["notify"] = notify

                async def write(_, raw, *, response):
                    await f.write(raw)
                    if len(f.writes) == 4:
                        clock[0] = 10
                    while not f.queue.empty():
                        callbacks["notify"](None, await f.receive())

                @asynccontextmanager
                async def connect(_, disconnected):
                    callbacks["disconnect"] = disconnected
                    try:
                        yield SimpleNamespace(services=[service], start_notify=subscribe, write_gatt_char=write)
                    finally:
                        clock[0] = 30  # Native teardown finishes much later.

                def disconnect():
                    clock[0] = 12
                    try:
                        callbacks["disconnect"](None)
                    except OSError as error:
                        callback_errors.append(error)
                    immediate.append(state.snapshot(now=clock[0]))

                def delay_resume():
                    clock[0] += delay

                async def operation(emit):
                    def deliver(event, **data):
                        emit(event, **data)
                        if event == "connection_lost" and log_failure:
                            raise OSError(28, "Synthetic log storage is full")
                        if event == "battery_candidate":
                            loop = asyncio.get_running_loop()
                            loop.call_soon(disconnect)
                            loop.call_soon(delay_resume)

                    async def driver(**capabilities):
                        return await encrypted_session(codecs=f.codecs, serial=f.serial,
                            user_id=f.user_id, generate=f.generate, listen_seconds=None,
                            telemetry_diagnostics=True, monotonic=lambda: clock[0], **capabilities)

                    try:
                        await session(parse_identity(record), SimpleNamespace(emit=deliver),
                            discover=discover, open_client=connect, codecs=f.codecs,
                            generate=f.generate, timeout=lambda: asyncio.timeout(2), driver=driver,
                            write_limit=4, driver_owns_timeout=True, now=lambda: clock[0])
                    finally:
                        emit("phase", status="failed")
                        emit("connection_cleanup", status="confirmed")

                with self.assertRaises(ConnectionError):
                    await asyncio.wait_for(collect_board(operation, state=state, now=lambda: clock[0]), 2)
                self.assertEqual(callback_errors, [])
                self.assertEqual(len(immediate), 1)
                self.assertEqual(immediate[0]["connection"], "disconnected")
                self.assertEqual(immediate[0]["discharge_total_seconds"], 2)
                final = state.snapshot(now=100)
                self.assertEqual(final["connection"], "disconnected")
                self.assertEqual(final["discharge_count"], 0)
                self.assertEqual(final["discharge_total_seconds"], 2)

    async def run_frames(self, frames, *, record_delay=0, queued_delay=0, split=False, auth_batch=False,
                         combine=False):
        f = protocol_fixtures.SessionProtocolTests.fixture(self)
        state, clock, snapshots, recorded = BoardState(), [0.0], [], []
        # Keep the authenticated fixture silent until our timed notifications.
        f.hooks.auth_chunks = [b""]
        inbox = Inbox(now=lambda: clock[0])
        for at, payload, route in frames:
            raw = display_frame(f.codecs, payload, **({"route": route} if route else {}))
            chunk = await f.encrypt_raw(raw)
            if split:
                clock[0] = at - .5
                inbox.feed(chunk[:9])
                chunk = chunk[9:]
            clock[0] = at
            inbox.feed(chunk)
        if combine:
            chunks = []
            while not inbox.queue.empty():
                chunks.append(await inbox.receive())
            inbox.feed(b"".join(chunks), received_at=clock[0])
        if auth_batch:
            first = await inbox.receive()
            f.hooks.auth_chunks = [first]
        clock[0] = 0.0

        async def receive():
            if not f.queue.empty():
                return await f.receive()
            if inbox.queue.empty():
                raise EndOfSyntheticInput
            chunk = await inbox.receive()
            clock[0] = max(clock[0], chunk.received_at + queued_delay)
            return chunk

        def record(event, **data):
            recorded.append({"event": event, **data})
            if event == "soc_candidate":
                clock[0] += record_delay

        async def operation(emit):
            def deliver(event, **data):
                emit(event, **data)
                if event == "board_diagnostic":
                    snapshots.append(state.snapshot(now=clock[0]))
            try:
                await encrypted_session(codecs=f.codecs, serial=f.serial, write=f.write,
                    receive=receive, emit=deliver, user_id=f.user_id, generate=f.generate,
                    telemetry_diagnostics=True, listen_seconds=None, monotonic=lambda: clock[0])
            except EndOfSyntheticInput:
                pass

        await collect_board(operation, state=state, now=lambda: clock[0], record=record)
        return state, snapshots, recorded

    async def test_slow_soc_recording_cannot_change_same_frame_transition_or_freshness(self):
        frames = [(0, state_field(2), None), (1, numeric(262, 80) + state_field(1), None)]
        for split in (False, True):
            for delay in (0, 6):
                with self.subTest(split=split, delay=delay):
                    state, snapshots, recorded = await self.run_frames(frames, record_delay=delay, split=split)
                    self.assertEqual(snapshots[-1]["discharge_count"], 1)
                    self.assertEqual(snapshots[-1]["discharge_total_seconds"], min(delay, 5))
                    self.assertEqual(snapshots[-1]["battery"]["state_code"], None if delay else 1)
                    self.assertNotIn("frame_received_at", str(recorded))
                    self.assertEqual(state.diagnostics.snapshot(now=7)["received"], 2)

    async def test_queued_notifications_keep_arrival_times_despite_late_consumption(self):
        frames = [(0, state_field(2), None), (1, state_field(1), None)]
        state, snapshots, _ = await self.run_frames(frames, queued_delay=10)
        self.assertEqual(snapshots[-1]["discharge_count"], 1)
        self.assertIsNone(snapshots[-1]["battery"]["state_code"])
        self.assertEqual(state.snapshot(now=20)["discharge_total_seconds"], 5)

    async def test_first_telemetry_batched_with_auth_keeps_its_time_through_replay(self):
        frames = [(0, numeric(262, 80) + state_field(2), None), (1, state_field(1), None)]
        _, snapshots, _ = await self.run_frames(frames, auth_batch=True, record_delay=6)
        self.assertEqual(snapshots[-1]["discharge_count"], 1)
        self.assertEqual(snapshots[-1]["discharge_total_seconds"], 5)

    async def test_two_ordered_state_frames_completed_by_one_notification_still_count(self):
        _, snapshots, _ = await self.run_frames(
            [(0, state_field(2), None), (1, state_field(1), None)], combine=True)
        self.assertEqual(snapshots[-1]["discharge_count"], 1)
        self.assertEqual(snapshots[-1]["discharge_total_seconds"], 0)

    async def test_ambiguous_display_breaks_continuity_and_keeps_diagnostic_statistics(self):
        invalid = state_field(1) + state_field(2)
        for first, last, count, seconds in ((2, 1, 0, 0), (1, 2, 0, 1)):
            with self.subTest(first=first, last=last):
                state, snapshots, _ = await self.run_frames([
                    (0, state_field(first), None), (1, invalid, None), (2, state_field(last), None)])
                self.assertEqual(snapshots[-1]["discharge_count"], count)
                self.assertEqual(snapshots[-1]["discharge_total_seconds"], seconds)
                stats = state.diagnostics.snapshot(now=2)
                self.assertEqual((stats["received"], stats["parse_failures"]), (3, 1))

    async def test_unrelated_route_does_not_interrupt_valid_battery_state(self):
        for first, last, count, seconds in ((2, 1, 1, 0), (1, 2, 0, 2)):
            with self.subTest(first=first, last=last):
                _, snapshots, _ = await self.run_frames([
                    (0, state_field(first), None),
                    (1, b"unrelated", bytes.fromhex("02210100FE16")),
                    (2, state_field(last), None)])
                self.assertEqual(snapshots[-1]["discharge_count"], count)
                self.assertEqual(snapshots[-1]["discharge_total_seconds"], seconds)

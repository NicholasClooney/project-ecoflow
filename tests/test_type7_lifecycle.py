"""Offline lifecycle regressions; native radio objects are never constructed."""

import asyncio
import json
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

from ecoflow_ble.capture import Capture
from ecoflow_ble.type7 import NOTIFY, SERVICE, WRITE, corebluetooth_client, parse_identity, session
from test_type7 import advertisement_record, crc16, unexpected, wire


class CaptureLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_bleak_find_helper_is_bounded_even_when_scanner_start_never_finishes(self):
        from bleak import BleakScanner

        entered, cancelled = [], []
        class UnreadyScanner(BleakScanner):
            def __init__(self, **kwargs):
                pass  # No backend or native manager construction.

            async def __aenter__(self):
                entered.append(True)
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.append(True)

        async def discover(_):
            await UnreadyScanner.find_device_by_filter(unexpected, timeout=0.01)

        records = []
        with self.assertRaises(TimeoutError):
            await session(parse_identity(advertisement_record()),
                          SimpleNamespace(emit=lambda event, **kw: records.append(event)),
                          discover=discover, open_client=unexpected, codecs=None, generate=unexpected,
                          timeout=lambda: asyncio.timeout_at(asyncio.get_running_loop().time() - 1))
        self.assertEqual(entered, [True])
        self.assertEqual(cancelled, [True])
        self.assertEqual(records, ["session_start"])

    async def test_notification_timing_and_capture_failure_are_visible_in_private_evidence(self):
        for scenario in ["fast_reply", "old_only", "subscribe_failure", "write_failure",
                         "cleanup_failure", "queued_cleanup_failure"]:
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                await self.exercise_capture(scenario, Path(directory) / "evidence.jsonl")

    async def exercise_capture(self, scenario, path):
        record = advertisement_record()
        writes, validated, closed = [], [], []
        callback = None
        phase = "subscribe"
        old = wire(b"\x01\x00\x00" + b"o" * 40)
        fresh = wire(b"\x01\x00\x00" + b"f" * 40)
        service = SimpleNamespace(uuid=SERVICE, handle=1, description="", characteristics=[
            SimpleNamespace(uuid=WRITE, handle=2, description="", properties=["write"], descriptors=[]),
            SimpleNamespace(uuid=NOTIFY, handle=3, description="", properties=["notify"], descriptors=[])])

        async def discover(_):
            return object(), record

        async def subscribe(_, receive):
            nonlocal callback
            callback = receive
            callback(None, old)

        async def write(*args, **kwargs):
            nonlocal phase
            phase = "write"
            writes.append(args)
            if scenario != "old_only":
                # This arrives before the write coroutine returns.
                callback(None, fresh)

        @asynccontextmanager
        async def open_client(_, disconnected):
            nonlocal phase
            try:
                yield SimpleNamespace(services=[service], start_notify=subscribe, write_gatt_char=write)
            finally:
                phase = "cleanup"
                disconnected(None)  # Expected locally initiated disconnect.
                if scenario == "queued_cleanup_failure":
                    asyncio.get_running_loop().call_soon(callback, None, b"late")
                else:
                    callback(None, b"late")
                closed.append(True)

        with Capture(path) as capture:
            def emit(event, **fields):
                fails = scenario == phase + "_failure" or (
                    scenario == "queued_cleanup_failure" and phase == "cleanup")
                if event == "raw" and fails:
                    raise OSError("synthetic disk failure")
                return capture.emit(event, **fields)

            operation = session(parse_identity(record), SimpleNamespace(emit=emit), discover=discover,
                                open_client=open_client, codecs=SimpleNamespace(encode=wire, crc16=crc16),
                                generate=lambda: (b"q" * 40, validated.append),
                                timeout=lambda: asyncio.timeout_at(asyncio.get_running_loop().time() - 1))
            if scenario == "fast_reply":
                await operation
            else:
                with self.assertRaises(TimeoutError if scenario == "old_only" else OSError):
                    await operation

        records = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual(closed, [True])
        self.assertEqual(len(writes), 0 if scenario == "subscribe_failure" else 1)
        endings = [row for row in records if row["event"] == "session_end"]
        self.assertEqual(len(endings), int(scenario == "fast_reply"))
        if scenario == "fast_reply":
            self.assertEqual(validated, [b"f" * 40])
            self.assertEqual(endings[0]["status"], "preauth_only")
            self.assertFalse(endings[0]["authenticated"])
            self.assertFalse(endings[0]["telemetry_available"])
            self.assertEqual([row["response_eligible"] for row in records if row["event"] == "raw"],
                             [False, True, False])
        if scenario == "old_only":
            self.assertEqual(validated, [])
            self.assertFalse(any(row["event"] == "protocol_stage" for row in records))


@unittest.skipUnless(sys.platform == "darwin", "CoreBluetooth boundary requires macOS imports")
class NativeLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.loop_errors = []
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: self.loop_errors.append(context))

    async def asyncTearDown(self):
        await asyncio.sleep(0)
        self.assertEqual(self.loop_errors, [], "Native-boundary callback errors must fail the test")

    def native_boundary(self, *, connect_now=False, acknowledge_cancel=True, internal_seconds=None,
                        connect_at_cancel=False, disconnected_state=0):
        # Run the installed Bleak client and manager methods, replacing only
        # Objective-C peripherals/manager. __init__ would allocate a real radio.
        from bleak import BleakClient
        from bleak.backends.device import BLEDevice
        from bleak.backends.corebluetooth.client import BleakClientCoreBluetooth
        from bleak.backends.corebluetooth.CentralManagerDelegate import CentralManagerDelegate

        manager = object.__new__(CentralManagerDelegate)
        manager.event_loop = asyncio.get_running_loop()
        manager._connect_futures = {}
        manager._disconnect_futures = {}
        manager._disconnect_callbacks = {}
        events, options = [], []
        started, cancelling = asyncio.Event(), asyncio.Event()
        peripheral = SimpleNamespace(value=0, state=lambda: peripheral.value, identifier=lambda: "synthetic")

        def native_connect(p, _):
            events.append("connect")
            p.value = 1  # Connecting
            started.set()
            if connect_now:
                p.value = 2
                manager.event_loop.call_soon(manager.did_connect_peripheral, None, p)

        def acknowledge():
            peripheral.value = disconnected_state
            manager.did_disconnect_peripheral(None, peripheral, None)

        def native_cancel(p):
            if connect_at_cancel:
                # Native connect completion races with timeout after the pending
                # Python connect future was removed; it must still be cancelled.
                p.value = 2
                manager.did_connect_peripheral(None, p)
            events.append("cancel")
            p.value = 3  # Disconnecting
            cancelling.set()
            if acknowledge_cancel:
                manager.event_loop.call_soon(acknowledge)

        manager.central_manager = SimpleNamespace(connectPeripheral_options_=native_connect,
                                                 cancelPeripheralConnection_=native_cancel)
        device = BLEDevice("synthetic", "synthetic", (peripheral, manager))

        def make_client(device, **kwargs):
            options.append(kwargs)
            client = BleakClient(device, backend=BleakClientCoreBluetooth, **kwargs)
            client._backend._delegate = SimpleNamespace(clear_notifications=lambda: events.append("cleared"),
                                                       futures=lambda: [])
            async def services():
                events.append("services")
            client._backend._get_services = services
            if internal_seconds is not None:
                client._backend._timeout = internal_seconds
            return client

        return SimpleNamespace(device=device, make_client=make_client, events=events, options=options,
                               started=started, cancelling=cancelling, peripheral=peripheral,
                               acknowledge=acknowledge)

    async def exercise(self, boundary, *, seconds=0.01, cleanup_seconds=1, body=unexpected):
        records = []
        async def operation():
            async with corebluetooth_client(boundary.device, lambda _: None, make_client=boundary.make_client,
                                            seconds=seconds, cleanup_seconds=cleanup_seconds,
                                            emit=lambda event, **kw: records.append(dict(event=event, **kw))):
                await body()
        return asyncio.create_task(operation()), records

    async def test_external_timeout_cancels_native_pending_connection_before_exit(self):
        # Reproduce the old bug: outer deadline earlier than Bleak's default 30s.
        b = self.native_boundary(internal_seconds=30)
        task, records = await self.exercise(b)
        with self.assertRaises(TimeoutError):
            await task
        self.assertEqual(b.events, ["connect", "cancel"])
        self.assertEqual(b.peripheral.state(), 0)
        self.assertEqual(b.options[0]["timeout"], 0.01)
        self.assertEqual(records[-1]["status"], "native_disconnected")

    async def test_ctrl_c_cancellation_cancels_native_pending_connection_without_retry(self):
        b = self.native_boundary()
        task, records = await self.exercise(b, seconds=30)
        await b.started.wait()
        task.cancel()  # asyncio.Runner translates the first Ctrl-C to cancellation.
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(b.events, ["connect", "cancel"])
        self.assertEqual(records[-1]["status"], "native_disconnected")

    async def test_internal_timeout_and_equal_deadline_races_still_confirm_cancellation(self):
        for internal in [0, None]:
            with self.subTest(internal=internal):
                b = self.native_boundary(internal_seconds=internal)
                task, records = await self.exercise(b, seconds=1 if internal == 0 else 0.01)
                with self.assertRaises(TimeoutError):
                    await task
                self.assertEqual(b.events.count("connect"), 1)
                self.assertGreaterEqual(b.events.count("cancel"), 1)
                self.assertEqual(b.peripheral.state(), 0)
                self.assertEqual(records[-1]["status"], "native_disconnected")

    async def test_missing_native_cancel_ack_is_bounded_and_never_reported_confirmed(self):
        b = self.native_boundary(acknowledge_cancel=False)
        task, records = await self.exercise(b, cleanup_seconds=0.01)
        with self.assertRaises(TimeoutError):
            await task
        self.assertEqual(b.events.count("connect"), 1)
        self.assertEqual(records[-1]["status"], "unconfirmed")

    async def test_late_native_connect_at_timeout_is_cancelled_without_another_connection(self):
        b = self.native_boundary(connect_at_cancel=True, internal_seconds=30)
        task, records = await self.exercise(b)
        with self.assertRaises(TimeoutError):
            await task
        self.assertEqual(b.events, ["connect", "cancel"])
        self.assertEqual(b.peripheral.state(), 0)
        self.assertEqual(records[-1]["status"], "native_disconnected")

    async def test_callback_without_native_disconnected_state_cannot_report_confirmation(self):
        b = self.native_boundary(connect_now=True, disconnected_state=2)
        async def body():
            pass
        task, records = await self.exercise(b, seconds=1, body=body)
        with self.assertRaises(ConnectionError):
            await task
        self.assertEqual(records[-1]["status"], "unconfirmed")

    async def test_connected_cleanup_clears_notifications_before_confirmed_completion(self):
        b = self.native_boundary(connect_now=True)
        async def body():
            b.events.append("body")
        task, records = await self.exercise(b, seconds=1, body=body)
        await task
        self.assertEqual(b.events, ["connect", "services", "body", "cancel", "cleared"])
        self.assertEqual(records[-1]["status"], "native_disconnected")

    async def test_cancellation_during_native_cleanup_waits_for_confirmation(self):
        b = self.native_boundary(connect_now=True, acknowledge_cancel=False)
        async def body():
            pass
        task, records = await self.exercise(b, seconds=1, cleanup_seconds=1, body=body)
        await b.cancelling.wait()
        task.cancel()
        b.acknowledge()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(records[-1]["status"], "native_disconnected")
        self.assertEqual(b.events.count("connect"), 1)

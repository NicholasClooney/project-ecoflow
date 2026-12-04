"""Continuous authenticated receive and transport cleanup, with synthetic peers."""

import asyncio
import os
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace

from ecoflow_ble.type7 import NOTIFY, SERVICE, WRITE, parse_identity, session
from ecoflow_ble.type7_auth import encrypted_session
import test_type7_auth as protocol_fixtures
from test_type7 import advertisement_record, unexpected
from test_soc import display_frame, soc_field


@unittest.skipUnless(os.environ.get("ECOFLOW_TEST_UPSTREAM"), "optional pinned checkout not supplied")
class ContinuousAuthenticationFlows(unittest.IsolatedAsyncioTestCase):
    async def test_authenticates_once_then_receives_until_cancel_without_a_capture_deadline(self):
        f = protocol_fixtures.SessionProtocolTests.fixture(self)
        live, first, second = asyncio.Event(), asyncio.Event(), asyncio.Event()
        budgets, candidates = [], []
        def timeout(seconds):
            budgets.append(seconds)
            return asyncio.timeout(seconds)
        def emit(event, **data):
            f.emit(event, **data)
            if event == "phase" and data["phase"] == "receive_only" and data["status"] == "started":
                live.set()
            if event == "soc_candidate":
                candidates.append(data["value"])
                (first if len(candidates) == 1 else second).set()
        task = asyncio.create_task(encrypted_session(codecs=f.codecs, serial=f.serial, write=f.write,
            receive=f.receive, emit=emit, generate=f.generate, user_id=f.user_id,
            listen_seconds=None, phase_seconds=20, phase_timeout=timeout))
        try:
            await live.wait()
            f.queue.put_nowait(await f.encrypt_raw(display_frame(f.codecs, soc_field(79))))
            await first.wait()
            self.assertFalse(task.done())
            f.queue.put_nowait(await f.encrypt_raw(display_frame(f.codecs, soc_field(78))))
            await second.wait()
            self.assertEqual(candidates, [79, 78])
            self.assertEqual(f.writes, ["public_key", "key_info", "auth_status", "owned_account_auth"])
            self.assertEqual(budgets, [20, 20, 20, 20, None])
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_auth_failure_never_enters_continuous_receive(self):
        f = protocol_fixtures.SessionProtocolTests.fixture(self, "rejected")
        with self.assertRaises(PermissionError):
            await encrypted_session(codecs=f.codecs, serial=f.serial, write=f.write, receive=f.receive,
                emit=f.emit, generate=f.generate, user_id=f.user_id, listen_seconds=None)
        self.assertFalse(any(row.get("phase") == "receive_only" for row in f.records))


class LiveTransportFlows(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_cancel_and_driver_failure_clear_subscription_and_connection(self):
        for scenario in ["disconnect", "cancel", "driver_failure", "normal", "subscribe_failure"]:
            with self.subTest(scenario=scenario):
                await self.exercise(scenario)

    async def exercise(self, scenario):
        entered = asyncio.Event()
        resources = {"connected": False, "subscribed": False}
        callbacks = {}
        record = advertisement_record()
        service = SimpleNamespace(uuid=SERVICE, handle=1, description="", characteristics=[
            SimpleNamespace(uuid=WRITE, handle=2, description="", properties=["write"], descriptors=[]),
            SimpleNamespace(uuid=NOTIFY, handle=3, description="", properties=["notify"], descriptors=[])])
        async def discover(_):
            return object(), record
        async def subscribe(handle, callback):
            resources["subscribed"] = True
            if scenario == "subscribe_failure":
                raise OSError("subscription failed")
        @asynccontextmanager
        async def connect(device, disconnected):
            resources["connected"] = True
            callbacks["disconnect"] = disconnected
            try:
                yield SimpleNamespace(services=[service], start_notify=subscribe)
            finally:
                resources.update(connected=False, subscribed=False)
                disconnected(None)
        async def driver(**capabilities):
            entered.set()
            if scenario == "driver_failure":
                raise PermissionError("auth rejected")
            if scenario == "normal":
                return dict(status="stopped", authenticated=True)
            await capabilities["receive"]()
        task = asyncio.create_task(session(parse_identity(record), SimpleNamespace(emit=lambda *a, **k: None),
            discover=discover, open_client=connect, codecs=None, generate=unexpected,
            timeout=lambda: asyncio.timeout(20), driver=driver, driver_owns_timeout=True))
        if scenario != "subscribe_failure":
            await entered.wait()
        if scenario == "cancel":
            task.cancel()
        if scenario == "disconnect":
            callbacks["disconnect"](None)
        error = {"cancel": asyncio.CancelledError, "disconnect": ConnectionError,
                 "driver_failure": PermissionError, "subscribe_failure": OSError}.get(scenario)
        if error:
            with self.assertRaises(error):
                await task
        else:
            await task
        self.assertEqual(resources, {"connected": False, "subscribed": False})

"""Offline regressions for privacy and truthful session completion."""

import asyncio
import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import asynccontextmanager, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

from ecoflow_ble.capture import Capture
from ecoflow_ble.probe import probe_session
from ecoflow_ble.protocol import BAS, BATTERY_LEVEL
from ecoflow_ble.scan import scan_session


class PrivacyTests(unittest.TestCase):
    def test_capture_is_private_from_creation_with_normal_umask_and_refuses_existing_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.jsonl"
            old_umask = os.umask(0o022)
            try:
                with Capture(path) as log:
                    # Check while open, before close or any post-write cleanup.
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                    log.emit("raw", hex="cafe")
                original = path.read_bytes()
                with self.assertRaises(FileExistsError):
                    with Capture(path):
                        pass
                link = Path(directory) / "link.jsonl"
                link.symlink_to(path)
                with self.assertRaises(FileExistsError):
                    with Capture(link):
                        pass
                self.assertEqual(path.read_bytes(), original)
            finally:
                os.umask(old_umask)


class ScanSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_normal_deadline_saves_raw_payload_but_stdout_only_contains_selection_fields(self):
        device = SimpleNamespace(address="SELECTED-UUID", name=None)
        data = SimpleNamespace(local_name="RAPID example", rssi=-60, service_uuids=[BAS],
                               manufacturer_data={65535: b"\xde\xad\xbe\xef"}, service_data={BAS: b"\xca\xfe"})
        async def stream():
            yield device, data
            await asyncio.Event().wait()

        @asynccontextmanager
        async def open_scanner(**kwargs):
            yield SimpleNamespace(advertisement_data=stream)

        # Expire the real asyncio timeout on its next loop turn, without sleeping.
        def deadline(_):
            return asyncio.timeout_at(asyncio.get_running_loop().time() - 1)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scan.jsonl"
            output = io.StringIO()
            with Capture(path) as log, redirect_stdout(output):
                code = await scan_session(SimpleNamespace(seconds=10, service_uuid=[]), log,
                                          open_scanner=open_scanner, scan_timeout=deadline, output=print)
            rows = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue()), {"device_id": "SELECTED-UUID", "name": "RAPID example", "rssi_dbm": -60})
        self.assertNotIn("deadbeef", output.getvalue())
        self.assertNotIn("cafe", output.getvalue())
        self.assertEqual(rows[1]["manufacturer_data"], {"65535": "deadbeef"})
        self.assertEqual(rows[-1]["status"], "scan_only")

    async def test_internal_stream_timeout_propagates_without_success_record(self):
        async def stream():
            raise TimeoutError("adapter timeout")
            yield  # Make this an async iterator, just like Bleak's stream.

        @asynccontextmanager
        async def open_scanner(**kwargs):
            yield SimpleNamespace(advertisement_data=stream)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scan.jsonl"
            with Capture(path) as log:
                with self.assertRaisesRegex(TimeoutError, "adapter timeout"):
                    await scan_session(SimpleNamespace(seconds=10, service_uuid=[]), log,
                                       open_scanner=open_scanner, scan_timeout=asyncio.timeout, output=print)
            rows = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertFalse(any(row["event"] == "session_end" for row in rows))

    async def test_internal_capture_timeout_propagates_without_success_record(self):
        device = SimpleNamespace(address="ID", name="bank")
        data = SimpleNamespace(local_name="bank", rssi=-50, service_uuids=[], manufacturer_data={}, service_data={})
        async def stream():
            yield device, data

        @asynccontextmanager
        async def open_scanner(**kwargs):
            yield SimpleNamespace(advertisement_data=stream)

        records = []
        def emit(event, **fields):
            if event == "advertisement":
                raise TimeoutError("storage timeout")
            records.append(dict(event=event, **fields))

        with self.assertRaisesRegex(TimeoutError, "storage timeout"):
            await scan_session(SimpleNamespace(seconds=10, service_uuid=[]), SimpleNamespace(emit=emit),
                               open_scanner=open_scanner, scan_timeout=asyncio.timeout, output=print)
        self.assertFalse(any(row["event"] == "session_end" for row in records))

    async def test_stream_closing_early_is_not_reported_as_a_completed_scan(self):
        async def stream():
            return
            yield

        @asynccontextmanager
        async def open_scanner(**kwargs):
            yield SimpleNamespace(advertisement_data=stream)

        records = []
        log = SimpleNamespace(emit=lambda event, **kw: records.append(dict(event=event, **kw)))
        with self.assertRaisesRegex(ConnectionError, "before the scan deadline"):
            await scan_session(SimpleNamespace(seconds=10, service_uuid=[]), log,
                               open_scanner=open_scanner, scan_timeout=asyncio.timeout, output=print)
        self.assertFalse(any(row["event"] == "session_end" for row in records))


class ProbeSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_success_is_reported_only_after_client_cleanup_for_gatt_and_bas(self):
        for profile in [None, "battery-service"]:
            for close_fails in [False, True]:
                with self.subTest(profile=profile, close_fails=close_fails):
                    await self.exercise_probe(profile, close_fails)

    async def exercise_probe(self, profile, close_fails):
        args = SimpleNamespace(device="SELECTED-UUID", timeout=30, service_uuid=[BAS],
                               capture=profile, seconds=1, interval=1)
        device = SimpleNamespace(address=args.device)
        reads = []
        discovery = []
        records = []
        closed = []
        char = SimpleNamespace(uuid=BATTERY_LEVEL, handle=8, properties=["read"], description="Battery Level", descriptors=[])
        service = SimpleNamespace(uuid=BAS, handle=7, description="Battery", characteristics=[char])
        async def find_device(identifier, **kwargs):
            discovery.append({"identifier": identifier, **kwargs})
            return device

        async def read(handle):
            reads.append(handle)
            return b"\x50"

        @asynccontextmanager
        async def open_client(selected, **kwargs):
            self.assertIs(selected, device)
            yield SimpleNamespace(services=[service], is_connected=True, read_gatt_char=read)
            if close_fails:
                raise OSError("disconnect failed")
            closed.append(True)

        def emit(event, **fields):
            if event == "session_end":
                self.assertEqual(closed, [True], "Success is visible only once connection cleanup has completed")
            records.append(dict(event=event, **fields))

        times = iter([0, 0, 2, 2])
        operation = probe_session(args, SimpleNamespace(emit=emit), find_device=find_device,
                                  open_client=open_client, now=lambda: next(times), output=lambda _: None)
        if close_fails:
            with self.assertRaisesRegex(OSError, "disconnect failed"):
                await operation
            self.assertFalse(any(row["event"] == "session_end" for row in records))
        else:
            self.assertEqual(await operation, 0)
            self.assertEqual(records[-1]["status"], "captured_unverified" if profile else "gatt_only")
        self.assertEqual(reads, [8] if profile else [])
        self.assertEqual(discovery, [{"identifier": args.device, "timeout": 30, "service_uuids": [BAS]}])


if __name__ == "__main__":
    unittest.main()

"""Discovery fails at the actual phase, without identifiers or stray scans."""

import asyncio
import json
import sys
import unittest
from types import SimpleNamespace

from ecoflow_ble.discovery import discover_selected, phase
from ecoflow_ble.type7 import parse_identity
from test_type7 import advertisement_record
from fixtures.scanner import scanner_boundary


def delivery(*, selected=True, named=True, valid=True):
    record = advertisement_record()
    raw = bytes.fromhex(record["manufacturer_data"]["46517"])
    if not valid:
        raw = b"BAD" + raw[3:]
    return (SimpleNamespace(address=record["device_id"] if selected else "PRIVATE-OTHER", name="private"),
            SimpleNamespace(local_name=record["name"] if named else None, rssi=-40,
                service_uuids=[], service_data={}, manufacturer_data={46517: raw}))


@unittest.skipUnless(sys.platform == "darwin", "Pinned native boundary imports need macOS")
class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.rows = []
        self.errors = []
        self.clock = 100.0
        asyncio.get_running_loop().set_exception_handler(lambda _, context: self.errors.append(context))

    async def asyncTearDown(self):
        await asyncio.sleep(0)
        self.assertEqual(self.errors, [])

    def emit(self, event, **fields):
        self.rows.append(dict(event=event, **fields))

    async def discover(self, boundary, *, timeout=asyncio.timeout, emit=None):
        return await discover_selected(parse_identity(advertisement_record()),
            make_scanner=boundary.make_scanner, seconds=30, cleanup_seconds=5,
            emit=emit or self.emit, timeout=timeout, now=lambda: self.clock)

    def immediate(self, _):
        return asyncio.timeout_at(asyncio.get_running_loop().time() - 1)

    async def test_partial_then_complete_target_matches_only_after_native_ready_and_stops_before_return(self):
        b = scanner_boundary(deliveries=[delivery(selected=False), delivery(named=False), delivery()])
        budgets = []
        def deadline(seconds):
            budgets.append(seconds)
            self.clock += 1
            return asyncio.timeout(seconds)
        device, record = await self.discover(b, timeout=deadline)
        self.assertEqual(parse_identity(record), parse_identity(advertisement_record()))
        self.assertEqual(device.address, record["device_id"])
        self.assertFalse(b.scanning)
        self.assertEqual(b.manager.callbacks, {})
        self.assertEqual(budgets, [None, 30, 30, 30, 5])
        self.assertEqual([r["phase"] for r in self.rows if r.get("status") == "completed"],
                         ["scanner_create", "corebluetooth_ready", "scan_start", "target_advertisement", "scan_stop"])
        self.assertTrue(all(r["duration_s"] == 1 for r in self.rows if "duration_s" in r))
        self.assertEqual(self.rows[-1], dict(event="discovery_summary", advertisements=3,
                         selected_advertisements=2, selected_name_seen=True, identity_matched=True))
        text = json.dumps(self.rows)
        for private in [record["device_id"], record["name"], record["manufacturer_data"]["46517"], "PRIVATE-OTHER"]:
            self.assertNotIn(private, text)

    async def test_ready_timeout_never_requests_scan_or_stop_before_native_ready(self):
        b = scanner_boundary(ready=False)
        with self.assertRaises(TimeoutError):
            await self.discover(b, timeout=self.immediate)
        self.assertEqual((b.starts, b.stops), (0, 0))
        self.assertEqual([r["phase"] for r in self.rows if r.get("status") == "failed"], ["corebluetooth_ready"])

    async def test_start_timeout_cleans_even_without_successful_scanner_enter(self):
        b = scanner_boundary(start_blocks=True)
        with self.assertRaises(TimeoutError):
            await self.discover(b, timeout=self.immediate)
        self.assertFalse(b.scanning)
        self.assertEqual(b.manager.callbacks, {})
        self.assertEqual([r["phase"] for r in self.rows if r.get("status") == "failed"], ["scan_start"])
        self.assertTrue(any(r.get("status") == "native_stopped" for r in self.rows))

    async def test_no_radio_no_selected_id_and_missing_name_are_distinguishable(self):
        for deliveries, selected in [([], 0), ([delivery(selected=False)], 0), ([delivery(named=False)], 1)]:
            with self.subTest(selected=selected, deliveries=len(deliveries)):
                self.rows.clear()
                b = scanner_boundary(deliveries=deliveries)
                with self.assertRaises(TimeoutError):
                    await self.discover(b, timeout=self.immediate)
                self.assertFalse(b.scanning)
                self.assertEqual(self.rows[-1]["advertisements"], len(deliveries))
                self.assertEqual(self.rows[-1]["selected_advertisements"], selected)
                self.assertFalse(self.rows[-1]["identity_matched"])
                self.assertEqual([r["phase"] for r in self.rows if r.get("status") == "failed"], ["target_advertisement"])

    async def test_wrong_fingerprint_stops_and_never_returns_a_device(self):
        b = scanner_boundary(deliveries=[delivery(valid=False)])
        with self.assertRaises(ValueError):
            await self.discover(b)
        self.assertFalse(b.scanning)
        self.assertFalse(self.rows[-1]["identity_matched"])

    async def test_private_selected_suffix_matches_fresh_evidence_without_a_fixed_device_name(self):
        record = advertisement_record()
        raw = bytearray.fromhex(record["manufacturer_data"]["46517"])
        raw[13:17] = b"A1B2"
        record = {**record, "name": "EF-P51A1B2", "manufacturer_data": {"46517": raw.hex()}}
        device, data = delivery()
        data.local_name = record["name"]
        data.manufacturer_data = {46517: bytes(raw)}
        boundary = scanner_boundary(deliveries=[(device, data)])
        _, observed = await discover_selected(parse_identity(record),
            make_scanner=boundary.make_scanner, seconds=30, emit=self.emit)
        self.assertEqual(parse_identity(observed), parse_identity(record))
        self.assertFalse(boundary.scanning)
        self.assertNotIn(record["name"], json.dumps(self.rows))

    async def test_stop_timeout_or_missing_native_stop_confirmation_cannot_return_a_match(self):
        for options in [dict(stop_blocks=True), dict(stop_stays_active=True)]:
            with self.subTest(options=options):
                self.rows.clear()
                b = scanner_boundary(deliveries=[delivery()], **options)
                def deadline(seconds):
                    return self.immediate(seconds) if seconds == 5 else asyncio.timeout(seconds)
                with self.assertRaises(TimeoutError):
                    await self.discover(b, timeout=deadline)
                self.assertEqual(b.manager.callbacks, {})
                self.assertTrue(any(r.get("status") == "unconfirmed" for r in self.rows))

    async def test_caller_cancel_during_scan_and_cleanup_waits_for_stop(self):
        b = scanner_boundary(stop_blocks=True)
        task = asyncio.create_task(self.discover(b))
        await b.start_entered.wait()
        task.cancel()
        await b.stop_entered.wait()
        task.cancel()  # Cleanup must survive a second cancellation too.
        b.release_stop.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(b.scanning)
        self.assertEqual(b.manager.callbacks, {})
        self.assertTrue(any(r.get("status") == "native_stopped" for r in self.rows))

    async def test_capture_failure_in_callback_or_stop_start_still_stops_scan(self):
        for fails in ["first_advertisement", "started"]:
            with self.subTest(fails=fails):
                b = scanner_boundary(deliveries=[delivery()])
                def emit(event, **fields):
                    if fields.get("status") == fails and (fails != "started" or fields.get("phase") == "scan_stop"):
                        raise OSError("private storage failure")
                    self.emit(event, **fields)
                with self.assertRaises(OSError):
                    await self.discover(b, emit=emit)
                self.assertFalse(b.scanning)
                self.assertEqual(b.manager.callbacks, {})


class PhaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_sampling_deadline_completes_but_internal_timeout_is_a_failure(self):
        for internal in [True, False]:
            rows = []
            async def operation():
                async with phase("receive_only", seconds=20, deadline_is_completion=True,
                    emit=lambda event, **fields: rows.append(fields),
                    timeout=lambda _: asyncio.timeout_at(asyncio.get_running_loop().time() - 1)):
                    if internal:
                        raise TimeoutError("internal")
                    await asyncio.Event().wait()
            if internal:
                with self.assertRaises(TimeoutError):
                    await operation()
            else:
                await operation()
            self.assertEqual(rows[-1]["status"], "failed" if internal else "completed")

"""Synthetic offline flows; these are never hardware compatibility evidence."""

import argparse
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ecoflow_ble.capture import Capture, positive_seconds
from ecoflow_ble.probe import collect_battery, inventory
from ecoflow_ble.protocol import BAS, BATTERY_LEVEL, TRANSPORT_HINTS, UnsupportedProtocol, identify, inspect_records
from ecoflow_ble.scan import advertisement


def standard_battery(*, uuid=BATTERY_LEVEL, properties=None):
    return [{"uuid": BAS, "characteristics": [{"uuid": uuid, "handle": 8,
             "properties": properties if properties is not None else ["read"]}]}]


def unexpected(*args, **kwargs):
    raise AssertionError("Unexpected dependency access")


def dependencies(**overrides):
    return {**dict(read=unexpected, wait=unexpected, connected=unexpected,
                   now=unexpected, emit=unexpected), **overrides}


class CaptureFlows(unittest.TestCase):
    def test_capture_preserves_bytes_utc_order_and_missing_values_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "captures" / "test.jsonl"
            with Capture(path, now=lambda: "2026-12-04T12:00:00.000Z", monotonic=lambda: 3.0) as log:
                log.emit("raw", hex="0050ff")
                log.emit("telemetry", soc_pct=80, total_input_w=None)
                # Data is visible before context exit, for long-running captures.
                rows = [json.loads(line) for line in path.read_text().splitlines()]
                self.assertEqual([r["sequence"] for r in rows], [0, 1])
                self.assertEqual(rows[0]["hex"], "0050ff")
                self.assertEqual(rows[0]["timestamp_utc"], "2026-12-04T12:00:00.000Z")
                self.assertIsNone(rows[1]["total_input_w"])
            with self.assertRaises(FileExistsError):
                with Capture(path):
                    pass
            self.assertEqual(len(path.read_text().splitlines()), 2)

    def test_invalid_durations_are_rejected_before_bluetooth_access(self):
        for value in ["0", "-1", "nan", "inf", "-inf"]:
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                positive_seconds(value)
        self.assertEqual(positive_seconds("0.5"), 0.5)

    def test_advertisement_keeps_manufacturer_and_service_data_even_without_name(self):
        device = SimpleNamespace(address="MAC-SPECIFIC-UUID", name=None)
        adv = SimpleNamespace(local_name=None, rssi=-55, service_uuids=[BAS],
                              manufacturer_data={0xFFFF: b"\x00\xff"}, service_data={BAS: b"\x50"})
        result = advertisement(device, adv)
        self.assertEqual(result["device_id"], "MAC-SPECIFIC-UUID")
        self.assertEqual(result["manufacturer_data"], {"65535": "00ff"})
        self.assertEqual(result["service_data"], {BAS: "50"})
        self.assertFalse(result["name_hint_only"])

    def test_inventory_keeps_handles_properties_and_descriptors_without_reading_values(self):
        desc = SimpleNamespace(uuid="D", handle=9)
        char = SimpleNamespace(uuid=BATTERY_LEVEL, handle=8, properties=["read"], description="Battery Level", descriptors=[desc])
        service = SimpleNamespace(uuid=BAS, handle=7, description="Battery", characteristics=[char])
        result = inventory([service])
        self.assertEqual(result[0]["characteristics"][0]["descriptors"], [{"uuid": "d", "handle": 9}])
        self.assertEqual(identify(result)["telemetry_profile"], "bluetooth-battery-service")


class ProtocolFlows(unittest.IsolatedAsyncioTestCase):
    async def test_matching_proprietary_transport_does_not_authorize_reads_or_subscription(self):
        for pair in TRANSPORT_HINTS.values():
            services = [{"uuid": "unknown", "characteristics": [
                {"uuid": u, "properties": ["write", "notify"]} for u in pair]}]
            self.assertTrue(identify(services)["transport_hints"])
            self.assertIsNone(identify(services)["telemetry_profile"])
            with self.assertRaises(UnsupportedProtocol):
                await collect_battery(services, seconds=10, interval=5, **dependencies())

    async def test_wrong_service_duplicate_battery_or_unreadable_characteristic_is_refused(self):
        wrong_service = standard_battery()
        wrong_service[0]["uuid"] = "not-battery-service"
        for services in [[], wrong_service, standard_battery() * 2, standard_battery(properties=["notify"])]:
            with self.subTest(services=services), self.assertRaises(UnsupportedProtocol):
                await collect_battery(services, seconds=10, interval=5, **dependencies())

    async def test_user_collects_two_samples_and_replays_without_hardware_or_claiming_verification(self):
        elapsed = [0.0]
        values = iter([b"\x50", b"\x4f"])
        records = []
        async def read(handle):
            return next(values)
        async def wait(seconds):
            elapsed[0] += seconds
        def emit(event, **fields):
            records.append(dict(event=event, timestamp_utc="2026-12-04T12:00:00Z", **fields))
        samples = await collect_battery(standard_battery(), seconds=10, interval=5,
                                       **dependencies(read=read, wait=wait, now=lambda: elapsed[0],
                                                      connected=lambda: True, emit=emit))
        self.assertEqual(samples, 2)
        telemetry = list(inspect_records(records))
        self.assertEqual([r["soc_pct"] for r in telemetry], [80, 79])
        self.assertTrue(all(r["app_verified"] is False for r in telemetry))
        self.assertTrue(all(r["total_input_w"] is None for r in telemetry))
        self.assertTrue(all(r["ports"] == {} for r in telemetry))

    async def test_bad_frame_is_saved_but_never_becomes_a_reading(self):
        for payload in [b"", b"\xff", b"\x50\x00"]:
            records = []
            async def read(_):
                return payload
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                await collect_battery(standard_battery(), seconds=10, interval=5,
                                      **dependencies(read=read, now=lambda: 0, connected=lambda: True,
                                                     emit=lambda event, **kw: records.append(dict(event=event, **kw))))
            self.assertEqual(records[0]["hex"], payload.hex())
            self.assertEqual([r["event"] for r in records], ["raw", "decode_error"])

    async def test_disconnect_stops_capture_instead_of_repeating_stale_data(self):
        with self.assertRaises(ConnectionError):
            await collect_battery(standard_battery(), seconds=10, interval=5,
                                  **dependencies(now=lambda: 0, connected=lambda: False))

    async def test_read_timeout_remains_a_failure_with_no_telemetry(self):
        async def read(_):
            raise asyncio.TimeoutError("read timed out")
        with self.assertRaises(asyncio.TimeoutError):
            await collect_battery(standard_battery(), seconds=10, interval=5,
                                  **dependencies(now=lambda: 0, connected=lambda: True, read=read))

    def test_offline_inspection_keeps_unknown_frames_undecoded(self):
        self.assertEqual(list(inspect_records([dict(event="raw", service_uuid="unknown",
                                                    characteristic_uuid=BATTERY_LEVEL, hex="50")])), [])
        result = list(inspect_records([dict(event="raw", timestamp_utc="now", service_uuid=BAS,
                                            characteristic_uuid=BATTERY_LEVEL, hex="zz")]))
        self.assertIn("decode_error", result[0])

    def test_offline_gatt_inspection_reports_transport_only_and_never_verifies_product(self):
        result = list(inspect_records([dict(event="gatt", timestamp_utc="now", services=[])]))
        self.assertIsNone(result[0]["telemetry_profile"])
        self.assertEqual(result[0]["rapid_pro_230w_compatibility"], "unverified")


if __name__ == "__main__":
    unittest.main()

"""Synthetic protocol scenarios. No test reaches Bluetooth or uses account data."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

from ecoflow_ble.type7 import (Inbox, NOTIFY, SERVICE, WRITE, ReplyFrames, exchange_only,
                   generate_exchange, identity_from_capture, parse_identity, session, transport_handles)
from ecoflow_ble.upstream import load_codecs


# Entire identity is synthetic, including the advertised suffix.
TARGET_NAME = "EF-P510000"


def advertisement_record(**overrides):
    raw = bytearray(40)
    raw[0] = 0x13
    raw[1:17] = b"P511SYNTHETI0000"
    raw[22] = 0xBE
    return dict(event="advertisement", device_id="SELECTED-ID", name=TARGET_NAME,
                manufacturer_data={"46517": raw.hex()}, **overrides)


def crc16(data):
    result = 0
    for byte in data:
        result ^= byte
        for _ in range(8):
            result = (result >> 1) ^ (0xA001 if result & 1 else 0)
    return result


def wire(payload, frame_type=0):
    frame = b"\x5a\x5a" + bytes([frame_type, 1]) + (len(payload) + 2).to_bytes(2, "little") + payload
    return frame + crc16(frame).to_bytes(2, "little")


def unexpected(*args, **kwargs):
    raise AssertionError("Unexpected external capability")


class IdentityTests(unittest.TestCase):
    def test_private_evidence_selects_its_own_suffix_and_rejects_mismatched_names_or_serials(self):
        record = advertisement_record()
        raw = bytearray.fromhex(record["manufacturer_data"]["46517"])
        raw[13:17] = b"A1B2"
        alternate = {**record, "name": "EF-P51A1B2",
                     "manufacturer_data": {"46517": raw.hex()}}
        identity = parse_identity(alternate)
        self.assertEqual(identity.serial, bytes(raw[1:17]))
        for name in [record["name"], "OTHER", "", None]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                parse_identity({**alternate, "name": name})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scan.jsonl"
            path.write_text(json.dumps(alternate) + "\n")
            self.assertEqual(identity_from_capture(path, "SELECTED-ID"), identity)
            path.write_text(json.dumps(record) + "\n" + json.dumps(alternate) + "\n")
            with self.assertRaises(ValueError):
                identity_from_capture(path, "SELECTED-ID")

    def test_existing_exact_candidate_is_bound_privately_and_other_fingerprints_are_refused(self):
        record = advertisement_record()
        identity = parse_identity(record)
        self.assertNotIn("SYNTHETI", repr(identity))
        self.assertEqual(identity.device_id, "selected-id")
        for offset, value in [(0, 2), (4, ord("2")), (22, 0x08)]:
            raw = bytearray.fromhex(record["manufacturer_data"]["46517"])
            raw[offset] = value
            changed = {**record, "manufacturer_data": {"46517": raw.hex()}}
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                parse_identity(changed)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scan.jsonl"
            path.write_text(json.dumps(record) + "\n")
            self.assertEqual(identity_from_capture(path, "SELECTED-ID"), identity)
            with self.assertRaises(ValueError):
                identity_from_capture(path, "OTHER-ID")

    def test_only_exact_0001_write_response_and_notify_are_eligible(self):
        chars = [dict(uuid=WRITE, handle=2, properties=["write"]), dict(uuid=NOTIFY, handle=3, properties=["notify"])]
        services = [dict(uuid=SERVICE, characteristics=chars)]
        self.assertEqual(transport_handles(services), (2, 3))
        for invalid in [[], services * 2, [dict(uuid=SERVICE, characteristics=chars * 2)],
                        [dict(uuid=SERVICE, characteristics=[dict(uuid=WRITE, handle=2, properties=["write-without-response"]), chars[1]])]]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                transport_handles(invalid)

    def test_initial_short_advertisement_requires_a_matching_complete_followup(self):
        complete = advertisement_record()
        short = {**complete, "name": "", "manufacturer_data": {"46517": complete["manufacturer_data"]["46517"][:48]}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scan.jsonl"
            path.write_text(json.dumps(short) + "\n")
            with self.assertRaises(ValueError):
                identity_from_capture(path, "SELECTED-ID")
            path.write_text(json.dumps(short) + "\n" + json.dumps(complete) + "\n")
            self.assertEqual(identity_from_capture(path, "SELECTED-ID"), parse_identity(complete))

    def test_frame_reassembly_preserves_fragmented_and_coalesced_replies(self):
        parser = ReplyFrames(crc16)
        first, second = wire(b"one"), wire(b"two")
        self.assertEqual(parser.feed(b"noise" + first[:1]), [])
        self.assertEqual(parser.feed(first[1:6]), [])
        self.assertEqual(parser.feed(first[6:] + second), [b"one", b"two"])

    def test_corrupt_or_encrypted_envelopes_cannot_qualify_as_public_key_responses(self):
        parser = ReplyFrames(crc16)
        bad = wire(b"one")[:-1] + b"\x00"
        self.assertEqual(parser.feed(bad + wire(b"two", frame_type=0x10)), [])
        with self.assertRaises(ValueError):
            parser.feed(b"\x5a\x5a\x00\x01\xff\xff")


class ExchangeTests(unittest.IsolatedAsyncioTestCase):
    async def test_exchange_sends_one_public_key_request_then_stops_before_key_info_or_auth(self):
        writes, records, validated = [], [], []
        async def write(data):
            writes.append(data)
        frames = iter([wire(b"\x55unknown") + wire(b"\x01\x00\x00" + b"p" * 40)])
        async def receive():
            return next(frames)
        await exchange_only(encode=wire, crc16=crc16, generate=lambda: (b"q" * 40, validated.append),
                            write=write, receive=receive,
                            emit=lambda event, **fields: records.append(dict(event=event, **fields)))
        self.assertEqual(writes, [wire(b"\x01\x00" + b"q" * 40)])
        self.assertEqual(validated, [b"p" * 40])
        self.assertEqual(records[-1]["status"], "ecdh_reply_validated")
        self.assertFalse(records[-1]["authenticated"])
        self.assertFalse(records[-1]["telemetry_available"])

    async def test_unknown_peer_curve_status_or_length_stops_without_authentication(self):
        for payload in [b"\x01\x01\x00" + b"p" * 40, b"\x01\x00\x01" + b"p" * 40, b"\x01\x00"]:
            async def write(_):
                pass
            async def receive():
                return wire(payload)
            with self.subTest(payload=payload[:3]), self.assertRaises(ValueError):
                await exchange_only(encode=wire, crc16=crc16, generate=lambda: (b"q" * 40, unexpected),
                                    write=write, receive=receive, emit=lambda *args, **kwargs: None)

    async def test_inbox_overflow_and_disconnect_fail_instead_of_dropping_data_silently(self):
        inbox = Inbox()
        for _ in range(129):
            inbox.feed(b"x")
        with self.assertRaises(ValueError):
            await inbox.receive()
        inbox = Inbox()
        inbox.fail(ConnectionError("disconnected"))
        with self.assertRaises(ConnectionError):
            await inbox.receive()

    async def test_wrong_fresh_identity_prevents_connection(self):
        expected = parse_identity(advertisement_record())
        async def discover(_):
            record = advertisement_record()
            record["device_id"] = "OTHER"
            return object(), record
        with self.assertRaises(ValueError):
            await session(expected, SimpleNamespace(emit=lambda *a, **kw: None), discover=discover,
                          open_client=unexpected, codecs=None, generate=unexpected, timeout=lambda: asyncio.timeout(1))

    async def test_session_logs_raw_and_completes_only_after_disconnect_without_any_extra_writes(self):
        for close_error in [False, True]:
            with self.subTest(close_error=close_error):
                await self.exercise_session(close_error)

    async def test_unknown_gatt_is_refused_before_subscription_or_write(self):
        record = advertisement_record()
        async def discover(_):
            return object(), record
        @asynccontextmanager
        async def open_client(*_):
            yield SimpleNamespace(services=[], start_notify=unexpected, write_gatt_char=unexpected)
        with self.assertRaises(ValueError):
            await session(parse_identity(record), SimpleNamespace(emit=lambda *a, **kw: None),
                          discover=discover, open_client=open_client, codecs=None, generate=unexpected,
                          timeout=lambda: asyncio.timeout(1))

    async def test_absent_reply_hits_deadline_and_disconnects_without_retry_or_success(self):
        record = advertisement_record()
        writes, closed, records = [], [], []
        services = [SimpleNamespace(uuid=SERVICE, handle=1, description="transport", characteristics=[
            SimpleNamespace(uuid=WRITE, handle=2, description="", properties=["write"], descriptors=[]),
            SimpleNamespace(uuid=NOTIFY, handle=3, description="", properties=["notify"], descriptors=[])])]
        async def discover(_):
            return object(), record
        async def subscribe(*_):
            pass
        async def write(handle, raw, **kwargs):
            writes.append(raw)
        @asynccontextmanager
        async def open_client(*_):
            try:
                yield SimpleNamespace(services=services, start_notify=subscribe, write_gatt_char=write)
            finally:
                closed.append(True)
        with self.assertRaises(TimeoutError):
            await session(parse_identity(record), SimpleNamespace(emit=lambda event, **kw: records.append(dict(event=event, **kw))),
                          discover=discover, open_client=open_client, codecs=SimpleNamespace(encode=wire, crc16=crc16),
                          generate=lambda: (b"q" * 40, unexpected),
                          timeout=lambda: asyncio.timeout_at(asyncio.get_running_loop().time() - 1))
        self.assertEqual(len(writes), 1)
        self.assertEqual(closed, [True])
        self.assertFalse(any(row["event"] == "session_end" for row in records))

    async def exercise_session(self, close_error):
        record = advertisement_record()
        expected = parse_identity(record)
        writes, records, closed = [], [], []
        callback = []
        service = SimpleNamespace(uuid=SERVICE, handle=1, description="transport", characteristics=[
            SimpleNamespace(uuid=WRITE, handle=2, description="write", properties=["write"], descriptors=[]),
            SimpleNamespace(uuid=NOTIFY, handle=3, description="notify", properties=["notify"], descriptors=[])])
        async def discover(_):
            return object(), record
        async def subscribe(handle, receive):
            self.assertEqual(handle, 3)
            callback.append(receive)
        async def write(handle, data, *, response):
            writes.append((handle, data, response))
            callback[0](None, wire(b"\x01\x00\x00" + b"p" * 40))
        @asynccontextmanager
        async def open_client(*_):
            yield SimpleNamespace(services=[service], start_notify=subscribe, write_gatt_char=write)
            if close_error:
                raise OSError("cleanup failed")
            closed.append(True)
        def emit(event, **fields):
            if event == "session_end":
                self.assertEqual(closed, [True])
            records.append(dict(event=event, **fields))
        operation = session(expected, SimpleNamespace(emit=emit), discover=discover, open_client=open_client,
                            codecs=SimpleNamespace(encode=wire, crc16=crc16), generate=lambda: (b"q" * 40, lambda _: None),
                            timeout=lambda: asyncio.timeout(1))
        if close_error:
            with self.assertRaises(OSError):
                await operation
            self.assertFalse(any(row["event"] == "session_end" for row in records))
        else:
            await operation
            self.assertEqual(records[-1]["status"], "preauth_only")
        self.assertEqual(writes, [(2, wire(b"\x01\x00" + b"q" * 40), True)])
        raw = next(row for row in records if row["event"] == "raw")
        self.assertEqual(raw["hex"], wire(b"\x01\x00\x00" + b"p" * 40).hex())


@unittest.skipUnless(os.environ.get("ECOFLOW_TEST_UPSTREAM"), "optional pinned checkout not supplied")
class PinnedUpstreamTests(unittest.TestCase):
    def test_reviewed_codecs_match_wire_format_without_loading_ha_or_keydata(self):
        before = set(sys.modules)
        codecs = load_codecs(os.environ["ECOFLOW_TEST_UPSTREAM"])
        payload = b"\x01\x00" + bytes(range(40))
        self.assertEqual(codecs.encode(payload), wire(payload))
        loaded = set(sys.modules) - before
        self.assertFalse(any("keydata" in name or "homeassistant" in name or "devicebase" in name for name in loaded))
        public, validate = generate_exchange()
        self.assertEqual(len(public), 40)
        validate(public)
        with self.assertRaises(Exception):
            validate(b"\x00" * 40)

    def test_modified_source_is_rejected_before_any_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "custom_components" / "ef_ble" / "eflib"
            root.mkdir(parents=True)
            (root / "crc.py").write_text("raise RuntimeError('must never execute')")
            with self.assertRaisesRegex(ValueError, "differs from pinned"):
                load_codecs(directory)


if __name__ == "__main__":
    unittest.main()

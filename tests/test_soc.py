"""One allowed numeric field; upstream fixture stays in the operator checkout."""

import ast
import hashlib
import os
import struct
import unittest
from pathlib import Path

from ecoflow_ble.soc import DISPLAY_ROUTE, candidate_soc
from ecoflow_ble.upstream import load_codecs


def varint(value):
    result = bytearray()
    while value >= 128:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def soc_field(value):
    return varint((262 << 3) | 5) + struct.pack("<f", value)


def display_frame(codecs, payload, *, route=DISPLAY_ROUTE, version=0x13, xor=0x6A):
    prefix = b"\xaa" + bytes([version]) + len(payload).to_bytes(2, "little")
    raw = (prefix + bytes([codecs.crc8(prefix), 0x2C, xor, 5, 0, 0, 1, 0x5D]) + route
           + bytes(byte ^ xor for byte in payload))
    return raw + codecs.crc16(raw).to_bytes(2, "little")


@unittest.skipUnless(os.environ.get("ECOFLOW_TEST_UPSTREAM"), "optional pinned checkout not supplied")
class CandidateSocTests(unittest.TestCase):
    def setUp(self):
        self.codecs = load_codecs(os.environ["ECOFLOW_TEST_UPSTREAM"])

    def test_original_p521_fixture_and_proto_agree_on_the_only_allowlisted_number(self):
        root = Path(os.environ["ECOFLOW_TEST_UPSTREAM"])
        fixture = (root / "tests/eflib/test_rapid_pro_320.py").read_bytes()
        proto = (root / "proto/dev_apl_comm.proto").read_bytes()
        self.assertEqual(hashlib.sha256(fixture).hexdigest(),
                         "ba4d9c8cc984d278d7348f5948c7652007df3f7ea61438f1fddbb01afcb96e64")
        self.assertEqual(hashlib.sha256(proto).hexdigest(),
                         "fd4bddc29d0448041d8f9e6e3a921e6d6fc6b8b709cc4ed884c58564dac2d0bb")
        self.assertIn(b"optional float cms_batt_soc = 262;", proto.split(b"message DisplayPropertyUpload {", 1)[1])
        function = next(node for node in ast.parse(fixture).body
                        if isinstance(node, ast.FunctionDef) and node.name == "display_packet")
        text = next(node.value for node in ast.walk(function)
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("AA13"))
        self.assertEqual(candidate_soc(bytes.fromhex(text), self.codecs), 88.0)

    def test_only_finite_in_range_float32_soc_is_returned_and_other_fields_are_skipped(self):
        other = (varint(8) + varint(999) + varint(17) + b"opaque!!"
                 + varint(26) + varint(15) + b"private-content"
                 + varint(37) + b"data")
        for value in [0, 0.5, 88, 100]:
            for xor in [0, 0x6A, 255]:
                with self.subTest(value=value, xor=xor):
                    raw = display_frame(self.codecs, other + soc_field(value) + other, xor=xor)
                    self.assertEqual(candidate_soc(raw, self.codecs), value)
        for value in [-1, 100.01, float("nan"), float("inf"), float("-inf")]:
            with self.subTest(value=value):
                self.assertIsNone(candidate_soc(display_frame(self.codecs, soc_field(value)), self.codecs))

    def test_unknown_route_version_length_or_crc_never_produces_soc(self):
        for index in range(6):
            route = bytearray(DISPLAY_ROUTE)
            route[index] ^= 1
            with self.subTest(route_index=index):
                self.assertIsNone(candidate_soc(display_frame(self.codecs, soc_field(88), route=bytes(route)), self.codecs))
        for version in [2, 3, 4, 0x12]:
            self.assertIsNone(candidate_soc(display_frame(self.codecs, soc_field(88), version=version), self.codecs))
        raw = display_frame(self.codecs, soc_field(88))
        for index in [2, 4, len(raw) - 1]:
            bad = bytearray(raw)
            bad[index] ^= 1
            self.assertIsNone(candidate_soc(bytes(bad), self.codecs))
        for bad in [raw[:-1], raw + b"\0", raw[:-2], b"", raw + b"x" * 4096]:
            self.assertIsNone(candidate_soc(bad, self.codecs))

    def test_missing_duplicate_wrong_wire_or_malformed_protobuf_has_no_candidate(self):
        good = soc_field(88)
        invalid = [b"", varint((263 << 3) | 5) + struct.pack("<f", 99),
                   varint(262 << 3) + varint(88), varint((262 << 3) | 2) + b"\x04abcd",
                   good + good, good + varint(262 << 3) + b"\x00", good[:-1], good + b"\x80",
                   good + b"\x00", good + b"\x0b", good + b"\x0c", good + b"\x0f",
                   good + b"\x0a\xff\x7f", good + b"\x08" + b"\xff" * 10,
                   good + b"\x88\x00\x01"]
        for payload in invalid:
            with self.subTest(payload_length=len(payload)):
                self.assertIsNone(candidate_soc(display_frame(self.codecs, payload), self.codecs))

"""Strict allowlist exercised against synthetic data and a pinned public fixture."""

import ast
import hashlib
import math
import os
import unittest
from pathlib import Path

from ecoflow_ble.display import DISPLAY_ROUTE, candidate_power
from fixtures.display import message, numeric, varint
from test_soc import display_frame
from ecoflow_ble.upstream import load_codecs


@unittest.skipUnless(os.environ.get('ECOFLOW_TEST_UPSTREAM'), 'optional pinned checkout not supplied')
class PowerCandidateTests(unittest.TestCase):
    def setUp(self):
        self.codecs = load_codecs(os.environ['ECOFLOW_TEST_UPSTREAM'])

    def parse(self, payload, **kwargs):
        return candidate_power(display_frame(self.codecs, payload, **kwargs), self.codecs)

    def test_each_p521_field_keeps_signed_raw_values_and_missing_values_stay_absent(self):
        # Explicit expectations catch C2/C3 transposition; do not use the production map.
        for field, port in [(852, 'C1'), (856, 'C2'), (853, 'C3'), (854, 'C4'), (855, 'A1'), (857, 'Pogo')]:
            for subfield, name, unit in [(1, 'usb_pow', 'W'), (2, 'usb_vol', 'V'), (3, 'usb_amp', 'A')]:
                for value in [-14.25, -0.0, 0.0, 20.5, 3.4028234663852886e38]:
                    with self.subTest(port=port, field=name, value=value):
                        result = self.parse(message(field, numeric(subfield, value)))
                        self.assertEqual(result, [dict(port=port, field=name, field_number=field,
                                                      subfield_number=subfield, value=value, unit=unit)])
                        self.assertEqual(math.copysign(1, result[0]['value']), math.copysign(1, value))
        for field, name in [(3, 'pow_in_sum_w'), (4, 'pow_out_sum_w')]:
            for value in [-52.25, -0.0, 0.0, 52.25]:
                for xor in [0, 0x6A, 255]:
                    result = self.parse(numeric(field, value), xor=xor)
                    self.assertEqual(result, [dict(field=name, field_number=field, value=value, unit='W')])
                    self.assertEqual(math.copysign(1, result[0]['value']), math.copysign(1, value))

    def test_empty_unknown_and_empty_port_are_not_zero_but_explicit_zero_is_a_candidate(self):
        for payload in [b'', numeric(262, 88), numeric(900, 1), message(852, b''),
                        message(852, numeric(900, 1))]:
            self.assertIsNone(self.parse(payload))
        self.assertEqual(self.parse(message(852, b'') + numeric(3, 0)),
                         [dict(field='pow_in_sum_w', field_number=3, value=0.0, unit='W')])
        private = message(999, b'private-content')
        unknown = varint(8) + b'\x01' + varint(17) + b'opaque!!' + private + numeric(900, 4)
        self.assertEqual(self.parse(unknown + numeric(3, 1) + unknown), self.parse(numeric(3, 1)))
        self.assertEqual(self.parse(message(852, private + numeric(1, 1) + private)),
                         self.parse(message(852, numeric(1, 1))))

    def test_duplicates_wrong_wires_and_nonfinite_values_reject_the_entire_power_frame(self):
        good = numeric(3, 1)
        for field in [3, 4, 262, 852, 856, 853, 854, 855, 857]:
            item = message(field, numeric(1, 1)) if field >= 852 else numeric(field, 1)
            with self.subTest(field=field):
                self.assertIsNone(self.parse(item + item))
                for wrong in [varint(field << 3) + b'\x01', varint((field << 3) | 1) + b'\0' * 8,
                              numeric(field, 1) if field >= 852 else message(field, b'\0' * 4)]:
                    self.assertIsNone(self.parse(good + wrong))
        for subfield in [1, 2, 3]:
            item = numeric(subfield, 1)
            for bad in [item + item, varint(subfield << 3) + b'\x01', message(subfield, b'\0' * 4)]:
                self.assertIsNone(self.parse(good + message(852, bad)))
        for value in [float('nan'), float('inf'), float('-inf')]:
            for field in [3, 4, 262]:
                self.assertIsNone(self.parse(numeric(field, value)))
            for subfield in [1, 2, 3]:
                self.assertIsNone(self.parse(good + message(852, numeric(subfield, value))))
        for soc in [-1, 101]:
            self.assertIsNone(self.parse(good + numeric(262, soc)))

    def test_malformed_outer_or_nested_wire_boundaries_cannot_leave_partial_readings(self):
        good = numeric(3, 1)
        bad_fields = [b'\x80', b'\x00', b'\x0b', b'\x0c', b'\x0f', b'\x0a\xff\x7f',
                      b'\x08' + b'\xff' * 10, b'\x88\x00\x01', b'\x08\x80\x00',
                      b'\x0d\0\0\0', b'\x09\0', varint(1 << 32),
                      message(852, numeric(1, 1))[:-1]]
        for bad in bad_fields:
            with self.subTest(bad=bad):
                self.assertIsNone(self.parse(good + bad))
                self.assertIsNone(self.parse(good + message(852, numeric(1, 1) + bad)))

    def test_route_version_length_and_both_crcs_remain_required(self):
        payload = numeric(3, 1)
        for index in range(6):
            route = bytearray(DISPLAY_ROUTE)
            route[index] ^= 1
            self.assertIsNone(self.parse(payload, route=bytes(route)))
        for version in [2, 3, 4, 0x12]:
            self.assertIsNone(self.parse(payload, version=version))
        raw = display_frame(self.codecs, payload)
        for index in [0, 2, 4, len(raw) - 1]:
            bad = bytearray(raw)
            bad[index] ^= 1
            self.assertIsNone(candidate_power(bad, self.codecs))
        for bad in [raw[:-1], raw + b'\0', raw[:-2], b'', raw + b'x' * 4096]:
            self.assertIsNone(candidate_power(bad, self.codecs))

    def test_pinned_public_p521_fixture_has_twenty_signed_readings_without_claiming_p511_mapping(self):
        root = Path(os.environ['ECOFLOW_TEST_UPSTREAM'])
        fixture = (root / 'tests/eflib/test_rapid_pro_320.py').read_bytes()
        proto = (root / 'proto/dev_apl_comm.proto').read_bytes()
        self.assertEqual(hashlib.sha256(fixture).hexdigest(),
                         'ba4d9c8cc984d278d7348f5948c7652007df3f7ea61438f1fddbb01afcb96e64')
        self.assertEqual(hashlib.sha256(proto).hexdigest(),
                         'fd4bddc29d0448041d8f9e6e3a921e6d6fc6b8b709cc4ed884c58564dac2d0bb')
        display_proto = proto.split(b'message DisplayPropertyUpload {', 1)[1]
        for definition in [b'optional float pow_in_sum_w = 3;', b'optional float pow_out_sum_w = 4;',
                           b'optional UsbRealDisplayInfo usb_typec1_display_info = 852;',
                           b'optional UsbRealDisplayInfo usb_typec2_display_info = 856;',
                           b'optional UsbRealDisplayInfo usb_typec3_display_info = 853;',
                           b'optional UsbRealDisplayInfo usb_typec4_display_info = 854;',
                           b'optional UsbRealDisplayInfo usb_typeA1_display_info = 855;',
                           b'optional UsbRealDisplayInfo pogopin_1_display_info = 857;']:
            self.assertIn(definition, display_proto)
        nested_proto = proto.split(b'message UsbRealDisplayInfo {', 1)[1].split(b'}', 1)[0]
        for definition in [b'optional float usb_pow = 1;', b'optional float usb_vol = 2;', b'optional float usb_amp = 3;']:
            self.assertIn(definition, nested_proto)
        function = next(node for node in ast.parse(fixture).body
                        if isinstance(node, ast.FunctionDef) and node.name == 'display_packet')
        text = next(node.value for node in ast.walk(function)
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith('AA13'))
        result = candidate_power(bytes.fromhex(text), self.codecs)
        self.assertEqual(len(result), 20)
        by_path = {(row['field_number'], row.get('subfield_number')): row['value'] for row in result}
        self.assertEqual(math.copysign(1, by_path[4, None]), -1)
        for port in [852, 856, 853, 854, 855, 857]:
            self.assertEqual(by_path[port, 1], 0)
            self.assertEqual(math.copysign(1, by_path[port, 1]), -1)
            self.assertEqual(by_path[port, 3], 0)
        self.assertAlmostEqual(by_path[854, 2], -5.2, places=5)
        self.assertAlmostEqual(by_path[855, 2], -5.2, places=5)

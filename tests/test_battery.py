"""Offline battery candidates: typed raw values, explicit absence, strict frames."""

import ast
import math
import os
import unittest
from pathlib import Path

from ecoflow_ble.display import candidate_battery
from fixtures.display import numeric, varint
from test_soc import display_frame
from ecoflow_ble.upstream import load_codecs


@unittest.skipUnless(os.environ.get("ECOFLOW_TEST_UPSTREAM"), "pinned checkout not supplied")
class BatteryCandidateTests(unittest.TestCase):
    def setUp(self):
        self.codecs = load_codecs(os.environ["ECOFLOW_TEST_UPSTREAM"])

    def parse(self, payload):
        return candidate_battery(display_frame(self.codecs, payload), self.codecs)

    def test_signed_power_and_uint32_states_are_preserved_without_interpretation(self):
        for value in [-14.25, -0.0, 0.0, 14.25]:
            row, = self.parse(numeric(158, value))
            self.assertEqual(row, dict(field="pow_get_bms", field_number=158, value=value,
                                       value_type="float32", wire_type=5))
            self.assertEqual(math.copysign(1, row["value"]), math.copysign(1, value))
        for field, name in [(281, "bms_chg_dsg_state"), (282, "cms_chg_dsg_state"), (270, "cms_max_chg_soc")]:
            for value in [0, 1, 100, 0xFFFFFFFF]:
                row, = self.parse(varint(field << 3) + varint(value))
                self.assertEqual(row, dict(field=name, field_number=field, value=value,
                                           value_type="uint32", wire_type=0))
                self.assertIs(type(row["value"]), int)
        self.assertEqual(self.parse(numeric(3, 0)), [])
        self.assertEqual(self.parse(b""), [])

    def test_invalid_battery_fields_or_frames_never_return_partial_candidates(self):
        good = numeric(158, -12.5)
        bad = [good, numeric(158, float("nan")), numeric(158, float("inf")),
               varint(158 << 3) + b"\x00", b"\x80"]
        for field in [281, 282, 270]:
            item = varint(field << 3) + b"\x00"
            bad.extend([item + item, numeric(field, 1),
                        varint(field << 3) + varint(1 << 32),
                        varint(field << 3) + b"\x80\x00"])
        for payload in bad:
            with self.subTest(payload=payload):
                self.assertIsNone(self.parse(good + payload))
        raw = display_frame(self.codecs, good)
        for index in [0, 2, 4, 12, len(raw) - 1]:
            corrupt = bytearray(raw)
            corrupt[index] ^= 1
            self.assertIsNone(candidate_battery(corrupt, self.codecs))

    def test_public_p521_sample_distinguishes_zero_state_from_absent_power(self):
        path = Path(os.environ["ECOFLOW_TEST_UPSTREAM"]) / "tests/eflib/test_rapid_pro_320.py"
        function = next(node for node in ast.parse(path.read_text()).body
                        if isinstance(node, ast.FunctionDef) and node.name == "display_packet")
        text = next(node.value for node in ast.walk(function)
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("AA13"))
        rows = candidate_battery(bytes.fromhex(text), self.codecs)
        self.assertEqual({row["field"]: row["value"] for row in rows},
                         {"cms_batt_temp": 0, "cms_chg_dsg_state": 0, "cms_max_chg_soc": 100})

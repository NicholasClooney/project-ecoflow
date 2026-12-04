"""Temperature candidates preserve raw signed values through private recording."""
import json
import os
import unittest
from pathlib import Path

from ecoflow_ble.board import candidate_event
from ecoflow_ble.board_diagnostics import validate_observation
from ecoflow_ble.board_recording import BoardRecorder
from ecoflow_ble.board_view import BoardState
from ecoflow_ble.display import candidate_battery, diagnostic_observation, reviewed_scalar
from ecoflow_ble.upstream import load_codecs
from fixtures.display import varint, numeric
from test_sample import project
from test_soc import display_frame


class TemperatureBoundaryTests(unittest.TestCase):
    def test_signed_extremes_and_invalid_encodings(self):
        for value in [-2147483648, -12, 0, 35, 2147483647]:
            data = varint(value if value >= 0 else (1 << 64) + value)
            self.assertEqual(reviewed_scalar(102, 0, data)['value'], value)
        for wire, data in [(5, b'\x00'*4), (0, varint(1 << 31)), (0, b'\x00\x00')]:
            with self.assertRaises(ValueError):
                reviewed_scalar(102, wire, data)

    def test_recording_keeps_negative_temperature_and_explicit_absence(self):
        row = dict(field='cms_batt_temp', field_number=102, value=-12,
                   value_type='int32', wire_type=0)
        data = dict(authenticated=True, readings=[row],
                    presence={'cms_batt_temp': True, 'bms_max_cell_temp': False})
        with project():
            with BoardRecorder(BoardState()) as recorder:
                recorder.start('captures/temperature.jsonl')
                recorder.emit('battery_candidate', **data)
            saved = [json.loads(line) for line in Path('captures/temperature.jsonl').read_text().splitlines()]
            event = next(item for item in saved if item['event'] == 'battery_candidate')
            self.assertEqual(event['readings'], [row])
            self.assertFalse(event['presence']['bms_max_cell_temp'])
        for bad in [True, 2.5, 1 << 31, -(1 << 31)-1]:
            self.assertIsNone(candidate_event('battery_candidate', dict(data, readings=[dict(row, value=bad)])))

    @unittest.skipUnless(os.environ.get('ECOFLOW_TEST_UPSTREAM'), 'pinned checkout not supplied')
    def test_all_five_fields_parse_and_retain_without_fabricating_missing_values(self):
        codecs = load_codecs(os.environ['ECOFLOW_TEST_UPSTREAM'])
        payload = b''.join(varint(n << 3) + varint(v if v >= 0 else (1 << 64)+v)
                           for n, v in [(102, 35), (258, -2), (259, 36), (260, 37), (261, 40)])
        raw = display_frame(codecs, payload)
        self.assertEqual([r['value'] for r in candidate_battery(raw, codecs)], [35, -2, 36, 37, 40])
        observation = diagnostic_observation(raw, codecs)
        self.assertIsNotNone(validate_observation(observation))
        self.assertEqual(len(observation['retained_fields']), 5)
        self.assertEqual(candidate_battery(display_frame(codecs, numeric(262, 80)), codecs), [])


class TemperatureDisplayTests(unittest.TestCase):
    def test_temperature_expires_independently_and_disconnect_clears_it(self):
        from ecoflow_ble.board_view import render_board
        from ecoflow_ble.board_web import _public_snapshot
        state = BoardState(now=lambda: 0)
        state.set_connection('connected', now=0)
        state.observe('battery_candidate', {'authenticated': True, 'readings': [
            {'field': 'cms_batt_temp', 'value': 48}]}, received_at=1)
        state.observe('soc_candidate', {'authenticated': True, 'value': 80}, received_at=1)
        self.assertIn('Battery 80.0% · 48°C', render_board(state, now=1, width=80, color=False))
        self.assertEqual(_public_snapshot(state.snapshot(now=1))['battery']['temperature_c'], 48)
        state.observe('soc_candidate', {'authenticated': True, 'value': 80}, received_at=7)
        self.assertIsNone(_public_snapshot(state.snapshot(now=7))['battery']['temperature_c'])
        self.assertIn('· —°C', render_board(state, now=7, width=80, color=False))
        state.observe('battery_candidate', {'authenticated': True, 'readings': [
            {'field': 'cms_batt_temp', 'value': -2}]}, received_at=8)
        self.assertIn('· -2°C', render_board(state, now=8, width=80, color=False))
        state.set_connection('disconnected', now=9)
        self.assertIsNone(state.snapshot(now=9)['battery']['temperature_c'])

    def test_browser_shows_temperature_and_clears_absent_or_stale_reading(self):
        from test_board_web_recording import NODE, browser
        from test_board_web import sample
        if not NODE:
            self.skipTest("Node required for shipped browser script")
        live = sample(battery={"soc_percent": 80, "temperature_c": 48})
        missing = sample(battery={"soc_percent": 80})
        rows = browser([{"snapshot": live}, {"snapshot": missing},
                        {"snapshot": live}, {"snapshot": dict(live, freshness="stale")}])
        self.assertEqual([row["temperature"] for row in rows], ["48", "—", "48", "—"])

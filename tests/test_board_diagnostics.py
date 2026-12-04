"""Offline statistics and safe evidence flows; all payloads are synthetic."""

import copy
import json
import os
from pathlib import Path
import unittest

from ecoflow_ble.board_diagnostics import (
    BoardDiagnostics, diagnostic_record, MAX_ROUTE_GROUPS, MAX_FIELD_GROUPS,
    MAX_FIELDS_PER_OBSERVATION, MAX_RATE_SAMPLES,
)
from ecoflow_ble.board_recording import BoardRecorder
from ecoflow_ble.board_view import BoardState
from ecoflow_ble.display import DISPLAY_ROUTE_TEXT, diagnostic_observation
from ecoflow_ble.upstream import load_codecs
from fixtures.display import message, numeric, varint
from test_sample import project
from test_soc import display_frame


class StatisticsFlows(unittest.TestCase):
    def test_counts_lengths_paths_and_last_seen_while_rate_decays_without_new_frames(self):
        stats = BoardDiagnostics()
        self.assertEqual(stats.snapshot(now=0), dict(received=0, rate_hz=0, parse_failures=0,
                                                   unknown_routes=[], unknown_fields=[]))
        observation = dict(authenticated=True, route=DISPLAY_ROUTE_TEXT, length=50,
                           recognized_route=True, parse_failure=False, recordable=True,
                           retained_fields=[], unknown_fields=[
                               dict(field_number=392, wire_type=2, length=10),
                               dict(field_number=99, wire_type=0, length=1, parent_field_number=852)])
        stats.observe(observation, received_at=10)
        stats.observe(observation, received_at=11)
        observation['unknown_fields'][0]['length'] = 11
        stats.observe(observation, received_at=12)
        for length in [30, 30, 31]:
            stats.observe(dict(observation, route='02:21:01:00:FE:16', length=length,
                               recognized_route=False, parse_failure=True, recordable=False,
                               unknown_fields=[]), received_at=13)
        result = stats.snapshot(now=13)
        self.assertEqual((result['received'], result['rate_hz'], result['parse_failures']), (6, 1.2, 3))
        self.assertEqual(result['unknown_routes'], [dict(route='02:21:01:00:FE:16', length=30, count=2),
                                                   dict(route='02:21:01:00:FE:16', length=31, count=1)])
        self.assertEqual(result['unknown_fields'], [
            dict(field_number=392, wire_type=2, length=10, count=2, last_seen_at=11, candidate_name='bms_main_sn'),
            dict(field_number=392, wire_type=2, length=11, count=1, last_seen_at=12, candidate_name='bms_main_sn'),
            dict(field_number=99, wire_type=0, length=1, count=3, last_seen_at=12, parent_field_number=852)])
        result['unknown_fields'][0]['count'] = 999
        self.assertEqual(stats.snapshot(now=16)['rate_hz'], .8)
        self.assertEqual(stats.snapshot(now=18)['rate_hz'], 0)
        self.assertEqual(stats.snapshot(now=18)['unknown_fields'][0]['count'], 2)
        stats.observe(dict(observation, authenticated=False), received_at=19)
        stats.observe(dict(observation, user_id='private'), received_at=19)
        stats.observe(observation, received_at=float('nan'))
        self.assertEqual(stats.snapshot(now=19)['received'], 6)


    def test_group_caps_keep_existing_counts_and_report_excess_occurrences(self):
        stats = BoardDiagnostics()
        empty = dict(authenticated=True, route=DISPLAY_ROUTE_TEXT, length=20,
                     recognized_route=True, parse_failure=False, recordable=True,
                     retained_fields=[], unknown_fields=[])
        for number in range(MAX_ROUTE_GROUPS + 2):
            stats.observe(dict(empty, route=f'02:21:01:00:AA:{number:02X}',
                               recognized_route=False, parse_failure=True, recordable=False), received_at=10)
        stats.observe(dict(empty, route='02:21:01:00:AA:00',
                           recognized_route=False, parse_failure=True, recordable=False), received_at=11)
        for number in range(MAX_FIELD_GROUPS + 2):
            stats.observe(dict(empty, length=30, unknown_fields=[
                dict(field_number=1000 + number, wire_type=0, length=1)]), received_at=12)
        stats.observe(dict(empty, length=30, unknown_fields=[
            dict(field_number=1000, wire_type=0, length=1)]), received_at=13)
        result = stats.snapshot(now=13)
        self.assertEqual(len(result['unknown_routes']), MAX_ROUTE_GROUPS)
        self.assertEqual(len(result['unknown_fields']), MAX_FIELD_GROUPS)
        self.assertEqual(result['unknown_routes'][0]['count'], 2)
        self.assertEqual(result['unknown_fields'][0]['count'], 2)
        self.assertEqual(result['unknown_fields'][0]['last_seen_at'], 13)
        self.assertEqual(result['received'], MAX_ROUTE_GROUPS + MAX_FIELD_GROUPS + 6)
        self.assertEqual(result['overflow'], dict(route_observations=2, field_observations=2,
                                                 field_entries=0, rate_samples=0))
        result['overflow']['field_observations'] = -1
        self.assertEqual(stats.snapshot(now=13)['overflow']['field_observations'], 2)

    def test_large_field_batch_processes_bounded_prefix_and_preserves_receive_totals(self):
        stats = BoardDiagnostics()
        prefix = [dict(field_number=1000 + number, wire_type=0, length=1)
                  for number in range(MAX_FIELDS_PER_OBSERVATION)]
        # An arbitrary large tail is never inspected, copied or retained by stats.
        observation = dict(authenticated=True, route=DISPLAY_ROUTE_TEXT, length=4096,
                           recognized_route=True, parse_failure=False, recordable=True,
                           retained_fields=[], unknown_fields=prefix + [object()] * 100_000)
        stats.observe(observation, received_at=10)
        result = stats.snapshot(now=10)
        self.assertEqual(result['received'], 1)
        self.assertEqual(result['rate_hz'], .2)
        self.assertEqual(len(result['unknown_fields']), MAX_FIELDS_PER_OBSERVATION)
        self.assertEqual(result['overflow']['field_entries'], 100_000)
        self.assertIsNone(diagnostic_record(observation))

    def test_rate_capacity_reports_lower_bound_and_recovers_after_discarded_samples_expire(self):
        stats = BoardDiagnostics()
        observation = dict(authenticated=True, route=DISPLAY_ROUTE_TEXT, length=20,
                           recognized_route=True, parse_failure=False, recordable=True,
                           retained_fields=[], unknown_fields=[])
        stats.observe(observation, received_at=9)
        for _ in range(MAX_RATE_SAMPLES):
            stats.observe(observation, received_at=10)
        result = stats.snapshot(now=10)
        self.assertEqual(result['received'], MAX_RATE_SAMPLES + 1)
        self.assertEqual(result['rate_hz'], MAX_RATE_SAMPLES / 5)
        self.assertEqual(result['overflow']['rate_samples'], 1)
        self.assertTrue(result['rate_hz_is_lower_bound'])
        self.assertFalse(stats.snapshot(now=14)['rate_hz_is_lower_bound'])
        self.assertEqual(stats.snapshot(now=14)['rate_hz'], MAX_RATE_SAMPLES / 5)
        self.assertEqual(stats.snapshot(now=15)['rate_hz'], 0)
        stats.observe(observation, received_at=16)
        self.assertEqual(stats.snapshot(now=16)['rate_hz'], .2)
        self.assertEqual(stats.snapshot(now=16)['overflow']['rate_samples'], 1)


@unittest.skipUnless(os.environ.get('ECOFLOW_TEST_UPSTREAM'), 'optional pinned checkout not supplied')
class SafeDiagnosticFlows(unittest.TestCase):
    def setUp(self):
        self.codecs = load_codecs(os.environ['ECOFLOW_TEST_UPSTREAM'])

    def observe(self, payload, **kwargs):
        return diagnostic_observation(display_frame(self.codecs, payload, **kwargs), self.codecs)

    def test_original_scalar_encodings_reparse_without_unknown_siblings_or_identity(self):
        marker = b'ID-KEY-SERIAL-PRIVATE'
        reviewed = [numeric(3, -0.0), numeric(262, 88), varint(281 << 3) + varint(4294967295)]
        nested = numeric(1, -12.5) + message(392, marker) + numeric(2, 5)
        payload = reviewed[0] + message(392, marker) + reviewed[1] + message(852, nested) + reviewed[2]
        for xor in [0, 0x6a, 255]:
            observation = self.observe(payload, xor=xor)
            self.assertTrue(observation['recordable'])
            self.assertFalse(observation['parse_failure'])
            text = json.dumps(observation)
            self.assertNotIn(marker.decode(), text)
            self.assertNotIn(marker.hex(), text)
            self.assertEqual(observation['unknown_fields'], [
                dict(field_number=392, wire_type=2, length=len(marker)),
                dict(field_number=392, wire_type=2, length=len(marker), parent_field_number=852)])
            fields = diagnostic_record(observation)['fields']
            self.assertEqual([row['encoded_hex'] for row in fields],
                             [reviewed[0].hex(), reviewed[1].hex(), numeric(1, -12.5).hex(),
                              numeric(2, 5).hex(), reviewed[2].hex()])
            self.assertEqual([row['value'] for row in fields], [-0.0, 88, -12.5, 5, 4294967295])
            # Rebuild a cropped protobuf payload using the retained leaf paths.
            rebuilt = b''.join(bytes.fromhex(row['encoded_hex']) for row in fields
                               if 'parent_field_number' not in row)
            rebuilt += message(852, b''.join(bytes.fromhex(row['encoded_hex']) for row in fields
                                            if row.get('parent_field_number') == 852))
            self.assertNotIn(marker, rebuilt)
            self.assertNotEqual(rebuilt, payload)
            reparsed = diagnostic_record(self.observe(rebuilt))
            self.assertEqual(reparsed['withheld_fields'], [])
            self.assertEqual({(row.get('parent_field_number'), row['field_number']): row['encoded_hex']
                              for row in reparsed['fields']},
                             {(row.get('parent_field_number'), row['field_number']): row['encoded_hex']
                              for row in fields})

    def test_every_reviewed_numeric_leaf_is_retained_but_empty_messages_are_not_zero(self):
        payload = numeric(3, 0) + numeric(4, 1) + numeric(262, 75) + numeric(158, -4)
        payload += b''.join(varint(field << 3) + b'\x01' for field in [270, 281, 282])
        payload += b''.join(message(parent, b''.join(numeric(field, field) for field in [1, 2, 3]))
                            for parent in [852, 853, 854, 855, 856, 857])
        fields = diagnostic_record(self.observe(payload))['fields']
        self.assertEqual(len(fields), 25)
        self.assertTrue(all(row['status'] == 'candidate' for row in fields))
        self.assertEqual(diagnostic_record(self.observe(message(852, b'')))['fields'], [])

    def test_crc_length_version_route_wire_and_numeric_failures_never_record_partial_values(self):
        good = numeric(3, 1)
        raw = display_frame(self.codecs, good)
        invalid_frames = [raw[:-1], raw + b'\0', b'', raw + b'x' * 4096]
        for index in [0, 2, 4, len(raw) - 1]:
            bad = bytearray(raw)
            bad[index] ^= 1
            invalid_frames.append(bytes(bad))
        invalid_frames += [display_frame(self.codecs, good, version=3),
                           display_frame(self.codecs, good, route=bytes.fromhex('02210100fe16'))]
        for bad in invalid_frames:
            observation = diagnostic_observation(bad, self.codecs)
            self.assertTrue(observation['parse_failure'])
            self.assertFalse(observation['recordable'])
            self.assertEqual(observation['retained_fields'], [])
            self.assertIsNone(diagnostic_record(observation))
        bad_payloads = [good + good, varint(3 << 3) + b'\x01', numeric(262, 101),
                        numeric(3, float('nan')), numeric(158, float('inf')),
                        varint(281 << 3) + varint(1 << 32), numeric(281, 1),
                        message(852, numeric(1, 1) + numeric(1, 2)),
                        message(852, message(1, b'secret')), numeric(852, 1),
                        b'\x80', message(852, numeric(1, 1) + b'\x80')]
        for payload in bad_payloads:
            observation = self.observe(payload)
            self.assertTrue(observation['parse_failure'])
            self.assertEqual(observation['retained_fields'], [])
            self.assertIsNone(diagnostic_record(observation))
        for version in [3, 0x13]:
            self.assertIsNone(diagnostic_observation(display_frame(self.codecs, b'secret', version=version,
                                      route=bytes.fromhex('352101013586')), self.codecs))

    def test_unvalidated_envelopes_expose_no_arbitrary_route_bytes(self):
        marker = b'abcdefghijklmnopqr'
        bad = [marker, marker[:12], b'', display_frame(self.codecs, b'', version=0x12)]
        good = display_frame(self.codecs, numeric(3, 1))
        for index in [0, 2, 4, 12, len(good) - 1]:
            damaged = bytearray(good)
            damaged[index] ^= 1
            bad.append(bytes(damaged))
        # A damaged authentication layout must not release its apparent route.
        auth = display_frame(self.codecs, b'PRIVATE', route=bytes.fromhex('352101013586'))
        bad.append(auth[:-1])
        stats = BoardDiagnostics()
        for raw in bad:
            observation = diagnostic_observation(raw, self.codecs)
            self.assertEqual(observation, dict(authenticated=True, route='unavailable', length=len(raw),
                             recognized_route=False, parse_failure=True, recordable=False,
                             unknown_fields=[], retained_fields=[]))
            stats.observe(observation, received_at=10)
        result = stats.snapshot(now=10)
        self.assertEqual(result['received'], len(bad))
        self.assertEqual(result['parse_failures'], len(bad))
        self.assertEqual({row['route'] for row in result['unknown_routes']}, {'unavailable'})
        self.assertNotIn(marker[12:].hex(':').upper(), json.dumps(result))
        for version in [3, 0x13]:
            observation = self.observe(b'PRIVATE', version=version, route=bytes.fromhex('02210100fe16'))
            self.assertEqual(observation['route'], '02:21:01:00:FE:16')
            self.assertFalse(observation['recordable'])
            stats.observe(observation, received_at=11)
        routes = stats.snapshot(now=11)['unknown_routes']
        self.assertIn(dict(route='02:21:01:00:FE:16', length=27, count=2), routes)

    def test_contradictory_record_lengths_and_withheld_reviewed_paths_never_reach_disk(self):
        original = self.observe(numeric(3, 1))
        bad = [dict(original, length=20), dict(original, unknown_fields=[
            dict(field_number=3, wire_type=5, length=3)])]
        for field, parent in [(3, None), (262, None), (281, None), (852, None), (1, 852), (3, 857)]:
            row = dict(field_number=field, wire_type=5, length=4)
            if parent is not None:
                row['parent_field_number'] = parent
            bad.append(dict(original, length=100, unknown_fields=[row]))
        for wire, lengths in [(0, [0, 11]), (1, [0, 7, 9]), (5, [0, 3, 5])]:
            for length in lengths:
                bad.append(dict(original, length=100, unknown_fields=[
                    dict(field_number=392, wire_type=wire, length=length)]))
        with project():
            with BoardRecorder(BoardState()) as recorder:
                recorder.start('captures/consistency.jsonl')
                for observation in bad:
                    recorder.emit('board_diagnostic', observation=observation)
                recorder.emit('board_diagnostic', observation=original)
            rows = [json.loads(line) for line in Path('captures/consistency.jsonl').read_text().splitlines()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['original_frame_length'], 25)

    def test_maximum_valid_field_batch_records_all_metadata_but_bounds_statistical_work(self):
        observation = self.observe((varint(9 << 3) + b'\x00') * 2038)
        self.assertEqual(observation['length'], 4096)
        self.assertEqual(len(diagnostic_record(observation)['withheld_fields']), 2038)
        stats = BoardDiagnostics()
        stats.observe(observation, received_at=10)
        result = stats.snapshot(now=10)
        self.assertEqual(result['received'], 1)
        self.assertEqual(result['unknown_fields'][0]['count'], MAX_FIELDS_PER_OBSERVATION)
        self.assertEqual(result['overflow']['field_entries'], 2038 - MAX_FIELDS_PER_OBSERVATION)

    def test_minimum_frame_budget_covers_tags_varints_and_nested_length_prefix_boundaries(self):
        payloads = [numeric(3, 1), message(852, numeric(1, 1)),
                    message(852, numeric(1, 1) + message(99, b'x' * 120)),
                    message(852, message(99, b'')), message(392, b'x' * 128),
                    message(392, b'x' * 4072),
                    varint(1000 << 3) + b'\x01',
                    varint(1000 << 3) + varint((1 << 64) - 1),
                    varint((1000 << 3) | 1) + b'12345678', numeric(1000, 2)]
        for payload in payloads:
            observation = self.observe(payload)
            self.assertTrue(observation['recordable'])
            self.assertIsNotNone(diagnostic_record(observation))
            self.assertIsNone(diagnostic_record(dict(observation, length=observation['length'] - 1)))
        # An empty reviewed container is omitted, so this is only a minimum budget.
        self.assertIsNotNone(diagnostic_record(self.observe(numeric(3, 1) + message(852, b''))))

    def test_recording_revalidates_encodings_and_metadata_before_writing_private_jsonl(self):
        observation = self.observe(numeric(3, -5) + message(852, numeric(1, 3) + message(99, b'PRIVATE'))
                                   + message(392, b'PRIVATE'))
        bad = []
        for patch in [dict(authenticated=False), dict(recordable=False), dict(parse_failure=True),
                      dict(route='private-id'), dict(route='35:21:01:01:35:86'),
                      dict(user_id='PRIVATE'), dict(length=True), dict(length=-1),
                      dict(unknown_fields=[dict(field_number=392, wire_type=2, length='PRIVATE')]),
                      dict(unknown_fields=[dict(field_number=392, wire_type=2, length=7, value='PRIVATE')]),
                      dict(recordable='PRIVATE'), dict(recognized_route=False),
                      dict(retained_fields='PRIVATE')]:
            bad.append(dict(observation, **patch))
        for patch in [dict(encoded_hex=message(392, b'PRIVATE').hex()),
                      dict(encoded_hex=(numeric(3, 1) + message(392, b'PRIVATE')).hex()),
                      dict(encoded_hex=numeric(3, float('nan')).hex()),
                      dict(encoded_hex='PRIVATE'), dict(field_number=True), dict(wire_type=False),
                      dict(field_number=392, encoded_hex=numeric(392, 1234).hex()),
                      dict(parent_field_number=852, field_number=99, encoded_hex=numeric(99, 1234).hex()),
                      dict(value='PRIVATE'), dict(parent_field_number=392),
                      dict(parent_field_number=None), dict(candidate_name='PRIVATE')]:
            changed = copy.deepcopy(observation)
            changed['retained_fields'][0].update(patch)
            bad.append(changed)
        changed = copy.deepcopy(observation)
        changed['retained_fields'] *= 2
        bad.append(changed)
        with project():
            with BoardRecorder(BoardState()) as recorder:
                recorder.start('captures/diagnostics.jsonl')
                for invalid in bad:
                    recorder.emit('board_diagnostic', observation=invalid)
                recorder.emit('board_diagnostic', observation=observation, raw='PRIVATE')
                recorder.emit('board_diagnostic', observation=observation)
                recorder.emit('soc_candidate', authenticated=True, value=80)
            text = Path('captures/diagnostics.jsonl').read_text()
            self.assertNotIn('PRIVATE', text)
            self.assertNotIn(b'PRIVATE'.hex(), text)
            rows = [json.loads(line) for line in text.splitlines()]
            self.assertEqual([row['event'] for row in rows], ['board_diagnostic', 'soc_candidate'])
            row = rows[0]
            self.assertEqual((row['schema'], row['version']), (1, 1))
            self.assertEqual(row['diagnostic_schema'], 'ecoflow.board.reviewed-telemetry')
            self.assertEqual(row['route'], '02:21:01:00:FE:15')
            self.assertEqual(row['encoding'], 'protobuf-field-hex')
            self.assertEqual(row['scope'], 'reviewed_scalar_fields_only')
            self.assertEqual(len(row['withheld_fields']), 2)

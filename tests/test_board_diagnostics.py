"""Offline statistics and safe evidence flows; all payloads are synthetic."""

import copy
import json
import os
from pathlib import Path
import unittest

from ecoflow_ble.board_diagnostics import BoardDiagnostics, diagnostic_record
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

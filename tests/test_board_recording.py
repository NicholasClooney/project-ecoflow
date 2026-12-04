"""Recording lifecycle and privacy through real private files and failing sinks."""

import json
import stat
import unittest
from pathlib import Path

from ecoflow_ble.board import collect_board
from ecoflow_ble.board_recording import BoardRecorder, RecordingError
from ecoflow_ble.board_view import BoardState, render_board
from test_sample import project


class CandidateBoundaryFlows(unittest.IsolatedAsyncioTestCase):
    async def test_nested_identity_values_and_malformed_candidates_never_reach_disk(self):
        secret = {'user_id': 'nested-private-identity', 'session_key': 'nested-private-key'}
        invalid = [
            ('soc_candidate', dict(value=secret)),
            ('power_candidate', dict(readings=[dict(field='usb_pow', port='C1', value=secret)])),
            ('soc_candidate', dict(value=80, frame_timestamp_utc=secret)),
            ('soc_candidate', dict(value=80, status=secret)),
            ('soc_candidate', dict(value=80, frame_sequence=True)),
            ('soc_candidate', dict(value=80, device_sequence=-1)),
            ('power_candidate', dict(readings=[secret])),
            ('power_candidate', dict(readings=secret)),
            ('power_candidate', dict(readings=[dict(field='usb_pow', port=secret, value=5)])),
            ('battery_candidate', dict(readings=[], presence={'cms_chg_dsg_state': secret})),
            ('battery_candidate', dict(readings=[dict(field='cms_chg_dsg_state', value=-1)])),
            ('battery_candidate', dict(readings=[dict(field='cms_chg_dsg_state', value=1.5)])),
            ('battery_candidate', dict(readings=[dict(field='cms_chg_dsg_state', value=1 << 32)])),
        ]
        for value in [True, float('nan'), float('inf'), -1, 101, [secret]]:
            invalid.append(('soc_candidate', dict(value=value)))
        for value in [False, float('nan'), float('inf'), 1e100, [secret]]:
            invalid.append(('power_candidate', dict(readings=[dict(field='usb_pow', port='C1', value=value)])))
        common = dict(authenticated=True, status='candidate', verified=False, app_verified=False,
                      frame_timestamp_utc='2026-12-04T12:00:00.123Z', frame_sequence=2, device_sequence=3)
        valid = [
            ('soc_candidate', dict(common, field='cms_batt_soc', value=80, unit='percent',
                                   evidence_model='P521', field_number=262, wire_type=5)),
            ('power_candidate', dict(common, evidence_model='P521', p511_mapping='unverified',
                                     value_encoding='signed_raw_float32', readings=[
                                         dict(field='usb_pow', port='C1', field_number=852,
                                              subfield_number=1, value=-5.0, unit='W'),
                                         dict(field='pow_in_sum_w', field_number=3, value=0.0, unit='W')])),
            ('battery_candidate', dict(common, evidence_schema='dev_apl_comm.DisplayPropertyUpload',
                                       p511_mapping='unverified', interpretation='raw; units, signs and state enums unverified',
                                       readings=[dict(field='cms_chg_dsg_state', field_number=282, value=0,
                                                      value_type='uint32', wire_type=0)],
                                       presence={'cms_chg_dsg_state': True})),
        ]
        with project():
            state = BoardState()
            with BoardRecorder(state) as recorder:
                recorder.start('captures/boundary.jsonl')
                async def operation(emit):
                    emit('protocol_stage', status='owned_account_authenticated')
                    for event, data in invalid:
                        emit(event, authenticated=True, **data)
                        recorder.emit(event, authenticated=True, **data)
                    for event, data in valid:
                        emit(event, **data)
                await collect_board(operation, state=state, record=recorder.emit)
            text = Path('captures/boundary.jsonl').read_text()
            self.assertNotIn('nested-private', text)
            self.assertNotIn('user_id', text)
            self.assertNotIn('session_key', text)
            rows = [json.loads(line) for line in text.splitlines()]
            self.assertEqual([row['event'] for row in rows], [event for event, _ in valid])
            for row, (_, expected) in zip(rows, valid):
                for key, value in expected.items():
                    if key == 'presence':
                        self.assertTrue(row[key]['cms_chg_dsg_state'])
                    else:
                        self.assertEqual(row[key], value)


class RecordingFlows(unittest.TestCase):
    def test_start_stop_restart_use_distinct_private_files_and_dynamic_snapshots(self):
        with project():
            state = BoardState()
            names = iter([Path('captures/board-20261204T120001Z.jsonl'), Path('captures/board-20261204T120002Z.jsonl')])
            with BoardRecorder(state, next_path=lambda: next(names)) as recorder:
                self.assertFalse(state.snapshot(now=1)['recording'])
                initial = Path('captures/initial.jsonl')
                recorder.start(initial)
                self.assertTrue(state.snapshot(now=1)['recording'])
                self.assertFalse(state.snapshot(now=1, recording=False)['recording'])
                recorder.emit('raw', hex='secret', user_id='private-identity')
                recorder.emit('soc_candidate', value=80, authenticated=True, user_id='private-identity', key='secret')
                recorder.toggle()
                first = initial.read_bytes()
                self.assertFalse(state.snapshot(now=1)['recording'])
                recorder.toggle()
                recorder.emit('power_candidate', authenticated=True,
                              readings=[dict(field='usb_pow', port='C1', value=-5, serial='secret')])
                recorder.toggle()
                recorder.toggle()
                self.assertTrue(state.recording)
            self.assertFalse(state.recording)
            self.assertEqual(initial.read_bytes(), first)
            files = list(Path('captures').glob('*.jsonl'))
            self.assertEqual(len(files), 3)
            self.assertEqual(stat.S_IMODE(Path('captures').stat().st_mode), 0o700)
            for path in files:
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                text = path.read_text()
                self.assertNotIn('private-identity', text)
                self.assertNotIn('secret', text)
                for line in text.splitlines():
                    row = json.loads(line)
                    self.assertIn(row['event'], ['soc_candidate', 'power_candidate'])
                    self.assertIn('timestamp_utc', row)
            self.assertTrue(state.snapshot(now=1, recording=True)['recording'])

    def test_conflicting_or_outside_destination_is_preserved_and_failure_is_visible_off(self):
        with project() as root:
            Path('captures').mkdir()
            occupied = Path('captures/existing.jsonl')
            occupied.write_text('existing evidence')
            state = BoardState()
            recorder = BoardRecorder(state, next_path=lambda: occupied)
            recorder.toggle()
            self.assertEqual(occupied.read_text(), 'existing evidence')
            self.assertFalse(state.recording)
            self.assertTrue(state.recording_error)
            self.assertIn('REC off', render_board(state, now=1, width=80, color=False))
            self.assertIn('recording failed', render_board(state, now=1, width=80, color=False))
            with self.assertRaises(RecordingError):
                recorder.start(root / 'outside.jsonl')
            self.assertFalse((root / 'outside.jsonl').exists())
            recorder.start('captures/retry.jsonl')
            self.assertTrue(state.recording)
            self.assertFalse(state.recording_error)
            recorder.close()

    def test_write_and_close_failures_are_sanitized_and_turn_recording_off(self):
        for scenario in ['write', 'close']:
            with self.subTest(scenario=scenario), project():
                closed = []
                class Sink:
                    def __init__(self, path):
                        pass
                    def __enter__(self):
                        return self
                    def emit(self, *args, **kwargs):
                        raise OSError('private-identity')
                    def __exit__(self, *args):
                        closed.append(True)
                        if scenario == 'close':
                            raise OSError('private-identity')
                state = BoardState()
                recorder = BoardRecorder(state, open_capture=Sink)
                recorder.start()
                with self.assertRaises(RecordingError) as failure:
                    if scenario == 'write':
                        recorder.emit('soc_candidate', value=80, authenticated=True)
                    else:
                        recorder.close()
                self.assertEqual(closed, [True])
                self.assertFalse(state.recording)
                self.assertTrue(state.recording_error)
                self.assertNotIn('private-identity', str(failure.exception))
                recorder.close()
                self.assertEqual(closed, [True])

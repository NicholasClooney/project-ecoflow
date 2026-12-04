"""Recording lifecycle and privacy through real private files and failing sinks."""

import json
import stat
import unittest
from pathlib import Path

from ecoflow_ble.board_recording import BoardRecorder, RecordingError
from ecoflow_ble.board_view import BoardState, render_board
from test_sample import project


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

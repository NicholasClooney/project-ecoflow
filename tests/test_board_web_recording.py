"""Recording progress from polled JSON through the shipped browser script."""

import json
from contextlib import chdir
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from ecoflow_ble.board_recording import BoardRecorder, RecordingError
from ecoflow_ble.board_view import BoardState, render_board
from ecoflow_ble.capture import Capture
from test_board_web import request, sample, web


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')


def browser(actions):
    result = subprocess.run(
        [NODE, str(ROOT / 'tests/fixtures/board_browser.cjs'),
         str(ROOT / 'src/ecoflow_ble/board_static')],
        input=json.dumps(actions), text=True, capture_output=True, timeout=10,
    )
    if result.returncode:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


@unittest.skipUnless(NODE, 'Node is required for offline browser execution')
class RecordingBrowserTests(unittest.TestCase):
    def test_terminal_and_browser_use_integer_half_up_at_byte_unit_boundaries(self):
        cases = [
            (0, '0 B'), (999, '999 B'), (1000, '1 KB'),
            (1249, '1.2 KB'), (1250, '1.3 KB'), (1251, '1.3 KB'),
            (999949, '999.9 KB'), (999950, '1000 KB'), (999999, '1000 KB'),
            (1000000, '1 MB'), (1249999, '1.2 MB'), (1250000, '1.3 MB'),
            (999949999, '999.9 MB'), (999950000, '1000 MB'), (999999999, '1000 MB'),
            (1000000000, '1 GB'), (1249999999, '1.2 GB'), (1250000000, '1.3 GB'),
            (2**53 - 1, '9007199.3 GB'),
        ]
        state = BoardState()
        state.set_connection('connected')
        state.observe('soc_candidate', {'authenticated': True, 'value': 80}, received_at=10)
        state.recording = True
        state.recording_started_at = 10
        actions = []
        for size, expected in cases:
            with self.subTest(size=size):
                state.recording_bytes = size
                actions.append({'snapshot': state.snapshot(now=10)})
                self.assertIn(f'REC on · 00:00 · {expected}',
                              render_board(state, now=10, width=100, color=False))
        for result, (size, expected) in zip(browser(actions), cases):
            with self.subTest(size=size):
                self.assertEqual(result['recording'], f'REC on · 00:00 · {expected}')

    def test_recording_duration_and_decimal_bytes_follow_each_polled_snapshot(self):
        cases = [
            (0, 0, '00:00', '0 B'), (59, 999, '00:59', '999 B'),
            (60, 1000, '01:00', '1 KB'), (155, 148000, '02:35', '148 KB'),
            (3599, 1500000, '59:59', '1.5 MB'),
            (3600, 1000000000, '1:00:00', '1 GB'),
            (3661, 1500000000, '1:01:01', '1.5 GB'),
            (360000, 148000, '100:00:00', '148 KB'),
        ]
        actions = [{'snapshot': sample(recording=True, recording_elapsed_seconds=seconds,
                                       recording_bytes=size)} for seconds, size, _, _ in cases]
        for result, (_, _, duration, size) in zip(browser(actions), cases):
            self.assertEqual(result['recording'], f'REC on · {duration} · {size}')
            self.assertEqual(result['recording_state'], 'on')
            self.assertEqual(result['freshness'], 'live')

    def test_missing_or_invalid_new_values_preserve_old_recording_responses(self):
        legacy = sample(recording=True)
        del legacy['recording_elapsed_seconds'], legacy['recording_bytes']
        actions = [{'snapshot': legacy}]
        expected = ['REC on']
        for value in (None, -1, 1.5, True, 'SECRET-PATH', {'identity': 'SECRET'}, [], 2**54):
            actions.append({'snapshot': sample(recording=True, recording_elapsed_seconds=value,
                                               recording_bytes=value)})
            expected.append('REC on')
        actions.extend([
            {'snapshot': sample(recording=True, recording_elapsed_seconds=12)},
            {'snapshot': sample(recording=True, recording_bytes=42)},
        ])
        expected += ['REC on · 00:12', 'REC on · 42 B']
        self.assertEqual([row['recording'] for row in browser(actions)], expected)

    def test_stop_stale_disconnect_and_restart_preserve_existing_status_semantics(self):
        on = sample(recording=True, recording_elapsed_seconds=155, recording_bytes=148000)
        actions = [
            {'snapshot': on}, {'advance_ms': 1000},
            {'snapshot': {**on, 'recording': False}},
            {'snapshot': {**on, 'freshness': 'stale'}},
            {'snapshot': {**on, 'freshness': 'offline'}},
            {'snapshot': {**on, 'recording_elapsed_seconds': 0, 'recording_bytes': 0}},
            {'event': 'offline'},
            {'snapshot': on}, {'advance_ms': 3000},
        ]
        rows = browser(actions)
        self.assertEqual([row['recording'] for row in rows], [
            'REC on · 02:35 · 148 KB', 'REC on · 02:35 · 148 KB', 'REC off',
            'REC —', 'REC —', 'REC on · 00:00 · 0 B', 'REC —',
            'REC on · 02:35 · 148 KB', 'REC —',
        ])
        self.assertEqual(rows[1]['freshness'], 'live')
        self.assertEqual(rows[-1]['freshness'], 'stale')


@unittest.skipUnless(NODE, 'Node is required for offline browser execution')
class RecordingWebIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_private_recorder_http_and_page_share_progress_stop_restart_and_failure(self):
        clock = [100.0]
        state = BoardState()
        state.set_connection('connected')
        state.observe('soc_candidate', {'authenticated': True, 'value': 80}, received_at=clock[0])
        snapshots = []

        def capture(path):
            return Capture(path, now=lambda: '2026-12-04T00:00:00Z', monotonic=lambda: clock[0])

        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            with BoardRecorder(state, open_capture=capture, now=lambda: clock[0]) as recorder:
                async with web.serve_board(lambda: state.snapshot(now=clock[0]), port=0) as port:
                    async def snapshot():
                        status, _, body = await request(port)
                        self.assertEqual(status, 200)
                        value = json.loads(body)
                        self.assertNotIn(directory.encode(), body)
                        self.assertNotIn(b'captures/', body)
                        snapshots.append(value)
                        return value

                    idle = await snapshot()
                    self.assertIsNone(idle['recording_elapsed_seconds'])
                    self.assertIsNone(idle['recording_bytes'])
                    recorder.start('captures/first.jsonl')
                    started = await snapshot()
                    self.assertEqual(started['recording_elapsed_seconds'], 0)
                    self.assertEqual(started['recording_bytes'], 0)
                    clock[0] = 255.9
                    state.observe('soc_candidate', {'authenticated': True, 'value': 80}, received_at=clock[0])
                    recorder.emit('soc_candidate', authenticated=True, value=80)
                    recorded_bytes = Path('captures/first.jsonl').read_bytes()
                    current = await snapshot()
                    self.assertEqual(current['recording_elapsed_seconds'], 155)
                    self.assertEqual(current['recording_bytes'], len(recorded_bytes))
                    self.assertIs(type(current['recording_bytes']), int)
                    tui = render_board(state, now=clock[0], width=100, color=False)
                    self.assertIn(f'REC on · 02:35 · {len(recorded_bytes)} B', tui)
                    recorder.close()
                    stopped = await snapshot()
                    self.assertFalse(stopped['recording'])
                    self.assertIsNone(stopped['recording_elapsed_seconds'])
                    self.assertIsNone(stopped['recording_bytes'])
                    recorder.start('captures/second.jsonl')
                    restarted = await snapshot()
                    self.assertEqual(restarted['recording_elapsed_seconds'], 0)
                    self.assertEqual(restarted['recording_bytes'], 0)
                    self.assertEqual(Path('captures/first.jsonl').read_bytes(), recorded_bytes)
                    recorder.capture.file.close()  # Simulate storage loss using only the test file.
                    with self.assertRaises(RecordingError):
                        recorder.emit('soc_candidate', authenticated=True, value=79)
                    failed = await snapshot()
                    self.assertFalse(failed['recording'])
                    self.assertIsNone(failed['recording_elapsed_seconds'])
                    self.assertIsNone(failed['recording_bytes'])
        rows = browser([{'snapshot': value} for value in snapshots])
        self.assertEqual([row['recording'] for row in rows], [
            'REC off', 'REC on · 00:00 · 0 B', f'REC on · 02:35 · {len(recorded_bytes)} B',
            'REC off', 'REC on · 00:00 · 0 B', 'REC off',
        ])

    async def test_recording_without_an_owner_has_null_counters(self):
        state = BoardState()
        state.recording = True
        state.set_connection('connected')
        state.observe('soc_candidate', {'authenticated': True, 'value': 80}, received_at=10)
        async with web.serve_board(lambda: state.snapshot(now=10), port=0) as port:
            _, _, body = await request(port)
        snapshot = json.loads(body)
        self.assertTrue(snapshot['recording'])
        self.assertIsNone(snapshot['recording_elapsed_seconds'])
        self.assertIsNone(snapshot['recording_bytes'])
        self.assertEqual(browser([{'snapshot': snapshot}])[0]['recording'], 'REC on')

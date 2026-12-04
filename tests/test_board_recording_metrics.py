"""Recorder metrics come from successful file operations and a monotonic clock."""

import json
import re
import unittest
from pathlib import Path

from ecoflow_ble.board_recording import BoardRecorder, RecordingError
from ecoflow_ble.board_view import BoardState, render_board
from ecoflow_ble.capture import Capture
from test_sample import project


class RecordingMetricFlows(unittest.TestCase):
    def assert_off(self, state, now):
        self.assertIsNone(state.elapsed(now))
        for override in [None, False, True]:
            snapshot = state.snapshot(now=now, recording=override)
            self.assertIsNone(snapshot['recording_elapsed_seconds'])
            self.assertIsNone(snapshot['recording_bytes'])
            self.assertEqual(snapshot['recording'], state.recording if override is None else override)

    def test_initial_output_starts_after_open_and_counts_only_successful_lines_then_reopening_resets(self):
        with project():
            state, clock = BoardState(), [10.0]
            self.assert_off(state, clock[0])
            class DelayedCapture(Capture):
                def __enter__(capture):
                    self.assert_off(state, clock[0])
                    result = super().__enter__()
                    clock[0] += 2
                    return result
            names = iter(['captures/reopened.jsonl'])
            with BoardRecorder(state, open_capture=DelayedCapture, now=lambda: clock[0],
                               next_path=lambda: next(names)) as recorder:
                initial = Path('captures/initial.jsonl')
                recorder.start(initial)
                self.assertEqual(state.elapsed(12), 0)
                self.assertEqual(state.elapsed(11), 0)
                self.assertEqual(state.elapsed(12.99), 0)
                self.assertEqual(state.snapshot(now=12)['recording_bytes'], 0)
                clock[0] = 167
                self.assertEqual(state.elapsed(clock[0]), 155)
                row = recorder.emit('soc_candidate', value=73, authenticated=True)
                self.assertEqual(json.loads(initial.read_text()), row)
                self.assertEqual(state.snapshot(now=clock[0])['recording_bytes'], len(initial.read_bytes()))
                first_size = state.recording_bytes
                recorder.emit('raw', private='not recorded')
                self.assertEqual(state.recording_bytes, first_size)
                recorder.emit('soc_candidate', value=72, authenticated=True)
                self.assertGreater(state.recording_bytes, first_size)
                self.assertEqual(state.recording_bytes, initial.stat().st_size)
                self.assertIn('REC on · 02:35', render_board(state, now=clock[0], width=80, color=False))
                hidden = state.snapshot(now=clock[0], recording=False)
                self.assertFalse(hidden['recording'])
                self.assertIsNone(hidden['recording_elapsed_seconds'])
                self.assertIsNone(hidden['recording_bytes'])
                recorder.start('captures/ignored.jsonl')
                self.assertEqual(state.elapsed(clock[0]), 155)
                self.assertFalse(Path('captures/ignored.jsonl').exists())
                recorder.toggle()
                saved = initial.read_bytes()
                self.assert_off(state, clock[0])
                recorder.emit('soc_candidate', value=71, authenticated=True)
                self.assertEqual(initial.read_bytes(), saved)
                recorder.toggle()
                self.assertEqual(state.elapsed(clock[0]), 0)
                self.assertEqual(state.recording_bytes, 0)
            self.assert_off(state, clock[0])

    def test_capture_byte_count_matches_exact_utf8_jsonl_and_preserves_return_value(self):
        with project():
            path = Path('captures/unicode.jsonl')
            with Capture(path, now=lambda: 'UTC', monotonic=lambda: 4) as capture:
                self.assertEqual(capture.bytes_written, 0)
                for data in ['中文 · é 🦊', 'line\nbreak', {'nested': '\r\n'}]:
                    row = capture.emit('synthetic', data=data)
                    content = path.read_bytes()
                    self.assertEqual(capture.bytes_written, len(content))
                    self.assertEqual(json.loads(content.splitlines()[-1]), row)
                    self.assertTrue(content.endswith(b'\n'))
                    self.assertNotIn(b'\r\n', content)

    def test_open_write_flush_and_close_failures_clear_metrics_and_retry_starts_fresh(self):
        for failure in ['open', 'write', 'short_write', 'flush', 'close']:
            with self.subTest(failure=failure), project():
                state, clock, fail = BoardState(), [100], [True]
                captures = []
                class Stream:
                    def __init__(self, file):
                        self.file = file
                    def write(self, line):
                        if fail[0] and failure == 'write':
                            raise OSError('private')
                        if fail[0] and failure == 'short_write':
                            return self.file.write(line[:3])
                        return self.file.write(line)
                    def flush(self):
                        if fail[0] and failure == 'flush':
                            raise OSError('private')
                        self.file.flush()
                    def close(self):
                        self.file.close()
                        if fail[0] and failure == 'close':
                            raise OSError('private')
                class FailingCapture(Capture):
                    def __enter__(self):
                        if fail[0] and failure == 'open':
                            raise OSError('private')
                        super().__enter__()
                        self.file = Stream(self.file)
                        captures.append(self)
                        return self
                with BoardRecorder(state, open_capture=FailingCapture, now=lambda: clock[0]) as recorder:
                    with self.assertRaises(RecordingError):
                        recorder.start('captures/failure.jsonl')
                        clock[0] += 10
                        if failure == 'close':
                            recorder.close()
                        else:
                            recorder.emit('soc_candidate', value=73, authenticated=True)
                    self.assert_off(state, clock[0])
                    self.assertTrue(state.recording_error)
                    if captures:
                        self.assertEqual(captures[0].bytes_written, 0)
                    fail[0] = False
                    recorder.start('captures/retry.jsonl')
                    self.assertEqual(state.elapsed(clock[0]), 0)
                    self.assertEqual(state.recording_bytes, 0)
                    self.assertFalse(state.recording_error)
                    recorder.emit('soc_candidate', value=73, authenticated=True)
                    self.assertEqual(state.recording_bytes, Path('captures/retry.jsonl').stat().st_size)

    def test_duration_size_and_footer_fit_normal_and_debug_views_without_changing_rec_pulse(self):
        with project():
            state = BoardState()
            class Sink:
                def __init__(self, path):
                    self.bytes_written = 148_000  # Synthetic already-written header.
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    pass
            with BoardRecorder(state, open_capture=Sink, now=lambda: 100) as recorder:
                recorder.start()
                for seconds, text in [(0, '00:00'), (155, '02:35'), (3599, '59:59'),
                                      (3600, '1:00:00'), (3755, '1:02:35')]:
                    self.assertEqual(state.elapsed(100 + seconds + .99), seconds)
                    self.assertIn(f'REC on · {text} · 148 KB',
                                  render_board(state, now=100 + seconds, width=100, color=False))
                for size, text in [(0, '0 B'), (999, '999 B'), (1000, '1 KB'), (148000, '148 KB'),
                                   (1_500_000, '1.5 MB'), (2_000_000_000, '2 GB')]:
                    state.recording_bytes = size
                    self.assertIn(text, render_board(state, now=255, width=100, color=False))
                for debug in [False, True]:
                    state.debug_visible = debug
                    for width in [1, 12, 32, 80, 100]:
                        plain = render_board(state, now=255, width=width, color=False)
                        colored = render_board(state, now=255, width=width, color=True)
                        self.assertEqual(re.sub(r'\033\[[0-9;]*m', '', colored), plain)
                        self.assertTrue(all(len(line) <= width for line in plain.splitlines()))
                        self.assertTrue(''.join(plain.split()).endswith('q/Escquit·Ctrl-Cexit'))
                self.assertNotEqual(render_board(state, now=255, width=80, color=True),
                                    render_board(state, now=255.5, width=80, color=True))
            text = render_board(state, now=400, width=80, color=False)
            self.assertIn('REC off', text)
            self.assertNotIn('1:00:00', text)
            self.assert_off(state, 400)

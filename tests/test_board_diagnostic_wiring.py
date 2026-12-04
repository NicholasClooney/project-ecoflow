"""Board-owned diagnostics, recording and terminal flows using synthetic data."""

import asyncio
import io
import json
import os
import pty
import termios
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from ecoflow_ble.board import Terminal, collect_board, main, present
from ecoflow_ble.board_recording import BoardRecorder, RecordingError
from ecoflow_ble.board_view import BoardState, render_board
from ecoflow_ble.capture import Capture
from ecoflow_ble.display import DISPLAY_ROUTE_TEXT, wire_entries, reviewed_scalar
from fixtures.display import numeric
from test_board_web_cli import available_port, evidence_directory, get, unexpected
from test_sample import project
from test_soc import display_frame
import test_type7_auth as protocol_fixtures


def observation():
    return dict(authenticated=True, route=DISPLAY_ROUTE_TEXT, length=40,
                recognized_route=True, parse_failure=False, recordable=True,
                retained_fields=[dict(field_number=262, wire_type=5, encoded_hex=numeric(262, 73).hex())],
                unknown_fields=[dict(field_number=392, wire_type=2, length=8)])


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


class CollectorDiagnosticFlows(unittest.IsolatedAsyncioTestCase):
    async def test_generic_capture_callback_gets_only_fully_validated_rebuilt_recordable_observations(self):
        with project():
            state, original = BoardState(), observation()
            path = Path('captures/generic.jsonl')
            with Capture(path) as capture:
                async def operation(emit):
                    emit('protocol_stage', status='owned_account_authenticated')
                    invalid = dict(observation(), unknown_fields=[dict(field_number=392, wire_type=2,
                                   length=8, value='private-marker')])
                    emit('board_diagnostic', observation=invalid)
                    # A corrupt tail past the bounded statistics prefix must still
                    # fail full evidence validation before any generic callback.
                    emit('board_diagnostic', observation=dict(observation(), length=4096,
                         unknown_fields=observation()['unknown_fields'] * 128 + invalid['unknown_fields']))
                    emit('board_diagnostic', observation=dict(observation(), route='unavailable', length=3,
                         recognized_route=False, parse_failure=True, recordable=False,
                         retained_fields=[], unknown_fields=[]))
                    emit('board_diagnostic', observation=original)
                await collect_board(operation, state=state, now=lambda: 10, record=capture.emit)
            row, = records(path)
            self.assertEqual(row['observation'], original)
            self.assertNotIn('private-marker', path.read_text())
            self.assertEqual(state.diagnostics.snapshot(now=10)['received'], 3)
            forwarded = []
            async def repeat(emit):
                emit('protocol_stage', status='owned_account_authenticated')
                emit('board_diagnostic', observation=original)
            await collect_board(repeat, state=state, now=lambda: 10,
                                record=lambda event, **data: forwarded.append(data['observation']))
            original['retained_fields'][0]['encoded_hex'] = 'private-marker'
            self.assertEqual(forwarded[0]['retained_fields'][0]['encoded_hex'], numeric(262, 73).hex())

    async def test_explicit_non_true_authentication_closes_diagnostic_gate_even_after_success(self):
        for marker in [False, None, 0, 1, 'true', [], {}]:
            with self.subTest(marker=marker), project():
                state = BoardState()
                with BoardRecorder(state) as recorder:
                    recorder.start('captures/auth.jsonl')
                    async def operation(emit):
                        emit('protocol_stage', status='owned_account_authenticated', authenticated=marker)
                        self.assertEqual(state.connection, 'disconnected')
                        emit('board_diagnostic', observation=observation())
                        emit('protocol_stage', status='owned_account_authenticated', authenticated=True)
                        emit('board_diagnostic', observation=observation())
                        emit('protocol_stage', status='owned_account_authenticated', authenticated=marker)
                        self.assertEqual(state.connection, 'disconnected')
                        emit('board_diagnostic', observation=observation())
                        emit('protocol_stage', status='owned_account_authenticated')
                        emit('board_diagnostic', observation=observation())
                    await collect_board(operation, state=state, now=lambda: 10, record=recorder.emit)
                self.assertEqual(len(records(Path('captures/auth.jsonl'))), 2)
                self.assertEqual(state.diagnostics.snapshot(now=10)['received'], 2)

    async def test_only_current_authenticated_observations_reach_statistics_and_private_recording(self):
        with project():
            state = BoardState()
            with BoardRecorder(state) as recorder:
                recorder.start('captures/diagnostics.jsonl')
                async def operation(emit):
                    emit('board_diagnostic', observation=observation())
                    self.assertEqual(state.diagnostics.snapshot(now=10)['received'], 0)
                    emit('protocol_stage', status='owned_account_authenticated')
                    for invalid in [None, {}, dict(observation(), authenticated=False),
                                    dict(observation(), authenticated=1)]:
                        emit('board_diagnostic', observation=invalid)
                    emit('board_diagnostic', observation=observation(), user_id='private')
                    baseline = state.snapshot(now=10)
                    emit('board_diagnostic', observation=observation())
                    emit('board_diagnostic', observation=dict(observation(), route='02:21:01:00:FE:16',
                         recognized_route=False, parse_failure=True, recordable=False,
                         retained_fields=[], unknown_fields=[]))
                    emit('board_diagnostic', observation=dict(observation(), route='unavailable', length=3,
                         recognized_route=False, parse_failure=True, recordable=False,
                         retained_fields=[], unknown_fields=[]))
                    current = state.snapshot(now=10)
                    self.assertGreater(current.pop('recording_bytes'), baseline.pop('recording_bytes'))
                    self.assertEqual(current, baseline)
                    self.assertFalse(state.debug_visible)
                    emit('soc_candidate', authenticated=True, value=73)
                    emit('phase', status='failed')
                    emit('board_diagnostic', observation=observation())
                    emit('protocol_stage', status='owned_account_authenticated')
                    emit('connection_cleanup', status='native_disconnected')
                    emit('board_diagnostic', observation=observation())
                await collect_board(operation, state=state, now=lambda: 10, record=recorder.emit)
            stats = state.diagnostics.snapshot(now=10)
            self.assertEqual((stats['received'], stats['parse_failures'], stats['rate_hz']), (3, 2, .6))
            self.assertEqual(stats['unknown_fields'][0]['candidate_name'], 'bms_main_sn')
            rows = records(Path('captures/diagnostics.jsonl'))
            self.assertEqual([row['event'] for row in rows], ['board_diagnostic', 'soc_candidate'])
            self.assertEqual(rows[0]['fields'][0]['encoded_hex'], numeric(262, 73).hex())
            self.assertEqual(state.connection, 'disconnected')
            self.assertFalse(state.recording)
            # A legacy headless invocation reuses the state without taking REC ownership.
            async def again(emit):
                emit('board_diagnostic', observation=observation())
                emit('protocol_stage', status='owned_account_authenticated')
                emit('board_diagnostic', observation=observation())
            await collect_board(again, state=state, now=lambda: 11)
            self.assertEqual(state.diagnostics.snapshot(now=11)['received'], 4)
            self.assertFalse(state.recording)

    async def test_diagnostic_recording_failure_uses_existing_cleanup_and_final_rec_off_path(self):
        state, drawn, cleaned = BoardState(), asyncio.Event(), []
        def render(*args, **kwargs):
            drawn.set()
            return render_board(*args, **kwargs)
        def record(*args, **kwargs):
            raise RecordingError('Recording write failed; REC is off and the board has stopped.')
        async def operation(emit):
            try:
                emit('protocol_stage', status='owned_account_authenticated')
                await drawn.wait()
                emit('board_diagnostic', observation=observation())
            finally:
                cleaned.append(True)
        terminal = Terminal(io.StringIO(), environment={})
        with self.assertRaises(RecordingError):
            await present(operation, state=state, terminal=terminal, render=render,
                          now=lambda: 10, recording=True, record=record)
        self.assertEqual(cleaned, [True])
        self.assertEqual(state.connection, 'disconnected')
        self.assertIn('REC off', '\n'.join(terminal.previous))

    async def test_real_d_and_r_keys_switch_one_panel_and_record_only_while_enabled(self):
        with project():
            state, queue = BoardState(), asyncio.Queue()
            master, slave = pty.openpty()
            original = termios.tcgetattr(slave)
            output = io.StringIO()
            output.isatty = lambda: True
            with os.fdopen(slave) as stream, BoardRecorder(state) as recorder:
                terminal = Terminal(output, environment={'NO_COLOR': '1'}, input_stream=stream,
                                    terminal_width=lambda: 80)
                terminal.on_record = recorder.toggle
                async def operation(emit):
                    try:
                        emit('protocol_stage', status='owned_account_authenticated')
                        emit('soc_candidate', authenticated=True, value=73)
                        while True:
                            delivered = await queue.get()
                            emit('board_diagnostic', observation=observation())
                            delivered.set()
                    finally:
                        recorder.close()
                async def until(predicate):
                    async def spin():
                        while not predicate():
                            await asyncio.sleep(0)
                    await asyncio.wait_for(spin(), 2)
                async def frame():
                    delivered = asyncio.Event()
                    queue.put_nowait(delivered)
                    await asyncio.wait_for(delivered.wait(), 2)
                task = asyncio.create_task(present(operation, state=state, terminal=terminal,
                    render=render_board, now=lambda: 10, sleep=lambda _: asyncio.sleep(0), record=recorder.emit))
                try:
                    await until(lambda: not termios.tcgetattr(stream)[3] & termios.ICANON)
                    baseline = state.snapshot(now=10)
                    await frame()
                    self.assertFalse(Path('captures').exists())
                    os.write(master, b'd')
                    await until(lambda: state.debug_visible and 'Stats for nerds' in '\n'.join(terminal.previous))
                    self.assertEqual(state.snapshot(now=10), baseline)
                    self.assertFalse(Path('captures').exists())
                    os.write(master, b'r')
                    await until(lambda: state.recording)
                    await frame()
                    first = next(Path('captures').glob('*.jsonl'))
                    os.write(master, b'r')
                    await until(lambda: not state.recording)
                    saved = first.read_bytes()
                    await frame()
                    self.assertEqual(first.read_bytes(), saved)
                    os.write(master, b'dr')
                    await until(lambda: not state.debug_visible and state.recording)
                    await frame()
                    self.assertEqual(len(list(Path('captures').glob('*.jsonl'))), 2)
                    self.assertEqual(state.diagnostics.snapshot(now=10)['received'], 4)
                    for path in Path('captures').glob('*.jsonl'):
                        row, = records(path)
                        raw = bytes.fromhex(row['fields'][0]['encoded_hex'])
                        field, wire, value, _ = next(wire_entries(raw))
                        self.assertEqual((field, wire), (262, 5))
                        self.assertEqual(reviewed_scalar(field, wire, value)['value'], 73.0)
                    os.write(master, b'q')
                    await asyncio.wait_for(task, 2)
                    restored = termios.tcgetattr(stream)
                    restored[3] &= ~getattr(termios, 'PENDIN', 0)
                    original[3] &= ~getattr(termios, 'PENDIN', 0)
                    self.assertEqual(restored, original)
                    self.assertFalse(state.recording)
                    self.assertFalse(terminal.active)
                    self.assertNotIn('\033[2J', output.getvalue())
                    self.assertNotRegex(output.getvalue(), r'\033\[[0-9;]*m')
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    os.close(master)


@unittest.skipUnless(os.environ.get('ECOFLOW_TEST_UPSTREAM'), 'optional pinned checkout not supplied')
class LiveDriverDiagnosticFlows(unittest.TestCase):
    def test_actual_driver_opts_in_and_web_only_record_preserves_legacy_candidates_and_public_snapshot(self):
        for mode in ['--web-only', '--no-web']:
            for rejected in [False, True]:
                with self.subTest(mode=mode, rejected=rejected), evidence_directory():
                    f = protocol_fixtures.SessionProtocolTests.fixture(self, 'rejected' if rejected else 'status_only')
                    port, output = available_port(), io.StringIO()
                    async def run(args, expected, codecs, log, **options):
                        ciphertext = await f.encrypt_raw(display_frame(f.codecs, numeric(262, 73) + numeric(3, 5)))
                        f.hooks.before_status = ciphertext
                        f.hooks.before_auth = ciphertext
                        f.hooks.auth_chunks = [ciphertext]
                        received = asyncio.Event()
                        def emit(event, **data):
                            log.emit(event, **data)
                            if event == 'board_diagnostic':
                                received.set()
                        task = asyncio.create_task(options['driver'](write=f.write, receive=f.receive,
                                                    generate=f.generate, emit=emit))
                        waiter = asyncio.create_task(received.wait())
                        try:
                            done, _ = await asyncio.wait([task, waiter], timeout=2,
                                                         return_when=asyncio.FIRST_COMPLETED)
                            if task in done:
                                await task
                            self.assertTrue(received.is_set(), 'board driver did not emit diagnostics')
                            if mode == '--web-only':
                                snapshot = await get(port)
                                metrics = {'recording_elapsed_seconds', 'recording_bytes'}
                                self.assertEqual(set(snapshot) - metrics, set(BoardState().snapshot(now=0)) - metrics)
                                self.assertEqual(snapshot['battery']['soc_percent'], 73)
                                self.assertTrue(snapshot['recording'])
                                for forbidden in ['encoded_hex', 'diagnostic', 'observation', 'route']:
                                    self.assertNotIn(forbidden, json.dumps(snapshot))
                        finally:
                            task.cancel()
                            waiter.cancel()
                            await asyncio.gather(task, waiter, return_exceptions=True)
                    arguments = [mode, '--temporary-id', '--record']
                    if mode == '--web-only':
                        arguments += ['--web-port', str(port)]
                    def launch():
                        main(arguments, prompt=lambda: f.user_id, make_keychain=unexpected,
                             load_primitives=lambda _: f.codecs, run_session=run, output=output)
                    if rejected:
                        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
                            launch()
                        self.assertEqual(failure.exception.code, 1)
                    else:
                        launch()
                    paths = list(Path('captures').glob('board-*.jsonl'))
                    self.assertEqual(len(paths), 1)
                    rows = records(paths[0])
                    if rejected:
                        self.assertEqual(rows, [])
                    else:
                        self.assertEqual([row['event'] for row in rows],
                                         ['soc_candidate', 'power_candidate', 'battery_candidate', 'board_diagnostic'])
                        self.assertEqual(rows[-1]['fields'][0]['encoded_hex'], numeric(262, 73).hex())

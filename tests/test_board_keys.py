"""Exit keys over a synthetic PTY; never open a real BLE or Keychain session."""

import asyncio
import io
import os
import pty
import select
import signal
import subprocess
import sys
import termios
import tempfile
import time
import unittest
from pathlib import Path

from ecoflow_ble.board import Terminal
from ecoflow_ble.board_keys import ExitKeys


LIVE = r'''
import asyncio, json, os, tempfile
from pathlib import Path
from types import SimpleNamespace
from ecoflow_ble.board import main
from test_type7 import advertisement_record
cleaned = []

async def run(args, expected, codecs, log, **options):
    await asyncio.sleep(0.1)  # Discovery yields before the synchronous prompt.
    options['prepare']()
    log.emit('protocol_stage', status='owned_account_authenticated')
    log.emit('soc_candidate', value=80, authenticated=True)
    try:
        await asyncio.Event().wait()
    finally:
        log.emit('connection_cleanup', status='native_disconnected')
        cleaned.append(True)

with tempfile.TemporaryDirectory() as directory:
    os.chdir(directory)
    Path('captures').mkdir()
    Path('captures/selected-scan.jsonl').write_text(json.dumps(advertisement_record()) + '\n')
    try:
        main(['--no-web', '--output', 'captures/keys.jsonl'],
             make_keychain=lambda: SimpleNamespace(read=lambda: None, write=lambda value: None),
             load_primitives=lambda _: object(), run_session=run)
    finally:
        if cleaned:
            print('CLEANED', flush=True)
        content = Path('captures/keys.jsonl').read_text()
        if 'soc_candidate' in content and '123456789' not in content:
            print('RECORD_OK', flush=True)
'''


class PTY:
    def __init__(self, arguments, *, no_color=False, cwd=None):
        self.master, self.slave = pty.openpty()
        termios.tcsetwinsize(self.slave, (40, 80))
        self.original = termios.tcgetattr(self.slave)
        environment = {key: value for key, value in os.environ.items() if key != "NO_COLOR"}
        environment.update(TERM="xterm-256color", PYTHONPATH=os.pathsep.join(sys.path))
        if no_color:
            environment["NO_COLOR"] = "1"
        self.process = subprocess.Popen([sys.executable, *arguments], stdin=self.slave,
            stdout=self.slave, stderr=self.slave, start_new_session=True, env=environment, cwd=cwd)
        self.output = bytearray()

    def pump(self, duration=0.01):
        if select.select([self.master], [], [], duration)[0]:
            self.output.extend(os.read(self.master, 65536))

    def until(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate() and self.process.poll() is None and time.monotonic() < deadline:
            self.pump()
        if not predicate():
            raise AssertionError(self.output.decode(errors="replace"))

    def ready(self):
        self.until(lambda: not termios.tcgetattr(self.slave)[3] & termios.ICANON)

    def finish(self):
        self.until(lambda: self.process.poll() is not None)
        while select.select([self.master], [], [], 0)[0]:
            self.pump(0)
        restored = termios.tcgetattr(self.slave)
        # macOS sets PENDIN while reprocessing queued input after canonical
        # restoration; this is a kernel transient, not an input-mode setting.
        restored[3] &= ~getattr(termios, 'PENDIN', 0)
        original = list(self.original)
        original[3] &= ~getattr(termios, 'PENDIN', 0)
        if restored != original:
            raise AssertionError("Terminal mode was not restored")
        return self.process.returncode, self.output.decode(errors="replace")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        if self.process.poll() is None:
            self.process.kill()
        os.close(self.master)
        os.close(self.slave)
        self.process.wait(timeout=2)


class KeySequences(unittest.TestCase):
    def test_only_plain_d_toggles_debug_and_keeps_record_and_exit_keys(self):
        for sequence in (b'\x1bd', b'\x1b[d', b'\x1bOd', b'\x1b[1;5d', b'D'):
            for chunks in ([sequence], [bytes([byte]) for byte in sequence]):
                with self.subTest(chunks=chunks):
                    parser = ExitKeys()
                    for chunk in chunks:
                        self.assertFalse(parser.feed(chunk))
                    self.assertEqual(parser.debug_toggles, 0)
                    self.assertEqual(parser.record_toggles, 0)
                    self.assertFalse(parser.pending_escape)
                    self.assertFalse(parser.feed(b'drddr'))
                    self.assertEqual(parser.debug_toggles, 3)
                    self.assertEqual(parser.record_toggles, 2)
                    self.assertTrue(parser.feed(b'q'))

    def test_debug_and_record_callbacks_work_together_and_restore_terminal(self):
        script = '''
import asyncio, sys
from ecoflow_ble.board_keys import wait_for_exit
from ecoflow_ble.board_view import BoardState
state = BoardState()
def debug():
    state.debug_visible = not state.debug_visible
    print('DEBUG', state.debug_visible, flush=True)
def record():
    state.recording = not state.recording
    print('RECORD', state.recording, flush=True)
asyncio.run(wait_for_exit(sys.stdin, on_debug=debug, on_record=record))
print('DONE', flush=True)
'''
        with PTY(['-c', script], no_color=True) as terminal:
            terminal.ready()
            os.write(terminal.master, b'\x1bd\x1b[d\x1bOdDdr')
            terminal.until(lambda: b'DEBUG True' in terminal.output and b'RECORD True' in terminal.output)
            os.write(terminal.master, b'ddr')
            terminal.until(lambda: b'DEBUG False' in terminal.output and b'RECORD False' in terminal.output)
            os.write(terminal.master, b'dq')
            code, output = terminal.finish()
            self.assertEqual(code, 0, output)
            self.assertEqual(output.count('DEBUG True'), 2)
            self.assertEqual(output.count('DEBUG False'), 2)
            self.assertEqual(output.count('RECORD True'), 1)
            self.assertEqual(output.count('RECORD False'), 1)
            self.assertIn('DONE', output)

    def test_optional_debug_callback_and_callback_failure_restore_terminal(self):
        for callback in ('None', 'fail'):
            script = '''
import asyncio, sys
from ecoflow_ble.board_keys import wait_for_exit
def fail():
    raise RuntimeError('synthetic debug failure')
try:
    asyncio.run(wait_for_exit(sys.stdin, on_debug=CALLBACK))
except RuntimeError as error:
    print(error, flush=True)
'''.replace('CALLBACK', callback)
            with self.subTest(callback=callback), PTY(['-c', script]) as terminal:
                terminal.ready()
                os.write(terminal.master, b'dq')
                code, output = terminal.finish()
                self.assertEqual(code, 0, output)
                if callback == 'fail':
                    self.assertIn('synthetic debug failure', output)

    def test_lowercase_q_and_escape_are_distinct_from_arrow_and_alt_sequences(self):
        for sequence in [b'\x1b[A', b'\x1b[B', b'\x1bOC', b'\x1b[1;5D', b'\x1bq', b'Q']:
            parser = ExitKeys()
            for byte in sequence:
                self.assertFalse(parser.feed(bytes([byte])))
            self.assertFalse(parser.pending_escape)
            self.assertTrue(parser.feed(b'q'))
        parser = ExitKeys()
        self.assertFalse(parser.feed(b'\x1b'))
        self.assertTrue(parser.pending_escape)

    def test_keyboard_requires_both_ttys_even_when_color_is_disabled(self):
        output, input_stream = io.StringIO(), io.StringIO()
        output.isatty = lambda: True
        terminal = Terminal(output, input_stream=input_stream, environment={})
        self.assertFalse(terminal.interactive)
        input_stream.isatty = lambda: True
        self.assertTrue(terminal.interactive)
        self.assertTrue(Terminal(output, input_stream=input_stream, environment={"NO_COLOR": "1"}).interactive)

    def test_demo_q_escape_and_ctrl_c_restore_terminal(self):
        for key, code in [(b'q', 0), (b'\x1b', 0), (None, 130)]:
            with self.subTest(key=key), PTY(['-m', 'ecoflow_ble.board', '--demo']) as terminal:
                terminal.ready()
                if key is None:
                    terminal.process.send_signal(signal.SIGINT)
                else:
                    os.write(terminal.master, key)
                actual, output = terminal.finish()
                self.assertEqual(actual, code, output)
                self.assertIn('DEMO', output)
                self.assertIn('\033[?25h', output)

    def test_arrow_sequences_do_not_exit_and_no_color_emits_no_sgr(self):
        with PTY(['-m', 'ecoflow_ble.board', '--demo'], no_color=True) as terminal:
            terminal.ready()
            for sequence in [b'\x1b[A', b'\x1bOB', b'\x1b[1;5C']:
                os.write(terminal.master, sequence)
            # Hold longer than Escape's ambiguity window; arrows must not quit.
            for _ in range(4):
                terminal.pump(0.05)
            self.assertIsNone(terminal.process.poll())
            os.write(terminal.master, b'q')
            code, output = terminal.finish()
            self.assertEqual(code, 0, output)
            self.assertNotRegex(output, r'\033\[[0-9;]*m')

    def test_r_toggles_new_private_files_and_never_reopens_initial_output(self):
        for initial in [False, True]:
            with self.subTest(initial=initial), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                args = ['-m', 'ecoflow_ble.board', '--demo']
                if initial:
                    args += ['--output', 'captures/initial.jsonl']
                with PTY(args, cwd=directory, no_color=True) as terminal:
                    terminal.ready()
                    if not initial:
                        os.write(terminal.master, b'r')
                    terminal.until(lambda: bool(list(root.glob('captures/*.jsonl'))))
                    first = next(root.glob('captures/*.jsonl'))
                    terminal.until(lambda: first.stat().st_size > 0)
                    os.write(terminal.master, b'r')
                    # Synchronize stop through the stable plain REC status.
                    for _ in range(6):
                        terminal.pump(0.05)
                    saved = first.read_bytes()
                    os.write(terminal.master, b'r')
                    terminal.until(lambda: len(list(root.glob('captures/*.jsonl'))) == 2)
                    self.assertEqual(first.read_bytes(), saved)
                    other = next(path for path in root.glob('captures/*.jsonl') if path != first)
                    self.assertTrue(other.name.startswith('board-'))
                    os.write(terminal.master, b'q')
                    code, output = terminal.finish()
                    self.assertEqual(code, 0, output)
                    self.assertNotRegex(output, r'\033\[[0-9;]*m')

    def test_one_shot_demo_never_changes_input_mode(self):
        with PTY(['-m', 'ecoflow_ble.board', '--demo', '--once']) as terminal:
            code, output = terminal.finish()
            self.assertEqual(code, 0, output)
            self.assertIn('DEMO', output)

    def test_hidden_prompt_owns_input_then_q_closes_capture_and_connection(self):
        with PTY(['-c', LIVE]) as terminal:
            terminal.until(lambda: b'Choice [1/2/q]: ' in terminal.output)
            os.write(terminal.master, b'1\n')
            terminal.until(lambda: b'(hidden): ' in terminal.output)
            self.assertNotIn(b'EcoFlow RAPID Pro', terminal.output)
            self.assertTrue(termios.tcgetattr(terminal.slave)[3] & termios.ICANON)
            self.assertFalse(termios.tcgetattr(terminal.slave)[3] & termios.ECHO)
            os.write(terminal.master, b'q')
            terminal.pump(0.1)
            self.assertIsNone(terminal.process.poll())
            # Canonical erase removes q from getpass input, proving the panel
            # listener did not consume it during identity preparation.
            os.write(terminal.master, b'\x7f123456789\n')
            terminal.ready()
            terminal.until(lambda: b'Battery' in terminal.output)
            os.write(terminal.master, b'q')
            code, output = terminal.finish()
            self.assertEqual(code, 0, output)
            self.assertIn('CLEANED', output)
            self.assertIn('RECORD_OK', output)
            self.assertNotIn('123456789', output)
            self.assertEqual(output.count('EcoFlow RAPID Pro'), 1)
            self.assertNotIn('Waiting', output)

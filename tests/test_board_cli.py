"""Offline board flows; BLE and credentials are injected and fail closed by default."""

import asyncio
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace

from ecoflow_ble.board import CleanupError, Terminal, collect_board, main, present, run_board
from ecoflow_ble.board_view import BoardState, render_board
from test_type7 import advertisement_record


def unexpected(*args, **kwargs):
    raise AssertionError("Unexpected live capability")


class BoardCLIFlows(unittest.TestCase):
    def test_live_step_accepts_only_positive_finite_seconds(self):
        for value in ['0', '-1', 'nan', 'inf']:
            with self.subTest(value=value), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                main(['--demo', '--live-step-seconds', value], make_keychain=unexpected, load_primitives=unexpected)
            self.assertEqual(error.exception.code, 2)
        for value in ['0.25', '5e-324', '1e308']:
            output = io.StringIO()
            main(['--demo', '--live-step-seconds', value], output=output, make_keychain=unexpected)
            self.assertIn('Live', output.getvalue())

    def test_demo_help_and_check_do_not_access_keychain_or_prompt(self):
        output = io.StringIO()
        main(["--demo", "--width", "32"], make_keychain=unexpected, prompt=unexpected,
             run_session=unexpected, load_primitives=unexpected, output=output)
        self.assertIn("DEMO", output.getvalue())
        self.assertNotIn("\033", output.getvalue())
        for line in output.getvalue().splitlines()[1:]:
            self.assertLessEqual(len(line), 32)
        with self.assertRaises(SystemExit) as exited:
            main(["--help"], make_keychain=unexpected, prompt=unexpected, run_session=unexpected)
        self.assertEqual(exited.exception.code, 0)
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                Path("captures").mkdir()
                Path("captures/selected-scan.jsonl").write_text(json.dumps(advertisement_record()) + "\n")
                main(["--check"], make_keychain=unexpected, prompt=unexpected, run_session=unexpected,
                     load_primitives=lambda _: object(), output=output)
                self.assertEqual(len(list(Path("captures").iterdir())), 1)
            finally:
                os.chdir(previous)
        self.assertIn("no Bluetooth, identity prompt or Keychain", output.getvalue())

    def test_clear_and_replace_exit_without_evidence_or_bluetooth(self):
        memory = {"value": "123"}
        store = SimpleNamespace(read=unexpected, write=unexpected, replace=lambda value: memory.update(value=value),
                                clear=lambda: memory.clear())
        output = io.StringIO()
        main(["--replace-id"], make_keychain=lambda: store, prompt=lambda: "456",
             run_session=unexpected, load_primitives=unexpected, output=output)
        self.assertEqual(memory, {"value": "456"})
        main(["--clear-id"], make_keychain=lambda: store, prompt=unexpected,
             run_session=unexpected, load_primitives=unexpected, output=output)
        self.assertEqual(memory, {})
        self.assertNotIn("456", output.getvalue())

    def test_temporary_live_mode_prompts_once_and_passes_continuous_driver(self):
        previous = Path.cwd()
        prompted, modes = [], []
        async def run(args, expected, codecs, log, **options):
            options["prepare"]()
            modes.append((options["write_limit"], options["driver_owns_timeout"]))
            log.emit("protocol_stage", status="owned_account_authenticated")
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                Path("captures").mkdir()
                Path("captures/selected-scan.jsonl").write_text(json.dumps(advertisement_record()) + "\n")
                main(["--temporary-id", "--no-web"], make_keychain=unexpected,
                     prompt=lambda: prompted.append(True) or "123", load_primitives=lambda _: object(),
                     run_session=run, output=io.StringIO())
            finally:
                os.chdir(previous)
        self.assertEqual(prompted, [True])
        self.assertEqual(modes, [(4, True)])

    def test_color_requires_tty_and_no_color_presence_disables_it(self):
        output = io.StringIO()
        output.isatty = lambda: True
        for environment, color in [({}, True), ({"NO_COLOR": ""}, False), ({"TERM": "dumb"}, False)]:
            self.assertEqual(Terminal(output, environment=environment).color, color)
        terminal = Terminal(io.StringIO(), environment={})
        terminal.draw("plain")
        terminal.restore()
        self.assertEqual(terminal.output.getvalue(), "plain\n")


class BoardPresentationFlows(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_renderer_signature_works_with_and_without_terminal_web_status(self):
        for url in [None, 'Web: http://127.0.0.1:8473/']:
            with self.subTest(url=url):
                state, drawn, rendered = BoardState(), asyncio.Event(), []
                output = io.StringIO()
                output.isatty = lambda: True
                terminal = Terminal(output, environment={}, width=40, input_stream=io.StringIO())
                terminal.status_line = url
                def render(state, *, now, width, color, recording=None):
                    rendered.append(state.connection)
                    drawn.set()
                    return 'Legacy panel\n' + state.connection
                async def operation(emit):
                    emit('protocol_stage', status='owned_account_authenticated')
                    await drawn.wait()
                await present(operation, state=state, render=render, terminal=terminal, now=lambda: 10)
                self.assertEqual(rendered, ['connected', 'disconnected'])
                self.assertIn('Legacy panel', output.getvalue())
                self.assertTrue(output.getvalue().endswith('\033[0m\033[?25h\n'))
                self.assertFalse(terminal.active)

    async def test_cancellation_reports_unconfirmed_cleanup_for_tui_and_headless(self):
        for tui in [False, True]:
            for raises in [False, True]:
                with self.subTest(tui=tui, raises=raises):
                    started = asyncio.Event()
                    output = io.StringIO()
                    output.isatty = lambda: True
                    async def operation(emit):
                        try:
                            emit("protocol_stage", status="owned_account_authenticated")
                            started.set()
                            await asyncio.Event().wait()
                        finally:
                            emit("connection_cleanup", status="unconfirmed", private="secret")
                            if raises:
                                raise TimeoutError("private connection details")
                    terminal = Terminal(output, environment={}) if tui else None
                    task = asyncio.create_task(run_board(operation, state=BoardState(), terminal=terminal))
                    await started.wait()
                    task.cancel()
                    with self.assertRaisesRegex(CleanupError, "cleanup was not confirmed") as failure:
                        await task
                    self.assertNotIn("private", str(failure.exception))
                    if tui:
                        self.assertTrue(output.getvalue().endswith("\033[0m\033[?25h\n"))

    async def test_tui_does_not_discard_cleanup_exception_without_a_status_event(self):
        started = asyncio.Event()
        async def operation(emit):
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                raise TimeoutError("private")
        task = asyncio.create_task(run_board(operation, state=BoardState(), terminal=Terminal(io.StringIO(), environment={})))
        await started.wait()
        task.cancel()
        with self.assertRaises(TimeoutError):
            await task

    async def test_collector_without_terminal_tracks_auth_and_failure_before_cleanup_and_filters_recording(self):
        state, records = BoardState(), []
        async def operation(emit):
            self.assertEqual(state.connection, "connecting")
            emit("raw", hex="private ciphertext", user_id="secret")
            emit("soc_candidate", value=80, authenticated=False)
            emit("protocol_stage", status="owned_account_authenticated")
            self.assertEqual(state.connection, "connected")
            emit("power_candidate", authenticated=True, user_id="secret", readings=[
                dict(field="usb_pow", value=-12, port="C1", user_id="secret"),
                dict(field="not_allowed", value=42),
            ])
            emit("phase", phase="receive_only", status="failed")
            self.assertEqual(state.connection, "disconnected")
            await asyncio.sleep(0)  # Native cleanup can still be running here.
            raise ConnectionError()
        with self.assertRaises(ConnectionError):
            await collect_board(operation, state=state, now=lambda: 10,
                                record=lambda event, **data: records.append(dict(event=event, **data)))
        self.assertEqual(records, [dict(event="power_candidate", authenticated=True,
                                       readings=[dict(field="usb_pow", value=-12, port="C1")])])
        self.assertEqual(state.connection, "disconnected")

    async def test_headless_run_does_not_need_a_renderer_or_terminal(self):
        state = BoardState()
        async def operation(emit):
            emit("protocol_stage", status="owned_account_authenticated")
            return "completed"
        self.assertEqual(await run_board(operation, state=state), "completed")
        self.assertEqual(state.connection, "disconnected")

    async def test_disconnect_failure_and_normal_completion_stop_refresh_and_restore_terminal(self):
        for failure in [None, ConnectionError("private peer identity"), OSError("secret")]:
            with self.subTest(failure=type(failure).__name__):
                output = io.StringIO()
                output.isatty = lambda: True
                terminal = Terminal(output, environment={}, width=40)
                cleaned = []
                async def operation(emit):
                    try:
                        emit("protocol_stage", status="owned_account_authenticated")
                        await asyncio.sleep(0)
                        if failure:
                            raise failure
                    finally:
                        cleaned.append(True)
                task = present(operation, state=BoardState(), render=render_board, terminal=terminal, now=lambda: 10)
                if failure:
                    with self.assertRaises(type(failure)):
                        await task
                else:
                    await task
                self.assertEqual(cleaned, [True])
                self.assertTrue(output.getvalue().endswith("\033[0m\033[?25h\n"))
                self.assertNotIn("secret", output.getvalue())

    async def test_ctrl_c_cancellation_settles_session_cleanup_before_returning(self):
        started, cleaned = asyncio.Event(), []
        async def operation(emit):
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                cleaned.append(True)
        task = asyncio.create_task(present(operation, state=BoardState(), render=render_board,
                                           terminal=Terminal(io.StringIO(), environment={})))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(cleaned, [True])

    async def test_failed_renderer_cancels_live_operation(self):
        cleaned = []
        async def operation(emit):
            try:
                emit("protocol_stage", status="owned_account_authenticated")
                await asyncio.Event().wait()
            finally:
                cleaned.append(True)
        def render(*args, **kwargs):
            raise OSError("closed output")
        with self.assertRaises(OSError):
            await present(operation, state=BoardState(), render=render,
                          terminal=Terminal(io.StringIO(), environment={}))
        self.assertEqual(cleaned, [True])

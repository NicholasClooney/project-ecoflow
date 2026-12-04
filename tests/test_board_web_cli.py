"""One synthetic session shared by real loopback HTTP and the optional TUI."""

import asyncio
import io
import json
import os
import pty
import socket
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr
from pathlib import Path

from ecoflow_ble.board import Terminal, main, run_web_board
from ecoflow_ble.board_recording import BoardRecorder
from ecoflow_ble.board_view import BoardState
from test_type7 import advertisement_record


def unexpected(*args, **kwargs):
    raise AssertionError("Unexpected live capability")


def available_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def evidence_directory():
    previous = Path.cwd()
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        try:
            Path("captures").mkdir()
            Path("captures/selected-scan.jsonl").write_text(json.dumps(advertisement_record()) + "\n")
            yield
        finally:
            os.chdir(previous)


async def get(port, path="/api/snapshot"):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
        await writer.drain()
        response = await reader.read()
        header, body = response.split(b"\r\n\r\n", 1)
        assert header.startswith(b"HTTP/1.1 200"), header
        return json.loads(body) if path == "/api/snapshot" else body
    finally:
        writer.close()
        await writer.wait_closed()


class WebCLIFlows(unittest.TestCase):
    def test_invalid_combinations_fail_before_identity_or_ble(self):
        arguments = [["--web", "--web-only"], ["--no-web", "--web-port", "8474"],
                     ["--no-web", "--web"], ["--no-web", "--web-only"], ["--demo", "--web-port", "8474"],
                     ["--web-only", "--width", "40"], ["--web", "--once"]]
        arguments += [[mode, option] for mode in ["--web", "--web-only"]
                      for option in ["--demo", "--check", "--clear-id", "--replace-id"]]
        arguments += [["--web", "--web-port", port] for port in ["0", "-1", "65536", "abc"]]
        for args in arguments:
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
                main(args, make_keychain=unexpected, prompt=unexpected,
                     run_session=unexpected, load_primitives=unexpected)
            self.assertEqual(failure.exception.code, 2)

    def test_occupied_port_explains_remedy_without_preparing_identity_or_starting_ble(self):
        with evidence_directory(), socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            error = io.StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit) as failure:
                main(["--web-only", "--web-port", str(port)], make_keychain=unexpected,
                     prompt=unexpected, run_session=unexpected, load_primitives=lambda _: object())
            self.assertEqual(failure.exception.code, 1)
            self.assertIn(f"127.0.0.1:{port}", error.getvalue())
            self.assertIn("--web-port", error.getvalue())
            self.assertIn("--no-web", error.getvalue())
            self.assertIn("port may be in use", error.getvalue())

    def test_occupied_port_does_not_consume_recording_name_and_same_name_can_retry(self):
        with evidence_directory(), socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            args = ["--web-only", "--web-port", str(port), "--output", "captures/retry.jsonl"]
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(args, make_keychain=unexpected, run_session=unexpected,
                     load_primitives=lambda _: object(), output=io.StringIO())
            self.assertFalse(Path("captures/retry.jsonl").exists())
            listener.close()
            output = io.StringIO()
            async def session(args, expected, codecs, log, **options):
                log.emit("protocol_stage", status="owned_account_authenticated")
                log.emit("soc_candidate", authenticated=True, value=73)
                from urllib.parse import urlsplit
                announced = output.getvalue().strip().removeprefix("Web: ")
                self.assertEqual(announced, f"http://127.0.0.1:{port}/")
                self.assertIn(b"<!doctype html", (await get(urlsplit(announced).port, "/")).lower())
            from types import SimpleNamespace
            store = lambda: SimpleNamespace(read=lambda: "123", write=unexpected)
            main(args, make_keychain=store, prompt=unexpected, run_session=session,
                 load_primitives=lambda _: object(), output=output)
            content = Path("captures/retry.jsonl").read_bytes()
            self.assertIn(b"soc_candidate", content)
            for retry_args in [args, ["--no-web", "--output", "captures/retry.jsonl"]]:
                failed_output = io.StringIO()
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
                    main(retry_args, make_keychain=store, run_session=unexpected,
                         load_primitives=lambda _: object(), output=failed_output)
                self.assertEqual(failure.exception.code, 1)
                self.assertNotIn("Web: http", failed_output.getvalue())
                self.assertEqual(Path("captures/retry.jsonl").read_bytes(), content)
                with socket.socket() as client:
                    self.assertNotEqual(client.connect_ex(("127.0.0.1", port)), 0)

    def test_both_cli_modes_share_live_telemetry_and_initial_recording(self):
        for mode in [None, "--web", "--web-only"]:
            with self.subTest(mode=mode), evidence_directory():
                port, sessions, prompts = available_port(), [], []
                output = io.StringIO()
                async def session(args, expected, codecs, log, **options):
                    sessions.append("single session")
                    options["prepare"]()
                    log.emit("protocol_stage", status="owned_account_authenticated")
                    log.emit("soc_candidate", authenticated=True, value=73)
                    snapshots = await asyncio.gather(get(port), get(port))
                    for snapshot in snapshots:
                        self.assertEqual(snapshot["battery"]["soc_percent"], 73)
                        self.assertTrue(snapshot["recording"])
                    self.assertIn(b"--board-live-step: 0.25s", await get(port, "/board.css"))
                main(([mode] if mode else []) + ["--web-port", str(port), "--temporary-id", "--live-step-seconds", "0.25",
                      "--output", "captures/first.jsonl"], output=output, make_keychain=unexpected,
                     prompt=lambda: prompts.append("hidden") or "123", load_primitives=lambda _: object(),
                     run_session=session)
                self.assertEqual(sessions, ["single session"])
                self.assertEqual(prompts, ["hidden"])
                rows = [json.loads(line) for line in Path("captures/first.jsonl").read_text().splitlines()]
                self.assertEqual([row["value"] for row in rows], [73])
                if mode == "--web-only":
                    self.assertEqual(output.getvalue(), f"Web: http://127.0.0.1:{port}/\n")
                else:
                    self.assertIn(f"http://127.0.0.1:{port}/", output.getvalue())
                with socket.socket() as client:
                    self.assertNotEqual(client.connect_ex(("127.0.0.1", port)), 0)


class WebLifecycleFlows(unittest.IsolatedAsyncioTestCase):
    async def test_setup_reserves_port_without_publishing_url_until_http_can_respond(self):
        port, output, prepared = available_port(), io.StringIO(), []
        def prepare():
            self.assertEqual(output.getvalue(), "")
            with socket.socket() as rival:
                rival.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                with self.assertRaises(OSError):
                    rival.bind(("127.0.0.1", port))
            prepared.append(True)
        async def operation(emit):
            self.assertEqual(prepared, [True])
            self.assertEqual(output.getvalue(), f"Web: http://127.0.0.1:{port}/\n")
            self.assertIn(b"<!doctype html", (await get(port, "/")).lower())
        await run_web_board(operation, state=BoardState(), port=port, output=output, prepare=prepare)

    async def test_browser_reads_current_rec_after_each_toggle_without_another_session(self):
        with evidence_directory():
            state, port, sessions = BoardState(), available_port(), []
            with BoardRecorder(state) as recorder:
                async def operation(emit):
                    sessions.append(True)
                    emit("protocol_stage", status="owned_account_authenticated")
                    emit("soc_candidate", authenticated=True, value=80)
                    self.assertFalse((await get(port))["recording"])
                    recorder.toggle()
                    for snapshot in await asyncio.gather(*(get(port) for _ in range(4))):
                        self.assertTrue(snapshot["recording"])
                        self.assertEqual(snapshot["battery"]["soc_percent"], 80)
                    recorder.toggle()
                    self.assertFalse((await get(port))["recording"])
                await run_web_board(operation, state=state, port=port, record=recorder.emit)
            self.assertEqual(sessions, [True])

    async def test_completion_exception_and_cancellation_close_http_clients_and_restore_tui(self):
        for tui in [False, True]:
            for outcome in ["normal", "exception", "cancel"]:
                with self.subTest(tui=tui, outcome=outcome):
                    state, port = BoardState(), available_port()
                    started, release, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()
                    output = io.StringIO()
                    output.isatty = lambda: True
                    terminal = Terminal(output, environment={}, input_stream=io.StringIO()) if tui else None
                    async def operation(emit):
                        try:
                            emit("protocol_stage", status="owned_account_authenticated")
                            started.set()
                            await release.wait()
                            if outcome == "exception":
                                raise ConnectionError("synthetic failure")
                        finally:
                            cleaned.set()
                    task = asyncio.create_task(run_web_board(operation, state=state, port=port, terminal=terminal))
                    await started.wait()
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    writer.write(b"GET / HTTP/1.1\r\n")  # Deliberately unfinished request.
                    await writer.drain()
                    self.assertIn(b"<!doctype html", (await get(port, "/")).lower())
                    if outcome == "cancel":
                        task.cancel()
                    else:
                        release.set()
                    if outcome == "normal":
                        await task
                    else:
                        with self.assertRaises(asyncio.CancelledError if outcome == "cancel" else ConnectionError):
                            await task
                    self.assertTrue(cleaned.is_set())
                    self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
                    writer.close()
                    await writer.wait_closed()
                    with self.assertRaises(OSError):
                        await asyncio.open_connection("127.0.0.1", port)
                    if tui:
                        self.assertIn(f"http://127.0.0.1:{port}/", output.getvalue())
                        self.assertTrue(output.getvalue().endswith("\033[0m\033[?25h\n"))

    async def test_q_in_real_terminal_closes_shared_http_session(self):
        master, slave = pty.openpty()
        port, state, drawn, cleaned = available_port(), BoardState(), asyncio.Event(), asyncio.Event()
        class Output(io.StringIO):
            def isatty(self):
                return True
            def write(self, value):
                drawn.set()
                return super().write(value)
        with os.fdopen(slave) as input_stream:
            terminal = Terminal(Output(), environment={}, input_stream=input_stream)
            async def operation(emit):
                try:
                    emit("protocol_stage", status="owned_account_authenticated")
                    await asyncio.Event().wait()
                finally:
                    cleaned.set()
            task = asyncio.create_task(run_web_board(operation, state=state, port=port, terminal=terminal))
            try:
                await drawn.wait()
                await get(port)
                lines = terminal.previous
                self.assertEqual(lines[-3:], [
                    f'\033[2mWeb: http://127.0.0.1:{port}/\033[0m',
                    '\033[2mr record · d debug\033[0m',
                    '\033[2mq / Esc quit · Ctrl-C exit\033[0m',
                ])
                os.write(master, b"q")
                await asyncio.wait_for(task, 2)
                self.assertTrue(cleaned.is_set())
                self.assertEqual(terminal.output.getvalue().count(f"http://127.0.0.1:{port}/"), 1)
                with self.assertRaises(OSError):
                    await asyncio.open_connection("127.0.0.1", port)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                os.close(master)

"""Receive-only terminal board; demo never imports a BLE or Keychain backend."""

import argparse
import asyncio
import getpass
import json
import math
import os
import re
import shutil
import signal
import socket
import sys
import textwrap
import time
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace

from ecoflow_ble.capture import positive_seconds, private_sample_paths


class IdentityCancelled(Exception):
    """Cancellation during synchronous identity preparation, without secret data."""


class IdentitySetupError(RuntimeError):
    """Safe first-use guidance without account or browser response data."""


class WebBindError(RuntimeError):
    """A fixed loopback-listener diagnostic without native exception details."""


class CleanupError(RuntimeError):
    """Native teardown could not confirm that radio resources were released."""


@contextmanager
def interruptible_identity(*, cancelled=lambda: False):
    """Interrupt getpass before it can return a value to storage or connection.

    asyncio.Runner's first SIGINT merely schedules task cancellation, which
    cannot run while getpass blocks the loop. Raise an ordinary exception here
    so getpass restores echo and the session unwinds through its normal cleanup.
    """
    def cancel(signum, frame):
        raise IdentityCancelled()
    previous = signal.signal(signal.SIGINT, cancel)
    try:
        task = asyncio.current_task()
        if cancelled() or (task is not None and task.cancelling()):
            raise IdentityCancelled()
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def first_identity(*, prompt, choose, interactive, open_account, output):
    """Called only after a successful Keychain read reports genuine absence."""
    from ecoflow_ble.type7_auth import validate_user_id
    if not interactive():
        raise IdentitySetupError(
            "No saved board identity. Run ecoflow-board in an interactive terminal "
            "to enter your numeric User ID or open the account tool.")
    print("No saved board identity. Choose a setup method (do not enter credentials here):\n"
          "  1  I know my numeric User ID; enter it at the hidden prompt\n"
          "  2  Open the verified local community account tool in my browser\n"
          "  q  Cancel (or press Ctrl-C)\n"
          "Choice [1/2/q]: ", end="", file=output, flush=True)
    try:
        choice = choose().strip().lower()
        if choice in {"", "q"}:
            raise IdentityCancelled()
        if choice not in {"1", "2"}:
            raise IdentitySetupError("Choose 1, 2 or q at setup; restart to try again. No identity was saved.")
        if choice == "2":
            print("Opening a hash-verified, locally hardened community tool (not an official EcoFlow page).\n"
                  "Sign in only in your browser, then return here with the numeric User ID.\n"
                  "This terminal never asks for your email or password or reads browser data.",
                  file=output, flush=True)
            try:
                open_account()
            except IdentityCancelled:
                raise
            except Exception:
                raise IdentitySetupError(
                    "Account tool download, verification or opening failed. No identity was saved; "
                    "run uv run ecoflow-account to retry, or restart and choose 1 with a known numeric ID.") from None
        print("Enter only the numeric User ID at the hidden prompt; Ctrl-C cancels. "
              "The q option applies only to the setup menu.", file=output, flush=True)
        try:
            return validate_user_id(prompt())
        except ValueError:
            raise IdentitySetupError(
                "Invalid User ID; use 1-32 ASCII digits, not all zero. No identity was saved; restart to retry.") from None
    except (EOFError, KeyboardInterrupt):
        raise IdentityCancelled() from None


def selected_identity(path, device=None):
    from ecoflow_ble.type7 import identity_from_capture, parse_identity
    if device is None:
        identities = set()
        with open(path, encoding="utf-8") as source:
            for line in source:
                row = json.loads(line)
                if row.get("event") != "advertisement":
                    continue
                try:
                    identities.add(parse_identity(row).device_id)
                except ValueError:
                    continue
        if len(identities) != 1:
            raise ValueError("Evidence must select exactly one matching device; supply --device.")
        device = identities.pop()
    return identity_from_capture(path, device)


class Terminal:
    def __init__(self, output, *, environment, width=None, terminal_width=None, input_stream=None):
        self.output = output
        self.input = sys.stdin if input_stream is None else input_stream
        self.tty = output.isatty() and environment.get("TERM") != "dumb"
        self.color = self.tty and "NO_COLOR" not in environment
        self.fixed_width = width
        self.terminal_width = terminal_width or self.output_columns
        self.active = False
        self.previous = []
        self.rows = 0
        self.columns = None
        self.on_record = None
        self.status_line = None

    def output_columns(self):
        try:
            return os.get_terminal_size(self.output.fileno()).columns or 80
        except (AttributeError, OSError, ValueError):
            return shutil.get_terminal_size((80, 24)).columns

    @property
    def interactive(self):
        return self.tty and self.input.isatty()

    @property
    def width(self):
        columns = max(1, self.terminal_width())
        return min(self.fixed_width, columns) if self.fixed_width else columns

    def draw(self, text):
        lines = text.rstrip().splitlines()
        columns = max(1, self.terminal_width())
        resized = self.active and columns != self.columns
        if lines == self.previous and not resized:
            return
        if resized:
            # Hard-newline board rows can reflow when the terminal shrinks.
            # Erase only their current physical footprint, preserving shell
            # history and never using clear-screen/alternate-screen controls.
            physical = sum(max(1, (len(self.cells(line)) + columns - 1) // columns)
                           for line in self.previous) + self.rows - len(self.previous)
            self.output.write(f"\033[{physical}A\r" + "\033[2K\n" * physical + f"\033[{physical}A\r")
            self.previous = []
            self.active = False
        if not self.tty:
            self.output.write("\n".join(lines) + "\n")
        elif not self.active:
            self.active = True
            self.rows = len(lines)
            self.output.write("\033[?25l" + "\n".join(lines) + "\n")
        else:
            if len(lines) > self.rows:
                self.output.write("\n" * (len(lines) - self.rows))
                self.rows = len(lines)
            for row in range(max(len(lines), len(self.previous))):
                old = self.cells(self.previous[row]) if row < len(self.previous) else []
                new = self.cells(lines[row]) if row < len(lines) else []
                for column in range(max(len(old), len(new))):
                    before = old[column] if column < len(old) else (" ", "")
                    after = new[column] if column < len(new) else (" ", "")
                    if before == after:
                        continue
                    # Replace only a changed cell, so heartbeat brightness never
                    # clears the screen, flashes a line or rewrites its labels.
                    distance = self.rows - row
                    self.output.write(f"\033[{distance}A\r")
                    if column:
                        self.output.write(f"\033[{column}C")
                    char, style = after
                    self.output.write(((f"\033[{style}m" if style else "\033[0m") if self.color else "") + char)
                    self.output.write(("\033[0m" if self.color else "") + f"\r\033[{distance}B")
        self.previous = lines
        self.columns = columns
        self.output.flush()

    @staticmethod
    def cells(text):
        style, cells = "", []
        for part in re.split(r"(\033\[[0-9;]*m)", text):
            if part.startswith("\033["):
                style = part[2:-1] if part != "\033[0m" else ""
            else:
                cells.extend((char, style) for char in part)
        return cells

    def restore(self):
        if self.active:
            self.output.write(("\033[0m" if self.color else "") + "\033[?25h\n")
            self.output.flush()
            self.active = False
            self.previous = []
            self.rows = 0


def candidate_event(event, data):
    """Rebuild typed parser candidates; never copy arbitrary producer values."""
    from ecoflow_ble.display import BATTERY_FIELDS, PORT_FIELDS, PORT_VALUES, TOTAL_FIELDS

    def number(value, low, high, *, integer=False):
        return (type(value) in ((int,) if integer else (int, float))
                and low <= value <= high and math.isfinite(value))

    def timestamp(value):
        if type(value) is not str:
            return False
        if value == "DEMO":
            return True
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", value):
            return False
        try:
            datetime.fromisoformat(value)
            return True
        except ValueError:
            return False

    if (event not in {"soc_candidate", "power_candidate", "battery_candidate"}
            or not isinstance(data, Mapping) or data.get("authenticated") is not True):
        return None
    fixed = dict(field="cms_batt_soc", unit="percent", status="candidate",
                 verified=False, app_verified=False, authenticated=True,
                 evidence_model="P521", evidence_schema="dev_apl_comm.DisplayPropertyUpload",
                 field_number=262, wire_type=5, p511_mapping="unverified",
                 value_encoding="signed_raw_float32",
                 interpretation="raw; units, signs and state enums unverified")
    candidate = {}
    for key, expected in fixed.items():
        if key in data:
            value = data[key]
            if type(value) is not type(expected) or value != expected:
                return None
            candidate[key] = value
    for key, maximum in (("frame_sequence", (1 << 64) - 1), ("device_sequence", 0xFFFFFFFF)):
        if key in data:
            if not number(data[key], 0, maximum, integer=True):
                return None
            candidate[key] = data[key]
    if "frame_timestamp_utc" in data:
        if not timestamp(data["frame_timestamp_utc"]):
            return None
        candidate["frame_timestamp_utc"] = data["frame_timestamp_utc"]
    if event == "soc_candidate":
        if not number(data.get("value"), 0, 100) or "readings" in data or "presence" in data:
            return None
        candidate["value"] = data["value"]
        return candidate
    if "value" in data or type(data.get("readings")) is not list or len(data["readings"]) > 20:
        return None
    candidate["readings"] = []
    battery = {name: (field, kind) for field, (name, kind) in BATTERY_FIELDS.items()}
    totals = {name: field for field, name in TOTAL_FIELDS.items()}
    ports = {port: field for field, port in PORT_FIELDS.items()}
    port_values = {name: (field, unit) for field, (name, unit) in PORT_VALUES.items()}
    for item in data["readings"]:
        if not isinstance(item, Mapping) or type(item.get("field")) is not str:
            return None
        name = item["field"]
        if event == "battery_candidate" and name in battery:
            field, kind = battery[name]
            expected = dict(field=name, field_number=field, value_type=kind,
                            wire_type=0 if kind in ("uint32", "int32") else 5)
        elif event == "power_candidate" and name in totals:
            kind = "float32"
            expected = dict(field=name, field_number=totals[name], unit="W")
        elif event == "power_candidate" and name in port_values:
            port = item.get("port")
            if type(port) is not str or port not in ports:
                return None
            subfield, unit = port_values[name]
            kind = "float32"
            expected = dict(field=name, field_number=ports[port], port=port,
                            subfield_number=subfield, unit=unit)
        else:
            # Preserve the existing unknown-field skip, copying nothing from it.
            continue
        low, high = (0, 0xFFFFFFFF) if kind == "uint32" else (-3.4028234663852886e38, 3.4028234663852886e38)
        if kind == "int32":
            low, high = -(1 << 31), (1 << 31) - 1
        if not number(item.get("value"), low, high, integer=kind in ("uint32", "int32")):
            return None
        reading = {"value": item["value"]}
        for key in {"field", "field_number", "unit", "port", "subfield_number", "value_type", "wire_type"}:
            if key in item:
                if key not in expected or type(item[key]) is not type(expected[key]) or item[key] != expected[key]:
                    return None
                reading[key] = item[key]
        candidate["readings"].append(reading)
    if "presence" in data:
        presence = data["presence"]
        if event != "battery_candidate" or not isinstance(presence, Mapping):
            return None
        if any(type(presence[name]) is not bool for name in battery if name in presence):
            return None
        candidate["presence"] = {name: presence.get(name, False) for name in battery}
    return candidate


def invalid_history_fields(event, data):
    """Name malformed known fields without forwarding their values or metadata."""
    from ecoflow_ble.display import BATTERY_FIELDS, PORT_FIELDS, PORT_VALUES, TOTAL_FIELDS
    if data.get("authenticated") is not True:
        return ()
    if event == "soc_candidate":
        if "value" in data and candidate_event(event, {"authenticated": True, "value": data["value"]}) is None:
            return ("cms_batt_soc",)
        return ()
    if event not in {"power_candidate", "battery_candidate"} or type(data.get("readings")) is not list:
        return ()
    names = {name for name, _ in BATTERY_FIELDS.values()} if event == "battery_candidate" else set(TOTAL_FIELDS.values())
    ports = set(PORT_FIELDS.values())
    port_names = {name for name, _ in PORT_VALUES.values()}
    invalid = set()
    for item in data["readings"][:20]:
        if not isinstance(item, Mapping) or type(item.get("field")) is not str:
            continue
        name, port = item["field"], item.get("port")
        if name in names and port is None:
            field = name
        elif event == "power_candidate" and name in port_names and type(port) is str and port in ports:
            field = f"{port}.{name}"
        else:
            continue
        if candidate_event(event, {"authenticated": True, "readings": [item]}) is None:
            invalid.add(field)
    return tuple(sorted(invalid))


async def collect_board(operation, *, state, now=time.monotonic, utc=time.time,
                        sleep=asyncio.sleep, record=None):
    """Collect one authenticated session independently of any UI, on this loop."""
    from ecoflow_ble.board_diagnostics import BoardDiagnostics, recordable_observation, validate_observation
    if state.diagnostics is None:
        state.diagnostics = BoardDiagnostics()
    cleanup_unconfirmed = False
    history = state.history

    def connection(value, instant):
        previous = state.connection
        state.set_connection(value, now=instant)
        if history is not None and value != previous and value in {"connected", "disconnected"}:
            history.observe("connection", {"state": value}, monotonic=instant,
                            utc=utc() - max(0, now() - instant))

    async def history_clock():
        while True:
            history.tick(monotonic=now(), utc=utc())
            await sleep(1)

    def emit(event, **data):
        nonlocal cleanup_unconfirmed
        received_at = data.pop("frame_received_at", None)
        if received_at is None:
            received_at = now()
        elif type(received_at) not in (int, float) or not math.isfinite(received_at):
            return
        if event in {"connection_cleanup", "scan_cleanup"} and data.get("status") == "unconfirmed":
            cleanup_unconfirmed = True
            connection("disconnected", now())
        if event == "protocol_stage" and data.get("status") == "owned_account_authenticated":
            authenticated = data.get("authenticated", True) is True
            connection("connected" if authenticated else "disconnected", received_at if authenticated else now())
        elif event == "connection_lost":
            disconnected_at = data.get("disconnected_at")
            if type(disconnected_at) not in (int, float) or not math.isfinite(disconnected_at):
                disconnected_at = now()
            connection("disconnected", disconnected_at)
        elif event == "phase" and data.get("status") in {"failed", "cancelled"}:
            # The protocol emits this before native cleanup, which may take time.
            connection("disconnected", now())
        elif event == "connection_cleanup":
            connection("disconnected", now())
        if event == "board_diagnostic":
            # This producer-only observation has its own strict validators.
            # Never pass its retained encodings into display candidates or HTTP.
            observation = data.get("observation")
            if (state.connection == "connected" and set(data) == {"observation"}
                    and type(observation) is dict and observation.get("authenticated") is True):
                state.diagnostics.observe(observation, received_at=received_at)
                safe = validate_observation(observation)
                if safe is not None and safe["recognized_route"] and safe["parse_failure"]:
                    state.invalidate_battery_state(received_at=received_at)
                    if history is not None:
                        history.invalidate(None, monotonic=received_at,
                                           utc=utc() - max(0, now() - received_at))
                if record is not None:
                    safe = recordable_observation(observation)
                    if safe is not None:
                        record(event, observation=safe)
            return
        candidate = candidate_event(event, data)
        if history is not None and state.connection == "connected":
            invalid = invalid_history_fields(event, data)
            if invalid:
                history.invalidate(list(invalid), monotonic=received_at,
                                   utc=utc() - max(0, now() - received_at))
        if (candidate is None and event == "battery_candidate" and data.get("authenticated") is True
                and type(data.get("readings")) is list):
            # Rejected state values must still break the timing baseline, while
            # remaining excluded from display candidates and private recordings.
            reported = [item for item in data["readings"][:20] if isinstance(item, Mapping)
                        and item.get("field") == "cms_chg_dsg_state"]
            if any(candidate_event(event, {"authenticated": True, "readings": [item]}) is None
                   for item in reported):
                state.invalidate_battery_state(received_at=received_at)
        if candidate is not None:
            state.observe(event, candidate, received_at=received_at)
            if history is not None and state.connection == "connected":
                history.observe(event, candidate, monotonic=received_at,
                                utc=utc() - max(0, now() - received_at))
            if record is not None:
                record(event, **candidate)

    state.set_connection("connecting", now=now())
    timer = asyncio.create_task(history_clock()) if history is not None else None
    try:
        return await operation(emit)
    finally:
        connection("disconnected", now())
        if history is not None:
            history.close(monotonic=now(), utc=utc())
        if timer is not None:
            from ecoflow_ble.type7 import finish_cleanup
            async def stop_history_clock():
                timer.cancel()
                await asyncio.gather(timer, return_exceptions=True)
            await finish_cleanup(stop_history_clock)
        if cleanup_unconfirmed:
            raise CleanupError("Connection cleanup was not confirmed; check Bluetooth before retrying.") from None


async def present(operation, *, state, render, terminal, now=time.monotonic,
                  sleep=asyncio.sleep, recording=None, record=None):
    """Cancel the refresh loop as soon as the session ends; settle all cleanup."""
    recording_active = recording
    def record_candidate(event, **data):
        nonlocal recording_active
        try:
            return record(event, **data)
        except BaseException:
            recording_active = False
            raise

    def draw():
        terminal.draw(render(state, now=now(), width=terminal.width,
                             color=terminal.color, recording=recording_active))

    async def refresh():
        # A pre-auth frame would remain above the hidden prompt and move our
        # cursor origin. Begin one panel only after identity/authentication.
        while state.connection != "connected":
            await sleep(0.05)
        while True:
            draw()
            await sleep(0.5)

    async def keyboard():
        # Never register stdin while discovery, Keychain or getpass owns it.
        while state.connection != "connected":
            await sleep(0.05)
        from ecoflow_ble.board_keys import wait_for_exit
        def toggle_debug():
            state.debug_visible = not state.debug_visible
        await wait_for_exit(terminal.input, on_record=terminal.on_record, on_debug=toggle_debug)

    session = asyncio.create_task(collect_board(operation, state=state, now=now,
                                               record=record_candidate if record is not None else None))
    display = asyncio.create_task(refresh())
    tasks = [session, display]
    if terminal.interactive:
        tasks.append(asyncio.create_task(keyboard()))
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        from ecoflow_ble.type7 import finish_cleanup
        async def settle():
            for task in tasks:
                if not task.done():
                    task.cancel()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            state.set_connection("disconnected", now=now())
            failure = next((result for result in results
                            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError)), None)
            try:
                try:
                    if terminal.previous:
                        draw()
                finally:
                    terminal.restore()
            finally:
                # Cleanup failure takes precedence over Ctrl-C or final redraw.
                if failure is not None:
                    raise failure
        await finish_cleanup(settle)


async def run_board(operation, *, state, terminal=None, recording=None, record=None):
    """Composition seam for an optional UI; never create a second event loop."""
    if terminal is None:
        return await collect_board(operation, state=state, record=record)
    from ecoflow_ble.board_view import render_board
    def render(state, **options):
        return render_board(state, status_line=terminal.status_line, **options)
    return await present(operation, state=state, render=render, terminal=terminal,
                         recording=recording, record=record)


async def run_web_board(operation, *, state, port=8473, live_step_seconds=2,
                        terminal=None, record=None, output=None, prepare=None, start_recording=None):
    """Reserve loopback before synchronous setup; publish HTTP only when ready."""
    from ecoflow_ble.board_web import serve_board
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", port))
            listener.listen()
            listener.setblocking(False)
        except OSError:
            raise WebBindError(
                f"Cannot listen on http://127.0.0.1:{port}/; the port may be in use. "
                "Check its owner, choose --web-port PORT or use --no-web.") from None
        # No URL has been advertised and no HTTP requests are accepted yet.
        # Keep the same socket throughout setup to prevent a bind/start race.
        if prepare is not None:
            prepare()
        async with serve_board(lambda: state.snapshot(now=time.monotonic()),
                               port=port, live_step_seconds=live_step_seconds,
                               sock=listener) as bound_port:
            if start_recording is not None:
                start_recording()
            url = f"Web: http://127.0.0.1:{bound_port}/"
            if terminal is not None:
                terminal.status_line = url
            else:
                print(url, file=output or sys.stdout, flush=True)
            return await run_board(operation, state=state, terminal=terminal, record=record)


def demo(state, *, now, emit=None):
    state.set_connection("connected", now=now)
    def observe(event, data):
        if emit is None:
            state.observe(event, data, received_at=now)
        else:
            emit(event, **data)
    common = dict(authenticated=True, status="candidate", verified=False, app_verified=False,
                  frame_sequence=1, frame_timestamp_utc="DEMO", evidence_model="P521")
    observe("soc_candidate", dict(common, value=79.4))
    observe("power_candidate", dict(common, readings=[
        dict(field="pow_in_sum_w", value=0.0, unit="W"),
        dict(field="pow_out_sum_w", value=24.5, unit="W"),
        dict(port="C1", field="usb_pow", value=-24.5, unit="W"),
        dict(port="C1", field="usb_vol", value=20.0, unit="V"),
        dict(port="C1", field="usb_amp", value=1.225, unit="A"),
    ]))
    observe("battery_candidate", dict(common, readings=[
        dict(field="pow_get_bms", value=-26.0, value_type="float32"),
        dict(field="cms_chg_dsg_state", value=1, value_type="uint32"),
    ]))


@contextmanager
def persisted_statistics(state, *, state_root, device_identity, now=time.monotonic,
                         warning=None):
    """Hold the selected device lock through restore, monitoring and final save."""
    from ecoflow_ble.board_state_store import BoardStateStore, StateStoreError
    warning = warning or (lambda message: print(message, file=sys.stderr))
    with BoardStateStore(state_root, device_identity) as store:
        saved = store.load()
        state.restore_totals(saved)
        if store.recovery_warning:
            warning(store.recovery_warning)

        def checkpoint():
            nonlocal saved
            current = state.totals(now=now())
            if current != saved:
                store.save(current)
                saved = current

        interrupted = False
        try:
            yield checkpoint
        except BaseException:
            interrupted = True
            raise
        finally:
            try:
                checkpoint()
            except StateStoreError:
                if not interrupted:
                    raise
                # Preserve cancellation, Ctrl-C and the original session error.
                warning("Board statistics could not be saved; the previous checkpoint was preserved.")


async def with_checkpoints(operation, *, checkpoint, sleep=asyncio.sleep, warning=None):
    """Checkpoint every minute and settle the timer before releasing its store."""
    from ecoflow_ble.board_state_store import StateStoreError
    from ecoflow_ble.type7 import finish_cleanup
    warning = warning or (lambda message: print(message, file=sys.stderr))

    async def periodically():
        warned = False
        while True:
            await sleep(60)
            try:
                checkpoint()
            except StateStoreError:
                if not warned:
                    warning("Board statistics checkpoint failed; monitoring continues and saving will be retried.")
                    warned = True
            else:
                warned = False

    timer = asyncio.create_task(periodically())
    try:
        return await operation()
    finally:
        async def stop_timer():
            timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)
        await finish_cleanup(stop_timer)


def main(argv=None, *, make_keychain=None, prompt=None, run_session=None,
         load_primitives=None, output=None, environment=None, choose_identity=None,
         identity_interactive=None, open_account=None, state_root="captures/board-state",
         history_root="captures/history"):
    parser = argparse.ArgumentParser(description="Live receive-only P511 board; q, Esc or Ctrl-C stops and disconnects.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="Synthetic offline board; no BLE, identity or Keychain")
    mode.add_argument("--check", action="store_true", help="Validate local evidence/codecs offline; no Keychain")
    mode.add_argument("--clear-id", action="store_true", help="Delete only this board's Keychain identity and exit")
    mode.add_argument("--replace-id", action="store_true", help="Replace this board's Keychain identity with hidden input and exit")
    mode.add_argument("--temporary-id", action="store_true", help="Hidden input for this run only; never access Keychain")
    mode.add_argument("--reset-stats", action="store_true", help="Reset selected device statistics offline; no BLE or Keychain")
    web = parser.add_mutually_exclusive_group()
    web.add_argument("--web", action="store_true", help="Run terminal and HTTP together (default; 127.0.0.1:8473)")
    web.add_argument("--web-only", action="store_true", help="Run HTTP board without terminal UI; Ctrl-C stops")
    web.add_argument("--no-web", action="store_true", help="Run terminal only, without HTTP")
    parser.add_argument("--web-port", type=int, help="Loopback HTTP port, 1-65535 (default: 8473); requires live web mode")
    parser.add_argument("--device", help="Optional exact device selector; otherwise use the unique evidenced candidate")
    parser.add_argument("--evidence", default="captures/selected-scan.jsonl")
    parser.add_argument("--upstream", default="captures/ha-ef-ble")
    parser.add_argument("--timeout", type=positive_seconds, default=30, help="Independent handshake/stage budget, at most 30s")
    parser.add_argument("--live-step-seconds", type=positive_seconds, default=2,
                        help="Seconds per Live-dot brightness step (default: 2); does not change refresh or REC")
    parser.add_argument("--width", type=int, help="Override terminal width, including narrow offline demos")
    parser.add_argument("--output", help="First automatic recording destination only; r restarts in a new UTC-named file")
    parser.add_argument("--no-history", action="store_true", help="Disable automatic local seven-day history; manual REC is independent")
    parser.add_argument("--record", action="store_true", help="Start private recording automatically; r toggles recording")
    parser.add_argument("--once", action="store_true", help="With --demo, print one frame even on an interactive TTY")
    args = parser.parse_args(argv)
    if args.timeout > 30 or (args.width is not None and args.width < 1):
        parser.error("Use timeout <=30 and width >=1")
    if args.once and not args.demo:
        parser.error("--once requires --demo")
    offline = args.demo or args.check or args.clear_id or args.replace_id or args.reset_stats
    web_enabled = not args.no_web and not offline
    if args.web_port is not None and (not web_enabled or not 1 <= args.web_port <= 65535):
        parser.error("--web-port requires live web mode and a port from 1 to 65535")
    if (args.web or args.web_only) and offline:
        parser.error("--web/--web-only cannot be combined with --demo, --check, --clear-id, --replace-id or --reset-stats")
    if args.web_only and args.width is not None:
        parser.error("--width requires a terminal; omit it with --web-only")
    output = output or sys.stdout
    environment = os.environ if environment is None else environment
    from ecoflow_ble.board_view import BoardState, render_board
    terminal = None if args.web_only else Terminal(output, environment=environment, width=args.width)
    state = BoardState()
    state.live_step_seconds = args.live_step_seconds
    from ecoflow_ble.board_recording import BoardRecorder, RecordingError
    if args.demo:
        if terminal.interactive and not args.once:
            async def simulate(emit):
                try:
                    emit("protocol_stage", status="owned_account_authenticated")
                    while True:
                        demo(state, now=time.monotonic(), emit=emit)
                        await asyncio.sleep(1)
                finally:
                    recorder.close()
            def render_demo(*arguments, **options):
                banner = textwrap.fill("DEMO — synthetic, unverified data", width=options["width"])
                return banner + "\n" + render_board(*arguments, **options)
            try:
                with BoardRecorder(state) as recorder:
                    terminal.on_record = recorder.toggle
                    if args.record or args.output:
                        recorder.start(args.output)
                    asyncio.run(present(simulate, state=state, render=render_demo, terminal=terminal, record=recorder.emit))
            except KeyboardInterrupt:
                raise SystemExit(130)
            except RecordingError as exc:
                print(str(exc), file=sys.stderr)
                raise SystemExit(1)
            finally:
                terminal.restore()
            return
        instant = time.monotonic()
        demo(state, now=instant)
        output.write(textwrap.fill("DEMO — synthetic, unverified data", width=terminal.width) + "\n")
        try:
            # A one-shot demo also works in pipes; no cursor manipulation needed.
            output.write(render_board(state, now=instant, width=terminal.width,
                                      color=terminal.color, recording=False) + "\n")
        finally:
            output.flush()
        return

    from ecoflow_ble.board_state_store import BoardStateStore, StateStoreError
    from ecoflow_ble.keychain import KeychainError, MacKeychain, acquire_identity
    from ecoflow_ble.type7_auth import encrypted_session, private_user_id
    from ecoflow_ble.type7 import reject_wire_debug_logging, run
    from ecoflow_ble.upstream import load_session_primitives
    prompt = prompt or private_user_id
    def first_prompt():
        from ecoflow_ble.account_tool import open_account_tool
        return first_identity(prompt=prompt, choose=choose_identity or sys.stdin.readline,
            interactive=identity_interactive or (lambda: sys.stdin.isatty() and output.isatty()),
            open_account=open_account or (lambda: open_account_tool(output=output)), output=output)
    make_keychain = make_keychain or MacKeychain
    try:
        if args.clear_id or args.replace_id:
            store = make_keychain()
            if args.clear_id:
                store.clear()
                print("Board Keychain identity cleared (or already absent).", file=output)
            else:
                acquire_identity(read=store.read, write=store.replace, prompt=prompt, replace=True)
                print("Board Keychain identity updated.", file=output)
            return
        evidence, path = private_sample_paths(args.evidence, args.output)
        expected = selected_identity(evidence, args.device)
        if args.reset_stats:
            with BoardStateStore(state_root, expected.device_id) as statistics:
                statistics.reset()
                if statistics.recovery_warning:
                    print(statistics.recovery_warning, file=sys.stderr)
            print("Selected device board statistics reset.", file=output)
            return
        if args.check:
            (load_primitives or load_session_primitives)(args.upstream)
            print("Offline board validation passed; no Bluetooth, identity prompt or Keychain access.", file=output)
            return
        with persisted_statistics(state, state_root=state_root,
                                  device_identity=expected.device_id) as checkpoint:
            codecs = (load_primitives or load_session_primitives)(args.upstream)
            reject_wire_debug_logging()
            user_id = None
            runner_task = None
            def prepare():
                nonlocal user_id
                if user_id is not None:
                    return
                # Runner cancels the CLI root, while present collects in a child.
                # Inspect both after installing the handler, before any Keychain or
                # prompt access. A pending root cancellation must not start identity
                # preparation even if the child has not received cancellation yet.
                with interruptible_identity(cancelled=lambda: runner_task is not None and runner_task.cancelling()):
                    if args.temporary_id:
                        user_id = acquire_identity(read=None, write=None, prompt=prompt, temporary=True)
                    else:
                        store = make_keychain()
                        user_id = acquire_identity(read=store.read, write=store.write, prompt=first_prompt)

            async def driver(**kwargs):
                return await encrypted_session(codecs=codecs, serial=expected.serial, user_id=user_id,
                                               listen_seconds=None, phase_seconds=args.timeout,
                                               telemetry_diagnostics=True, **kwargs)

            async def operation(emit):
                try:
                    # Resolve first-use identity before discovery or any connection.
                    # The existing session prepare seam is retained as an idempotent guard.
                    prepare()
                    await (run_session or run)(args, expected, codecs, SimpleNamespace(emit=emit),
                        driver=driver, write_limit=4, mode="p511_live_board", driver_owns_timeout=True, prepare=prepare)
                finally:
                    recorder.close()

            from ecoflow_ble.board_history import BoardHistory
            with BoardHistory(state, directory=history_root, device_identity=expected.device_id,
                              enabled=not args.no_history), BoardRecorder(state) as recorder:
                if terminal is not None:
                    terminal.on_record = recorder.toggle
                def start_recording():
                    if args.record or args.output:
                        recorder.start(path if args.output else None)
                async def execute():
                    nonlocal runner_task
                    runner_task = asyncio.current_task()
                    if web_enabled:
                        return await run_web_board(operation, state=state, terminal=terminal,
                            record=recorder.emit, port=args.web_port or 8473,
                            live_step_seconds=args.live_step_seconds, output=output, prepare=prepare,
                            start_recording=start_recording)
                    prepare()
                    start_recording()
                    return await run_board(operation, state=state, terminal=terminal,
                                           record=recorder.emit)
                asyncio.run(with_checkpoints(execute, checkpoint=checkpoint))
    except (KeyboardInterrupt, IdentityCancelled, asyncio.CancelledError):
        print("Board stopped by user.", file=sys.stderr)
        raise SystemExit(130)
    except (WebBindError, IdentitySetupError, StateStoreError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
    except CleanupError:
        print("Connection cleanup was not confirmed; check Bluetooth before retrying.", file=sys.stderr)
        raise SystemExit(1)
    except KeychainError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
    except RecordingError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
    except ConnectionError:
        print("Connection lost; board stopped. No automatic retry.", file=sys.stderr)
        raise SystemExit(1)
    except (Exception, getpass.GetPassWarning) as exc:
        # Neither third-party exception text nor identities enter diagnostics.
        print(f"Board stopped ({type(exc).__name__}); cleanup attempted, no automatic retry.", file=sys.stderr)
        raise SystemExit(1)
    finally:
        try:
            if terminal is not None:
                terminal.restore()
        finally:
            # The live status disappears on exit, including when the final
            # history flush fails. Report once after cleanup, without replacing
            # the original exit status or exposing storage exception details.
            if state.history_status.get("error"):
                try:
                    print("Automatic history was not fully saved. Check local storage before restarting.",
                          file=sys.stderr)
                except (OSError, ValueError):
                    pass


if __name__ == "__main__":
    main()

"""Receive-only terminal board; demo never imports a BLE or Keychain backend."""

import argparse
import asyncio
import getpass
import json
import os
import shutil
import signal
import sys
import textwrap
import time
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

from ecoflow_ble.capture import Capture, positive_seconds, private_sample_paths


class IdentityCancelled(Exception):
    """Cancellation during synchronous identity preparation, without secret data."""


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
    def __init__(self, output, *, environment, width=None, terminal_width=None):
        self.output = output
        self.tty = output.isatty() and environment.get("TERM") != "dumb"
        self.color = self.tty and "NO_COLOR" not in environment
        self.fixed_width = width
        self.terminal_width = terminal_width or (lambda: shutil.get_terminal_size((80, 24)).columns)
        self.active = False

    @property
    def width(self):
        return self.fixed_width or self.terminal_width()

    def draw(self, text):
        if self.tty:
            self.active = True
            self.output.write("\033[?25l\033[H\033[2J")
        self.output.write(text.rstrip() + "\n")
        self.output.flush()

    def restore(self):
        if self.active:
            self.output.write("\033[0m\033[?25h\n")
            self.output.flush()
            self.active = False


def candidate_event(event, data):
    """Persist only existing candidate fields; never raw traffic or identifiers."""
    if (event not in {"soc_candidate", "power_candidate", "battery_candidate"}
            or data.get("authenticated") is not True):
        return None
    allowed = {"frame_timestamp_utc", "frame_sequence", "device_sequence", "field", "value", "unit",
               "status", "verified", "app_verified", "authenticated", "evidence_model", "evidence_schema",
               "field_number", "wire_type", "p511_mapping", "value_encoding", "interpretation"}
    candidate = {key: value for key, value in data.items() if key in allowed}
    if "readings" in data:
        from ecoflow_ble.display import BATTERY_FIELDS, PORT_VALUES, TOTAL_FIELDS
        names = set(TOTAL_FIELDS.values()) | {value[0] for value in PORT_VALUES.values()}
        names |= {value[0] for value in BATTERY_FIELDS.values()}
        reading_keys = {"field", "field_number", "value", "unit", "port", "subfield_number", "value_type", "wire_type"}
        candidate["readings"] = [{key: value for key, value in item.items() if key in reading_keys}
                                 for item in data["readings"] if item.get("field") in names]
        if "presence" in data:
            candidate["presence"] = {name: data["presence"].get(name) is True for name, _ in BATTERY_FIELDS.values()}
    return candidate


async def collect_board(operation, *, state, now=time.monotonic, record=None):
    """Collect one authenticated session independently of any UI, on this loop."""
    cleanup_unconfirmed = False

    def emit(event, **data):
        nonlocal cleanup_unconfirmed
        if event in {"connection_cleanup", "scan_cleanup"} and data.get("status") == "unconfirmed":
            cleanup_unconfirmed = True
            state.set_connection("disconnected")
        if event == "protocol_stage" and data.get("status") == "owned_account_authenticated":
            state.set_connection("connected")
        elif event == "phase" and data.get("status") in {"failed", "cancelled"}:
            # The protocol emits this before native cleanup, which may take time.
            state.set_connection("disconnected")
        candidate = candidate_event(event, data)
        if candidate is not None:
            state.observe(event, candidate, received_at=now())
            if record is not None:
                record(event, **candidate)

    state.set_connection("connecting")
    try:
        return await operation(emit)
    finally:
        state.set_connection("disconnected")
        if cleanup_unconfirmed:
            raise CleanupError("Connection cleanup was not confirmed; check Bluetooth before retrying.") from None


async def present(operation, *, state, render, terminal, now=time.monotonic,
                  sleep=asyncio.sleep, recording=False, record=None):
    """Cancel the refresh loop as soon as the session ends; settle all cleanup."""
    def draw():
        terminal.draw(render(state, now=now(), width=terminal.width,
                             color=terminal.color, recording=recording))

    async def refresh():
        while True:
            draw()
            await sleep(0.5)

    session = asyncio.create_task(collect_board(operation, state=state, now=now, record=record))
    display = asyncio.create_task(refresh())
    try:
        done, _ = await asyncio.wait({session, display}, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        from ecoflow_ble.type7 import finish_cleanup
        async def settle():
            for task in (session, display):
                if not task.done():
                    task.cancel()
            results = await asyncio.gather(session, display, return_exceptions=True)
            state.set_connection("disconnected")
            failure = next((result for result in results
                            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError)), None)
            try:
                try:
                    draw()
                finally:
                    terminal.restore()
            finally:
                # Cleanup failure takes precedence over Ctrl-C or final redraw.
                if failure is not None:
                    raise failure
        await finish_cleanup(settle)


async def run_board(operation, *, state, terminal=None, recording=False, record=None):
    """Composition seam for an optional UI; never create a second event loop."""
    if terminal is None:
        return await collect_board(operation, state=state, record=record)
    from ecoflow_ble.board_view import render_board
    return await present(operation, state=state, render=render_board, terminal=terminal,
                         recording=recording, record=record)


def demo(state, *, now):
    state.set_connection("connected")
    common = dict(authenticated=True, status="candidate", verified=False, app_verified=False,
                  frame_sequence=1, frame_timestamp_utc="DEMO", evidence_model="P521")
    state.observe("soc_candidate", dict(common, value=79.4), received_at=now)
    state.observe("power_candidate", dict(common, readings=[
        dict(field="pow_in_sum_w", value=0.0, unit="W"),
        dict(field="pow_out_sum_w", value=24.5, unit="W"),
        dict(port="C1", field="usb_pow", value=-24.5, unit="W"),
        dict(port="C1", field="usb_vol", value=20.0, unit="V"),
        dict(port="C1", field="usb_amp", value=1.225, unit="A"),
    ]), received_at=now)
    state.observe("battery_candidate", dict(common, readings=[
        dict(field="pow_get_bms", value=-26.0, value_type="float32"),
        dict(field="cms_chg_dsg_state", value=1, value_type="uint32"),
    ]), received_at=now)


def main(argv=None, *, make_keychain=None, prompt=None, run_session=None,
         load_primitives=None, output=None, environment=None):
    parser = argparse.ArgumentParser(description="Live receive-only P511 candidate board; Ctrl-C stops and disconnects.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="One synthetic offline frame; no BLE, identity or Keychain")
    mode.add_argument("--check", action="store_true", help="Validate local evidence/codecs offline; no Keychain")
    mode.add_argument("--clear-id", action="store_true", help="Delete only this board's Keychain identity and exit")
    mode.add_argument("--replace-id", action="store_true", help="Replace this board's Keychain identity with hidden input and exit")
    mode.add_argument("--temporary-id", action="store_true", help="Hidden input for this run only; never access Keychain")
    parser.add_argument("--device", help="Optional exact device selector; otherwise use the unique evidenced candidate")
    parser.add_argument("--evidence", default="captures/selected-scan.jsonl")
    parser.add_argument("--upstream", default="captures/ha-ef-ble")
    parser.add_argument("--timeout", type=positive_seconds, default=30, help="Independent handshake/stage budget, at most 30s")
    parser.add_argument("--width", type=int, help="Override terminal width, including narrow offline demos")
    parser.add_argument("--output", help="Optional new private captures/*.jsonl candidate log")
    args = parser.parse_args(argv)
    if args.timeout > 30 or (args.width is not None and args.width < 1):
        parser.error("Use timeout <=30 and width >=1")
    output = output or sys.stdout
    environment = os.environ if environment is None else environment
    from ecoflow_ble.board_view import BoardState, render_board
    terminal = Terminal(output, environment=environment, width=args.width)
    state = BoardState()
    if args.demo:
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

    from ecoflow_ble.keychain import KeychainError, MacKeychain, acquire_identity
    from ecoflow_ble.type7_auth import encrypted_session, private_user_id
    from ecoflow_ble.type7 import reject_wire_debug_logging, run
    from ecoflow_ble.upstream import load_session_primitives
    prompt = prompt or private_user_id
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
        codecs = (load_primitives or load_session_primitives)(args.upstream)
        if args.check:
            print("Offline board validation passed; no Bluetooth, identity prompt or Keychain access.", file=output)
            return
        reject_wire_debug_logging()
        user_id = None
        runner_task = None
        def prepare():
            nonlocal user_id
            terminal.restore()
            # Runner cancels the CLI root, while present collects in a child.
            # Inspect both after installing the handler, before any Keychain or
            # prompt access. A pending root cancellation must not start identity
            # preparation even if the child has not received cancellation yet.
            with interruptible_identity(cancelled=lambda: runner_task is not None and runner_task.cancelling()):
                if args.temporary_id:
                    user_id = acquire_identity(read=None, write=None, prompt=prompt, temporary=True)
                else:
                    store = make_keychain()
                    user_id = acquire_identity(read=store.read, write=store.write, prompt=prompt)

        async def driver(**kwargs):
            return await encrypted_session(codecs=codecs, serial=expected.serial, user_id=user_id,
                                           listen_seconds=None, phase_seconds=args.timeout, **kwargs)

        async def operation(emit):
            await (run_session or run)(args, expected, codecs, SimpleNamespace(emit=emit),
                driver=driver, write_limit=4, mode="p511_live_board", driver_owns_timeout=True, prepare=prepare)

        with Capture(path) if args.output else nullcontext() as capture:
            async def execute():
                nonlocal runner_task
                runner_task = asyncio.current_task()
                return await run_board(operation, state=state, terminal=terminal,
                                       recording=capture is not None, record=capture.emit if capture else None)
            asyncio.run(execute())
    except (KeyboardInterrupt, IdentityCancelled):
        print("Board stopped by user.", file=sys.stderr)
        raise SystemExit(130)
    except CleanupError:
        print("Connection cleanup was not confirmed; check Bluetooth before retrying.", file=sys.stderr)
        raise SystemExit(1)
    except KeychainError as exc:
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
        terminal.restore()


if __name__ == "__main__":
    main()

"""Explicit P511/Type7 public-key exchange only; never user authentication.

This is a bounded protocol diagnostic, not telemetry support. No keydata, user
ID, time sync, ACK, configuration, binding or firmware commands are used.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass

from ecoflow_ble.capture import Capture, default_path, positive_seconds
from ecoflow_ble.discovery import discover_selected, phase
from ecoflow_ble.probe import inventory
from ecoflow_ble.upstream import UPSTREAM_COMMIT, load_codecs

SERVICE = "00000001-0000-1000-8000-00805f9b34fb"
WRITE = "00000002-0000-1000-8000-00805f9b34fb"
NOTIFY = "00000003-0000-1000-8000-00805f9b34fb"


@dataclass(frozen=True, repr=False)
class Identity:
    device_id: str
    serial: bytes


def parse_identity(record, *, allow_initial_short=False):
    """Validate P511 evidence and the name/serial relation, never a personal suffix."""
    try:
        raw = bytes.fromhex(record["manufacturer_data"]["46517"])
        device_id = record["device_id"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Missing or invalid manufacturer identity evidence") from exc
    initial_short = allow_initial_short and not record.get("name") and len(raw) == 24
    expected_name = "EF-P51" + raw[13:17].decode("ascii", errors="replace")
    if (not isinstance(device_id, str) or not device_id
            or not (initial_short or (record.get("name") == expected_name and len(raw) == 40))
            or raw[0] != 0x13 or raw[1:5] != b"P511" or raw[22] != 0xBE
            or not raw[1:17].isascii() or not raw[1:17].isalnum()):
        raise ValueError("Advertisement does not match the measured P511/Type7 candidate")
    return Identity(device_id.casefold(), raw[1:17])


def identity_from_capture(path, selected_id):
    matches = []
    complete = False
    with open(path, encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            if row.get("event") == "advertisement" and row.get("device_id", "").casefold() == selected_id.casefold():
                matches.append(parse_identity(row, allow_initial_short=True))
                complete |= bool(row.get("name"))
    if not complete or not matches or any(item != matches[0] for item in matches):
        raise ValueError("Selected device lacks consistent P511 evidence in this capture")
    return matches[0]


def transport_handles(services):
    candidates = [s for s in services if s["uuid"].lower() == SERVICE]
    if len(candidates) != 1:
        raise ValueError("Expected one exact 0001 service; no alternate transport is allowed")
    chars = candidates[0]["characteristics"]
    write = [c for c in chars if c["uuid"].lower() == WRITE and "write" in c["properties"]]
    notify = [c for c in chars if c["uuid"].lower() == NOTIFY and "notify" in c["properties"]]
    if len(write) != 1 or len(notify) != 1:
        raise ValueError("Expected unambiguous write-with-response 0002 and notify 0003")
    return write[0]["handle"], notify[0]["handle"]


class ReplyFrames:
    """Bounded framing; only CRC-checked unencrypted command envelopes qualify."""
    def __init__(self, crc16, *, frame_type=0):
        self.crc16 = crc16
        self.frame_type = frame_type
        self.buffer = b""

    def feed(self, chunk):
        self.buffer += chunk
        if len(self.buffer) > 8192:
            raise ValueError("Notification reassembly exceeded limit")
        replies = []
        while self.buffer:
            start = self.buffer.find(b"\x5a\x5a")
            if start < 0:
                self.buffer = self.buffer[-1:] if self.buffer.endswith(b"\x5a") else b""
                break
            self.buffer = self.buffer[start:]
            if len(self.buffer) < 6:
                break
            length = int.from_bytes(self.buffer[4:6], "little")
            if length < 2 or length > 4096:
                raise ValueError("Unsupported command envelope length")
            end = 6 + length
            if len(self.buffer) < end:
                break
            frame, self.buffer = self.buffer[:end], self.buffer[end:]
            if (frame[2:4] == bytes([self.frame_type, 1])
                    and self.crc16(frame[:-2]) == int.from_bytes(frame[-2:], "little")):
                replies.append(frame[6:-2])
        return replies


def generate_exchange():
    import ecdsa

    private = ecdsa.SigningKey.generate(curve=ecdsa.SECP160r1)
    public = private.get_verifying_key().to_string()
    def validate_peer(raw):
        peer = ecdsa.VerifyingKey.from_string(raw, curve=ecdsa.SECP160r1, validate_point=True)
        # Validate an actual ECDH exchange, but do not retain or log the secret.
        ecdsa.ECDH(ecdsa.SECP160r1, private, peer).generate_sharedsecret_bytes()
    return public, validate_peer


async def exchange_only(*, encode, crc16, generate, write, receive, emit):
    public, validate_peer = generate()
    if len(public) != 40:
        raise ValueError("Expected a SECP160r1 public key")
    request = encode(b"\x01\x00" + public)
    emit("protocol_tx_attempt", stage="public_key_exchange", characteristic_uuid=WRITE,
         hex=request.hex(), contains="ephemeral_public_key_only")
    await write(request)
    emit("protocol_tx_completed", stage="public_key_exchange")
    frames = ReplyFrames(crc16)
    while True:
        for payload in frames.feed(await receive()):
            if payload[:1] != b"\x01":
                emit("unknown_frame", reason="not_a_public_key_reply", authenticated=False)
                continue
            # Fail closed for unreviewed status/curve IDs or changed layouts.
            if len(payload) != 43 or payload[1:3] != b"\x00\x00":
                raise ValueError("Public-key reply has an unreviewed status, curve or length")
            validate_peer(payload[3:])
            emit("protocol_stage", status="ecdh_reply_validated", authenticated=False,
                 telemetry_available=False, next_stage="blocked_no_keydata_or_user_identity")
            return


class ReceivedBytes(bytes):
    """Bytes-compatible notification carrying its monotonic arrival time."""

    def __new__(cls, raw, *, received_at):
        value = super().__new__(cls, raw)
        value.received_at = received_at
        return value


class Inbox:
    def __init__(self, *, now=time.monotonic):
        self.now = now
        self.queue = asyncio.Queue(maxsize=128)
        self.ready = asyncio.Event()
        self.error = None

    def fail(self, error):
        if self.error is None:
            self.error = error
        self.ready.set()

    def check(self):
        if self.error is not None:
            raise self.error

    def feed(self, raw, *, received_at=None):
        if len(raw) > 4096 or self.queue.full():
            self.fail(ValueError("Notification capture exceeded bounds"))
            return
        instant = self.now() if received_at is None else received_at
        self.queue.put_nowait(ReceivedBytes(raw, received_at=instant))
        self.ready.set()

    async def receive(self):
        while self.queue.empty() and self.error is None:
            await self.ready.wait()
            self.ready.clear()
        self.check()
        return self.queue.get_nowait()


async def session(expected, log, *, discover, open_client, codecs, generate, timeout,
                  driver=None, write_limit=1, mode="p511_type7_key_exchange",
                  discovery_owns_timeout=False, driver_owns_timeout=False, phase_seconds=None,
                  prepare=None, now=time.monotonic):
    log.emit("session_start", mode=mode, upstream_commit=UPSTREAM_COMMIT,
             authenticated=False, firmware_source="user_report_6.1.0.1_not_verified")
    def bounded(name):
        return (phase(name, seconds=phase_seconds, emit=log.emit)
                if phase_seconds is not None else timeout())

    async with nullcontext() if discovery_owns_timeout else bounded("discovery"):
        device, fresh = await discover(expected.device_id)
    if parse_identity(fresh) != expected:
        raise ValueError("Fresh advertisement differs from the selected evidence identity")
    # Discovery has confirmed stop before returning. Ask for owned credentials
    # only now, while no scan or connection is active; reuse this same device.
    if prepare is not None:
        prepare()
    inbox = Inbox(now=now)
    closing = False
    matching = False
    def disconnected(_):
        if not closing:
            disconnected_at = now()
            inbox.fail(ConnectionError("Device disconnected during key exchange"))
            # Publish before awaiting coroutines resume or teardown advances time.
            try:
                log.emit("connection_lost", disconnected_at=disconnected_at)
            except OSError:
                # The queued disconnect remains the session failure. A failed
                # log write must not also escape the native callback.
                pass

    async with open_client(device, disconnected) as client:
        try:
            services = inventory(client.services)
            log.emit("gatt", services=services)
            write_handle, notify_handle = transport_handles(services)
            def notification(_, data):
                try:
                    received_at = now()
                    raw = bytes(data)
                    log.emit("raw", operation="notification", direction="rx", service_uuid=SERVICE,
                             characteristic_uuid=NOTIFY, hex=raw.hex(), decoded=False, authenticated=False,
                             response_eligible=matching)
                    if matching:
                        inbox.feed(raw, received_at=received_at)
                except Exception as exc:
                    inbox.fail(exc)

            async with bounded("subscribe"):
                await client.start_notify(notify_handle, notification)
            inbox.check()
            sent = 0
            async def write_once(raw):
                nonlocal sent, matching
                if sent >= write_limit:
                    raise RuntimeError("Protocol write budget exceeded")
                inbox.check()
                sent += 1
                # Older stages cannot satisfy a newly sent request.
                while not inbox.queue.empty():
                    inbox.queue.get_nowait()
                # No await between opening this window and invoking the write.
                # A peer may reply before the with-response write completes.
                matching = True
                await client.write_gatt_char(write_handle, raw, response=True)
                inbox.check()

            async with nullcontext() if driver_owns_timeout else bounded("protocol"):
                if driver is None:
                    await exchange_only(encode=codecs.encode, crc16=codecs.crc16, generate=generate,
                                        write=write_once, receive=inbox.receive, emit=log.emit)
                    result = dict(status="preauth_only", authenticated=False)
                else:
                    result = await driver(write=write_once, receive=inbox.receive, emit=log.emit)
        finally:
            matching = False
            closing = True
    # Native disconnect has completed and Bleak has removed notification handlers.
    # Drain callbacks already queued on this loop before recording completion.
    await asyncio.sleep(0)
    inbox.check()
    log.emit("session_end", **result, telemetry_available=False, app_verified=False)


async def finish_cleanup(cleanup):
    """Let bounded native cleanup finish even if its caller task is cancelled."""
    task = asyncio.create_task(cleanup())
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            interrupted = True
    task.result()
    if interrupted:
        raise asyncio.CancelledError


@asynccontextmanager
async def corebluetooth_client(device, disconnected, *, make_client, seconds, emit,
                               cleanup_seconds=5, now=time.monotonic):
    """Bleak 3.1.0 only: terminate pending native connections as well as connected ones.

    The public disconnect() skips Connecting. Use its reviewed manager's native
    cancel + delegate confirmation after the connect task has fully unwound.
    No native manager is constructed here; it belongs to the rediscovered device.
    """
    client = make_client(device, disconnected_callback=disconnected, pair=False, timeout=seconds)
    backend = client._backend
    peripheral = backend._peripheral
    manager = backend._central_manager_delegate
    if peripheral is None or manager is None:
        raise RuntimeError("Expected a rediscovered CoreBluetooth peripheral")

    async def cleanup():
        started = now()
        try:
            async with asyncio.timeout(cleanup_seconds):
                # CBPeripheralStateDisconnected == 0. Unlike public disconnect,
                # manager.disconnect also cancels Connecting and Disconnecting.
                if peripheral.state() != 0:
                    await manager.disconnect(peripheral)
                if peripheral.state() != 0:
                    raise ConnectionError("Native disconnect was not confirmed")
            emit("connection_cleanup", status="native_disconnected",
                 duration_s=round(now() - started, 6), budget_s=cleanup_seconds)
        except BaseException:
            emit("connection_cleanup", status="unconfirmed",
                 duration_s=round(now() - started, 6), budget_s=cleanup_seconds)
            raise

    try:
        # Match Bleak's internal timeout; cancellation races are handled by the
        # native cleanup below. wait_for settles the connect task before finally.
        async with phase("connect", seconds=seconds, emit=emit):
            await asyncio.wait_for(client.connect(), seconds)
        yield client
    finally:
        await finish_cleanup(cleanup)


def reject_wire_debug_logging():
    """Pinned Bleak logs GATT write bytes at DEBUG. Refuse before importing it.

    Environment presence alone is insufficient: an embedding caller may already
    have enabled a Bleak child logger or DEBUG on the root logger.
    """
    if os.environ.get("BLEAK_LOGGING"):
        raise ValueError("Disable BLEAK_LOGGING before running a Type7 diagnostic")
    loggers = [logging.getLogger("bleak")]
    loggers.extend(logger for name, logger in logging.Logger.manager.loggerDict.items()
                   if name.startswith("bleak.") and isinstance(logger, logging.Logger))
    # A disabled parent still passes child records to its handlers; future Bleak
    # children can inherit its DEBUG level. Inspect effective levels, not disabled.
    if any(logger.getEffectiveLevel() <= logging.DEBUG for logger in loggers):
        raise ValueError("Disable Bleak DEBUG logging before running a Type7 diagnostic")


def reviewed_bleak():
    reject_wire_debug_logging()
    from importlib.metadata import version
    if sys.platform != "darwin" or version("bleak") != "3.1.0":
        raise RuntimeError("Live Type7 requires the reviewed macOS Bleak 3.1.0 backend")
    from bleak import BleakClient, BleakScanner
    return BleakClient, BleakScanner


async def run_discovery(args, expected, log):
    """Explicit scan-only path: no client, account identity or protocol writes."""
    _, scanner = reviewed_bleak()
    log.emit("session_start", mode="p511_discovery_only", authenticated=False)
    await discover_selected(expected, make_scanner=scanner, seconds=args.timeout, emit=log.emit,
                            parse_record=parse_identity)
    log.emit("session_end", status="target_discovered", authenticated=False,
             telemetry_available=False, app_verified=False)


async def run(args, expected, codecs, log, *, driver=None, write_limit=1,
              mode="p511_type7_key_exchange", driver_owns_timeout=False, prepare=None):
    BleakClient, BleakScanner = reviewed_bleak()

    async def discover(identifier):
        return await discover_selected(expected, make_scanner=BleakScanner,
                                       seconds=args.timeout, emit=log.emit, parse_record=parse_identity)

    def open_client(device, disconnected):
        return corebluetooth_client(device, disconnected, make_client=BleakClient,
                                    seconds=args.timeout, emit=log.emit)

    await session(expected, log, discover=discover, open_client=open_client, codecs=codecs,
                  generate=generate_exchange, timeout=lambda: asyncio.timeout(args.timeout),
                  driver=driver, write_limit=write_limit, mode=mode,
                  discovery_owns_timeout=True, driver_owns_timeout=driver_owns_timeout,
                  phase_seconds=args.timeout, prepare=prepare)


def main():
    parser = argparse.ArgumentParser(description="Pinned P511/Type7 pre-auth diagnostic; default is offline validation only")
    parser.add_argument("--device", required=True, help="Exact local UUID selected from the existing scan")
    parser.add_argument("--evidence", required=True, help="Existing local scan JSONL; serial is read privately, never printed")
    parser.add_argument("--upstream", required=True, help=f"Local ha-ef-ble checkout at {UPSTREAM_COMMIT}")
    parser.add_argument("--execute-key-exchange", action="store_true", help="Explicit live mode: one connection, subscription, public-key request only")
    parser.add_argument("--timeout", type=positive_seconds, default=10, help="Per-phase bound, at most 30 seconds; cleanup bound is 5 seconds")
    parser.add_argument("--output", help="New private JSONL capture path")
    args = parser.parse_args()
    if args.timeout > 30:
        parser.error("--timeout cannot exceed 30 seconds")
    try:
        expected = identity_from_capture(args.evidence, args.device)
        codecs = load_codecs(args.upstream)
        # Import the protocol dependency before any Bluetooth operation.
        import ecdsa  # noqa: F401
        if not args.execute_key_exchange:
            print("Offline evidence/codecs validated; no Bluetooth operations. Telemetry remains unavailable.")
            return
        path = args.output or default_path("type7-preauth")
        with Capture(path) as log:
            print(f"Private evidence: {path}", file=sys.stderr)
            try:
                asyncio.run(run(args, expected, codecs, log))
            except KeyboardInterrupt:
                log.emit("session_end", status="interrupted", authenticated=False)
                raise SystemExit(130)
            except Exception as exc:
                # Do not serialize third-party exception messages, which may contain
                # raw protocol bytes or identifiers. The private raw events remain.
                log.emit("error", error_type=type(exc).__name__, authenticated=False)
                print(f"Key exchange stopped: {type(exc).__name__}; no telemetry validation.", file=sys.stderr)
                raise SystemExit(1)
        print("Pre-auth public-key exchange ended; no user authentication or telemetry validation.")
    except (OSError, ValueError, ImportError) as exc:
        parser.exit(1, f"Offline preflight failed ({type(exc).__name__}); check evidence, installed dependencies and pinned checkout.\n")


if __name__ == "__main__":
    main()

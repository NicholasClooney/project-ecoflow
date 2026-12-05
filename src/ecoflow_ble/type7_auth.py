"""Explicit Type7 session diagnostic using operator-owned upstream primitives.

No HA lifecycle, cloud login, telemetry request, ACK, time sync or configuration.
All secrets stay in process memory. Default CLI operation is entirely offline.
"""

import argparse
import asyncio
import getpass
import hashlib
import sys
import time
import warnings
from types import SimpleNamespace

from ecoflow_ble.capture import Capture, default_path, positive_seconds, private_sample_paths, utc_now
from ecoflow_ble.discovery import phase
from ecoflow_ble.display import (
    BATTERY_FIELDS, PORT_FIELDS, TOTAL_FIELDS, candidate_battery, candidate_power,
    diagnostic_observation,
)
from ecoflow_ble.soc import candidate_soc
from ecoflow_ble.type7 import ReplyFrames, identity_from_capture, reject_wire_debug_logging, run, run_discovery
from ecoflow_ble.upstream import UPSTREAM_COMMIT, load_session_primitives


def validate_user_id(value):
    if not isinstance(value, str) or not (1 <= len(value) <= 32) or not value.isascii() or not value.isdigit():
        raise ValueError("Use the existing numeric ID of the device-bound account")
    if int(value) == 0:
        raise ValueError("An empty/default account identity is not permitted")
    return value


def private_user_id(*, isatty=None, read_secret=None):
    # Refuse getpass's echoing fallback, redirected input and accidental secrets
    # on a command line. No network lookup and no persistence.
    if not (isatty or sys.stdin.isatty)():
        raise ValueError("Owned-account authentication requires an interactive terminal")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        value = (read_secret or getpass.getpass)("Existing User ID of your device-bound EcoFlow account (hidden): ")
    return validate_user_id(value)


def session_exchange(codecs):
    import ecdsa
    private = ecdsa.SigningKey.generate(curve=ecdsa.SECP160r1)
    def peer(raw):
        public = ecdsa.VerifyingKey.from_string(raw, curve=ecdsa.SECP160r1, validate_point=True)
        shared = ecdsa.ECDH(ecdsa.SECP160r1, private, public).generate_sharedsecret_bytes()
        return codecs.encryption(shared[:16], hashlib.md5(shared).digest())
    return private.get_verifying_key().to_string(), peer


def strict_packet(raw, codecs):
    """Only reviewed CRC-protected V3; do not let upstream log malformed secrets.

    V19/sentinel/XOR or other layouts remain unknown. No P521 assumptions.
    """
    if (len(raw) < 20 or raw[:2] != b"\xaa\x03"
            or len(raw) != 20 + int.from_bytes(raw[2:4], "little")
            or codecs.crc8(raw[:4]) != raw[4]
            or codecs.crc16(raw[:-2]) != int.from_bytes(raw[-2:], "little")):
        return None
    return codecs.Packet(raw[12], raw[13], raw[16], raw[17], raw[18:-2], raw[14], raw[15], 3)


async def encrypted_session(*, codecs, serial, write, receive, emit, user_id=None,
                            listen_seconds=5, generate=None, now=utc_now,
                            phase_seconds=20, phase_timeout=asyncio.timeout, telemetry_diagnostics=False,
                            monotonic=time.monotonic):
    """Three fixed writes without identity, four with explicit owned identity.

    Authentication succeeds ONLY on the matching 35:86 response with payload 00.
    Receiving ordinary data never authenticates the link.
    """
    if user_id is not None:
        validate_user_id(user_id)
    public, peer = (generate or (lambda: session_exchange(codecs)))()
    if len(public) != 40:
        raise ValueError("Unexpected ephemeral key length")
    order = ["public_key", "key_info", "auth_status"]
    if user_id is not None:
        order.append("owned_account_auth")
    sent = 0
    encryption = None
    authenticated = False
    soc_candidates = 0
    power_candidates = 0
    frame_sequence = 0

    async def send(stage):
        nonlocal sent
        if sent >= len(order) or stage != order[sent]:
            raise RuntimeError("Outbound protocol whitelist violation")
        if stage == "public_key":
            raw = codecs.encode(b"\x01\x00" + public)
        elif stage == "key_info":
            raw = codecs.encode(b"\x02")
        else:
            payload = b""
            command = 0x89
            if stage == "owned_account_auth":
                command = 0x86
                payload = hashlib.md5(user_id.encode("ascii") + serial).hexdigest().upper().encode("ascii")
            packet = codecs.Packet(0x21, 0x35, 0x35, command, payload, 1, 1, 3)
            raw = await codecs.assembler(encryption).encode(packet)
        sent += 1
        # Never record serialized auth packets, identity, seed, IV or keys.
        emit("protocol_tx_attempt", stage=stage, bytes=len(raw), payload_saved=False)
        await write(raw)
        emit("protocol_tx_completed", stage=stage)

    async def simple_reply(command):
        frames = ReplyFrames(codecs.crc16)
        while True:
            for payload in frames.feed(await receive()):
                if payload[:1] == bytes([command]):
                    return payload
                emit("unknown_frame", stage="handshake", plaintext_saved=False)

    def record_candidates(raw, received_at):
        nonlocal soc_candidates, power_candidates, frame_sequence
        if not authenticated:
            return
        value = candidate_soc(raw, codecs)
        readings = candidate_power(raw, codecs)
        battery = candidate_battery(raw, codecs)
        if value is None and readings is None and battery is None:
            return
        # A shared timestamp/ordinal joins SOC and power from this frame only;
        # it is local observation time, not a device clock or App timestamp.
        frame = dict(frame_timestamp_utc=now(), frame_sequence=frame_sequence,
                     device_sequence=int.from_bytes(raw[6:10], "little"))
        frame_sequence += 1
        if telemetry_diagnostics:
            frame["frame_received_at"] = received_at
        if value is not None:
            emit("soc_candidate", field="cms_batt_soc", value=value, unit="percent",
                 status="candidate", verified=False, app_verified=False, authenticated=True,
                 evidence_model="P521", field_number=262, wire_type=5, **frame)
            soc_candidates += 1
        if readings is not None:
            emit("power_candidate", readings=readings, status="candidate",
                 verified=False, app_verified=False, authenticated=True,
                 evidence_model="P521", p511_mapping="unverified",
                 value_encoding="signed_raw_float32", **frame)
            power_candidates += 1
        if battery is not None:
            present = {item["field_number"] for item in battery}
            emit("battery_candidate", readings=battery,
                 presence={name: number in present for number, (name, _) in BATTERY_FIELDS.items()},
                 status="candidate", verified=False, app_verified=False, authenticated=True,
                 evidence_schema="dev_apl_comm.DisplayPropertyUpload", p511_mapping="unverified",
                 interpretation="raw; units, signs and state enums unverified", **frame)

    def record_diagnostic(raw, received_at):
        if authenticated and telemetry_diagnostics:
            observation = diagnostic_observation(raw, codecs)
            if observation is not None:
                emit("board_diagnostic", observation=observation, frame_received_at=received_at)

    def observe(raw, packet, received_at):
        record_candidates(raw, received_at)
        record_diagnostic(raw, received_at)
        if packet is None:
            # Could be an unrecognized authentication layout. Do not persist it.
            emit("unknown_frame", stage="decrypted", bytes=len(raw), plaintext_saved=False)
        elif packet.cmd_set == 0x35:
            emit("auth_frame", src=packet.src, dst=packet.dst, command=packet.cmd_id,
                 bytes=len(packet.payload), plaintext_saved=False)
        else:
            emit("unknown_frame", stage="decrypted", src=packet.src, dst=packet.dst,
                 command_set=packet.cmd_set, command=packet.cmd_id, bytes=len(packet.payload),
                 plaintext_saved=False,
                 candidate_p521_command=(packet.src == 2 and packet.cmd_set == 0xFE and packet.cmd_id == 0x15),
                 fields_verified=False, app_verified=False)

    def is_reply(packet, command):
        return (packet.src, packet.dst, packet.dsrc, packet.ddst, packet.cmd_set, packet.cmd_id) == (
            0x35, 0x21, 1, 1, 0x35, command)

    async def packets(frames):
        result = []
        chunk = await receive()
        received_at = getattr(chunk, "received_at", None)
        if received_at is None:
            received_at = monotonic()
        # Every frame completed by this notification keeps its arrival time,
        # even if decrypting or recording an earlier frame delays this loop.
        for ciphertext in frames.feed(chunk):
            if not ciphertext or len(ciphertext) % 16:
                emit("unknown_frame", stage="encrypted", plaintext_saved=False)
                continue
            raw = await encryption.decrypt(ciphertext)
            packet = strict_packet(raw, codecs)
            observe(raw, packet, received_at)
            if packet is not None:
                if authenticated and is_reply(packet, 0x86) and packet.payload != b"\x00":
                    raise PermissionError("Authentication was rejected during receive-only capture")
            result.append((raw, packet, received_at))
        return result

    async def command_reply(command, frames):
        while True:
            found = []
            batch = await packets(frames)
            for index, (_, packet, _) in enumerate(batch):
                if packet is not None and is_reply(packet, command):
                    found.append((index, packet.payload))
            if found:
                if any(value != found[0][1] for _, value in found):
                    raise ValueError("Conflicting authentication replies")
                # Metadata was already recorded for the whole batch. Only frames
                # AFTER this reply may become candidates once auth is validated.
                reply_index = found[0][0]
                return (found[0][1], [(raw, at) for raw, _, at in batch[reply_index + 1:]],
                        batch[reply_index][2])

    async with phase("public_key", seconds=phase_seconds, emit=emit, timeout=phase_timeout):
        await send("public_key")
        reply = await simple_reply(1)
        if len(reply) != 43 or reply[1:3] != b"\x00\x00":
            raise ValueError("Unreviewed public-key reply")
        encryption = peer(reply[3:])
        emit("protocol_stage", status="ecdh_reply_validated", authenticated=False)

    async with phase("key_info", seconds=phase_seconds, emit=emit, timeout=phase_timeout):
        await send("key_info")
        reply = await simple_reply(2)
        if len(reply) != 33:
            raise ValueError("Unreviewed key-info ciphertext layout")
        info = await encryption.decrypt(reply[1:])
        if len(info) != 18:
            raise ValueError("Unreviewed key-info plaintext layout")
        key = await codecs.derive(info[16:18], info[:16])
        encryption = codecs.encryption(key, encryption.iv)
        emit("protocol_stage", status="session_key_derived", authenticated=False, secrets_saved=False)

    async with phase("auth_status", seconds=phase_seconds, emit=emit, timeout=phase_timeout):
        await send("auth_status")
        status, _, _ = await command_reply(0x89, ReplyFrames(codecs.crc16, frame_type=0x10))
        emit("protocol_stage", status="auth_status_observed", authenticated=False,
             bytes=len(status), contents_interpreted=False, reviewed_layout=(status == b"\x01\x00"))
        # This is the only status layout exercised by the pinned upstream auth
        # test. Account mode fails in this phase before the identity request;
        # status-only mode still reports unknown layouts without interpreting them.
        if user_id is not None and status != b"\x01\x00":
            raise ValueError("Unreviewed auth-status layout; account identity was not sent")

    if user_id is None:
        return dict(status="auth_status_only", authenticated=False)

    # Start a fresh matching window for the new request, then keep this same
    # parser through receive-only capture. A following frame can start in the
    # notification containing the auth reply and finish in a later notification.
    frames = ReplyFrames(codecs.crc16, frame_type=0x10)
    async with phase("owned_account_auth", seconds=phase_seconds, emit=emit, timeout=phase_timeout):
        await send("owned_account_auth")
        auth_reply, following, authenticated_at = await command_reply(0x86, frames)
        if auth_reply != b"\x00":
            raise PermissionError("Device rejected or did not recognize the owned identity")
        authenticated = True
        # Only a validated successful reply supplies this local receipt marker.
        # Telemetry replay from the same notification must not precede the
        # connection edge merely because decrypting/dispatching took time.
        timing = {"frame_received_at": authenticated_at} if telemetry_diagnostics else {}
        emit("protocol_stage", status="owned_account_authenticated", authenticated=True, **timing)

    for raw, received_at in following:
        record_candidates(raw, received_at)
        record_diagnostic(raw, received_at)

    async with phase("receive_only", seconds=listen_seconds, emit=emit,
                     timeout=phase_timeout, deadline_is_completion=True):
        while True:
            await packets(frames)
    return dict(status="authenticated_capture_only", authenticated=True, soc_candidates=soc_candidates,
                power_candidates=power_candidates)


def power_summary(frame):
    """Only the last candidate frame; never carry stale values across frames."""
    if frame is None:
        return "Power summary: no candidate power frame; totals and ports are unknown."
    readings = {(item.get("port", "total"), item["field"]): item for item in frame["readings"]}
    keys = [("total", field) for field in TOTAL_FIELDS.values()]
    keys.extend((port, "usb_pow") for port in PORT_FIELDS.values())
    values = []
    for port, field in keys:
        item = readings.get((port, field))
        value = f"{item['value']!r}W" if item is not None else "unknown"
        values.append(f"{port}.{field}={value}")
    return (f"Last power frame {frame['frame_timestamp_utc']} frame={frame['frame_sequence']}: "
            f"P521 candidate/unverified; P511 mapping and port directions unknown; {' '.join(values)}")


def main(*, sample=False):
    parser = argparse.ArgumentParser(description=(
        "Sample the evidenced P511 once with owned-account authentication; --check is offline"
        if sample else "Offline by default; bounded P511 Type7 encrypted diagnostic"))
    parser.add_argument("--device", required=True)
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--upstream", required=True, help=f"Operator checkout at {UPSTREAM_COMMIT}")
    if sample:
        parser.add_argument("--check", action="store_true", help="Validate local evidence and pinned upstream only; no prompt or Bluetooth")
    else:
        parser.add_argument("--execute-session", action="store_true", help="Explicit live mode; stop after auth-status by default")
        parser.add_argument("--execute-discovery", action="store_true", help="Scan selected evidence identity only; no connection or account prompt")
        parser.add_argument("--authenticate-owned-account", action="store_true", help="Prompt locally for your existing device-bound User ID after discovery and confirmed scan stop")
    parser.add_argument("--timeout", type=positive_seconds, default=30 if sample else 20, help="Independent ready/start/discovery/connect/subscribe/handshake-stage budget, maximum 30 seconds")
    parser.add_argument("--listen-seconds", type=positive_seconds, default=20 if sample else 5, help="Receive-only window after explicit authentication")
    parser.add_argument("--output")
    args = parser.parse_args()
    if sample:
        args.execute_session = args.authenticate_owned_account = not args.check
        args.execute_discovery = False
    if args.execute_discovery and (args.execute_session or args.authenticate_owned_account):
        parser.error("--execute-discovery cannot be combined with session/authentication")
    if args.timeout > 30 or args.listen_seconds > 30:
        parser.error("Use timeout <=30 and listen-seconds <=30 (independent budgets)")
    try:
        if sample:
            args.evidence, args.output = private_sample_paths(args.evidence, args.output)
        expected = identity_from_capture(args.evidence, args.device)
        codecs = load_session_primitives(args.upstream)
        import ecdsa  # noqa: F401
        if not (args.execute_session or args.execute_discovery):
            print("Offline session primitives validated; no identity prompt, Bluetooth or account network access.")
            return
        reject_wire_debug_logging()
        user_id = None
        def prepare():
            nonlocal user_id
            if args.authenticate_owned_account:
                user_id = private_user_id()
        async def driver(**kwargs):
            return await encrypted_session(codecs=codecs, serial=expected.serial, user_id=user_id,
                                           listen_seconds=args.listen_seconds, phase_seconds=args.timeout, **kwargs)
        path = args.output or default_path("type7-session")
        candidate_count = 0
        power_count = 0
        last_power = None
        with Capture(path) as log:
            def emit(event, **fields):
                nonlocal candidate_count, power_count, last_power
                row = log.emit(event, **fields)
                if event == "phase":
                    duration = f" ({fields['duration_s']:.3f}s)" if "duration_s" in fields else ""
                    print(f"{fields['phase']}: {fields['status']}{duration}", file=sys.stderr, flush=True)
                elif event == "discovery_summary":
                    print(f"Discovery: advertisements={fields['advertisements']} "
                          f"selected={fields['selected_advertisements']} "
                          f"name_seen={fields['selected_name_seen']} matched={fields['identity_matched']}",
                          file=sys.stderr, flush=True)
                elif event == "soc_candidate":
                    candidate_count += 1
                    print(f"{row['timestamp_utc']} candidate/unverified cms_batt_soc={fields['value']:g}%", flush=True)
                elif event == "power_candidate":
                    power_count += 1
                    last_power = fields
                    values = " ".join(
                        f"{item.get('port', 'total')}.{item['field']}={item['value']!r}{item['unit']}"
                        for item in fields["readings"])
                    print(f"{fields['frame_timestamp_utc']} frame={fields['frame_sequence']} "
                          f"P521 candidate/unverified {values}", flush=True)
                elif event == "battery_candidate":
                    present = {item["field"]: item["value"] for item in fields["readings"]}
                    values = " ".join(
                        f"{name}={present[name]!r}" if name in present else f"{name}=absent"
                        for name, _ in BATTERY_FIELDS.values())
                    print(f"{fields['frame_timestamp_utc']} frame={fields['frame_sequence']} "
                          f"battery candidate/unverified raw {values}", flush=True)
                return row
            recorder = SimpleNamespace(emit=emit)
            print(f"Private evidence: {path}", file=sys.stderr)
            try:
                if args.execute_discovery:
                    asyncio.run(run_discovery(args, expected, recorder))
                else:
                    asyncio.run(run(args, expected, codecs, recorder, driver=driver,
                                    write_limit=4 if args.authenticate_owned_account else 3,
                                    mode="p511_type7_encrypted_diagnostic", driver_owns_timeout=True,
                                    prepare=prepare))
            except KeyboardInterrupt:
                log.emit("session_end", status="interrupted", authenticated=False)
                raise SystemExit(130)
            except Exception as exc:
                log.emit("error", error_type=type(exc).__name__, authenticated=False)
                print(f"Session stopped ({type(exc).__name__}); no telemetry validation.", file=sys.stderr)
                raise SystemExit(1)
        if args.execute_discovery:
            print("Selected target rediscovered and scan stopped; no connection or authentication.")
        else:
            print(f"Bounded diagnostic completed; SOC candidates: {candidate_count}; power candidate frames: {power_count}. Telemetry remains unverified.")
            print(power_summary(last_power))
    except (OSError, ValueError, ImportError, EOFError, getpass.GetPassWarning):
        parser.exit(1, "Private preflight failed; check local evidence, dependencies, logging configuration and identity input.\n")


def sample_main():
    main(sample=True)


if __name__ == "__main__":
    main()

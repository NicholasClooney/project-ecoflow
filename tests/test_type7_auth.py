"""Synthetic peers, fixed source codecs, and offline CLI. No BLE or cloud calls."""

import asyncio
import getpass
import hashlib
import io
import math
import json
import os
import subprocess
import sys
import tempfile
import unittest
import warnings
from contextlib import asynccontextmanager, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

from ecoflow_ble.capture import Capture
from ecoflow_ble.type7 import NOTIFY, SERVICE, WRITE, parse_identity, session
from ecoflow_ble.type7_auth import encrypted_session, private_user_id, session_exchange, strict_packet, validate_user_id
from ecoflow_ble.upstream import load_codecs, load_session_primitives
from test_type7 import advertisement_record, unexpected, wire
from test_soc import display_frame, soc_field
from fixtures.display import message, numeric, varint


class IdentityInputTests(unittest.TestCase):
    def test_only_explicit_numeric_nondefault_account_ids_are_accepted(self):
        self.assertEqual(validate_user_id("123456789"), "123456789")
        for value in [None, "", "0", "0000", "homeassistant", "-1", "１２３", "1 2", "123\n", "1" * 33]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_user_id(value)

    def test_identity_prompt_refuses_redirected_input_and_echoing_fallback(self):
        with self.assertRaises(ValueError):
            private_user_id(isatty=lambda: False, read_secret=unexpected)
        def cannot_hide(_):
            warnings.warn("echo unavailable", getpass.GetPassWarning)
            self.fail("An echoing fallback was allowed")
        with self.assertRaises(getpass.GetPassWarning):
            private_user_id(isatty=lambda: True, read_secret=cannot_hide)
        self.assertEqual(private_user_id(isatty=lambda: True, read_secret=lambda _: "123456789"), "123456789")

    def test_wire_debug_logging_is_rejected_before_bleak_import_or_any_radio_capability(self):
        script = """
import asyncio, builtins, logging, os
from ecoflow_ble.type7 import run
mode = os.environ['TEST_DEBUG_MODE']
if mode == 'root':
    logging.getLogger().setLevel(logging.DEBUG)
elif mode == 'child':
    logging.getLogger('bleak.backends.corebluetooth.client').setLevel(logging.DEBUG)
elif mode == 'disabled_parent':
    logging.getLogger('bleak').setLevel(logging.DEBUG)
    logging.getLogger('bleak').disabled = True
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == 'bleak' or name.startswith('bleak.'):
        raise AssertionError('Bleak was imported before logging refusal')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
try:
    asyncio.run(run(None, None, None, None))
except ValueError:
    print('blocked before Bluetooth')
else:
    raise AssertionError('Unsafe logging configuration was accepted')
"""
        for mode in ["environment", "root", "child", "disabled_parent"]:
            with self.subTest(mode=mode):
                environment = dict(os.environ, TEST_DEBUG_MODE=mode)
                environment.pop("BLEAK_LOGGING", None)
                if mode == "environment":
                    environment["BLEAK_LOGGING"] = "1"
                result = subprocess.run([sys.executable, "-c", script], env=environment,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "blocked before Bluetooth")


@unittest.skipUnless(os.environ.get("ECOFLOW_TEST_UPSTREAM"), "optional pinned checkout not supplied")
class SessionProtocolTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self, scenario="status_only"):
        codecs = load_codecs(os.environ["ECOFLOW_TEST_UPSTREAM"])
        initial = codecs.encryption(b"i" * 16, b"v" * 16)
        srand, seed = b"r" * 16, b"\x01\x01"
        session_key = hashlib.md5(b"table-fixture-16!" + srand).digest()
        active = codecs.encryption(session_key, initial.iv)
        queue, writes, records = asyncio.Queue(), [], []
        hooks = SimpleNamespace(before_status=b"", before_auth=b"", auth_chunks=None)
        user_id, serial = "123456789", b"P511SYNTHETI0000"
        token = hashlib.md5(user_id.encode() + serial).hexdigest().upper().encode()

        async def derive(actual_seed, actual_srand):
            self.assertEqual((actual_seed, actual_srand), (seed, srand))
            return session_key
        codecs.derive = derive

        async def encrypted_reply(command, payload, *, src=0x35, dst=0x21, dsrc=1, ddst=1):
            packet = codecs.Packet(src, dst, 0x35, command, payload, dsrc, ddst, 3)
            return await codecs.assembler(active).encode(packet)

        async def write(raw):
            # Independently inspect every wire write, including encrypted commands.
            self.assertEqual(raw[:2], b"\x5a\x5a")
            self.assertEqual(codecs.crc16(raw[:-2]), int.from_bytes(raw[-2:], "little"))
            if len(writes) == 0:
                self.assertEqual(raw, wire(b"\x01\x00" + b"p" * 40))
                writes.append("public_key")
                if scenario == "public_silent":
                    return
                reply = b"\x01\x00\x00" + b"d" * 40
                if scenario == "bad_public":
                    reply = b"\x01\x01\x00" + b"d" * 40
                queue.put_nowait(wire(reply))
            elif len(writes) == 1:
                self.assertEqual(raw, wire(b"\x02"))
                writes.append("key_info")
                if scenario == "key_silent":
                    return
                info = srand + seed
                if scenario == "bad_key_plaintext":
                    info += b"changed"
                encrypted = await initial.encrypt(info)
                if scenario == "bad_key_ciphertext":
                    encrypted = encrypted[:-1]
                reply = wire(b"\x02" + encrypted)
                # Real notification boundaries need not match envelopes.
                queue.put_nowait(reply[:9])
                queue.put_nowait(reply[9:])
            else:
                self.assertEqual(raw[2:4], b"\x10\x01")
                packet = strict_packet(await active.decrypt(raw[6:-2]), codecs)
                self.assertIsNotNone(packet)
                self.assertEqual((packet.src, packet.dst, packet.dsrc, packet.ddst, packet.cmd_set, packet.version),
                                 (0x21, 0x35, 1, 1, 0x35, 3))
                if len(writes) == 2:
                    self.assertEqual((packet.cmd_id, packet.payload), (0x89, b""))
                    writes.append("auth_status")
                    status = b"\x01\x00" if scenario != "unknown_status" else b"\x02\x00"
                    reply = await encrypted_reply(0x89, status, src=2 if scenario == "wrong_route" else 0x35)
                    if scenario == "corrupt_status":
                        reply = reply[:-2] + bytes([reply[-2] ^ 1, reply[-1]])
                    if scenario == "stale_auth_then_rejected":
                        reply += await encrypted_reply(0x86, b"\x00")
                    queue.put_nowait(hooks.before_status + reply)
                elif len(writes) == 3:
                    self.assertEqual((packet.cmd_id, packet.payload), (0x86, token))
                    writes.append("owned_account_auth")
                    if scenario == "auth_silent":
                        return
                    if scenario == "data_instead_of_auth":
                        data = codecs.Packet(2, 0x21, 0xFE, 0x15, b"unknown data", 1, 1, 3)
                        queue.put_nowait(await codecs.assembler(active).encode(data))
                    else:
                        rejected = scenario in ("rejected", "stale_auth_then_rejected")
                        reply = await encrypted_reply(0x86, b"\x06" if rejected else b"\x00")
                        if hooks.auth_chunks is not None:
                            queue.put_nowait(hooks.before_auth + reply + hooks.auth_chunks[0])
                            for chunk in hooks.auth_chunks[1:]:
                                queue.put_nowait(chunk)
                            return
                        queue.put_nowait(reply)
                        if scenario == "late_rejection":
                            queue.put_nowait(await encrypted_reply(0x86, b"\x06"))
                        data = codecs.Packet(2, 0x21, 0xFE, 0x15, b"unknown data", 1, 1, 3)
                        queue.put_nowait(await codecs.assembler(active).encode(data))
                else:
                    self.fail("Outbound write beyond fixed whitelist")

        def peer(public):
            self.assertEqual(public, b"d" * 40)
            return initial

        return SimpleNamespace(codecs=codecs, writes=writes, records=records, user_id=user_id,
                               serial=serial, token=token, srand=srand, key=session_key,
                               write=write, receive=queue.get, queue=queue,
                               hooks=hooks, encrypted_reply=encrypted_reply,
                               encrypt_packet=codecs.assembler(active).encode,
                               encrypt_raw=lambda raw: codecs.assembler(active).encode(SimpleNamespace(to_bytes=lambda: raw)),
                               emit=lambda event, **kw: records.append(dict(event=event, **kw)),
                               generate=lambda: (b"p" * 40, peer))

    async def operation(self, f, *, authenticate=False):
        return await encrypted_session(codecs=f.codecs, serial=f.serial, write=f.write, receive=f.receive,
                                       emit=f.emit, generate=f.generate,
                                       user_id=f.user_id if authenticate else None, listen_seconds=0,
                                       now=lambda: "2026-12-04T16:00:00.123Z")

    async def test_board_diagnostics_are_opt_in_authenticated_and_exclude_auth_in_same_batch(self):
        for authenticate, diagnostics in [(False, True), (True, False), (True, True)]:
            f = self.fixture()
            marker = b"PRIVATE-SERIAL-AND-KEY"
            raw = display_frame(f.codecs, numeric(3, 1) + message(392, marker))
            ciphertext = await f.encrypt_raw(raw)
            auth_again = await f.encrypted_reply(0x86, b"\x00")
            f.hooks.before_status = ciphertext
            f.hooks.before_auth = ciphertext
            # Same batch, a genuine auth frame, then a split subsequent frame.
            f.hooks.auth_chunks = [ciphertext + auth_again + ciphertext[:9], ciphertext[9:]]
            await encrypted_session(codecs=f.codecs, serial=f.serial, write=f.write, receive=f.receive,
                emit=f.emit, generate=f.generate, user_id=f.user_id if authenticate else None,
                listen_seconds=0, telemetry_diagnostics=diagnostics)
            rows = [row for row in f.records if row['event'] == 'board_diagnostic']
            if authenticate:
                success = next(row for row in f.records if row.get('status') == 'owned_account_authenticated')
                self.assertEqual('frame_received_at' in success, diagnostics)
            if not authenticate or not diagnostics:
                self.assertEqual(rows, [])
                continue
            self.assertEqual(len(rows), 2)
            boundary = next(i for i, row in enumerate(f.records)
                            if row.get('status') == 'owned_account_authenticated')
            self.assertTrue(all(i > boundary for i, row in enumerate(f.records)
                                if row['event'] == 'board_diagnostic'))
            self.assertTrue(all(row['observation']['recordable'] for row in rows))
            text = json.dumps(rows)
            for secret in [marker.decode(), marker.hex(), f.token.decode(), f.serial.decode(), f.user_id]:
                self.assertNotIn(secret, text)

    async def test_diagnostic_invalid_and_unknown_frames_are_statistics_only_after_auth(self):
        f = self.fixture()
        valid = display_frame(f.codecs, numeric(3, 1))
        invalid = valid[:-1] + bytes([valid[-1] ^ 1])
        unknown = display_frame(f.codecs, message(392, b"PRIVATE"),
                                route=bytes.fromhex('02210100fe16'))
        f.hooks.auth_chunks = [await f.encrypt_raw(invalid) + await f.encrypt_raw(unknown)]
        await encrypted_session(codecs=f.codecs, serial=f.serial, write=f.write, receive=f.receive,
            emit=f.emit, generate=f.generate, user_id=f.user_id, listen_seconds=0,
            telemetry_diagnostics=True)
        rows = [row['observation'] for row in f.records if row['event'] == 'board_diagnostic']
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row['parse_failure'] and not row['recordable'] for row in rows))
        self.assertEqual([row['recognized_route'] for row in rows], [False, False])
        self.assertEqual([row['route'] for row in rows], ['unavailable', '02:21:01:00:FE:16'])
        self.assertTrue(all(row['retained_fields'] == [] for row in rows))
        self.assertNotIn(b"PRIVATE".hex(), json.dumps(rows))

    async def test_rejected_owned_identity_never_emits_diagnostics(self):
        f = self.fixture('rejected')
        f.hooks.before_auth = await f.encrypt_raw(display_frame(f.codecs, numeric(3, 1)))
        with self.assertRaises(PermissionError):
            await encrypted_session(codecs=f.codecs, serial=f.serial, write=f.write, receive=f.receive,
                emit=f.emit, generate=f.generate, user_id=f.user_id, listen_seconds=0,
                telemetry_diagnostics=True)
        self.assertFalse(any(row['event'] == 'board_diagnostic' for row in f.records))

    async def test_battery_is_authenticated_typed_timestamped_and_never_carried_forward(self):
        for authenticate in [False, True]:
            f = self.fixture()
            raw = display_frame(f.codecs, numeric(158, -12.5) + varint(282 << 3) + b"\x00")
            ciphertext = await f.encrypt_raw(raw)
            f.hooks.before_status = ciphertext
            f.hooks.before_auth = ciphertext
            f.hooks.auth_chunks = [ciphertext, await f.encrypt_raw(display_frame(f.codecs, numeric(3, 1)))]
            await self.operation(f, authenticate=authenticate)
            rows = [row for row in f.records if row["event"] == "battery_candidate"]
            if not authenticate:
                self.assertEqual(rows, [])
                continue
            self.assertEqual(len(rows), 2)
            self.assertEqual([item["value"] for item in rows[0]["readings"]], [-12.5, 0])
            self.assertEqual(rows[0]["presence"], dict(pow_get_bms=True, bms_chg_dsg_state=False,
                                                     cms_chg_dsg_state=True, cms_max_chg_soc=False,
                                                     cms_batt_temp=False, bms_min_cell_temp=False,
                                                     bms_max_cell_temp=False, bms_min_mos_temp=False,
                                                     bms_max_mos_temp=False))
            self.assertEqual(rows[1]["readings"], [])
            self.assertFalse(any(rows[1]["presence"].values()))
            self.assertEqual([row["frame_sequence"] for row in rows], [0, 1])
            self.assertEqual(rows[0]["frame_timestamp_utc"], "2026-12-04T16:00:00.123Z")
            self.assertTrue(all(row["authenticated"] and not row["verified"] for row in rows))

    async def test_each_handshake_gets_a_fresh_budget_and_sampling_gets_its_full_window(self):
        f = self.fixture()
        clock = 0
        windows = []

        class Deadline:
            async def __aenter__(self):
                self.started = clock
                self.deadline = asyncio.timeout(0 if len(windows) == 5 else None)
                await self.deadline.__aenter__()

            async def __aexit__(self, *args):
                if len(windows) < 5:
                    self_test.assertLessEqual(clock - self.started, windows[-1])
                return await self.deadline.__aexit__(*args)

            def expired(self):
                return self.deadline.expired()

        self_test = self
        def timeout(seconds):
            windows.append(seconds)
            return Deadline()

        async def delayed_write(raw):
            nonlocal clock
            clock += 29  # Virtual elapsed time; no real sleeps or radio.
            await f.write(raw)

        result = await encrypted_session(codecs=f.codecs, serial=f.serial, write=delayed_write,
            receive=f.receive, emit=f.emit, generate=f.generate, user_id=f.user_id,
            phase_seconds=30, listen_seconds=20, phase_timeout=timeout)
        self.assertEqual(clock, 116)
        self.assertEqual(windows, [30, 30, 30, 30, 20])
        self.assertEqual(result["status"], "authenticated_capture_only")
        self.assertEqual([r["phase"] for r in f.records if r.get("event") == "phase" and r["status"] == "completed"],
                         ["public_key", "key_info", "auth_status", "owned_account_auth", "receive_only"])

    async def test_silent_handshake_reports_its_own_stage_and_never_sends_the_next_write(self):
        for scenario, stage, writes in [("public_silent", "public_key", 1), ("key_silent", "key_info", 2),
                                        ("wrong_route", "auth_status", 3), ("auth_silent", "owned_account_auth", 4)]:
            with self.subTest(stage=stage):
                f = self.fixture(scenario)
                with self.assertRaises(TimeoutError):
                    await encrypted_session(codecs=f.codecs, serial=f.serial, write=f.write,
                        receive=f.receive, emit=f.emit, generate=f.generate, user_id=f.user_id,
                        phase_timeout=lambda _: asyncio.timeout_at(asyncio.get_running_loop().time() - 1))
                self.assertEqual(len(f.writes), writes)
                failed = [r["phase"] for r in f.records if r.get("event") == "phase" and r["status"] == "failed"]
                self.assertEqual(failed, [stage])
                self.assertFalse(any(r.get("authenticated") for r in f.records))

    async def test_no_identity_path_sends_exactly_three_whitelisted_requests_and_stops_unauthenticated(self):
        f = self.fixture()
        result = await self.operation(f)
        self.assertEqual(f.writes, ["public_key", "key_info", "auth_status"])
        self.assertEqual(result, dict(status="auth_status_only", authenticated=False))
        self.assertFalse(any(row.get("authenticated") for row in f.records))

    async def test_owned_identity_sends_one_uppercase_auth_packet_then_receives_without_writing(self):
        f = self.fixture("authenticated")
        result = await self.operation(f, authenticate=True)
        self.assertEqual(f.writes, ["public_key", "key_info", "auth_status", "owned_account_auth"])
        self.assertEqual(result, dict(status="authenticated_capture_only", authenticated=True, soc_candidates=0, power_candidates=0))
        self.assertFalse(any(row["event"] == "board_diagnostic" for row in f.records))
        candidates = [r for r in f.records if r.get("candidate_p521_command")]
        self.assertTrue(candidates)
        self.assertTrue(all(not r["fields_verified"] and not r["app_verified"] for r in candidates))
        text = json.dumps(f.records)
        for secret in [f.user_id, f.token.decode(), f.token.hex(), f.srand.hex(), f.key.hex(), (b"v" * 16).hex()]:
            self.assertNotIn(secret, text)
        self.assertTrue(all(not r.get("hex") for r in f.records if r["event"] == "auth_frame"))

    async def test_soc_is_only_recorded_after_success_and_never_persists_other_decrypted_fields(self):
        for authenticate in [False, True]:
            for split in [None, 1, 6, 17, -1]:
                with self.subTest(authenticate=authenticate, split=split), tempfile.TemporaryDirectory() as directory:
                    f = self.fixture()
                    marker = b"private-content"
                    # A length-delimited unrelated field is skipped, never emitted.
                    raw = display_frame(f.codecs, soc_field(88) + b"\x0a\x0f" + marker)
                    wire_data = await f.encrypt_raw(raw)
                    f.hooks.before_status = wire_data
                    f.hooks.before_auth = wire_data
                    f.hooks.auth_chunks = [wire_data] if split is None else [wire_data[:split], wire_data[split:]]
                    path = Path(directory) / "capture.jsonl"
                    with Capture(path) as capture:
                        f.emit = capture.emit
                        result = await self.operation(f, authenticate=authenticate)
                    text = path.read_text()
                    rows = [json.loads(line) for line in text.splitlines()]
                    candidates = [row for row in rows if row["event"] == "soc_candidate"]
                    self.assertEqual(len(candidates), int(authenticate))
                    if authenticate:
                        candidate = candidates[0]
                        self.assertEqual((candidate["field"], candidate["value"]), ("cms_batt_soc", 88.0))
                        self.assertEqual(candidate["status"], "candidate")
                        self.assertFalse(candidate["verified"])
                        self.assertFalse(candidate["app_verified"])
                        self.assertTrue(candidate["timestamp_utc"].endswith("Z"))
                        auth_index = next(i for i, row in enumerate(rows) if row.get("status") == "owned_account_authenticated")
                        self.assertGreater(rows.index(candidate), auth_index)
                        self.assertEqual(result["soc_candidates"], 1)
                    self.assertNotIn(marker.decode(), text)
                    self.assertNotIn(marker.hex(), text)
                    self.assertNotIn(raw.hex(), text)
                    self.assertNotIn("hex", text)
                    self.assertEqual(len(f.writes), 4 if authenticate else 3)

    async def test_power_frames_obey_auth_boundary_and_keep_same_frame_soc_time_and_missing_values(self):
        for authenticate in [False, True]:
            for split in [None, 1, 6, 17, -1]:
                with self.subTest(authenticate=authenticate, split=split), tempfile.TemporaryDirectory() as directory:
                    f = self.fixture()
                    marker = b"private-port-content"
                    payload = (soc_field(88) + numeric(3, 52.25) + numeric(4, -0.0)
                               + message(856, numeric(1, -14.25) + numeric(2, -20.5)
                                         + message(999, marker)) + message(999, marker))
                    raw = display_frame(f.codecs, payload)
                    data = await f.encrypt_raw(raw)
                    # Three pre-auth copies must not appear as candidates.
                    f.hooks.before_status = data
                    f.hooks.before_auth = data + data
                    # A later frame contains only one explicit zero; never carry values forward.
                    second = await f.encrypt_raw(display_frame(f.codecs, message(852, numeric(3, 0))))
                    chunks = [data] if split is None else [data[:split], data[split:]]
                    f.hooks.auth_chunks = chunks + [second]
                    path = Path(directory) / "capture.jsonl"
                    with Capture(path) as capture:
                        f.emit = capture.emit
                        result = await self.operation(f, authenticate=authenticate)
                    text = path.read_text()
                    rows = [json.loads(line) for line in text.splitlines()]
                    powers = [row for row in rows if row['event'] == 'power_candidate']
                    self.assertEqual(len(powers), 2 if authenticate else 0)
                    if authenticate:
                        soc = next(row for row in rows if row['event'] == 'soc_candidate')
                        first = powers[0]
                        self.assertEqual(first['frame_sequence'], 0)
                        self.assertEqual(powers[1]['frame_sequence'], 1)
                        for key in ['frame_sequence', 'frame_timestamp_utc', 'device_sequence']:
                            self.assertEqual(first[key], soc[key])
                        self.assertEqual(first['device_sequence'], 0x056A)
                        self.assertEqual(first['frame_timestamp_utc'], '2026-12-04T16:00:00.123Z')
                        self.assertEqual(first['evidence_model'], 'P521')
                        self.assertEqual(first['p511_mapping'], 'unverified')
                        self.assertFalse(first['verified'])
                        self.assertFalse(first['app_verified'])
                        self.assertEqual(len(first['readings']), 4)
                        self.assertEqual(math.copysign(1, first['readings'][1]['value']), -1)
                        self.assertEqual(powers[1]['readings'], [dict(port='C1', field='usb_amp',
                                         field_number=852, subfield_number=3, value=0.0, unit='A')])
                        self.assertEqual(result['power_candidates'], 2)
                    for secret in [marker.decode(), marker.hex(), raw.hex(), f.user_id, f.token.decode()]:
                        self.assertNotIn(secret, text)
                    self.assertEqual(len(f.writes), 4 if authenticate else 3)

    async def test_rejected_auth_or_invalid_power_never_emits_power_and_storage_failure_stops(self):
        for scenario in ['rejected', 'authenticated']:
            f = self.fixture(scenario)
            payload = numeric(3, 10)
            if scenario == 'authenticated':
                payload += message(852, numeric(1, float('nan')))
            f.hooks.auth_chunks = [await f.encrypt_raw(display_frame(f.codecs, payload))]
            if scenario == 'rejected':
                with self.assertRaises(PermissionError):
                    await self.operation(f, authenticate=True)
            else:
                self.assertEqual((await self.operation(f, authenticate=True))['power_candidates'], 0)
            self.assertFalse(any(row['event'] == 'power_candidate' for row in f.records))
            self.assertEqual(len(f.writes), 4)
        f = self.fixture()
        f.hooks.auth_chunks = [await f.encrypt_raw(display_frame(f.codecs, numeric(3, 10)))]
        def failed_capture(event, **fields):
            if event == 'power_candidate':
                raise OSError('storage unavailable')
        f.emit = failed_capture
        with self.assertRaisesRegex(OSError, 'storage unavailable'):
            await self.operation(f, authenticate=True)
        self.assertEqual(len(f.writes), 4)

    async def test_rejected_identity_never_exposes_a_following_soc_candidate(self):
        f = self.fixture("rejected")
        f.hooks.auth_chunks = [await f.encrypt_raw(display_frame(f.codecs, soc_field(88)))]
        with self.assertRaises(PermissionError):
            await self.operation(f, authenticate=True)
        self.assertFalse(any(row["event"] == "soc_candidate" for row in f.records))
        self.assertEqual(len(f.writes), 4)

    async def test_private_capture_never_persists_unknown_plaintext_before_or_after_authentication(self):
        marker = b"unreviewed-private-payload-marker"
        for authenticate in [False, True]:
            with self.subTest(authenticate=authenticate), tempfile.TemporaryDirectory() as directory:
                f = self.fixture()
                packet = f.codecs.Packet(2, 0x21, 0xFE, 0x15, marker, 1, 1, 3)
                ciphertext = await f.encrypt_packet(packet)
                f.hooks.before_status = ciphertext
                f.hooks.auth_chunks = [ciphertext]
                path = Path(directory) / "capture.jsonl"
                with Capture(path) as capture:
                    f.emit = capture.emit
                    async def receive():
                        raw = await f.queue.get()
                        capture.emit("raw", hex=raw.hex())
                        return raw
                    f.receive = receive
                    result = await self.operation(f, authenticate=authenticate)
                text = path.read_text()
                self.assertNotIn(marker.decode(), text)
                self.assertNotIn(marker.hex(), text)
                self.assertNotIn(packet.to_bytes().hex(), text)
                records = [json.loads(line) for line in text.splitlines()]
                unknown = [r for r in records if r.get("candidate_p521_command")]
                self.assertEqual(len(unknown), 2 if authenticate else 1)
                self.assertTrue(all(not r["plaintext_saved"] and r["bytes"] == len(marker) for r in unknown))
                self.assertTrue(all("hex" not in r for r in records if r["event"] != "raw"))
                self.assertTrue(any(ciphertext.hex() in r["hex"] for r in records if r["event"] == "raw"))
                self.assertEqual(len(f.writes), 4 if authenticate else 3)
                self.assertEqual(result["authenticated"], authenticate)

    async def test_auth_reply_and_successor_frames_survive_coalescing_and_split_boundaries(self):
        for split in [None, 1, 2, 5, 6, 7, 17, -1]:
            with self.subTest(split=split):
                f = self.fixture()
                packet = f.codecs.Packet(2, 0x21, 0xFE, 0x15, b"unreviewed data", 1, 1, 3)
                following = await f.encrypt_packet(packet)
                f.hooks.auth_chunks = [following] if split is None else [following[:split], following[split:]]
                result = await self.operation(f, authenticate=True)
                self.assertTrue(result["authenticated"])
                self.assertEqual(len([r for r in f.records if r.get("candidate_p521_command")]), 1)
                self.assertEqual(len(f.writes), 4)

    async def test_rejection_spanning_auth_transition_is_processed_and_requires_the_full_route(self):
        for split in [None, 1, 5, 17, -1]:
            with self.subTest(split=split):
                f = self.fixture()
                rejection = await f.encrypted_reply(0x86, b"\x06")
                f.hooks.auth_chunks = [rejection] if split is None else [rejection[:split], rejection[split:]]
                with self.assertRaises((PermissionError, ValueError)):
                    await self.operation(f, authenticate=True)
                self.assertEqual(len(f.writes), 4)
        for field in ["src", "dst", "dsrc", "ddst"]:
            with self.subTest(field=field):
                f = self.fixture()
                unrelated = await f.encrypted_reply(0x86, b"\x06", **{field: 3})
                # Arrives after the successful auth response, during receive-only.
                f.hooks.auth_chunks = [b"", unrelated]
                result = await self.operation(f, authenticate=True)
                self.assertTrue(result["authenticated"])
                self.assertEqual(len(f.writes), 4)

    async def test_unreviewed_handshake_and_status_layouts_stop_before_later_writes(self):
        for scenario, count in [("bad_public", 1), ("bad_key_ciphertext", 2),
                                ("bad_key_plaintext", 2), ("unknown_status", 3)]:
            with self.subTest(scenario=scenario):
                f = self.fixture(scenario)
                with self.assertRaises(ValueError):
                    await self.operation(f, authenticate=True)
                self.assertEqual(len(f.writes), count)

    async def test_unknown_account_status_fails_auth_status_phase_after_three_writes(self):
        for authenticate in [True, False]:
            with self.subTest(authenticate=authenticate):
                f = self.fixture("unknown_status")
                if authenticate:
                    with self.assertRaises(ValueError):
                        await self.operation(f, authenticate=True)
                else:
                    result = await self.operation(f, authenticate=False)
                    self.assertEqual(result["status"], "auth_status_only")
                self.assertEqual(f.writes, ["public_key", "key_info", "auth_status"])
                phases = [r for r in f.records if r["event"] == "phase" and r["phase"] == "auth_status"]
                self.assertEqual(phases[-1]["status"], "failed" if authenticate else "completed")
                if authenticate:
                    self.assertEqual(phases[-1]["error_type"], "ValueError")
                self.assertFalse(any(r.get("authenticated") for r in f.records))

    async def test_rejected_identity_stops_without_retry_and_no_other_data_confirms_auth(self):
        for scenario in ["rejected", "stale_auth_then_rejected", "late_rejection"]:
            with self.subTest(scenario=scenario):
                f = self.fixture(scenario)
                with self.assertRaises(PermissionError):
                    await self.operation(f, authenticate=True)
                self.assertEqual(len(f.writes), 4)
                if scenario != "late_rejection":
                    self.assertFalse(any(r.get("authenticated") for r in f.records))
        for scenario, count in [("data_instead_of_auth", 4), ("auth_silent", 4),
                                ("wrong_route", 3), ("corrupt_status", 3),
                                ("public_silent", 1), ("key_silent", 2)]:
            with self.subTest(scenario=scenario):
                f = self.fixture(scenario)
                with self.assertRaises(TimeoutError):
                    async with asyncio.timeout(0):
                        await self.operation(f, authenticate=True)
                self.assertEqual(len(f.writes), count)
                self.assertFalse(any(r.get("authenticated") for r in f.records))

    async def test_invalid_identity_is_rejected_before_first_write(self):
        f = self.fixture()
        with self.assertRaises(ValueError):
            await encrypted_session(codecs=f.codecs, serial=f.serial, write=unexpected,
                                    receive=unexpected, emit=f.emit, user_id="homeassistant")

    async def test_external_derivation_loads_without_upstream_lifecycle_or_persisting_table(self):
        before = set(sys.modules)
        primitives = load_session_primitives(os.environ["ECOFLOW_TEST_UPSTREAM"])
        key = await primitives.derive(b"\x01\x01", b"r" * 16)
        self.assertEqual(len(key), 16)
        self.assertFalse(any("keydata" in name or "connection" in name or "homeassistant" in name
                             for name in set(sys.modules) - before))
        for seed, srand in [(b"", b"r" * 16), (b"12", b"r")]:
            with self.assertRaises(ValueError):
                await primitives.derive(seed, srand)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "custom_components" / "ef_ble" / "eflib"
            root.mkdir(parents=True)
            (root / "connection.py").write_text("raise RuntimeError('must not run')")
            with self.assertRaises(ValueError):
                load_session_primitives(directory)

    async def test_real_ephemeral_peers_derive_matching_encryption_without_logging_secrets(self):
        codecs = load_codecs(os.environ["ECOFLOW_TEST_UPSTREAM"])
        first, accept_first = session_exchange(codecs)
        second, accept_second = session_exchange(codecs)
        left, right = accept_first(second), accept_second(first)
        self.assertEqual(await right.decrypt(await left.encrypt(b"synthetic message")), b"synthetic message")
        with self.assertRaises(Exception):
            accept_first(b"\x00" * 40)

    async def test_full_session_saves_wire_and_reports_status_only_after_cleanup(self):
        f = self.fixture()
        record, closed, callbacks = advertisement_record(), [], []
        async def discover(_):
            return object(), record
        async def subscribe(_, callback):
            callbacks.append(callback)
            callback(None, wire(b"\x01\x00\x00" + b"old!" * 10))
        async def write(_, raw, **kwargs):
            await f.write(raw)
            while not f.queue.empty():
                callbacks[0](None, f.queue.get_nowait())
        @asynccontextmanager
        async def open_client(_, disconnected):
            yield SimpleNamespace(services=[SimpleNamespace(uuid=SERVICE, handle=1, description="", characteristics=[
                SimpleNamespace(uuid=WRITE, handle=2, description="", properties=["write"], descriptors=[]),
                SimpleNamespace(uuid=NOTIFY, handle=3, description="", properties=["notify"], descriptors=[])])],
                start_notify=subscribe, write_gatt_char=write)
            disconnected(None)
            closed.append(True)
        async def driver(**kwargs):
            return await encrypted_session(codecs=f.codecs, serial=f.serial, generate=f.generate, **kwargs)
        def emit(event, **fields):
            if event == "session_end":
                self.assertEqual(closed, [True])
            f.emit(event, **fields)
        await session(parse_identity(record), SimpleNamespace(emit=emit), discover=discover,
                      open_client=open_client, codecs=f.codecs, generate=unexpected,
                      timeout=lambda: asyncio.timeout(1), driver=driver, write_limit=3)
        self.assertEqual(len(f.writes), 3)
        self.assertEqual(f.records[-1]["status"], "auth_status_only")
        self.assertFalse(f.records[-1]["authenticated"])
        self.assertFalse(f.records[-1]["app_verified"])
        raw = [row for row in f.records if row["event"] == "raw"]
        self.assertFalse(raw[0]["response_eligible"])
        self.assertEqual(len(raw), 5)  # old public + new public + split key-info + status

    async def test_default_cli_never_imports_bleak_or_prompts_even_when_authentication_flag_is_present(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / "evidence.jsonl"
            evidence.write_text(json.dumps(advertisement_record()) + "\n")
            script = """
import builtins, getpass, sys
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == 'bleak' or name.startswith('bleak.'):
        raise AssertionError('Bluetooth import in offline mode')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
def no_prompt(*args, **kwargs):
    raise AssertionError('Identity prompt in offline mode')
getpass.getpass = no_prompt
from ecoflow_ble.type7_auth import main
main()
"""
            result = subprocess.run([sys.executable, "-c", script, "--device", "SELECTED-ID",
                                     "--evidence", str(evidence), "--upstream", os.environ["ECOFLOW_TEST_UPSTREAM"],
                                     "--authenticate-owned-account"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Offline", result.stdout)
            self.assertNotIn("SYNTHETI", result.stdout + result.stderr)
            self.assertNotIn("SELECTED-ID", result.stdout + result.stderr)

    def test_normal_cli_entry_records_power_and_reports_empty_capture_without_extra_writes(self):
        from ecoflow_ble import type7_auth
        for has_power in [False, True]:
            with self.subTest(has_power=has_power), tempfile.TemporaryDirectory() as directory:
                f = self.fixture()
                evidence = Path(directory) / 'scan.jsonl'
                evidence.write_text(json.dumps(advertisement_record()) + '\n')
                output = Path(directory) / 'capture.jsonl'
                async def offline_run(args, expected, codecs, recorder, *, driver, write_limit, mode, driver_owns_timeout, prepare):
                    self.assertTrue(driver_owns_timeout)
                    self.assertEqual(write_limit, 4)
                    prepare()
                    if has_power:
                        raw = display_frame(f.codecs, soc_field(88) + numeric(3, 52.25) + message(852, numeric(1, -0.0)))
                        f.hooks.auth_chunks = [await f.encrypt_raw(raw)]
                    result = await driver(write=f.write, receive=f.receive, emit=recorder.emit, generate=f.generate)
                    recorder.emit('session_end', **result, telemetry_available=False, app_verified=False)
                # Replace only the composition root's radio and private-input capabilities.
                # Actual main, parsing, crypto, authentication, Capture and stdout still run.
                original_run, original_prompt, original_load, original_argv = (
                    type7_auth.run, type7_auth.private_user_id, type7_auth.load_session_primitives, sys.argv)
                type7_auth.run = offline_run
                type7_auth.private_user_id = lambda: f.user_id
                type7_auth.load_session_primitives = lambda _: f.codecs
                sys.argv = ['ecoflow-type7-session', '--device', 'SELECTED-ID', '--evidence', str(evidence),
                            '--upstream', os.environ['ECOFLOW_TEST_UPSTREAM'], '--execute-session',
                            '--authenticate-owned-account', '--listen-seconds', '0.000001', '--output', str(output)]
                terminal = io.StringIO()
                try:
                    with redirect_stdout(terminal):
                        type7_auth.main()
                finally:
                    type7_auth.run, type7_auth.private_user_id, type7_auth.load_session_primitives, sys.argv = (
                        original_run, original_prompt, original_load, original_argv)
                self.assertIn(f'power candidate frames: {int(has_power)}', terminal.getvalue())
                self.assertIn(f'SOC candidates: {int(has_power)}', terminal.getvalue())
                if has_power:
                    self.assertIn('P521 candidate/unverified total.pow_in_sum_w=52.25W C1.usb_pow=-0.0W', terminal.getvalue())
                rows = [json.loads(line) for line in output.read_text().splitlines()]
                self.assertEqual(len([r for r in rows if r['event'] == 'power_candidate']), int(has_power))
                self.assertFalse(rows[-1]['app_verified'])
                self.assertFalse(rows[-1]['telemetry_available'])
                self.assertEqual(len(f.writes), 4)

    def test_discovery_cli_never_prompts_or_enters_the_session_driver(self):
        from ecoflow_ble import type7_auth
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / "scan.jsonl"
            evidence.write_text(json.dumps(advertisement_record()) + "\n")
            output = Path(directory) / "capture.jsonl"
            async def discover(args, expected, recorder):
                recorder.emit("session_end", status="target_discovered", authenticated=False)
            original = type7_auth.run_discovery, type7_auth.run, type7_auth.private_user_id, sys.argv
            type7_auth.run_discovery, type7_auth.run, type7_auth.private_user_id = discover, unexpected, unexpected
            sys.argv = ["ecoflow-type7-session", "--device", "SELECTED-ID", "--evidence", str(evidence),
                        "--upstream", os.environ["ECOFLOW_TEST_UPSTREAM"], "--execute-discovery", "--output", str(output)]
            terminal = io.StringIO()
            try:
                with redirect_stdout(terminal):
                    type7_auth.main()
            finally:
                type7_auth.run_discovery, type7_auth.run, type7_auth.private_user_id, sys.argv = original
            self.assertIn("no connection or authentication", terminal.getvalue())
            self.assertEqual(json.loads(output.read_text())["status"], "target_discovered")

    def test_sample_entry_uses_twenty_seconds_four_writes_and_summarizes_only_the_last_frame(self):
        from ecoflow_ble import type7_auth
        from test_sample import project
        with project() as root:
            f = self.fixture()
            (root / "captures").mkdir()
            evidence = root / "captures" / "scan.jsonl"
            evidence.write_text(json.dumps(advertisement_record()) + "\n")
            async def offline_run(args, expected, codecs, recorder, *, driver, write_limit, mode,
                                  driver_owns_timeout, prepare):
                self.assertEqual((args.timeout, args.listen_seconds, write_limit), (30, 20, 4))
                self.assertTrue(driver_owns_timeout)
                prepare()  # The radio boundary calls this after confirmed scan stop.
                first = display_frame(f.codecs, numeric(3, 100) + numeric(4, 80))
                last = display_frame(f.codecs, message(852, numeric(1, -0.0)))
                f.hooks.auth_chunks = [await f.encrypt_raw(first), await f.encrypt_raw(last)]
                # Expire only the receive-only deadline at its next loop turn.
                budgets = []
                def deadline(seconds):
                    budgets.append(seconds)
                    return asyncio.timeout(0 if len(budgets) == 5 else None)
                result = await driver(write=f.write, receive=f.receive, emit=recorder.emit,
                                      generate=f.generate, phase_timeout=deadline)
                self.assertEqual(budgets, [30, 30, 30, 30, 20])
                recorder.emit("session_end", **result, telemetry_available=False, app_verified=False)
            original = type7_auth.run, type7_auth.private_user_id, type7_auth.load_session_primitives, sys.argv
            type7_auth.run = offline_run
            type7_auth.private_user_id = lambda: f.user_id
            type7_auth.load_session_primitives = lambda _: f.codecs
            sys.argv = ["ecoflow-sample", "--device", "SELECTED-ID", "--evidence", "captures/scan.jsonl",
                        "--upstream", os.environ["ECOFLOW_TEST_UPSTREAM"]]
            terminal = io.StringIO()
            try:
                with redirect_stdout(terminal):
                    type7_auth.sample_main()
            finally:
                type7_auth.run, type7_auth.private_user_id, type7_auth.load_session_primitives, sys.argv = original
            summary = terminal.getvalue().splitlines()[-1]
            self.assertIn("C1.usb_pow=-0.0W", summary)
            self.assertIn("total.pow_in_sum_w=unknown", summary)
            self.assertIn("total.pow_out_sum_w=unknown", summary)
            self.assertNotIn("100.0W", summary)
            self.assertEqual(len(f.writes), 4)
            outputs = list((root / "captures").glob("port-sample-*.jsonl"))
            self.assertEqual(len(outputs), 1)

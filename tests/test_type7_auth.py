"""Synthetic peers, fixed source codecs, and offline CLI. No BLE or cloud calls."""

import asyncio
import getpass
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import warnings
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

from type7 import NOTIFY, SERVICE, WRITE, parse_identity, session
from type7_auth import encrypted_session, private_user_id, session_exchange, strict_packet, validate_user_id
from upstream import load_codecs, load_session_primitives
from test_type7 import advertisement_record, unexpected, wire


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


@unittest.skipUnless(os.environ.get("ECOFLOW_TEST_UPSTREAM"), "optional pinned checkout not supplied")
class SessionProtocolTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self, scenario="status_only"):
        codecs = load_codecs(os.environ["ECOFLOW_TEST_UPSTREAM"])
        initial = codecs.encryption(b"i" * 16, b"v" * 16)
        srand, seed = b"r" * 16, b"\x01\x01"
        session_key = hashlib.md5(b"table-fixture-16!" + srand).digest()
        active = codecs.encryption(session_key, initial.iv)
        queue, writes, records = asyncio.Queue(), [], []
        user_id, serial = "123456789", b"P511SYNTHETI0000"
        token = hashlib.md5(user_id.encode() + serial).hexdigest().upper().encode()

        async def derive(actual_seed, actual_srand):
            self.assertEqual((actual_seed, actual_srand), (seed, srand))
            return session_key
        codecs.derive = derive

        async def encrypted_reply(command, payload, *, src=0x35, dst=0x21):
            packet = codecs.Packet(src, dst, 0x35, command, payload, 1, 1, 3)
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
                    queue.put_nowait(reply)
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
                        queue.put_nowait(await encrypted_reply(0x86, b"\x06" if rejected else b"\x00"))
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
                               emit=lambda event, **kw: records.append(dict(event=event, **kw)),
                               generate=lambda: (b"p" * 40, peer))

    async def operation(self, f, *, authenticate=False):
        return await encrypted_session(codecs=f.codecs, serial=f.serial, write=f.write, receive=f.receive,
                                       emit=f.emit, generate=f.generate,
                                       user_id=f.user_id if authenticate else None, listen_seconds=0)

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
        self.assertEqual(result, dict(status="authenticated_capture_only", authenticated=True))
        candidates = [r for r in f.records if r.get("candidate_p521_command")]
        self.assertTrue(candidates)
        self.assertTrue(all(not r["fields_verified"] and not r["app_verified"] for r in candidates))
        text = json.dumps(f.records)
        for secret in [f.user_id, f.token.decode(), f.token.hex(), f.srand.hex(), f.key.hex(), (b"v" * 16).hex()]:
            self.assertNotIn(secret, text)
        self.assertTrue(all(not r.get("hex") for r in f.records if r["event"] == "auth_frame"))

    async def test_unreviewed_handshake_and_status_layouts_stop_before_later_writes(self):
        for scenario, count in [("bad_public", 1), ("bad_key_ciphertext", 2),
                                ("bad_key_plaintext", 2), ("unknown_status", 3)]:
            with self.subTest(scenario=scenario):
                f = self.fixture(scenario)
                with self.assertRaises(ValueError):
                    await self.operation(f, authenticate=True)
                self.assertEqual(len(f.writes), count)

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
from type7_auth import main
main()
"""
            result = subprocess.run([sys.executable, "-c", script, "--device", "SELECTED-ID",
                                     "--evidence", str(evidence), "--upstream", os.environ["ECOFLOW_TEST_UPSTREAM"],
                                     "--authenticate-owned-account"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Offline", result.stdout)
            self.assertNotIn("SYNTHETI", result.stdout + result.stderr)
            self.assertNotIn("SELECTED-ID", result.stdout + result.stderr)

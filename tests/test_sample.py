"""Stable sampler privacy, final output, and post-discovery credential timing."""

import asyncio
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace

from ecoflow_ble.capture import Capture, private_sample_paths
from ecoflow_ble.discovery import discover_selected
from ecoflow_ble.type7 import parse_identity, session
from ecoflow_ble.type7_auth import power_summary
from test_type7 import advertisement_record, unexpected
from test_discovery import delivery
from fixtures.scanner import scanner_boundary


@contextmanager
def project():
    previous = Path.cwd()
    with tempfile.TemporaryDirectory() as directory:
        os.chdir(directory)
        try:
            yield Path(directory)
        finally:
            os.chdir(previous)


class SampleStorageTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("ECOFLOW_TEST_UPSTREAM"), "optional pinned checkout not supplied")
    def test_check_entry_validates_offline_without_prompt_or_new_capture(self):
        with project() as root:
            (root / "captures").mkdir()
            evidence = root / "captures" / "scan.jsonl"
            evidence.write_text(json.dumps(advertisement_record()) + "\n")
            commands = [[str(Path(sys.executable).parent / name)] for name in
                        ["ecoflow-sample", "ecoflow-battery-sample"]]
            commands.append([sys.executable, "-m", "ecoflow_ble.battery_sample"])
            for command in commands:
                with self.subTest(command=command):
                    result = subprocess.run(command + ["--device", "SELECTED-ID", "--evidence",
                        "captures/scan.jsonl", "--upstream", os.environ["ECOFLOW_TEST_UPSTREAM"], "--check"],
                        env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
                        capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("no identity prompt, Bluetooth or account network access", result.stdout)
                    self.assertEqual(list((root / "captures").iterdir()), [evidence])

    def test_existing_evidence_and_new_output_are_private_and_never_overwritten(self):
        with project() as root:
            captures = root / "captures"
            captures.mkdir(mode=0o755)
            source = captures / "selected.jsonl"
            source.write_text("private selected evidence")
            source.chmod(0o644)
            evidence, output = private_sample_paths(source)
            self.assertEqual(stat.S_IMODE(captures.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(evidence.stat().st_mode), 0o600)
            with Capture(output) as log:
                log.emit("test", value=1)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            with self.assertRaises(FileExistsError), Capture(output):
                pass
            self.assertEqual(evidence.read_text(), "private selected evidence")

    def test_evidence_and_output_outside_captures_or_symlinks_are_refused(self):
        for scenario in ["outside_evidence", "outside_output", "linked_evidence", "linked_directory"]:
            with self.subTest(scenario=scenario), project() as root:
                captures = root / "captures"
                captures.mkdir()
                source = captures / "scan.jsonl"
                source.write_text("evidence")
                outside = root / "outside.jsonl"
                outside.write_text("outside")
                if scenario == "outside_evidence":
                    source = outside
                elif scenario == "linked_evidence":
                    source.unlink()
                    source.symlink_to(outside)
                elif scenario == "linked_directory":
                    captures.rename(root / "linked")
                    captures.symlink_to(root / "linked", target_is_directory=True)
                with self.assertRaises(ValueError):
                    private_sample_paths(source, outside if scenario == "outside_output" else None)

    def test_summary_uses_only_last_frame_and_keeps_signs_and_unknowns(self):
        summary = power_summary(dict(frame_timestamp_utc="sample UTC", frame_sequence=9, readings=[
            dict(field="pow_in_sum_w", value=15.5, unit="W"),
            dict(port="C1", field="usb_pow", value=-10.25, unit="W"),
            dict(port="C2", field="usb_pow", value=-0.0, unit="W"),
            dict(port="C3", field="usb_vol", value=5.0, unit="V"),
        ]))
        for expected in ["total.pow_in_sum_w=15.5W", "total.pow_out_sum_w=unknown", "C1.usb_pow=-10.25W",
                         "C2.usb_pow=-0.0W", "C3.usb_pow=unknown", "P521 candidate/unverified",
                         "P511 mapping and port directions unknown"]:
            self.assertIn(expected, summary)
        self.assertIn("no candidate power frame", power_summary(None))


@unittest.skipUnless(sys.platform == "darwin", "Pinned native boundary imports need macOS")
class PromptTimingTests(unittest.IsolatedAsyncioTestCase):
    async def test_credentials_follow_one_strict_discovery_and_native_stop_before_connection(self):
        for scenario in ["match", "absent", "wrong_fingerprint", "stop_unconfirmed", "prompt_cancelled"]:
            with self.subTest(scenario=scenario):
                b = scanner_boundary(deliveries=[] if scenario == "absent" else [delivery(valid=scenario != "wrong_fingerprint")],
                                     stop_stays_active=scenario == "stop_unconfirmed")
                prepared, connections = [], []
                expected = parse_identity(advertisement_record())
                def deadline(seconds):
                    if scenario == "absent" or (scenario == "stop_unconfirmed" and seconds == 5):
                        return asyncio.timeout_at(asyncio.get_running_loop().time() - 1)
                    return asyncio.timeout(seconds)
                async def discover(_):
                    return await discover_selected(expected, make_scanner=b.make_scanner, seconds=30,
                                                   emit=lambda *a, **kw: None, timeout=deadline)
                def prepare():
                    self.assertFalse(b.scanning)
                    self.assertEqual(b.manager.callbacks, {})
                    prepared.append(True)
                    if scenario == "prompt_cancelled":
                        raise EOFError()
                @asynccontextmanager
                async def connect(device, disconnected):
                    self.assertEqual(prepared, [True])
                    connections.append(device)
                    raise RuntimeError("connection reached")
                    yield
                error = {"match": RuntimeError, "absent": TimeoutError, "wrong_fingerprint": ValueError,
                         "stop_unconfirmed": TimeoutError, "prompt_cancelled": EOFError}[scenario]
                with self.assertRaises(error):
                    await session(expected, SimpleNamespace(emit=lambda *a, **kw: None), discover=discover,
                                  open_client=connect, codecs=None, generate=unexpected,
                                  timeout=lambda: asyncio.timeout(30), discovery_owns_timeout=True, prepare=prepare)
                self.assertEqual(b.starts, 1)
                self.assertEqual(bool(prepared), scenario in ["match", "prompt_cancelled"])
                self.assertEqual(bool(connections), scenario == "match")

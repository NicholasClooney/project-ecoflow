"""Exercise the documented direct script entry with an inert native boundary."""

import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

from type7 import NOTIFY, SERVICE, WRITE
from test_type7 import advertisement_record, wire
from test_discovery import delivery
from fixtures.scanner import scanner_boundary


@unittest.skipUnless(sys.platform == "darwin" and os.environ.get("ECOFLOW_TEST_UPSTREAM"),
                     "Pinned checkout and macOS native-boundary imports required")
class DirectScriptTests(unittest.TestCase):
    def test_direct_key_exchange_script_matches_its_main_identity_and_keeps_strict_fingerprint(self):
        import bleak
        import ecdsa

        for valid in [True, False]:
            with self.subTest(valid_fingerprint=valid), tempfile.TemporaryDirectory() as directory:
                boundary = scanner_boundary(deliveries=[delivery(valid=valid)])
                connections, writes = [], []
                peripheral = SimpleNamespace(value=0)
                peripheral.state = lambda: peripheral.value
                async def disconnect(_):
                    peripheral.value = 0
                manager = SimpleNamespace(disconnect=disconnect)
                services = [SimpleNamespace(uuid=SERVICE, handle=1, description="", characteristics=[
                    SimpleNamespace(uuid=WRITE, handle=2, description="", properties=["write"], descriptors=[]),
                    SimpleNamespace(uuid=NOTIFY, handle=3, description="", properties=["notify"], descriptors=[])])]
                peer = ecdsa.SigningKey.from_secret_exponent(2, curve=ecdsa.SECP160r1).verifying_key.to_string()

                def make_client(device, **kwargs):
                    self.assertFalse(boundary.scanning)
                    self.assertEqual(boundary.manager.callbacks, {})
                    connections.append(device)
                    client = SimpleNamespace(services=services,
                        _backend=SimpleNamespace(_peripheral=peripheral, _central_manager_delegate=manager))
                    async def connect():
                        peripheral.value = 2
                    async def notify(_, callback):
                        client.notify = callback
                    async def write(handle, raw, *, response):
                        self.assertEqual((handle, response), (2, True))
                        writes.append(raw)
                        client.notify(None, wire(b"\x01\x00\x00" + peer))
                    client.connect, client.start_notify, client.write_gatt_char = connect, notify, write
                    return client

                evidence, output = Path(directory) / "scan.jsonl", Path(directory) / "session.jsonl"
                evidence.write_text(json.dumps(advertisement_record()) + "\n")
                original = bleak.BleakScanner, bleak.BleakClient, sys.argv
                bleak.BleakScanner, bleak.BleakClient = boundary.make_scanner, make_client
                script = Path(__file__).resolve().parents[1] / "type7.py"
                sys.argv = [str(script), "--device", "SELECTED-ID", "--evidence", str(evidence),
                    "--upstream", os.environ["ECOFLOW_TEST_UPSTREAM"], "--execute-key-exchange", "--output", str(output)]
                try:
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        if valid:
                            namespace = runpy.run_path(str(script), run_name="__main__")
                            self.assertEqual(namespace["Identity"].__module__, "__main__")
                        else:
                            with self.assertRaises(SystemExit) as stopped:
                                runpy.run_path(str(script), run_name="__main__")
                            self.assertEqual(stopped.exception.code, 1)
                finally:
                    bleak.BleakScanner, bleak.BleakClient, sys.argv = original
                rows = [json.loads(line) for line in output.read_text().splitlines()]
                self.assertEqual((boundary.starts, boundary.stops), (1, 1))
                self.assertEqual(len(connections), int(valid))
                self.assertEqual(len(writes), int(valid))
                self.assertFalse(boundary.scanning)
                self.assertEqual(peripheral.value, 0)
                summary = next(row for row in rows if row["event"] == "discovery_summary")
                self.assertEqual(summary["identity_matched"], valid)
                self.assertEqual(rows[-1].get("status"), "preauth_only" if valid else None)
                if not valid:
                    self.assertTrue(any(row.get("phase") == "target_advertisement" and
                                        row.get("status") == "failed" for row in rows))

"""Exercise installed entries with an inert native boundary."""

from importlib.metadata import distribution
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

from ecoflow_ble.type7 import NOTIFY, SERVICE, WRITE
from test_type7 import advertisement_record, wire
from test_discovery import delivery
from fixtures.scanner import scanner_boundary


@unittest.skipUnless(sys.platform == "darwin" and os.environ.get("ECOFLOW_TEST_UPSTREAM"),
                     "Pinned checkout and macOS native-boundary imports required")
class InstalledEntryTests(unittest.TestCase):
    def test_installed_entries_keep_identity_fingerprint_and_clean_up(self):
        import bleak
        import ecdsa

        for entry, valid in [(entry, valid) for entry in ["console", "module"] for valid in [True, False]]:
            with self.subTest(entry=entry, valid_fingerprint=valid), tempfile.TemporaryDirectory() as directory:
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
                def invoke():
                    if entry == "console":
                        command = next(item for item in distribution("ecoflow-ble-probe").entry_points
                                       if item.group == "console_scripts" and item.name == "ecoflow-type7")
                        command.load()()
                    else:
                        # python -m starts before the canonical module has been imported.
                        original_module = sys.modules.pop("ecoflow_ble.type7", None)
                        try:
                            runpy.run_module("ecoflow_ble.type7", run_name="__main__", alter_sys=True)
                        finally:
                            if original_module is not None:
                                sys.modules["ecoflow_ble.type7"] = original_module
                sys.argv = ["ecoflow-type7", "--device", "SELECTED-ID", "--evidence", str(evidence),
                    "--upstream", os.environ["ECOFLOW_TEST_UPSTREAM"], "--execute-key-exchange", "--output", str(output)]
                try:
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        if valid:
                            invoke()
                        else:
                            with self.assertRaises(SystemExit) as stopped:
                                invoke()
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

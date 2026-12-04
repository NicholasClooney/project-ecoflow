"""Scan advertisements without connecting or selecting a device automatically."""

import argparse
import asyncio
import json
import sys

from capture import Capture, default_path, positive_seconds


def advertisement(device, data):
    name = data.local_name or device.name or ""
    return {"device_id": device.address, "name": name, "rssi_dbm": data.rssi,
            "service_uuids": data.service_uuids,
            "manufacturer_data": {str(k): bytes(v).hex() for k, v in data.manufacturer_data.items()},
            "service_data": {k: bytes(v).hex() for k, v in data.service_data.items()},
            "name_hint_only": name.upper().startswith("EF-") or "ECOFLOW" in name.upper() or "RAPID" in name.upper()}


async def run(args, log):
    from bleak import BleakScanner

    seen = {}
    log.emit("session_start", mode="scan", duration_s=args.seconds, service_filter=args.service_uuid)
    async with BleakScanner(service_uuids=args.service_uuid or None) as scanner:
        try:
            async with asyncio.timeout(args.seconds):
                async for device, data in scanner.advertisement_data():
                    fields = advertisement(device, data)
                    log.emit("advertisement", **fields)
                    # A later scan response may supply a name missing in the first packet.
                    if seen.get(device.address) != fields["name"]:
                        print(json.dumps(fields, sort_keys=True), flush=True)
                    seen[device.address] = fields["name"]
        except TimeoutError:
            pass
    log.emit("session_end", status="scan_only", unique_devices=len(seen))
    return 0


def main():
    parser = argparse.ArgumentParser(description="Scan BLE advertisements; this does not verify telemetry")
    parser.add_argument("--seconds", type=positive_seconds, default=15)
    parser.add_argument("--service-uuid", action="append", default=[], help="Optional scan filter; repeatable")
    parser.add_argument("--output", help="New JSONL path (existing files are never overwritten)")
    args = parser.parse_args()
    path = args.output or default_path("scan")
    try:
        with Capture(path) as log:
            try:
                code = asyncio.run(run(args, log))
            except KeyboardInterrupt:
                log.emit("session_end", status="interrupted")
                code = 130
            except Exception as exc:
                log.emit("error", error_type=type(exc).__name__, message=str(exc))
                print(f"Scan failed: {exc}. Check macOS Bluetooth permission for the host application.", file=sys.stderr)
                code = 1
        print(f"Evidence: {path}", file=sys.stderr)
    except OSError as exc:
        parser.exit(1, f"Cannot create capture: {exc}\n")
    raise SystemExit(code)


if __name__ == "__main__":
    main()

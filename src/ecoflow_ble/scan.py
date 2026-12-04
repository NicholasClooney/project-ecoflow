"""Scan advertisements without connecting or selecting a device automatically."""

import argparse
import asyncio
import json
import sys

from ecoflow_ble.capture import Capture, default_path, positive_seconds


def advertisement(device, data):
    name = data.local_name or device.name or ""
    return {"device_id": device.address, "name": name, "rssi_dbm": data.rssi,
            "service_uuids": data.service_uuids,
            "manufacturer_data": {str(k): bytes(v).hex() for k, v in data.manufacturer_data.items()},
            "service_data": {k: bytes(v).hex() for k, v in data.service_data.items()},
            "name_hint_only": name.upper().startswith("EF-") or "ECOFLOW" in name.upper() or "RAPID" in name.upper()}


async def scan_session(args, log, *, open_scanner, scan_timeout, output):
    seen = {}
    log.emit("session_start", mode="scan", duration_s=args.seconds, service_filter=args.service_uuid)
    async with open_scanner(service_uuids=args.service_uuid or None) as scanner:
        deadline = scan_timeout(args.seconds)
        try:
            async with deadline:
                async for device, data in scanner.advertisement_data():
                    fields = advertisement(device, data)
                    log.emit("advertisement", **fields)
                    # A later scan response may supply a name missing in the first packet.
                    if seen.get(device.address) != fields["name"]:
                        selection = {key: fields[key] for key in ("device_id", "name", "rssi_dbm")}
                        output(json.dumps(selection, sort_keys=True))
                    seen[device.address] = fields["name"]
        except TimeoutError:
            if not deadline.expired():
                raise
        if not deadline.expired():
            raise ConnectionError("Advertisement stream ended before the scan deadline")
    log.emit("session_end", status="scan_only", unique_devices=len(seen))
    return 0


async def run(args, log):
    from bleak import BleakScanner

    return await scan_session(args, log, open_scanner=BleakScanner,
                              scan_timeout=asyncio.timeout, output=lambda line: print(line, flush=True))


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

"""Enumerate GATT; capture only an explicitly selected, understood profile."""

import argparse
import asyncio
import json
import sys
import time

from ecoflow_ble.capture import Capture, default_path, positive_seconds
from ecoflow_ble.protocol import BAS, BATTERY_LEVEL, UnsupportedProtocol, battery_characteristic, decode_battery, identify


def inventory(services):
    return [{"uuid": s.uuid.lower(), "handle": s.handle, "description": s.description,
             "characteristics": [{"uuid": c.uuid.lower(), "handle": c.handle,
                                  "properties": list(c.properties), "description": c.description,
                                  "descriptors": [{"uuid": d.uuid.lower(), "handle": d.handle} for d in c.descriptors]}
                                 for c in s.characteristics]}
            for s in services]


async def collect_battery(services, *, seconds, interval, read, wait, connected, now, emit):
    """Poll the standard BAS only. No CCCD or proprietary writes are needed."""
    char = battery_characteristic(services)  # Gate before any GATT operation.
    deadline = now() + seconds
    samples = 0
    while now() < deadline:
        if not connected():
            raise ConnectionError("Device disconnected; capture ended with a gap")
        raw = bytes(await read(char["handle"]))
        emit("raw", service_uuid=BAS, characteristic_uuid=BATTERY_LEVEL,
             handle=char["handle"], direction="rx", operation="read", hex=raw.hex())
        try:
            fields = decode_battery(raw)
        except ValueError as exc:
            emit("decode_error", message=str(exc))
            raise
        emit("telemetry", **fields)
        samples += 1
        remaining = deadline - now()
        if remaining > 0:
            await wait(min(interval, remaining))
    return samples


async def probe_session(args, log, *, find_device, open_client, now, output):
    log.emit("session_start", mode="probe", device_id=args.device, capture_profile=args.capture,
             target_model="RAPID Pro 20000mAh/230W", reported_firmware="6.1.0.1",
             firmware_source="user_report_not_device_read")
    device = await find_device(args.device, timeout=args.timeout, service_uuids=args.service_uuid or None)
    if device is None:
        raise ConnectionError("Selected device not found. Rescan; use the UUID from this Mac, keep device awake and close the official App.")
    disconnected = asyncio.Event()
    def on_disconnect(_):
        disconnected.set()

    async with open_client(device, timeout=args.timeout, disconnected_callback=on_disconnect) as client:
        services = inventory(client.services)
        log.emit("gatt", device_id=device.address, services=services)
        result = identify(services)
        log.emit("protocol", **result)
        output(json.dumps({"services": services, "protocol": result}, indent=2))
        if args.capture:
            async def read(handle):
                return await asyncio.wait_for(client.read_gatt_char(handle), args.timeout)

            async def wait(seconds):
                try:
                    await asyncio.wait_for(disconnected.wait(), seconds)
                except asyncio.TimeoutError:
                    return
                raise ConnectionError("Device disconnected; capture ended with a gap")

            count = await collect_battery(services, seconds=args.seconds, interval=args.interval,
                                          read=read, wait=wait, connected=lambda: client.is_connected,
                                          now=now, emit=log.emit)
            completion = dict(status="captured_unverified", samples=count, app_verified=False)
        else:
            completion = dict(status="gatt_only", app_verified=False)
    log.emit("session_end", **completion)
    return 0


async def run(args, log):
    from bleak import BleakClient, BleakScanner

    return await probe_session(args, log, find_device=BleakScanner.find_device_by_address,
                               open_client=BleakClient, now=time.monotonic,
                               output=lambda line: print(line, flush=True))


def main():
    parser = argparse.ArgumentParser(description="Inspect GATT. Proprietary RAPID Pro 230W telemetry is not yet supported.")
    parser.add_argument("--device", required=True, help="Exact identifier from ecoflow-scan; CoreBluetooth UUID on macOS")
    parser.add_argument("--timeout", type=positive_seconds, default=30)
    parser.add_argument("--service-uuid", action="append", default=[], help="Optional filter for the discovery rescan; repeatable")
    parser.add_argument("--capture", choices=["battery-service"], help="Explicitly read standard BAS SOC; no proprietary auth/subscribe")
    parser.add_argument("--seconds", type=positive_seconds, default=60)
    parser.add_argument("--interval", type=positive_seconds, default=5)
    parser.add_argument("--output", help="New JSONL file; existing files are refused")
    args = parser.parse_args()
    path = args.output or default_path("probe")
    try:
        with Capture(path) as log:
            try:
                code = asyncio.run(run(args, log))
            except KeyboardInterrupt:
                log.emit("session_end", status="interrupted", app_verified=False)
                code = 130
            except UnsupportedProtocol as exc:
                log.emit("session_end", status="unsupported_protocol", message=str(exc), app_verified=False)
                print(str(exc), file=sys.stderr)
                code = 3
            except Exception as exc:
                log.emit("error", error_type=type(exc).__name__, message=str(exc), app_verified=False)
                print(f"Probe failed: {exc}", file=sys.stderr)
                code = 1
        print(f"Evidence: {path}", file=sys.stderr)
    except OSError as exc:
        parser.exit(1, f"Cannot create capture: {exc}\n")
    raise SystemExit(code)


if __name__ == "__main__":
    main()

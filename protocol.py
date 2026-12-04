"""Protocol evidence, not product compatibility guesses.

No proprietary authentication or control packet generation is implemented.
UUID hints are based on the primary sources linked in README.md.
"""

import argparse
import json

BAS = "0000180f-0000-1000-8000-00805f9b34fb"
BATTERY_LEVEL = "00002a19-0000-1000-8000-00805f9b34fb"
TRANSPORT_HINTS = {
    "ecoflow-0002-0003": ("00000002-0000-1000-8000-00805f9b34fb", "00000003-0000-1000-8000-00805f9b34fb"),
    "nordic-uart": ("6e400002-b5a3-f393-e0a9-e50e24dcca9e", "6e400003-b5a3-f393-e0a9-e50e24dcca9e"),
    "ecoflow-0006-0007": ("00000006-0000-1000-8000-00805f9b34fb", "00000007-0000-1000-8000-00805f9b34fb"),
}


class UnsupportedProtocol(ValueError):
    pass


def identify(services):
    """Distinguish recognizable transport from an implemented telemetry profile."""
    chars = [c for s in services for c in s["characteristics"]]
    uuids = {c["uuid"].lower() for c in chars}
    battery = [c for s in services if s["uuid"].lower() == BAS
               for c in s["characteristics"] if c["uuid"].lower() == BATTERY_LEVEL
               and "read" in c["properties"]]
    return {
        "transport_hints": [name for name, pair in TRANSPORT_HINTS.items() if set(pair) <= uuids],
        "telemetry_profile": "bluetooth-battery-service" if len(battery) == 1 else None,
        "rapid_pro_230w_compatibility": "unverified",
        "proprietary_authentication": "unsupported",
        "reason": "UUIDs identify a transport only; no verified RAPID Pro 230W authentication or field mapping is available.",
    }


def battery_characteristic(services):
    if identify(services)["telemetry_profile"] is None:
        raise UnsupportedProtocol("No unambiguous standard Battery Level characteristic. Proprietary capture is blocked; save GATT evidence for review.")
    return next(c for s in services if s["uuid"].lower() == BAS
                for c in s["characteristics"] if c["uuid"].lower() == BATTERY_LEVEL
                and "read" in c["properties"])


def decode_battery(data):
    """Bluetooth BAS Battery Level is one uint8 percentage, range 0..100."""
    if len(data) != 1 or data[0] > 100:
        raise ValueError("Invalid standard Battery Level: expected one byte in 0..100")
    return {"soc_pct": data[0], "total_input_w": None, "total_output_w": None, "ports": {},
            "source": "bluetooth-battery-service", "app_verified": False}


def inspect_records(records):
    """Offline decoding never establishes live compatibility or App agreement."""
    for record in records:
        if record.get("event") == "gatt":
            yield {"timestamp_utc": record["timestamp_utc"], **identify(record["services"])}
        elif (record.get("event") == "raw" and record.get("service_uuid") == BAS
              and record.get("characteristic_uuid") == BATTERY_LEVEL):
            try:
                yield {"timestamp_utc": record["timestamp_utc"], **decode_battery(bytes.fromhex(record["hex"]))}
            except ValueError as exc:
                yield {"timestamp_utc": record["timestamp_utc"], "decode_error": str(exc)}


def main():
    parser = argparse.ArgumentParser(description="Inspect capture JSONL offline; no Bluetooth access")
    parser.add_argument("capture")
    args = parser.parse_args()
    try:
        with open(args.capture, encoding="utf-8") as source:
            for result in inspect_records(json.loads(line) for line in source if line.strip()):
                print(json.dumps(result, sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Cannot inspect capture: {exc}\n")


if __name__ == "__main__":
    main()

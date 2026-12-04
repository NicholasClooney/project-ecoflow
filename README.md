# EcoFlow BLE probe

A small Python CLI for inspecting an EcoFlow RAPID Pro **20,000mAh / 230W**
(built-in 100W C1 cable, user-reported firmware **6.1.0.1**) from macOS.

**RAPID Pro 230W telemetry compatibility is unverified.** This version scans
advertisements and inventories GATT. It recognizes transport UUID hints, but
does not authenticate, subscribe to, or decode the proprietary EcoFlow protocol.
The only implemented telemetry profile is the Bluetooth standard Battery
Service, if the selected device exposes a single readable Battery Level.
That profile supplies integer SOC only; it does not supply input/output power
or per-port V/A/W. Missing values remain `null` / absent, never fabricated zeroes.

## Setup

Use Python 3.11 or newer (the macOS system Python may be older):

```sh
uv sync --python 3.13
uv run python scan.py --seconds 15
```

Or use `python3.13 -m venv .venv`, activate it, and `python -m pip install -e .`.
Installed entry points are `ecoflow-scan`, `ecoflow-probe`, and `ecoflow-inspect`.
`uv.lock` records the environment used for offline checks.

On macOS, grant Bluetooth access to the application hosting Python/your terminal
in **System Settings → Privacy & Security → Bluetooth**. The first attempt may
prompt. A denied permission must be changed in Settings; this program cannot
re-request it. CoreBluetooth uses a UUID local to the scanning Mac, not the
device's MAC address. No explicit `pair()` is used.

## Inspect the selected device

Keep the bank awake and near the Mac. Scanning prints all devices, with name
hints only; a name is not proof of identity. Match the selected device with the
user before connecting. Close the official App to release its BLE connection.

```sh
uv run python scan.py --seconds 15 --output captures/scan.jsonl
uv run python probe.py --device 'UUID-FROM-THIS-MAC' --output captures/gatt.jsonl
uv run python protocol.py captures/gatt.jsonl
```

The default probe performs discovery and GATT enumeration only. It saves all
service/characteristic/descriptor UUIDs, handles and properties without reading
arbitrary characteristic values. No control, firmware, authentication, CCCD or
other GATT write API is used anywhere in this version. Scanning uses Bleak's
active scanning mode (macOS does not support passive scanning).

`scan.py --service-uuid UUID` is a repeatable optional filter. macOS 12.0–12.2
requires a service filter unless packaged with `py2app`; modern macOS does not.
`probe.py` rescans to resolve the selected device; pass the same repeatable
`--service-uuid UUID` option to it on those older versions. Both commands forward
the filter to Bleak. Filtering can hide devices that do not advertise the chosen
service; no service filter has been verified for this RAPID Pro. These older
macOS versions have not been tested by this project.
The intended M4 Max host uses modern macOS. An empty scan is not proof that the
device lacks BLE. Recheck power, proximity, permissions and advertising state.

If `telemetry_profile` is `bluetooth-battery-service`, standard, read-only SOC
polling is available with an explicit opt-in.

The GATT `read` property does not prove that a value is accessible without
pairing. Reading BAS can cause CoreBluetooth to display a **system pairing
request**, despite this program never calling `pair()`. If that appears, cancel
the pairing request and stop this run with Ctrl-C; do not approve it as part of
this probe. If even triggering a prompt is outside the authorized scope, do not
run BAS capture until this exact device is known to allow unpaired reads.

```sh
uv run python probe.py --device 'UUID-FROM-THIS-MAC' \
  --capture battery-service --seconds 60 --interval 5 --output captures/soc.jsonl
```

If absent or ambiguous, capture exits **3** before any characteristic read.
Matching EcoFlow/Nordic UART UUIDs alone never authorizes proprietary traffic.
There is deliberately no arbitrary write, authentication payload or force flag.

## Evidence and verification

Each new JSONL file includes UTC timestamps, a monotonic elapsed time and ordered
sequence numbers. Raw bytes are hex encoded and flushed before decoding; a bad
frame stays available as evidence. Existing files are refused. New captures are
atomically created with private `0600` permissions (or stricter under the user's
umask), including when a custom path is in a shared directory. Scan stdout
contains only device UUID, name and RSSI for selection; raw manufacturer/service
payloads stay in the capture. `captures/` is Git-ignored and may contain
identifiers; review before sharing.

Events include `session_start`, `advertisement`, `gatt`, `protocol`, `raw`,
`telemetry`, `decode_error`, `error`, and `session_end`. A scan-only or GATT-only
session is never a successful telemetry validation. Exit 0 means that command
completed, **not** that the device or App comparison passed; capture results
stay `app_verified: false`. Exit 1 indicates a failure, 2 invalid CLI usage,
3 unsupported capture protocol, and 130 user interruption.

For a real verification, record a fresh official-App reading with its UTC time,
device/firmware identity and a screenshot or explicit transcribed value. Compare
it with a decoded sample taken at the same time, noting source resolution and
the actual time gap. If the device accepts only one connection, record the App
immediately before/after the CLI run, keeping load stable, and report the gap;
do not call this simultaneous. At least one agreed metric must match before
reporting telemetry as validated. Old blog screenshots and synthetic fixtures
are not live verification. The CLI intentionally does not auto-certify a match.

Once a supported profile has passed live comparison, `--seconds 10800` allows a
three-hour run. Disconnection or read failure ends the session nonzero; reconnect
manually into a **new file** so gaps stay visible. Use `--timeout` to bound each
read. UTC clock adjustments do not determine capture duration; monotonic time
does. Raw files are flushed per event, but not fsynced after every sample.

**The requested input-interruption and output-voltage study remains blocked**
until this exact model's authentication and field mapping are evidenced. SOC
alone cannot answer those questions. The observations in the existing blog do
not establish a 52W ceiling or diagnose port noise, and this project makes no
such claims. Future support requires raw advertisements/GATT from the selected
device, a justified read-only handshake and telemetry mapping, and a fresh App
comparison. Only then should a narrowly scoped authentication/subscription
implementation and any necessary crypto/protobuf dependency be added.

## Offline checks

```sh
uv run python -m unittest discover -s tests -v
uv run python -m compileall -q capture.py scan.py probe.py protocol.py
uv run python scan.py --help
uv run python probe.py --help
```

Tests inject reads and clocks; no Bluetooth radio or official App is used.
They cover protocol refusal, standard SOC polling, invalid frames, disconnects,
read timeouts, raw-data preservation, offline decoding, private exclusive file
creation, payload-free scan stdout, scan deadline vs internal errors, and
connection cleanup failures in both GATT-only and BAS sessions.
They do not count as hardware tests.

At the initial development checkpoint, 12 offline tests passed with Python
3.13.13 / Bleak 3.1.0. An independent runner also exercised the development
scanner on the operator's Mac with Python 3.12.11 / Bleak 3.1.0 at
2026-12-04T11:42:18Z–11:42:33Z: 55 unique devices, no confirmed EcoFlow
candidate, exit 0 (`scan_only`). No device was connected, no telemetry was
read, and no App comparison passed. Scanning was then paused for the user to
wake and identify the target. This is transport evidence only, not a product
compatibility result.

## Sources and reuse boundary

Consulted on 2026-12-04. These are protocol leads, not evidence of this unit's
compatibility. This implementation is original; no third-party code or protobuf
schema has been vendored. Bleak is installed as a dependency under its own MIT
license. Any future copied code must retain its applicable license/notices.

- [rabits/ef-ble-reverse](https://github.com/rabits/ef-ble-reverse): documented
  experiments concern SHP2 and Delta Pro Ultra; authentication must not be
  assumed applicable to a RAPID power bank.
- [rabits/ha-ef-ble](https://github.com/rabits/ha-ef-ble), Apache-2.0:
  [connection.py](https://github.com/rabits/ha-ef-ble/blob/main/custom_components/ef_ble/eflib/connection.py)
  contains the `0002/0003` and Nordic UART transports.
  [rapid_pro_320.py](https://github.com/rabits/ha-ef-ble/blob/main/custom_components/ef_ble/eflib/devices/rapid_pro_320.py)
  selects `P521` / `EF-DC-320-`, the **320W desktop charger**, not this 230W bank.
- [chukfinley/re-ecoflow BLE notes](https://github.com/chukfinley/re-ecoflow/blob/main/docs/ble-protocol.md):
  describes another `0005/0006/0007` transport and multiple packet/authentication
  families; these UUIDs remain hints, not a selected protocol for this model.
- [anton-ptashnik/ecoflow-api-py](https://github.com/anton-ptashnik/ecoflow-api-py),
  MIT: archived Delta2 work, not a verified RAPID Pro implementation.
- [Bleak macOS backend](https://bleak.readthedocs.io/en/latest/backends/macos.html)
  and [scanner API](https://bleak.readthedocs.io/en/latest/api/scanner.html):
  identifiers, permissions, pairing and scan constraints.
- [Bluetooth SIG Battery Service 1.1](https://www.bluetooth.com/wp-content/uploads/Files/Specification/HTML/BAS_v1.1/out/en/index-en.html):
  standard Battery Level semantics. Presence on this RAPID Pro is unknown.


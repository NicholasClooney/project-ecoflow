# Sampling and evidence

[Project overview](../README.md)

## One-shot sampler

From the project root, install the reviewed dependencies once with
`uv sync --python 3.13 --extra type7`. Keep your local `ha-ef-ble` checkout at
`fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1`; supply its location explicitly via
`--upstream`. No runtime source is copied to a temporary launcher.

Copy the already selected scan evidence into the Git-ignored local directory
(replace the source path; do not overwrite an earlier capture):

```sh
mkdir -m 700 -p captures
chmod 700 captures
(umask 077; set -C; cat '/path/to/existing/scan.jsonl' > captures/selected-scan.jsonl)
```

Record fresh official-App readings, keep the physical loads stable, then close
the App to release BLE. This one command strictly rediscovers the existing Mac
UUID, confirms scanning stopped, prompts for the existing bound account ID with
hidden input, authenticates once and listens without further writes for 20 seconds:

```sh
uv run --extra type7 ecoflow-sample --device 'EXISTING-MAC-UUID' --evidence captures/selected-scan.jsonl --upstream '/path/to/pinned/ha-ef-ble'
```

The battery experiment is also installed as `ecoflow-battery-sample` (or
`python -m ecoflow_ble.battery_sample`). It uses the same one-shot lifecycle and
arguments, and shows raw battery candidates without interpreting units, signs
or state enums. For an offline preflight:

```sh
uv run --extra type7 ecoflow-battery-sample --device 'EXISTING-MAC-UUID' --evidence captures/selected-scan.jsonl --upstream '/path/to/pinned/ha-ef-ble' --check
```

Add `--check` for offline validation with no scan, connection or ID prompt.
After installation, `.venv/bin/ecoflow-sample` accepts the same arguments.
`--timeout` defaults to 30 seconds per phase; `--listen-seconds` defaults to 20.
An absent target fails before the ID prompt. The same discovered device is reused
for connection; there is no second scan or automatic retry.

Input and raw output must be files directly under `captures/` in the current
working directory.
The sampler tightens the directory to `0700` and input to `0600`; output uses a
new timestamped `0600` file by default. `--output captures/NEW-name.jsonl` is an
optional override. ID, keys and decrypted whole packets are never persisted.
Real-time phases and candidates are followed by a summary of the **last power
candidate frame**: totals and P521 port W values, retaining signs and `-0.0`,
with missing fields shown as `unknown`. It does not carry older values forward.
P511 mapping and port directions remain unknown; these are unverified candidates,
not confirmed telemetry. Reopen the App only after cleanup to record fresh
bracketing readings. Authentication remains four fixed writes, with no control,
configuration or time sync.

Two earlier operator runs produced signed port/total candidates; their
[sanitized evidence and limits](validation/2026-12-04-p511-port-sampling.md)
are separate from this new entry point's offline validation.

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

For the optional standard Battery Service profile only, after live comparison,
`ecoflow-probe --device 'UUID-FROM-THIS-MAC' --capture battery-service --seconds 10800`
allows a three-hour run.
This does not apply to the bounded Type7 samplers. Disconnection or read failure ends the session nonzero; reconnect
manually into a **new file** so gaps stay visible. Use `--timeout` to bound each
read. UTC clock adjustments do not determine capture duration; monotonic time
does. Raw files are flushed per event, but not fsynced after every sample.

**The requested input-interruption and output-voltage study remains blocked**
until the relevant power/voltage fields on this exact model are mapped and
independently compared. One successful owned-account session and one SOC point
do not establish those fields. SOC
alone cannot answer those questions. The observations in the existing blog do
not establish a 52W ceiling or diagnose port noise, and this project makes no
such claims. Extending support requires separate field evidence and fresh App
comparisons before expanding the existing bounded authentication/subscription
implementation or its recording allowlist.

## Short SOC comparison

After review and a separate live-test instruction, prepare this one-shot command
in the approved runner context; enter no ID on the command line:

```sh
uv run ecoflow-type7-session --device 'EXACT-UUID-FROM-EXISTING-SCAN' \
  --evidence '/path/to/private/scan.jsonl' --upstream '/path/to/pinned/ha-ef-ble' \
  --execute-session --authenticate-owned-account --timeout 20 --listen-seconds 5 \
  --output '/path/to/private/NEW-soc-trial.jsonl'
```

1. Before launching the command, obtain a freshly updated SOC in the official
   iPhone App and record that value and time. Close the App to release BLE.
   A stale/cached screen does not count. The ID prompt follows strict discovery
   and confirmed scan stop.
2. Enter the trusted device-bound ID privately at the terminal. Let the single
   login and five-second receive window finish. Do not reopen the App mid-run.
3. After successful cleanup/exit, reopen the App, wait for a fresh device update,
   and record SOC and time again. Compare those readings with the candidate UTC
   and value. This brackets the short capture; it is not simultaneous dual BLE
   access. If the value changes, the times are not close, or either App reading
   is stale, do not claim agreement. No candidate means no SOC comparison.

The CLI never automatically marks a candidate verified. A report must retain
the actual candidate and fresh App times/values, session success and the gap
between observations. If an App timestamp was not recorded, label it unknown
and attribute the reading to its source; do not infer a timestamp or time gap.
This remains a short trial, not hours-long capture.

## Power and port comparison

After review and a live-test instruction, use the existing account tool only if
the operator needs their account ID; there is no new login or launcher. The
operator supplies the number privately at the original hidden prompt, with no
assumption that an ID is cached. Prepare one stable physical setup and this
single authenticated receive-only session on the user's Mac:

```sh
uv sync --python 3.13 --extra type7
uv run ecoflow-type7-session --device 'EXACT-UUID-FROM-EXISTING-SCAN' \
  --evidence '/path/to/private/scan.jsonl' \
  --upstream '/path/to/pinned/ha-ef-ble' \
  --execute-session --authenticate-owned-account --timeout 30 --listen-seconds 20 \
  --output '/path/to/private/NEW-port-trial.jsonl'
```

The upstream checkout must be the fixed `fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1`.
Use the already identified Mac UUID and matching private scan evidence; do not
search private history for them or substitute another device. The output path
must be new. The 20-second receive window is independent of the 30-second
budget for each readiness/start/discovery/connection/subscription and each
handshake stage. These nine budgets plus capture and two five-second cleanups
sum to 300 seconds in this example, excluding synchronous setup and the hidden
prompt; this is not a hard wall-clock guarantee. Do not retry automatically.
The default five-second receive window remains unchanged for existing callers.
No hours-long monitoring is introduced.

1. Before launching the command, record fresh official-App SOC, total
   input/output and any displayed per-port W/V/A, each with UTC, device/firmware,
   and the actual physical cables/loads. An App field that is not displayed is
   unknown, not zero. Keep the setup stable and close the App to free BLE.
2. Enter the account's numeric ID only in the hidden prompt. One authentication
   captures all candidate fields the device voluntarily sends. Do not reopen
   the App during capture. No missing-field request is sent.
3. After successful native disconnect and exit, reopen the App, wait for a fresh
   update and record the same values with UTC again. Compare each candidate's
   actual time and raw value with these bracketing readings. Preserve the gaps,
   signs and missing fields; do not silently convert signs or round to a match.
4. If testing a single physical output first, identify it in the notes without
   assuming a candidate label. Testing other ports or an input state later is a
   separate stable setup and comparison; one setup cannot validate all ports or
   direction semantics. A same-session load change needs its own change time
   and stable segment and does not provide a simultaneous App comparison.

A successful command still reports `telemetry_available: false` and
`app_verified: false`. No candidate, stale App data, unrecorded times or changing
loads cannot establish a mapping. The P521 public fixture used in offline tests
contains zero power/current and roughly -5.2 V on two ports; it provides no
P511 loaded-power or physical-port evidence.

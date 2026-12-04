# EcoFlow BLE probe

A Python CLI for inspecting an EcoFlow RAPID Pro **20,000mAh / 230W** from macOS.
It supports local BLE inspection and bounded P511 sampling with an existing
owned account. Broader telemetry compatibility remains unverified.

- **Scan and inspect:** discover advertisements, inventory GATT, and inspect saved evidence.
- **Sample once:** authenticate the evidenced P511 and receive SOC, power/port and raw battery candidates.
- **Keep evidence local:** private JSONL captures, hidden account-ID input, explicit missing values.
- **Diagnose offline:** validate identity evidence and pinned codecs without Bluetooth or an account prompt.

[Install](#install) · [Run](#run) · [Limits](#limits) · [Documentation](#documentation)

## Install

Use Python 3.13+ for Type7 diagnostics and sampling. Basic inspection supports
Python 3.11+. From the repository root:

```sh
uv sync --python 3.13
uv run ecoflow-sample --help
```

Alternatively, create and activate a Python 3.13 virtual environment, then run
`python -m pip install -e .`. Installed `ecoflow-*` commands work outside
the repository too. The account helper and live Type7 adapter are for macOS.
The default install includes Bleak 3.1.0, ECDSA and PyCryptodome; no extra is
needed. The empty `type7` extra remains a compatibility alias for older commands.
Pinned upstream codecs still require Python 3.13+, including for board `--check`;
basic inspection and offline `--demo` retain Python 3.11+ support.

## Run

Grant Bluetooth access to the terminal application in macOS Settings. Keep the
bank awake and close the official App before using BLE. Replace the example
identifier and paths with your existing local selection; use new output files.

```sh
uv run ecoflow-scan --seconds 15 --output captures/scan.jsonl
uv run ecoflow-probe --device 'UUID-FROM-THIS-MAC' --output captures/gatt.jsonl
uv run ecoflow-inspect captures/gatt.jsonl
```

Scanning and default GATT inspection do not write control or authentication
messages. For one-shot sampling, supply the matching scan evidence and a local
[ha-ef-ble checkout pinned to fb709a6](https://github.com/rabits/ha-ef-ble/tree/fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1).
Prepare that checkout locally (it is ignored by Git and is never bundled with
this project):

```sh
mkdir -p captures
chmod 700 captures
git clone https://github.com/rabits/ha-ef-ble.git captures/ha-ef-ble
git -C captures/ha-ef-ble checkout --detach fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1
```

First validate offline, then run the sampler when ready:

```sh
uv run ecoflow-battery-sample \
  --device 'UUID-FROM-THIS-MAC' --evidence captures/scan.jsonl \
  --upstream captures/ha-ef-ble --check

uv run ecoflow-sample \
  --device 'UUID-FROM-THIS-MAC' --evidence captures/scan.jsonl \
  --upstream captures/ha-ef-ble
```

`--check` does not scan, connect or prompt. The live sampler prompts for the
existing device-bound account ID after discovery, authenticates once, then
listens for 20 seconds. `ecoflow-battery-sample` accepts the same arguments and
uses the same bounded lifecycle; omit `--check` to sample. Neither interprets
battery states or performs continuous sampling.

Evidence and sampler output must be directly under `captures/` in the current
working directory. Output files are private and never overwrite an existing
capture. See [sampling and evidence](docs/sampling.md) for defaults and comparison
procedures.

For a live terminal and web board, reuse the scan and pinned checkout above.
Pass `--evidence captures/scan.jsonl` as shown; without it, the board expects
`captures/selected-scan.jsonl`. The upstream default is `captures/ha-ef-ble`.
The demo requires neither file:

```sh
uv run ecoflow-board --demo --width 32
uv run ecoflow-board --evidence captures/scan.jsonl --check
uv run ecoflow-board --evidence captures/scan.jsonl
uv run ecoflow-board --evidence captures/scan.jsonl --web-only
uv run ecoflow-board --evidence captures/scan.jsonl --no-web
```

The default command runs the TUI and read-only page at
<http://127.0.0.1:8473/> in the same session (`--web` is an explicit alias).
`--web-only` hides the TUI; `--no-web` runs only the TUI. All modes use one
BLE connection. The default install includes all required Type7 dependencies.
Check port availability before starting;
`--web-port 8474` selects another loopback port. The [board guide](docs/board.md)
covers private Tailscale access at `https://<tailnet-hostname>:8473/` and recording.
Offline `--demo`, `--check` and help do not start HTTP. Explicit web flags
cannot be combined with `--demo`. The actual local URL stays in the TUI
panel, or prints once in web-only mode.

The board authenticates once and receives until `q`, Esc, Ctrl-C or disconnection, with
no automatic reconnect. Demo/check never access Bluetooth or Keychain. Live
mode reuses the unique evidenced device. If its Keychain identity is genuinely
missing, an interactive setup offers hidden entry of a known numeric User ID,
or explicitly opening the verified local community account tool. Sign in only
in your browser, then return to the hidden terminal prompt. The CLI never
accepts email/password or reads browser data. Noninteractive missing identities
exit with guidance; Keychain denials never trigger setup. The validated numeric
ID is stored in macOS Keychain, service `io.ecoflow-ble.board`, account
`owned-account-user-id`. This public build uses a new Keychain namespace, so
existing local users may need to enter their ID once through the normal first-use
flow. Use `--clear-id` or `--replace-id` to manage that item
and exit; `--temporary-id` prompts without accessing Keychain. Real Keychain
authorization is verified on your first use. `--output captures/NEW.jsonl`
optionally records private allowlisted candidates; IDs and keys are excluded.
`NO_COLOR=1` disables color; redirected output is plain text.
Interactive demo accepts the same exit keys; add `--once` for a single frame.
Press `r` after authentication to start/stop a new private recording. See the
[board guide](docs/board.md) for file names, format and Live-dot timing.
Storage reference: a 4 min 52.465 s P511 recording used 1,040,645 bytes,
equivalent to **about 2.1 MB per 10 minutes** (12.8 MB/hour, decimal units).
That measurement predates the expanded diagnostic/retained-field recording
format; current recordings may be larger. Use the board's REC elapsed time and
file-size indicators to measure your session's actual storage rate.

The other installed commands are `ecoflow-type7` (public-key diagnostic),
`ecoflow-type7-session` (encrypted diagnostic), and `ecoflow-account` (local
account-ID helper). Both diagnostics default to offline validation. If you need
the account helper, read its [login and privacy guide](docs/account.md), then run
`uv run ecoflow-account`. Enter credentials only in your own browser and the ID
only at the hidden terminal prompt.

Module entry points are also available after installation:

```sh
uv run python -m ecoflow_ble.battery_sample --help
uv run python -m ecoflow_ble.account_tool --help
```

## Limits

- P511 telemetry is emitted as **candidate/unverified**. A successful command
  does not validate field meanings, port mapping, signs, units or App agreement.
  Missing values stay absent/unknown. See the [validation records](docs/validation/README.md).
- Type7 uses one connection and authentication, with no reconnect, control,
  binding, firmware, ACK or time-sync writes. The sampler retains its 20-second
  default; only the board receives continuously.
- Standard Battery Service capture is available only when the device exposes
  one readable Battery Level; it supplies integer SOC only. If macOS requests
  pairing, cancel and stop. See [troubleshooting](docs/troubleshooting.md).
- Captures may contain identifiers. Keep captures, credentials, account IDs and
  private design drafts local; keys and decrypted whole packets are not saved.

## Documentation

- [Sampling and evidence](docs/sampling.md): capture paths, defaults and fresh App comparisons.
- [Protocol and candidates](docs/protocol.md): pinned codecs, authentication and field allowlists.
- [Account ID tool](docs/account.md): login flow, verification, hardening and privacy.
- [Troubleshooting](docs/troubleshooting.md): permissions, discovery, cleanup and logging.
- [Development and packaging](docs/development.md): package layout, all entry points, offline tests and builds.
- [Validation history](docs/validation/README.md): hardware observations and historical experiments.
- [Sources and reuse](docs/sources.md): upstream references and redistribution boundaries.

# EcoFlow BLE Board

Watch your EcoFlow RAPID Pro **20,000mAh / 230W** from your Mac: battery charge,
temperature, and power flowing through each USB-C port, live in your terminal and browser.

- **[One live connection](#live-board):** the terminal and web board share a single BLE session.
- **[Local recordings](#recording):** save telemetry for investigating input interruptions and changing output voltage.
- **[Your own account](docs/account.md):** hidden account-ID entry and macOS Keychain reuse.
- **[Inspect and investigate](#documentation):** scan, inspect GATT, sample telemetry, and examine protocol evidence.

[Quick start](#quick-start) · [Live board](#live-board) · [Recording](#recording) · [Compatibility](#compatibility) · [Documentation](#documentation)

| Web board | Terminal board |
| --- | --- |
| ![Dark web board showing battery temperature and per-port power](docs/images/web-board.png) | ![Terminal board showing battery, ports, session statistics and recording controls](docs/images/terminal-board.png) |

Screenshots show separate moments from a real device, not synchronized measurements.

## Quick start

Requires **macOS, Python 3.13+, and [uv](https://docs.astral.sh/uv/)** for live
sampling. Allow Bluetooth access for your terminal, keep the bank awake, and
close the official EcoFlow App to release its connection.

```sh
git clone https://github.com/NicholasClooney/project-ecoflow.git
cd project-ecoflow
uv sync --python 3.13

# Download the pinned upstream codecs (kept locally, not bundled).
mkdir -p captures
chmod 700 captures
git clone https://github.com/rabits/ha-ef-ble.git captures/ha-ef-ble
git -C captures/ha-ef-ble checkout --detach fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1

# Capture evidence for device selection, then validate the setup offline.
uv run ecoflow-scan --seconds 15 --output captures/selected-scan.jsonl
uv run ecoflow-board --check
uv run ecoflow-board

# Optional: preview the terminal without a device or account.
# uv run ecoflow-board --demo
```

The board uses the uniquely matching device in your scan evidence. If selection
is ambiguous, follow the [board guide](docs/board.md). Capture files are created
exclusively; use a new filename and `--evidence captures/NEW.jsonl` when rescanning.

On first use, enter the numeric User ID for your device-bound EcoFlow account
at the hidden prompt. If you do not know it, the interactive setup can open the
local [account-ID helper](docs/account.md). Login happens in your browser; the
CLI does not accept your email or password. The board stores the ID in macOS
Keychain for later launches.

## Live board

Run `uv run ecoflow-board` from this directory. The terminal shows the local web
address, normally **<http://127.0.0.1:8473/>**. The web page supports English and
Chinese, plus light, dark, and system themes.

Both views show:

- Battery percentage, reported temperature, state code, and charge limit.
- Total input/output and each reported USB-C port's watts, volts, and amps.
- Discharge transitions and accumulated duration, current session time, and
  cumulative monitored time restored between runs.
- Connection freshness and recording status. Missing or expired values show `—`.

| Key | Action |
| --- | --- |
| `r` | Start or stop a private recording |
| `d` | Toggle terminal diagnostic statistics |
| `q`, Esc, Ctrl-C | Disconnect and exit |

Use `--web-only` for the browser alone, `--no-web` for the terminal alone, or
`--web-port 8474` to choose another loopback port. The [board guide](docs/board.md)
covers private Tailscale access, saved statistics, account management, and display
settings. There is no automatic reconnect; monitoring stops when the process exits.

**Known issue in v1.0.0:** partial telemetry packets can interrupt discharge
counting and timing while the displayed state still says Discharging. These
statistics may undercount in that release; the current source fixes this issue.

## Recording

Press `r` to save a new private JSONL file under the current directory's
`captures/`. REC shows elapsed time and actual file size. Recording includes
reviewed telemetry, diagnostic metadata, and selected field encodings for later
analysis—not credentials, session keys, or complete decrypted packets.

A recording made with the earlier format used **about 2.1 MB per 10 minutes**
(12.8 MB/hour). The current diagnostic format can be larger; use REC's size
indicator for your actual rate.

The current source also saves automatic rolling **seven-day history** by default
in private, Git-ignored `captures/history/`; `--no-history` disables it for this
run, independently of manual REC. This feature is not included in v1.0.0.
A synthetic seven-day run used **97,394,008 bytes** of SQLite DB + WAL + SHM
logical storage (one anonymous device, 10-second windows, 30 fields with five
statistics each, one event/hour; SQLite 3.53.1 on APFS). This is a measured
reference, not a device capacity promise. See [history and local CSV queries](docs/board.md#automatic-local-history)
for the measurement details and retention behavior.

## Compatibility

This project has been exercised on the **RAPID Pro 230W power bank (P511)** using
macOS CoreBluetooth. Support for other EcoFlow models is unverified. It reuses
[ha-ef-ble](https://github.com/rabits/ha-ef-ble) protocol work with a P511 adapter
and local validation; see [sources and reuse](docs/sources.md).

- Reported SOC is the device's estimate, not an independent energy measurement.
  “Charging (2)” does not establish that the cells are gaining energy at that moment.
- Field interpretations and port mappings have limited device-specific
  validation. Protocol output retains candidate labels; see the
  [hardware observations](docs/validation/README.md).
- Authentication exchanges are necessary, but the board does not change charge
  limits, bind devices, synchronize time, or update firmware.
- Captures can include device identifiers. Keep them local; `captures/` is
  ignored by Git. No account helper HTML or upstream checkout is redistributed.

## Documentation

- [Board guide](docs/board.md): setup, web access, controls, recordings, and statistics.
- [Sampling and evidence](docs/sampling.md): one-shot sampling and App comparisons.
- [Protocol](docs/protocol.md): authentication, pinned codecs, and field allowlists.
- [Account ID helper](docs/account.md): login flow and privacy.
- [Troubleshooting](docs/troubleshooting.md): Bluetooth permissions and discovery.
- [Development](docs/development.md): installed commands, offline tests, and packaging.
- [Validation records](docs/validation/README.md): experiments and observations.
- [Sources and reuse](docs/sources.md): upstream projects and redistribution boundaries.

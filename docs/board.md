# Live terminal, web board and recordings

[Project overview](../README.md)

From the repository root, run `uv run ecoflow-board` on first use.
Alternatively, run `uv sync --python 3.13` once, then
`uv run ecoflow-board`. Defaults reuse `captures/selected-scan.jsonl` and the
pinned checkout at `captures/ha-ef-ble`. `--check` validates them offline;
`--demo` uses synthetic data only, with `--once` for scripted single-frame output.

After authentication, `q`, independent Esc or Ctrl-C stops and disconnects.
Arrow-key escape sequences do not quit. `r` starts or stops recording; `d`
switches between the normal board and **Stats for nerds**. Only plain lowercase
keys trigger these controls; Alt/arrow sequences do not. Keyboard
handling never runs during the hidden identity prompt, in headless mode, or
when stdin/stdout is redirected. The interactive demo also supports `r`, but
its files contain **synthetic** candidates, not hardware evidence.

The terminal-only debug view shows received-frame count, recent five-second
rate, parse failures, unknown routes/lengths/counts and unknown protobuf field
numbers/wire types/lengths/counts/last-seen ages. Upstream names are candidates,
not verified meanings; unknown values are never shown. Lists are bounded and
show how many entries are hidden. Capacity overflow reports omitted statistics;
`>=` marks a rate lower bound until dropped samples leave the rate window.

The Live dot has two brightness levels, each lasting two seconds by default.
`--live-step-seconds 1` changes only that dwell time. Refresh and the REC dot's
two-second cycle are independent. `NO_COLOR=1` disables color and animation;
interactive terminals still update in place. Redirected/dumb output uses plain
snapshots and suppresses unchanged frames. Missing or stale readings remain blank.

## First-use identity setup

A saved valid Keychain identity is reused directly. Only a successful Keychain
query reporting a missing item starts setup, and only when stdin and the output
terminal are interactive. A locked Keychain, denied access or cancelled system
authorization stops with its own message; it never opens the account tool.
Noninteractive missing identities exit immediately with guidance to retry in
an interactive terminal. `--temporary-id` and `--replace-id` retain their
explicit hidden-input behavior; they do not launch first-use setup.

The menu offers two choices:

1. **Known numeric User ID:** enter it at the existing hidden prompt.
2. **Find User ID in a browser:** explicitly authorize the same launcher as
   `uv run ecoflow-account`. It downloads the fixed audited public HTML,
   verifies its SHA256 and hardens a private local copy before opening it.
   This is a community tool, not an official EcoFlow page. Log in only inside
   your trusted browser, then return to the hidden terminal prompt with the ID.

The launcher prints the temporary local page path and cleanup instructions.
If macOS opens an editor, open that exact local file in your trusted browser.
See the [account guide](account.md) for the pinned source, region selection and
privacy boundaries. The CLI never takes email/password, reads browser storage,
inspects login responses or copies account data into HTTP snapshots/recordings.

Choose `q` then Enter at the menu, or press Ctrl-C at any setup/hidden-input
stage, to cancel without saving an identity or starting BLE. EOF also cancels
terminal input. At the hidden numeric-ID prompt, use Ctrl-C to cancel; `q` is
only a menu choice. After authentication, the normal q/Esc terminal exit keys
apply again. Invalid input stops without saving; restart to try again.
Tool download, verification, hardening or opening failure gives a safe retry
instruction and exits before prompting for an ID, saving it or starting BLE.
Identity setup now finishes before discovery; the original session preparation
callback is idempotent. The loopback port is exclusively reserved first, so an occupied port does not
launch setup. The same socket becomes the HTTP server after synchronous
identity preparation succeeds. Initial `--record` or `--output` recording must then open
successfully before the usable URL is published or BLE starts. An existing
output file is preserved; recording failure releases HTTP without publishing
a URL. The reservation closes on setup failure/cancellation, and a failed bind
or cancelled setup does not consume a recording file name. Help, `--check` and `--demo` never access
Keychain or launch the browser/account flow.

## Automatic local history

Live mode saves rolling **seven-day** history in the Git-ignored private
`captures/history/` directory. Run `uv run ecoflow-board` as usual, or use
`uv run ecoflow-board --no-history` to disable it for this run. Manual `r` REC
and `--record` remain independent. Offline help, checks and demos do not open
history or access BLE/Keychain.

History uses the same authenticated BLE stream as the board. It stores
10-second summaries of validated raw candidate fields (last/mean/min/max and
valid coverage), input/output Wh, and connection, state and zero-input events.
It does not store account IDs, raw device identities, keys or diagnostic bytes.
Field names and signs remain candidate interpretations. Coverage and energy
require two valid samples of the same field at most five seconds apart in the
same continuous connection. Missing values are not zero; a stopped board is
**unmonitored**, and SOC before/after a gap does not prove what happened inside it.
Disconnect and exit flush the partial window. Idle monitoring publishes the
already observed summary after the window closes and its five-second settling
period ends. A delayed queued sample updates that same window; it does not
create a duplicate or gain coverage from the idle clock. Cleanup and size
status still run while idle. No background collector runs after exit.

TUI and Web show history enabled/disabled/failed separately from REC, a seven-day
retention label, and actual database + WAL + SHM bytes (including SQLite indexes
and reusable space). Seven days is the retention limit, not a claim of seven days
of observed data. A history failure remains visible while live monitoring and
manual REC continue; restart to retry. Old rows are pruned at startup and during
monitoring, including idle periods. Logical deletion may leave reusable database
pages, so size is not a per-row payload estimate or a fixed capacity promise.

Measured synthetic storage reference (SQLite 3.53.1 on APFS): one anonymous
device, 30 fields with all five summary metrics, one event per hour, and unique
10-second windows. The writer simulated 15 continuous days (129,600 windows).

| Simulated duration | Database + WAL + SHM logical bytes | Decimal MB |
| --- | ---: | ---: |
| 24 hours | 14,404,904 | 14.4 |
| 7 days | 97,394,008 | 97.4 |
| 15 days | 97,676,632 | 97.7 |

Seven-day pruning and SQLite page reuse kept the measured day-14 and day-15
footprints equal. These are synthetic measurements, not a device capacity
guarantee. Filesystem allocated space can be larger; checkpointing and closing
can also change WAL/SHM sizes.

Query locally, using local ISO date/time bounds (replace these example dates):

```sh
uv run ecoflow-history --directory captures/history --since 2026-12-01T00:00:00 --until 2026-12-02T00:00:00
uv run ecoflow-history --directory captures/history --since 2026-12-01T00:00:00 --until 2026-12-02T00:00:00 --csv captures/history-day.csv
```

Use `--device ANON_ID` to select a local anonymous device when needed. CSV stays
local and private; there is no HTTP history query or download endpoint. The live
page exposes only the small history status, never database paths or identifiers.

## Private JSONL recordings

Recording starts off unless `--record` or `--output captures/NEW.jsonl` is
supplied. `--record` starts a default UTC-named file; `--output` also starts
recording and chooses **only the first automatic recording's destination**.
Using both still opens one file. Each later `r`
start creates a new `captures/board-YYYYMMDDTHHMMSS.ffffffZ.jsonl`, with a UTC
timestamp. Files are exclusively created: an existing file is never overwritten
or reopened. `captures/` is mode `0700`; new files are `0600` (or stricter).

Each line is one allowlisted authenticated `soc_candidate`, `power_candidate`,
`battery_candidate` or reviewed `board_diagnostic` event, with `schema`, UTC
`timestamp_utc`, monotonic `elapsed_s` and sequence. Candidate events retain
their existing metadata/readings; missing fields stay missing.

Diagnostic records retain the original protobuf tag/value encodings only for
reviewed scalar fields: SOC, total power, battery state/limits and port
power/voltage/current. Nested scalars include their parent field number.
Unknown fields retain only field number, wire type, byte length and optional
parent number, with no value. These records are **partially reparseable**:
reviewed scalars can reconstruct a trimmed protobuf message, but frame headers,
unknown values and original nested-container encodings are omitted. They are
not a complete raw capture. Unknown routes and invalid frames contribute only
to bounded statistics, not recordings. Authentication exchanges, account IDs,
identity fields (including serial-number values), keys and whole decrypted
packets are excluded. Telemetry meanings remain candidate/unverified. Values
are flushed per event. Stopping, quitting, disconnecting or failing closes the file.

REC turns on only after a file opens successfully, and turns off immediately
on stop or a write failure. An `r` open/close failure stays on the status line
as a safe message; another explicit `r` may retry. Write failures stop the board
after connection cleanup. A failed initial `--record`/`--output` exits with a safe error.

While recording, both UIs append the current file's elapsed time and UTF-8
bytes written to REC, for example `REC on · 02:35 · 148 KB`. Time uses `MM:SS`
or `H:MM:SS`; byte units are decimal B/KB/MB/GB. A new file resets both counters;
stop or failure removes them. The browser uses the same polled counters rather
than advancing its own recording clock, and omits unavailable counters from
older responses. Paths and recording identities are never displayed or sent
over HTTP.

Find the newest default recording from the repository root:

```sh
ls -1t captures/board-*.jsonl | head -1
```

A custom initial `--output` file keeps its chosen name. Captures are Git-ignored
and remain local; do not commit them. For hardware comparison, follow the
[sampling evidence procedure](sampling.md).


## Web board

```sh
# First run (installs all required dependencies too):
uv run ecoflow-board
# After uv sync --python 3.13:
uv run ecoflow-board --web-only
```

Open <http://127.0.0.1:8473/>. The default command (also `--web`) runs the TUI and HTTP in one
process and event loop, using one state and one authenticated BLE session.
`--no-web` runs the TUI without HTTP. After binding, the actual local URL
appears in the same TUI panel (after authentication, so it does not disturb
the hidden prompt); web-only mode prints it once after identity setup, HTTP startup and any
initial recording have succeeded.
`--web-only` does not create a terminal UI or keyboard controls; the hidden
identity prompt and Keychain preparation still run as usual. Stop it with
Ctrl-C. `--temporary-id` works in both web modes. `--web`, `--web-only` and `--no-web` are
mutually exclusive. Explicit web flags do not accept `--demo`, `--check`, `--clear-id` or
`--replace-id`. `--width` is only for a terminal, and `--once` remains demo-only.
Help, `--check`, `--demo`, `--clear-id` and `--replace-id` remain offline
without starting HTTP; default web applies only to the live board.

The HTTP listener binds only `127.0.0.1`; there is no public bind option.
`--web-port PORT` (1–65535, default 8473) works with the default live mode or an explicit web flag, and is rejected
with `--no-web` or offline modes. If binding fails,
the command reports the local URL and suggests checking its owner or selecting
another port (or `--no-web`) before BLE or identity preparation starts. Evidence/codecs are
still validated first. Closing the session with q/Esc in the TUI, Ctrl-C,
disconnection or an error closes HTTP and outstanding requests too. Reloading
or opening multiple browser tabs does not create more BLE sessions.

The page reads `GET /api/snapshot`; `/`, `/index.html`, `/board.css` and
`/board.js` are packaged local assets. Other routes (including demo queries)
are unavailable. HTTP is read-only: no device writes or recording controls.
Values remain candidate/unverified, with missing, stale or disconnected data
blank. The page's REC reads the current shared recording state on every poll;
TUI `r` changes appear in the browser. In `--web-only`, recording is off unless
`--record` or `--output captures/NEW.jsonl` starts it automatically, and runs
until exit. The HTTP snapshot adds only `recording_elapsed_seconds` and
`recording_bytes` for progress: nonnegative integers while the recorder owns
an active file, otherwise `null`. No diagnostic records, paths or identities
are exposed. The page keeps its existing freshness rule: stale/offline data
shows `REC —` and hides the counters, even if the server is still recording.
`--live-step-seconds` controls the two Live brightness dwell times in both UIs;
it does not change polling or REC timing. No daemon, IPC or separate collector
is installed.

## Private Tailscale access

The application serves local HTTP. Tailscale Serve provides the separate HTTPS
route inside your tailnet. Use the tailnet HTTPS URL only after its mapping has been configured.
The current development machine already has its 8473 mapping; do not replace it or stop an unknown process. A temporary page
marked **DEMO** is synthetic and must not be treated as a live device session.
Its owner must retire that preview before starting the real board on 8473.

On a new machine, inspect both the local port and existing Serve routes first:

```sh
lsof -nP -iTCP:8473 -sTCP:LISTEN
tailscale serve status
```

If either port/route is already owned, coordinate with its owner or choose a
free port. Once 8473 is available, start the board, then add only its dedicated
HTTPS port (leave other Serve routes unchanged):

```sh
tailscale serve --bg --https=8473 http://127.0.0.1:8473
tailscale serve status
```

Use `https://<tailnet-hostname>:8473/`, replacing the placeholder with the full
DNS hostname printed by Serve. The viewing device must be connected to the
same tailnet and allowed by its access policy. HTTPS/MagicDNS setup may be
required on first use. This uses Serve, not public Funnel. If the local board
uses `--web-port 8474`, point the dedicated Serve route at
`http://127.0.0.1:8474` instead. Remove only this HTTPS route when no longer
needed with `tailscale serve --https=8473 off`; do not reset all Serve settings.
See the [official Serve command reference](https://tailscale.com/docs/reference/tailscale-cli/serve).

## FAQ

- **The port is occupied.** Inspect the listener above. Do not kill an unknown
  process or launch a second real BLE collector; stop the known board first,
  or use an isolated synthetic test on another port.
- **Local page works, tailnet URL does not.** Check `tailscale serve status`,
  its target port, the full hostname, the client's tailnet connection and
  access policy. Include `:8473` in the HTTPS URL.
- **Waiting, stale, offline or blank values.** Authentication alone is not a
  telemetry sample. Wait for valid candidate data; stale values are withheld.
  A stopped HTTP process cannot deliver fresh state; restart explicitly after
  diagnosing the connection. There is no automatic BLE reconnect.
- **REC is off.** Start it with `r` in an interactive TUI, or supply a new
  `--output` file or `--record` at launch. A browser cannot toggle recording. Live and REC
  indicators describe different things.
- **I want an offline demo.** Use `uv run ecoflow-board --demo`.
  The production web CLI deliberately rejects demo mode and demo URL queries.

### Temperature candidate check

Restart the board with `uv run ecoflow-board --record`, let it receive for
30–60 seconds, then press `r` to stop recording. Existing Keychain identity is
reused. Captures include raw signed int32 candidates `cms_batt_temp` (#102),
`bms_min_cell_temp` / `bms_max_cell_temp` (#258/#259), and
`bms_min_mos_temp` / `bms_max_mos_temp` (#260/#261), with explicit presence flags.
These names come from the pinned upstream schema. P511 field #102 reported
48 and the operator confirmed 48°C in a [single-point comparison](validation/2026-12-04-p511-temperature.md).
The other four fields were absent; sensor locations remain unverified.
The TUI shows temperature beside SOC; the web battery card shows the same
`battery.temperature_c` snapshot value. It expires independently after five
seconds and displays `—°C` when missing, stale, or disconnected. No warning
threshold or temperature-based color is applied. `ecoflow-battery-sample` also prints the raw candidates or
`absent` during its bounded capture. Missing values are never filled with zero.

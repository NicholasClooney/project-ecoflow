# EcoFlow BLE probe

A small Python CLI for inspecting an EcoFlow RAPID Pro **20,000mAh / 230W**
(built-in 100W C1 cable, user-reported firmware **6.1.0.1**) from macOS.

**P511 SOC has one limited live App comparison; broader RAPID Pro 230W telemetry
compatibility remains unverified.** This version scans
advertisements and inventories GATT with the default commands. Optional,
explicitly invoked P511/Type7 diagnostics support a public-key exchange and
a separately gated encrypted session for the exact locally evidenced candidate.
The public-key exchange and no-account key-info/auth-status path each succeeded
in a hardware trial. A later owned-account session authenticated successfully and
recorded five SOC candidates displayed as 79.479%; the user reported fresh 79%
readings in the official App before and after that session. This supports only
one SOC point on the same P511 with user-reported firmware 6.1.0.1, at the App's
integer display resolution. It does not establish decimal accuracy or rounding
behavior. See the [sanitized validation record](validation/2026-12-04-p511-soc.md)
for event times and missing App timestamps. Runtime candidates remain unverified;
every future sample needs its own comparison. The only implemented standard
telemetry profile is the Bluetooth standard Battery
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
Installed entry points include `ecoflow-scan`, `ecoflow-probe`, `ecoflow-inspect`,
`ecoflow-type7`, `ecoflow-type7-session`, and `ecoflow-sample` (these three require
the optional `type7` extra).
`uv.lock` records the environment used for offline checks.

On macOS, grant Bluetooth access to the application hosting Python/your terminal
in **System Settings → Privacy & Security → Bluetooth**. The first attempt may
prompt. A denied permission must be changed in Settings; this program cannot
re-request it. CoreBluetooth uses a UUID local to the scanning Mac, not the
device's MAC address. No explicit `pair()` is used.

## One-shot owned-account sampler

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

Add `--check` for offline validation with no scan, connection or ID prompt.
After installation, `.venv/bin/ecoflow-sample` accepts the same arguments.
`--timeout` defaults to 30 seconds per phase; `--listen-seconds` defaults to 20.
An absent target fails before the ID prompt. The same discovered device is reused
for connection; there is no second scan or automatic retry.

Input and raw output must be files directly under this project's `captures/`.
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
arbitrary characteristic values. The scan and default probe do not use control,
firmware, authentication, CCCD or other GATT writes. The separate optional
`type7.py` has the narrow subscription/public-key-write scope documented below.
Scanning uses Bleak's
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
until the relevant power/voltage fields on this exact model are mapped and
independently compared. One successful owned-account session and one SOC point
do not establish those fields. SOC
alone cannot answer those questions. The observations in the existing blog do
not establish a 52W ceiling or diagnose port noise, and this project makes no
such claims. Extending support requires separate field evidence and fresh App
comparisons before expanding the existing bounded authentication/subscription
implementation or its recording allowlist.

## Optional P511/Type7 pre-auth diagnostic

This path is for the exact `EF-P51<serial-suffix>` candidate only. Existing local capture
evidence contains a 40-byte manufacturer record under company ID `0xB5B5`,
protocol byte `0x13`, serial prefix `P511` and flags `0xBE`. Applying the upstream
advertisement parser gives encryption type 7. The measured `0001` service has
write-with-response `0002` and notify `0003`; the additional `0005/0006/0007`
transport is not used. No BAS was found on this candidate. These observations
support a bounded protocol diagnostic, not a claim of firmware compatibility.

Use Python 3.13+, Bleak 3.1.0 (pinned by the `type7` extra), and an operator-supplied local checkout of
[ha-ef-ble at fb709a6](https://github.com/rabits/ha-ef-ble/tree/fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1).
Only five pure codec source files are loaded after SHA-256 verification. Package
initializers, HA integration, Connection/DeviceBase/UnsupportedDevice, diagnostics,
protobuf and `keydata` are not imported. No upstream files are copied into this
repository. Preserve that checkout's Apache-2.0 license and any applicable notices.

```sh
uv sync --python 3.13 --extra type7
uv run python type7.py --device 'EXACT-UUID-FROM-EXISTING-SCAN' \
  --evidence '/path/to/private/scan.jsonl' --upstream '/path/to/pinned/ha-ef-ble'
```

The command above is **offline only**: validate identity evidence, dependency
availability and codec hashes. It does not scan or connect. A changed source file
fails before it can execute. `ECOFLOW_TEST_UPSTREAM=/path/to/pinned/ha-ef-ble
uv run python -m unittest discover -s tests -v` additionally tests the actual
upstream codecs and local ECDH point validation, without Bluetooth.

Only after an explicit live-test instruction, a runner may add
`--execute-key-exchange --timeout 10 --output captures/type7-preauth.jsonl`.
That mode rediscovers the exact selected local UUID and requires its full
serial and fingerprint to match the private evidence. It makes one connection,
checks the exact service/characteristic properties, subscribes to `0003`, and
sends **one** unencrypted Type7 command containing a fresh SECP160r1 public key
(`01 00` plus 40 public-key bytes) to `0002` with response. Raw notifications are
stored with UTC timestamps before parsing. Notifications received before the
write call starts are retained with `response_eligible: false`; they cannot
complete this attempt. A reply arriving after the write starts but before it
finishes can qualify. This timing window does not cryptographically bind a
reply to the request. CRC-invalid and foreign envelopes
never become a successful exchange. The only accepted reply is the reviewed
43-byte layout with status 0, curve selector 0 and a valid SECP160r1 point;
other status/curve/layout values stop the attempt, without fallback or retry.
The status/curve restriction is conservative and has not been tested on the bank.

The run stops after validating the reply. There is **no** key-info request,
user-ID authentication, automatic time sync/ACK, configuration, binding, port
control or firmware message. CoreBluetooth readiness, scan start, target
advertisement, connection, subscription and exchange each get an independent
`--timeout` deadline (maximum 30 seconds). Scan stop and native disconnect each
have a separate five-second cleanup deadline. Async deadlines depend on the
event loop and backend honoring cancellation; synchronous scanner construction
is timed and reported but cannot be preempted by asyncio.

Live Type7 is limited to macOS with the reviewed Bleak 3.1.0 backend. Its public
`disconnect()` skips pending connections, so this adapter uses the existing
CoreBluetooth manager's `disconnect(peripheral)` after the connect await has
unwound. This issues native cancellation for Connecting/Connected/Disconnecting
and waits for the delegate confirmation; the native peripheral must then be
Disconnected. The configured connection timeout is also passed to Bleak. A
timeout or first Ctrl-C follows the same bounded cleanup, without reconnecting.
`connection_cleanup: native_disconnected` records confirmation; `unconfirmed`
means cleanup failed or exceeded its deadline and the attempt failed. A forced
process kill cannot guarantee cleanup. This private-backend integration requires
fresh review before changing Bleak versions.

Discovery retains the scanner before starting it, so cancellation during start
also stops the native scan. `scan_cleanup: native_stopped` requires
`isScanning() == false`; `unconfirmed` fails the attempt and prevents connection.
The callback is removed even if stop fails. There are no automatic retries.

Capture errors are checked before sending and after cleanup, including callbacks
already queued on the event loop. Subscription-time recording failure prevents
the write; cleanup-time recording failure prevents `session_end: preauth_only`.
Normal local disconnect is distinguished from an unexpected disconnect during
the exchange. Success is logged only after cleanup and capture checks. If the
OS presents a pairing request, cancel and stop.

Neither an account User ID nor a password/token is accepted by this phase.
The ephemeral private/shared keys are not logged or saved; the logged request
contains a public key only. `preauth_only` is not authenticated or validated
telemetry. Unknown raw notifications remain unknown, even if a command resembles
the 320W charger's telemetry. This public-key-only command never reads `keydata`
or accepts account identity. The separate encrypted diagnostic below references
an operator-supplied table; this repository does not redistribute it.

The stock unknown-device diagnostic path is not used: its
[UnsupportedDevice.data_parse](https://github.com/rabits/ha-ef-ble/blob/fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1/custom_components/ef_ble/eflib/devices/unsupported.py)
can call `TimeCommands.async_send_all()` and send UTC/RTC updates. P521's fixed
`homeassistant` identity, lowercase auth token and `DisplayPropertyUpload`
mapping also remain specific to its 320W adapter; none are assumed for P511.

## Optional encrypted Type7 diagnostic

The early public-key-only implementation completed one P511 hardware trial
on 2026-12-04. The later no-account trial completed all three stages,
with a two-byte status matching the reviewed layout and confirmed native
disconnect. Neither trial authenticated an account or verified telemetry. A later
2026-12-04 owned-account trial authenticated and produced the limited SOC
comparison recorded [here](validation/2026-12-04-p511-soc.md); this does not certify
the protocol or other telemetry fields. The command below is offline:

```sh
uv sync --python 3.13 --extra type7
uv run python type7_auth.py --device 'EXACT-UUID-FROM-EXISTING-SCAN' \
  --evidence '/path/to/private/scan.jsonl' --upstream '/path/to/pinned/ha-ef-ble'
```

It verifies the same five codec files plus `connection.py` and `keydata.py` from
the fixed checkout. It loads the table **from that local checkout in memory**
and compiles only the verified `_gen_session_key` method from its AST. No
Connection constructor, lifecycle, package initializer or network account helper
is imported. No upstream source or table is copied into this repository or
captures. Keep the upstream Apache-2.0 license and notices with that checkout.

After separate review and a live-test instruction, `--execute-session` enables
exactly one connection and these three requests, each once:

| Stage | Outbound request | Input required | End condition |
| --- | --- | --- | --- |
| ECDH | Simple command `01 00` + ephemeral public key | Fresh local key | Reviewed 43-byte reply and valid curve point |
| Key-info | Simple command `02` | In-memory ECDH key/IV | Exactly 32 encrypted bytes decrypting to 16-byte sRand + 2-byte seed |
| Auth-status | Encrypted V3 `21 → 35`, `35:89`, empty payload | In-memory derived session key | CRC-valid, exactly routed V3 `35 → 21`, `35:89` reply |

No account ID is needed for these stages. After the status reply the run stops
with `auth_status_only`, `authenticated: false`. Status contents are not
interpreted as a binding state. Unknown layouts are not repaired or retried.
The source path is
[Connection._init_ble_session_key and its three stage methods](https://github.com/rabits/ha-ef-ble/blob/fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1/custom_components/ef_ble/eflib/connection.py#L797).

`--execute-session --authenticate-owned-account` additionally prompts through
`getpass` in an interactive terminal for the existing numeric User ID of the
account **already bound to this device in the official App**. There is no ID
argument, environment variable, account API call, password prompt or ID storage.
An echoing input fallback is refused. Offline mode never prompts, even with the
authentication flag. Do not use another account, an email, a guessed/default ID,
or the P521 `homeassistant` exception.

The fourth and final request is encrypted V3 `21 → 35`, `35:86`, using the
standard uppercase MD5 of the supplied User ID plus the exact evidenced serial.
It is sent only after status payload `01 00`, the sole status fixture in the
[pinned upstream auth regression](https://github.com/rabits/ha-ef-ble/blob/fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1/tests/eflib/test_connection_cleanup.py#L276).
This restriction does not infer what that status means for P511. A changed
status stops before the identity-dependent request. Only the exact `35:86`
reply with payload `00` confirms authentication; rejection, unknown reply or
timeout ends the attempt without retry. Ordinary data never confirms it.

Each of the four handshake stages has its own `--timeout` budget (default 20,
maximum 30). After authentication, receive-only capture has a separate
`--listen-seconds` budget (default 5, maximum 30), starting after the matching
successful authentication reply. Handshake time does not consume this window.
This stage does not yet implement hours-long capture. No further requests,
ACK, time sync, configuration, binding, control or firmware writes are made.
The prior fingerprint, UUID, per-phase deadlines, capture health checks and
confirmed CoreBluetooth cleanup remain in force.

Wire notifications are saved in exclusive 0600 UTC JSONL. Keys, IV, sRand, seed,
User ID and decrypted whole packets are never logged or saved, before or after
authentication. Unknown decrypted payloads may contain private information even
when their command set is not `35`. Only stage, routing/command and length
metadata is recorded, with the post-authentication SOC and power/port numeric allowlists below.
Fields outside those allowlists require separate evidence and an explicit recording
allowlist. Original wire evidence remains
private. Saved ciphertext cannot be decrypted later without the deliberately
unsaved session keys. The parser keeps partial frames across the transition from
the auth reply to receive-only capture; later rejection checks use the full
source/destination/subaddress/command route. `authenticated_capture_only` still sets
`telemetry_available: false` and `app_verified: false`.

Type7 live runs refuse a nonempty `BLEAK_LOGGING` environment variable or a DEBUG
effective level on Bleak (including inherited root, disabled parent and explicitly
configured child loggers), before importing Bleak or operating the radio. The pinned macOS backend
logs outbound GATT wire bytes at DEBUG, including encrypted authentication writes.
Unset `BLEAK_LOGGING` and leave Bleak debug logging disabled; do not capture those
third-party wire logs into reports or other tool logs. The CLI does not copy them.

For an existing trusted ID, a previous successful setup of this same owned
account in ha-ef-ble stores `user_id` locally in its config entry and
`.storage/ef_ble.user_id`; inspect it privately, then enter only the number at
the terminal prompt. Do not paste credentials or that storage file into a report.

### Obtain your account ID locally

On macOS, download, verify, and locally harden the GnoX community account tool:

```sh
python3 account_tool.py
```

This separate launcher uses only the Python standard library. It downloads
public HTML into memory, checks the original SHA256, applies the local hardening
described below, then saves a private temporary copy. Verification or hardening
failure writes no page and opens nothing. macOS `open` uses your `.html` file
association: it may open an editor rather than a browser. If so, use your own
trusted browser's **File → Open File** to select the printed, hardened local
file. Do not substitute a newly downloaded or original upstream page.
Download (including interrupted HTTP responses), checksum, hardening, or opening
failures exit unsuccessfully. The launcher accepts no credentials or ID, does not
read browser data, and performs no BLE operation. The temporary directory remains
because opening is asynchronous; after closing the page, delete the directory
printed by the launcher if no longer needed.

The tool is **community software by GnoX, not an official EcoFlow tool**,
recommended by the [ha-ef-ble wiki](https://github.com/rabits/ha-ef-ble/wiki#configuration).
The audited page sends a normal App-account login directly from your browser
to the selected official `https://<region>.ecoflow.com/auth/login` endpoint
and reads `data.user.userId`. It has no external scripts, automatic multi-region
retry, credential logging, or credential storage code; its only localStorage
use is the display theme. Your browser's own password-saving settings still apply.

The original page interpolates runtime API results into HTML. After checking the
original hash, this launcher replaces that result renderer **only in the local
copy**: successful IDs must be ASCII digit strings and are assigned using
`textContent`; errors use a fixed message, never raw server details. The local
transformation also removes the result-template interpolation calls and clears
the password input before invoking the login function. Login exceptions, including
unsupported password encoding before a request, show the same fixed error and
restore the submit button. Upstream password encoding and request behavior are
unchanged. The local region hint directs failures back to the official App;
it does not suggest changing hosts based on hidden server error details.
The password still exists
in browser memory for that request; clearing the field is not memory erasure.
Unexpected replacement counts or a remaining `innerHTML` sink stop the launcher.
The final local file differs from the upstream hash by these reviewed changes;
the recorded hash authenticates the original download before transformation.

In the local page, enter the same account used to bind this P511 in the official
iPhone App. Select that **account's region/host**, not your current location;
the page's Auto option sends email logins to `api.ecoflow.com`, not automatically
to Europe. If the account region is unknown or login fails, stop and confirm
the account details through the official App rather than trying multiple hosts.
Email alone cannot determine the ID; use official account recovery if needed.
Keep credentials and the numeric ID on your own machine: do not send them,
login responses, screenshots, or browser storage to chat. Enter the resulting
ID only at the BLE CLI's hidden prompt. Login confirms the account ID; the
device's matching authentication response is still needed to verify BLE access.
The original local HTML flow previously succeeded for the operator. The hardened
version has offline checks only; no further login is required merely to validate
this change. Server or browser changes may still cause failure. No direct iPhone
UI for displaying the ID is claimed.

The launcher pins [GnoX/gnox.github.io at
`8879f0fb8a6e000a5f97df4d69533dcd32985e82`](https://github.com/GnoX/gnox.github.io/tree/8879f0fb8a6e000a5f97df4d69533dcd32985e82)
and its [user_id.html source](https://github.com/GnoX/gnox.github.io/blob/8879f0fb8a6e000a5f97df4d69533dcd32985e82/user_id.html).
SHA256: `5f7595cc0f28727a44c3f86632ec17ac26f9d2cca6945d2ee63e31d1a91d2b14`.
The fixed tree has no LICENSE/NOTICE, its README contains only the repository
title, and the HTML has no explicit redistribution grant. Therefore this repo
does **not** redistribute that HTML; it supplies the download-and-verify launcher.
The upstream page's attribution remains intact in the downloaded copy.

The [old manual website-login recipe](https://github.com/rabits/ha-ef-ble/wiki#finding-user-id-manually)
is marked obsolete. The shop analytics `user_id` reported in
[issue #130](https://github.com/rabits/ha-ef-ble/issues/130) is not independently
proven equivalent to the App's device-bound ID and is not used by this launcher.
The App-login field is also used by the
[pinned ha-ef-ble login helper](https://github.com/rabits/ha-ef-ble/blob/fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1/custom_components/ef_ble/eflib/login.py).
The BLE CLI itself continues to make no account API calls or password prompts.

### Single SOC candidate and shortest App comparison

After the matching owned-account `35:86 / 00` reply, the receiver can extract
`cms_batt_soc` as a **candidate/unverified** value on its existing SOC path.
The separate power/port candidate path is described below. It requires the exact
captured P521 DisplayPropertyUpload route `02 → 21`, `dsrc=1`, `ddst=0`, `FE:15`,
version `0x13`, exact length, header CRC8 and trailing CRC16. Payload XOR uses
`seq[0]`, as in the
[pinned P521 parser and captured fixture](https://github.com/rabits/ha-ef-ble/blob/fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1/tests/eflib/test_rapid_pro_320.py#L12).
The SOC path reads only protobuf field **262**, wire type **5** (little-endian float32),
following
[DisplayPropertyUpload.cms_batt_soc](https://github.com/rabits/ha-ef-ble/blob/fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1/proto/dev_apl_comm.proto#L2159).
The original P521 fixture yields 88%; this is not evidence that P511 uses the
same layout or field meaning. The separate P511 hardware trial below provides
only single-point evidence for this candidate, not a general mapping validation.

The complete protobuf structure must be well formed. A missing, duplicate,
wrong-wire-type, nonfinite or out-of-range value (outside 0..100) yields no
candidate. Unrelated fields are skipped, never decoded or saved. Other routes,
V3, sentinel/no-CRC variants and malformed packets remain unknown. There is no
fallback, additional request, polling, control or automatic acknowledgement.
Packets before the successful auth reply cannot produce a candidate, including
packets earlier in the same notification. Coalesced or fragmented successors
after that reply remain eligible.

Only the allowed number and its metadata are written as `soc_candidate` with
UTC, `verified: false` and `app_verified: false`. The terminal shows UTC and
`candidate/unverified cms_batt_soc=…%`. A completed run with no eligible frames
explicitly reports `SOC candidates: 0`; that count is **not** a 0% reading.

After review and a separate live-test instruction, prepare this one-shot command
in the approved runner context; enter no ID on the command line:

```sh
uv run python type7_auth.py --device 'EXACT-UUID-FROM-EXISTING-SCAN' \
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

On 2026-12-04, the user ran the fixed launcher and reported fresh **79%** App
readings before and after the Mac session on the same P511 / firmware 6.1.0.1.
The private event record confirms owned-account authentication, five candidates
displayed as **79.479%** from **13:53:37.599Z to 13:53:41.610Z**, and confirmed
native disconnect. The readings are consistent at the App's integer display
resolution for this one SOC point. Exact App UTC times and the App-to-CLI gaps
were not recorded in the supplied evidence; the comparison is user-reported
and sequential, not simultaneous. Five repeated values are one point in one
session, not five independent validations. See the
[sanitized validation record](validation/2026-12-04-p511-soc.md).

This observation does not verify three-decimal precision, the App's rounding
rule, other SOC ranges, other devices/firmware, any power field, or sustained
capture. Keep `candidate/unverified`, `verified: false`, `app_verified: false`
and `telemetry_available: false` unchanged in runtime output; this historical
comparison does not certify future samples.

### Passive total-power and port candidates

The same authenticated session also records an explicit, **unverified P521
candidate** allowlist from `DisplayPropertyUpload`. This is source-supported
parsing, not a P511 hardware validation. It shares the SOC path's exact V19
route, size limit, length, CRC8/CRC16 and sequence-byte XOR checks. No telemetry
request, ACK, configuration, time update or control write is added.

| Candidate label | Protobuf field | Candidate values / units from P521 |
| --- | --- | --- |
| `pow_in_sum_w` | 3, wire 5 | Total input W |
| `pow_out_sum_w` | 4, wire 5 | Total output W |
| `C1` | 852, wire 2 | `usb_pow` #1 W, `usb_vol` #2 V, `usb_amp` #3 A |
| `C2` | 856, wire 2 | Same three optional float32 values |
| `C3` | 853, wire 2 | Same three optional float32 values |
| `C4` | 854, wire 2 | Same three optional float32 values |
| `A1` | 855, wire 2 | Same three optional float32 values |
| `Pogo` | 857, wire 2 | Same three optional float32 values |

Nested numeric fields use wire 5 (little-endian float32). Definitions and labels
come from the fixed
[DisplayPropertyUpload / UsbRealDisplayInfo schema](https://github.com/rabits/ha-ef-ble/blob/fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1/proto/dev_apl_comm.proto)
and
[P521 device mapping](https://github.com/rabits/ha-ef-ble/blob/fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1/custom_components/ef_ble/eflib/devices/rapid_pro_320.py).
Unlike the upstream P521 display, this recorder does **not** apply `abs()` or
rounding: JSONL preserves the decoded float32 including negative values and
`-0.0`. No P511 multiplier, sign/direction meaning, physical port count, or
mapping of `C1` to the built-in cable is assumed. W/V/A are candidate P521 unit
labels. A nonzero voltage or zero power does not establish flow direction.

One `power_candidate` event contains only present readings from one frame,
each with its field number, optional subfield/port label, signed `value` and
candidate `unit`. Missing numbers/ports are omitted; an empty port message does
not become three zeroes. Nothing is carried forward from previous frames. All
readings share `frame_timestamp_utc` (local decoding observation time),
`frame_sequence` (zero-based candidate-frame ordinal in this session), and
`device_sequence` (little-endian V19 sequence). SOC emitted from that same frame
carries the same three fields. These are not device measurement timestamps or
App times. The usual JSONL UTC, elapsed time and event sequence remain present.
The metadata stays `evidence_model: P521`, `p511_mapping: unverified`,
`verified: false`, and `app_verified: false`.

The power path validates the entire outer message and every allowlisted nested
port message. A duplicate allowlisted field (including an empty repeated port),
wrong wire type, truncated/oversized wire value, malformed message, NaN or
infinity rejects the **whole power candidate**, never leaving partial readings.
SOC, if present, must also be unique, wire 5 and within 0..100 for that power
candidate. Finite power/voltage/current values are kept without imposing a
speculative P511 range. Unknown fields are boundary-checked and skipped without
saving their contents. The existing independent SOC-only parser and its behavior
remain available; power-field rejection does not retroactively invalidate an
otherwise valid SOC-only reading. Authentication failure cannot emit either
candidate. Empty/invalid power results explicitly finish with
`power candidate frames: 0`; this means no candidate, not zero watts.

After review and a live-test instruction, use the existing account tool only if
the operator needs their account ID; there is no new login or launcher. The
operator supplies the number privately at the original hidden prompt, with no
assumption that an ID is cached. Prepare one stable physical setup and this
single authenticated receive-only session on the user's Mac:

```sh
uv sync --python 3.13 --extra type7
uv run python type7_auth.py --device 'EXACT-UUID-FROM-EXISTING-SCAN' \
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

Before an account session, the same entry point can diagnose discovery without
credentials, a connection or any GATT writes. Use the same device, evidence,
upstream and timeout options, replace the two execution/authentication flags
with `--execute-discovery`, and choose another new output path. The flags are
mutually exclusive. This does not reserve the device for a later session.

Both modes record `phase` start/completion/failure, `budget_s`, monotonic
`duration_s`, and only the exception type on failure. `scanner_create` has a
null budget because it is synchronous. Readiness, scanning, first advertisement,
selected identifier, complete P511 identity match and confirmed scan stop are
distinct. `discovery_summary` contains aggregate advertisement/selected counts
and name/identity booleans, without nearby names, UUIDs or manufacturer payloads.
The encrypted CLI prints the phase and aggregate summary to stderr. A
`target_advertisement` timeout with advertisements > 0 and selected = 0 means
the selected target was not observed in that window; it does not identify why
the target was absent or justify relaxing the identity check.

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

## Offline checks

```sh
uv run python -m unittest discover -s tests -v
uv run python -m compileall -q capture.py scan.py probe.py protocol.py display.py soc.py type7_auth.py
uv run python scan.py --help
uv run python probe.py --help
```

Tests inject reads and clocks; no Bluetooth radio or official App is used.
They cover protocol refusal, standard SOC polling, invalid frames, disconnects,
read timeouts, raw-data preservation, offline decoding, private exclusive file
creation, payload-free scan stdout, scan deadline vs internal errors, and
connection cleanup failures in both GATT-only and BAS sessions. Type7 regressions
exercise the installed Bleak scan helper and CoreBluetooth client/manager with
synthetic native objects (never allocating a native radio manager), including
pending-connect cancellation, internal/external deadline races, missing native
confirmation, early/stale replies, and subscription/cleanup capture errors.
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


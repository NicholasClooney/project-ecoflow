# Protocol boundaries and candidate fields

[Project overview](../README.md)

## Public-key-only diagnostic

This path validates privately selected P511/Type7 identity evidence: a 40-byte
manufacturer record under company ID `0xB5B5`, protocol byte `0x13`, serial
prefix `P511` and flags `0xBE` (encryption type 7). The local name must be
`EF-P51` followed by the last four ASCII characters of that record's serial.
No operator-specific name or serial suffix is embedded in this repository.
Fresh discovery must match the complete serial and local identifier in the
private selection evidence. Other units remain unverified. The selected `0001` service
must expose write-with-response `0002` and notify `0003`; the additional
`0005/0006/0007` transport is not used. These are strict diagnostic boundaries,
not a firmware compatibility claim. See the [earlier trials](validation/2026-12-04-early-trials.md).

Use Python 3.13+, Bleak 3.1.0 (pinned by the default dependencies), and an operator-supplied local checkout of
[ha-ef-ble at fb709a6](https://github.com/rabits/ha-ef-ble/tree/fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1).
Only five pure codec source files are loaded after SHA-256 verification. Package
initializers, HA integration, Connection/DeviceBase/UnsupportedDevice, diagnostics,
protobuf and `keydata` are not imported. No upstream files are copied into this
repository. Preserve that checkout's Apache-2.0 license and any applicable notices.

```sh
uv sync --python 3.13
uv run ecoflow-type7 --device 'EXACT-UUID-FROM-EXISTING-SCAN' \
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

The default command validates local evidence and codecs offline:



```sh
uv sync --python 3.13
uv run ecoflow-type7-session --device 'EXACT-UUID-FROM-EXISTING-SCAN' \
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
metadata is recorded, with the post-authentication SOC, power/port and raw battery numeric allowlists below.
Fields outside those allowlists require separate evidence and an explicit recording
allowlist. Original wire evidence remains
private. Saved ciphertext cannot be decrypted later without the deliberately
unsaved session keys. The parser keeps partial frames across the transition from
the auth reply to receive-only capture; later rejection checks use the full
source/destination/subaddress/command route. `authenticated_capture_only` still sets
`telemetry_available: false` and `app_verified: false`.

## SOC candidates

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
same layout or field meaning. The [P511 SOC trial](validation/2026-12-04-p511-soc.md) provides only
single-point evidence, not a general mapping validation.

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

## Power and port candidates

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

## Raw battery candidates

The same authenticated receive window can emit `battery_candidate` events from
the generic `DisplayPropertyUpload` schema:

| Field | Number | Encoded type |
| --- | --- | --- |
| `pow_get_bms` | 158 | Signed float32, wire 5 |
| `bms_chg_dsg_state` | 281 | uint32, wire 0 |
| `cms_chg_dsg_state` | 282 | uint32, wire 0 |
| `cms_max_chg_soc` | 270 | uint32, wire 0 |

These are raw values: P511 units, signs and state enums remain unverified.
No state interpretation or scaling is applied. A valid display frame with all
four fields absent emits an empty readings list and explicit false presence
flags; missing values do not become zero. Invalid or duplicate allowlisted
fields reject the frame's power and battery candidates. Battery, SOC and power
from the same frame share the observation timestamp and frame ordinal.
`ecoflow-battery-sample` uses the same bounded sampler and arguments as
`ecoflow-sample`; it adds no requests or continuous sampling.

See [sampling and evidence](sampling.md), [account ID handling](account.md),
[troubleshooting](troubleshooting.md), and the [historical validation index](validation/README.md).

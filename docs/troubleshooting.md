# Discovery, permissions and troubleshooting

[Project overview](../README.md)

## Bluetooth permission

On macOS, grant Bluetooth access to the application hosting Python/your terminal
in **System Settings → Privacy & Security → Bluetooth**. The first attempt may
prompt. A denied permission must be changed in Settings; this program cannot
re-request it. CoreBluetooth uses a UUID local to the scanning Mac, not the
device's MAC address. No explicit `pair()` is used.

## No selected target

`ecoflow-scan --service-uuid UUID` is a repeatable optional filter. macOS 12.0–12.2
requires a service filter unless packaged with `py2app`; modern macOS does not.
`ecoflow-probe` rescans to resolve the selected device; pass the same repeatable
`--service-uuid UUID` option to it on those older versions. Both commands forward
the filter to Bleak. Filtering can hide devices that do not advertise the chosen
service; no service filter has been verified for this RAPID Pro. These older
macOS versions have not been tested by this project.
An empty scan is not proof that the device lacks BLE. Recheck power, proximity, permissions and advertising state.

Before an account session, the same entry point can diagnose discovery without
credentials, a connection or any GATT writes. Use
`ecoflow-type7-session --execute-discovery` with the same device, evidence,
upstream and timeout options and choose a new output path. Discovery mode is
mutually exclusive with `--execute-session` and `--authenticate-owned-account`. This does not reserve the device for a later session.

Discovery and session modes record `phase` start/completion/failure, `budget_s`, monotonic
`duration_s`, and only the exception type on failure. `scanner_create` has a
null budget because it is synchronous. Readiness, scanning, first advertisement,
selected identifier, complete P511 identity match and confirmed scan stop are
distinct. `discovery_summary` contains aggregate advertisement/selected counts
and name/identity booleans, without nearby names, UUIDs or manufacturer payloads.
The encrypted CLI prints the phase and aggregate summary to stderr. A
`target_advertisement` timeout with advertisements > 0 and selected = 0 means
the selected target was not observed in that window; it does not identify why
the target was absent or justify relaxing the identity check.

## Standard Battery Service and pairing

If `telemetry_profile` is `bluetooth-battery-service`, standard, read-only SOC
polling is available with an explicit opt-in.

The GATT `read` property does not prove that a value is accessible without
pairing. Reading BAS can cause CoreBluetooth to display a **system pairing
request**, despite this program never calling `pair()`. If that appears, cancel
the pairing request and stop this run with Ctrl-C; do not approve it as part of
this probe. If even triggering a prompt is outside the authorized scope, do not
run BAS capture until this exact device is known to allow unpaired reads.

```sh
uv run ecoflow-probe --device 'UUID-FROM-THIS-MAC' \
  --capture battery-service --seconds 60 --interval 5 --output captures/soc.jsonl
```

If absent or ambiguous, capture exits **3** before any characteristic read.
Matching EcoFlow/Nordic UART UUIDs alone never authorizes proprietary traffic.
There is deliberately no arbitrary write, authentication payload or force flag.

## Debug logging refusal

Type7 live runs refuse a nonempty `BLEAK_LOGGING` environment variable or a DEBUG
effective level on Bleak (including inherited root, disabled parent and explicitly
configured child loggers), before importing Bleak or operating the radio. The pinned macOS backend
logs outbound GATT wire bytes at DEBUG, including encrypted authentication writes.
Unset `BLEAK_LOGGING` and leave Bleak debug logging disabled; do not capture those
third-party wire logs into reports or other tool logs. The CLI does not copy them.

## Cleanup failures

An unconfirmed scan stop prevents a connection. An unconfirmed native disconnect
fails the attempt. There are no automatic retries; see the
[bounded cleanup behavior](protocol.md#public-key-only-diagnostic).

## Account-page problems

See the [account tool guide](account.md) for file associations, account regions,
verification failures and browser login errors. Keep credentials and IDs local.

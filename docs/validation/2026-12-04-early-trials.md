# Early transport and login checkpoints, 2026-12-04

[Validation index](README.md)

These records were moved from the project README. They describe earlier
checkpoints and do not certify the current package or future samples.

## Initial scan and offline checks

At the initial development checkpoint, 12 offline tests passed with Python
3.13.13 / Bleak 3.1.0. An independent runner also exercised the development
scanner on the operator's Mac with Python 3.12.11 / Bleak 3.1.0 at
2026-12-04T11:42:18Z–11:42:33Z: 55 unique devices, no confirmed EcoFlow
candidate, exit 0 (`scan_only`). No device was connected, no telemetry was
read, and no App comparison passed. Scanning was then paused for the user to
wake and identify the target. This is transport evidence only, not a product
compatibility result.

## Type7 trials

The selected P511 advertised a 40-byte record under company ID `0xB5B5`,
protocol byte `0x13`, prefix `P511` and flags `0xBE`. The measured `0001`
service exposed write-with-response `0002` and notify `0003`. No standard
Battery Service was found on this candidate. These observations motivated the
strict diagnostic identity and transport checks; they did not establish
firmware compatibility.

The early public-key-only implementation completed one P511 hardware trial
on 2026-12-04. The later no-account trial completed all three stages,
with a two-byte status matching the reviewed layout and confirmed native
disconnect. Neither trial authenticated an account or verified telemetry. A later
2026-12-04 owned-account trial authenticated and produced the limited SOC
comparison recorded [here](2026-12-04-p511-soc.md); this does not certify
the protocol or other telemetry fields.

## Account-page checkpoint

The original local HTML flow previously succeeded for the operator. The hardened
version has offline checks only; no further login is required merely to validate
this change. Server or browser changes may still cause failure.


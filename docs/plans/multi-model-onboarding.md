# Future plan: onboarding other EcoFlow models

Status: **Parked — not scheduled for implementation.**

Recorded: 2026-12-04. This is a future direction, not a current capability or delivery commitment.

## Goal

Let owners of other EcoFlow models determine what this project can safely do with their device, gather useful evidence, and contribute model support without needing an AI coding assistant.

Do not assume that P511 fields, port mappings, state codes, or authentication apply to another model. Upstream support is a starting point, not proof of compatibility with a particular device and firmware.

## Proposed user paths

| Device support | User path |
| --- | --- |
| Verified model | Select the device, authenticate locally, and run the board. |
| Unverified model with upstream support | Use the matching adapter and compare candidate readings with the official app. |
| Unknown model or protocol | Gather advertisements and GATT metadata, then assess whether further protocol work is possible. |

Report capabilities separately: discovered, connected, authenticated, telemetry received, and individual fields verified. Avoid a single misleading “supported” label. Missing values remain missing; candidate interpretations remain explicit.

## Delivery: CLI first, optional skill later

The project should own the diagnostic logic. Documentation guides ordinary users; an optional skill could later help an AI assistant run the same CLI, interpret reports, consult upstream sources, and develop adapters.

Possible commands below are proposals, **not existing entry points**:

- `uv run ecoflow-discover`: select a nearby device and show recognition and support status.
- `uv run ecoflow-diagnose`: inspect advertisements and GATT, then use a matching, reviewed protocol adapter for local authentication and passive telemetry where available. Stop at unsupported protocol boundaries rather than trying arbitrary model commands.
- `uv run ecoflow-report`: produce a reviewable, sanitized report from local evidence for a GitHub issue. No automatic upload.

Guide users through a small comparison: official app SOC, firmware, connected input/output ports, and contemporaneous readings. Record discrepancies and the limits of the comparison.

## Architecture direction

- Shared transport: discovery, connection, supported authentication, and receiving messages.
- Model adapters: fields, units, port layout, state interpretations, and supported protocol variants.
- Shared presentation: terminal and web views consume normalized adapter output.

Reuse common protocol components where evidence supports it. Models with different protocols may require a separate transport implementation.

## Evidence and privacy

Maintain a support matrix with model, firmware, verified capabilities, unverified areas, and links to validation evidence. Include P511 under the same standard as future models.

Keep private local captures separate from shareable reports. Reports must exclude account information, serial numbers, device identifiers, and authentication secrets. Unknown payloads may contain identifiers; do not assume that a telemetry route makes an entire payload safe to publish. Clearly identify omitted data and do not describe redacted records as complete raw captures.

## Smallest future slice

1. One `ecoflow-diagnose` command using existing discovery and diagnostic building blocks.
2. An unknown-model guide and a support matrix.
3. A GitHub issue template for sanitized diagnostic results and app comparisons.

Separate discovery/report commands and an AI skill are optional later additions. Implementation remains unscheduled.

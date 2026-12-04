# P511 input cycling and SOC discrepancy

Date: 2026-12-04. All times below are UTC.

## Setup and evidence

EcoFlow RAPID Pro 20,000 mAh / 230 W (P511), firmware 6.1.0.1,
80% charge limit, C2 external input and built-in C1 supplying a MacBook Pro.
The user observed recurring Charging → Discharging → Charging while connected.

Source: an operator-retained private board JSONL recording, omitted from the
public repository. To repeat this analysis, make a new board recording with
the setup above, group SOC/power/battery events by `frame_sequence`, and use
the timestamp and integration methods below. The original measurements cannot
be independently reproduced from this summary alone.
It contains 1,450 JSONL events, 1,040,645 bytes, spanning
17:03:45.395–17:08:37.860 (292.465 seconds). SOC, power, and battery state
were aligned by the same `frame_sequence`: 290 complete groups, without
interpolating missing fields. Maximum interval between populated groups was
1.237 seconds. No malformed JSON or recorded error events were found;
this candidate-only format cannot exclude lower-level losses or parsing failures.

## Timeline

Intervals end at the first sample of the next state, or the final sample.
Transition timing is resolved to approximately one second. First and last
intervals are truncated by recording boundaries, not complete cycles.

| Interval | Duration | State | Input W | Output W | Reported SOC % |
| --- | ---: | --- | ---: | ---: | --- |
| 17:03:45.395–17:04:35.643 | 50.248 s | 1 / Discharging | 0 | 14.0–50.2 | 79.999 |
| 17:04:35.643–17:06:12.433 | 96.790 s | 2 / Charging | 1.0–94.5 | 2.0–56.2 | 80.019 |
| 17:06:12.433–17:08:01.857 | 109.424 s | 1 / Discharging | 0 | 12.0–44.2 | 80.009 → 79.999 |
| 17:08:01.857–17:08:37.860 | 36.003 s | 2 / Charging | 1.0–56.8 | 12.1–46.2 | 80.009–80.019 |

State labels reflect observed P511 behavior, not a verified official enum.
All 159 zero-input groups reported state 1; all 131 positive-input groups
reported state 2. Total observed durations: 159.672 seconds in state 1 and
132.793 seconds in state 2.

C1 remained at 20.1–20.2 V with positive delivered output throughout sampled
groups; there was no sampled output interruption. Its signed protocol power
was negative. C2 appeared during positive-input intervals, starting near 5 V
and 1 W and later reaching about 20 V. C2 V/A/W fields were absent during
zero-input intervals; absence is not independently a measured zero voltage.
C3/C4 were absent. The charge-limit field remained 80 throughout.

## Energy calculation

For each zero-input sample, hold its output power until the next sample:
`output_energy_Wh = sum(output_W[i] * (time[i+1] - time[i])) / 3600`.
This includes the final approximately one-second interval before input recovery.

| Zero-input interval | Mean output | Delivered energy | Fraction of nominal 72 Wh capacity |
| --- | ---: | ---: | ---: |
| First, 50.248 s | 28.238 W | 0.394145 Wh | 0.547 percentage points |
| Second, 109.424 s | 28.341 W | 0.861435 Wh | 1.196 percentage points |

Trapezoidal integration gives 0.394999 Wh and 0.858746 Wh respectively,
so this sampling choice does not explain the discrepancy. The second interval
would consume roughly 1.2 percentage points of nominal energy capacity if
the battery supplied all output, before conversion losses. Reported SOC fell
only about 0.01 percentage points. Nominal capacity is not a measured usable
capacity, and a SOC estimate need not track energy percentage exactly; this
calculation is an approximate consistency check, not a calibrated capacity test.

Combined zero-input output was 1.255581 Wh (about 1.744 nominal percentage
points). This is not the session's net depletion: intervening input can
replenish energy. Do not infer exact battery cycling losses or wear from it.

## Later independent user observation

After analysis of this recording, the user watched a later zero-input episode
and confirmed that the charger's own display also showed 0 W while the board
showed Discharging. The limit was still 80%. No precise timestamp, calibrated
external meter trace, or synchronized recording was supplied for that observation.
It corroborates input cessation but must not be presented as a simultaneous
external measurement of the 109-second interval above.

## Conclusions

1. The device intermittently stops reported external input while continuing to
   supply a connected load. The later charger-display observation independently
   supports actual input cessation, subject to display resolution and accuracy.
2. With no other external supply, continued output during actual input cessation
   must draw energy from the battery.
3. The BLE SOC change is markedly smaller than the energy implied by that
   output. It did not plausibly track short-term energy consumption in this
   observation and cannot establish that actual stored energy stayed at 80%.

This does **not** establish fabricated percentages. Possible explanations
include delayed or filtered SOC, special behavior around the upper limit,
or incomplete interpretation of the upstream-derived field. Input interruption
could relate to limit control or input negotiation; its cause is unproven.
No physical bypass topology or cell-side power was measured.

Official support for pass-through charging is not a documented guarantee of
continuous input or zero cell cycling at a configured charge limit:
[EcoFlow product FAQ](https://www.ecoflow.com/us/support/faq?category=ecoflow-rapid-pro-power-bank-20-000mah-230w-100w-built-in-cable).
The product's nominal capacity is 72 Wh:
[EcoFlow product page](https://us.ecoflow.com/products/ecoflow-rapid-pro-power-bank-20000mah-230w-100w-built-in-cable).

## Publication guidance and next test

Share summarized measurements and methodology, not private
captures, account data, serial numbers, or device identifiers. Distinguish BLE
measurements, later user observations, and conditional physical inferences.
Do not claim fake SOC, a proven firmware defect, or absence of all pass-through support.

A proposed but **not yet performed** comparison is raising the charge limit to
90% with the same supply/load while SOC is still near 80%, then checking whether
input cycling persists. This tests association with the upper limit; it does
not by itself resolve SOC accuracy or prove a hardware bypass path.

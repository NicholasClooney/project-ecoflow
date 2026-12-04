# P511 temperature observation — 2026-12-04

A local authenticated, passive recording covered 21:05:12.564–21:05:42.602 UTC.
Of 89 battery candidate events, 29 contained protobuf field #102
(`cms_batt_temp`, signed int32). All 29 values were 48; the other 60 events
omitted the field. Omission is not a zero reading.

The operator subsequently confirmed “yes 48c it is”. This supports interpreting
#102 as a Celsius temperature for this P511 at this observed point. The exact
comparison display/source and its timestamp were not separately recorded;
this is an operator-confirmed single-point comparison, not a calibrated test.
The upstream RAPID Pro 320W adapter names this field `cell_temperature`.
The physical sensor location and behavior over a wider range remain unverified.

Fields #258/#259 (`bms_min_cell_temp` / `bms_max_cell_temp`) and #260/#261
(`bms_min_mos_temp` / `bms_max_mos_temp`) were absent throughout. The capture
had no malformed JSON records. No temperature threshold or causal connection
to input interruptions was established.

The parser and private recording preserve these numeric candidates and explicit
presence flags. UI placement is pending; no temperature display was added in
this checkpoint. Private capture names, device/account identifiers and raw
captures are excluded from this report.

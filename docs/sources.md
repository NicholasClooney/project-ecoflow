# Sources and reuse boundary

[Project overview](../README.md)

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

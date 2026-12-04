"""The existing unverified SOC candidate, sharing strict DisplayProperty framing."""

import math
import struct

from ecoflow_ble.display import DISPLAY_ROUTE, display_payload, wire_fields

SOC_FIELD = 262


def _soc_field(payload):
    """Keep the original SOC-only allowlist and its entire-message validation."""
    value, seen = None, False
    for field, wire_type, data in wire_fields(payload):
        if field == SOC_FIELD:
            if seen or wire_type != 5:
                raise ValueError("Ambiguous or changed SOC field")
            seen = True
            value = struct.unpack("<f", data)[0]
    if value is None or not math.isfinite(value) or not 0 <= value <= 100:
        return None
    return value


def candidate_soc(raw, codecs):
    """Return only a finite 0..100 float, or None; caller gates authentication."""
    payload = display_payload(raw, codecs)
    if payload is None:
        return None
    try:
        return _soc_field(payload)
    except (ValueError, struct.error):
        return None

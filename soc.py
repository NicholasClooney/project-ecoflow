"""One unverified SOC candidate from the pinned P521 DisplayPropertyUpload layout.

Evidence: ha-ef-ble fb709a6, proto/dev_apl_comm.proto field 262 (float), and
tests/eflib/test_rapid_pro_320.py display_packet. No other values are decoded.
"""

import math
import struct

SOC_FIELD = 262
DISPLAY_ROUTE = bytes([0x02, 0x21, 0x01, 0x00, 0xFE, 0x15])


def _varint(data, pos):
    value = 0
    for index in range(10):
        if pos >= len(data):
            raise ValueError("Truncated varint")
        byte = data[pos]
        pos += 1
        if index == 9 and byte > 1:
            raise ValueError("Oversized varint")
        value |= (byte & 0x7F) << (7 * index)
        if not byte & 0x80:
            if index and byte == 0:
                raise ValueError("Noncanonical varint")
            return value, pos
    raise ValueError("Unterminated varint")


def _soc_field(payload):
    """Skip unrelated fields without decoding them; validate the entire message."""
    pos, value, seen = 0, None, False
    while pos < len(payload):
        tag, pos = _varint(payload, pos)
        field, wire_type = tag >> 3, tag & 7
        if not 1 <= field < (1 << 29):
            raise ValueError("Invalid protobuf field number")
        if field == SOC_FIELD:
            if seen or wire_type != 5 or pos + 4 > len(payload):
                raise ValueError("Ambiguous or changed SOC field")
            seen = True
            value = struct.unpack_from("<f", payload, pos)[0]
        if wire_type == 0:
            _, pos = _varint(payload, pos)
        elif wire_type in (1, 5):
            pos += 8 if wire_type == 1 else 4
        elif wire_type == 2:
            size, pos = _varint(payload, pos)
            pos += size
        else:
            raise ValueError("Unreviewed protobuf wire type")
        if pos > len(payload):
            raise ValueError("Truncated protobuf field")
    if value is None or not math.isfinite(value) or not 0 <= value <= 100:
        return None
    return value


def candidate_soc(raw, codecs):
    """Return only a finite 0..100 float, or None; caller must gate authentication.

    Require the captured V19/XOR route AND both CRCs. The broader upstream
    sentinel/no-CRC and other routing variants are deliberately not inferred.
    """
    if (not 20 <= len(raw) <= 4096 or raw[:2] != b"\xaa\x13"
            or raw[12:18] != DISPLAY_ROUTE
            or len(raw) != 20 + int.from_bytes(raw[2:4], "little")
            or codecs.crc8(raw[:4]) != raw[4]
            or codecs.crc16(raw[:-2]) != int.from_bytes(raw[-2:], "little")):
        return None
    payload = bytes(byte ^ raw[6] for byte in raw[18:-2])
    try:
        return _soc_field(payload)
    except (ValueError, struct.error):
        return None

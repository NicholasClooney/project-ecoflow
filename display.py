"""Strict P521 DisplayPropertyUpload candidates; P511 meanings are unverified.

Only allowlisted finite float32 values leave this module. No abs(), scaling,
rounding, physical-port assignment or direction inference is applied.
"""

import math
import struct

DISPLAY_ROUTE = bytes([0x02, 0x21, 0x01, 0x00, 0xFE, 0x15])
TOTAL_FIELDS = {3: "pow_in_sum_w", 4: "pow_out_sum_w"}
PORT_FIELDS = {852: "C1", 856: "C2", 853: "C3", 854: "C4", 855: "A1", 857: "Pogo"}
PORT_VALUES = {1: ("usb_pow", "W"), 2: ("usb_vol", "V"), 3: ("usb_amp", "A")}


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



def wire_fields(payload):
    """Validate wire boundaries; expose slices without interpreting unknown data."""
    pos = 0
    while pos < len(payload):
        tag, pos = _varint(payload, pos)
        field, wire_type = tag >> 3, tag & 7
        if not 1 <= field < (1 << 29):
            raise ValueError("Invalid protobuf field number")
        start = pos
        if wire_type == 0:
            _, pos = _varint(payload, pos)
        elif wire_type in (1, 5):
            pos += 8 if wire_type == 1 else 4
        elif wire_type == 2:
            size, pos = _varint(payload, pos)
            start = pos
            pos += size
        else:
            raise ValueError("Unreviewed protobuf wire type")
        if pos > len(payload):
            raise ValueError("Truncated protobuf field")
        yield field, wire_type, payload[start:pos]


def display_payload(raw, codecs):
    """Require exact V19 route, length, both CRCs, then undo sequence-byte XOR."""
    if (not 20 <= len(raw) <= 4096 or raw[:2] != b"\xaa\x13"
            or raw[12:18] != DISPLAY_ROUTE
            or len(raw) != 20 + int.from_bytes(raw[2:4], "little")
            or codecs.crc8(raw[:4]) != raw[4]
            or codecs.crc16(raw[:-2]) != int.from_bytes(raw[-2:], "little")):
        return None
    return bytes(byte ^ raw[6] for byte in raw[18:-2])


def _float32(data, wire_type):
    if wire_type != 5:
        raise ValueError("Changed numeric wire type")
    value = struct.unpack("<f", data)[0]
    if not math.isfinite(value):
        raise ValueError("Nonfinite candidate")
    return value


def candidate_power(raw, codecs):
    """Return one frame's present power/port readings, or None.

    Reject the whole power candidate on duplicate/invalid allowlisted fields,
    including SOC. Unknown fields are only boundary-checked and skipped. Absent
    fields/empty port messages never become zero readings. Authentication is
    the caller's responsibility.
    """
    payload = display_payload(raw, codecs)
    if payload is None:
        return None
    readings, seen = [], set()
    try:
        for field, wire_type, data in wire_fields(payload):
            if field not in TOTAL_FIELDS and field not in PORT_FIELDS and field != 262:
                continue
            if field in seen:
                raise ValueError("Duplicate allowlisted field")
            seen.add(field)
            if field == 262:
                if not 0 <= _float32(data, wire_type) <= 100:
                    raise ValueError("Out-of-range SOC")
            elif field in TOTAL_FIELDS:
                readings.append(dict(field=TOTAL_FIELDS[field], field_number=field,
                                     value=_float32(data, wire_type), unit="W"))
            else:
                if wire_type != 2:
                    raise ValueError("Changed port wire type")
                nested_seen = set()
                for subfield, subwire, subdata in wire_fields(data):
                    if subfield not in PORT_VALUES:
                        continue
                    if subfield in nested_seen:
                        raise ValueError("Duplicate port value")
                    nested_seen.add(subfield)
                    name, unit = PORT_VALUES[subfield]
                    readings.append(dict(port=PORT_FIELDS[field], field=name, field_number=field,
                                         subfield_number=subfield, value=_float32(subdata, subwire), unit=unit))
    except (ValueError, struct.error):
        return None
    return readings or None

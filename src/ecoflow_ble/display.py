"""Strict P521 DisplayPropertyUpload candidates; P511 meanings are unverified.

Candidate values are allowlisted finite float32/uint32 scalars. Diagnostics expose
validated routes, structural metadata and reviewed scalar encodings only. No abs(),
scaling, rounding, physical-port assignment or direction inference is applied.
"""

import math
import struct

DISPLAY_ROUTE = bytes([0x02, 0x21, 0x01, 0x00, 0xFE, 0x15])
TOTAL_FIELDS = {3: "pow_in_sum_w", 4: "pow_out_sum_w"}
PORT_FIELDS = {852: "C1", 856: "C2", 853: "C3", 854: "C4", 855: "A1", 857: "Pogo"}
PORT_VALUES = {1: ("usb_pow", "W"), 2: ("usb_vol", "V"), 3: ("usb_amp", "A")}
BATTERY_FIELDS = {102: ("cms_batt_temp", "int32"),
                  258: ("bms_min_cell_temp", "int32"),
                  259: ("bms_max_cell_temp", "int32"),
                  260: ("bms_min_mos_temp", "int32"),
                  261: ("bms_max_mos_temp", "int32"),
                  158: ("pow_get_bms", "float32"),
                  281: ("bms_chg_dsg_state", "uint32"),
                  282: ("cms_chg_dsg_state", "uint32"),
                  270: ("cms_max_chg_soc", "uint32")}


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



def wire_entries(payload):
    """Validate boundaries and retain each exact protobuf field encoding."""
    pos = 0
    while pos < len(payload):
        encoded_start = pos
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
        yield field, wire_type, payload[start:pos], payload[encoded_start:pos]


def wire_fields(payload):
    """Validate wire boundaries; expose slices without interpreting unknown data."""
    for field, wire_type, data, _ in wire_entries(payload):
        yield field, wire_type, data


def validated_route(raw, codecs):
    """Read routing bytes only after validating a supported V3/V19 envelope."""
    if (not 20 <= len(raw) <= 4096 or raw[:2] not in (b"\xaa\x03", b"\xaa\x13")
            or len(raw) != 20 + int.from_bytes(raw[2:4], "little")
            or codecs.crc8(raw[:4]) != raw[4]
            or codecs.crc16(raw[:-2]) != int.from_bytes(raw[-2:], "little")):
        return None
    return raw[12:18]


def display_payload(raw, codecs):
    """Require exact V19 route, length, both CRCs, then undo sequence-byte XOR."""
    if validated_route(raw, codecs) != DISPLAY_ROUTE or raw[1] != 0x13:
        return None
    return bytes(byte ^ raw[6] for byte in raw[18:-2])


def _float32(data, wire_type):
    if wire_type != 5:
        raise ValueError("Changed numeric wire type")
    value = struct.unpack("<f", data)[0]
    if not math.isfinite(value):
        raise ValueError("Nonfinite candidate")
    return value


def _candidate_readings(raw, codecs):
    """Return one valid frame's present readings, or None if invalid.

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
            if (field not in TOTAL_FIELDS and field not in PORT_FIELDS
                    and field not in BATTERY_FIELDS and field != 262):
                continue
            if field in seen:
                raise ValueError("Duplicate allowlisted field")
            seen.add(field)
            if field == 262:
                if not 0 <= _float32(data, wire_type) <= 100:
                    raise ValueError("Out-of-range SOC")
            elif field in BATTERY_FIELDS:
                name, value_type = BATTERY_FIELDS[field]
                if value_type == "float32":
                    value = _float32(data, wire_type)
                elif value_type == "int32":
                    value = _int32(data, wire_type)
                else:
                    if wire_type != 0:
                        raise ValueError("Changed uint32 wire type")
                    value, _ = _varint(data, 0)
                    if value > 0xFFFFFFFF:
                        raise ValueError("Out-of-range uint32")
                readings.append(dict(field=name, field_number=field, value=value,
                                     value_type=value_type, wire_type=wire_type))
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
    return readings


def candidate_power(raw, codecs):
    """Present totals/ports only; absent readings never become zero."""
    readings = _candidate_readings(raw, codecs)
    if readings is None:
        return None
    return [item for item in readings if item["field_number"] not in BATTERY_FIELDS] or None


def candidate_battery(raw, codecs):
    """Raw battery fields; [] means valid Display with all candidate fields absent.

    None means invalid/unrecognized frame. Types follow the generic schema;
    P511 units, signs and state enums remain unverified.
    """
    readings = _candidate_readings(raw, codecs)
    if readings is None:
        return None
    return [item for item in readings if item["field_number"] in BATTERY_FIELDS]


DISPLAY_ROUTE_TEXT = DISPLAY_ROUTE.hex(":").upper()


def _int32(data, wire_type):
    """Protobuf int32 uses a sign-extended varint, not zigzag encoding."""
    if wire_type != 0:
        raise ValueError("Changed int32 wire type")
    value, end = _varint(data, 0)
    if end != len(data):
        raise ValueError("Trailing int32 bytes")
    if value <= 0x7FFFFFFF:
        return value
    if 0xFFFFFFFF80000000 <= value <= 0xFFFFFFFFFFFFFFFF:
        return value - (1 << 64)
    raise ValueError("Out-of-range int32")


def reviewed_scalar(field, wire_type, data, *, parent=None):
    """Decode only reviewed numeric leaves; labels remain upstream candidates."""
    if parent is not None:
        if parent not in PORT_FIELDS or field not in PORT_VALUES:
            raise ValueError("Unreviewed nested scalar")
        name, _ = PORT_VALUES[field]
        value_type = "float32"
    elif field == 262:
        name, value_type = "cms_batt_soc", "float32"
    elif field in TOTAL_FIELDS:
        name, value_type = TOTAL_FIELDS[field], "float32"
    elif field in BATTERY_FIELDS:
        name, value_type = BATTERY_FIELDS[field]
    else:
        raise ValueError("Unreviewed scalar")
    if value_type == "float32":
        value = _float32(data, wire_type)
        if parent is None and field == 262 and not 0 <= value <= 100:
            raise ValueError("Out-of-range SOC")
    elif value_type == "int32":
        value = _int32(data, wire_type)
    else:
        if wire_type != 0:
            raise ValueError("Changed uint32 wire type")
        value, end = _varint(data, 0)
        if end != len(data) or value > 0xFFFFFFFF:
            raise ValueError("Out-of-range uint32")
    return dict(candidate_name=name, value=value, value_type=value_type, status="candidate")


def diagnostic_observation(raw, codecs):
    """After authentication only: safe metadata and reviewed scalar encodings.

    No full header, frame, unknown value or nested container escapes. Nested
    leaves retain their own original tag/value bytes and a numeric parent path;
    the original enclosing length is deliberately not retained as an encoding.
    Validated authentication-command frames are excluded. Unrecognized or
    damaged envelopes expose only unavailable routing and the byte count.
    """
    route_bytes = validated_route(raw, codecs)
    if route_bytes is not None and route_bytes[4] == 0x35:
        return None
    route = route_bytes.hex(":").upper() if route_bytes is not None else "unavailable"
    observation = dict(authenticated=True, route=route, length=len(raw),
                       recognized_route=route == DISPLAY_ROUTE_TEXT,
                       parse_failure=False, recordable=False,
                       unknown_fields=[], retained_fields=[])
    payload = display_payload(raw, codecs)
    if payload is None:
        observation["parse_failure"] = True
        return observation
    retained = []
    unknown = observation["unknown_fields"]

    def keep(field, wire, data, encoded, parent=None):
        reviewed_scalar(field, wire, data, parent=parent)
        item = dict(field_number=field, wire_type=wire, encoded_hex=encoded.hex())
        if parent is not None:
            item["parent_field_number"] = parent
        retained.append(item)

    def withheld(field, wire, data, parent=None):
        item = dict(field_number=field, wire_type=wire, length=len(data))
        if parent is not None:
            item["parent_field_number"] = parent
        unknown.append(item)

    seen = set()
    try:
        for field, wire, data, encoded in wire_entries(payload):
            reviewed = field in TOTAL_FIELDS or field in BATTERY_FIELDS or field == 262
            if not reviewed and field not in PORT_FIELDS:
                withheld(field, wire, data)
                continue
            if field in seen:
                raise ValueError("Duplicate reviewed field")
            seen.add(field)
            if reviewed:
                try:
                    keep(field, wire, data, encoded)
                except ValueError:
                    withheld(field, wire, data)
                    raise
            else:
                if wire != 2:
                    withheld(field, wire, data)
                    raise ValueError("Changed nested message wire type")
                nested_seen = set()
                for subfield, subwire, subdata, subencoded in wire_entries(data):
                    if subfield not in PORT_VALUES:
                        withheld(subfield, subwire, subdata, field)
                        continue
                    if subfield in nested_seen:
                        raise ValueError("Duplicate reviewed nested field")
                    nested_seen.add(subfield)
                    try:
                        keep(subfield, subwire, subdata, subencoded, field)
                    except ValueError:
                        withheld(subfield, subwire, subdata, field)
                        raise
    except (ValueError, struct.error):
        observation["parse_failure"] = True
        return observation
    observation.update(recordable=True, retained_fields=retained)
    return observation

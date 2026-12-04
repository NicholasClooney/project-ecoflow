"""Safe board diagnostics, independent of terminal rendering and BLE capabilities."""

from collections import deque
import math
import re

from ecoflow_ble.display import (
    BATTERY_FIELDS, DISPLAY_ROUTE_TEXT, PORT_FIELDS, PORT_VALUES, TOTAL_FIELDS,
    reviewed_scalar, wire_entries,
)


MAX_ROUTE_GROUPS = 128
MAX_FIELD_GROUPS = 512
MAX_FIELDS_PER_OBSERVATION = 128
MAX_RATE_SAMPLES = 4096


OBSERVATION_KEYS = {
    "authenticated", "route", "length", "recognized_route", "parse_failure", "recordable",
    "unknown_fields", "retained_fields",
}


def _integer(value, lower=0, upper=(1 << 32) - 1):
    return type(value) is int and lower <= value <= upper


def _candidate_name(field, parent):
    if parent is not None:
        return PORT_VALUES.get(field, (None,))[0]
    if field == 392:
        return "bms_main_sn"  # Name only: this field's value is NEVER retained.
    if field == 262:
        return "cms_batt_soc"
    return TOTAL_FIELDS.get(field) or BATTERY_FIELDS.get(field, (None,))[0]


def _varint_length(value):
    return max(1, (value.bit_length() + 6) // 7)


def _unknown_length_valid(wire, length):
    return ((wire == 0 and 1 <= length <= 10) or (wire == 1 and length == 8)
            or (wire == 5 and length == 4) or wire == 2)


def _reviewed_path(field, parent):
    if parent is not None:
        return field in PORT_VALUES
    return field == 262 or field in TOTAL_FIELDS or field in BATTERY_FIELDS or field in PORT_FIELDS


def _minimum_payload_length(unknown, retained):
    """Budget exact retained leaves plus the smallest compatible containers."""
    sizes = {}
    for row in unknown:
        size = _varint_length((row["field_number"] << 3) | row["wire_type"]) + row["length"]
        if row["wire_type"] == 2:
            size += _varint_length(row["length"])
        parent = row.get("parent_field_number")
        sizes[parent] = sizes.get(parent, 0) + size
    for row in retained:
        parent = row.get("parent_field_number")
        sizes[parent] = sizes.get(parent, 0) + len(row["encoded_hex"]) // 2
    total = sizes.pop(None, 0)
    for parent, size in sizes.items():
        total += _varint_length((parent << 3) | 2) + _varint_length(size) + size
    return total


def validate_observation(observation, *, unknown_limit=None):
    """Rebuild a strict safe shape; never copy arbitrary caller metadata.

    Authentication and frame validity are established by the session producer.
    This second boundary rejects any unreviewed encoding or supplied value even
    if a caller falsely labels it recordable. It does not reconstruct full frames.
    unknown_limit validates only a bounded prefix for statistics; recording always
    uses the default full validation, including the complete minimum byte budget.
    """
    if type(observation) is not dict or set(observation) != OBSERVATION_KEYS:
        return None
    if observation["authenticated"] is not True:
        return None
    route = observation["route"]
    if type(route) is not str or (route != "unavailable" and
            re.fullmatch(r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}", route) is None):
        return None
    if route != "unavailable" and route.split(":")[4] == "35":
        return None
    if not _integer(observation["length"]):
        return None
    for key in ("recognized_route", "parse_failure", "recordable"):
        if type(observation[key]) is not bool:
            return None
    if observation["recognized_route"] != (route == DISPLAY_ROUTE_TEXT):
        return None
    if observation["recordable"] and (observation["parse_failure"] or
            not observation["recognized_route"] or not 20 <= observation["length"] <= 4096):
        return None
    unknown, retained = observation["unknown_fields"], observation["retained_fields"]
    if (type(unknown) is not list or type(retained) is not list or len(retained) > 25
            or (unknown_limit is None and len(unknown) > 4096)):
        return None
    if retained and not observation["recordable"]:
        return None
    if route == "unavailable" and (not observation["parse_failure"] or unknown):
        return None
    if route != "unavailable" and not 20 <= observation["length"] <= 4096:
        return None
    if not observation["recognized_route"] and unknown:
        return None
    omitted = max(0, len(unknown) - unknown_limit) if unknown_limit is not None else 0
    cleaned_unknown, cleaned_retained, paths = [], [], set()
    for row in unknown[:unknown_limit]:
        if type(row) is not dict or set(row) not in (
                {"field_number", "wire_type", "length"},
                {"field_number", "wire_type", "length", "parent_field_number"}):
            return None
        parent = row.get("parent_field_number")
        if (not _integer(row["field_number"], 1, (1 << 29) - 1)
                or not _integer(row["wire_type"], 0, 5) or row["wire_type"] not in (0, 1, 2, 5)
                or not _integer(row["length"], 0, 4096)
                or ("parent_field_number" in row and
                    (not _integer(parent) or parent not in PORT_FIELDS))):
            return None
        if not _unknown_length_valid(row["wire_type"], row["length"]):
            return None
        if observation["recordable"] and _reviewed_path(row["field_number"], parent):
            return None
        cleaned_unknown.append(dict(row))
    for row in retained:
        if type(row) is not dict or set(row) not in (
                {"field_number", "wire_type", "encoded_hex"},
                {"field_number", "wire_type", "encoded_hex", "parent_field_number"}):
            return None
        parent = row.get("parent_field_number")
        if (not _integer(row["field_number"], 1, (1 << 29) - 1)
                or not _integer(row["wire_type"]) or row["wire_type"] not in (0, 5)
                or ("parent_field_number" in row and
                    (not _integer(parent) or parent not in PORT_FIELDS))):
            return None
        encoded = row["encoded_hex"]
        if type(encoded) is not str or re.fullmatch(r"(?:[0-9a-f]{2}){2,15}", encoded) is None:
            return None
        path = (parent, row["field_number"])
        if path in paths:
            return None
        paths.add(path)
        try:
            entries = list(wire_entries(bytes.fromhex(encoded)))
            if len(entries) != 1:
                return None
            field, wire, data, _ = entries[0]
            if (field, wire) != (row["field_number"], row["wire_type"]):
                return None
            reviewed_scalar(field, wire, data, parent=parent)
        except (ValueError, TypeError):
            return None
        cleaned_retained.append(dict(row))
    if (observation["recordable"] and
            20 + _minimum_payload_length(cleaned_unknown, cleaned_retained) > observation["length"]):
        return None
    result = dict(authenticated=True, route=route, length=observation["length"],
                recognized_route=observation["recognized_route"],
                parse_failure=observation["parse_failure"], recordable=observation["recordable"],
                unknown_fields=cleaned_unknown, retained_fields=cleaned_retained)
    if unknown_limit is not None:
        result["unknown_fields_omitted"] = omitted
    return result


def recordable_observation(observation):
    """Rebuild fully validated evidence before crossing any recording boundary."""
    safe = validate_observation(observation)
    if safe is None or not safe["recordable"]:
        return None
    return safe


def diagnostic_record(observation):
    """Strict, versioned, cropped protobuf evidence; never a raw packet capture."""
    safe = recordable_observation(observation)
    if safe is None:
        return None
    fields = []
    for row in safe["retained_fields"]:
        field, wire, data, _ = next(wire_entries(bytes.fromhex(row["encoded_hex"])))
        fields.append(dict(row, **reviewed_scalar(field, wire, data,
                                                 parent=row.get("parent_field_number"))))
    return dict(diagnostic_schema="ecoflow.board.reviewed-telemetry", version=1,
                route=safe["route"], encoding="protobuf-field-hex",
                scope="reviewed_scalar_fields_only", authenticated=True,
                original_frame_length=safe["length"], fields=fields,
                withheld_fields=safe["unknown_fields"],
                omitted=["frame_headers", "unknown_values", "nested_container_encodings"],
                evidence_schema="dev_apl_comm.DisplayPropertyUpload", p511_mapping="unverified")


class BoardDiagnostics:
    """Session totals and a trailing five-second receive rate (count / 5).

    Times are caller-supplied monotonic seconds. Unknown lengths are protobuf
    value lengths, excluding tags and length prefixes; nested paths are distinct.
    Unknown fields retain no values, and snapshots do not expose retained bytes.
    Group tables and receive timestamps have fixed capacities. Excess new group
    occurrences and unprocessed field entries are counted, not retained. A rate
    overflowing its timestamp capacity is explicitly marked as a lower bound
    until five seconds after the last discarded timestamp.
    """

    def __init__(self):
        self.received = 0
        self.parse_failures = 0
        self._times = deque(maxlen=MAX_RATE_SAMPLES)
        self._routes = {}
        self._fields = {}
        self._overflow = dict(route_observations=0, field_observations=0,
                              field_entries=0, rate_samples=0)
        self._last_dropped_time = None

    def observe(self, observation, *, received_at):
        safe = validate_observation(observation, unknown_limit=MAX_FIELDS_PER_OBSERVATION)
        if safe is None or type(received_at) not in (int, float) or not math.isfinite(received_at):
            return
        self.received += 1
        self.parse_failures += int(safe["parse_failure"])
        self._expire(received_at)
        if len(self._times) == MAX_RATE_SAMPLES:
            self._last_dropped_time = self._times[0]
            self._overflow["rate_samples"] += 1
        self._times.append(received_at)
        if not safe["recognized_route"]:
            key = (safe["route"], safe["length"])
            if key in self._routes or len(self._routes) < MAX_ROUTE_GROUPS:
                self._routes[key] = self._routes.get(key, 0) + 1
            else:
                self._overflow["route_observations"] += 1
        self._overflow["field_entries"] += safe["unknown_fields_omitted"]
        for row in safe["unknown_fields"]:
            key = (row.get("parent_field_number"), row["field_number"], row["wire_type"], row["length"])
            if key in self._fields or len(self._fields) < MAX_FIELD_GROUPS:
                count, _ = self._fields.get(key, (0, received_at))
                self._fields[key] = (count + 1, received_at)
            else:
                self._overflow["field_observations"] += 1

    def _expire(self, now):
        while self._times and self._times[0] <= now - 5:
            self._times.popleft()

    def snapshot(self, *, now):
        self._expire(now)
        unknown_fields = []
        for (parent, field, wire, length), (count, last) in sorted(
                self._fields.items(), key=lambda item: (item[0][0] or 0, *item[0][1:])):
            row = dict(field_number=field, wire_type=wire, length=length, count=count, last_seen_at=last)
            if parent is not None:
                row["parent_field_number"] = parent
            name = _candidate_name(field, parent)
            if name is not None:
                row["candidate_name"] = name
            unknown_fields.append(row)
        result = dict(received=self.received, rate_hz=len(self._times) / 5,
                    parse_failures=self.parse_failures,
                    unknown_routes=[dict(route=route, length=length, count=count)
                                    for (route, length), count in sorted(self._routes.items())],
                    unknown_fields=unknown_fields)
        if any(self._overflow.values()):
            result["overflow"] = dict(self._overflow)
            result["rate_hz_is_lower_bound"] = (self._last_dropped_time is not None
                                                 and self._last_dropped_time > now - 5)
        return result

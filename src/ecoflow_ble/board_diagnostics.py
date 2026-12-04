"""Safe board diagnostics, independent of terminal rendering and BLE capabilities."""

from collections import deque
import math
import re

from ecoflow_ble.display import (
    BATTERY_FIELDS, DISPLAY_ROUTE_TEXT, PORT_FIELDS, PORT_VALUES, TOTAL_FIELDS,
    reviewed_scalar, wire_entries,
)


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


def validate_observation(observation):
    """Rebuild a strict safe shape; never copy arbitrary caller metadata.

    Authentication and frame validity are established by the session producer.
    This second boundary rejects any unreviewed encoding or supplied value even
    if a caller falsely labels it recordable. It does not reconstruct full frames.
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
    if type(unknown) is not list or len(unknown) > 4096 or type(retained) is not list or len(retained) > 25:
        return None
    if retained and not observation["recordable"]:
        return None
    cleaned_unknown, cleaned_retained, paths = [], [], set()
    for row in unknown:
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
    return dict(authenticated=True, route=route, length=observation["length"],
                recognized_route=observation["recognized_route"],
                parse_failure=observation["parse_failure"], recordable=observation["recordable"],
                unknown_fields=cleaned_unknown, retained_fields=cleaned_retained)


def diagnostic_record(observation):
    """Strict, versioned, cropped protobuf evidence; never a raw packet capture."""
    safe = validate_observation(observation)
    if safe is None or not safe["recordable"]:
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
    """

    def __init__(self):
        self.received = 0
        self.parse_failures = 0
        self._times = deque()
        self._routes = {}
        self._fields = {}

    def observe(self, observation, *, received_at):
        safe = validate_observation(observation)
        if safe is None or type(received_at) not in (int, float) or not math.isfinite(received_at):
            return
        self.received += 1
        self.parse_failures += int(safe["parse_failure"])
        self._times.append(received_at)
        self._expire(received_at)
        if not safe["recognized_route"]:
            key = (safe["route"], safe["length"])
            self._routes[key] = self._routes.get(key, 0) + 1
        for row in safe["unknown_fields"]:
            key = (row.get("parent_field_number"), row["field_number"], row["wire_type"], row["length"])
            count, _ = self._fields.get(key, (0, received_at))
            self._fields[key] = (count + 1, received_at)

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
        return dict(received=self.received, rate_hz=len(self._times) / 5,
                    parse_failures=self.parse_failures,
                    unknown_routes=[dict(route=route, length=length, count=count)
                                    for (route, length), count in sorted(self._routes.items())],
                    unknown_fields=unknown_fields)

"""Bounded, receive-only history from raw samples, independent of board refresh.

Windows are ten monotonic seconds from each connection. A field's earlier
value is integrated only when its next valid sample arrives within five seconds
in the same connection. No tick, close, absent field or last sample extrapolates
energy. Rows contain numeric allowlisted fields only; identity belongs to storage.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass

from ecoflow_ble.display import BATTERY_FIELDS, PORT_FIELDS, PORT_VALUES, TOTAL_FIELDS

WINDOW_SECONDS = 10.0
MAX_SAMPLE_GAP_SECONDS = 5.0
_BATTERY = {name: kind for name, kind in BATTERY_FIELDS.values()}
_TOTALS = frozenset(TOTAL_FIELDS.values())
_PORTS = frozenset(PORT_FIELDS.values())
_PORT_VALUES = frozenset(name for name, _unit in PORT_VALUES.values())
_STATES = frozenset(("bms_chg_dsg_state", "cms_chg_dsg_state"))


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _field(kind, reading):
    name, port = reading.get("field"), reading.get("port")
    if type(name) is not str:
        return None
    if kind == "battery_candidate" and name in _BATTERY and port is None:
        return name
    if kind == "power_candidate":
        if name in _TOTALS and port is None:
            return name
        if type(port) is str and port in _PORTS and name in _PORT_VALUES:
            return f"{port}.{name}"
    return None


def _valid(field, value):
    if not _finite(value):
        return False
    if field == "cms_batt_soc":
        return 0 <= value <= 100
    kind = _BATTERY.get(field)
    if kind == "uint32":
        return type(value) is int and 0 <= value <= 0xFFFFFFFF
    if kind == "int32":
        return type(value) is int and -(1 << 31) <= value < (1 << 31)
    return abs(value) <= 3.4028234663852886e38


@dataclass
class _Sample:
    value: float
    at: float


@dataclass
class _Metric:
    last: float
    minimum: float
    maximum: float
    area: float = 0.0
    coverage: float = 0.0

    def include(self, value, seconds=0.0):
        self.last = value
        self.minimum = min(self.minimum, value)
        self.maximum = max(self.maximum, value)
        self.area += value * seconds
        self.coverage += seconds

    def row(self):
        return {"last": self.last,
                "mean": self.area / self.coverage if self.coverage else None,
                "min": self.minimum, "max": self.maximum,
                "coverage_s": self.coverage}


class HistoryAggregator:
    """Consume sanitized candidate callbacks and explicit connection edges.

    ``observe`` accepts ``connection, {state: connected|disconnected}``, or
    ``soc_candidate``/``power_candidate``/``battery_candidate`` with the existing
    board candidate shape and ``authenticated=True``. Missing fields (including
    empty readings/presence=False) do not refresh or erase another field's sample.
    A malformed known field breaks only that field's continuity. Unknown data is
    never copied. Timestamps must be finite, UTC must be nonnegative, and calls
    must arrive in monotonic order. Late/invalid observations are ignored.

    Disconnect settles pending windows immediately; reconnect starts a new
    window at its connection time. Completed windows are delayed five seconds
    so a valid pair crossing their
    boundary can be split before writing. Empty windows are omitted. UTC window
    labels use the connection UTC/monotonic anchor, so wall-clock jumps cannot change
    durations or integration. Event UTC is the observation's supplied UTC.
    """

    def __init__(self, write_window, write_event):
        self._write_window = write_window
        self._write_event = write_event
        self._origin = None
        self._utc_origin = None
        self._latest = None
        self._connection = None
        self._samples = {}
        self._reported_states = {}
        self._windows = {}
        self._closed = False

    def _advance(self, monotonic, utc):
        if (self._closed or not _finite(monotonic) or not _finite(utc) or utc < 0
                or (self._latest is not None and monotonic < self._latest)):
            return False
        if self._origin is None:
            self._origin, self._utc_origin = monotonic, utc
        self._latest = monotonic
        return True

    def observe(self, kind, data, *, monotonic, utc):
        if (kind not in ("connection", "soc_candidate", "power_candidate", "battery_candidate")
                or not isinstance(data, Mapping)):
            return
        if kind == "connection":
            state = data.get("state")
            if state not in ("connected", "disconnected"):
                return
        elif data.get("authenticated") is not True:
            return
        if not self._advance(monotonic, utc):
            return
        if kind == "connection":
            if state != self._connection:
                self._write_event({"utc": utc, "event": "connection", "field": "connection",
                                   "previous": self._connection, "value": state,
                                   "initial": self._connection is None})
                if state == "disconnected":
                    self._flush(monotonic, closing=True)
                else:
                    self._origin, self._utc_origin = monotonic, utc
                self._connection = state
                self._samples.clear()
                self._reported_states.clear()
        elif self._connection == "connected":
            self._observe_fields(kind, data, monotonic, utc)
        self._flush(monotonic)
        self._expire(monotonic)

    def _observe_fields(self, kind, data, at, utc):
        if kind == "soc_candidate":
            readings = {"cms_batt_soc": data.get("value")}
        else:
            if type(data.get("readings")) is not list:
                return
            readings = {}
            for item in data["readings"]:
                if not isinstance(item, Mapping):
                    continue
                field = _field(kind, item)
                if field is not None:
                    # Duplicate fields are ambiguous, even when values agree.
                    readings[field] = None if field in readings else item.get("value")
        for field, value in readings.items():
            if not _valid(field, value):
                self._samples.pop(field, None)
                self._reported_states.pop(field, None)
                continue
            previous = self._samples.get(field)
            continuous = previous is not None and 0 <= at - previous.at <= MAX_SAMPLE_GAP_SECONDS
            if continuous and at > previous.at:
                self._integrate(field, previous.value, previous.at, at)
            self._metric(self._index(at), field, value).include(value)
            self._edge(field, value, previous if continuous else None, utc)
            self._samples[field] = _Sample(value, at)

    def _edge(self, field, value, previous, utc):
        if field in _STATES:
            if self._reported_states.get(field) == value:
                return
            self._write_event({"utc": utc, "event": "state_change", "field": field,
                               "previous": previous.value if previous else None,
                               "value": value, "initial": previous is None})
            self._reported_states[field] = value
        elif field == "pow_in_sum_w" and previous is not None:
            if (previous.value == 0) != (value == 0):
                self._write_event({"utc": utc,
                                   "event": "input_zero" if value == 0 else "input_restored",
                                   "field": field, "previous": previous.value,
                                   "value": value, "initial": False})

    def _boundary(self, index):
        return self._origin + index * WINDOW_SECONDS

    def _index(self, at):
        index = math.floor((at - self._origin) / WINDOW_SECONDS)
        # Subtracting a fractional origin may round an exact boundary into
        # the preceding window. Compare against the same absolute boundaries
        # used for integration; do not round away a real pre-boundary sample.
        if at >= self._boundary(index + 1):
            index += 1
        elif at < self._boundary(index):
            index -= 1
        return index

    def _metric(self, index, field, value):
        window = self._windows.setdefault(index, {})
        if field not in window:
            window[field] = _Metric(value, value, value)
        return window[field]

    def _integrate(self, field, value, start, end):
        # Advance integer window indices, never a rounded timestamp. A fresh
        # pair spans at most two ten-second windows, and zero-length pieces
        # (including the end exactly on a boundary) contribute nothing.
        for index in range(self._index(start), self._index(end) + 1):
            left = max(start, self._boundary(index))
            right = min(end, self._boundary(index + 1))
            if right > left:
                self._metric(index, field, value).include(value, right - left)

    def _expire(self, at):
        self._samples = {field: sample for field, sample in self._samples.items()
                         if at - sample.at <= MAX_SAMPLE_GAP_SECONDS}

    def _flush(self, at, *, closing=False):
        for index in sorted(self._windows):
            start = self._boundary(index)
            if not closing and at < self._boundary(index + 1) + MAX_SAMPLE_GAP_SECONDS:
                continue
            duration = min(WINDOW_SECONDS, max(0.0, at - start))
            metrics = self._windows[index]
            def energy(field):
                metric = metrics.get(field)
                return metric.area / 3600 if metric and metric.coverage else None
            self._write_window({"utc": self._utc_origin + index * WINDOW_SECONDS,
                                "duration_s": duration, "partial": duration < WINDOW_SECONDS,
                                "fields": {field: metric.row() for field, metric in sorted(metrics.items())},
                                "input_wh": energy("pow_in_sum_w"),
                                "output_wh": energy("pow_out_sum_w")})
            del self._windows[index]

    def invalidate(self, fields, *, monotonic, utc):
        """Break known fields' sampling/edge baselines without writing rows.

        ``fields`` is a list of fixed field names, or ``None`` to invalidate
        every field. Unknown entries are ignored. Previously observed window
        values remain evidence; no invalid or private value is retained.
        """
        if fields is not None and type(fields) is not list:
            return
        if not self._advance(monotonic, utc):
            return
        if fields is None:
            self._samples.clear()
            self._reported_states.clear()
        else:
            for field in fields:
                if type(field) is str:
                    self._samples.pop(field, None)
                    self._reported_states.pop(field, None)

    def tick(self, *, monotonic, utc):
        if self._origin is not None and self._advance(monotonic, utc):
            self._flush(monotonic)
            self._expire(monotonic)

    def close(self, *, monotonic, utc):
        if self._advance(monotonic, utc):
            self._flush(monotonic, closing=True)
            self._samples.clear()
            self._closed = True

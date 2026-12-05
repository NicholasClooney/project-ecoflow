"""Pure, standard-library state and rendering for the receive-only board.

Only authenticated candidate events populate the display. Each displayed field
expires independently after five seconds; absent fields do not refresh it. Port
power uses the observed P511 sign convention: positive IN, negative OUT. Battery
state is the reported CMS enum, never inferred from net power or the charge limit.
"""

import math
import time
from collections.abc import Mapping
from typing import NamedTuple

from .board_state_store import BoardTotals


STALE_AFTER_SECONDS = 5.0
_PORTS = ("C1", "C2", "C3", "C4")
_TOTALS = ("pow_in_sum_w", "pow_out_sum_w")
_PORT_FIELDS = ("usb_pow", "usb_vol", "usb_amp")
_BATTERY_FIELDS = ("cms_chg_dsg_state", "cms_max_chg_soc")
_COLORS = {"in": "36", "out": "38;5;214", "good": "32", "dim": "2", "title": "1"}
_COLORS["gray"] = "38;5;244"
for _level, _brightness in enumerate((100, 145, 190, 235)):
    _COLORS[f"live_{_level}"] = f"38;2;45;{_brightness};75"
    _COLORS[f"rec_{_level}"] = f"38;2;{_brightness};50;50"


class _Sample(NamedTuple):
    value: int | float
    received_at: float
    generation: int


def _finite(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


class BoardState:
    """Keep only display fields, their monotonic receipt times and connection state.

    Call set_connection explicitly; telemetry never authenticates a connection.
    Reconnecting cannot revive readings from a previous connection. The caller
    supplies monotonic seconds to both observe and render_board (no wall clock).
    Legacy set_connection calls use the injected clock; synthetic timestamps
    must use that same clock domain, or pass now explicitly on connection changes.
    """

    def __init__(self, *, now=time.monotonic):
        self._now = now
        self._session_started_at = now()
        self._monitored_seconds = 0.0
        self._connected_at = None
        self.connection = "disconnected"
        self.history = None
        self.history_status = {"enabled": False, "error": False, "retention_days": 7, "bytes": None}
        self.recording = False
        self.recording_error = False
        self.recording_started_at = None
        self.recording_bytes = None
        self.debug_visible = False
        self.diagnostics = None
        self.live_step_seconds = 2.0
        self.last_sample_at = None
        self._samples = {}
        self._generation = 0
        self.discharge_count = 0
        self._discharge_seconds = 0.0
        self._previous_battery_state = None
        self._battery_observed_at = None

    def restore_totals(self, totals: BoardTotals):
        """Restore only cumulative values, once at startup before collecting.

        Session time, connection, telemetry and the battery transition baseline
        belong to this process and are never loaded from a previous run.
        """
        if not isinstance(totals, BoardTotals):
            raise ValueError("totals must be BoardTotals")
        if (type(totals.discharge_count) is not int or totals.discharge_count < 0
                or any(not _finite(value) or value < 0 for value in
                       (totals.monitored_total_seconds, totals.discharge_total_seconds))):
            raise ValueError("Cumulative statistics must be finite and nonnegative")
        self._monitored_seconds = totals.monitored_total_seconds
        self.discharge_count = totals.discharge_count
        self._discharge_seconds = totals.discharge_total_seconds

    def totals(self, *, now: float) -> BoardTotals:
        """Project cumulative values for checkpoints without losing fractions."""
        if not _finite(now):
            raise ValueError("now must be finite monotonic seconds")
        monitored = self._monitored_seconds
        if self._connected_at is not None:
            monitored += max(0.0, now - self._connected_at)
        return BoardTotals(monitored, self.discharge_count, self._discharge_total(now))

    def set_connection(self, status: str, *, now: float | None = None):
        if (not isinstance(status, str) or not status or len(status) > 32
                or any(ch not in "abcdefghijklmnopqrstuvwxyz_-" for ch in status)):
            raise ValueError("Connection status must be a short lowercase label")
        if now is not None and not _finite(now):
            raise ValueError("now must be finite monotonic seconds")
        if status != self.connection:
            instant = self._now() if now is None else now
            self._monitored_seconds = self.totals(now=instant).monitored_total_seconds
            self._connected_at = instant if status == "connected" else None
            self._discharge_seconds = self._discharge_total(instant)
            self._generation += 1
            self._previous_battery_state = None
        self.connection = status

    def observe(self, event: str, data: Mapping, *, received_at: float):
        """Ignore unknown, unauthenticated or invalid data without refreshing age."""
        if (not _finite(received_at) or not isinstance(data, Mapping)
                or data.get("authenticated") is not True):
            return
        candidates = []
        if event == "soc_candidate":
            value = data.get("value")
            if _finite(value) and 0 <= value <= 100:
                candidates.append(("cms_batt_soc", value))
        elif event in ("power_candidate", "battery_candidate"):
            readings = data.get("readings")
            if not isinstance(readings, (list, tuple)):
                if event == "battery_candidate":
                    self.invalidate_battery_state(received_at=received_at)
                return
            for item in readings:
                if not isinstance(item, Mapping):
                    continue
                field, value, port = item.get("field"), item.get("value"), item.get("port")
                if not _finite(value):
                    continue
                if event == "power_candidate":
                    if field in _TOTALS and port is None:
                        candidates.append((field, value))
                    elif port in _PORTS and field in _PORT_FIELDS:
                        candidates.append(((port, field), value))
                elif field == "cms_batt_temp" and port is None:
                    if type(value) is int and -(1 << 31) <= value < (1 << 31):
                        candidates.append((field, value))
                elif field in _BATTERY_FIELDS and port is None:
                    if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
                        continue
                    if field == "cms_max_chg_soc" and value > 100:
                        continue
                    candidates.append((field, value))
        if event == "battery_candidate":
            reported = [item for item in readings if isinstance(item, Mapping)
                        and item.get("field") == "cms_chg_dsg_state"]
            # Display uploads are partial. An omitted state neither refreshes
            # nor invalidates the previous state; malformed/duplicate states do.
            if reported:
                self._observe_battery_state(candidates if len(reported) == 1 else [], received_at)
        for key, value in candidates:
            previous = self._samples.get(key)
            if previous is None or received_at >= previous.received_at:
                self._samples[key] = _Sample(value, received_at, self._generation)
                if self.last_sample_at is None or received_at > self.last_sample_at:
                    self.last_sample_at = received_at

    def invalidate_battery_state(self, *, received_at):
        """Explicit parse/state failure, distinct from a valid partial upload."""
        if _finite(received_at):
            self._observe_battery_state([], received_at)

    def _observe_battery_state(self, candidates, received_at):
        """Count only consecutive, fresh authenticated battery-state samples."""
        if self._battery_observed_at is not None and received_at < self._battery_observed_at:
            return
        self._battery_observed_at = received_at
        states = [value for key, value in candidates if key == "cms_chg_dsg_state"]
        previous = self._previous_battery_state
        self._discharge_seconds = self._discharge_total(received_at)
        self._previous_battery_state = None
        # An invalid/ambiguous state, Idle, unknown or offline sample breaks continuity.
        if self.connection != "connected" or len(states) != 1 or states[0] not in (1, 2):
            return
        value = states[0]
        if (previous is not None and previous.value == 2 and value == 1
                and 0 <= received_at - previous.received_at <= STALE_AFTER_SECONDS):
            self.discharge_count += 1
        self._previous_battery_state = _Sample(value, received_at, self._generation)

    def _discharge_total(self, now):
        """Project the live interval without mutating it or counting stale time."""
        previous = self._previous_battery_state
        if previous is None or previous.value != 1:
            return self._discharge_seconds
        duration = max(0.0, min(now - previous.received_at, STALE_AFTER_SECONDS))
        return self._discharge_seconds + duration

    def elapsed(self, now: float) -> int | None:
        """Whole monotonic seconds for the active recorder; UI overrides own no timer."""
        if (not self.recording or self.recording_error or not _finite(now)
                or not _finite(self.recording_started_at)):
            return None
        return max(0, int(now - self.recording_started_at))

    def snapshot(self, *, now: float, recording: bool | None = None) -> dict:
        """Return independent JSON containers with only visible telemetry fields.

        Recompute freshness on every read, including when no new events arrive.
        No event metadata, device identity or raw protocol data leaves this API.
        """
        if not _finite(now):
            raise ValueError("now must be finite monotonic seconds")
        ports = {}
        for port in _PORTS:
            power = self._value((port, "usb_pow"), now)
            direction = None if power is None else "in" if power > 0 else "out" if power < 0 else "idle"
            ports[port] = {
                "direction": direction,
                "watts": abs(power) if power is not None else None,
                "volts": self._value((port, "usb_vol"), now),
                "amps": self._value((port, "usb_amp"), now),
            }
        active = any(self._value(key, now) is not None for key in self._samples)
        freshness = "live" if active else "stale" if self.last_sample_at is not None else "waiting"
        if self.connection != "connected":
            freshness = "offline"
        recording_visible = self.recording if recording is None else bool(recording)
        elapsed = self.elapsed(now) if recording_visible else None
        totals = self.totals(now=now)
        from ecoflow_ble.board_history import public_history
        return {
            "connection": self.connection,
            "session_elapsed_seconds": max(0, int(now - self._session_started_at)),
            "monitored_total_seconds": int(totals.monitored_total_seconds),
            "discharge_count": totals.discharge_count,
            "discharge_total_seconds": int(totals.discharge_total_seconds),
            "freshness": freshness,
            "sample_age_seconds": (None if self.last_sample_at is None
                                   else float(max(0, now - self.last_sample_at))),
            "history": public_history(self.history_status),
            "recording": recording_visible,
            "recording_elapsed_seconds": elapsed,
            "recording_bytes": self.recording_bytes if elapsed is not None else None,
            "battery": {
                "soc_percent": self._value("cms_batt_soc", now),
                "temperature_c": self._value("cms_batt_temp", now),
                "state_code": self._value("cms_chg_dsg_state", now),
                "charge_limit_percent": self._value("cms_max_chg_soc", now),
            },
            "totals": {
                "input_w": self._value("pow_in_sum_w", now),
                "output_w": self._value("pow_out_sum_w", now),
            },
            "ports": ports,
        }

    def _value(self, key, now):
        sample = self._samples.get(key)
        if (sample is None or self.connection != "connected"
                or sample.generation != self._generation
                or not 0 <= now - sample.received_at <= STALE_AFTER_SECONDS):
            return None
        return sample.value


def _number(value):
    if value is None:
        return "—"
    if value == 0:
        return "0.0"
    return f"{value:.1f}" if abs(value) < 10000 else f"{value:.3g}"


def _recording_duration(seconds):
    hours, remaining = divmod(seconds, 3600)
    minutes, seconds = divmod(remaining, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes:02}:{seconds:02}"


def _recording_size(size):
    for scale, unit in ((1_000_000_000, "GB"), (1_000_000, "MB"), (1_000, "KB")):
        if size >= scale:
            tenths = (size * 10 + scale // 2) // scale
            whole, decimal = divmod(tenths, 10)
            value = f"{whole}.{decimal}" if decimal else str(whole)
            return f"{value} {unit}"
    return f"{size} B"


def _join(groups, separator="  |  "):
    result = []
    for group in groups:
        if result:
            result.append((separator, "dim"))
        result.extend(group)
    return result


def _fit(spans, width, color):
    """Wrap before adding ANSI, so even tiny terminals never split an escape."""
    chars = [(char, style) for text, style in spans for char in text]
    lines = []
    while chars:
        end = min(width, len(chars))
        if end < len(chars) and chars[end][0] != " ":
            space = next((i for i in range(end - 1, 0, -1) if chars[i][0] == " "), 0)
            end = space or end
        chunk, chars = chars[:end], chars[end:]
        while chunk and chunk[-1][0] == " ":
            chunk.pop()
        while chars and chars[0][0] == " ":
            chars.pop(0)
        pieces = []
        index = 0
        while index < len(chunk):
            stop = index + 1
            while stop < len(chunk) and chunk[stop][1] == chunk[index][1]:
                stop += 1
            text = "".join(char for char, _ in chunk[index:stop])
            style = _COLORS.get(chunk[index][1])
            pieces.append(f"\033[{style}m{text}\033[0m" if color and style else text)
            index = stop
        lines.append("".join(pieces))
    return lines


def _diagnostic_label(value, limit=64):
    """Keep externally named labels bounded and free of terminal controls."""
    original = str(value)
    text = "".join(char if " " <= char <= "~" else "?" for char in original[:limit])
    return text + ("..." if len(original) > limit else "")


def _debug_rows(state, *, now, width):
    rows = [[("Stats for nerds", "title")]]
    if state.diagnostics is None:
        return rows + [[("Diagnostics unavailable", "dim")]]
    snapshot = state.diagnostics.snapshot(now=now)
    bound = ">=" if snapshot.get('rate_hz_is_lower_bound') else ""
    rows.append([(f"Received {snapshot['received']} · Rate {bound}{snapshot['rate_hz']:.1f} Hz"
                  f" · Parse failures {snapshot['parse_failures']}", "")])
    overflow = snapshot.get('overflow', {})
    omitted = [f"{label} {overflow[key]}" for key, label in (
        ('route_observations', 'route obs'), ('field_observations', 'field obs'),
        ('field_entries', 'field entries'), ('rate_samples', 'rate samples'),
    ) if overflow.get(key, 0) > 0]
    if omitted:
        rows.append([("Stats omitted: " + " · ".join(omitted), "dim")])

    def group(title, entries, describe, budget):
        rows.append([(title, "title")])
        if not entries:
            rows.append([("None observed", "dim")])
            return
        # Limit physical lines, not just entries: narrow terminals and long
        # candidate names must not turn the board into an unbounded list.
        used = shown = 0
        for entry in entries:
            row = [(describe(entry), "")]
            size = len(_fit(row, width, False))
            if used + size > budget:
                break
            rows.append(row)
            used += size
            shown += 1
        if shown < len(entries):
            rows.append([(f"+ {len(entries) - shown} more", "dim")])

    def route(entry):
        return (f"route {_diagnostic_label(entry['route'])} · len {entry['length']}"
                f" · count {entry['count']}")

    def field(entry):
        number = str(entry['field_number'])
        if entry.get('parent_field_number') is not None:
            number = f"{entry['parent_field_number']}.{number}"
        age = max(0, now - entry['last_seen_at'])
        text = (f"field {number} · wire {entry['wire_type']} · len {entry['length']}"
                f" · count {entry['count']} · last {age:.1f}s ago")
        if entry.get('candidate_name'):
            text += f" · candidate: {_diagnostic_label(entry['candidate_name'])}"
        return text

    group("Unknown routes (len: bytes)", snapshot['unknown_routes'], route, 4)
    group("Unknown protobuf fields (len: bytes)", snapshot['unknown_fields'], field, 7)
    return rows


def render_board(state: BoardState, *, now: float, width: int, color: bool,
                 recording: bool | None = None, status_line: str | None = None) -> str:
    """Return a frame without cursor movement, terminal I/O or a trailing newline.

    At 74+ columns include per-port V/A; at 44+ pair C1/C2 and C3/C4.
    Narrower terminals stack ports. Stale/offline fields show —, not zero.
    """
    snapshot = state.snapshot(now=now, recording=recording)
    width = max(1, int(width))
    battery = snapshot["battery"]
    soc, status, limit = (battery[key] for key in
                          ("soc_percent", "state_code", "charge_limit_percent"))
    temperature = battery["temperature_c"]
    # State 0 is a local unplugged-device observation, not an official enum.
    status_text = {0: "Idle (0)", 1: "Discharging (1)", 2: "Charging (2)"}.get(status)
    if status_text is None:
        status_text = "—" if status is None else f"Unknown ({status})"
    status_style = "good" if status == 2 else "out" if status == 1 else "dim"
    rows = [[("EcoFlow RAPID Pro", "title")], [("─" * min(width, 24), "dim")], _join([
        [(f"Battery {_number(soc)}%", "" if soc is not None else "dim"),
         (f" · {temperature if temperature is not None else '—'}°C",
          "" if temperature is not None else "dim")],
        [(status_text, status_style)],
        [(f"Limit {limit if limit is not None else '—'}%", "" if limit is not None else "dim")],
    ])]
    rows.append(_join([
        [(f"IN {_number(snapshot['totals']['input_w'])} W", "in" if snapshot["totals"]["input_w"] is not None else "dim")],
        [(f"OUT {_number(snapshot['totals']['output_w'])} W", "out" if snapshot["totals"]["output_w"] is not None else "dim")],
    ]))

    def port_row(port):
        readings = snapshot["ports"][port]
        direction = readings["direction"]
        style = direction if direction in ("in", "out") else "dim"
        label = direction.upper() if direction is not None else "—"
        spans = [(f"{port} {label} {_number(readings['watts'])} W", style)]
        if width >= 74:
            for field, unit in (("volts", "V"), ("amps", "A")):
                reading = readings[field]
                spans.append((f"  {_number(reading)} {unit}", "" if reading is not None else "dim"))
        return spans

    if width >= 44:
        rows.extend(_join([port_row(a), port_row(b)]) for a, b in (("C1", "C2"), ("C3", "C4")))
    else:
        rows.extend(port_row(port) for port in _PORTS)
    if state.debug_visible:
        rows = rows[:2] + _debug_rows(state, now=now, width=width)
    rows.append([(f"Discharging × {snapshot['discharge_count']} · Total "
                  f"{_recording_duration(snapshot['discharge_total_seconds'])}", "")])
    rows.append(_join([
        [(f"Session {_recording_duration(snapshot['session_elapsed_seconds'])}", "")],
        [(f"Monitored {_recording_duration(snapshot['monitored_total_seconds'])}", "")],
    ]))
    connection, freshness = snapshot["connection"], snapshot["freshness"]
    age_seconds = snapshot["sample_age_seconds"]
    pulse = int((1 - math.cos(math.pi * (now % 2))) * 1.5 + 0.5)
    if freshness == "live":
        step = state.live_step_seconds
        level = int(now % (2 * step) >= step)
        indicator = [("●", f"live_{level}"), (" Live", "good")]
    elif connection == "disconnected":
        indicator = [("Disconnected", "dim")]
    elif freshness == "stale":
        indicator = [(f"Stale · {int(age_seconds)}s", "dim")]
    else:
        indicator = [("Waiting", "dim")]
    recorder = ([("●", f"rec_{pulse}"), (" REC on", "")] if snapshot["recording"]
                else [("●", "gray"), (" REC off", "dim")])
    if snapshot["recording_elapsed_seconds"] is not None:
        recorder.append((" · " + _recording_duration(snapshot["recording_elapsed_seconds"]), ""))
    if snapshot["recording_bytes"] is not None:
        recorder.append((" · " + _recording_size(snapshot["recording_bytes"]), ""))
    if state.recording_error:
        recorder.append((" (recording failed; r retry)", "dim"))
    rows.append(_join([
        indicator,
        recorder,
    ]))
    history = snapshot["history"]
    history_text = "History 7d · " + ("failed" if history["error"] else "on" if history["enabled"] else "off")
    if history.get("bytes") is not None:
        history_text += " · " + _recording_size(history["bytes"])
    rows.append([(history_text + (" · gaps unmonitored" if not state.debug_visible else ""), "dim")])
    if status_line:
        rows.append([(status_line, "dim")])
    rows.append([("r record · d " + ("board" if state.debug_visible else "debug"), "dim")])
    rows.append([("q / Esc quit · Ctrl-C exit", "dim")])
    return "\n".join(line for row in rows for line in _fit(row, width, color))

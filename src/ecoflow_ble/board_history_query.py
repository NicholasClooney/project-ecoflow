"""Local history query / CSV export; no BLE, account or Keychain imports."""

import argparse
import csv
from datetime import datetime
import heapq
import os
from pathlib import Path
import re
import sqlite3
import sys
import time

from .board_history_store import (
    DATABASE, DEFAULT_DIRECTORY, FIELDS, METRICS, RETENTION_SECONDS,
    HistoryStoreError, decode_fields, encode_window, validate_event,
)


COLUMNS = ("kind", "device", "utc", "local_time", "end_utc", "end_local_time",
           "duration_s", "partial", "input_wh", "output_wh", "event", "field",
           "previous", "value", "initial", "soc_before", "soc_after") + tuple(
               f"{field}.{metric}" for field in FIELDS for metric in METRICS)


def local_timestamp(text):
    """An offset is honored; naive ISO timestamps use the OS local timezone."""
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        raise argparse.ArgumentTypeError("Use an ISO date/time, optionally with a UTC offset") from None


def _local(utc):
    # libc resolves DST for the actual instant. Avoid constructing a local
    # timezone per row: on macOS that repeatedly consults system preferences.
    local = time.localtime(utc)
    seconds = local.tm_gmtoff
    hours, remainder = divmod(abs(seconds), 3600)
    minutes, seconds_part = divmod(remainder, 60)
    offset = f"{'+' if seconds >= 0 else '-'}{hours:02}:{minutes:02}"
    if seconds_part:
        offset += f":{seconds_part:02}"
    return time.strftime("%Y-%m-%dT%H:%M:%S", local) + offset


def _base(kind, device, utc, end=None):
    row = dict(kind=kind, device=device, utc=utc, local_time=_local(utc))
    if end is not None:
        row.update(end_utc=end, end_local_time=_local(end), duration_s=end - utc)
    return row


def _rows(connection, table, device, since, until):
    # Fully consume each small SELECT so a slow terminal/export does not pin a
    # read transaction (and thus the writer's WAL) for the whole export.
    last_utc, last_id = -1.0, 0
    condition = "utc + duration_s > ?" if table == "windows" else "utc >= ?"
    while True:
        page = connection.execute(
            f"SELECT * FROM {table} WHERE device=? AND {condition} AND utc < ? "
            "AND (utc > ? OR (utc = ? AND id > ?)) ORDER BY utc,id LIMIT 256",
            (device, since, until, last_utc, last_utc, last_id)).fetchall()
        if not page:
            return
        for row in page:
            yield row
        last_utc, last_id = page[-1]["utc"], page[-1]["id"]


def _nearest_soc(connection, device, boundary, *, before):
    """Find observed context outside the requested slice, skipping SOC-less rows."""
    order = "DESC" if before else "ASC"
    comparison = "<" if before else ">"
    condition = "utc + duration_s <= ?" if before else "utc >= ?"
    cursor_utc, cursor_id = (float("inf"), 0) if before else (-1.0, 0)
    while True:
        page = connection.execute(
            f"SELECT id,utc,fields FROM windows WHERE device=? AND {condition} "
            f"AND (utc {comparison} ? OR (utc = ? AND id {comparison} ?)) "
            f"ORDER BY utc {order},id {order} LIMIT 256",
            (device, boundary, cursor_utc, cursor_utc, cursor_id)).fetchall()
        if not page:
            return None
        for row in page:
            soc = decode_fields(row["fields"]).get("cms_batt_soc", {}).get("last")
            if soc is not None:
                return soc
        cursor_utc, cursor_id = page[-1]["utc"], page[-1]["id"]


def _gap(connection, device, start, end):
    row = _base("unmonitored", device, start, end)
    row.update(soc_before=_nearest_soc(connection, device, start, before=True),
               soc_after=_nearest_soc(connection, device, end, before=False))
    return row


def _window_rows(connection, device, since, until):
    cursor = since
    for stored in _rows(connection, "windows", device, since, until):
        fields = decode_fields(stored["fields"])
        window = {key: stored[key] for key in ("utc", "duration_s", "input_wh", "output_wh")}
        window.update(fields=fields, partial=bool(stored["partial"]))
        encode_window(window)
        if stored["utc"] > cursor:
            yield _gap(connection, device, cursor, min(stored["utc"], until))
        end = stored["utc"] + stored["duration_s"]
        row = _base("window", device, stored["utc"], end)
        row.update(partial=bool(stored["partial"]), input_wh=stored["input_wh"], output_wh=stored["output_wh"])
        row.update({f"{field}.{metric}": value for field, summary in fields.items()
                    for metric, value in summary.items()})
        yield row
        cursor = max(cursor, end)
    if cursor < until:
        yield _gap(connection, device, cursor, until)


def _event_rows(connection, device, since, until):
    for stored in _rows(connection, "events", device, since, until):
        event = {key: stored[key] for key in ("utc", "event", "field", "previous", "value")}
        event["initial"] = bool(stored["initial"])
        validate_event(event)
        row = _base("event", device, stored["utc"])
        row.update(event)
        yield row


def query_history(directory, since, until, *, device=None):
    """Yield windows, events and unmonitored gaps; never estimate gap energy.

    Window values describe the original whole window even when a query bound
    intersects it. Gap SOC values are the adjacent windows' last observations,
    not an inferred shutdown loss. Reads are paged, not a frozen snapshot.
    """
    if not 0 <= since < until:
        raise ValueError("History range must have a nonnegative start before its end")
    if device is not None and not re.fullmatch(r"[a-f0-9]{64}", device):
        raise ValueError("Device must be an anonymous ID from local history")
    root = Path(directory)
    path = root / DATABASE
    connection = None
    try:
        if root.is_symlink():
            raise HistoryStoreError("History directory must not be a symbolic link")
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(path) + suffix)
            if candidate.is_symlink():
                raise HistoryStoreError("History files must not be symbolic links")
        if not path.exists():
            yield _base("unmonitored", device or "", since, until)
            return
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0)
        connection.row_factory = sqlite3.Row
        if connection.execute("PRAGMA user_version").fetchone()[0] not in (1, 2):
            raise HistoryStoreError("Unsupported history schema")
        devices = [device] if device is not None else [r[0] for r in connection.execute(
            "SELECT device FROM windows UNION SELECT device FROM events ORDER BY device").fetchall()]
        if not devices:
            yield _base("unmonitored", "", since, until)
        for identity in devices:
            if not re.fullmatch(r"[a-f0-9]{64}", identity):
                raise HistoryStoreError("Invalid anonymous history ID")
            yield from heapq.merge(_window_rows(connection, identity, since, until),
                                  _event_rows(connection, identity, since, until), key=lambda row: row["utc"])
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
        raise HistoryStoreError("Cannot read history; check the local history directory and database health") from None
    finally:
        if connection is not None:
            connection.close()


def _export(path, rows):
    # Explicit exports never replace existing files or follow symlinks. Create
    # atomically with private mode, including when the caller's umask is broad.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as output:
            writer = csv.DictWriter(output, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
    except BaseException:
        # Keep a partial export for inspection; error is explicit to the caller.
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Query private local history; gaps are unmonitored, never inferred energy.")
    parser.add_argument("--directory", type=Path, default=DEFAULT_DIRECTORY)
    parser.add_argument("--since", type=local_timestamp, help="ISO local time (or explicit offset); default seven days ago")
    parser.add_argument("--until", type=local_timestamp, help="ISO local time (or explicit offset); default now")
    parser.add_argument("--device", help="Anonymous device ID shown by this command")
    parser.add_argument("--csv", type=Path, help="Write a new private CSV file; existing files are never overwritten")
    options = parser.parse_args(argv)
    until = options.until if options.until is not None else time.time()
    since = options.since if options.since is not None else until - RETENTION_SECONDS
    try:
        rows = query_history(options.directory, since, until, device=options.device)
        if options.csv:
            _export(options.csv, rows)
        else:
            print("Local time | kind | anonymous device | details (whole windows; Wh only from valid observed intervals)")
            for row in rows:
                if row["kind"] == "window":
                    detail = (f"span={row['duration_s']:g}s SOC={row.get('cms_batt_soc.last')} "
                              f"IN={row['input_wh']}Wh/{row.get('pow_in_sum_w.coverage_s', 0):g}s "
                              f"OUT={row['output_wh']}Wh/{row.get('pow_out_sum_w.coverage_s', 0):g}s")
                elif row["kind"] == "event":
                    detail = f"{row['event']} {row.get('field')} {row.get('previous')} -> {row.get('value')} initial={row['initial']}"
                else:
                    detail = f"until {row['end_local_time']} adjacent observed SOC={row.get('soc_before')} -> {row.get('soc_after')}; energy unknown"
                print(f"{row['local_time']} | {row['kind']} | {row['device']} | {detail}")
        return 0
    except (HistoryStoreError, ValueError, OSError):
        print("History query/export failed; check the range, database and new export destination.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Private seven-day SQLite history. Only reviewed numeric fields cross this boundary.

The root belongs exclusively to automatic history, never to manual captures.
Device identity is HMACed with a local salt and is never persisted. SQLite uses
short transactions; per-device advisory locks reject duplicate board writers.
"""

import fcntl
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import time


DEFAULT_DIRECTORY = Path("captures/history")
DATABASE = "history.sqlite3"
RETENTION_SECONDS = 7 * 86400
WAL_LIMIT = 4 * 1024 * 1024
# This order is the on-disk v1 format. Append/change only with a schema migration.
FIELDS = (
    "cms_batt_soc", "cms_batt_temp", "bms_min_cell_temp", "bms_max_cell_temp",
    "bms_min_mos_temp", "bms_max_mos_temp", "pow_get_bms", "bms_chg_dsg_state",
    "cms_chg_dsg_state", "cms_max_chg_soc", "pow_in_sum_w", "pow_out_sum_w",
) + tuple(f"{port}.{field}" for port in ("C1", "C2", "C3", "C4", "A1", "Pogo")
          for field in ("usb_pow", "usb_vol", "usb_amp"))
METRICS = ("last", "mean", "min", "max", "coverage_s")
EVENTS = {"connection", "state_change", "input_zero", "input_restored"}
EVENT_FIELDS = {"connection", "bms_chg_dsg_state", "cms_chg_dsg_state", "pow_in_sum_w"}


class HistoryStoreError(RuntimeError):
    """Fixed diagnostic safe to display without paths or upstream error text."""


class HistoryStoreBusy(HistoryStoreError):
    """Another process already records this anonymous device."""


def _number(value, *, minimum=None, maximum=None, optional=False):
    if value is None and optional:
        return
    try:
        valid = type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        valid = False
    if (not valid or (minimum is not None and value < minimum)
            or (maximum is not None and value > maximum)):
        raise ValueError("Invalid numeric history field")


def encode_window(row):
    if type(row) is not dict or set(row) != {
            "utc", "duration_s", "partial", "fields", "input_wh", "output_wh"}:
        raise ValueError("Invalid history window schema")
    _number(row["utc"], minimum=0, maximum=253402300799)
    _number(row["duration_s"], minimum=0, maximum=10.000001)
    if type(row["partial"]) is not bool or type(row["fields"]) is not dict:
        raise ValueError("Invalid history window schema")
    if not set(row["fields"]) <= set(FIELDS):
        raise ValueError("Unknown history field")
    packed = []
    for field in FIELDS:
        if field not in row["fields"]:
            packed.append(None)
            continue
        values = row["fields"][field]
        if type(values) is not dict or set(values) != set(METRICS):
            raise ValueError("Invalid history field summary")
        for name in METRICS:
            _number(values[name], optional=name != "coverage_s")
        _number(values["coverage_s"], minimum=0, maximum=row["duration_s"] + 1e-6)
        packed.append([values[name] for name in METRICS])
    for name in ("input_wh", "output_wh"):
        _number(row[name], optional=True)
    return json.dumps(packed, separators=(",", ":"), allow_nan=False)


def decode_fields(payload):
    """Decode only the fixed numeric schema, including when reading local files."""
    values = json.loads(payload)
    if type(values) is not list or len(values) != len(FIELDS):
        raise ValueError("Invalid stored history fields")
    result = {}
    for field, summary in zip(FIELDS, values):
        if summary is None:
            continue
        if type(summary) is not list or len(summary) != len(METRICS):
            raise ValueError("Invalid stored history summary")
        for value in summary:
            _number(value, optional=True)
        result[field] = dict(zip(METRICS, summary))
    return result


def validate_event(row):
    if (type(row) is not dict or not {"utc", "event", "initial"} <= set(row)
            or not set(row) <= {"utc", "event", "initial", "field", "previous", "value"}):
        raise ValueError("Invalid history event schema")
    _number(row["utc"], minimum=0, maximum=253402300799)
    if (type(row["event"]) is not str or row["event"] not in EVENTS
            or type(row["initial"]) is not bool):
        raise ValueError("Invalid history event")
    field = row.get("field")
    if field is not None and (type(field) is not str or field not in EVENT_FIELDS):
        raise ValueError("Invalid history event field")
    for key in ("previous", "value"):
        value = row.get(key)
        if field == "connection":
            if value is not None and (type(value) is not str or value not in {"connected", "disconnected"}):
                raise ValueError("Invalid connection history enum")
        else:
            _number(value, minimum=-3.4028234663852886e38, maximum=3.4028234663852886e38, optional=True)
            if field in {"bms_chg_dsg_state", "cms_chg_dsg_state"} and value is not None:
                if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
                    raise ValueError("Invalid history state enum")


def _private_fd(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("Invalid history file")
        os.fchmod(fd, 0o600)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _prepare_directory(root):
    missing = []
    parent = root
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    for path in reversed(missing):
        path.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise OSError("Invalid history directory")
    root.chmod(0o700)


class HistoryStore:
    """Open on construction; close is idempotent. Errors latch in status().

    Call maintain() on idle board ticks too. It checks wall time at most once
    per minute, deletes expired rows for all devices, and checkpoints without
    waiting for readers. Freed SQLite pages are reused by subsequent windows.
    """

    def __init__(self, directory, device_identity, *, now=time.time, connect=sqlite3.connect):
        if type(device_identity) is not str or not device_identity.strip():
            raise ValueError("A stable device identity is required")
        self.directory = Path(directory)
        self.path = self.directory / DATABASE
        self._now = now
        self._connection = None
        self._lock = None
        self._error = None
        self._last_maintenance = None
        self._session = secrets.token_hex(16)
        try:
            _prepare_directory(self.directory)
            init = _private_fd(self.directory / ".init.lock", os.O_RDWR | os.O_CREAT)
            try:
                fcntl.flock(init, fcntl.LOCK_EX)
                salt_path = self.directory / ".salt"
                if not salt_path.exists():
                    if self.path.exists():
                        raise HistoryStoreError("History salt is missing; restore the complete history directory")
                    fd = _private_fd(salt_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(secrets.token_bytes(32))
                        stream.flush()
                        os.fsync(stream.fileno())
                with os.fdopen(_private_fd(salt_path, os.O_RDONLY), "rb") as stream:
                    salt = stream.read(33)
                if len(salt) != 32:
                    raise HistoryStoreError("History salt is invalid; existing history was preserved")
                self.device_id = hmac.new(salt, device_identity.encode(), hashlib.sha256).hexdigest()
                self._lock = _private_fd(self.directory / f"{self.device_id}.lock", os.O_RDWR | os.O_CREAT)
                try:
                    fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise HistoryStoreBusy("History is already recording this device") from None
                os.close(_private_fd(self.path, os.O_RDWR | os.O_CREAT))
                self._secure_sidecars()
                self._connection = connect(self.path, timeout=0, isolation_level=None)
                self._connection.execute("PRAGMA busy_timeout=0")
                version = self._connection.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, 1):
                    raise HistoryStoreError("Unsupported history schema; existing history was preserved")
                self._connection.execute("PRAGMA journal_mode=WAL")
                self._connection.execute("PRAGMA synchronous=NORMAL")
                self._connection.execute("PRAGMA wal_autocheckpoint=128")
                self._connection.execute(f"PRAGMA journal_size_limit={WAL_LIMIT}")
                self._connection.execute("PRAGMA foreign_keys=ON")
                self._connection.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS windows (
                        id INTEGER PRIMARY KEY, device TEXT NOT NULL, session TEXT NOT NULL,
                        utc REAL NOT NULL, duration_s REAL NOT NULL, partial INTEGER NOT NULL,
                        fields TEXT NOT NULL, input_wh REAL, output_wh REAL);
                    CREATE INDEX IF NOT EXISTS windows_time ON windows(utc);
                    CREATE INDEX IF NOT EXISTS windows_device_time ON windows(device, utc);
                    CREATE TABLE IF NOT EXISTS events (
                        id INTEGER PRIMARY KEY, device TEXT NOT NULL, session TEXT NOT NULL,
                        utc REAL NOT NULL, event TEXT NOT NULL, field TEXT,
                        previous, value, initial INTEGER NOT NULL);
                    CREATE INDEX IF NOT EXISTS events_time ON events(utc);
                    CREATE INDEX IF NOT EXISTS events_device_time ON events(device, utc);
                    PRAGMA user_version=1;
                    COMMIT;
                """)
                self._secure_sidecars()
            finally:
                os.close(init)
            self.maintain()
        except (OSError, sqlite3.Error, HistoryStoreError) as exc:
            self._release()
            if isinstance(exc, HistoryStoreError):
                raise
            raise HistoryStoreError("Cannot open history storage; existing history was preserved") from None

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        self.close()

    def _secure_sidecars(self):
        for suffix in ("-wal", "-shm", "-journal"):
            path = Path(str(self.path) + suffix)
            if path.exists() or path.is_symlink():
                os.close(_private_fd(path, os.O_RDWR))

    def _require_open(self):
        if self._error:
            raise HistoryStoreError(self._error)
        if self._connection is None:
            raise HistoryStoreError("History storage is closed")

    def _fail(self, message):
        self._error = message
        raise HistoryStoreError(message) from None

    def _wal_guard(self):
        wal = Path(str(self.path) + "-wal")
        if wal.exists() and wal.stat().st_size > WAL_LIMIT:
            self._connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            if wal.exists() and wal.stat().st_size > WAL_LIMIT:
                self._fail("History paused: a reader is preventing bounded WAL storage; close the reader and restart")

    def _write(self, sql, values):
        self._require_open()
        try:
            self.maintain()
            self._wal_guard()
            self._connection.execute(sql, values)
            self._secure_sidecars()
            self._wal_guard()
        except (OSError, sqlite3.Error):
            self._fail("History write failed; check free space and storage health, then restart")

    def write_window(self, row):
        packed = encode_window(row)
        self._write("INSERT INTO windows(device,session,utc,duration_s,partial,fields,input_wh,output_wh) "
                    "VALUES(?,?,?,?,?,?,?,?)", (self.device_id, self._session, float(row["utc"]),
                    float(row["duration_s"]), row["partial"], packed,
                    None if row["input_wh"] is None else float(row["input_wh"]),
                    None if row["output_wh"] is None else float(row["output_wh"])))

    def write_event(self, row):
        validate_event(row)
        def scalar(value):
            if type(value) is int and not -(1 << 63) <= value < (1 << 63):
                return float(value)
            return value
        self._write("INSERT INTO events(device,session,utc,event,field,previous,value,initial) "
                    "VALUES(?,?,?,?,?,?,?,?)", (self.device_id, self._session, float(row["utc"]),
                    row["event"], row.get("field"), scalar(row.get("previous")), scalar(row.get("value")), row["initial"]))

    def maintain(self):
        self._require_open()
        instant = self._now()
        _number(instant, minimum=0)
        if self._last_maintenance is not None and 0 <= instant - self._last_maintenance < 60:
            return
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            # Whole windows crossing the retention boundary stay until their end expires.
            self._connection.execute("DELETE FROM windows WHERE utc + duration_s < ?", (instant - RETENTION_SECONDS,))
            self._connection.execute("DELETE FROM events WHERE utc < ?", (instant - RETENTION_SECONDS,))
            self._connection.execute("COMMIT")
            self._connection.execute("PRAGMA wal_checkpoint(PASSIVE)")
            self._wal_guard()
            self._last_maintenance = instant
        except (OSError, sqlite3.Error):
            if self._connection.in_transaction:
                self._connection.rollback()
            self._fail("History maintenance failed; check free space and storage health, then restart")

    def status(self):
        result = dict(enabled=self._connection is not None and self._error is None,
                      error=self._error, bytes=0, window_count=0, event_count=0,
                      first_utc=None, last_utc=None, retention_days=7)
        try:
            for suffix in ("", "-wal", "-shm"):
                path = Path(str(self.path) + suffix)
                if path.exists():
                    result["bytes"] += path.stat().st_size
            if self._connection is not None:
                count, start, end = self._connection.execute(
                    "SELECT count(*), min(utc), max(utc+duration_s) FROM windows WHERE device=?",
                    (self.device_id,)).fetchone()
                result.update(window_count=count, first_utc=start, last_utc=end)
                result["event_count"] = self._connection.execute(
                    "SELECT count(*) FROM events WHERE device=?", (self.device_id,)).fetchone()[0]
        except (OSError, sqlite3.Error):
            self._error = "History status could not be read; check storage health"
            result.update(enabled=False, error=self._error)
        return result

    def _release(self):
        try:
            if self._connection is not None:
                self._connection.close()
        finally:
            self._connection = None
            if self._lock is not None:
                os.close(self._lock)
                self._lock = None

    def close(self):
        if self._connection is None:
            return
        try:
            self._connection.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.Error:
            self._error = "History checkpoint failed; check storage health"
        finally:
            self._release()
        if self._error:
            raise HistoryStoreError(self._error)

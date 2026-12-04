"""Private, per-device cumulative board statistics (POSIX local filesystem).

The caller supplies the state root (normally captures/board-state) and the
selected device's stable identity. Hold the context for the entire monitoring
session; reset uses the same context and therefore cannot race a running board.
No BLE state, timestamps, device identity or credentials are persisted.
"""

import fcntl
import hashlib
import hmac
import json
import math
import os
import secrets
import stat
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class BoardTotals:
    monitored_total_seconds: float = 0.0
    discharge_count: int = 0
    discharge_total_seconds: float = 0.0


class StateStoreError(Exception):
    """A sanitized storage failure safe to show in the board UI."""


class StateStoreBusy(StateStoreError):
    """Another session already owns the selected device's statistics."""


_VERSION = 1
_MAX_STATE_BYTES = 4096
_FIELDS = {"version", "monitored_total_seconds", "discharge_count", "discharge_total_seconds"}


def _validate(document):
    if (type(document) is not dict or set(document) != _FIELDS
            or type(document["version"]) is not int or document["version"] != _VERSION):
        raise ValueError("Invalid board statistics schema")
    for name in ("monitored_total_seconds", "discharge_total_seconds"):
        value = document[name]
        try:
            valid = type(value) in (int, float) and math.isfinite(value) and value >= 0
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError("Invalid cumulative duration")
    count = document["discharge_count"]
    if type(count) is not int or count < 0:
        raise ValueError("Invalid discharge count")
    return BoardTotals(document["monitored_total_seconds"], count, document["discharge_total_seconds"])


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate statistics field")
        result[key] = value
    return result


def _private_file(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Statistics path is not a regular file")
        os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _read_private(path, limit):
    with os.fdopen(_private_file(path, os.O_RDONLY), "rb") as stream:
        return stream.read(limit + 1)


def _atomic_write(path, content, replace_file):
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        replace_file(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _prepare_root(root):
    # Create missing parents privately, without changing existing parent modes.
    missing = []
    parent = root
    while not parent.exists():
        missing.append(parent)
        if parent == parent.parent:
            break
        parent = parent.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise OSError("Invalid statistics directory")
    root.chmod(0o700)


def _local_salt(root, replace_file):
    # Serialize publication, so concurrent first-time devices cannot use a
    # partially written salt or generate different fingerprints for one device.
    fd = _private_file(root / ".salt.lock", os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        path = root / ".salt"
        try:
            salt = _read_private(path, 32)
        except FileNotFoundError:
            # Check while holding the initialization lock. Device lock files,
            # checkpoints, corrupt backups and checkpoint temporaries all
            # indicate that replacing the salt could orphan existing totals.
            if any(entry.name != ".salt.lock" and (
                    entry.name.endswith((".json", ".lock")) or ".json." in entry.name)
                    for entry in root.iterdir()):
                raise StateStoreError(
                    "Board statistics salt is missing; restore the original .salt "
                    "from a complete state-directory backup. Existing files were preserved"
                )
            salt = secrets.token_bytes(32)
            _atomic_write(path, salt, replace_file)
        if len(salt) != 32:
            raise StateStoreError("Board statistics salt is invalid; existing files were preserved")
        return salt
    finally:
        os.close(fd)


class BoardStateStore:
    """A lifetime exclusive lock plus load/save/reset for one device.

    Usage: ``with BoardStateStore(root, identity) as store: ...``. ``load``
    returns BoardTotals. A malformed document is moved intact to ``corrupt_path``
    and zero totals are returned with ``recovery_warning`` set. Later ``save``
    can checkpoint normally. I/O failures raise StateStoreError instead of
    silently discarding totals. StateStoreBusy is the nonblocking lock failure.
    Back up the entire state directory, including the hidden .salt file: a
    missing salt alongside device files requires restoring the original salt.

    ``replace_file`` is the atomic filesystem boundary; it can be injected to
    exercise failed checkpoints. Device identities must already be canonical;
    the store does not resolve devices or read application configuration.
    """

    def __init__(self, state_root, device_identity: str, *, replace_file=os.replace):
        if type(device_identity) is not str or not device_identity.strip():
            raise ValueError("A stable device identity is required")
        self._identity = device_identity.encode("utf-8")
        self._root = Path(state_root)
        self._replace_file = replace_file
        self._lock_fd = None
        self.state_path = None
        self.corrupt_path = None
        self.recovery_warning = None

    def __enter__(self):
        if self._lock_fd is not None:
            raise StateStoreError("Board statistics store is already open")
        try:
            _prepare_root(self._root)
            salt = _local_salt(self._root, self._replace_file)
            fingerprint = hmac.new(salt, self._identity, hashlib.sha256).hexdigest()
            self.state_path = self._root / f"{fingerprint}.json"
            fd = _private_file(self._root / f"{fingerprint}.lock", os.O_RDWR | os.O_CREAT)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                raise StateStoreBusy("Board statistics are in use by another session") from None
            except BaseException:
                os.close(fd)
                raise
            self._lock_fd = fd
            return self
        except OSError:
            raise StateStoreError("Cannot open board statistics storage") from None

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self._lock_fd is not None:
            fd, self._lock_fd = self._lock_fd, None
            os.close(fd)

    def _require_open(self):
        if self._lock_fd is None:
            raise StateStoreError("Board statistics store must be held open")

    def load(self) -> BoardTotals:
        self._require_open()
        self.corrupt_path = None
        self.recovery_warning = None
        try:
            content = _read_private(self.state_path, _MAX_STATE_BYTES)
        except FileNotFoundError:
            return BoardTotals()
        except OSError:
            raise StateStoreError("Cannot read board statistics") from None
        try:
            if len(content) > _MAX_STATE_BYTES:
                raise ValueError("Statistics document is too large")
            return _validate(json.loads(content, object_pairs_hook=_unique_object))
        except (ValueError, UnicodeError, RecursionError):
            self._preserve_corrupt()
            self.recovery_warning = "Invalid board statistics were preserved; starting totals from zero"
            return BoardTotals()

    def _preserve_corrupt(self):
        temporary = None
        try:
            fd, temporary = tempfile.mkstemp(prefix=f"{self.state_path.name}.corrupt-", dir=self._root)
            os.close(fd)
            self._replace_file(self.state_path, temporary)
            self.corrupt_path = Path(temporary)
        except OSError:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)
            raise StateStoreError("Cannot preserve invalid board statistics; original was not reset") from None

    def save(self, totals: BoardTotals):
        self._require_open()
        if type(totals) is not BoardTotals:
            raise ValueError("Expected BoardTotals")
        document = {"version": _VERSION, **asdict(totals)}
        _validate(document)
        content = (json.dumps(document, allow_nan=False, sort_keys=True) + "\n").encode("utf-8")
        if len(content) > _MAX_STATE_BYTES:
            raise ValueError("Statistics document is too large")
        try:
            _atomic_write(self.state_path, content, self._replace_file)
        except OSError:
            raise StateStoreError("Cannot save board statistics; retry the checkpoint") from None

    def reset(self) -> BoardTotals:
        """Preserve any corrupt document, then atomically write zero totals."""
        self.load()
        totals = BoardTotals()
        self.save(totals)
        return totals

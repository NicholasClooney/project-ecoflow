"""Append-only JSONL evidence with UTC and monotonic timestamps."""

import argparse
import json
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def positive_seconds(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return number


class Capture:
    """Flush each event; never overwrite an earlier session."""

    def __init__(self, path, *, now=utc_now, monotonic=time.monotonic):
        self.path = Path(path)
        self.now = now
        self.monotonic = monotonic
        self.start = monotonic()
        self.sequence = 0
        self.bytes_written = 0
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Exclusive create and private permissions in one syscall, not chmod later.
        self.file = open(self.path, "x", encoding="utf-8", newline="\n",
                         opener=lambda path, flags: os.open(path, flags, 0o600))
        return self

    def emit(self, kind, **fields):
        record = dict(fields, schema=1, event=kind, timestamp_utc=self.now(),
                      elapsed_s=round(self.monotonic() - self.start, 6), sequence=self.sequence)
        line = json.dumps(record, allow_nan=False, sort_keys=True) + "\n"
        if self.file.write(line) != len(line):
            raise OSError("Incomplete capture write")
        self.file.flush()
        self.bytes_written += len(line.encode("utf-8"))
        self.sequence += 1
        return record

    def __exit__(self, *_):
        self.file.close()


def default_path(prefix):
    return Path("captures") / (prefix + "-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ") + ".jsonl")


def private_sample_paths(evidence, output=None):
    """Keep the stable sampler's input/output directly in private captures/."""
    root = Path.cwd() / "captures"
    if root.is_symlink():
        raise ValueError("captures must be a local directory, not a symlink")
    source = Path(evidence)
    target = Path(output) if output else default_path("port-sample")
    if (source.is_symlink() or not source.is_file()
            or source.resolve().parent != root.resolve()
            or target.resolve().parent != root.resolve()):
        raise ValueError("Copy the selected evidence into captures; keep output there too")
    root.mkdir(mode=0o700, exist_ok=True)
    root.chmod(0o700)
    source.chmod(0o600)
    return source, target

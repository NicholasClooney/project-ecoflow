# Live terminal board and recordings

[Project overview](../README.md)

From the repository root, after `uv sync --python 3.13 --extra type7`, run
`uv run ecoflow-board`. Defaults reuse `captures/selected-scan.jsonl` and the
pinned checkout at `captures/ha-ef-ble`. `--check` validates them offline;
`--demo` uses synthetic data only, with `--once` for scripted single-frame output.

After authentication, `q`, independent Esc or Ctrl-C stops and disconnects.
Arrow-key escape sequences do not quit. `r` starts or stops recording; keyboard
handling never runs during the hidden identity prompt, in headless mode, or
when stdin/stdout is redirected. The interactive demo also supports `r`, but
its files contain **synthetic** candidates, not hardware evidence.

The Live dot has two brightness levels, each lasting two seconds by default.
`--live-step-seconds 1` changes only that dwell time. Refresh and the REC dot's
two-second cycle are independent. `NO_COLOR=1` disables color and animation;
interactive terminals still update in place. Redirected/dumb output uses plain
snapshots and suppresses unchanged frames. Missing or stale readings remain blank.

## Private JSONL recordings

Recording starts off unless `--output captures/NEW.jsonl` is supplied. That
argument is used **only for the first automatic recording**. Each later `r`
start creates a new `captures/board-YYYYMMDDTHHMMSS.ffffffZ.jsonl`, with a UTC
timestamp. Files are exclusively created: an existing file is never overwritten
or reopened. `captures/` is mode `0700`; new files are `0600` (or stricter).

Each line is one allowlisted authenticated `soc_candidate`, `power_candidate`
or `battery_candidate` event, with `schema`, UTC `timestamp_utc`, monotonic
`elapsed_s`, sequence and the existing candidate metadata/readings. Missing
fields stay missing. Account IDs, keys, raw traffic and whole decrypted packets
are excluded; telemetry meanings remain unverified. Values are flushed per
event. Stopping, quitting, disconnecting or failing closes the file.

REC turns on only after a file opens successfully, and turns off immediately
on stop or a write failure. An `r` open/close failure stays on the status line
as a safe message; another explicit `r` may retry. Write failures stop the board
after connection cleanup. A failed initial `--output` exits with a safe error.

Find the newest default recording from the repository root:

```sh
ls -1t captures/board-*.jsonl | head -1
```

A custom initial `--output` file keeps its chosen name. Captures are Git-ignored
and remain local; do not commit them. For hardware comparison, follow the
[sampling evidence procedure](sampling.md).

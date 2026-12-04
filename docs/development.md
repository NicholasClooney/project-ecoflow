# Development and packaging

[Project overview](../README.md)

Application code is a flat `src/ecoflow_ble/` package with absolute package
imports. Tests remain in `tests/`; sanitized records live in `docs/validation/`.
Install the package before running tests. No root Python launchers or source-path
injection is required. `uv.lock` remains at the repository root and pins the
validated dependency set.

## Installed entry points

| Command | Module / callable |
| --- | --- |
| `ecoflow-scan` | `ecoflow_ble.scan:main` |
| `ecoflow-probe` | `ecoflow_ble.probe:main` |
| `ecoflow-inspect` | `ecoflow_ble.protocol:main` |
| `ecoflow-type7` | `ecoflow_ble.type7:main` |
| `ecoflow-type7-session` | `ecoflow_ble.type7_auth:main` |
| `ecoflow-sample` | `ecoflow_ble.type7_auth:sample_main` |
| `ecoflow-battery-sample` | `ecoflow_ble.battery_sample:main` |
| `ecoflow-account` | `ecoflow_ble.account_tool:main` |
| `ecoflow-board` | `ecoflow_ble.board:main` |

Each module with a `main` entry also supports `python -m MODULE` after
installation. `python -m ecoflow_ble.type7_auth` retains the diagnostic's offline
default; use `ecoflow-sample` or `python -m ecoflow_ble.battery_sample` for the
sampler. Installed commands work outside the repository; captures are relative
to the working directory.

## Offline checks

```sh
uv run python -m unittest discover -s tests -v
uv run python -m compileall -q src/ecoflow_ble
uv run ecoflow-scan --help
uv run ecoflow-probe --help
```

Tests inject reads and clocks; no Bluetooth radio or official App is used.
They cover protocol refusal, standard SOC polling, invalid frames, disconnects,
read timeouts, raw-data preservation, offline decoding, private exclusive file
creation, payload-free scan stdout, scan deadline vs internal errors, and
connection cleanup failures in both GATT-only and BAS sessions. Type7 regressions
exercise the installed Bleak scan helper and CoreBluetooth client/manager with
synthetic native objects (never allocating a native radio manager), including
pending-connect cancellation, internal/external deadline races, missing native
confirmation, early/stale replies, and subscription/cleanup capture errors.
They do not count as hardware tests.

For the complete optional codec and account-page coverage, supply the pinned
checkout and the audited, original public HTML source described in
[protocol](protocol.md) and [account](account.md):

```sh
uv sync --python 3.13 --extra type7
ECOFLOW_TEST_UPSTREAM='/path/to/pinned/ha-ef-ble' \
ECOFLOW_TEST_ACCOUNT_SOURCE='/path/to/audited/user_id.html' \
  uv run --extra type7 python -m unittest discover -s tests -v
```

Node is required for the offline browser-form test. Without these optional
inputs, the affected tests skip. Supply public source files only, never a saved
login response or private browser data.

## Build and isolated installation

```sh
uv build
ECOFLOW_TEST_DIST="$PWD/dist" uv run python -m unittest discover -s tests -p test_distribution.py -v
uv venv /path/to/isolated-env --python 3.13
uv pip install --python /path/to/isolated-env/bin/python \
  './dist/ecoflow_ble_probe-0.1.0-py3-none-any.whl[type7]'
cd /path/outside/repository
/path/to/isolated-env/bin/ecoflow-battery-sample --help
/path/to/isolated-env/bin/python -m ecoflow_ble.account_tool --help
```

The default setuptools backend uses a build-only `setup.py` sdist command to
write every tar member with uid/gid `0` and empty owner/group names, including
PAX ownership fields. This does not depend on host account or group names.
Archive errors still propagate; non-tar archive formats use setuptools unchanged.

The wheel contains only the application package and distribution metadata.
The sdist also includes public documentation and root build metadata; tests,
captures, local drafts, environments and dependency checkouts are excluded.
No upstream source/table or account HTML is redistributed. The caller still
supplies `--upstream` explicitly for Type7 operations, except the board's local
default `captures/ha-ef-ble`.

# Live board observation, 2026-12-04

[Validation index](README.md)

The user ran the temporary live board on the local P511 device and reported
that it worked. After unplugging both input and output, the user observed CMS
state code `0`; the board now labels that code `Idle (0)`. This is a local,
user-reported hardware observation, not an official enum definition. No exact
observation timestamp, screenshot or independently reviewed capture accompanies
this report. It does not validate the whole telemetry schema or other devices.

The existing labels remain `Discharging (1)` and `Charging (2)`; other present
codes remain `Unknown (value)`. Missing, stale or disconnected state stays
unknown/blank, never defaulting to code `0`. Offline behavior tests cover these
distinctions in both the text board and shared snapshot.

The automated board, cancellation and Keychain tests use synthetic capabilities
only. They do not access the user's Keychain or Bluetooth. Native Keychain
authorization and persistence have not been independently verified end to end.

The complete offline suite passes 173 tests, including continuous receive,
diagnostic defaults, cancellation before/during hidden input, cleanup failures,
Keychain creation races, keyboard exits and private recording lifecycles.
Synthetic PTYs check terminal restoration and arrow-key handling. Separate
isolated tmux sessions verify a real hidden prompt followed by exactly one
board, then resizing from 80 to 32 to 100 columns, in both color and `NO_COLOR`
mode. The original shell text remains visible; no identity is echoed. These
checks use synthetic BLE/Keychain boundaries and do not touch user sessions.

The installed wheel and a separate uv project environment also exercise the
registered `ecoflow-board --help` and narrow offline `--demo` entry points.

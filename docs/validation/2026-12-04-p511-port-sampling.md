# P511 port candidate sampling, 2026-12-04

These two operator-run captures used the **older entry point**, before the new
discovery deadlines and repository sampler were live-tested. They demonstrate
successful authentication and bounded passive sampling in those windows; they
do not establish the cause of the earlier discovery timeout or validate the new
entry point on hardware. Firmware remains user-reported 6.1.0.1.

The independent runner inspected the private captures read-only and provided
sanitized frame summaries. No raw protocol, account ID, UUID or serial is copied
here. All values below retain P521 candidate labels, unverified P511 mapping and
`app_verified: false`. Ranges summarize samples, not simultaneous extrema.

| Observation (UTC) | First run | Second run |
| --- | --- | --- |
| Session start | 14:34:58.736 | 14:36:47.766 |
| Authentication confirmed | 14:35:01.194 | 14:36:50.283 |
| Native disconnect / successful completion | 14:35:21.196 | 14:37:10.284 |
| Authentication-to-disconnect elapsed | 20.001558 s | 20.001509 s |
| First–last candidate frame | 14:35:01.498–14:35:20.619 | 14:36:50.884–14:37:10.234 |
| Sample span | 19.121 s | 19.350 s |
| Power frames / matched SOC frames | 20 / 20 | 20 / 20 |
| Candidate input total | 58.2–60.3 W | 50.5–60.3 W |
| Candidate output total | 24.1–50.5 W | 10.5–44.4 W |
| Candidate C2 | 20.1 V; +2.9–3.0 A; +58.2–60.3 W | 20.1–20.2 V; +2.5–3.0 A; +50.5–60.3 W |
| Other present port candidate | C1: 20.1–20.2 V; +1.2–2.5 A; −50.5…−24.1 W | C3: 15.1–20.2 V; +0.7–2.9 A; −44.4…−10.5 W |
| Fields absent in every frame | A1, C3, C4, Pogo | C1, A1, C4, Pogo |

Both runs have no error event; SOC in every frame is 80.01899719238281%.
The first/last sample span is shorter than the authentication-to-disconnect
duration and must not be relabeled as a full 20 seconds of sampled frames.

In the first run, the original float values satisfy `total_in == C2_W` and
`total_out == -C1_W` in all 20 frames. In the second, they satisfy
`total_in == C2_W` and `total_out == -C3_W` in all 20 frames. Both current
candidates are positive in both runs, so current sign does not establish
direction. Same-frame `V*A` versus absolute W differences are at most about
0.09 W; this supports numerical consistency, not calibration or rounding rules.

The operator described C1 output/C2 input in the first setup and moving the
output connection while retaining C2 input in the second. This supports the
observed candidate-field change C1 → C3 for these setups. The second physical
port's printed label was not established, so this is not physical C3 mapping
verification. Missing fields remain unknown, not zero. The older approximately
89 W App reading is not a contemporaneous comparison; the second run has no
new per-field App comparison. No global port/direction mapping is inferred.

The two original recordings are retained privately by the operator. Repeating
the documented bounded sample and comparing frame-aligned fields can test the
method; the original observations cannot be independently reproduced from
these summaries alone.

## Repository sampler follow-up (offline only)

`ecoflow-sample` uses the installed project and existing Type7 CLI. It defaults
to a 20-second receive window, prompts only after the same strict discovery has
confirmed scan stop, and reports the last power frame without carrying stale
values forward. Evidence/output stay in Git-ignored `captures/` with tightened
permissions. See the [project README](../../README.md) for installation and the single command.

100 tests pass with the fixed Python 3.13.13 / Bleak 3.1.0 / ecdsa 0.19.2 /
pycryptodome 3.24.1 interpreter and pinned upstream. Two existing optional
account-HTML tests skip without their source fixture. New cases cover prompt
timing, no prompt on absent/invalid targets or failed stop, prompt cancellation
before connection, private capture paths, offline `--check`, default 20-second
sampling/four writes and latest-frame-only summaries. Compile checks and Git
whitespace checks pass. No live scan or authentication was performed for this
entry-point change.

The worktree package was installed offline with `uv pip install --offline
--no-deps -e .`; its real `.venv/bin/ecoflow-sample --help` works. Full
`uv sync --offline --locked --extra type7` could not finish because the local
cache lacked the locked pycryptodome 3.24.1 wheel. The project's existing root
venv had Python but lacked Bleak and the CLI scripts. Run the documented
`uv sync --python 3.13 --extra type7` after integrating the code to install all
dependencies; the partial worktree installation is not a live-ready environment.

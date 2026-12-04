# Python package migration, 2026-12-04

[Validation index](README.md) · [Development guide](../development.md)

This checkpoint reorganized the reviewed battery-candidate implementation.
Application modules moved into `src/ecoflow_ble/` with absolute imports. Default
sampling settings and protocol behavior were preserved. No BLE operation or
account login was performed for this migration, and no private captures were
read.

Validation used an independent Python 3.13.13 environment, Bleak 3.1.0,
ecdsa 0.19.2, pycryptodome 3.24.1 and the pinned upstream source at
`fb709a6e7f9e9740834d0b9cb8ed1ce285dfeff1`. Required public upstream files were
copied for offline validation without modifying the original checkout.
The audited original public account HTML was hash-checked before use; Node ran
its form regression without network access.

- All 108 tests passed with no skips in the editable install.
- All 108 tests passed with no skips in each of two separate environments
  installed from the wheel and sdist, running copied tests outside the repository.
- All eight console commands and seven module entry alternatives accepted
  `--help` outside the repository. Sampler and battery `--check` used synthetic
  evidence without prompting, scanning or producing a capture.
- Package imports resolved to the isolated environment's site-packages; the
  removed root module names were not needed.
- `uv lock --check --offline`, compile checks and Git whitespace checks passed.
  Dependency requirements did not change, so the existing root `uv.lock` remains valid.
- Wheel and sdist built successfully. Archive allowlists exclude tests, captures,
  drafts, environments, dependency checkouts, bytecode and account HTML. The
  sdist includes public docs and build metadata; the wheel contains application
  modules and distribution metadata only.
- Local Markdown links were checked after moving validation records and
  splitting the README. Old root-script invocation instructions were removed.

This is packaging and offline behavior evidence, not a new hardware comparison.
The main working tree's editable environment refresh is a separate landing step.

## Archive ownership review follow-up

Independent review of the first package build found that the sdist's file list and file
contents were clean, but tar member headers still recorded the builder's
username and numeric ownership. The earlier content check did not cover those
headers. A build-only `setup.py` now supplies a setuptools sdist command that
writes all tar members with uid/gid `0`, empty owner/group names and no PAX
ownership fields, so builder identity is not written to the archive. The backend and dependency
requirements are unchanged. The wheel's member names and bytes remain identical;
the sdist adds only `setup.py` to its prior member list.

The normal `uv build --offline` path passed artifact ownership checks for every
logical member and physical header, including PAX control records. A source
archive rebuilt from the resulting sdist retained anonymous ownership. Tar,
gzip, bzip2 and xz variants, zip delegation, missing-file error propagation,
closed handles on failure, dry-run behavior and invalid-format rejection were
also checked. The complete suite now has 109 tests including the artifact
regression; the independent environment passed without skips. The corrected
sdist installed in an isolated environment and its CLI/module entry and offline
sampler checks passed outside the repository.

The three-hour BAS example in [sampling](../sampling.md) now includes the
required device placeholder. Its exact documented arguments were parsed by the
real CLI with an inert run function; no BLE operation was performed.

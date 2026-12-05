# Project workflow

## Versioning

Use SemVer tags (`vMAJOR.MINOR.PATCH`). The first release is v1.0.0;
backward-compatible bug fixes increment PATCH, and new features increment MINOR.

## Release

Releases are cut manually with the `release` skill.

- Version files: `pyproject.toml` and `uv.lock`; keep the wheel example in `docs/development.md` current.
- Checks: run the offline suite and build/distribution checks documented in `docs/development.md`. Report optional skips. If CI is configured, require green CI on the release commit; currently there is none.
- Prep commit: `chore: release vX.Y.Z`.
- Title: `EcoFlow BLE vX.Y.Z`.
- Notes: concise English user-facing changes and known limitations; link the comparison for subsequent releases.
- Publish an annotated Git tag and GitHub Release. Do not publish to PyPI.
- After release: no deployment or restart of a running board.

Keep active mission work on its branch until its landing is coordinated; a release
must not silently include an unfinished feature or fix.

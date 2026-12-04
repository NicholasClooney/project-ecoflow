"""Open a verified local copy of GnoX's account tool; never handle credentials."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Callable
from urllib.request import urlopen


UPSTREAM_REVISION = "8879f0fb8a6e000a5f97df4d69533dcd32985e82"
UPSTREAM_URL = (
    "https://raw.githubusercontent.com/GnoX/gnox.github.io/"
    f"{UPSTREAM_REVISION}/user_id.html"
)
UPSTREAM_SHA256 = "5f7595cc0f28727a44c3f86632ec17ac26f9d2cca6945d2ee63e31d1a91d2b14"
MAX_BYTES = 1_000_000


def download_page() -> bytes:
    """Download public source only, with a timeout and bounded response size."""
    with urlopen(UPSTREAM_URL, timeout=30) as response:
        return response.read(MAX_BYTES + 1)


def open_page(path: Path) -> None:
    """Ask macOS to open the local HTML in the user's default browser."""
    subprocess.run(["/usr/bin/open", str(path)], check=True, capture_output=True)


def prepare_and_open(
    download: Callable[[], bytes],
    launch: Callable[[Path], None],
    *,
    expected_sha256: str = UPSTREAM_SHA256,
    temp_root: str | None = None,
) -> Path:
    """Verify before saving/opening; remove the temporary copy on failure."""
    page = download()
    if len(page) > MAX_BYTES or hashlib.sha256(page).hexdigest() != expected_sha256:
        raise ValueError("Downloaded page does not match the audited SHA256.")
    directory = Path(tempfile.mkdtemp(prefix="ecoflow-account-", dir=temp_root))
    path = directory / "user_id.html"
    try:
        # mkdtemp creates a private directory; the HTML is not stored in the repo.
        with path.open("xb") as output:
            path.chmod(0o600)
            output.write(page)
        launch(path)
    except BaseException:
        shutil.rmtree(directory)
        raise
    # Opening is asynchronous. Keep the source until the user closes the page.
    return path


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Download and verify the pinned GnoX community account tool, then "
            "open its local HTML on macOS. No credentials or ID are accepted."
        )
    )
    # Do not echo unexpected arguments: someone might accidentally paste an ID.
    if sys.argv[1:] not in ([], ["-h"], ["--help"]):
        print("No arguments accepted except --help. Enter account details in the browser.")
        return 2
    parser.parse_args()
    try:
        path = prepare_and_open(download_page, open_page)
    except (OSError, ValueError, subprocess.SubprocessError):
        print("Account tool download, verification, or browser launch failed; stopped.")
        return 1
    print(f"Opened verified local community tool: {path}")
    print("Enter credentials only in that browser page. Do not share credentials or ID.")
    print("After closing the page, delete its temporary directory if no longer needed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

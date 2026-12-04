"""Open a verified local copy of GnoX's account tool; never handle credentials."""

from __future__ import annotations

import argparse
import hashlib
from http.client import HTTPException
from pathlib import Path
import re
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

# Our replacement renderer, applied only to a verified local download. No upstream
# HTML is bundled. Server values never reach an HTML parser or an error message.
TEXT_RESULT_RENDERER = r"""function showResult(success, content) {
    const valid = success === true && typeof content === 'string'
        && content.length > 0 && !/[^0-9]/.test(content);
    result.style.display = 'block';
    result.className = valid ? 'result success' : 'result error';
    resultTitle.textContent = valid ? 'Your User ID' : 'Login failed';
    resultContent.textContent = valid ? content
        : 'Login failed or invalid account ID. Check your account in the official App.';
}

"""


def harden_page(page: bytes) -> bytes:
    """Transform a verified source in memory; reject an unexpected source shape."""
    source = page.decode("utf-8")
    replacements = (
        (r"function showResult\([^)]*\)\s*\{.*?(?=function setLoading\()",
         TEXT_RESULT_RENDERER),
        (r"showResult\(true,.*?\);", "showResult(true, loginResult.userId);"),
        (r"showResult\(false,\s*`.*?\$\{loginResult\.error\}.*?`\s*\);",
         "showResult(false);"),
        (r"(?=const loginResult = await ecoflowLogin\()",
         "document.getElementById('password').value = '';\n            "),
        (r"const loginResult = await ecoflowLogin\(([^;]+)\);\s*setLoading\(false\);",
         """let loginResult;
            try {
                loginResult = await ecoflowLogin(email, password, region);
            } catch {
                showResult(false);
                return;
            } finally {
                setLoading(false);
            }"""),
        (r'(?<=class="field-hint">)[^<]*(?=<)',
         "Use the region of the account bound in the official App. Auto sends "
         "email logins to api.ecoflow.com; api-cn requires a phone number. "
         "If unsure or login fails, stop and confirm details in the official App."),
    )
    for pattern, replacement in replacements:
        source, count = re.subn(pattern, lambda _: replacement, source, flags=re.DOTALL)
        if count != 1:
            raise ValueError("Unexpected account tool source shape; stopped.")
    if "innerHTML" in source:
        raise ValueError("Unexpected HTML rendering boundary; stopped.")
    return source.encode("utf-8")


def download_page() -> bytes:
    """Download public source only, with a timeout and bounded response size."""
    with urlopen(UPSTREAM_URL, timeout=30) as response:
        return response.read(MAX_BYTES + 1)


def open_page(path: Path) -> None:
    """Ask macOS to open local HTML with its registered file association."""
    subprocess.run(["/usr/bin/open", str(path)], check=True, capture_output=True)


def prepare_and_open(
    download: Callable[[], bytes],
    launch: Callable[[Path], None],
    *,
    expected_sha256: str = UPSTREAM_SHA256,
    temp_root: str | None = None,
    transform: Callable[[bytes], bytes] = harden_page,
) -> Path:
    """Verify before saving/opening; remove the temporary copy on failure."""
    page = download()
    if len(page) > MAX_BYTES or hashlib.sha256(page).hexdigest() != expected_sha256:
        raise ValueError("Downloaded page does not match the audited SHA256.")
    page = transform(page)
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


def open_account_tool(*, download=download_page, launch=open_page, output=None) -> Path:
    """Shared verified launcher; accept no credentials and inspect no browser data."""
    output = output or sys.stdout
    path = prepare_and_open(download, launch)
    print(f"Asked macOS to open locally hardened community tool: {path}", file=output)
    print("If an editor opens, use your trusted browser's File > Open File on that path.", file=output)
    print("Enter credentials only in that browser page. Do not share credentials or ID.", file=output)
    print(f"After closing the page, delete this temporary directory: {path.parent}", file=output)
    return path


def main(argv=None, *, download=download_page, launch=open_page) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Download, verify, and locally harden the pinned GnoX community "
            "account tool, then open it via the macOS HTML file association. "
            "No credentials or ID are accepted."
        )
    )
    # Do not echo unexpected arguments: someone might accidentally paste an ID.
    args = sys.argv[1:] if argv is None else argv
    if args not in ([], ["-h"], ["--help"]):
        print("No arguments accepted except --help. Enter account details in the browser.")
        return 2
    parser.parse_args(args)
    try:
        open_account_tool(download=download, launch=launch)
    except (OSError, ValueError, HTTPException, subprocess.SubprocessError):
        print("Account tool download, verification, hardening, or opening failed; stopped.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

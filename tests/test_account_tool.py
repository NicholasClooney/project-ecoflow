"""Offline flows: verified source opens; failure never opens unverified HTML."""

import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from account_tool import MAX_BYTES, prepare_and_open


class AccountToolFlowTests(unittest.TestCase):
    def test_command_rejects_account_arguments_without_echoing_them(self):
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parents[1] / "account_tool.py"),
             "--user-id", "synthetic-private-value"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("synthetic-private-value", result.stdout + result.stderr)

    def test_verified_page_opens_privately_and_remains_for_browser(self):
        page = b"<html>synthetic offline fixture</html>"
        opened = []
        with tempfile.TemporaryDirectory() as root:
            def launch(path):
                opened.append(path.read_bytes())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)

            path = prepare_and_open(
                lambda: page, launch,
                expected_sha256=hashlib.sha256(page).hexdigest(), temp_root=root,
            )
            self.assertEqual(opened, [page])
            self.assertEqual(path.read_bytes(), page)

    def test_changed_or_oversized_download_never_opens_or_creates_files(self):
        for page in (b"", b"changed upstream HTML", b"x" * (MAX_BYTES + 1)):
            with self.subTest(size=len(page)), tempfile.TemporaryDirectory() as root:
                with self.assertRaises(ValueError):
                    prepare_and_open(
                        lambda: page, lambda _: self.fail("unverified page opened"),
                        temp_root=root,
                    )
                self.assertEqual(list(Path(root).iterdir()), [])

    def test_offline_download_never_opens_or_creates_files(self):
        def offline():
            raise OSError("offline")

        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(OSError):
                prepare_and_open(
                    offline, lambda _: self.fail("browser opened while offline"),
                    temp_root=root,
                )
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_browser_failure_removes_temporary_copy(self):
        page = b"<html>synthetic offline fixture</html>"

        def unavailable(_):
            raise subprocess.CalledProcessError(1, "open")

        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(subprocess.CalledProcessError):
                prepare_and_open(
                    lambda: page, unavailable,
                    expected_sha256=hashlib.sha256(page).hexdigest(), temp_root=root,
                )
            self.assertEqual(list(Path(root).iterdir()), [])


if __name__ == "__main__":
    unittest.main()

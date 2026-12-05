"""CLI shutdown reports unsaved automatic history without changing REC or exit."""

import asyncio
import fcntl
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr
from pathlib import Path

from ecoflow_ble.board import main
from ecoflow_ble.board_history_store import DATABASE
from test_board_web_cli import evidence_directory, unexpected


WARNING = "Automatic history was not fully saved. Check local storage before restarting."


class HistoryExitFlows(unittest.TestCase):
    def test_locked_history_warns_once_on_normal_error_and_cancelled_exit_while_rec_survives(self):
        for ending, expected_code, original in (
                ("normal", 0, None),
                ("error", 1, "Connection lost; board stopped. No automatic retry."),
                ("cancelled", 130, "Board stopped by user.")):
            with self.subTest(ending=ending), evidence_directory(), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "history"
                locks, stderr, output = [], io.StringIO(), io.StringIO()
                async def session(args, expected, codecs, log, **options):
                    lock = (root / ".write.lock").open("rb")
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locks.append(lock)
                    log.emit("protocol_stage", status="owned_account_authenticated")
                    log.emit("soc_candidate", authenticated=True, value=73)
                    if ending == "error":
                        raise ConnectionError("private-marker")
                    if ending == "cancelled":
                        raise asyncio.CancelledError()
                code = 0
                try:
                    with redirect_stderr(stderr):
                        try:
                            main(["--temporary-id", "--no-web", "--output", "captures/manual.jsonl"],
                                 prompt=lambda: "123", make_keychain=unexpected,
                                 load_primitives=lambda _: object(), run_session=session, output=output,
                                 history_root=root, state_root=Path(directory) / "stats")
                        except SystemExit as stopped:
                            code = stopped.code
                finally:
                    for lock in locks:
                        lock.close()
                self.assertEqual(code, expected_code)
                self.assertEqual(stderr.getvalue().count(WARNING), 1)
                if original:
                    self.assertLess(stderr.getvalue().index(original), stderr.getvalue().index(WARNING))
                else:
                    self.assertEqual(stderr.getvalue(), WARNING + "\n")
                for private in ("private-marker", str(root), "selected-id"):
                    self.assertNotIn(private, output.getvalue() + stderr.getvalue())
                records = [json.loads(line) for line in Path("captures/manual.jsonl").read_text().splitlines()]
                self.assertEqual([row["value"] for row in records], [73])
                with closing(sqlite3.connect(root / DATABASE)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM windows").fetchone()[0], 0)

    def test_successful_or_disabled_history_never_warns(self):
        for disabled in (False, True):
            with self.subTest(disabled=disabled), evidence_directory(), tempfile.TemporaryDirectory() as directory:
                root, stderr = Path(directory) / "history", io.StringIO()
                async def session(args, expected, codecs, log, **options):
                    log.emit("protocol_stage", status="owned_account_authenticated")
                    log.emit("soc_candidate", authenticated=True, value=73)
                args = ["--temporary-id", "--no-web", "--output", "captures/manual.jsonl"]
                if disabled:
                    args.append("--no-history")
                with redirect_stderr(stderr):
                    main(args, prompt=lambda: "123", make_keychain=unexpected,
                         load_primitives=lambda _: object(), run_session=session, output=io.StringIO(),
                         history_root=root, state_root=Path(directory) / "stats")
                self.assertEqual(stderr.getvalue(), "")
                self.assertEqual(root.exists(), not disabled)
                if not disabled:
                    with closing(sqlite3.connect(root / DATABASE)) as db:
                        self.assertEqual(db.execute("SELECT count(*) FROM windows").fetchone()[0], 1)

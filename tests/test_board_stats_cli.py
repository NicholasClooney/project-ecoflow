"""Offline CLI persistence flows: synthetic devices, clock and temporary files."""

import asyncio
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace

from ecoflow_ble.board import main, persisted_statistics, with_checkpoints
from ecoflow_ble.board_state_store import BoardStateStore, BoardTotals, StateStoreBusy, StateStoreError
from test_board_web_cli import evidence_directory, unexpected
from test_type7 import advertisement_record


class TotalsState:
    """Data-only stand-in for the BoardState cumulative-statistics contract."""
    def __init__(self):
        self.value = BoardTotals()

    def restore_totals(self, totals):
        self.value = totals

    def totals(self, *, now):
        return self.value


class MinuteClock:
    def __init__(self):
        self.waits = asyncio.Queue()
        self.pending = None
        self.active = 0

    async def sleep(self, seconds):
        future = asyncio.get_running_loop().create_future()
        self.active += 1
        await self.waits.put((seconds, future))
        try:
            await future
        finally:
            self.active -= 1

    async def ready(self):
        seconds, self.pending = await self.waits.get()
        if seconds != 60:
            raise AssertionError("Statistics must checkpoint every 60 seconds")

    async def minute(self):
        self.pending.set_result(None)
        await self.ready()


def read_totals(root, identity="selected-id"):
    with BoardStateStore(root, identity) as store:
        return store.load()


class StatisticsCLIFlows(unittest.TestCase):
    def run_cli(self, args, root, **options):
        capabilities = dict(make_keychain=unexpected, prompt=unexpected,
                            run_session=unexpected, load_primitives=unexpected,
                            output=io.StringIO(), state_root=root)
        capabilities.update(options)
        return main(args, **capabilities)

    def test_reset_is_offline_device_specific_and_case_insensitive(self):
        with evidence_directory(), tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            for device in ["selected-id", "other-device"]:
                with BoardStateStore(root, device) as store:
                    store.save(BoardTotals(150, 4, 70))
            self.run_cli(["--reset-stats", "--device", "SELECTED-ID"], root)
            self.assertEqual(read_totals(root), BoardTotals())
            self.assertEqual(read_totals(root, "other-device"), BoardTotals(150, 4, 70))
            self.assertEqual(list(Path("captures").iterdir()), [Path("captures/selected-scan.jsonl")])

    def test_reset_and_live_start_refuse_an_owned_device_before_codecs_identity_or_ble(self):
        with evidence_directory(), tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            with BoardStateStore(root, "selected-id") as store:
                store.save(BoardTotals(150, 4, 70))
                for args in [["--reset-stats"], ["--no-web"]]:
                    error = io.StringIO()
                    with redirect_stderr(error), self.assertRaises(SystemExit) as stopped:
                        self.run_cli(args, root)
                    self.assertEqual(stopped.exception.code, 1)
                    self.assertIn("in use", error.getvalue())
                    self.assertEqual(store.load(), BoardTotals(150, 4, 70))

    def test_reset_preserves_corrupt_input_and_explains_recovery_once(self):
        with evidence_directory(), tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            with BoardStateStore(root, "selected-id") as store:
                path = store.state_path
            path.write_bytes(b"invalid-private-document")
            error = io.StringIO()
            with redirect_stderr(error):
                self.run_cli(["--reset-stats"], root)
            self.assertEqual(read_totals(root), BoardTotals())
            backups = list(root.glob("*.corrupt-*"))
            self.assertEqual([p.read_bytes() for p in backups], [b"invalid-private-document"])
            self.assertEqual(len(error.getvalue().splitlines()), 1)
            self.assertNotIn("invalid-private-document", error.getvalue())

    def test_invalid_reset_combinations_and_ambiguous_selection_do_not_create_state(self):
        with evidence_directory(), tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            for option in ["--demo", "--check", "--clear-id", "--replace-id", "--temporary-id", "--web", "--web-only"]:
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
                    self.run_cli(["--reset-stats", option], root)
                self.assertEqual(stopped.exception.code, 2)
            source = Path("captures/selected-scan.jsonl")
            source.write_text(source.read_text() + json.dumps(dict(advertisement_record(), device_id="SECOND")) + "\n")
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
                self.run_cli(["--reset-stats"], root)
            self.assertEqual(stopped.exception.code, 1)
            self.assertFalse(root.exists())

    def test_demo_check_and_identity_maintenance_never_create_statistics(self):
        with evidence_directory(), tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "absent"
            self.run_cli(["--demo", "--once"], root)
            self.run_cli(["--check"], root, load_primitives=lambda _: object())
            identity = {}
            self.run_cli(["--replace-id"], root, prompt=lambda: "123",
                         make_keychain=lambda: SimpleNamespace(read=unexpected, replace=lambda value: identity.update(value=value)))
            self.run_cli(["--clear-id"], root,
                         make_keychain=lambda: SimpleNamespace(clear=identity.clear))
            self.assertFalse(root.exists())
            self.assertEqual(identity, {})

    def test_live_restart_restores_counts_holds_lock_before_codecs_and_saves_on_each_exit(self):
        with evidence_directory(), tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            with BoardStateStore(root, "selected-id") as store:
                store.save(BoardTotals(100, 3, 20))

            def codecs(_):
                with self.assertRaises(StateStoreBusy), BoardStateStore(root, "selected-id"):
                    pass
                return object()

            for failure in [None, ConnectionError("private failure"), asyncio.CancelledError()]:
                async def session(args, expected, codecs, log, **options):
                    log.emit("protocol_stage", status="owned_account_authenticated")
                    log.emit("battery_candidate", authenticated=True,
                             readings=[dict(field="cms_chg_dsg_state", value=1)])
                    if failure is not None:
                        raise failure
                options = dict(prompt=lambda: "123", load_primitives=codecs, run_session=session)
                error = io.StringIO()
                if failure is None:
                    self.run_cli(["--no-web", "--temporary-id"], root, **options)
                else:
                    with redirect_stderr(error), self.assertRaises(SystemExit) as stopped:
                        self.run_cli(["--no-web", "--temporary-id"], root, **options)
                    self.assertEqual(stopped.exception.code, 130 if isinstance(failure, asyncio.CancelledError) else 1)
                    self.assertNotIn("private failure", error.getvalue())
                totals = read_totals(root)
                self.assertEqual(totals.discharge_count, 3)  # First sample never crosses a restart.
                self.assertGreaterEqual(totals.monitored_total_seconds, 100)
                self.assertGreaterEqual(totals.discharge_total_seconds, 20)

    def test_live_recovery_warns_once_and_replaces_corrupt_statistics_after_monitoring(self):
        with evidence_directory(), tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            with BoardStateStore(root, "selected-id") as store:
                path = store.state_path
            path.write_bytes(b"broken private data")
            async def session(args, expected, codecs, log, **options):
                log.emit("protocol_stage", status="owned_account_authenticated")
                for code in [2, 1]:
                    log.emit("battery_candidate", authenticated=True,
                             readings=[dict(field="cms_chg_dsg_state", value=code)])
            error = io.StringIO()
            with redirect_stderr(error):
                self.run_cli(["--no-web", "--temporary-id"], root, prompt=lambda: "123",
                             load_primitives=lambda _: object(), run_session=session)
            self.assertEqual(read_totals(root).discharge_count, 1)
            self.assertEqual(len(error.getvalue().splitlines()), 1)
            self.assertNotIn("broken private data", error.getvalue())
            self.assertEqual([p.read_bytes() for p in root.glob("*.corrupt-*")], [b"broken private data"])

    def test_restore_locks_entire_session_and_final_save_reopens_without_transient_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "state"
            with BoardStateStore(root, "selected-id") as store:
                store.save(BoardTotals(100, 3, 20))
            state = TotalsState()
            with persisted_statistics(state, state_root=root, device_identity="selected-id", now=lambda: 1000):
                self.assertEqual(state.value, BoardTotals(100, 3, 20))
                with self.assertRaises(StateStoreBusy), BoardStateStore(root, "selected-id"):
                    pass
                state.value = BoardTotals(110, 4, 25)
            self.assertEqual(read_totals(root), BoardTotals(110, 4, 25))
            restored = TotalsState()
            with persisted_statistics(restored, state_root=root, device_identity="selected-id", now=lambda: 9000):
                self.assertEqual(restored.value, BoardTotals(110, 4, 25))

    def test_final_save_failure_preserves_original_exit_and_previous_checkpoint(self):
        for original in [None, ConnectionError("synthetic"), asyncio.CancelledError(), KeyboardInterrupt()]:
            with self.subTest(original=type(original)), tempfile.TemporaryDirectory() as directory:
                root, backup = Path(directory) / "state", Path(directory) / "backup"
                with BoardStateStore(root, "selected-id") as store:
                    store.save(BoardTotals(100, 3, 20))
                warnings, state = [], TotalsState()
                expected = type(original) if original is not None else StateStoreError
                try:
                    with self.assertRaises(expected) as stopped:
                        with persisted_statistics(state, state_root=root, device_identity="selected-id",
                                                  warning=warnings.append):
                            state.value = BoardTotals(110, 4, 25)
                            root.rename(backup)
                            root.write_text("synthetic storage failure")
                            if original is not None:
                                raise original
                    if original is not None:
                        self.assertIs(stopped.exception, original)
                        self.assertEqual(len(warnings), 1)
                finally:
                    root.unlink()
                    backup.rename(root)
                self.assertEqual(read_totals(root), BoardTotals(100, 3, 20))


class CheckpointFlows(unittest.IsolatedAsyncioTestCase):
    async def test_minutes_save_only_changes_retry_failed_save_and_stop_timer_on_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            root, backup = Path(directory) / "state", Path(directory) / "backup"
            with BoardStateStore(root, "selected-id") as store:
                store.save(BoardTotals(100, 3, 20))
                path = store.state_path
            state, clock, warnings = TotalsState(), MinuteClock(), []
            with persisted_statistics(state, state_root=root, device_identity="selected-id") as checkpoint:
                async def session():
                    await clock.ready()
                    before = path.stat()
                    await clock.minute()
                    self.assertEqual(path.stat().st_ino, before.st_ino)
                    self.assertEqual(path.stat().st_mtime_ns, before.st_mtime_ns)
                    state.value = BoardTotals(160, 4, 40)
                    await clock.minute()
                    self.assertEqual(json.loads(path.read_text())["monitored_total_seconds"], 160)
                    state.value = BoardTotals(220, 5, 80)
                    root.rename(backup)
                    root.write_text("blocked")
                    try:
                        await clock.minute()
                        await clock.minute()
                        self.assertEqual(len(warnings), 1)
                        self.assertEqual(json.loads((backup / path.name).read_text())["monitored_total_seconds"], 160)
                    finally:
                        root.unlink()
                        backup.rename(root)
                    await clock.minute()
                    self.assertEqual(json.loads(path.read_text())["monitored_total_seconds"], 220)
                    state.value = BoardTotals(225, 5, 85)
                    root.rename(backup)
                    root.write_text("blocked again")
                    try:
                        await clock.minute()
                        self.assertEqual(len(warnings), 2)
                        await clock.minute()
                        self.assertEqual(len(warnings), 2)
                        self.assertEqual(json.loads((backup / path.name).read_text())["monitored_total_seconds"], 220)
                    finally:
                        root.unlink()
                        backup.rename(root)
                    await clock.minute()
                    self.assertEqual(json.loads(path.read_text())["monitored_total_seconds"], 225)
                    state.value = BoardTotals(230, 5, 90)
                    return "completed"
                result = await with_checkpoints(session, checkpoint=checkpoint, sleep=clock.sleep, warning=warnings.append)
                self.assertEqual(result, "completed")
                self.assertEqual(clock.active, 0)
            self.assertEqual(read_totals(root), BoardTotals(230, 5, 90))

    async def test_cancellation_and_session_failure_settle_timer_and_save_after_cleanup(self):
        for cancel in [False, True]:
            with self.subTest(cancel=cancel), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "state"
                state, clock, started, release = TotalsState(), MinuteClock(), asyncio.Event(), asyncio.Event()
                async def execute():
                    with persisted_statistics(state, state_root=root, device_identity="selected-id") as checkpoint:
                        async def session():
                            await clock.ready()
                            started.set()
                            try:
                                await release.wait()
                                raise ConnectionError("synthetic")
                            finally:
                                state.value = BoardTotals(10, 1, 5)
                        await with_checkpoints(session, checkpoint=checkpoint, sleep=clock.sleep)
                task = asyncio.create_task(execute())
                await started.wait()
                if cancel:
                    task.cancel()
                else:
                    release.set()
                with self.assertRaises(asyncio.CancelledError if cancel else ConnectionError):
                    await task
                self.assertEqual(clock.active, 0)
                self.assertEqual(read_totals(root), BoardTotals(10, 1, 5))

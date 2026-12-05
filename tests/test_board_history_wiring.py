"""History is independent of the manual recorder and the single BLE collector."""

import asyncio
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ecoflow_ble.board import collect_board, demo, main
from ecoflow_ble.board_history import BoardHistory
from ecoflow_ble.board_history_query import query_history
from ecoflow_ble.board_history_store import HistoryStore
from ecoflow_ble.board_view import BoardState, render_board
from ecoflow_ble.board_web import _public_snapshot
from ecoflow_ble.display import DISPLAY_ROUTE_TEXT
from test_board_web_cli import evidence_directory


def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected capability")


def history(state, received, *, failure=None):
    def perform(action):
        if failure == action:
            raise OSError("private-marker")
    def status():
        perform("status")
        if failure == "status_return":
            return {"enabled": False, "error": "private-marker", "bytes": 0}
        return {"enabled": True, "error": False, "bytes": 12345,
                "device": "private-marker", "path": "private-marker"}
    store = SimpleNamespace(
        write_window=forbidden, write_event=forbidden,
        status=status,
        maintain=lambda: perform("maintain"), close=lambda: perform("close"))
    def observe(kind, data, **clock):
        perform("observe")
        received.append((kind, data, clock))
    model = SimpleNamespace(observe=observe, tick=lambda **clock: perform("tick"),
                            invalidate=lambda fields, **clock: perform("invalidate"),
                            close=lambda **clock: perform("flush"))
    def open_store(*args):
        perform("open")
        return store
    return BoardHistory(state, directory="unused", device_identity="synthetic",
                        make_store=open_store, make_aggregator=lambda *args: model)


class HistoryWiringFlows(unittest.IsolatedAsyncioTestCase):
    async def test_auth_reply_and_first_telemetry_share_the_original_receipt_time(self):
        instant, windows, events, recorded = [100.01], [], [], []
        state = BoardState(now=lambda: instant[0])
        store = SimpleNamespace(write_window=windows.append, write_event=events.append,
            status=lambda: {"enabled": True, "error": False, "bytes": 100},
            maintain=lambda: None, close=lambda: None)
        with BoardHistory(state, directory="unused", device_identity="synthetic",
                          make_store=lambda *args: store):
            async def session(emit):
                emit("protocol_stage", status="owned_account_authenticated", authenticated=True,
                     frame_received_at=100)
                emit("battery_candidate", authenticated=True, frame_received_at=100,
                     readings=[{"field": "cms_chg_dsg_state", "value": 2}])
                instant[0] = 101
                emit("battery_candidate", authenticated=True, frame_received_at=101,
                     readings=[{"field": "cms_chg_dsg_state", "value": 1}])
            await collect_board(session, state=state, now=lambda: instant[0], utc=lambda: 1000 + instant[0],
                                record=lambda kind, **data: recorded.append(data))
        changes = [row for row in events if row["event"] == "state_change"]
        self.assertEqual([row["value"] for row in changes], [2, 1])
        self.assertEqual(changes[-1]["previous"], 2)
        self.assertEqual(windows[0]["fields"]["cms_chg_dsg_state"]["coverage_s"], 1)
        self.assertEqual(state.discharge_count, 1)
        self.assertEqual([row["readings"][0]["value"] for row in recorded], [2, 1])
        self.assertNotIn("frame_received_at", json.dumps(recorded))

    async def test_idle_snapshots_are_queryable_and_expired_windows_never_reappear(self):
        instant = [0.0]
        state = BoardState(now=lambda: instant[0])
        waits = asyncio.Queue()
        async def sleep(seconds):
            future = asyncio.get_running_loop().create_future()
            await waits.put(future)
            await future
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "history"
            with BoardHistory(state, directory=root, device_identity="synthetic-device",
                make_store=lambda path, device: HistoryStore(path, device, now=lambda: 1000 + instant[0])):
                async def session(emit):
                    emit("protocol_stage", status="owned_account_authenticated")
                    for at, soc in ((1, 50), (3, 55)):
                        instant[0] = at
                        emit("soc_candidate", authenticated=True, value=soc)
                    pending = None
                    for at in (16, 1000, 605000, 605001):
                        instant[0] = at
                        if pending is not None:
                            pending.set_result(None)
                        pending = await waits.get()
                        rows = list(query_history(root, 999, 1000 + at))
                        windows = [row for row in rows if row["kind"] == "window"]
                        self.assertEqual(len(windows), 1 if at < 605000 else 0)
                        if windows:
                            self.assertEqual(windows[0]["cms_batt_soc.last"], 55)
                            self.assertEqual(windows[0]["cms_batt_soc.coverage_s"], 2)
                        if at == 605000:
                            # Even an extremely delayed queued callback cannot
                            # resurrect a window already outside retention.
                            emit("soc_candidate", authenticated=True, value=56, frame_received_at=4)
                    emit("connection_lost", disconnected_at=4.5)
                await collect_board(session, state=state, now=lambda: instant[0],
                                    utc=lambda: 1000 + instant[0], sleep=sleep)
            self.assertFalse(state.history_status["error"])
            self.assertFalse(any(row["kind"] in {"window", "event"}
                                 for row in query_history(root, 999, 606002)))

    async def test_late_sample_and_disconnect_amend_one_already_queryable_window(self):
        instant = [0.0]
        state = BoardState(now=lambda: instant[0])
        waits = asyncio.Queue()
        async def sleep(seconds):
            future = asyncio.get_running_loop().create_future()
            await waits.put(future)
            await future
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "history"
            with BoardHistory(state, directory=root, device_identity="synthetic-device",
                make_store=lambda path, device: HistoryStore(path, device, now=lambda: 1000 + instant[0])):
                async def session(emit):
                    emit("protocol_stage", status="owned_account_authenticated")
                    for at, soc in ((1, 50), (3, 55)):
                        instant[0] = at
                        emit("soc_candidate", authenticated=True, value=soc)
                    instant[0] = 16
                    pending = await waits.get()
                    initial = [row for row in query_history(root, 999, 1020) if row["kind"] == "window"]
                    self.assertEqual(len(initial), 1)
                    self.assertEqual(initial[0]["cms_batt_soc.last"], 55)
                    emit("soc_candidate", authenticated=True, value=56, frame_received_at=4)
                    instant[0] = 17
                    pending.set_result(None)
                    await waits.get()
                    amended = [row for row in query_history(root, 999, 1020) if row["kind"] == "window"]
                    self.assertEqual(len(amended), 1)
                    self.assertEqual(amended[0]["cms_batt_soc.last"], 56)
                    self.assertEqual(amended[0]["cms_batt_soc.coverage_s"], 3)
                    emit("connection_lost", disconnected_at=4.5)
                    final = [row for row in query_history(root, 999, 1020) if row["kind"] == "window"]
                    self.assertEqual(len(final), 1)
                    self.assertEqual(final[0]["end_utc"], 1004.5)
                await collect_board(session, state=state, now=lambda: instant[0],
                                    utc=lambda: 1000 + instant[0], sleep=sleep)
            self.assertFalse(state.history_status["error"])

    async def test_two_board_runs_at_same_utc_do_not_overwrite_each_other(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "history"
            for value in (50, 60):
                instant = [0.0]
                state = BoardState(now=lambda: instant[0])
                with BoardHistory(state, directory=root, device_identity="synthetic-device",
                    make_store=lambda path, device: HistoryStore(path, device, now=lambda: 1000 + instant[0])):
                    async def session(emit):
                        emit("protocol_stage", status="owned_account_authenticated")
                        emit("soc_candidate", authenticated=True, value=value)
                        instant[0] = 2
                        emit("soc_candidate", authenticated=True, value=value)
                    await collect_board(session, state=state, now=lambda: instant[0], utc=lambda: 1000 + instant[0])
                self.assertFalse(state.history_status["error"])
            windows = [row for row in query_history(root, 999, 1003) if row["kind"] == "window"]
            self.assertEqual(sorted(row["cms_batt_soc.last"] for row in windows), [50, 60])

    async def test_collector_writes_real_private_storage_and_local_query_reads_raw_coverage(self):
        instant = [100.0]
        state = BoardState(now=lambda: instant[0])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "history"
            with BoardHistory(state, directory=root, device_identity="synthetic-device",
                make_store=lambda path, device: HistoryStore(path, device, now=lambda: 1000 + instant[0])):
                async def session(emit):
                    emit("protocol_stage", status="owned_account_authenticated")
                    demo(state, now=instant[0], emit=emit)
                    instant[0] = 103
                    demo(state, now=instant[0], emit=emit)
                    emit("connection_lost", disconnected_at=instant[0])
                await collect_board(session, state=state, now=lambda: instant[0], utc=lambda: 1000 + instant[0])
            self.assertFalse(state.history_status["error"])
            self.assertGreater(state.history_status["bytes"], 0)
            rows = list(query_history(root, 1099, 1104))
            windows = [row for row in rows if row["kind"] == "window"]
            self.assertEqual(sum(row["C1.usb_pow.coverage_s"] for row in windows), 3)
            self.assertEqual(windows[0]["C1.usb_pow.last"], -24.5)
            self.assertNotIn("synthetic-device", json.dumps(rows))

    async def test_invalid_samples_break_only_known_authenticated_continuity(self):
        for problem in ("nan", "parse_failure", "unauthenticated", "absent", "unknown"):
            with self.subTest(problem=problem):
                instant, windows, events, recorded = [100.0], [], [], []
                state = BoardState(now=lambda: instant[0])
                store = SimpleNamespace(write_window=windows.append, write_event=events.append,
                    status=lambda: {"enabled": True, "error": False, "bytes": 100},
                    maintain=lambda: None, close=lambda: None)
                with BoardHistory(state, directory="unused", device_identity="synthetic",
                                  make_store=lambda *args: store):
                    async def session(emit):
                        def sample():
                            emit("power_candidate", authenticated=True, readings=[
                                {"field": "pow_in_sum_w", "value": 36},
                                {"field": "pow_out_sum_w", "value": 12}])
                        emit("protocol_stage", status="owned_account_authenticated")
                        sample()
                        instant[0] = 101
                        if problem == "parse_failure":
                            emit("board_diagnostic", observation={"authenticated": True,
                                "route": DISPLAY_ROUTE_TEXT, "length": 40, "recognized_route": True,
                                "parse_failure": True, "recordable": False, "retained_fields": [], "unknown_fields": []})
                        else:
                            emit("power_candidate", authenticated=problem != "unauthenticated", readings=([]
                                if problem == "absent" else [{"field": "unknown" if problem == "unknown" else "pow_in_sum_w",
                                                             "value": float("nan")}]))
                        instant[0] = 103
                        sample()
                    await collect_board(session, state=state, now=lambda: instant[0],
                        utc=lambda: 1000 + instant[0], record=lambda kind, **data: recorded.append((kind, data)))
                self.assertFalse(state.history_status["error"])
                metric = windows[0]["fields"]
                self.assertEqual(metric["pow_in_sum_w"]["coverage_s"], 0 if problem in {"nan", "parse_failure"} else 3)
                self.assertEqual(metric["pow_out_sum_w"]["coverage_s"], 0 if problem == "parse_failure" else 3)
                self.assertEqual(windows[0]["input_wh"], None if problem in {"nan", "parse_failure"} else .03)
                self.assertNotIn("NaN", json.dumps(recorded))

    async def test_idle_tick_does_not_discard_queued_samples_or_their_disconnect_time(self):
        instant, windows, events, recorded = [100.0], [], [], []
        state = BoardState(now=lambda: instant[0])
        store = SimpleNamespace(write_window=windows.append, write_event=events.append,
                                status=lambda: {"enabled": True, "error": False, "bytes": 100},
                                maintain=lambda: None, close=lambda: None)
        ticked = asyncio.Event()
        async def sleep(seconds):
            ticked.set()
            await asyncio.Event().wait()
        with BoardHistory(state, directory="unused", device_identity="synthetic",
                          make_store=lambda *args: store):
            async def session(emit):
                emit("protocol_stage", status="owned_account_authenticated")
                emit("soc_candidate", authenticated=True, value=50, frame_received_at=100)
                # The frame and disconnect were received before the independently
                # scheduled UI/maintenance clock, but are dispatched afterwards.
                instant[0] = 101
                await ticked.wait()
                emit("soc_candidate", authenticated=True, value=55, frame_received_at=100.9)
                emit("connection_lost", disconnected_at=100.95)
            await collect_board(session, state=state, now=lambda: instant[0],
                                utc=lambda: 1000 + instant[0], sleep=sleep,
                                record=lambda kind, **data: recorded.append(data["value"]))
        self.assertEqual(recorded, [50, 55])
        metric = windows[0]["fields"]["cms_batt_soc"]
        self.assertEqual(metric["last"], 55)
        self.assertAlmostEqual(metric["coverage_s"], .9)
        self.assertEqual(events[-1]["value"], "disconnected")
        self.assertAlmostEqual(events[-1]["utc"], 1100.95)

    async def test_real_aggregator_counts_only_observed_demo_pairs_across_reconnection(self):
        instant, windows, events = [10.0], [], []
        state = BoardState(now=lambda: instant[0])
        store = SimpleNamespace(write_window=windows.append, write_event=events.append,
                                status=lambda: {"enabled": True, "error": False, "bytes": 100},
                                maintain=lambda: None, close=lambda: None)
        with BoardHistory(state, directory="unused", device_identity="synthetic",
                          make_store=lambda *args: store):
            async def session(emit):
                emit("protocol_stage", status="owned_account_authenticated")
                demo(state, now=instant[0], emit=emit)
                instant[0] = 12
                demo(state, now=instant[0], emit=emit)
                emit("connection_lost")
                instant[0] = 20
                emit("protocol_stage", status="owned_account_authenticated")
                demo(state, now=instant[0], emit=emit)
                instant[0] = 22
                demo(state, now=instant[0], emit=emit)
            await collect_board(session, state=state, now=lambda: instant[0], utc=lambda: 1000 + instant[0])
        self.assertFalse(state.history_status["error"])
        self.assertEqual(sum(row["fields"]["pow_out_sum_w"]["coverage_s"] for row in windows), 4)
        self.assertAlmostEqual(sum(row["output_wh"] or 0 for row in windows), 24.5 * 4 / 3600)
        self.assertTrue(all(row["fields"]["C1.usb_pow"]["last"] == -24.5 for row in windows))
        self.assertEqual([event["value"] for event in events if event["event"] == "connection"],
                         ["connected", "disconnected", "connected", "disconnected"])

    async def test_synthetic_session_keeps_signed_raw_values_and_authentication_boundaries(self):
        state, received, recorded = BoardState(now=lambda: 10), [], []
        with history(state, received):
            async def session(emit):
                emit("soc_candidate", authenticated=True, value=99)
                emit("protocol_stage", status="owned_account_authenticated")
                demo(state, now=10, emit=emit)
                emit("soc_candidate", authenticated=True, value=float("nan"))
                emit("connection_lost")
                emit("soc_candidate", authenticated=True, value=98)
                emit("protocol_stage", status="owned_account_authenticated")
                emit("soc_candidate", authenticated=True, value=78, identity="private-marker")
            await collect_board(session, state=state, now=lambda: 10, utc=lambda: 1000,
                                record=lambda event, **data: recorded.append((event, data)))
        kinds = [row[0] for row in received]
        self.assertEqual(kinds, ["connection", "soc_candidate", "power_candidate", "battery_candidate",
                                 "connection", "connection", "soc_candidate", "connection"])
        power = received[2][1]["readings"]
        self.assertEqual(next(row["value"] for row in power if row.get("port") == "C1"), -24.5)
        self.assertNotIn("private-marker", json.dumps(received))
        self.assertEqual(received[-2][1]["value"], 78)
        self.assertTrue(recorded)
        self.assertEqual(state.connection, "disconnected")
        self.assertFalse(state.history_status["error"])

    async def test_history_failures_remain_visible_while_collector_and_manual_recording_continue(self):
        for failure in ("open", "status", "status_return", "observe", "tick", "maintain", "flush", "close"):
            with self.subTest(failure=failure):
                state, received, recorded = BoardState(now=lambda: 10), [], []
                with history(state, received, failure=failure) as local:
                    async def session(emit):
                        emit("protocol_stage", status="owned_account_authenticated")
                        emit("soc_candidate", authenticated=True, value=72)
                        local.tick(monotonic=10, utc=1000)
                        emit("soc_candidate", authenticated=True, value=73)
                        self.assertEqual(state.snapshot(now=10)["battery"]["soc_percent"], 73)
                    await collect_board(session, state=state, now=lambda: 10, utc=lambda: 1000,
                                        record=lambda event, **data: recorded.append(data))
                self.assertEqual([row["value"] for row in recorded], [72, 73])
                self.assertTrue(state.history_status["error"])
                visible = render_board(state, now=10, width=100, color=False)
                self.assertIn("History 7d · failed", visible)
                self.assertNotIn("private-marker", visible)

    async def test_disabled_history_never_opens_storage_or_aggregator(self):
        state = BoardState()
        with BoardHistory(state, directory="unused", device_identity="unused", enabled=False,
                          make_store=forbidden, make_aggregator=forbidden):
            async def session(emit):
                emit("protocol_stage", status="owned_account_authenticated")
                emit("soc_candidate", authenticated=True, value=72)
            await collect_board(session, state=state)
        self.assertEqual(state.history_status, {"enabled": False, "error": False,
                                               "retention_days": 7, "bytes": None})

    async def test_cancellation_flushes_history_without_replacing_cancelled_error(self):
        state, received = BoardState(), []
        with history(state, received, failure="flush"):
            async def session(emit):
                emit("protocol_stage", status="owned_account_authenticated")
                raise asyncio.CancelledError()
            with self.assertRaises(asyncio.CancelledError):
                await collect_board(session, state=state)
        self.assertEqual(received[-1][1], {"state": "disconnected"})
        self.assertTrue(state.history_status["error"])

    async def test_idle_collector_runs_maintenance_and_cancels_its_clock_on_exit(self):
        state, received, timers = BoardState(), [], []
        ready, finish = asyncio.Event(), asyncio.Event()
        async def sleep(seconds):
            self.assertEqual(seconds, 1)
            ready.set()
            try:
                await asyncio.Event().wait()
            finally:
                timers.append("settled")
        with history(state, received, failure="maintain"):
            async def session(emit):
                emit("protocol_stage", status="owned_account_authenticated")
                await finish.wait()
            task = asyncio.create_task(collect_board(session, state=state, sleep=sleep))
            await ready.wait()
            self.assertTrue(state.history_status["error"])
            finish.set()
            await task
        self.assertEqual(timers, ["settled"])


class HistoryCLIFlows(unittest.TestCase):
    def test_no_history_live_cli_keeps_manual_rec_available_and_creates_no_history_directory(self):
        with evidence_directory(), tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "history"
            async def session(args, expected, codecs, log, **options):
                log.emit("protocol_stage", status="owned_account_authenticated")
                log.emit("soc_candidate", authenticated=True, value=72)
            main(["--temporary-id", "--no-web", "--no-history", "--output", "captures/manual.jsonl"],
                 prompt=lambda: "123", make_keychain=forbidden, load_primitives=lambda _: object(),
                 run_session=session, output=io.StringIO(), history_root=root,
                 state_root=Path(directory) / "stats")
            self.assertFalse(root.exists())
            row, = [json.loads(line) for line in Path("captures/manual.jsonl").read_text().splitlines()]
            self.assertEqual(row["value"], 72)

    def test_demo_never_creates_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "history"
            main(["--demo", "--once"], history_root=root, make_keychain=forbidden,
                 run_session=forbidden, output=io.StringIO())
            self.assertFalse(root.exists())


class HistoryStatusFlows(unittest.TestCase):
    def test_first_failed_status_poll_marks_history_failed_and_keeps_its_text_private(self):
        state, unavailable = BoardState(), [False]
        store = SimpleNamespace(write_window=forbidden, write_event=forbidden,
            status=lambda: {"enabled": not unavailable[0], "error": "private-marker" if unavailable[0] else None},
            maintain=lambda: None, close=lambda: None)
        with BoardHistory(state, directory="unused", device_identity="synthetic",
                          make_store=lambda *args: store) as local:
            self.assertFalse(state.history_status["error"])
            unavailable[0] = True
            local.tick(monotonic=101, utc=1101)
            public = _public_snapshot(state.snapshot(now=state._now()))
            self.assertTrue(public["history"]["error"])
            self.assertNotIn("private-marker", json.dumps(public))

    def test_returned_error_is_visible_immediately_without_exposing_text(self):
        state = BoardState()
        with history(state, [], failure="status_return"):
            visible = render_board(state, now=state._now(), width=100, color=False)
            self.assertIn("History 7d · failed", visible)
            public = _public_snapshot(state.snapshot(now=state._now()))
            self.assertTrue(public["history"]["error"])
            self.assertNotIn("private-marker", visible + json.dumps(public))

    def test_http_exposes_only_bounded_status_not_private_store_details(self):
        state = BoardState()
        state.history_status = {"enabled": True, "error": True, "bytes": 12345,
                                "retention_days": 7, "path": "private-marker", "device": "private-marker"}
        public = _public_snapshot(state.snapshot(now=state._now()))
        self.assertEqual(public["history"], {"enabled": True, "error": True,
                                            "bytes": 12345, "retention_days": 7})
        self.assertNotIn("private-marker", json.dumps(public))
        for value in (-1, True, float("inf"), 2**53):
            state.history_status["bytes"] = value
            self.assertIsNone(_public_snapshot(state.snapshot(now=state._now()))["history"]["bytes"])

    def test_browser_history_survives_ble_staleness_but_not_lost_http_and_switches_language(self):
        fixture = Path(__file__).parent / "fixtures" / "board_browser.cjs"
        assets = Path(__file__).parents[1] / "src" / "ecoflow_ble" / "board_static"
        snapshot = {"freshness": "offline", "history": {"enabled": True, "error": True, "bytes": 12345}}
        actions = [{"snapshot": snapshot}, {"language": "en"}, {"advance_ms": 3000}]
        result = subprocess.run(["node", str(fixture), str(assets)], input=json.dumps(actions),
                                capture_output=True, text=True, check=True)
        frames = json.loads(result.stdout)
        self.assertIn("写入失败", frames[0]["history"])
        self.assertEqual(frames[1]["history"], "Failed · 12,345 B")
        self.assertEqual(frames[2]["history"], "—")

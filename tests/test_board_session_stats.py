"""Session and persistent board statistics through public, offline flows."""

import re
import tempfile
import unittest

from ecoflow_ble.board import collect_board
from ecoflow_ble.board_recording import BoardRecorder
from ecoflow_ble.board_state_store import BoardStateStore, BoardTotals
from ecoflow_ble.board_view import BoardState, render_board
from test_sample import project


class SessionStatisticsTests(unittest.TestCase):
    def test_wait_authenticate_disconnect_and_reconnect_count_only_connected_time(self):
        clock = [100.0]
        state = BoardState(now=lambda: clock[0])
        self.assertEqual(state.snapshot(now=99)["session_elapsed_seconds"], 0)
        clock[0] = 102.5
        state.set_connection("connecting")
        self.assertEqual(state.snapshot(now=103)["session_elapsed_seconds"], 3)
        self.assertEqual(state.totals(now=103), BoardTotals())
        clock[0] = 104.25
        state.set_connection("connected")
        state.set_connection("connected", now=105)  # Repeated status is not a new interval.
        self.assertEqual(state.totals(now=106.75).monitored_total_seconds, 2.5)
        clock[0] = 106.75
        state.set_connection("disconnected")
        state.set_connection("disconnected", now=110)
        self.assertEqual(state.totals(now=120).monitored_total_seconds, 2.5)
        state.set_connection("connected", now=120.5)
        view = state.snapshot(now=122.25)
        self.assertEqual(view["session_elapsed_seconds"], 22)
        self.assertEqual(view["monitored_total_seconds"], 4)
        self.assertEqual(state.totals(now=122.25).monitored_total_seconds, 4.25)
        self.assertIs(type(view["session_elapsed_seconds"]), int)
        self.assertIs(type(view["monitored_total_seconds"]), int)

    def test_restart_restores_fractions_without_downtime_or_old_battery_transition(self):
        clock = [10.0]
        state = BoardState(now=lambda: clock[0])
        state.restore_totals(BoardTotals(3.25, 4, 1.125))
        state.set_connection("connected", now=11)
        state.observe("battery_candidate", {"authenticated": True, "readings": [
            {"field": "cms_chg_dsg_state", "value": 1}]}, received_at=11.25)
        state.observe("battery_candidate", {"authenticated": True, "readings": [
            {"field": "cms_chg_dsg_state", "value": 2}]}, received_at=11.75)
        state.set_connection("disconnected", now=12.5)
        saved = state.totals(now=15)
        self.assertEqual(saved, BoardTotals(4.75, 4, 1.625))
        with tempfile.TemporaryDirectory() as directory:
            with BoardStateStore(directory, "synthetic-device") as store:
                store.save(saved)
            clock[0] = 1000.0
            restarted = BoardState(now=lambda: clock[0])
            with BoardStateStore(directory, "synthetic-device") as store:
                restarted.restore_totals(store.load())
            view = restarted.snapshot(now=1002)
            self.assertEqual(restarted.totals(now=1002), saved)
            self.assertEqual(view["session_elapsed_seconds"], 2)
            self.assertEqual(view["connection"], "disconnected")
            self.assertEqual(view["freshness"], "offline")
            self.assertIsNone(view["sample_age_seconds"])
            self.assertTrue(all(value is None for value in view["battery"].values()))
            self.assertFalse(view["recording"])
            restarted.set_connection("connected", now=1003)
            restarted.observe("battery_candidate", {"authenticated": True, "readings": [
                {"field": "cms_chg_dsg_state", "value": 1}]}, received_at=1003.25)
            self.assertEqual(restarted.totals(now=1004), BoardTotals(5.75, 4, 2.375))
            restarted.observe("battery_candidate", {"authenticated": True, "readings": [
                {"field": "cms_chg_dsg_state", "value": 2}]}, received_at=1004)
            restarted.observe("battery_candidate", {"authenticated": True, "readings": [
                {"field": "cms_chg_dsg_state", "value": 1}]}, received_at=1004.5)
            self.assertEqual(restarted.totals(now=1005), BoardTotals(6.75, 5, 2.875))

    def test_stale_discharge_stops_but_authenticated_monitoring_continues(self):
        state = BoardState(now=lambda: 10)
        state.restore_totals(BoardTotals(10.5, 2, 3.25))
        state.set_connection("connected", now=10)
        state.observe("battery_candidate", {"authenticated": True, "readings": [
            {"field": "cms_chg_dsg_state", "value": 1}]}, received_at=11)
        for instant in (17, 30, 60):
            with self.subTest(instant=instant):
                view = state.snapshot(now=instant)
                self.assertEqual(view["freshness"], "stale")
                self.assertEqual(state.totals(now=instant), BoardTotals(instant + .5, 2, 8.25))
        state.set_connection("disconnected", now=60)
        self.assertEqual(state.totals(now=100), BoardTotals(60.5, 2, 8.25))
        self.assertEqual(state.snapshot(now=100)["session_elapsed_seconds"], 90)

    def test_checkpoint_and_snapshot_reads_do_not_mutate_or_round_live_totals(self):
        state = BoardState(now=lambda: 0)
        state.restore_totals(BoardTotals(.125, 7, .25))
        state.set_connection("connected", now=.125)
        state.observe("battery_candidate", {"authenticated": True, "readings": [
            {"field": "cms_chg_dsg_state", "value": 1}]}, received_at=.25)
        expected = state.totals(now=.75)
        for _ in range(5):
            state.snapshot(now=100)
            state.totals(now=100)
            self.assertEqual(state.totals(now=.75), expected)
        state.set_connection("disconnected", now=.75)
        self.assertEqual(state.totals(now=100), BoardTotals(.75, 7, .75))
        for invalid in (float("nan"), float("inf"), True, "1"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                state.totals(now=invalid)

    def test_invalid_restoration_preserves_previously_loaded_statistics(self):
        state = BoardState(now=lambda: 0)
        valid = BoardTotals(3.5, 2, 1.25)
        state.restore_totals(valid)
        for invalid in (None, {}, BoardTotals(-1), BoardTotals(float("inf")),
                        BoardTotals(float("nan")), BoardTotals(True),
                        BoardTotals(discharge_count=True), BoardTotals(discharge_count=-1),
                        BoardTotals(discharge_count=1.5),
                        BoardTotals(discharge_total_seconds=-1),
                        BoardTotals(discharge_total_seconds=float("nan"))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                state.restore_totals(invalid)
            self.assertEqual(state.totals(now=10), valid)

    def test_recording_toggle_and_failure_do_not_reset_session_or_cumulative_statistics(self):
        clock = [100.0]
        state = BoardState(now=lambda: clock[0])
        state.restore_totals(BoardTotals(60.5, 3, 7.25))
        state.set_connection("connected")
        paths = iter(("captures/first.jsonl", "captures/second.jsonl"))
        with project(), BoardRecorder(state, next_path=lambda: next(paths),
                                      now=lambda: clock[0]) as recorder:
            clock[0] = 102
            recorder.toggle()
            view = state.snapshot(now=104)
            self.assertEqual((view["session_elapsed_seconds"], view["monitored_total_seconds"],
                              view["recording_elapsed_seconds"]), (4, 64, 2))
            clock[0] = 104
            recorder.toggle()
            self.assertIsNone(state.snapshot(now=104)["recording_elapsed_seconds"])
            clock[0] = 106
            recorder.toggle()
            self.assertEqual(state.snapshot(now=107)["recording_elapsed_seconds"], 1)
            recorder.fail()
            self.assertIsNone(state.snapshot(now=108)["recording_elapsed_seconds"])
            self.assertEqual(state.totals(now=108), BoardTotals(68.5, 3, 7.25))
            self.assertEqual(state.snapshot(now=108)["session_elapsed_seconds"], 8)

    def test_normal_debug_and_narrow_frames_show_three_distinct_timers(self):
        state = BoardState(now=lambda: 100)
        state.restore_totals(BoardTotals(7200.5, 3, 90.25))
        state.set_connection("connected", now=160)
        state.recording = True
        state.recording_started_at = 3700
        state.recording_bytes = 1000
        for debug in (False, True):
            state.debug_visible = debug
            for width in (1, 12, 32, 44, 74, 80, 100):
                with self.subTest(debug=debug, width=width):
                    plain = render_board(state, now=3761, width=width, color=False)
                    colored = render_board(state, now=3761, width=width, color=True)
                    self.assertEqual(re.sub(r"\033\[[0-9;]*m", "", colored), plain)
                    self.assertTrue(all(len(line) <= width for line in plain.splitlines()))
                    compact = "".join(plain.split())
                    for text in ("Session1:01:01", "Monitored3:00:01", "RECon·01:01·1KB",
                                 "Discharging×3·Total01:30"):
                        self.assertIn(text, compact)
                    self.assertTrue(compact.endswith("q/Escquit·Ctrl-Cexit"))


class SessionCollectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_authentication_starts_monitoring_and_disconnect_stops_before_cleanup(self):
        for event, data in (("connection_lost", {"disconnected_at": 13.25}),
                            ("phase", {"status": "failed"}),
                            ("phase", {"status": "cancelled"}),
                            ("connection_cleanup", {"status": "confirmed"})):
            with self.subTest(event=event, data=data):
                clock = [0.0]
                state = BoardState(now=lambda: clock[0])
                state.restore_totals(BoardTotals(.5, 0, 0))

                async def operation(emit):
                    clock[0] = 5
                    emit("protocol_stage", status="ble_connected")
                    self.assertEqual(state.totals(now=5).monitored_total_seconds, .5)
                    emit("protocol_stage", status="owned_account_authenticated", authenticated=False)
                    clock[0] = 10
                    self.assertEqual(state.totals(now=10).monitored_total_seconds, .5)
                    emit("protocol_stage", status="owned_account_authenticated", authenticated=True)
                    clock[0] = 13.25
                    emit(event, **data)
                    clock[0] = 30  # Native teardown takes longer than the live connection.

                await collect_board(operation, state=state, now=lambda: clock[0])
                self.assertEqual(state.totals(now=100), BoardTotals(3.75, 0, 0))
                self.assertEqual(state.snapshot(now=100)["session_elapsed_seconds"], 100)

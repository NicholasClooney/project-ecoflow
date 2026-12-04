"""Session discharge metrics with synthetic samples and deterministic clocks."""

import json
import unittest

from ecoflow_ble.board import collect_board
from ecoflow_ble.board_recording import BoardRecorder
from ecoflow_ble.board_view import BoardState, render_board
from test_board_web import request, web
from test_board_web_recording import NODE, browser
from test_sample import project


def battery(state, at, code):
    readings = [] if code is None else [{"field": "cms_chg_dsg_state", "value": code}]
    state.observe("battery_candidate", {"authenticated": True, "readings": readings},
                  received_at=at)


class DischargeStateTests(unittest.TestCase):
    def setUp(self):
        self.state = BoardState()
        self.state.set_connection("connected", now=0)

    def assert_metrics(self, at, count, seconds):
        value = self.state.snapshot(now=at)
        self.assertEqual((value["discharge_count"], value["discharge_total_seconds"]),
                         (count, seconds))
        self.assertIs(type(value["discharge_count"]), int)
        self.assertIs(type(value["discharge_total_seconds"]), int)

    def test_initial_discharge_times_from_first_sample_repeats_do_not_count_or_double_time(self):
        self.assert_metrics(0, 0, 0)
        battery(self.state, 10, 1)
        self.assert_metrics(10, 0, 0)
        self.assert_metrics(11.9, 0, 1)
        battery(self.state, 12.5, 1)
        battery(self.state, 12.5, 1)
        self.assert_metrics(14, 0, 4)
        battery(self.state, 14, 2)
        self.assert_metrics(15, 0, 4)
        battery(self.state, 15, 1)
        battery(self.state, 16, 1)
        battery(self.state, 15.5, 2)  # Delayed old sample cannot invent a new cycle.
        self.assert_metrics(17, 1, 6)
        battery(self.state, 18, 2)
        battery(self.state, 19, 1)
        self.assert_metrics(20, 2, 8)

    def test_idle_unknown_missing_invalid_and_disconnect_break_charging_transition(self):
        for interruption in (0, 99, None, 1.5, "limit-only", "disconnect", "expired"):
            with self.subTest(interruption=interruption):
                self.setUp()
                battery(self.state, 10, 2)
                if interruption == "disconnect":
                    self.state.set_connection("disconnected", now=11)
                    self.state.set_connection("connected", now=12)
                elif interruption == "limit-only":
                    self.state.observe("battery_candidate", {"authenticated": True, "readings": [
                        {"field": "cms_max_chg_soc", "value": 80}]}, received_at=11)
                elif interruption != "expired":
                    battery(self.state, 11, interruption)
                restored = 16 if interruption == "expired" else 12
                battery(self.state, restored, 1)
                self.assert_metrics(restored + 1, 0, 1)
                battery(self.state, restored + 2, 2)
                battery(self.state, restored + 3, 1)
                self.assert_metrics(restored + 4, 1, 3)

    def test_interrupted_discharge_keeps_elapsed_time_but_never_counts_the_missing_gap(self):
        for interruption in (0, 99, None, "disconnect", "expired"):
            with self.subTest(interruption=interruption):
                self.setUp()
                battery(self.state, 10, 1)
                if interruption == "disconnect":
                    self.state.set_connection("disconnected", now=12)
                    battery(self.state, 14, 1)  # Offline samples cannot start a timer.
                    self.assert_metrics(19, 0, 2)
                    self.state.set_connection("connected", now=20)
                elif interruption != "expired":
                    battery(self.state, 12, interruption)
                expected = 5 if interruption == "expired" else 2
                self.assert_metrics(20, 0, expected)
                battery(self.state, 20, 1)
                self.assert_metrics(22, 0, expected + 2)

    def test_other_telemetry_cannot_keep_the_battery_timer_alive_after_five_seconds(self):
        battery(self.state, 10, 1)
        self.assert_metrics(15, 0, 5)
        for at in (16, 20, 30):
            self.state.observe("soc_candidate", {"authenticated": True, "value": 80}, received_at=at)
            self.assert_metrics(at, 0, 5)
            self.assertIsNone(self.state.snapshot(now=at)["battery"]["state_code"])
        battery(self.state, 30, 1)
        self.assert_metrics(32, 0, 7)

    def test_transition_at_freshness_boundary_counts_but_later_transition_does_not(self):
        for gap, count in ((5, 1), (5.001, 0)):
            with self.subTest(gap=gap):
                self.setUp()
                battery(self.state, 10, 2)
                battery(self.state, 10 + gap, 1)
                self.assert_metrics(11 + gap, count, 1)

    def test_reading_snapshots_repeatedly_never_changes_the_following_session(self):
        unread = BoardState()
        unread.set_connection("connected", now=0)
        for at, code in ((10, 2), (11, 1), (13, 1), (14, None), (25, 1), (26, 2)):
            battery(self.state, at, code)
            battery(unread, at, code)
            first = self.state.snapshot(now=at)
            for _ in range(5):
                self.assertEqual(self.state.snapshot(now=at), first)
                self.state.snapshot(now=at + 0.9)
        self.assertEqual(self.state.snapshot(now=30), unread.snapshot(now=30))
        self.assert_metrics(30, 1, 4)

    def test_recording_toggle_starts_new_files_without_resetting_session_metrics(self):
        clock = [10]
        paths = iter(("captures/first.jsonl", "captures/second.jsonl"))
        with project(), BoardRecorder(self.state, next_path=lambda: next(paths),
                                      now=lambda: clock[0]) as recorder:
            battery(self.state, 9, 2)
            battery(self.state, 10, 1)
            for at, recording in ((11, True), (12, False), (13, True), (14, False)):
                clock[0] = at
                recorder.toggle()
                self.assertIs(self.state.recording, recording)
                self.assert_metrics(at, 1, at - 10)
                battery(self.state, at, 1)

    def test_legacy_connection_call_uses_injected_clock_without_rewinding_visible_time(self):
        clock = [0]
        state = BoardState(now=lambda: clock[0])
        state.set_connection("connected")
        battery(state, 0, 1)
        clock[0] = 3
        self.assertEqual(state.snapshot(now=clock[0])["discharge_total_seconds"], 3)
        state.set_connection("disconnected")
        self.assertEqual(state.snapshot(now=clock[0])["discharge_total_seconds"], 3)
        clock[0] = 30
        state.set_connection("connected")
        self.assertEqual(state.snapshot(now=clock[0])["discharge_total_seconds"], 3)
        battery(state, 30, 1)
        self.assertEqual(state.snapshot(now=32)["discharge_total_seconds"], 5)


class DischargeCollectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_collection_freezes_duration_at_disconnect_before_later_cleanup(self):
        for event, data in (("phase", {"status": "failed"}),
                            ("connection_cleanup", {"status": "confirmed"})):
            with self.subTest(event=event):
                state, clock = BoardState(), [10]

                async def operation(emit):
                    emit("protocol_stage", status="owned_account_authenticated")
                    emit("battery_candidate", authenticated=True, readings=[
                        {"field": "cms_chg_dsg_state", "value": 1}])
                    clock[0] = 12
                    emit(event, **data)
                    clock[0] = 20

                await collect_board(operation, state=state, now=lambda: clock[0])
                snapshot = state.snapshot(now=100)
                self.assertEqual(snapshot["connection"], "disconnected")
                self.assertEqual(snapshot["discharge_count"], 0)
                self.assertEqual(snapshot["discharge_total_seconds"], 2)


@unittest.skipUnless(NODE, "Node is required for offline browser execution")
class DischargeDisplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_http_snapshot_preserves_missing_metrics_and_old_state_label(self):
        state = BoardState()
        state.set_connection("connected", now=0)
        battery(state, 0, 1)
        legacy = state.snapshot(now=0)
        del legacy["discharge_count"], legacy["discharge_total_seconds"]
        async with web.serve_board(lambda: legacy, port=0) as port:
            status, _, body = await request(port)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), legacy)
        row, = browser([{"snapshot": json.loads(body)}])
        self.assertEqual(row["battery_state"], "放电 · 原码 1")
        self.assertEqual(row["discharge_summary"], "Discharging × — · Total —")

    async def test_tui_http_and_browser_share_each_second_and_hour_boundary(self):
        state, clock = BoardState(), [0]
        state.set_connection("connected", now=0)
        battery(state, 0, 2)
        cases = {0: "00:00", 1: "00:01", 59: "00:59", 60: "01:00",
                 3599: "59:59", 3600: "1:00:00", 3661: "1:01:01"}
        snapshots = []
        async with web.serve_board(lambda: state.snapshot(now=clock[0]), port=0) as port:
            for seconds in range(3662):
                clock[0] = seconds + 1
                battery(state, clock[0], 1)
                if seconds not in cases:
                    continue
                status, _, body = await request(port)
                self.assertEqual(status, 200)
                value = json.loads(body)
                self.assertEqual(value, state.snapshot(now=clock[0]))
                self.assertEqual(value["discharge_count"], 1)
                self.assertEqual(value["discharge_total_seconds"], seconds)
                snapshots.append(value)
                self.assertIn(f"Discharging × 1 · Total {cases[seconds]}",
                              render_board(state, now=clock[0], width=120, color=False))
        actions = [{"snapshot": value} for value in snapshots]
        actions.append({"advance_ms": 1000})
        rows = browser(actions)
        for row, duration in zip(rows, cases.values()):
            self.assertEqual(row["discharge_summary"], f"Discharging × 1 · Total {duration}")
            self.assertEqual(row["battery_state"], "放电 · 原码 1")
        self.assertEqual(rows[-1]["discharge_summary"], rows[-2]["discharge_summary"])

    def test_session_summary_stays_visible_while_charging_idle_stale_and_offline(self):
        state = BoardState()
        state.set_connection("connected", now=0)
        battery(state, 0, 2)
        snapshots = [state.snapshot(now=0)]
        self.assertIn("Charging (2)", render_board(state, now=0, width=100, color=False))
        self.assertIn("Discharging × 0 · Total 00:00", render_board(state, now=0, width=100, color=False))
        battery(state, 1, 1)
        battery(state, 4, 2)
        snapshots.append(state.snapshot(now=4))
        self.assertIn("Charging (2)", render_board(state, now=4, width=100, color=False))
        battery(state, 5, 0)
        snapshots.extend([state.snapshot(now=5), state.snapshot(now=11)])
        state.set_connection("disconnected", now=12)
        snapshots.append(state.snapshot(now=12))
        for now in (12, 13):
            self.assertIn("Discharging × 1 · Total 00:03", render_board(state, now=now, width=100, color=False))
        rows = browser([{"snapshot": value} for value in snapshots])
        self.assertEqual(rows[0]["discharge_summary"], "Discharging × 0 · Total 00:00")
        self.assertEqual(rows[0]["battery_state"], "充电 · 原码 2")
        self.assertEqual(rows[1]["battery_state"], "充电 · 原码 2")
        self.assertEqual([row["discharge_summary"] for row in rows[1:]],
                         ["Discharging × 1 · Total 00:03"] * 4)


if __name__ == "__main__":
    unittest.main()

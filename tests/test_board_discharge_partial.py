"""Interleaved partial battery packets must not erase a fresh state sample."""

import unittest

from ecoflow_ble.board import collect_board
from ecoflow_ble.board_view import BoardState, render_board
from ecoflow_ble.board_web import _public_snapshot
from ecoflow_ble.display import DISPLAY_ROUTE_TEXT


class PartialBatteryFlows(unittest.IsolatedAsyncioTestCase):
    async def test_interleaved_partial_packets_preserve_one_transition_and_elapsed_time(self):
        clock, snapshots = [0.0], []
        state = BoardState(now=lambda: clock[0])
        async def operation(emit):
            def battery(code=None):
                emit("battery_candidate", authenticated=True,
                     readings=[] if code is None else [{"field": "cms_chg_dsg_state", "value": code}])
            emit("protocol_stage", status="owned_account_authenticated")
            battery(2)
            clock[0] = .1
            battery()
            emit("battery_candidate", authenticated=False,
                 readings=[{"field": "cms_chg_dsg_state", "value": float("nan")}])
            for at in (1, 2, 3, 4):
                clock[0] = at
                battery(1)
                battery()
                emit("battery_candidate", authenticated=True, readings=[{"field": "cms_max_chg_soc", "value": 80}])
            clock[0] = 4.5
            snapshots.append(state.snapshot(now=clock[0]))
            self.assertEqual(state.totals(now=clock[0]).discharge_total_seconds, 3.5)
            self.assertIn("Discharging × 1 · Total 00:03", render_board(state, now=clock[0], width=100, color=False))
        await collect_board(operation, state=state, now=lambda: clock[0])
        snapshot, = snapshots
        self.assertEqual(snapshot["battery"]["state_code"], 1)
        self.assertEqual((snapshot["discharge_count"], snapshot["discharge_total_seconds"]), (1, 3))
        public = _public_snapshot(snapshot)
        self.assertEqual((public["discharge_count"], public["discharge_total_seconds"]), (1, 3))
        self.assertEqual(state.snapshot(now=100)["discharge_total_seconds"], 3)

    async def test_invalid_state_freezes_elapsed_time_at_its_receipt(self):
        clock = [0.0]
        state = BoardState(now=lambda: clock[0])
        async def operation(emit):
            emit("protocol_stage", status="owned_account_authenticated")
            emit("battery_candidate", authenticated=True, readings=[{"field": "cms_chg_dsg_state", "value": 1}])
            clock[0] = 2
            emit("battery_candidate", authenticated=True, readings=[{"field": "cms_chg_dsg_state", "value": float("nan")}])
            clock[0] = 10
            self.assertEqual(state.snapshot(now=clock[0])["discharge_total_seconds"], 2)
        await collect_board(operation, state=state, now=lambda: clock[0])

    async def test_partial_packets_never_refresh_the_state_timer_past_five_seconds(self):
        clock = [0.0]
        state = BoardState(now=lambda: clock[0])
        async def operation(emit):
            emit("protocol_stage", status="owned_account_authenticated")
            emit("battery_candidate", authenticated=True, readings=[{"field": "cms_chg_dsg_state", "value": 1}])
            for at in (2, 5, 8, 10):
                clock[0] = at
                emit("battery_candidate", authenticated=True, readings=[])
            snapshot = state.snapshot(now=clock[0])
            self.assertIsNone(snapshot["battery"]["state_code"])
            self.assertEqual(snapshot["discharge_total_seconds"], 5)
        await collect_board(operation, state=state, now=lambda: clock[0])

    async def test_explicit_bad_state_or_parse_failure_breaks_continuity(self):
        for problem in ("parse_failure", "nan", "fraction", "duplicate", "unknown", "disconnect", "expired"):
            with self.subTest(problem=problem):
                clock = [0.0]
                state = BoardState(now=lambda: clock[0])
                async def operation(emit):
                    def battery(code):
                        emit("battery_candidate", authenticated=True, readings=[{"field": "cms_chg_dsg_state", "value": code}])
                    emit("protocol_stage", status="owned_account_authenticated")
                    battery(2)
                    clock[0] = 1
                    if problem == "parse_failure":
                        emit("board_diagnostic", observation={"authenticated": True, "route": DISPLAY_ROUTE_TEXT,
                            "length": 40, "recognized_route": True, "parse_failure": True, "recordable": False,
                            "retained_fields": [], "unknown_fields": []})
                    elif problem == "disconnect":
                        emit("connection_lost", disconnected_at=1)
                        emit("protocol_stage", status="owned_account_authenticated")
                    elif problem == "duplicate":
                        emit("battery_candidate", authenticated=True, readings=[
                            {"field": "cms_chg_dsg_state", "value": 2}, {"field": "cms_chg_dsg_state", "value": 2}])
                    elif problem != "expired":
                        battery({"nan": float("nan"), "fraction": 1.5, "unknown": 99}[problem])
                    clock[0] = 6 if problem == "expired" else 2
                    battery(1)
                    clock[0] += 1
                    self.assertEqual(state.snapshot(now=clock[0])["discharge_count"], 0)
                    self.assertEqual(state.snapshot(now=clock[0])["discharge_total_seconds"], 1)
                await collect_board(operation, state=state, now=lambda: clock[0])

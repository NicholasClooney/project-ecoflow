"""Offline history flows: raw measurements, explicit clocks and in-memory sinks."""

import math
import unittest

from ecoflow_ble.board_history_model import HistoryAggregator


class HistoryModelTests(unittest.TestCase):
    def setUp(self):
        self.windows, self.events = [], []
        self.history = HistoryAggregator(self.windows.append, self.events.append)
        self.connection("connected", 100)

    def connection(self, state, at):
        self.history.observe("connection", {"state": state}, monotonic=at, utc=1000 + at)

    def sample(self, at, field="pow_in_sum_w", value=36, *, port=None, kind="power_candidate"):
        reading = {"field": field, "value": value}
        if port is not None:
            reading["port"] = port
        self.history.observe(kind, {"authenticated": True, "readings": [reading]},
                             monotonic=at, utc=1000 + at)

    def close(self, at):
        self.history.close(monotonic=at, utc=1000 + at)

    def test_crossing_window_integrates_prior_power_and_preserves_raw_peaks(self):
        self.sample(108, value=36)
        self.sample(112, value=72)
        self.sample(114, value=0)
        self.history.tick(monotonic=115, utc=1115)
        self.assertEqual(len(self.windows), 1)
        self.close(116)
        first, second = self.windows
        self.assertEqual((first["utc"], second["utc"]), (1100, 1110))
        self.assertEqual((first["duration_s"], second["duration_s"]), (10, 6))
        self.assertEqual((first["partial"], second["partial"]), (False, True))
        self.assertAlmostEqual(first["input_wh"], 36 * 2 / 3600)
        self.assertAlmostEqual(second["input_wh"], (36 * 2 + 72 * 2) / 3600)
        self.assertIsNone(first["output_wh"])
        self.assertEqual(second["fields"]["pow_in_sum_w"],
                         {"last": 0, "mean": 54, "min": 0, "max": 72, "coverage_s": 4})

    def test_refresh_and_close_never_extrapolate_last_sample(self):
        self.sample(101)
        for at in (102, 103, 105, 106, 115):
            self.history.tick(monotonic=at, utc=1000 + at)
        self.close(200)
        self.assertEqual(len(self.windows), 1)
        metric = self.windows[0]["fields"]["pow_in_sum_w"]
        self.assertEqual(metric["coverage_s"], 0)
        self.assertIsNone(metric["mean"])
        self.assertIsNone(self.windows[0]["input_wh"])

    def test_gap_longer_than_five_seconds_discards_entire_interval(self):
        self.sample(101, value=100)
        self.sample(106.001, value=80)
        self.sample(110, value=60)
        self.close(111)
        self.assertAlmostEqual(self.windows[0]["fields"]["pow_in_sum_w"]["coverage_s"], 3.999)
        self.assertAlmostEqual(self.windows[0]["input_wh"], 80 * 3.999 / 3600)
        self.assertIsNone(self.windows[1]["input_wh"])

    def test_five_second_pair_survives_tick_at_exact_freshness_boundary(self):
        self.sample(105, value=36)
        self.history.tick(monotonic=110, utc=1110)
        self.sample(110, value=72)
        self.history.tick(monotonic=115, utc=1115)
        self.close(115)
        self.assertEqual(self.windows[0]["fields"]["pow_in_sum_w"]["coverage_s"], 5)
        self.assertAlmostEqual(self.windows[0]["input_wh"], .05)
        self.assertIsNone(self.windows[1]["input_wh"])

    def test_interleaved_partial_packets_preserve_independent_field_pairs(self):
        self.sample(101, value=36)
        self.sample(102, field="pow_out_sum_w", value=72)
        self.sample(102.5, field="usb_pow", value=-10, port="C1")
        self.history.observe("battery_candidate", {"authenticated": True, "readings": [],
                             "presence": {"cms_chg_dsg_state": False}}, monotonic=103, utc=1103)
        self.sample(104, field="usb_vol", value=20, port="C2")
        self.sample(105, value=18)
        self.sample(106, field="pow_out_sum_w", value=0)
        self.sample(107, field="usb_pow", value=-20, port="C1")
        self.close(108)
        row = self.windows[0]
        self.assertAlmostEqual(row["input_wh"], .04)
        self.assertAlmostEqual(row["output_wh"], .08)
        self.assertEqual(row["fields"]["C1.usb_pow"],
                         {"last": -20, "mean": -10, "min": -20, "max": -10, "coverage_s": 4.5})
        self.assertEqual(row["fields"]["C2.usb_vol"]["coverage_s"], 0)

    def test_disconnect_and_reconnect_cannot_bridge_samples_or_invent_edges(self):
        self.sample(101, value=36)
        self.connection("disconnected", 102)
        self.sample(102.5, value=900)
        self.connection("connected", 103)
        self.sample(104, value=0)
        self.sample(105, value=36)
        self.close(106)
        self.assertIsNone(self.windows[0]["input_wh"])
        self.assertEqual(self.windows[1]["fields"]["pow_in_sum_w"]["coverage_s"], 1)
        self.assertEqual(self.windows[1]["fields"]["pow_in_sum_w"]["max"], 36)
        self.assertEqual(self.windows[1]["input_wh"], 0)
        self.assertEqual([e["event"] for e in self.events],
                         ["connection", "connection", "connection", "input_restored"])
        self.assertTrue(self.events[0]["initial"])
        self.assertEqual(self.events[1]["previous"], "connected")

    def test_state_edges_are_immediate_deduplicated_and_initial_after_gaps(self):
        self.sample(101, field="cms_chg_dsg_state", value=2, kind="battery_candidate")
        self.assertEqual(self.events[-1], {"utc": 1101, "event": "state_change",
                         "field": "cms_chg_dsg_state", "previous": None, "value": 2, "initial": True})
        for i in range(1, 101):
            self.sample(101 + i / 100, field="cms_chg_dsg_state", value=2, kind="battery_candidate")
        self.assertEqual(len(self.events), 2)
        self.sample(103, field="cms_chg_dsg_state", value=1, kind="battery_candidate")
        self.assertFalse(self.events[-1]["initial"])
        self.assertEqual(self.events[-1]["previous"], 2)
        self.sample(109, field="cms_chg_dsg_state", value=2, kind="battery_candidate")
        self.assertTrue(self.events[-1]["initial"])
        self.assertIsNone(self.events[-1]["previous"])

    def test_zero_and_restore_emit_only_real_fresh_edges(self):
        for at, value in ((101, 0), (102, 0), (103, 10), (104, 12), (105, 0),
                          (106, 0), (112, 10), (113, -10), (114, 0)):
            self.sample(at, value=value)
        edges = [e for e in self.events if e["field"] == "pow_in_sum_w"]
        self.assertEqual([e["event"] for e in edges], ["input_restored", "input_zero", "input_zero"])
        self.assertEqual([e["utc"] for e in edges], [1103, 1105, 1114])
        self.assertTrue(all(not e["initial"] for e in edges))

    def test_soc_battery_and_every_port_are_allowlisted_without_identity(self):
        self.history.observe("soc_candidate", {"authenticated": True, "value": 75,
                             "device_id": "synthetic-private-identity"}, monotonic=101, utc=1101)
        for field, value in (("cms_batt_temp", -2), ("bms_min_cell_temp", 21),
                             ("bms_max_cell_temp", 24), ("bms_min_mos_temp", 25),
                             ("bms_max_mos_temp", 28), ("pow_get_bms", -2.5),
                             ("bms_chg_dsg_state", 2), ("cms_chg_dsg_state", 1),
                             ("cms_max_chg_soc", 80)):
            self.sample(102, field=field, value=value, kind="battery_candidate")
        for port in ("C1", "C2", "C3", "C4", "A1", "Pogo"):
            for field, value in (("usb_pow", 10), ("usb_vol", 5), ("usb_amp", 2)):
                self.sample(103, field=field, value=value, port=port)
        self.sample(104, field="private_serial", value=123)
        self.close(105)
        self.assertEqual(len(self.windows[0]["fields"]), 28)
        self.assertNotIn("synthetic-private-identity", repr(self.windows + self.events))
        self.assertNotIn("private_serial", repr(self.windows + self.events))
        self.assertEqual(self.windows[0]["fields"]["cms_batt_temp"]["last"], -2)

    def test_invalid_known_values_break_only_their_own_continuity(self):
        self.sample(101)
        self.sample(101, field="pow_out_sum_w", value=72)
        self.sample(102, value=float("nan"))
        self.sample(103, value=36)
        self.sample(104, field="pow_out_sum_w", value=72)
        self.close(105)
        self.assertIsNone(self.windows[0]["input_wh"])
        self.assertAlmostEqual(self.windows[0]["output_wh"], .06)

    def test_ambiguous_duplicate_field_is_not_a_sample(self):
        self.sample(101)
        self.history.observe("power_candidate", {"authenticated": True, "readings": [
            {"field": "pow_in_sum_w", "value": 36}, {"field": "pow_in_sum_w", "value": 36}]},
            monotonic=102, utc=1102)
        self.sample(103)
        self.close(104)
        self.assertIsNone(self.windows[0]["input_wh"])

    def test_untrusted_and_late_observations_never_refresh_or_leak(self):
        self.sample(101)
        self.history.observe("soc_candidate", {"authenticated": False, "value": 80}, monotonic=102, utc=1102)
        self.history.observe("secret", {"value": "private"}, monotonic=10000, utc=1102)
        self.history.observe("connection", {"state": "private"}, monotonic=10000, utc=1102)
        self.history.observe("soc_candidate", None, monotonic=10000, utc=1102)
        self.history.tick(monotonic=102, utc=1102)
        self.sample(100.5, value=99)
        self.sample(103)
        self.close(104)
        self.assertEqual(self.windows[0]["fields"]["pow_in_sum_w"]["coverage_s"], 2)
        self.assertEqual(self.windows[0]["fields"]["pow_in_sum_w"]["max"], 36)
        self.assertNotIn("private", repr(self.windows + self.events))

    def test_malformed_readings_and_duplicate_connection_do_not_reset_valid_pairs(self):
        self.sample(101)
        self.connection("connected", 102)
        for readings in (None, [], [None, {"field": []}, {"field": "usb_pow", "port": "unknown", "value": 2}]):
            self.history.observe("power_candidate", {"authenticated": True, "readings": readings},
                                 monotonic=102, utc=1102)
        self.sample(103)
        self.close(104)
        self.assertEqual(self.windows[0]["fields"]["pow_in_sum_w"]["coverage_s"], 2)
        self.assertEqual(len(self.events), 1)

    def test_wall_clock_jumps_do_not_change_window_duration_or_energy(self):
        self.history.observe("power_candidate", {"authenticated": True, "readings": [
            {"field": "pow_in_sum_w", "value": 36}]}, monotonic=108, utc=99999)
        self.history.observe("power_candidate", {"authenticated": True, "readings": [
            {"field": "pow_in_sum_w", "value": 36}]}, monotonic=112, utc=200)
        self.history.close(monotonic=113, utc=201)
        self.assertEqual([w["utc"] for w in self.windows], [1100, 1110])
        self.assertEqual([w["duration_s"] for w in self.windows], [10, 3])
        self.assertAlmostEqual(sum(w["input_wh"] for w in self.windows), .04)

    def test_fractional_and_high_uptime_windows_split_without_rounding_loops(self):
        for origin in (131069.3, 2 ** 20 - 2.7, 10 ** 9 + .3, 10 ** 12 + .3):
            with self.subTest(origin=origin):
                windows, events = [], []
                history = HistoryAggregator(windows.append, events.append)
                history.observe("connection", {"state": "connected"}, monotonic=origin, utc=1000)
                for offset in (9, 11):
                    history.observe("power_candidate", {"authenticated": True, "readings": [
                        {"field": "pow_in_sum_w", "value": 36}]},
                        monotonic=origin + offset, utc=1000 + offset)
                history.close(monotonic=origin + 12, utc=1012)
                self.assertEqual([row["utc"] for row in windows], [1000, 1010])
                self.assertEqual([row["duration_s"] for row in windows], [10, 2])
                self.assertEqual([row["fields"]["pow_in_sum_w"]["coverage_s"] for row in windows], [1, 1])
                self.assertEqual([row["input_wh"] for row in windows], [.01, .01])

    def test_exact_boundary_and_adjacent_floats_belong_to_their_correct_windows(self):
        for origin in (131069.3, 10 ** 9 + .3, 10 ** 12 + .3):
            with self.subTest(origin=origin):
                windows = []
                history = HistoryAggregator(windows.append, lambda row: None)
                history.observe("connection", {"state": "connected"}, monotonic=origin, utc=1000)
                boundary = origin + 10
                before, after = math.nextafter(boundary, -math.inf), math.nextafter(boundary, math.inf)
                for instant, value in ((before, 36), (boundary, 72), (after, 108)):
                    history.observe("power_candidate", {"authenticated": True, "readings": [
                        {"field": "pow_in_sum_w", "value": value}]}, monotonic=instant, utc=1010)
                history.close(monotonic=origin + 12, utc=1012)
                self.assertEqual(len(windows), 2)
                first, second = [row["fields"]["pow_in_sum_w"] for row in windows]
                self.assertEqual((first["min"], first["max"], first["last"]), (36, 36, 36))
                self.assertEqual((second["min"], second["max"], second["last"]), (72, 108, 108))
                self.assertEqual(first["coverage_s"], boundary - before)
                self.assertEqual(second["coverage_s"], after - boundary)
                self.assertEqual(windows[0]["input_wh"], 36 * (boundary - before) / 3600)
                self.assertEqual(windows[1]["input_wh"], 72 * (after - boundary) / 3600)

    def test_late_connection_and_state_cannot_override_newer_observations(self):
        self.sample(101, field="cms_chg_dsg_state", value=1, kind="battery_candidate")
        self.sample(103, field="cms_chg_dsg_state", value=2, kind="battery_candidate")
        self.connection("disconnected", 102)
        self.sample(102, field="cms_chg_dsg_state", value=1, kind="battery_candidate")
        self.sample(104, field="cms_chg_dsg_state", value=1, kind="battery_candidate")
        self.close(105)
        self.assertEqual([row["value"] for row in self.events], ["connected", 1, 2, 1])
        self.assertEqual(self.events[-1]["previous"], 2)
        self.assertFalse(self.events[-1]["initial"])
        self.assertEqual(self.windows[0]["fields"]["cms_chg_dsg_state"]["coverage_s"], 3)

    def test_invalidating_selected_fields_breaks_only_their_energy_and_edge_baselines(self):
        self.sample(101, value=36)
        self.sample(101, field="pow_out_sum_w", value=72)
        self.sample(101, field="cms_chg_dsg_state", value=1, kind="battery_candidate")
        self.sample(101, field="bms_chg_dsg_state", value=1, kind="battery_candidate")
        before = list(self.events)
        self.history.invalidate(["pow_in_sum_w", "cms_chg_dsg_state", "unknown", []],
                                monotonic=102, utc=1102)
        self.assertEqual(self.events, before)
        self.assertEqual(self.windows, [])
        self.sample(103, value=0)
        self.sample(103, field="pow_out_sum_w", value=72)
        self.sample(103, field="cms_chg_dsg_state", value=1, kind="battery_candidate")
        self.assertTrue(self.events[-1]["initial"])
        self.assertIsNone(self.events[-1]["previous"])
        self.sample(103, field="bms_chg_dsg_state", value=2, kind="battery_candidate")
        self.assertFalse(self.events[-1]["initial"])
        self.assertEqual(self.events[-1]["previous"], 1)
        self.close(104)
        self.assertIsNone(self.windows[0]["input_wh"])
        self.assertAlmostEqual(self.windows[0]["output_wh"], .04)
        self.assertEqual([row["event"] for row in self.events],
                         ["connection", "state_change", "state_change", "state_change", "state_change"])

    def test_invalidating_all_fields_preserves_connection_and_historical_evidence(self):
        self.sample(101, value=36)
        self.sample(101, field="cms_chg_dsg_state", value=1, kind="battery_candidate")
        self.history.invalidate(None, monotonic=102, utc=1102)
        self.sample(103, value=0)
        self.sample(103, field="cms_chg_dsg_state", value=2, kind="battery_candidate")
        self.assertTrue(self.events[-1]["initial"])
        self.sample(104, value=36)
        self.close(105)
        self.history.invalidate(None, monotonic=106, utc=1106)
        self.assertEqual(self.windows[0]["fields"]["pow_in_sum_w"]["max"], 36)
        self.assertEqual(self.windows[0]["fields"]["pow_in_sum_w"]["coverage_s"], 1)
        self.assertEqual(self.windows[0]["input_wh"], 0)
        self.assertEqual(self.events[-1]["event"], "input_restored")
        self.assertEqual(len([row for row in self.events if row["event"] == "connection"]), 1)

    def test_late_or_malformed_invalidation_cannot_destroy_a_newer_baseline(self):
        self.sample(101)
        self.history.invalidate("pow_in_sum_w", monotonic=10000, utc=1102)
        self.history.invalidate(None, monotonic=100, utc=1100)
        self.history.invalidate([], monotonic=102, utc=1102)
        self.sample(103)
        self.close(104)
        self.assertEqual(self.windows[0]["fields"]["pow_in_sum_w"]["coverage_s"], 2)

    def test_disconnect_flushes_immediately_and_reconnect_starts_a_disjoint_window(self):
        self.sample(101, value=36)
        self.sample(102, value=72)
        self.connection("disconnected", 103)
        self.assertEqual(len(self.windows), 1)
        self.assertEqual((self.windows[0]["utc"], self.windows[0]["duration_s"],
                          self.windows[0]["partial"]), (1100, 3, True))
        self.assertAlmostEqual(self.windows[0]["input_wh"], .01)
        self.assertEqual(self.events[-1]["utc"], 1103)
        self.connection("disconnected", 103.25)
        self.connection("connected", 103.5)
        self.sample(103.5, value=36)
        self.sample(105.5, value=36)
        self.connection("disconnected", 106)
        self.assertEqual(len(self.windows), 2)
        self.assertEqual((self.windows[1]["utc"], self.windows[1]["duration_s"]), (1103.5, 2.5))
        self.assertAlmostEqual(self.windows[1]["input_wh"], .02)
        self.assertLess(self.windows[0]["utc"] + self.windows[0]["duration_s"], self.windows[1]["utc"])
        self.close(200)
        self.assertEqual(len(self.windows), 2)

    def test_disconnect_settles_completed_and_partial_windows_without_trailing_energy(self):
        self.sample(108, value=36)
        self.sample(112, value=36)
        self.connection("disconnected", 113)
        self.assertEqual([row["duration_s"] for row in self.windows], [10, 3])
        self.assertEqual([row["partial"] for row in self.windows], [False, True])
        self.assertEqual([row["input_wh"] for row in self.windows], [.02, .02])
        self.connection("connected", 114)
        self.sample(114, value=36)
        self.sample(115, value=36)
        self.close(116)
        self.assertEqual(self.windows[-1]["utc"], 1114)
        self.assertEqual(self.windows[-1]["duration_s"], 2)
        self.assertEqual(self.windows[-1]["input_wh"], .01)

    def test_idle_snapshots_update_one_window_after_queued_samples_and_deduplicate_final(self):
        rows, writes, events = {}, [], []
        def upsert(row):
            rows[row["window_id"]] = row
            writes.append(row)
        history = HistoryAggregator(upsert, events.append)
        history.observe("connection", {"state": "connected"}, monotonic=0, utc=1000)
        def observe(at, value=36):
            history.observe("power_candidate", {"authenticated": True, "readings": [
                {"field": "pow_in_sum_w", "value": value}]}, monotonic=at, utc=1000 + at)
        for at in (0, 1, 3):
            observe(at)
        history.tick(monotonic=14, utc=1014)
        self.assertEqual(rows, {})
        history.tick(monotonic=16, utc=1016)
        self.assertEqual(len(writes), 1)
        self.assertEqual(list(rows), [0])
        self.assertEqual(rows[0]["fields"]["pow_in_sum_w"]["coverage_s"], 3)
        self.assertEqual(rows[0]["input_wh"], .03)
        for at in (17, 18, 100, 10000):
            history.tick(monotonic=at, utc=1000 + at)
        self.assertEqual(len(writes), 1)
        # A real frame received at t=4 was queued behind the wall-clock ticks.
        observe(4, value=0)
        self.assertEqual(events[-1]["event"], "input_zero")
        self.assertEqual(events[-1]["utc"], 1004)
        history.tick(monotonic=10001, utc=11001)
        self.assertEqual(len(writes), 2)
        self.assertEqual(list(rows), [0])
        self.assertEqual(rows[0]["input_wh"], .04)
        self.assertEqual(rows[0]["fields"]["pow_in_sum_w"]["coverage_s"], 4)
        history.close(monotonic=10002, utc=11002)
        self.assertEqual(len(writes), 2)
        self.assertEqual(len(rows), 1)

    def test_queued_disconnect_shortens_snapshot_and_reconnect_never_reuses_id(self):
        rows, writes, events = {}, [], []
        def upsert(row):
            rows[row["window_id"]] = row
            writes.append(row)
        history = HistoryAggregator(upsert, events.append)
        def connection(state, at, utc):
            history.observe("connection", {"state": state}, monotonic=at, utc=utc)
        def sample(at, utc):
            history.observe("power_candidate", {"authenticated": True, "readings": [
                {"field": "pow_in_sum_w", "value": 36}]}, monotonic=at, utc=utc)
        connection("connected", 0, 1000)
        sample(1, 1001)
        sample(3, 1003)
        history.tick(monotonic=16, utc=1016)
        self.assertEqual(rows[0]["duration_s"], 10)
        connection("disconnected", 4, 1004)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(writes), 2)
        self.assertEqual((rows[0]["utc"], rows[0]["duration_s"], rows[0]["partial"]), (1000, 4, True))
        self.assertEqual(rows[0]["input_wh"], .02)
        # A wall-clock adjustment makes the next connection reuse the old UTC.
        connection("connected", 5, 1000)
        sample(6, 1001)
        sample(7, 1002)
        history.close(monotonic=8, utc=1003)
        self.assertEqual(list(rows), [0, 1])
        self.assertEqual([row["utc"] for row in rows.values()], [1000, 1000])
        self.assertEqual(rows[1]["duration_s"], 3)
        self.assertEqual(rows[1]["input_wh"], .01)

    def test_observed_watermark_finalizes_snapshot_once_and_rejects_older_overwrite(self):
        rows, writes = {}, []
        def upsert(row):
            rows[row["window_id"]] = row
            writes.append(row)
        history = HistoryAggregator(upsert, lambda row: None)
        history.observe("connection", {"state": "connected"}, monotonic=0, utc=1000)
        def sample(at):
            history.observe("power_candidate", {"authenticated": True, "readings": [
                {"field": "pow_in_sum_w", "value": 36}]}, monotonic=at, utc=1000 + at)
        sample(1)
        sample(3)
        history.tick(monotonic=16, utc=1016)
        sample(15)  # Trusted receipt time can now finalize the old window.
        sample(4)   # This really is older than an already processed observation.
        history.tick(monotonic=26, utc=1026)
        self.assertEqual(len(writes), 2)
        self.assertEqual(list(rows), [0, 1])
        self.assertEqual(rows[0]["input_wh"], .02)
        self.assertIsNone(rows[1]["input_wh"])
        history.close(monotonic=30, utc=1030)
        self.assertEqual(len(writes), 2)

    def test_late_fresh_pair_corrects_a_published_window_across_its_boundary(self):
        rows, writes = {}, []
        def upsert(row):
            rows[row["window_id"]] = row
            writes.append(row)
        history = HistoryAggregator(upsert, lambda row: None)
        history.observe("connection", {"state": "connected"}, monotonic=0, utc=1000)
        for at in (9, 11):
            history.observe("power_candidate", {"authenticated": True, "readings": [
                {"field": "pow_in_sum_w", "value": 36}]}, monotonic=at, utc=1000 + at)
            history.tick(monotonic=at + 7, utc=1007 + at)
        self.assertEqual(len(writes), 2)
        self.assertIsNone(writes[0]["input_wh"])
        self.assertEqual(rows[0]["input_wh"], .01)
        history.close(monotonic=12, utc=1012)
        self.assertEqual(len(writes), 3)
        self.assertEqual(list(rows), [0, 1])
        self.assertEqual([row["input_wh"] for row in rows.values()], [.01, .01])
        self.assertEqual([row["fields"]["pow_in_sum_w"]["coverage_s"] for row in rows.values()], [1, 1])

    def test_empty_close_and_repeated_close_are_safe(self):
        windows, events = [], []
        empty = HistoryAggregator(windows.append, events.append)
        empty.tick(monotonic=100, utc=1100)
        empty.close(monotonic=101, utc=1101)
        empty.close(monotonic=102, utc=1102)
        empty.observe("connection", {"state": "connected"}, monotonic=103, utc=1103)
        self.assertEqual((windows, events), ([], []))
        self.sample(101)
        self.close(102)
        self.close(103)
        self.sample(104)
        self.assertEqual(len(self.windows), 1)

    def test_invalid_timestamps_and_values_do_not_poison_later_samples(self):
        for bad in (float("nan"), float("inf"), 10 ** 1000, True, "123", None):
            self.history.tick(monotonic=bad, utc=1101)
            self.history.tick(monotonic=101, utc=bad)
            self.sample(101, value=bad)
        self.history.tick(monotonic=101, utc=-1)
        self.sample(102)
        self.sample(103)
        self.close(104)
        self.assertEqual(self.windows[0]["fields"]["pow_in_sum_w"]["coverage_s"], 1)


if __name__ == "__main__":
    unittest.main()

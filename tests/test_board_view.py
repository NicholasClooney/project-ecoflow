"""User-visible flows against the installed board package."""

import json
import re
import unittest
from types import SimpleNamespace


from ecoflow_ble.board_view import BoardState, render_board
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def observe(state, event, at=10, **data):
    state.observe(event, {"authenticated": True, **data}, received_at=at)


def power(state, at=10, **ports):
    observe(state, "power_candidate", at, readings=[
        {"port": port, "field": "usb_pow", "value": value}
        for port, value in ports.items()
    ])


def render(state, now=10, width=100, color=False, recording=False):
    return render_board(state, now=now, width=width, color=color, recording=recording)


class BoardViewTests(unittest.TestCase):
    def setUp(self):
        self.state = BoardState()
        self.state.set_connection("connected")

    def test_waiting_for_data_never_invents_a_zero_or_charge_state(self):
        text = render(self.state)
        for expected in ("Battery —%", "Limit —%", "IN — W", "OUT — W",
                         "C1 — — W", "C2 — — W", "C3 — — W", "C4 — — W",
                         "Waiting", "REC off", "Ctrl-C exit"):
            self.assertIn(expected, text)
        self.assertNotIn("0.0", text)
        self.assertNotIn("Charging", text)

    def test_wide_board_shows_paired_ports_and_independent_device_totals(self):
        observe(self.state, "soc_candidate", value=79.5)
        observe(self.state, "battery_candidate", readings=[
            {"field": "cms_chg_dsg_state", "value": 2},
            {"field": "cms_max_chg_soc", "value": 80},
        ])
        observe(self.state, "power_candidate", readings=[
            {"field": "pow_in_sum_w", "value": 60.0},
            {"field": "pow_out_sum_w", "value": 30.0},
            {"port": "C2", "field": "usb_pow", "value": 59.7},
            {"port": "C2", "field": "usb_vol", "value": 20.0},
            {"port": "C2", "field": "usb_amp", "value": 3.0},
            {"port": "C3", "field": "usb_pow", "value": -29.7},
        ])
        text = render(self.state, now=11, recording=True)
        for expected in ("Battery 79.5%", "Charging (2)", "Limit 80%", "IN 60.0 W",
                         "OUT 30.0 W", "C2 IN 59.7 W", "20.0 V", "3.0 A",
                         "C3 OUT 29.7 W", "Live", "REC on"):
            self.assertIn(expected, text)
        self.assertRegex(text, r"C1[^\n]+C2")
        self.assertRegex(text, r"C3[^\n]+C4")
        self.assertNotIn("\x1b", text)

    def test_narrow_board_stacks_ports_and_wraps_all_footer_controls(self):
        power(self.state, C1=-12, C2=24, C3=0, C4=-0.0)
        text = render(self.state, width=30)
        for expected in ("C1 OUT 12.0 W", "C2 IN 24.0 W", "C3 IDLE 0.0 W",
                         "C4 IDLE 0.0 W", "Ctrl-C exit", "REC off"):
            self.assertIn(expected, text)
        self.assertNotRegex(text, r"C1[^\n]+C2")
        self.assertNotIn(" V", text)
        self.assertNotIn(" A", text)
        self.assertTrue(all(len(line) <= 30 for line in text.splitlines()))

    def test_zero_total_is_reported_but_missing_port_remains_unknown(self):
        observe(self.state, "power_candidate", readings=[
            {"field": "pow_in_sum_w", "value": 0},
            {"port": "C1", "field": "usb_amp", "value": 0.1},
        ])
        text = render(self.state)
        self.assertIn("IN 0.0 W", text)
        self.assertIn("OUT — W", text)
        self.assertIn("C1 — — W", text)
        self.assertIn("0.1 A", text)
        self.assertIn("C2 — — W", text)

    def test_state_enum_is_reported_without_net_power_or_limit_inference(self):
        for number, label in ((1, "Discharging (1)"), (2, "Charging (2)"),
                              (0, "Idle (0)"), (99, "Unknown (99)")):
            with self.subTest(state=number):
                observe(self.state, "battery_candidate", readings=[
                    {"field": "cms_chg_dsg_state", "value": number},
                    {"field": "cms_max_chg_soc", "value": 80},
                ])
                observe(self.state, "soc_candidate", value=80)
                self.assertIn(label, render(self.state))

    def test_idle_requires_a_present_fresh_zero_state_code(self):
        self.assertNotIn("Idle", render(self.state))
        self.assertIsNone(self.state.snapshot(now=10)["battery"]["state_code"])
        observe(self.state, "battery_candidate", readings=[{"field": "cms_chg_dsg_state", "value": 0}])
        self.assertIn("Idle (0)", render(self.state))
        self.assertEqual(self.state.snapshot(now=10)["battery"]["state_code"], 0)
        observe(self.state, "battery_candidate", at=16, readings=[])
        self.assertNotIn("Idle", render(self.state, now=16))
        self.assertIsNone(self.state.snapshot(now=16)["battery"]["state_code"])

    def test_sparse_updates_expire_each_field_without_hiding_new_fields(self):
        observe(self.state, "soc_candidate", value=70)
        power(self.state, C1=20, C2=-10)
        observe(self.state, "power_candidate", 14, readings=[
            {"port": "C1", "field": "usb_amp", "value": 2},
            {"port": "C2", "field": "usb_pow", "value": -12},
        ])
        observe(self.state, "battery_candidate", 15, readings=[], presence={})
        text = render(self.state, now=16)
        self.assertIn("Battery —%", text)
        self.assertIn("C1 — — W", text)
        self.assertIn("2.0 A", text)
        self.assertIn("C2 OUT 12.0 W", text)
        self.assertNotIn("sample", text)
        self.assertIn("Live", text)
        stale = render(self.state, now=20)
        self.assertIn("Stale", stale)
        self.assertNotIn("Live", stale)
        self.assertIn("C2 — — W", stale)
        self.assertIn("Stale · 6s", stale)

    def test_disconnect_hides_live_values_immediately_and_reconnect_needs_new_data(self):
        power(self.state, C2=50)
        self.assertIn("C2 IN 50.0 W", render(self.state))
        self.state.set_connection("disconnected")
        text = render(self.state, now=10.1)
        self.assertIn("Disconnected", text)
        self.assertNotIn("Live", text)
        self.assertNotIn("Live", text)
        self.assertNotIn("50.0", text)
        self.state.set_connection("connecting")
        self.assertIn("Waiting", render(self.state))
        self.state.set_connection("connected")
        self.assertNotIn("50.0", render(self.state))
        power(self.state, at=11, C2=30)
        self.state.set_connection("connected")
        self.assertIn("C2 IN 30.0 W", render(self.state, now=11))

    def test_unknown_empty_invalid_and_unauthenticated_events_do_not_refresh_age(self):
        power(self.state, C1=20)
        for event, data in [
            ("unknown_frame", {"value": 90}),
            ("soc_candidate", {"value": 101}),
            ("soc_candidate", {"value": float("nan")}),
            ("soc_candidate", {"value": True}),
            ("soc_candidate", {"value": 90, "authenticated": False}),
            ("battery_candidate", {"readings": []}),
            ("battery_candidate", {"readings": [{"field": "cms_chg_dsg_state", "value": 1.5}]}),
            ("power_candidate", {"readings": [{"field": "private", "value": 42}]}),
            ("power_candidate", {"readings": [{"port": "A1", "field": "usb_pow", "value": 42}]}),
            ("power_candidate", {"readings": [{"port": "C1", "field": "usb_pow", "value": float("inf")}]}),
        ]:
            observe(self.state, event, 14, **data)
        text = render(self.state, now=16)
        self.assertIn("Stale", text)
        self.assertIn("Stale · 6s", text)
        self.assertIn("C1 — — W", text)
        self.assertIn("Battery —%", text)

    def test_older_samples_cannot_overwrite_newer_values_or_move_age_backwards(self):
        power(self.state, at=12, C2=30)
        power(self.state, at=10, C2=90)
        observe(self.state, "soc_candidate", 11, value=75)
        text = render(self.state, now=13)
        self.assertIn("C2 IN 30.0 W", text)
        self.assertIn("Battery 75.0%", text)
        self.assertNotIn("sample", text)

    def test_malformed_inputs_cannot_print_control_codes_or_refresh_samples(self):
        for status in ("connected\x1b[2J", "", None):
            with self.assertRaises(ValueError):
                self.state.set_connection(status)
        for data in (None, {}, {"authenticated": True, "readings": None},
                     {"authenticated": True, "readings": [None, {"value": 20}]},
                     {"authenticated": True, "readings": [{"field": "pow_in_sum_w", "value": 10 ** 400}]}):
            self.state.observe("power_candidate", data, received_at=10)
        observe(self.state, "soc_candidate", float("inf"), value=90)
        observe(self.state, "battery_candidate", readings=[
            {"field": "cms_max_chg_soc", "value": 101},
            {"field": "cms_chg_dsg_state", "value": -1},
            {"field": "cms_chg_dsg_state", "value": 2 ** 32},
        ])
        self.assertIn("Waiting", render(self.state))
        self.assertNotIn("sample", render(self.state))
        with self.assertRaises(ValueError):
            render(self.state, now=float("nan"))

    def test_sample_remains_valid_at_expiry_boundary_then_expires(self):
        power(self.state, C1=12)
        self.assertIn("C1 IN 12.0 W", render(self.state, now=15))
        self.assertIn("C1 — — W", render(self.state, now=15.001))

    def test_snapshot_is_an_exact_json_allowlist_even_with_private_event_metadata(self):
        self.state = BoardState(now=lambda: 10)
        self.state.set_connection("connected", now=10)
        observe(self.state, "soc_candidate", value=73.5, device_id="private-sentinel",
                raw="private-sentinel", identity={"secret": "private-sentinel"})
        observe(self.state, "battery_candidate", readings=[
            {"field": "cms_chg_dsg_state", "value": 99},
            {"field": "cms_max_chg_soc", "value": 80},
            {"field": "private-sentinel", "value": 123},
        ])
        observe(self.state, "power_candidate", readings=[
            {"field": "pow_in_sum_w", "value": 60},
            {"field": "pow_out_sum_w", "value": 30},
            {"port": "C2", "field": "usb_pow", "value": 60},
            {"port": "C2", "field": "usb_vol", "value": 20},
            {"port": "C2", "field": "usb_amp", "value": 3},
            {"port": "C3", "field": "usb_pow", "value": -30},
            {"port": "C4", "field": "usb_pow", "value": -0.0},
        ])
        snapshot = self.state.snapshot(now=11, recording=True)
        self.assertEqual(snapshot, {
            "history": {"enabled": False, "error": False, "retention_days": 7, "bytes": None},
            "connection": "connected", "freshness": "live", "sample_age_seconds": 1.0,
            "session_elapsed_seconds": 1, "monitored_total_seconds": 1,
            "discharge_count": 0, "discharge_total_seconds": 0,
            "recording": True,
            "recording_elapsed_seconds": None, "recording_bytes": None,
            "battery": {"temperature_c": None, "soc_percent": 73.5, "state_code": 99, "charge_limit_percent": 80},
            "totals": {"input_w": 60, "output_w": 30},
            "ports": {
                "C1": {"direction": None, "watts": None, "volts": None, "amps": None},
                "C2": {"direction": "in", "watts": 60, "volts": 20, "amps": 3},
                "C3": {"direction": "out", "watts": 30, "volts": None, "amps": None},
                "C4": {"direction": "idle", "watts": 0.0, "volts": None, "amps": None},
            },
        })
        encoded = json.dumps(snapshot, allow_nan=False)
        self.assertNotIn("private-sentinel", encoded)
        self.assertEqual(json.loads(encoded), snapshot)
        self.assertIs(type(snapshot["sample_age_seconds"]), float)
        self.assertIs(type(snapshot["recording"]), bool)
        text = render(self.state, now=11, recording=True)
        for expected in ("Battery 73.5%", "Unknown (99)", "Limit 80%", "IN 60.0 W",
                         "OUT 30.0 W", "C2 IN 60.0 W", "20.0 V", "3.0 A",
                         "C3 OUT 30.0 W", "C4 IDLE 0.0 W", "Live", "REC on"):
            self.assertIn(expected, text)

    def test_snapshot_containers_are_independent_of_each_other_and_future_state(self):
        power(self.state, C2=60)
        first = self.state.snapshot(now=10)
        second = self.state.snapshot(now=10)
        first["connection"] = "mutated"
        first["battery"]["soc_percent"] = 123
        first["totals"]["input_w"] = 999
        first["ports"]["C2"]["watts"] = 999
        first["ports"]["private"] = {"secret": 1}
        self.assertEqual(self.state.snapshot(now=10), second)
        power(self.state, at=11, C2=30)
        self.assertEqual(second["ports"]["C2"]["watts"], 60)
        self.assertEqual(self.state.snapshot(now=11)["ports"]["C2"]["watts"], 30)

    def test_snapshot_and_tui_expire_partial_values_on_read_without_new_events(self):
        observe(self.state, "soc_candidate", value=70)
        power(self.state, C1=20)
        power(self.state, at=14, C2=-12)
        snapshot = self.state.snapshot(now=16)
        self.assertEqual(snapshot["freshness"], "live")
        self.assertEqual(snapshot["sample_age_seconds"], 2.0)
        self.assertIsNone(snapshot["battery"]["soc_percent"])
        self.assertIsNone(snapshot["ports"]["C1"]["watts"])
        self.assertEqual(snapshot["ports"]["C2"]["watts"], 12)
        text = render(self.state, now=16)
        self.assertIn("Battery —%", text)
        self.assertIn("C1 — — W", text)
        self.assertIn("C2 OUT 12.0 W", text)
        expired = self.state.snapshot(now=20)
        self.assertEqual(expired["freshness"], "stale")
        self.assertEqual(expired["sample_age_seconds"], 6.0)
        self.assertIsNone(expired["ports"]["C2"]["watts"])
        self.assertIsNone(expired["ports"]["C2"]["direction"])
        self.assertIn("Stale", render(self.state, now=20))

    def test_snapshot_waiting_and_disconnect_never_expose_old_readings(self):
        initial = self.state.snapshot(now=10)
        self.assertEqual(initial["freshness"], "waiting")
        self.assertIsNone(initial["sample_age_seconds"])
        self.assertFalse(initial["recording"])
        observe(self.state, "soc_candidate", value=80)
        power(self.state, C2=60)
        self.state.set_connection("disconnected")
        snapshot = self.state.snapshot(now=10.5)
        self.assertEqual(snapshot["freshness"], "offline")
        self.assertEqual(snapshot["sample_age_seconds"], 0.5)
        self.assertTrue(all(value is None for value in snapshot["battery"].values()))
        self.assertTrue(all(value is None for value in snapshot["totals"].values()))
        self.assertTrue(all(value is None for port in snapshot["ports"].values() for value in port.values()))
        self.state.set_connection("connected")
        self.assertIsNone(self.state.snapshot(now=11)["ports"]["C2"]["watts"])
        with self.assertRaises(ValueError):
            self.state.snapshot(now=float("inf"))

    def test_colors_have_equivalent_text_and_fit_even_tiny_terminal_widths(self):
        power(self.state, C1=12, C2=-24)
        observe(self.state, "battery_candidate", readings=[{"field": "cms_chg_dsg_state", "value": 2}])
        for width in (1, 12, 30, 44, 73, 74, 100):
            with self.subTest(width=width):
                colored = render(self.state, width=width, color=True)
                plain = render(self.state, width=width)
                self.assertEqual(ANSI.sub("", colored), plain)
                self.assertTrue(all(len(line) <= width for line in plain.splitlines()))
                self.assertIn("\x1b[36m", colored)
                self.assertIn("\x1b[38;5;214m", colored)
                self.assertIn("\x1b[32m", colored)
                self.assertIn("\x1b[2m", colored)


class BoardDebugTests(unittest.TestCase):
    def setUp(self):
        self.state = BoardState()
        self.state.set_connection("connected")
        observe(self.state, "soc_candidate", value=73)
        self.data = {
            "received": 42, "rate_hz": 2.5, "parse_failures": 3,
            "unknown_routes": [{"route": "01:02:03", "length": 20, "count": 4}],
            "unknown_fields": [{"field_number": 405, "wire_type": 2, "length": 8,
                                "count": 3, "last_seen_at": 8}],
        }
        self.state.diagnostics = SimpleNamespace(snapshot=lambda *, now: self.data)

    def test_switching_debug_preserves_board_state_and_public_json_snapshot(self):
        self.assertFalse(self.state.debug_visible)
        board = render(self.state)
        snapshot = self.state.snapshot(now=10)
        self.assertIn("Battery 73.0%", board)
        self.assertNotIn("Stats for nerds", board)
        self.state.debug_visible = True
        debug = render(self.state, recording=True)
        for expected in ("Stats for nerds", "Received 42", "Rate 2.5 Hz", "Parse failures 3",
                         "route 01:02:03 · len 20 · count 4", "field 405 · wire 2 · len 8",
                         "count 3 · last 2.0s ago", "Live", "REC on", "r record", "d board"):
            self.assertIn(expected, debug)
        self.assertNotIn("Battery", debug)
        self.assertTrue(debug.endswith("q / Esc quit · Ctrl-C exit"))
        self.assertEqual(self.state.snapshot(now=10), snapshot)
        self.state.debug_visible = False
        self.assertEqual(render(self.state), board)

    def test_debug_is_read_on_render_and_hidden_debug_does_not_read_diagnostics(self):
        def unavailable(*, now):
            raise AssertionError("hidden debug must not read diagnostics")
        self.state.diagnostics = SimpleNamespace(snapshot=unavailable)
        self.assertIn("Battery 73.0%", render(self.state))
        self.state.diagnostics = SimpleNamespace(snapshot=lambda *, now: {
            **self.data, "rate_hz": 10 / now,
        })
        self.state.debug_visible = True
        self.assertIn("Rate 1.0 Hz", render(self.state, now=10))
        later = render(self.state, now=20)
        self.assertIn("Rate 0.5 Hz", later)
        self.assertIn("last 12.0s ago", later)
        self.assertIn("Stale", later)

    def test_overflow_marks_rate_lower_bound_and_reports_omitted_observations(self):
        normal = render(self.state)
        public_snapshot = self.state.snapshot(now=10)
        self.data.update(rate_hz_is_lower_bound=True, overflow={
            'route_observations': 2, 'field_observations': 3,
            'field_entries': 1910, 'rate_samples': 5,
        })
        self.assertEqual(render(self.state), normal)
        self.assertEqual(self.state.snapshot(now=10), public_snapshot)
        self.state.debug_visible = True
        for width in (12, 32, 80, 100):
            with self.subTest(width=width):
                plain = render(self.state, width=width)
                colored = render(self.state, width=width, color=True)
                flattened = ' '.join(plain.split())
                for text in ('Rate >=2.5 Hz', 'Stats omitted:', 'route obs 2',
                             'field obs 3', 'field entries 1910', 'rate samples 5'):
                    self.assertIn(text, flattened)
                self.assertEqual(ANSI.sub('', colored), plain)
                self.assertTrue(all(len(line) <= width for line in plain.splitlines()))
        self.assertEqual(self.state.snapshot(now=10), public_snapshot)

    def test_rate_becomes_exact_again_while_historical_omissions_remain_visible(self):
        self.state.debug_visible = True
        before = render(self.state)
        self.data.update(rate_hz_is_lower_bound=False, overflow={
            'route_observations': 0, 'field_observations': 0,
            'field_entries': 0, 'rate_samples': 0,
        })
        self.assertEqual(render(self.state), before)
        self.data['overflow']['rate_samples'] = 7
        self.data['rate_hz_is_lower_bound'] = True
        self.assertIn('Rate >=2.5 Hz', render(self.state))
        self.data['rate_hz_is_lower_bound'] = False
        after = render(self.state)
        self.assertIn('Rate 2.5 Hz', after)
        self.assertNotIn('>=', after)
        self.assertIn('Stats omitted: rate samples 7', after)
        self.assertNotIn('route obs', after)
        self.assertNotIn('field obs', after)

    def test_missing_diagnostics_and_empty_lists_are_explicit(self):
        self.state.debug_visible = True
        self.state.diagnostics = None
        self.assertIn("Diagnostics unavailable", render(self.state))
        self.state.diagnostics = SimpleNamespace(snapshot=lambda *, now: {
            "received": 0, "rate_hz": 0.0, "parse_failures": 0,
            "unknown_routes": [], "unknown_fields": [],
        })
        text = render(self.state)
        self.assertIn("Received 0", text)
        self.assertEqual(text.count("None observed"), 2)

    def test_nested_candidate_names_are_qualified_and_extra_payload_is_not_rendered(self):
        entry = self.data["unknown_fields"][0]
        entry.update(parent_field_number=12, candidate_name="upstream_name", raw="PRIVATE")
        self.data.update(raw="PRIVATE", device_id="PRIVATE")
        self.data["unknown_routes"][0]["payload"] = "PRIVATE"
        self.state.debug_visible = True
        text = render(self.state)
        self.assertIn("field 12.405", text)
        self.assertIn("candidate: upstream_name", text)
        self.assertNotIn("PRIVATE", text)

    def test_long_lists_are_limited_and_labels_cannot_inject_terminal_controls(self):
        self.state.debug_visible = True
        self.data["unknown_routes"] *= 100
        self.data["unknown_fields"] *= 100
        for width in (32, 44, 80, 100):
            with self.subTest(width=width):
                text = render(self.state, width=width)
                self.assertIn(" more", text)
                self.assertLessEqual(len(text.splitlines()), 27)
                self.assertLess(text.count("field 405"), 10)
                self.assertTrue(all(len(line) <= width for line in text.splitlines()))
        self.data["unknown_routes"] = [{"route": "route\x1b[2J\nname", "length": 8, "count": 1}]
        self.data["unknown_fields"] = [{**self.data["unknown_fields"][0],
                                       "candidate_name": "name\x1b[2J\n" + "x" * 500}]
        text = render(self.state)
        self.assertNotIn("\x1b", text)
        self.assertIn("route?[2J?name", text)
        self.assertIn("candidate: name?[2J?", " ".join(text.split()))
        self.assertIn("...", text)
        self.assertNotIn("x" * 65, text)

    def test_debug_colors_and_plain_text_fit_wide_narrow_and_tiny_terminals(self):
        self.state.debug_visible = True
        for width in (1, 12, 30, 44, 73, 74, 100):
            with self.subTest(width=width):
                plain = render(self.state, width=width)
                colored = render(self.state, width=width, color=True)
                self.assertEqual(ANSI.sub("", colored), plain)
                self.assertTrue(all(len(line) <= width for line in plain.splitlines()))
                self.assertNotIn("\x1b", plain)


if __name__ == "__main__":
    unittest.main()

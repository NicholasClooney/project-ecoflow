"""Shared session counters through HTTP and the shipped browser, without BLE."""

import json
import unittest

from test_board_web import request, sample, web
from test_board_web_recording import NODE, browser


class TimingWebTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_safe_integer_counters_are_exposed_and_partial_snapshots_still_work(self):
        source = sample()
        source.update(session_started_at="SECRET", device_fingerprint="SECRET",
                      monitored_details={"path": "SECRET"})
        async with web.serve_board(lambda: source, port=0) as port:
            for key in ("session_elapsed_seconds", "monitored_total_seconds"):
                for value in (0, 59, 3600, 2**53 - 1, True, False, -1, 1.0, None,
                              "SECRET", {"path": "SECRET"}, [], float("nan"),
                              float("inf"), 2**53, 10**400):
                    with self.subTest(key=key, value=value):
                        source[key] = value
                        status, _, body = await request(port)
                        self.assertEqual(status, 200)
                        expected = sample()
                        if type(value) is int and 0 <= value <= 2**53 - 1:
                            expected[key] = value
                        self.assertEqual(json.loads(body), expected)
                        self.assertNotIn(b"SECRET", body)
                del source[key]
            _, _, body = await request(port)
            self.assertEqual(json.loads(body), sample())


@unittest.skipUnless(NODE, "Node is required for offline browser execution")
class TimingBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_and_browser_render_shared_duration_boundaries_alongside_rec(self):
        cases = [(0, "00:00"), (1, "00:01"), (59, "00:59"), (60, "01:00"),
                 (3599, "59:59"), (3600, "1:00:00"), (3661, "1:01:01"),
                 (360000, "100:00:00")]
        source = sample(recording=True, recording_bytes=0, discharge_count=3)
        snapshots = []
        async with web.serve_board(lambda: source, port=0) as port:
            for seconds, _ in cases:
                source.update(session_elapsed_seconds=seconds, monitored_total_seconds=seconds,
                              recording_elapsed_seconds=seconds, discharge_total_seconds=seconds)
                status, _, body = await request(port)
                self.assertEqual(status, 200)
                snapshots.append(json.loads(body))
                self.assertEqual(snapshots[-1], source)
        rows = browser([{"snapshot": value} for value in snapshots])
        for row, (_, clock) in zip(rows, cases):
            self.assertEqual(row["session_elapsed"], clock)
            self.assertEqual(row["monitored_total"], clock)
            self.assertEqual(row["recording"], f"REC on · {clock} · 0 B")
            self.assertEqual(row["discharge_summary"], f"Discharging × 3 · Total {clock}")

    async def test_waiting_stale_and_disconnected_snapshots_keep_shared_counters_visible(self):
        source = sample(session_elapsed_seconds=120, monitored_total_seconds=3661,
                        recording=True, recording_elapsed_seconds=12)
        snapshots = []
        async with web.serve_board(lambda: source, port=0) as port:
            for freshness in ("live", "waiting", "stale", "offline"):
                source["freshness"] = freshness
                source["connection"] = "disconnected" if freshness == "offline" else "connected"
                _, _, body = await request(port)
                snapshots.append(json.loads(body))
        rows = browser([{"snapshot": value} for value in snapshots])
        self.assertEqual([row["freshness"] for row in rows], ["live", "waiting", "stale", "offline"])
        for row in rows:
            self.assertEqual(row["session_elapsed"], "02:00")
            self.assertEqual(row["monitored_total"], "1:01:01")
        self.assertEqual([row["recording"] for row in rows], ["REC on · 00:12", "REC —", "REC —", "REC —"])

    def test_only_new_snapshots_advance_counters_and_recording_restart_does_not_reset_them(self):
        running = sample(session_elapsed_seconds=120, monitored_total_seconds=3661,
                         recording=True, recording_elapsed_seconds=12)
        rows = browser([
            {"snapshot": running}, {"advance_ms": 1000},
            {"advance_ms": 60000}, {"event": "visibilitychange"}, {"event": "offline"},
            {"snapshot": {**running, "session_elapsed_seconds": 181, "monitored_total_seconds": 3722,
                          "recording_elapsed_seconds": 0}},
            {"snapshot": {**running, "session_elapsed_seconds": 182, "monitored_total_seconds": 3722,
                          "recording": False}},
            {"snapshot": sample(session_elapsed_seconds=0, monitored_total_seconds=3722)},
        ])
        for row in rows[:5]:
            self.assertEqual(row["session_elapsed"], "02:00")
            self.assertEqual(row["monitored_total"], "1:01:01")
        self.assertEqual(rows[1]["recording"], "REC on · 00:12")
        self.assertEqual(rows[2]["freshness"], "stale")
        self.assertEqual(rows[5]["session_elapsed"], "03:01")
        self.assertEqual(rows[5]["monitored_total"], "1:02:02")
        self.assertEqual(rows[5]["recording"], "REC on · 00:00")
        self.assertEqual(rows[6]["session_elapsed"], "03:02")
        self.assertEqual(rows[6]["monitored_total"], "1:02:02")
        self.assertEqual(rows[6]["recording"], "REC off")
        self.assertEqual(rows[7]["session_elapsed"], "00:00")
        self.assertEqual(rows[7]["monitored_total"], "1:02:02")

    def test_missing_or_invalid_counters_show_unknown_without_losing_the_other_value(self):
        actions = [{"snapshot": sample()}]
        expected = [("—", "—")]
        for value in (None, -1, 1.5, True, "SECRET", {"path": "SECRET"}, [], 2**53):
            actions.extend([
                {"snapshot": sample(session_elapsed_seconds=value, monitored_total_seconds=60)},
                {"snapshot": sample(session_elapsed_seconds=59, monitored_total_seconds=value)},
            ])
            expected.extend([("—", "01:00"), ("00:59", "—")])
        rows = browser(actions)
        self.assertEqual([(row["session_elapsed"], row["monitored_total"]) for row in rows], expected)


if __name__ == "__main__":
    unittest.main()

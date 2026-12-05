"""Local querying/export flows never read real captures or contact devices."""

from contextlib import redirect_stdout, redirect_stderr
import csv
from datetime import datetime
import io
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import time
import unittest

from ecoflow_ble.board_history_query import local_timestamp, main, query_history
from ecoflow_ble.board_history_store import DATABASE, HistoryStore, HistoryStoreError


def window(utc, soc):
    return dict(utc=utc, duration_s=10, partial=False,
                fields={"cms_batt_soc": dict(last=soc, mean=soc, min=soc, max=soc, coverage_s=8)},
                input_wh=None, output_wh=None)


class HistoryQueryFlows(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "history"

    def test_shutdown_gap_has_adjacent_soc_but_no_inferred_energy(self):
        with HistoryStore(self.root, "device", now=lambda: 1000) as store:
            store.write_window(window(1000, 70))
        with HistoryStore(self.root, "device", now=lambda: 2000) as store:
            store.write_window(window(2000, 65))
            store.write_event(dict(utc=2000, event="connection", field="connection", previous=None,
                                   value="connected", initial=True))
        rows = list(query_history(self.root, 1000, 2010))
        gap = next(row for row in rows if row["kind"] == "unmonitored")
        self.assertEqual((gap["utc"], gap["end_utc"]), (1010, 2000))
        self.assertEqual((gap["soc_before"], gap["soc_after"]), (70, 65))
        self.assertNotIn("input_wh", gap)
        self.assertNotIn("output_wh", gap)
        self.assertEqual([row["utc"] for row in rows], sorted(row["utc"] for row in rows))

    def test_raw_observations_round_trip_through_aggregation_storage_and_query(self):
        from ecoflow_ble.board_history_model import HistoryAggregator
        with HistoryStore(self.root, "device", now=lambda: 1000) as store:
            model = HistoryAggregator(store.write_window, store.write_event)
            model.observe("connection", {"state": "connected"}, monotonic=0, utc=1000)
            for instant in (0, 4, 8, 12):
                model.observe("power_candidate", {"authenticated": True, "readings": [
                    {"field": "pow_in_sum_w", "value": 60},
                    {"field": "pow_out_sum_w", "value": 20},
                    {"field": "usb_pow", "port": "C1", "value": -20},
                ]}, monotonic=instant, utc=1000 + instant)
                model.observe("soc_candidate", {"authenticated": True, "value": 70},
                              monotonic=instant, utc=1000 + instant)
            model.observe("connection", {"state": "disconnected"}, monotonic=13, utc=1013)
            model.close(monotonic=14, utc=1014)
        rows = list(query_history(self.root, 1000, 1020))
        windows = [row for row in rows if row["kind"] == "window"]
        self.assertAlmostEqual(sum(row["input_wh"] for row in windows), 60 * 12 / 3600)
        self.assertEqual(sum(row["pow_in_sum_w.coverage_s"] for row in windows), 12)
        self.assertEqual(windows[-1]["C1.usb_pow.last"], -20)
        self.assertTrue(windows[-1]["partial"])
        self.assertEqual(next(row for row in rows if row["kind"] == "unmonitored")["utc"], 1013)
        self.assertTrue(any(row.get("value") == "disconnected" for row in rows))

    def test_gap_only_ranges_keep_nearest_soc_even_across_soc_less_windows(self):
        with HistoryStore(self.root, "device", now=lambda: 1000) as store:
            store.write_window(window(1000, 70))
            store.write_window(window(2000, 65))
            for since, until in ((1010, 2000), (1100, 1900)):
                with self.subTest(since=since, until=until):
                    rows = list(query_history(self.root, since, until))
                    self.assertEqual(len(rows), 1)
                    self.assertEqual((rows[0]["soc_before"], rows[0]["soc_after"]), (70, 65))
                    self.assertNotIn("input_wh", rows[0])
                    self.assertNotIn("output_wh", rows[0])
            for utc in (1020, 1980):
                row = window(utc, 0)
                row["fields"] = {}
                store.write_window(row)
            row = next(query_history(self.root, 1100, 1900))
            self.assertEqual((row["soc_before"], row["soc_after"]), (70, 65))

    def test_missing_history_is_unmonitored_without_creating_storage(self):
        rows = list(query_history(self.root, 1000, 2000))
        self.assertEqual(rows[0]["kind"], "unmonitored")
        self.assertFalse(self.root.exists())

    def test_export_is_private_csv_with_empty_missing_values_and_no_overwrite(self):
        with HistoryStore(self.root, "device", now=lambda: 1000) as store:
            store.write_window(window(1000, 70))
        export = Path(self.temporary.name) / "export.csv"
        args = ["--directory", str(self.root), "--since", "1970-01-01T00:16:40+00:00",
                "--until", "1970-01-01T00:33:20+00:00", "--csv", str(export)]
        self.assertEqual(main(args), 0)
        self.assertEqual(stat.S_IMODE(export.stat().st_mode), 0o600)
        with export.open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(rows[0]["cms_batt_soc.last"], "70")
        self.assertEqual(rows[0]["input_wh"], "")
        self.assertEqual(rows[1]["kind"], "unmonitored")
        original = export.read_bytes()
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(args), 1)
        self.assertEqual(export.read_bytes(), original)

    def test_naive_times_use_local_zone_and_offsets_are_honored(self):
        text = "2026-12-05T12:30:00"
        self.assertEqual(local_timestamp(text), datetime.fromisoformat(text).timestamp())
        self.assertEqual(local_timestamp("1970-01-01T01:00:00+01:00"), 0)
        self.assertEqual(local_timestamp("1970-01-01T00:00:00Z"), 0)

    def test_local_output_keeps_winter_summer_and_non_hour_offsets(self):
        previous = os.environ.get("TZ")
        def displayed(text):
            utc = local_timestamp(text)
            return next(query_history(self.root, utc, utc + 1))["local_time"]
        try:
            os.environ["TZ"] = "Europe/London"
            time.tzset()
            self.assertEqual(displayed("2026-01-15T12:00:00Z"), "2026-01-15T12:00:00+00:00")
            self.assertEqual(displayed("2026-07-15T12:00:00Z"), "2026-07-15T13:00:00+01:00")
            os.environ["TZ"] = "Asia/Kathmandu"
            time.tzset()
            self.assertEqual(displayed("2026-07-15T12:00:00Z"), "2026-07-15T17:45:00+05:45")
        finally:
            if previous is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = previous
            time.tzset()

    def test_selecting_anonymous_device_and_intersecting_window_keeps_whole_values(self):
        with HistoryStore(self.root, "one", now=lambda: 1000) as one:
            identity = one.device_id
            one.write_window(window(1000, 70))
        with HistoryStore(self.root, "two", now=lambda: 1000) as two:
            two.write_window(window(1000, 50))
        rows = list(query_history(self.root, 1005, 1008, device=identity))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["device"], identity)
        self.assertEqual(rows[0]["duration_s"], 10)
        self.assertEqual(rows[0]["cms_batt_soc.last"], 70)

    def test_paged_query_can_pause_without_pinning_a_reader_transaction(self):
        with HistoryStore(self.root, "device", now=lambda: 1000) as store:
            for index in range(300):
                store.write_window(window(1000 + index * 10, 70))
            rows = query_history(self.root, 1000, 4000)
            self.assertEqual(next(rows)["kind"], "window")
            store.write_window(window(4000, 70))
            connection = sqlite3.connect(self.root / DATABASE)
            try:
                self.assertEqual(connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
            finally:
                connection.close()
                rows.close()

    def test_invalid_local_database_text_cannot_enter_csv(self):
        with HistoryStore(self.root, "device", now=lambda: 1000) as store:
            store.write_window(window(1000, 70))
        connection = sqlite3.connect(self.root / DATABASE)
        connection.execute("UPDATE windows SET device='=PRIVATE()'")
        connection.commit()
        connection.close()
        with self.assertRaises(HistoryStoreError):
            list(query_history(self.root, 1000, 2000))

    def test_terminal_query_labels_gap_as_unmonitored_and_energy_unknown(self):
        output = io.StringIO()
        with redirect_stdout(output):
            result = main(["--directory", str(self.root), "--since", "1970-01-01T01:00:00Z",
                           "--until", "1970-01-01T02:00:00Z"])
        self.assertEqual(result, 0)
        self.assertIn("unmonitored", output.getvalue())
        self.assertIn("energy unknown", output.getvalue())


if __name__ == "__main__":
    unittest.main()

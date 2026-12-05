"""History storage flows use synthetic identities, clocks and private temp roots."""

import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

from ecoflow_ble.board_history_store import (
    DATABASE, RETENTION_SECONDS, WAL_LIMIT, HistoryStore, HistoryStoreBusy, HistoryStoreError,
)
from ecoflow_ble.board_history_query import query_history


def window(utc=1000, soc=70):
    return dict(utc=utc, duration_s=10, partial=False,
                fields={"cms_batt_soc": dict(last=soc, mean=soc, min=soc, max=soc, coverage_s=8)},
                input_wh=None, output_wh=None)


def event(utc=1000):
    return dict(utc=utc, event="connection", field="connection", previous=None, value="connected", initial=True)


class HistoryStorageFlows(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "captures" / "history"
        self.clock = [1000.0]

    def open(self, identity="synthetic-device", **kwargs):
        return HistoryStore(self.root, identity, now=lambda: self.clock[0], **kwargs)

    def test_restart_keeps_anonymous_rows_and_private_permissions(self):
        with self.open() as store:
            identity = store.device_id
            store.write_window(window())
            store.write_event(event())
            status = store.status()
            self.assertEqual((status["window_count"], status["event_count"]), (1, 1))
            self.assertEqual((status["first_utc"], status["last_utc"]), (1000, 1010))
            self.assertEqual(status["bytes"], sum(path.stat().st_size for path in self.root.iterdir()
                                                  if path.name.startswith(DATABASE)))
            for path in self.root.iterdir():
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertNotIn(b"synthetic-device", path.read_bytes())
                self.assertNotIn("synthetic-device", path.name)
            self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        with self.open() as reopened:
            self.assertEqual(reopened.device_id, identity)
            self.assertEqual(reopened.status()["window_count"], 1)
        rows = list(query_history(self.root, 999, 1011))
        actual = next(row for row in rows if row["kind"] == "window")
        self.assertEqual(actual["cms_batt_soc.last"], 70)
        self.assertEqual(actual["cms_batt_soc.coverage_s"], 8)

    def test_per_device_lock_rejects_duplicate_but_allows_other_device(self):
        with self.open() as one:
            with self.assertRaises(HistoryStoreBusy):
                self.open()
            with self.open("second-device") as two:
                self.assertNotEqual(one.device_id, two.device_id)
                one.write_window(window())
                two.write_window(window(soc=50))
                self.assertEqual(one.status()["window_count"], 1)
                self.assertEqual(two.status()["window_count"], 1)
            result = subprocess.run([sys.executable, "-B", "-c", """
import sys
from ecoflow_ble.board_history_store import HistoryStore, HistoryStoreBusy
try:
    HistoryStore(sys.argv[1], 'synthetic-device', now=lambda: 1000)
except HistoryStoreBusy:
    print('busy')
else:
    raise AssertionError('duplicate writer')
""", str(self.root)], capture_output=True, text=True, check=True, timeout=10)
            self.assertEqual(result.stdout.strip(), "busy")
        with self.open() as restarted:
            self.assertTrue(restarted.status()["enabled"])

    def test_same_identity_is_unlinkable_across_independent_history_roots(self):
        with self.open() as one:
            with HistoryStore(Path(self.temporary.name) / "other", "synthetic-device", now=lambda: 1000) as two:
                self.assertNotEqual(one.device_id, two.device_id)

    def test_startup_and_idle_maintenance_expire_only_automatic_history(self):
        manual = self.root.parent / "manual.jsonl"
        manual.parent.mkdir()
        manual.write_text("private manual capture")
        with self.open() as store:
            store.write_window(window())
            store.write_event(event())
        self.clock[0] += RETENTION_SECONDS + 11
        with self.open() as restarted:
            self.assertEqual(restarted.status()["window_count"], 0)
            self.assertEqual(restarted.status()["event_count"], 0)
            restarted.write_window(window(self.clock[0]))
            self.clock[0] += RETENTION_SECONDS + 11
            restarted.maintain()
            self.assertEqual(restarted.status()["window_count"], 0)
        self.assertEqual(manual.read_text(), "private manual capture")

    def test_retention_deletes_across_devices_and_reuses_freed_pages(self):
        with self.open() as store:
            for index in range(400):
                store.write_window(window(1000 + index * 10))
            first_size = store.status()["bytes"]
            self.clock[0] += RETENTION_SECONDS + 5000
            store.maintain()
            for index in range(400):
                store.write_window(window(self.clock[0] + index * 10))
            self.assertEqual(store.status()["window_count"], 400)
            self.assertLess(store.status()["bytes"], first_size + 128 * 1024)

    def test_unknown_fields_identity_text_nonfinite_and_bad_enums_never_persist(self):
        bad = []
        for value in (float("nan"), float("inf"), True, "private-token", 10 ** 500):
            row = window()
            row["fields"]["cms_batt_soc"]["last"] = value
            bad.append(row)
        row = window()
        row["identity"] = "private-token"
        bad.append(row)
        row = window()
        row["fields"]["raw_ble"] = row["fields"].pop("cms_batt_soc")
        bad.append(row)
        row = window()
        row["fields"]["cms_batt_soc"]["coverage_s"] = 11
        bad.append(row)
        with self.open() as store:
            for row in bad:
                with self.subTest(row=row), self.assertRaises(ValueError):
                    store.write_window(row)
            for patch in ({"value": "private-token"}, {"event": "raw_ble"}, {"field": "identity"}, {"account": 2}):
                with self.subTest(patch=patch), self.assertRaises(ValueError):
                    store.write_event(dict(event(), **patch))
            self.assertEqual(store.status()["window_count"], 0)
            self.assertEqual(store.status()["event_count"], 0)

    def test_corruption_and_missing_salt_are_visible_and_preserved(self):
        with self.open():
            pass
        path = self.root / DATABASE
        path.write_bytes(b"corrupt synthetic database")
        with self.assertRaises(HistoryStoreError) as failure:
            self.open()
        self.assertNotIn(str(self.root), str(failure.exception))
        self.assertEqual(path.read_bytes(), b"corrupt synthetic database")
        (self.root / ".salt").unlink()
        with self.assertRaisesRegex(HistoryStoreError, "salt is missing"):
            self.open()
        self.assertEqual(path.read_bytes(), b"corrupt synthetic database")

    def test_symlinks_and_hardlinks_do_not_touch_unrelated_files(self):
        external = Path(self.temporary.name) / "external"
        external.write_text("preserve")
        external.chmod(0o644)
        self.root.mkdir(parents=True)
        path = self.root / DATABASE
        path.symlink_to(external)
        with self.assertRaises(HistoryStoreError):
            self.open()
        path.unlink()
        os.link(external, path)
        with self.assertRaises(HistoryStoreError):
            self.open()
        self.assertEqual(external.read_text(), "preserve")
        self.assertEqual(stat.S_IMODE(external.stat().st_mode), 0o644)

    def test_database_full_is_visible_and_close_releases_writer_lock(self):
        connections = []
        def connect(*args, **kwargs):
            connection = sqlite3.connect(*args, **kwargs)
            connections.append(connection)
            return connection
        store = self.open(connect=connect)
        connection = connections[0]
        pages = connection.execute("PRAGMA page_count").fetchone()[0]
        connection.execute(f"PRAGMA max_page_count={pages}")
        with self.assertRaises(HistoryStoreError):
            for index in range(1000):
                store.write_window(window(1000 + index))
        self.assertFalse(store.status()["enabled"])
        self.assertIsNotNone(store.status()["error"])
        with self.assertRaises(HistoryStoreError):
            store.close()
        store.close()
        with self.open() as reopened:
            self.assertTrue(reopened.status()["enabled"])

    def test_pinned_reader_cannot_grow_wal_without_bound(self):
        store = self.open()
        store.write_window(window())
        reader = sqlite3.connect(self.root / DATABASE)
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM windows").fetchall()
        try:
            with self.assertRaisesRegex(HistoryStoreError, "WAL"):
                for index in range(5000):
                    store.write_window(window(1010 + index * 10))
            self.assertLess((self.root / (DATABASE + "-wal")).stat().st_size, WAL_LIMIT + 128 * 1024)
            self.assertFalse(store.status()["enabled"])
        finally:
            reader.close()
            with self.assertRaises(HistoryStoreError):
                store.close()

    def test_close_is_idempotent_and_prevents_additional_writes(self):
        store = self.open()
        store.close()
        store.close()
        self.assertFalse(store.status()["enabled"])
        with self.assertRaises(HistoryStoreError):
            store.write_window(window())


if __name__ == "__main__":
    unittest.main()

"""History storage flows use synthetic identities, clocks and private temp roots."""

import os
import multiprocessing
import fcntl
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

from ecoflow_ble.board_history_store import (
    DATABASE, FIELDS, RETENTION_SECONDS, WAL_LIMIT, HistoryStore, HistoryStoreBusy, HistoryStoreError,
    encode_window,
)
from ecoflow_ble.board_history_query import query_history


def window(utc=1000, soc=70):
    return dict(utc=utc, duration_s=10, partial=False,
                fields={"cms_batt_soc": dict(last=soc, mean=soc, min=soc, max=soc, coverage_s=8)},
                input_wh=None, output_wh=None)


def event(utc=1000):
    return dict(utc=utc, event="connection", field="connection", previous=None, value="connected", initial=True)


def concurrent_writer(root, identity, barrier, results):
    try:
        with HistoryStore(root, identity, now=lambda: 1000) as store:
            barrier.wait(timeout=10)
            for index in range(500):
                store.write_event(event(1000 + index))
                if index % 5 == 0:
                    store.write_window(window(1000 + index))
            device = store.device_id
        # Accepted rows may briefly be queued during contention. The durability
        # contract is checked after successful close, against the actual DB.
        connection = sqlite3.connect(Path(root) / DATABASE)
        try:
            events = connection.execute("SELECT count(*) FROM events WHERE device=?", (device,)).fetchone()[0]
            windows = connection.execute("SELECT count(*) FROM windows WHERE device=?", (device,)).fetchone()[0]
            results.put((identity, events, windows))
        finally:
            connection.close()
    except Exception as error:
        results.put((identity, type(error).__name__, str(error)))
        raise


def concurrent_reader(root, barrier, results):
    try:
        barrier.wait(timeout=10)
        for _ in range(50):
            list(query_history(root, 1000, 2000))
        results.put(("reader", "ok"))
    except Exception as error:
        results.put(("reader", type(error).__name__, str(error)))
        raise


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
                self.assertNotIn("synthetic-device", path.name)
            self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        for path in self.root.iterdir():
            self.assertNotIn(b"synthetic-device", path.read_bytes())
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

    def test_seven_days_of_current_full_windows_do_not_starve_expired_event_cleanup(self):
        with self.open() as store:
            device = store.device_id
        full = window()
        full["fields"] = {field: dict(last=42.1234567891, mean=42.1234567891,
                                     min=40.1234567891, max=45.1234567891, coverage_s=10)
                          for field in FIELDS}
        payload = encode_window(full)
        self.assertGreaterEqual(len(payload), 1831)
        # Populate a closed, synthetic v2 DB in one transaction so this scale
        # regression measures maintenance rather than 60,480 fixture commits.
        connection = sqlite3.connect(self.root / DATABASE)
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.executemany(
            "INSERT INTO windows(device,session,utc,duration_s,partial,fields,window_id) VALUES(?,?,?,?,?,?,?)",
            ((device, "synthetic", 1000 + index * 10, 10, 0, payload, index) for index in range(60480)))
        connection.execute(
            "INSERT INTO windows(device,session,utc,duration_s,partial,fields,window_id) VALUES(?,?,?,?,?,?,?)",
            (device, "synthetic", 995, 10, 0, payload, 60480))
        connection.execute(
            "INSERT INTO windows(device,session,utc,duration_s,partial,fields,window_id) VALUES(?,?,?,?,?,?,?)",
            (device, "synthetic", 900, 10, 0, payload, 60481))
        connection.execute(
            "INSERT INTO events(device,session,utc,event,field,value,initial) VALUES(?,?,?,?,?,?,?)",
            (device, "synthetic", 999, "connection", "connection", "connected", 1))
        connection.commit()
        pages_before = connection.execute("PRAGMA page_count").fetchone()[0]
        connection.close()
        statements = []
        def connect(*args, **kwargs):
            connection = sqlite3.connect(*args, **kwargs)
            connection.set_trace_callback(statements.append)
            return connection
        with self.open(connect=connect) as store:
            statements.clear()
            self.clock[0] = 1000 + RETENTION_SECONDS
            for _ in range(18):
                store.maintain()
            status = store.status()
            self.assertEqual(status["event_count"], 0)
            self.assertEqual(status["window_count"], 60481)
            self.assertFalse(status["maintenance_pending"])
            self.assertIsNone(status["error"])
            self.assertLessEqual((self.root / (DATABASE + "-wal")).stat().st_size, WAL_LIMIT)
            connection = sqlite3.connect(self.root / DATABASE)
            try:
                actual_query = next(sql for sql in statements if sql.startswith("SELECT id FROM windows "))
                plan = connection.execute("EXPLAIN QUERY PLAN " + actual_query).fetchall()
                self.assertTrue(any("SEARCH windows USING INDEX windows_time" in row[-1] for row in plan), plan)
                self.assertLessEqual(connection.execute("PRAGMA page_count").fetchone()[0], pages_before)
                self.assertEqual(connection.execute("SELECT count(*) FROM windows WHERE utc=995").fetchone()[0], 1)
                self.assertEqual(connection.execute("PRAGMA quick_check").fetchone()[0], "ok")
            finally:
                connection.close()

    def test_one_table_per_callback_still_cleans_both_tables_and_finishes_pass(self):
        ticks = [0.0]
        def monotonic():
            ticks[0] += 0.006
            return ticks[0]
        # Fill through the normal writer before switching to a clock that
        # deterministically exhausts each idle callback after one table check.
        with self.open() as store:
            for index in range(64):
                store.write_window(window(1000 + index))
                store.write_event(event(1000 + index))
        with self.open(monotonic=monotonic) as store:
            self.clock[0] += RETENTION_SECONDS + 100
            store.maintain()
            store.maintain()
            progress = store.status()
            self.assertLess(progress["window_count"], 64)
            self.assertLess(progress["event_count"], 64)
            for _ in range(20):
                store.maintain()
            self.assertEqual(store.status()["window_count"], 0)
            self.assertEqual(store.status()["event_count"], 0)
            self.assertFalse(store.status()["maintenance_pending"])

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

    def test_two_processes_each_write_500_events_while_reader_queries(self):
        with self.open():
            pass
        context = multiprocessing.get_context("spawn")
        barrier, results = context.Barrier(3), context.Queue()
        processes = [context.Process(target=concurrent_writer, args=(str(self.root), name, barrier, results))
                     for name in ("writer-one", "writer-two")]
        processes.append(context.Process(target=concurrent_reader, args=(str(self.root), barrier, results)))
        try:
            for process in processes:
                process.start()
            reports = [results.get(timeout=20) for _ in processes]
            for process in processes:
                process.join(timeout=10)
                self.assertEqual(process.exitcode, 0)
            self.assertCountEqual(reports, [("writer-one", 500, 100), ("writer-two", 500, 100), ("reader", "ok")])
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
            results.close()
        connection = sqlite3.connect(self.root / DATABASE)
        try:
            self.assertEqual(connection.execute("SELECT count(*) FROM events").fetchone()[0], 1000)
            self.assertEqual(connection.execute("SELECT count(*) FROM windows").fetchone()[0], 200)
            self.assertEqual(connection.execute("PRAGMA quick_check").fetchone()[0], "ok")
        finally:
            connection.close()

    def test_temporary_contention_buffers_fifo_then_idle_tick_persists_revisions(self):
        with self.open() as store:
            with (self.root / ".write.lock").open("rb") as blocker:
                fcntl.flock(blocker, fcntl.LOCK_EX)
                store.write_window(dict(window(soc=70), window_id=0))
                store.write_event(event())
                store.write_window(dict(window(soc=65), window_id=0))
                self.assertEqual(store.status()["pending_writes"], 3)
                self.assertEqual(store.status()["window_count"], 0)
                self.assertIsNone(store.status()["error"])
                self.assertTrue(store.status()["enabled"])
            # This is within the 60-second cleanup interval: pending writes
            # must still be retried by every idle maintenance tick.
            store.maintain()
            self.assertEqual(store.status()["pending_writes"], 0)
            self.assertEqual(store.status()["window_count"], 1)
            self.assertEqual(store.status()["event_count"], 1)
        row = next(row for row in query_history(self.root, 1000, 1010) if row["kind"] == "window")
        self.assertEqual(row["cms_batt_soc.last"], 65)

    def test_close_drains_accepted_rows_after_contention_ends(self):
        store = self.open()
        with (self.root / ".write.lock").open("rb") as blocker:
            fcntl.flock(blocker, fcntl.LOCK_EX)
            for index in range(20):
                store.write_event(event(1000 + index))
            self.assertEqual(store.status()["pending_writes"], 20)
        store.close()
        with self.open() as restarted:
            self.assertEqual(restarted.status()["event_count"], 20)

    def test_close_reports_unpersisted_buffer_and_releases_device_lock(self):
        store = self.open()
        with (self.root / ".write.lock").open("rb") as blocker:
            fcntl.flock(blocker, fcntl.LOCK_EX)
            store.write_event(event())
            with self.assertRaisesRegex(HistoryStoreError, "buffered records could not be persisted"):
                store.close()
        self.assertFalse(store.status()["enabled"])
        self.assertIsNotNone(store.status()["error"])
        store.close()
        with self.open() as restarted:
            self.assertEqual(restarted.status()["event_count"], 0)

    def test_buffer_capacity_failure_is_visible_and_accepted_rows_are_not_lost(self):
        store = self.open()
        with (self.root / ".write.lock").open("rb") as blocker:
            fcntl.flock(blocker, fcntl.LOCK_EX)
            for index in range(256):
                store.write_event(event(1000 + index))
            with self.assertRaisesRegex(HistoryStoreError, "buffer is full"):
                store.write_event(event(2000))
            self.assertEqual(store.status()["pending_writes"], 256)
            self.assertFalse(store.status()["enabled"])
        with self.assertRaisesRegex(HistoryStoreError, "buffer is full"):
            store.close()
        with self.open() as restarted:
            self.assertEqual(restarted.status()["event_count"], 256)

    def test_buffered_rows_recheck_retention_at_commit_time(self):
        with self.open() as store:
            with (self.root / ".write.lock").open("rb") as blocker:
                fcntl.flock(blocker, fcntl.LOCK_EX)
                store.write_window(dict(window(), window_id=0))
                store.write_event(event())
                self.clock[0] += RETENTION_SECONDS + 11
            store.maintain()
            self.assertEqual(store.status()["pending_writes"], 0)
            self.assertEqual(store.status()["window_count"], 0)
            self.assertEqual(store.status()["event_count"], 0)
            self.assertIsNone(store.status()["error"])

    def test_pinned_reader_defers_batched_expiry_then_idle_ticks_resume(self):
        for startup in (False, True):
            with self.subTest(startup=startup):
                self.root = Path(self.temporary.name) / str(startup)
                self.clock[0] = 1000
                store = self.open()
                full = window()
                full["fields"] = {field: dict(last=42.123456, mean=42.123456, min=40.123456,
                                             max=45.123456, coverage_s=10) for field in FIELDS}
                for index in range(6500):
                    store.write_window(dict(full, utc=1000 + index * 10, window_id=index))
                connection = sqlite3.connect(self.root / DATABASE)
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                connection.close()
                if startup:
                    store.close()
                reader = sqlite3.connect((self.root / DATABASE).as_uri() + "?mode=ro", uri=True)
                reader.execute("BEGIN")
                reader.execute("SELECT count(*) FROM windows").fetchone()
                self.clock[0] = 1000 + 6500 * 10 + RETENTION_SECONDS + 1
                if startup:
                    store = self.open()
                sizes = []
                try:
                    for _ in range(60):
                        store.maintain()
                        sizes.append((self.root / (DATABASE + "-wal")).stat().st_size)
                        self.assertLessEqual(sizes[-1], WAL_LIMIT)
                    self.assertTrue(store.status()["maintenance_pending"])
                    self.assertTrue(store.status()["enabled"])
                    self.assertIsNone(store.status()["error"])
                    self.assertGreater(store.status()["window_count"], 0)
                    reader.close()
                    for _ in range(60):
                        store.maintain()
                        if not store.status()["maintenance_pending"]:
                            break
                    self.assertFalse(store.status()["maintenance_pending"])
                    self.assertEqual(store.status()["window_count"], 0)
                    self.assertTrue(store.status()["enabled"])
                finally:
                    reader.close()
                    store.close()

    def test_delayed_expired_rows_are_not_reinserted_after_cleanup_or_restart(self):
        with self.open() as store:
            store.write_window(window())
            store.write_event(event())
            self.clock[0] += RETENTION_SECONDS + 11
            store.maintain()
            store.write_window(window())
            store.write_event(event())
            self.assertEqual(store.status()["window_count"], 0)
            self.assertEqual(store.status()["event_count"], 0)
        with self.open() as restarted:
            restarted.write_window(window())
            restarted.write_event(event())
            self.assertEqual(restarted.status()["window_count"], 0)
            self.assertEqual(restarted.status()["event_count"], 0)
        self.assertTrue(all(row["kind"] == "unmonitored" for row in query_history(self.root, 1000, 2000)))

    def test_snapshot_revisions_update_one_window_and_sessions_never_collide(self):
        with self.open() as store:
            first = dict(window(), window_id=0)
            store.write_window(first)
            wal = self.root / (DATABASE + "-wal")
            size = wal.stat().st_size
            for _ in range(20):
                store.write_window(first)
            self.assertEqual(store.status()["window_count"], 1)
            self.assertEqual(wal.stat().st_size, size)
            updated = dict(window(soc=68), window_id=0, input_wh=0.2)
            store.write_window(updated)
            rows = [row for row in query_history(self.root, 1000, 1010) if row["kind"] == "window"]
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["cms_batt_soc.last"], rows[0]["input_wh"]), (68, 0.2))
            store.write_window(dict(window(soc=65), window_id=1))
            self.assertEqual(store.status()["window_count"], 2)
        with self.open() as restarted:
            restarted.write_window(dict(window(soc=60), window_id=0))
            restarted.write_window(window(soc=59))
            restarted.write_window(window(soc=58))
            self.assertEqual(restarted.status()["window_count"], 5)

    def test_v1_database_migrates_without_changing_old_append_rows(self):
        with self.open() as store:
            store.write_window(window())
        connection = sqlite3.connect(self.root / DATABASE)
        connection.executescript("""
            DROP INDEX windows_logical;
            ALTER TABLE windows RENAME TO legacy_windows;
            CREATE TABLE windows (
                id INTEGER PRIMARY KEY, device TEXT NOT NULL, session TEXT NOT NULL,
                utc REAL NOT NULL, duration_s REAL NOT NULL, partial INTEGER NOT NULL,
                fields TEXT NOT NULL, input_wh REAL, output_wh REAL);
            INSERT INTO windows SELECT id,device,session,utc,duration_s,partial,fields,input_wh,output_wh FROM legacy_windows;
            DROP TABLE legacy_windows;
            CREATE INDEX windows_time ON windows(utc);
            CREATE INDEX windows_device_time ON windows(device,utc);
            PRAGMA user_version=1;
        """)
        connection.close()
        with self.open() as migrated:
            migrated.write_window(dict(window(soc=65), window_id=0))
            migrated.write_window(dict(window(soc=64), window_id=0))
            self.assertEqual(migrated.status()["window_count"], 2)
            rows = [row for row in query_history(self.root, 1000, 1010) if row["kind"] == "window"]
            self.assertEqual([row["cms_batt_soc.last"] for row in rows], [70, 64])
        connection = sqlite3.connect(self.root / DATABASE)
        try:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(connection.execute("PRAGMA quick_check").fetchone()[0], "ok")
        finally:
            connection.close()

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

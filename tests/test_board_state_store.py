"""Synthetic storage flows; no BLE, credentials, real captures or services."""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ecoflow_ble.board_state_store import BoardStateStore, BoardTotals, StateStoreBusy, StateStoreError


class StateStoreFlows(unittest.TestCase):
    def test_restart_restores_only_totals_and_other_devices_are_isolated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'captures' / 'board-state'
            first = BoardTotals(120.5, 3, 45.25)
            second = BoardTotals(20, 1, 4)
            with BoardStateStore(root, 'synthetic-device-A') as store:
                self.assertEqual(store.load(), BoardTotals())
                store.save(first)
                first_path = store.state_path
                with BoardStateStore(root, 'synthetic-device-B') as other:
                    self.assertEqual(other.load(), BoardTotals())
                    other.save(second)
                    self.assertNotEqual(store.state_path, other.state_path)
            with BoardStateStore(root, 'synthetic-device-A') as store:
                self.assertEqual(store.load(), first)
                self.assertEqual(store.state_path, first_path)
            with BoardStateStore(root, 'synthetic-device-B') as store:
                self.assertEqual(store.load(), second)
            self.assertEqual(json.loads(first_path.read_text()), {
                'version': 1, 'monitored_total_seconds': 120.5,
                'discharge_count': 3, 'discharge_total_seconds': 45.25,
            })
            for path in root.iterdir():
                self.assertNotIn('synthetic-device', path.name)
                self.assertNotIn(b'synthetic-device', path.read_bytes())
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(root.parent.stat().st_mode), 0o700)

    def test_same_identity_has_different_fingerprint_under_another_local_salt(self):
        with tempfile.TemporaryDirectory() as directory:
            with BoardStateStore(Path(directory) / 'one', 'device') as one:
                with BoardStateStore(Path(directory) / 'two', 'device') as two:
                    self.assertNotEqual(one.state_path.name, two.state_path.name)

    def test_running_session_rejects_reset_and_another_process_until_close(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'state'
            totals = BoardTotals(60, 2, 15)
            with BoardStateStore(root, 'device') as running:
                running.save(totals)
                with self.assertRaises(StateStoreBusy):
                    with BoardStateStore(root, 'device') as resetter:
                        resetter.reset()
                script = '''
import sys
from ecoflow_ble.board_state_store import BoardStateStore, StateStoreBusy
try:
    with BoardStateStore(sys.argv[1], 'device'):
        raise AssertionError('Concurrent session acquired lock')
except StateStoreBusy:
    print('busy')
'''
                result = subprocess.run([sys.executable, '-B', '-c', script, str(root)],
                                        capture_output=True, text=True, timeout=10, check=True)
                self.assertEqual(result.stdout.strip(), 'busy')
                self.assertEqual(running.load(), totals)
            with BoardStateStore(root, 'device') as resetter:
                self.assertEqual(resetter.reset(), BoardTotals())
            with BoardStateStore(root, 'device') as restarted:
                self.assertEqual(restarted.load(), BoardTotals())

    def test_exception_exit_releases_lock_and_closed_store_cannot_write(self):
        with tempfile.TemporaryDirectory() as directory:
            store = BoardStateStore(Path(directory) / 'state', 'device')
            with self.assertRaisesRegex(RuntimeError, 'synthetic'):
                with store:
                    store.save(BoardTotals(10, 1, 2))
                    with self.assertRaises(StateStoreError):
                        store.__enter__()
                    raise RuntimeError('synthetic')
            store.close()
            for action in (store.load, store.reset, lambda: store.save(BoardTotals())):
                with self.assertRaises(StateStoreError):
                    action()
            with BoardStateStore(Path(directory) / 'state', 'device') as other:
                self.assertEqual(other.load(), BoardTotals(10, 1, 2))

    def test_first_time_devices_race_but_both_reopen_under_the_same_salt(self):
        for iteration in range(10):
            with self.subTest(iteration=iteration), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / 'captures' / 'board-state'
                start = threading.Barrier(2)
                held = threading.Barrier(2)
                def write_device(identity, count):
                    start.wait(timeout=5)
                    with BoardStateStore(root, identity) as store:
                        held.wait(timeout=5)
                        store.save(BoardTotals(60, count, 10))
                        return store.state_path
                with ThreadPoolExecutor(max_workers=2) as pool:
                    a = pool.submit(write_device, 'device-A', 1)
                    b = pool.submit(write_device, 'device-B', 2)
                    paths = [a.result(timeout=10), b.result(timeout=10)]
                for identity, count, path in zip(('device-A', 'device-B'), (1, 2), paths):
                    with BoardStateStore(root, identity) as store:
                        self.assertEqual(store.load(), BoardTotals(60, count, 10))
                        self.assertEqual(store.state_path, path)
                self.assertEqual(len((root / '.salt').read_bytes()), 32)

    def test_corrupt_documents_are_preserved_and_later_checkpoints_recover(self):
        valid = dict(version=1, monitored_total_seconds=10, discharge_count=1, discharge_total_seconds=2)
        documents = [b'{', b'\xff', b'[]', b'null', b' ' * 4097,
                     b'[' * 1500 + b']' * 1500,
                     json.dumps(dict(valid, version=True)).encode(),
                     json.dumps(dict(valid, version=2)).encode(),
                     json.dumps(dict(valid, unexpected='identity')).encode(),
                     json.dumps({key: value for key, value in valid.items() if key != 'discharge_count'}).encode(),
                     (json.dumps(valid)[:-1] + ', "version": 1}').encode()]
        for field, bad_values in (
            ('monitored_total_seconds', [-1, True, None, '10', [], float('nan'), float('inf'), 10**400]),
            ('discharge_total_seconds', [-1, False, float('-inf')]),
            ('discharge_count', [-1, True, 1.5, '1', None]),
        ):
            documents.extend(json.dumps(dict(valid, **{field: value})).encode() for value in bad_values)
        for content in documents:
            with self.subTest(content=content[:80]), tempfile.TemporaryDirectory() as directory:
                with BoardStateStore(Path(directory) / 'state', 'device') as store:
                    store.state_path.write_bytes(content)
                    self.assertEqual(store.load(), BoardTotals())
                    self.assertIsNotNone(store.recovery_warning)
                    backup = store.corrupt_path
                    self.assertEqual(backup.read_bytes(), content)
                    self.assertFalse(store.state_path.exists())
                    store.save(BoardTotals(30, 2, 4))
                    self.assertEqual(store.load(), BoardTotals(30, 2, 4))
                    self.assertIsNone(store.recovery_warning)
                    self.assertEqual(backup.read_bytes(), content)
                    self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)

    def test_reset_preserves_a_corrupt_original_and_writes_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            with BoardStateStore(Path(directory) / 'state', 'device') as store:
                store.state_path.write_bytes(b'broken original')
                self.assertEqual(store.reset(), BoardTotals())
                backup = store.corrupt_path
                self.assertEqual(backup.read_bytes(), b'broken original')
                self.assertEqual(store.load(), BoardTotals())

    def test_failed_atomic_checkpoint_preserves_previous_totals_then_retry_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:
            fail = False
            def replace_file(source, destination):
                self.assertEqual(Path(source).parent, Path(destination).parent)
                if fail:
                    raise OSError('synthetic-private-error-detail')
                os.replace(source, destination)
            with BoardStateStore(Path(directory) / 'state', 'device', replace_file=replace_file) as store:
                original = BoardTotals(10, 1, 2)
                updated = BoardTotals(20, 2, 4)
                store.save(original)
                before = set(store.state_path.parent.iterdir())
                fail = True
                with self.assertRaises(StateStoreError) as error:
                    store.save(updated)
                self.assertNotIn('synthetic-private', str(error.exception))
                self.assertEqual(store.load(), original)
                self.assertEqual(set(store.state_path.parent.iterdir()), before)
                fail = False
                store.save(updated)
                self.assertEqual(store.load(), updated)

    def test_failed_corruption_backup_keeps_original_and_does_not_claim_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            fail = False
            def replace_file(source, destination):
                if fail:
                    raise OSError('synthetic failure')
                os.replace(source, destination)
            with BoardStateStore(Path(directory) / 'state', 'device', replace_file=replace_file) as store:
                store.state_path.write_bytes(b'broken')
                before = set(store.state_path.parent.iterdir())
                fail = True
                with self.assertRaises(StateStoreError):
                    store.load()
                self.assertEqual(store.state_path.read_bytes(), b'broken')
                self.assertIsNone(store.recovery_warning)
                self.assertEqual(set(store.state_path.parent.iterdir()), before)

    def test_invalid_values_never_replace_a_valid_checkpoint(self):
        invalid = [BoardTotals(-1, 0, 0), BoardTotals(True, 0, 0), BoardTotals(float('nan'), 0, 0),
                   BoardTotals(float('inf'), 0, 0), BoardTotals(10**400, 0, 0),
                   BoardTotals(0, -1, 0), BoardTotals(0, True, 0), BoardTotals(0, 0.5, 0),
                   BoardTotals(0, 0, -1), BoardTotals(0, 0, '2'), {}, None,
                   BoardTotals(0, 10**4100, 0)]
        with tempfile.TemporaryDirectory() as directory:
            with BoardStateStore(Path(directory) / 'state', 'device') as store:
                original = BoardTotals(10, 1, 2)
                store.save(original)
                for totals in invalid:
                    with self.subTest(totals=type(totals)), self.assertRaises(ValueError):
                        store.save(totals)
                    self.assertEqual(store.load(), original)

    def test_invalid_salt_fails_without_regenerating_or_losing_saved_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'state'
            with BoardStateStore(root, 'device') as store:
                store.save(BoardTotals(10, 1, 2))
                content = store.state_path.read_bytes()
                path = store.state_path
            (root / '.salt').write_bytes(b'incomplete')
            with self.assertRaises(StateStoreError):
                with BoardStateStore(root, 'device'):
                    self.fail('Invalid salt was accepted')
            self.assertEqual((root / '.salt').read_bytes(), b'incomplete')
            self.assertEqual(path.read_bytes(), content)

    def test_complete_directory_backup_restores_both_devices_with_original_salt(self):
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / 'original'
            restored = Path(directory) / 'restored'
            totals = {'device-A': BoardTotals(150, 4, 70), 'device-B': BoardTotals(80, 2, 30)}
            for identity, value in totals.items():
                with BoardStateStore(original, identity) as store:
                    store.save(value)
            shutil.copytree(original, restored)
            shutil.rmtree(original)
            for identity, value in totals.items():
                with BoardStateStore(restored, identity) as store:
                    self.assertEqual(store.load(), value)
                    self.assertIsNone(store.recovery_warning)

    def test_backup_missing_hidden_salt_preserves_files_until_original_salt_is_restored(self):
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / 'original'
            restored = Path(directory) / 'restored'
            totals = {'device-A': BoardTotals(150, 4, 70), 'device-B': BoardTotals(80, 2, 30)}
            for identity, value in totals.items():
                with BoardStateStore(original, identity) as store:
                    store.save(value)
            shutil.copytree(original, restored, ignore=shutil.ignore_patterns('.*'))
            before = {path.name: path.read_bytes() for path in restored.iterdir()}
            for identity in totals:
                with self.assertRaises(StateStoreError) as error:
                    with BoardStateStore(restored, identity):
                        self.fail('Missing original salt was accepted')
                self.assertIn('restore the original .salt', str(error.exception))
                self.assertNotIn(identity, str(error.exception))
                self.assertNotIn(str(restored), str(error.exception))
                self.assertFalse((restored / '.salt').exists())
                after = {path.name: path.read_bytes() for path in restored.iterdir()
                         if path.name != '.salt.lock'}
                self.assertEqual(after, before)
            shutil.copyfile(original / '.salt', restored / '.salt')
            for identity, value in totals.items():
                with BoardStateStore(restored, identity) as store:
                    self.assertEqual(store.load(), value)

    def test_missing_salt_with_only_device_lock_backup_or_checkpoint_is_not_regenerated(self):
        for name in ('a' * 64 + '.lock', 'a' * 64 + '.json',
                     'a' * 64 + '.json.corrupt-example', '.' + 'a' * 64 + '.json.example'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / 'state'
                root.mkdir()
                evidence = root / name
                evidence.write_bytes(b'preserve this evidence')
                with self.assertRaises(StateStoreError):
                    with BoardStateStore(root, 'device'):
                        self.fail('Device state evidence was ignored')
                self.assertFalse((root / '.salt').exists())
                self.assertEqual(evidence.read_bytes(), b'preserve this evidence')

    def test_salt_initialization_lock_alone_does_not_prevent_first_start(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'state'
            root.mkdir()
            (root / '.salt.lock').touch()
            with BoardStateStore(root, 'device') as store:
                self.assertEqual(store.load(), BoardTotals())
                store.save(BoardTotals(10, 1, 2))
            with BoardStateStore(root, 'device') as store:
                self.assertEqual(store.load(), BoardTotals(10, 1, 2))

    def test_symlinks_and_io_failures_do_not_touch_the_target_or_return_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'state'
            target = Path(directory) / 'outside'
            target.write_bytes(b'outside evidence')
            with BoardStateStore(root, 'device') as store:
                store.state_path.symlink_to(target)
                with self.assertRaises(StateStoreError):
                    store.load()
                self.assertEqual(target.read_bytes(), b'outside evidence')
                store.state_path.unlink()
                store.state_path.mkdir()
                with self.assertRaises(StateStoreError):
                    store.load()
            alias = Path(directory) / 'alias'
            alias.symlink_to(root, target_is_directory=True)
            with self.assertRaises(StateStoreError):
                with BoardStateStore(alias, 'device'):
                    self.fail('Symlink root was accepted')

    def test_existing_storage_permissions_are_tightened(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'state'
            with BoardStateStore(root, 'device') as store:
                store.save(BoardTotals(10, 1, 2))
            root.chmod(0o755)
            for path in root.iterdir():
                path.chmod(0o644)
            with BoardStateStore(root, 'device') as store:
                self.assertEqual(store.load(), BoardTotals(10, 1, 2))
            self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
            self.assertTrue(all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in root.iterdir()))

    def test_missing_identity_is_rejected_before_creating_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'state'
            for identity in ('', ' ', None, b'device'):
                with self.assertRaises(ValueError):
                    BoardStateStore(root, identity)
            self.assertFalse(root.exists())


if __name__ == '__main__':
    unittest.main()

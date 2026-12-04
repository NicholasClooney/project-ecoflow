"""Identity flows with in-memory boundaries only; never query the user's Keychain."""

import unittest
from contextlib import contextmanager
from types import SimpleNamespace

from ecoflow_ble.keychain import ACCOUNT, KeychainError, MacKeychain, acquire_identity, check_status


def unexpected(*args, **kwargs):
    raise AssertionError("Unexpected identity capability")


class IdentityFlows(unittest.TestCase):
    def test_first_run_saves_hidden_identity_and_next_run_reuses_it(self):
        memory = {}
        first = acquire_identity(read=lambda: memory.get("value"), write=lambda value: memory.update(value=value),
                                 prompt=lambda: "123456789")
        reused = acquire_identity(read=lambda: memory.get("value"), write=unexpected, prompt=unexpected)
        self.assertEqual((first, reused, memory), ("123456789", "123456789", {"value": "123456789"}))

    def test_temporary_run_and_explicit_replacement_have_separate_storage_behavior(self):
        self.assertEqual(acquire_identity(read=unexpected, write=unexpected, prompt=lambda: "123",
                                          temporary=True), "123")
        memory = {"value": "123"}
        self.assertEqual(acquire_identity(read=unexpected, write=lambda value: memory.update(value=value),
                                          prompt=lambda: "456", replace=True), "456")
        self.assertEqual(memory, {"value": "456"})

    def test_denial_lock_cancel_and_invalid_stored_value_never_prompt_or_overwrite(self):
        for status in [-128, -25293, -25308, -25291, 99]:
            with self.subTest(status=status), self.assertRaises(KeychainError):
                acquire_identity(read=lambda: check_status(status), write=unexpected, prompt=unexpected)
        with self.assertRaisesRegex(KeychainError, "Stored identity is invalid"):
            acquire_identity(read=lambda: "bad-secret", write=unexpected, prompt=unexpected)

    def test_bad_or_cancelled_first_input_is_never_saved(self):
        for value in ["", "0", "0000", "１２", " 123", "1" * 33]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                acquire_identity(read=lambda: None, write=unexpected, prompt=lambda: value)
        def cancel():
            raise EOFError()
        with self.assertRaises(EOFError):
            acquire_identity(read=lambda: None, write=unexpected, prompt=cancel)


class NativeAdapterFlows(unittest.TestCase):
    def boundary(self, *, read_status=-25300, add_status=0, update_status=0, delete_status=0):
        # Deliberately bypass __init__: even framework loading is outside these tests.
        adapter = object.__new__(MacKeychain)
        requests, released = [], []
        @contextmanager
        def dictionary(entries):
            yield entries
        adapter.dictionary = dictionary
        def copy(query, result):
            requests.append(("read", query))
            return read_status
        def add(attributes, result):
            requests.append(("add", attributes))
            return add_status
        def update(query, attributes):
            requests.append(("update", query, attributes))
            return update_status
        def delete(query):
            requests.append(("delete", query))
            return delete_status
        adapter.sec = SimpleNamespace(SecItemCopyMatching=copy, SecItemAdd=add,
                                     SecItemUpdate=update, SecItemDelete=delete)
        adapter.cf = SimpleNamespace(CFRelease=released.append)
        return adapter, requests

    def test_only_missing_item_returns_none_and_queries_use_fixed_namespace(self):
        adapter, requests = self.boundary()
        self.assertIsNone(adapter.read())
        self.assertEqual(requests[0][1]["kSecAttrService"], "io.ecoflow-ble.board")
        self.assertEqual(requests[0][1]["kSecAttrAccount"], ACCOUNT)
        for status in [-128, -25293, -25308, -25291]:
            with self.subTest(status=status), self.assertRaises(KeychainError):
                self.boundary(read_status=status)[0].read()

    def test_explicit_replace_updates_without_delete_and_clear_handles_missing(self):
        adapter, requests = self.boundary()
        adapter.replace("123456789")
        self.assertEqual([item[0] for item in requests], ["update"])
        self.assertEqual(requests[-1][2], {"kSecValueData": b"123456789"})
        self.assertEqual(requests[-1][1], adapter.query())
        adapter.clear()
        self.assertEqual(requests[-1], ("delete", adapter.query()))
        self.boundary(delete_status=-25300)[0].clear()

    def test_concurrent_first_save_preserves_the_winner_without_update_or_delete(self):
        adapter, requests = self.boundary(add_status=-25299)
        memory = {}
        def prompt():
            memory["value"] = "456"  # Another process saved while getpass waited.
            return "123"
        with self.assertRaisesRegex(KeychainError, "existing value kept"):
            acquire_identity(read=lambda: memory.get("value"), write=adapter.write, prompt=prompt)
        self.assertEqual(memory, {"value": "456"})
        self.assertEqual([item[0] for item in requests], ["add"])
        self.assertEqual(acquire_identity(read=lambda: memory["value"], write=unexpected, prompt=unexpected), "456")

    def test_replacement_of_absent_item_still_preserves_a_concurrent_create(self):
        adapter, requests = self.boundary(update_status=-25300, add_status=-25299)
        with self.assertRaisesRegex(KeychainError, "existing value kept"):
            adapter.replace("123")
        self.assertEqual([item[0] for item in requests], ["update", "add"])

    def test_write_denial_never_updates_or_deletes_existing_data(self):
        adapter, requests = self.boundary(add_status=-25293)
        with self.assertRaises(KeychainError):
            adapter.write("123")
        self.assertEqual([item[0] for item in requests], ["add"])
        adapter, requests = self.boundary()
        with self.assertRaises(ValueError):
            adapter.write("0")
        self.assertEqual(requests, [])

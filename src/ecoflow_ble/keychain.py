"""One macOS generic-password item; no subprocess, environment or file fallback."""

import ctypes as C
import sys
from contextlib import contextmanager

SERVICE = "private-keychain-service-redacted"
ACCOUNT = "owned-account-user-id"


class KeychainError(RuntimeError):
    """Safe, fixed diagnostics only: never include a stored value."""


def check_status(status):
    if status == 0:
        return
    message = {
        -128: "Keychain access was cancelled; no identity was changed.",
        -25293: "Keychain access was denied or authentication failed.",
        -25308: "Keychain is locked or interaction is unavailable; unlock it and retry manually.",
        -25291: "Keychain is unavailable; retry manually or use --temporary-id.",
    }.get(status, "Keychain operation failed; retry manually or use --temporary-id.")
    raise KeychainError(message)


def acquire_identity(*, read, write, prompt, temporary=False, replace=False):
    from ecoflow_ble.type7_auth import validate_user_id
    if temporary:
        return validate_user_id(prompt())
    if not replace:
        value = read()
        if value is not None:
            try:
                return validate_user_id(value)
            except ValueError:
                raise KeychainError("Stored identity is invalid; use --replace-id or --clear-id.") from None
    value = validate_user_id(prompt())
    write(value)
    return value


class MacKeychain:
    """Native Security.framework adapter. Construction itself never queries items."""

    def __init__(self):
        if sys.platform != "darwin":
            raise KeychainError("macOS Keychain is required; use --temporary-id on another platform.")
        self.cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self.sec = C.CDLL("/System/Library/Frameworks/Security.framework/Security")
        signatures = {
            "CFStringCreateWithCString": (C.c_void_p, [C.c_void_p, C.c_char_p, C.c_uint32]),
            "CFDataCreate": (C.c_void_p, [C.c_void_p, C.c_void_p, C.c_long]),
            "CFDataGetLength": (C.c_long, [C.c_void_p]),
            "CFDataGetBytePtr": (C.c_void_p, [C.c_void_p]),
            "CFDictionaryCreate": (C.c_void_p, [C.c_void_p, C.c_void_p, C.c_void_p, C.c_long, C.c_void_p, C.c_void_p]),
            "CFRelease": (None, [C.c_void_p]),
        }
        for name, (result, args) in signatures.items():
            function = getattr(self.cf, name)
            function.restype, function.argtypes = result, args
        for name, args in {
            "SecItemCopyMatching": [C.c_void_p, C.POINTER(C.c_void_p)],
            "SecItemAdd": [C.c_void_p, C.c_void_p],
            "SecItemUpdate": [C.c_void_p, C.c_void_p],
            "SecItemDelete": [C.c_void_p],
        }.items():
            function = getattr(self.sec, name)
            function.restype, function.argtypes = C.c_int32, args

    def constant(self, name):
        library = self.cf if name.startswith("kCF") else self.sec
        return C.c_void_p.in_dll(library, name).value

    @contextmanager
    def dictionary(self, entries):
        owned = []
        try:
            keys, values = [], []
            for key, value in entries.items():
                keys.append(self.constant(key))
                if isinstance(value, bytes):
                    ref = self.cf.CFDataCreate(None, value, len(value))
                    owned.append(ref)
                elif value.startswith("kSec") or value == "kCFBooleanTrue":
                    ref = self.constant(value)
                else:
                    ref = self.cf.CFStringCreateWithCString(None, value.encode("utf-8"), 0x08000100)
                    owned.append(ref)
                if not ref:
                    raise KeychainError("Cannot allocate Keychain request.")
                values.append(ref)
            array = C.c_void_p * len(keys)
            ref = self.cf.CFDictionaryCreate(None, array(*keys), array(*values), len(keys),
                C.addressof(C.c_byte.in_dll(self.cf, "kCFTypeDictionaryKeyCallBacks")),
                C.addressof(C.c_byte.in_dll(self.cf, "kCFTypeDictionaryValueCallBacks")))
            if not ref:
                raise KeychainError("Cannot allocate Keychain request.")
            owned.append(ref)
            yield ref
        finally:
            for ref in reversed(owned):
                if ref:
                    self.cf.CFRelease(ref)

    def query(self):
        return dict(kSecClass="kSecClassGenericPassword", kSecAttrService=SERVICE, kSecAttrAccount=ACCOUNT)

    def read(self):
        result = C.c_void_p()
        with self.dictionary(dict(self.query(), kSecReturnData="kCFBooleanTrue",
                                  kSecMatchLimit="kSecMatchLimitOne")) as query:
            status = self.sec.SecItemCopyMatching(query, C.byref(result))
        try:
            if status == -25300:  # Only genuine absence permits first-use prompting.
                return None
            check_status(status)
            if not result.value:
                raise KeychainError("Keychain returned no identity data.")
            size = self.cf.CFDataGetLength(result)
            if not 1 <= size <= 32:
                raise KeychainError("Stored identity is invalid; use --replace-id or --clear-id.")
            try:
                return C.string_at(self.cf.CFDataGetBytePtr(result), size).decode("ascii")
            except UnicodeDecodeError:
                raise KeychainError("Stored identity is invalid; use --replace-id or --clear-id.") from None
        finally:
            if result.value:
                self.cf.CFRelease(result)

    def write(self, value):
        """Create only: a concurrent first run must never overwrite an item."""
        from ecoflow_ble.type7_auth import validate_user_id
        data = validate_user_id(value).encode("ascii")
        with self.dictionary(dict(self.query(), kSecValueData=data)) as attributes:
            status = self.sec.SecItemAdd(attributes, None)
        if status == -25299:
            raise KeychainError("Identity was saved by another process; existing value kept. Retry to reuse it.")
        check_status(status)

    def replace(self, value):
        """Only the explicit replacement action may update an existing item."""
        from ecoflow_ble.type7_auth import validate_user_id
        data = validate_user_id(value).encode("ascii")
        with self.dictionary(self.query()) as query, self.dictionary(dict(kSecValueData=data)) as update:
            status = self.sec.SecItemUpdate(query, update)
        if status == -25300:
            self.write(value)  # Still preserve a concurrent creation on this path.
            return
        check_status(status)

    def clear(self):
        with self.dictionary(self.query()) as query:
            status = self.sec.SecItemDelete(query)
        if status != -25300:
            check_status(status)

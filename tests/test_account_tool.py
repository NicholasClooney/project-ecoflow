"""Offline flows: verified source opens; failure never opens unverified HTML."""

import hashlib
from contextlib import redirect_stdout
from http.client import IncompleteRead
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from account_tool import MAX_BYTES, TEXT_RESULT_RENDERER, harden_page, main, prepare_and_open


def unchanged(page):
    """Identity transform for tests concerned only with filesystem boundaries."""
    return page


class AccountToolFlowTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("ECOFLOW_TEST_ACCOUNT_SOURCE") and shutil.which("node"),
                         "Needs audited local HTML and Node for the offline form flow")
    def test_non_latin1_password_restores_form_without_a_network_request(self):
        original = Path(os.environ["ECOFLOW_TEST_ACCOUNT_SOURCE"]).read_bytes()
        with tempfile.TemporaryDirectory() as root:
            path = prepare_and_open(lambda: original, lambda _: None, temp_root=root)
            page = path.read_text()
        scripts = re.findall(r"<script>(.*?)</script>", page, re.DOTALL)
        self.assertEqual(len(scripts), 1)
        self.assertNotIn("try selecting the host explicitly", page)
        # Run the actual local submit handler only against a synthetic DOM and
        # blocked network capability. These are benign inputs, not credentials.
        program = """
const assert = require('node:assert/strict');
const vm = require('node:vm');
const elements = new Map();
function element(id) {
    if (!elements.has(id)) elements.set(id, {
        value: '', style: {}, disabled: false, className: '', textContent: '',
        events: {}, classList: {add() {}, remove() {}}, focus() {},
        addEventListener(name, callback) { this.events[name] = callback; },
        set innerHTML(value) { throw new Error('HTML parsing forbidden'); }
    });
    return elements.get(id);
}
let requests = 0;
const context = {
    document: {getElementById: element,
        documentElement: {setAttribute() {}, getAttribute() { return 'dark'; }}},
    localStorage: {getItem() { return null; }, setItem() {}},
    btoa,
    fetch() { requests++; throw new Error('Network forbidden in this test'); }
};
""" + "vm.runInNewContext(" + json.dumps(scripts[0]) + ", context);\n" + """
element('email').value = 'synthetic@example.invalid';
element('password').value = 'synthetic-密码';
element('region').value = 'auto';
(async () => {
    await element('loginForm').events.submit({preventDefault() {}});
    assert.equal(requests, 0);
    assert.equal(element('password').value, '');
    assert.equal(element('loginBtn').disabled, false);
    assert.equal(element('spinner').style.display, 'none');
    assert.equal(element('result').style.display, 'block');
    assert.equal(element('result').className, 'result error');
    assert.equal(element('resultContent').textContent,
        'Login failed or invalid account ID. Check your account in the official App.');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        subprocess.run([shutil.which("node"), "-e", program], check=True, capture_output=True)

    @unittest.skipUnless(os.environ.get("ECOFLOW_TEST_ACCOUNT_SOURCE"),
                         "Set ECOFLOW_TEST_ACCOUNT_SOURCE to the audited local HTML")
    def test_pinned_external_source_is_verified_then_hardened_before_opening(self):
        original = Path(os.environ["ECOFLOW_TEST_ACCOUNT_SOURCE"]).read_bytes()
        opened = []
        with tempfile.TemporaryDirectory() as root:
            path = prepare_and_open(
                lambda: original, lambda p: opened.append(p.read_bytes()), temp_root=root,
            )
            page = path.read_bytes()
            self.assertEqual(opened, [page])
            self.assertNotEqual(page, original)
            self.assertNotIn(b"innerHTML", page)
            self.assertNotIn(b"${loginResult.userId}", page)
            self.assertNotIn(b"${loginResult.error}", page)
            self.assertIn(TEXT_RESULT_RENDERER.encode(), page)
            self.assertIn(b"showResult(true, loginResult.userId);", page)
            self.assertEqual(page.count(b"document.getElementById('password').value = '';"), 1)

    def test_command_rejects_account_arguments_without_echoing_them(self):
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parents[1] / "account_tool.py"),
             "--user-id", "synthetic-private-value"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("synthetic-private-value", result.stdout + result.stderr)

    def test_verified_page_opens_privately_and_remains_for_browser(self):
        page = b"<html>synthetic offline fixture</html>"
        opened = []
        with tempfile.TemporaryDirectory() as root:
            def launch(path):
                opened.append(path.read_bytes())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)

            path = prepare_and_open(
                lambda: page, launch,
                expected_sha256=hashlib.sha256(page).hexdigest(), temp_root=root,
                transform=unchanged,
            )
            self.assertEqual(opened, [page])
            self.assertEqual(path.read_bytes(), page)

    def test_changed_or_oversized_download_never_opens_or_creates_files(self):
        for page in (b"", b"changed upstream HTML", b"x" * (MAX_BYTES + 1)):
            with self.subTest(size=len(page)), tempfile.TemporaryDirectory() as root:
                with self.assertRaises(ValueError):
                    prepare_and_open(
                        lambda: page, lambda _: self.fail("unverified page opened"),
                        temp_root=root, transform=lambda _: self.fail("unverified page transformed"),
                    )
                self.assertEqual(list(Path(root).iterdir()), [])

    def test_offline_download_never_opens_or_creates_files(self):
        def offline():
            raise OSError("offline")

        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(OSError):
                prepare_and_open(
                    offline, lambda _: self.fail("browser opened while offline"),
                    temp_root=root,
                )
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_browser_failure_removes_temporary_copy(self):
        page = b"<html>synthetic offline fixture</html>"

        def unavailable(_):
            raise subprocess.CalledProcessError(1, "open")

        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(subprocess.CalledProcessError):
                prepare_and_open(
                    lambda: page, unavailable,
                    expected_sha256=hashlib.sha256(page).hexdigest(), temp_root=root,
                    transform=unchanged,
                )
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_unexpected_source_shape_stops_before_writing_or_opening(self):
        page = b"synthetic source with missing transformation boundaries"
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(ValueError):
                prepare_and_open(
                    lambda: page, lambda _: self.fail("unhardened page opened"),
                    expected_sha256=hashlib.sha256(page).hexdigest(), temp_root=root,
                )
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_incomplete_http_response_reports_generic_failure_without_traceback(self):
        def interrupted():
            raise IncompleteRead(b"synthetic-response-data", 30)

        output = io.StringIO()
        with redirect_stdout(output):
            status = main([], download=interrupted,
                          launch=lambda _: self.fail("incomplete page opened"))
        self.assertEqual(status, 1)
        self.assertIn("stopped", output.getvalue())
        self.assertNotIn("synthetic-response-data", output.getvalue())
        self.assertNotIn("Traceback", output.getvalue())

    @unittest.skipUnless(shutil.which("node"), "Node is needed for offline JS boundary checks")
    def test_renderer_displays_only_numeric_strings_as_text_and_generic_errors(self):
        # Execute only our renderer with benign synthetic data, never upstream
        # login code, an attack payload, DOM HTML parsing, or network access.
        program = """
const assert = require('node:assert/strict');
const result = {style: {}, className: ''};
const resultTitle = {textContent: ''};
const resultContent = {
    textContent: '',
    set innerHTML(value) { throw new Error('HTML sink must never be used'); }
};
""" + TEXT_RESULT_RENDERER + """
showResult(true, '123456');
assert.equal(resultContent.textContent, '123456');
assert.equal(result.className, 'result success');
for (const value of [123456, '', 'not-a-number', '123\\n', null, undefined]) {
    showResult(true, value);
    assert.equal(result.className, 'result error');
    assert.equal(resultContent.textContent,
        'Login failed or invalid account ID. Check your account in the official App.');
}
showResult(false, 'synthetic server detail');
assert.equal(resultContent.textContent,
    'Login failed or invalid account ID. Check your account in the official App.');
"""
        subprocess.run([shutil.which("node"), "-e", program], check=True, capture_output=True)


if __name__ == "__main__":
    unittest.main()

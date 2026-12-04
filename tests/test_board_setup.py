"""First-use board setup with synthetic identity, browser and transport capabilities."""

import io
import os
import shutil
from pathlib import Path
import unittest
from contextlib import redirect_stderr
from types import SimpleNamespace

from ecoflow_ble.board import IdentityCancelled, main
from ecoflow_ble.keychain import check_status
from test_board_web_cli import available_port, evidence_directory, get, unexpected


class FirstUseSetupFlows(unittest.TestCase):
    def run_board(self, *, read, write=unexpected, prompt=unexpected, choose=unexpected,
                  interactive=lambda: True, open_account=unexpected, session=unexpected, args=None, on_finish=lambda: None):
        output, errors = io.StringIO(), io.StringIO()
        with evidence_directory(), redirect_stderr(errors):
            try:
                main(args or ["--no-web"], make_keychain=lambda: SimpleNamespace(read=read, write=write),
                     prompt=prompt, choose_identity=choose, identity_interactive=interactive,
                     open_account=open_account, load_primitives=lambda _: object(),
                     run_session=session, output=output)
                code = 0
            except SystemExit as exc:
                code = exc.code
            on_finish()
        return code, output.getvalue() + errors.getvalue()

    @unittest.skipUnless(os.environ.get('ECOFLOW_TEST_ACCOUNT_SOURCE'), 'Needs audited public HTML')
    def test_browser_choice_uses_shared_fixed_source_verification_and_local_hardening(self):
        from ecoflow_ble.account_tool import open_account_tool
        original = Path(os.environ['ECOFLOW_TEST_ACCOUNT_SOURCE']).read_bytes()
        opened, saved = [], []
        def launch(path):
            page = path.read_bytes()
            self.assertNotEqual(page, original)
            self.assertNotIn(b'innerHTML', page)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            opened.append(path)
        def browser():
            open_account_tool(download=lambda: original, launch=launch, output=io.StringIO())
        async def session(*args, **options):
            self.assertEqual(len(opened), 1)
        try:
            code, output = self.run_board(read=lambda: None, choose=lambda: '2',
                open_account=browser, prompt=lambda: '123456789', write=saved.append, session=session)
            self.assertEqual(code, 0, output)
            self.assertEqual(saved, ['123456789'])
        finally:
            for path in opened:
                shutil.rmtree(path.parent)

    def test_saved_identity_skips_all_first_use_capabilities_even_without_interactive_input(self):
        connected = []
        async def session(*args, **options):
            options['prepare']()  # Idempotent original session seam.
            connected.append(True)
        code, output = self.run_board(read=lambda: '123456789', interactive=unexpected, session=session)
        self.assertEqual(code, 0, output)
        self.assertEqual(connected, [True])
        self.assertNotIn('123456789', output)
        self.assertNotIn('setup method', output)

    def test_missing_identity_known_and_browser_routes_save_only_valid_hidden_id_before_session(self):
        for choice in ['1', '2']:
            with self.subTest(choice=choice):
                memory, opened, connected = {}, [], []
                def browser():
                    opened.append('verified tool')
                def hidden():
                    self.assertEqual(opened, [] if choice == '1' else ['verified tool'])
                    return '123456789'
                async def session(*args, **options):
                    self.assertEqual(memory, {'id': '123456789'})
                    options['prepare']()
                    connected.append(True)
                code, output = self.run_board(read=lambda: memory.get('id'),
                    write=lambda value: memory.update(id=value), prompt=hidden, choose=lambda: choice,
                    open_account=browser if choice == '2' else unexpected, session=session)
                self.assertEqual(code, 0, output)
                self.assertEqual(connected, [True])
                self.assertNotIn('123456789', output)
                self.assertIn('hidden prompt', output)

    def test_denial_locked_cancel_and_invalid_saved_value_never_offer_setup(self):
        readers = [lambda status=status: check_status(status) for status in [-128, -25293, -25308, -25291]]
        readers.append(lambda: 'private-invalid-id')
        for read in readers:
            code, output = self.run_board(read=read)
            self.assertEqual(code, 1, output)
            self.assertNotIn('setup method', output)
            self.assertNotIn('private-invalid-id', output)

    def test_noninteractive_missing_identity_exits_before_choice_browser_storage_or_ble(self):
        code, output = self.run_board(read=lambda: None, interactive=lambda: False)
        self.assertEqual(code, 1, output)
        self.assertIn('interactive terminal', output)
        self.assertNotIn('Choice', output)

    def test_browser_download_verification_or_open_failure_stops_before_hidden_input_storage_or_ble(self):
        for error in [OSError('private path'), ValueError('private page'), RuntimeError('private response')]:
            def browser():
                raise error
            code, output = self.run_board(read=lambda: None, choose=lambda: '2', open_account=browser,
                args=['--no-web', '--output', 'captures/not-created.jsonl'],
                on_finish=lambda: self.assertFalse(Path('captures/not-created.jsonl').exists()))
            self.assertEqual(code, 1, output)
            self.assertIn('uv run ecoflow-account', output)
            self.assertNotIn(str(error), output)

    def test_q_eof_and_interrupt_cancel_without_storage_or_session(self):
        for choice in ['q', 'Q', '']:
            code, output = self.run_board(read=lambda: None, choose=lambda: choice)
            self.assertEqual(code, 130, output)
        for boundary in ['choose', 'prompt', 'open_account']:
            for error in [EOFError(), IdentityCancelled(), KeyboardInterrupt()]:
                def cancel():
                    raise error
                options = dict(choose=lambda: '1', prompt=unexpected)
                if boundary == 'choose':
                    options['choose'] = cancel
                elif boundary == 'prompt':
                    options['prompt'] = cancel
                else:
                    options.update(choose=lambda: '2', open_account=cancel)
                code, output = self.run_board(read=lambda: None, **options)
                # EOF from the launcher is a tool failure; input EOF is cancellation.
                self.assertEqual(code, 1 if boundary == 'open_account' and isinstance(error, EOFError) else 130, output)

    def test_bad_menu_and_hidden_id_never_store_or_start_a_session(self):
        code, output = self.run_board(read=lambda: None, choose=lambda: 'private-email@example.invalid')
        self.assertEqual(code, 1, output)
        self.assertNotIn('private-email@example.invalid', output)
        for value in ['', '000', 'private-password', '１２', '1' * 33]:
            code, output = self.run_board(read=lambda: None, choose=lambda: '1', prompt=lambda: value)
            self.assertEqual(code, 1, output)
            self.assertIn('Invalid User ID', output)
            if value:
                self.assertNotIn(value, output)

    def test_cancelled_setup_does_not_create_initial_recording(self):
        from pathlib import Path
        port = available_port()
        code, output = self.run_board(read=lambda: None, choose=lambda: 'q',
            args=['--web-only', '--web-port', str(port), '--output', 'captures/not-created.jsonl'],
            on_finish=lambda: self.assertFalse(Path('captures/not-created.jsonl').exists()))
        self.assertEqual(code, 130, output)
        self.assertNotIn('Web: http', output)

    def test_browser_setup_identity_never_appears_in_http_snapshot(self):
        port, saved = available_port(), []
        async def session(args, expected, codecs, log, **options):
            log.emit('protocol_stage', status='owned_account_authenticated')
            log.emit('soc_candidate', authenticated=True, value=80)
            snapshot = await get(port)
            self.assertNotIn('123456789', str(snapshot))
            self.assertEqual(snapshot['battery']['soc_percent'], 80)
        code, output = self.run_board(read=lambda: None, write=saved.append,
            choose=lambda: '2', open_account=lambda: None, prompt=lambda: '123456789', session=session,
            args=['--web-only', '--web-port', str(port)])
        self.assertEqual(code, 0, output)
        self.assertEqual(saved, ['123456789'])
        self.assertNotIn('123456789', output)

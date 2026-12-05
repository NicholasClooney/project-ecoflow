"""Authenticated replay uses one receipt clock through real protocol parsing."""

import json
import os
import unittest
from types import SimpleNamespace

from ecoflow_ble.board import collect_board
from ecoflow_ble.board_history import BoardHistory
from ecoflow_ble.board_view import BoardState
from ecoflow_ble.type7 import ReceivedBytes
from ecoflow_ble.type7_auth import encrypted_session
from fixtures.display import varint
from test_soc import display_frame
import test_type7_auth as protocol_fixtures


class EndOfInput(Exception):
    pass


@unittest.skipUnless(os.environ.get("ECOFLOW_TEST_UPSTREAM"), "optional pinned checkout not supplied")
class AuthenticatedReplayFlows(unittest.IsolatedAsyncioTestCase):
    async def test_authentication_reply_receipt_precedes_same_notification_replay(self):
        f = protocol_fixtures.SessionProtocolTests.fixture(self)
        async def state_frame(code):
            return await f.encrypt_raw(display_frame(f.codecs, varint(282 << 3) + varint(code)))
        # Data before the successful reply still cannot become telemetry.
        f.hooks.before_auth = await state_frame(99)
        f.hooks.auth_chunks = [await state_frame(2), await state_frame(1)]
        clock, receipts, windows, events, recorded, stages = [0.0], iter((100, 101)), [], [], [], []
        state = BoardState(now=lambda: clock[0])
        store = SimpleNamespace(write_window=windows.append, write_event=events.append,
            status=lambda: {"enabled": True, "error": False, "bytes": 100},
            maintain=lambda: None, close=lambda: None)
        async def receive():
            if f.queue.empty():
                raise EndOfInput()
            chunk = await f.receive()
            if len(f.writes) == 4:
                receipt = next(receipts)
                clock[0] = receipt + .01
                return ReceivedBytes(chunk, received_at=receipt)
            return chunk
        with BoardHistory(state, directory="unused", device_identity="synthetic", make_store=lambda *args: store):
            async def operation(emit):
                def deliver(event, **data):
                    if event == "protocol_stage":
                        stages.append(dict(data))
                    emit(event, **data)
                try:
                    await encrypted_session(codecs=f.codecs, serial=f.serial, write=f.write,
                        receive=receive, emit=deliver, user_id=f.user_id, generate=f.generate,
                        telemetry_diagnostics=True, listen_seconds=None, monotonic=lambda: clock[0])
                except EndOfInput:
                    pass
            await collect_board(operation, state=state, now=lambda: clock[0], utc=lambda: 1000 + clock[0],
                                record=lambda event, **data: recorded.append({"event": event, **data}))
        authenticated = next(row for row in stages if row["status"] == "owned_account_authenticated")
        self.assertEqual(authenticated, {"status": "owned_account_authenticated", "authenticated": True,
                                        "frame_received_at": 100})
        transitions = [row for row in events if row["event"] == "state_change"]
        self.assertEqual([row["value"] for row in transitions], [2, 1])
        self.assertEqual(transitions[-1]["previous"], 2)
        self.assertFalse(transitions[-1]["initial"])
        self.assertEqual(windows[0]["fields"]["cms_chg_dsg_state"]["coverage_s"], 1)
        self.assertEqual(state.discharge_count, 1)
        self.assertEqual([row["readings"][0]["value"] for row in recorded if row["event"] == "battery_candidate"], [2, 1])
        text = json.dumps(recorded)
        for secret in ("frame_received_at", f.user_id, f.serial.decode(), f.token.decode()):
            self.assertNotIn(secret, text)

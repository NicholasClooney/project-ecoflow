"""Read-only browser flows over real loopback sockets, without BLE or M4."""

import asyncio
import copy
import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout, suppress
from pathlib import Path
from unittest.mock import patch


# This part can run before the separate src-layout/package migration lands.
_SPEC = importlib.util.spec_from_file_location(
    "board_web", Path(__file__).resolve().parents[1] / "src/ecoflow_ble/board_web.py")
web = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(web)


def sample(**changes):
    result = {
        "history": {"enabled": False, "error": False, "retention_days": 7, "bytes": None},
        "connection": "connected", "freshness": "live", "sample_age_seconds": 0.25,
        "discharge_count": 0, "discharge_total_seconds": 0,
        "recording": False,
        "recording_elapsed_seconds": None, "recording_bytes": None,
        "battery": {"temperature_c": None, "soc_percent": 79.5, "state_code": 2, "charge_limit_percent": 80},
        "totals": {"input_w": 60, "output_w": 30.25},
        "ports": {"C1": {"direction": "in", "watts": 60, "volts": 20, "amps": 3},
                  "C2": {"direction": "out", "watts": 30.25, "volts": 15, "amps": -2},
                  "C3": {"direction": "idle", "watts": 0, "volts": None, "amps": None},
                  "C4": {"direction": None, "watts": None, "volts": None, "amps": None}},
    }
    result.update(changes)
    return result


def no_snapshot():
    raise AssertionError("This request must not read telemetry")


async def request(port, path="/api/snapshot", *, raw=None):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(raw if raw is not None else f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
        await writer.drain()
        data = await asyncio.wait_for(reader.read(), 2)
    finally:
        writer.close()
        await writer.wait_closed()
    header, _, body = data.partition(b"\r\n\r\n")
    lines = header.decode("ascii").split("\r\n")
    status = int(lines[0].split()[1])
    headers = dict(line.split(": ", 1) for line in lines[1:])
    return status, headers, body


class BoardWebTests(unittest.IsolatedAsyncioTestCase):
    def assert_empty_telemetry(self, value):
        self.assertEqual(value["battery"], dict.fromkeys(sample()["battery"]))
        self.assertEqual(value["totals"], dict.fromkeys(sample()["totals"]))
        self.assertEqual(value["ports"], {p: dict.fromkeys(sample()["ports"][p]) for p in sample()["ports"]})

    async def test_browser_receives_only_display_fields_without_mutating_snapshot(self):
        snapshot = sample()
        snapshot.update(device_id="SECRET-ID", serial="SECRET-SERIAL", raw="SECRET-RAW")
        snapshot["battery"]["account"] = "SECRET-ACCOUNT"
        snapshot["ports"]["C1"]["payload"] = "SECRET-PAYLOAD"
        snapshot["ports"]["C5"] = {"watts": 99}
        original = copy.deepcopy(snapshot)
        async with web.serve_board(lambda: snapshot, port=0) as port:
            self.assertGreater(port, 0)
            status, headers, body = await request(port)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), sample())
        self.assertNotIn(b"SECRET", body)
        self.assertEqual(snapshot, original)
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Connection"], "close")
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    async def test_recording_progress_only_exposes_nonnegative_integers_while_recording(self):
        source = sample(recording=True, recording_elapsed_seconds=155, recording_bytes=148000)
        source.update(recording_path="SECRET-PATH", recording_owner="SECRET-ID",
                      diagnostics={"raw": "SECRET-RAW"})
        async with web.serve_board(lambda: source, port=0) as port:
            for recording in (True, False, None, 1, "true"):
                source['recording'] = recording
                status, _, body = await request(port)
                self.assertEqual(status, 200)
                result = json.loads(body)
                self.assertEqual(result['recording_elapsed_seconds'], 155 if recording is True else None)
                self.assertEqual(result['recording_bytes'], 148000 if recording is True else None)
                self.assertEqual(set(result), set(sample()))
                self.assertNotIn(b'SECRET', body)

    async def test_recording_progress_rejects_wrong_types_and_supports_older_snapshots(self):
        source = sample(recording=True)
        async with web.serve_board(lambda: source, port=0) as port:
            for key in ('recording_elapsed_seconds', 'recording_bytes'):
                for value in (True, False, -1, 1.0, 'SECRET', {'path': 'SECRET'}, [],
                              float('nan'), float('inf'), 10**400, None, 0, 155):
                    with self.subTest(key=key, value=type(value).__name__):
                        source[key] = value
                        status, _, body = await request(port)
                        self.assertEqual(status, 200)
                        expected = value if type(value) is int and value in (0, 155) else None
                        self.assertEqual(json.loads(body)[key], expected)
                        self.assertNotIn(b'SECRET', body)
                del source[key]
            status, _, body = await request(port)
            self.assertEqual(status, 200)
            self.assertIsNone(json.loads(body)['recording_elapsed_seconds'])
            self.assertIsNone(json.loads(body)['recording_bytes'])

    async def test_recording_progress_is_independent_of_telemetry_freshness(self):
        source = sample(recording=True, recording_elapsed_seconds=12, recording_bytes=456)
        async with web.serve_board(lambda: source, port=0) as port:
            for freshness in ('live', 'stale', 'waiting', 'offline'):
                source['freshness'] = freshness
                _, _, body = await request(port)
                result = json.loads(body)
                self.assertEqual(result['recording_elapsed_seconds'], 12)
                self.assertEqual(result['recording_bytes'], 456)
                self.assertEqual(result['freshness'], freshness)

    async def test_simultaneous_browsers_get_independent_current_snapshots_on_callers_loop(self):
        loop = asyncio.get_running_loop()
        values = iter(range(10, 18))

        def snapshot():
            self.assertIs(asyncio.get_running_loop(), loop)
            return sample(battery={"soc_percent": next(values)})

        async with web.serve_board(snapshot, port=0) as port:
            responses = await asyncio.gather(*(request(port) for _ in range(8)))
        self.assertTrue(all(status == 200 for status, _, _ in responses))
        self.assertEqual(sorted(json.loads(body)["battery"]["soc_percent"] for _, _, body in responses),
                         list(range(10, 18)))

    async def test_stale_waiting_offline_and_unknown_states_never_return_old_readings(self):
        for freshness in ("stale", "waiting", "offline", None, "SECRET", [], {}):
            with self.subTest(freshness=freshness):
                async with web.serve_board(lambda: sample(freshness=freshness, recording=True), port=0) as port:
                    status, _, body = await request(port)
                self.assertEqual(status, 200)
                value = json.loads(body)
                self.assertTrue(all(v is None for v in value["battery"].values()))
                self.assertTrue(all(v is None for v in value["totals"].values()))
                self.assertTrue(all(v is None for p in value["ports"].values() for v in p.values()))
                self.assertEqual(value["sample_age_seconds"], 0.25)
                self.assertIs(value["recording"], True)
                self.assertEqual(value["freshness"], freshness if freshness in ("stale", "waiting", "offline") else None)
                self.assertNotIn(b"SECRET", body)

    async def test_only_connected_state_can_publish_live_telemetry(self):
        for connection in ("connecting", "disconnected", "SECRET-ID", {}, None):
            with self.subTest(connection=connection):
                async with web.serve_board(lambda: sample(connection=connection), port=0) as port:
                    _, _, body = await request(port)
                value = json.loads(body)
                self.assertEqual(value["freshness"], "offline")
                self.assert_empty_telemetry(value)
                self.assertNotIn(b"SECRET", body)
                self.assertEqual(value["connection"], connection if connection in ("connecting", "disconnected") else None)

    async def test_live_snapshot_without_connection_is_offline_with_empty_telemetry(self):
        source = sample()
        del source["connection"]
        async with web.serve_board(lambda: source, port=0) as port:
            status, _, body = await request(port)
        value = json.loads(body)
        self.assertEqual(status, 200)
        self.assertIsNone(value["connection"])
        self.assertEqual(value["freshness"], "offline")
        self.assert_empty_telemetry(value)

    async def test_live_snapshot_requires_valid_age_and_expires_after_five_seconds(self):
        missing = object()
        cases = [(missing, "waiting"), (None, "waiting"), (-1, "waiting"),
                 (True, "waiting"), ("0.25", "waiting"), ({}, "waiting"),
                 (float("nan"), "waiting"), (float("inf"), "waiting"),
                 (5.000001, "stale"), (7, "stale")]
        for age, expected in cases:
            with self.subTest(age=age):
                source = sample(sample_age_seconds=age)
                if age is missing:
                    del source["sample_age_seconds"]
                async with web.serve_board(lambda: source, port=0) as port:
                    status, _, body = await request(port)
                value = json.loads(body)
                self.assertEqual(status, 200)
                self.assertEqual(value["connection"], "connected")
                self.assertEqual(value["freshness"], expected)
                self.assertEqual(value["sample_age_seconds"], age if expected == "stale" else None)
                self.assert_empty_telemetry(value)

    async def test_fresh_samples_include_five_second_boundary_and_preserve_real_state_zero(self):
        for age in (0, 0.25, 4.999999, 5):
            with self.subTest(age=age):
                source = sample(sample_age_seconds=age)
                source["battery"]["state_code"] = 0
                async with web.serve_board(lambda: source, port=0) as port:
                    status, _, body = await request(port)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), source)

    async def test_missing_and_malformed_containers_have_complete_null_shape(self):
        for source in (None, [], "SECRET", {}, sample(battery=[], totals=None, ports="SECRET")):
            with self.subTest(source=source):
                async with web.serve_board(lambda: source, port=0) as port:
                    status, _, body = await request(port)
                self.assertEqual(status, 200)
                value = json.loads(body)
                optional = {"discharge_count", "discharge_total_seconds"}
                expected = set(sample()) if isinstance(source, dict) and source else set(sample()) - optional
                self.assertEqual(set(value), expected)
                self.assertEqual(value["battery"], dict.fromkeys(sample()["battery"]))
                self.assertEqual(value["totals"], dict.fromkeys(sample()["totals"]))
                self.assertEqual(value["ports"], {p: dict.fromkeys(sample()["ports"][p]) for p in sample()["ports"]})
                self.assertNotIn(b"SECRET", body)

    async def test_live_snapshot_without_display_fields_waits_and_preserves_recording(self):
        for recording in (False, True):
            for telemetry in ({}, {"battery": {}, "totals": {}, "ports": {}},
                              {"battery": None, "totals": [], "ports": "SECRET"},
                              {"battery": {"serial": "SECRET"}, "totals": {"raw": 1},
                               "ports": {"C5": {"watts": 1}}}):
                with self.subTest(recording=recording, telemetry=telemetry):
                    source = {"connection": "connected", "freshness": "live",
                              "sample_age_seconds": 0.2, "recording": recording, **telemetry}
                    async with web.serve_board(lambda: source, port=0) as port:
                        status, _, body = await request(port)
                    value = json.loads(body)
                    self.assertEqual(status, 200)
                    self.assertEqual(value["freshness"], "waiting")
                    self.assertEqual(value["sample_age_seconds"], 0.2)
                    self.assertIs(value["recording"], recording)
                    self.assert_empty_telemetry(value)

    async def test_each_valid_display_field_can_make_a_partial_snapshot_live_including_zero(self):
        fields = [(("battery", key), 0) for key in sample()["battery"]]
        fields += [(("totals", key), 0) for key in sample()["totals"]]
        fields += [(("ports", port, key), 0) for port in sample()["ports"]
                   for key in ("watts", "volts", "amps")]
        for path, reading in fields:
            with self.subTest(path=path, reading=reading):
                source = sample(battery={}, totals={}, ports={}, recording=True)
                container = source
                for key in path[:-1]:
                    container = container.setdefault(key, {})
                container[path[-1]] = reading
                async with web.serve_board(lambda: source, port=0) as port:
                    status, _, body = await request(port)
                value = json.loads(body)
                self.assertEqual(status, 200)
                self.assertEqual(value["freshness"], "live")
                self.assertIs(value["recording"], True)
                container = value
                for key in path[:-1]:
                    container = container[key]
                self.assertEqual(container[path[-1]], reading)
                container[path[-1]] = None
                self.assert_empty_telemetry(value)

    async def test_direction_alone_waits_but_direction_with_real_zero_is_live(self):
        for direction in ("in", "out", "idle"):
            for watts in (None, 0):
                with self.subTest(direction=direction, watts=watts):
                    source = sample(battery={}, totals={}, recording=True,
                                    ports={"C1": {"direction": direction, "watts": watts}})
                    async with web.serve_board(lambda: source, port=0) as port:
                        status, _, body = await request(port)
                    value = json.loads(body)
                    self.assertEqual(status, 200)
                    self.assertIs(value["recording"], True)
                    if watts is None:
                        self.assertEqual(value["freshness"], "waiting")
                        self.assert_empty_telemetry(value)
                    else:
                        self.assertEqual(value["freshness"], "live")
                        self.assertEqual(value["ports"]["C1"],
                                         {"direction": direction, "watts": 0, "volts": None, "amps": None})

    async def test_values_cannot_smuggle_strings_booleans_nonfinite_numbers_or_nested_data(self):
        for bad in (True, "SECRET", {"raw": "SECRET"}, [5], float("nan"), float("inf"), 10**400):
            with self.subTest(bad=type(bad).__name__):
                source = sample(recording=bad,
                                battery=dict.fromkeys(sample()["battery"], bad),
                                totals=dict.fromkeys(sample()["totals"], bad),
                                ports={"C1": dict.fromkeys(sample()["ports"]["C1"], bad)})
                async with web.serve_board(lambda: source, port=0) as port:
                    status, _, body = await request(port)
                self.assertEqual(status, 200)
                value = json.loads(body)
                self.assertEqual(value["freshness"], "waiting")
                self.assertEqual(value["recording"], True if bad is True else None)
                self.assertTrue(all(v is None for v in value["battery"].values()))
                self.assertTrue(all(v is None for v in value["totals"].values()))
                self.assertTrue(all(v is None for v in value["ports"]["C1"].values()))
                self.assertNotIn(b"SECRET", body)

    async def test_percent_age_and_state_bounds_preserve_valid_zero_and_unknown_state(self):
        for percent, state, age, expected in ((0, 0, 0, (0, 0, 0)), (100, 0xFFFFFFFF, 1, (100, 0xFFFFFFFF, 1)),
                                             (-1, -1, -1, (None, None, None)),
                                             (101, 2**32, -0.1, (None, None, None)),
                                             (50, 2.0, 1, (50, None, 1))):
            with self.subTest(percent=percent, state=state):
                source = sample(battery={"soc_percent": percent, "charge_limit_percent": percent, "state_code": state},
                                sample_age_seconds=age)
                async with web.serve_board(lambda: source, port=0) as port:
                    _, _, body = await request(port)
                value = json.loads(body)
                self.assertEqual((value["battery"]["soc_percent"], value["battery"]["state_code"],
                                  value["sample_age_seconds"]), expected)
                self.assertEqual(value["battery"]["charge_limit_percent"], expected[0])

    async def test_static_allowlist_serves_package_bytes_and_content_types(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory)
            assets = package / "board_static"
            assets.mkdir()
            fixtures = {"index.html": b'<link href="board.css"><script src="board.js"></script>',
                        "board.css": b"body { color: white }", "board.js": b'fetch("api/snapshot")'}
            for name, body in fixtures.items():
                (assets / name).write_bytes(body)

            def package_files(name):
                self.assertEqual(name, "ecoflow_ble")
                return package

            with patch.object(web.resources, "files", package_files):
                async with web.serve_board(no_snapshot, port=0) as port:
                    for path, filename, content_type in (("/", "index.html", "text/html"),
                            ("/index.html", "index.html", "text/html"),
                            ("/board.css", "board.css", "text/css"),
                            ("/board.js", "board.js", "text/javascript")):
                        status, headers, body = await request(port, path)
                        self.assertEqual(status, 200)
                        expected = fixtures[filename]
                        if path == "/board.css":
                            expected += b"\n:root { --board-live-step: 2s; }\n"
                        self.assertEqual(body, expected)
                        self.assertEqual(headers["Content-Type"], content_type + "; charset=utf-8")
                        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    async def test_live_step_override_is_normalized_and_only_changes_stylesheet(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory)
            assets = package / "board_static"
            assets.mkdir()
            (assets / "board.css").write_bytes(b".recording { animation-duration: 2s }")
            (assets / "index.html").write_bytes(b"<html>board</html>")
            (assets / "board.js").write_bytes(b"// board script")
            with patch.object(web.resources, "files", return_value=package):
                for seconds, normalized in ((0.125, "0.125"), (2.0, "2"), (3, "3"), (1e-6, "1e-06")):
                    with self.subTest(seconds=seconds):
                        async with web.serve_board(sample, port=0, live_step_seconds=seconds) as port:
                            status, headers, body = await request(port, "/board.css")
                            expected = b".recording { animation-duration: 2s }" + (
                                f"\n:root {{ --board-live-step: {normalized}s; }}\n".encode("ascii"))
                            self.assertEqual(status, 200)
                            self.assertEqual(body, expected)
                            self.assertEqual(int(headers["Content-Length"]), len(expected))
                            for path, expected in (("/", b"<html>board</html>"),
                                                   ("/index.html", b"<html>board</html>"),
                                                   ("/board.js", b"// board script")):
                                status, _, body = await request(port, path)
                                self.assertEqual(status, 200)
                                self.assertEqual(body, expected)
                            status, _, body = await request(port)
                            self.assertEqual(status, 200)
                            self.assertEqual(json.loads(body), sample())

    async def test_invalid_live_step_is_rejected_before_serving(self):
        for seconds in (0, -1, True, False, "2", "2; } body { display:none", None, [], {},
                        float("nan"), float("inf"), -float("inf"), 10**400):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                async with web.serve_board(no_snapshot, port=0, live_step_seconds=seconds):
                    self.fail("Invalid animation step was accepted")

    async def test_unrelated_paths_traversal_queries_and_control_routes_are_not_served(self):
        async with web.serve_board(no_snapshot, port=0) as port:
            for path in ("/api", "/api/control", "/api/snapshot?device=SECRET", "/captures/secret.jsonl",
                         "/board_static/", "/../pyproject.toml", "/%2e%2e/pyproject.toml",
                         "//api/snapshot", "/api%2fsnapshot", "/api/snapshot#x", "http://localhost/api/snapshot"):
                with self.subTest(path=path):
                    status, _, body = await request(port, path)
                    self.assertEqual(status, 404)
                    self.assertEqual(body, b"Not Found\n")

    async def test_non_get_methods_are_rejected_without_reading_snapshot(self):
        async with web.serve_board(no_snapshot, port=0) as port:
            for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "CONNECT"):
                status, headers, _ = await request(port, raw=f"{method} /api/snapshot HTTP/1.1\r\n\r\n".encode())
                self.assertEqual(status, 405)
                self.assertEqual(headers["Allow"], "GET")

    async def test_malformed_headers_request_bodies_and_smuggling_are_rejected(self):
        requests = [b"GET /api/snapshot HTTP/2.0\r\n\r\n", b"GET  /api/snapshot HTTP/1.1\r\n\r\n",
                    b"GET /\xff HTTP/1.1\r\n\r\n"]
        for header in (b"Missing-colon", b"Bad name: x", b"X: secret\x00", b" folded: x",
                       b"Content-Length: 1", b"Transfer-Encoding: chunked", b"Host: a\r\nHost: b"):
            requests.append(b"GET /api/snapshot HTTP/1.1\r\n" + header + b"\r\n\r\n")
        async with web.serve_board(no_snapshot, port=0) as port:
            for raw in requests:
                with self.subTest(raw=raw):
                    status, _, _ = await request(port, raw=raw)
                    self.assertEqual(status, 400)

    async def test_pipeline_returns_one_snapshot_and_closes(self):
        raw = b"GET /api/snapshot HTTP/1.1\r\n\r\n" * 2
        async with web.serve_board(sample, port=0) as port:
            status, _, body = await request(port, raw=raw)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), sample())

    async def test_browser_disconnecting_mid_header_does_not_break_next_request(self):
        async with web.serve_board(sample, port=0) as port:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                writer.write(b"GET /api/")
                writer.write_eof()
                self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
            finally:
                writer.close()
                await writer.wait_closed()
            status, _, body = await request(port)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), sample())

    async def test_oversized_headers_are_bounded_with_or_without_terminator(self):
        async with web.serve_board(no_snapshot, port=0) as port:
            for suffix in (b"", b"\r\n\r\n"):
                raw = b"GET /api/snapshot HTTP/1.1\r\nX: " + b"x" * 9000 + suffix
                status, _, _ = await request(port, raw=raw)
                self.assertEqual(status, 431)

    async def test_expired_request_is_closed_without_waiting_for_client(self):
        with patch.object(web, "_REQUEST_SECONDS", 0):
            async with web.serve_board(no_snapshot, port=0) as port:
                status, _, _ = await request(port, raw=b"GET /")
                self.assertEqual(status, 408)

    async def test_connection_limit_rejects_excess_clients_and_shutdown_releases_idle_clients(self):
        clients = []
        try:
            with patch.object(web, "_CLIENT_LIMIT", 2):
                async with web.serve_board(no_snapshot, port=0) as port:
                    for _ in range(3):
                        clients.append(await asyncio.open_connection("127.0.0.1", port))
                    self.assertEqual(await asyncio.wait_for(clients[-1][0].read(), 2), b"")
                for reader, _ in clients:
                    self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
                with self.assertRaises(OSError):
                    await asyncio.open_connection("127.0.0.1", port)
        finally:
            for _, writer in clients:
                writer.close()
                await writer.wait_closed()

    async def test_cancellation_closes_listener_and_incomplete_request(self):
        bound = asyncio.get_running_loop().create_future()

        async def run():
            async with web.serve_board(no_snapshot, port=0) as port:
                bound.set_result(port)
                await asyncio.Future()

        task = asyncio.create_task(run())
        await asyncio.wait((bound, task), return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            await task
        port = await bound
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /api/")
        await writer.drain()
        task.cancel()
        try:
            with self.assertRaises(asyncio.CancelledError):
                await task
            with suppress(ConnectionResetError):
                self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
            with self.assertRaises(OSError):
                await asyncio.open_connection("127.0.0.1", port)
        finally:
            writer.close()
            with suppress(ConnectionResetError):
                await writer.wait_closed()

    async def test_failed_snapshot_has_generic_response_and_does_not_log_sensitive_data(self):
        for error in (RuntimeError, OSError):
            def broken():
                raise error("SECRET-ID and raw credentials")

            output = io.StringIO()
            with self.subTest(error=error), redirect_stdout(output), redirect_stderr(output):
                async with web.serve_board(broken, port=0) as port:
                    status, _, body = await request(port)
            self.assertEqual(status, 500)
            self.assertEqual(body, b"Internal Server Error\n")
            self.assertEqual(output.getvalue(), "")

    async def test_missing_resource_and_resource_failure_do_not_expose_paths(self):
        for error, expected in ((FileNotFoundError("SECRET-PATH"), 404), (OSError("SECRET-PATH"), 500)):
            with self.subTest(error=type(error).__name__), patch.object(web.resources, "files", side_effect=error):
                async with web.serve_board(no_snapshot, port=0) as port:
                    status, _, body = await request(port, "/")
                self.assertEqual(status, expected)
                self.assertNotIn(b"SECRET", body)

    async def test_invalid_port_fails_before_binding(self):
        for port in (-1, 65536, True, "8000", None):
            with self.subTest(port=port), self.assertRaises(ValueError):
                async with web.serve_board(no_snapshot, port=port):
                    self.fail("Invalid port was accepted")


if __name__ == "__main__":
    unittest.main()

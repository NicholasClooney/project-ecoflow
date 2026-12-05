"""Bounded, receive-only HTTP transport for a local board snapshot.

The caller owns BLE and supplies a synchronous, zero-argument snapshot function.
All requests run on the caller's asyncio loop. No request or exception is logged.
"""

import asyncio
import json
import math
import re
import socket
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from importlib import resources


_HEADER_LIMIT = 8192
_REQUEST_SECONDS = 5
_CLIENT_LIMIT = 32
# Match M4's inclusive five-second freshness window without importing its state.
_STALE_AFTER_SECONDS = 5.0
_PORTS = ("C1", "C2", "C3", "C4")
_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/board.css": ("board.css", "text/css; charset=utf-8"),
    "/board.js": ("board.js", "text/javascript; charset=utf-8"),
}
_STATUS = {200: "OK", 400: "Bad Request", 404: "Not Found",
           405: "Method Not Allowed", 408: "Request Timeout",
           431: "Request Header Fields Too Large", 500: "Internal Server Error"}
_HEADER_NAME = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _enum(value, choices):
    return value if type(value) is str and value in choices else None


def _number(value, *, minimum=None, maximum=None):
    if type(value) not in (int, float):
        return None
    try:
        if not math.isfinite(value):
            return None
    except OverflowError:
        return None
    if minimum is not None and value < minimum:
        return None
    if maximum is not None and value > maximum:
        return None
    return value


def _public_snapshot(value):
    source = _mapping(value)
    connection = _enum(source.get("connection"), ("connected", "connecting", "disconnected"))
    freshness = _enum(source.get("freshness"), ("live", "stale", "waiting", "offline"))
    age = _number(source.get("sample_age_seconds"), minimum=0)
    if freshness == "live":
        if connection != "connected":
            freshness = "offline"
        elif age is None:
            freshness = "waiting"
        elif age > _STALE_AFTER_SECONDS:
            freshness = "stale"
    live = freshness == "live"
    battery = _mapping(source.get("battery")) if live else {}
    totals = _mapping(source.get("totals")) if live else {}
    ports = _mapping(source.get("ports")) if live else {}
    state = battery.get("state_code")
    from ecoflow_ble.board_history import public_history
    result = {
        "history": public_history(source.get("history")),
        "connection": connection,
        **{key: source[key] for key in ("discharge_count", "discharge_total_seconds",
                                      "session_elapsed_seconds", "monitored_total_seconds")
           if type(source.get(key)) is int and 0 <= source[key] <= 2**53 - 1},
        "freshness": freshness,
        "sample_age_seconds": age,
        "recording": source.get("recording") if type(source.get("recording")) is bool else None,
        **{key: (_number(source.get(key), minimum=0)
                 if source.get("recording") is True and type(source.get(key)) is int else None)
           for key in ("recording_elapsed_seconds", "recording_bytes")},
        "battery": {
            "soc_percent": _number(battery.get("soc_percent"), minimum=0, maximum=100),
            "temperature_c": _number(battery.get("temperature_c"), minimum=-(1 << 31), maximum=(1 << 31) - 1),
            "state_code": state if type(state) is int and 0 <= state <= 0xFFFFFFFF else None,
            "charge_limit_percent": _number(battery.get("charge_limit_percent"), minimum=0, maximum=100),
        },
        "totals": {key: _number(totals.get(key)) for key in ("input_w", "output_w")},
        "ports": {
            port: {
                "direction": _enum(_mapping(ports.get(port)).get("direction"), ("in", "out", "idle")),
                **{key: _number(_mapping(ports.get(port)).get(key)) for key in ("watts", "volts", "amps")},
            } for port in _PORTS
        },
    }
    groups = (result["battery"], result["totals"], *result["ports"].values())
    if live and not any(type(value) in (int, float) for group in groups for value in group.values()):
        result["freshness"] = "waiting"
        for port in result["ports"].values():
            port["direction"] = None
    return result


def _request(header):
    """Parse just the body-free HTTP GET contract; never normalize a path."""
    lines = header[:-4].split(b"\r\n")
    request = lines[0].split(b" ")
    if len(request) != 3 or request[2] not in (b"HTTP/1.0", b"HTTP/1.1"):
        return 400, None
    fields = {}
    for line in lines[1:]:
        name, separator, value = line.partition(b":")
        if (not separator or not _HEADER_NAME.fullmatch(name)
                or any(byte < 32 and byte != 9 or byte == 127 for byte in value)):
            return 400, None
        name = name.lower()
        if name in fields:
            return 400, None
        fields[name] = value.strip()
    if b"transfer-encoding" in fields or fields.get(b"content-length", b"0") != b"0":
        return 400, None
    if request[0] != b"GET":
        return 405, None
    try:
        return 200, request[1].decode("ascii")
    except UnicodeDecodeError:
        return 400, None


def _response(status, body=None, content_type="text/plain; charset=utf-8"):
    if body is None:
        body = (_STATUS[status] + "\n").encode("ascii")
    headers = [f"HTTP/1.1 {status} {_STATUS[status]}", f"Content-Type: {content_type}",
               f"Content-Length: {len(body)}", "Connection: close", "Cache-Control: no-store",
               "X-Content-Type-Options: nosniff", "Referrer-Policy: no-referrer",
               "Content-Security-Policy: default-src 'self'; connect-src 'self'; "
               "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"]
    if status == 405:
        headers.append("Allow: GET")
    return ("\r\n".join(headers) + "\r\n\r\n").encode("ascii") + body


def _get(target, snapshot, live_css):
    try:
        if target == "/api/snapshot":
            body = json.dumps(_public_snapshot(snapshot()), allow_nan=False, separators=(",", ":")).encode("utf-8")
            return _response(200, body, "application/json; charset=utf-8")
        if target in _ASSETS:
            filename, content_type = _ASSETS[target]
            try:
                body = resources.files("ecoflow_ble").joinpath("board_static", filename).read_bytes()
            except (FileNotFoundError, NotADirectoryError):
                return _response(404)
            if target == "/board.css":
                body += live_css
            return _response(200, body, content_type)
        return _response(404)
    except Exception:
        # Callback/resource failures must never expose exception text or metadata.
        return _response(500)


async def _serve_request(reader, writer, snapshot, live_css):
    try:
        async with asyncio.timeout(_REQUEST_SECONDS):
            try:
                header = await reader.readuntil(b"\r\n\r\n")
            except asyncio.LimitOverrunError:
                writer.write(_response(431))
            else:
                status, target = _request(header) if len(header) <= _HEADER_LIMIT else (431, None)
                response = _get(target, snapshot, live_css) if status == 200 else _response(status)
                writer.write(response)
            await writer.drain()
    except asyncio.IncompleteReadError:
        pass
    except TimeoutError:
        writer.write(_response(408))
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()
        try:
            async with asyncio.timeout(1):
                await writer.wait_closed()
        except (OSError, TimeoutError):
            writer.transport.abort()


@asynccontextmanager
async def serve_board(snapshot: Callable[[], Mapping], *, port: int,
                      live_step_seconds: float = 2, sock: socket.socket | None = None) -> AsyncIterator[int]:
    """Bind 127.0.0.1 and yield the bound port (use 0 for a dynamic test port).

    An optional prebound listening socket must be IPv4 loopback on this port;
    this lets the CLI reserve the port during synchronous identity preparation.
    The server takes ownership of that socket once startup succeeds.
    Each connection accepts one bounded, body-free request and then closes.
    Exiting, including cancellation, closes the listener and all active clients.
    The snapshot callback must return promptly without blocking the event loop.
    live_step_seconds configures only the Live CSS animation step, not recording.
    """
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("port must be an integer between 0 and 65535")
    if sock is not None:
        if (sock.family != socket.AF_INET or sock.type != socket.SOCK_STREAM
                or sock.getsockname()[0] != "127.0.0.1"
                or port not in (0, sock.getsockname()[1])):
            raise ValueError("sock must already listen on the selected IPv4 loopback port")
    step = _number(live_step_seconds)
    if step is None or step <= 0:
        raise ValueError("live_step_seconds must be a finite positive number")
    live_css = f"\n:root {{ --board-live-step: {step:.15g}s; }}\n".encode("ascii")
    tasks = set()
    writers = set()
    stopping = False

    def accepted(reader, writer):
        if stopping or len(tasks) >= _CLIENT_LIMIT:
            writer.transport.abort()
            return
        writers.add(writer)
        task = asyncio.create_task(_serve_request(reader, writer, snapshot, live_css))
        tasks.add(task)

        def finished(done):
            tasks.discard(done)
            writers.discard(writer)
            if not done.cancelled():
                done.exception()  # Retrieve failures without asyncio logging client data.

        task.add_done_callback(finished)

    server = (await asyncio.start_server(accepted, "127.0.0.1", port, limit=_HEADER_LIMIT)
              if sock is None else await asyncio.start_server(accepted, sock=sock, limit=_HEADER_LIMIT))
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        stopping = True
        server.close()
        for writer in tuple(writers):
            writer.transport.abort()
        pending = tuple(tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await server.wait_closed()

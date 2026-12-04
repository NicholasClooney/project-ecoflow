"""Bounded, payload-free discovery for the pinned CoreBluetooth backend."""

import asyncio
import time
from contextlib import asynccontextmanager

from ecoflow_ble.scan import advertisement


@asynccontextmanager
async def phase(name, *, seconds, emit, timeout=asyncio.timeout, now=time.monotonic,
                deadline_is_completion=False):
    started = now()
    emit("phase", phase=name, status="started", budget_s=seconds)
    deadline = timeout(seconds)
    try:
        async with deadline:
            yield
    except BaseException as exc:
        if isinstance(exc, TimeoutError) and deadline_is_completion and deadline.expired():
            emit("phase", phase=name, status="completed", duration_s=round(now() - started, 6), budget_s=seconds)
            return
        emit("phase", phase=name, status="cancelled" if isinstance(exc, asyncio.CancelledError) else "failed",
             error_type=type(exc).__name__, duration_s=round(now() - started, 6), budget_s=seconds)
        raise
    else:
        emit("phase", phase=name, status="completed", duration_s=round(now() - started, 6), budget_s=seconds)


async def discover_selected(expected, *, make_scanner, seconds, emit, cleanup_seconds=5,
                            timeout=asyncio.timeout, now=time.monotonic, parse_record=None):
    # Imported lazily to keep type7's public session helpers usable offline.
    from ecoflow_ble.type7 import finish_cleanup, parse_identity
    # python -m ecoflow_ble.type7 owns __main__.Identity. Use its parser so
    # dataclass equality compares instances of the same class, not two imports.
    parse_record = parse_record or parse_identity
    expected_name = "EF-P51" + expected.serial[-4:].decode("ascii")

    ready = asyncio.Event()
    result = None
    error = None
    accepting = True
    counts = dict(advertisements=0, selected_advertisements=0, selected_name_seen=False,
                  identity_matched=False)

    def detected(device, data):
        nonlocal result, error
        if not accepting or ready.is_set():
            return
        try:
            counts["advertisements"] += 1
            if counts["advertisements"] == 1:
                emit("discovery", status="first_advertisement")
            if device.address.casefold() != expected.device_id:
                return
            counts["selected_advertisements"] += 1
            if counts["selected_advertisements"] == 1:
                emit("discovery", status="selected_identifier_seen")
            if data.local_name != expected_name:
                return
            counts["selected_name_seen"] = True
            record = advertisement(device, data)
            if parse_record(record) != expected:
                raise ValueError("Fresh advertisement differs from selected identity")
            counts["identity_matched"] = True
            result = device, record
            emit("discovery", status="target_matched")
            ready.set()
        except Exception as exc:
            error = exc
            ready.set()

    def stage(name, budget=seconds):
        return phase(name, seconds=budget, emit=emit, timeout=timeout, now=now)

    # Construction is synchronous: its elapsed time is visible, but asyncio
    # cannot preempt a blocked native constructor or blocked event loop.
    async with stage("scanner_create", None):
        scanner = make_scanner(detection_callback=detected)
    backend = scanner._backend
    manager = backend._manager
    start_attempted = False

    async def cleanup():
        started = now()
        diagnostic_error = None
        try:
            emit("phase", phase="scan_stop", status="started", budget_s=cleanup_seconds)
        except Exception as exc:
            diagnostic_error = exc
        try:
            async with timeout(cleanup_seconds):
                await scanner.stop()
                while manager.central_manager.isScanning():
                    await asyncio.sleep(0.01)
            emit("scan_cleanup", status="native_stopped")
        except BaseException as exc:
            emit("scan_cleanup", status="unconfirmed")
            emit("phase", phase="scan_stop", status="failed", error_type=type(exc).__name__,
                 duration_s=round(now() - started, 6), budget_s=cleanup_seconds)
            raise
        else:
            emit("phase", phase="scan_stop", status="completed",
                 duration_s=round(now() - started, 6), budget_s=cleanup_seconds)
            if diagnostic_error is not None:
                raise diagnostic_error
        finally:
            # Bleak removes this only after stop_scan returns successfully.
            manager.callbacks.pop(id(backend), None)

    try:
        async with stage("corebluetooth_ready"):
            await manager.wait_until_ready()
        # Scanner.start repeats the already satisfied ready check, installs the
        # callback and requests native scanning. Retain Bleak's parsing logic.
        async with stage("scan_start"):
            start_attempted = True
            await scanner.start()
            while not manager.central_manager.isScanning():
                await asyncio.sleep(0.01)
        async with stage("target_advertisement"):
            await ready.wait()
            if error is not None:
                raise error
        return result
    finally:
        accepting = False
        # Cleanup must still run if the diagnostic sink itself fails.
        try:
            if start_attempted:
                await finish_cleanup(cleanup)
        finally:
            emit("discovery_summary", **counts)

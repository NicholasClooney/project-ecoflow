"""Real pinned Bleak methods with an inert native radio boundary."""

import asyncio
from types import SimpleNamespace


def scanner_boundary(*, ready=True, deliveries=(), start_blocks=False,
                     stop_blocks=False, stop_stays_active=False, factory_error=None):
    from bleak import BleakScanner
    from bleak.backends.scanner import BaseBleakScanner
    from bleak.backends.corebluetooth.scanner import BleakScannerCoreBluetooth
    from bleak.backends.corebluetooth.CentralManagerDelegate import CentralManagerDelegate

    b = SimpleNamespace(scanning=False, starts=0, stops=0, start_entered=asyncio.Event(),
                        stop_entered=asyncio.Event(), release_stop=asyncio.Event())
    manager = object.__new__(CentralManagerDelegate)
    manager.callbacks = {}
    manager.did_update_state_event = asyncio.Event()
    if ready:
        manager.did_update_state_event.set()

    def start(*_):
        b.scanning = True
        b.starts += 1
        b.start_entered.set()
        for device, data in deliveries:
            asyncio.get_running_loop().call_soon(b.backend.call_detection_callbacks, device, data)

    def stop():
        b.stops += 1
        b.stop_entered.set()
        b.scanning = stop_stays_active

    manager.central_manager = SimpleNamespace(state=lambda: 5, isScanning=lambda: b.scanning,
        scanForPeripheralsWithServices_options_=start, stopScan=stop)
    if start_blocks:
        async def blocked_start(_):
            start()
            await asyncio.Event().wait()
        manager.start_scan = blocked_start
    if stop_blocks:
        async def blocked_stop():
            b.stop_entered.set()
            await b.release_stop.wait()
            stop()
        manager.stop_scan = blocked_stop

    def make_scanner(**kwargs):
        if factory_error:
            raise factory_error
        # Never call a CoreBluetooth constructor: no actual radio or permission
        # dialog. All start/stop/ready orchestration below is installed Bleak.
        backend = object.__new__(BleakScannerCoreBluetooth)
        BaseBleakScanner.__init__(backend, kwargs["detection_callback"], None)
        backend._manager = manager
        backend._use_bdaddr = False
        scanner = object.__new__(BleakScanner)
        scanner._backend = backend
        b.backend = backend
        return scanner

    b.manager = manager
    b.make_scanner = make_scanner
    return b

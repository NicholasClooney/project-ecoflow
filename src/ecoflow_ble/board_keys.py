"""Authenticated-panel exit keys; preserve signals and restore terminal input."""

import asyncio
import os
import termios


class ExitKeys:
    """Distinguish standalone Escape from CSI/SS3 and Alt key sequences."""

    def __init__(self):
        self.mode = "plain"
        self.record_toggles = 0
        self.debug_toggles = 0

    @property
    def pending_escape(self):
        return self.mode == "escape"

    def feed(self, data):
        for byte in data:
            if self.mode == "escape":
                self.mode = "sequence" if byte in (ord("["), ord("O")) else "plain"
            elif self.mode == "sequence":
                if 0x40 <= byte <= 0x7E:
                    self.mode = "plain"
            elif byte == 0x1B:
                self.mode = "escape"
            elif byte == ord("q"):
                return True
            elif byte == ord("r"):
                self.record_toggles += 1
            elif byte == ord("d"):
                self.debug_toggles += 1
        return False


async def wait_for_exit(stream, *, escape_seconds=0.15, on_record=None, on_debug=None):
    """Read only an already-authenticated interactive panel's input.

    A short Escape ambiguity window permits split arrow-key sequences. ISIG
    stays enabled, so Ctrl-C still follows the CLI's cancellation path.
    """
    fd = stream.fileno()
    original = termios.tcgetattr(fd)
    settings = list(original)
    settings[6] = list(original[6])
    settings[3] &= ~(termios.ECHO | termios.ICANON)
    settings[6][termios.VMIN] = 1
    settings[6][termios.VTIME] = 0
    loop = asyncio.get_running_loop()
    result = loop.create_future()
    keys = ExitKeys()
    timer = None

    def finish():
        if not result.done():
            result.set_result(None)

    def readable():
        nonlocal timer
        try:
            if timer is not None:
                timer.cancel()
                timer = None
            data = os.read(fd, 4096)
            exiting = not data or keys.feed(data)
            toggles, keys.record_toggles = keys.record_toggles, 0
            if on_record is not None:
                for _ in range(toggles):
                    on_record()
            toggles, keys.debug_toggles = keys.debug_toggles, 0
            if on_debug is not None:
                for _ in range(toggles):
                    on_debug()
            if exiting:
                finish()
            elif keys.pending_escape:
                timer = loop.call_later(escape_seconds, finish)
        except Exception as exc:
            if not result.done():
                result.set_exception(exc)

    try:
        # Discard keys entered before this panel owned input. getpass and all
        # identity work have finished before the caller enters this function.
        termios.tcsetattr(fd, termios.TCSAFLUSH, settings)
        loop.add_reader(fd, readable)
        await result
    finally:
        loop.remove_reader(fd)
        if timer is not None:
            timer.cancel()
        termios.tcsetattr(fd, termios.TCSANOW, original)

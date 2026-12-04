"""Private, exclusive candidate recordings owned by one board lifecycle."""

from pathlib import Path

from ecoflow_ble.capture import Capture, default_path


class RecordingError(RuntimeError):
    """A fixed diagnostic; never expose a path, identity or third-party error."""


class BoardRecorder:
    def __init__(self, state, *, open_capture=Capture, next_path=None):
        self.state = state
        self.open_capture = open_capture
        self.next_path = next_path or (lambda: default_path("board"))
        self.capture = None

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        self.close()

    def fail(self):
        self.state.recording = False
        self.state.recording_error = True

    def start(self, path=None):
        if self.capture is not None:
            return
        try:
            root = Path.cwd() / "captures"
            target = Path(path) if path is not None else Path(self.next_path())
            if root.is_symlink() or target.resolve().parent != root.resolve():
                raise ValueError("Invalid private recording destination")
            root.mkdir(mode=0o700, exist_ok=True)
            root.chmod(0o700)
            capture = self.open_capture(target)
            capture.__enter__()
        except Exception:
            self.fail()
            raise RecordingError("Recording could not start; REC is off. Choose a new private destination or retry with r.") from None
        self.capture = capture
        self.state.recording_error = False
        self.state.recording = True

    def close(self):
        capture, self.capture = self.capture, None
        self.state.recording = False
        if capture is not None:
            try:
                capture.__exit__(None, None, None)
            except Exception:
                self.fail()
                raise RecordingError("Recording could not be finalized; REC is off.") from None

    def toggle(self):
        try:
            if self.capture is None:
                self.start()
            else:
                self.close()
        except RecordingError:
            # The status line reports failure without disturbing the panel's
            # cursor origin. Opening can be retried only by another explicit r.
            pass

    def emit(self, event, **data):
        if self.capture is None:
            return
        from ecoflow_ble.board import candidate_event
        if event == "board_diagnostic":
            from ecoflow_ble.board_diagnostics import diagnostic_record
            candidate = (diagnostic_record(data["observation"])
                         if set(data) == {"observation"} else None)
        else:
            candidate = candidate_event(event, data)
        if candidate is None:
            return
        try:
            return self.capture.emit(event, **candidate)
        except Exception:
            self.fail()
            try:
                self.close()
            except RecordingError:
                pass
            raise RecordingError("Recording write failed; REC is off and the board has stopped.") from None

"""Optional local history wiring; failures never interrupt the live board."""

import time


def public_history(value):
    """Fixed status fields only: no paths, device identifiers or exception text."""
    source = value if type(value) is dict else {}
    result = {key: source.get(key) if type(source.get(key)) is bool else False
              for key in ("enabled", "error")}
    # Storage may return a fixed error string instead of raising. Expose only
    # its presence; native messages or local paths must never reach the UI.
    if type(source.get("error")) is str and source["error"]:
        result["error"] = True
    result["retention_days"] = 7
    result["bytes"] = (source["bytes"] if type(source.get("bytes")) is int
                       and 0 <= source["bytes"] <= 2**53 - 1 else None)
    return result


class BoardHistory:
    def __init__(self, state, *, directory, device_identity, enabled=True,
                 make_store=None, make_aggregator=None, now=time.monotonic, utc=time.time):
        self.state, self.now, self.utc = state, now, utc
        self.store = self.aggregator = None
        self.observed_clock = None
        self.closed = False
        state.history = self
        state.history_status = public_history({"enabled": enabled})
        if not enabled:
            return
        try:
            if make_store is None:
                from ecoflow_ble.board_history_store import HistoryStore
                make_store = HistoryStore
            if make_aggregator is None:
                from ecoflow_ble.board_history_model import HistoryAggregator
                make_aggregator = HistoryAggregator
            self.store = make_store(directory, device_identity)
            self.aggregator = make_aggregator(self.store.write_window, self.store.write_event)
            self._status()
        except Exception:
            self._fail()

    def _status(self):
        self.state.history_status = public_history(self.store.status())
        if self.state.history_status["error"]:
            self._fail()

    def _fail(self):
        self.state.history_status["error"] = True
        if self.store is not None:
            try:
                self.store.close()
            except Exception:
                pass

    @property
    def active(self):
        return (not self.closed and self.aggregator is not None
                and not self.state.history_status["error"])

    def observe(self, kind, data, *, monotonic, utc):
        if self.active:
            try:
                self.aggregator.observe(kind, data, monotonic=monotonic, utc=utc)
                if self.observed_clock is None or monotonic >= self.observed_clock[0]:
                    self.observed_clock = monotonic, utc
            except Exception:
                self._fail()

    def tick(self, *, monotonic, utc):
        if self.active:
            try:
                # Receipt timestamps may precede their dispatch into collect_board.
                # A wall-clock timer is not proof that the producer queue is empty:
                # advancing beyond observed input would discard those queued rows.
                if self.observed_clock is not None:
                    received_at, received_utc = self.observed_clock
                    self.aggregator.tick(monotonic=received_at, utc=received_utc)
                self.store.maintain()
                self._status()
            except Exception:
                self._fail()

    def invalidate(self, fields, *, monotonic, utc):
        if self.active:
            try:
                self.aggregator.invalidate(fields, monotonic=monotonic, utc=utc)
                if self.observed_clock is None or monotonic >= self.observed_clock[0]:
                    self.observed_clock = monotonic, utc
            except Exception:
                self._fail()

    def close(self, *, monotonic=None, utc=None):
        if self.closed:
            return
        if self.active:
            try:
                self.aggregator.close(monotonic=self.now() if monotonic is None else monotonic,
                                      utc=self.utc() if utc is None else utc)
                self._status()
            except Exception:
                self._fail()
        self.closed = True
        if self.store is not None:
            try:
                self.store.close()
            except Exception:
                self._fail()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

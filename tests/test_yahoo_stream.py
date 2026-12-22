from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

from ticker_watch.models import InstrumentConfig
from ticker_watch.yahoo_stream import YahooStream, quiet_keepalive, tick_to_quote

NOW = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)
NVDA = InstrumentConfig(symbol="NVDA", type="us", name="NVIDIA")
BTC = InstrumentConfig(symbol="BTC-USD", type="crypto", name="Bitcoin")


def millis(moment: datetime) -> str:
    return str(int(moment.timestamp() * 1000))


def test_tick_to_quote_reads_a_captured_crypto_tick() -> None:
    tick = {
        "id": "BTC-USD",
        "price": 44665.06,
        "time": "1797476085000",
        "currency": "USD",
        "exchange": "CCC",
        "market_hours": 1,
        "change_percent": -0.26738977,
        "change": -119.75,
    }

    quote = tick_to_quote(BTC, tick, NOW)

    assert quote.price == 44665.06
    assert quote.previous_close == 44665.06 + 119.75
    assert quote.change_percent == -0.26738977
    assert quote.currency == "USD"
    assert quote.session is None
    assert quote.market_state == "OPEN"
    assert quote.quote_time == datetime.fromtimestamp(1797476085, tz=timezone.utc)
    assert quote.source == "yahoo-stream"


def test_tick_to_quote_labels_extended_sessions() -> None:
    def session(market_hours, moment=NOW):
        tick = {"id": "NVDA", "price": 125.98, "time": millis(moment), "change": 2.7, "change_percent": 2.19}
        if market_hours is not None:
            tick["market_hours"] = market_hours
        return tick_to_quote(NVDA, tick, NOW).session

    premarket = datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc)  # 08:00 New York
    regular = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)

    assert session(1) is None
    assert session(2) == "post"
    assert session(4) == "overnight"
    # Pre-market is the enum's zero value and is omitted from decoded ticks.
    assert session(None, premarket) == "pre"
    assert session(None, regular) is None


def test_tick_to_quote_rejects_unusable_ticks() -> None:
    assert tick_to_quote(NVDA, {"id": "NVDA"}, NOW) is None
    assert tick_to_quote(NVDA, {"id": "NVDA", "price": "n/a"}, NOW) is None
    assert tick_to_quote(NVDA, {"id": "NVDA", "price": 0}, NOW) is None
    # A tick without a timestamp is still usable.
    assert tick_to_quote(NVDA, {"id": "NVDA", "price": 5.0}, NOW).quote_time == NOW


class FakeSocket:
    """Delivers the given ticks, then blocks until closed (or raises)."""

    def __init__(self, ticks: list[dict], error: Exception | None = None) -> None:
        self.ticks = ticks
        self.error = error
        self.subscribed: list[str] = []
        self.closed = threading.Event()

    def subscribe(self, symbols: list[str]) -> None:
        self.subscribed = list(symbols)

    def listen(self, handler) -> None:
        for tick in self.ticks:
            handler(tick)
        if self.error is not None:
            raise self.error
        self.closed.wait(5)

    def close(self) -> None:
        self.closed.set()


def wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_stream_keeps_only_the_newest_tick_per_symbol() -> None:
    socket = FakeSocket(
        [
            {"id": "NVDA", "price": 125.0},
            {"id": "BTC-USD", "price": 44000.0},
            {"id": "NVDA", "price": 126.0},
            {"id": "NVDA"},
            "not a dict",
        ]
    )
    stream = YahooStream(["NVDA", "BTC-USD"], socket_factory=lambda: socket)
    stream.start()
    try:
        assert wait_until(lambda: stream._received == 3)
        ticks = {tick["id"]: tick["price"] for tick in stream.drain()}

        assert socket.subscribed == ["NVDA", "BTC-USD"]
        assert ticks == {"NVDA": 126.0, "BTC-USD": 44000.0}
        assert stream.drain() == []
    finally:
        stream.stop()

    assert wait_until(socket.closed.is_set)


def test_stream_reconnects_after_the_connection_drops() -> None:
    sockets = [
        FakeSocket([{"id": "NVDA", "price": 125.0}], error=ConnectionError("dropped")),
        FakeSocket([{"id": "NVDA", "price": 126.0}]),
    ]
    made: list[FakeSocket] = []

    def factory() -> FakeSocket:
        made.append(sockets[len(made)])
        return made[-1]

    stream = YahooStream(["NVDA"], socket_factory=factory)
    stream._stop.wait = lambda seconds: False  # skip the reconnect pause
    stream.start()
    try:
        assert wait_until(lambda: stream._received == 2)
        assert len(made) == 2
        assert stream.drain()[0]["price"] == 126.0
    finally:
        stream.stop()


def test_silent_stream_is_reconnected_on_drain() -> None:
    first, second = FakeSocket([]), FakeSocket([{"id": "NVDA", "price": 126.0}])
    made: list[FakeSocket] = []

    def factory() -> FakeSocket:
        made.append([first, second][len(made)])
        return made[-1]

    stream = YahooStream(["NVDA"], socket_factory=factory, stall_seconds=0.0)
    stream._stop.wait = lambda seconds: False
    stream.start()
    try:
        assert wait_until(lambda: len(made) == 1)
        time.sleep(0.02)
        stream.drain()

        assert wait_until(lambda: stream._received == 1)
        assert wait_until(first.closed.is_set)
    finally:
        stream.stop()


def test_stream_without_symbols_never_starts() -> None:
    stream = YahooStream([], socket_factory=lambda: (_ for _ in ()).throw(AssertionError("connected")))

    stream.start()

    assert stream._thread is None
    assert stream.drain() == []


def test_stop_does_not_wait_for_a_slow_close() -> None:
    class SlowCloseSocket(FakeSocket):
        def close(self) -> None:
            time.sleep(2)
            super().close()

    socket = SlowCloseSocket([])
    stream = YahooStream(["NVDA"], socket_factory=lambda: socket)
    stream.start()
    assert wait_until(lambda: stream._socket is socket)

    started = time.monotonic()
    stream.stop()

    assert time.monotonic() - started < 0.5


def test_keepalive_tracebacks_are_dropped_and_other_websocket_errors_kept(caplog) -> None:
    logger = logging.getLogger("websockets.client")
    quiet_keepalive()

    logger.error("keepalive ping failed", exc_info=True)
    logger.error("unexpected internal error")

    assert [record.getMessage() for record in caplog.records] == ["unexpected internal error"]

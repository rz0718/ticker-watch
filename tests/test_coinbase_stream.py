from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

import pytest

from ticker_watch import coinbase_stream
from ticker_watch.coinbase_stream import CoinbaseStream, tick_to_quote
# Bound at import, before conftest swaps it out for a socket that refuses to connect.
from ticker_watch.coinbase_stream import _CoinbaseSocket as RealSocket
from ticker_watch.models import InstrumentConfig

NOW = datetime(2026, 12, 17, 5, 12, tzinfo=timezone.utc)
BTC = InstrumentConfig(symbol="BTC-USD", type="crypto", name="Bitcoin")

# Captured from wss://ws-feed.exchange.coinbase.com on 2026-12-17.
CAPTURED = {
    "type": "ticker",
    "sequence": 142104511398,
    "product_id": "BTC-USD",
    "price": "44987.63",
    "open_24h": "44698.84",
    "volume_24h": "19899.99092904",
    "low_24h": "42450",
    "high_24h": "45332.43",
    "best_bid": "44987.63",
    "best_ask": "44987.64",
    "side": "sell",
    "time": "2026-12-17T05:11:31.788907Z",
    "trade_id": 1190494220,
    "last_size": "0.0000888",
}
SUBSCRIBED = {
    "type": "subscriptions",
    "channels": [
        {"name": "ticker", "product_ids": ["BTC-USD"]},
        {"name": "heartbeat", "product_ids": ["BTC-USD"]},
    ],
}


def test_tick_to_quote_reads_a_captured_tick() -> None:
    quote = tick_to_quote(BTC, CAPTURED, NOW)

    assert quote.price == 44987.63
    # The same baseline Yahoo uses for crypto: the price 24 hours earlier.
    assert quote.previous_close == 44698.84
    assert quote.change == pytest.approx(288.79)
    assert quote.change_percent == pytest.approx(288.79 / 44698.84 * 100)
    assert quote.currency == "USD"
    assert quote.market_state == "OPEN"
    assert quote.quote_time == datetime(2026, 12, 17, 5, 11, 31, 788907, tzinfo=timezone.utc)
    assert quote.source == "coinbase"


def test_tick_to_quote_handles_odd_ticks() -> None:
    assert tick_to_quote(BTC, {"product_id": "BTC-USD"}, NOW) is None
    assert tick_to_quote(BTC, {"product_id": "BTC-USD", "price": "n/a"}, NOW) is None
    assert tick_to_quote(BTC, {"product_id": "BTC-USD", "price": "0"}, NOW) is None

    bare = tick_to_quote(BTC, {"product_id": "BTC-USD", "price": "5"}, NOW)
    assert (bare.quote_time, bare.change_percent, bare.previous_close) == (NOW, None, None)

    # Nanosecond timestamps, as Coinbase's REST endpoints send them.
    nanos = tick_to_quote(BTC, {"price": "5", "time": "2026-12-17T05:09:42.201333317Z"}, NOW)
    assert nanos.quote_time == datetime(2026, 12, 17, 5, 9, 42, 201333, tzinfo=timezone.utc)


class FakeSocket:
    """Delivers the given messages, then blocks until closed."""

    def __init__(self, messages: list) -> None:
        self.messages = messages
        self.subscribed: list[str] = []
        self.closed = threading.Event()

    def subscribe(self, symbols: list[str]) -> None:
        self.subscribed = list(symbols)

    def listen(self, handler) -> None:
        for message in self.messages:
            handler(message)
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


def test_stream_serves_acknowledged_coins_and_keeps_the_newest_tick() -> None:
    later = dict(CAPTURED, price="44990.00")
    socket = FakeSocket(
        [
            {"type": "error", "message": "Failed to subscribe", "reason": "FOO-USD is not a valid product"},
            SUBSCRIBED,
            CAPTURED,
            {"type": "heartbeat", "product_id": "BTC-USD"},
            later,
            "not a dict",
        ]
    )
    stream = CoinbaseStream(["BTC-USD", "FOO-USD"], socket_factory=lambda: socket)
    assert stream.serving() == set()

    stream.start()
    try:
        assert wait_until(lambda: stream._received == 2)
        assert socket.subscribed == ["BTC-USD", "FOO-USD"]
        assert stream.serving() == {"BTC-USD"}
        assert [tick["price"] for tick in stream.drain()] == ["44990.00"]
        assert stream.drain() == []
    finally:
        stream.stop()


def test_silent_connection_stops_serving_even_after_a_reconnect(monkeypatch) -> None:
    socket = FakeSocket([SUBSCRIBED])
    stream = CoinbaseStream(["BTC-USD"], socket_factory=lambda: socket)
    stream.start()
    try:
        assert wait_until(lambda: stream.serving() == {"BTC-USD"})

        monkeypatch.setattr(coinbase_stream, "SERVE_SECONDS", 0.0)
        time.sleep(0.01)
        # The reconnect logic resets its own silence timer; serving must not revive.
        with stream._lock:
            stream._last_message = time.monotonic()

        assert stream.serving() == set()
    finally:
        stream.stop()


def test_default_socket_subscribes_to_ticker_and_heartbeat(monkeypatch) -> None:
    sent: list[str] = []

    class FakeConnection:
        def send(self, text: str) -> None:
            sent.append(text)

        def __iter__(self):
            return iter(['{"type": "subscriptions", "channels": []}', "not json"])

        def close(self) -> None:
            pass

    import websockets.sync.client

    monkeypatch.setattr(websockets.sync.client, "connect", lambda *args, **kwargs: FakeConnection())
    connection = RealSocket()
    connection.subscribe(["BTC-USD"])
    received: list[dict] = []
    connection.listen(received.append)

    assert '"channels": ["ticker", "heartbeat"]' in sent[0]
    assert received == [{"type": "subscriptions", "channels": []}]

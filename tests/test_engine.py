from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from ticker_watch.engine import YAHOO_MIN_POLL_SECONDS, QuoteEngine
from ticker_watch.models import AppConfig, InstrumentConfig, Quote

T0 = datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc)


def item(symbol: str, type_: str) -> InstrumentConfig:
    return InstrumentConfig(symbol=symbol, type=type_, name=symbol)


def config(*items: InstrumentConfig, provider: str = "auto", refresh: int = 5, stream: bool = True) -> AppConfig:
    return AppConfig(refresh_seconds=refresh, provider=provider, stream=stream, watchlist=list(items))


def good(instrument: InstrumentConfig, price: float, source: str, quote_time: datetime | None = T0) -> Quote:
    return Quote(
        symbol=instrument.symbol,
        name=instrument.name,
        type=instrument.type,
        currency="USD",
        price=price,
        previous_close=100.0,
        change=price - 100.0,
        change_percent=price - 100.0,
        market_state="OPEN",
        quote_time=quote_time,
        updated_at=datetime.now(timezone.utc),
        source=source,
    )


def bad(instrument: InstrumentConfig, source: str, error: str = "No data returned") -> Quote:
    return Quote(
        symbol=instrument.symbol,
        type=instrument.type,
        market_state="ERROR",
        updated_at=datetime.now(timezone.utc),
        source=source,
        error=error,
    )


class FakeProvider:
    """Serves prices from a dict; a missing symbol is an error row; `fail` raises."""

    def __init__(self, source: str, prices: dict[str, float] | None = None) -> None:
        self.source = source
        self.prices = prices or {}
        self.times: dict[str, datetime] = {}
        self.fail: Exception | None = None
        self.calls: list[list[str]] = []

    def fetch_quotes(self, instruments):
        self.calls.append([instrument.symbol for instrument in instruments])
        if self.fail is not None:
            raise self.fail
        return [
            good(instrument, self.prices[instrument.symbol], self.source, self.times.get(instrument.symbol, T0))
            if instrument.symbol in self.prices
            else bad(instrument, self.source)
            for instrument in instruments
        ]


class FakeStream:
    def __init__(self, symbols, logger) -> None:
        self.symbols = symbols
        self.started = False
        self.stopped = False
        self.pending: list[dict] = []

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def drain(self) -> list[dict]:
        ticks, self.pending = self.pending, []
        return ticks


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr("ticker_watch.engine._now", fake)
    return fake


def build(cfg: AppConfig, tencent: FakeProvider, yahoo: FakeProvider, streams: list[FakeStream] | None = None):
    def stream_factory(symbols, logger):
        stream = FakeStream(symbols, logger)
        if streams is not None:
            streams.append(stream)
        return stream

    return QuoteEngine(
        cfg,
        factories={"tencent": lambda: tencent, "yahoo": lambda: yahoo},
        stream_factory=stream_factory,
    )


NVDA = item("NVDA", "us")
TENCENT = item("0700.HK", "hk")
GOLD = item("XAUUSD", "commodity")
HSI = item("^HSI", "index")
BTC = item("BTC-USD", "crypto")


def by_symbol(quotes: list[Quote]) -> dict[str, Quote]:
    return {quote.symbol: quote for quote in quotes}


def test_auto_routes_realtime_classes_to_tencent_and_crypto_to_yahoo(clock) -> None:
    tencent = FakeProvider("tencent", {"NVDA": 123.0, "0700.HK": 340.0, "XAUUSD": 3672.0, "^HSI": 21867.0})
    yahoo = FakeProvider("yfinance", {"BTC-USD": 44700.0})
    engine = build(config(NVDA, TENCENT, GOLD, HSI, BTC), tencent, yahoo)

    quotes = engine.refresh(wait=5)

    assert tencent.calls == [["NVDA", "0700.HK", "XAUUSD", "^HSI"]]
    assert yahoo.calls == [["BTC-USD"]]
    # Watchlist order is preserved whatever source answered.
    assert [(quote.symbol, quote.source) for quote in quotes] == [
        ("NVDA", "tencent"),
        ("0700.HK", "tencent"),
        ("XAUUSD", "tencent"),
        ("^HSI", "tencent"),
        ("BTC-USD", "yfinance"),
    ]
    assert engine.source == "tencent+yfinance"


def test_realtime_source_is_polled_every_cycle_but_yahoo_is_throttled(clock) -> None:
    tencent = FakeProvider("tencent", {"0700.HK": 340.0})
    yahoo = FakeProvider("yfinance", {"BTC-USD": 44700.0})
    engine = build(config(TENCENT, BTC, refresh=2), tencent, yahoo)

    for _ in range(4):
        engine.refresh(wait=5)
        clock.now += 2

    assert len(tencent.calls) == 4
    assert len(yahoo.calls) == 1

    clock.now += YAHOO_MIN_POLL_SECONDS
    engine.refresh(wait=5)

    assert len(yahoo.calls) == 2


def test_symbol_unknown_to_tencent_falls_back_to_yahoo_and_recovers(clock) -> None:
    tencent = FakeProvider("tencent", {"0700.HK": 340.0})
    yahoo = FakeProvider("yfinance", {"NVDA": 125.0})
    engine = build(config(NVDA, TENCENT, stream=False), tencent, yahoo)

    quotes = by_symbol(engine.refresh(wait=5))

    assert yahoo.calls == [["NVDA"]]
    assert (quotes["NVDA"].price, quotes["NVDA"].source) == (125.0, "yfinance")
    assert quotes["0700.HK"].source == "tencent"

    # Tencent starts answering: it takes over again and Yahoo is left alone.
    tencent.prices["NVDA"] = 126.0
    tencent.times["NVDA"] = T0 + timedelta(minutes=1)
    clock.now += 60
    quotes = by_symbol(engine.refresh(wait=5))
    clock.now += 60
    engine.refresh(wait=5)

    assert (quotes["NVDA"].price, quotes["NVDA"].source) == (126.0, "tencent")
    assert yahoo.calls == [["NVDA"], ["NVDA"]]


def test_failed_fetch_keeps_the_last_good_price(clock) -> None:
    tencent = FakeProvider("tencent", {"0700.HK": 340.0})
    yahoo = FakeProvider("yfinance")
    engine = build(config(TENCENT, stream=False), tencent, yahoo)
    first = engine.refresh(wait=5)[0]

    tencent.fail = TimeoutError("timed out")
    clock.now += 5
    second = engine.refresh(wait=5)[0]

    assert second.price == 340.0
    assert second.error is None
    # Not re-confirmed, so the renderer can tell it is ageing.
    assert second.updated_at == first.updated_at


def test_symbol_with_no_data_anywhere_is_an_error_row(clock) -> None:
    tencent = FakeProvider("tencent")
    yahoo = FakeProvider("yfinance")
    engine = build(config(NVDA, stream=False), tencent, yahoo)

    quote = engine.refresh(wait=5)[0]

    assert quote.price is None
    assert quote.error == "No data returned"
    assert quote.market_state == "ERROR"


def test_provider_exception_becomes_error_rows(clock) -> None:
    tencent = FakeProvider("tencent")
    tencent.fail = RuntimeError("boom")
    yahoo = FakeProvider("yfinance")
    yahoo.fail = RuntimeError("also boom")
    engine = build(config(TENCENT, stream=False), tencent, yahoo)

    quote = engine.refresh(wait=5)[0]

    assert quote.error in {"boom", "also boom"}


def test_stream_tick_overrides_older_poll_and_is_not_overwritten_by_it(clock) -> None:
    tencent = FakeProvider("tencent", {"NVDA": 123.28})
    tencent.times["NVDA"] = datetime(2026, 12, 16, 21, 0, 1, tzinfo=timezone.utc)  # 16:00 close
    yahoo = FakeProvider("yfinance", {"BTC-USD": 44700.0})
    streams: list[FakeStream] = []
    engine = build(config(NVDA, TENCENT, BTC), tencent, yahoo, streams)
    stream = streams[0]

    # Only classes Yahoo streams in real time are subscribed.
    assert stream.started and stream.symbols == ["NVDA", "BTC-USD"]

    engine.refresh(wait=5)
    overnight = datetime(2026, 12, 17, 2, 54, 44, tzinfo=timezone.utc)
    stream.pending = [
        {
            "id": "NVDA",
            "price": 125.98,
            "time": str(int(overnight.timestamp() * 1000)),
            "market_hours": 4,
            "change": 2.7,
            "change_percent": 2.19,
        },
        {"id": "UNKNOWN", "price": 1.0, "time": "1797476084000"},
    ]
    clock.now += 5
    nvda = by_symbol(engine.refresh(wait=5))["NVDA"]

    assert (nvda.price, nvda.session, nvda.source) == (125.98, "overnight", "yahoo-stream")
    assert nvda.previous_close == pytest.approx(123.28)
    assert nvda.quote_time == overnight
    # Fields the tick lacks are carried over from the poll.
    assert nvda.currency == "USD"

    # The next poll still reports the 16:00 close; the newer overnight print stays.
    clock.now += 5
    again = by_symbol(engine.refresh(wait=5))["NVDA"]

    assert (again.price, again.session) == (125.98, "overnight")
    assert again.updated_at > nvda.updated_at

    # Once the regular session prints something newer, it wins.
    tencent.prices["NVDA"] = 127.5
    tencent.times["NVDA"] = overnight + timedelta(hours=12)
    clock.now += 5
    opened = by_symbol(engine.refresh(wait=5))["NVDA"]

    assert (opened.price, opened.session, opened.source) == (127.5, None, "tencent")


def test_stream_is_skipped_when_disabled_or_nothing_to_subscribe(clock) -> None:
    tencent = FakeProvider("tencent", {"0700.HK": 340.0, "NVDA": 123.0})
    yahoo = FakeProvider("yfinance")
    disabled: list[FakeStream] = []
    hk_only: list[FakeStream] = []

    build(config(NVDA, stream=False), tencent, yahoo, disabled)
    build(config(TENCENT), tencent, yahoo, hk_only)

    assert disabled == []
    assert hk_only == []


def test_close_stops_the_stream(clock) -> None:
    streams: list[FakeStream] = []
    engine = build(config(NVDA), FakeProvider("tencent", {"NVDA": 1.0}), FakeProvider("yfinance"), streams)

    engine.close()

    assert streams[0].stopped


def test_yahoo_only_mode_keeps_the_old_behaviour(clock) -> None:
    tencent = FakeProvider("tencent")
    yahoo = FakeProvider("yfinance", {"NVDA": 123.0, "0700.HK": 340.0, "BTC-USD": 44700.0})
    engine = build(config(NVDA, TENCENT, BTC, provider="yahoo", refresh=60, stream=False), tencent, yahoo)

    quotes = engine.refresh(wait=5)

    assert tencent.calls == []
    assert yahoo.calls == [["NVDA", "0700.HK", "BTC-USD"]]
    assert all(quote.source == "yfinance" for quote in quotes)
    assert engine.source == "yfinance"


def test_slow_source_does_not_hold_back_the_others(clock) -> None:
    import threading

    release = threading.Event()

    started: list[int] = []

    class SlowProvider(FakeProvider):
        def fetch_quotes(self, instruments):
            started.append(1)
            release.wait(5)
            return super().fetch_quotes(instruments)

    tencent = FakeProvider("tencent", {"0700.HK": 340.0})
    yahoo = SlowProvider("yfinance", {"BTC-USD": 44700.0})
    engine = build(config(TENCENT, BTC, stream=False), tencent, yahoo)
    try:
        quotes = by_symbol(engine.refresh(wait=0.05))

        assert quotes["0700.HK"].price == 340.0
        assert quotes["BTC-USD"].error == "No data yet"

        # The slow poll is still in flight: it is not started a second time.
        clock.now += 60
        engine.refresh(wait=0.05)
        assert len(started) == 1
    finally:
        release.set()

    quotes = by_symbol(engine.refresh(wait=5))
    assert quotes["BTC-USD"].price == 44700.0
    assert len(started) == 1

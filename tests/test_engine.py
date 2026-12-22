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


class FakeUS:
    """Stands in for YahooQuotePoll: one print per symbol; a symbol without one is an error row."""

    source = "yfinance"

    def __init__(self, prints: dict[str, tuple[float, str | None, datetime]] | None = None) -> None:
        self.prints = prints or {}
        self.calls: list[list[str]] = []

    def fetch_quotes(self, instruments):
        self.calls.append([instrument.symbol for instrument in instruments])
        quotes = []
        for instrument in instruments:
            if instrument.symbol not in self.prints:
                quotes.append(bad(instrument, self.source))
                continue
            price, session, quote_time = self.prints[instrument.symbol]
            state = {"overnight": "OVERNIGHT", None: "OPEN"}.get(session, "CLOSED")
            quote = good(instrument, price, self.source, quote_time)
            quotes.append(quote.model_copy(update={"session": session, "market_state": state}))
        return quotes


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


class FakeCoinbase(FakeStream):
    def __init__(self, symbols, logger) -> None:
        super().__init__(symbols, logger)
        self.serves: set[str] = set()

    def serving(self) -> set[str]:
        return set(self.serves)


def coinbase_tick(symbol: str, price: float, moment: datetime, open_24h: float = 44000.0) -> dict:
    return {
        "type": "ticker",
        "product_id": symbol,
        "price": str(price),
        "open_24h": str(open_24h),
        "time": moment.isoformat().replace("+00:00", "Z"),
    }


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


def build(
    cfg: AppConfig,
    tencent: FakeProvider,
    yahoo: FakeProvider,
    streams: list[FakeStream] | None = None,
    us: "FakeUS | None" = None,
    coinbase: list[FakeCoinbase] | None = None,
):
    def stream_factory(symbols, logger):
        stream = FakeStream(symbols, logger)
        if streams is not None:
            streams.append(stream)
        return stream

    def coinbase_factory(symbols, logger):
        stream = FakeCoinbase(symbols, logger)
        coinbase.append(stream)
        return stream

    factories = {"tencent": lambda: tencent, "yahoo": lambda: yahoo}
    if us is not None:
        factories["yahoo_quotes"] = lambda: us
    return QuoteEngine(
        cfg,
        factories=factories,
        stream_factory=stream_factory,
        coinbase_factory=coinbase_factory if coinbase is not None else None,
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


SOXL = item("SOXL", "us")
NIGHT = T0 + timedelta(hours=6)


def tick(symbol: str, price: float, moment: datetime, market_hours: int) -> dict:
    return {"id": symbol, "price": price, "time": str(int(moment.timestamp() * 1000)), "market_hours": market_hours}


def shown(quote: Quote) -> tuple:
    return (quote.price, quote.session, quote.source)


def test_us_stocks_come_from_yahoo_alone_and_the_rest_from_tencent(clock) -> None:
    tencent = FakeProvider("tencent", {"0700.HK": 340.0, "XAUUSD": 3672.0, "^HSI": 21867.0})
    yahoo = FakeProvider("yfinance", {"BTC-USD": 44700.0})
    us = FakeUS({"NVDA": (123.28, None, T0), "SOXL": (35.96, None, T0), "BTC-USD": (45100.0, None, T0)})
    engine = build(config(NVDA, SOXL, TENCENT, GOLD, HSI, BTC), tencent, yahoo, us=us)

    quotes = engine.refresh(wait=5)

    # Tencent is not asked about US stocks at all; an index is not a US stock here.
    assert tencent.calls == [["0700.HK", "XAUUSD", "^HSI"]]
    # One quote-endpoint request for the US symbols and one for crypto.
    assert sorted(us.calls) == [["BTC-USD"], ["NVDA", "SOXL"]]
    # The per-symbol poll is only a fallback now.
    assert yahoo.calls == []
    assert by_symbol(quotes)["BTC-USD"].price == 45100.0
    assert "yfinance-crypto[BTC-USD]@10s" in engine.describe()
    assert [(quote.symbol, quote.source) for quote in quotes] == [
        ("NVDA", "yfinance"),
        ("SOXL", "yfinance"),
        ("0700.HK", "tencent"),
        ("XAUUSD", "tencent"),
        ("^HSI", "tencent"),
        ("BTC-USD", "yfinance"),
    ]
    assert engine.source == "tencent+yfinance"
    assert "yfinance-us[NVDA SOXL]@10s" in engine.describe()


def test_us_quote_poll_runs_every_ten_seconds(clock) -> None:
    us = FakeUS({"SOXL": (35.96, None, T0)})
    engine = build(config(SOXL, TENCENT, refresh=5), FakeProvider("tencent", {"0700.HK": 340.0}), FakeProvider("yfinance"), us=us)

    for _ in range(13):
        engine.refresh(wait=5)
        clock.now += 5

    # 65 seconds at one poll per 10.
    assert len(us.calls) == 7


def test_regular_session_follows_the_stream(clock) -> None:
    us = FakeUS({"NVDA": (123.28, None, T0)})
    streams: list[FakeStream] = []
    engine = build(config(NVDA), FakeProvider("tencent"), FakeProvider("yfinance"), streams, us=us)

    # Before the first tick the poll supplies the price.
    assert shown(by_symbol(engine.refresh(wait=5))["NVDA"]) == (123.28, None, "yfinance")

    streams[0].pending = [tick("NVDA", 123.9, T0 + timedelta(seconds=3), 1)]
    clock.now += 5
    assert shown(by_symbol(engine.refresh(wait=5))["NVDA"]) == (123.9, None, "yahoo-stream")

    # The poll comes round with an older print, then with the very same one: neither
    # changes what is shown or where it is said to come from.
    clock.now += 10
    assert shown(by_symbol(engine.refresh(wait=5))["NVDA"]) == (123.9, None, "yahoo-stream")
    us.prints["NVDA"] = (123.9, None, T0 + timedelta(seconds=3))
    clock.now += 10
    quote = by_symbol(engine.refresh(wait=5))["NVDA"]
    assert shown(quote) == (123.9, None, "yahoo-stream")
    assert len(us.calls) == 3

    # A symbol the stream goes quiet on moves with the poll.
    us.prints["NVDA"] = (124.2, None, T0 + timedelta(seconds=40))
    clock.now += 10
    assert shown(by_symbol(engine.refresh(wait=5))["NVDA"]) == (124.2, None, "yfinance")


def test_after_hours_the_poll_alone_decides_what_a_us_symbol_shows(clock) -> None:
    us = FakeUS({"NVDA": (125.8, "overnight", NIGHT), "SOXL": (36.65, "post", T0 + timedelta(hours=4))})
    streams: list[FakeStream] = []
    yahoo = FakeProvider("yfinance", {"BTC-USD": 44700.0})
    engine = build(config(NVDA, SOXL, BTC), FakeProvider("tencent"), yahoo, streams, us=us)
    later = NIGHT + timedelta(hours=1)

    # The stream sends overnight ticks for both, newer than anything the poll has.
    streams[0].pending = [tick("NVDA", 126.4, later, 4), tick("SOXL", 37.2, later, 4), tick("BTC-USD", 45000.0, later, 1)]
    quotes = by_symbol(engine.refresh(wait=5))

    # They are not used: each symbol keeps showing what the poll says, with one tag.
    assert shown(quotes["NVDA"]) == (125.8, "overnight", "yfinance")
    assert shown(quotes["SOXL"]) == (36.65, "post", "yfinance")
    # Crypto still streams.
    assert shown(quotes["BTC-USD"]) == (45000.0, None, "yahoo-stream")

    # Pre- and post-market ticks are left to the poll too.
    streams[0].pending = [tick("NVDA", 127.0, later + timedelta(minutes=1), 2)]
    clock.now += 5
    assert by_symbol(engine.refresh(wait=5))["NVDA"].price == 125.8


def test_us_symbol_yahoo_cannot_serve_falls_back_to_tencent_and_recovers(clock) -> None:
    tencent = FakeProvider("tencent", {"0700.HK": 340.0, "SOXL": 35.9})
    us = FakeUS({"NVDA": (123.28, None, T0)})
    engine = build(config(NVDA, SOXL, TENCENT), tencent, FakeProvider("yfinance"), us=us)

    first = by_symbol(engine.refresh(wait=5))
    assert shown(first["NVDA"]) == (123.28, None, "yfinance")
    assert tencent.calls == [["0700.HK"]]

    clock.now += 5
    second = by_symbol(engine.refresh(wait=5))
    assert tencent.calls[-1] == ["0700.HK", "SOXL"]
    assert shown(second["SOXL"]) == (35.9, None, "tencent")

    # Yahoo answers again: Tencent is no longer asked about it.
    us.prints["SOXL"] = (36.1, None, T0 + timedelta(minutes=1))
    clock.now += 10
    third = by_symbol(engine.refresh(wait=5))
    assert shown(third["SOXL"]) == (36.1, None, "yfinance")
    clock.now += 5
    engine.refresh(wait=5)
    assert tencent.calls[-1] == ["0700.HK"]


def test_us_quote_poll_only_runs_in_auto_mode(clock) -> None:
    us = FakeUS()
    tencent = FakeProvider("tencent", {"SOXL": 35.96, "0700.HK": 340.0, "^HSI": 21867.0})
    yahoo = FakeProvider("yfinance", {"SOXL": 35.96, "0700.HK": 340.0})

    for provider in ("tencent", "yahoo"):
        engine = build(config(SOXL, TENCENT, provider=provider), tencent, yahoo, us=us)
        engine.refresh(wait=5)
        assert "yfinance-us" not in engine.describe()

    # And not when the watchlist has no US stock.
    engine = build(config(TENCENT, HSI), tencent, yahoo, us=us)
    engine.refresh(wait=5)
    assert us.calls == []


def test_yahoo_only_mode_keeps_after_hours_stream_ticks(clock) -> None:
    # One provider there, so its stream and its poll are the same source.
    yahoo = FakeProvider("yfinance", {"NVDA": 123.28})
    streams: list[FakeStream] = []
    engine = build(config(NVDA, provider="yahoo"), FakeProvider("tencent"), yahoo, streams, us=FakeUS())

    streams[0].pending = [tick("NVDA", 126.4, NIGHT + timedelta(hours=1), 4)]
    quote = by_symbol(engine.refresh(wait=5))["NVDA"]

    assert (quote.price, quote.session) == (126.4, "overnight")


def test_crypto_is_served_by_the_stream_and_the_quote_poll_only(clock) -> None:
    # Those two carry Yahoo's own figure for the day's change. The per-symbol poll
    # works it out from a previous-close field that can be a day behind, which made
    # the change jump between two values; it must stay out of the loop.
    per_symbol = FakeProvider("yfinance", {"BTC-USD": 45100.0})
    poll = FakeUS({"BTC-USD": (45100.0, None, T0)})
    streams: list[FakeStream] = []
    engine = build(config(BTC), FakeProvider("tencent"), per_symbol, streams, us=poll)

    sources = set()
    for step in range(8):
        moment = T0 + timedelta(seconds=5 * step + 2)
        streams[0].pending = [tick("BTC-USD", 45100.0 + step, moment, 1)]
        poll.prints["BTC-USD"] = (45100.0 + step, None, moment + timedelta(seconds=1))
        sources.add(by_symbol(engine.refresh(wait=5))["BTC-USD"].source)
        clock.now += 5

    assert per_symbol.calls == []
    assert len(poll.calls) == 4
    assert sources <= {"yahoo-stream", "yfinance"}


def test_crypto_falls_back_to_the_per_symbol_poll(clock) -> None:
    per_symbol = FakeProvider("yfinance", {"BTC-USD": 45100.0})
    engine = build(config(BTC), FakeProvider("tencent"), per_symbol, us=FakeUS())

    engine.refresh(wait=5)
    clock.now += 5
    quote = by_symbol(engine.refresh(wait=5))["BTC-USD"]

    assert per_symbol.calls == [["BTC-USD"]]
    assert (quote.price, quote.source) == (45100.0, "yfinance")


ETH = item("ETH-USD", "crypto")


def test_crypto_comes_from_coinbase_while_it_serves_the_coin(clock) -> None:
    poll = FakeUS({"BTC-USD": (45100.0, None, T0 + timedelta(seconds=30))})
    streams: list[FakeStream] = []
    coinbase: list[FakeCoinbase] = []
    engine = build(config(BTC, NVDA), FakeProvider("tencent"), FakeProvider("yfinance"), streams, poll, coinbase)
    feed = coinbase[0]

    assert feed.started and feed.symbols == ["BTC-USD"]
    assert "coinbase[BTC-USD]" in engine.describe()
    assert engine.source.endswith("+coinbase")

    # Before Coinbase acknowledges the coin, Yahoo's price is shown.
    assert by_symbol(engine.refresh(wait=5))["BTC-USD"].source == "yfinance"

    feed.serves = {"BTC-USD"}
    feed.pending = [coinbase_tick("BTC-USD", 45200.0, T0 + timedelta(seconds=40), open_24h=44000.0)]
    clock.now += 10
    quote = by_symbol(engine.refresh(wait=5))["BTC-USD"]

    assert (quote.price, quote.source, quote.currency) == (45200.0, "coinbase", "USD")
    assert quote.change_percent == pytest.approx(1200 / 44000 * 100)

    # Newer Yahoo prices, from its poll and its stream, are no longer shown.
    poll.prints["BTC-USD"] = (45300.0, None, T0 + timedelta(seconds=60))
    streams[0].pending = [tick("BTC-USD", 45400.0, T0 + timedelta(seconds=61), 1)]
    clock.now += 10
    quiet = by_symbol(engine.refresh(wait=5))["BTC-USD"]

    assert (quiet.price, quiet.source) == (45200.0, "coinbase")
    # No trade, but Coinbase still serves the coin: the price counts as confirmed.
    assert quiet.updated_at > quote.updated_at


def test_yahoo_takes_over_when_coinbase_stops_serving_the_coin(clock) -> None:
    poll = FakeUS({"BTC-USD": (45100.0, None, T0)})
    coinbase: list[FakeCoinbase] = []
    engine = build(config(BTC, ETH), FakeProvider("tencent"), FakeProvider("yfinance"), None, poll, coinbase)
    feed = coinbase[0]
    feed.serves = {"BTC-USD"}  # ETH-USD: not listed
    poll.prints["ETH-USD"] = (1395.0, None, T0)
    feed.pending = [coinbase_tick("BTC-USD", 45200.0, T0 + timedelta(seconds=1))]

    first = by_symbol(engine.refresh(wait=5))
    assert (first["BTC-USD"].source, first["ETH-USD"].source) == ("coinbase", "yfinance")

    feed.serves = set()  # connection silent too long
    poll.prints["BTC-USD"] = (45250.0, None, T0 + timedelta(seconds=20))
    clock.now += 10
    later = by_symbol(engine.refresh(wait=5))["BTC-USD"]

    assert (later.price, later.source) == (45250.0, "yfinance")


def test_coinbase_runs_only_in_auto_mode_with_streaming_on(clock) -> None:
    for cfg in (config(BTC, provider="yahoo"), config(BTC, stream=False), config(NVDA)):
        coinbase: list[FakeCoinbase] = []
        build(cfg, FakeProvider("tencent"), FakeProvider("yfinance"), None, FakeUS(), coinbase)
        assert coinbase == []


def test_close_stops_coinbase_too(clock) -> None:
    coinbase: list[FakeCoinbase] = []
    engine = build(config(BTC), FakeProvider("tencent"), FakeProvider("yfinance"), None, FakeUS(), coinbase)

    engine.close()

    assert coinbase[0].stopped


KOKUSAI = item("6525.T", "jp")


def test_tokyo_stocks_are_served_by_the_quote_poll(clock) -> None:
    tencent = FakeProvider("tencent", {"0700.HK": 340.2})
    per_symbol = FakeProvider("yfinance")
    poll = FakeUS({"6525.T": (5031.0, None, T0)})
    streams: list[FakeStream] = []
    engine = build(config(TENCENT, KOKUSAI), tencent, per_symbol, streams, us=poll)

    quote = by_symbol(engine.refresh(wait=5))["6525.T"]

    assert (quote.price, quote.source) == (5031.0, "yfinance")
    assert poll.calls == [["6525.T"]]
    assert tencent.calls == [["0700.HK"]]
    assert per_symbol.calls == []
    # Neither streaming socket is opened for it.
    assert streams == []
    assert "yfinance-jp[6525.T]@10s" in engine.describe()


def test_tokyo_stocks_fall_back_to_the_per_symbol_poll(clock) -> None:
    tencent = FakeProvider("tencent")
    per_symbol = FakeProvider("yfinance", {"6525.T": 5031.0})
    engine = build(config(KOKUSAI), tencent, per_symbol, us=FakeUS())

    engine.refresh(wait=5)
    clock.now += 5
    quote = by_symbol(engine.refresh(wait=5))["6525.T"]

    assert per_symbol.calls == [["6525.T"]]
    assert tencent.calls == []
    assert (quote.price, quote.error) == (5031.0, None)


# --- Longbridge --------------------------------------------------------------


def build_longbridge(cfg, longbridge, tencent, yahoo, us, streams=None):
    def stream_factory(symbols, logger):
        stream = FakeStream(symbols, logger)
        if streams is not None:
            streams.append(stream)
        return stream

    return QuoteEngine(
        cfg,
        factories={
            "tencent": lambda: tencent,
            "yahoo": lambda: yahoo,
            "yahoo_quotes": lambda: us,
            "longbridge": lambda: longbridge,
        },
        stream_factory=stream_factory,
        coinbase_factory=None,
    )


def test_longbridge_serves_us_and_hk_and_leaves_the_rest_alone(clock) -> None:
    longbridge = FakeProvider("longbridge", {"NVDA": 136.9, "0700.HK": 346.4, "^HSI": 22264.0})
    tencent = FakeProvider("tencent", {"XAUUSD": 3672.0})
    us = FakeUS({"BTC-USD": (44700.0, None, T0), "6525.T": (5031.0, None, T0)})
    engine = build_longbridge(
        config(NVDA, TENCENT, HSI, GOLD, BTC, item("6525.T", "jp")), longbridge, tencent, FakeProvider("yfinance"), us
    )

    quotes = by_symbol(engine.refresh(wait=5))
    assert {symbol: quote.source for symbol, quote in quotes.items()} == {
        "NVDA": "longbridge",
        "0700.HK": "longbridge",
        "^HSI": "longbridge",
        "XAUUSD": "tencent",
        "BTC-USD": "yfinance",
        "6525.T": "yfinance",
    }
    assert sorted(longbridge.calls) == [["0700.HK", "^HSI"], ["NVDA"]]
    assert tencent.calls == [["XAUUSD"]]
    assert sorted(us.calls) == [["6525.T"], ["BTC-USD"]]


def test_longbridge_outage_falls_back_per_market_and_recovers(clock) -> None:
    longbridge = FakeProvider("longbridge", {"NVDA": 136.9, "SOXL": 40.4, "0700.HK": 346.4})
    later = T0 + timedelta(minutes=1)
    tencent = FakeProvider("tencent", {"0700.HK": 346.8, "SOXL": 40.6})
    tencent.times = {"0700.HK": later, "SOXL": later}
    yahoo = FakeProvider("yfinance")
    us = FakeUS({"NVDA": (137.1, "overnight", later)})
    engine = build_longbridge(config(NVDA, SOXL, TENCENT, stream=False), longbridge, tencent, yahoo, us)
    assert {quote.source for quote in engine.refresh(wait=5)} == {"longbridge"}
    assert (tencent.calls, us.calls) == ([], [])

    longbridge.fail = TimeoutError("no answer")
    clock.now += 5
    engine.refresh(wait=5)
    clock.now += 10
    quotes = by_symbol(engine.refresh(wait=5))
    assert (quotes["NVDA"].price, quotes["NVDA"].source) == (137.1, "yfinance")
    assert (quotes["0700.HK"].price, quotes["0700.HK"].source) == (346.8, "tencent")
    # Yahoo's quote poll lacks SOXL, so it went one step further.
    assert (quotes["SOXL"].price, quotes["SOXL"].source) == (40.6, "tencent")

    longbridge.fail = None
    longbridge.times = {symbol: later + timedelta(minutes=1) for symbol in longbridge.prices}
    clock.now += 10
    engine.refresh(wait=5)
    tencent.calls.clear()
    us.calls.clear()
    clock.now += 60
    assert {quote.source for quote in engine.refresh(wait=5)} == {"longbridge"}
    assert (tencent.calls, us.calls, yahoo.calls) == ([], [], [])


def test_yahoo_ticks_are_not_shown_while_longbridge_serves(clock) -> None:
    streams: list[FakeStream] = []
    longbridge = FakeProvider("longbridge", {"NVDA": 136.9})
    engine = build_longbridge(
        config(NVDA), longbridge, FakeProvider("tencent"), FakeProvider("yfinance"), FakeUS(), streams
    )
    engine.refresh(wait=5)
    tick = {"id": "NVDA", "price": 150.0, "time": int((T0 + timedelta(hours=1)).timestamp() * 1000), "market_hours": 1}

    streams[0].pending = [dict(tick)]
    assert by_symbol(engine.refresh())["NVDA"].price == 136.9

    longbridge.fail = TimeoutError("no answer")
    clock.now += 5
    streams[0].pending = [dict(tick)]
    quote = by_symbol(engine.refresh(wait=5))["NVDA"]
    assert (quote.price, quote.source) == (150.0, "yahoo-stream")


def test_longbridge_is_not_used_when_another_provider_is_chosen(clock) -> None:
    longbridge = FakeProvider("longbridge", {"NVDA": 136.9})
    for provider in ("tencent", "yahoo"):
        source = FakeProvider(provider, {"NVDA": 123.0})
        engine = build_longbridge(config(NVDA, provider=provider, stream=False), longbridge, source, source, FakeUS())
        assert engine.refresh(wait=5)[0].price == 123.0
    assert longbridge.calls == []

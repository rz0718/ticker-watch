from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ticker_watch import yahoo_provider
from ticker_watch.models import InstrumentConfig
from ticker_watch.yahoo_provider import YahooProvider


class FakeTicker:
    def __init__(self, fast_info: dict, info: dict | None = None, metadata: dict | None = None) -> None:
        self.fast_info = fast_info
        self._info = info or {}
        self._metadata = metadata or {}
        self.info_reads = 0

    @property
    def info(self) -> dict:
        self.info_reads += 1
        return self._info

    def get_history_metadata(self) -> dict:
        return self._metadata


class FakeTickers:
    def __init__(self, symbols: str) -> None:
        assert symbols == "SOXL BAD"
        self.tickers = {
            "SOXL": FakeTicker(
                {
                    "last_price": 101.5,
                    "previous_close": 100.0,
                    "currency": "USD",
                },
                {
                    "shortName": "SOXL Fund",
                    "marketState": "OPEN",
                },
            )
        }


def test_provider_normalizes_yfinance_response(monkeypatch) -> None:
    monkeypatch.setattr(yahoo_provider.yf, "Tickers", FakeTickers)
    provider = YahooProvider()

    quotes = provider.fetch_quotes(
        [
            InstrumentConfig(symbol="SOXL", type="us", name="SOXL"),
            InstrumentConfig(symbol="BAD", type="us", name="Bad Symbol"),
        ]
    )

    good = quotes[0]
    assert good.symbol == "SOXL"
    assert good.name == "SOXL"
    assert good.price == 101.5
    assert good.previous_close == 100.0
    assert good.change == 1.5
    assert good.change_percent == 1.5
    assert good.currency == "USD"
    assert good.market_state in {"PRE", "OPEN", "POST", "CLOSED"}
    assert good.error is None

    bad = quotes[1]
    assert bad.symbol == "BAD"
    assert bad.price is None
    assert bad.market_state == "ERROR"
    assert bad.error == "No data returned"


def test_provider_returns_error_rows_when_yfinance_raises(monkeypatch) -> None:
    def raise_error(symbols: str):
        raise RuntimeError("network unavailable")

    monkeypatch.setattr(yahoo_provider.yf, "Tickers", raise_error)
    provider = YahooProvider()

    quotes = provider.fetch_quotes([InstrumentConfig(symbol="SOXL", type="us", name="SOXL")])

    assert len(quotes) == 1
    assert quotes[0].symbol == "SOXL"
    assert quotes[0].error == "network unavailable"
    assert quotes[0].market_state == "ERROR"


def test_provider_reads_quote_time_and_skips_slow_info_lookup(monkeypatch) -> None:
    ticker = FakeTicker(
        {"last_price": 44698.28, "previous_close": 43982.33, "currency": "USD"},
        {"marketState": "REGULAR"},
        {"regularMarketTime": 1797476261, "shortName": "Bitcoin USD"},
    )

    class Tickers:
        def __init__(self, symbols: str) -> None:
            self.tickers = {"BTC-USD": ticker}

    monkeypatch.setattr(yahoo_provider.yf, "Tickers", Tickers)

    quote = YahooProvider().fetch_quotes([InstrumentConfig(symbol="BTC-USD", type="crypto")])[0]

    assert quote.price == 44698.28
    assert quote.quote_time == datetime.fromtimestamp(1797476261, tz=timezone.utc)
    assert quote.name == "Bitcoin USD"
    assert quote.market_state == "OPEN"
    # fast_info had the price, so the extra per-symbol request was never made.
    assert ticker.info_reads == 0


def test_provider_falls_back_to_info_when_fast_info_is_empty(monkeypatch) -> None:
    ticker = FakeTicker({}, {"regularMarketPrice": 12.5, "previousClose": 10.0, "marketState": "CLOSED"})

    class Tickers:
        def __init__(self, symbols: str) -> None:
            self.tickers = {"SOXL": ticker}

    monkeypatch.setattr(yahoo_provider.yf, "Tickers", Tickers)

    quote = YahooProvider().fetch_quotes([InstrumentConfig(symbol="SOXL", type="us")])[0]

    assert quote.price == 12.5
    assert quote.change_percent == 25.0
    assert quote.market_state == "CLOSED"


def test_provider_does_not_pass_previous_close_off_as_the_price(monkeypatch) -> None:
    ticker = FakeTicker({"previous_close": 100.0}, {"previousClose": 100.0})

    class Tickers:
        def __init__(self, symbols: str) -> None:
            self.tickers = {"SOXL": ticker}

    monkeypatch.setattr(yahoo_provider.yf, "Tickers", Tickers)

    quote = YahooProvider().fetch_quotes([InstrumentConfig(symbol="SOXL", type="us")])[0]

    assert quote.price is None
    assert quote.error == "No data returned"


def test_spot_gold_maps_to_comex_contract_on_yahoo(monkeypatch) -> None:
    requested: list[str] = []

    class Tickers:
        def __init__(self, symbols: str) -> None:
            requested.append(symbols)
            self.tickers = {"GC=F": FakeTicker({"last_price": 3698.2, "previous_close": 3638.8})}

    monkeypatch.setattr(yahoo_provider.yf, "Tickers", Tickers)

    quote = YahooProvider().fetch_quotes([InstrumentConfig(symbol="XAUUSD", type="commodity")])[0]

    assert requested == ["GC=F"]
    assert quote.symbol == "XAUUSD"
    assert quote.price == 3698.2


def test_provider_keeps_watchlist_order_across_threads(monkeypatch) -> None:
    symbols = [f"SYM{index}" for index in range(25)]

    class Tickers:
        def __init__(self, joined: str) -> None:
            self.tickers = {
                symbol: FakeTicker({"last_price": float(index + 1), "previous_close": 1.0})
                for index, symbol in enumerate(joined.split())
            }

    monkeypatch.setattr(yahoo_provider.yf, "Tickers", Tickers)

    quotes = YahooProvider().fetch_quotes([InstrumentConfig(symbol=symbol, type="us") for symbol in symbols])

    assert [quote.symbol for quote in quotes] == symbols
    assert [quote.price for quote in quotes] == [float(index + 1) for index in range(25)]


def test_provider_prefers_official_previous_close_over_fast_info(monkeypatch) -> None:
    # Live values for GC=F on 2026-12-17: fast_info's previous close made a +1.5% day look like -0.4%.
    ticker = FakeTicker(
        {"last_price": 3694.6001, "previous_close": 3709.2, "currency": "USD"},
        metadata={"regularMarketPrice": 3694.6, "previousClose": 3638.8, "chartPreviousClose": 3743.7},
    )

    class Tickers:
        def __init__(self, symbols: str) -> None:
            self.tickers = {"GC=F": ticker}

    monkeypatch.setattr(yahoo_provider.yf, "Tickers", Tickers)

    quote = YahooProvider().fetch_quotes([InstrumentConfig(symbol="GC=F", type="commodity")])[0]

    assert quote.price == 3694.6
    assert quote.previous_close == 3638.8
    assert round(quote.change_percent, 2) == 1.53


# Figures Yahoo returned for SOXL on 2026-12-16, a Wednesday (times are epoch seconds, ET shown).
CLOSE_TIME = 1797454800  # 16:00
POST_TIME = 1797469197  # 19:59:57
SOXL_AFTER_HOURS = {
    "regularMarketPrice": 35.96,
    "regularMarketTime": CLOSE_TIME,
    "regularMarketPreviousClose": 30.14,
    "postMarketPrice": 36.6533,
    "postMarketTime": POST_TIME,
    "postMarketChange": 0.69330215,
    "postMarketChangePercent": 1.9279816,
    "currency": "USD",
}
OVERNIGHT = datetime(2026, 12, 17, 3, 53, tzinfo=timezone.utc)  # Wed 22:53 ET
REGULAR_HOURS = datetime(2026, 12, 16, 18, 0, tzinfo=timezone.utc)  # Wed 13:00 ET
SOXL = InstrumentConfig(symbol="SOXL", type="us", name="SOXL")


def at(monkeypatch, moment: datetime) -> None:
    monkeypatch.setattr(yahoo_provider, "_utcnow", lambda: moment)


def test_extended_hours_takes_the_post_market_print() -> None:
    fields = yahoo_provider.extended_hours_fields(SOXL_AFTER_HOURS)

    assert fields is not None
    assert fields["price"] == 36.6533
    assert fields["session"] == "post"
    assert fields["quote_time"] == datetime.fromtimestamp(POST_TIME, tz=timezone.utc)
    # Measured from the regular close, not from yesterday's close.
    assert fields["previous_close"] == 35.96
    assert round(fields["change_percent"], 2) == 1.93


def test_extended_hours_takes_whichever_of_pre_and_post_is_newer() -> None:
    next_morning = {
        **SOXL_AFTER_HOURS,
        "preMarketPrice": 37.1,
        "preMarketTime": POST_TIME + 9 * 3600,
    }

    fields = yahoo_provider.extended_hours_fields(next_morning)

    assert fields is not None
    assert (fields["price"], fields["session"]) == (37.1, "pre")
    # Yahoo sent no change for it here, so it is worked out from the regular close.
    assert round(fields["change"], 2) == 1.14
    assert round(fields["change_percent"], 2) == 3.17


def test_extended_hours_is_ignored_when_the_regular_session_is_newer() -> None:
    # The morning after: yesterday's post-market print is still in the payload.
    reopened = {**SOXL_AFTER_HOURS, "regularMarketPrice": 37.4, "regularMarketTime": POST_TIME + 50_000}

    assert yahoo_provider.extended_hours_fields(reopened) is None


def test_extended_hours_needs_a_price_and_a_time() -> None:
    regular_only = {"regularMarketPrice": 35.96, "regularMarketTime": CLOSE_TIME}
    assert yahoo_provider.extended_hours_fields(regular_only) is None
    assert yahoo_provider.extended_hours_fields({**regular_only, "postMarketPrice": 36.65}) is None
    assert yahoo_provider.extended_hours_fields({**regular_only, "postMarketTime": POST_TIME}) is None
    assert yahoo_provider.extended_hours_fields({**SOXL_AFTER_HOURS, "postMarketPrice": 0}) is None
    assert yahoo_provider.extended_hours_fields({}) is None
    assert yahoo_provider.extended_hours_fields(None) is None


def test_extended_hours_poll_returns_the_post_market_quote(monkeypatch) -> None:
    at(monkeypatch, OVERNIGHT)
    asked: list[str] = []

    def ticker(symbol: str) -> FakeTicker:
        asked.append(symbol)
        return FakeTicker({}, SOXL_AFTER_HOURS)

    monkeypatch.setattr(yahoo_provider.yf, "Ticker", ticker)

    quotes = yahoo_provider.YahooExtendedHours().fetch_quotes(
        [SOXL, InstrumentConfig(symbol="^GSPC", type="index"), InstrumentConfig(symbol="0700.HK", type="hk")]
    )

    # Only US stocks and ETFs have extended hours.
    assert asked == ["SOXL"]
    assert len(quotes) == 1
    quote = quotes[0]
    assert (quote.symbol, quote.price, quote.session, quote.source) == ("SOXL", 36.6533, "post", "yfinance")
    assert quote.quote_time == datetime.fromtimestamp(POST_TIME, tz=timezone.utc)
    assert quote.market_state == "CLOSED"
    assert quote.error is None


def test_extended_hours_poll_asks_nothing_during_the_regular_session(monkeypatch) -> None:
    at(monkeypatch, REGULAR_HOURS)

    def ticker(symbol: str) -> FakeTicker:
        raise AssertionError("no request expected while the market is open")

    monkeypatch.setattr(yahoo_provider.yf, "Ticker", ticker)

    assert yahoo_provider.YahooExtendedHours().fetch_quotes([SOXL]) == []


def test_extended_hours_poll_leaves_out_symbols_it_cannot_improve(monkeypatch) -> None:
    at(monkeypatch, OVERNIGHT)

    class Broken:
        @property
        def info(self) -> dict:
            raise RuntimeError("429 Too Many Requests")

    tickers = {
        "SOXL": FakeTicker({}, SOXL_AFTER_HOURS),
        "NVDA": Broken(),
        "AAPL": FakeTicker({}, {"regularMarketPrice": 326.57, "regularMarketTime": CLOSE_TIME}),
    }
    monkeypatch.setattr(yahoo_provider.yf, "Ticker", lambda symbol: tickers[symbol])

    quotes = yahoo_provider.YahooExtendedHours().fetch_quotes(
        [InstrumentConfig(symbol=symbol, type="us") for symbol in ("NVDA", "SOXL", "AAPL")]
    )

    # No error rows: the regular-session source's price stands for the other two.
    assert [quote.symbol for quote in quotes] == ["SOXL"]


def yahoo_only(monkeypatch, moment: datetime, info: dict) -> tuple[FakeTicker, object]:
    at(monkeypatch, moment)
    ticker = FakeTicker(
        {"last_price": 35.96, "previous_close": 30.14, "currency": "USD"},
        info,
        {"regularMarketPrice": 35.96, "previousClose": 30.14, "regularMarketTime": CLOSE_TIME},
    )

    class Tickers:
        def __init__(self, symbols: str) -> None:
            self.tickers = {"SOXL": ticker}

    monkeypatch.setattr(yahoo_provider.yf, "Tickers", Tickers)
    return ticker, YahooProvider().fetch_quotes([SOXL])[0]


def test_yahoo_only_mode_shows_the_post_market_price_after_hours(monkeypatch) -> None:
    _, quote = yahoo_only(monkeypatch, OVERNIGHT, SOXL_AFTER_HOURS)

    assert (quote.price, quote.session) == (36.6533, "post")
    assert quote.previous_close == 35.96
    assert round(quote.change_percent, 2) == 1.93
    assert quote.quote_time == datetime.fromtimestamp(POST_TIME, tz=timezone.utc)
    assert quote.currency == "USD"


def test_yahoo_only_mode_keeps_the_close_when_there_is_no_later_print(monkeypatch) -> None:
    _, quote = yahoo_only(monkeypatch, OVERNIGHT, {"regularMarketPrice": 35.96, "regularMarketTime": CLOSE_TIME})

    assert (quote.price, quote.session) == (35.96, None)
    assert round(quote.change_percent, 2) == 19.31


def test_yahoo_only_mode_makes_no_extra_request_during_the_regular_session(monkeypatch) -> None:
    ticker, quote = yahoo_only(monkeypatch, REGULAR_HOURS, SOXL_AFTER_HOURS)

    assert (quote.price, quote.session) == (35.96, None)
    assert ticker.info_reads == 0


def test_extended_hours_poll_rests_while_no_extended_session_is_running(monkeypatch) -> None:
    asked: list[str] = []
    failing = {"NVDA"}

    class Flaky:
        @property
        def info(self) -> dict:
            raise RuntimeError("429 Too Many Requests")

    def ticker(symbol: str):
        asked.append(symbol)
        return Flaky() if symbol in failing else FakeTicker({}, SOXL_AFTER_HOURS)

    monkeypatch.setattr(yahoo_provider.yf, "Ticker", ticker)
    provider = yahoo_provider.YahooExtendedHours()
    watch = [SOXL, InstrumentConfig(symbol="NVDA", type="us")]

    # 22:53 ET: post-market ended at 20:00, so the print cannot change.
    at(monkeypatch, OVERNIGHT)
    assert [quote.symbol for quote in provider.fetch_quotes(watch)] == ["SOXL"]
    assert sorted(asked) == ["NVDA", "SOXL"]

    # A minute later SOXL is left alone; NVDA failed, so it is asked again.
    failing.clear()
    asked.clear()
    at(monkeypatch, OVERNIGHT + timedelta(minutes=1))
    assert [quote.symbol for quote in provider.fetch_quotes(watch)] == ["NVDA"]
    assert asked == ["NVDA"]

    asked.clear()
    at(monkeypatch, OVERNIGHT + timedelta(minutes=2))
    assert provider.fetch_quotes(watch) == []
    assert asked == []

    # Late prints are picked up by the occasional recheck.
    at(monkeypatch, OVERNIGHT + timedelta(minutes=17))
    assert len(provider.fetch_quotes(watch)) == 2
    assert sorted(asked) == ["NVDA", "SOXL"]


def test_extended_hours_poll_asks_every_time_during_pre_and_post_market(monkeypatch) -> None:
    asked: list[str] = []

    def ticker(symbol: str) -> FakeTicker:
        asked.append(symbol)
        return FakeTicker({}, SOXL_AFTER_HOURS)

    monkeypatch.setattr(yahoo_provider.yf, "Ticker", ticker)
    provider = yahoo_provider.YahooExtendedHours()

    post_market = datetime(2026, 12, 16, 22, 0, tzinfo=timezone.utc)  # Wed 17:00 ET
    for minute in range(3):
        at(monkeypatch, post_market + timedelta(minutes=minute))
        assert len(provider.fetch_quotes([SOXL])) == 1
    assert asked == ["SOXL"] * 3

    # Pre-market the next morning: an overnight rest does not carry over.
    at(monkeypatch, OVERNIGHT)
    provider.fetch_quotes([SOXL])
    at(monkeypatch, datetime(2026, 12, 17, 9, 30, tzinfo=timezone.utc))  # Thu 04:30 ET
    asked.clear()
    provider.fetch_quotes([SOXL])
    provider.fetch_quotes([SOXL])
    assert asked == ["SOXL"] * 2

from __future__ import annotations

from datetime import datetime, timezone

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

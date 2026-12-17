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


# Rows Yahoo's quote endpoint returned on the night of 2026-12-16, a Wednesday
# (times are epoch seconds; ET shown).
CLOSE_TIME = 1797454800  # 16:00
POST_TIME = 1797469197  # 19:59:57
NIGHT_TIME = 1797480919  # 23:15:19
SOXL_PLAIN = {
    "symbol": "SOXL",
    "marketState": "POSTPOST",
    "regularMarketPrice": 35.96,
    "regularMarketTime": CLOSE_TIME,
    "regularMarketPreviousClose": 30.14,
    "postMarketPrice": 36.6533,
    "postMarketTime": POST_TIME,
    "postMarketChange": 0.69330215,
    "postMarketChangePercent": 1.9279816,
    "currency": "USD",
}
NVDA_PLAIN = {
    "symbol": "NVDA",
    "marketState": "POSTPOST",
    "regularMarketPrice": 123.28,
    "regularMarketTime": CLOSE_TIME,
    "postMarketPrice": 124.7804,
    "postMarketTime": POST_TIME,
    "postMarketChangePercent": 1.2170703,
    "currency": "USD",
}
# With overnightPrice=true the post-market fields give way to the overnight ones,
# and a symbol Yahoo does not carry overnight gets neither.
NVDA_NIGHT = {
    "symbol": "NVDA",
    "marketState": "OVERNIGHT",
    "regularMarketPrice": 123.28,
    "regularMarketTime": CLOSE_TIME,
    "overnightMarketPrice": 125.8,
    "overnightMarketTime": NIGHT_TIME,
    "overnightMarketChange": 2.5200043,
    "overnightMarketChangePercent": 2.0441306,
    "currency": "USD",
}
SOXL_NIGHT = {
    "symbol": "SOXL",
    "marketState": "OVERNIGHT",
    "regularMarketPrice": 35.96,
    "regularMarketTime": CLOSE_TIME,
    "currency": "USD",
}

POST_MARKET = datetime(2026, 12, 16, 22, 0, tzinfo=timezone.utc)  # Wed 17:00 ET
OVERNIGHT = datetime(2026, 12, 17, 4, 16, tzinfo=timezone.utc)  # Wed 23:16 ET
PRE_MARKET = datetime(2026, 12, 17, 9, 30, tzinfo=timezone.utc)  # Thu 04:30 ET
REGULAR_HOURS = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)  # Thu 13:00 ET
SATURDAY = datetime(2026, 12, 19, 15, 0, tzinfo=timezone.utc)  # Sat 10:00 ET
SOXL = InstrumentConfig(symbol="SOXL", type="us", name="SOXL")
NVDA = InstrumentConfig(symbol="NVDA", type="us", name="NVDA")


class Yahoo:
    """Stands in for the quote endpoint and records what was asked."""

    def __init__(self, monkeypatch, plain: dict | None = None, night: dict | None = None) -> None:
        self.plain = {"SOXL": SOXL_PLAIN, "NVDA": NVDA_PLAIN} if plain is None else plain
        self.night = {"SOXL": SOXL_NIGHT, "NVDA": NVDA_NIGHT} if night is None else night
        self.fail: set[bool] = set()
        self.asked: list[tuple[str, tuple[str, ...]]] = []
        monkeypatch.setattr(yahoo_provider, "_quote_rows", self.rows)

    def rows(self, symbols: list[str], *, overnight: bool) -> dict:
        self.asked.append(("night" if overnight else "plain", tuple(symbols)))
        if overnight in self.fail:
            raise RuntimeError("429 Too Many Requests")
        source = self.night if overnight else self.plain
        return {symbol: source[symbol] for symbol in symbols if symbol in source}


def at(monkeypatch, moment: datetime) -> None:
    monkeypatch.setattr(yahoo_provider, "_utcnow", lambda: moment)


def shown(quotes) -> dict[str, tuple]:
    return {quote.symbol: (quote.price, quote.session) for quote in quotes}


def test_after_hours_takes_the_post_market_print() -> None:
    fields = yahoo_provider.extended_hours_fields(SOXL_PLAIN)

    assert fields is not None
    assert fields["price"] == 36.6533
    assert fields["session"] == "post"
    assert fields["quote_time"] == datetime.fromtimestamp(POST_TIME, tz=timezone.utc)
    # Measured from the regular close, not from yesterday's close.
    assert fields["previous_close"] == 35.96
    assert round(fields["change_percent"], 2) == 1.93


def test_after_hours_takes_the_overnight_price_when_there_is_one() -> None:
    fields = yahoo_provider.extended_hours_fields({**NVDA_PLAIN, **NVDA_NIGHT})

    assert fields is not None
    assert (fields["price"], fields["session"]) == (125.8, "overnight")
    assert fields["quote_time"] == datetime.fromtimestamp(NIGHT_TIME, tz=timezone.utc)
    assert fields["previous_close"] == 123.28
    assert round(fields["change_percent"], 2) == 2.04


def test_after_hours_takes_whichever_print_is_newest() -> None:
    next_morning = {**NVDA_PLAIN, **NVDA_NIGHT, "preMarketPrice": 126.4, "preMarketTime": NIGHT_TIME + 6 * 3600}

    fields = yahoo_provider.extended_hours_fields(next_morning)

    assert fields is not None
    assert (fields["price"], fields["session"]) == (126.4, "pre")
    # Yahoo sent no change for it here, so it is worked out from the regular close.
    assert round(fields["change"], 2) == 3.12
    assert round(fields["change_percent"], 2) == 2.53


def test_after_hours_is_ignored_when_the_regular_session_is_newer() -> None:
    # The next afternoon: last night's prints are still in the payload.
    reopened = {**NVDA_PLAIN, **NVDA_NIGHT, "regularMarketPrice": 127.0, "regularMarketTime": NIGHT_TIME + 50_000}

    assert yahoo_provider.extended_hours_fields(reopened) is None


def test_after_hours_needs_a_price_and_a_time() -> None:
    regular_only = {"regularMarketPrice": 35.96, "regularMarketTime": CLOSE_TIME}
    assert yahoo_provider.extended_hours_fields(regular_only) is None
    assert yahoo_provider.extended_hours_fields({**regular_only, "postMarketPrice": 36.65}) is None
    assert yahoo_provider.extended_hours_fields({**regular_only, "overnightMarketTime": NIGHT_TIME}) is None
    assert yahoo_provider.extended_hours_fields({**SOXL_PLAIN, "postMarketPrice": 0}) is None
    assert yahoo_provider.extended_hours_fields({}) is None
    assert yahoo_provider.extended_hours_fields(None) is None


def test_overnight_session_shows_the_overnight_price_or_else_the_post_market_close(monkeypatch) -> None:
    yahoo = Yahoo(monkeypatch)
    at(monkeypatch, OVERNIGHT)

    quotes = yahoo_provider.YahooExtendedHours().fetch_quotes(
        [NVDA, SOXL, InstrumentConfig(symbol="^GSPC", type="index"), InstrumentConfig(symbol="0700.HK", type="hk")]
    )

    # NVDA trades overnight on Yahoo; SOXL does not, so its post-market close stands.
    assert shown(quotes) == {"NVDA": (125.8, "overnight"), "SOXL": (36.6533, "post")}
    by_symbol = {quote.symbol: quote for quote in quotes}
    assert by_symbol["NVDA"].market_state == "OVERNIGHT"
    assert by_symbol["SOXL"].market_state == "CLOSED"
    assert by_symbol["SOXL"].quote_time == datetime.fromtimestamp(POST_TIME, tz=timezone.utc)
    assert {quote.source for quote in quotes} == {"yfinance"}
    # One request for every US symbol, then one more for those without an overnight price.
    assert yahoo.asked == [("night", ("NVDA", "SOXL")), ("plain", ("SOXL",))]


def test_a_symbol_shows_the_same_thing_on_every_poll_and_after_a_restart(monkeypatch) -> None:
    Yahoo(monkeypatch)
    provider = yahoo_provider.YahooExtendedHours()

    seen = []
    for minute in range(4):
        at(monkeypatch, OVERNIGHT + timedelta(minutes=minute))
        seen.append(shown(provider.fetch_quotes([NVDA, SOXL])))
    # A restart is a new provider with nothing remembered.
    seen.append(shown(yahoo_provider.YahooExtendedHours().fetch_quotes([NVDA, SOXL])))

    assert seen == [{"NVDA": (125.8, "overnight"), "SOXL": (36.6533, "post")}] * 5


def test_post_market_close_is_only_rechecked_now_and_then_overnight(monkeypatch) -> None:
    yahoo = Yahoo(monkeypatch)
    provider = yahoo_provider.YahooExtendedHours()

    for seconds in (0, 10, 20, 30):
        at(monkeypatch, OVERNIGHT + timedelta(seconds=seconds))
        assert shown(provider.fetch_quotes([NVDA, SOXL]))["SOXL"] == (36.6533, "post")

    # The overnight price is asked for every time; SOXL's close cannot change, so once.
    assert yahoo.asked == [("night", ("NVDA", "SOXL")), ("plain", ("SOXL",))] + [("night", ("NVDA", "SOXL"))] * 3

    yahoo.asked.clear()
    at(monkeypatch, OVERNIGHT + timedelta(minutes=16))
    provider.fetch_quotes([NVDA, SOXL])
    assert yahoo.asked == [("night", ("NVDA", "SOXL")), ("plain", ("SOXL",))]


def test_pre_and_post_market_are_asked_every_time(monkeypatch) -> None:
    yahoo = Yahoo(monkeypatch)
    provider = yahoo_provider.YahooExtendedHours()

    for minute in range(3):
        at(monkeypatch, POST_MARKET + timedelta(minutes=minute))
        assert shown(provider.fetch_quotes([NVDA, SOXL])) == {"NVDA": (124.7804, "post"), "SOXL": (36.6533, "post")}
    assert yahoo.asked == [("plain", ("NVDA", "SOXL"))] * 3

    # Pre-market the next morning: nothing held over from the night is reused.
    at(monkeypatch, OVERNIGHT)
    provider.fetch_quotes([NVDA, SOXL])
    yahoo.asked.clear()
    for minute in range(2):
        at(monkeypatch, PRE_MARKET + timedelta(minutes=minute))
        provider.fetch_quotes([NVDA, SOXL])
    assert yahoo.asked == [("plain", ("NVDA", "SOXL"))] * 2


def test_nothing_is_asked_during_the_regular_session(monkeypatch) -> None:
    yahoo = Yahoo(monkeypatch)
    at(monkeypatch, REGULAR_HOURS)

    assert yahoo_provider.YahooExtendedHours().fetch_quotes([NVDA, SOXL]) == []
    assert yahoo.asked == []


def test_weekend_shows_the_last_print_without_asking_for_overnight_prices(monkeypatch) -> None:
    yahoo = Yahoo(monkeypatch)
    provider = yahoo_provider.YahooExtendedHours()

    for minute in range(3):
        at(monkeypatch, SATURDAY + timedelta(minutes=minute))
        assert shown(provider.fetch_quotes([NVDA, SOXL])) == {"NVDA": (124.7804, "post"), "SOXL": (36.6533, "post")}

    assert yahoo.asked == [("plain", ("NVDA", "SOXL"))]


def test_a_failed_overnight_lookup_falls_back_to_the_post_market_close(monkeypatch) -> None:
    yahoo = Yahoo(monkeypatch)
    yahoo.fail = {True}
    at(monkeypatch, OVERNIGHT)

    quotes = yahoo_provider.YahooExtendedHours().fetch_quotes([NVDA, SOXL])

    assert shown(quotes) == {"NVDA": (124.7804, "post"), "SOXL": (36.6533, "post")}


def test_symbols_yahoo_does_not_answer_for_are_left_out(monkeypatch) -> None:
    regular_only = {"symbol": "AAPL", "regularMarketPrice": 326.57, "regularMarketTime": CLOSE_TIME}
    Yahoo(monkeypatch, plain={"SOXL": SOXL_PLAIN, "AAPL": regular_only}, night={})
    at(monkeypatch, OVERNIGHT)

    quotes = yahoo_provider.YahooExtendedHours().fetch_quotes(
        [InstrumentConfig(symbol=symbol, type="us") for symbol in ("NVDA", "SOXL", "AAPL")]
    )

    # No error rows: the regular-session source's price stands for the other two.
    assert [quote.symbol for quote in quotes] == ["SOXL"]


def test_quote_endpoint_down_falls_back_to_a_lookup_per_symbol(monkeypatch) -> None:
    yahoo = Yahoo(monkeypatch)
    yahoo.fail = {True, False}
    at(monkeypatch, POST_MARKET)
    asked: list[str] = []

    class Broken:
        @property
        def info(self) -> dict:
            raise RuntimeError("no data")

    def ticker(symbol: str):
        asked.append(symbol)
        return FakeTicker({}, SOXL_PLAIN) if symbol == "SOXL" else Broken()

    monkeypatch.setattr(yahoo_provider.yf, "Ticker", ticker)

    quotes = yahoo_provider.YahooExtendedHours().fetch_quotes([NVDA, SOXL])

    assert sorted(asked) == ["NVDA", "SOXL"]
    assert shown(quotes) == {"SOXL": (36.6533, "post")}


def test_overnight_coverage_is_yes_no_or_unknown(monkeypatch) -> None:
    Yahoo(monkeypatch)
    # A symbol Yahoo does not know is left out rather than guessed at.
    assert yahoo_provider.overnight_coverage(["NVDA", "SOXL", "NOSUCH"]) == {"NVDA": True, "SOXL": False}

    # Outside the overnight session Yahoo sends no overnight fields for anything.
    Yahoo(monkeypatch, night={"NVDA": NVDA_PLAIN, "SOXL": SOXL_PLAIN})
    assert yahoo_provider.overnight_coverage(["NVDA", "SOXL"]) == {"NVDA": None, "SOXL": None}
    assert yahoo_provider.overnight_coverage([]) == {}


def yahoo_only(monkeypatch, moment: datetime, item: InstrumentConfig, price: float, previous: float):
    at(monkeypatch, moment)
    ticker = FakeTicker(
        {"last_price": price, "previous_close": previous, "currency": "USD"},
        {},
        {"regularMarketPrice": price, "previousClose": previous, "regularMarketTime": CLOSE_TIME},
    )

    class Tickers:
        def __init__(self, symbols: str) -> None:
            self.tickers = {item.symbol: ticker}

    monkeypatch.setattr(yahoo_provider.yf, "Tickers", Tickers)
    return ticker, YahooProvider().fetch_quotes([item])[0]


def test_yahoo_only_mode_shows_the_overnight_price(monkeypatch) -> None:
    Yahoo(monkeypatch)
    ticker, quote = yahoo_only(monkeypatch, OVERNIGHT, NVDA, 123.28, 119.22)

    assert (quote.price, quote.session, quote.market_state) == (125.8, "overnight", "OVERNIGHT")
    assert quote.previous_close == 123.28
    assert round(quote.change_percent, 2) == 2.04
    assert quote.currency == "USD"
    # From the one request for all symbols, not a lookup per symbol.
    assert ticker.info_reads == 0


def test_yahoo_only_mode_shows_the_post_market_close_without_overnight_trading(monkeypatch) -> None:
    Yahoo(monkeypatch)
    _, quote = yahoo_only(monkeypatch, OVERNIGHT, SOXL, 35.96, 30.14)

    assert (quote.price, quote.session, quote.market_state) == (36.6533, "post", "CLOSED")
    assert round(quote.change_percent, 2) == 1.93


def test_yahoo_only_mode_keeps_the_close_when_there_is_no_later_print(monkeypatch) -> None:
    Yahoo(monkeypatch, plain={}, night={})
    _, quote = yahoo_only(monkeypatch, OVERNIGHT, SOXL, 35.96, 30.14)

    assert (quote.price, quote.session) == (35.96, None)
    assert round(quote.change_percent, 2) == 19.31


def test_yahoo_only_mode_asks_nothing_extra_during_the_regular_session(monkeypatch) -> None:
    yahoo = Yahoo(monkeypatch)
    ticker, quote = yahoo_only(monkeypatch, REGULAR_HOURS, SOXL, 35.96, 30.14)

    assert (quote.price, quote.session) == (35.96, None)
    assert yahoo.asked == []
    assert ticker.info_reads == 0


AAPL_OPEN = {
    "symbol": "AAPL",
    "marketState": "REGULAR",
    "shortName": "Apple Inc.",
    "currency": "USD",
    "regularMarketPrice": 327.1,
    "regularMarketTime": 1797530400,  # Thu 13:00 ET
    "regularMarketPreviousClose": 326.57,
    # This morning's pre-market print is still in the payload.
    "preMarketPrice": 328.4,
    "preMarketTime": 1797517000,
}


def test_us_quotes_give_the_regular_price_during_the_session(monkeypatch) -> None:
    yahoo = Yahoo(monkeypatch, plain={"AAPL": AAPL_OPEN})
    at(monkeypatch, REGULAR_HOURS)

    quotes = yahoo_provider.YahooQuotePoll().fetch_quotes(
        [InstrumentConfig(symbol="AAPL", type="us"), InstrumentConfig(symbol="NOSUCH", type="us", name="NOSUCH")]
    )

    aapl, missing = quotes
    assert (aapl.price, aapl.session, aapl.market_state, aapl.source) == (327.1, None, "OPEN", "yfinance")
    assert aapl.previous_close == 326.57
    assert round(aapl.change_percent, 2) == 0.16
    assert aapl.quote_time == datetime.fromtimestamp(1797530400, tz=timezone.utc)
    # No name in the watchlist entry, so Yahoo's is used.
    assert (aapl.name, aapl.currency) == ("Apple Inc.", "USD")
    # An error row, so the engine can try another source for it.
    assert (missing.price, missing.error) == (None, "No data returned")
    # One request for every symbol; no overnight lookup while the market is open.
    assert yahoo.asked == [("plain", ("AAPL", "NOSUCH"))]


def test_us_quotes_give_overnight_or_post_market_after_hours(monkeypatch) -> None:
    Yahoo(monkeypatch)
    at(monkeypatch, OVERNIGHT)

    quotes = yahoo_provider.YahooQuotePoll().fetch_quotes([NVDA, SOXL])

    assert shown(quotes) == {"NVDA": (125.8, "overnight"), "SOXL": (36.6533, "post")}


def test_us_quotes_fall_back_to_the_close_when_there_is_no_later_print(monkeypatch) -> None:
    close_only = {"symbol": "SOXL", "regularMarketPrice": 35.96, "regularMarketTime": CLOSE_TIME, "regularMarketPreviousClose": 30.14}
    Yahoo(monkeypatch, plain={"SOXL": close_only}, night={})
    at(monkeypatch, OVERNIGHT)

    quote = yahoo_provider.YahooQuotePoll().fetch_quotes([SOXL])[0]

    assert (quote.price, quote.session, quote.market_state) == (35.96, None, "CLOSED")
    assert round(quote.change_percent, 2) == 19.31


# What Yahoo returned for BTC on 2026-12-17: its change (0.25%) is measured from
# 44,991.91, while its previous-close field still says 43,981.74 (which gives 2.5%).
BTC_ROW = {
    "symbol": "BTC-USD",
    "shortName": "Bitcoin USD",
    "currency": "USD",
    "regularMarketPrice": 45102.79,
    "regularMarketTime": 1797482443,
    "regularMarketPreviousClose": 43981.74,
    "regularMarketChange": 110.88,
    "regularMarketChangePercent": 0.24644187,
}
BTC = InstrumentConfig(symbol="BTC-USD", type="crypto")


def test_quote_poll_reports_yahoos_own_change_for_crypto(monkeypatch) -> None:
    yahoo = Yahoo(monkeypatch, plain={"BTC-USD": BTC_ROW})
    at(monkeypatch, OVERNIGHT)

    quote = yahoo_provider.YahooQuotePoll().fetch_quotes([BTC])[0]

    assert (quote.price, quote.session, quote.market_state) == (45102.79, None, "OPEN")
    assert round(quote.change_percent, 2) == 0.25
    # The base the change is measured from, not the stale previous-close field.
    assert round(quote.previous_close, 2) == 44991.91
    assert quote.name == "Bitcoin USD"
    assert yahoo.asked == [("plain", ("BTC-USD",))]


def test_quote_poll_works_the_change_out_only_when_yahoo_sends_none(monkeypatch) -> None:
    bare = {key: value for key, value in BTC_ROW.items() if "Change" not in key}
    Yahoo(monkeypatch, plain={"BTC-USD": bare})
    at(monkeypatch, OVERNIGHT)

    quote = yahoo_provider.YahooQuotePoll().fetch_quotes([BTC])[0]

    assert quote.previous_close == 43981.74
    assert round(quote.change_percent, 2) == 2.55


def test_quote_poll_mixes_us_and_crypto(monkeypatch) -> None:
    yahoo = Yahoo(monkeypatch, plain={"SOXL": SOXL_PLAIN, "NVDA": NVDA_PLAIN, "BTC-USD": BTC_ROW})
    provider = yahoo_provider.YahooQuotePoll()

    # Overnight: the overnight lookup is for US symbols only.
    at(monkeypatch, OVERNIGHT)
    assert shown(provider.fetch_quotes([NVDA, SOXL, BTC])) == {
        "NVDA": (125.8, "overnight"),
        "SOXL": (36.6533, "post"),
        "BTC-USD": (45102.79, None),
    }
    assert yahoo.asked == [("night", ("NVDA", "SOXL")), ("plain", ("SOXL",)), ("plain", ("BTC-USD",))]

    # A running session: one request for everything.
    yahoo.asked.clear()
    at(monkeypatch, POST_MARKET)
    provider.fetch_quotes([NVDA, SOXL, BTC])
    assert yahoo.asked == [("plain", ("NVDA", "SOXL", "BTC-USD"))]


def test_yahoo_only_mode_takes_the_crypto_change_from_the_quote_endpoint(monkeypatch) -> None:
    Yahoo(monkeypatch, plain={"BTC-USD": BTC_ROW})
    at(monkeypatch, OVERNIGHT)
    ticker = FakeTicker(
        {"last_price": 45102.79, "previous_close": 43982.33, "currency": "USD"},
        {},
        {"regularMarketPrice": 45102.79, "previousClose": 43981.74, "regularMarketTime": 1797482443},
    )

    class Tickers:
        def __init__(self, symbols: str) -> None:
            self.tickers = {"BTC-USD": ticker}

    monkeypatch.setattr(yahoo_provider.yf, "Tickers", Tickers)

    quote = YahooProvider().fetch_quotes([BTC])[0]

    assert quote.price == 45102.79
    assert round(quote.change_percent, 2) == 0.25

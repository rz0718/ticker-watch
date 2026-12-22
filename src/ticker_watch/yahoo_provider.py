import math
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

import yfinance as yf

from ticker_watch.models import InstrumentConfig, Quote
from ticker_watch.sessions import market_state, us_extended_session, us_session
from ticker_watch.symbols import SPOT_GOLD, SPOT_SILVER, default_name

MAX_WORKERS = 8

# Yahoo's quote endpoint: every symbol in one request. With overnightPrice=true it
# returns the overnight session's last trade (overnightMarket* fields) for the symbols
# Yahoo carries overnight, in place of the post-market fields.
_QUOTE_URL = "https://query1.finance.yahoo.com/v7/finance/quote"
_QUOTE_TIMEOUT_SECONDS = 10

# A pre- or post-market print cannot change once its session is over (overnight and at
# weekends), so it is looked up again only this often.
SETTLED_RECHECK_SECONDS = 900.0

# Yahoo has no spot metals; the front-month COMEX contract is the closest stand-in.
_YAHOO_SYMBOLS: dict[str, str] = {
    SPOT_GOLD: "GC=F",
    SPOT_SILVER: "SI=F",
}


def yahoo_symbol(symbol: str) -> str:
    return _YAHOO_SYMBOLS.get(symbol, symbol)


def _utcnow() -> datetime:
    # Indirection so tests can set the clock.
    return datetime.now(timezone.utc)


def wants_extended_hours(item: InstrumentConfig, now: datetime) -> bool:
    """US stocks and ETFs trade before and after the regular session; nothing else here does."""
    return item.type == "us" and us_session(now) != "OPEN"


_AFTER_HOURS_FIELDS = (("pre", "preMarket"), ("post", "postMarket"), ("overnight", "overnightMarket"))


def extended_hours_fields(info: Any) -> dict[str, Any] | None:
    """Yahoo's newest pre-market, post-market or overnight print as Quote fields.

    None when there is none, or when the regular-session price is newer. The change
    is measured from the regular close, as Yahoo shows it.
    """
    regular_price = _first_number(info, keys=("regularMarketPrice",))
    regular_time = _to_datetime(_get_value(info, "regularMarketTime"))
    best: dict[str, Any] | None = None
    for session, prefix in _AFTER_HOURS_FIELDS:
        price = _first_number(info, keys=(f"{prefix}Price",))
        stamp = _to_datetime(_get_value(info, f"{prefix}Time"))
        if price is None or price <= 0 or stamp is None:
            continue
        if regular_time is not None and stamp <= regular_time:
            continue
        if best is not None and stamp <= best["quote_time"]:
            continue
        change = _first_number(info, keys=(f"{prefix}Change",))
        if change is None and regular_price is not None:
            change = price - regular_price
        base = regular_price if regular_price is not None else (price - change if change is not None else None)
        change_percent = _first_number(info, keys=(f"{prefix}ChangePercent",))
        if change_percent is None and change is not None and base not in (None, 0):
            change_percent = (change / base) * 100
        best = {
            "price": price,
            "previous_close": base,
            "change": change,
            "change_percent": change_percent,
            "session": session,
            "quote_time": stamp,
        }
    return best


def _quote_rows(symbols: list[str], *, overnight: bool) -> dict[str, dict]:
    """One request to Yahoo's quote endpoint for all ``symbols``; rows keyed by symbol."""
    from yfinance.data import YfData  # yfinance's own session: it carries the cookie and crumb

    params = {"symbols": ",".join(symbols)}
    if overnight:
        params["overnightPrice"] = "true"
    response = YfData().get(_QUOTE_URL, params=params, timeout=_QUOTE_TIMEOUT_SECONDS)
    rows = response.json()["quoteResponse"]["result"]
    return {row["symbol"]: row for row in rows if isinstance(row, dict) and row.get("symbol")}


def _has_overnight(row: Any) -> bool:
    return _first_number(row, keys=("overnightMarketPrice",)) is not None


def overnight_coverage(symbols: Iterable[str]) -> dict[str, bool | None]:
    """Whether Yahoo has an overnight price for each US symbol.

    True when it returned one. False when it said the overnight session is on and
    returned none. None when that cannot be told right now, because another
    session is on. A symbol Yahoo did not answer for is left out.
    """
    wanted = {symbol: yahoo_symbol(symbol) for symbol in symbols}
    if not wanted:
        return {}
    rows = _quote_rows(list(wanted.values()), overnight=True)
    coverage: dict[str, bool | None] = {}
    for symbol, asked in wanted.items():
        row = rows.get(asked)
        if row is None:
            continue
        if _has_overnight(row):
            coverage[symbol] = True
        else:
            coverage[symbol] = False if row.get("marketState") == "OVERNIGHT" else None
    return coverage


class YahooProvider:
    source = "yfinance"

    def __init__(self) -> None:
        self._after_hours: YahooExtendedHours | None = None
        self._quote_poll: YahooQuotePoll | None = None

    def fetch_quotes(self, instruments: Iterable[InstrumentConfig]) -> list[Quote]:
        items = list(instruments)
        if not items:
            return []

        now = _utcnow()
        # One more request for all of these: outside the regular session, US symbols
        # get their pre-market, post-market or overnight price; crypto gets Yahoo's
        # own figure for the day's change, the one its stream reports as well.
        late: dict[str, Quote] = {}
        if any(wants_extended_hours(item, now) for item in items):
            if self._after_hours is None:
                self._after_hours = YahooExtendedHours()
            late = {quote.symbol: quote for quote in self._after_hours.fetch_quotes(items)}
        crypto = [item for item in items if item.type == "crypto"]
        if crypto:
            if self._quote_poll is None:
                self._quote_poll = YahooQuotePoll()
            late.update(
                {quote.symbol: quote for quote in self._quote_poll.fetch_quotes(crypto) if not quote.error}
            )
        symbols = " ".join(yahoo_symbol(item.symbol) for item in items)
        try:
            tickers = yf.Tickers(symbols)
        except Exception as exc:
            return [_error_quote(item, str(exc), now) for item in items]

        ticker_map = getattr(tickers, "tickers", {}) or {}

        def fetch_one(item: InstrumentConfig) -> Quote:
            try:
                ticker = ticker_map.get(yahoo_symbol(item.symbol))
                if ticker is None:
                    raise ValueError("No data returned")
                quote = self._normalize(item, ticker, now)
            except Exception as exc:
                return _error_quote(item, str(exc) or exc.__class__.__name__, now)
            return _with_extended_hours(quote, late.get(item.symbol))

        # Each symbol is its own HTTP round trip, so fetch them side by side.
        return _parallel_map(fetch_one, items)

    def _normalize(self, item: InstrumentConfig, ticker: Any, now: datetime) -> Quote:
        fast_info = _safe_attr(ticker, "fast_info")
        fast_price = _first_number(fast_info, keys=("last_price", "lastPrice"))
        fast_previous_close = _first_number(
            fast_info,
            keys=("previous_close", "previousClose", "regularMarketPreviousClose"),
        )
        currency = _first_text(fast_info, keys=("currency",))
        # Filled in by the requests fast_info just made, so this costs nothing extra.
        meta = _safe_call(ticker, "get_history_metadata") or {}

        # Yahoo's own figures come first. fast_info rebuilds the previous close from
        # hourly bars that include extended hours, which is off for US stocks and
        # COMEX contracts (it can even flip the sign of the day's change).
        price = _first_number(meta, keys=("regularMarketPrice",))
        if price is None:
            price = fast_price
        previous_close = _first_number(meta, keys=("previousClose",))
        if previous_close is None:
            previous_close = fast_previous_close

        info: Any = {}
        if price is None:
            # Slow path (one more request per symbol): only when fast_info came back empty.
            info = _safe_attr(ticker, "info") or {}
            price = _first_number(meta, info, keys=("regularMarketPrice", "currentPrice"))
            if previous_close is None:
                previous_close = _first_number(
                    info, meta, keys=("regularMarketPreviousClose", "previousClose")
                )
        if price is None:
            raise ValueError("No data returned")

        change = None
        change_percent = None
        if previous_close not in (None, 0):
            change = price - previous_close
            change_percent = (change / previous_close) * 100

        quote_time = _to_datetime(_get_value(meta, "regularMarketTime"))
        provider_name = _first_text(meta, info, keys=("shortName", "longName"))
        if item.name and item.name != item.symbol:
            name = item.name
        else:
            name = default_name(item.symbol) or provider_name or item.symbol

        return Quote(
            symbol=item.symbol,
            name=name,
            type=item.type,
            currency=currency or _first_text(meta, info, keys=("currency",)),
            price=price,
            previous_close=previous_close,
            change=change,
            change_percent=change_percent,
            market_state=_first_text(info, keys=("marketState",))
            or market_state(item.symbol, item.type, now=now, quote_time=quote_time),
            quote_time=quote_time,
            updated_at=now,
            source=self.source,
            error=None,
        )


class YahooExtendedHours:
    """The one source for US prices outside the regular session.

    For each symbol it returns Yahoo's newest print after the regular close: the
    overnight price where Yahoo carries the symbol overnight, otherwise the last
    pre- or post-market price. Yahoo decides that per symbol on every lookup, so
    nothing here guesses or remembers which symbols trade overnight.

    It asks nothing during regular hours, and leaves out a symbol it has nothing
    newer for: the regular-session source's price stands.
    """

    source = YahooProvider.source

    def __init__(self) -> None:
        # Rows fetched while no pre/post session was running, and when.
        self._settled: dict[str, tuple[datetime, dict]] = {}

    def fetch_quotes(self, instruments: Iterable[InstrumentConfig]) -> list[Quote]:
        now = _utcnow()
        session = us_extended_session(now)
        items = [item for item in instruments if item.type == "us"]
        if session == "OPEN" or not items:
            self._settled.clear()
            return []

        asked = {item.symbol: yahoo_symbol(item.symbol) for item in items}
        rows = self._rows(list(asked.values()), session, now)

        quotes: list[Quote] = []
        for item in items:
            row = rows.get(asked[item.symbol])
            fields = extended_hours_fields(row) if row else None
            if fields is None:
                continue
            quotes.append(
                Quote(
                    symbol=item.symbol,
                    # The engine keeps the name the regular-session source gave.
                    name=item.name or item.symbol,
                    type=item.type,
                    currency=_first_text(row, keys=("currency",)),
                    market_state=market_state(
                        item.symbol,
                        item.type,
                        now=now,
                        quote_time=fields["quote_time"],
                        session=fields["session"],
                    ),
                    updated_at=now,
                    source=self.source,
                    **fields,
                )
            )
        return quotes

    def _rows(self, symbols: list[str], session: str, now: datetime) -> dict[str, dict]:
        if session in ("OPEN", "PRE", "POST"):
            # A session is running: its prints move, ask every time.
            self._settled.clear()
            return self._plain_rows(symbols)

        rows: dict[str, dict] = {}
        if session == "OVERNIGHT":
            try:
                night = _quote_rows(symbols, overnight=True)
            except Exception:
                night = {}
            rows = {symbol: row for symbol, row in night.items() if _has_overnight(row)}

        # No overnight price (or the weekend): the last pre/post print stands, and it
        # cannot change until the next session, so it is only rechecked now and then.
        stale = [
            symbol for symbol in symbols if symbol not in rows and not self._is_settled(symbol, now)
        ]
        if stale:
            for symbol, row in self._plain_rows(stale).items():
                self._settled[symbol] = (now, row)
        for symbol in symbols:
            if symbol not in rows and symbol in self._settled:
                rows[symbol] = self._settled[symbol][1]
        return rows

    def _plain_rows(self, symbols: list[str]) -> dict[str, dict]:
        try:
            return _quote_rows(symbols, overnight=False)
        except Exception:
            pass

        # The quote endpoint is unavailable: ask symbol by symbol (pre/post only).
        def fetch_one(symbol: str) -> tuple[str, dict | None]:
            try:
                return symbol, dict(yf.Ticker(symbol).info or {})
            except Exception:
                return symbol, None

        return {symbol: row for symbol, row in _parallel_map(fetch_one, symbols) if row}

    def _is_settled(self, symbol: str, now: datetime) -> bool:
        held = self._settled.get(symbol)
        if held is None:
            return False
        return 0 <= (now - held[0]).total_seconds() < SETTLED_RECHECK_SECONDS


class YahooQuotePoll(YahooExtendedHours):
    """US stocks, ETFs, Tokyo stocks and crypto from Yahoo's quote endpoint: one request for all symbols.

    Each symbol gets its newest print. For a US symbol that is the regular-session
    price during the day, and after hours the overnight price where Yahoo has one,
    otherwise the last pre- or post-market price. The day's change is the figure
    Yahoo reports, which is also what its stream sends, so the two never disagree.

    A symbol Yahoo does not answer for is an error row, so the engine can fall
    back to another source for it.
    """

    def fetch_quotes(self, instruments: Iterable[InstrumentConfig]) -> list[Quote]:
        items = list(instruments)
        if not items:
            return []
        now = _utcnow()
        asked = {item.symbol: yahoo_symbol(item.symbol) for item in items}
        us = [asked[item.symbol] for item in items if item.type == "us"]
        other = [asked[item.symbol] for item in items if item.type != "us"]
        session = us_extended_session(now)
        if session in ("OPEN", "PRE", "POST") or not us:
            # No overnight lookup to make: everything fits in one request.
            self._settled.clear()
            rows = self._plain_rows(us + other)
        else:
            rows = self._rows(us, session, now)
            if other:
                rows.update(self._plain_rows(other))

        quotes: list[Quote] = []
        for item in items:
            row = rows.get(asked[item.symbol])
            fields = (extended_hours_fields(row) or _regular_fields(row)) if row else None
            if fields is None:
                quotes.append(_error_quote(item, "No data returned", now))
                continue
            if item.name and item.name != item.symbol:
                name = item.name
            else:
                name = (
                    default_name(item.symbol)
                    or _first_text(row, keys=("shortName", "longName"))
                    or item.symbol
                )
            quotes.append(
                Quote(
                    symbol=item.symbol,
                    name=name,
                    type=item.type,
                    currency=_first_text(row, keys=("currency",)),
                    market_state=market_state(
                        item.symbol,
                        item.type,
                        now=now,
                        quote_time=fields["quote_time"],
                        session=fields["session"],
                    ),
                    updated_at=now,
                    source=self.source,
                    **fields,
                )
            )
        return quotes


def _regular_fields(row: Any) -> dict[str, Any] | None:
    price = _first_number(row, keys=("regularMarketPrice",))
    if price is None or price <= 0:
        return None
    # Yahoo's own change, not one worked out from its previous-close field: for
    # crypto that field can be a day behind the figure the change is measured from.
    change = _first_number(row, keys=("regularMarketChange",))
    change_percent = _first_number(row, keys=("regularMarketChangePercent",))
    if change is not None:
        previous_close: float | None = price - change
    else:
        previous_close = _first_number(row, keys=("regularMarketPreviousClose",))
        if previous_close not in (None, 0):
            change = price - previous_close
    if change_percent is None and change is not None and previous_close not in (None, 0):
        change_percent = (change / previous_close) * 100
    return {
        "price": price,
        "previous_close": previous_close,
        "change": change,
        "change_percent": change_percent,
        "session": None,
        "quote_time": _to_datetime(_get_value(row, "regularMarketTime")),
    }


def _with_extended_hours(quote: Quote, late: Quote | None) -> Quote:
    if late is None or late.quote_time is None:
        return quote
    if quote.quote_time is not None and late.quote_time < quote.quote_time:
        return quote
    fields = ("price", "previous_close", "change", "change_percent", "session", "quote_time", "market_state")
    return quote.model_copy(update={name: getattr(late, name) for name in fields})


def _parallel_map(function: Callable[[Any], Any], items: list[Any]) -> list[Any]:
    """Run ``function`` over ``items`` on a few threads, keeping order. ``function`` must not raise."""
    results: list[Any] = [None] * len(items)
    pending = iter(enumerate(items))
    lock = threading.Lock()

    def work() -> None:
        while True:
            with lock:
                step = next(pending, None)
            if step is None:
                return
            index, item = step
            results[index] = function(item)

    threads = [
        threading.Thread(target=work, daemon=True)
        for _ in range(min(MAX_WORKERS, len(items)))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def _error_quote(item: InstrumentConfig, error: str, now: datetime) -> Quote:
    return Quote(
        symbol=item.symbol,
        name=item.name or item.symbol,
        type=item.type,
        currency=None,
        price=None,
        previous_close=None,
        change=None,
        change_percent=None,
        market_state="ERROR",
        updated_at=now,
        source=YahooProvider.source,
        error=error,
    )


def _safe_attr(source: Any, name: str) -> Any:
    try:
        return getattr(source, name)
    except Exception:
        return None


def _safe_call(source: Any, name: str) -> Any:
    try:
        return getattr(source, name)()
    except Exception:
        return None


def _first_number(*sources: Any, keys: tuple[str, ...]) -> float | None:
    for source in sources:
        for key in keys:
            value = _get_value(source, key)
            number = _coerce_number(value)
            if number is not None:
                return number
    return None


def _first_text(*sources: Any, keys: tuple[str, ...]) -> str | None:
    for source in sources:
        for key in keys:
            value = _get_value(source, key)
            if value is None:
                continue
            text = str(value).strip()
            if text:
                return text
    return None


def _get_value(source: Any, key: str) -> Any:
    if source is None:
        return None
    if isinstance(source, dict):
        return source.get(key)
    try:
        return source[key]
    except Exception:
        pass
    try:
        return getattr(source, key)
    except Exception:
        return None


def _coerce_number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _to_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        if hasattr(value, "to_pydatetime"):
            value = value.to_pydatetime()
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except Exception:
        return None

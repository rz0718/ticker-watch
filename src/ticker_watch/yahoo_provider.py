import math
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

import yfinance as yf

from ticker_watch.models import InstrumentConfig, Quote
from ticker_watch.sessions import market_state, us_session
from ticker_watch.symbols import SPOT_GOLD, SPOT_SILVER, default_name

MAX_WORKERS = 8

# Between 20:00 and 04:00 New York time, and at weekends, there is no pre- or
# post-market trading, so the last print cannot change: look again only this often.
EXTENDED_QUIET_RECHECK_SECONDS = 900.0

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


def extended_hours_fields(info: Any) -> dict[str, Any] | None:
    """Yahoo's newest pre- or post-market print as Quote fields.

    None when there is none, or when the regular-session price is newer. The change
    is measured from the regular close, as Yahoo and the stream's ticks do.
    """
    regular_price = _first_number(info, keys=("regularMarketPrice",))
    regular_time = _to_datetime(_get_value(info, "regularMarketTime"))
    best: dict[str, Any] | None = None
    for session, prefix in (("pre", "preMarket"), ("post", "postMarket")):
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


class YahooProvider:
    source = "yfinance"

    def fetch_quotes(self, instruments: Iterable[InstrumentConfig]) -> list[Quote]:
        items = list(instruments)
        if not items:
            return []

        now = _utcnow()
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
            if wants_extended_hours(item, now):
                # One more request per US symbol, only outside the regular session.
                quote = _with_extended_hours(quote, _safe_attr(ticker, "info"), now)
            return quote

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
    """US pre- and post-market prices, for symbols whose regular session comes from another source.

    Returns a quote only where Yahoo has a print newer than the regular session's,
    and asks nothing during regular hours. A symbol that fails is left out: the
    other source's price stands.
    """

    source = YahooProvider.source

    def __init__(self) -> None:
        # When each symbol was last answered while no extended session was running.
        self._settled: dict[str, datetime] = {}

    def fetch_quotes(self, instruments: Iterable[InstrumentConfig]) -> list[Quote]:
        now = _utcnow()
        quiet = us_session(now) == "CLOSED"
        if not quiet:
            self._settled.clear()
        items = [
            item
            for item in instruments
            if wants_extended_hours(item, now) and not self._is_settled(item.symbol, now)
        ]
        if not items:
            return []

        def fetch_one(item: InstrumentConfig) -> Quote | None:
            try:
                info = yf.Ticker(yahoo_symbol(item.symbol)).info or {}
                fields = extended_hours_fields(info)
                if quiet:
                    # Answered, with or without a print. A failure is retried next time.
                    self._settled[item.symbol] = now
                if fields is None:
                    return None
                return Quote(
                    symbol=item.symbol,
                    # The engine keeps the name the regular-session source gave.
                    name=item.name or item.symbol,
                    type=item.type,
                    currency=_first_text(info, keys=("currency",)),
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
            except Exception:
                return None

        return [quote for quote in _parallel_map(fetch_one, items) if quote is not None]

    def _is_settled(self, symbol: str, now: datetime) -> bool:
        checked = self._settled.get(symbol)
        if checked is None:
            return False
        return 0 <= (now - checked).total_seconds() < EXTENDED_QUIET_RECHECK_SECONDS


def _with_extended_hours(quote: Quote, info: Any, now: datetime) -> Quote:
    fields = extended_hours_fields(info or {})
    if fields is None:
        return quote
    if quote.quote_time is not None and fields["quote_time"] <= quote.quote_time:
        return quote
    state = market_state(
        quote.symbol, quote.type, now=now, quote_time=fields["quote_time"], session=fields["session"]
    )
    return quote.model_copy(update={**fields, "market_state": state})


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

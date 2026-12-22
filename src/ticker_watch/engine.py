"""Combines the quote sources into one consistent watchlist snapshot.

Routing in ``auto`` mode:

* With a Longbridge login, US and Hong Kong stocks and the Hang Seng indices are
  polled from Longbridge every ``refresh_seconds``, in every session. The sources
  below take over for a symbol Longbridge does not answer for, and are what is
  used without a login.
* Hong Kong, index and commodity symbols are polled from Tencent every
  ``refresh_seconds`` (real time, one request for all of them).
* US stocks and ETFs come from Yahoo alone. During the regular session the
  streaming socket is the feed; a poll of Yahoo's quote endpoint (one request
  for all of them) supplies the price before the first tick and for a symbol
  the stream is quiet on. Outside the regular session only that poll is used:
  it returns the overnight price where Yahoo carries the symbol overnight and
  the last pre- or post-market price otherwise, so a symbol shows the same
  thing after a restart as before it.
* Crypto comes from Coinbase's public websocket, tick by tick, for every coin
  Coinbase lists. Yahoo's stream and quote poll keep running behind it but are
  only shown for a coin Coinbase does not list, or while Coinbase has been
  silent for coinbase_stream.SERVE_SECONDS. Both measure the change from the
  price 24 hours earlier, so a handover does not move the baseline.
* Tokyo stocks come from Yahoo's quote endpoint as well, one request for all of
  them. Yahoo is about 15 minutes behind for Tokyo; Tencent's rows are older still.
* Anything a source cannot serve falls back: Tencent and the crypto and Tokyo
  quote polls to Yahoo's per-symbol poll (no more often than YAHOO_MIN_POLL_SECONDS), the
  US quote poll to Tencent.

The newest price wins, judged by the time the source stamped on it. A failed
fetch never erases a price that was already known.
"""

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

from ticker_watch.models import AppConfig, InstrumentConfig, Quote

# Yahoo rate-limits aggressive polling, and each symbol is its own request.
YAHOO_MIN_POLL_SECONDS = 30.0

# How often Yahoo's quote endpoint is polled: one request for all the symbols of a
# kind, so this can run faster than the per-symbol poll above.
YAHOO_QUOTE_POLL_SECONDS = 10.0

_TENCENT_TYPES = ("hk", "us", "index", "commodity")
_YAHOO_US_TYPES = ("us",)


def _now() -> float:
    # Indirection so tests can advance the clock.
    return time.monotonic()


class QuoteProvider(Protocol):
    source: str

    def fetch_quotes(self, instruments: list[InstrumentConfig]) -> list[Quote]:
        ...


def _make_tencent() -> QuoteProvider:
    from ticker_watch.tencent_provider import TencentProvider

    return TencentProvider()


def _make_yahoo() -> QuoteProvider:
    # Imported on first use: yfinance pulls in pandas and takes about a second to load.
    from ticker_watch.yahoo_provider import YahooProvider

    return YahooProvider()


def _make_yahoo_quotes() -> QuoteProvider:
    from ticker_watch.yahoo_provider import YahooQuotePoll

    return YahooQuotePoll()


def _make_longbridge() -> QuoteProvider:
    from ticker_watch.longbridge_provider import LongbridgeProvider

    return LongbridgeProvider()


def _make_stream(symbols: list[str], logger: logging.Logger) -> Any:
    from ticker_watch.yahoo_stream import YahooStream

    return YahooStream(symbols, logger=logger)


def _make_coinbase(symbols: list[str], logger: logging.Logger) -> Any:
    from ticker_watch.coinbase_stream import CoinbaseStream

    return CoinbaseStream(symbols, logger=logger)


def default_provider_factories() -> dict[str, Callable[[], QuoteProvider]]:
    from ticker_watch import longbridge_provider

    factories = {
        "tencent": _make_tencent,
        "yahoo": _make_yahoo,
        "yahoo_quotes": _make_yahoo_quotes,
    }
    if longbridge_provider.is_ready():
        factories["longbridge"] = _make_longbridge
    return factories


class QuoteBook:
    """Last known good quote per symbol."""

    def __init__(self) -> None:
        self._quotes: dict[str, Quote] = {}
        self._errors: dict[str, str] = {}

    def apply(self, quote: Quote) -> None:
        if quote.error or quote.price is None:
            self._errors[quote.symbol] = quote.error or "No data returned"
            return
        self._errors.pop(quote.symbol, None)

        current = self._quotes.get(quote.symbol)
        if current is None:
            self._quotes[quote.symbol] = quote
            return
        if (
            quote.quote_time is not None
            and current.quote_time is not None
            and quote.quote_time < current.quote_time
        ):
            # An older price than the one on display (say, a regular-session close
            # arriving after an overnight tick): keep the price, note it was confirmed.
            self._quotes[quote.symbol] = current.model_copy(update={"updated_at": quote.updated_at})
            return

        update: dict[str, Any] = {}
        if (
            quote.source != current.source
            and quote.quote_time is not None
            and quote.quote_time == current.quote_time
            and quote.price == current.price
        ):
            # The same print seen through a second channel (Yahoo's stream and its
            # quote poll): it is not a change of source.
            update["source"] = current.source
        if quote.currency is None and current.currency:
            update["currency"] = current.currency
        if quote.name in (None, quote.symbol) and current.name:
            update["name"] = current.name
        self._quotes[quote.symbol] = quote.model_copy(update=update) if update else quote

    def confirm(self, symbol: str, now: datetime) -> None:
        """Record that the source still stands by the price on display."""
        current = self._quotes.get(symbol)
        if current is not None:
            self._quotes[symbol] = current.model_copy(update={"updated_at": now})

    def error_for(self, symbol: str) -> str | None:
        return self._errors.get(symbol)

    def snapshot(self, watchlist: list[InstrumentConfig], now: datetime, source: str) -> list[Quote]:
        quotes: list[Quote] = []
        for item in watchlist:
            quote = self._quotes.get(item.symbol)
            if quote is None:
                quote = Quote(
                    symbol=item.symbol,
                    name=item.name or item.symbol,
                    type=item.type,
                    market_state="ERROR",
                    updated_at=now,
                    source=source,
                    error=self._errors.get(item.symbol, "No data yet"),
                )
            quotes.append(quote)
        return quotes


@dataclass
class _Route:
    name: str
    factory: Callable[[], QuoteProvider]
    interval: float
    instruments: list[InstrumentConfig]
    fallback: "_Route | None" = None
    # Tells two routes to the same source apart in the log.
    note: str = ""
    # While this route answers for a symbol, prices for it from elsewhere are not shown.
    exclusive: bool = False
    provider: QuoteProvider | None = None
    extra: dict[str, InstrumentConfig] = field(default_factory=dict)
    next_due: float = 0.0
    thread: threading.Thread | None = None
    result: list[Quote] | None = None

    def targets(self) -> list[InstrumentConfig]:
        return self.instruments + list(self.extra.values())


class QuoteEngine:
    def __init__(
        self,
        config: AppConfig,
        *,
        provider: QuoteProvider | None = None,
        factories: dict[str, Callable[[], QuoteProvider]] | None = None,
        stream_factory: Callable[[list[str], logging.Logger], Any] | None = _make_stream,
        coinbase_factory: Callable[[list[str], logging.Logger], Any] | None = _make_coinbase,
        logger: logging.Logger | None = None,
    ) -> None:
        self.config = config
        self._logger = logger or logging.getLogger("ticker_watch.engine")
        self._book = QuoteBook()
        self._items = {item.symbol: item for item in config.watchlist}
        self._stream: Any = None
        self._coinbase: Any = None
        # US symbols served by Yahoo's quote poll, in every session.
        self._yahoo_us: set[str] = set()
        self._coinbase_serving: set[str] = set()
        # Symbols whose latest Longbridge poll succeeded.
        self._longbridge_serving: set[str] = set()
        self._routes = self._plan(config, provider, factories or default_provider_factories())

        streaming = provider is None and config.stream and config.provider != "tencent"
        if streaming and stream_factory:
            from ticker_watch.yahoo_stream import STREAM_TYPES

            symbols = [item.symbol for item in config.watchlist if item.type in STREAM_TYPES]
            if symbols:
                self._stream = stream_factory(symbols, self._logger)
                self._stream.start()
        if streaming and config.provider == "auto" and coinbase_factory:
            from ticker_watch.coinbase_stream import STREAM_TYPES as COINBASE_TYPES

            symbols = [item.symbol for item in config.watchlist if item.type in COINBASE_TYPES]
            if symbols:
                self._coinbase = coinbase_factory(symbols, self._logger)
                self._coinbase.start()

    @property
    def source(self) -> str:
        names = [route.name for route in self._routes if route.targets()]
        if self._coinbase is not None:
            names.append("coinbase")
        return "+".join(dict.fromkeys(names)) or "none"

    def describe(self) -> str:
        parts = [
            f"{route.name}{route.note}[{' '.join(item.symbol for item in route.instruments)}]"
            f"@{route.interval:g}s"
            for route in self._routes
            if route.instruments
        ]
        if self._stream is not None:
            parts.append(f"stream[{' '.join(self._stream.symbols)}]")
        if self._coinbase is not None:
            parts.append(f"coinbase[{' '.join(self._coinbase.symbols)}]")
        return " ".join(parts)

    def refresh(self, wait: float = 0.0) -> list[Quote]:
        """Start any poll that is due, wait up to ``wait`` seconds, and return the watchlist."""
        started = _now()
        # Coins Coinbase answers for this cycle: Yahoo's prices for them are not shown.
        self._coinbase_serving = self._coinbase.serving() if self._coinbase is not None else set()
        for route in self._routes:
            if route.thread is None and started >= route.next_due and route.targets():
                self._launch(route, started)

        self._collect(started + wait)
        # A failed primary just queued symbols on its fallback; give it the same chance.
        for route in self._routes:
            if route.thread is None and route.extra and _now() >= route.next_due:
                self._launch(route, _now())
        self._collect(started + wait)

        now = datetime.now(timezone.utc)
        if self._stream is not None:
            from ticker_watch.yahoo_stream import tick_to_quote

            for tick in self._stream.drain():
                item = self._items.get(tick.get("id"))
                quote = tick_to_quote(item, tick, now) if item else None
                if quote is None:
                    continue
                if quote.session and quote.symbol in self._yahoo_us:
                    # After hours the poll alone decides what a US symbol shows.
                    continue
                if quote.symbol in self._coinbase_serving or quote.symbol in self._longbridge_serving:
                    continue
                self._book.apply(quote)
        if self._coinbase is not None:
            from ticker_watch.coinbase_stream import tick_to_quote as coinbase_quote

            ticked: set[str] = set()
            for tick in self._coinbase.drain():
                item = self._items.get(tick.get("product_id"))
                quote = coinbase_quote(item, tick, now) if item else None
                if quote is not None:
                    self._book.apply(quote)
                    ticked.add(quote.symbol)
            # Heartbeats keep coming while a coin does not trade: its price still stands.
            for symbol in self._coinbase_serving - ticked:
                self._book.confirm(symbol, now)
        return self._book.snapshot(self.config.watchlist, now, self.source)

    def close(self) -> None:
        for stream in (self._stream, self._coinbase):
            if stream is not None:
                stream.stop()
        self._stream = self._coinbase = None

    def _plan(
        self,
        config: AppConfig,
        provider: QuoteProvider | None,
        factories: dict[str, Callable[[], QuoteProvider]],
    ) -> list[_Route]:
        watchlist = list(config.watchlist)
        refresh = float(config.refresh_seconds)
        if provider is not None:
            name = getattr(provider, "source", "custom")
            return [_Route(name, lambda: provider, refresh, watchlist)]

        yahoo_interval = max(refresh, YAHOO_MIN_POLL_SECONDS)
        if config.provider == "yahoo":
            return [_Route("yfinance", factories["yahoo"], yahoo_interval, watchlist)]
        if config.provider == "tencent":
            return [_Route("tencent", factories["tencent"], refresh, watchlist)]

        quote_poll = factories.get("yahoo_quotes")
        longbridge_us: list[InstrumentConfig] = []
        longbridge_hk: list[InstrumentConfig] = []
        if "longbridge" in factories:
            from ticker_watch.longbridge_provider import longbridge_code

            covered = [item for item in watchlist if longbridge_code(item)]
            longbridge_us = [item for item in covered if item.type == "us"]
            longbridge_hk = [item for item in covered if item.type != "us"]
            watchlist = [item for item in watchlist if item not in covered]
        us = [item for item in watchlist if item.type in _YAHOO_US_TYPES] if quote_poll else []
        crypto = [item for item in watchlist if item.type == "crypto"] if quote_poll else []
        japan = [item for item in watchlist if item.type == "jp"] if quote_poll else []
        realtime = [item for item in watchlist if item.type in _TENCENT_TYPES and item not in us]
        rest = [
            item
            for item in watchlist
            if item.type not in _TENCENT_TYPES and item not in crypto and item not in japan
        ]
        yahoo = _Route("yfinance", factories["yahoo"], yahoo_interval, rest)
        tencent = _Route("tencent", factories["tencent"], refresh, realtime, fallback=yahoo)
        routes = [tencent, yahoo]
        us_fallback = tencent
        if quote_poll is not None:
            interval = max(refresh, YAHOO_QUOTE_POLL_SECONDS)
            if us or longbridge_us:
                us_fallback = _Route(yahoo.name, quote_poll, interval, us, fallback=tencent, note="-us")
                routes.append(us_fallback)
                self._yahoo_us = {item.symbol for item in us + longbridge_us}
            if crypto:
                routes.append(
                    _Route(yahoo.name, quote_poll, interval, crypto, fallback=yahoo, note="-crypto")
                )
            if japan:
                routes.append(_Route(yahoo.name, quote_poll, interval, japan, fallback=yahoo, note="-jp"))
        if longbridge_us or longbridge_hk:
            # Two routes because the fallbacks differ; they share one connection.
            longbridge = factories["longbridge"]()
            for items, fallback, note in (
                (longbridge_us, us_fallback, "-us"),
                (longbridge_hk, tencent, "-hk"),
            ):
                if items:
                    routes.append(
                        _Route(
                            "longbridge",
                            lambda: longbridge,
                            refresh,
                            items,
                            fallback=fallback,
                            note=note,
                            exclusive=True,
                        )
                    )
        return routes

    def _launch(self, route: _Route, now: float) -> None:
        targets = route.targets()
        route.result = None
        route.next_due = now + route.interval

        def work() -> None:
            try:
                if route.provider is None:
                    route.provider = route.factory()
                route.result = list(route.provider.fetch_quotes(targets))
            except Exception as exc:
                message = str(exc) or exc.__class__.__name__
                stamp = datetime.now(timezone.utc)
                route.result = [
                    Quote(
                        symbol=item.symbol,
                        name=item.name or item.symbol,
                        type=item.type,
                        market_state="ERROR",
                        updated_at=stamp,
                        source=route.name,
                        error=message,
                    )
                    for item in targets
                ]

        route.thread = threading.Thread(target=work, name=f"ticker-watch-{route.name}", daemon=True)
        route.thread.start()

    def _collect(self, deadline: float) -> None:
        for route in self._routes:
            thread = route.thread
            if thread is None:
                continue
            thread.join(max(0.0, deadline - _now()))
            if thread.is_alive():
                continue
            route.thread = None
            for quote in route.result or []:
                if quote.symbol in self._coinbase_serving:
                    # Coinbase has it; leave the fallback chain alone as well.
                    continue
                failed = bool(quote.error) or quote.price is None
                if route.exclusive:
                    (self._longbridge_serving.discard if failed else self._longbridge_serving.add)(quote.symbol)
                elif quote.symbol in self._longbridge_serving:
                    # A fallback poll that was still under way when Longbridge came back.
                    continue
                self._book.apply(quote)
                if route.fallback is None or quote.symbol not in self._items:
                    continue
                if failed:
                    if quote.symbol not in route.fallback.extra:
                        self._logger.info(
                            "%s: %s failed (%s), using %s",
                            quote.symbol,
                            route.name,
                            quote.error,
                            route.fallback.name,
                        )
                    route.fallback.extra[quote.symbol] = self._items[quote.symbol]
                elif route.fallback.extra.pop(quote.symbol, None) is not None:
                    self._logger.info("%s: %s recovered", quote.symbol, route.name)
                    # The fallback may have handed the symbol further down.
                    further = route.fallback.fallback
                    while further is not None:
                        further.extra.pop(quote.symbol, None)
                        further = further.fallback
            route.result = None

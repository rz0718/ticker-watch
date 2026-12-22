"""Coinbase Exchange's public websocket feed, for crypto.

The ``ticker`` channel pushes every trade on the exchange, tick by tick, and
sends the latest one as soon as a product is subscribed. No key or login is
needed. Each tick carries ``open_24h``, the price 24 hours earlier: the same
baseline Yahoo measures a coin's change from, so the percentage reads the same
whichever of the two a symbol is shown from.

The ``heartbeat`` channel ticks once a second per product even when nothing
trades, which tells a quiet market apart from a dead connection.

Symbols follow Yahoo's spelling (``BTC-USD``), which is also Coinbase's
product id. A product Coinbase does not list is left out of the
subscription's acknowledgement, and the engine keeps it on Yahoo.
"""

import json
import logging
import time
from datetime import datetime
from typing import Any, Callable

from ticker_watch.models import InstrumentConfig, Quote
from ticker_watch.sessions import market_state
from ticker_watch.yahoo_stream import YahooStream, quiet_keepalive

SOURCE = "coinbase"
STREAM_TYPES = ("crypto",)
URL = "wss://ws-feed.exchange.coinbase.com"

# How long the connection may go without a message (heartbeats included) before
# Coinbase stops serving its symbols and Yahoo takes over. Heartbeats arrive every
# second, so this only trips on a real outage, not on a reconnect.
SERVE_SECONDS = 30.0


class CoinbaseStream(YahooStream):
    """Background thread that keeps the newest Coinbase tick per symbol.

    Reconnects like YahooStream. ``serving()`` names the symbols Coinbase is
    currently answering for: those it acknowledged, while the connection is alive.
    """

    label = "coinbase stream"

    def __init__(
        self,
        symbols: list[str],
        *,
        socket_factory: Callable[[], Any] | None = None,
        stall_seconds: float = SERVE_SECONDS,
        logger: logging.Logger | None = None,
    ) -> None:
        super().__init__(
            symbols,
            socket_factory=socket_factory or _CoinbaseSocket,
            stall_seconds=stall_seconds,
            logger=logger or logging.getLogger("ticker_watch.coinbase"),
        )
        # Kept across reconnects, so a brief drop does not hand symbols to Yahoo.
        self._accepted: set[str] = set()
        # When Coinbase last sent anything. Unlike _last_message, which the reconnect
        # logic resets, only a real message moves it.
        self._last_heard: float | None = None

    def serving(self) -> set[str]:
        with self._lock:
            if self._last_heard is None or time.monotonic() - self._last_heard > SERVE_SECONDS:
                return set()
            return set(self._accepted)

    def _on_message(self, message: dict) -> None:
        if not isinstance(message, dict):
            return
        kind = message.get("type")
        with self._lock:
            self._last_message = self._last_heard = time.monotonic()
            if kind == "subscriptions":
                accepted: set[str] = set()
                for channel in message.get("channels") or []:
                    if isinstance(channel, dict) and channel.get("name") == "ticker":
                        accepted.update(channel.get("product_ids") or [])
                missing = sorted(set(self.symbols) - accepted)
                if missing:
                    self._logger.info("not listed on Coinbase, left to Yahoo: %s", " ".join(missing))
                self._accepted = accepted
            elif kind == "ticker" and message.get("product_id") and message.get("price") is not None:
                self._ticks[message["product_id"]] = message
                self._received += 1
            elif kind == "error":
                # An unlisted product is reported here; the others stay subscribed.
                self._logger.debug("coinbase: %s", message.get("reason") or message.get("message"))


def tick_to_quote(item: InstrumentConfig, tick: dict, now: datetime) -> Quote | None:
    """Turn a Coinbase ticker message into a Quote, or None when it carries no usable price."""
    price = _number(tick.get("price"))
    if price is None or price <= 0:
        return None

    quote_time = _tick_time(tick.get("time")) or now
    open_24h = _number(tick.get("open_24h"))
    change = change_percent = None
    if open_24h:
        change = price - open_24h
        change_percent = change / open_24h * 100

    product = str(tick.get("product_id") or item.symbol)
    return Quote(
        symbol=item.symbol,
        name=item.name or item.symbol,
        type=item.type,
        currency=product.rpartition("-")[2] or None,
        price=price,
        previous_close=open_24h or None,
        change=change,
        change_percent=change_percent,
        market_state=market_state(item.symbol, item.type, now=now, quote_time=quote_time),
        quote_time=quote_time,
        updated_at=now,
        source=SOURCE,
    )


class _CoinbaseSocket:
    """The same small interface as ``yfinance.WebSocket``: subscribe, listen, close."""

    def __init__(self) -> None:
        from websockets.sync.client import connect

        quiet_keepalive()
        self._ws = connect(URL, open_timeout=10, close_timeout=2)

    def subscribe(self, symbols: list[str]) -> None:
        self._ws.send(
            json.dumps({"type": "subscribe", "product_ids": list(symbols), "channels": ["ticker", "heartbeat"]})
        )

    def listen(self, handler: Callable[[dict], None]) -> None:
        for raw in self._ws:
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            handler(message)

    def close(self) -> None:
        self._ws.close()


def _tick_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip().replace("Z", "+00:00")
    # Coinbase sends nanoseconds on REST and microseconds on the feed; Python
    # before 3.11 reads at most six fractional digits.
    head, dot, rest = text.partition(".")
    if dot:
        zone_at = next((i for i, ch in enumerate(rest) if not ch.isdigit()), len(rest))
        digits, zone = rest[:zone_at], rest[zone_at:]
        text = f"{head}.{digits[:6]}{zone}"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

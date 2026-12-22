"""Yahoo Finance's streaming socket, via ``yfinance.WebSocket``.

Pushes a tick whenever a price changes. It covers what polling cannot do
cheaply: US pre-market, post-market and overnight prints, and crypto around
the clock. Hong Kong and commodity symbols are not streamed in real time, so
they are left to the polling providers.
"""

import logging
import threading
import time
import warnings
from datetime import datetime, timezone
from typing import Any, Callable

from ticker_watch.models import InstrumentConfig, Quote
from ticker_watch.sessions import market_state, us_session

SOURCE = "yahoo-stream"
STREAM_TYPES = ("us", "crypto")

# Yahoo's MarketHoursType enum. 0 (pre-market) is the protobuf default and is
# therefore absent from decoded ticks; see tick_to_quote.
_REGULAR = 1
_SESSION_BY_MARKET_HOURS = {2: "post", 3: "post", 4: "overnight"}


class YahooStream:
    """Background thread that keeps the newest tick per symbol.

    ``drain()`` hands the ticks collected since the last call to the caller.
    The connection is rebuilt with a growing pause whenever it drops, and when
    it has been silent for ``stall_seconds``.
    """

    # Names this stream in the log, which it shares with the engine.
    label = "yahoo stream"

    def __init__(
        self,
        symbols: list[str],
        *,
        socket_factory: Callable[[], Any] | None = None,
        stall_seconds: float = 300.0,
        logger: logging.Logger | None = None,
    ) -> None:
        self.symbols = list(symbols)
        self._socket_factory = socket_factory or _default_socket
        self._stall_seconds = stall_seconds
        self._logger = logger or logging.getLogger("ticker_watch.stream")
        self._lock = threading.Lock()
        self._ticks: dict[str, dict] = {}
        self._socket: Any = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_message = time.monotonic()
        self._received = 0

    def start(self) -> None:
        if self._thread is not None or not self.symbols:
            return
        self._thread = threading.Thread(target=self._run, name=f"ticker-watch-{self.label.replace(' ', '-')}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._close_socket()

    def drain(self) -> list[dict]:
        with self._lock:
            ticks = list(self._ticks.values())
            self._ticks.clear()
            silent_for = time.monotonic() - self._last_message
        if silent_for > self._stall_seconds:
            # Closing the socket makes listen() return, which triggers a reconnect.
            self._logger.info("%s silent for %.0fs, reconnecting", self.label, silent_for)
            with self._lock:
                self._last_message = time.monotonic()
            self._close_socket()
        return ticks

    def _run(self) -> None:
        pause = 2.0
        while not self._stop.is_set():
            received_before = self._received
            try:
                socket = self._socket_factory()
                with self._lock:
                    self._socket = socket
                    self._last_message = time.monotonic()
                socket.subscribe(self.symbols)
                self._logger.info("%s connected for %s", self.label, " ".join(self.symbols))
                socket.listen(self._on_message)
            except Exception as exc:
                if not self._stop.is_set():
                    self._logger.warning("%s error: %s", self.label, exc)
            finally:
                self._close_socket()
            # A connection that delivered ticks was healthy: retry quickly.
            pause = 2.0 if self._received > received_before else min(pause * 2, 60.0)
            self._stop.wait(pause)

    def _on_message(self, message: dict) -> None:
        symbol = message.get("id") if isinstance(message, dict) else None
        if not symbol or message.get("price") is None:
            return
        with self._lock:
            self._ticks[symbol] = message
            self._last_message = time.monotonic()
            self._received += 1

    def _close_socket(self) -> None:
        with self._lock:
            socket, self._socket = self._socket, None
        if socket is None:
            return

        def close() -> None:
            try:
                socket.close()
            except Exception:
                pass

        # The closing handshake can take seconds on a dead connection; never make
        # the refresh loop or Ctrl-C wait for it.
        threading.Thread(target=close, name="ticker-watch-stream-close", daemon=True).start()


def tick_to_quote(item: InstrumentConfig, tick: dict, now: datetime) -> Quote | None:
    """Turn a decoded stream tick into a Quote, or None when it carries no usable price."""
    try:
        price = float(tick["price"])
    except (KeyError, TypeError, ValueError):
        return None
    if price <= 0:
        return None

    quote_time = _tick_time(tick.get("time")) or now
    change = _number(tick.get("change"))
    change_percent = _number(tick.get("change_percent"))
    previous_close = price - change if change is not None else None

    session = None
    if item.type == "us":
        market_hours = tick.get("market_hours")
        if market_hours is None:
            # Absent means the enum's zero value (pre-market); confirm with the clock
            # so a tick that merely lacks the field is not mislabelled.
            session = "pre" if us_session(quote_time) == "PRE" else None
        elif market_hours != _REGULAR:
            session = _SESSION_BY_MARKET_HOURS.get(market_hours)

    return Quote(
        symbol=item.symbol,
        name=item.name or item.symbol,
        type=item.type,
        currency=tick.get("currency") or None,
        price=price,
        previous_close=previous_close,
        change=change,
        change_percent=change_percent,
        market_state=market_state(
            item.symbol, item.type, now=now, quote_time=quote_time, session=session
        ),
        session=session,
        quote_time=quote_time,
        updated_at=now,
        source=SOURCE,
    )


def quiet_keepalive() -> None:
    """Drop the traceback websockets logs from its own thread whenever a connection goes dead.

    Laptop sleep does that several times a day, and the stream reconnects by itself.
    """
    logging.getLogger("websockets.client").addFilter(_not_keepalive)


def _not_keepalive(record: logging.LogRecord) -> bool:
    return record.msg != "keepalive ping failed"


def _default_socket() -> Any:
    import yfinance as yf

    quiet_keepalive()
    # yfinance's sync client trips a websockets deprecation notice on every send,
    # and logs a full traceback whenever the socket closes, including on purpose.
    # Drops and reconnects are reported by YahooStream itself.
    warnings.filterwarnings("ignore", category=DeprecationWarning, module=r"yfinance\..*")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    return yf.WebSocket(verbose=False)


def _tick_time(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

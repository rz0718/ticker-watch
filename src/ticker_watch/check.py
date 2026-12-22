"""Looks a symbol up before it goes on the watchlist, so a typo is caught by `add`.

The sources say "no data" both for a symbol that does not exist and when they
cannot be reached. A well-known symbol of the same type is therefore asked for
alongside: only when that one gets a price is a missing symbol called unknown.
"""

import logging
import threading
import time
import warnings
from typing import Any, Callable

from ticker_watch.engine import QuoteEngine
from ticker_watch.models import AppConfig, InstrumentConfig, Quote

# The Orca plugin gives `ticker-watch add` 20 seconds in all.
CHECK_TIMEOUT_SECONDS = 10.0
# Enough for a symbol to be handed down the longest fallback chain.
_ROUNDS = 3
_COINBASE_POLL_SECONDS = 0.2

# For an index or a commodity, one that only Yahoo has: Yahoo is asked last, so its
# answer is the one that decides.
_REFERENCES: dict[str, str] = {
    "us": "AAPL",
    "hk": "0700.HK",
    "jp": "7203.T",
    "crypto": "BTC-USD",
    "commodity": "PL=F",
    "index": "^N225",
}


def check_instruments(
    config: AppConfig,
    instruments: list[InstrumentConfig],
    *,
    timeout: float = CHECK_TIMEOUT_SECONDS,
    engine_factory: Callable[..., Any] = QuoteEngine,
) -> dict[str, Quote | None]:
    """The current quote per symbol: with an ``error`` if no source knows it, None if that cannot be told."""
    _silence_yfinance()
    groups: dict[str, list[InstrumentConfig]] = {}
    for item in instruments:
        groups.setdefault(item.type, []).append(item)
    found: dict[str, Quote | None] = {item.symbol: None for item in instruments}

    def check(items: list[InstrumentConfig]) -> None:
        try:
            found.update(_check_type(config, items, timeout, engine_factory))
        except Exception:
            pass  # No verdict.

    # An engine per type: in a shared one, one type's poll can hold up another's fallback.
    threads = [threading.Thread(target=check, args=(items,), daemon=True) for items in groups.values()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return found


def _check_type(
    config: AppConfig, items: list[InstrumentConfig], timeout: float, engine_factory: Callable[..., Any]
) -> dict[str, Quote | None]:
    deadline = time.monotonic() + timeout
    reference = _REFERENCES[items[0].type]
    watchlist = list({item.symbol: item for item in items}.values())
    if all(item.symbol != reference for item in watchlist):
        watchlist.append(InstrumentConfig(symbol=reference, type=items[0].type))

    engine = engine_factory(
        config.model_copy(update={"watchlist": watchlist}), stream_factory=None, logger=_quiet_logger()
    )
    try:
        coinbase = "coinbase" in engine.source.split("+")
        quotes: dict[str, Quote] = {}
        rounds = 0
        while True:
            quotes = {quote.symbol: quote for quote in engine.refresh(wait=max(0.0, deadline - time.monotonic()))}
            rounds += 1
            if all(quotes[item.symbol].error is None for item in items):
                break
            if time.monotonic() >= deadline:
                # Something is still under way: no verdict on what is missing.
                return {item.symbol: _priced(quotes[item.symbol]) for item in items}
            if rounds >= _ROUNDS:
                # Some coins are only on Coinbase, so its answer has to be in as well,
                # unless not even the reference has a price: that is an outage.
                if not coinbase or quotes[reference].error or quotes[reference].source == "coinbase":
                    break
                time.sleep(_COINBASE_POLL_SECONDS)
    finally:
        engine.close()

    if quotes[reference].error is None:
        return {item.symbol: quotes[item.symbol] for item in items}
    return {item.symbol: _priced(quotes[item.symbol]) for item in items}


def _priced(quote: Quote) -> Quote | None:
    return quote if quote.error is None else None


def _quiet_logger() -> logging.Logger:
    logger = logging.getLogger("ticker_watch.check")
    logger.setLevel(logging.CRITICAL)
    return logger


def _silence_yfinance() -> None:
    # It prints several lines about every symbol it does not know. Imported first,
    # because the import puts its own warnings filter in front.
    import yfinance  # noqa: F401

    warnings.filterwarnings("ignore", category=DeprecationWarning, module=r"yfinance\..*")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)

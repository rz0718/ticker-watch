from __future__ import annotations

import time
from datetime import datetime, timezone

from ticker_watch.check import check_instruments
from ticker_watch.config import resolve_instrument
from ticker_watch.models import AppConfig, Quote

CONFIG = AppConfig(watchlist=[resolve_instrument("NVDA")])


def engine_with(prices: dict[str, tuple[float, str]], *, source: str = "yfinance", delay: float = 0.0, late=None):
    """A fake QuoteEngine: ``prices`` maps symbol to (price, source); ``late`` are added from the 5th refresh."""
    made: list = []

    class FakeEngine:
        def __init__(self, config, **options) -> None:
            self.symbols = [item.symbol for item in config.watchlist]
            self.items = config.watchlist
            self.source = source
            self.refreshes = 0
            self.closed = False
            made.append(self)

        def refresh(self, wait: float) -> list[Quote]:
            self.refreshes += 1
            time.sleep(min(delay, wait))
            known = {**prices, **(late or {})} if self.refreshes >= 5 else prices
            now = datetime.now(timezone.utc)
            return [
                Quote(symbol=i.symbol, type=i.type, updated_at=now, price=known[i.symbol][0], source=known[i.symbol][1])
                if i.symbol in known
                else Quote(symbol=i.symbol, type=i.type, updated_at=now, error="No data returned")
                for i in self.items
            ]

        def close(self) -> None:
            self.closed = True

    return FakeEngine, made


def check(symbols: list[str], factory, **options):
    return check_instruments(CONFIG, [resolve_instrument(s) for s in symbols], engine_factory=factory, **options)


def test_a_missing_symbol_is_unknown_when_the_reference_answers() -> None:
    factory, made = engine_with({"AAPL": (344.9, "yfinance"), "MSFT": (512.3, "yfinance")})

    found = check(["MSFT", "6525.TESJ"], factory)

    assert found["MSFT"].price == 512.3
    assert found["6525.TESJ"].error == "No data returned"
    assert set(found) == {"MSFT", "6525.TESJ"}
    assert all(engine.closed for engine in made)


def test_nothing_is_called_unknown_during_an_outage() -> None:
    factory, _ = engine_with({})

    assert check(["ZZZZQQ", "AAPL"], factory) == {"ZZZZQQ": None, "AAPL": None}


def test_a_check_that_runs_out_of_time_gives_no_verdict() -> None:
    factory, _ = engine_with({"AAPL": (344.9, "yfinance")}, delay=0.05)

    assert check(["ZZZZQQ"], factory, timeout=0.02) == {"ZZZZQQ": None}


def test_a_coin_only_coinbase_has_is_found() -> None:
    # Yahoo answers at once and does not know SUI; Coinbase's first tick takes a moment.
    factory, _ = engine_with(
        {"BTC-USD": (44800.0, "yfinance")},
        source="yfinance+coinbase",
        late={"BTC-USD": (44801.0, "coinbase"), "SUI-USD": (0.55, "coinbase")},
    )

    found = check(["SUI-USD", "NOPEX-USD"], factory)

    assert found["SUI-USD"].price == 0.55
    assert found["NOPEX-USD"].error


def test_a_missing_coin_is_not_called_unknown_without_coinbase() -> None:
    factory, _ = engine_with({"BTC-USD": (44800.0, "yfinance")}, source="yfinance+coinbase")

    assert check(["SUI-USD"], factory, timeout=0.3) == {"SUI-USD": None}


def test_each_type_is_checked_in_its_own_engine() -> None:
    factory, made = engine_with({"AAPL": (1.0, "yfinance"), "0700.HK": (1.0, "tencent")})

    check(["ZZZZQQ", "700", "6525"], factory)

    assert sorted(sorted(engine.symbols) for engine in made) == [["0700.HK", "6525.HK"], ["AAPL", "ZZZZQQ"]]


def test_a_crashing_engine_does_not_block_adding() -> None:
    def broken(*args, **options):
        raise RuntimeError("boom")

    assert check(["MSFT"], broken) == {"MSFT": None}

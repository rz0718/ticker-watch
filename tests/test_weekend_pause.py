from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from ticker_watch import daemon
from ticker_watch.cache import read_cache
from ticker_watch.cli import app
from ticker_watch.config import add_instrument, load_config, save_config, update_settings
from ticker_watch.models import AppConfig, InstrumentConfig, Quote, QuoteCache
from ticker_watch.render import render_compact_status, render_quotes_table
from ticker_watch.sessions import weekend_start

NEW_YORK = ZoneInfo("America/New_York")
HONG_KONG = ZoneInfo("Asia/Hong_Kong")
TOKYO = ZoneInfo("Asia/Tokyo")
SECOND = timedelta(seconds=1)

# 2026-12-25 is a Friday.
US_CLOSE = datetime(2026, 12, 25, 20, 5, tzinfo=NEW_YORK)
US_OPEN = datetime(2026, 12, 27, 20, 0, tzinfo=NEW_YORK)
HK_CLOSE = datetime(2026, 12, 25, 16, 15, tzinfo=HONG_KONG)
HK_OPEN = datetime(2026, 12, 28, 9, 0, tzinfo=HONG_KONG)


@pytest.mark.parametrize(
    ("symbol", "type_", "start", "end"),
    [
        ("NVDA", "us", US_CLOSE, US_OPEN),
        ("^GSPC", "index", US_CLOSE, US_OPEN),
        ("0700.HK", "hk", HK_CLOSE, HK_OPEN),
        ("^HSI", "index", HK_CLOSE, HK_OPEN),
        (
            "6525.T",
            "jp",
            datetime(2026, 12, 25, 16, 0, tzinfo=TOKYO),
            datetime(2026, 12, 28, 9, 0, tzinfo=TOKYO),
        ),
        (
            "XAUUSD",
            "commodity",
            datetime(2026, 12, 25, 17, 5, tzinfo=NEW_YORK),
            datetime(2026, 12, 27, 17, 0, tzinfo=NEW_YORK),
        ),
        # Clocks go forward on Sunday 2026-03-08: the closure is an hour shorter.
        (
            "NVDA",
            "us",
            datetime(2026, 3, 6, 20, 5, tzinfo=NEW_YORK),
            datetime(2026, 3, 8, 20, 0, tzinfo=NEW_YORK),
        ),
    ],
)
def test_each_market_has_its_own_weekend(symbol: str, type_: str, start: datetime, end: datetime) -> None:
    def at(moment: datetime) -> datetime | None:
        return weekend_start(symbol, type_, moment.astimezone(timezone.utc))

    start_utc, end_utc = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    assert at(start_utc - SECOND) is None
    assert at(start_utc) == start
    assert at(end_utc - SECOND) == start
    assert at(end_utc) is None
    assert at(end_utc + timedelta(days=2)) is None


def test_crypto_has_no_weekend() -> None:
    assert weekend_start("BTC-USD", "crypto", US_CLOSE + timedelta(days=1)) is None


@pytest.fixture(autouse=True)
def paths(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("TICKER_WATCH_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("TICKER_WATCH_CACHE_DIR", str(tmp_path / "cache"))


class World:
    """A clock and a source, both under the test's control."""

    source = "fake"

    def __init__(self) -> None:
        self.now = US_CLOSE
        self.fetched: list[list[str]] = []
        self.failing: set[str] = set()

    def fetch_quotes(self, instruments):
        self.fetched.append([item.symbol for item in instruments])
        return [
            Quote(
                symbol=item.symbol,
                type=item.type,
                price=None if item.symbol in self.failing else 10.0,
                error="offline" if item.symbol in self.failing else None,
                market_state="OPEN",
                source=self.source,
                updated_at=self.now,
            )
            for item in instruments
        ]

    def run(self, moments: list[datetime], before=None) -> list[list[str]]:
        """One daemon cycle at each moment. Returns what each fetch asked for."""
        self.fetched = []
        self.now = moments[0]
        pending = list(moments[1:])

        def sleep(seconds: float) -> None:
            self.now = pending.pop(0)
            if before:
                before(self.now)

        daemon.run_daemon_loop(provider=self, iterations=len(moments), sleep_fn=sleep)
        return self.fetched


@pytest.fixture()
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    world = World()
    monkeypatch.setattr(daemon, "_now", lambda: world.now)
    # The engine only polls again once its own clock has moved on.
    monkeypatch.setattr("ticker_watch.engine._now", lambda: world.now.timestamp())
    monkeypatch.setattr(
        daemon,
        "build_cache",
        lambda config, quotes, source: QuoteCache(
            updated_at=world.now, refresh_seconds=config.refresh_seconds, source=source, quotes=quotes
        ),
    )
    return world


def watch(*items: tuple[str, str]) -> None:
    save_config(AppConfig(watchlist=[InstrumentConfig(symbol=symbol, type=type_) for symbol, type_ in items]))


def minutes(start: datetime, count: int) -> list[datetime]:
    return [start + timedelta(minutes=index) for index in range(count)]


def test_markets_pause_and_resume_one_by_one_while_crypto_goes_on(world) -> None:
    watch(("NVDA", "us"), ("0700.HK", "hk"), ("BTC-USD", "crypto"))
    everything = ["NVDA", "0700.HK", "BTC-USD"]

    fetched = world.run(
        [
            HK_CLOSE - timedelta(minutes=1),
            HK_CLOSE + SECOND,  # Hong Kong's last fetch
            HK_CLOSE + timedelta(hours=1),
            US_CLOSE + SECOND,  # the US's last fetch
            US_CLOSE + timedelta(hours=1),
            US_OPEN,  # Monday 09:00 in Hong Kong as well, during New York's winter time
        ]
    )

    assert fetched == [
        everything,
        everything,
        ["NVDA", "BTC-USD"],
        ["NVDA", "BTC-USD"],
        ["BTC-USD"],
        everything,
    ]
    cache = read_cache()
    assert [quote.symbol for quote in cache.quotes] == everything
    assert not any(quote.paused for quote in cache.quotes)


def test_nothing_is_fetched_when_every_market_is_shut_but_the_cache_stays_fresh(world) -> None:
    watch(("NVDA", "us"), ("0700.HK", "hk"))
    moments = minutes(US_CLOSE, 60)

    assert world.run(moments) == [["NVDA", "0700.HK"]]

    cache = read_cache()
    assert cache.updated_at == moments[-1]
    assert cache.source == "fake"
    assert [(quote.price, quote.paused, quote.market_state) for quote in cache.quotes] == [(10.0, True, "CLOSED")] * 2
    # Confirmed an hour ago, yet neither stale nor marked as lagging.
    assert render_compact_status(cache, now=cache.updated_at) == "NVDA 10.00 →- | 0700.HK 10.00 →-"
    columns = {column.header: list(column.cells) for column in render_quotes_table(cache).columns}
    assert columns["Status"] == ["PAUSED", "PAUSED"]


def test_a_daemon_started_during_the_weekend_uses_the_final_prices_in_the_cache(world) -> None:
    watch(("NVDA", "us"))
    world.run([US_CLOSE])

    assert world.run(minutes(US_CLOSE + timedelta(hours=5), 2)) == []
    assert read_cache().quotes[0].price == 10.0


def test_a_price_from_before_the_close_is_fetched_again(world) -> None:
    watch(("NVDA", "us"))
    # Asleep from Friday afternoon to Saturday.
    slept = US_CLOSE - timedelta(hours=5)
    woke = US_CLOSE + timedelta(hours=15)

    assert world.run([slept, *minutes(woke, 3)]) == [["NVDA"], ["NVDA"]]


def test_a_symbol_added_during_the_weekend_is_fetched_until_it_has_a_price(world) -> None:
    watch(("NVDA", "us"))
    world.failing = {"SOXL"}
    moments = minutes(US_CLOSE, 6)

    def before(now: datetime) -> None:
        if now == moments[2]:
            add_instrument("SOXL")
        if now == moments[4]:
            world.failing = set()

    assert world.run(moments, before) == [["NVDA"], ["SOXL"], ["SOXL"], ["SOXL"]]
    assert [quote.price for quote in read_cache().quotes] == [10.0, 10.0]


def test_the_last_price_stays_when_the_first_fetch_after_the_weekend_fails(world) -> None:
    watch(("NVDA", "us"))

    def before(now: datetime) -> None:
        world.failing = {"NVDA"}

    assert world.run([US_CLOSE, US_OPEN], before) == [["NVDA"], ["NVDA"]]
    quote = read_cache().quotes[0]
    assert (quote.price, quote.error, quote.paused) == (10.0, None, False)
    assert quote.updated_at == US_CLOSE


def test_the_pause_can_be_turned_off(world) -> None:
    watch(("NVDA", "us"))
    assert load_config().weekend_pause is True
    assert "weekend-pause=off" in CliRunner().invoke(app, ["config", "--no-weekend-pause"]).output

    assert world.run(minutes(US_CLOSE, 3)) == [["NVDA"]] * 3

    update_settings(weekend_pause=True)
    assert world.run(minutes(US_CLOSE + timedelta(hours=1), 2)) == []

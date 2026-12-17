from __future__ import annotations

from datetime import datetime, timezone

import pytest
from typer.testing import CliRunner

from ticker_watch.cache import read_cache
from ticker_watch.cli import app
from ticker_watch.config import add_instrument, default_config, init_config
from ticker_watch.daemon import get_daemon_state, is_daemon_process, run_daemon_loop, write_pid
from ticker_watch.models import Quote, QuoteCache


@pytest.fixture()
def isolated_paths(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("TICKER_WATCH_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("TICKER_WATCH_CACHE_DIR", str(tmp_path / "cache"))


def quote(symbol: str = "SOXL") -> Quote:
    now = datetime(2026, 7, 8, 10, 0, tzinfo=timezone.utc)
    return Quote(
        symbol=symbol,
        name=symbol,
        type="us",
        currency="USD",
        price=71.2,
        previous_close=69.74,
        change=1.46,
        change_percent=2.09,
        market_state="OPEN",
        updated_at=now,
    )


def test_daemon_loop_writes_latest_cache(isolated_paths) -> None:
    init_config()

    class FakeProvider:
        source = "yfinance"

        def fetch_quotes(self, instruments):
            return [quote(item.symbol) for item in instruments]

    run_daemon_loop(provider=FakeProvider(), iterations=1, sleep_fn=lambda seconds: None)

    cache = read_cache()
    assert isinstance(cache, QuoteCache)
    assert [item.symbol for item in cache.quotes] == [item.symbol for item in default_config().watchlist]
    assert all(item.error is None for item in cache.quotes)


def test_daemon_loop_writes_error_rows_when_provider_raises(isolated_paths) -> None:
    init_config()

    class RaisingProvider:
        source = "yfinance"

        def fetch_quotes(self, instruments):
            raise RuntimeError("provider failed")

    run_daemon_loop(provider=RaisingProvider(), iterations=1, sleep_fn=lambda seconds: None)

    cache = read_cache()
    assert len(cache.quotes) == len(default_config().watchlist)
    assert all(item.error == "provider failed" for item in cache.quotes)
    assert all(item.market_state == "ERROR" for item in cache.quotes)


def test_daemon_status_command_reports_stopped(isolated_paths) -> None:
    result = CliRunner().invoke(app, ["daemon", "status"])

    assert result.exit_code == 0
    assert "stopped" in result.output


def test_daemon_loop_keeps_last_price_when_a_later_fetch_fails(isolated_paths, monkeypatch) -> None:
    init_config()
    clock = [1000.0]
    monkeypatch.setattr("ticker_watch.engine._now", lambda: clock[0])

    def sleep(seconds: float) -> None:
        clock[0] += 60

    class FlakyProvider:
        source = "fake"

        def __init__(self) -> None:
            self.calls = 0

        def fetch_quotes(self, instruments):
            self.calls += 1
            if self.calls > 1:
                raise RuntimeError("network down")
            return [quote(item.symbol) for item in instruments]

    provider = FlakyProvider()
    run_daemon_loop(provider=provider, iterations=2, sleep_fn=sleep)

    cache = read_cache()
    assert provider.calls == 2
    assert all(item.price == 71.2 and item.error is None for item in cache.quotes)


def test_daemon_loop_picks_up_config_changes_without_restart(isolated_paths) -> None:
    init_config()
    seen: list[list[str]] = []

    class RecordingProvider:
        source = "fake"

        def fetch_quotes(self, instruments):
            seen.append([item.symbol for item in instruments])
            return [quote(item.symbol) for item in instruments]

    def add_between_cycles(seconds: float) -> None:
        if len(seen) == 1:
            add_instrument("SOXL")

    run_daemon_loop(provider=RecordingProvider(), iterations=2, sleep_fn=add_between_cycles)

    assert "SOXL" not in seen[0]
    assert "SOXL" in seen[1]
    assert read_cache().quotes[-1].symbol == "SOXL"


def test_recycled_pid_is_not_mistaken_for_the_daemon(isolated_paths) -> None:
    # This test process is alive but is not a ticker-watch daemon... unless pytest's
    # command line mentions the project, so check the helper on a neutral process.
    import subprocess
    import sys

    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        write_pid(sleeper.pid)

        assert is_daemon_process(sleeper.pid) is False
        assert get_daemon_state().running is False
    finally:
        sleeper.kill()
        sleeper.wait()


def test_daemon_loop_logs_a_repeating_failure_once(isolated_paths, caplog) -> None:
    # No config file: every cycle fails the same way.
    with caplog.at_level("ERROR", logger="ticker_watch.daemon"):
        run_daemon_loop(iterations=3, sleep_fn=lambda seconds: None)

    failures = [record for record in caplog.records if "daemon refresh failed" in record.getMessage()]
    assert len(failures) == 1

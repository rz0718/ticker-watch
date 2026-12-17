from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from ticker_watch.cache import CacheReadError, cache_file_path, is_stale, read_cache, write_cache
from ticker_watch.models import Quote, QuoteCache


@pytest.fixture()
def isolated_cache(monkeypatch: pytest.MonkeyPatch, tmp_path):
    cache_dir = tmp_path / "cache"
    monkeypatch.setenv("TICKER_WATCH_CACHE_DIR", str(cache_dir))
    return cache_dir


def make_cache(updated_at: datetime | None = None, refresh_seconds: int = 60) -> QuoteCache:
    now = updated_at or datetime.now(timezone.utc)
    return QuoteCache(
        updated_at=now,
        refresh_seconds=refresh_seconds,
        source="yfinance",
        quotes=[
            Quote(
                symbol="SOXL",
                name="SOXL",
                type="us",
                currency="USD",
                price=71.2,
                previous_close=69.74,
                change=1.46,
                change_percent=2.09,
                market_state="OPEN",
                updated_at=now,
            )
        ],
    )


def test_cache_write_read_round_trip(isolated_cache) -> None:
    cache = make_cache()

    path = write_cache(cache)
    loaded = read_cache()

    assert path == cache_file_path()
    assert loaded == cache


def test_cache_stale_detection(isolated_cache) -> None:
    now = datetime(2026, 7, 8, 10, 0, tzinfo=timezone.utc)
    fresh = make_cache(updated_at=now - timedelta(seconds=149))
    stale = make_cache(updated_at=now - timedelta(seconds=151))

    assert is_stale(fresh, now=now) is False
    assert is_stale(stale, now=now) is True


def test_fast_refresh_does_not_flap_stale(isolated_cache) -> None:
    now = datetime(2026, 7, 8, 10, 0, tzinfo=timezone.utc)
    slow_cycle = make_cache(updated_at=now - timedelta(seconds=20), refresh_seconds=2)
    dead_daemon = make_cache(updated_at=now - timedelta(seconds=31), refresh_seconds=2)

    assert is_stale(slow_cycle, now=now) is False
    assert is_stale(dead_daemon, now=now) is True


def test_read_cache_reports_unreadable_file(isolated_cache) -> None:
    path = cache_file_path()
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(CacheReadError):
        read_cache()


def test_cache_without_new_fields_still_loads(isolated_cache) -> None:
    # A cache written by 0.1.0 has no session/quote_time keys.
    path = write_cache(make_cache())
    text = path.read_text(encoding="utf-8")
    kept = [line for line in text.splitlines() if "quote_time" not in line and '"session"' not in line]
    path.write_text("\n".join(kept), encoding="utf-8")

    loaded = read_cache()

    assert loaded.quotes[0].quote_time is None
    assert loaded.quotes[0].session is None

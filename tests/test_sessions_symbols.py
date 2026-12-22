from __future__ import annotations

from datetime import datetime, timezone

import pytest

from ticker_watch.sessions import hk_session, jp_session, market_state, us_extended_session, us_session
from ticker_watch.symbols import compact_label, infer_instrument_type, normalize_symbol


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (utc(2026, 12, 16, 13, 0), "PRE"),  # 08:00 New York, Wednesday
        (utc(2026, 12, 16, 14, 30), "OPEN"),  # 09:30
        (utc(2026, 12, 16, 20, 59), "OPEN"),  # 15:59
        (utc(2026, 12, 16, 21, 0), "POST"),  # 16:00
        (utc(2026, 12, 17, 2, 0), "CLOSED"),  # 21:00
        (utc(2026, 12, 19, 15, 0), "CLOSED"),  # Saturday
        (utc(2026, 7, 8, 13, 30), "OPEN"),  # 09:30 during daylight saving
    ],
)
def test_us_session(moment: datetime, expected: str) -> None:
    assert us_session(moment) == expected


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (utc(2026, 12, 17, 1, 29), "CLOSED"),  # 09:29 Hong Kong
        (utc(2026, 12, 17, 1, 30), "OPEN"),
        (utc(2026, 12, 17, 4, 30), "LUNCH"),
        (utc(2026, 12, 17, 5, 0), "OPEN"),
        (utc(2026, 12, 17, 8, 5), "OPEN"),  # closing auction
        (utc(2026, 12, 17, 8, 10), "CLOSED"),
        (utc(2026, 12, 20, 2, 0), "CLOSED"),  # Sunday
    ],
)
def test_hk_session(moment: datetime, expected: str) -> None:
    assert hk_session(moment) == expected


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (utc(2026, 12, 16, 23, 59), "CLOSED"),  # Thursday 08:59 Tokyo
        (utc(2026, 12, 17, 0, 0), "OPEN"),
        (utc(2026, 12, 17, 2, 30), "LUNCH"),
        (utc(2026, 12, 17, 3, 30), "OPEN"),
        (utc(2026, 12, 17, 6, 29), "OPEN"),
        (utc(2026, 12, 17, 6, 30), "CLOSED"),
        (utc(2026, 12, 20, 1, 0), "CLOSED"),  # Sunday
    ],
)
def test_jp_session(moment: datetime, expected: str) -> None:
    assert jp_session(moment) == expected


def test_market_state_follows_tokyo_hours_for_japanese_stocks() -> None:
    now = utc(2026, 12, 17, 1, 0)  # 10:00 Tokyo; Hong Kong and New York are closed

    assert market_state("6525.T", "jp", now=now, quote_time=utc(2026, 12, 17, 0, 45)) == "OPEN"
    assert market_state("6525.T", "jp", now=now, quote_time=utc(2026, 12, 16, 6, 30)) == "CLOSED"


@pytest.mark.parametrize(
    ("symbol", "expected"),
    [("6525.T", "jp"), ("285a.t", "jp"), ("6525", "hk"), ("6525.HK", "hk"), ("AAPL", "us"), ("ABC.T", "us")],
)
def test_infer_type_by_exchange(symbol: str, expected: str) -> None:
    assert infer_instrument_type(symbol) == expected


def test_market_state_treats_open_hours_without_todays_print_as_holiday() -> None:
    now = utc(2026, 12, 25, 3, 0)  # Friday 11:00 Hong Kong, Christmas Day
    last_print = utc(2026, 12, 24, 4, 0)

    assert market_state("0700.HK", "hk", now=now, quote_time=last_print) == "CLOSED"
    assert market_state("0700.HK", "hk", now=now, quote_time=utc(2026, 12, 25, 2, 59)) == "OPEN"


def test_market_state_keeps_premarket_even_though_last_print_is_yesterday() -> None:
    now = utc(2026, 12, 17, 13, 0)  # 08:00 New York
    yesterday_close = utc(2026, 12, 16, 21, 0)

    assert market_state("NVDA", "us", now=now, quote_time=yesterday_close) == "PRE"


def test_market_state_by_asset_class() -> None:
    now = utc(2026, 12, 17, 3, 0)  # 11:00 Hong Kong, 22:00 New York

    assert market_state("BTC-USD", "crypto", now=now) == "OPEN"
    assert market_state("^HSI", "index", now=now, quote_time=now) == "OPEN"
    assert market_state("^GSPC", "index", now=now) == "CLOSED"
    assert market_state("NVDA", "us", now=now, session="overnight") == "OVERNIGHT"
    assert market_state("XAUUSD", "commodity", now=now, quote_time=utc(2026, 12, 17, 2, 58)) == "OPEN"
    assert market_state("XAUUSD", "commodity", now=now, quote_time=utc(2026, 12, 12, 22, 0)) == "CLOSED"


@pytest.mark.parametrize(
    ("typed", "type_", "expected"),
    [
        ("700", None, "0700.HK"),
        ("0005.hk", None, "0005.HK"),
        ("00700.HK", "hk", "0700.HK"),
        ("80700", "hk", "80700.HK"),
        (" nvda ", None, "NVDA"),
        ("700", "us", "700"),
        ("6525", None, "6525.HK"),
        ("6525", "jp", "6525.T"),
        ("6525.t", None, "6525.T"),
        ("285a", "jp", "285A.T"),
    ],
)
def test_normalize_symbol(typed: str, type_: str | None, expected: str) -> None:
    assert normalize_symbol(typed, type_) == expected


@pytest.mark.parametrize(
    ("symbol", "type_", "expected"),
    [
        ("BTC-USD", "crypto", "BTC"),
        ("XAUUSD", "commodity", "XAU"),
        ("GC=F", "commodity", "GC"),
        ("^HSI", "index", "HSI"),
        ("0700.HK", "hk", "0700.HK"),
        ("NVDA", "us", "NVDA"),
    ],
)
def test_compact_label(symbol: str, type_: str, expected: str) -> None:
    assert compact_label(symbol, type_) == expected


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        # New York is UTC-5 in December. 2026-12-14 is a Monday.
        (datetime(2026, 12, 14, 0, 59, tzinfo=timezone.utc), "CLOSED"),  # Sun 19:59
        (datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc), "OVERNIGHT"),  # Sun 20:00
        (datetime(2026, 12, 14, 8, 59, tzinfo=timezone.utc), "OVERNIGHT"),  # Mon 03:59
        (datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc), "PRE"),  # Mon 04:00
        (datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc), "OPEN"),  # Mon 10:00
        (datetime(2026, 12, 14, 22, 0, tzinfo=timezone.utc), "POST"),  # Mon 17:00
        (datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc), "OVERNIGHT"),  # Mon 20:00
        (datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc), "OVERNIGHT"),  # Thu 22:00
        (datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc), "OVERNIGHT"),  # Fri 03:00
        (datetime(2026, 12, 19, 1, 0, tzinfo=timezone.utc), "CLOSED"),  # Fri 20:00: no overnight into Saturday
        (datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc), "CLOSED"),  # Sat 03:00
        (datetime(2026, 12, 19, 15, 0, tzinfo=timezone.utc), "CLOSED"),  # Sat 10:00
        (datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc), "CLOSED"),  # Sun 10:00
    ],
)
def test_us_extended_session(moment: datetime, expected: str) -> None:
    assert us_extended_session(moment) == expected

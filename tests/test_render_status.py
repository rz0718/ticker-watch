from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from ticker_watch.models import Quote, QuoteCache
from ticker_watch.render import render_compact_status, render_quotes_table


def quote(
    symbol: str,
    price: float | None,
    change_percent: float | None,
    *,
    type_: str = "us",
    error: str | None = None,
    name: str | None = None,
    session: str | None = None,
    updated_at: datetime | None = None,
) -> Quote:
    now = updated_at or datetime(2026, 7, 8, 10, 0, tzinfo=timezone.utc)
    return Quote(
        symbol=symbol,
        name=name or symbol,
        session=session,
        type=type_,
        currency="USD",
        price=price,
        previous_close=100.0,
        change=None,
        change_percent=change_percent,
        market_state="OPEN" if error is None else "ERROR",
        updated_at=now,
        error=error,
    )


NOW = datetime(2026, 7, 8, 10, 0, 30, tzinfo=timezone.utc)


def cache(quotes: list[Quote], updated_at: datetime | None = None, refresh_seconds: int = 60) -> QuoteCache:
    return QuoteCache(
        updated_at=updated_at or datetime(2026, 7, 8, 10, 0, tzinfo=timezone.utc),
        refresh_seconds=refresh_seconds,
        source="yfinance",
        quotes=quotes,
    )


def test_compact_status_renders_positive_negative_zero_and_error() -> None:
    rendered = render_compact_status(
        cache(
            [
                quote("SOXL", 71.2, 2.09),
                quote("BTC-USD", 108240.0, -0.4, type_="crypto"),
                quote("SNDK", 68.55, 0.0),
                quote("BAD", None, None, error="No data returned"),
            ]
        ),
        now=NOW,
    )

    assert rendered == "SOXL 71.20 ▲2.1% | BTC 108,240 ▼0.4% | SNDK 68.55 →0.0% | BAD ERR"


def test_compact_status_prefixes_stale_cache() -> None:
    now = datetime(2026, 7, 8, 10, 5, tzinfo=timezone.utc)
    old = now - timedelta(seconds=151)

    rendered = render_compact_status(cache([quote("SOXL", 71.2, 2.09)], updated_at=old), now=now)

    assert rendered.startswith("STALE SOXL")


def test_compact_status_limits_symbols() -> None:
    rendered = render_compact_status(
        cache([quote("SOXL", 71.2, 2.09), quote("SNDK", 68.55, 0.6)]),
        max_symbols=1,
        now=NOW,
    )

    assert rendered == "SOXL 71.20 ▲2.1%"


def test_compact_status_rotates_limited_symbols() -> None:
    rendered = render_compact_status(
        cache(
            [
                quote("SOXL", 71.2, 2.09),
                quote("SNDK", 68.55, 0.6),
                quote("BTC-USD", 108240.0, -0.4, type_="crypto"),
                quote("0700.HK", 388.4, 0.8),
            ]
        ),
        max_symbols=2,
        now=datetime(1970, 1, 1, 0, 0, 10, tzinfo=timezone.utc),
        show_stale=False,
        rotate=True,
        rotate_seconds=5,
    )

    assert rendered == "BTC 108,240 ▼0.4% | 0700.HK 388.40 ▲0.8%"


def test_compact_status_rotation_wraps_to_first_symbol() -> None:
    rendered = render_compact_status(
        cache(
            [
                quote("SOXL", 71.2, 2.09),
                quote("SNDK", 68.55, 0.6),
                quote("BTC-USD", 108240.0, -0.4, type_="crypto"),
                quote("0700.HK", 388.4, 0.8),
            ]
        ),
        max_symbols=2,
        now=datetime(1970, 1, 1, 0, 0, 15, tzinfo=timezone.utc),
        show_stale=False,
        rotate=True,
        rotate_seconds=5,
    )

    assert rendered == "0700.HK 388.40 ▲0.8% | SOXL 71.20 ▲2.1%"


def test_compact_status_marquee_returns_fixed_width_slice() -> None:
    rendered = render_compact_status(
        cache([quote("SOXL", 71.2, 2.09), quote("SNDK", 68.55, 0.6)]),
        now=datetime(1970, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
        show_stale=False,
        marquee=True,
        marquee_width=24,
    )

    assert rendered == "SOXL 71.20 ▲2.1% | SNDK "
    assert len(rendered) == 24


def test_compact_status_marquee_moves_left_over_time() -> None:
    rendered = render_compact_status(
        cache([quote("SOXL", 71.2, 2.09), quote("SNDK", 68.55, 0.6)]),
        now=datetime(1970, 1, 1, 0, 0, 2, tzinfo=timezone.utc),
        show_stale=False,
        marquee=True,
        marquee_width=24,
    )

    assert rendered == "XL 71.20 ▲2.1% | SNDK 68"
    assert len(rendered) == 24


def test_compact_status_marquee_wraps_to_start() -> None:
    rendered = render_compact_status(
        cache([quote("SOXL", 71.2, 2.09)]),
        now=datetime(1970, 1, 1, 0, 0, 19, tzinfo=timezone.utc),
        show_stale=False,
        marquee=True,
        marquee_width=16,
    )

    assert rendered == "SOXL 71.20 ▲2.1%"
    assert len(rendered) == 16


def test_full_table_render_does_not_crash_on_missing_data() -> None:
    table = render_quotes_table(
        cache(
            [
                quote("SOXL", 71.2, 2.09),
                quote("BAD", None, None, error="No data returned"),
            ]
        )
    )

    assert len(table.rows) == 2


def test_compact_status_shortens_gold_and_index_labels() -> None:
    rendered = render_compact_status(
        cache(
            [
                quote("XAUUSD", 3672.22, 0.39, type_="commodity"),
                quote("GC=F", 3692.66, 1.48, type_="commodity"),
                quote("^HSI", 21867.35, -0.41, type_="index"),
            ]
        ),
        now=NOW,
    )

    assert rendered == "XAU 3,672.22 ▲0.4% | GC 3,692.66 ▲1.5% | HSI 21,867 ▼0.4%"


def test_compact_status_tags_prices_from_outside_regular_hours() -> None:
    rendered = render_compact_status(
        cache(
            [
                quote("NVDA", 125.98, 2.19, session="overnight"),
                quote("AAPL", 326.1, -0.1, session="pre"),
                quote("TSLA", 369.06, 1.5, session="post"),
            ]
        ),
        now=NOW,
    )

    assert rendered == "NVDA 125.98 ▲2.2% ovn | AAPL 326.10 ▼0.1% pre | TSLA 369.06 ▲1.5% post"


def test_compact_status_can_show_names_instead_of_codes() -> None:
    rendered = render_compact_status(
        cache([quote("0700.HK", 340.2, -0.64, type_="hk", name="Tencent"), quote("SOXL", 35.96, 19.3)]),
        now=NOW,
        names=True,
    )

    assert rendered == "Tencent 340.20 ▼0.6% | SOXL 35.96 ▲19.3%"


def test_compact_status_flags_a_quote_that_stopped_updating() -> None:
    refreshed = datetime(2026, 7, 8, 10, 0, tzinfo=timezone.utc)
    rendered = render_compact_status(
        cache(
            [
                quote("SOXL", 71.2, 2.09, updated_at=refreshed),
                quote("0700.HK", 340.2, -0.64, type_="hk", updated_at=refreshed - timedelta(seconds=91)),
                quote("NVDA", 123.28, 3.41, updated_at=refreshed - timedelta(seconds=89)),
            ],
            updated_at=refreshed,
            refresh_seconds=5,
        ),
        now=NOW,
    )

    assert rendered == "SOXL 71.20 ▲2.1% | 0700.HK 340.20? ▼0.6% | NVDA 123.28 ▲3.4%"


def test_compact_status_formats_small_prices() -> None:
    rendered = render_compact_status(
        cache([quote("0500.HK", 0.345, 1.47, type_="hk"), quote("SHIB-USD", 0.00001234, -2.0, type_="crypto")]),
        now=NOW,
    )

    assert rendered == "0500.HK 0.345 ▲1.5% | SHIB 1.234e-05 ▼2.0%"


def test_tmux_format_colours_each_quote() -> None:
    rendered = render_compact_status(
        cache(
            [
                quote("SOXL", 71.2, 2.09),
                quote("SNDK", 68.55, -0.6),
                quote("BAD", None, None, error="No data returned"),
            ]
        ),
        now=NOW,
        fmt="tmux",
    )

    assert rendered == (
        "#[fg=green]SOXL 71.20 ▲2.1%#[default] | "
        "#[fg=red]SNDK 68.55 ▼0.6%#[default] | "
        "#[fg=yellow]BAD ERR#[default]"
    )


def test_ansi_marquee_keeps_colours_and_visible_width() -> None:
    rendered = render_compact_status(
        cache([quote("SOXL", 71.2, 2.09), quote("SNDK", 68.55, -0.6)]),
        now=datetime(1970, 1, 1, 0, 0, 2, tzinfo=timezone.utc),
        show_stale=False,
        marquee=True,
        marquee_width=24,
        fmt="ansi",
    )

    assert rendered == "\x1b[32mXL 71.20 ▲2.1%\x1b[0m | \x1b[31mSNDK 68\x1b[0m"
    visible = rendered.replace("\x1b[32m", "").replace("\x1b[31m", "").replace("\x1b[0m", "")
    assert visible == "XL 71.20 ▲2.1% | SNDK 68"


def test_hud_format_wraps_plain_text_in_json_label() -> None:
    rendered = render_compact_status(cache([quote("SOXL", 71.2, 2.09)]), now=NOW, fmt="hud")

    assert json.loads(rendered) == {"label": "SOXL 71.20 ▲2.1%"}


def test_full_table_shows_session_source_and_lag() -> None:
    refreshed = datetime(2026, 7, 8, 10, 0, tzinfo=timezone.utc)
    table = render_quotes_table(
        cache(
            [
                quote("NVDA", 125.98, 2.19, session="overnight", updated_at=refreshed),
                quote("0700.HK", 340.2, -0.64, type_="hk", updated_at=refreshed - timedelta(hours=1)),
            ],
            updated_at=refreshed,
        )
    )
    columns = {column.header: list(column.cells) for column in table.columns}

    assert columns["Status"] == ["OK", "LAG"]
    assert "ovn" in columns["Market State"][0]
    assert columns["Source"] == ["yfinance", "yfinance"]

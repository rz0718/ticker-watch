import json
from datetime import datetime, timezone
from typing import Any

from ticker_watch.cache import is_stale
from ticker_watch.models import Quote, QuoteCache
from ticker_watch.symbols import compact_label

STATUS_FORMATS: tuple[str, ...] = ("plain", "ansi", "tmux", "hud", "json")

# A quote not confirmed for this long, while the rest of the cache keeps
# moving, is shown with a trailing "?".
LAG_MIN_SECONDS = 90.0
LAG_REFRESH_MULTIPLE = 6

_SESSION_TAGS = {"pre": "pre", "post": "post", "overnight": "ovn"}

_ANSI = {"up": "\x1b[32m", "down": "\x1b[31m", "warn": "\x1b[33m", "dim": "\x1b[2m"}
_ANSI_RESET = "\x1b[0m"
_TMUX = {"up": "#[fg=green]", "down": "#[fg=red]", "warn": "#[fg=yellow]", "dim": "#[dim]"}
_TMUX_RESET = "#[default]"

# (text, style) pairs; style is a key of _ANSI/_TMUX or None.
Segment = tuple[str, str | None]


def render_compact_status(
    cache: QuoteCache,
    *,
    max_symbols: int | None = None,
    now: datetime | None = None,
    show_stale: bool = True,
    rotate: bool = False,
    rotate_seconds: int = 5,
    marquee: bool = False,
    marquee_width: int = 90,
    marquee_step: int = 1,
    fmt: str = "plain",
    names: bool = False,
) -> str:
    quotes = _select_compact_quotes(
        cache.quotes,
        max_symbols=max_symbols,
        rotate=rotate,
        rotate_seconds=rotate_seconds,
        now=now,
    )
    segments: list[Segment] = []
    if show_stale and is_stale(cache, now=now):
        segments.append(("STALE", "warn"))
        segments.append((" ", None))
    for index, quote in enumerate(quotes):
        if index:
            segments.append((" | ", None))
        segments.append(_compact_segment(quote, cache, names=names))

    if marquee:
        segments = _marquee(segments, width=marquee_width, step=marquee_step, now=now)
    return _emit(segments, fmt)


def render_quotes_table(cache: QuoteCache) -> Any:
    from rich.table import Table

    table = Table(
        title=f"Ticker Watch    Last refresh: {_format_datetime(cache.updated_at, seconds=True)}"
        f"    Source: {cache.source}",
        show_lines=False,
    )
    table.add_column("Symbol", no_wrap=True)
    table.add_column("Name")
    table.add_column("Type", no_wrap=True)
    table.add_column("Price", justify="right")
    table.add_column("Change", justify="right")
    table.add_column("Change %", justify="right")
    table.add_column("Currency", no_wrap=True)
    table.add_column("Market State", no_wrap=True)
    table.add_column("Quote Time", no_wrap=True)
    table.add_column("Source", no_wrap=True)
    table.add_column("Status", no_wrap=True)

    for quote in cache.quotes:
        style = _quote_style(quote)
        state = quote.market_state or "-"
        if quote.session and quote.session.upper() != state:
            state = f"{state} ({_SESSION_TAGS.get(quote.session, quote.session)})"
        if quote.error:
            status = "ERR"
        elif quote.paused:
            status = "PAUSED"
        elif _is_lagging(quote, cache):
            status = "LAG"
        else:
            status = "OK"
        table.add_row(
            quote.symbol,
            quote.name or quote.symbol,
            quote.type,
            format_price(quote.price),
            _format_change(quote.change),
            _format_percent(quote.change_percent, signed=True),
            quote.currency or "-",
            state,
            _format_datetime(quote.quote_time or quote.updated_at, time_only=True, seconds=True),
            quote.source,
            status,
            style=style,
        )
    return table


def _select_compact_quotes(
    quotes: list[Quote],
    *,
    max_symbols: int | None,
    rotate: bool,
    rotate_seconds: int,
    now: datetime | None,
) -> list[Quote]:
    if max_symbols is None or max_symbols >= len(quotes):
        return quotes
    if not rotate:
        return quotes[:max_symbols]

    bucket_seconds = max(1, rotate_seconds)
    rotation_now = now or datetime.now().astimezone()
    start = int(rotation_now.timestamp() // bucket_seconds) % len(quotes)
    return [quotes[(start + index) % len(quotes)] for index in range(max_symbols)]


def _marquee(segments: list[Segment], *, width: int, step: int, now: datetime | None) -> list[Segment]:
    # One (character, style) cell per column, so the window can cut through a
    # quote without losing its colour.
    cells = [(char, style) for text, style in segments for char in text]
    if not cells:
        return []

    resolved_width = max(1, width)
    resolved_step = max(1, step)
    marquee_now = now or datetime.now().astimezone()
    tape = cells + [(" ", None)] * 3
    offset = (int(marquee_now.timestamp()) * resolved_step) % len(tape)
    window = [tape[(offset + index) % len(tape)] for index in range(resolved_width)]

    merged: list[Segment] = []
    for char, style in window:
        if merged and merged[-1][1] == style:
            merged[-1] = (merged[-1][0] + char, style)
        else:
            merged.append((char, style))
    return merged


def _emit(segments: list[Segment], fmt: str) -> str:
    if fmt == "ansi":
        return "".join(
            f"{_ANSI[style]}{text}{_ANSI_RESET}" if style else text for text, style in segments
        )
    if fmt == "tmux":
        return "".join(
            f"{_TMUX[style]}{_tmux_escape(text)}{_TMUX_RESET}" if style else _tmux_escape(text)
            for text, style in segments
        )
    plain = "".join(text for text, _ in segments)
    if fmt == "hud":
        # claude-hud's --extra-cmd contract: a JSON object with a "label" string.
        return json.dumps({"label": plain}, ensure_ascii=False)
    return plain


def _tmux_escape(text: str) -> str:
    return text.replace("#", "##")


def _compact_segment(quote: Quote, cache: QuoteCache, *, names: bool) -> Segment:
    if names and quote.name and quote.name != quote.symbol:
        label = quote.name
    else:
        label = compact_label(quote.symbol, quote.type)
    if quote.error or quote.price is None:
        return (f"{label} ERR", "warn")

    price = format_price(quote.price)
    if _is_lagging(quote, cache):
        price += "?"
    tag = _SESSION_TAGS.get(quote.session or "")
    suffix = f" {tag}" if tag else ""
    if quote.change_percent is None:
        return (f"{label} {price} →-{suffix}", "dim")

    if quote.change_percent > 0:
        arrow, style = "▲", "up"
    elif quote.change_percent < 0:
        arrow, style = "▼", "down"
    else:
        arrow, style = "→", None
    return (f"{label} {price} {arrow}{abs(quote.change_percent):.1f}%{suffix}", style)


def _is_lagging(quote: Quote, cache: QuoteCache) -> bool:
    if quote.error or quote.paused:
        return False
    threshold = max(LAG_MIN_SECONDS, cache.refresh_seconds * LAG_REFRESH_MULTIPLE)
    return (_aware(cache.updated_at) - _aware(quote.updated_at)).total_seconds() > threshold


def format_price(value: float | None) -> str:
    if value is None:
        return "-"
    magnitude = abs(value)
    if magnitude >= 10000:
        return f"{value:,.0f}"
    if magnitude >= 1 or magnitude == 0:
        return f"{value:,.2f}"
    if magnitude >= 0.01:
        # Sub-dollar Hong Kong shares tick in 0.001.
        return f"{value:.3f}"
    return f"{value:.4g}"


def _format_change(value: float | None) -> str:
    if value is None:
        return "-"
    if 0 < abs(value) < 1:
        return f"{value:+,.3f}"
    return f"{value:+,.2f}"


def _format_percent(value: float | None, *, signed: bool = False) -> str:
    if value is None:
        return "-"
    sign = "+" if signed and value > 0 else ""
    return f"{sign}{value:.2f}%"


def _format_datetime(value: datetime, *, time_only: bool = False, seconds: bool = False) -> str:
    local = _aware(value).astimezone()
    clock = "%H:%M:%S" if seconds else "%H:%M"
    if time_only:
        # A price from another day (closed market) shows its date instead of a misleading time.
        if local.date() != datetime.now().astimezone().date():
            return local.strftime("%b %d %H:%M")
        return local.strftime(clock)
    return local.strftime(f"%Y-%m-%d {clock}")


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _quote_style(quote: Quote) -> str | None:
    if quote.error:
        return "yellow"
    if quote.change_percent is None:
        return "dim"
    if quote.change_percent > 0:
        return "green"
    if quote.change_percent < 0:
        return "red"
    return None

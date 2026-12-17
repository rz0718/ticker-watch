"""Clock-based market sessions.

None of the sources give a trustworthy "is the market open" flag for every
asset class, so the state is derived from exchange hours. Holidays are caught
by comparing the quote's own date with today's date on the exchange.
"""

from datetime import datetime, time, timedelta, timezone

from ticker_watch.symbols import market_of

try:
    from zoneinfo import ZoneInfo

    NEW_YORK = ZoneInfo("America/New_York")
    HONG_KONG = ZoneInfo("Asia/Hong_Kong")
except Exception:  # pragma: no cover - only without a tz database
    NEW_YORK = None
    HONG_KONG = None

_COMMODITY_QUIET = timedelta(minutes=30)


def us_session(moment: datetime) -> str:
    """``PRE``, ``OPEN``, ``POST`` or ``CLOSED`` for US equities at ``moment`` (holidays ignored)."""
    if NEW_YORK is None:
        return "CLOSED"
    local = _aware(moment).astimezone(NEW_YORK)
    if local.weekday() >= 5:
        return "CLOSED"
    clock = local.time()
    if time(4, 0) <= clock < time(9, 30):
        return "PRE"
    if time(9, 30) <= clock < time(16, 0):
        return "OPEN"
    if time(16, 0) <= clock < time(20, 0):
        return "POST"
    return "CLOSED"


def hk_session(moment: datetime) -> str:
    """``OPEN``, ``LUNCH`` or ``CLOSED`` for the Hong Kong exchange (holidays ignored)."""
    if HONG_KONG is None:
        return "CLOSED"
    local = _aware(moment).astimezone(HONG_KONG)
    if local.weekday() >= 5:
        return "CLOSED"
    clock = local.time()
    if time(9, 30) <= clock < time(12, 0):
        return "OPEN"
    if time(12, 0) <= clock < time(13, 0):
        return "LUNCH"
    # The closing auction runs a few minutes past 16:00.
    if time(13, 0) <= clock < time(16, 10):
        return "OPEN"
    return "CLOSED"


def market_state(
    symbol: str,
    instrument_type: str,
    *,
    now: datetime,
    quote_time: datetime | None = None,
    session: str | None = None,
) -> str | None:
    market = market_of(symbol, instrument_type)
    if market == "crypto":
        return "OPEN"
    if session == "overnight":
        return "OVERNIGHT"
    if market == "commodity":
        if quote_time is None:
            return None
        return "OPEN" if _aware(now) - _aware(quote_time) <= _COMMODITY_QUIET else "CLOSED"
    if market == "hk":
        state, zone = hk_session(now), HONG_KONG
    elif market == "us":
        state, zone = us_session(now), NEW_YORK
    else:
        return None
    if state == "OPEN" and quote_time is not None and zone is not None:
        # Exchange hours say open but the last print is from another day: a holiday.
        if _aware(quote_time).astimezone(zone).date() != _aware(now).astimezone(zone).date():
            return "CLOSED"
    return state


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value

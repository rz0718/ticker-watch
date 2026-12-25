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
    TOKYO = ZoneInfo("Asia/Tokyo")
except Exception:  # pragma: no cover - only without a tz database
    NEW_YORK = None
    HONG_KONG = None
    TOKYO = None

_COMMODITY_QUIET = timedelta(minutes=30)

# When each market shuts on Friday, and when it is back: (days after that Friday, time), all
# in the market's own zone. The Friday times leave room for the last prints to arrive.
_WEEKENDS = {
    # The post-market session ends at 20:00; the overnight one starts at 20:00 on Sunday.
    "us": (NEW_YORK, time(20, 5), (2, time(20, 0))),
    # Up to the pre-opening auction.
    "hk": (HONG_KONG, time(16, 15), (3, time(9, 0))),
    # Closes at 15:30, on a feed up to 20 minutes behind.
    "jp": (TOKYO, time(16, 0), (3, time(9, 0))),
    # COMEX closes at 17:00 and is back at 18:00 on Sunday, spot dealers up to an hour earlier.
    "commodity": (NEW_YORK, time(17, 5), (2, time(17, 0))),
}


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


def us_extended_session(moment: datetime) -> str:
    """Like us_session, but tells the overnight session (20:00 to 04:00, Sunday night to
    Friday morning) from the weekend: ``PRE``, ``OPEN``, ``POST``, ``OVERNIGHT`` or ``CLOSED``."""
    state = us_session(moment)
    if state != "CLOSED" or NEW_YORK is None:
        return state
    local = _aware(moment).astimezone(NEW_YORK)
    day, clock = local.weekday(), local.time()
    if clock >= time(20, 0):
        # Monday to Thursday evenings, and Sunday evening (weekday 6).
        return "OVERNIGHT" if day in (0, 1, 2, 3, 6) else "CLOSED"
    if clock < time(4, 0):
        return "OVERNIGHT" if day <= 4 else "CLOSED"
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


def jp_session(moment: datetime) -> str:
    """``OPEN``, ``LUNCH`` or ``CLOSED`` for the Tokyo exchange (holidays ignored)."""
    if TOKYO is None:
        return "CLOSED"
    local = _aware(moment).astimezone(TOKYO)
    if local.weekday() >= 5:
        return "CLOSED"
    clock = local.time()
    if time(9, 0) <= clock < time(11, 30):
        return "OPEN"
    if time(11, 30) <= clock < time(12, 30):
        return "LUNCH"
    if time(12, 30) <= clock < time(15, 30):
        return "OPEN"
    return "CLOSED"


def weekend_start(symbol: str, instrument_type: str, now: datetime) -> datetime | None:
    """When the weekend closure ``now`` falls in began, or None while the market may trade.

    Always None for crypto, which has no weekend.
    """
    zone, closes, (days, reopens) = _WEEKENDS.get(market_of(symbol, instrument_type), (None, None, (0, None)))
    if zone is None:
        return None
    local = _aware(now).astimezone(zone)
    friday = local.date() - timedelta(days=(local.weekday() - 4) % 7)
    start = datetime.combine(friday, closes, zone)
    end = datetime.combine(friday + timedelta(days=days), reopens, zone)
    return start if start <= local < end else None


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
    elif market == "jp":
        state, zone = jp_session(now), TOKYO
    elif market == "us":
        state, zone = us_session(now), NEW_YORK
    else:
        return None
    if state == "OPEN" and quote_time is not None and zone is not None:
        # Exchange hours say open but the last print is from another day: a holiday
        # (or, for Tokyo, the first minutes before the delayed feed has a print from today).
        if _aware(quote_time).astimezone(zone).date() != _aware(now).astimezone(zone).date():
            return "CLOSED"
    return state


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value

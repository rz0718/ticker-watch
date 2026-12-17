"""Real-time quotes from Tencent's public quote endpoint (``qt.gtimg.cn``).

Read-only, no key and no login. One HTTP request returns every symbol, which
makes it cheap enough to poll every few seconds. It carries what Yahoo only
serves delayed or not at all: live Hong Kong prices and spot gold/silver.
"""

import math
import re
import ssl
import urllib.request
from datetime import datetime, timezone
from typing import Iterable

from ticker_watch.models import InstrumentConfig, Quote
from ticker_watch.sessions import HONG_KONG, NEW_YORK, market_state
from ticker_watch.symbols import SPOT_GOLD, SPOT_SILVER, default_name

ENDPOINT = "https://qt.gtimg.cn/q="
BATCH_SIZE = 60

_INDEX_CODES: dict[str, str] = {
    "^HSI": "r_hkHSI",
    "^HSTECH": "r_hkHSTECH",
    "^HSCEI": "r_hkHSCEI",
    "^GSPC": "us.INX",
    "^IXIC": "us.IXIC",
    "^DJI": "us.DJI",
    "^NDX": "us.NDX",
}

_COMMODITY_CODES: dict[str, str] = {
    SPOT_GOLD: "hf_XAU",
    SPOT_SILVER: "hf_XAG",
    "GC=F": "hf_GC",
    "SI=F": "hf_SI",
    "HG=F": "hf_HG",
    "CL=F": "hf_CL",
}

_LINE = re.compile(r'v_(?P<code>[^=\s]+)="(?P<body>[^"]*)"')

try:
    from zoneinfo import ZoneInfo

    _SHANGHAI = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - only without a tz database
    _SHANGHAI = None


def tencent_code(item: InstrumentConfig) -> str | None:
    """Map a config symbol to Tencent's code, or None when Tencent does not carry it."""
    symbol = item.symbol
    if item.type == "hk":
        digits = symbol.removesuffix(".HK")
        return f"r_hk{digits.zfill(5)}" if digits.isdigit() else None
    if item.type == "us":
        if not re.fullmatch(r"[A-Z0-9.\-]+", symbol):
            return None
        return "us" + symbol.replace("-", ".")
    if item.type == "index":
        return _INDEX_CODES.get(symbol)
    if item.type == "commodity":
        return _COMMODITY_CODES.get(symbol)
    return None


class TencentProvider:
    source = "tencent"

    def __init__(self, timeout: float = 5.0) -> None:
        self.timeout = timeout

    def fetch_quotes(self, instruments: Iterable[InstrumentConfig]) -> list[Quote]:
        items = list(instruments)
        if not items:
            return []

        now = datetime.now(timezone.utc)
        codes = {item.symbol: tencent_code(item) for item in items}
        wanted = [code for code in codes.values() if code]
        bodies: dict[str, str] = {}
        failure: str | None = None
        try:
            for start in range(0, len(wanted), BATCH_SIZE):
                bodies.update(parse_response(self._get(wanted[start : start + BATCH_SIZE])))
        except Exception as exc:
            failure = str(exc) or exc.__class__.__name__

        quotes: list[Quote] = []
        for item in items:
            code = codes[item.symbol]
            if code is None:
                quotes.append(_error_quote(item, "not available from tencent", now))
                continue
            body = bodies.get(code)
            if body is None:
                quotes.append(_error_quote(item, failure or "No data returned", now))
                continue
            try:
                if code.startswith("hf_"):
                    quotes.append(_parse_commodity(item, body, now))
                else:
                    quotes.append(_parse_equity(item, body, now))
            except Exception as exc:
                quotes.append(_error_quote(item, str(exc) or "bad data", now))
        return quotes

    def _get(self, codes: list[str]) -> str:
        request = urllib.request.Request(
            ENDPOINT + ",".join(codes),
            headers={"User-Agent": "ticker-watch", "Referer": "https://gu.qq.com/"},
        )
        with urllib.request.urlopen(request, timeout=self.timeout, context=_ssl_context()) as response:
            return response.read().decode("gbk", errors="replace")


def parse_response(text: str) -> dict[str, str]:
    """Split ``v_code="body";`` lines into ``{code: body}``; empty bodies are dropped."""
    return {
        match.group("code"): match.group("body")
        for match in _LINE.finditer(text)
        if match.group("body").strip()
    }


def _parse_equity(item: InstrumentConfig, body: str, now: datetime) -> Quote:
    # Stocks, ETFs and indices: "~"-separated.
    # 3 price, 4 previous close, 30 time, 31 change, 32 change %, 46 English name,
    # 35 currency (US rows), 75 currency (HK rows).
    fields = body.split("~")
    if len(fields) < 33:
        raise ValueError("No data returned")
    price = _number(fields[3])
    previous_close = _number(fields[4])
    if price is None or price <= 0:
        raise ValueError("No data returned")

    change = _number(fields[31])
    change_percent = _number(fields[32])
    if previous_close:
        # Recompute so the figures stay consistent with the price just read.
        change = price - previous_close
        change_percent = change / previous_close * 100

    is_hk = fields[0] == "100"
    if is_hk:
        currency = _field(fields, 75) or "HKD"
        quote_time = _parse_time(fields[30], "%Y/%m/%d %H:%M:%S", HONG_KONG)
    else:
        currency = _field(fields, 35) or "USD"
        quote_time = _parse_time(fields[30], "%Y-%m-%d %H:%M:%S", NEW_YORK)

    return Quote(
        symbol=item.symbol,
        name=_display_name(item, _field(fields, 46)),
        type=item.type,
        currency=currency,
        price=price,
        previous_close=previous_close,
        change=change,
        change_percent=change_percent,
        market_state=market_state(item.symbol, item.type, now=now, quote_time=quote_time),
        quote_time=quote_time,
        updated_at=now,
        source=TencentProvider.source,
    )


def _parse_commodity(item: InstrumentConfig, body: str, now: datetime) -> Quote:
    # Spot metals and commodity contracts: ","-separated.
    # 0 price, 1 change %, 6 time (Beijing), 7 previous close, 12 date.
    fields = body.split(",")
    if len(fields) < 13:
        raise ValueError("No data returned")
    price = _number(fields[0])
    previous_close = _number(fields[7])
    if price is None or price <= 0:
        raise ValueError("No data returned")

    change = None
    change_percent = _number(fields[1])
    if previous_close:
        change = price - previous_close
        change_percent = change / previous_close * 100

    quote_time = _parse_time(f"{fields[12]} {fields[6]}", "%Y-%m-%d %H:%M:%S", _SHANGHAI)
    return Quote(
        symbol=item.symbol,
        name=_display_name(item, None),
        type=item.type,
        currency="USD",
        price=price,
        previous_close=previous_close,
        change=change,
        change_percent=change_percent,
        market_state=market_state(item.symbol, item.type, now=now, quote_time=quote_time),
        quote_time=quote_time,
        updated_at=now,
        source=TencentProvider.source,
    )


def _display_name(item: InstrumentConfig, provider_name: str | None) -> str:
    # `add` stores the symbol as the name when none is given; treat that as unset.
    if item.name and item.name != item.symbol:
        return item.name
    return default_name(item.symbol) or provider_name or item.symbol


def _error_quote(item: InstrumentConfig, error: str, now: datetime) -> Quote:
    return Quote(
        symbol=item.symbol,
        name=item.name or item.symbol,
        type=item.type,
        market_state="ERROR",
        updated_at=now,
        source=TencentProvider.source,
        error=error,
    )


def _field(fields: list[str], index: int) -> str | None:
    if index >= len(fields):
        return None
    return fields[index].strip() or None


def _number(value: str) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _parse_time(value: str, pattern: str, zone) -> datetime | None:
    if zone is None:
        return None
    try:
        return datetime.strptime(value.strip(), pattern).replace(tzinfo=zone).astimezone(timezone.utc)
    except ValueError:
        return None


_context: ssl.SSLContext | None = None


def _ssl_context() -> ssl.SSLContext:
    global _context
    if _context is None:
        try:
            # Some Python builds ship without a usable CA bundle; certifi comes with yfinance.
            import certifi

            _context = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            _context = ssl.create_default_context()
    return _context

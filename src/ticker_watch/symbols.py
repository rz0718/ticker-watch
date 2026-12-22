"""Symbol conventions shared by the config, the providers and the renderer.

The config stores Yahoo-style symbols (``NVDA``, ``0700.HK``, ``6525.T``,
``BTC-USD``, ``^HSI``, ``GC=F``) plus two spot-metal symbols Yahoo does not carry
(``XAUUSD``, ``XAGUSD``). Each provider maps these to its own codes.
"""

import re

from ticker_watch.models import InstrumentType

SPOT_GOLD = "XAUUSD"
SPOT_SILVER = "XAGUSD"

# Friendly names typed by the user -> canonical symbol. Only applied when the
# user did not pass an explicit --type, so `add GOLD --type us` still means the
# US-listed ticker.
ALIASES: dict[str, str] = {
    "GOLD": SPOT_GOLD,
    "XAU": SPOT_GOLD,
    "XAU/USD": SPOT_GOLD,
    "XAUUSD=X": SPOT_GOLD,
    "SILVER": SPOT_SILVER,
    "XAG": SPOT_SILVER,
    "XAG/USD": SPOT_SILVER,
    "XAGUSD=X": SPOT_SILVER,
    "BTC": "BTC-USD",
    "ETH": "ETH-USD",
    "HSI": "^HSI",
    "HSTECH": "^HSTECH",
    "SPX": "^GSPC",
    "SP500": "^GSPC",
    "NASDAQ": "^IXIC",
    "DOW": "^DJI",
}

# Names used when the user did not give one and the provider has nothing better.
DEFAULT_NAMES: dict[str, str] = {
    SPOT_GOLD: "Gold Spot",
    SPOT_SILVER: "Silver Spot",
    "GC=F": "Gold COMEX",
    "SI=F": "Silver COMEX",
    "HG=F": "Copper COMEX",
    "CL=F": "Crude Oil WTI",
    "^HSI": "Hang Seng",
    "^HSTECH": "Hang Seng TECH",
    "^HSCEI": "HS China Enterprises",
    "^GSPC": "S&P 500",
    "^IXIC": "Nasdaq Composite",
    "^DJI": "Dow Jones",
}

_COMPACT_LABELS: dict[str, str] = {
    SPOT_GOLD: "XAU",
    SPOT_SILVER: "XAG",
}

_HK_CODE = re.compile(r"^(\d{1,5})(?:\.HK)?$")
# Tokyo codes are four characters; since 2024 new listings may carry letters (285A).
_JP_CODE = re.compile(r"^(\d[0-9A-Z]\d[0-9A-Z])(?:\.T)?$")


def normalize_symbol(symbol: str, instrument_type: str | None = None) -> str:
    """Upper-case a symbol and bring exchange codes to Yahoo's form.

    A bare number is a Hong Kong code (``700`` -> ``0700.HK``) unless the type says
    Japan (``6525`` -> ``6525.T``).
    """
    normalized = symbol.strip().upper()
    if instrument_type == "jp":
        match = _JP_CODE.match(normalized)
        return f"{match.group(1)}.T" if match else normalized
    match = _HK_CODE.match(normalized)
    if match and instrument_type in (None, "hk"):
        digits = match.group(1).lstrip("0") or "0"
        return f"{digits.zfill(4)}.HK"
    return normalized


def resolve_alias(symbol: str) -> str:
    normalized = symbol.strip().upper()
    return ALIASES.get(normalized, normalized)


def infer_instrument_type(symbol: str) -> InstrumentType:
    normalized = symbol.strip().upper()
    if normalized in (SPOT_GOLD, SPOT_SILVER) or normalized.endswith("=F"):
        return "commodity"
    if normalized.startswith("^"):
        return "index"
    if normalized.endswith("-USD"):
        return "crypto"
    if normalized.endswith(".HK") or normalized.isdigit():
        return "hk"
    if normalized.endswith(".T") and _JP_CODE.match(normalized):
        return "jp"
    return "us"


def default_name(symbol: str) -> str | None:
    return DEFAULT_NAMES.get(symbol)


def compact_label(symbol: str, instrument_type: str) -> str:
    """Short label for the one-line status (``BTC-USD`` -> ``BTC``, ``^HSI`` -> ``HSI``)."""
    if symbol in _COMPACT_LABELS:
        return _COMPACT_LABELS[symbol]
    if instrument_type == "crypto" and symbol.endswith("-USD"):
        return symbol.removesuffix("-USD")
    if instrument_type == "index" and symbol.startswith("^"):
        return symbol[1:]
    if instrument_type == "commodity" and symbol.endswith("=F"):
        return symbol.removesuffix("=F")
    return symbol


def market_of(symbol: str, instrument_type: str) -> str:
    """Which trading calendar a symbol follows: ``us``, ``hk``, ``jp``, ``crypto`` or ``commodity``."""
    if instrument_type == "index":
        return "hk" if symbol.startswith("^HS") else "us"
    return instrument_type

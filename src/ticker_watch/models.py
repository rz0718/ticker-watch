from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

InstrumentType = Literal["us", "hk", "jp", "crypto", "commodity", "index"]
ProviderName = Literal["auto", "yahoo", "tencent"]

INSTRUMENT_TYPES: tuple[str, ...] = ("us", "hk", "jp", "crypto", "commodity", "index")
PROVIDER_NAMES: tuple[str, ...] = ("auto", "yahoo", "tencent")

# Trading session a price belongs to. None means the regular session.
SESSIONS: tuple[str, ...] = ("pre", "post", "overnight")


class InstrumentConfig(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    symbol: str
    type: InstrumentType
    name: str | None = None

    @field_validator("symbol")
    @classmethod
    def validate_symbol(cls, value: str) -> str:
        symbol = value.strip().upper()
        if not symbol:
            raise ValueError("symbol cannot be empty")
        return symbol

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class AppConfig(BaseModel):
    # How often the cache is refreshed. Real-time sources are polled at this
    # pace; Yahoo polling is throttled separately (see engine.YAHOO_MIN_POLL_SECONDS).
    refresh_seconds: int = Field(default=5, ge=1)
    provider: ProviderName = "auto"
    # Overlay streaming sockets: Yahoo's (US and crypto) and, in auto mode, Coinbase's (crypto).
    stream: bool = True
    # Stop fetching a symbol while its market is shut for the weekend. Crypto never pauses.
    weekend_pause: bool = True
    watchlist: list[InstrumentConfig]

    @field_validator("watchlist")
    @classmethod
    def validate_watchlist(cls, value: list[InstrumentConfig]) -> list[InstrumentConfig]:
        if not value:
            raise ValueError("watchlist cannot be empty")
        return value


class Quote(BaseModel):
    symbol: str
    name: str | None = None
    type: InstrumentType
    currency: str | None = None
    price: float | None = None
    previous_close: float | None = None
    change: float | None = None
    change_percent: float | None = None
    market_state: str | None = None
    # "pre", "post" or "overnight" when the price comes from outside the regular session.
    session: str | None = None
    # When the exchange/source says the price was struck (None if unknown).
    quote_time: datetime | None = None
    # When this tool last confirmed the quote with a source.
    updated_at: datetime
    source: str = "yfinance"
    error: str | None = None
    # True while the daemon is not asking for it because its market is shut for the weekend.
    paused: bool = False


class QuoteCache(BaseModel):
    updated_at: datetime
    refresh_seconds: int
    source: str
    quotes: list[Quote]

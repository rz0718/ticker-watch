import os
from pathlib import Path

import yaml

from ticker_watch.models import AppConfig, InstrumentConfig, InstrumentType, ProviderName
from ticker_watch.symbols import default_name, infer_instrument_type, normalize_symbol, resolve_alias

APP_NAME = "ticker-watch"
CONFIG_FILENAME = "config.yaml"


class ConfigNotFoundError(FileNotFoundError):
    pass


def config_dir_path() -> Path:
    override = os.environ.get("TICKER_WATCH_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / APP_NAME


def config_file_path() -> Path:
    return config_dir_path() / CONFIG_FILENAME


def _item(symbol: str, name: str) -> InstrumentConfig:
    return InstrumentConfig(symbol=symbol, type=infer_instrument_type(symbol), name=name)


# Ready-made groups for `ticker-watch preset NAME`.
PRESETS: dict[str, list[InstrumentConfig]] = {
    "gold": [
        _item("XAUUSD", "Gold Spot"),
        _item("XAGUSD", "Silver Spot"),
        _item("GC=F", "Gold COMEX"),
        _item("GLD", "SPDR Gold ETF"),
        _item("2840.HK", "SPDR Gold HK"),
    ],
    "us": [
        _item("^GSPC", "S&P 500"),
        _item("^IXIC", "Nasdaq Composite"),
        _item("^DJI", "Dow Jones"),
        _item("NVDA", "NVIDIA"),
        _item("AAPL", "Apple"),
        _item("MSFT", "Microsoft"),
        _item("GOOGL", "Alphabet"),
        _item("AMZN", "Amazon"),
        _item("META", "Meta"),
        _item("TSLA", "Tesla"),
        _item("AVGO", "Broadcom"),
        _item("TSM", "TSMC"),
    ],
    "hk": [
        _item("^HSI", "Hang Seng"),
        _item("^HSTECH", "Hang Seng TECH"),
        _item("0700.HK", "Tencent"),
        _item("9988.HK", "Alibaba"),
        _item("3690.HK", "Meituan"),
        _item("1810.HK", "Xiaomi"),
        _item("1211.HK", "BYD"),
        _item("0005.HK", "HSBC"),
        _item("1299.HK", "AIA"),
        _item("0388.HK", "HKEX"),
        _item("0981.HK", "SMIC"),
        _item("9618.HK", "JD.com"),
    ],
    "crypto": [
        _item("BTC-USD", "Bitcoin"),
        _item("ETH-USD", "Ethereum"),
        _item("SOL-USD", "Solana"),
    ],
}


def default_config() -> AppConfig:
    return AppConfig(
        refresh_seconds=5,
        provider="auto",
        stream=True,
        watchlist=[
            _item("XAUUSD", "Gold Spot"),
            _item("^GSPC", "S&P 500"),
            _item("NVDA", "NVIDIA"),
            _item("AAPL", "Apple"),
            _item("TSLA", "Tesla"),
            _item("^HSI", "Hang Seng"),
            _item("0700.HK", "Tencent"),
            _item("9988.HK", "Alibaba"),
            _item("3690.HK", "Meituan"),
            _item("BTC-USD", "Bitcoin"),
        ],
    )


def load_config(path: Path | None = None) -> AppConfig:
    config_path = path or config_file_path()
    if not config_path.exists():
        raise ConfigNotFoundError(f"Config not found: {config_path}")
    with config_path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    config = AppConfig.model_validate(data)
    # Before Japan had its own type, a Tokyo symbol (6525.T) was saved as "us".
    watchlist = [
        item.model_copy(update={"type": "jp"})
        if item.type == "us" and infer_instrument_type(item.symbol) == "jp"
        else item
        for item in config.watchlist
    ]
    return config.model_copy(update={"watchlist": watchlist})


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    config_path = path or config_file_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    data = config.model_dump(mode="json", exclude_none=True)
    # Write-then-rename: the daemon re-reads this file every cycle.
    temp_path = config_path.with_suffix(f"{config_path.suffix}.{os.getpid()}.tmp")
    with temp_path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(data, file, sort_keys=False, allow_unicode=True)
    temp_path.replace(config_path)
    return config_path


def init_config(force: bool = False, path: Path | None = None) -> tuple[Path, bool]:
    config_path = path or config_file_path()
    if config_path.exists() and not force:
        return config_path, False
    save_config(default_config(), config_path)
    return config_path, True


def resolve_instrument(
    symbol: str,
    instrument_type: InstrumentType | None = None,
    name: str | None = None,
) -> InstrumentConfig:
    """Turn what the user typed into a watchlist entry.

    Without an explicit type, friendly aliases apply (``GOLD`` -> ``XAUUSD``,
    ``BTC`` -> ``BTC-USD``) and the type is inferred from the symbol's shape.
    """
    resolved = symbol if instrument_type else resolve_alias(symbol)
    normalized = normalize_symbol(resolved, instrument_type)
    return InstrumentConfig(
        symbol=normalized,
        type=instrument_type or infer_instrument_type(normalized),
        name=name or default_name(normalized) or normalized,
    )


def add_instrument(
    symbol: str,
    instrument_type: InstrumentType | None = None,
    name: str | None = None,
    path: Path | None = None,
) -> AppConfig:
    return add_instruments([resolve_instrument(symbol, instrument_type, name)], path=path)


def add_instruments(
    instruments: list[InstrumentConfig],
    *,
    replace: bool = True,
    path: Path | None = None,
) -> AppConfig:
    """Append instruments to the watchlist. Existing symbols are replaced, or kept if ``replace`` is False."""
    config = load_config(path)
    watchlist = list(config.watchlist)
    positions = {item.symbol: index for index, item in enumerate(watchlist)}
    for instrument in instruments:
        if instrument.symbol in positions:
            if replace:
                watchlist[positions[instrument.symbol]] = instrument
        else:
            positions[instrument.symbol] = len(watchlist)
            watchlist.append(instrument)
    next_config = config.model_copy(update={"watchlist": watchlist})
    save_config(next_config, path)
    return next_config


def remove_instrument(symbol: str, path: Path | None = None) -> AppConfig:
    config = load_config(path)
    targets = {normalize_symbol(symbol), normalize_symbol(resolve_alias(symbol))}
    next_watchlist = [item for item in config.watchlist if item.symbol not in targets]
    # Re-validate: an empty watchlist is rejected rather than saved.
    next_config = AppConfig.model_validate(
        {**config.model_dump(mode="json"), "watchlist": [item.model_dump() for item in next_watchlist]}
    )
    save_config(next_config, path)
    return next_config


def update_settings(
    *,
    provider: ProviderName | None = None,
    refresh_seconds: int | None = None,
    stream: bool | None = None,
    weekend_pause: bool | None = None,
    path: Path | None = None,
) -> AppConfig:
    config = load_config(path)
    data = config.model_dump(mode="json")
    if provider is not None:
        data["provider"] = provider
    if refresh_seconds is not None:
        data["refresh_seconds"] = refresh_seconds
    if stream is not None:
        data["stream"] = stream
    if weekend_pause is not None:
        data["weekend_pause"] = weekend_pause
    next_config = AppConfig.model_validate(data)
    save_config(next_config, path)
    return next_config

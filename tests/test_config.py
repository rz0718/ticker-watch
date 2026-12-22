from __future__ import annotations

import pytest
from pydantic import ValidationError

from ticker_watch.config import (
    PRESETS,
    add_instrument,
    add_instruments,
    config_file_path,
    default_config,
    infer_instrument_type,
    init_config,
    load_config,
    remove_instrument,
    resolve_instrument,
    save_config,
    update_settings,
)
from ticker_watch.models import AppConfig, InstrumentConfig


@pytest.fixture()
def isolated_config(monkeypatch: pytest.MonkeyPatch, tmp_path):
    config_dir = tmp_path / "config"
    monkeypatch.setenv("TICKER_WATCH_CONFIG_DIR", str(config_dir))
    return config_dir


def test_default_config_contains_required_symbols(isolated_config) -> None:
    config = default_config()

    types = {item.type for item in config.watchlist}
    symbols = [item.symbol for item in config.watchlist]

    # Gold, US and Hong Kong are all covered out of the box.
    assert {"commodity", "us", "hk", "index", "crypto"} <= types
    assert {"XAUUSD", "NVDA", "0700.HK", "BTC-USD"} <= set(symbols)
    assert len(symbols) == len(set(symbols))
    assert config.refresh_seconds == 5
    assert config.provider == "auto"
    assert config.stream is True


def test_config_written_by_previous_version_still_loads(isolated_config) -> None:
    path = config_file_path()
    path.parent.mkdir(parents=True)
    path.write_text(
        "refresh_seconds: 60\nprovider: yahoo\nwatchlist:\n- symbol: NVDA\n  type: us\n  name: NVIDIA\n",
        encoding="utf-8",
    )

    config = load_config()

    assert config.refresh_seconds == 60
    assert config.provider == "yahoo"
    assert config.stream is True


def test_tokyo_symbol_saved_as_us_loads_as_japan(isolated_config) -> None:
    path = config_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "watchlist:\n"
        "- symbol: 6525.T\n  type: us\n  name: 6525.T\n"
        "- symbol: NVDA\n  type: us\n  name: NVIDIA\n",
        encoding="utf-8",
    )

    config = load_config()

    assert [(item.symbol, item.type) for item in config.watchlist] == [("6525.T", "jp"), ("NVDA", "us")]


def test_config_load_save_round_trip(isolated_config) -> None:
    config = AppConfig(
        refresh_seconds=45,
        provider="yahoo",
        watchlist=[InstrumentConfig(symbol="AAPL", type="us", name="Apple")],
    )

    save_config(config)
    loaded = load_config()

    assert loaded == config


def test_init_config_does_not_overwrite_without_force(isolated_config) -> None:
    init_config()
    edited = AppConfig(
        refresh_seconds=45,
        provider="yahoo",
        watchlist=[InstrumentConfig(symbol="AAPL", type="us", name="Apple")],
    )
    save_config(edited)

    path, created = init_config()

    assert path == config_file_path()
    assert created is False
    assert load_config() == edited


def test_init_config_force_overwrites(isolated_config) -> None:
    save_config(
        AppConfig(
            refresh_seconds=45,
            provider="yahoo",
            watchlist=[InstrumentConfig(symbol="AAPL", type="us", name="Apple")],
        )
    )

    path, created = init_config(force=True)

    assert path == config_file_path()
    assert created is True
    assert load_config() == default_config()


@pytest.mark.parametrize(
    ("symbol", "expected"),
    [
        ("BTC-USD", "crypto"),
        ("ETH-USD", "crypto"),
        ("0700.HK", "hk"),
        ("NVDA", "us"),
        ("BRK-B", "us"),
        ("XAUUSD", "commodity"),
        ("GC=F", "commodity"),
        ("^HSI", "index"),
    ],
)
def test_infer_instrument_type(symbol: str, expected: str) -> None:
    assert infer_instrument_type(symbol) == expected


def test_add_and_remove_instrument(isolated_config) -> None:
    init_config()

    after_add = add_instrument("AAPL", instrument_type="us", name="Apple")
    assert any(item.symbol == "AAPL" and item.name == "Apple" for item in after_add.watchlist)

    after_remove = remove_instrument("AAPL")
    assert all(item.symbol != "AAPL" for item in after_remove.watchlist)


def test_add_instrument_is_idempotent(isolated_config) -> None:
    init_config()

    add_instrument("AAPL")
    config = add_instrument("aapl", instrument_type="us", name="Apple")

    matches = [item for item in config.watchlist if item.symbol == "AAPL"]
    assert len(matches) == 1
    assert matches[0].name == "Apple"


def test_remove_instrument_rejects_empty_watchlist(isolated_config) -> None:
    save_config(
        AppConfig(
            refresh_seconds=60,
            provider="yahoo",
            watchlist=[InstrumentConfig(symbol="SOXL", type="us", name="SOXL")],
        )
    )

    with pytest.raises(ValidationError):
        remove_instrument("SOXL")


def test_config_validation_rejects_empty_watchlist() -> None:
    with pytest.raises(ValidationError):
        AppConfig(refresh_seconds=60, provider="yahoo", watchlist=[])


def test_config_validation_rejects_short_refresh() -> None:
    with pytest.raises(ValidationError):
        AppConfig(
            refresh_seconds=0,
            provider="yahoo",
            watchlist=[InstrumentConfig(symbol="SOXL", type="us")],
        )


def test_config_validation_rejects_unknown_provider() -> None:
    with pytest.raises(ValidationError):
        AppConfig(provider="bloomberg", watchlist=[InstrumentConfig(symbol="SOXL", type="us")])


@pytest.mark.parametrize(
    ("typed", "symbol", "expected_type"),
    [
        ("gold", "XAUUSD", "commodity"),
        ("silver", "XAGUSD", "commodity"),
        ("btc", "BTC-USD", "crypto"),
        ("hsi", "^HSI", "index"),
        ("700", "0700.HK", "hk"),
        ("00700.hk", "0700.HK", "hk"),
        ("80700.HK", "80700.HK", "hk"),
        ("aapl", "AAPL", "us"),
    ],
)
def test_resolve_instrument_applies_aliases_and_hk_padding(typed, symbol, expected_type) -> None:
    resolved = resolve_instrument(typed)

    assert resolved.symbol == symbol
    assert resolved.type == expected_type


def test_resolve_instrument_explicit_type_skips_aliases() -> None:
    # GOLD is also a US-listed ticker; --type us must reach it.
    resolved = resolve_instrument("GOLD", "us")

    assert resolved.symbol == "GOLD"
    assert resolved.type == "us"


def test_add_instruments_without_replace_keeps_existing_names(isolated_config) -> None:
    init_config()
    add_instrument("0700.HK", name="My Tencent")

    config = add_instruments(PRESETS["hk"], replace=False)

    tencent = [item for item in config.watchlist if item.symbol == "0700.HK"]
    assert len(tencent) == 1
    assert tencent[0].name == "My Tencent"
    assert any(item.symbol == "^HSTECH" for item in config.watchlist)


def test_update_settings_keeps_watchlist(isolated_config) -> None:
    init_config()

    updated = update_settings(provider="yahoo", refresh_seconds=60, stream=False)

    assert (updated.provider, updated.refresh_seconds, updated.stream) == ("yahoo", 60, False)
    assert load_config().watchlist == default_config().watchlist

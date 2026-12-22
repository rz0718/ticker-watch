from __future__ import annotations

import pytest
from typer.testing import CliRunner

from ticker_watch.cli import app
from ticker_watch.config import load_config


@pytest.fixture()
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture()
def isolated_paths(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("TICKER_WATCH_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("TICKER_WATCH_CACHE_DIR", str(tmp_path / "cache"))


def test_init_and_list_commands(runner: CliRunner, isolated_paths) -> None:
    init_result = runner.invoke(app, ["init"])
    assert init_result.exit_code == 0
    assert "Created config" in init_result.output

    list_result = runner.invoke(app, ["list"])
    assert list_result.exit_code == 0
    assert "NVDA" in list_result.output
    assert "BTC-USD" in list_result.output


def test_add_and_remove_commands(runner: CliRunner, isolated_paths) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    add_result = runner.invoke(app, ["add", "AAPL", "--type", "us", "--name", "Apple"])
    assert add_result.exit_code == 0
    assert "AAPL" in add_result.output
    assert any(item.symbol == "AAPL" and item.name == "Apple" for item in load_config().watchlist)

    remove_result = runner.invoke(app, ["remove", "AAPL"])
    assert remove_result.exit_code == 0
    assert "Removed AAPL" in remove_result.output
    assert all(item.symbol != "AAPL" for item in load_config().watchlist)


def test_add_command_infers_type(runner: CliRunner, isolated_paths) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    result = runner.invoke(app, ["add", "ETH-USD"])

    assert result.exit_code == 0
    added = next(item for item in load_config().watchlist if item.symbol == "ETH-USD")
    assert added.type == "crypto"


def test_add_accepts_several_symbols_and_aliases(runner: CliRunner, isolated_paths) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    result = runner.invoke(app, ["add", "gold", "700", "msft"])

    assert result.exit_code == 0
    assert "Added XAUUSD (commodity)" in result.output
    assert "Added 0700.HK (hk)" in result.output
    assert "Added MSFT (us)" in result.output
    symbols = [item.symbol for item in load_config().watchlist]
    assert symbols.count("0700.HK") == 1
    assert "MSFT" in symbols


def test_add_rejects_name_with_several_symbols(runner: CliRunner, isolated_paths) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    result = runner.invoke(app, ["add", "AAPL", "MSFT", "--name", "Apple"])

    assert result.exit_code == 1
    assert "single symbol" in result.output


def test_add_rejects_unknown_type(runner: CliRunner, isolated_paths) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    result = runner.invoke(app, ["add", "AAPL", "--type", "bond"])

    assert result.exit_code == 1
    assert "commodity" in result.output


def test_remove_reports_symbol_that_is_not_listed(runner: CliRunner, isolated_paths) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    result = runner.invoke(app, ["remove", "ZZZZ"])

    assert result.exit_code == 1
    assert "not on the watchlist" in result.output


def test_remove_accepts_alias(runner: CliRunner, isolated_paths) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    result = runner.invoke(app, ["remove", "gold"])

    assert result.exit_code == 0
    assert "Removed XAUUSD" in result.output
    assert all(item.symbol != "XAUUSD" for item in load_config().watchlist)


def test_preset_adds_group_once(runner: CliRunner, isolated_paths) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    first = runner.invoke(app, ["preset", "gold", "hk"])
    second = runner.invoke(app, ["preset", "gold"])

    assert first.exit_code == 0
    assert "GLD" in first.output and "^HSTECH" in first.output
    assert "Added 0 symbols" in second.output
    symbols = [item.symbol for item in load_config().watchlist]
    assert len(symbols) == len(set(symbols))
    assert {"XAGUSD", "2840.HK", "1810.HK"} <= set(symbols)


def test_preset_rejects_unknown_group(runner: CliRunner, isolated_paths) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    result = runner.invoke(app, ["preset", "bonds"])

    assert result.exit_code == 1
    assert "unknown preset" in result.output


def test_config_command_shows_and_updates_settings(runner: CliRunner, isolated_paths) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    shown = runner.invoke(app, ["config"])
    changed = runner.invoke(app, ["config", "--provider", "yahoo", "--refresh", "60", "--no-stream"])

    assert "provider=auto refresh=5s stream=on" in shown.output
    assert "provider=yahoo refresh=60s stream=off" in changed.output
    config = load_config()
    assert (config.provider, config.refresh_seconds, config.stream) == ("yahoo", 60, False)


def test_config_command_rejects_unknown_provider(runner: CliRunner, isolated_paths) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    result = runner.invoke(app, ["config", "--provider", "bloomberg"])

    assert result.exit_code == 1
    assert load_config().provider == "auto"


def test_add_reports_whether_a_us_symbol_has_overnight_prices(runner: CliRunner, isolated_paths, monkeypatch) -> None:
    from ticker_watch import yahoo_provider

    asked: list[list[str]] = []

    def coverage(symbols):
        asked.append(list(symbols))
        return {"NVDA": True, "SOXL": False, "AAPL": None}

    monkeypatch.setattr(yahoo_provider, "overnight_coverage", coverage)
    runner.invoke(app, ["init"])

    result = runner.invoke(app, ["add", "nvda", "SOXL", "AAPL", "MSFT", "700"])

    assert result.exit_code == 0
    lines = result.output.splitlines()
    assert "Added NVDA (us) · overnight: yes" in lines
    assert "Added SOXL (us) · overnight: no, shows the post-market close" in lines
    assert "Added AAPL (us) · overnight: unknown until the US overnight session" in lines
    # No answer for MSFT, and a Hong Kong stock is never asked about.
    assert "Added MSFT (us)" in lines
    assert "Added 0700.HK (hk)" in lines
    assert asked == [["NVDA", "SOXL", "AAPL", "MSFT"]]


def test_add_still_works_when_the_overnight_check_fails(runner: CliRunner, isolated_paths, monkeypatch) -> None:
    from ticker_watch import yahoo_provider

    def offline(symbols):
        raise OSError("network unreachable")

    monkeypatch.setattr(yahoo_provider, "overnight_coverage", offline)
    runner.invoke(app, ["init"])

    result = runner.invoke(app, ["add", "GOOGL"])

    assert result.exit_code == 0
    assert "Added GOOGL (us)" in result.output.splitlines()
    assert "GOOGL" in runner.invoke(app, ["list"]).output


def test_add_japanese_stocks_says_they_are_delayed(runner: CliRunner, isolated_paths) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    assert "Added 6525.T (jp) · prices are 15 to 20 minutes behind" in runner.invoke(app, ["add", "6525.T"]).output
    assert "Added 7203.T (jp)" in runner.invoke(app, ["add", "7203", "--type", "jp"]).output

    added = {item.symbol: item.type for item in load_config().watchlist}
    assert (added["6525.T"], added["7203.T"]) == ("jp", "jp")

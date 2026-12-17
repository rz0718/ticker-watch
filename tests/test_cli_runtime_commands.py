from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from typer.testing import CliRunner

from ticker_watch.cache import cache_file_path, read_cache, write_cache
from ticker_watch.cli import app
from ticker_watch.models import Quote, QuoteCache


@pytest.fixture()
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture()
def isolated_paths(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("TICKER_WATCH_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("TICKER_WATCH_CACHE_DIR", str(tmp_path / "cache"))


def sample_cache(age_seconds: float = 0) -> QuoteCache:
    # Relative to the real clock: `status` judges staleness against it.
    now = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    return QuoteCache(
        updated_at=now,
        refresh_seconds=60,
        source="yfinance",
        quotes=[
            Quote(
                symbol="SOXL",
                name="SOXL",
                type="us",
                currency="USD",
                price=71.2,
                previous_close=69.74,
                change=1.46,
                change_percent=2.09,
                market_state="OPEN",
                updated_at=now,
            )
        ],
    )


def sample_long_cache() -> QuoteCache:
    now = datetime.now(timezone.utc)
    return QuoteCache(
        updated_at=now,
        refresh_seconds=60,
        source="yfinance",
        quotes=[
            Quote(
                symbol=f"LONG{i}",
                name=f"LONG{i}",
                type="us",
                currency="USD",
                price=100 + i,
                previous_close=99,
                change=1 + i,
                change_percent=1.23,
                market_state="OPEN",
                updated_at=now,
            )
            for i in range(12)
        ],
    )


def test_status_reads_cache_without_fetching(runner: CliRunner, isolated_paths) -> None:
    write_cache(sample_cache())

    result = runner.invoke(app, ["status", "--compact"])

    assert result.exit_code == 0
    assert result.output.strip() == "SOXL 71.20 ▲2.1%"


def test_status_outputs_single_line_for_tmux(runner: CliRunner, isolated_paths) -> None:
    write_cache(sample_long_cache())

    result = runner.invoke(app, ["status", "--compact"])

    assert result.exit_code == 0
    assert result.output.count("\n") == 1
    assert "LONG0 100.00 ▲1.2%" in result.output
    assert "LONG11 111.00 ▲1.2%" in result.output


def test_status_accepts_rotate_for_tmux(runner: CliRunner, isolated_paths) -> None:
    write_cache(sample_long_cache())

    result = runner.invoke(
        app,
        ["status", "--compact", "--max-symbols", "3", "--rotate", "--rotate-seconds", "5"],
    )

    assert result.exit_code == 0
    assert result.output.count("\n") == 1
    assert result.output.count("|") == 2


def test_status_accepts_marquee_for_tmux(runner: CliRunner, isolated_paths) -> None:
    write_cache(sample_long_cache())

    result = runner.invoke(
        app,
        ["status", "--compact", "--marquee", "--marquee-width", "30", "--marquee-step", "1"],
    )

    assert result.exit_code == 0
    assert result.output.count("\n") == 1
    assert len(result.output.rstrip("\n")) == 30


def test_status_reports_missing_cache(runner: CliRunner, isolated_paths) -> None:
    result = runner.invoke(app, ["status"])

    assert result.exit_code == 0
    assert "no cache yet" in result.output


def test_once_fetches_writes_cache_and_prints_table(runner: CliRunner, isolated_paths, monkeypatch) -> None:
    assert runner.invoke(app, ["init"]).exit_code == 0

    asked: dict[str, list[str]] = {}

    def fake(source: str):
        class FakeProvider:
            def fetch_quotes(self, instruments):
                asked[source] = [item.symbol for item in instruments]
                template = sample_cache().quotes[0]
                return [
                    template.model_copy(update={"symbol": item.symbol, "type": item.type, "source": source})
                    for item in instruments
                ]

        FakeProvider.source = source
        return FakeProvider

    monkeypatch.setattr(
        "ticker_watch.engine.default_provider_factories",
        lambda: {"tencent": fake("tencent"), "yahoo": fake("yfinance")},
    )

    result = runner.invoke(app, ["once"])

    assert result.exit_code == 0
    assert "NVDA" in result.output
    # Real-time classes go to Tencent, crypto to Yahoo (with Coinbase's stream in front).
    assert "0700.HK" in asked["tencent"] and "XAUUSD" in asked["tencent"]
    assert asked["yfinance"] == ["BTC-USD"]
    cache = read_cache()
    assert cache.source == "tencent+yfinance+coinbase"
    assert all(item.error is None for item in cache.quotes)


def test_status_marks_stale_cache_and_can_hide_it(runner: CliRunner, isolated_paths) -> None:
    write_cache(sample_cache(age_seconds=3600))

    shown = runner.invoke(app, ["status"])
    hidden = runner.invoke(app, ["status", "--no-show-stale"])

    assert shown.output.strip() == "STALE SOXL 71.20 ▲2.1%"
    assert hidden.output.strip() == "SOXL 71.20 ▲2.1%"


def test_status_hud_format_is_a_json_label(runner: CliRunner, isolated_paths) -> None:
    write_cache(sample_long_cache())

    result = runner.invoke(app, ["status", "--format", "hud", "--max-symbols", "2"])

    assert result.exit_code == 0
    label = json.loads(result.output)["label"]
    assert label == "LONG0 100.00 ▲1.2% | LONG1 101.00 ▲1.2%"
    assert len(label) <= 50


def test_status_hud_format_without_cache_is_still_json(runner: CliRunner, isolated_paths) -> None:
    result = runner.invoke(app, ["status", "--format", "hud"])

    assert result.exit_code == 0
    assert "label" in json.loads(result.output)


def test_status_tmux_and_ansi_formats_colour_the_quotes(runner: CliRunner, isolated_paths) -> None:
    write_cache(sample_cache())

    tmux = runner.invoke(app, ["status", "--format", "tmux"])
    ansi = runner.invoke(app, ["status", "--format", "ansi"])

    assert tmux.output.strip() == "#[fg=green]SOXL 71.20 ▲2.1%#[default]"
    assert ansi.output.strip() == "\x1b[32mSOXL 71.20 ▲2.1%\x1b[0m"


def test_status_json_format_dumps_the_cache(runner: CliRunner, isolated_paths) -> None:
    write_cache(sample_cache())

    result = runner.invoke(app, ["status", "--format", "json"])

    payload = json.loads(result.output)
    assert payload["quotes"][0]["symbol"] == "SOXL"
    assert payload["quotes"][0]["price"] == 71.2


def test_status_rejects_unknown_format(runner: CliRunner, isolated_paths) -> None:
    write_cache(sample_cache())

    result = runner.invoke(app, ["status", "--format", "html"])

    assert result.exit_code == 2


def test_status_survives_corrupt_cache(runner: CliRunner, isolated_paths) -> None:
    path = cache_file_path()
    path.parent.mkdir(parents=True)
    path.write_text("{truncated", encoding="utf-8")

    result = runner.invoke(app, ["status"])

    assert result.exit_code == 0
    assert result.output.count("\n") == 1
    assert "cache unreadable" in result.output

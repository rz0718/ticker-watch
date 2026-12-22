from datetime import datetime, timezone

import pytest

from ticker_watch import autostart, check, coinbase_stream, longbridge_provider, yahoo_provider
from ticker_watch.models import Quote


@pytest.fixture(autouse=True)
def no_live_quote_lookups(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never reach Yahoo's quote endpoint; the ones about it supply their own rows."""
    monkeypatch.setattr(yahoo_provider, "_quote_rows", lambda symbols, *, overnight: {})


class _NoCoinbase:
    def __init__(self) -> None:
        raise ConnectionError("tests do not connect to Coinbase")


@pytest.fixture(autouse=True)
def no_live_coinbase(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never open Coinbase's websocket; the ones about it supply a fake socket."""
    monkeypatch.setattr(coinbase_stream, "_CoinbaseSocket", _NoCoinbase)


@pytest.fixture(autouse=True)
def no_longbridge_login(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Tests never see the developer's own Longbridge login, nor connect with it."""

    def refuse():
        raise ConnectionError("tests do not connect to Longbridge")

    monkeypatch.setattr(longbridge_provider, "client_path", lambda: tmp_path / "longbridge-oauth.json")
    monkeypatch.setattr(longbridge_provider, "connect_quotes", refuse)


@pytest.fixture(autouse=True)
def every_symbol_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    """`add` finds every symbol, at 10.00, without asking anyone; tests about the check say otherwise."""

    def found(config, instruments, **options):
        now = datetime.now(timezone.utc)
        return {
            item.symbol: Quote(symbol=item.symbol, name=item.name, type=item.type, price=10.0, updated_at=now)
            for item in instruments
        }

    monkeypatch.setattr(check, "check_instruments", found)


@pytest.fixture(autouse=True)
def no_real_launch_agent(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Tests never see or touch the developer's own LaunchAgent."""

    def refuse(*args):
        raise AssertionError(f"tests do not call launchctl: {args}")

    monkeypatch.setattr(autostart, "plist_path", lambda: tmp_path / "LaunchAgents" / "daemon.plist")
    monkeypatch.setattr(autostart, "_launchctl", refuse)

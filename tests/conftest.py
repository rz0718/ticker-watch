import pytest

from ticker_watch import coinbase_stream, longbridge_provider, yahoo_provider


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

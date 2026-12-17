import pytest

from ticker_watch import coinbase_stream, yahoo_provider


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

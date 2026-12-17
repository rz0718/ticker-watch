import pytest

from ticker_watch import yahoo_provider


@pytest.fixture(autouse=True)
def no_live_quote_lookups(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never reach Yahoo's quote endpoint; the ones about it supply their own rows."""
    monkeypatch.setattr(yahoo_provider, "_quote_rows", lambda symbols, *, overnight: {})

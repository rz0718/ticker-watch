from __future__ import annotations

import json
import socket
import sys
import threading
import types
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from ticker_watch import longbridge_provider as lb
from ticker_watch.engine import default_provider_factories
from ticker_watch.models import InstrumentConfig

UTC = timezone.utc
CLOSE = datetime(2026, 12, 21, 21, 0, tzinfo=UTC)  # Monday 16:00 in New York


def item(symbol: str, type_: str, name: str | None = None) -> InstrumentConfig:
    return InstrumentConfig(symbol=symbol, type=type_, name=name)


def local(moment: datetime) -> datetime:
    """As the library returns it: naive, in this machine's time zone."""
    return moment.astimezone().replace(tzinfo=None)


def part(price: str, previous: str, moment: datetime) -> SimpleNamespace:
    return SimpleNamespace(last_done=Decimal(price), prev_close=Decimal(previous), timestamp=local(moment))


def row(symbol: str, price: str, previous: str, moment: datetime, **sessions) -> SimpleNamespace:
    data = part(price, previous, moment)
    data.symbol = symbol
    for field in ("pre_market_quote", "post_market_quote", "overnight_quote"):
        setattr(data, field, sessions.get(field))
    return data


class FakeContext:
    def __init__(self, *rows) -> None:
        self.rows = {r.symbol: r for r in rows}
        self.calls: list[list[str]] = []
        self.info_calls: list[list[str]] = []
        self.fail: Exception | None = None

    def quote(self, codes):
        self.calls.append(list(codes))
        if self.fail:
            raise self.fail
        return [self.rows[code] for code in codes if code in self.rows]

    def static_info(self, codes):
        self.info_calls.append(list(codes))
        names = {"700.HK": ("TENCENT", "HKD"), "80700.HK": ("TENCENT-R", "CNY")}
        return [SimpleNamespace(symbol=c, name_en=names[c][0], currency=names[c][1]) for c in codes if c in names]


@pytest.mark.parametrize(
    ("symbol", "type_", "code"),
    [
        ("NVDA", "us", "NVDA.US"),
        ("BRK-B", "us", "BRK.B.US"),
        ("VOD.L", "us", None),
        ("0700.HK", "hk", "700.HK"),
        ("0100.HK", "hk", "100.HK"),
        ("80700.HK", "hk", "80700.HK"),
        ("^HSI", "index", "HSI.HK"),
        ("^GSPC", "index", None),
        ("6525.T", "jp", None),
        ("XAUUSD", "commodity", None),
        ("BTC-USD", "crypto", None),
    ],
)
def test_symbol_mapping(symbol: str, type_: str, code: str | None) -> None:
    assert lb.longbridge_code(item(symbol, type_)) == code


def test_us_price_comes_from_the_newest_session_and_its_own_baseline() -> None:
    nvda = item("NVDA", "us", "NVIDIA")
    pre = part("145.03", "141.22", CLOSE - timedelta(hours=6, minutes=31))
    post = part("141.00", "141.44", CLOSE + timedelta(hours=3, minutes=59))
    overnight = part("136.95", "141.44", CLOSE + timedelta(hours=9))
    now = CLOSE + timedelta(hours=9, minutes=1)

    data = row("NVDA.US", "141.44", "141.22", CLOSE, pre_market_quote=pre, post_market_quote=post, overnight_quote=overnight)
    quote = lb.row_to_quote(nvda, data, now)
    assert (quote.price, quote.session, quote.market_state) == (136.95, "overnight", "OVERNIGHT")
    assert quote.previous_close == 141.44
    assert quote.change_percent == pytest.approx((136.95 / 141.44 - 1) * 100)
    assert quote.quote_time == CLOSE + timedelta(hours=9)
    assert (quote.name, quote.currency, quote.source) == ("NVIDIA", "USD", "longbridge")

    data.overnight_quote = None
    assert lb.row_to_quote(nvda, data, now).session == "post"

    # The next regular session: its price is the newest again, measured from the last close.
    opened = row("NVDA.US", "139.00", "141.44", CLOSE + timedelta(hours=18), post_market_quote=post, overnight_quote=overnight)
    quote = lb.row_to_quote(nvda, opened, CLOSE + timedelta(hours=18))
    assert (quote.price, quote.session, quote.market_state, quote.previous_close) == (139.0, None, "OPEN", 141.44)


def test_row_without_a_price_is_no_quote() -> None:
    assert lb.row_to_quote(item("0700.HK", "hk"), row("700.HK", "0", "340", CLOSE), CLOSE) is None


def test_fetch_uses_one_request_and_reports_symbols_longbridge_lacks() -> None:
    context = FakeContext(row("700.HK", "346.4", "340", CLOSE), row("80700.HK", "315", "310", CLOSE))
    provider = lb.LongbridgeProvider(lambda: context)
    items = [item("0700.HK", "hk", "0700.HK"), item("80700.HK", "hk"), item("9999.HK", "hk")]

    tencent, renminbi, unknown = provider.fetch_quotes(items)
    assert (tencent.price, tencent.name, tencent.currency) == (346.4, "TENCENT", "HKD")
    assert renminbi.currency == "CNY"
    assert unknown.price is None and unknown.error == "not available from longbridge"

    provider.fetch_quotes(items)
    assert context.calls == [["700.HK", "80700.HK", "9999.HK"]] * 2
    assert len(context.info_calls) == 1


def test_failure_pauses_then_reconnects() -> None:
    now = [100.0]
    contexts = [FakeContext(), FakeContext(row("700.HK", "346.4", "340", CLOSE))]
    contexts[0].fail = RuntimeError("connection lost")
    opened: list[FakeContext] = []

    def connect():
        opened.append(contexts[len(opened)])
        return opened[-1]

    provider = lb.LongbridgeProvider(connect, clock=lambda: now[0])
    hk = [item("0700.HK", "hk")]
    with pytest.raises(RuntimeError, match="connection lost"):
        provider.fetch_quotes(hk)
    with pytest.raises(lb.LongbridgeError, match="connection lost"):
        provider.fetch_quotes(hk)
    assert len(opened) == 1  # still pausing

    now[0] += lb.RETRY_SECONDS
    assert provider.fetch_quotes(hk)[0].price == 346.4
    assert len(opened) == 2


def test_a_hanging_connection_is_given_up_on() -> None:
    release = threading.Event()
    provider = lb.LongbridgeProvider(lambda: release.wait(10), connect_timeout=0.05)
    try:
        with pytest.raises(TimeoutError):
            provider.fetch_quotes([item("0700.HK", "hk")])
    finally:
        release.set()


# --- login -----------------------------------------------------------------


@pytest.fixture()
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


@pytest.fixture()
def library(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A stand-in for the longbridge package; `renewable` says whether the stored token still works."""
    state = SimpleNamespace(renewable=True, revoked=0, ports=[])

    class OAuthBuilder:
        def __init__(self, identifier, port=None):
            self.identifier, self.port = identifier, port

        def build(self, open_url):
            state.ports.append(self.port)
            path = Path.home() / ".longbridge/openapi/tokens" / self.identifier
            if not (path.exists() and state.renewable):
                with socket.socket() as callback:
                    callback.bind(("127.0.0.1", self.port))  # fails when the port is taken
                open_url("https://example.test/authorize")
                path.write_text("token")
                path.chmod(0o644)
            return SimpleNamespace(revoke=lambda: setattr(state, "revoked", state.revoked + 1))

    package = types.ModuleType("longbridge")
    package.openapi = types.ModuleType("longbridge.openapi")
    package.openapi.OAuthBuilder = OAuthBuilder
    monkeypatch.setitem(sys.modules, "longbridge", package)
    monkeypatch.setitem(sys.modules, "longbridge.openapi", package.openapi)
    monkeypatch.setattr(lb, "is_installed", lambda: True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        monkeypatch.setattr(lb, "CALLBACK_PORT", probe.getsockname()[1])
    return state


def test_login_then_logout(home: Path, library: SimpleNamespace) -> None:
    lb.client_path().write_text(json.dumps({"client_id": "abc-123"}))
    assert not lb.is_ready()
    assert "longbridge" not in default_provider_factories()

    urls: list[str] = []
    lb.login(urls.append)
    assert urls == ["https://example.test/authorize"]
    assert lb.is_ready()
    assert "longbridge" in default_provider_factories()
    assert lb.token_path().stat().st_mode & 0o777 == 0o600
    assert lb.token_path().parent.stat().st_mode & 0o777 == 0o700

    assert lb.logout() is True
    assert library.revoked == 1
    assert not lb.is_ready()
    assert lb.logout() is False


def test_background_use_never_starts_a_browser_login(home: Path, library: SimpleNamespace) -> None:
    lb.client_path().write_text(json.dumps({"client_id": "abc-123"}))
    with pytest.raises(lb.LoginRequired):
        lb._stored_login()
    assert library.ports == []

    lb.login(lambda url: None)
    library.renewable = False
    with pytest.raises(lb.LoginRequired):
        lb._stored_login()
    # Refused by the occupied port, not by reaching the browser step.
    assert library.ports[-1] != lb.CALLBACK_PORT


def test_a_client_id_that_is_not_a_plain_name_is_ignored() -> None:
    lb.client_path().write_text(json.dumps({"client_id": "../../etc/passwd"}))
    assert lb.client_id() is None
    assert lb.token_path() is None

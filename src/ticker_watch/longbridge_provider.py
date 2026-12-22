"""Real-time US and Hong Kong quotes from the Longbridge OpenAPI.

Optional: it needs the ``longbridge`` package and a Longbridge account, and is
used once the user has run ``ticker-watch longbridge login``. Only quote calls
are made, and the login asks for no account or trading access.

The login is OAuth. What is kept on disk:

* ``longbridge-oauth.json`` in the config directory: the id this machine
  registered with Longbridge. It grants nothing by itself.
* ``~/.longbridge/openapi/tokens/<client id>``: the token, written and renewed by
  the Longbridge library. A renewal also extends how long the login lasts, so it
  only runs out after about a month without use.

One request returns every symbol, with a separate price for the regular,
pre-market, post-market and overnight session of a US stock.
"""

import importlib.util
import json
import os
import re
import socket
import threading
import time
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from ticker_watch.models import InstrumentConfig, Quote
from ticker_watch.sessions import market_state
from ticker_watch.symbols import default_name

SOURCE = "longbridge"
CLIENT_FILENAME = "longbridge-oauth.json"
REGISTER_URL = "https://openapi.longbridge.com/oauth2/register"
CALLBACK_PORT = 60355

# The first request also connects, and may renew the login.
CONNECT_TIMEOUT_SECONDS = 15.0
REQUEST_TIMEOUT_SECONDS = 4.0
# Pause before trying again after a failure, doubled up to the maximum.
RETRY_SECONDS = 5.0
MAX_RETRY_SECONDS = 60.0

_INDEX_CODES: dict[str, str] = {
    "^HSI": "HSI.HK",
    "^HSTECH": "HSTECH.HK",
    "^HSCEI": "HSCEI.HK",
}
_US_SYMBOL = re.compile(r"[A-Z0-9]+(?:-[A-Z0-9]+)?")
_SESSION_FIELDS = {
    "pre": "pre_market_quote",
    "post": "post_market_quote",
    "overnight": "overnight_quote",
}


class LongbridgeError(RuntimeError):
    pass


class LoginRequired(LongbridgeError):
    def __init__(self) -> None:
        super().__init__(
            "the Longbridge login could not be used; if this lasts, run `ticker-watch longbridge login`"
        )


def longbridge_code(item: InstrumentConfig) -> str | None:
    """Map a config symbol to Longbridge's code, or None when it is not taken from Longbridge."""
    symbol = item.symbol
    if item.type == "us":
        # Yahoo writes share classes with a dash (BRK-B), Longbridge with a dot.
        return f"{symbol.replace('-', '.')}.US" if _US_SYMBOL.fullmatch(symbol) else None
    if item.type == "hk":
        digits = symbol.removesuffix(".HK")
        return f"{digits.lstrip('0') or '0'}.HK" if digits.isdigit() else None
    if item.type == "index":
        return _INDEX_CODES.get(symbol)
    return None


class LongbridgeProvider:
    """Polls Longbridge. Safe to share between threads.

    The library's calls can block for half a minute on a dead connection, so each
    runs in its own thread and is given up on after a few seconds. After a failure
    the connection is rebuilt, and calls fail at once until the retry pause is over.
    """

    source = SOURCE

    def __init__(
        self,
        connect: Callable[[], Any] | None = None,
        *,
        connect_timeout: float = CONNECT_TIMEOUT_SECONDS,
        request_timeout: float = REQUEST_TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._connect = connect or connect_quotes
        self._connect_timeout = connect_timeout
        self._request_timeout = request_timeout
        self._clock = clock
        self._lock = threading.Lock()
        self._connect_lock = threading.Lock()
        self._context: Any = None
        self._details: dict[str, tuple[str | None, str | None]] = {}
        self._failures = 0
        self._retry_at = 0.0
        self._last_error = ""

    def fetch_quotes(self, instruments: Iterable[InstrumentConfig]) -> list[Quote]:
        items = list(instruments)
        codes = {item.symbol: longbridge_code(item) for item in items}
        wanted = list(dict.fromkeys(code for code in codes.values() if code))
        rows = self._request(wanted) if wanted else {}

        now = datetime.now(timezone.utc)
        quotes = []
        for item in items:
            code = codes[item.symbol]
            row = rows.get(code) if code else None
            quote = row_to_quote(item, row, now, *self._details.get(code, (None, None))) if row else None
            quotes.append(quote or _error_quote(item, "not available from longbridge", now))
        return quotes

    def _request(self, codes: list[str]) -> dict[str, Any]:
        with self._lock:
            if self._clock() < self._retry_at:
                raise LongbridgeError(self._last_error)
            timeout = self._request_timeout if self._context is not None else self._connect_timeout

        outcome: dict[str, Any] = {}

        def work() -> None:
            try:
                context = self._get_context()
                outcome["context"] = context
                outcome["rows"] = {row.symbol: row for row in context.quote(codes)}
                self._load_details(context, codes)
            except BaseException as exc:  # noqa: BLE001 - re-raised in the calling thread
                outcome["error"] = exc

        thread = threading.Thread(target=work, name="ticker-watch-longbridge-call", daemon=True)
        thread.start()
        thread.join(timeout)

        # Names are a nicety: prices that arrived are used even if the names are still loading.
        if "rows" in outcome:
            with self._lock:
                self._failures = 0
            return outcome["rows"]
        error = outcome.get("error") or TimeoutError(f"Longbridge did not answer within {timeout:g}s")
        self._failed(outcome.get("context"), error)
        raise error

    def _get_context(self) -> Any:
        with self._connect_lock:
            with self._lock:
                if self._context is not None:
                    return self._context
            context = self._connect()
            with self._lock:
                self._context = context
            return context

    def _failed(self, context: Any, error: BaseException) -> None:
        with self._lock:
            # Another thread may have reconnected meanwhile; leave its connection alone.
            if context is None or self._context is context:
                self._context = None
            pause = min(RETRY_SECONDS * 2**self._failures, MAX_RETRY_SECONDS)
            self._failures = min(self._failures + 1, 10)
            self._retry_at = self._clock() + pause
            self._last_error = str(error) or error.__class__.__name__

    def _load_details(self, context: Any, codes: list[str]) -> None:
        missing = [code for code in codes if code not in self._details]
        if not missing:
            return
        try:
            found = {info.symbol: (info.name_en or None, info.currency or None) for info in context.static_info(missing)}
        except Exception:
            return
        self._details.update({code: found.get(code, (None, None)) for code in missing})


def row_to_quote(
    item: InstrumentConfig,
    row: Any,
    now: datetime,
    name: str | None = None,
    currency: str | None = None,
) -> Quote | None:
    """Turn a Longbridge row into a Quote, or None when it carries no usable price.

    The newest price among the sessions wins. Each one brings the close it is
    measured from: for a pre-market, post-market or overnight price that is the last
    regular close.
    """
    prints = [(None, row)]
    if item.type == "us":
        prints += [(session, getattr(row, field, None)) for session, field in _SESSION_FIELDS.items()]
    candidates = []
    for session, data in prints:
        price = _number(getattr(data, "last_done", None))
        moment = _utc(getattr(data, "timestamp", None))
        if price and price > 0 and moment is not None:
            candidates.append((moment, session, price, _number(data.prev_close)))
    if not candidates:
        return None
    quote_time, session, price, previous_close = max(candidates, key=lambda candidate: candidate[0])

    change = change_percent = None
    if previous_close:
        change = price - previous_close
        change_percent = change / previous_close * 100
    own_name = item.name if item.name != item.symbol else None
    return Quote(
        symbol=item.symbol,
        name=own_name or default_name(item.symbol) or name or item.symbol,
        type=item.type,
        currency=currency or ("USD" if item.type == "us" else "HKD"),
        price=price,
        previous_close=previous_close or None,
        change=change,
        change_percent=change_percent,
        market_state=market_state(item.symbol, item.type, now=now, quote_time=quote_time, session=session),
        session=session,
        quote_time=quote_time,
        updated_at=now,
        source=SOURCE,
    )


# --- login -----------------------------------------------------------------


def is_installed() -> bool:
    return importlib.util.find_spec("longbridge") is not None


def is_ready() -> bool:
    """True when Longbridge can be used: the package is there and the user has logged in."""
    path = token_path()
    return path is not None and path.exists() and is_installed()


def client_path() -> Path:
    from ticker_watch.config import config_dir_path

    return config_dir_path() / CLIENT_FILENAME


def client_id() -> str | None:
    try:
        value = json.loads(client_path().read_text(encoding="utf-8")).get("client_id")
    except (OSError, ValueError, AttributeError):
        return None
    # It becomes a file name below.
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]+", value) else None


def token_path() -> Path | None:
    """Where the Longbridge library keeps this client's token."""
    identifier = client_id()
    return Path.home() / ".longbridge" / "openapi" / "tokens" / identifier if identifier else None


def connect_quotes() -> Any:
    """Open a quote connection with the stored login. Never starts a browser login."""
    from longbridge.openapi import Config, QuoteContext

    config = Config.from_oauth(
        _stored_login(), enable_overnight=True, enable_print_quote_packages=False
    )
    return QuoteContext(config)


def login(open_url: Callable[[str], None]) -> None:
    """Log in through the browser, unless the stored login still works. Blocks until approved."""
    from longbridge.openapi import OAuthBuilder

    identifier = client_id() or _register_client()
    folder = Path.home() / ".longbridge" / "openapi" / "tokens"
    # The library writes the token readable by everyone; keep other users out of the folder.
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    OAuthBuilder(identifier, CALLBACK_PORT).build(open_url)
    _protect(folder / identifier)


def logout() -> bool:
    """Drop the login here and, when reachable, at Longbridge. False if there was none."""
    path = token_path()
    if path is None or not path.exists():
        return False
    try:
        _stored_login().revoke()
    except Exception:
        # Offline or already expired: removing the file is what counts on this machine.
        pass
    path.unlink(missing_ok=True)
    return True


def _stored_login() -> Any:
    from longbridge.openapi import OAuthBuilder

    path = token_path()
    if path is None or not path.exists():
        raise LoginRequired()
    with _occupied_port() as port:
        try:
            # Renews the token when it is due. If that is refused the library turns to a
            # browser login, which needs its callback port: with the port taken it gives
            # up at once instead of waiting minutes for a page nobody asked for.
            handle = OAuthBuilder(path.name, port).build(lambda url: None)
        except Exception as exc:
            raise LoginRequired() from exc
    _protect(path)
    return handle


@contextmanager
def _occupied_port() -> Iterator[int]:
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        yield holder.getsockname()[1]


def _register_client() -> str:
    body = {
        "redirect_uris": [f"http://localhost:{CALLBACK_PORT}/callback"],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "client_name": "ticker-watch",
    }
    from ticker_watch.tencent_provider import _ssl_context

    request = urllib.request.Request(
        REGISTER_URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=20, context=_ssl_context()) as response:
        answer = json.load(response)
    path = client_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        json.dump(answer, file, indent=2)
    identifier = client_id()
    if identifier is None:
        raise LongbridgeError("Longbridge did not return a client id")
    return identifier


def _protect(path: Path) -> None:
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _error_quote(item: InstrumentConfig, error: str, now: datetime) -> Quote:
    return Quote(
        symbol=item.symbol,
        name=item.name or item.symbol,
        type=item.type,
        market_state="ERROR",
        updated_at=now,
        source=SOURCE,
        error=error,
    )


def _number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _utc(value: Any) -> datetime | None:
    # The library returns naive datetimes in this machine's time zone, which is also
    # what astimezone() assumes for a naive value.
    return value.astimezone(timezone.utc) if isinstance(value, datetime) else None

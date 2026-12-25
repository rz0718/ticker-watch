import errno
import logging
import logging.handlers
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from ticker_watch import autostart
from ticker_watch.app import build_cache
from ticker_watch.cache import (
    CacheNotFoundError,
    CacheReadError,
    cache_dir_path,
    is_stale,
    log_file_path,
    pid_file_path,
    read_cache,
    write_cache,
)
from ticker_watch.config import load_config
from ticker_watch.engine import QuoteEngine, QuoteProvider
from ticker_watch.models import AppConfig, InstrumentConfig, Quote
from ticker_watch.sessions import weekend_start

# The first cycle waits for every source so the first cache written is complete.
FIRST_CYCLE_WAIT_SECONDS = 20.0
# Later cycles never hold the cache back for a slow source.
MAX_CYCLE_WAIT_SECONDS = 5.0
DEFAULT_REFRESH_SECONDS = 5
LOG_MAX_BYTES = 512 * 1024
# How long launchd gets to bring the daemon up.
AUTOSTART_WAIT_SECONDS = 10.0


@dataclass(frozen=True)
class DaemonState:
    running: bool
    pid: int | None
    cache_updated_at: datetime | None
    cache_stale: bool | None


def _now() -> datetime:
    # Indirection so tests can pick the day of the week.
    return datetime.now(timezone.utc)


def run_daemon_loop(
    *,
    provider: QuoteProvider | None = None,
    iterations: int | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    logger = _logger()
    engine: QuoteEngine | None = None
    engine_config: AppConfig | None = None
    watched: AppConfig | None = None
    known_errors: dict[str, str | None] = {}
    # What was last shown per symbol. None until the first cycle.
    last: dict[str, Quote] | None = None
    paused: list[str] = []
    last_failure: str | None = None
    completed = 0

    try:
        while True:
            cycle_started = time.monotonic()
            refresh_seconds = DEFAULT_REFRESH_SECONDS
            try:
                config = load_config()
                refresh_seconds = config.refresh_seconds
                if config != watched:
                    watched = config
                    known_errors = {}
                now = _now()
                if last is None:
                    # A daemon started during the weekend need not fetch what is already final.
                    last = _held_quotes(config, _cached_quotes(), now)
                held = _held_quotes(config, last, now)
                if list(held) != paused:
                    paused = list(held)
                    logger.info("paused for the weekend: %s", " ".join(paused) or "nothing")

                active = [item for item in config.watchlist if item.symbol not in held]
                active_config = config.model_copy(update={"watchlist": active})
                first_cycle = active_config != engine_config
                if first_cycle:
                    # Config edits (add/remove/config) take effect without a restart, and
                    # so do markets that close or reopen around the weekend.
                    if engine is not None:
                        engine.close()
                        engine = None
                    if active:
                        engine = QuoteEngine(active_config, provider=provider, logger=logger)
                        logger.info("watching %s", engine.describe())
                    engine_config = active_config

                wait = (
                    FIRST_CYCLE_WAIT_SECONDS
                    if first_cycle
                    else min(refresh_seconds * 0.8, MAX_CYCLE_WAIT_SECONDS)
                )
                fetched = engine.refresh(wait=wait) if engine is not None else []
                shown = held | {quote.symbol: _keep_price(quote, last) for quote in fetched}
                quotes = [shown[item.symbol] for item in config.watchlist]
                last = shown
                source = engine.source if engine is not None else _sources(quotes)
                write_cache(build_cache(config, quotes, source))
                _log_changes(logger, fetched, known_errors)
                if last_failure is not None:
                    logger.info("daemon refresh recovered")
                    last_failure = None
            except Exception as exc:
                # A missing or broken config fails every cycle: log it once, not every few seconds.
                failure = f"{exc.__class__.__name__}: {exc}"
                if failure != last_failure:
                    logger.exception("daemon refresh failed")
                    last_failure = failure

            completed += 1
            if iterations is not None and completed >= iterations:
                return
            sleep_fn(max(0.2, refresh_seconds - (time.monotonic() - cycle_started)))
    finally:
        if engine is not None:
            engine.close()


def _cached_quotes() -> dict[str, Quote]:
    try:
        return {quote.symbol: quote for quote in read_cache().quotes}
    except (CacheNotFoundError, CacheReadError):
        return {}


def _held_quotes(config: AppConfig, last: dict[str, Quote], now: datetime) -> dict[str, Quote]:
    """The quotes that stand until their market reopens after the weekend."""
    if not config.weekend_pause:
        return {}
    held = {}
    for item in config.watchlist:
        quote = last.get(item.symbol)
        if quote is not None and _is_final(quote, item, now):
            held[item.symbol] = quote.model_copy(
                update={"name": item.name or quote.name, "market_state": "CLOSED", "paused": True}
            )
    return held


def _is_final(quote: Quote, item: InstrumentConfig, now: datetime) -> bool:
    # A price confirmed before the close (the laptop slept through it) may not be the last one.
    if quote.error or quote.type != item.type:
        return False
    start = weekend_start(item.symbol, item.type, now)
    return start is not None and quote.updated_at >= start


def _keep_price(quote: Quote, last: dict[str, Quote]) -> Quote:
    """A new engine knows no prices yet: until it does, keep the one on display."""
    previous = last.get(quote.symbol)
    if quote.error and previous is not None and not previous.error and previous.type == quote.type:
        return previous.model_copy(update={"paused": False})
    return quote


def _sources(quotes: list[Quote]) -> str:
    return "+".join(dict.fromkeys(quote.source for quote in quotes))


def _log_changes(logger: logging.Logger, quotes: list[Quote], known: dict[str, str | None]) -> None:
    # One line per state change instead of one per cycle: at a 5s refresh the
    # old "wrote cache" line alone was 17,000 lines a day.
    for quote in quotes:
        if quote.symbol in known and known[quote.symbol] == quote.error:
            continue
        if quote.error:
            logger.warning("%s: %s", quote.symbol, quote.error)
        elif quote.symbol in known:
            logger.info("%s: recovered via %s", quote.symbol, quote.source)
        else:
            logger.info("%s: %s via %s", quote.symbol, quote.price, quote.source)
        known[quote.symbol] = quote.error


def start_daemon() -> tuple[int, bool]:
    existing_pid = read_pid()
    if existing_pid and is_daemon_process(existing_pid):
        return existing_pid, False

    if autostart.is_installed():
        autostart.load()
        return _wait_for_daemon(AUTOSTART_WAIT_SECONDS), True

    cache_dir_path().mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", "ticker_watch.cli", "daemon", "run"]
    with log_file_path().open("a", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    write_pid(process.pid)
    return process.pid, True


def claim_pid_file() -> None:
    """Called by `daemon run`: launchd starts it directly, so nobody else records its PID."""
    pid = read_pid()
    if pid is None or pid == os.getpid() or not is_daemon_process(pid):
        write_pid(os.getpid())


def install_autostart() -> int:
    """Start the daemon at every login, beginning now. Returns its PID."""
    autostart.unload()
    stop_daemon()
    autostart.write_plist()
    try:
        return start_daemon()[0]
    except autostart.AutostartError:
        # Without this, `daemon start` would keep going through a launchd that refuses it.
        autostart.remove_plist()
        raise


def uninstall_autostart() -> int | None:
    """Stop starting at login. A running daemon keeps going, under its new PID."""
    was_running = stop_daemon()
    autostart.remove_plist()
    return start_daemon()[0] if was_running else None


def _wait_for_daemon(timeout_seconds: float) -> int:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        pid = read_pid()
        if pid and is_daemon_process(pid):
            return pid
        time.sleep(0.1)
    raise autostart.AutostartError(f"the daemon did not start, see {log_file_path()}")


def stop_daemon(timeout_seconds: float = 5.0) -> bool:
    # launchd would restart a daemon that is merely killed.
    unloaded = autostart.is_installed() and autostart.unload()
    pid = read_pid()
    if pid is None:
        return unloaded
    if not is_daemon_process(pid):
        remove_pid_file()
        return unloaded

    os.kill(pid, signal.SIGTERM)
    if not _wait_for_exit(pid, timeout_seconds):
        # Still alive: do not report "stopped" for a process that keeps running.
        os.kill(pid, signal.SIGKILL)
        _wait_for_exit(pid, 2.0)
    remove_pid_file()
    return True


def _wait_for_exit(pid: int, timeout_seconds: float) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not is_process_running(pid):
            return True
        time.sleep(0.1)
    return not is_process_running(pid)


def get_daemon_state() -> DaemonState:
    pid = read_pid()
    running = bool(pid and is_daemon_process(pid))
    if pid and not running:
        remove_pid_file()
        pid = None

    try:
        cache = read_cache()
        cache_updated_at = cache.updated_at
        cache_stale = is_stale(cache)
    except (CacheNotFoundError, CacheReadError):
        cache_updated_at = None
        cache_stale = None

    return DaemonState(
        running=running,
        pid=pid,
        cache_updated_at=cache_updated_at,
        cache_stale=cache_stale,
    )


def read_pid(path: Path | None = None) -> int | None:
    pid_path = path or pid_file_path()
    if not pid_path.exists():
        return None
    try:
        return int(pid_path.read_text(encoding="utf-8").strip())
    except ValueError:
        return None


def write_pid(pid: int, path: Path | None = None) -> Path:
    pid_path = path or pid_file_path()
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(f"{pid}\n", encoding="utf-8")
    return pid_path


def remove_pid_file(path: Path | None = None) -> None:
    pid_path = path or pid_file_path()
    try:
        pid_path.unlink()
    except FileNotFoundError:
        pass


def is_process_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        return True
    return True


def is_daemon_process(pid: int) -> bool:
    """True when ``pid`` is alive and is a ticker-watch daemon, not a recycled PID."""
    if not is_process_running(pid):
        return False
    try:
        command = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return True
    if not command.strip():
        return True
    return "ticker_watch" in command or "ticker-watch" in command


def _logger() -> logging.Logger:
    log_path = log_file_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("ticker_watch.daemon")
    if not logger.handlers:
        handler = logging.handlers.RotatingFileHandler(
            log_path, maxBytes=LOG_MAX_BYTES, backupCount=1, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger

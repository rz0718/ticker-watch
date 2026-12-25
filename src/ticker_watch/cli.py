import time
from contextlib import contextmanager
from typing import Annotated, Iterator

from pydantic import ValidationError
from rich.console import Console
import typer

from ticker_watch.cache import CacheNotFoundError, CacheReadError, read_cache
from ticker_watch.config import (
    PRESETS,
    ConfigNotFoundError,
    add_instruments,
    init_config,
    load_config,
    remove_instrument,
    resolve_instrument,
    update_settings,
)
from ticker_watch.models import INSTRUMENT_TYPES, PROVIDER_NAMES
from ticker_watch.render import STATUS_FORMATS, render_compact_status, render_quotes_table

# The engine, providers and daemon are imported inside the commands that need
# them: `status` runs once a second from a status bar and must start fast.

app = typer.Typer(help="Real-time terminal quote monitor for US, Hong Kong and Japan stocks, gold and crypto.")
daemon_app = typer.Typer(help="Manage the background cache refresh process.")
longbridge_app = typer.Typer(help="Log in to Longbridge, an optional source for US and Hong Kong prices.")
console = Console()


@app.callback()
def main() -> None:
    """Monitor configured symbols in the terminal."""


@app.command("init")
def init_command(
    force: Annotated[bool, typer.Option("--force", help="Overwrite existing config.")] = False,
) -> None:
    path, created = init_config(force=force)
    if created:
        console.print(f"Created config: {path}")
    else:
        console.print(f"Config already exists: {path}")


@app.command("list")
def list_command() -> None:
    from rich.table import Table

    config = _load_config_or_exit()
    table = Table(
        title=f"ticker-watch watchlist    provider={config.provider} "
        f"refresh={config.refresh_seconds}s stream={'on' if config.stream else 'off'}"
    )
    table.add_column("Symbol")
    table.add_column("Name")
    table.add_column("Type")
    for item in config.watchlist:
        table.add_row(item.symbol, item.name or item.symbol, item.type)
    console.print(table)


@app.command("once")
def once_command() -> None:
    from ticker_watch.app import fetch_once
    from ticker_watch.daemon import get_daemon_state

    try:
        state = get_daemon_state()
        if state.running and state.cache_stale is False:
            # The daemon's cache is at least as fresh and also carries stream ticks.
            cache = read_cache()
        else:
            cache = fetch_once()
    except (ConfigNotFoundError, ValidationError, CacheReadError) as exc:
        console.print(f"ticker-watch: {exc}")
        raise typer.Exit(1) from exc
    console.print(render_quotes_table(cache))


@app.command("watch")
def watch_command() -> None:
    """Live table. Follows the daemon's cache when it is running, else fetches itself."""
    from rich.live import Live

    from ticker_watch.app import build_cache
    from ticker_watch.cache import write_cache
    from ticker_watch.daemon import get_daemon_state
    from ticker_watch.engine import QuoteEngine

    config = _load_config_or_exit()
    engine = None
    try:
        if get_daemon_state().running:
            # One fetcher is enough: just redraw whatever the daemon writes.
            with Live(render_quotes_table(_read_cache_or_exit()), refresh_per_second=2) as live:
                while True:
                    time.sleep(1)
                    try:
                        live.update(render_quotes_table(read_cache()))
                    except (CacheNotFoundError, CacheReadError):
                        continue
        else:
            engine = QuoteEngine(config)
            cache = build_cache(config, engine.refresh(wait=20.0), engine.source)
            write_cache(cache)
            with Live(render_quotes_table(cache), refresh_per_second=2) as live:
                while True:
                    time.sleep(config.refresh_seconds)
                    cache = build_cache(config, engine.refresh(wait=1.0), engine.source)
                    write_cache(cache)
                    live.update(render_quotes_table(cache))
    except KeyboardInterrupt:
        console.print("Stopped")
    finally:
        if engine is not None:
            engine.close()


@app.command("status")
def status_command(
    compact: Annotated[bool, typer.Option("--compact", help="Print compact one-line status (the default).")] = False,
    max_symbols: Annotated[
        int | None,
        typer.Option("--max-symbols", min=1, help="Maximum number of symbols to show."),
    ] = None,
    show_stale: Annotated[
        bool,
        typer.Option("--show-stale/--no-show-stale", help="Prefix the line with STALE when the cache is old."),
    ] = True,
    rotate: Annotated[
        bool,
        typer.Option("--rotate", help="Rotate the visible symbol window when --max-symbols is set."),
    ] = False,
    rotate_seconds: Annotated[
        int,
        typer.Option("--rotate-seconds", min=1, help="Seconds before rotating to the next symbol window."),
    ] = 5,
    marquee: Annotated[
        bool,
        typer.Option("--marquee", help="Scroll the compact status from right to left."),
    ] = False,
    marquee_width: Annotated[
        int,
        typer.Option("--marquee-width", min=1, help="Fixed width for --marquee output."),
    ] = 90,
    marquee_step: Annotated[
        int,
        typer.Option("--marquee-step", min=1, help="Characters to move per second in --marquee mode."),
    ] = 1,
    fmt: Annotated[
        str,
        typer.Option(
            "--format",
            "-f",
            help="plain, ansi (terminal colours), tmux (tmux colours), "
            "hud (JSON label for claude-hud) or json (the whole cache).",
        ),
    ] = "plain",
    names: Annotated[
        bool,
        typer.Option("--names", help="Show configured names instead of symbols (Tencent, not 0700.HK)."),
    ] = False,
) -> None:
    _ = compact
    if fmt not in STATUS_FORMATS:
        typer.echo(f"ticker-watch: --format must be one of: {', '.join(STATUS_FORMATS)}", err=True)
        raise typer.Exit(2)
    try:
        cache = read_cache()
    except CacheNotFoundError:
        _status_message("no cache yet, run `ticker-watch daemon start` or `ticker-watch once`", fmt)
        return
    except CacheReadError:
        _status_message("cache unreadable, run `ticker-watch once`", fmt)
        return
    if fmt == "json":
        typer.echo(cache.model_dump_json(indent=2))
        return
    typer.echo(
        render_compact_status(
            cache,
            max_symbols=max_symbols,
            show_stale=show_stale,
            rotate=rotate,
            rotate_seconds=rotate_seconds,
            marquee=marquee,
            marquee_width=marquee_width,
            marquee_step=marquee_step,
            fmt=fmt,
            names=names,
        ),
        # Status bars read a pipe, where click would otherwise strip the escape codes.
        color=True if fmt == "ansi" else None,
    )


@app.command("config")
def config_command(
    provider: Annotated[
        str | None,
        typer.Option("--provider", help="auto (real-time sources first), yahoo or tencent."),
    ] = None,
    refresh: Annotated[
        int | None,
        typer.Option("--refresh", min=1, help="Seconds between cache refreshes."),
    ] = None,
    stream: Annotated[
        bool | None,
        typer.Option("--stream/--no-stream", help="Overlay streaming ticks: Yahoo (US, crypto) and Coinbase (crypto)."),
    ] = None,
    weekend_pause: Annotated[
        bool | None,
        typer.Option(
            "--weekend-pause/--no-weekend-pause",
            help="Stop fetching each market while it is shut for the weekend. Crypto never pauses.",
        ),
    ] = None,
) -> None:
    """Show the data settings, or change them when options are given."""
    if provider is not None and provider not in PROVIDER_NAMES:
        console.print(f"ticker-watch: --provider must be one of: {', '.join(PROVIDER_NAMES)}")
        raise typer.Exit(1)
    try:
        if provider is None and refresh is None and stream is None and weekend_pause is None:
            config = load_config()
        else:
            config = update_settings(
                provider=provider, refresh_seconds=refresh, stream=stream, weekend_pause=weekend_pause
            )
    except (ConfigNotFoundError, ValidationError) as exc:
        console.print(f"ticker-watch: {exc}")
        raise typer.Exit(1) from exc
    console.print(
        f"provider={config.provider} refresh={config.refresh_seconds}s "
        f"stream={'on' if config.stream else 'off'} "
        f"weekend-pause={'on' if config.weekend_pause else 'off'} symbols={len(config.watchlist)}",
        soft_wrap=True,
    )


@daemon_app.command("run")
def daemon_run_command() -> None:
    from ticker_watch.daemon import claim_pid_file, run_daemon_loop

    claim_pid_file()
    run_daemon_loop()


@daemon_app.command("start")
def daemon_start_command() -> None:
    from ticker_watch.daemon import start_daemon

    with _autostart_errors():
        pid, started = start_daemon()
    if started:
        console.print(f"Started ticker-watch daemon pid={pid}")
    else:
        console.print(f"ticker-watch daemon already running pid={pid}")


@daemon_app.command("stop")
def daemon_stop_command() -> None:
    from ticker_watch.daemon import stop_daemon

    with _autostart_errors():
        stopped = stop_daemon()
    if stopped:
        console.print("Stopped ticker-watch daemon")
    else:
        console.print("ticker-watch daemon was not running")


@daemon_app.command("restart")
def daemon_restart_command() -> None:
    from ticker_watch.daemon import start_daemon, stop_daemon

    with _autostart_errors():
        stop_daemon()
        pid, _ = start_daemon()
    console.print(f"Started ticker-watch daemon pid={pid}")


@daemon_app.command("install")
def daemon_install_command() -> None:
    """Start the daemon at login and restart it if it dies (macOS)."""
    from ticker_watch import autostart
    from ticker_watch.daemon import install_autostart

    if not autostart.is_supported():
        console.print("ticker-watch: starting at login is only supported on macOS")
        raise typer.Exit(1)
    with _autostart_errors():
        pid = install_autostart()
    console.print(f"Started ticker-watch daemon pid={pid}. It will also start at every login.")


@daemon_app.command("uninstall")
def daemon_uninstall_command() -> None:
    """Stop starting the daemon at login. A running daemon keeps running."""
    from ticker_watch import autostart
    from ticker_watch.daemon import uninstall_autostart

    if not autostart.is_installed():
        console.print("ticker-watch: the daemon is not set to start at login")
        raise typer.Exit(1)
    with _autostart_errors():
        pid = uninstall_autostart()
    running = f" It is still running, pid={pid}." if pid else ""
    console.print(f"The daemon no longer starts at login.{running}")


@contextmanager
def _autostart_errors() -> Iterator[None]:
    from ticker_watch.autostart import AutostartError

    try:
        yield
    except AutostartError as exc:
        console.print(f"ticker-watch: {exc}", markup=False, soft_wrap=True)
        raise typer.Exit(1) from exc


@daemon_app.command("status")
def daemon_status_command() -> None:
    from ticker_watch import autostart
    from ticker_watch.daemon import get_daemon_state

    state = get_daemon_state()
    cache_text = _format_cache_state(state.cache_updated_at, state.cache_stale)
    if autostart.is_installed():
        cache_text += " login=on"
    if state.running:
        console.print(f"ticker-watch daemon running pid={state.pid} {cache_text}", soft_wrap=True)
    else:
        console.print(f"ticker-watch daemon stopped {cache_text}", soft_wrap=True)


@longbridge_app.command("login")
def longbridge_login_command() -> None:
    """Log in through the browser. Only quotes are used; leave account and trading access off."""
    from ticker_watch import longbridge_provider

    if not longbridge_provider.is_installed():
        console.print("ticker-watch: the longbridge package is not installed: pip install longbridge")
        raise typer.Exit(1)

    def open_url(url: str) -> None:
        console.print("Approve the login in your browser. Leave account and trading permissions off.")
        typer.echo(url)
        typer.launch(url)

    try:
        longbridge_provider.login(open_url)
    except Exception as exc:
        console.print(f"ticker-watch: Longbridge login failed: {exc}", markup=False)
        raise typer.Exit(1) from exc
    console.print("Logged in to Longbridge. Run `ticker-watch daemon restart` to start using it.")


@longbridge_app.command("status")
def longbridge_status_command() -> None:
    """Check the login and list the quote packages of the account."""
    from ticker_watch import longbridge_provider

    if not longbridge_provider.is_ready():
        console.print("Longbridge: not logged in, US and Hong Kong prices come from Yahoo and Tencent")
        return
    try:
        packages = longbridge_provider.connect_quotes().quote_package_details()
    except Exception as exc:
        console.print(f"Longbridge: {exc}", markup=False)
        raise typer.Exit(1) from exc
    console.print("Longbridge: logged in")
    for package in packages:
        console.print(
            f"  {package.name} until {package.end_at:%Y-%m-%d}: {package.description}",
            markup=False,
            highlight=False,
            soft_wrap=True,
        )


@longbridge_app.command("logout")
def longbridge_logout_command() -> None:
    """Remove the login from this machine and revoke it at Longbridge."""
    from ticker_watch import longbridge_provider

    if longbridge_provider.logout():
        console.print("Logged out of Longbridge. Run `ticker-watch daemon restart` to stop using it.")
    else:
        console.print("Longbridge: not logged in")


@app.command("add")
def add_command(
    symbols: Annotated[
        list[str],
        typer.Argument(help="One or more symbols, e.g. AAPL 700 6525.T GOLD BTC ^HSI."),
    ],
    instrument_type: Annotated[
        str | None,
        typer.Option("--type", help=f"Instrument type: {', '.join(INSTRUMENT_TYPES)}."),
    ] = None,
    name: Annotated[str | None, typer.Option("--name", help="Display name (single symbol only).")] = None,
    force: Annotated[bool, typer.Option("--force", help="Add without checking that the symbol has a price.")] = False,
) -> None:
    """Add symbols to the watchlist, unless no source has a price for them."""
    if instrument_type is not None and instrument_type not in INSTRUMENT_TYPES:
        console.print(f"ticker-watch: --type must be one of: {', '.join(INSTRUMENT_TYPES)}")
        raise typer.Exit(1)
    if name is not None and len(symbols) > 1:
        console.print("ticker-watch: --name can only be used with a single symbol")
        raise typer.Exit(1)
    try:
        config = load_config()
        instruments = [resolve_instrument(symbol, instrument_type, name) for symbol in symbols]
        quotes = {} if force else _check_instruments(config, instruments)
        unknown = [item for item in instruments if (quote := quotes.get(item.symbol)) and quote.error]
        added = [item for item in instruments if item not in unknown]
        if added:
            add_instruments(added)
    except (ConfigNotFoundError, ValidationError) as exc:
        console.print(f"ticker-watch: {exc}")
        raise typer.Exit(1) from exc
    # Only for symbols that were found: there is no point in asking again while offline.
    overnight = _overnight_coverage([item.symbol for item in added if item.type == "us" and quotes.get(item.symbol)])
    for item in added:
        quote = quotes.get(item.symbol)
        if quote:
            note = f" · {_describe(quote)}"
        else:
            note = "" if force else " · could not be checked, no source answered"
        note += _OVERNIGHT_NOTES.get(overnight.get(item.symbol, "skip"), "")
        if item.type == "jp":
            note += " · prices are 15 to 20 minutes behind"
        console.print(f"Added {item.symbol} ({item.type}){note}", highlight=False, markup=False, soft_wrap=True)
    if unknown:
        # Last, because the Orca panel shows the last line.
        console.print(
            f"ticker-watch: no price found for {', '.join(item.symbol for item in unknown)}, not added"
            " (--force adds it anyway)",
            highlight=False,
            markup=False,
            soft_wrap=True,
        )
        raise typer.Exit(1)


def _check_instruments(config, instruments):
    from ticker_watch.check import check_instruments

    return check_instruments(config, instruments)


def _describe(quote) -> str:
    from ticker_watch.render import format_price

    price = format_price(quote.price)
    return f"{quote.name} {price}" if quote.name and quote.name != quote.symbol else price


_OVERNIGHT_NOTES = {
    True: " · overnight: yes",
    False: " · overnight: no, shows the post-market close",
    None: " · overnight: unknown until the US overnight session",
}


def _overnight_coverage(symbols: list[str]) -> dict[str, bool | None]:
    """Ask Yahoo whether it has overnight prices for the US symbols just added."""
    from ticker_watch import longbridge_provider

    # With Longbridge the prices do not come from Yahoo, so its coverage says nothing.
    if not symbols or longbridge_provider.is_ready():
        return {}
    try:
        from ticker_watch.yahoo_provider import overnight_coverage

        return overnight_coverage(symbols)
    except Exception:
        # Offline or refused: the symbol is added all the same.
        return {}


@app.command("preset")
def preset_command(
    names: Annotated[
        list[str] | None,
        typer.Argument(help=f"Groups to add: {', '.join(PRESETS)}, or all."),
    ] = None,
) -> None:
    """Add a ready-made group of symbols. Symbols already on the watchlist are left alone."""
    if not names:
        for preset, items in PRESETS.items():
            console.print(f"{preset}: {' '.join(item.symbol for item in items)}", highlight=False)
        return
    wanted = list(PRESETS) if "all" in names else names
    unknown = [preset for preset in wanted if preset not in PRESETS]
    if unknown:
        console.print(f"ticker-watch: unknown preset {', '.join(unknown)} (choose from {', '.join(PRESETS)}, all)")
        raise typer.Exit(1)
    try:
        before = {item.symbol for item in load_config().watchlist}
        config = add_instruments([item for preset in wanted for item in PRESETS[preset]], replace=False)
    except (ConfigNotFoundError, ValidationError) as exc:
        console.print(f"ticker-watch: {exc}")
        raise typer.Exit(1) from exc
    added = [item.symbol for item in config.watchlist if item.symbol not in before]
    console.print(f"Added {len(added)} symbols: {' '.join(added) or '-'}", highlight=False)


@app.command("remove")
def remove_command(symbol: str) -> None:
    try:
        before = load_config()
        after = remove_instrument(symbol)
    except (ConfigNotFoundError, ValidationError) as exc:
        console.print(f"ticker-watch: {exc}")
        raise typer.Exit(1) from exc
    removed = [item.symbol for item in before.watchlist if item not in after.watchlist]
    if not removed:
        console.print(f"ticker-watch: {symbol.strip().upper()} is not on the watchlist", highlight=False)
        raise typer.Exit(1)
    console.print(f"Removed {' '.join(removed)}", highlight=False)


def _load_config_or_exit():
    try:
        return load_config()
    except (ConfigNotFoundError, ValidationError) as exc:
        console.print(f"ticker-watch: {exc}")
        raise typer.Exit(1) from exc


def _read_cache_or_exit():
    try:
        return read_cache()
    except (CacheNotFoundError, CacheReadError) as exc:
        console.print(f"ticker-watch: {exc}")
        raise typer.Exit(1) from exc


def _status_message(message: str, fmt: str) -> None:
    import json

    if fmt == "hud":
        typer.echo(json.dumps({"label": "ticker: no data"}))
    elif fmt == "json":
        typer.echo(json.dumps({"error": message}))
    else:
        typer.echo(f"ticker-watch: {message}")


def _format_cache_state(updated_at, stale) -> str:
    if updated_at is None:
        return "cache=missing"
    marker = "stale" if stale else "fresh"
    return f"cache={marker} updated={updated_at.astimezone().strftime('%Y-%m-%d %H:%M:%S')}"


app.add_typer(daemon_app, name="daemon")
app.add_typer(longbridge_app, name="longbridge")


if __name__ == "__main__":
    app()

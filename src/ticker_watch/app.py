from datetime import datetime, timezone

from ticker_watch.cache import write_cache
from ticker_watch.config import load_config
from ticker_watch.engine import QuoteEngine, QuoteProvider
from ticker_watch.models import AppConfig, Quote, QuoteCache

# How long a one-shot fetch waits for every source before printing what it has.
FETCH_TIMEOUT_SECONDS = 20.0


def build_cache(config: AppConfig, quotes: list[Quote], source: str) -> QuoteCache:
    return QuoteCache(
        updated_at=datetime.now(timezone.utc),
        refresh_seconds=config.refresh_seconds,
        source=source,
        quotes=quotes,
    )


def fetch_once(config: AppConfig | None = None, provider: QuoteProvider | None = None) -> QuoteCache:
    resolved_config = config or load_config()
    # No stream for a single snapshot: it would be torn down before it delivered much.
    engine = QuoteEngine(resolved_config, provider=provider, stream_factory=None)
    try:
        quotes = engine.refresh(wait=FETCH_TIMEOUT_SECONDS)
        cache = build_cache(resolved_config, quotes, engine.source)
    finally:
        engine.close()
    write_cache(cache)
    return cache

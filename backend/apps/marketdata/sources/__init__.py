from django.conf import settings

from .base import Action, DayBar, MarketDataSource, MinBar, SourceError


def get_source(name: str | None = None, fast: bool = False) -> MarketDataSource:
    """fast=True: short timeout and no retries, for refreshes on the request path (orders)."""
    name = (name or settings.MARKET_DATA_SOURCE).lower()
    if name == "yahoo":
        from .yahoo import YahooSource

        return YahooSource(timeout=4.0, retries=0) if fast else YahooSource(timeout=10.0, retries=1)
    if name == "kite":
        from .kite import KiteSource

        return KiteSource()
    raise SourceError(f"Unknown MARKET_DATA_SOURCE '{name}'")


__all__ = ["Action", "DayBar", "MarketDataSource", "MinBar", "SourceError", "get_source"]

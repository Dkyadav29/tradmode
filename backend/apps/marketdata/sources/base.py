"""Market-data source adapter interface.

Every vendor (Yahoo for development, Kite Connect, a licensed exchange-data vendor
later) implements `MarketDataSource`. The rest of the backend only sees these
dataclasses, so switching vendors is a settings change (MARKET_DATA_SOURCE).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime


class SourceError(Exception):
    pass


@dataclass(frozen=True)
class DayBar:
    date: date
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass(frozen=True)
class MinBar:
    ts: datetime  # timezone-aware bar start
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass(frozen=True)
class Action:
    ex_date: date
    type: str  # SPLIT | DIVIDEND
    ratio: str = ""
    amount: float | None = None


class MarketDataSource:
    name = "base"
    #: How the UI labels prices from this source when the feed is fresh.
    fresh_kind = "delayed"
    label = ""
    note = ""

    def ticker(self, instrument) -> str:
        sym = (instrument.source_symbols or {}).get(self.name)
        if not sym:
            raise SourceError(f"{instrument.symbol} has no '{self.name}' ticker configured")
        return sym

    def fetch_daily(self, instrument, start: date, end: date | None = None) -> tuple[list[DayBar], list[Action]]:
        raise NotImplementedError

    def fetch_intraday(self, instrument, days: int) -> list[MinBar]:
        raise NotImplementedError

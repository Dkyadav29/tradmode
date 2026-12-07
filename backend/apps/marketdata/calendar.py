"""Session calendars for each supported market.

IN = NSE/BSE (Asia/Kolkata, 09:15–15:30), US = NYSE/Nasdaq (America/New_York, 09:30–16:00).
Functions default to IN so existing call sites keep their meaning.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
ET = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class MarketSpec:
    code: str
    name: str
    tz: ZoneInfo
    tz_label: str
    holiday_exchange: str
    pre_open: time
    open: time
    close: time
    currency: str
    eod_after: time


MARKETS: dict[str, MarketSpec] = {
    "IN": MarketSpec("IN", "India (NSE/BSE)", IST, "IST", "NSE", time(9, 0), time(9, 15), time(15, 30), "INR", time(16, 0)),
    "US": MarketSpec("US", "United States (NYSE/Nasdaq)", ET, "ET", "NYSE", time(4, 0), time(9, 30), time(16, 0), "USD", time(16, 30)),
}
DEFAULT_MARKET = "IN"
OPEN = MARKETS["IN"].open
CLOSE = MARKETS["IN"].close
PRE_OPEN = MARKETS["IN"].pre_open


def spec(market: str | None) -> MarketSpec:
    return MARKETS.get((market or DEFAULT_MARKET).upper(), MARKETS[DEFAULT_MARKET])


def now_local(market: str = DEFAULT_MARKET) -> datetime:
    return datetime.now(spec(market).tz)


def today_local(market: str = DEFAULT_MARKET) -> date:
    return now_local(market).date()


def now_ist() -> datetime:
    return now_local("IN")


def today_ist() -> date:
    return today_local("IN")


def _holidays(exchange: str) -> dict[date, str]:
    from django.core.cache import cache

    from .models import MarketHoliday

    key = f"md:holidays:{exchange}"
    hit = cache.get(key)
    if hit is None:
        hit = {h.date: h.name for h in MarketHoliday.objects.filter(exchange=exchange)}
        cache.set(key, hit, 3600)
    return hit


def clear_holiday_cache() -> None:
    from django.core.cache import cache

    for m in MARKETS.values():
        cache.delete(f"md:holidays:{m.holiday_exchange}")


def holiday_name(d: date, market: str = DEFAULT_MARKET) -> str | None:
    return _holidays(spec(market).holiday_exchange).get(d)


# Full regular sessions held on a weekend (the exchange announces these case by case). Muhurat sessions are not
# listed: they are one-hour special sessions and their bars are dropped from the daily history.
SPECIAL_SESSIONS: dict[str, dict[date, str]] = {
    "NSE": {
        date(2020, 11, 14): "Muhurat trading 2020 (Saturday; 377 stocks have bars, kept for continuity)",
        date(2025, 2, 1): "Union Budget 2025-26 (Saturday session)",
    },
}


def is_holiday(d: date, market: str = DEFAULT_MARKET) -> bool:
    return holiday_name(d, market) is not None


def is_special_session(d: date, market: str = DEFAULT_MARKET) -> bool:
    return d in SPECIAL_SESSIONS.get(spec(market).holiday_exchange, {})


def is_trading_day(d: date, market: str = DEFAULT_MARKET) -> bool:
    if is_special_session(d, market):
        return True
    return d.weekday() < 5 and holiday_name(d, market) is None


def market_session(at: datetime | None = None, market: str = DEFAULT_MARKET) -> dict:
    m = spec(market)
    at = (at or datetime.now(m.tz)).astimezone(m.tz)
    d, t = at.date(), at.time()
    hours = f"{m.open:%H:%M}–{m.close:%H:%M} {m.tz_label}"
    base = {"market": m.code, "date": d.isoformat(), "timezone": str(m.tz), "open": f"{m.open:%H:%M}", "close": f"{m.close:%H:%M}"}
    if not is_trading_day(d, m.code):
        name = holiday_name(d, m.code)
        return {**base, "state": "CLOSED", "label": "Market closed", "detail": f"Holiday: {name}" if name else "Weekend"}
    if m.pre_open <= t < m.open:
        return {**base, "state": "PRE_OPEN", "label": "Pre-open" if m.code == "IN" else "Pre-market", "detail": f"Opens {m.open:%H:%M} {m.tz_label}"}
    if m.open <= t < m.close:
        return {**base, "state": "OPEN", "label": "Market open", "detail": hours}
    return {**base, "state": "CLOSED", "label": "Market closed", "detail": f"Regular session {hours}"}


def is_market_open(at: datetime | None = None, market: str = DEFAULT_MARKET) -> bool:
    return market_session(at, market)["state"] == "OPEN"


def session_close_dt(d: date, market: str = DEFAULT_MARKET) -> datetime:
    m = spec(market)
    return datetime.combine(d, m.close, tzinfo=m.tz)


def wall_epoch(ts: datetime, market: str = DEFAULT_MARKET) -> int:
    """Epoch seconds of the exchange's local wall-clock time encoded as if it were UTC (the frontend's intraday time format)."""
    local = ts.astimezone(spec(market).tz)
    return int(local.timestamp() + local.utcoffset().total_seconds())


def ist_wall_epoch(ts: datetime) -> int:
    return wall_epoch(ts, "IN")


def in_regular_session(ts: datetime, market: str = DEFAULT_MARKET) -> bool:
    m = spec(market)
    t = ts.astimezone(m.tz).time()
    return m.open <= t < m.close


def next_trading_day(d: date, market: str = DEFAULT_MARKET) -> date:
    """First trading day on or after d."""
    for _ in range(30):
        if is_trading_day(d, market):
            return d
        d += timedelta(days=1)
    return d


def previous_weekday(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d

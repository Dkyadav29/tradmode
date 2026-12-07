"""Event calendar blackout and event-adjusted volatility (BRD §4 step 3)."""

from __future__ import annotations

from datetime import date, timedelta

from apps.marketdata.calendar import is_trading_day

from .models import MarketEvent


def previous_sessions(d: date, n: int, market: str = "IN") -> list[date]:
    out, cur = [], d
    while len(out) < n:
        cur -= timedelta(days=1)
        if is_trading_day(cur, market):
            out.append(cur)
        if (d - cur).days > 60:
            break
    return out


def next_sessions(d: date, n: int, market: str = "IN") -> list[date]:
    out, cur = [], d
    while len(out) < n:
        cur += timedelta(days=1)
        if is_trading_day(cur, market):
            out.append(cur)
        if (cur - d).days > 60:
            break
    return out


def blackout_event(session_date: date, events=None, market: str = "IN") -> MarketEvent | None:
    """The event whose blackout window (sessions before + the session of) contains `session_date`, if any."""
    events = list(events) if events is not None else list(MarketEvent.objects.filter(market=market, date__gte=session_date - timedelta(days=14), date__lte=session_date + timedelta(days=14)))
    for ev in events:
        window = set(previous_sessions(ev.date, ev.blackout_sessions_before, market))
        if ev.blackout_session_of:
            window.add(ev.date)
        if session_date in window:
            return ev
    return None


def adjusted_vix(vix: float, session_date: date, sessions_before: int = 3, events=None, market: str = "IN") -> dict:
    """VIX x (1 + event_weight) when a binary event falls within the next `sessions_before` sessions."""
    events = list(events) if events is not None else list(MarketEvent.objects.filter(market=market, date__gt=session_date, date__lte=session_date + timedelta(days=21)))
    upcoming = set(next_sessions(session_date, sessions_before, market))
    weight, hit = 0.0, None
    for ev in events:
        if ev.date in upcoming and ev.weight > weight:
            weight, hit = ev.weight, ev
    return {"vix": vix, "adjusted": vix * (1 + weight), "weight": weight, "event": hit.name if hit else None, "eventDate": hit.date.isoformat() if hit else None}


def volatility_gate(adjusted: float, regime: str, bands: dict, reduce_factor: float) -> dict:
    """ok / reduce / veto against the regime-specific band. Up to 10% above the band = reduce size; beyond = veto."""
    band = bands.get(regime) if bands else None
    if band is None:
        band = bands.get("default") if bands else None
    if band is None:
        return {"action": "ok", "band": None, "multiplier": 1.0}
    if adjusted <= band:
        return {"action": "ok", "band": band, "multiplier": 1.0}
    if adjusted <= band * 1.10:
        return {"action": "reduce", "band": band, "multiplier": reduce_factor}
    return {"action": "veto", "band": band, "multiplier": 0.0}

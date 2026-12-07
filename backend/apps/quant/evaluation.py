"""EVALUATE step: score past BUY decisions against what the market did next.

Outcome per decision (one per symbol/session/strategy; repeats are ignored):
  NOT_FILLED  the next session never traded at or below the limit
  T1_FIRST    after the fill, Target 1 was reached before the stop
  STOP_FIRST  the stop was touched first (a bar touching both counts as STOP_FIRST)
  EXPIRED     neither within the horizon
Brier score and reliability bins compare forecast P(T1 before stop) with T1_FIRST/STOP_FIRST.
"""

from __future__ import annotations

from django.utils import timezone

from apps.marketdata.models import DailyBar

from . import metrics as M
from .models import Decision


def resolve_pending(limit: int = 2000) -> int:
    done = 0
    seen = set()
    for d in Decision.objects.filter(signal="BUY", outcome="").order_by("created_at")[:limit]:
        key = (d.symbol, d.session_date, d.strategy_id)
        if key in seen or Decision.objects.filter(symbol=d.symbol, session_date=d.session_date, strategy_id=d.strategy_id, signal="BUY", created_at__lt=d.created_at).exists():
            d.outcome, d.resolved_at = "DUPLICATE", timezone.now()
            d.save(update_fields=["outcome", "resolved_at"])
            continue
        seen.add(key)
        if d.entry is None or d.stop is None or d.target1 is None:
            continue
        bars = list(DailyBar.objects.filter(instrument__symbol=d.symbol, date__gt=d.session_date, provisional=False).order_by("date").values_list("open", "high", "low", "close")[: d.horizon_sessions + 1])
        if not bars:
            continue
        o, h, l, _ = bars[0]
        if l > d.entry:
            d.outcome = "NOT_FILLED"
        else:
            outcome = None
            for k, (o2, h2, l2, _c) in enumerate(bars):
                if l2 <= d.stop:
                    outcome = "STOP_FIRST"
                    break
                if h2 >= d.target1:
                    outcome = "T1_FIRST"
                    break
            if outcome is None:
                if len(bars) <= d.horizon_sessions:
                    continue  # not enough sessions yet
                outcome = "EXPIRED"
            d.outcome = outcome
        d.resolved_at = timezone.now()
        d.save(update_fields=["outcome", "resolved_at"])
        done += 1
    return done


def calibration(market: str) -> dict:
    qs = Decision.objects.filter(market=market, signal="BUY")
    counts = {k: qs.filter(outcome=k).count() for k in ("T1_FIRST", "STOP_FIRST", "NOT_FILLED", "EXPIRED")}
    counts["PENDING"] = qs.filter(outcome="").count()
    pairs = [(f, 1 if o == "T1_FIRST" else 0) for f, o in qs.filter(outcome__in=["T1_FIRST", "STOP_FIRST"], forecast_t1__isnull=False).values_list("forecast_t1", "outcome")]
    out = {"outcomes": counts, **M.brier(pairs)}
    resolved = counts["T1_FIRST"] + counts["STOP_FIRST"]
    out["hitRate"] = counts["T1_FIRST"] / resolved if resolved else None
    out["hitRateCI"] = list(M.wilson(counts["T1_FIRST"], resolved)) if resolved else None
    out["note"] = "Too few resolved decisions to judge calibration (need 30+)." if resolved < 30 else ""
    return out

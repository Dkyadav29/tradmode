"""Rule-based market-regime classification (deterministic and explainable).

Primary trend label: STRONG_BULLISH, WEAK_BULLISH, SIDEWAYS, WEAK_BEARISH, STRONG_BEARISH,
or UNCERTAIN (not enough data / timeframes disagree).
Flags: HIGH_VOLATILITY, LOW_VOLATILITY, BREAKOUT, BREAKDOWN, ILLIQUID, LOW_PRICE, NEWS_DRIVEN.
"""

from __future__ import annotations

from datetime import timedelta

from . import features as F
from .data import Series

LABELS = {
    "STRONG_BULLISH": "Strong bullish", "WEAK_BULLISH": "Weak bullish", "SIDEWAYS": "Sideways",
    "WEAK_BEARISH": "Weak bearish", "STRONG_BEARISH": "Strong bearish", "UNCERTAIN": "Uncertain",
    "HIGH_VOLATILITY": "High volatility", "LOW_VOLATILITY": "Low volatility", "BREAKOUT": "Breakout",
    "BREAKDOWN": "Breakdown", "ILLIQUID": "Illiquid", "LOW_PRICE": "Low-priced", "NEWS_DRIVEN": "News-driven",
}
MIN_TRADED_VALUE = {"IN": 1e7, "US": 1e6}  # ₹1 crore / $1M average daily traded value
# Chan ch. 5: institutions skip stocks under $5 — the bid-ask spread is wide in percentage terms and a fixed
# capital amount needs many more shares, so brokerage and liquidity costs per unit of capital are higher.
MIN_PRICE = {"IN": 20.0, "US": 5.0}


def _trend_label(c, i, m50, m200, er) -> str:
    if m200[i] is None or m50[i] is None or i < 20 or m50[i - 20] is None:
        return "UNCERTAIN"
    slope = m50[i] / m50[i - 20] - 1
    e = er[i] or 0
    if c[i] > m50[i] > m200[i] and slope > 0 and e > 0.25:
        return "STRONG_BULLISH"
    if c[i] < m50[i] < m200[i] and slope < 0 and e > 0.25:
        return "STRONG_BEARISH"
    if e < 0.15 and abs(c[i] / m50[i] - 1) < 0.03:
        return "SIDEWAYS"
    if c[i] > m200[i]:
        return "WEAK_BULLISH" if (c[i] > m50[i] or slope > 0) else "SIDEWAYS"
    return "WEAK_BEARISH" if (c[i] < m50[i] or slope < 0) else "SIDEWAYS"


def _tf_trend(c: list[float], n: int) -> int:
    """+1 / -1 / 0: close vs its n-bar SMA and that SMA's direction (higher timeframe context)."""
    if len(c) < n + 3:
        return 0
    m = F.sma(c, n)
    if c[-1] > m[-1] and m[-1] >= m[-3]:
        return 1
    if c[-1] < m[-1] and m[-1] <= m[-3]:
        return -1
    return 0


def timeframes(s: Series) -> dict:
    """Daily / weekly / monthly trend agreement. Intraday frames come from separate bar stores
    and are not used for daily-horizon decisions."""
    w = F.resample(s.dates, s.o, s.h, s.l, s.c, s.v, F.week_key)
    mo = F.resample(s.dates, s.o, s.h, s.l, s.c, s.v, F.month_key)
    tf = {"daily": _tf_trend(s.c, 50), "weekly": _tf_trend(w["c"], 30), "monthly": _tf_trend(mo["c"], 10)}
    vals = [v for v in tf.values()]
    tf["agreement"] = sum(vals) / 3
    tf["conflict"] = (1 in vals) and (-1 in vals)
    return tf


def classify(s: Series, market: str = "IN", i: int | None = None, news_count: int = 0) -> dict:
    n = len(s)
    i = n - 1 if i is None else i
    if n < 210:
        return {"primary": "UNCERTAIN", "flags": [], "reason": f"Only {n} sessions of history (need 210+).", "metrics": {}}
    c = s.c
    m50, m200 = F.sma(c, 50), F.sma(c, 200)
    er = F.efficiency_ratio(c, 20)
    vol = F.realized_vol(c, 20)
    rank = F.rolling_percentile_rank(vol, 252)
    hi55, lo55 = F.prior_high(s.h, 55), F.prior_low(s.l, 55)
    primary = _trend_label(c, i, m50, m200, er)
    flags = []
    if rank[i] is not None and rank[i] > 0.8:
        flags.append("HIGH_VOLATILITY")
    elif rank[i] is not None and rank[i] < 0.2:
        flags.append("LOW_VOLATILITY")
    if hi55[i] is not None and c[i] > hi55[i]:
        flags.append("BREAKOUT")
    if lo55[i] is not None and c[i] < lo55[i]:
        flags.append("BREAKDOWN")
    lo = max(0, i - 19)
    traded = [c[k] * s.v[k] for k in range(lo, i + 1)]
    zero_days = sum(1 for k in range(lo, i + 1) if s.v[k] <= 0)
    avg_val = sum(traded) / len(traded) if traded else 0
    if avg_val < MIN_TRADED_VALUE.get(market, 1e7) or zero_days > 2:
        flags.append("ILLIQUID")
    if c[i] < MIN_PRICE.get(market, 0.0):
        flags.append("LOW_PRICE")
    if news_count >= 3:
        flags.append("NEWS_DRIVEN")
    tf = timeframes(Series(s.symbol, s.name, s.sector, s.status, s.tick, s.lot, s.dates[: i + 1], s.o[: i + 1], s.h[: i + 1], s.l[: i + 1], s.c[: i + 1], s.v[: i + 1]))
    if tf["conflict"] and primary.startswith(("STRONG", "WEAK")):
        reason = "Daily, weekly and monthly trends disagree."
    else:
        reason = ""
    return {
        "primary": primary,
        "label": LABELS[primary],
        "flags": flags,
        "flagLabels": [LABELS[f] for f in flags],
        "timeframes": tf,
        "reason": reason,
        "metrics": {
            "close": c[i], "sma50": m50[i], "sma200": m200[i], "efficiency20": er[i],
            "vol20": vol[i], "volPercentile1y": rank[i], "avgTradedValue20": avg_val, "zeroVolumeDays20": zero_days,
        },
    }


# Which strategy kinds are allowed to fire in which regimes.
ALLOWED = {
    "trend": {"STRONG_BULLISH", "WEAK_BULLISH"},
    "momentum": {"STRONG_BULLISH", "WEAK_BULLISH"},
    "breakout": {"STRONG_BULLISH", "WEAK_BULLISH", "SIDEWAYS"},
    "volatility": {"STRONG_BULLISH", "WEAK_BULLISH", "SIDEWAYS"},
    "mean_reversion": {"WEAK_BULLISH", "SIDEWAYS", "STRONG_BULLISH"},
    "cross_sectional": {"STRONG_BULLISH", "WEAK_BULLISH", "SIDEWAYS", "WEAK_BEARISH"},
    "ml": {"STRONG_BULLISH", "WEAK_BULLISH", "SIDEWAYS", "WEAK_BEARISH"},
}
BLOCKING_FLAGS = {"ILLIQUID", "LOW_PRICE"}
KIND_BLOCKING_FLAGS = {"mean_reversion": {"BREAKDOWN", "NEWS_DRIVEN"}, "trend": {"BREAKDOWN"}, "momentum": {"BREAKDOWN"}}


def strategy_allowed(kind: str, stock: dict, market: dict | None) -> tuple[bool, str]:
    if stock["primary"] == "UNCERTAIN":
        return False, stock.get("reason") or "Stock regime is uncertain."
    blocked = (BLOCKING_FLAGS | KIND_BLOCKING_FLAGS.get(kind, set())) & set(stock["flags"])
    if blocked:
        return False, f"Disabled in {', '.join(LABELS[b].lower() for b in sorted(blocked))} conditions."
    if stock["primary"] not in ALLOWED[kind]:
        return False, f"{kind.replace('_', ' ').title()} strategies are disabled in a {LABELS[stock['primary']].lower()} regime."
    if market and market["primary"] == "STRONG_BEARISH" and kind != "mean_reversion":
        return False, "The market benchmark is in a strong bearish regime."
    return True, ""


def news_count(symbol: str, market: str, since_days: int = 3) -> int:
    from django.utils import timezone

    from apps.marketdata.models import NewsItem

    since = timezone.localdate() - timedelta(days=since_days)
    return sum(1 for syms in NewsItem.objects.filter(market=market, session_date__gte=since).values_list("symbols", flat=True) if symbol in (syms or []))

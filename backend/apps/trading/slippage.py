"""One-way slippage estimate for market-style fills, shared by the paper engine, the AI monitor's scoring and the
next-session plan (quant.forecast.plan_slippage uses the same shape on its own Series type).

    slippage = 5 bps + 0.1 x average intraday range (high-low)/close over the last 20 sessions
               + 0.001 x sqrt(notional / average daily traded value)          capped at 2%

The range term is the dominant one for liquid large caps (a 1.5% average range costs about 15 bps a side); the
square-root impact term only matters for thin names. Nothing here is calibrated to real fills yet: once the paper
engine has a few hundred executions, compare against the broker's contract notes and replace these constants.
"""

from __future__ import annotations

import math

NOTIONAL = 100_000.0
BASE_SLIP = 0.0005
RANGE_WEIGHT = 0.1
IMPACT_COEF = 0.001
CAP = 0.02
FALLBACK = BASE_SLIP + 0.002  # no history at all


def slippage_from_bars(hist: list[tuple], notional: float = NOTIONAL) -> float:
    """hist rows are (high, low, close, volume), most recent first; only the first 20 are used."""
    rows = [r for r in hist[:20] if r[2]]
    if not rows:
        return FALLBACK
    rng = sum((h - l) / c for h, l, c, _ in rows) / len(rows)
    adv = sum(c * (v or 0) for _, _, c, v in rows) / len(rows)
    impact = IMPACT_COEF * math.sqrt(notional / adv) if adv > 0 else 0.01
    return min(CAP, BASE_SLIP + RANGE_WEIGHT * rng + impact)


def slippage_for_symbol(symbol: str, notional: float = NOTIONAL) -> float:
    """Estimate from the stored daily bars of `symbol` (completed sessions only)."""
    from apps.marketdata.models import DailyBar

    hist = list(DailyBar.objects.filter(instrument__symbol=symbol, provisional=False).order_by("-date").values_list("high", "low", "close", "volume")[:20])
    return slippage_from_bars(hist, notional)


def apply(price: float, side: str, slip: float) -> float:
    """Worse price for the taker: buys pay up, sells receive less."""
    return price * (1 + slip) if side == "BUY" else price * (1 - slip)

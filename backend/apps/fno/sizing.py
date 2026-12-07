"""Position sizing and the pre-trade risk vetoes (BRD §3.3).

    Lots = floor( Capital x RiskBudgetPerTrade / LossPerLot )

LossPerLot = stop distance x lot size x point value + estimated round-trip costs per lot.
Defaults (FnoConfig): 0.5% risk per trade, 1.5% daily loss limit, 4% portfolio heat cap.
These are vetoes: the pipeline rejects an order that breaches them, the model cannot override
them, and they change only through FnoConfig.apply_change (named approval, logged).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .vetoes import Rejected, S03_RISK_LIMIT


@dataclass(frozen=True)
class SizeResult:
    lots: int
    loss_per_lot: float
    risk_budget: float
    capital: float
    multiplier: float
    lots_before_multiplier: int
    binding: str

    def as_dict(self) -> dict:
        return {"lots": self.lots, "lossPerLot": round(self.loss_per_lot, 2), "riskBudget": round(self.risk_budget, 2), "capital": self.capital,
                "multiplier": self.multiplier, "lotsBeforeMultiplier": self.lots_before_multiplier, "binding": self.binding}


def loss_per_lot(stop_distance: float, lot_size: int, point_value: float = 1.0, round_trip_cost: float = 0.0) -> float:
    if stop_distance <= 0:
        raise ValueError("Stop distance must be positive")
    if lot_size <= 0:
        raise ValueError("Lot size must be positive")
    return stop_distance * lot_size * point_value + max(0.0, round_trip_cost)


def lots_for(capital: float, risk_pct: float, loss_per_lot_value: float, multiplier: float = 1.0, max_lots: int | None = None) -> SizeResult:
    """The hard-coded formula, then the rollout / phase multiplier, then an optional cap (volatility reduction)."""
    if capital <= 0 or loss_per_lot_value <= 0:
        return SizeResult(0, loss_per_lot_value, 0.0, capital, multiplier, 0, "capital")
    budget = capital * risk_pct / 100.0
    raw = math.floor(budget / loss_per_lot_value)
    lots = math.floor(raw * multiplier)
    binding = "riskBudget" if raw == lots else "multiplier"
    if max_lots is not None and lots > max_lots:
        lots, binding = max_lots, "volatilityCap"
    return SizeResult(lots, loss_per_lot_value, budget, capital, multiplier, raw, binding)


def risk_vetoes(*, capital: float, day_pnl: float, open_risk: float, new_risk: float, daily_loss_limit_pct: float, heat_cap_pct: float) -> dict:
    """Daily loss limit and portfolio heat cap. Raises Rejected(S03) on breach; returns the numbers otherwise."""
    if capital <= 0:
        raise Rejected(S03_RISK_LIMIT, "Trading capital is zero or unknown; no risk budget can be computed")
    day_pct = day_pnl / capital * 100
    heat_after = (open_risk + new_risk) / capital * 100
    data = {"dayPnlPct": round(day_pct, 3), "dailyLossLimitPct": daily_loss_limit_pct, "heatAfterPct": round(heat_after, 3), "heatCapPct": heat_cap_pct}
    if day_pct <= -daily_loss_limit_pct:
        raise Rejected(S03_RISK_LIMIT, f"Daily loss {day_pct:.2f}% has reached the {daily_loss_limit_pct}% limit", data)
    if heat_after > heat_cap_pct:
        raise Rejected(S03_RISK_LIMIT, f"Portfolio heat would be {heat_after:.2f}% of capital, above the {heat_cap_pct}% cap", data)
    return data

"""F&O cost engine (BRD §6).

Options statutory charges are levied on *premium*, futures charges on *notional*. A flat
percentage of notional for options overstates costs for cheap options and understates them
for expensive ones, so every option leg here is priced on premium turnover.

Rates: the BRD's binding FY 2026-27 schedule (current to the 1 April 2026 STT revision). An
admin can supersede them with a ChargeSchedule row of segment "FO" without a code change.
"""

from __future__ import annotations

import copy

from django.utils import timezone

FO_DEFAULT_CHARGE_CONFIG = {
    "profileName": "NSE F&O statutory schedule FY 2026-27 (BRD v2.0)",
    "segment": "FO",
    "brokeragePerOrder": 20.0,
    "futures": {"sttSellPct": 0.05, "stampBuyPct": 0.002, "exchangeTxnPct": 0.00183, "sebiPerCrore": 10.0},
    "options": {"sttSellPct": 0.15, "stampBuyPct": 0.003, "exchangeTxnPct": 0.03553, "sebiPerCrore": 10.0},
    "gstPct": 18.0,
    "lastReviewed": "BRD v2.0: current to the 1 April 2026 STT revision",
}

PARTS = ("brokerage", "stt", "exchangeTxn", "sebi", "stampDuty", "gst")


def r2(v: float) -> float:
    return round(v + 1e-12, 2)


def charge_config() -> dict:
    """Active admin schedule for segment FO if there is one, else the built-in BRD schedule."""
    from apps.trading.models import ChargeSchedule

    sched = ChargeSchedule.objects.filter(is_active=True, segment="FO", effective_from__lte=timezone.localdate()).first()
    return copy.deepcopy(sched.rates) if sched else copy.deepcopy(FO_DEFAULT_CHARGE_CONFIG)


def leg_charges(cfg: dict, instrument_type: str, side: str, qty: int, price: float) -> dict:
    """Charges for one leg. `price` is the futures price (notional basis) or the option premium
    (premium basis); `qty` is in units (lots x lot size)."""
    base = max(0.0, qty * price)
    if base <= 0:
        return {"basis": "premium" if instrument_type in ("CE", "PE") else "notional", "turnover": 0, **{k: 0 for k in PARTS}, "total": 0}
    is_opt = instrument_type in ("CE", "PE")
    r = cfg["options"] if is_opt else cfg["futures"]
    brokerage = float(cfg.get("brokeragePerOrder", 0))
    stt = base * r["sttSellPct"] / 100 if side == "SELL" else 0.0
    stamp = base * r["stampBuyPct"] / 100 if side == "BUY" else 0.0
    exch = base * r["exchangeTxnPct"] / 100
    sebi = base * r["sebiPerCrore"] / 1e7
    gst = (brokerage + exch + sebi) * cfg["gstPct"] / 100
    parts = {"brokerage": r2(brokerage), "stt": r2(stt), "exchangeTxn": r2(exch), "sebi": r2(sebi), "stampDuty": r2(stamp), "gst": r2(gst)}
    return {"basis": "premium" if is_opt else "notional", "turnover": r2(base), **parts, "total": r2(sum(parts.values()))}


def round_trip(cfg: dict, instrument_type: str, entry_side: str, qty: int, entry_price: float, exit_price: float) -> dict:
    exit_side = "SELL" if entry_side == "BUY" else "BUY"
    a = leg_charges(cfg, instrument_type, entry_side, qty, entry_price)
    b = leg_charges(cfg, instrument_type, exit_side, qty, exit_price)
    sign = 1 if entry_side == "BUY" else -1
    gross = sign * qty * (exit_price - entry_price)
    return {"entry": a, "exit": b, "totalCharges": r2(a["total"] + b["total"]), "grossPnl": r2(gross), "netPnl": r2(gross - a["total"] - b["total"])}


def round_trip_cost_per_lot(cfg: dict, instrument_type: str, entry_side: str, lot_size: int, entry_price: float, exit_price: float | None = None) -> float:
    """Estimated round-trip statutory + brokerage cost for ONE lot (used in loss-per-lot sizing)."""
    return round_trip(cfg, instrument_type, entry_side, lot_size, entry_price, exit_price if exit_price is not None else entry_price)["totalCharges"]


def net_expected_return(gross_expected_pnl: float, cfg: dict, legs: list[dict]) -> dict:
    """Meta-model viability: expected P&L after the actual schedule. `legs` = [{instrumentType, side, qty, entry, exit}]."""
    costs = 0.0
    detail = []
    for lg in legs:
        rt = round_trip(cfg, lg["instrumentType"], lg["side"], lg["qty"], lg["entry"], lg.get("exit", lg["entry"]))
        costs += rt["totalCharges"]
        detail.append({**{k: lg[k] for k in ("instrumentType", "side", "qty")}, "charges": rt["totalCharges"], "basis": rt["entry"]["basis"]})
    net = gross_expected_pnl - costs
    return {"gross": r2(gross_expected_pnl), "costs": r2(costs), "net": r2(net), "viable": net > 0, "legs": detail}

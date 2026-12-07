"""Indian equity transaction-charge estimator — a line-for-line port of src/lib/charges.ts.

Arithmetic order and rounding mirror the TypeScript exactly (IEEE doubles, JS
Math.round semantics) so server and browser agree to the paisa; see
tests/test_parity.py.
"""

from __future__ import annotations

import copy
import math

from django.utils import timezone
from rest_framework import serializers

DEFAULT_CHARGE_CONFIG = {
    "profileName": "Example discount broker",
    "exchange": "NSE",
    "brokerage": {
        "CNC": {"mode": "zero", "flat": 20, "percent": 0.1, "cap": 20},
        "MIS": {"mode": "percent", "flat": 20, "percent": 0.03, "cap": 20},
    },
    "sttDeliveryPct": 0.1,
    "sttIntradaySellPct": 0.025,
    "exchangeTxnPct": {"NSE": 0.00297, "BSE": 0.00375},
    "sebiPerCrore": 10,
    "stampDeliveryBuyPct": 0.015,
    "stampIntradayBuyPct": 0.003,
    "gstPct": 18,
    "dpChargePerScrip": 15.34,
    "lastReviewed": "Statutory rates as published; broker/DP charges assumed, unverified (2026-12-02)",
}

PARTS = ("brokerage", "exchangeTxn", "stt", "sebi", "stampDuty", "gst", "dp")


def js_round(x: float) -> float:
    """JavaScript Math.round: nearest integer, ties toward +infinity."""
    f = math.floor(x)
    return f + 1 if x - f >= 0.5 else f


def r2(v: float) -> float:
    return js_round(v * 100) / 100


def ceil_cent(v: float) -> float:
    """Round up to the next cent (same expression as ceilCent in charges.ts)."""
    return math.ceil(v * 100 - 1e-9) / 100 if v > 0 else 0


def zero_breakdown() -> dict:
    return {"turnover": 0, "brokerage": 0, "exchangeTxn": 0, "stt": 0, "sebi": 0, "stampDuty": 0, "gst": 0, "dp": 0, "total": 0}


US_DEFAULT_CHARGE_CONFIG = {
    "market": "US",
    "profileName": "Commission-free US broker (example)",
    "commissionPerOrder": 0,
    "commissionPerShare": 0,
    "commissionMin": 0,
    "secFeePerMillion": 27.8,
    "tafPerShare": 0.000166,
    "tafMax": 8.3,
    "lastReviewed": "Unverified example values",
}


def compute_charges_us(cfg: dict, side: str, qty: float, price: float) -> dict:
    """US equities: broker commission + SEC fee and FINRA TAF on sells. Mirrors computeChargesUS in src/lib/charges.ts."""
    turnover = max(0, qty * price)
    if not turnover:
        return zero_breakdown()
    commission = cfg["commissionPerOrder"] + cfg["commissionPerShare"] * qty
    if commission > 0:
        commission = max(commission, cfg["commissionMin"])
    sec = (turnover * cfg["secFeePerMillion"]) / 1e6 if side == "SELL" else 0
    taf = min(qty * cfg["tafPerShare"], cfg["tafMax"]) if side == "SELL" else 0
    # Regulatory fees are rounded *up* to the next cent, as brokers pass them through.
    parts = {"brokerage": r2(commission), "exchangeTxn": ceil_cent(taf), "stt": 0, "sebi": ceil_cent(sec), "stampDuty": 0, "gst": 0, "dp": 0}
    total = 0
    for k in PARTS:
        total = total + parts[k]
    return {"turnover": r2(turnover), **parts, "total": r2(total)}


def compute_charges(cfg: dict, side: str, product: str, qty: float, price: float, exchange: str | None = None) -> dict:
    if cfg.get("market") == "US":
        return compute_charges_us(cfg, side, qty, price)
    turnover = max(0, qty * price)
    if not turnover:
        return zero_breakdown()
    rule = cfg["brokerage"][product]
    if rule["mode"] == "zero":
        brokerage = 0
    elif rule["mode"] == "flat":
        brokerage = rule["flat"]
    elif rule["cap"] > 0:
        brokerage = min((turnover * rule["percent"]) / 100, rule["cap"])
    else:
        brokerage = (turnover * rule["percent"]) / 100
    if product == "CNC":
        stt = (turnover * cfg["sttDeliveryPct"]) / 100
    elif side == "SELL":
        stt = (turnover * cfg["sttIntradaySellPct"]) / 100
    else:
        stt = 0
    exchange_txn = (turnover * cfg["exchangeTxnPct"][exchange or cfg["exchange"]]) / 100
    sebi = (turnover * cfg["sebiPerCrore"]) / 1e7
    if side == "BUY":
        stamp = (turnover * (cfg["stampDeliveryBuyPct"] if product == "CNC" else cfg["stampIntradayBuyPct"])) / 100
    else:
        stamp = 0
    gst = ((brokerage + exchange_txn + sebi) * cfg["gstPct"]) / 100
    dp = cfg["dpChargePerScrip"] if product == "CNC" and side == "SELL" else 0
    parts = {
        "brokerage": r2(brokerage), "exchangeTxn": r2(exchange_txn), "stt": r2(stt), "sebi": r2(sebi),
        "stampDuty": r2(stamp), "gst": r2(gst), "dp": r2(dp),
    }
    total = 0
    for k in PARTS:
        total = total + parts[k]
    return {"turnover": r2(turnover), **parts, "total": r2(total)}


def round_trip(cfg: dict, product: str, qty: float, buy_price: float, sell_price: float) -> dict:
    buy = compute_charges(cfg, "BUY", product, qty, buy_price)
    sell = compute_charges(cfg, "SELL", product, qty, sell_price)
    gross_buy = qty * buy_price
    gross_sell = qty * sell_price
    total = r2(buy["total"] + sell["total"])
    return {
        "buy": buy, "sell": sell, "grossBuy": gross_buy, "grossSell": gross_sell,
        "grossPnl": gross_sell - gross_buy, "totalCharges": total, "netPnl": gross_sell - gross_buy - total,
    }


# --------------------------------------------------------------------------- validation
def _pct(max_value: float):
    return serializers.FloatField(min_value=0, max_value=max_value)


class BrokerageRuleSerializer(serializers.Serializer):
    mode = serializers.ChoiceField(choices=["zero", "flat", "percent"])
    flat = _pct(1000)
    percent = _pct(5)
    cap = _pct(10000)


class BrokerageSerializer(serializers.Serializer):
    CNC = BrokerageRuleSerializer()
    MIS = BrokerageRuleSerializer()


class ExchangePctSerializer(serializers.Serializer):
    NSE = _pct(0.1)
    BSE = _pct(0.1)


class ChargeConfigSerializer(serializers.Serializer):
    """Same limits as the zod schema in src/pages/Settings.tsx."""

    profileName = serializers.CharField(max_length=60, trim_whitespace=True)
    exchange = serializers.ChoiceField(choices=["NSE", "BSE"])
    brokerage = BrokerageSerializer()
    sttDeliveryPct = _pct(1)
    sttIntradaySellPct = _pct(1)
    exchangeTxnPct = ExchangePctSerializer()
    sebiPerCrore = _pct(1000)
    stampDeliveryBuyPct = _pct(0.5)
    stampIntradayBuyPct = _pct(0.5)
    gstPct = _pct(50)
    dpChargePerScrip = _pct(500)
    lastReviewed = serializers.CharField(max_length=80, trim_whitespace=True)


class UsChargeConfigSerializer(serializers.Serializer):
    market = serializers.ChoiceField(choices=["US"], default="US")
    profileName = serializers.CharField(max_length=60, trim_whitespace=True)
    commissionPerOrder = serializers.FloatField(min_value=0, max_value=100)
    commissionPerShare = serializers.FloatField(min_value=0, max_value=1)
    commissionMin = serializers.FloatField(min_value=0, max_value=100)
    secFeePerMillion = serializers.FloatField(min_value=0, max_value=1000)
    tafPerShare = serializers.FloatField(min_value=0, max_value=0.01)
    tafMax = serializers.FloatField(min_value=0, max_value=100)
    lastReviewed = serializers.CharField(max_length=80, trim_whitespace=True)


def config_serializer(market: str):
    return UsChargeConfigSerializer if market == "US" else ChargeConfigSerializer


SEGMENT = {"IN": "EQ", "US": "US-EQ"}
BUILTIN = {"IN": DEFAULT_CHARGE_CONFIG, "US": US_DEFAULT_CHARGE_CONFIG}


def _schedule(market: str):
    from .models import ChargeSchedule

    return ChargeSchedule.objects.filter(is_active=True, segment=SEGMENT[market], effective_from__lte=timezone.localdate()).first()


def default_charge_config(market: str = "IN") -> dict:
    sched = _schedule(market)
    return copy.deepcopy(sched.rates) if sched else copy.deepcopy(BUILTIN[market])


def effective_charge_config(account, market: str = "IN") -> tuple[dict, dict]:
    """(config, source) for an account in a market: its own saved rates, else the active admin schedule."""
    own = account.charge_config_us if market == "US" else account.charge_config
    if own:
        return copy.deepcopy(own), {"kind": "custom", "name": own.get("profileName", "Custom")}
    sched = _schedule(market)
    if sched:
        return copy.deepcopy(sched.rates), {"kind": "schedule", "name": sched.name, "effectiveFrom": sched.effective_from.isoformat(), "note": sched.source_note}
    return copy.deepcopy(BUILTIN[market]), {"kind": "builtin", "name": BUILTIN[market]["profileName"]}

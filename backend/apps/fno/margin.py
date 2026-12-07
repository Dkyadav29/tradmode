"""Margin: SPAN + ELM + exposure, the broker basket-margin API as the source of truth, and the
50:50 cash rule (BRD §3.1, §3.2).

The local estimate here exists for Phase-1 reconciliation and paper-trading previews only. A
live release never uses it: `pre_trade_check` calls the broker for every order (no cache) and
rejects when the broker cannot be asked (S08).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from django.utils import timezone

from apps.brokers.adapters import BrokerError, SessionExpired, adapter_for

from .models import MarginReconciliation
from .vetoes import Rejected, S08_MARGIN_SOURCE, V03_MARGIN_SHORTFALL, V04_CASH_RATIO

ELM_PCT = {"index": 2.0, "stock": 3.5}               # BRD §3.1
EXPIRY_DAY_SHORT_INDEX_OPTION_EXTRA_ELM_PCT = 2.0    # BRD §3.1
SPAN_PCT_ESTIMATE = {"index": 9.0, "stock": 13.0}    # local approximation of the 99% one-day worst case, reconciliation only
RECONCILIATION_TOLERANCE_PCT = 10.0


@dataclass
class Leg:
    symbol: str
    instrument_type: str      # FUT | CE | PE
    side: str                 # BUY | SELL
    qty: int                  # units (lots x lot size)
    price: float              # futures price or option premium
    underlying: str = ""
    is_index: bool = False
    expiry: date | None = None
    underlying_price: float | None = None
    source_keys: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"symbol": self.symbol, "instrumentType": self.instrument_type, "side": self.side, "qty": self.qty, "price": self.price,
                "underlying": self.underlying, "isIndex": self.is_index, "expiry": self.expiry.isoformat() if self.expiry else None}


def estimate_margin(legs: list[Leg], as_of: date | None = None) -> dict:
    """Local SPAN+ELM(+expiry add-on) estimate per leg. Long options need only their premium."""
    as_of = as_of or timezone.localdate()
    total = span = elm = premium = 0.0
    rows = []
    for lg in legs:
        cls = "index" if lg.is_index else "stock"
        if lg.instrument_type in ("CE", "PE") and lg.side == "BUY":
            m = lg.qty * lg.price
            rows.append({"symbol": lg.symbol, "kind": "long option", "premium": round(m, 2), "span": 0, "elm": 0, "total": round(m, 2)})
            premium += m
            total += m
            continue
        notional = lg.qty * (lg.underlying_price or lg.price)
        s = notional * SPAN_PCT_ESTIMATE[cls] / 100
        e_pct = ELM_PCT[cls] + (EXPIRY_DAY_SHORT_INDEX_OPTION_EXTRA_ELM_PCT if lg.is_index and lg.instrument_type in ("CE", "PE") and lg.expiry == as_of else 0.0)
        e = notional * e_pct / 100
        rows.append({"symbol": lg.symbol, "kind": "future" if lg.instrument_type == "FUT" else "short option", "notional": round(notional, 2), "span": round(s, 2), "elm": round(e, 2), "elmPct": e_pct, "total": round(s + e, 2)})
        span += s
        elm += e
        total += s + e
    return {"source": "estimate", "total": round(total, 2), "span": round(span, 2), "elm": round(elm, 2), "optionPremium": round(premium, 2), "legs": rows}


@dataclass
class MarginQuote:
    source: str
    as_of: datetime
    total: float
    cash_required: float
    available_cash: float
    available_collateral: float
    used_total: float
    used_cash: float
    post_trade_cash_ratio: float
    raw: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"source": self.source, "asOf": self.as_of.isoformat(), "total": round(self.total, 2), "cashRequired": round(self.cash_required, 2),
                "availableCash": round(self.available_cash, 2), "availableCollateral": round(self.available_collateral, 2), "usedTotal": round(self.used_total, 2),
                "usedCash": round(self.used_cash, 2), "postTradeCashRatio": round(self.post_trade_cash_ratio, 4)}


class BrokerMarginSource:
    """Source of truth: the connected broker's basket-margin and funds endpoints."""

    def __init__(self, connection, adapter=None):
        self.connection = connection
        self.adapter = adapter or adapter_for(connection)
        self.name = f"broker:{connection.broker}"

    def basket_margin(self, legs: list[Leg]) -> dict:
        try:
            return self.adapter.basket_margin([{"symbol": lg.symbol, "exchange": "NFO", "side": lg.side, "qty": lg.qty, "price": lg.price, "instrument_type": lg.instrument_type, "source_keys": lg.source_keys} for lg in legs])
        except SessionExpired as e:
            raise Rejected(S08_MARGIN_SOURCE, f"Broker session expired while fetching basket margin: {e}")
        except BrokerError as e:
            raise Rejected(S08_MARGIN_SOURCE, f"Basket-margin API unavailable: {e}")

    def funds_detail(self) -> dict:
        try:
            return self.adapter.funds_detail()
        except BrokerError as e:
            raise Rejected(S08_MARGIN_SOURCE, f"Funds API unavailable: {e}")


class EstimateMarginSource:
    """Paper / dry-run only. Uses the local estimate and a declared cash balance. Never a release source."""

    name = "estimate"

    def __init__(self, cash: float, collateral: float = 0.0, used_total: float = 0.0, used_cash: float | None = None):
        self.cash, self.collateral, self.used_total, self.used_cash = cash, collateral, used_total, used_cash

    def basket_margin(self, legs: list[Leg]) -> dict:
        return estimate_margin(legs)

    def funds_detail(self) -> dict:
        return {"cashAvailable": self.cash, "collateralAvailable": self.collateral, "usedTotal": self.used_total, "usedCash": self.used_cash, "net": self.cash + self.collateral}


def pre_trade_check(source, legs: list[Leg], min_cash_ratio_pct: float, now: datetime | None = None) -> MarginQuote:
    """Step 4: total <= available total, cash component <= available cash, post-trade cash ratio >= 50%.
    Every call hits the source afresh; the quote carries its timestamp so the gateway can refuse stale ones."""
    now = now or timezone.now()
    q = source.basket_margin(legs)
    f = source.funds_detail()
    total = float(q.get("total") or 0)
    if total <= 0 and any(lg.side == "SELL" or lg.instrument_type == "FUT" for lg in legs):
        raise Rejected(S08_MARGIN_SOURCE, "Margin source returned no margin for a margined leg")
    ratio = min_cash_ratio_pct / 100.0
    avail_cash = float(f.get("cashAvailable") or 0)
    avail_coll = float(f.get("collateralAvailable") or 0)
    used_total = float(f.get("usedTotal") or 0)
    used_cash = f.get("usedCash")
    used_cash = float(used_cash) if used_cash is not None else used_total * ratio  # unknown split: assume the book sits exactly at the minimum
    cash_req = total * ratio
    data = {"total": total, "cashRequired": cash_req, "availableCash": avail_cash, "availableTotal": avail_cash + avail_coll}
    if total > avail_cash + avail_coll:
        raise Rejected(V03_MARGIN_SHORTFALL, f"Total margin {total:,.0f} exceeds available {avail_cash + avail_coll:,.0f}", data)
    if cash_req > avail_cash:
        raise Rejected(V03_MARGIN_SHORTFALL, f"Cash component {cash_req:,.0f} exceeds available cash {avail_cash:,.0f}", data)
    cash_after = used_cash + min(total, avail_cash)
    total_after = used_total + total
    post_ratio = cash_after / total_after if total_after > 0 else 1.0
    if post_ratio < ratio - 1e-9:
        raise Rejected(V04_CASH_RATIO, f"Post-trade cash ratio {post_ratio:.1%} is below {min_cash_ratio_pct:.0f}%", {**data, "postTradeCashRatio": post_ratio})
    return MarginQuote(getattr(source, "name", "unknown"), now, total, cash_req, avail_cash, avail_coll, used_total, used_cash, post_ratio, raw=q)


def reconcile(legs: list[Leg], broker_total: float, session_date: date | None = None, tolerance_pct: float = RECONCILIATION_TOLERANCE_PCT) -> MarginReconciliation:
    local = estimate_margin(legs)["total"]
    diff = abs(local - broker_total) / broker_total * 100 if broker_total else (0.0 if local == 0 else 100.0)
    return MarginReconciliation.objects.create(session_date=session_date or timezone.localdate(), legs=[lg.as_dict() for lg in legs], local_total=local, broker_total=broker_total,
                                               diff_pct=round(diff, 3), tolerance_pct=tolerance_pct, within_tolerance=diff <= tolerance_pct)

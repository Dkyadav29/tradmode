"""Exit policy (BRD §5): pre-declared, not live-discretionary.

Stop-loss and take-profit are fixed when the position is filled and can only be tightened
(ExitPlan.tighten). A time stop closes the position after the strategy's maximum holding
period. Short option legs are force-closed by 14:30 IST on expiry day unless the strategy is a
validated expiry-day hold. Exit orders go through the same gateway as entries (OPS cap, kill
switch); when the kill switch is triggered the plan is handed to the risk owner (status MANUAL).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db.models import F, Sum
from django.utils import timezone

from apps.marketdata.calendar import IST, next_trading_day, session_close_dt

from . import audit as xaudit
from . import killswitch
from .gateway import OrderGateway
from .models import Contract, ExecutionRecord, ExitPlan, FnoConfig
from .vetoes import Rejected


def _time_stop(now: datetime, sessions: int) -> datetime:
    d = now.astimezone(IST).date()
    for _ in range(max(1, sessions)):
        d = next_trading_day(d + timedelta(days=1), "IN")
    return session_close_dt(d, "IN")


def create_plan(*, order_ref: str, registration, contract: Contract, side: str, filled_qty: int, entry_price: float, stop: float, target: float | None,
                max_hold_sessions: int, cfg: FnoConfig | None = None, now: datetime | None = None, expiry_hold_validated: bool = False) -> ExitPlan:
    cfg = cfg or FnoConfig.get()
    now = now or timezone.now()
    long = side == "BUY"
    if (long and stop >= entry_price) or (not long and stop <= entry_price):
        raise ValueError("Stop must be on the losing side of the entry")
    force = None
    if side == "SELL" and contract.instrument_type in (Contract.Type.CE, Contract.Type.PE) and not expiry_hold_validated:
        force = datetime.combine(contract.expiry, cfg.expiry_force_close_time, tzinfo=IST)
    return ExitPlan.objects.create(order_ref=order_ref, registration=registration, contract=contract, side=side, filled_qty=filled_qty, entry_price=entry_price, stop=stop, target=target,
                                   max_hold_until=_time_stop(now, max_hold_sessions), expiry_force_close_at=force)


def evaluate(plan: ExitPlan, ltp: float | None, now: datetime | None = None) -> str | None:
    now = now or timezone.now()
    long = plan.side == "BUY"
    if ltp is not None:
        if (long and ltp <= plan.stop) or (not long and ltp >= plan.stop):
            return "STOP"
        if plan.target is not None and ((long and ltp >= plan.target) or (not long and ltp <= plan.target)):
            return "TARGET"
    if plan.expiry_force_close_at and now >= plan.expiry_force_close_at:
        return "EXPIRY_FORCE_CLOSE"
    if now >= plan.max_hold_until:
        return "TIME"
    return None


def exit_order(plan: ExitPlan, order_ref: str) -> dict:
    c = plan.contract
    return {"symbol": c.symbol, "exchange": c.exchange, "side": "SELL" if plan.side == "BUY" else "BUY", "order_type": "MARKET", "product": "NRML",
            "qty": plan.filled_qty, "lot_size": c.lot_size, "lots": plan.filled_qty // c.lot_size, "limit_price": None, "trigger_price": None, "client_order_id": order_ref[:40]}


def submit_exit(plan: ExitPlan, reason: str, *, adapter=None, now: datetime | None = None, dry_run: bool = False) -> dict:
    """Close a position through the gateway. The exit cannot bypass the OPS cap or the kill switch."""
    now = now or timezone.now()
    ref = xaudit.new_order_ref()
    hit, why = killswitch.is_triggered(plan.registration)
    if hit:
        plan.status = ExitPlan.Status.MANUAL
        plan.close_reason = f"{reason} / {why[:30]}"
        plan.save(update_fields=["status", "close_reason"])
        xaudit.record(ExecutionRecord.Stage.EXIT, ref, registration=plan.registration, symbol=plan.contract.symbol, veto_code="V01_KILL_SWITCH", reason=f"Exit ({reason}) left to the risk owner: {why}"[:400], data={"planId": plan.pk})
        return {"status": "MANUAL", "reason": why, "planId": plan.pk}
    order = exit_order(plan, ref)
    if dry_run:
        xaudit.record(ExecutionRecord.Stage.SHADOW, ref, registration=plan.registration, symbol=plan.contract.symbol, order=order, reason=f"exit {reason} (dry run)", data={"planId": plan.pk})
        return {"status": "DRY_RUN", "order": order, "planId": plan.pk}
    gw = OrderGateway(plan.registration)
    try:
        r = gw.release(order, order_ref=ref, adapter=adapter, now=now, context={"data": {"planId": plan.pk, "exitReason": reason}})
    except Rejected as e:
        xaudit.record(ExecutionRecord.Stage.VETO, ref, registration=plan.registration, symbol=plan.contract.symbol, order=order, veto_code=e.code, reason=e.reason[:400], data={"planId": plan.pk, **e.data})
        if e.code == "V01_KILL_SWITCH":
            plan.status = ExitPlan.Status.MANUAL
            plan.save(update_fields=["status"])
        return {"status": "VETO", "code": e.code, "reason": e.reason, "planId": plan.pk}
    if r["status"] == "ACK":
        plan.status, plan.exit_order_ref, plan.close_reason = ExitPlan.Status.CLOSING, ref, reason
        plan.save(update_fields=["status", "exit_order_ref", "close_reason"])
    return {**r, "planId": plan.pk}


def mark_closed(plan: ExitPlan, fill_price: float | None = None, now: datetime | None = None) -> ExitPlan:
    plan.status, plan.closed_at = ExitPlan.Status.CLOSED, now or timezone.now()
    plan.save(update_fields=["status", "closed_at"])
    if fill_price is not None:
        xaudit.record(ExecutionRecord.Stage.FILL, plan.exit_order_ref or plan.order_ref, registration=plan.registration, symbol=plan.contract.symbol, fill_price=fill_price, filled_qty=plan.filled_qty, data={"planId": plan.pk})
    return plan


def sweep(prices: dict[str, float], *, now: datetime | None = None, adapter=None, dry_run: bool = False) -> list[dict]:
    """Evaluate every OPEN plan against the latest prices and submit the exits that are due."""
    now = now or timezone.now()
    out = []
    for plan in ExitPlan.objects.filter(status=ExitPlan.Status.OPEN).select_related("contract", "registration", "registration__connection"):
        why = evaluate(plan, prices.get(plan.contract.symbol), now)
        if why:
            out.append(submit_exit(plan, why, adapter=adapter, now=now, dry_run=dry_run))
    return out


def open_risk(registration=None) -> float:
    """Sum of entry-to-stop risk over open positions (portfolio heat input)."""
    qs = ExitPlan.objects.filter(status__in=[ExitPlan.Status.OPEN, ExitPlan.Status.CLOSING])
    if registration is not None:
        qs = qs.filter(registration=registration)
    total = 0.0
    for p in qs.only("entry_price", "stop", "filled_qty"):
        total += abs(p.entry_price - p.stop) * p.filled_qty
    return total


def serialize(p: ExitPlan) -> dict:
    return {"id": p.pk, "orderRef": p.order_ref, "symbol": p.contract.symbol, "side": p.side, "filledQty": p.filled_qty, "entryPrice": p.entry_price, "stop": p.stop, "target": p.target,
            "maxHoldUntil": p.max_hold_until.isoformat(), "expiryForceCloseAt": p.expiry_force_close_at.isoformat() if p.expiry_force_close_at else None, "status": p.status,
            "createdAt": p.created_at.isoformat(), "closedAt": p.closed_at.isoformat() if p.closed_at else None, "closeReason": p.close_reason, "exitOrderRef": p.exit_order_ref, "adjustments": p.adjustments}

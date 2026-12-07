"""Server-side paper-trading engine.

Placement uses the same fill rules as the original browser simulator
(src/store/useAppStore.ts), but against stored exchange prices that are refreshed
from the market-data source when stale. Resting LIMIT / SL orders are filled by
`match_open_orders` from 1-minute bars, and expire at the end of their session
(DAY validity).
"""

from __future__ import annotations

import logging
from datetime import time as dtime, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import Account
from apps.core.exceptions import DomainError
from apps.marketdata.calendar import MARKETS, is_market_open, is_trading_day, next_trading_day, now_ist, now_local, spec
from apps.marketdata.models import Instrument, MinuteBar
from apps.marketdata.services import current_price

from .charges import compute_charges, effective_charge_config
from .ledger import derive_portfolio, held_qty
from .models import Order
from .slippage import apply as slip_apply, slippage_for_symbol

log = logging.getLogger(__name__)
MIS_CUTOFF = dtime(15, 20)


# --------------------------------------------------------------------------- serialisation
def _iso(dt, market: str = "IN") -> str | None:
    return dt.astimezone(spec(market).tz).isoformat() if dt else None


def serialize_order(o: Order) -> dict:
    """Order in the frontend's `Order` type shape (src/types/index.ts). Optional fields are omitted when empty."""
    out = {
        "id": o.id,
        "market": o.market,
        "clientOrderId": o.client_order_id,
        "symbol": o.symbol,
        "side": o.side,
        "orderType": o.order_type,
        "product": o.product,
        "qty": o.qty,
        "price": o.price,
        "status": o.status,
        "createdAt": _iso(o.created_at, o.market),
        "sessionDate": o.session_date.isoformat(),
        "charges": o.charges,
        "newsIds": o.news_ids or [],
    }
    optional = {
        "limitPrice": o.limit_price,
        "triggerPrice": o.trigger_price,
        "executedAt": _iso(o.executed_at, o.market),
        "stopLoss": o.stop_loss,
        "target": o.target,
        "rationale": o.rationale or None,
        "lessons": o.lessons or None,
        "analysis": o.analysis,
        "priceBasis": o.price_basis or None,
        "rejectReason": o.reject_reason or None,
        "chargeProfile": o.charge_profile or None,
    }
    out.update({k: v for k, v in optional.items() if v is not None})
    return out


def ledger_orders(user, epoch: int | None = None, market: str | None = None):
    if epoch is None:
        epoch = Account.objects.only("ledger_epoch").get(user=user).ledger_epoch
    qs = Order.objects.filter(user=user, epoch=epoch)
    if market:
        qs = qs.filter(market=market)
    return qs.order_by("created_at")


def portfolio_state(user, epoch: int, starting_cash: float, market: str = "IN") -> dict:
    """Each market is a separate paper account in its own currency."""
    return derive_portfolio([serialize_order(o) for o in ledger_orders(user, epoch, market)], starting_cash)


# --------------------------------------------------------------------------- placement
def resting_session_date(market: str = "IN"):
    """A resting DAY order belongs to today's session if it hasn't ended yet, otherwise the next one."""
    t = now_local(market)
    today = t.date()
    if is_trading_day(today, market) and t.time() < spec(market).close:
        return today
    return next_trading_day(today + timedelta(days=1), market)


def _check_sell(user, acct: Account, state: dict, symbol: str, product: str, qty: int, exclude_id: str | None = None) -> None:
    held = held_qty(state, symbol, product)
    pending = Order.objects.filter(user=user, epoch=acct.ledger_epoch, status=Order.Status.OPEN, side="SELL", symbol=symbol, product=product)
    if exclude_id:
        pending = pending.exclude(pk=exclude_id)
    pending_qty = sum(pending.values_list("qty", flat=True))
    if qty > held - pending_qty:
        raise DomainError(f"You can sell at most {max(0, held - pending_qty)} {product} shares of {symbol}. Short selling is not simulated.", "insufficient_holdings")


def place_order(user, data: dict) -> tuple[Order, bool]:
    """Returns (order, created). Replays with the same clientOrderId return the original order."""
    existing = Order.objects.filter(user=user, client_order_id=data["clientOrderId"]).first()
    if existing:
        return existing, False

    symbol = data["symbol"].upper()
    # Any listed stock can be traded, not only the app universe: prices for others come from
    # an on-demand refresh (market orders) and the feed's 1-minute bars for open orders.
    inst = Instrument.objects.filter(symbol=symbol).first()
    if inst is None or inst.kind != Instrument.Kind.EQUITY:
        raise DomainError(f"{symbol} is not a tradable instrument.", "unknown_symbol")
    if inst.status != Instrument.Status.ACTIVE:
        raise DomainError(f"{symbol} is {inst.status.lower()} — orders are blocked.", "not_tradable")
    market = inst.market
    if data["product"] == "MIS" and market != "IN":
        raise DomainError("Intraday (MIS) is an Indian-market product. US orders use the cash (CNC) product.", "mis_not_available")
    if data["product"] == "MIS" and not data.get("_system"):
        t = now_ist()
        if not is_market_open(market="IN") or t.time() >= MIS_CUTOFF:
            raise DomainError("Intraday (MIS) orders are accepted only between 09:15 and 15:20 IST on trading days. Use Delivery (CNC) instead.", "mis_closed")

    price = current_price(inst)  # may refresh from the source during market hours
    if price is None:
        raise DomainError(f"No price is available for {symbol} yet.", "no_price")
    ltp = price.price

    side, otype, product, qty = data["side"], data["orderType"], data["product"], data["qty"]
    lp, tp = data.get("limitPrice"), data.get("triggerPrice")
    # Execution realism: anything that takes liquidity pays slippage (estimated from the stock's recent intraday range
    # and traded value); a limit never fills worse than its limit and never fills through a gap.
    slip = slippage_for_symbol(symbol)
    slipped = False
    fill: float | None
    if otype == "MARKET":
        fill, slipped = slip_apply(ltp, side, slip), True
    elif otype == "LIMIT":
        marketable = lp >= ltp if side == "BUY" else lp <= ltp
        if marketable:
            px = slip_apply(ltp, side, slip)
            fill, slipped = (min(lp, px) if side == "BUY" else max(lp, px)), True
        else:
            fill = None
    else:
        triggered = ltp >= tp if side == "BUY" else ltp <= tp
        if not triggered:
            fill = None
        elif lp is None:  # SL-M: a market order once triggered
            fill, slipped = slip_apply(ltp, side, slip), True
        else:             # SL-L: a limit order once triggered; it rests if the market is already beyond the limit
            px = slip_apply(ltp, side, slip)
            fill = px if (px <= lp if side == "BUY" else px >= lp) else None
            slipped = fill is not None
    if fill is not None:
        fill = round(fill, 2)
    pricing = fill if fill is not None else (lp if lp is not None else (tp if tp is not None else ltp))

    now = timezone.now()
    if fill is not None:
        session_date = price.session_date
        basis = price.basis + (f" · slippage {slip * 1e4:.0f} bps" if slipped else "") + ("" if is_market_open(market=market) else " (market closed: filled at the last available price)")
    else:
        session_date = resting_session_date(market)
        basis = ""

    try:
        with transaction.atomic():
            acct = Account.objects.select_for_update().get(user=user)
            cfg, src = effective_charge_config(acct, market)
            charges = compute_charges(cfg, side, product, qty, pricing)
            state = portfolio_state(user, acct.ledger_epoch, acct.cash_for(market), market)
            reject = ""
            if side == "BUY" and fill is not None and qty * fill + charges["total"] > state["cash"]:
                reject = f"Insufficient simulated cash. Required {qty * fill + charges['total']:.2f}, available {state['cash']:.2f}."
            if side == "SELL" and not reject:
                try:
                    _check_sell(user, acct, state, symbol, product, qty)
                except DomainError as e:
                    reject = e.message
            order = Order.objects.create(
                user=user, epoch=acct.ledger_epoch, market=market, client_order_id=data["clientOrderId"], symbol=symbol, side=side,
                order_type=otype, product=product, qty=qty, price=None if reject else fill, limit_price=lp, trigger_price=tp,
                status=Order.Status.REJECTED if reject else (Order.Status.EXECUTED if fill is not None else Order.Status.OPEN),
                created_at=now, executed_at=now if (fill is not None and not reject) else None, session_date=session_date,
                charges=charges, charge_profile=src.get("name", "")[:80], price_basis=basis[:160], reject_reason=reject,
                stop_loss=data.get("stopLoss"), target=data.get("target"), rationale=data.get("rationale", "") or "",
                analysis=data.get("analysis"), news_ids=[],
            )
            order.log("CREATED", {"input": {k: v for k, v in data.items() if k not in ("analysis", "_system")}, "ltp": ltp, "priceBasis": price.basis})
            if order.status != Order.Status.OPEN:
                order.log(order.status, {"price": order.price, "reason": reject})
    except IntegrityError:
        # Concurrent retry with the same idempotency key won the race.
        return Order.objects.get(user=user, client_order_id=data["clientOrderId"]), False
    return order, True


def cancel_order(user, order_id: str) -> Order:
    with transaction.atomic():
        o = Order.objects.select_for_update().filter(user=user, pk=order_id).first()
        if o is None:
            raise DomainError("Order not found.", "not_found")
        if o.status != Order.Status.OPEN:
            raise DomainError(f"Only open orders can be cancelled (this one is {o.status.lower()}).", "not_open")
        o.transition(Order.Status.CANCELLED, "Cancelled by user")
    return o


# --------------------------------------------------------------------------- matching
def _fill_price(o: Order, bar, slip: float = 0.0) -> float | None:
    """Price at which a resting order fills within a 1-minute bar (open, high, low), or None.

    A limit fills at its limit or better. A stop that becomes a market order (SL-M) fills at the trigger price, or at
    the open when the bar gaps through the trigger, less slippage. A stop-limit (SL-L) becomes a limit once triggered
    and therefore does not fill when the market is already beyond its limit (the old code filled it at the limit,
    which is a fill that never happens in a gap)."""
    b_open, b_high, b_low = bar
    lp, tp = o.limit_price, o.trigger_price
    if o.order_type == "LIMIT":
        if o.side == "BUY" and b_low <= lp:
            return min(lp, b_open)
        if o.side == "SELL" and b_high >= lp:
            return max(lp, b_open)
    elif o.order_type == "SL":
        if o.side == "BUY" and b_high >= tp:
            px = max(tp, b_open)
            if lp is None:
                return slip_apply(px, "BUY", slip)
            return px if px <= lp else None
        if o.side == "SELL" and b_low <= tp:
            px = min(tp, b_open)
            if lp is None:
                return slip_apply(px, "SELL", slip)
            return px if px >= lp else None
    return None


def _try_fill(o: Order) -> bool:
    start = o.created_at.replace(second=0, microsecond=0) + timedelta(minutes=1)
    bars = MinuteBar.objects.filter(instrument__symbol=o.symbol, ts__gte=start).order_by("ts").values_list("ts", "open", "high", "low")
    slip = slippage_for_symbol(o.symbol) if o.order_type == "SL" and o.limit_price is None else 0.0
    for ts, b_open, b_high, b_low in bars:
        px = _fill_price(o, (b_open, b_high, b_low), slip)
        if px is None:
            continue
        px = round(px, 2)
        with transaction.atomic():
            acct = Account.objects.select_for_update().get(user=o.user)
            o.refresh_from_db()
            if o.status != Order.Status.OPEN:
                return False
            cfg, src = effective_charge_config(acct, o.market)
            charges = compute_charges(cfg, o.side, o.product, o.qty, px)
            state = portfolio_state(o.user, o.epoch, acct.cash_for(o.market), o.market)
            ms = spec(o.market)
            local = ts.astimezone(ms.tz)
            reason = ""
            if o.side == "BUY" and o.qty * px + charges["total"] > state["cash"]:
                reason = f"Insufficient simulated cash when the order triggered at {px:.2f}."
            elif o.side == "SELL" and o.qty > held_qty(state, o.symbol, o.product):
                reason = "Not enough holdings when the order triggered."
            if reason:
                o.transition(Order.Status.REJECTED, reason, charges=charges)
            else:
                o.transition(
                    Order.Status.EXECUTED, "", price=px, executed_at=max(o.created_at, ts + timedelta(seconds=59)), charges=charges,
                    session_date=local.date(), charge_profile=src.get("name", "")[:80],
                    price_basis=f"Resting {o.order_type} order filled in the {local:%H:%M} {ms.tz_label} 1-minute bar" + (f" · slippage {slip * 1e4:.0f} bps" if slip else ""),
                )
        return True
    return False


def match_open_orders() -> int:
    filled = 0
    for o in Order.objects.filter(status=Order.Status.OPEN).select_related("user").order_by("created_at"):
        try:
            if _try_fill(o):
                filled += 1
        except Exception:
            log.exception("matching failed for %s", o.pk)
    return filled


def square_off_intraday() -> int:
    """Close every open intraday (MIS) position at market, as brokers do around 15:20 IST."""
    today = now_ist().date().isoformat()
    placed = 0
    for acct in Account.objects.select_related("user"):
        user = acct.user
        # Pending MIS orders are cancelled first, as a broker would.
        for o in Order.objects.filter(user=user, epoch=acct.ledger_epoch, status=Order.Status.OPEN, product="MIS", market="IN"):
            o.transition(Order.Status.CANCELLED, "Cancelled at intraday square-off (15:20 IST)")
        state = portfolio_state(user, acct.ledger_epoch, acct.cash_for("IN"), "IN")
        for p in state["positions"]:
            if p["product"] != "MIS" or p["qty"] <= 0:
                continue
            try:
                place_order(user, {
                    "clientOrderId": f"sqoff_{acct.pk}_{acct.ledger_epoch}_{today}_{p['symbol']}"[:64],
                    "symbol": p["symbol"], "side": "SELL", "orderType": "MARKET", "product": "MIS", "qty": p["qty"],
                    "rationale": "Automatic intraday (MIS) square-off at 15:20 IST", "_system": True,
                })
                placed += 1
            except DomainError as e:
                log.warning("square-off failed for %s %s: %s", user.pk, p["symbol"], e.message)
    return placed


def expire_day_orders() -> int:
    """Cancel OPEN orders whose session has ended (DAY validity), using each market's own clock."""
    n = 0
    for code, m in MARKETS.items():
        t = now_local(code)
        cond = {"session_date__lte": t.date()} if t.time() >= m.close else {"session_date__lt": t.date()}
        for o in Order.objects.filter(status=Order.Status.OPEN, market=code, **cond):
            o.transition(Order.Status.CANCELLED, "Expired at the end of its session (DAY validity)")
            n += 1
    return n

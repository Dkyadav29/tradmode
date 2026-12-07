"""Signal-to-order pipeline (BRD §4): seven steps, strictly sequential, no step skipped, no order
reaches the broker before every prior step has passed.

  1. Signal gate (regime confidence, directional probability, meta-model viability after costs)
  2. Participation / micro gate (strike-level OI, breadth, cash-vs-futures divergence)
  3. Event blackout and event-adjusted volatility
  4. Position sizing and the broker basket-margin + 50:50 cash check (only reached after 1-3)
  5. Gateway preflight: OPS < 9, kill switch armed, Algo ID active, static-IP / 2FA session valid
  6. Order construction (lot size read from the contract master now) and release with the Algo ID
  7. Acknowledgement / rejection logging, exit plan on the filled quantity, no automatic retry loop

`dry_run=True` runs steps 1-5 for real, constructs the orders and records a SHADOW entry instead
of releasing (paper trading, shadow mode). Every outcome is an ExecutionRecord with a veto code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.utils import timezone

from apps.brokers.adapters import BrokerError
from apps.marketdata.calendar import IST

from . import audit as xaudit
from . import contracts, costs, events, exits, rollout, sizing
from .gateway import OrderGateway
from .margin import BrokerMarginSource, EstimateMarginSource, Leg, pre_trade_check, reconcile
from .models import Contract, DeploymentState, ExecutionRecord, FnoConfig
from .ops import LIMITER
from .vetoes import (Rejected, S01_SIGNAL_GATE, S02_VOLATILITY, S03_RISK_LIMIT, S04_SERIES, S05_DATA_STALE, S06_ROLLOUT_STAGE, S07_PHASE,
                     S08_MARGIN_SOURCE, S09_RETRY_LIMIT, S10_BREADTH, S11_NAKED_SHORT, S12_LATENCY, V05_EVENT_BLACKOUT, V07_STRIKE_OI, V08_DIVERGENCE)

STEP_NAMES = {1: "Signal gate", 2: "Participation (strike OI / breadth / divergence)", 3: "Event blackout and volatility", 4: "Sizing, basket margin and cash ratio",
              5: "Gateway preflight (OPS, kill switch, Algo ID, session)", 6: "Order construction and release", 7: "Acknowledgement and exit plan"}


@dataclass
class LegSpec:
    symbol: str
    side: str                       # BUY | SELL
    role: str = "primary"           # primary | hedge
    price: float | None = None      # option premium / futures price for this leg (defaults to the signal entry)


@dataclass
class MicroSnapshot:
    as_of: datetime
    spot: float
    call_oi_above: dict | None = None      # {"strike", "oi", "oiSessionOpen"}
    put_oi_below: dict | None = None
    breadth_adv_pct: float | None = None
    divergence_score: float | None = None
    source: str = ""


@dataclass
class Signal:
    underlying: str
    direction: str                  # LONG | SHORT
    legs: list[LegSpec]
    entry: float
    stop: float
    prob: float
    regime: str
    regime_conf: float
    meta_viable: bool
    model_version: str
    signal_ts: datetime
    target: float | None = None
    meta_net_expected: float | None = None
    features: dict | None = None
    feature_hash: str = ""
    strategy_label: str = ""
    max_hold_sessions: int = 5
    instrument_class: str = "index_options"   # index_options | stock_futures | index_futures | stock_options
    micro: MicroSnapshot | None = None
    vix: float | None = None
    event_strategy_active: bool = False
    expiry_hold_validated: bool = False
    retry_allowed: bool = False
    order_type: str = "LIMIT"
    point_value: float = 1.0
    signal_key: str = ""

    def key(self) -> str:
        return self.signal_key or f"{self.underlying}:{self.direction}:{self.model_version}:{self.signal_ts.astimezone(IST):%Y-%m-%d}"

    def primary(self) -> LegSpec:
        return next((l for l in self.legs if l.role == "primary"), self.legs[0])


@dataclass
class StepResult:
    step: int
    name: str
    ok: bool
    veto: str = ""
    reason: str = ""
    data: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"step": self.step, "name": self.name, "ok": self.ok, "veto": self.veto or None, "reason": self.reason or None, "data": self.data}


@dataclass
class PipelineResult:
    order_ref: str
    mode: str
    steps: list[StepResult]
    released: bool = False
    veto: str = ""
    reason: str = ""
    orders: list[dict] = field(default_factory=list)
    size: dict | None = None
    margin: dict | None = None
    acks: list[dict] = field(default_factory=list)
    exit_plans: list[int] = field(default_factory=list)
    retry_after: datetime | None = None

    def as_dict(self) -> dict:
        return {"orderRef": self.order_ref, "mode": self.mode, "released": self.released, "veto": self.veto or None, "reason": self.reason or None,
                "steps": [s.as_dict() for s in self.steps], "orders": self.orders, "size": self.size, "margin": self.margin, "acks": self.acks,
                "exitPlans": self.exit_plans, "retryAfter": self.retry_after.isoformat() if self.retry_after else None}


# --------------------------------------------------------------------------- helpers
def _retry_check(sig: Signal, cfg: FnoConfig, now: datetime) -> None:
    """BRD step 7 / §9: a vetoed signal is discarded for the session unless the veto was transient and the
    strategy's retry policy permits one re-attempt after the cooldown."""
    start = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = ExecutionRecord.objects.filter(stage=ExecutionRecord.Stage.VETO, ts__gte=start, data__signalKey=sig.key()).exclude(veto_code=S09_RETRY_LIMIT.code).order_by("-ts")
    prior = list(rows[:10])
    if not prior:
        return
    last = prior[0]
    from .vetoes import ALL
    transient = ALL.get(last.veto_code).transient if last.veto_code in ALL else False
    if not transient or not sig.retry_allowed:
        raise Rejected(S09_RETRY_LIMIT, f"Signal was vetoed earlier this session ({last.veto_code}); non-transient or retry not permitted, discarded for the session")
    if len(prior) > cfg.max_retries_per_session:
        raise Rejected(S09_RETRY_LIMIT, f"Retry limit ({cfg.max_retries_per_session}) reached for this signal in the session")
    if now < last.ts + timedelta(seconds=cfg.retry_cooldown_sec):
        raise Rejected(S09_RETRY_LIMIT, f"Retry cooldown of {cfg.retry_cooldown_sec}s has not elapsed since {last.ts.astimezone(IST):%H:%M:%S}")


def _contracts(sig: Signal) -> dict[str, Contract]:
    out = {}
    for l in sig.legs:
        out[l.symbol] = contracts.contract_for(l.symbol)
    return out


def step1_signal_gate(sig: Signal, cfg: FnoConfig, cmap: dict[str, Contract], now: datetime) -> dict:
    if sig.direction not in ("LONG", "SHORT"):
        raise Rejected(S01_SIGNAL_GATE, f"Unknown direction {sig.direction}")
    if not sig.legs:
        raise Rejected(S01_SIGNAL_GATE, "Signal has no legs")
    if sig.regime_conf < cfg.regime_confidence_threshold:
        raise Rejected(S01_SIGNAL_GATE, f"Regime confidence {sig.regime_conf:.2f} below threshold {cfg.regime_confidence_threshold:.2f}")
    if sig.prob < cfg.directional_prob_threshold:
        raise Rejected(S01_SIGNAL_GATE, f"Directional probability {sig.prob:.2f} below threshold {cfg.directional_prob_threshold:.2f}")
    if not sig.meta_viable or (sig.meta_net_expected is not None and sig.meta_net_expected <= 0):
        raise Rejected(S01_SIGNAL_GATE, "Meta-model does not confirm viability after the statutory cost schedule")
    if abs(sig.entry - sig.stop) <= 0:
        raise Rejected(S01_SIGNAL_GATE, "Stop distance is zero")
    today = now.astimezone(IST).date()
    series = {}
    for sym, c in cmap.items():
        if c.underlying != sig.underlying.upper():
            raise Rejected(S04_SERIES, f"{sym} is a {c.underlying} contract, signal is for {sig.underlying}")
        series[sym] = contracts.validate_contract(c, today)
    shorts = [l for l in sig.legs if l.side == "SELL" and cmap[l.symbol].instrument_type in ("CE", "PE")]
    hedges = [l for l in sig.legs if l.side == "BUY" and cmap[l.symbol].instrument_type in ("CE", "PE")]
    if shorts and not hedges:
        raise Rejected(S11_NAKED_SHORT, "Short option leg without a long option hedge at entry (naked unlimited-risk selling is prohibited)")
    return {"regimeConf": sig.regime_conf, "prob": sig.prob, "metaNetExpected": sig.meta_net_expected, "series": series}


def step2_micro_gate(sig: Signal, cfg: FnoConfig, now: datetime) -> dict:
    m = sig.micro
    if m is None:
        raise Rejected(V07_STRIKE_OI, "No strike-level OI snapshot: participation is unresolved, so the signal is refused")
    age = (now - m.as_of).total_seconds()
    if age > cfg.data_staleness_limit_sec:
        raise Rejected(S05_DATA_STALE, f"Micro snapshot is {age:.0f}s old (limit {cfg.data_staleness_limit_sec}s)", {"ageSec": age})
    tol = cfg.oi_rise_tolerance_pct / 100
    data: dict = {"spot": m.spot, "ageSec": round(age, 1), "breadthAdvPct": m.breadth_adv_pct, "divergenceScore": m.divergence_score}
    if sig.direction == "LONG":
        node = m.call_oi_above
        if not node or node.get("oiSessionOpen") is None or node.get("oi") is None:
            raise Rejected(V07_STRIKE_OI, "Call OI at the strike immediately above spot is unavailable")
        rising = node["oi"] > node["oiSessionOpen"] * (1 + tol)
        data["callOiAbove"] = {**node, "rising": rising}
        if rising:
            raise Rejected(V07_STRIKE_OI, f"Call OI at {node.get('strike')} is rising on the session ({node['oiSessionOpen']:.0f} -> {node['oi']:.0f}): supply overhead", data)
        if m.breadth_adv_pct is None:
            raise Rejected(S10_BREADTH, "Breadth (advancing %) unavailable for a long index signal")
        if m.breadth_adv_pct < cfg.breadth_long_min_pct:
            raise Rejected(S10_BREADTH, f"Only {m.breadth_adv_pct:.0f}% of constituents advancing; long trades need >= {cfg.breadth_long_min_pct:.0f}%", data)
    else:
        node = m.put_oi_below
        if not node or node.get("oiSessionOpen") is None or node.get("oi") is None:
            raise Rejected(V07_STRIKE_OI, "Put OI at the strike immediately below spot is unavailable")
        rising = node["oi"] > node["oiSessionOpen"] * (1 + tol)
        data["putOiBelow"] = {**node, "rising": rising}
        if rising:
            raise Rejected(V07_STRIKE_OI, f"Put OI at {node.get('strike')} is rising on the session ({node['oiSessionOpen']:.0f} -> {node['oi']:.0f}): aggressive dip-buying contradicts the short", data)
        if m.breadth_adv_pct is not None and m.breadth_adv_pct >= cfg.breadth_short_max_pct:
            raise Rejected(S10_BREADTH, f"{m.breadth_adv_pct:.0f}% of constituents advancing contradicts the short thesis", data)
    if m.divergence_score is not None and m.divergence_score > cfg.divergence_threshold:
        raise Rejected(V08_DIVERGENCE, f"Cash-vs-futures positioning divergence {m.divergence_score:.2f} above threshold {cfg.divergence_threshold:.2f}", data)
    return data


def step3_event_volatility(sig: Signal, cfg: FnoConfig, now: datetime) -> dict:
    session = now.astimezone(IST).date()
    ev = events.blackout_event(session)
    data: dict = {"sessionDate": session.isoformat(), "blackoutEvent": ev.name if ev else None, "multiplier": 1.0}
    if ev and not sig.event_strategy_active:
        raise Rejected(V05_EVENT_BLACKOUT, f"{session} is inside the blackout window of {ev.name} ({ev.date}) and no validated event strategy is active", data)
    if sig.vix is not None:
        adj = events.adjusted_vix(sig.vix, session, cfg.event_vix_sessions)
        gate = events.volatility_gate(adj["adjusted"], sig.regime, cfg.vix_bands or {}, cfg.vix_reduce_factor)
        data.update({"vix": adj, "volatilityGate": gate, "multiplier": gate["multiplier"]})
        if gate["action"] == "veto":
            raise Rejected(S02_VOLATILITY, f"Adjusted VIX {adj['adjusted']:.1f} is above the {sig.regime} band {gate['band']}", data)
    else:
        data["vix"] = None
    return data


def _capital(cfg: FnoConfig, source) -> float:
    if cfg.trading_capital > 0:
        return cfg.trading_capital
    if source is not None:
        try:
            return float(source.funds_detail().get("net") or 0)
        except Rejected:
            return 0.0
    return 0.0


def _day_pnl(source) -> float:
    if isinstance(source, BrokerMarginSource):
        try:
            return float(sum(float(p.get("pnl") or 0) for p in source.adapter.positions()))
        except BrokerError:
            return 0.0
    return 0.0


def step4_size_and_margin(sig: Signal, cfg: FnoConfig, cmap: dict[str, Contract], registration, source, *, dry_run: bool, vol_multiplier: float,
                          state: DeploymentState, ro, now: datetime) -> tuple[dict, list[Leg], object]:
    if dry_run:
        mult_info = {"multiplier": rollout.STAGE_MULTIPLIER.get(ro.stage, 0.0) if ro else 1.0, "phaseMultiplier": rollout.PHASE_MULTIPLIER.get(state.phase, 0.0), "rolloutStage": ro.stage if ro else None, "preview": True}
    else:
        if ro is None:
            raise Rejected(S06_ROLLOUT_STAGE, f"Model version {sig.model_version} has no staged rollout: it cannot trade live")
        mult_info = rollout.size_multiplier(state.phase, ro)
        if mult_info["phaseMultiplier"] <= 0:
            raise Rejected(S07_PHASE, f"Deployment phase {state.phase} does not permit live orders", mult_info)
        if mult_info["rolloutMultiplier"] <= 0:
            raise Rejected(S06_ROLLOUT_STAGE, f"Model version {sig.model_version} is in stage {ro.stage}: no orders are sent", mult_info)
    if source is None:
        if not dry_run:
            raise Rejected(S08_MARGIN_SOURCE, "No broker basket-margin source; a live order cannot be sized against a local estimate")
        source = EstimateMarginSource(cash=cfg.trading_capital)
    capital = _capital(cfg, source)
    if capital <= 0:
        raise Rejected(S03_RISK_LIMIT, "Trading capital is unknown (set FnoConfig.trading_capital or connect a broker with funds)")
    fcfg = costs.charge_config()
    prim = cmap[sig.primary().symbol]
    stop_dist = abs(sig.entry - sig.stop)
    rt = 0.0
    for l in sig.legs:
        c = cmap[l.symbol]
        rt += costs.round_trip_cost_per_lot(fcfg, c.instrument_type, l.side, c.lot_size, l.price if l.price is not None else sig.entry)
    lpl = sizing.loss_per_lot(stop_dist, prim.lot_size, sig.point_value, rt)
    size = sizing.lots_for(capital, cfg.risk_per_trade_pct, lpl, multiplier=mult_info["multiplier"] * vol_multiplier)
    if size.lots < 1:
        raise Rejected(S03_RISK_LIMIT, f"Position size rounds to zero lots (risk budget {size.risk_budget:,.0f} vs loss per lot {lpl:,.0f}, multiplier {mult_info['multiplier'] * vol_multiplier:.2f})", size.as_dict())
    risk = sizing.risk_vetoes(capital=capital, day_pnl=_day_pnl(source), open_risk=exits.open_risk(registration), new_risk=size.lots * lpl,
                              daily_loss_limit_pct=cfg.daily_loss_limit_pct, heat_cap_pct=cfg.portfolio_heat_cap_pct)
    legs = []
    for l in sig.legs:
        c = cmap[l.symbol]
        price = l.price if l.price is not None else sig.entry
        und_px = sig.micro.spot if sig.micro else (sig.entry if c.instrument_type == "FUT" else c.strike)
        legs.append(Leg(c.symbol, c.instrument_type, l.side, size.lots * c.lot_size, price, c.underlying, c.is_index, c.expiry, und_px, c.source_keys))
    quote = pre_trade_check(source, legs, cfg.min_cash_ratio_pct, now)
    if dry_run and isinstance(source, BrokerMarginSource):
        reconcile(legs, quote.total, now.astimezone(IST).date())
    return {**size.as_dict(), "sizeMultiplier": mult_info, "volatilityMultiplier": vol_multiplier, "roundTripCostPerLot": round(rt, 2), "risk": risk, "capital": capital}, legs, quote


def construct_orders(sig: Signal, legs: list[Leg], cmap: dict[str, Contract], order_ref: str) -> list[dict]:
    """Step 6 construction: lot size read from the contract master NOW. Hedge (long option) legs first."""
    out = []
    for i, (spec, leg) in enumerate(zip(sig.legs, legs)):
        lot = contracts.lot_size_for(leg.symbol)
        if leg.qty % lot != 0:
            raise Rejected(S04_SERIES, f"Contract master lot for {leg.symbol} changed to {lot} during sizing; re-run the signal")
        c = cmap[leg.symbol]
        out.append({"symbol": leg.symbol, "exchange": c.exchange, "side": leg.side, "order_type": sig.order_type, "product": "NRML", "qty": leg.qty, "lot_size": lot, "lots": leg.qty // lot,
                    "limit_price": leg.price if sig.order_type == "LIMIT" else None, "trigger_price": None, "client_order_id": f"{order_ref}-{i}", "role": spec.role,
                    "source_keys": c.source_keys, "instrument_type": c.instrument_type})
    out.sort(key=lambda o: 0 if (o["side"] == "BUY" and o["instrument_type"] in ("CE", "PE")) else 1)
    return out


# --------------------------------------------------------------------------- main
def run(sig: Signal, *, registration, dry_run: bool = True, margin_source=None, adapter=None, now: datetime | None = None, limiter=LIMITER, user=None) -> PipelineResult:
    cfg = FnoConfig.get()
    now = now or timezone.now()
    state = DeploymentState.get()
    ro = rollout.current(sig.model_version)
    ref = xaudit.new_order_ref()
    fh = sig.feature_hash or xaudit.feature_hash(sig.features)
    ctx = {"model_version": sig.model_version[:80], "rollout_stage": ro.stage if ro else "", "phase": state.phase, "signal_ts": sig.signal_ts, "feature_hash": fh}
    mode = "dry_run" if dry_run else "live"
    res = PipelineResult(ref, mode, [])
    prim_sym = sig.primary().symbol
    summary = {"underlying": sig.underlying, "direction": sig.direction, "legs": [{"symbol": l.symbol, "side": l.side, "role": l.role} for l in sig.legs], "entry": sig.entry, "stop": sig.stop,
               "target": sig.target, "prob": sig.prob, "regime": sig.regime, "regimeConf": sig.regime_conf, "strategy": sig.strategy_label, "signalKey": sig.key(), "mode": mode}
    xaudit.record(ExecutionRecord.Stage.SIGNAL, ref, registration=registration, symbol=prim_sym, data=summary, **ctx)

    if margin_source is None and not dry_run and registration is not None:
        margin_source = BrokerMarginSource(registration.connection, adapter) if adapter is not None else BrokerMarginSource(registration.connection)

    def veto(step: int, e: Rejected) -> PipelineResult:
        res.steps.append(StepResult(step, STEP_NAMES[step], False, e.code, e.reason, e.data))
        res.veto, res.reason = e.code, e.reason
        if e.veto.transient and sig.retry_allowed:
            res.retry_after = now + timedelta(seconds=cfg.retry_cooldown_sec)
        xaudit.record(ExecutionRecord.Stage.VETO, ref, registration=registration, symbol=prim_sym, veto_code=e.code, reason=e.reason[:400], order={"legs": summary["legs"], "proposed": res.orders},
                      data={"step": step, "signalKey": sig.key(), **{k: v for k, v in e.data.items() if k != "raw"}}, **ctx)
        return res

    step = 0
    try:
        _retry_check(sig, cfg, now)
        step = 1
        cmap = _contracts(sig)
        res.steps.append(StepResult(1, STEP_NAMES[1], True, data=step1_signal_gate(sig, cfg, cmap, now)))
        step = 2
        res.steps.append(StepResult(2, STEP_NAMES[2], True, data=step2_micro_gate(sig, cfg, now)))
        step = 3
        d3 = step3_event_volatility(sig, cfg, now)
        res.steps.append(StepResult(3, STEP_NAMES[3], True, data=d3))
        step = 4
        size, legs, quote = step4_size_and_margin(sig, cfg, cmap, registration, margin_source, dry_run=dry_run, vol_multiplier=d3["multiplier"], state=state, ro=ro, now=now)
        res.size, res.margin = size, quote.as_dict()
        res.steps.append(StepResult(4, STEP_NAMES[4], True, data={"size": size, "margin": quote.as_dict()}))
        step = 5
        gw = OrderGateway(registration, limiter=limiter)
        res.steps.append(StepResult(5, STEP_NAMES[5], True, data=gw.preflight(now)))
        step = 6
        res.orders = construct_orders(sig, legs, cmap, ref)
        latency = (now - sig.signal_ts).total_seconds()
        limit = (cfg.signal_latency_limit_sec or {}).get(sig.instrument_class)
        if limit is not None and latency > limit:
            raise Rejected(S12_LATENCY, f"Signal is {latency:.1f}s old; limit for {sig.instrument_class} is {limit}s", {"latencySec": latency})
        if dry_run:
            res.steps.append(StepResult(6, STEP_NAMES[6], True, data={"latencySec": round(latency, 2), "released": False, "note": "dry run: orders constructed, nothing sent"}))
            xaudit.record(ExecutionRecord.Stage.SHADOW, ref, registration=registration, symbol=prim_sym, order={"orders": res.orders, "size": size}, data={"signalKey": sig.key(), "margin": quote.as_dict(), "steps": [s.as_dict() for s in res.steps]}, **ctx)
            return res
        if (now - quote.as_of).total_seconds() > cfg.margin_quote_max_age_sec:
            raise Rejected(S08_MARGIN_SOURCE, "Broker margin quote is older than the allowed age; re-run the signal")
        for o in res.orders:
            r = gw.release(o, order_ref=ref, adapter=adapter, now=now, context=ctx)
            res.acks.append({"symbol": o["symbol"], "side": o["side"], "qty": o["qty"], **{k: v for k, v in r.items() if k != "order"}})
            if r["status"] != "ACK":
                res.reason = f"{o['symbol']} {o['side']} rejected by broker: {r.get('reason')}"
                break
        res.released = any(a["status"] == "ACK" for a in res.acks)
        res.steps.append(StepResult(6, STEP_NAMES[6], res.released, reason=res.reason, data={"latencySec": round(latency, 2), "acks": res.acks}))
        step = 7
        for o, a in zip(res.orders, res.acks):
            if a["status"] == "ACK" and o["role"] == "primary":
                plan = exits.create_plan(order_ref=ref, registration=registration, contract=cmap[o["symbol"]], side=o["side"], filled_qty=o["qty"], entry_price=sig.entry, stop=sig.stop,
                                         target=sig.target, max_hold_sessions=sig.max_hold_sessions, cfg=cfg, now=now, expiry_hold_validated=sig.expiry_hold_validated)
                res.exit_plans.append(plan.pk)
        partial = len(res.acks) < len(res.orders) or any(a["status"] != "ACK" for a in res.acks)
        res.steps.append(StepResult(7, STEP_NAMES[7], not partial, reason="Partial structure: some legs were rejected; review open legs manually" if partial else "", data={"exitPlans": res.exit_plans}))
        return res
    except Rejected as e:
        return veto(step or 1, e)


# --------------------------------------------------------------------------- parsing (API)
def _dt(v) -> datetime:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=IST)
    d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=IST)


def signal_from_dict(p: dict) -> Signal:
    legs = [LegSpec(l["symbol"].upper(), l["side"].upper(), l.get("role", "primary"), l.get("price")) for l in p.get("legs") or []]
    if legs and not any(l.role == "primary" for l in legs):
        legs[0].role = "primary"
    m = p.get("micro")
    micro = MicroSnapshot(_dt(m["asOf"]), float(m["spot"]), m.get("callOiAbove"), m.get("putOiBelow"), m.get("breadthAdvPct"), m.get("divergenceScore"), m.get("source", "")) if m else None
    return Signal(
        underlying=str(p["underlying"]).upper(), direction=str(p["direction"]).upper(), legs=legs, entry=float(p["entry"]), stop=float(p["stop"]), prob=float(p["prob"]),
        regime=str(p.get("regime", "default")), regime_conf=float(p.get("regimeConf", 0)), meta_viable=bool(p.get("metaViable", False)), model_version=str(p["modelVersion"]),
        signal_ts=_dt(p.get("signalTs") or timezone.now()), target=p.get("target"), meta_net_expected=p.get("metaNetExpected"), features=p.get("features"), feature_hash=p.get("featureHash", ""),
        strategy_label=p.get("strategy", ""), max_hold_sessions=int(p.get("maxHoldSessions", 5)), instrument_class=p.get("instrumentClass", "index_options"), micro=micro, vix=p.get("vix"),
        event_strategy_active=bool(p.get("eventStrategyActive", False)), expiry_hold_validated=bool(p.get("expiryHoldValidated", False)), retry_allowed=bool(p.get("retryAllowed", False)),
        order_type=p.get("orderType", "LIMIT").upper(), point_value=float(p.get("pointValue", 1.0)), signal_key=p.get("signalKey", ""),
    )

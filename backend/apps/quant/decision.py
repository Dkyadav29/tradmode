"""Deterministic decision engine (MODE D — live analysis; never places orders).

For one symbol it combines the ACTIVE (validated + admin-approved) strategies, the stock and
market regimes, higher-timeframe context, data freshness and the user's risk limits, and
returns BUY / SELL / WAIT with a full, priced trade plan. Any failed check produces WAIT with
the reason. No language model is involved anywhere in this path.
"""

from __future__ import annotations

import math
import time
from collections import deque
from datetime import datetime, timedelta

from django.utils import timezone

from apps.marketdata.calendar import next_trading_day, session_close_dt, spec as market_spec
from apps.marketdata.models import Instrument
from apps.trading.charges import compute_charges, effective_charge_config
from apps.trading.engine import ledger_orders, serialize_order
from apps.trading.ledger import derive_portfolio

from . import features as F
from . import metrics as M
from . import regime as R
from . import stats as S
from .ml import workflow as WF
from .research import MAX_SECTOR_FOR_PAIRS, ML_TRAIN_ROWS
from .backtest import RISK_STOP_ATR, CostModel, bench_context, simulate_symbol, slip_series
from .data import Series, benchmark_for, freshness, load_symbol, load_universe
from .models import Decision, RiskProfile, StrategyVersion
from .strategies import FAMILIES, Ctx, describe

LATENCY: deque = deque(maxlen=5000)  # recent stage timings (ms), all decisions incl. WAIT
DEFAULT_HORIZON = 20


# --------------------------------------------------------------------------- helpers
def tick_round(x: float, tick: float, mode: str = "nearest") -> float:
    if not tick or tick <= 0:
        return round(x, 2)
    q = x / tick
    q = math.floor(q + 1e-9) if mode == "down" else math.ceil(q - 1e-9) if mode == "up" else round(q)
    return round(q * tick, 4)


def _laplace(k: int, n: int) -> float:
    return (k + 1) / (n + 2)


class Context:
    """Shared, per-request state (benchmark, market regime, strategies, user portfolio)."""

    def __init__(self, user, market: str):
        t = time.perf_counter()
        self.user = user
        self.market = market
        self.bench = benchmark_for(market)
        self.bctx = bench_context(self.bench)
        self.market_regime = R.classify(self.bench, market) if self.bench and len(self.bench) >= 210 else None
        self.strategies = list(StrategyVersion.objects.filter(market=market, status=StrategyVersion.Status.ACTIVE).select_related("experiment"))
        self.profile = RiskProfile.objects.get_or_create(user=user)[0] if user else RiskProfile()
        self._xs: dict[int, set] = {}
        self._panels: dict[int, WF.Panel] = {}
        self._partners: dict[str, tuple | None] = {}
        self._universe = None
        self.portfolio = self._portfolio() if user else None
        self.setup_ms = (time.perf_counter() - t) * 1000

    def _portfolio(self) -> dict:
        acct = self.user.account
        orders = [serialize_order(o) for o in ledger_orders(self.user, acct.ledger_epoch, self.market)]
        state = derive_portfolio(orders, acct.cash_for(self.market))
        held = {}
        for p in state["positions"]:
            if p["qty"] > 0:
                held.setdefault(p["symbol"], {"qty": 0, "byProduct": {}})
                held[p["symbol"]]["qty"] += p["qty"]
                held[p["symbol"]]["byProduct"][p["product"]] = p["qty"]
        closes, sectors, series = {}, {}, {}
        for inst in Instrument.objects.filter(symbol__in=list(held)):
            s, _ = load_symbol(inst.symbol)
            if s and len(s):
                closes[inst.symbol], sectors[inst.symbol], series[inst.symbol] = s.c[-1], inst.sector or "Other", s
        invested = sum(held[sym]["qty"] * closes.get(sym, 0) for sym in held)
        equity = state["cash"] + invested
        # equity path from executed orders for daily-loss / drawdown checks
        path = self._equity_path(orders, acct.cash_for(self.market), series)
        today_change = (path[-1] / path[-2] - 1) if len(path) >= 2 and path[-2] else 0.0
        peak = max(path) if path else equity
        dd = (path[-1] / peak - 1) if path and peak else 0.0
        sector_value: dict[str, float] = {}
        for sym, h in held.items():
            sector_value[sectors.get(sym, "Other")] = sector_value.get(sectors.get(sym, "Other"), 0) + h["qty"] * closes.get(sym, 0)
        cfg, src = effective_charge_config(acct, self.market)
        return {"cash": state["cash"], "equity": equity, "invested": invested, "held": held, "closes": closes, "sectors": sectors,
                "series": series, "sectorValue": sector_value, "dayChange": today_change, "drawdown": dd, "charges": cfg, "chargeProfile": src}

    @staticmethod
    def _equity_path(orders: list[dict], start_cash: float, series: dict[str, Series]) -> list[float]:
        ex = sorted([o for o in orders if o["status"] == "EXECUTED"], key=lambda o: (o["sessionDate"], o.get("executedAt") or ""))
        if not ex:
            return [start_cash]
        days = sorted({d.isoformat() for s in series.values() for d in s.dates[-60:]} | {o["sessionDate"] for o in ex})
        idx = {sym: {d.isoformat(): c for d, c in zip(s.dates, s.c)} for sym, s in series.items()}
        qty: dict[str, int] = {}
        last: dict[str, float] = {}
        cash, k, out = start_cash, 0, []
        for d in days:
            while k < len(ex) and ex[k]["sessionDate"] <= d:
                o = ex[k]
                k += 1
                sign = 1 if o["side"] == "BUY" else -1
                qty[o["symbol"]] = qty.get(o["symbol"], 0) + sign * o["qty"]
                cash += -sign * o["qty"] * o["price"] - o["charges"]["total"]
                last.setdefault(o["symbol"], o["price"])
            for sym in qty:
                if d in idx.get(sym, {}):
                    last[sym] = idx[sym][d]
            out.append(cash + sum(q * last.get(sym, 0) for sym, q in qty.items()))
        return out

    def partner_for(self, s: Series) -> tuple | None:
        """(partner Series, hedge ratio, screen details) for the relative-value family: the same-sector peer whose
        log-price spread with `s` is most clearly stationary on all completed history up to the latest bar. A moving
        re-estimation in Chan's sense — nothing after today is used. None when no peer passes the 5% test."""
        if s.symbol not in self._partners:
            best = None
            if s.sector and s.sector != "Other":
                if self._universe is None:
                    self._universe, _ = load_universe(self.market)
                peers = [u for u in self._universe if (u.sector or "Other") == s.sector and u.symbol != s.symbol]
                if 1 <= len(peers) <= MAX_SECTOR_FOR_PAIRS:
                    best = S.best_partner(s, peers)
            by_sym = {u.symbol: u for u in (self._universe or [])}
            self._partners[s.symbol] = (by_sym[best["symbol"]], best["beta"], best) if best else None
        return self._partners[s.symbol]

    def xs_members(self, sv: StrategyVersion) -> set:
        """Current top-K members for an active cross-sectional (momentum) or ML-ranked strategy."""
        if sv.pk not in self._xs:
            if self._universe is None:
                self._universe, _ = load_universe(self.market)
            p = sv.spec["params"]
            K = p["top_k"]
            if sv.spec["overlay"].get("regime") == "bench_up" and self.bench and not self.bctx.get(self.bench.dates[-1], (False, False))[0]:
                self._xs[sv.pk] = set()
            elif FAMILIES[sv.family].kind == "ml":
                self._xs[sv.pk] = self._ml_members(p, K)
            else:
                L = p["lookback"]
                latest = max(s.dates[-1] for s in self._universe)
                scores = [(s.c[-6] / s.c[-6 - L] - 1, s.symbol) for s in self._universe if len(s) > L + 6 and s.dates[-1] == latest and s.v[-1] > 0]
                self._xs[sv.pk] = {sym for _, sym in sorted(scores, reverse=True)[:K]}
        return self._xs[sv.pk]

    def _ml_members(self, p: dict, K: int) -> set:
        """Re-fits the ml_rank model on the latest history (the same walk-forward code path the backtest used) and
        returns the top-K symbols on the benchmark's last session."""
        if self.bench is None or len(self.bench) < 400:
            return set()
        h = p["horizon"]
        if h not in self._panels:
            self._panels[h] = WF.Panel(self._universe, self.bench, h)
        ranker = WF.MLRanker(self._panels[h], p["model"], h, max_rows=ML_TRAIN_ROWS)
        scores = ranker.scores(self.bench.dates, len(self.bench.dates) - 1)
        return {sym for _, sym in scores[:K]}


# --------------------------------------------------------------------------- votes
def _votes(ctx: Context, s: Series, stock_regime: dict) -> list[dict]:
    x = Ctx(s)
    slips = slip_series(s)
    costs = CostModel(0, 0)
    out = []
    for sv in ctx.strategies:
        fam = FAMILIES[sv.family]
        ho = sv.experiment.metrics.get("holdout", {})
        allowed, why = R.strategy_allowed(fam.kind, stock_regime, ctx.market_regime)
        vote = {"strategyId": sv.pk, "version": sv.version, "family": fam.id, "label": fam.label, "kind": fam.kind,
                "allowed": allowed, "blockedBy": why, "signal": "NONE", "inPosition": False, "detail": "",
                "holdout": {k: ho.get(k) for k in ("sharpe", "trades", "winRate", "winRateCI", "profitFactor", "expectancy", "expectancyGross", "avgBars", "t1Samples", "t1HitRate", "t1HitRateCI", "psr", "maxDrawdown",
                                                   "maxDrawdownDuration", "kellyFraction", "kellyHalf", "worstTrade", "kellyLeverage")},
                "spec": sv.spec, "describe": describe(sv.spec)}
        if fam.kind in ("cross_sectional", "ml"):
            member = s.symbol in ctx.xs_members(sv)
            basket = "model-ranked" if fam.kind == "ml" else "momentum"
            vote["inPosition"] = member
            vote["signal"] = "BUY" if member else "NONE"
            vote["detail"] = f"In the current top-K {basket} basket" if member else f"Not in the current top-K {basket} basket"
        else:
            if fam.id == "pair_rev":
                pr = ctx.partner_for(s)
                x.partner = (pr[0], pr[1]) if pr else None
                if pr is None:
                    vote["detail"] = "No cointegrated same-sector peer on current history (Engle–Granger test at 5%)"
                    out.append(vote)
                    continue
                vote["partner"] = {k: pr[2].get(k) for k in ("symbol", "beta", "tstat", "halfLife", "days")}
            r = simulate_symbol(x, sv.spec, costs, ctx.bctx, slips)
            open_tr = r.trades[-1] if r.trades and r.trades[-1].reason == "open" else None
            vote["inPosition"] = open_tr is not None
            if r.pending_entry:
                vote["signal"], vote["detail"] = "BUY", f"Entry rule fired on the {s.dates[-1]} close"
            elif open_tr is not None and r.pending_exit:
                vote["signal"], vote["detail"] = "EXIT", f"{'Time stop' if r.pending_exit == 'time' else 'Exit rule'} fired on the {s.dates[-1]} close"
            elif open_tr is not None:
                vote["signal"], vote["detail"] = "HOLD", f"Strategy has been long since {open_tr.entry_date}"
            elif r.raw_entry_last and not r.regime_ok_last:
                vote["detail"] = "Entry rule fired but the strategy's market-regime filter is off"
        out.append(vote)
    return out


# --------------------------------------------------------------------------- main
def decide(ctx: Context, symbol: str, persist: bool = True, now: datetime | None = None) -> dict:
    t0 = time.perf_counter()
    lat: dict[str, float] = {"context": round(ctx.setup_ms, 2)}
    now = now or timezone.now()
    s, inst = load_symbol(symbol)
    if inst is None:
        return {"symbol": symbol.upper(), "signal": "WAIT", "error": "Unknown symbol"}
    ms = market_spec(inst.market)
    fresh = freshness(inst, s, now)
    lat["data"] = round((time.perf_counter() - t0) * 1000, 2)

    t1 = time.perf_counter()
    stock_regime = R.classify(s, inst.market, news_count=R.news_count(inst.symbol, inst.market)) if len(s) else {"primary": "UNCERTAIN", "flags": [], "reason": "No data"}
    votes = _votes(ctx, s, stock_regime) if len(s) >= 210 else []
    lat["signals"] = round((time.perf_counter() - t1) * 1000, 2)

    t2 = time.perf_counter()
    out = _plan(ctx, inst, s, fresh, stock_regime, votes, now)
    lat["risk"] = round((time.perf_counter() - t2) * 1000, 2)
    lat["total"] = round((time.perf_counter() - t0) * 1000 + ctx.setup_ms, 2)
    out["latencyMs"] = lat
    LATENCY.append(lat)
    if persist and ctx.user and out["signal"] in ("BUY", "SELL"):
        sess = s.dates[-1]
        Decision.objects.create(
            user=ctx.user, market=inst.market, symbol=inst.symbol, session_date=sess, signal=out["signal"], action=out.get("action", ""),
            strategy_id=out.get("strategy", {}).get("id"), entry=out.get("entryPrice"), stop=out.get("stopLoss"), target1=out.get("targets", [None])[0],
            forecast_t1=out.get("forecastT1"), expires_at=datetime.fromisoformat(out["signalExpiry"]) if out.get("signalExpiry") else None,
            horizon_sessions=out.get("horizonSessions") or DEFAULT_HORIZON, payload=out, latency_ms=lat,
        )
    return out


def _base(inst: Instrument, s: Series, fresh: dict, stock_regime: dict, ctx: Context, votes: list[dict]) -> dict:
    ms = market_spec(inst.market)
    tf = stock_regime.get("timeframes") or {}
    return {
        "stock": inst.name, "symbol": inst.symbol, "exchange": inst.exchange, "instrument": "Equity (cash)" if inst.kind == "EQ" else inst.kind,
        "currency": ms.currency, "currentPrice": fresh.get("lastMinuteClose") if fresh.get("lastMinuteClose") and fresh.get("lastMinuteBarAgeSec", 1e9) < 900 else (s.c[-1] if len(s) else None),
        "lastClose": s.c[-1] if len(s) else None, "sessionDate": s.dates[-1].isoformat() if len(s) else None,
        "dataSource": _source_label(), "dataFreshness": fresh,
        "marketRegime": ctx.market_regime and {k: ctx.market_regime.get(k) for k in ("primary", "label", "flags", "flagLabels", "reason")},
        "stockRegime": {k: stock_regime.get(k) for k in ("primary", "label", "flags", "flagLabels", "reason", "metrics")},
        "timeframes": tf, "votes": votes, "tradingStyle": "Positional (daily bars, delivery)",
        "unsupported": [
            "Intraday short entry / short covering: not generated — no validated short strategy, and the paper engine does not simulate short selling.",
            "Order-book depth, bid-ask spread and options data are not available from the current data source, so market-order suitability and microstructure signals are not assessed.",
        ],
    }


def _source_label() -> str:
    from apps.marketdata.services import source_info

    try:
        si = source_info()
        return f"{si['label']} ({si['kind']})"
    except Exception:
        return "stored bars"


def _wait(base: dict, reasons: list[str], explain: str | None = None) -> dict:
    return {**base, "signal": "WAIT", "action": "NO_TRADE", "reasons": reasons,
            "explanation": explain or ("No trade. " + " ".join(reasons))}


def _plan(ctx: Context, inst: Instrument, s: Series, fresh: dict, sr: dict, votes: list[dict], now: datetime) -> dict:
    base = _base(inst, s, fresh, sr, ctx, votes)
    prof = ctx.profile
    if prof.kill_switch:
        return _wait(base, ["Kill switch is on (Risk limits). No executable signals are produced."])
    if not fresh["ok"]:
        return _wait(base, ["Data check failed: " + " ".join(fresh["issues"])], "No trade: the data is stale or inconsistent, so no price here can be relied on for an order.")
    if len(s) < 210:
        return _wait(base, [f"Only {len(s)} sessions of history; at least 210 are needed."])
    if not ctx.strategies:
        return _wait(base, ["No strategy is both validated out-of-sample and approved by an admin yet. Run research in Quant Lab → Research, then approve a validated strategy."])

    held = (ctx.portfolio or {}).get("held", {}).get(inst.symbol)
    allowed = [v for v in votes if v["allowed"]]
    buys = [v for v in allowed if v["signal"] == "BUY"]
    exits = [v for v in votes if v["signal"] == "EXIT"]

    a14 = F.atr(s.h, s.l, s.c, 14)[-1]
    c = s.c[-1]
    tick = s.tick
    if not a14:
        return _wait(base, ["ATR unavailable."])
    day_move = c / s.c[-2] - 1
    expiry = session_close_dt(next_trading_day(s.dates[-1] + timedelta(days=1), inst.market), inst.market)
    if expiry < now:  # signal from an older session already expired
        return _wait(base, ["The latest completed session's signal window has passed."])

    # ------------------------------------------------------------ SELL (exit an existing holding)
    if held and (exits or sr["primary"] == "STRONG_BEARISH" and "BREAKDOWN" in sr["flags"]):
        why = [f"{v['label']} v{v['version']}: {v['detail']}" for v in exits] or ["Stock is in a strong bearish regime with a 55-day breakdown."]
        product = "CNC" if held["byProduct"].get("CNC") else "MIS"
        qty = held["qty"]
        limit = tick_round(c - 0.25 * a14, tick, "down")
        cfg = ctx.portfolio["charges"]
        ch = compute_charges(cfg, "SELL", product, qty, limit)
        return {**base, "signal": "SELL", "action": "DELIVERY_SALE" if product == "CNC" else "LONG_EXIT",
                "entryPrice": limit, "entryRange": [tick_round(c - 0.5 * a14, tick, "down"), tick_round(c, tick)], "orderType": "LIMIT",
                "quantity": qty, "charges": ch, "signalExpiry": expiry.isoformat(), "reasons": why,
                "stopLoss": None, "targets": [], "modelConfidence": None,
                "explanation": f"Exit signal for a stock you hold ({qty} shares). " + " ".join(why) + f" A limit sell near {limit} (about a quarter ATR below the last close) aims to get filled at the next open.",
                "invalidation": ["Price gaps up above the last close by more than 1 ATR (re-check before selling)."]}

    if not buys:
        reasons = []
        if exits:
            reasons.append("Active strategies show exit signals (you do not hold this stock).")
        blocked = [f"{v['label']}: {v['blockedBy']}" for v in votes if not v["allowed"]]
        reasons.append("No active strategy has a fresh entry signal on the latest close.")
        if blocked:
            reasons.append("Regime-disabled: " + "; ".join(blocked[:3]) + ".")
        return _wait(base, reasons)
    if exits:
        return _wait(base, ["Conflicting signals: " + ", ".join(v["label"] for v in buys) + " say BUY while " + ", ".join(v["label"] for v in exits) + " say EXIT."])
    if held:
        return _wait(base, [f"You already hold {held['qty']} shares; the engine does not pyramid positions."])
    if abs(day_move) >= 0.095:
        return _wait(base, [f"Last session moved {day_move:+.1%}: possible circuit-band move; the next open is too uncertain to price."])

    # ------------------------------------------------------------ BUY plan
    best = max(buys, key=lambda v: v["holdout"].get("sharpe") or -9)
    ho = best["holdout"]
    sv = next(x for x in ctx.strategies if x.pk == best["strategyId"])
    fam = FAMILIES[sv.family]
    # Holding horizon: for mean-reversion hypotheses the Ornstein-Uhlenbeck half-life of the reverting series is the
    # robust estimate (Chan ex. 7.5); otherwise the average out-of-sample holding period.
    half_life = ((sv.experiment.metrics or {}).get("halfLife") or {}).get("medianSessions")
    if fam.kind == "mean_reversion" and half_life:
        horizon, holding_basis = max(1, round(half_life)), f"Ornstein–Uhlenbeck half-life of the reverting series ({half_life:.1f} sessions, Chan ex. 7.5)"
    else:
        horizon, holding_basis = max(1, round(ho.get("avgBars") or DEFAULT_HORIZON)), "Average out-of-sample holding period"
    stop_k = sv.spec["overlay"].get("stop_atr") or RISK_STOP_ATR
    slip = slip_series(s)[-1]
    entry_limit = tick_round(c + 0.25 * a14, tick, "down")
    range_lo = tick_round(c - 0.25 * a14, tick, "up")
    exp_exec = min(entry_limit, tick_round(c * (1 + slip), tick, "up"))
    stop = tick_round(exp_exec - stop_k * a14, tick, "down")
    risk_ps = exp_exec - stop
    targets = [tick_round(exp_exec + k * risk_ps, tick, "up") for k in (1, 2, 3)]
    cur = base["currentPrice"]
    if cur and fresh.get("lastMinuteBarAt") and fresh["lastMinuteBarAt"][:10] > base["sessionDate"] and cur > entry_limit:
        return _wait(base, [f"Price has already moved to {cur} today, above the entry range high {entry_limit}. Do not chase."])

    # gap risk: share of the past year's sessions that opened below the prior close by more than the stop distance
    gaps = [(s.o[i] - s.c[i - 1]) / s.c[i - 1] for i in range(max(1, len(s) - 250), len(s))]
    stop_pct = risk_ps / exp_exec
    gap_through = sum(1 for g in gaps if g <= -stop_pct) / len(gaps) if gaps else 0
    worst_gap = min(gaps) if gaps else 0

    # ensemble / timeframe / regime -> model confidence (separate from historical win rate)
    tf = base["timeframes"]
    tf_score = sum(tf.get(k, 0) for k in ("weekly", "monthly"))
    tf_factor = {2: 1.0, 1: 0.9, 0: 0.75, -1: 0.55, -2: 0.4}[tf_score]
    # Strategies that are silent today are not disagreement; supportive = fresh BUY or already long.
    supportive = sum(1 for v in allowed if v["signal"] in ("BUY", "HOLD"))
    agreement = 0.7 + 0.3 * supportive / max(1, len(allowed))
    regime_factor = 1.0 if sr["primary"] in ("STRONG_BULLISH", "WEAK_BULLISH") else 0.85
    if "HIGH_VOLATILITY" in sr["flags"]:
        regime_factor *= 0.85
    stat = ho.get("psr") or 0.5
    confidence = max(0.0, min(0.99, stat * agreement * tf_factor * regime_factor))
    comps = {"statisticalStrength": stat, "ensembleAgreement": agreement, "timeframeFactor": tf_factor, "regimeFactor": regime_factor,
             "agreeingStrategies": len(buys), "activeStrategies": len(ctx.strategies)}
    if tf.get("conflict"):
        comps["note"] = "Daily, weekly and monthly trends conflict; confidence reduced."
    t1n, t1k = ho.get("t1Samples") or 0, round((ho.get("t1HitRate") or 0) * (ho.get("t1Samples") or 0))
    forecast_t1 = _laplace(t1k, t1n)

    # ------------------------------------------------------------ sizing & portfolio risk
    pf = ctx.portfolio
    equity, cash = pf["equity"], pf["cash"]
    cfg = pf["charges"]
    cm = CostModel.from_config(cfg, ref_price=exp_exec)
    limits = []
    if pf["dayChange"] <= -prof.max_daily_loss_pct / 100:
        limits.append(f"Daily loss limit reached ({pf['dayChange']:.1%} today vs −{prof.max_daily_loss_pct}% limit).")
    if pf["drawdown"] <= -prof.max_drawdown_pct / 100:
        limits.append(f"Maximum drawdown limit reached ({pf['drawdown']:.1%} vs −{prof.max_drawdown_pct}%).")
    per_share_loss = risk_ps + exp_exec * cm.buy + stop * cm.sell
    q = {
        "riskBudget": math.floor(equity * prof.risk_per_trade_pct / 100 / per_share_loss) if per_share_loss > 0 else 0,
        "positionCap": math.floor(equity * prof.max_position_pct / 100 / exp_exec),
        "cash": math.floor(cash / (exp_exec * (1 + cm.buy))),
        "exposureRoom": math.floor(max(0, equity * prof.max_portfolio_exposure_pct / 100 - pf["invested"]) / exp_exec),
        "sectorRoom": math.floor(max(0, equity * prof.max_sector_pct / 100 - pf["sectorValue"].get(inst.sector or "Other", 0)) / exp_exec),
        "liquidity": math.floor((sum(s.v[-20:]) / 20) * prof.max_adv_participation_pct / 100),
    }
    # Kelly (Chan ch. 6): the fraction of equity to commit per trade is m / s^2 of the strategy's out-of-sample trade
    # returns, taken at the user's Kelly fraction (0.5 = half-Kelly) and capped so the worst historical trade would
    # stay inside the daily-loss limit. A non-positive fraction means the optimal bet is zero.
    kf = ho.get("kellyFraction")
    kelly_info: dict = {"perTradeFraction": kf, "userFraction": prof.kelly_fraction, "worstTrade": ho.get("worstTrade")}
    if kf is not None:
        frac = max(0.0, kf) * prof.kelly_fraction
        cap = M.leverage_cap(ho.get("worstTrade"), prof.max_daily_loss_pct / 100)
        if cap is not None:
            frac = min(frac, cap)
        frac = min(frac, 1.0)
        kelly_info.update({"fractionUsed": frac, "worstTradeCap": cap})
        q["kelly"] = math.floor(equity * frac / exp_exec)
    else:
        kelly_info["note"] = "Fewer than 10 out-of-sample trades: Kelly fraction not estimated; the other limits apply."
    qty = min(q.values())
    lot = max(1, s.lot)
    qty = (qty // lot) * lot
    binding = min(q, key=q.get)
    corr_hits = []
    rets = F.log_returns(s.c)[-60:]
    for sym, hs in pf["series"].items():
        if sym == inst.symbol:
            continue
        cmap = dict(zip(hs.dates, hs.c))
        common = [d for d in s.dates[-61:] if d in cmap]
        if len(common) >= 40:
            a = [math.log(s.c[s.dates.index(d)] / s.c[s.dates.index(d) - 1]) for d in common[1:]]
            b = [math.log(cmap[d] / cmap[common[k]]) for k, d in enumerate(common[1:])]
            r = M.correlation(a, b)
            if r is not None and r > prof.max_correlation:
                corr_hits.append(f"{sym} ({r:.2f})")
    if corr_hits:
        limits.append(f"60-day correlation above {prof.max_correlation} with current holding(s): {', '.join(corr_hits)}.")
    if qty < 1:
        if binding == "kelly" and (kf or 0) <= 0:
            limits.append("Kelly fraction is zero or negative: the strategy's out-of-sample trades show no positive edge, so the optimal bet is zero (Chan ch. 6).")
        else:
            limits.append(f"Position size rounds to zero (binding limit: {binding}).")

    buy_ch = compute_charges(cfg, "BUY", "CNC", max(qty, 1), exp_exec)
    sell_stop = compute_charges(cfg, "SELL", "CNC", max(qty, 1), stop)
    max_loss = qty * risk_ps + buy_ch["total"] + sell_stop["total"]
    exp_gross = ho.get("expectancyGross") or 0
    sell_exp = compute_charges(cfg, "SELL", "CNC", max(qty, 1), exp_exec * (1 + exp_gross))
    exp_net = qty * exp_exec * exp_gross - buy_ch["total"] - sell_exp["total"]
    capital = qty * exp_exec + buy_ch["total"]

    plan = {
        **base, "action": "LONG_ENTRY (delivery)",  # Decision.action is max_length=24; MariaDB enforces it
        "entryPrice": entry_limit, "entryRange": [range_lo, entry_limit], "expectedExecutionPrice": exp_exec, "orderType": "LIMIT",
        "marketOrderSuitability": "Not recommended: no live bid-ask/depth data, so slippage on a market order cannot be bounded.",
        "stopLoss": stop, "stopTrigger": stop, "stopExecutionRisk": {
            "gapThroughFrequency1y": gap_through, "worstOpeningGap1y": worst_gap,
            "note": f"In the past year {gap_through:.1%} of sessions opened more than the stop distance ({stop_pct:.1%}) below the prior close; a stop-loss market order would then fill below the stop.",
        },
        "targets": targets, "riskReward": {"T1": 1.0, "T2": 2.0, "T3": 3.0, "expected": (exp_net / max_loss) if max_loss > 0 else None},
        "horizonSessions": horizon, "expectedHoldingSessions": ho.get("avgBars"), "holdingBasis": holding_basis,
        "quantity": qty, "lotSize": lot, "sizing": {"limits": q, "binding": binding, "equity": equity, "riskPerTradePct": prof.risk_per_trade_pct, "kelly": kelly_info},
        "capitalRequired": capital, "charges": {"buy": buy_ch, "sellAtStop": sell_stop, "sellAtExpected": sell_exp, "profile": pf["chargeProfile"]},
        "slippageEstimatePct": slip * 100,
        "maximumPlannedLoss": max_loss, "expectedNetReward": exp_net,
        "modelConfidence": confidence, "confidenceComponents": comps,
        "historicalWinRate": ho.get("winRate"), "historicalWinRateCI": ho.get("winRateCI"), "sampleSize": ho.get("trades"),
        "forecastT1": forecast_t1, "forecastT1Basis": f"{t1k} of {t1n} out-of-sample trades reached +1R before the risk stop (Laplace-smoothed)",
        "signalExpiry": expiry.isoformat(),
        "strategy": {"id": sv.pk, "version": sv.version, "label": best["label"], "family": sv.family, "describe": best["describe"], "experimentId": sv.experiment_id},
        "invalidation": [
            f"Next session opens above {entry_limit} (do not chase) or the order is unfilled by {expiry:%d %b %H:%M}.",
            f"A close below the stop {stop}.",
            f"The strategy's exit rule: {best['describe']['exit']}.",
            *([f"Held more than {horizon} sessions without reverting (half-life time stop, Chan ch. 7)."] if fam.kind == "mean_reversion" else []),
            f"The stock regime turns bearish or a 55-day breakdown occurs (now {sr.get('label', sr['primary'])}).",
            "Market data becomes stale, or the kill switch is turned on.",
        ],
    }
    reasons = []
    if limits:
        reasons += limits
    if confidence < prof.min_confidence:
        reasons.append(f"Model confidence {confidence:.0%} is below your minimum {prof.min_confidence:.0%}.")
    if exp_net <= 0:
        reasons.append("Expected net reward after charges is not positive.")
    if reasons:
        return {**plan, "signal": "WAIT", "action": "NO_TRADE", "reasons": reasons,
                "explanation": f"{best['label']} has a buy setup, but no trade: " + " ".join(reasons)}
    plan["signal"] = "BUY"
    plan["reasons"] = [f"{v['label']} v{v['version']}: {v['detail']}" for v in buys]
    plan["explanation"] = (
        f"{best['label']} — a strategy that passed out-of-sample testing and was approved — gave a buy signal on the {base['sessionDate']} close. "
        f"Plan: buy up to {qty} shares with a limit of {entry_limit} at the next session; exit if price falls to {stop}. "
        f"Out of sample this rule won {ho.get('winRate') or 0:.0%} of {ho.get('trades')} trades (95% range {(ho.get('winRateCI') or [0, 0])[0]:.0%}–{(ho.get('winRateCI') or [0, 0])[1]:.0%}) "
        f"and held about {round(ho.get('avgBars') or 0)} sessions on average. The most you plan to lose is about {max_loss:,.0f} {base['currency']} unless the price gaps below the stop."
    )
    return plan


def scan_universe(market: str, universe: str = "app"):
    from django.db.models import Q

    qs = Instrument.objects.filter(market=market, kind=Instrument.Kind.EQUITY)
    if universe == "all":
        return qs.filter(Q(is_active=True) | Q(in_research=True)).exclude(status=Instrument.Status.DELISTED)
    return qs.filter(is_active=True)


def scan(ctx: Context, symbols: list[str] | None = None, persist: bool = True, universe: str = "app") -> list[dict]:
    qs = scan_universe(ctx.market, universe)
    if symbols:
        qs = qs.filter(symbol__in=[x.upper() for x in symbols])
    return [decide(ctx, inst.symbol, persist=persist) for inst in qs]


def latency_summary() -> dict:
    rows = list(LATENCY)
    if not rows:
        rows = [d for d in Decision.objects.order_by("-created_at").values_list("latency_ms", flat=True)[:1000] if d]
    out = {"samples": len(rows)}
    for stage in ("context", "data", "signals", "risk", "total"):
        out[stage] = M.percentiles([r[stage] for r in rows if r.get(stage) is not None])
    return out

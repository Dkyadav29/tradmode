"""Event-ordered daily backtester.

Execution model (per bar i):
  1. pending exit (signal on bar i-1)  -> sell at open[i] less slippage
  2. pending entry (signal on bar i-1) -> buy at open[i] plus slippage, partially filled
     when the order would exceed 10% of the session's traded value
  3. protective stop                   -> if low[i] <= stop: exit at min(open[i], stop) less
     slippage (a gap through the stop fills at the open: gap risk is not hidden)
  4. mark to close[i]; compute signals on close[i] for bar i+1

Costs: brokerage, STT, exchange, SEBI, stamp duty, GST and DP from the active charge
schedule (apps.trading.charges), for a delivery (CNC) trade of NOTIONAL size.
Slippage: base 5 bps + 10% of the 20-day average high-low range + square-root impact.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

from apps.trading.charges import compute_charges

from . import features as F
from .data import Series
from .strategies import FAMILIES, Ctx

NOTIONAL = 100_000.0
MAX_PARTICIPATION = 0.10
MIN_FILL_FRACTION = 0.2
BASE_SLIP_BPS = 5.0
RISK_STOP_ATR = 3.0  # risk reference for strategies without their own stop


@dataclass
class CostModel:
    buy: float
    sell: float

    @classmethod
    def from_config(cls, cfg: dict, notional: float = NOTIONAL, ref_price: float = 1000.0) -> "CostModel":
        qty = max(1, round(notional / ref_price))
        b = compute_charges(cfg, "BUY", "CNC", qty, ref_price)
        s = compute_charges(cfg, "SELL", "CNC", qty, ref_price)
        t = qty * ref_price
        return cls(b["total"] / t, s["total"] / t)


@dataclass
class Trade:
    symbol: str
    entry_date: date
    entry: float
    exit_date: date | None = None
    exit: float | None = None
    reason: str = "open"
    fill_fraction: float = 1.0
    net_ret: float | None = None
    gross_ret: float | None = None
    bars: int = 0
    risk_stop: float | None = None
    t1: float | None = None
    hit_t1: bool | None = None  # T1 (= +1R) reached before the risk stop was touched

    def as_dict(self) -> dict:
        return {
            "symbol": self.symbol, "entryDate": self.entry_date.isoformat(), "entry": round(self.entry, 4),
            "exitDate": self.exit_date.isoformat() if self.exit_date else None,
            "exit": round(self.exit, 4) if self.exit else None, "reason": self.reason,
            "fill": round(self.fill_fraction, 3), "netRet": self.net_ret, "grossRet": self.gross_ret,
            "bars": self.bars, "hitT1": self.hit_t1,
        }


@dataclass
class SimResult:
    rets: dict[date, float] = field(default_factory=dict)
    trades: list[Trade] = field(default_factory=list)
    exposure: dict[date, float] = field(default_factory=dict)
    # State after the last bar: what the strategy would do at the next open.
    pending_entry: bool = False
    pending_exit: str | bool = False
    raw_entry_last: bool = False
    regime_ok_last: bool = True


def slip_series(s: Series, notional: float = NOTIONAL) -> list[float]:
    """Expected one-way slippage (fraction) for an order placed at bar i, from data before bar i."""
    n = len(s)
    rng = [(s.h[i] - s.l[i]) / s.c[i] if s.c[i] else 0 for i in range(n)]
    avg_rng = F.sma(rng, 20)
    val = [s.c[i] * s.v[i] for i in range(n)]
    adv = F.sma(val, 20)
    out = [BASE_SLIP_BPS / 1e4 + 0.002] * n
    for i in range(1, n):
        r = avg_rng[i - 1] or 0.02
        a = adv[i - 1] or 0
        impact = 0.1 * math.sqrt(notional / a) if a > 0 else 0.01
        out[i] = min(0.02, BASE_SLIP_BPS / 1e4 + 0.1 * r + impact * 0.01)
    return out


def bench_context(bench: Series | None) -> dict[date, tuple[bool, bool]]:
    """date -> (benchmark above SMA200, benchmark 20d vol below its 1-year median)."""
    if bench is None or len(bench) < 210:
        return {}
    m = F.sma(bench.c, 200)
    rank = F.rolling_percentile_rank(F.realized_vol(bench.c, 20), 252)
    return {d: (m[i] is not None and bench.c[i] > m[i], rank[i] is not None and rank[i] < 0.5) for i, d in enumerate(bench.dates)}


def _regime_ok(mode: str, ctx: dict, d: date) -> bool:
    if mode == "none":
        return True
    up, lowvol = ctx.get(d, (False, False))
    return up and (lowvol if mode == "bench_up_lowvol" else True)


def simulate_symbol(x: Ctx, spec: dict, costs: CostModel, bctx: dict, slips: list[float], notional: float = NOTIONAL) -> SimResult:
    fam = FAMILIES[spec["family"]]
    p, ov = spec["params"], spec["overlay"]
    s = x.s
    n = len(s)
    res = SimResult()
    warm = fam.warmup(p)
    if n <= warm + 2:
        return res
    entry, exit_ = fam.signals(x, p)
    a14 = x.get("atr", 14)
    stop_k = ov.get("stop_atr") or 0
    max_hold = ov.get("max_hold") or 0
    regime = ov.get("regime", "none")

    cash, units = 1.0, 0.0
    equity_prev = 1.0
    stop = None
    tr: Trade | None = None
    pend_entry = pend_exit = False

    def close_trade(i: int, px: float, reason: str):
        nonlocal cash, units, tr, stop
        cash += units * px * (1 - costs.sell)
        tr.exit_date, tr.exit, tr.reason = s.dates[i], px, reason
        tr.gross_ret = px / tr.entry - 1
        tr.net_ret = (px * (1 - costs.sell)) / (tr.entry * (1 + costs.buy)) - 1
        if tr.hit_t1 is None:
            tr.hit_t1 = False
        res.trades.append(tr)
        units, tr, stop = 0.0, None, None

    for i in range(warm, n):
        d = s.dates[i]
        sl = slips[i]
        # 1. exits at the open
        if tr is not None and pend_exit:
            close_trade(i, s.o[i] * (1 - sl), pend_exit)
        pend_exit = False
        # 2. entries at the open
        if tr is None and pend_entry:
            px = s.o[i] * (1 + sl)
            traded_value = s.c[i] * s.v[i]
            frac = min(1.0, MAX_PARTICIPATION * traded_value / notional) if traded_value > 0 else 0.0
            if frac >= MIN_FILL_FRACTION:
                alloc = cash * frac
                units = alloc / (px * (1 + costs.buy))
                cash -= alloc
                a = a14[i - 1]
                stop = px - stop_k * a if (stop_k and a) else None
                risk_stop = stop if stop is not None else (px - RISK_STOP_ATR * a if a else px * 0.9)
                tr = Trade(s.symbol, d, px, fill_fraction=frac, risk_stop=risk_stop, t1=px + (px - risk_stop))
        pend_entry = False
        # 3. intrabar: risk-stop / T1 bookkeeping and protective stop
        if tr is not None:
            tr.bars += 1
            if tr.hit_t1 is None:
                if s.l[i] <= tr.risk_stop:
                    tr.hit_t1 = False  # stop side touched first (same-bar ties count as a loss)
                elif s.h[i] >= tr.t1:
                    tr.hit_t1 = True
            if stop is not None and s.l[i] <= stop:
                px = min(s.o[i], stop) if tr.entry_date != d else stop
                close_trade(i, px * (1 - sl), "stop" if px == stop else "gap-stop")
        # 4. mark
        eq = cash + units * s.c[i]
        res.rets[d] = eq / equity_prev - 1 if equity_prev > 0 else 0.0
        res.exposure[d] = (units * s.c[i]) / eq if eq > 0 else 0.0
        equity_prev = eq
        # signals for the next bar (on the last bar they become the live signal state)
        if tr is None:
            pend_entry = entry[i] and _regime_ok(regime, bctx, d)
        else:
            pend_exit = "rule" if exit_[i] else "time" if (max_hold and tr.bars >= max_hold) else False
    res.pending_entry, res.pending_exit = bool(pend_entry), pend_exit
    res.raw_entry_last, res.regime_ok_last = bool(entry[n - 1]), _regime_ok(regime, bctx, s.dates[n - 1])
    if tr is not None:
        tr.gross_ret = s.c[-1] / tr.entry - 1
        res.trades.append(tr)  # still open: reason "open", excluded from closed-trade stats
    return res


def simulate_cross_sectional(ctxs: list[Ctx], spec: dict, costs: CostModel, bctx: dict, calendar: list[date], slips: dict[str, list[float]],
                             scorer=None, start: int | None = None) -> SimResult:
    """Top-K rotation on the universe. By default stocks are ranked by L-day momentum (skipping the last week).
    `scorer(t, d)` replaces that ranking: it returns (score, symbol) pairs, highest first, computed from data up to
    the close of calendar[t] (the ML family passes a walk-forward model). `start` is the first scored session
    (default lookback + 10)."""
    p, ov = spec["params"], spec["overlay"]
    L, K, R = p.get("lookback", 0), p["top_k"], p.get("rebalance") or p.get("horizon") or 21
    regime = ov.get("regime", "none")
    idx = {x.s.symbol: x.s.index_of() for x in ctxs}
    by_sym = {x.s.symbol: x.s for x in ctxs}
    res = SimResult()
    cash, equity_prev = 1.0, 1.0
    hold: dict[str, tuple[float, Trade]] = {}
    last_close: dict[str, float] = {}
    pending: list[str] | None = None
    start = L + 10 if start is None else start
    for t, d in enumerate(calendar):
        # rebalance at the open
        if pending is not None:
            target = set(pending)
            for sym in [h for h in hold if h not in target]:
                s, j = by_sym[sym], idx[sym].get(d)
                if j is None:
                    continue  # no bar today (suspended): keep it; sold at the next rebalance or when data ends
                units, tr = hold.pop(sym)
                px =s.o[j] * (1 - slips[sym][j])
                cash += units * px * (1 - costs.sell)
                tr.exit_date, tr.exit, tr.reason = d, px, "rebalance"
                tr.gross_ret, tr.net_ret = px / tr.entry - 1, (px * (1 - costs.sell)) / (tr.entry * (1 + costs.buy)) - 1
                res.trades.append(tr)
            new =[sym for sym in pending if sym not in hold and idx[sym].get(d) is not None]
            if new:
                eq_open = cash + sum(u * last_close.get(sym, 0) for sym, (u, _) in hold.items())
                per = eq_open / max(1, len(target))
                for sym in new:
                    s, j = by_sym[sym], idx[sym][d]
                    px = s.o[j] * (1 + slips[sym][j])
                    alloc = min(per, cash)
                    if alloc <= 0:
                        break
                    units = alloc / (px * (1 + costs.buy))
                    cash -= alloc
                    hold[sym] = (units, Trade(sym, d, px))
            pending = None
        # forced exits when a stock's data ends (delisting/suspension)
        for sym in list(hold):
            s = by_sym[sym]
            if s.dates[-1] < d:
                units, tr = hold.pop(sym)
                px = last_close[sym]
                cash += units * px * (1 - costs.sell)
                tr.exit_date, tr.exit, tr.reason = s.dates[-1], px, "data-ended"
                tr.gross_ret, tr.net_ret = px / tr.entry - 1, (px * (1 - costs.sell)) / (tr.entry * (1 + costs.buy)) - 1
                res.trades.append(tr)
        for sym, s in by_sym.items():
            j = idx[sym].get(d)
            if j is not None:
                last_close[sym] = s.c[j]
        for sym, (u, tr) in hold.items():
            tr.bars += 1
        eq = cash + sum(u * last_close.get(sym, 0) for sym, (u, _) in hold.items())
        if t >= start:
            res.rets[d] = eq / equity_prev - 1 if equity_prev > 0 else 0.0
            res.exposure[d] = 1 - cash / eq if eq > 0 else 0.0
        equity_prev = eq
        # rank on the close, trade next open
        if t >= start and (t - start) % R == 0 and t < len(calendar) - 1:
            if not _regime_ok(regime, bctx, d):
                pending = []
            elif scorer is not None:
                ranked = [(sc, sym) for sc, sym in scorer(t, d) if sym in by_sym and idx[sym].get(d) is not None and by_sym[sym].v[idx[sym][d]] > 0]
                pending = [sym for _, sym in ranked[:K]]
            else:
                scores = []
                for sym, s in by_sym.items():
                    j = idx[sym].get(d)
                    if j is None or j < L + 5:
                        continue
                    if s.v[j] <= 0:
                        continue
                    scores.append((s.c[j - 5] / s.c[j - 5 - L] - 1, sym))
                scores.sort(reverse=True)
                pending = [sym for _, sym in scores[:K]]
    for sym, (u, tr) in hold.items():
        tr.gross_ret = last_close[sym] / tr.entry - 1
        res.trades.append(tr)
    return res


def portfolio_returns(results: list[SimResult]) -> tuple[dict[date, float], dict[date, float]]:
    """Equal capital per symbol sleeve: the portfolio return on a date is the mean sleeve return
    over sleeves trading that date (flat sleeves contribute 0, i.e. idle cash earns nothing)."""
    agg: dict[date, list[float]] = {}
    exp: dict[date, list[float]] = {}
    for r in results:
        for d, v in r.rets.items():
            agg.setdefault(d, []).append(v)
            exp.setdefault(d, []).append(r.exposure.get(d, 0.0))
    rets = {d: sum(v) / len(v) for d, v in sorted(agg.items())}
    expo = {d: sum(v) / len(v) for d, v in sorted(exp.items())}
    return rets, expo


def buy_and_hold(series: Series, costs: CostModel) -> dict[date, float]:
    out = {}
    for i in range(1, len(series)):
        out[series.dates[i]] = series.c[i] / series.c[i - 1] - 1
    if out:
        first = series.dates[1]
        out[first] -= costs.buy
    return out

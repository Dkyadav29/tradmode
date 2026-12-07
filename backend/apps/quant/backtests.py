"""Stored, server-side backtests (the Backtesting page).

One simulator for the whole app: the Backtesting page, the research cycle and the decision engine all call
``backtest.simulate_symbol`` with the same cost model, slippage plus impact, partial fills, gap-through stops and
next-open fills. A run here is kept on record as a ``Backtest`` row, so the page never shows a number that cannot be
re-opened later, and the evidence hub (``evidence.py``) lists it next to research experiments and scored forecasts.

What this module deliberately does not do: validate a strategy. Research alone runs the walk-forward folds, the
parameter-robustness neighbourhood, the deflated Sharpe over every trial and the regime gates. The ``researchChecks``
block only reports which of the simpler gates a run would already fail, so a user is not misled by one good curve.
"""

from __future__ import annotations

import math
import time
from datetime import date

from apps.core.exceptions import DomainError
from apps.trading.charges import default_charge_config

from . import metrics as M
from .backtest import CostModel, bench_context, buy_and_hold, portfolio_returns, simulate_symbol, slip_series
from .data import Series, benchmark_for, load_symbol
from .research import GATES, _by_month, _by_year
from .strategies import FAMILIES, OVERLAYS, Ctx, describe, free_parameters

MAX_SYMBOLS = 10
MAX_POINTS = 400          # equity-curve points kept per backtest
MAX_TRADES = 300          # most recent trades kept per backtest
MIN_SESSIONS = 60         # a symbol needs this many sessions inside the window to count
MIN_WINDOW_DAYS = 365
# Rotation families and the relative-value family need the whole universe (and, for pairs, a cointegration screen).
# They are backtested inside research runs only.
UNIVERSE_FAMILIES = {"xs_mom", "ml_rank", "pair_rev"}
LIMITS = {"maxSymbols": MAX_SYMBOLS, "minWindowDays": MIN_WINDOW_DAYS, "oosFraction": [0.1, 0.5], "capital": [10_000, 1_000_000_000]}


def interactive_families() -> list[dict]:
    """The families a user can run here, with their research grids and a sensible default per parameter."""
    out = []
    for f in FAMILIES.values():
        if f.id in UNIVERSE_FAMILIES:
            continue
        out.append({"id": f.id, "label": f.label, "kind": f.kind, "hypothesis": f.hypothesis, "entry": f.entry, "exit": f.exit,
                    "grid": f.grid, "defaults": {k: v[len(v) // 2] for k, v in f.grid.items()}})
    return out


def normalise_spec(raw: dict) -> dict:
    """Validate and coerce a user-supplied spec into the shape research uses (family, params, overlay)."""
    if not isinstance(raw, dict):
        raise DomainError("spec must be an object with family, params and overlay.")
    fid = raw.get("family")
    if fid not in FAMILIES:
        raise DomainError(f"Unknown family '{fid}'.")
    if fid in UNIVERSE_FAMILIES:
        raise DomainError(f"'{FAMILIES[fid].label}' needs the whole universe, so it is backtested inside research runs "
                          "(Quant Lab → Research), not on this page.")
    fam = FAMILIES[fid]
    given = raw.get("params") or {}
    if not isinstance(given, dict):
        raise DomainError("params must be an object.")
    params: dict = {}
    for key, grid in fam.grid.items():
        v = given.get(key, grid[len(grid) // 2])
        numeric = all(isinstance(g, (int, float)) and not isinstance(g, bool) for g in grid)
        if numeric:
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise DomainError(f"Parameter '{key}' must be a number.")
            if not math.isfinite(v):
                raise DomainError(f"Parameter '{key}' must be a finite number.")
            lo, hi = min(grid), max(grid)
            lo_ok = lo / 2 if lo > 0 else lo
            hi_ok = hi * 2 if hi > 0 else hi
            if not lo_ok <= v <= hi_ok:
                raise DomainError(f"Parameter '{key}' must be between {lo_ok:g} and {hi_ok:g} (research grid {grid}).")
            if all(isinstance(g, int) for g in grid):
                v = int(round(v))
        elif v not in grid:
            raise DomainError(f"Parameter '{key}' must be one of {grid}.")
        params[key] = v
    if not fam.valid(params):
        raise DomainError("That parameter combination is not valid for this family (for example a fast window must be shorter than the slow one).")
    ov = raw.get("overlay") or {}
    if not isinstance(ov, dict):
        raise DomainError("overlay must be an object.")
    regime = ov.get("regime", "none") or "none"
    if regime not in OVERLAYS["regime"]:
        raise DomainError(f"Regime overlay must be one of {OVERLAYS['regime']}.")
    try:
        stop = float(ov.get("stop_atr", 0) or 0)
        hold = int(float(ov.get("max_hold", 0) or 0))
    except (TypeError, ValueError):
        raise DomainError("stop_atr and max_hold must be numbers.")
    if not 0 <= stop <= 10:
        raise DomainError("stop_atr must be between 0 (off) and 10 ATRs.")
    if not 0 <= hold <= 250:
        raise DomainError("max_hold must be between 0 (off) and 250 sessions.")
    return {"family": fid, "params": params, "overlay": {"regime": regime, "stop_atr": stop if stop else 0, "max_hold": hold}}


def _window(s: Series, start: date, end: date, warmup: int) -> tuple[Series | None, int]:
    """Bars up to `end`, starting `warmup` sessions before the first bar on/after `start`.
    Returns the sliced series and how many warm-up bars were actually available."""
    upto = [i for i, d in enumerate(s.dates) if d <= end]
    first = next((i for i, d in enumerate(s.dates) if d >= start), None)
    if not upto or first is None:
        return None, 0
    b = upto[-1] + 1
    if b - first < MIN_SESSIONS:
        return None, 0
    a = max(0, first - warmup)
    sliced = Series(s.symbol, s.name, s.sector, s.status, s.tick, s.lot, s.dates[a:b], s.o[a:b], s.h[a:b], s.l[a:b], s.c[a:b], s.v[a:b])
    return sliced, first - a


def _total(rets: list[float]) -> float:
    eq = 1.0
    for r in rets:
        eq *= 1 + r
    return eq - 1


def _window_stats(dates: list[date], rets: dict, expo: dict, trades: list[dict], bench_rets: dict) -> dict:
    rr = [rets[d] for d in dates]
    ee = [expo.get(d, 0.0) for d in dates]
    lo, hi = (dates[0], dates[-1]) if dates else (None, None)
    tr = [t for t in trades if lo is not None and lo <= date.fromisoformat(t["entryDate"]) <= hi]
    stats = {**M.return_stats(rr, ee), **M.trade_stats(tr)} if len(rr) > 1 else {"trades": 0}
    stats["totalReturn"] = _total(rr)
    stats["sessions"] = len(dates)
    br = [bench_rets.get(d, 0.0) for d in dates]
    b = M.return_stats(br) if len(br) > 1 else {}
    stats["benchmark"] = {k: b.get(k) for k in ("sharpe", "cagr", "maxDrawdown", "maxDrawdownDuration", "annVol")}
    stats["benchmark"]["totalReturn"] = _total(br)
    stats["correlation"] = M.correlation(rr, br) if len(rr) > 2 else None
    stats["informationRatio"] = M.information_ratio(rr, br) if len(rr) > 2 else None
    return stats


def research_checks(dev: dict, ho: dict, sessions: int, spec: dict) -> list[dict]:
    """The research gates that can be judged from one development / holdout split. Walk-forward folds, parameter
    robustness, the deflated Sharpe over all trials, the regime and risk-free gates need a research run."""
    checks: list[dict] = []

    def chk(gate, label, value, threshold, ok):
        checks.append({"gate": gate, "label": label, "value": value, "threshold": threshold, "pass": bool(ok)})

    n_tr = ho.get("trades") or 0
    chk("trades", "Out-of-sample closed trades", n_tr, GATES["min_trades"], n_tr >= GATES["min_trades"])
    fp = free_parameters(spec)
    per = round(sessions / fp) if fp else None
    chk("sample_size", f"Backtest sessions per free parameter ({fp} parameters incl. active overlays)", per, GATES["min_days_per_param"],
        per is not None and per >= GATES["min_days_per_param"])
    sh = ho.get("sharpe")
    chk("sharpe", "Out-of-sample Sharpe after costs", sh, GATES["min_sharpe"], sh is not None and sh >= GATES["min_sharpe"])
    p = ho.get("psr")
    chk("psr", "Probability the out-of-sample Sharpe is above 0", p, GATES["min_psr"], (p or 0) >= GATES["min_psr"])
    pf = ho.get("profitFactor")
    chk("profit_factor", "Out-of-sample profit factor", pf, GATES["min_profit_factor"], pf is not None and pf >= GATES["min_profit_factor"])
    mdd = ho.get("maxDrawdown")
    chk("drawdown", "Out-of-sample maximum drawdown", mdd, GATES["max_drawdown"], mdd is not None and mdd >= GATES["max_drawdown"])
    mdur = ho.get("maxDrawdownDuration")
    chk("drawdown_duration", "Longest out-of-sample drawdown (sessions)", mdur, GATES["max_drawdown_duration"],
        mdur is not None and mdur <= GATES["max_drawdown_duration"])
    dsh = dev.get("sharpe")
    decay = (sh / dsh) if sh is not None and dsh is not None and dsh > 0 else None
    chk("decay", "Out-of-sample Sharpe ÷ development Sharpe (overfitting check)", decay, GATES["min_decay_ratio"],
        decay is not None and decay >= GATES["min_decay_ratio"])
    bsh = (ho.get("benchmark") or {}).get("sharpe")
    corr = ho.get("correlation")
    beats = sh is not None and (bsh is None or sh > bsh or (corr is not None and corr < 0.3 and sh > 0))
    chk("benchmark", "Beats buy-and-hold benchmark Sharpe (or diversifies: correlation below 0.3)", sh, bsh, beats)
    return checks


def run_backtest(market: str, symbols: list, spec: dict, start: date, end: date, oos_fraction: float = 0.3, capital: float = 500_000.0) -> dict:
    t0 = time.time()
    spec = normalise_spec(spec)
    fam = FAMILIES[spec["family"]]
    syms = list(dict.fromkeys(s.strip().upper() for s in symbols if isinstance(s, str) and s.strip()))
    if not syms:
        raise DomainError("Choose at least one symbol.")
    if len(syms) > MAX_SYMBOLS:
        raise DomainError(f"At most {MAX_SYMBOLS} symbols per backtest.")
    if start >= end:
        raise DomainError("The start date must be before the end date.")
    if (end - start).days < MIN_WINDOW_DAYS:
        raise DomainError("Backtest at least one year so the out-of-sample part has enough sessions.")
    if not 0.1 <= oos_fraction <= 0.5:
        raise DomainError("The out-of-sample share must be between 10% and 50%.")
    if not 10_000 <= capital <= 1_000_000_000:
        raise DomainError("Capital must be between 10,000 and 1,000,000,000.")
    costs = CostModel.from_config(default_charge_config(market))
    bench = benchmark_for(market)
    if bench is None or len(bench.dates) < 2:
        raise DomainError("No benchmark history is stored for this market yet.")
    bctx = bench_context(bench)
    warmup = fam.warmup(spec["params"])
    notional = capital / len(syms)
    results, used, warnings, per_symbol = [], [], [], []
    for sym in syms:
        s, inst = load_symbol(sym)
        if s is None or inst is None or not s.dates:
            warnings.append(f"{sym}: no stored daily history, skipped.")
            continue
        if getattr(inst, "market", market) != market:
            warnings.append(f"{sym}: belongs to another market, skipped.")
            continue
        w, have = _window(s, start, end, warmup)
        if w is None:
            warnings.append(f"{sym}: fewer than {MIN_SESSIONS} sessions inside the window, skipped.")
            continue
        if have < warmup:
            warnings.append(f"{sym}: history starts inside the {warmup}-session warm-up, so its first signal comes later than {start.isoformat()}.")
        r = simulate_symbol(Ctx(w), spec, costs, bctx, slip_series(w, notional), notional=notional)
        r.rets = {d: v for d, v in r.rets.items() if start <= d <= end}
        r.exposure = {d: v for d, v in r.exposure.items() if start <= d <= end}
        r.trades = [t for t in r.trades if t.entry_date >= start]
        results.append(r)
        used.append(sym)
        closed = [t.as_dict() for t in r.trades if t.reason != "open"]
        rs = M.return_stats(list(r.rets.values()), list(r.exposure.values())) if len(r.rets) > 1 else {}
        ts = M.trade_stats(closed) if closed else {}
        per_symbol.append({"symbol": sym, "name": s.name, "sector": s.sector, "sessions": len(r.rets), "trades": len(closed),
                           "open": sum(1 for t in r.trades if t.reason == "open"), "totalReturn": _total(list(r.rets.values())),
                           "sharpe": rs.get("sharpe"), "maxDrawdown": rs.get("maxDrawdown"), "winRate": ts.get("winRate"), "expectancy": ts.get("expectancy")})
    if not results:
        raise DomainError("None of the symbols has enough stored history in that window. " + " ".join(warnings))
    rets, expo = portfolio_returns(results)
    dates = sorted(rets)
    if len(dates) < 40:
        raise DomainError("Fewer than 40 sessions with data in the window; widen the dates.")
    split_i = int(len(dates) * (1 - oos_fraction))
    dev_ds, ho_ds = dates[:split_i], dates[split_i:]
    bench_rets = buy_and_hold(bench, costs)
    all_trades = sorted((t.as_dict() for r in results for t in r.trades), key=lambda t: t["entryDate"])
    closed_trades = [t for t in all_trades if t["reason"] != "open"]
    overall = _window_stats(dates, rets, expo, closed_trades, bench_rets)
    dev = _window_stats(dev_ds, rets, expo, closed_trades, bench_rets)
    ho = _window_stats(ho_ds, rets, expo, closed_trades, bench_rets)
    eq, beq, curve = capital, capital, []
    for d in dates:
        eq *= 1 + rets[d]
        beq *= 1 + bench_rets.get(d, 0.0)
        curve.append([d.isoformat(), round(eq, 2), round(beq, 2)])
    step = max(1, math.ceil(len(curve) / MAX_POINTS))
    equity = curve[::step]
    if equity[-1] != curve[-1]:
        equity.append(curve[-1])
    if (ho.get("trades") or 0) < GATES["min_trades"]:
        warnings.append(f"Only {ho.get('trades') or 0} closed trades out of sample: too few to tell an edge from luck (research needs {GATES['min_trades']}).")
    return {
        "market": market, "symbols": used, "spec": spec, "description": describe(spec), "freeParameters": free_parameters(spec),
        "start": start.isoformat(), "end": end.isoformat(), "splitDate": ho_ds[0].isoformat(), "oosFraction": oos_fraction, "capital": capital,
        "sessions": {"total": len(dates), "development": len(dev_ds), "holdout": len(ho_ds)},
        "costModel": {"buyPct": round(costs.buy * 100, 5), "sellPct": round(costs.sell * 100, 5), "slippage": "5 bps + 10% of 20-day avg range + sqrt impact",
                      "notionalPerSymbol": notional, "fills": "next open; partial fills above the ADV share; gap-through stops at the open"},
        "benchmark": bench.symbol,
        "overall": overall, "dev": dev, "holdout": ho,
        "researchChecks": research_checks(dev, ho, len(dates), spec),
        "byYear": _by_year(rets), "byMonth": _by_month(rets),
        "equity": equity, "equityPoints": len(curve),
        "trades": all_trades[-MAX_TRADES:], "tradesTotal": len(all_trades), "tradesClosed": len(closed_trades),
        "perSymbol": per_symbol, "warnings": warnings,
        "notes": [
            "Same simulator as the research cycle: next-open fills, real charges, slippage plus impact, partial fills and gap-through stops.",
            "Positions opened during the warm-up window before the start date are excluded from the trade statistics.",
            "The development / holdout split is by session count; parameters were chosen by you, not fitted here, so the holdout is only honest if you did not tune them on it.",
            "Research adds what one run cannot: walk-forward folds, parameter robustness, the deflated Sharpe over every trial to date and regime gates.",
        ],
        "seconds": round(time.time() - t0, 2),
    }

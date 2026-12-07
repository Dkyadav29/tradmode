"""Research cycle: GENERATE -> BACKTEST -> VALIDATE -> record -> (admin) PROMOTE.

Data split (on the benchmark's session calendar):
  development = first 70%   — used for the walk-forward folds and for the deflated Sharpe
  holdout     = last 30%    — out-of-sample; every gate that decides promotion is computed here
Within development: the first 40% is the initial training window, the rest is cut into
4 consecutive test folds (expanding-window walk-forward).

Multiple testing: the deflated Sharpe ratio uses the cumulative number of experiments ever
run in this market (rejected ones included), so testing more ideas raises the bar.

Chan (Quantitative Trading) checks added 2026-12-06: sessions-per-parameter (252 x free parameters), longest
drawdown duration, information ratio against the benchmark, Kelly leverage / growth rate, Ornstein-Uhlenbeck
half-life for mean-reversion families, calendar-year and month-of-year breakdowns, and the equal-capital
ensemble of neighbouring parameter sets.

Jansen (Machine Learning for Algorithmic Trading, 2nd ed.) additions 2026-12-06: the `ml_rank` family (a walk-forward
model on cross-sectional alpha factors, ch. 4/7/11-12), the probability of backtest overfitting per family (CSCV,
ch. 8), the minimum backtest length for the number of trials (ch. 8) and Bayesian posteriors of the holdout Sharpe
and win rate (ch. 10). The last three are informational; the deflated Sharpe remains the binding multiple-testing gate.
"""

from __future__ import annotations

import logging
import math
import random
import statistics
import threading
import time
import traceback
from datetime import date, timedelta

from django.db import close_old_connections, transaction
from django.utils import timezone

from apps.trading.charges import default_charge_config

from . import metrics as M
from . import stats as S
from .backtest import CostModel, bench_context, buy_and_hold, portfolio_returns, simulate_cross_sectional, simulate_symbol, slip_series
from .ml import bayes as BY
from .ml import cv as CV
from .ml import workflow as WF
from .data import load_universe
from .models import Experiment, ResearchRun, StrategyVersion
from .strategies import FAMILIES, Ctx, describe, free_parameters, generate, spec_hash

log = logging.getLogger(__name__)
_lock = threading.Lock()

DEV_FRACTION = 0.70
TRAIN_FRACTION = 0.40
N_FOLDS = 4
GATES = {
    "min_trades": 30,
    "min_trades_xs": 15,
    "min_sharpe": 0.5,
    "min_psr": 0.90,
    "min_profit_factor": 1.15,
    "max_drawdown": -0.25,
    "min_dsr": 0.50,
    "min_decay_ratio": 0.40,
    "min_positive_folds": 3,
    "min_robustness": 0.50,
    "min_regime_sharpe": -1.0,
    "max_drawdown_duration": 126,   # sessions below the high-water mark (Chan: 4+ months is a warning sign)
    "min_days_per_param": 252,      # Chan ch. 3: ~252 data points per free parameter
}
MAX_SECTOR_FOR_PAIRS = 100  # Engle-Granger screens are O(n^2) per sector (about 100 s for 90 stocks); larger or unlabelled groups are skipped
ML_TRAIN_ROWS = 4000        # training rows per walk-forward fit of the ml_rank family (bounds the pure-Python fit time)
PBO_MIN_CANDIDATES = 3      # candidates of one family needed for a probability-of-backtest-overfitting estimate


class Lab:
    """Loaded data + caches for one run."""

    def __init__(self, market: str):
        self.market = market
        self.costs = CostModel.from_config(default_charge_config(market))
        self.universe, self.bench = load_universe(market)
        if not self.universe or self.bench is None or len(self.bench) < 500:
            raise ValueError("Not enough stored history: need a benchmark and equities with 2+ years of daily bars. Run setup_trdomode / ingest_history first.")
        self.calendar = self.bench.dates
        self.ctxs = [Ctx(s) for s in self.universe]
        self.slips = {s.symbol: slip_series(s) for s in self.universe}
        self.bctx = bench_context(self.bench)
        n = len(self.calendar)
        self.dev_end = self.calendar[int(n * DEV_FRACTION)]
        dev = [d for d in self.calendar if d < self.dev_end]
        t0 = int(len(dev) * TRAIN_FRACTION)
        step = (len(dev) - t0) // N_FOLDS
        self.folds = [(dev[t0 + k * step], dev[t0 + (k + 1) * step] if k < N_FOLDS - 1 else self.dev_end) for k in range(N_FOLDS)]
        self.bench_rets = buy_and_hold(self.bench, self.costs)
        self.cache: dict[str, dict] = {}
        self.partners: dict | None = None  # filled by ensure_partners() when a pair_rev candidate is evaluated
        self._logs: dict = {}
        self._half_life_cache: dict = {}
        self._panels: dict[int, WF.Panel] = {}

    def panel(self, horizon: int) -> WF.Panel:
        """Alpha-factor panel (Jansen ch. 4) with `horizon`-session forward returns, built once per run and horizon."""
        if horizon not in self._panels:
            self._panels[horizon] = WF.Panel(self.universe, self.bench, horizon)
        return self._panels[horizon]

    def ensure_partners(self) -> dict:
        """Engle-Granger partner per stock among same-sector peers, fitted on the development window only
        (Chan ex. 7.2). Sector 'Other' is not a sector and is skipped."""
        if self.partners is not None:
            return self.partners
        t0 = time.perf_counter()
        by_sector: dict[str, list] = {}
        for s in self.universe:
            by_sector.setdefault(s.sector or "Other", []).append(s)
        found: dict[str, dict] = {}
        skipped = []
        for sector, members in by_sector.items():
            if sector in ("Other", "") or len(members) < 2:
                continue
            if len(members) > MAX_SECTOR_FOR_PAIRS:
                skipped.append(f"{sector} ({len(members)})")
                continue
            for s in members:
                best = S.best_partner(s, members, None, self.dev_end, self._logs)
                if best:
                    found[s.symbol] = best
        by_sym = {s.symbol: s for s in self.universe}
        for x in self.ctxs:
            b = found.get(x.s.symbol)
            x.partner = (by_sym[b["symbol"]], b["beta"]) if b else None
        hls = [b["halfLife"] for b in found.values()]
        self.partners = {"stocks": len(self.universe), "withPartner": len(found), "sectors": len(by_sector),
                         "medianHalfLife": statistics.median(hls) if hls else None, "skippedSectors": skipped,
                         "window": [self.calendar[0].isoformat(), self.dev_end.isoformat()], "seconds": round(time.perf_counter() - t0, 1),
                         "pairs": {k: {kk: v[kk] for kk in ("symbol", "beta", "tstat", "halfLife")} for k, v in found.items()}}
        return self.partners

    def half_life(self, spec: dict) -> dict | None:
        """Median Ornstein-Uhlenbeck half-life (development window) of what the family expects to revert:
        the detrended close for z-score reversion, the peer spread for the pair family (Chan ex. 7.5)."""
        fam = spec["family"]
        if fam == "pair_rev":
            pr = self.ensure_partners()
            return {"medianSessions": pr["medianHalfLife"], "stocks": pr["withPartner"], "basis": "cointegrated peer spread"} if pr["withPartner"] else None
        if fam != "zrev":
            return None
        n = spec["params"]["n"]
        if ("zrev", n) not in self._half_life_cache:
            hls = []
            for x in self.ctxs:
                m = x.get("sma", n)
                dev = [x.s.c[i] - m[i] for i in range(len(x.s)) if m[i] is not None and x.s.dates[i] < self.dev_end]
                hl = S.ou_half_life(dev)
                if hl is not None:
                    hls.append(hl)
            self._half_life_cache[("zrev", n)] = {"medianSessions": statistics.median(hls), "stocks": len(hls), "basis": f"close minus SMA {n}"} if hls else None
        return self._half_life_cache[("zrev", n)]

    def regime_of(self, d: date) -> str:
        up, calm = self.bctx.get(d, (None, None))
        if up is None:
            return "unknown"
        return f"{'Bull' if up else 'Bear'} · {'calm' if calm else 'volatile'}"

    def evaluate(self, spec: dict) -> dict:
        h = spec_hash(spec)
        if h in self.cache:
            return self.cache[h]
        fam = FAMILIES[spec["family"]]
        if spec["family"] == "pair_rev":
            self.ensure_partners()
        if fam.kind == "cross_sectional":
            r = simulate_cross_sectional(self.ctxs, spec, self.costs, self.bctx, self.calendar, self.slips)
            rets, expo, trades = r.rets, r.exposure, r.trades
        elif fam.kind == "ml":
            p = spec["params"]
            ranker = WF.MLRanker(self.panel(p["horizon"]), p["model"], p["horizon"], max_rows=ML_TRAIN_ROWS)
            r = simulate_cross_sectional(self.ctxs, spec, self.costs, self.bctx, self.calendar, self.slips,
                                         scorer=lambda t, d: ranker.scores(self.calendar, t), start=fam.warmup(p))
            rets, expo, trades = r.rets, r.exposure, r.trades
        else:
            results = [simulate_symbol(x, spec, self.costs, self.bctx, self.slips[x.s.symbol]) for x in self.ctxs]
            rets, expo = portfolio_returns(results)
            trades = [t for r in results for t in r.trades]
        tdicts = [t.as_dict() for t in trades]
        out = {"rets": rets, "expo": expo, "trades": tdicts, "kind": fam.kind}
        if fam.kind == "ml":
            out["mlFits"] = ranker.fits
        out["dev"] = self._period(out, None, self.dev_end)
        out["holdout"] = self._period(out, self.dev_end, None)
        out["folds"] = [(a, b, self._period(out, a, b)) for a, b in self.folds]
        ho = self.dev_end.isoformat()
        out["recentTrades"] = [t for t in tdicts if t["entryDate"] >= ho and t["reason"] != "open"][-40:]
        del out["trades"]  # per-trade records are summarised above; keeping them all costs GBs on large universes
        self.cache[h] = out
        return out

    def free_indicators(self) -> None:
        for x in self.ctxs:
            x._cache.clear()

    def _period(self, ev: dict, start: date | None, end: date | None) -> dict:
        ds = [d for d in ev["rets"] if (start is None or d >= start) and (end is None or d < end)]
        rs = M.return_stats([ev["rets"][d] for d in ds], [ev["expo"].get(d, 0) for d in ds])
        tr = [t for t in ev["trades"] if (start is None or t["entryDate"] >= start.isoformat()) and (end is None or t["entryDate"] < end.isoformat())]
        return {**rs, **M.trade_stats(tr), "from": ds[0].isoformat() if ds else None, "to": ds[-1].isoformat() if ds else None}


def _neighbours(spec: dict) -> list[dict]:
    fam = FAMILIES[spec["family"]]
    out = []
    for k, grid in fam.grid.items():
        v = spec["params"][k]
        if v not in grid:
            continue
        i = grid.index(v)
        for j in (i - 1, i + 1):
            if 0 <= j < len(grid):
                p = {**spec["params"], k: grid[j]}
                if fam.valid(p):
                    out.append({**spec, "params": p})
    return out


def _equity_curve(rets: dict, points: int = 160) -> list:
    ds = list(rets)
    if not ds:
        return []
    step = max(1, len(ds) // points)
    eq, out = 1.0, []
    for k, d in enumerate(ds):
        eq *= 1 + rets[d]
        if k % step == 0 or k == len(ds) - 1:
            out.append([d.isoformat(), round(eq, 5)])
    return out


def _gate(name: str, value, threshold, ok: bool, label: str) -> dict:
    return {"gate": name, "label": label, "value": value, "threshold": threshold, "pass": bool(ok)}


def _ensemble_rets(evs: list[dict], start: date) -> list[float]:
    """Equal-capital average of several candidates' daily returns from `start` on (Chan ch. 3: dividing capital
    across neighbouring parameter sets keeps live results closer to the backtest)."""
    agg: dict[date, list[float]] = {}
    for e in evs:
        for d, r in e["rets"].items():
            if d >= start:
                agg.setdefault(d, []).append(r)
    return [sum(v) / len(v) for _, v in sorted(agg.items())]


def _by_year(rets: dict) -> list[dict]:
    """Chan ch. 2: how did the performance change over the years? Full-period, by calendar year."""
    by: dict[int, list[float]] = {}
    for d, r in rets.items():
        by.setdefault(d.year, []).append(r)
    out = []
    for y, v in sorted(by.items()):
        st = M.return_stats(v)
        out.append({"year": y, "days": len(v), "totalReturn": st.get("totalReturn"), "sharpe": st.get("sharpe"), "maxDrawdown": st.get("maxDrawdown")})
    return out


def _by_month(rets: dict) -> list[dict]:
    """Seasonality check (Chan ch. 7): return by calendar month over the whole backtest. An edge that lives in
    one or two months is a data-snooping warning, not a feature."""
    by: dict[int, list[float]] = {}
    for d, r in rets.items():
        by.setdefault(d.month, []).append(r)
    return [{"month": m, "days": len(v), "meanDaily": sum(v) / len(v), "totalReturn": math.prod(1 + x for x in v) - 1} for m, v in sorted(by.items())]


def assess(lab: Lab, spec: dict, ev: dict, n_trials: int, sr_var: float) -> tuple[str, list, dict]:
    dev, ho = ev["dev"], ev["holdout"]
    xs = ev["kind"] in ("cross_sectional", "ml")
    gates = []
    min_tr = GATES["min_trades_xs"] if xs else GATES["min_trades"]
    gates.append(_gate("trades", ho.get("trades", 0), min_tr, ho.get("trades", 0) >= min_tr, "Out-of-sample closed trades (sample size)"))
    fp = free_parameters(spec)
    days_total = (dev.get("days") or 0) + (ho.get("days") or 0)
    per_param = days_total / fp if fp else None
    gates.append(_gate("sample_size", round(per_param) if per_param is not None else None, GATES["min_days_per_param"],
                       per_param is not None and per_param >= GATES["min_days_per_param"], f"Backtest sessions per free parameter ({fp} parameters incl. active overlays)"))
    sh = ho.get("sharpe")
    gates.append(_gate("sharpe", sh, GATES["min_sharpe"], sh is not None and sh >= GATES["min_sharpe"], "Out-of-sample Sharpe after costs"))
    gates.append(_gate("psr", ho.get("psr"), GATES["min_psr"], (ho.get("psr") or 0) >= GATES["min_psr"], "Probability the out-of-sample Sharpe is above 0"))
    pf = ho.get("profitFactor")
    gates.append(_gate("profit_factor", pf, GATES["min_profit_factor"], pf is not None and pf >= GATES["min_profit_factor"], "Out-of-sample profit factor"))
    mdd = ho.get("maxDrawdown")
    gates.append(_gate("drawdown", mdd, GATES["max_drawdown"], mdd is not None and mdd >= GATES["max_drawdown"], "Out-of-sample maximum drawdown"))
    mdur = ho.get("maxDrawdownDuration")
    gates.append(_gate("drawdown_duration", mdur, GATES["max_drawdown_duration"], mdur is not None and mdur <= GATES["max_drawdown_duration"],
                       "Out-of-sample longest drawdown (sessions below the high-water mark)"))
    sr_star = M.expected_max_sharpe(n_trials, sr_var)
    dsr = M.psr(dev.get("srPerPeriod", 0), dev.get("days", 0), dev.get("skew", 0), dev.get("kurtosis", 3), sr_star) if dev.get("days") else None
    gates.append(_gate("dsr", dsr, GATES["min_dsr"], (dsr or 0) >= GATES["min_dsr"], f"Deflated Sharpe (development, {n_trials} trials to date)"))
    dsh = dev.get("sharpe") or 0
    decay = (sh / dsh) if (sh is not None and dsh > 0) else None
    gates.append(_gate("decay", decay, GATES["min_decay_ratio"], decay is not None and decay >= GATES["min_decay_ratio"], "Out-of-sample Sharpe ÷ development Sharpe (overfitting check)"))
    folds = []
    for a, b, f in ev["folds"]:
        folds.append({"from": a.isoformat(), "to": b.isoformat(), "totalReturn": f.get("totalReturn"), "sharpe": f.get("sharpe"), "trades": f.get("trades", 0)})
    pos = sum(1 for f in folds if (f["totalReturn"] or 0) > 0)
    gates.append(_gate("walk_forward", pos, GATES["min_positive_folds"], pos >= GATES["min_positive_folds"], f"Positive walk-forward test folds (of {len(folds)})"))
    # benchmark (holdout)
    bds = [d for d in lab.bench_rets if d >= lab.dev_end]
    bstats = M.return_stats([lab.bench_rets[d] for d in bds])
    common = [d for d in bds if d in ev["rets"]]
    corr = M.correlation([ev["rets"][d] for d in common], [lab.bench_rets[d] for d in common])
    ir = M.information_ratio([ev["rets"][d] for d in common], [lab.bench_rets[d] for d in common])
    beats = sh is not None and (sh > (bstats.get("sharpe") or 0) or ((corr is not None and corr < 0.5) and sh >= GATES["min_sharpe"]))
    gates.append(_gate("benchmark", sh, bstats.get("sharpe"), beats, f"Beats buy-and-hold benchmark Sharpe (or diversifies: correlation {corr:.2f})" if corr is not None else "Beats buy-and-hold benchmark Sharpe"))
    rf = M.RISK_FREE.get(lab.market, 0.0)
    roe = (ho.get("cagr") or -1) / max(ho.get("exposure") or 0, 0.05)
    gates.append(_gate("risk_free", roe, rf, roe > rf, "Annual return per unit of capital deployed vs risk-free rate"))
    # regimes over the full period
    reg: dict[str, list] = {}
    for d, r in ev["rets"].items():
        reg.setdefault(lab.regime_of(d), []).append(r)
    regimes = {k: {**M.return_stats(v), "days": len(v)} for k, v in reg.items()}
    worst = min((v.get("sharpe") for v in regimes.values() if v["days"] >= 60 and v.get("sharpe") is not None), default=None)
    gates.append(_gate("regimes", worst, GATES["min_regime_sharpe"], worst is None or worst >= GATES["min_regime_sharpe"], "Worst Sharpe in any market regime (60+ days)"))

    pre_ok = all(g["pass"] for g in gates)
    robustness = None
    if pre_ok:
        nb = _neighbours(spec)
        evs_n = [lab.evaluate(s) for s in nb]
        sh_n = [e["dev"].get("sharpe") or 0 for e in evs_n]
        if sh_n and dsh > 0:
            ratio = statistics.median(sh_n) / dsh
            share_pos = sum(1 for x in sh_n if x > 0) / len(sh_n)
            ens = M.return_stats(_ensemble_rets([ev] + evs_n, lab.dev_end))
            robustness = {"neighbours": len(sh_n), "medianSharpe": statistics.median(sh_n), "ratio": ratio, "positiveShare": share_pos,
                          "ensembleSharpeHoldout": ens.get("sharpe"), "ensembleMaxDrawdownHoldout": ens.get("maxDrawdown")}
            gates.append(_gate("robustness", ratio, GATES["min_robustness"], ratio >= GATES["min_robustness"] and share_pos >= 2 / 3, "Neighbouring parameters keep ≥50% of the Sharpe (and ≥2/3 stay positive)"))
        else:
            gates.append(_gate("robustness", None, GATES["min_robustness"], False, "Parameter robustness could not be measured (no neighbours)"))
    else:
        gates.append(_gate("robustness", None, GATES["min_robustness"], False, "Parameter robustness not tested (failed earlier gates)"))

    status = Experiment.Status.VALIDATED if all(g["pass"] for g in gates) else Experiment.Status.REJECTED
    closed_ho = ev["recentTrades"]
    hl = lab.half_life(spec)
    if hl:
        hl = {**hl, "avgHoldSessions": ho.get("avgBars")}
    kelly = {
        "leverage": ho.get("kellyLeverage"), "half": ho.get("halfKelly"), "growthRateMax": ho.get("growthRateMax"),
        "growthRateHalfKelly": ho.get("growthRateHalfKelly"), "growthRateUnlevered": ho.get("growthRateUnlevered"), "worstDay": ho.get("worstDay"),
        "perTrade": ho.get("kellyFraction"), "perTradeHalf": ho.get("kellyHalf"), "worstTrade": ho.get("worstTrade"),
        "basis": "Holdout daily returns (leverage, growth) and holdout closed trades (per-trade fraction); Chan ch. 6, zero risk-free rate",
    }
    metrics = {
        "dev": dev, "holdout": ho, "folds": folds, "regimes": regimes, "robustness": robustness,
        "benchmark": {"holdout": bstats, "correlation": corr, "informationRatio": ir, "symbol": lab.bench.symbol},
        "dsr": {"value": dsr, "srStarPerPeriod": sr_star, "trials": n_trials},
        "kelly": kelly, "halfLife": hl, "freeParameters": fp, "byYear": _by_year(ev["rets"]), "byMonth": _by_month(ev["rets"]),
        "equity": _equity_curve(ev["rets"]), "split": {"devEnd": lab.dev_end.isoformat(), "folds": [[a.isoformat(), b.isoformat()] for a, b in lab.folds]},
        "recentTrades": closed_ho[-40:],
        "costModel": {"buyPct": lab.costs.buy * 100, "sellPct": lab.costs.sell * 100},
    }
    # Jansen ch. 8 / ch. 10, informational: how much history the number of trials calls for, and the posterior of the
    # holdout Sharpe and win rate (the point estimates above are what the gates use).
    years = days_total / 252
    mbtl = CV.min_backtest_length(n_trials, GATES["min_sharpe"])
    metrics["multipleTesting"] = {"trials": n_trials, "backtestYears": years, "minBacktestYears": mbtl,
                                  "sufficient": mbtl is not None and years >= mbtl,
                                  "note": "Minimum backtest length (Bailey & López de Prado): years of daily history so that the best of N unskilled "
                                          "trials would not reach the Sharpe hurdle by luck. Informational; the deflated Sharpe gate is binding."}
    ho_rets = [ev["rets"][d] for d in ev["rets"] if d >= lab.dev_end]
    ntr = int(ho.get("trades") or 0)
    wins = int(round((ho.get("winRate") or 0) * ntr))
    metrics["bayes"] = {"sharpe": BY.bayesian_sharpe(ho_rets, draws=400) if len(ho_rets) >= 10 else None,
                        "winRate": BY.beta_binomial(wins, ntr) if ntr else None,
                        "basis": "Holdout daily returns (normal-inverse-chi² posterior of the annualised Sharpe) and holdout closed trades "
                                 "(Beta(1,1) prior on the win rate); Jansen ch. 10"}
    if ev.get("mlFits") is not None:
        metrics["mlFits"] = ev["mlFits"]
    return status, gates, metrics


def family_pbo(specs: list[dict], evs: list[dict], dev_end: date) -> dict[str, dict]:
    """Probability of backtest overfitting per family (combinatorially symmetric cross-validation, Bailey et al.;
    Jansen ch. 8) over the candidates' development-window daily returns. A PBO near 0.5 or above says the candidate
    that looks best in sample is as likely as not to be below the median out of sample."""
    by_fam: dict[str, list[dict]] = {}
    for s, ev in zip(specs, evs):
        by_fam.setdefault(s["family"], []).append(ev)
    out = {}
    for fam, group in by_fam.items():
        if len(group) < PBO_MIN_CANDIDATES:
            continue
        common = set.intersection(*(set(d for d in ev["rets"] if d < dev_end) for ev in group))
        dates = sorted(common)
        if len(dates) < 200:
            continue
        R = [[ev["rets"][d] for d in dates] for ev in group]
        try:
            res = CV.pbo(R, n_groups=8)
        except Exception as exc:  # a degenerate family (all-flat returns) must not fail the run
            res = {"error": str(exc)}
        out[fam] = {**res, "label": FAMILIES[fam].label, "window": [dates[0].isoformat(), dates[-1].isoformat()]}
    return out


def _family_walk_forward(lab: Lab, specs: list[dict]) -> dict:
    """Per family: in each fold choose the candidate with the best *training* Sharpe and record
    only its following test-fold return. This measures whether the selection process works."""
    out = {}
    by_fam: dict[str, list] = {}
    for s in specs:
        by_fam.setdefault(s["family"], []).append(s)
    for fam, ss in by_fam.items():
        if len(ss) < 3:
            continue
        test_rets: list[float] = []
        picks = []
        for a, b in lab.folds:
            best, best_sh = None, None
            for s in ss:
                ev = lab.evaluate(s)
                tr = [ev["rets"][d] for d in ev["rets"] if d < a]
                sh = M.return_stats(tr).get("sharpe")
                if sh is not None and (best_sh is None or sh > best_sh):
                    best, best_sh = s, sh
            if best is None:
                continue
            ev = lab.evaluate(best)
            fr = [ev["rets"][d] for d in ev["rets"] if a <= d < b]
            test_rets += fr
            picks.append({"fold": [a.isoformat(), b.isoformat()], "params": best["params"], "overlay": best["overlay"], "trainSharpe": best_sh, "testReturn": M.return_stats(fr).get("totalReturn")})
        out[fam] = {"label": FAMILIES[fam].label, "candidates": len(ss), "oos": M.return_stats(test_rets), "picks": picks}
    return out


def execute(run: ResearchRun, families: list[str] | None = None) -> None:
    run.status, run.started_at = ResearchRun.Status.RUNNING, timezone.now()
    run.save(update_fields=["status", "started_at"])
    t0 = time.perf_counter()
    try:
        lab = Lab(run.market)
        tested = set(Experiment.objects.filter(market=run.market).values_list("spec_hash", flat=True))
        # Grouped by family so indicator caches can be freed between families (memory on large universes).
        specs = sorted(generate(run.budget, run.seed, tested, families), key=lambda s: s["family"])
        prior = Experiment.objects.filter(market=run.market).count()
        run.config = {
            **run.config, "universe": len(lab.universe), "benchmark": lab.bench.symbol,
            "calendar": [lab.calendar[0].isoformat(), lab.calendar[-1].isoformat()], "devEnd": lab.dev_end.isoformat(),
            "folds": [[a.isoformat(), b.isoformat()] for a, b in lab.folds], "gates": GATES,
            "costs": {"buyPct": lab.costs.buy * 100, "sellPct": lab.costs.sell * 100, "slippage": "5 bps + 10% of 20-day avg range + sqrt impact", "notional": 100000},
            "inactiveIncluded": sum(1 for s in lab.universe if s.status != "ACTIVE"),
        }
        run.progress = {"done": 0, "total": len(specs), "stage": "backtesting"}
        run.save(update_fields=["config", "progress"])
        evs = []
        for k, s in enumerate(specs):
            if k and s["family"] != specs[k - 1]["family"]:
                lab.free_indicators()
            evs.append(lab.evaluate(s))
            if k % 3 == 0 or k == len(specs) - 1:
                ResearchRun.objects.filter(pk=run.pk).update(progress={"done": k + 1, "total": len(specs), "stage": "backtesting"})
        # Variance of per-period development Sharpe across every trial so far (deflated Sharpe input)
        past = [e.get("dev", {}).get("srPerPeriod") for e in Experiment.objects.filter(market=run.market).values_list("metrics", flat=True)]
        srs = [x for x in past if x is not None] + [e["dev"].get("srPerPeriod") for e in evs if e["dev"].get("srPerPeriod") is not None]
        sr_var = statistics.pvariance(srs) if len(srs) > 1 else 0.0
        n_trials = prior + len(specs)
        ResearchRun.objects.filter(pk=run.pk).update(progress={"done": len(specs), "total": len(specs), "stage": "validating"})
        validated = 0
        rows = []
        lab.free_indicators()
        pbo = family_pbo(specs, evs, lab.dev_end)
        for k, (s, ev) in enumerate(zip(specs, evs)):
            if k and s["family"] != specs[k - 1]["family"]:
                lab.free_indicators()
            status, gates, mets = assess(lab, s, ev, n_trials, sr_var)
            if s["family"] in pbo:
                mets["pbo"] = {k_: v for k_, v in pbo[s["family"]].items() if k_ not in ("splits",)}
            if status == Experiment.Status.VALIDATED:
                # Daily holdout returns are kept only for validated candidates: they feed the multi-strategy Kelly allocation.
                mets["holdoutRets"] = [[d.isoformat(), round(r, 6)] for d, r in ev["rets"].items() if d >= lab.dev_end]
            rows.append((s, status, gates, mets, prior + k + 1))
        with transaction.atomic():
            for s, status, gates, mets, trial in rows:
                e = Experiment(run=run, market=run.market, spec_hash=spec_hash(s), family=s["family"], spec=s, description=describe(s),
                               status=status, reasons=gates, metrics=mets, score=mets["holdout"].get("sharpe"), trial_number=trial)
                e.save()
                if status == Experiment.Status.VALIDATED:
                    validated += 1
                    StrategyVersion.objects.create(market=run.market, family=s["family"], spec_hash=e.spec_hash, spec=s, experiment=e,
                                                   version=StrategyVersion.objects.filter(market=run.market, spec_hash=e.spec_hash).count() + 1,
                                                   note="Passed all gates; awaiting admin approval")
        wf = _family_walk_forward(lab, specs)
        fails: dict[str, int] = {}
        for _, status, gates, _, _ in rows:
            for g in gates:
                if not g["pass"] and not (g["gate"] == "robustness" and g["value"] is None):
                    fails[g["gate"]] = fails.get(g["gate"], 0) + 1
        partners = {k: v for k, v in lab.partners.items() if k != "pairs"} if lab.partners else None
        run.summary = {"tested": len(specs), "validated": validated, "rejected": len(specs) - validated, "trialsToDate": n_trials,
                       "srVariance": sr_var, "walkForward": wf, "gateFailures": fails, "seconds": round(time.perf_counter() - t0, 1), "partners": partners,
                       "pbo": {f: {k_: v[k_] for k_ in ("label", "pbo", "candidates", "probLossOOS", "degradationSlope", "error") if k_ in v} for f, v in pbo.items()},
                       "minBacktestYears": CV.min_backtest_length(n_trials, GATES["min_sharpe"]),
                       "note": "No candidate passed every gate." if not validated else f"{validated} candidate(s) passed every gate and await approval."}
        run.status = ResearchRun.Status.DONE
    except Exception as exc:  # recorded on the run; research failures never affect trading
        log.exception("research run %s failed", run.pk)
        run.status = ResearchRun.Status.FAILED
        run.log = f"{exc}\n\n{traceback.format_exc()[-4000:]}"
    run.finished_at = timezone.now()
    run.save(update_fields=["status", "finished_at", "summary", "log", "config"])


def start(market: str, budget: int, user=None, seed: int | None = None, families: list[str] | None = None, background: bool = True) -> ResearchRun:
    with _lock:
        stale = timezone.now() - timedelta(hours=3)
        ResearchRun.objects.filter(status=ResearchRun.Status.RUNNING, started_at__lt=stale).update(status=ResearchRun.Status.FAILED, log="Interrupted (server restart or timeout).", finished_at=timezone.now())
        if ResearchRun.objects.filter(market=market, status__in=[ResearchRun.Status.RUNNING, ResearchRun.Status.QUEUED]).exists():
            raise RuntimeError("A research run is already in progress for this market.")
        run = ResearchRun.objects.create(market=market, started_by=user, seed=seed if seed is not None else random.SystemRandom().randrange(1, 2**31),
                                         budget=budget, config={"families": families or "all"})
    if not background:
        execute(run, families)
        run.refresh_from_db()
        return run

    def _work():
        try:
            execute(run, families)
        finally:
            close_old_connections()

    threading.Thread(target=_work, name=f"research-{run.pk}", daemon=True).start()
    return run

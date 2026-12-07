"""ML lab studies: each applies one part of Jansen, *Machine Learning for Algorithmic Trading* (2nd ed.), to the
stored market data and records a JSON summary on an `MLStudy` row.

A study is read-only research: it never places orders, never changes a strategy's status and never writes to the
market-data tables. Results are rendered generically by the UI from the `headline`, `notes`, `tables` and `series`
fields, so a new study only needs a `run_<kind>` function and a CATALOG entry.

Every number comes from the data on disk; small universes and short histories give wide confidence intervals, and
the notes say so. Nothing here claims accuracy that was not measured.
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

from django.db import close_old_connections
from django.utils import timezone

from apps.marketdata.models import Instrument, NewsItem
from apps.trading.charges import default_charge_config

from . import forecast as FC
from . import metrics as M
from . import stats as S
from .backtest import CostModel
from .data import Series, load_symbol, load_universe
from .ml import bayes as BY
from .ml import cv as CV
from .ml import deep as DL
from .ml import factors as FA
from .ml import linalg as LA
from .ml import linear as LIN
from .ml import portfolio as PF
from .ml import rl as RL
from .ml import text as TX
from .ml import timeseries as TS
from .ml import trees as TR
from .ml import unsupervised as U
from .ml import workflow as WF
from .models import Experiment, MLStudy, SessionForecast

log = logging.getLogger(__name__)
_lock = threading.Lock()

CATALOG = [
    {"kind": "factors", "chapter": "4", "label": "Alpha factors (Alphalens-style evaluation)",
     "description": "Computes 33 alpha factors for every stock (momentum, reversal, volatility, liquidity, technicals, fundamentals) and measures each "
                    "one's information coefficient, quantile spread, monotonicity and turnover over 1, 5 and 21 sessions.",
     "params": [{"key": "n_stocks", "label": "Stocks (most liquid)", "type": "int", "default": 150}, {"key": "sessions", "label": "Sessions", "type": "int", "default": 750}],
     "seconds": "20–60"},
    {"kind": "models", "chapter": "6–8, 11–12", "label": "Model zoo with purged cross-validation",
     "description": "Pools the factor panel across the universe, ranks features and forward returns within each session and compares ridge, lasso, "
                    "random forest and gradient boosting under purged, embargoed K-fold (IC, hit rate, AUC, feature importance). Also reports the "
                    "minimum backtest length for the number of trials.",
     "params": [{"key": "n_stocks", "label": "Stocks (most liquid)", "type": "int", "default": 120}, {"key": "sessions", "label": "Sessions", "type": "int", "default": 600},
                {"key": "horizon", "label": "Forward horizon (sessions)", "type": "int", "default": 10}],
     "seconds": "30–120"},
    {"kind": "portfolio", "chapter": "5, 13", "label": "Portfolio optimisation and tear sheet",
     "description": "Walk-forward comparison of equal weight, minimum variance, maximum Sharpe, risk parity, inverse volatility and hierarchical risk "
                    "parity on the most liquid stocks (shrunk covariance, monthly rebalance, costs), with a pyfolio-style tear sheet.",
     "params": [{"key": "n_stocks", "label": "Stocks (most liquid)", "type": "int", "default": 30}, {"key": "sessions", "label": "Sessions", "type": "int", "default": 756}],
     "seconds": "5–30"},
    {"kind": "volatility", "chapter": "9", "label": "Volatility and ARIMA models",
     "description": "GARCH(1,1) by maximum likelihood, EWMA and rolling-window volatility forecasts scored out of sample (MAE and QLIKE), plus "
                    "ARIMA order selection and Ljung-Box tests on the benchmark and the most liquid stocks.",
     "params": [{"key": "symbols", "label": "Symbols (comma separated; blank = benchmark + top 8)", "type": "text", "default": ""},
                {"key": "sessions", "label": "Sessions", "type": "int", "default": 1000}],
     "seconds": "5–30"},
    {"kind": "risk_factors", "chapter": "13", "label": "Data-driven risk factors and clustering",
     "description": "PCA of the return panel (explained variance, eigenportfolios), k-means clusters of the stocks' loadings with silhouette scores, "
                    "a hierarchical clustering of the correlation matrix and the hierarchical-risk-parity weights it implies.",
     "params": [{"key": "n_stocks", "label": "Stocks (most liquid)", "type": "int", "default": 60}, {"key": "sessions", "label": "Sessions", "type": "int", "default": 504}],
     "seconds": "5–20"},
    {"kind": "pairs_kalman", "chapter": "9–10", "label": "Cointegration and Kalman pairs",
     "description": "Engle-Granger screen within sectors, Johansen trace test, a Kalman-filter hedge ratio that adapts over time and the mean-reversion "
                    "P&L of trading the Kalman spread (both legs, before slippage).",
     "params": [{"key": "symbol", "label": "Target symbol (blank = scan sectors)", "type": "text", "default": ""},
                {"key": "max_pairs", "label": "Max pairs", "type": "int", "default": 12}, {"key": "sessions", "label": "Sessions", "type": "int", "default": 756}],
     "seconds": "10–90"},
    {"kind": "bayes", "chapter": "10", "label": "Bayesian Sharpe ratios and win rates",
     "description": "Posterior distributions of the holdout Sharpe ratio of every validated strategy and of the benchmark, pairwise probabilities that one "
                    "beats another, Beta-Binomial win rates and a forgetting posterior of the next-session forecast record over time.",
     "params": [], "seconds": "1–10"},
    {"kind": "text", "chapter": "14–16", "label": "News text: sentiment, topics, embeddings",
     "description": "Bag-of-words and TF-IDF on stored headlines, a naive-Bayes sentiment classifier tested on later headlines, lexicon agreement, LSI and "
                    "LDA topics, word2vec neighbours and a per-stock sentiment index.",
     "params": [{"key": "days", "label": "Days of headlines", "type": "int", "default": 365}], "seconds": "5–60"},
    {"kind": "deep", "chapter": "17–20", "label": "Deep learning: MLP, CNN, LSTM, autoencoders",
     "description": "On one stock's feature table: logistic regression against a feed-forward network, a 1-D convolutional network and an LSTM on "
                    "rolling windows, scored on the last 30% of sessions; an autoencoder of the factor table; a conditional autoencoder asset-pricing "
                    "model on the universe's factor exposures.",
     "params": [{"key": "symbol", "label": "Symbol (blank = benchmark)", "type": "text", "default": ""}, {"key": "sessions", "label": "Sessions", "type": "int", "default": 1000}],
     "seconds": "20–120"},
    {"kind": "synthetic", "chapter": "21", "label": "Synthetic return series (GAN vs block bootstrap)",
     "description": "Trains a small GAN on rolling windows of one stock's returns and compares the distributional statistics of its samples with the "
                    "real windows and with a block bootstrap.",
     "params": [{"key": "symbol", "label": "Symbol (blank = benchmark)", "type": "text", "default": ""}, {"key": "window", "label": "Window (sessions)", "type": "int", "default": 20}],
     "seconds": "10–60"},
    {"kind": "rl", "chapter": "22", "label": "Reinforcement-learning trading agent",
     "description": "Tabular Q-learning and a double DQN agent trained on the first 70% of one stock's history and run greedily on the rest against "
                    "buy-and-hold, with switching costs.",
     "params": [{"key": "symbol", "label": "Symbol (blank = benchmark)", "type": "text", "default": ""}, {"key": "episodes", "label": "Episodes", "type": "int", "default": 30}],
     "seconds": "10–60"},
]
KINDS = [c["kind"] for c in CATALOG]
FACTOR_INFO = {k: {"label": label, "group": group, "note": note} for k, label, group, note in FA.FACTOR_META}


# --------------------------------------------------------------------------- helpers
def _r(x, d=4):
    if x is None or isinstance(x, str) or isinstance(x, bool):
        return x
    try:
        return None if not math.isfinite(x) else round(x, d)
    except TypeError:
        return x


def _liquid(universe: list[Series], n: int, min_bars: int) -> list[Series]:
    """Most liquid `n` active stocks (20-day traded value) with at least `min_bars` bars that reach the universe's
    common last session (the most frequent last date, so one stock with a stray later bar does not shrink the set)."""
    if not universe:
        return []
    latest = statistics.mode(s.dates[-1] for s in universe)
    pool = [s for s in universe if len(s) >= min_bars and s.dates[-1] >= latest and s.status == "ACTIVE"]
    pool.sort(key=lambda s: -sum(c * v for c, v in zip(s.c[-20:], s.v[-20:])) / 20)
    return pool[:n]


def _aligned_returns(series: list[Series], dates: list[date]) -> tuple[list[Series], list[list[float]]]:
    """Daily returns of each series on `dates` (forward-filled when a bar is missing); drops series missing >5%."""
    keep, R = [], []
    for s in series:
        idx = s.index_of()
        last, miss, row = None, 0, []
        for d in dates:
            i = idx.get(d)
            if i is None:
                miss += 1
                row.append(0.0)
                continue
            row.append(s.c[i] / last - 1 if last else 0.0)
            last = s.c[i]
        if miss <= 0.05 * len(dates):
            keep.append(s)
            R.append(row)
    return keep, R


def _tail(xs: list, n: int = 200) -> list:
    step = max(1, len(xs) // n)
    return xs[::step]


def _symbol_series(market: str, symbol: str | None, bench: Series | None, universe: list[Series]) -> Series:
    if symbol:
        s, _ = load_symbol(symbol.upper())
        if s is None or len(s) < 400:
            raise ValueError(f"{symbol}: no stored history of 400+ sessions.")
        return s
    if bench is not None and len(bench) >= 400:
        return bench
    liq = _liquid(universe, 1, 400)
    if not liq:
        raise ValueError("No stock with 400+ sessions of history.")
    return liq[0]


def _progress(study: MLStudy, stage: str, done: int | None = None, total: int | None = None) -> None:
    MLStudy.objects.filter(pk=study.pk).update(progress={"stage": stage, "done": done, "total": total})


# --------------------------------------------------------------------------- ch. 4 factors
def run_factors(market: str, p: dict, study: MLStudy) -> dict:
    universe, bench = load_universe(market)
    n_stocks, sessions = int(p.get("n_stocks") or 150), int(p.get("sessions") or 750)
    stocks = _liquid(universe, n_stocks, sessions + 300)
    if len(stocks) < 20 or bench is None:
        raise ValueError(f"Need 20+ stocks with {sessions + 300}+ sessions and a benchmark; have {len(stocks)}.")
    dates = bench.dates[-sessions - 22:-22]  # leave 21 sessions so the longest forward return is known
    _progress(study, "fundamentals", 0, len(stocks))
    fundamentals = {}
    insts = {i.symbol: i for i in Instrument.objects.filter(market=market, symbol__in=[s.symbol for s in stocks])}
    for k, s in enumerate(stocks):
        inst = insts.get(s.symbol)
        if inst is not None:
            try:
                from apps.marketdata.fundamentals import summary as fsum
                fundamentals[s.symbol] = fsum(inst, dates[-1])
            except Exception:  # fundamentals are optional context
                fundamentals[s.symbol] = None
    _progress(study, "panel", 0, len(FA.FACTOR_KEYS))
    horizons = (1, 5, 21)
    panels = FA.build_panel(stocks, bench, None, horizons, dates, fundamentals)
    rows, raw = [], {}
    for k, key in enumerate(FA.FACTOR_KEYS):
        ev = FA.evaluate_factor(panels.get(key, []), horizons, 5, min_stocks=20)
        raw[key] = ev
        h = ev["horizons"]
        if not h.get(5, {}).get("periods"):
            continue
        meta = FACTOR_INFO[key]
        fundamental = key in FA.FUNDAMENTAL_KEYS
        rows.append([key, meta["label"], meta["group"] + (" (latest statement: look-ahead)" if fundamental else ""), _r(h[1].get("icMean")), _r(h[5].get("icMean")), _r(h[21].get("icMean")), _r(h[5].get("icIR"), 3),
                     _r(h[5].get("icT"), 2), _r(h[5].get("icPositiveShare"), 3), _r(h[5].get("spread")), _r(h[5].get("monotonicity"), 2),
                     _r(h[5].get("topQuantileTurnover"), 3), h[5].get("periods")])
        _progress(study, "evaluating factors", k + 1, len(FA.FACTOR_KEYS))
    rows.sort(key=lambda r: -abs(r[7] or 0))
    price_rows = [r for r in rows if r[0] not in FA.FUNDAMENTAL_KEYS]
    best = price_rows[:3]
    sig = [r for r in price_rows if r[7] is not None and abs(r[7]) >= 2.0]
    headline = (f"{len(sig)} of {len(price_rows)} price-based factors have a 5-session IC with |t| ≥ 2 over {len(dates)} sessions and {len(stocks)} stocks; "
                f"strongest: {', '.join(f'{r[1]} (IC {r[4]:+.3f})' for r in best)}. Fundamental factors are listed but not ranked (look-ahead, see notes).") if rows else "No factor could be evaluated."
    quant_rows = []
    for key in [r[0] for r in rows[:8]]:
        qm = raw[key]["horizons"][5].get("quantileMeanReturn") or {}
        quant_rows.append([key] + [_r(qm.get(q) if isinstance(qm, dict) else None) for q in (1, 2, 3, 4, 5)])
    return {
        "headline": headline,
        "notes": [
            "Information coefficient = Spearman rank correlation between the factor on session t and the forward return; a daily IC of 0.02–0.05 with a "
            "t-statistic above 2 is a usable signal in the book's terms, not a trading system.",
            "A negative IC is as useful as a positive one (reversed sign). Turnover of the top quintile is the share of members replaced from one session to the next: "
            "high turnover costs a lot in a daily rebalance.",
            "Fundamental factors (growth, quality, value, leverage) use the latest stored statement as a constant over the whole window, so their ICs contain "
            "look-ahead: a company whose revenue grew this year is ranked high on sessions before that was known. They are shown for completeness and excluded from "
            "the headline; a point-in-time fundamentals history would be needed to test them honestly. The ML-ranked strategy family uses price-based factors only.",
            f"Universe: the {len(stocks)} most liquid active stocks; benchmark {bench.symbol}. Delisted names are excluded here, so there is survivorship bias.",
        ],
        "tables": [
            {"title": "Factors ranked by |t| of the 5-session IC", "columns": ["Factor", "Label", "Group", "IC 1d", "IC 5d", "IC 21d", "IC IR 5d", "t 5d", "IC>0 share", "Q5−Q1 5d", "Monotonic", "Top-Q turnover", "Sessions"], "rows": rows},
            {"title": "Mean 5-session forward return by factor quintile (top 8 factors)", "columns": ["Factor", "Q1 (low)", "Q2", "Q3", "Q4", "Q5 (high)"], "rows": quant_rows},
        ],
        "series": [],
        "raw": {"stocks": len(stocks), "sessions": len(dates), "from": dates[0].isoformat(), "to": dates[-1].isoformat()},
    }


# --------------------------------------------------------------------------- ch. 6–8, 11–12 model zoo
def run_models(market: str, p: dict, study: MLStudy) -> dict:
    universe, bench = load_universe(market)
    n_stocks, sessions, horizon = int(p.get("n_stocks") or 120), int(p.get("sessions") or 600), int(p.get("horizon") or 10)
    stocks = _liquid(universe, n_stocks, sessions + 300)
    if len(stocks) < 20 or bench is None:
        raise ValueError(f"Need 20+ stocks with {sessions + 300}+ sessions and a benchmark; have {len(stocks)}.")
    dates = bench.dates[-sessions - horizon - 1:-horizon - 1]
    _progress(study, "panel")
    panel = WF.Panel(stocks, bench, horizon)
    records = panel.rows(dates)
    if len(records) < 100:
        raise ValueError(f"Only {len(records)} sessions with a complete cross-section.")
    results, rows, imp_rows = {}, [], []
    for k, name in enumerate(WF.MODELS):
        _progress(study, f"cross-validating {name}", k, len(WF.MODELS))
        r = WF.cross_validate(records, name, n_folds=5, horizon=horizon, max_rows=4000, seed=k)
        results[name] = r
        if "error" in r:
            rows.append([WF.MODEL_LABELS[name], None, None, None, None, None, None, r["error"]])
            continue
        rows.append([WF.MODEL_LABELS[name], _r(r["icMean"]), _r(r["icStd"]), _r(r["icIR"], 3), _r(r["icT"], 2), _r(r["hitRate"], 3), _r(r["auc"], 3), f"{r['sessions']} test sessions"])
    ok = {k: v for k, v in results.items() if "error" not in v}
    for j, key in enumerate(panel.keys):
        imp_rows.append([key] + [_r((ok[m].get("importances") or [None] * len(panel.keys))[j], 3) if m in ok else None for m in WF.MODELS])
    imp_rows.sort(key=lambda r: -max((x or 0) for x in r[1:]))
    best = max(ok.items(), key=lambda kv: kv[1]["icT"] or -9) if ok else None
    n_trials = Experiment.objects.filter(market=market).count() + len(WF.MODELS)
    mbtl = CV.min_backtest_length(n_trials, 0.5)
    fold_series = [{"name": WF.MODEL_LABELS[m], "points": [[f"fold {f['fold'] + 1}", _r(f["icMean"])] for f in v["folds"]]} for m, v in ok.items()]
    headline = (f"Best out-of-sample daily IC: {WF.MODEL_LABELS[best[0]]} {best[1]['icMean']:+.4f} (t = {best[1]['icT']:.1f}, hit rate {best[1]['hitRate']:.1%}) "
                f"over {horizon}-session ranked returns, {len(records)} sessions × {len(stocks)} stocks, purged 5-fold.") if best else "No model produced a test IC."
    return {
        "headline": headline,
        "notes": [
            "Purged K-fold: training sessions whose label window overlaps the test block are dropped, and an embargo of one horizon follows the test block, "
            "so no label leaks (Jansen ch. 6–8). Features and labels are ranked within each session, so the models learn relative returns.",
            "A t-statistic above 2 on the IC says the ranking carries information; whether it survives costs is what the `ml_rank` strategy family tests inside "
            "a research run, with the lab's 14 gates.",
            f"Minimum backtest length for {n_trials} trials at a Sharpe hurdle of 0.5: about {mbtl:.1f} years of daily history (Bailey et al.; ch. 8). The stored "
            f"history spans {len(bench) / 252:.1f} years." if mbtl else "",
            "Training rows are subsampled to 4,000 per fold so a fit stays within seconds in pure Python; the IC estimates are correspondingly noisy.",
        ],
        "tables": [
            {"title": "Purged 5-fold cross-validation, out-of-sample", "columns": ["Model", "IC mean", "IC std", "IC IR", "t", "Hit rate", "AUC", "Note"], "rows": rows},
            {"title": "Feature importance (share of split gain or |coefficient|)", "columns": ["Feature"] + [WF.MODEL_LABELS[m] for m in WF.MODELS], "rows": imp_rows},
        ],
        "series": [{"title": "IC by fold", "lines": fold_series}] if fold_series else [],
        "raw": {"stocks": len(stocks), "sessions": len(records), "horizon": horizon, "minBacktestYears": mbtl, "trials": n_trials},
    }


# --------------------------------------------------------------------------- ch. 5, 13 portfolio
def run_portfolio(market: str, p: dict, study: MLStudy) -> dict:
    universe, bench = load_universe(market)
    n_stocks, sessions = int(p.get("n_stocks") or 30), int(p.get("sessions") or 756)
    if bench is None or len(bench) < sessions + 5:
        raise ValueError(f"Need a benchmark with {sessions}+ sessions.")
    dates = bench.dates[-sessions:]
    stocks, R = _aligned_returns(_liquid(universe, n_stocks, sessions), dates)
    if len(stocks) < 5:
        raise ValueError("Fewer than 5 liquid stocks cover the window.")
    costs = CostModel.from_config(default_charge_config(market))
    _progress(study, "walk-forward allocations")
    cmp_ = PF.compare_allocations(R, dates, window=252, rebalance=21, methods=["equal", "min_variance", "max_sharpe", "risk_parity", "inverse_vol", "hrp"], cost=costs.buy + costs.sell)
    if "error" in cmp_:
        raise ValueError(cmp_["error"])
    rows, lines = [], []
    for meth, res in cmp_["methods"].items():
        st = res["stats"]
        rows.append([meth.replace("_", " "), _r(st.get("cagr")), _r(st.get("annVol")), _r(st.get("sharpe"), 3), _r(st.get("maxDrawdown")), st.get("maxDrawdownDuration"), _r(res.get("avgTurnover"), 3)])
        lines.append({"name": meth.replace("_", " "), "points": res["equity"]})
    bidx = bench.index_of()
    brets = [bench.c[bidx[d]] / bench.c[bidx[d] - 1] - 1 if bidx.get(d) else 0.0 for d in dates[252:]]
    bstats = M.return_stats(brets)
    rows.append([f"benchmark {bench.symbol}", _r(bstats.get("cagr")), _r(bstats.get("annVol")), _r(bstats.get("sharpe"), 3), _r(bstats.get("maxDrawdown")), bstats.get("maxDrawdownDuration"), 0.0])
    rows.sort(key=lambda r: -(r[3] or -9))
    _progress(study, "tear sheet")
    eq_rets = [sum(R[i][t] for i in range(len(R))) / len(R) for t in range(len(dates))]
    ts = PF.tear_sheet(eq_rets, dates, [bench.c[bidx[d]] / bench.c[bidx[d] - 1] - 1 if bidx.get(d) else 0.0 for d in dates])
    last_w = cmp_["methods"].get("hrp", {}).get("lastWeights") or cmp_["methods"]["equal"].get("lastWeights")
    weights_rows = sorted(zip([s.symbol for s in stocks], last_w["weights"]), key=lambda x: -x[1])[:15] if last_w else []
    best = rows[0]
    return {
        "headline": f"Over {len(dates) - 252} walk-forward sessions, {best[0]} had the best Sharpe ({best[3]}); equal weight {next((r[3] for r in rows if r[0] == 'equal'), None)}, "
                    f"benchmark {_r(bstats.get('sharpe'), 3)}. Rebalanced every 21 sessions on a 252-session shrunk covariance, costs charged on turnover.",
        "notes": [
            "Jansen ch. 5: mean-variance weights depend on return estimates that are mostly noise; minimum variance, risk parity and HRP (ch. 13) avoid them, "
            "which is why they usually hold up better out of sample. Long-only, fully invested.",
            "Shrinkage (Ledoit-Wolf style toward the constant-correlation target) is applied to every covariance estimate.",
            f"Universe: the {len(stocks)} most liquid active stocks with complete history — a survivorship-biased set, so absolute returns are flattered for every method alike.",
        ],
        "tables": [
            {"title": "Walk-forward allocation comparison (after costs)", "columns": ["Method", "CAGR", "Ann. vol", "Sharpe", "Max DD", "DD duration", "Avg turnover"], "rows": rows},
            {"title": f"Latest weights ({'HRP' if 'hrp' in cmp_['methods'] else 'equal'}), top 15", "columns": ["Symbol", "Weight"], "rows": [[s, _r(w, 4)] for s, w in weights_rows]},
            {"title": "Equal-weight tear sheet (whole window)", "columns": ["Statistic", "Value"],
             "rows": [[k, _r(v)] for k, v in ts["stats"].items()] + [["worst drawdown", f"{dd['peak']} → {dd['valley']} ({_r(dd['depth'])}), recovered {dd.get('recovery') or 'not yet'}"] for dd in ts["drawdowns"][:3]]},
        ],
        "series": [{"title": "Equity (walk-forward, start = 1)", "lines": lines},
                   {"title": "Rolling 1-year Sharpe, equal weight", "lines": [{"name": "equal weight", "points": ts["rollingSharpe"]}]}],
        "raw": {"from": cmp_["from"], "to": cmp_["to"], "assets": cmp_["assets"]},
    }


# --------------------------------------------------------------------------- ch. 9 volatility
def _order(sel: dict) -> str | None:
    b = sel.get("best") or {}
    return f"({b.get('p', 0)},{b.get('d', 0)},{b.get('q', 0)})" if b else None


def run_volatility(market: str, p: dict, study: MLStudy) -> dict:
    universe, bench = load_universe(market)
    sessions = int(p.get("sessions") or 1000)
    wanted = [x.strip().upper() for x in str(p.get("symbols") or "").split(",") if x.strip()]
    series: list[Series] = []
    if wanted:
        by_sym = {s.symbol: s for s in universe}
        for w in wanted:
            if w in by_sym:
                series.append(by_sym[w])
            elif bench is not None and bench.symbol == w:
                series.append(bench)
    else:
        series = ([bench] if bench is not None else []) + _liquid(universe, 8, 400)
    if not series:
        raise ValueError("No matching symbols with stored history.")
    rows, fc_lines, vol_rows = [], [], []
    for k, s in enumerate(series):
        _progress(study, f"fitting {s.symbol}", k, len(series))
        c = s.c[-sessions - 1:]
        r = [c[i] / c[i - 1] - 1 for i in range(1, len(c))]
        g = TS.garch11_fit(r)
        lb = TS.ljung_box(r, 10)
        lb2 = TS.ljung_box([x * x for x in r], 10)
        sel = TS.arima_select(r, 2, 0, 2)
        ev = TS.realised_vol_forecast_eval(r, window=250) if len(r) >= 320 else {"error": "short"}
        ann = math.sqrt(252)
        if "error" in g:
            rows.append([s.symbol, None, None, None, None, None, None, _r(lb.get("pValue"), 3), _r(lb2.get("pValue"), 3), _order(sel), g["error"]])
            continue
        fc = TS.garch_forecast(g, 10)
        rows.append([s.symbol, _r(g["alpha"], 3), _r(g["beta"], 3), _r(g["persistence"], 3), _r(g["unconditionalVol"] * ann, 3), _r(g["lastSigma"] * ann, 3), _r(fc[-1] * ann, 3),
                     _r(lb.get("pValue"), 3), _r(lb2.get("pValue"), 3), _order(sel), _r(g.get("halfLifeDays"), 1)])
        if "error" not in ev:
            vol_rows.append([s.symbol] + [_r(ev[m]["mae"], 5) for m in ("garch", "ewma", "roll20")] + [_r(ev[m]["qlike"], 4) for m in ("garch", "ewma", "roll20")])
        if k < 4:
            sig = g["sigma"][-120:]
            fc_lines.append({"name": s.symbol, "points": [[s.dates[len(s) - len(sig) + i].isoformat(), _r(v * ann, 4)] for i, v in enumerate(sig)]})
    headline = (f"GARCH(1,1) persistence α+β is {statistics.median([r[3] for r in rows if r[3] is not None]):.3f} at the median across {len(rows)} series; "
                f"squared-return Ljung-Box rejects no-ARCH (p < 0.05) for {sum(1 for r in rows if (r[8] or 1) < 0.05)} of them.") if any(r[3] is not None for r in rows) else "GARCH did not converge."
    return {
        "headline": headline,
        "notes": [
            "Jansen ch. 9: returns are close to white noise (Ljung-Box on returns rarely rejects), but squared returns are strongly autocorrelated: volatility clusters, "
            "which GARCH captures. Persistence near 1 means shocks to volatility decay slowly.",
            "Forecast scoring: each model forecasts next-session variance from a 250-session window; MAE and QLIKE compare the forecast with the realised squared "
            "return. Lower is better; QLIKE is the robust loss for variance forecasts (Patton 2011).",
            "ARIMA orders are chosen by BIC among p ≤ 2, q ≤ 2 on returns; an order of (0,0,0) means no linear predictability was found, the usual result.",
        ],
        "tables": [
            {"title": "GARCH(1,1), Ljung-Box and ARIMA", "columns": ["Symbol", "α", "β", "α+β", "Uncond. vol (ann.)", "Current σ (ann.)", "10-day σ fcst (ann.)", "LB p (returns)", "LB p (r²)", "ARIMA (p,d,q)", "Vol half-life (days)"], "rows": rows},
            {"title": "Out-of-sample variance forecast loss (lower is better)", "columns": ["Symbol", "MAE GARCH", "MAE EWMA", "MAE roll-20", "QLIKE GARCH", "QLIKE EWMA", "QLIKE roll-20"], "rows": vol_rows},
        ],
        "series": [{"title": "Conditional volatility (annualised), last 120 sessions", "lines": fc_lines}] if fc_lines else [],
        "raw": {"sessions": sessions},
    }


# --------------------------------------------------------------------------- ch. 13 risk factors
def run_risk_factors(market: str, p: dict, study: MLStudy) -> dict:
    universe, bench = load_universe(market)
    n_stocks, sessions = int(p.get("n_stocks") or 60), int(p.get("sessions") or 504)
    if bench is None or len(bench) < sessions + 5:
        raise ValueError(f"Need a benchmark with {sessions}+ sessions.")
    dates = bench.dates[-sessions:]
    stocks, R = _aligned_returns(_liquid(universe, n_stocks, sessions), dates)
    if len(stocks) < 8:
        raise ValueError("Fewer than 8 liquid stocks cover the window.")
    _progress(study, "PCA")
    X = [[R[i][t] for i in range(len(R))] for t in range(len(dates))]
    pca = U.pca(X, n_components=min(10, len(stocks)))
    ep = U.eigenportfolios(R, 3)
    syms = [s.symbol for s in stocks]
    sectors = {s.symbol: s.sector for s in stocks}
    _progress(study, "clustering")
    load = [[pca["components"][j][i] for j in range(min(3, len(pca["components"])))] for i in range(len(stocks))]
    best_k, best_sil, best_km = None, -1, None
    for k in (2, 3, 4, 5, 6):
        if k >= len(stocks):
            break
        km = U.kmeans(load, k, seed=0)
        if km["silhouette"] is not None and km["silhouette"] > best_sil:
            best_k, best_sil, best_km = k, km["silhouette"], km
    clusters = []
    if best_km:
        for j in range(best_k):
            members = [syms[i] for i in range(len(syms)) if best_km["labels"][i] == j]
            secs = {}
            for mbr in members:
                secs[sectors[mbr]] = secs.get(sectors[mbr], 0) + 1
            top_sec = sorted(secs.items(), key=lambda kv: -kv[1])[:3]
            clusters.append([j + 1, len(members), ", ".join(f"{a} ({b})" for a, b in top_sec), ", ".join(members[:12]) + (" …" if len(members) > 12 else "")])
    corr = LA.correlation_matrix(R)
    cov = LA.covariance_matrix(R)
    h = U.hrp(cov, corr)
    _progress(study, "summarising")
    ev_rows = [[f"PC{j + 1}", _r(v, 4), _r(pca["cumulative"][j], 4)] for j, v in enumerate(pca["explainedVarianceRatio"])]
    port_rows = []
    for j, port in enumerate(ep["portfolios"]):
        w = port["weights"]
        top = sorted(zip(syms, w), key=lambda x: -abs(x[1]))[:6]
        port_rows.append([f"EP{j + 1}", _r(port["explained"], 4), ", ".join(f"{s} {x:+.2f}" for s, x in top)])
    hrp_rows = sorted(zip(syms, h["weights"]), key=lambda x: -x[1])
    return {
        "headline": f"The first principal component explains {pca['explainedVarianceRatio'][0]:.0%} of the variance of {len(stocks)} stocks over {len(dates)} sessions "
                    f"(the market factor); {sum(1 for c in pca['cumulative'] if c < 0.8) + 1} components reach 80%. k-means finds {best_k or '—'} clusters of factor loadings "
                    f"(silhouette {best_sil:.2f}).",
        "notes": [
            "Jansen ch. 13: PCA on returns gives data-driven risk factors; the first eigenportfolio is close to equal weight (the market), the next ones are long-short "
            "sector or style tilts. Loadings are on standardised returns.",
            "k is chosen by the best silhouette score over 2–6; clusters of PCA loadings often line up with sectors — the table shows the sector mix of each.",
            "Hierarchical risk parity (López de Prado) allocates by recursive bisection of the clustering tree with inverse-variance weights inside each branch; "
            "it needs no return forecast and no matrix inversion.",
        ],
        "tables": [
            {"title": "Explained variance by component", "columns": ["Component", "Share", "Cumulative"], "rows": ev_rows},
            {"title": "Eigenportfolios (largest weights)", "columns": ["Portfolio", "Variance share", "Top weights"], "rows": port_rows},
            {"title": f"k-means clusters of PC1–3 loadings (k = {best_k})", "columns": ["Cluster", "Members", "Main sectors", "Symbols"], "rows": clusters},
            {"title": "Hierarchical risk parity weights", "columns": ["Symbol", "Weight"], "rows": [[s, _r(w, 4)] for s, w in hrp_rows]},
        ],
        "series": [{"title": "Cumulative explained variance", "lines": [{"name": "cumulative", "points": [[f"PC{j + 1}", _r(c, 4)] for j, c in enumerate(pca["cumulative"])]}]}],
        "raw": {"order": [syms[i] for i in h["order"]], "stocks": len(stocks)},
    }


# --------------------------------------------------------------------------- ch. 9–10 pairs
def run_pairs_kalman(market: str, p: dict, study: MLStudy) -> dict:
    universe, bench = load_universe(market)
    sessions, max_pairs = int(p.get("sessions") or 756), int(p.get("max_pairs") or 12)
    symbol = str(p.get("symbol") or "").strip().upper()
    if bench is None:
        raise ValueError("No benchmark calendar.")
    start = bench.dates[-sessions] if len(bench) > sessions else bench.dates[0]
    by_sector: dict[str, list[Series]] = {}
    for s in universe:
        if s.status == "ACTIVE" and len(s) >= 300:
            by_sector.setdefault(s.sector or "Other", []).append(s)
    pairs, logs = [], {}
    targets: list[tuple[Series, list[Series]]] = []
    if symbol:
        by_sym = {s.symbol: s for s in universe}
        if symbol not in by_sym:
            raise ValueError(f"{symbol} has no stored history.")
        t = by_sym[symbol]
        targets = [(t, [u for u in by_sector.get(t.sector or "Other", []) if u.symbol != symbol])]
    else:
        for sector, members in sorted(by_sector.items(), key=lambda kv: -len(kv[1])):
            if sector in ("Other", "") or len(members) < 2 or len(members) > 40:
                continue
            for t in members[:8]:
                targets.append((t, members))
    seen = set()
    for k, (t, peers) in enumerate(targets):
        if len(pairs) >= max_pairs:
            break
        _progress(study, f"screening {t.symbol}", k, len(targets))
        best = S.best_partner(t, peers, start, None, logs)
        if not best:
            continue
        key = tuple(sorted([t.symbol, best["symbol"]]))
        if key in seen:
            continue
        seen.add(key)
        partner = next(u for u in peers if u.symbol == best["symbol"])
        ds, ly, lx = S.aligned(t.dates, [math.log(c) for c in t.c], partner.dates, [math.log(c) for c in partner.c], start, None)
        jo = TS.johansen([[a, b] for a, b in zip(ly, lx)], 1)
        kf = BY.kalman_regression(ly, lx)
        kb = BY.kalman_pairs_backtest(ly, lx, entry=1.0, exit_=0.0, cost=0.0005)
        pairs.append({"target": t.symbol, "partner": partner.symbol, "sector": t.sector, "eg": best, "johansen": jo, "kalmanBeta": kf["beta"][-1], "olsBeta": best["beta"],
                      "betaDrift": (max(kf["beta"][-250:]) - min(kf["beta"][-250:])) if len(kf["beta"]) >= 50 else None, "backtest": kb, "n": len(ds),
                      "spread": [[d.isoformat(), _r(z, 3)] for d, z in zip(ds, kf["z"])][-250:]})
    rows = [[pr["target"], pr["partner"], pr["sector"], _r(pr["eg"]["tstat"], 2), _r(pr["eg"]["halfLife"], 1), (pr["johansen"].get("rank") if "error" not in pr["johansen"] else None),
             _r(pr["olsBeta"], 3), _r(pr["kalmanBeta"], 3), _r(pr["betaDrift"], 3), _r(pr["backtest"].get("sharpe"), 2), pr["backtest"].get("trades"), _r(pr["backtest"].get("total"), 4), _r(pr["backtest"].get("lastZ"), 2)]
            for pr in pairs]
    rows.sort(key=lambda r: r[3] or 0)
    lines = [{"name": f"{pr['target']}/{pr['partner']}", "points": pr["spread"]} for pr in pairs[:4]]
    return {
        "headline": (f"{len(pairs)} cointegrated pair(s) found (Engle-Granger 5%, half-life 2–120 sessions) from {len(targets)} targets since {start}; "
                     f"Johansen confirms rank ≥ 1 for {sum(1 for r in rows if (r[5] or 0) >= 1)}; the Kalman-spread rule had a positive Sharpe for {sum(1 for r in rows if (r[9] or 0) > 0)}.")
        if pairs else f"No cointegrated pair passed the screen among {len(targets)} targets since {start}.",
        "notes": [
            "Jansen ch. 9: Engle-Granger tests the OLS spread for a unit root; Johansen tests the system directly and does not need to choose which leg is the dependent one. "
            "Both are in-sample on the window shown.",
            "Ch. 10: the Kalman filter treats the hedge ratio as a random walk, so it adapts when the relationship drifts; 'β drift' is the range of the Kalman hedge "
            "ratio over the last 250 sessions — a large drift undermines a static pair.",
            "The pairs backtest trades both legs of the Kalman spread when its standardised innovation crosses ±1 and exits at 0, charging 5 bps per leg and no slippage; "
            "it is a research figure, not a strategy. The Quant Lab's `pair_rev` family trades the long leg only with full costs.",
        ],
        "tables": [{"title": "Cointegrated pairs", "columns": ["Target", "Partner", "Sector", "EG t-stat", "Half-life", "Johansen rank", "OLS β", "Kalman β", "β drift (250d)", "Kalman-spread Sharpe", "Trades", "Total P&L", "Last z"], "rows": rows}],
        "series": [{"title": "Kalman spread innovation (z), last 250 sessions", "lines": lines}] if lines else [],
        "raw": {"targets": len(targets), "from": start.isoformat()},
    }


# --------------------------------------------------------------------------- ch. 10 Bayes
def run_bayes(market: str, p: dict, study: MLStudy) -> dict:
    exps = list(Experiment.objects.filter(market=market, status=Experiment.Status.VALIDATED).order_by("-score")[:12])
    _, bench = load_universe(market)
    rows, posts = [], {}
    for e in exps:
        hr = e.metrics.get("holdoutRets") or []
        if len(hr) < 30:
            continue
        rets = [r for _, r in hr]
        bs = BY.bayesian_sharpe(rets, draws=1500, seed=e.pk)
        ho = e.metrics.get("holdout", {})
        ntr = int(ho.get("trades") or 0)
        bb = BY.beta_binomial(int(round((ho.get("winRate") or 0) * ntr)), ntr) if ntr else None
        label = f"#{e.trial_number} {e.description.get('familyLabel', e.family)}"
        posts[label] = rets
        rows.append([label, len(rets), _r(bs.get("pointEstimate"), 2), _r(bs.get("mean"), 2), f"{_r(bs['ci95'][0], 2)} … {_r(bs['ci95'][1], 2)}" if bs.get("ci95") else None, _r(bs.get("probPositive"), 3),
                     _r(bb["mean"], 3) if bb else None, f"{_r(bb['ci95'][0], 3)} … {_r(bb['ci95'][1], 3)}" if bb else None, _r(bb["probAbove50"], 3) if bb else None])
    bench_rows = []
    if bench is not None and len(bench) > 300:
        br = [bench.c[i] / bench.c[i - 1] - 1 for i in range(len(bench) - 504, len(bench)) if i > 0]
        bs = BY.bayesian_sharpe(br, draws=1500)
        bench_rows.append([f"{bench.symbol} buy-and-hold (last {len(br)} sessions)", len(br), _r(bs.get("pointEstimate"), 2), _r(bs.get("mean"), 2),
                           f"{_r(bs['ci95'][0], 2)} … {_r(bs['ci95'][1], 2)}", _r(bs.get("probPositive"), 3), None, None, None])
    cmp_rows = []
    labels = list(posts)
    for i in range(min(4, len(labels))):
        for j in range(i + 1, min(4, len(labels))):
            c = BY.compare_sharpe(posts[labels[i]], posts[labels[j]], draws=1500)
            cmp_rows.append([labels[i], labels[j], _r(c.get("probAGreater"), 3), _r(c.get("diffMean"), 2), f"{_r(c['diffCI95'][0], 2)} … {_r(c['diffCI95'][1], 2)}" if c.get("diffCI95") else None])
    outcomes = list(SessionForecast.objects.filter(market=market, resolved_at__isnull=False).order_by("as_of", "symbol").values_list("as_of", "correct"))
    fc_line = []
    if outcomes:
        by_day: dict = {}
        for d, ok in outcomes:
            by_day.setdefault(d, []).append(1 if ok else 0)
        seq, days = [], []
        for d in sorted(by_day):
            seq.extend(by_day[d])
            days.append((d, len(seq)))
        post = BY.rolling_beta_posterior(seq, forget=0.995)
        fc_line = [{"name": "posterior mean hit rate", "points": [[d.isoformat(), _r(post[n - 1]["mean"], 4)] for d, n in days]},
                   {"name": "95% low", "points": [[d.isoformat(), _r(post[n - 1]["ci95"][0], 4)] for d, n in days]},
                   {"name": "95% high", "points": [[d.isoformat(), _r(post[n - 1]["ci95"][1], 4)] for d, n in days]}]
    headline = (f"{len(rows)} validated strategies with stored holdout returns; P(Sharpe > 0) ranges {min(r[5] for r in rows):.2f}–{max(r[5] for r in rows):.2f}. "
                if rows else "No validated strategy has stored holdout returns yet. ") + \
               (f"Next-session forecast record: {len(outcomes)} scored calls, posterior hit rate {fc_line[0]['points'][-1][1]:.1%} "
                f"(95% {fc_line[1]['points'][-1][1]:.1%}–{fc_line[2]['points'][-1][1]:.1%})." if fc_line else "No scored next-session forecasts yet.")
    return {
        "headline": headline,
        "notes": [
            "Jansen ch. 10: a Bayesian Sharpe ratio is a distribution, not a point. With a normal-inverse-χ² prior and a few hundred daily returns the 95% interval is "
            "typically ±1 wide, which is why a single backtest Sharpe of 1 is weak evidence.",
            "P(A > B) compares two strategies' posterior Sharpe draws; values near 0.5 mean the data cannot tell them apart.",
            "The forecast-record posterior is a Beta-Binomial with exponential forgetting (0.995 per call), so it tracks whether recent accuracy has changed.",
        ],
        "tables": [
            {"title": "Posterior Sharpe (annualised) and win rate, holdout", "columns": ["Strategy", "Days", "Sharpe (point)", "Sharpe (posterior mean)", "95% interval", "P(Sharpe>0)", "Win rate (posterior)", "Win 95%", "P(win>50%)"], "rows": rows + bench_rows},
            {"title": "Pairwise comparison of the top strategies", "columns": ["A", "B", "P(SR_A > SR_B)", "Mean difference", "95% interval"], "rows": cmp_rows},
        ],
        "series": [{"title": "Next-session forecast hit rate, forgetting posterior", "lines": fc_line}] if fc_line else [],
        "raw": {"strategies": len(rows), "scoredForecasts": len(outcomes)},
    }


# --------------------------------------------------------------------------- ch. 14–16 text
def run_text(market: str, p: dict, study: MLStudy) -> dict:
    days = int(p.get("days") or 365)
    since = timezone.now() - timedelta(days=days)
    items = list(NewsItem.objects.filter(market=market, published_at__gte=since).order_by("published_at").values_list("headline", "sentiment", "symbols", "published_at", "category"))
    if len(items) < 60:
        raise ValueError(f"Only {len(items)} headlines stored in the last {days} days; need 60+.")
    _progress(study, "tokenising", 0, len(items))
    docs = [TX.tokenize(h) for h, *_ in items]
    labels = [s or "neutral" for _, s, *_ in items]
    vocab = TX.Vocabulary(docs, min_df=2, max_terms=4000)
    bow = TX.bag_of_words(docs, vocab)
    cut = int(len(items) * 0.8)
    _progress(study, "naive Bayes")
    nb = TX.MultinomialNB(alpha=0.5).fit(bow[:cut], labels[:cut], len(vocab))
    pred = nb.predict(bow[cut:])
    acc = sum(1 for a, b in zip(pred, labels[cut:]) if a == b) / max(1, len(pred))
    majority = max(set(labels[:cut]), key=labels[:cut].count)
    base = sum(1 for b in labels[cut:] if b == majority) / max(1, len(pred))
    conf: dict = {}
    for a, b in zip(labels[cut:], pred):
        conf[(a, b)] = conf.get((a, b), 0) + 1
    classes = sorted(set(labels))
    conf_rows = [[a] + [conf.get((a, b), 0) for b in classes] for a in classes]
    lex_agree = sum(1 for (h, s, *_), in zip(items[cut:]) if TX.lexicon_sentiment(h)["label"] == (s or "neutral")) / max(1, len(items) - cut)
    top_terms = {c: ", ".join(nb.top_terms(vocab, c, 10)) for c in classes if c in nb.classes}
    _progress(study, "topics")
    tf = TX.tfidf(docs, vocab)
    k_topics = max(1, min(5, len(vocab) - 1, len(docs) - 1))
    ls = TX.lsi(tf, len(vocab), k=k_topics, iters=20)
    lsi_rows = [[f"LSI {i + 1}", ", ".join(t)] for i, t in enumerate(TX.topic_terms(ls["components"], vocab, 8))]
    ids = [[vocab.index[t] for t in d if t in vocab.index] for d in docs]
    ld = TX.lda([d for d in ids if d], len(vocab), k=max(1, min(6, len(vocab) - 1)), iters=80, seed=0)
    coh = TX.lda_coherence(ld["phi"], [d for d in ids if d])
    lda_rows = [[f"Topic {i + 1}", ", ".join(t), _r(coh[i], 3)] for i, t in enumerate(TX.topic_terms(ld["phi"], vocab, 8))]
    _progress(study, "embeddings")
    w2v = TX.Word2Vec(dim=16, window=3, epochs=3, min_count=3, seed=0).fit(docs)
    probes = [w for w in ("profit", "loss", "rbi", "nifty", "rally", "fall", "results", "order", "stake", "bank") if w in w2v.vocab]
    w2v_rows = [[w, ", ".join(f"{t} ({sim:.2f})" for t, sim in w2v.most_similar(w, 6))] for w in probes[:8]]
    # per-symbol sentiment index over the last 30 days
    recent = timezone.now() - timedelta(days=30)
    by_sym: dict[str, list[float]] = {}
    for h, s, syms, pub, _cat in items:
        if pub >= recent and syms:
            sc = TX.lexicon_sentiment(h)["score"]
            for sym in syms:
                by_sym.setdefault(sym, []).append(sc)
    sym_rows = sorted(([sym, len(v), _r(LA.mean(v), 3)] for sym, v in by_sym.items() if len(v) >= 5), key=lambda r: -r[2])
    return {
        "headline": f"{len(items)} headlines ({days} days), vocabulary {len(vocab)} terms. Naive Bayes agrees with the stored (rule-based) sentiment on {acc:.0%} of the last 20% "
                    f"of headlines (majority class {base:.0%}); the lexicon agrees on {lex_agree:.0%}. {len(sym_rows)} stocks have 5+ tagged headlines in the last 30 days.",
        "notes": [
            "Jansen ch. 14: the labels here are the ingest tagger's own rules, so the classifier measures agreement with those rules, not with the market. The honest "
            "test of news as a signal is the next-session forecast's news flag and its scored record.",
            "Ch. 15: LSI components are singular vectors of the TF-IDF matrix; LDA topics are word distributions fitted by collapsed Gibbs sampling. Coherence is the "
            "mean pairwise co-occurrence (UMass) of each topic's top words; higher is more interpretable.",
            "Ch. 16: word2vec (skip-gram, negative sampling) trained on headlines alone is a toy: the corpus is far too small for stable embeddings, and neighbours "
            "change between runs. Shown to make the method concrete, not as a signal.",
            "Only headlines are stored (article text belongs to publishers), which caps what any text model can learn here.",
        ],
        "tables": [
            {"title": "Naive Bayes confusion (rows = stored label, columns = predicted)", "columns": ["Label"] + classes, "rows": conf_rows},
            {"title": "Most indicative terms per class", "columns": ["Class", "Terms"], "rows": [[c, t] for c, t in top_terms.items()]},
            {"title": "LSI components", "columns": ["Component", "Top terms"], "rows": lsi_rows},
            {"title": "LDA topics", "columns": ["Topic", "Top terms", "Coherence"], "rows": lda_rows},
            {"title": "word2vec neighbours", "columns": ["Word", "Nearest"], "rows": w2v_rows},
            {"title": "Lexicon sentiment index by stock, last 30 days (≥ 5 headlines)", "columns": ["Symbol", "Headlines", "Mean score (−1…1)"], "rows": sym_rows[:30]},
        ],
        "series": [],
        "raw": {"headlines": len(items), "vocab": len(vocab), "nbAccuracy": acc, "majority": base, "perplexity": ld.get("perplexity")},
    }


# --------------------------------------------------------------------------- ch. 17–20 deep learning
def run_deep(market: str, p: dict, study: MLStudy) -> dict:
    universe, bench = load_universe(market)
    s = _symbol_series(market, p.get("symbol"), bench, universe)
    sessions = int(p.get("sessions") or 1000)
    tbl = FC.build(s, bench if s is not bench else None)
    rows_idx = [i for i in range(max(tbl.first, len(s) - sessions), len(s) - 1) if tbl.X[i] is not None and tbl.yc[i] is not None]
    if len(rows_idx) < 300:
        raise ValueError(f"{s.symbol}: only {len(rows_idx)} usable rows; need 300+.")
    X = [tbl.X[i] for i in rows_idx]
    y = [1.0 if tbl.yc[i] > 0 else 0.0 for i in rows_idx]
    cut = int(len(X) * 0.7)
    Xtr, ytr, Xte, yte = X[:cut], y[:cut], X[cut + 1:], y[cut + 1:]  # one-session embargo
    Z, mu, sd = LA.zscore_rows(Xtr)
    Zte = [[(v - m) / s_ for v, m, s_ in zip(x, mu, sd)] for x in Xte]
    base = max(sum(yte), len(yte) - sum(yte)) / len(yte)
    results = []
    _progress(study, "logistic")
    lg = LIN.logistic(Z, [int(v) for v in ytr], l2=1.0)
    pl = lg.predict_proba(Zte)
    results.append(["Logistic regression (ch. 7)", _r(LIN.auc(pl, [int(v) for v in yte]), 3), _r(sum(1 for a, b in zip(pl, yte) if (a >= 0.5) == (b > 0)) / len(yte), 3), len(Xtr[0]) + 1, None])
    _progress(study, "MLP")
    t0 = time.perf_counter()
    mlp = DL.MLP([len(Z[0]), 16, 8, 1], task="clf", lr=2e-3, epochs=40, batch=32, l2=1e-3, seed=0, early_stopping=6, dropout=0.1).fit(Z, ytr)
    pm = mlp.predict(Zte)
    results.append(["Feed-forward network 16-8 (ch. 17)", _r(LIN.auc(pm, [int(v) for v in yte]), 3), _r(sum(1 for a, b in zip(pm, yte) if (a >= 0.5) == (b > 0)) / len(yte), 3), mlp.n_params, f"{time.perf_counter() - t0:.1f}s, best epoch {mlp.best_epoch}"])
    # windows of (return, range, volume ratio) for CNN / LSTM
    keys = FC.FEATURE_KEYS
    pick = [keys.index(k) for k in ("r1", "range", "volumeRatio", "closeLoc", "gap") if k in keys]
    W = 20
    win_idx = [i for i in rows_idx if i - W + 1 >= rows_idx[0]]
    zrows = {i: [(tbl.X[i][j] - mu[j]) / sd[j] for j in pick] for i in rows_idx}
    windows = [[zrows[k] for k in range(i - W + 1, i + 1)] for i in win_idx]
    yw = [1.0 if tbl.yc[i] > 0 else 0.0 for i in win_idx]
    cutw = int(len(windows) * 0.7)
    _progress(study, "CNN")
    t0 = time.perf_counter()
    cnn = DL.CNN1D(W, len(pick), filters=6, kernel=3, task="clf", lr=2e-3, epochs=20, seed=0).fit(windows[:cutw], yw[:cutw])
    pc = cnn.predict(windows[cutw + 1:])
    results.append(["1-D CNN, 6 filters (ch. 18)", _r(LIN.auc(pc, [int(v) for v in yw[cutw + 1:]]), 3), _r(sum(1 for a, b in zip(pc, yw[cutw + 1:]) if (a >= 0.5) == (b > 0)) / len(pc), 3), cnn.n_params, f"{time.perf_counter() - t0:.1f}s"])
    _progress(study, "LSTM")
    t0 = time.perf_counter()
    lstm = DL.LSTM(len(pick), hidden=6, task="clf", lr=2e-3, epochs=12, seed=0).fit(windows[:cutw], yw[:cutw])
    pls = lstm.predict(windows[cutw + 1:])
    results.append(["LSTM, 6 units (ch. 19)", _r(LIN.auc(pls, [int(v) for v in yw[cutw + 1:]]), 3), _r(sum(1 for a, b in zip(pls, yw[cutw + 1:]) if (a >= 0.5) == (b > 0)) / len(pls), 3), lstm.n_params, f"{time.perf_counter() - t0:.1f}s"])
    _progress(study, "autoencoder")
    ae = DL.Autoencoder(len(Z[0]), code=3, hidden=12, epochs=30, seed=0).fit(Z)
    rec = ae.reconstruct(Zte)
    mse_ae = LA.mean([LA.mean([(a - b) ** 2 for a, b in zip(r_, z_)]) for r_, z_ in zip(rec, Zte)])
    pca = U.pca(Z, 3, standardize=False)
    mse_pca = 1 - pca["cumulative"][2] if len(pca["cumulative"]) >= 3 else None
    # conditional autoencoder on the universe (ch. 20): monthly periods, 5 ranked characteristics, 3 factor portfolios
    cae_rows = []
    try:
        stocks = _liquid(universe, 40, 760)
        if bench is not None and len(stocks) >= 20:
            _progress(study, "conditional autoencoder")
            panel = WF.Panel(stocks, bench, 21, keys=["mom_12m_skip", "mom_1m", "vol_60", "size_tv", "bb_pctb"])
            periods = []
            for d in bench.dates[-760:-22:21]:
                cs = panel.cross_section(d)
                if len(cs) < 15:
                    continue
                chars = [WF.cs_rank([x[j] for _, x, _ in cs]) for j in range(5)]
                C = [[chars[j][i] for j in range(5)] for i in range(len(cs))]
                rets = [v for _, _, v in cs]
                ports = [LA.mean([r_ for r_, c_ in zip(rets, chars[j]) if c_ > 0.2]) - LA.mean([r_ for r_, c_ in zip(rets, chars[j]) if c_ < -0.2]) for j in range(3)]
                periods.append({"chars": C, "rets": rets, "ports": ports})
            if len(periods) >= 12:
                tr_p, te_p = periods[: int(len(periods) * 0.7)], periods[int(len(periods) * 0.7):]
                cae = DL.ConditionalAutoencoder(5, 3, factors=2, hidden=6, epochs=40, seed=0).fit(tr_p)
                sse = tot = 0.0
                for per in te_p:
                    pr = cae.predict(per["chars"], per["ports"])
                    m_ = LA.mean(per["rets"])
                    sse += sum((a - b) ** 2 for a, b in zip(pr, per["rets"]))
                    tot += sum((a - m_) ** 2 for a in per["rets"])
                cae_rows.append(["Conditional autoencoder, 2 factors (ch. 20)", len(tr_p), len(te_p), _r(1 - sse / tot if tot else None, 3)])
    except Exception as exc:  # the CAE is an add-on; its failure must not lose the rest
        cae_rows.append(["Conditional autoencoder", None, None, f"not run: {exc}"])
    return {
        "headline": f"{s.symbol}, {len(Xte)} test sessions: base rate {base:.1%}. " + "; ".join(f"{r[0].split(' (')[0]} AUC {r[1]} / hit {r[2]}" for r in results) + ".",
        "notes": [
            "Jansen ch. 17–19: with a few hundred test sessions, a hit rate within ±4 points of the base rate is noise; expect AUCs near 0.5 for next-session direction. "
            "The networks are deliberately tiny and trained for a few epochs in pure Python, so this shows the method, not its ceiling.",
            "Train = first 70% of sessions, test = last 30% with a one-session embargo; features standardised on the training part only.",
            f"Autoencoder (ch. 20): 3-dimensional code reconstructs the {len(Z[0])} standardised features with test MSE {mse_ae:.3f} per feature, against {mse_pca:.3f} "
            f"unexplained by a 3-component PCA." if mse_pca is not None else "",
            "Conditional autoencoder (Gu, Kelly & Xiu; ch. 20): factor loadings are a function of stock characteristics and factors are linear in characteristic-sorted "
            "portfolios; the out-of-sample R² of monthly stock returns is reported (it is normally close to zero, and often negative, for returns).",
        ],
        "tables": [
            {"title": "Next-session direction, out of sample", "columns": ["Model", "AUC", "Hit rate", "Parameters", "Fit"], "rows": results},
            {"title": "Asset-pricing model on the universe", "columns": ["Model", "Train months", "Test months", "OOS R²"], "rows": cae_rows},
        ],
        "series": [{"title": "Training loss by epoch", "lines": [{"name": "MLP", "points": [[str(i + 1), _r(v, 4)] for i, v in enumerate(mlp.history["train"])]},
                                                                  {"name": "LSTM", "points": [[str(i + 1), _r(v, 4)] for i, v in enumerate(lstm.history["train"])]},
                                                                  {"name": "CNN", "points": [[str(i + 1), _r(v, 4)] for i, v in enumerate(cnn.history["train"])]}]}],
        "raw": {"symbol": s.symbol, "train": len(Xtr), "test": len(Xte), "baseRate": base},
    }


# --------------------------------------------------------------------------- ch. 21 synthetic
def run_synthetic(market: str, p: dict, study: MLStudy) -> dict:
    universe, bench = load_universe(market)
    s = _symbol_series(market, p.get("symbol"), bench, universe)
    W = int(p.get("window") or 20)
    c = s.c[-1300:]
    r = [c[i] / c[i - 1] - 1 for i in range(1, len(c))]
    real = [r[i:i + W] for i in range(0, len(r) - W + 1, 2)]
    sd = LA.std(r) or 1e-4
    scaled = [[x / sd for x in w] for w in real]
    _progress(study, "training GAN", 0, 1)
    t0 = time.perf_counter()
    gan = DL.GAN(window=W, noise=8, hidden=16, lr=1e-3, epochs=150, batch=32, seed=0).fit(scaled)
    samples = [[x * sd for x in w] for w in gan.sample(300)]
    boot = DL.block_bootstrap(r, W, 300, block=10, seed=0)
    stats = {"real": DL.window_statistics(real), "gan": DL.window_statistics(samples), "bootstrap": DL.window_statistics(boot)}
    keys = ["mean", "std", "skew", "kurtosis", "autocorr1", "absAutocorr1"]
    rows = [[k, _r(stats["real"].get(k), 5), _r(stats["gan"].get(k), 5), _r(stats["bootstrap"].get(k), 5)] for k in keys]
    hist = gan.history  # {"d": [...], "g": [...]} per epoch
    return {
        "headline": f"{s.symbol}: GAN trained on {len(real)} windows of {W} returns in {time.perf_counter() - t0:.0f}s. Std real {stats['real']['std']:.4f} vs GAN {stats['gan']['std']:.4f} vs bootstrap "
                    f"{stats['bootstrap']['std']:.4f}; kurtosis real {stats['real']['kurtosis']:.2f} vs GAN {stats['gan']['kurtosis']:.2f}.",
        "notes": [
            "Jansen ch. 21: a GAN learns to produce windows the discriminator cannot tell from real ones. Here both networks are small MLPs trained for 150 epochs; "
            "the samples capture scale but, like most small GANs, usually under-produce fat tails and volatility clustering (see kurtosis and |r| autocorrelation).",
            "Block bootstrap resamples real 10-session blocks and keeps the local dependence; it is the cheap baseline synthetic data should beat before it is used for anything.",
            "Synthetic series are for stress-testing strategies on more paths than history offers; they do not contain information about the future.",
        ],
        "tables": [{"title": "Window statistics", "columns": ["Statistic", "Real", "GAN", "Block bootstrap"], "rows": rows}],
        "series": ([{"title": "GAN losses", "lines": [{"name": "discriminator", "points": [[str(i + 1), _r(v, 4)] for i, v in enumerate(hist["d"])]},
                                                     {"name": "generator", "points": [[str(i + 1), _r(v, 4)] for i, v in enumerate(hist["g"])]}]}] if hist.get("d") else [])
                  + [{"title": "Three sample paths (cumulative return)", "lines": [{"name": f"GAN {k + 1}", "points": [[str(i), _r(math.prod(1 + x for x in w[:i + 1]) - 1, 4)] for i in range(W)]} for k, w in enumerate(samples[:3])]
                                                                                 + [{"name": "real 1", "points": [[str(i), _r(math.prod(1 + x for x in real[-1][:i + 1]) - 1, 4)] for i in range(W)]}]}],
        "raw": {"symbol": s.symbol, "windows": len(real), "window": W},
    }


# --------------------------------------------------------------------------- ch. 22 RL
def run_rl(market: str, p: dict, study: MLStudy) -> dict:
    universe, bench = load_universe(market)
    s = _symbol_series(market, p.get("symbol"), bench, universe)
    episodes = max(3, min(200, int(p.get("episodes") or 30)))
    costs = CostModel.from_config(default_charge_config(market))
    cost = costs.buy + costs.sell
    c, dates = s.c[-1500:], s.dates[-1500:]
    _progress(study, "Q-learning", 0, 2)
    q = RL.train_and_test(c, dates, cost=cost, episodes=episodes, agent_kind="q", seed=0)
    _progress(study, "double DQN", 1, 2)
    dq = RL.train_and_test(c, dates, cost=cost, episodes=max(2, episodes // 10), agent_kind="dqn", seed=0)
    rows = []
    for res in (q, dq):
        rows.append([res["agent"], res["episodes"], res["testSessions"], _r(res["agentTotalReturn"]), _r(res["agentSharpe"], 2), _r(res["buyHoldTotalReturn"]), _r(res["buyHoldSharpe"], 2), _r(res["timeInMarket"], 3), res["switches"]])
    return {
        "headline": f"{s.symbol}, test {q['testFrom']} → {q['testTo']}: Q-learning {q['agentTotalReturn']:+.1%} vs buy-and-hold {q['buyHoldTotalReturn']:+.1%}; "
                    f"DQN {dq['agentTotalReturn']:+.1%}. Round-trip cost {cost:.2%} charged on every switch.",
        "notes": [
            "Jansen ch. 22: the agent chooses long or flat each session from a few discretised features; reward = position × next return − switching cost. It is "
            "trained on the first 70% of sessions and run greedily on the rest. A single out-of-sample path on one stock cannot establish an edge either way.",
            "The DQN uses a small MLP Q-network with experience replay and a target network, trained for a tenth of the tabular agent's episodes to stay within seconds.",
            "Costs make frequent switching ruinous; count the switches before reading the return.",
        ],
        "tables": [{"title": "Out-of-sample run", "columns": ["Agent", "Episodes", "Test sessions", "Agent return", "Agent Sharpe", "Buy & hold return", "Buy & hold Sharpe", "Time in market", "Switches"], "rows": rows}],
        "series": [{"title": "Test equity", "lines": [{"name": "Q-learning", "points": _tail(q["equity"])}, {"name": "DQN", "points": _tail(dq["equity"])}]},
                   {"title": "Training reward by episode", "lines": [{"name": "Q-learning", "points": [[str(i + 1), _r(v, 4)] for i, v in enumerate(q["trainCurve"])]}]}],
        "raw": {"symbol": s.symbol, "cost": cost},
    }


RUNNERS = {"factors": run_factors, "models": run_models, "portfolio": run_portfolio, "volatility": run_volatility, "risk_factors": run_risk_factors,
           "pairs_kalman": run_pairs_kalman, "bayes": run_bayes, "text": run_text, "deep": run_deep, "synthetic": run_synthetic, "rl": run_rl}


# --------------------------------------------------------------------------- runner
def execute(study: MLStudy) -> MLStudy:
    study.status, study.started_at = MLStudy.Status.RUNNING, timezone.now()
    study.save(update_fields=["status", "started_at"])
    t0 = time.perf_counter()
    try:
        fn = RUNNERS[study.kind]
        result = fn(study.market, study.params or {}, study)
        result["notes"] = [n for n in result.get("notes", []) if n]
        result["seconds"] = round(time.perf_counter() - t0, 1)
        result["chapter"] = next((c["chapter"] for c in CATALOG if c["kind"] == study.kind), "")
        study.result = result
        study.status = MLStudy.Status.DONE
    except Exception as exc:  # recorded on the study; never affects trading
        log.exception("ML study %s failed", study.pk)
        study.status = MLStudy.Status.FAILED
        study.log = f"{exc}\n\n{traceback.format_exc()[-3000:]}"
    study.finished_at = timezone.now()
    study.progress = {"stage": "done" if study.status == MLStudy.Status.DONE else "failed"}
    study.save(update_fields=["status", "finished_at", "result", "log", "progress"])
    return study


def start(market: str, kind: str, params: dict | None = None, user=None, background: bool = True) -> MLStudy:
    if kind not in RUNNERS:
        raise ValueError(f"Unknown study kind {kind!r}; one of {', '.join(KINDS)}.")
    with _lock:
        stale = timezone.now() - timedelta(hours=2)
        MLStudy.objects.filter(status=MLStudy.Status.RUNNING, started_at__lt=stale).update(status=MLStudy.Status.FAILED, log="Interrupted (server restart or timeout).", finished_at=timezone.now())
        if MLStudy.objects.filter(market=market, status__in=[MLStudy.Status.RUNNING, MLStudy.Status.QUEUED]).count() >= 2:
            raise RuntimeError("Two ML studies are already running for this market; wait for one to finish.")
        study = MLStudy.objects.create(market=market, kind=kind, params=params or {}, started_by=user)
    if not background:
        return execute(study)

    def _work():
        try:
            execute(study)
        finally:
            close_old_connections()

    threading.Thread(target=_work, name=f"mlstudy-{study.pk}", daemon=True).start()
    return study

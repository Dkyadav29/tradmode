"""Next-session forecast (Quant Lab → Next session).

After a session closes, this module answers for every stock: given today's close, what does the
next session look like? It produces, from the stock's own history and the benchmark:

  * P(next close > today's close) from several different models and their ensemble: k-nearest neighbours,
    ridge and lasso regression, logistic regression, a regime-bucket model and a small gradient-boosted
    tree classifier (the last two from Jansen, *Machine Learning for Algorithmic Trading*, ch. 7 and 12);
    `QUANT_FORECAST_MODELS` in settings selects the set
  * the expected open, the expected close (median) and an 80% range for the close
  * price levels for a one-session plan (limit entry near the expected open, a stop that only
    10% of similar sessions traded below, a target that a quarter of them traded above)
  * a walk-forward test over the last EVAL_SESSIONS sessions of this stock: how often the
    direction call was right, versus the base rate; Brier skill; range coverage; and what the
    plan rule would have earned net of charges

Everything is deterministic, pure Python and causal: a forecast for session t uses only bars up
to t, and every model in the walk-forward test is re-fitted on rows whose outcome was already
known. No value is ever promised. The measured accuracy is stored with every forecast and the
realised outcome is written next to it once the next session has closed, so the record is
auditable (see `resolve_pending`).

Honest limits: next-session returns are mostly noise. A good result here is a direction hit rate a
few points above the base rate with positive Brier skill, not 90%. Fundamentals, news and
scheduled events are shown as context and as caution flags; they do not enter the fitted models
because the daily history of news and filings is far shorter than the price history.
"""

from __future__ import annotations

import heapq
import logging
import math
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import date, timedelta
from operator import mul

from django.conf import settings
from django.db import close_old_connections, transaction
from django.utils import timezone

from apps.marketdata.adjustments import dividends_between, split_factor
from apps.marketdata.calendar import is_trading_day, next_trading_day
from apps.marketdata.fundamentals import retry_locked
from apps.marketdata.models import DailyBar, Instrument, NewsItem
from apps.trading.charges import compute_charges, default_charge_config

from . import features as F
from . import metrics as M
from .backtest import CostModel
from .data import Series, benchmark_for, freshness, last_completed_session, load_symbol
from .decision import scan_universe, tick_round
from .ml import linear as LIN
from .ml import trees as TR
from .models import ForecastRun, SessionForecast

log = logging.getLogger(__name__)
_lock = threading.Lock()

WARMUP = 210          # SMA 200 and the 52-week high need this much history
MIN_TRAIN = 250       # minimum training rows before a forecast is attempted
EVAL_SESSIONS = 120   # walk-forward window (sessions) stored with every forecast
EVAL_BLOCK = 30       # models are re-fitted once per block inside the window
KNN_K = 60
NEWS_WINDOW_DAYS = 3

# (key, label, kNN weight). Weights only shape the similarity search; the regressions are unweighted.
FEATURES: list[tuple[str, str, float]] = [
    ("r1", "1-session return", 1.0),
    ("r2", "2-session return", 0.7),
    ("r5", "5-session return", 1.0),
    ("r20", "20-session return", 1.2),
    ("r60", "60-session return", 0.7),
    ("gap", "Today's opening gap", 0.8),
    ("range", "Day range / close", 0.8),
    ("closeLoc", "Close position in the day's range", 0.8),
    ("vol20", "20-session volatility (annualised)", 1.0),
    ("volRatio", "Volatility 5d / 20d", 0.6),
    ("volumeRatio", "Volume / 20-day average", 0.7),
    ("rsi14", "RSI 14", 1.0),
    ("distSma20", "Price vs SMA 20", 1.0),
    ("distSma50", "Price vs SMA 50", 0.9),
    ("distSma200", "Price vs SMA 200", 0.9),
    ("z20", "20-session z-score", 0.8),
    ("bench1", "Benchmark 1-session return", 0.9),
    ("bench5", "Benchmark 5-session return", 0.7),
    ("bench20", "Benchmark 20-session return", 0.7),
    ("streak", "Consecutive up (+) / down (−) sessions", 0.6),
    ("high252", "Price vs 52-week high", 0.7),
    ("dow", "Day of week", 0.3),
]
FEATURE_KEYS = [k for k, _, _ in FEATURES]
KNN_WEIGHTS = [w for _, _, w in FEATURES]
KNN_SQRT_W = [math.sqrt(w) for w in KNN_WEIGHTS]  # weighted distance == Euclidean distance on scaled coordinates
MODEL_LABELS = {
    "knn": "k-nearest neighbours", "ridge": "Ridge regression", "logistic": "Logistic regression",
    "regime": "Regime model", "lasso": "Lasso regression", "gbm": "Gradient-boosted trees", "base": "Base rate", "ensemble": "Ensemble",
}
MODEL_SHORT = {"knn": "k-NN", "ridge": "ridge", "logistic": "logistic", "regime": "regime", "lasso": "lasso", "gbm": "boosted trees"}
# Models in the ensemble. knn/ridge/logistic/regime are always fitted; lasso (Jansen ch. 7) and gbm (ch. 12) are the
# optional additions; drop them from QUANT_FORECAST_MODELS in settings to restore the original four-model ensemble.
FORECAST_MODELS = tuple(getattr(settings, "QUANT_FORECAST_MODELS", ("knn", "ridge", "logistic", "regime", "lasso", "gbm")))
LASSO_LAMBDA = 0.002  # on standardised features and raw next-session returns (~1% scale)
GBM_ROUNDS = 20       # shallow (depth 2) rounds: about 0.2 s per fit in pure Python on 1,500 rows

# Verdict rules (shown in the UI; see `verdict`).
RULES = {
    "minEvalSessions": 60,
    "highEdge": 0.10,      # |P(up) − 0.5| for a HIGH tier
    "mediumEdge": 0.05,
    "circuitMove": 0.095,  # last session moved this much: next open too uncertain to price
    "minTradedValue": {"IN": 1e7, "US": 1e6},
    "newsDriven": 3,       # at least this many headlines in the last 3 days ...
    "newsBurst": 2.0,      # ... and at least this multiple of the stock's usual 3-day count
    "marketGateBreadth": 0.40,  # no BUY when fewer than this share of the universe is above its own 50-session average
    "marketGateSma": 200,       # ... or the benchmark is below this moving average
}

# Accuracy by confidence: max(P(up), 1 − P(up)) falls in one of these bins. Acting only on the strongest calls
# is the one legitimate way to raise a measured hit rate; the bins show what that costs in sample size.
CONF_BINS: list[tuple[float, float]] = [(0.5, 0.55), (0.55, 0.6), (0.6, 0.65), (0.65, 0.7), (0.7, 1.01)]

# Target/stop design grid for the one-session plan, evaluated on every UP call in the walk-forward test. Each rule
# takes its target from a quantile of the similar sessions' next-day high and its stop from a quantile of their
# next-day low. Small target + wide stop wins most sessions and loses more on the rest: the grid shows the hit
# rate and the net return of every rule side by side so a high hit rate is never read as profit.
PLAN_RULES: list[tuple[str, str, str | None, str | None]] = [
    ("close", "Buy at the open, exit at the close (no stop, no target)", None, None),
    ("t50_s10", "Target: median high · stop: 10th-percentile low", "p50", "p10"),
    ("t75_s10", "Target: 75th-percentile high · stop: 10th-percentile low (the plan shown)", "p75", "p10"),
    ("t90_s10", "Target: 90th-percentile high · stop: 10th-percentile low", "p90", "p10"),
    ("t50_s25", "Target: median high · stop: 25th-percentile low", "p50", "p25"),
    ("t75_s25", "Target: 75th-percentile high · stop: 25th-percentile low", "p75", "p25"),
    ("t90_s25", "Target: 90th-percentile high · stop: 25th-percentile low", "p90", "p25"),
]


def conf_bin(prob_up: float) -> str:
    c = max(prob_up, 1 - prob_up)
    for lo, hi in CONF_BINS:
        if lo <= c < hi:
            return f"{lo:.2f}-{min(hi, 1.0):.2f}"
    return f"{CONF_BINS[-1][0]:.2f}-1.00"


def rule_levels(close: float, pred: dict, tick: float, high_q: str | None, low_q: str | None) -> tuple[float, float, float]:
    """(entry, stop, target) for one grid rule; no stop / no target become 0 and +inf."""
    p = pred["path"]
    entry = tick_round(close * (1 + (p["open"]["p50"] or 0.0)), tick, "down")
    stop = tick_round(close * (1 + (p["low"][low_q] or -0.02)), tick, "down") if low_q else 0.0
    target = tick_round(close * (1 + (p["high"][high_q] or 0.01)), tick, "up") if high_q else math.inf
    if low_q and stop >= entry:
        stop = tick_round(entry * 0.99, tick, "down")
    if high_q and target <= entry:
        target = tick_round(entry * 1.005, tick, "up")
    return entry, stop, target


# --------------------------------------------------------------------------- numeric helpers
def quantile(sorted_xs: list[float], q: float) -> float | None:
    n = len(sorted_xs)
    if not n:
        return None
    pos = (n - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return sorted_xs[lo] * (1 - frac) + sorted_xs[hi] * frac


def solve(A: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting (A is modified)."""
    n = len(b)
    M_ = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(M_[r][c]))
        M_[c], M_[piv] = M_[piv], M_[c]
        d = M_[c][c] or 1e-12
        rc = M_[c]
        for r in range(n):
            if r == c:
                continue
            f = M_[r][c] / d
            if f == 0.0:
                continue
            rr = M_[r]
            for k in range(c, n + 1):
                rr[k] -= f * rc[k]
    return [M_[i][n] / (M_[i][i] or 1e-12) for i in range(n)]


def _dist(ys: list[float]) -> dict:
    s = sorted(ys)
    return {"probUp": sum(1 for y in ys if y > 0) / len(ys) if ys else 0.5, "median": quantile(s, 0.5),
            "p10": quantile(s, 0.1), "p90": quantile(s, 0.9), "n": len(ys)}


# --------------------------------------------------------------------------- feature table
@dataclass
class Table:
    dates: list[date]
    X: list[list[float] | None]
    yc: list[float | None]   # next close / close − 1
    yo: list[float | None]   # next open / close − 1
    yh: list[float | None]   # next high / close − 1
    yl: list[float | None]   # next low / close − 1
    first: int               # first row with every feature defined


def build(s: Series, bench: Series | None) -> Table:
    n = len(s)
    c, o, h, l, v = s.c, s.o, s.h, s.l, s.v
    sma20, sma50, sma200 = F.sma(c, 20), F.sma(c, 50), F.sma(c, 200)
    rsi = F.rsi(c, 14)
    lr = F.log_returns(c)
    sd20, sd5 = F.rolling_std(lr, 20), F.rolling_std(lr, 5)
    z20 = F.zscore(c, 20)
    hi252 = F.prior_high(h, 252)
    vavg = F.sma(v, 20)
    bidx = {d: i for i, d in enumerate(bench.dates)} if bench else {}
    bc = bench.c if bench else []

    def bret(t: int, k: int) -> float:
        i = bidx.get(s.dates[t])
        if i is None or i - k < 0 or bc[i - k] <= 0:
            return 0.0
        return bc[i] / bc[i - k] - 1

    X: list[list[float] | None] = [None] * n
    yc: list[float | None] = [None] * n
    yo: list[float | None] = [None] * n
    yh: list[float | None] = [None] * n
    yl: list[float | None] = [None] * n
    streak = 0
    first = -1
    for t in range(n):
        if t >= 1:
            d = c[t] - c[t - 1]
            streak = (streak + 1 if streak > 0 else 1) if d > 0 else (streak - 1 if streak < 0 else -1) if d < 0 else 0
        if t + 1 < n:
            yc[t] = c[t + 1] / c[t] - 1
            yo[t] = o[t + 1] / c[t] - 1
            yh[t] = h[t + 1] / c[t] - 1
            yl[t] = l[t + 1] / c[t] - 1
        if t < WARMUP or sma200[t] is None or rsi[t] is None or sd20[t] is None or sd5[t] is None or z20[t] is None or not vavg[t] or c[t - 60] <= 0:
            continue
        rng = h[t] - l[t]
        hi = max(hi252[t] or h[t], h[t])
        X[t] = [
            c[t] / c[t - 1] - 1, c[t] / c[t - 2] - 1, c[t] / c[t - 5] - 1, c[t] / c[t - 20] - 1, c[t] / c[t - 60] - 1,
            o[t] / c[t - 1] - 1, rng / c[t], (c[t] - l[t]) / rng if rng > 0 else 0.5,
            sd20[t] * math.sqrt(252), (sd5[t] / sd20[t]) if sd20[t] else 1.0, v[t] / vavg[t] if vavg[t] else 1.0,
            rsi[t] / 100.0, c[t] / sma20[t] - 1, c[t] / sma50[t] - 1, c[t] / sma200[t] - 1, z20[t],
            bret(t, 1), bret(t, 5), bret(t, 20), float(max(-10, min(10, streak))), c[t] / hi - 1, float(s.dates[t].weekday()),
        ]
        if first < 0:
            first = t
    return Table(s.dates, X, yc, yo, yh, yl, first if first >= 0 else n)


# --------------------------------------------------------------------------- models
class Fit:
    """Every model fitted with what is known at the close of session `upto`: training row i has outcome
    c[i+1]/c[i] − 1, so rows i <= upto − 1 are usable (their next session has closed) and nothing later."""

    def __init__(self, tbl: Table, upto: int):
        rows = [i for i in range(tbl.first, upto) if tbl.X[i] is not None and tbl.yc[i] is not None]
        self.tbl = tbl
        self.rows = rows
        self.n = len(rows)
        self.ok = self.n >= MIN_TRAIN
        if not self.ok:
            return
        k = len(FEATURE_KEYS)
        xs = [tbl.X[i] for i in rows]
        self.mu = [sum(x[j] for x in xs) / self.n for j in range(k)]
        self.sd = [math.sqrt(sum((x[j] - self.mu[j]) ** 2 for x in xs) / self.n) or 1.0 for j in range(k)]
        self.Z = [self.z(x) for x in xs]
        # Column view (intercept first) so the normal equations and Hessian are sums over C-level maps,
        # and a weight-scaled copy so the kNN distance is a plain Euclidean `math.dist`.
        self.cols = [[1.0] * self.n] + [[zi[j] for zi in self.Z] for j in range(k)]
        self.ZW = [[v * w for v, w in zip(zi, KNN_SQRT_W)] for zi in self.Z]
        self.y = [tbl.yc[i] for i in rows]
        self.base = _dist(self.y)
        self.ridge_w, self.resid = self._ridge()
        self.resid_sorted = sorted(self.resid)
        self.logit_w = self._logistic()
        self.lasso = self._lasso() if "lasso" in FORECAST_MODELS else None
        self.gbm = self._gbm() if "gbm" in FORECAST_MODELS else None
        # regime buckets: trend (price vs SMA 200) × volatility tercile
        vol_idx = FEATURE_KEYS.index("vol20")
        vols = sorted(x[vol_idx] for x in xs)
        self.vol_lo, self.vol_hi = quantile(vols, 1 / 3), quantile(vols, 2 / 3)
        self.buckets: dict[str, list[int]] = {}
        for i, x in zip(rows, xs):
            self.buckets.setdefault(self._bucket(x), []).append(i)

    # ---- helpers
    def z(self, x: list[float]) -> list[float]:
        return [(v - m) / s for v, m, s in zip(x, self.mu, self.sd)]

    def _bucket(self, x: list[float]) -> str:
        v = x[FEATURE_KEYS.index("vol20")]
        return f"{'up' if x[FEATURE_KEYS.index('distSma200')] > 0 else 'down'}|{'L' if v < self.vol_lo else 'H' if v > self.vol_hi else 'M'}"

    def _gram(self, weights: list[float] | None) -> list[list[float]]:
        """Σ_i w_i x_i x_iᵀ over the training rows (intercept included), via column dot products."""
        cols = self.cols
        k = len(cols)
        G = [[0.0] * k for _ in range(k)]
        for a in range(k):
            ca = list(map(mul, cols[a], weights)) if weights is not None else cols[a]
            Ga = G[a]
            for c in range(a, k):
                Ga[c] = sum(map(mul, ca, cols[c]))
        for a in range(k):
            for c in range(a):
                G[a][c] = G[c][a]
        return G

    def _ridge(self) -> tuple[list[float], list[float]]:
        k = len(self.cols)
        lam = max(1.0, self.n * 0.05)
        A = self._gram(None)
        b = [sum(map(mul, self.cols[a], self.y)) for a in range(k)]
        for a in range(1, k):
            A[a][a] += lam
        w = solve(A, b)
        resid = [yi - self._lin(w, zi) for zi, yi in zip(self.Z, self.y)]
        return w, resid

    @staticmethod
    def _lin(w: list[float], zi: list[float]) -> float:
        return w[0] + sum(map(mul, w[1:], zi))

    def _lasso(self) -> tuple:
        """L1-penalised regression on the standardised features (Jansen ch. 7): the penalty zeroes features that
        carry no signal, so the forecast leans on the few that do. Returns (model, sorted residuals)."""
        m = LIN.lasso(self.Z, self.y, lam=LASSO_LAMBDA, iters=60)
        resid = sorted(yi - p for yi, p in zip(self.y, m.predict(self.Z)))
        return m, resid

    def _gbm(self):
        """Small gradient-boosted tree classifier on the direction (Jansen ch. 12). Shallow trees and few rounds keep
        the fit to a fraction of a second; it captures interactions the linear models cannot."""
        ys = [1.0 if y > 0 else 0.0 for y in self.y]
        return TR.GradientBoosting(n_estimators=GBM_ROUNDS, learning_rate=0.1, max_depth=2, min_leaf=30, subsample=0.8, colsample=0.8,
                                   task="clf", bins=16, seed=0).fit(self.Z, ys)

    def _logistic(self, l2: float = 1.0, iters: int = 6) -> list[float]:
        """Newton's method on the L2-penalised log-likelihood (intercept unpenalised)."""
        k = len(self.cols)
        w = [0.0] * k
        ys = [1.0 if y > 0 else 0.0 for y in self.y]
        for _ in range(iters):
            w1 = w[1:]
            w0 = w[0]
            p = [1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, w0 + sum(map(mul, w1, zi)))))) for zi in self.Z]
            e = [pi - yi for pi, yi in zip(p, ys)]
            wgt = [pi * (1.0 - pi) for pi in p]
            g = [sum(map(mul, self.cols[a], e)) for a in range(k)]
            H = self._gram(wgt)
            for a in range(1, k):
                g[a] += l2 * w[a]
                H[a][a] += l2
            step = solve(H, g)
            w = [wi - si for wi, si in zip(w, step)]
            if max(abs(s_) for s_ in step) < 1e-6:
                break
        return w

    # ---- prediction
    def predict(self, t: int) -> dict | None:
        x = self.tbl.X[t]
        if not self.ok or x is None:
            return None
        zq = self.z(x)
        zqw = [v * w for v, w in zip(zq, KNN_SQRT_W)]
        ZW, dist = self.ZW, math.dist
        near = heapq.nsmallest(min(KNN_K, self.n), range(self.n), key=lambda i: dist(ZW[i], zqw))
        near_rows = [self.rows[i] for i in near]
        knn = _dist([self.y[i] for i in near])
        m = self._lin(self.ridge_w, zq)
        ridge = {"probUp": sum(1 for e in self.resid if m + e > 0) / self.n, "median": m,
                 "p10": m + quantile(self.resid_sorted, 0.1), "p90": m + quantile(self.resid_sorted, 0.9), "n": self.n}
        zz = max(-30.0, min(30.0, self._lin(self.logit_w, zq)))
        logistic = {"probUp": 1.0 / (1.0 + math.exp(-zz)), "median": None, "p10": self.base["p10"], "p90": self.base["p90"], "n": self.n}
        bucket_rows = self.buckets.get(self._bucket(x), [])
        regime = _dist([self.tbl.yc[i] for i in bucket_rows]) if len(bucket_rows) >= 40 else dict(self.base)
        regime["bucket"] = self._bucket(x)
        models = {"knn": knn, "ridge": ridge, "logistic": logistic, "regime": regime}
        if self.lasso is not None:
            lm, lres = self.lasso
            ml_ = lm.predict_one(zq)
            models["lasso"] = {"probUp": sum(1 for e in lres if ml_ + e > 0) / self.n, "median": ml_,
                               "p10": ml_ + quantile(lres, 0.1), "p90": ml_ + quantile(lres, 0.9), "n": self.n}
        if self.gbm is not None:
            models["gbm"] = {"probUp": self.gbm.predict_proba([zq])[0], "median": None, "p10": self.base["p10"], "p90": self.base["p90"], "n": self.n}
        parts = list(models.values())
        prob = sum(p["probUp"] for p in parts) / len(parts)
        with_med = [p for p in parts if p["median"] is not None]
        ens = {"probUp": prob, "median": sum(p["median"] for p in with_med) / len(with_med), "p10": sum(p["p10"] for p in with_med) / len(with_med),
               "p90": sum(p["p90"] for p in with_med) / len(with_med), "n": self.n}
        # next-session open / high / low from the similar sessions (neighbours + same regime bucket)
        pool = list(dict.fromkeys(near_rows + bucket_rows))
        tb = self.tbl
        yo = sorted(tb.yo[i] for i in pool if tb.yo[i] is not None)
        yh = sorted(tb.yh[i] for i in pool if tb.yh[i] is not None)
        yl = sorted(tb.yl[i] for i in pool if tb.yl[i] is not None)
        path = {"open": {"p10": quantile(yo, 0.1), "p50": quantile(yo, 0.5), "p90": quantile(yo, 0.9)},
                "high": {"p50": quantile(yh, 0.5), "p75": quantile(yh, 0.75), "p90": quantile(yh, 0.9)},
                "low": {"p10": quantile(yl, 0.1), "p25": quantile(yl, 0.25), "p50": quantile(yl, 0.5)}, "n": len(pool)}
        return {"ensemble": ens, "models": {**models, "base": dict(self.base)}, "path": path}


# --------------------------------------------------------------------------- plan levels
def plan_costs(market: str, ref_price: float = 1000.0, qty: int = 100) -> CostModel:
    """Charges for the one-session plan: it is opened and closed in the same session, so the intraday (MIS)
    schedule applies (STT on the sell side only, no DP charge), not the delivery schedule."""
    cfg = default_charge_config(market)
    b = compute_charges(cfg, "BUY", "MIS", qty, ref_price)
    s_ = compute_charges(cfg, "SELL", "MIS", qty, ref_price)
    t = qty * ref_price
    return CostModel(b["total"] / t, s_["total"] / t)


def levels(close: float, pred: dict, tick: float) -> dict:
    """One-session plan from the similar-session distribution: a limit at the expected open, a stop that only
    10% of similar sessions traded below, a target that 25% traded above. Pure arithmetic, no fitting."""
    p = pred["path"]
    entry = tick_round(close * (1 + (p["open"]["p50"] or 0.0)), tick, "down")
    stop = tick_round(close * (1 + (p["low"]["p10"] or -0.02)), tick, "down")
    target = tick_round(close * (1 + (p["high"]["p75"] or 0.01)), tick, "up")
    if stop >= entry:
        stop = tick_round(entry * 0.99, tick, "down")
    if target <= entry:
        target = tick_round(entry * 1.005, tick, "up")
    e = pred["ensemble"]
    return {
        "entry": entry, "stop": stop, "target": target,
        "expectedOpen": round(close * (1 + (p["open"]["p50"] or 0.0)), 2),
        "expectedClose": round(close * (1 + e["median"]), 2),
        "closeRange80": [round(close * (1 + e["p10"]), 2), round(close * (1 + e["p90"]), 2)],
        "openRange80": [round(close * (1 + (p["open"]["p10"] or 0.0)), 2), round(close * (1 + (p["open"]["p90"] or 0.0)), 2)],
        "riskPct": (entry - stop) / entry if entry else None, "rewardPct": (target - entry) / entry if entry else None,
    }


def plan_slippage(s: Series, idx: int, notional: float = 100_000.0) -> float:
    """One-way slippage for a market exit placed after session idx: 5 bps + a tenth of the average intraday range of the
    20 sessions up to idx + a square-root impact term for the reference notional (the shape used by backtest.slip_series)."""
    lo = max(0, idx - 19)
    rng = [(s.h[k] - s.l[k]) / s.c[k] for k in range(lo, idx + 1) if s.c[k]]
    adv = [s.c[k] * s.v[k] for k in range(lo, idx + 1)]
    r = sum(rng) / len(rng) if rng else 0.02
    a = sum(adv) / len(adv) if adv else 0.0
    impact = 0.001 * math.sqrt(notional / a) if a > 0 else 0.01
    return min(0.02, 0.0005 + 0.1 * r + impact)


def _plan_outcome(entry: float, stop: float, target: float, o: float, h: float, l: float, c: float, costs: CostModel, slip: float = 0.0) -> dict:
    """What the plan would have done in the realised next session.

    Execution assumptions, all on the conservative side: the limit buy fills at the open when the open is at or below
    the limit, otherwise at the limit if the low reached it; a stop is a market exit and pays `slip` (and fills at the
    open when the session gaps through it); the target is a limit sell and only counts when the position was held
    from the open, because for an intraday fill the order of the day's high and low is unknown; an exit at the close
    is a market order and pays `slip`. A bar that touches both the stop and the target counts as a stop."""
    fill = o if o <= entry else (entry if l <= entry else None)
    if fill is None:
        return {"filled": False, "exit": None, "reason": "not filled", "gross": None, "net": None}
    held_from_open = o <= entry
    if l <= stop:
        exit_px, reason = (min(fill, stop) if o <= stop else stop) * (1 - slip), "stop"
    elif h >= target and held_from_open:
        exit_px, reason = target, "target"
    else:
        exit_px, reason = c * (1 - slip), "close"
    gross = exit_px / fill - 1
    return {"filled": True, "exit": exit_px, "reason": reason, "gross": gross, "net": gross - costs.buy - costs.sell * (exit_px / fill)}


# --------------------------------------------------------------------------- walk-forward evaluation
def evaluate(tbl: Table, s: Series, t: int, costs: CostModel, sessions: int = EVAL_SESSIONS, block: int = EVAL_BLOCK) -> dict | None:
    """Re-fit once per block over the last `sessions` test sessions before t (outcomes all known at t),
    predict each session's next close and score against what happened."""
    start = max(tbl.first + MIN_TRAIN, t - sessions)
    if start >= t:
        return None
    n = hits = base_hits = cover = 0
    brier = brier_base = ae = 0.0
    folds = []
    up_calls = down_calls = 0
    down_ret_sum = 0.0
    plan = {"calls": 0, "filled": 0, "wins": 0, "stops": 0, "targets": 0, "sumNet": 0.0, "nets": []}
    by_conf = {f"{lo:.2f}-{min(hi, 1.0):.2f}": {"n": 0, "correct": 0} for lo, hi in CONF_BINS}
    grid = {rid: {"calls": 0, "filled": 0, "wins": 0, "stops": 0, "targets": 0, "sumNet": 0.0} for rid, *_ in PLAN_RULES}
    by_model: dict[str, dict] = {}
    u = start
    while u < t:
        end = min(t, u + block)
        fit = Fit(tbl, upto=u)
        fold = {"from": tbl.dates[u].isoformat(), "to": tbl.dates[end - 1].isoformat(), "n": 0, "hits": 0}
        if fit.ok:
            for v in range(u, end):
                if tbl.X[v] is None or tbl.yc[v] is None:
                    continue
                pred = fit.predict(v)
                if pred is None:
                    continue
                e = pred["ensemble"]
                actual = tbl.yc[v]
                up = actual > 0
                n += 1
                fold["n"] += 1
                hit = (e["probUp"] >= 0.5) == up
                hits += hit
                fold["hits"] += hit
                base_hits += (fit.base["probUp"] >= 0.5) == up
                brier += (e["probUp"] - (1 if up else 0)) ** 2
                brier_base += (fit.base["probUp"] - (1 if up else 0)) ** 2
                cover += e["p10"] <= actual <= e["p90"]
                ae += abs(e["median"] - actual)
                bc = by_conf[conf_bin(e["probUp"])]
                bc["n"] += 1
                bc["correct"] += hit
                for mk, mv in pred["models"].items():
                    bm = by_model.setdefault(mk, {"n": 0, "hits": 0, "brier": 0.0})
                    bm["n"] += 1
                    bm["hits"] += (mv["probUp"] >= 0.5) == up
                    bm["brier"] += (mv["probUp"] - (1 if up else 0)) ** 2
                if e["probUp"] >= 0.5:
                    up_calls += 1
                    lv = levels(s.c[v], pred, s.tick)
                    o1, h1, l1, c1 = s.o[v + 1], s.h[v + 1], s.l[v + 1], s.c[v + 1]
                    slip_v = plan_slippage(s, v)
                    po = _plan_outcome(lv["entry"], lv["stop"], lv["target"], o1, h1, l1, c1, costs, slip=slip_v)
                    plan["calls"] += 1
                    if po["filled"]:
                        plan["filled"] += 1
                        plan["wins"] += po["net"] > 0
                        plan["stops"] += po["reason"] == "stop"
                        plan["targets"] += po["reason"] == "target"
                        plan["sumNet"] += po["net"]
                        plan["nets"].append(po["net"])
                    for rid, _label, hq, lq in PLAN_RULES:
                        ge, gs, gt = rule_levels(s.c[v], pred, s.tick, hq, lq)
                        gpo = _plan_outcome(ge, gs, gt, o1, h1, l1, c1, costs, slip=slip_v)
                        g = grid[rid]
                        g["calls"] += 1
                        if gpo["filled"]:
                            g["filled"] += 1
                            g["wins"] += gpo["net"] > 0
                            g["stops"] += gpo["reason"] == "stop"
                            g["targets"] += gpo["reason"] == "target"
                            g["sumNet"] += gpo["net"]
                else:
                    down_calls += 1
                    down_ret_sum += actual
        folds.append({**fold, "hitRate": fold["hits"] / fold["n"] if fold["n"] else None})
        u = end
    if n == 0:
        return None
    lo, hi = M.wilson(hits, n)
    plo, phi = M.wilson(plan["wins"], plan["filled"]) if plan["filled"] else (None, None)
    nets = sorted(plan.pop("nets"))
    return {
        "sessions": n, "from": tbl.dates[start].isoformat(), "to": tbl.dates[t - 1].isoformat(),
        "hitRate": hits / n, "hitRateCI": [lo, hi], "baseHitRate": base_hits / n,
        "brier": brier / n, "brierBase": brier_base / n, "skill": (1 - brier / brier_base) if brier_base > 0 else None,
        "coverage80": cover / n, "mae": ae / n, "folds": folds,
        "upCalls": up_calls, "downCalls": down_calls, "downCallsAvgReturn": (down_ret_sum / down_calls) if down_calls else None,
        "plan": {**plan, "fillRate": plan["filled"] / plan["calls"] if plan["calls"] else None,
                 "winRate": plan["wins"] / plan["filled"] if plan["filled"] else None, "winRateCI": [plo, phi],
                 "avgNetReturn": plan["sumNet"] / plan["filled"] if plan["filled"] else None, "medianNetReturn": quantile(nets, 0.5)},
        "byConfidence": [{"bin": k, **v, "hitRate": v["correct"] / v["n"] if v["n"] else None} for k, v in by_conf.items()],
        "byModel": {k: {"n": v["n"], "hitRate": v["hits"] / v["n"], "brier": v["brier"] / v["n"]} for k, v in by_model.items() if v["n"]},
        "planGrid": [{"rule": rid, "label": label, **grid[rid],
                      "winRate": grid[rid]["wins"] / grid[rid]["filled"] if grid[rid]["filled"] else None,
                      "avgNetReturn": grid[rid]["sumNet"] / grid[rid]["filled"] if grid[rid]["filled"] else None} for rid, label, _hq, _lq in PLAN_RULES],
    }


def walk_forward_summary(market: str, as_of: date | None = None) -> dict:
    """Pool every stock's walk-forward record for one session: accuracy by confidence bin and the plan-rule grid.
    Backtest-style evidence (honest, but not live): the live counterpart is `summary()`."""
    qs = SessionForecast.objects.filter(market=market)
    as_of = as_of or qs.order_by("-as_of").values_list("as_of", flat=True).first()
    if not as_of:
        return {"asOf": None, "stocks": 0}
    conf = {f"{lo:.2f}-{min(hi, 1.0):.2f}": {"n": 0, "correct": 0} for lo, hi in CONF_BINS}
    grid = {rid: {"label": label, "calls": 0, "filled": 0, "wins": 0, "stops": 0, "targets": 0, "sumNet": 0.0} for rid, label, _h, _l in PLAN_RULES}
    stocks = sessions = 0
    for payload in qs.filter(as_of=as_of).values_list("payload", flat=True).iterator(chunk_size=200):
        ev = (payload or {}).get("evaluation") or {}
        if not ev.get("byConfidence"):
            continue
        stocks += 1
        sessions += ev.get("sessions", 0)
        for b in ev["byConfidence"]:
            if b["bin"] in conf:
                conf[b["bin"]]["n"] += b["n"]
                conf[b["bin"]]["correct"] += b["correct"]
        for g in ev.get("planGrid") or []:
            if g["rule"] in grid:
                for k in ("calls", "filled", "wins", "stops", "targets", "sumNet"):
                    grid[g["rule"]][k] += g[k]
    return {
        "asOf": as_of.isoformat() if hasattr(as_of, "isoformat") else str(as_of), "stocks": stocks, "sessions": sessions,
        "byConfidence": [{"bin": k, **v, "hitRate": v["correct"] / v["n"] if v["n"] else None,
                          "hitRateCI": list(M.wilson(v["correct"], v["n"])) if v["n"] else None, "share": v["n"] / sessions if sessions else None} for k, v in conf.items()],
        "planGrid": [{"rule": rid, **g, "fillRate": g["filled"] / g["calls"] if g["calls"] else None,
                      "winRate": g["wins"] / g["filled"] if g["filled"] else None,
                      "winRateCI": list(M.wilson(g["wins"], g["filled"])) if g["filled"] else None,
                      "avgNetReturn": g["sumNet"] / g["filled"] if g["filled"] else None} for rid, g in grid.items()],
    }


# --------------------------------------------------------------------------- context: news, events, fundamentals
def news_context(market: str, as_of: date) -> dict[str, dict]:
    """Per symbol: the headlines of the last NEWS_WINDOW_DAYS calendar days and the stock's usual count for such a
    window (its average over the stored news history), so "news-driven" means unusually many headlines for
    *this* stock, not simply a large company that is always in the news. One pass over the news table per run."""
    since = as_of - timedelta(days=NEWS_WINDOW_DAYS)
    until = as_of + timedelta(days=3)
    items: dict[str, list[dict]] = {}
    totals: dict[str, int] = {}
    first: date | None = None
    for item in NewsItem.objects.filter(market=market, session_date__lte=until).order_by("-published_at").iterator(chunk_size=2000):
        first = item.session_date if first is None or item.session_date < first else first
        for sym in item.symbols or []:
            totals[sym] = totals.get(sym, 0) + 1
            if item.session_date >= since:
                items.setdefault(sym, []).append({"headline": item.headline, "source": item.source, "url": item.url, "publishedAt": item.published_at.isoformat(),
                                                  "category": item.category, "sentiment": item.sentiment, "sessionDate": item.session_date.isoformat()})
    span_days = max(NEWS_WINDOW_DAYS, (until - first).days + 1) if first else NEWS_WINDOW_DAYS
    return {sym: {"items": items.get(sym, []), "baseline": totals[sym] * NEWS_WINDOW_DAYS / span_days} for sym in set(totals) | set(items)}


def events_between(market: str, start: date, end: date) -> list[dict]:
    try:
        from apps.fno.models import MarketEvent
    except Exception:  # pragma: no cover - fno app not installed
        return []
    return [{"date": e.date.isoformat(), "name": e.name, "kind": e.kind} for e in MarketEvent.objects.filter(market=market, date__gte=start, date__lte=end)]


def fundamentals_context(inst: Instrument, as_of: date) -> dict | None:
    from apps.marketdata.fundamentals import summary

    try:
        return summary(inst, as_of)
    except Exception as e:  # never let a context lookup kill a forecast
        log.warning("fundamentals summary failed for %s: %s", inst.symbol, e)
        return None


# --------------------------------------------------------------------------- verdict
TIERS = ["LOW", "MEDIUM", "HIGH"]


def _downgrade(tier: str) -> str:
    return TIERS[max(0, TIERS.index(tier) - 1)]


def _monthly_expiry(d: date, market: str) -> bool:
    """NSE equity-derivatives monthly expiry: the last Tuesday of the month (previous session when that is a holiday)."""
    if market != "IN":
        return False
    nxt_month = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    last = nxt_month - timedelta(days=1)
    while last.weekday() != 1:
        last -= timedelta(days=1)
    while not is_trading_day(last, market):
        last -= timedelta(days=1)
    return d == last


def verdict(s: Series, pred: dict, ev: dict | None, fresh: dict, market: str, news: list[dict], events: list[dict], fund: dict | None, news_baseline: float = 0.0,
            market_ctx: dict | None = None, next_session: date | None = None) -> dict:
    e = pred["ensemble"]
    edge = e["probUp"] - 0.5
    direction = "UP" if edge >= 0 else "DOWN"
    flags: list[dict] = []
    blocking = False

    def flag(code: str, text: str, block: bool = False, downgrade: bool = False):
        nonlocal blocking
        flags.append({"code": code, "text": text, "blocks": block, "downgrades": downgrade})
        blocking = blocking or block

    if not fresh["ok"]:
        flag("STALE_DATA", "Data check failed: " + " ".join(fresh["issues"]), block=True)
    day_move = s.c[-1] / s.c[-2] - 1 if len(s) >= 2 else 0.0
    if abs(day_move) >= RULES["circuitMove"]:
        flag("CIRCUIT", f"Last session moved {day_move:+.1%}: a possible circuit-band move, so the next open cannot be priced.", block=True)
    if len(s) >= 1 and s.h[-1] == s.l[-1] and s.v[-1] > 0:
        flag("CIRCUIT_LOCKED", "Last session traded at a single price (limit-locked): there was no two-sided market to price the next open from.", block=True)
    if next_session and _monthly_expiry(next_session, market):
        flag("FNO_EXPIRY", f"{next_session:%d %b} is the monthly F&O expiry: index and stock futures roll and intraday ranges are often wider.")
    traded = [s.c[k] * s.v[k] for k in range(max(0, len(s) - 20), len(s))]
    if traded and sum(traded) / len(traded) < RULES["minTradedValue"].get(market, 1e7):
        flag("ILLIQUID", "Average traded value over 20 sessions is below the liquidity floor; levels would not be achievable.", block=True)
    if len(news) >= RULES["newsDriven"] and len(news) >= RULES["newsBurst"] * news_baseline:
        pos = sum(1 for x in news if x["sentiment"] == "positive")
        neg = sum(1 for x in news if x["sentiment"] == "negative")
        usual = f" (usually about {news_baseline:.0f})" if news_baseline else ""
        flag("NEWS_DRIVEN", f"{len(news)} headlines in the last {NEWS_WINDOW_DAYS} days{usual}, {pos} positive and {neg} negative: price may follow news rather than the patterns the models learnt.", downgrade=True)
    if events:
        flag("EVENT", "Scheduled market event before or on the next session: " + ", ".join(f"{x['name']} ({x['date']})" for x in events[:3]), downgrade=True)
    if fund and fund.get("resultsPending"):
        flag("RESULTS_PENDING", f"Quarterly results for the quarter ended {fund['resultsPending']['quarterEnd']} have not been filed yet (due by {fund['resultsPending']['dueBy']}): a binary event could land on any session.", downgrade=True)
    cautions = (fund or {}).get("cautions") or []
    if cautions:
        flag("FUNDAMENTALS", "Balance-sheet cautions: " + " ".join(cautions))
    hv = pred["models"]["regime"].get("bucket", "")
    if hv.endswith("|H"):
        flag("HIGH_VOLATILITY", "Volatility is in the top third of this stock's history: the range is wide and the stop is far.")

    if ev is None or ev["sessions"] < RULES["minEvalSessions"]:
        tier, basis = "LOW", "Not enough walk-forward sessions to trust this stock's forecasts."
    else:
        skill_ok = (ev["skill"] or 0) > 0
        lo = ev["hitRateCI"][0] or 0
        if abs(edge) >= RULES["highEdge"] and skill_ok and lo > 0.5:
            tier, basis = "HIGH", f"Edge {abs(edge):.0%}, Brier skill {ev['skill']:+.1%}, hit-rate 95% range entirely above 50%."
        elif abs(edge) >= RULES["mediumEdge"] and skill_ok:
            tier, basis = "MEDIUM", f"Edge {abs(edge):.0%} with positive Brier skill ({ev['skill']:+.1%}), but the hit-rate range includes 50%."
        else:
            tier, basis = "LOW", ("Edge below 5%." if abs(edge) < RULES["mediumEdge"] else "This stock's recent forecasts did not beat the base rate.")
    for f_ in flags:
        if f_["downgrades"]:
            tier = _downgrade(tier)
    if blocking:
        call = "WAIT"
    elif tier == "LOW":
        call = "WAIT"
    else:
        call = "BUY" if direction == "UP" else "AVOID"
    if call == "BUY" and market_ctx and not market_ctx.get("gateOpen", True):
        why = []
        if market_ctx.get("benchAboveSma200") is False:
            why.append(f"NIFTY {market_ctx.get('benchClose', 0):,.0f} is below its {RULES['marketGateSma']}-session average {market_ctx.get('benchSma200', 0):,.0f}")
        if market_ctx.get("breadth") is not None and market_ctx["breadth"] < RULES["marketGateBreadth"]:
            why.append(f"only {market_ctx['breadth']:.0%} of the universe is above its 50-session average")
        flag("MARKET_GATE", "Market gate closed: " + "; ".join(why) + ". No BUY calls until the gate reopens; the stock-level view stands.", block=True)
        call = "WAIT"
    return {"call": call, "direction": direction, "tier": tier, "tierBasis": basis, "edge": edge, "flags": flags}


def explanation(symbol: str, close: float, pred: dict, lv: dict, ev: dict | None, vd: dict, next_session: date, currency: str) -> str:
    e, m = pred["ensemble"], pred["models"]
    detail = ", ".join(f"{MODEL_SHORT.get(k, k)} {v['probUp']:.0%}" for k, v in m.items() if k != "base")
    parts = [
        f"Ensemble puts P(up) for {next_session:%d %b} at {e['probUp']:.0%} ({detail}; base rate {m['base']['probUp']:.0%}).",
        f"From today's close {close:,.2f} {currency}: expected open {lv['expectedOpen']:,.2f}, expected close {lv['expectedClose']:,.2f}, "
        f"80% range {lv['closeRange80'][0]:,.2f}–{lv['closeRange80'][1]:,.2f}.",
    ]
    if ev:
        parts.append(
            f"Walk-forward over the last {ev['sessions']} sessions: direction right {ev['hitRate']:.0%} (95% CI {ev['hitRateCI'][0]:.0%}–{ev['hitRateCI'][1]:.0%}) "
            f"vs base rate {ev['baseHitRate']:.0%}; Brier skill {(ev['skill'] or 0):+.1%}; 80% range covered {ev['coverage80']:.0%} of outcomes."
        )
        p = ev["plan"]
        if p["filled"]:
            parts.append(f"The plan rule on past UP calls: filled {p['fillRate']:.0%} of the time, won {p['winRate']:.0%} of fills, average net {p['avgNetReturn']:+.2%} per filled session after charges.")
    if vd["call"] == "BUY":
        parts.append(f"Call: BUY for the next session ({vd['tier'].lower()} confidence). Limit {lv['entry']:,.2f}, stop {lv['stop']:,.2f}, target {lv['target']:,.2f}.")
    elif vd["call"] == "AVOID":
        parts.append(f"Call: AVOID new buys ({vd['tier'].lower()} confidence that the next close is lower). The engine does not short.")
    else:
        why = [f_["text"] for f_ in vd["flags"] if f_["blocks"]] or [vd["tierBasis"]]
        parts.append("Call: WAIT. " + " ".join(why))
    return " ".join(parts)


# --------------------------------------------------------------------------- one symbol
def market_context(bench: Series | None, market: str) -> dict:
    """Inputs of the market gate at the latest completed session: the benchmark against its 200-session average and
    breadth, the share of the equity universe closing above its own 50-session average. Breadth uses stored closes
    (the few manual adjustments all predate the window)."""
    ctx: dict = {"benchAboveSma200": None, "benchClose": None, "benchSma200": None, "breadth": None, "breadthN": 0, "gateOpen": True,
                 "rule": f"no BUY when the benchmark is below its {RULES['marketGateSma']}-session average or breadth is below {RULES['marketGateBreadth']:.0%}"}
    n_sma = RULES["marketGateSma"]
    if bench is not None and len(bench) >= n_sma:
        sma = sum(bench.c[-n_sma:]) / n_sma
        ctx.update({"benchClose": bench.c[-1], "benchSma200": sma, "benchAboveSma200": bench.c[-1] > sma, "benchDate": bench.dates[-1].isoformat()})
    above = total = 0
    for inst in scan_universe(market, "all"):
        closes = list(DailyBar.objects.filter(instrument=inst, provisional=False).order_by("-date").values_list("close", flat=True)[:50])
        if len(closes) < 50:
            continue
        total += 1
        above += closes[0] > sum(closes) / 50
    if total:
        ctx["breadth"], ctx["breadthN"] = above / total, total
    ctx["gateOpen"] = ctx["benchAboveSma200"] is not False and (ctx["breadth"] is None or ctx["breadth"] >= RULES["marketGateBreadth"])
    return ctx


def forecast_symbol(inst: Instrument, s: Series, bench: Series | None, costs: CostModel, market: str, news: dict | None = None, now=None,
                    market_ctx: dict | None = None) -> dict | None:
    news = news or {"items": [], "baseline": 0.0}
    items, baseline = news.get("items", []), float(news.get("baseline") or 0.0)
    t = len(s) - 1
    if t < WARMUP + MIN_TRAIN:
        return {"symbol": inst.symbol, "error": f"Only {len(s)} sessions of history; {WARMUP + MIN_TRAIN} are needed."}
    tbl = build(s, bench)
    fit = Fit(tbl, upto=t)
    pred = fit.predict(t)
    if pred is None:
        return {"symbol": inst.symbol, "error": "Features undefined on the latest session."}
    ev = evaluate(tbl, s, t, costs)
    as_of = s.dates[t]
    nxt = next_trading_day(as_of + timedelta(days=1), market)
    fresh = freshness(inst, s, now)
    fund = fundamentals_context(inst, as_of)
    events = events_between(market, as_of + timedelta(days=1), nxt)
    lv = levels(s.c[t], pred, s.tick)
    vd = verdict(s, pred, ev, fresh, market, items, events, fund, baseline, market_ctx=market_ctx, next_session=nxt)
    feats = dict(zip(FEATURE_KEYS, tbl.X[t]))
    return {
        "symbol": inst.symbol, "name": inst.name, "sector": inst.sector or "Other", "asOf": as_of, "nextSession": nxt, "close": s.c[t],
        "prediction": pred, "levels": lv, "evaluation": ev, "verdict": vd, "features": feats,
        "context": {"news": items[:8], "newsCount": len(items), "newsBaseline": baseline, "events": events, "fundamentals": fund, "freshness": fresh,
                    "market": market_ctx, "adjustments": s.adjustments},
        "explanation": explanation(inst.symbol, s.c[t], pred, lv, ev, vd, nxt, "₹" if market == "IN" else "$"),
    }


# --------------------------------------------------------------------------- run
def _store(run: ForecastRun, r: dict) -> SessionForecast:
    e = r["prediction"]["ensemble"]
    lv, vd, ev = r["levels"], r["verdict"], r["evaluation"]
    return SessionForecast(
        run=run, market=run.market, symbol=r["symbol"], as_of=r["asOf"], next_session=r["nextSession"], close=r["close"],
        prob_up=e["probUp"], median=e["median"], p10=e["p10"], p90=e["p90"],
        expected_open=lv["expectedOpen"], entry=lv["entry"], stop=lv["stop"], target=lv["target"],
        call=vd["call"], direction=vd["direction"], tier=vd["tier"],
        eval_sessions=(ev or {}).get("sessions") or 0, eval_hit_rate=(ev or {}).get("hitRate"), eval_skill=(ev or {}).get("skill"),
        payload={k: v for k, v in r.items() if k not in ("asOf", "nextSession")} | {"asOf": r["asOf"].isoformat(), "nextSession": r["nextSession"].isoformat()},
    )


def execute(run: ForecastRun, symbols: list[str] | None = None, force: bool = False) -> ForecastRun:
    t0 = time.time()
    run.status, run.started_at = ForecastRun.Status.RUNNING, timezone.now()
    run.save(update_fields=["status", "started_at"])
    try:
        market = run.market
        bench = benchmark_for(market)
        costs = plan_costs(market)
        qs = scan_universe(market, run.universe)
        if symbols:
            qs = qs.filter(symbol__in=[x.upper() for x in symbols])
        insts = list(qs)
        as_of_expected = last_completed_session(market)
        news = news_context(market, as_of_expected)
        mctx = market_context(bench, market)
        run.progress = {"done": 0, "total": len(insts), "market": mctx}
        existing = set(SessionForecast.objects.filter(market=market, as_of=as_of_expected).values_list("symbol", flat=True)) if not force else set()
        created = skipped = errors = 0
        calls = {"BUY": 0, "AVOID": 0, "WAIT": 0}
        total = len(insts)
        run.progress = {"done": 0, "total": total}
        run.save(update_fields=["progress"])
        for k, inst in enumerate(insts, 1):
            try:
                s, _ = load_symbol(inst.symbol)
                if s is None or not len(s):
                    errors += 1
                    continue
                if inst.symbol in existing and s.dates[-1] == as_of_expected:
                    skipped += 1
                    continue
                r = forecast_symbol(inst, s, bench, costs, market, news.get(inst.symbol), market_ctx=mctx)
                if r is None or r.get("error"):
                    errors += 1
                    continue
                if SessionForecast.objects.filter(market=market, symbol=inst.symbol, as_of=r["asOf"]).exists():
                    if force:
                        SessionForecast.objects.filter(market=market, symbol=inst.symbol, as_of=r["asOf"], resolved_at__isnull=True).delete()
                    else:
                        skipped += 1
                        continue
                retry_locked(_store(run, r).save)
                created += 1
                calls[r["verdict"]["call"]] = calls.get(r["verdict"]["call"], 0) + 1
            except Exception as e:  # keep going: one bad stock must not stop the run
                errors += 1
                log.warning("forecast failed for %s: %s", inst.symbol, e)
            if k % 5 == 0 or k == total:
                run.progress = {"done": k, "total": total, "symbol": inst.symbol, "market": mctx}
                run.save(update_fields=["progress"])
        run.as_of = as_of_expected
        run.summary = {"created": created, "skipped": skipped, "errors": errors, "calls": calls, "seconds": round(time.time() - t0, 1), "stocks": total, "market": mctx}
        run.status = ForecastRun.Status.DONE
    except Exception:
        run.status = ForecastRun.Status.FAILED
        run.log = traceback.format_exc()[-4000:]
    run.finished_at = timezone.now()
    run.save()
    return run


def start(market: str, universe: str = "app", user=None, symbols: list[str] | None = None, force: bool = False, background: bool = True) -> ForecastRun:
    with _lock:
        stale = timezone.now() - timedelta(hours=3)
        ForecastRun.objects.filter(status=ForecastRun.Status.RUNNING, started_at__lt=stale).update(status=ForecastRun.Status.FAILED, log="Interrupted (server restart or timeout).", finished_at=timezone.now())
        if ForecastRun.objects.filter(market=market, status__in=[ForecastRun.Status.RUNNING, ForecastRun.Status.QUEUED]).exists():
            raise RuntimeError("A forecast run is already in progress for this market.")
        run = ForecastRun.objects.create(market=market, universe=universe, started_by=user)
    if not background:
        return execute(run, symbols, force)

    def _work():
        try:
            execute(run, symbols, force)
        finally:
            close_old_connections()

    threading.Thread(target=_work, name=f"forecast-{run.pk}", daemon=True).start()
    return run


# --------------------------------------------------------------------------- outcomes
def resolve_pending(market: str | None = None, limit: int = 5000) -> int:
    """Write the realised next session next to every forecast whose next session has closed. A forecast is
    never changed otherwise."""
    from apps.marketdata.models import DailyBar

    qs = SessionForecast.objects.filter(resolved_at__isnull=True)
    if market:
        qs = qs.filter(market=market)
    done = 0
    for f_ in qs.order_by("as_of")[:limit]:
        if f_.next_session > last_completed_session(f_.market):
            continue
        bar = DailyBar.objects.filter(instrument__symbol=f_.symbol, date__gt=f_.as_of, provisional=False).order_by("date").values_list("date", "open", "high", "low", "close").first()
        if not bar:
            continue
        d, o, h, l, c = bar
        if d > f_.next_session + timedelta(days=7):
            continue  # a long gap means missing data, not an outcome
        inst = Instrument.objects.filter(symbol=f_.symbol).first()
        # Bring the stored prices into the terms of the realised bar (a split or demerger on the next session would
        # otherwise score as a crash), add dividends paid on the way (total return), and charge slippage on market exits.
        factor = split_factor(inst, f_.as_of, d) if inst else 1.0
        divs = dividends_between(inst, f_.as_of, d) if inst else 0.0
        hist = list(DailyBar.objects.filter(instrument=inst, date__lte=f_.as_of, provisional=False).order_by("-date").values_list("high", "low", "close", "volume")[:20]) if inst else []
        hs = Series(f_.symbol, "", "", "", 0.05, 1)
        for hh, ll, cc, vv in reversed(hist):
            hs.h.append(hh); hs.l.append(ll); hs.c.append(cc); hs.v.append(vv or 0)
        slip = plan_slippage(hs, len(hs) - 1) if len(hs) else 0.0
        close0, entry, stop, target = (x * factor for x in (f_.close, f_.entry, f_.stop, f_.target))
        po = _plan_outcome(entry, stop, target, o, h, l, c, plan_costs(f_.market), slip=slip)
        f_.actual_date, f_.actual_open, f_.actual_high, f_.actual_low, f_.actual_close = d, o, h, l, c
        f_.actual_return = (c + divs) / close0 - 1
        f_.correct = (f_.actual_return > 0) == (f_.prob_up >= 0.5)
        f_.inside_range = f_.p10 <= f_.actual_return <= f_.p90
        f_.plan_filled = po["filled"]
        f_.plan_exit_reason = po["reason"]
        f_.plan_net_return = po["net"]
        f_.resolved_at = timezone.now()
        f_.payload = {**(f_.payload or {}), "resolution": {"adjustFactor": factor, "dividends": divs, "slippage": slip, "totalReturn": True, "conservativeTarget": True}}
        retry_locked(lambda: f_.save(update_fields=["actual_date", "actual_open", "actual_high", "actual_low", "actual_close", "actual_return", "correct",
                                                    "inside_range", "plan_filled", "plan_exit_reason", "plan_net_return", "resolved_at", "payload"]))
        done += 1
    return done


def summary(market: str) -> dict:
    """Measured record of every stored forecast whose outcome is known: this is the only accuracy figure the UI
    is allowed to headline."""
    qs = SessionForecast.objects.filter(market=market, resolved_at__isnull=False)
    rows = list(qs.values_list("prob_up", "actual_return", "correct", "inside_range", "call", "tier", "plan_filled", "plan_net_return", "median"))
    n = len(rows)
    out: dict = {"resolved": n, "pending": SessionForecast.objects.filter(market=market, resolved_at__isnull=True).count()}
    if not n:
        out["note"] = "No forecast has been scored yet. Outcomes are written after the next session closes."
        return out
    hits = sum(1 for r in rows if r[2])
    lo, hi = M.wilson(hits, n)
    ups = sum(1 for r in rows if r[1] > 0)
    base = ups / n
    brier = sum((r[0] - (1 if r[1] > 0 else 0)) ** 2 for r in rows) / n
    brier_base = sum((base - (1 if r[1] > 0 else 0)) ** 2 for r in rows) / n
    out.update({
        "hitRate": hits / n, "hitRateCI": [lo, hi], "baseRate": max(base, 1 - base), "upShare": base,
        "brier": brier, "brierBase": brier_base, "skill": (1 - brier / brier_base) if brier_base else None,
        "coverage80": sum(1 for r in rows if r[3]) / n, "mae": sum(abs((r[8] or 0) - r[1]) for r in rows) / n,
    })
    by_tier = {}
    for tier in TIERS:
        sub = [r for r in rows if r[5] == tier]
        if sub:
            k = sum(1 for r in sub if r[2])
            by_tier[tier] = {"n": len(sub), "hitRate": k / len(sub), "hitRateCI": list(M.wilson(k, len(sub)))}
    out["byTier"] = by_tier
    conf = {f"{lo:.2f}-{min(hi, 1.0):.2f}": {"n": 0, "correct": 0} for lo, hi in CONF_BINS}
    for r in rows:
        b = conf[conf_bin(r[0])]
        b["n"] += 1
        b["correct"] += 1 if r[2] else 0
    out["byConfidence"] = [{"bin": k, **v, "hitRate": v["correct"] / v["n"] if v["n"] else None,
                            "hitRateCI": list(M.wilson(v["correct"], v["n"])) if v["n"] else None} for k, v in conf.items()]
    buys = [r for r in rows if r[4] == "BUY"]
    filled = [r for r in buys if r[6]]
    wins = sum(1 for r in filled if (r[7] or 0) > 0)
    out["buyCalls"] = {"n": len(buys), "filled": len(filled), "winRate": wins / len(filled) if filled else None,
                       "winRateCI": list(M.wilson(wins, len(filled))) if filled else None,
                       "avgNetReturn": sum(r[7] or 0 for r in filled) / len(filled) if filled else None,
                       "sumNetReturn": sum(r[7] or 0 for r in filled) if filled else None,
                       "directionHitRate": sum(1 for r in buys if r[2]) / len(buys) if buys else None}
    avoids = [r for r in rows if r[4] == "AVOID"]
    out["avoidCalls"] = {"n": len(avoids), "avgNextReturn": sum(r[1] for r in avoids) / len(avoids) if avoids else None,
                         "directionHitRate": sum(1 for r in avoids if r[2]) / len(avoids) if avoids else None}
    # WAIT is a call too: "no edge, stand aside". It is right when the session stayed inside the range and no money
    # was left on the table; tracked so the honest answer is rewarded rather than hidden.
    waits = [r for r in rows if r[4] == "WAIT"]
    out["waitCalls"] = {"n": len(waits), "avgNextReturn": sum(r[1] for r in waits) / len(waits) if waits else None,
                        "avgAbsReturn": sum(abs(r[1]) for r in waits) / len(waits) if waits else None,
                        "coverage80": sum(1 for r in waits if r[3]) / len(waits) if waits else None,
                        "directionHitRate": sum(1 for r in waits if r[2]) / len(waits) if waits else None}
    if n < 100:
        out["note"] = f"Only {n} scored forecasts so far; the confidence interval is wide. Judge the record after a few hundred."
    return out

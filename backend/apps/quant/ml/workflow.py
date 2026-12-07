"""The ML4T workflow (Jansen ch. 8, applied in ch. 11–12): pooled feature panel → point-in-time labels → purged
cross-validation of a model zoo → ranking signal → strategy.

* `panel_rows`: one row per (session, stock) with the alpha factors of `ml.factors` as features and the h-session
  forward return as the label; features and labels can be ranked within each session (the chapter's cross-sectional
  framing) so pooled models learn relative, not absolute, returns.
* `MODELS`: the model zoo — ridge, lasso, random forest, gradient boosting (classification on the sign and regression
  on the ranked return).
* `cross_validate`: purged, embargoed K-fold over sessions; reports the daily IC (mean, std, IR, t), RMSE, sign hit
  rate and AUC per fold and overall, plus feature importances where the model has them.
* `MLRanker`: fits a model on the trailing window at each rebalance date (training rows limited to labels that were
  known at that date, with an embargo) and scores the cross-section; this is what the `ml_rank` strategy family and
  the decision engine call. Training rows are subsampled to a fixed budget so a fit costs a bounded number of
  seconds in pure Python.

No Django imports: the Series objects come from `apps.quant.data`, but only their lists are used here.
"""

from __future__ import annotations

import math
import random
from datetime import date

from . import cv as CV
from . import factors as FA
from . import linalg as LA
from . import linear as LIN
from . import trees as TR

# Feature subset for pooled models: fast to compute, defined for every stock, covering the book's factor groups.
DEFAULT_KEYS = ["mom_1m", "mom_3m", "mom_6m", "mom_12m_skip", "rev_1w", "vol_20", "vol_60", "beta_60", "size_tv", "amihud",
                "rsi_14", "macd_hist", "bb_pctb", "stoch_k", "adx_14", "obv_slope", "kalman_dev", "dist_sma200", "high_252"]
MODELS = ["ridge", "lasso", "rf", "gbm"]
MODEL_LABELS = {"ridge": "Ridge regression", "lasso": "Lasso regression", "rf": "Random forest", "gbm": "Gradient boosting"}
MAX_TRAIN_ROWS = 6000


def cs_rank(values: list[float]) -> list[float]:
    """Cross-sectional percentile rank in [−0.5, 0.5]."""
    n = len(values)
    if n < 2:
        return [0.0] * n
    r = LA.rank(values)
    return [(x - 1) / (n - 1) - 0.5 for x in r]


class Panel:
    """Per-symbol factor lists and forward returns, indexed by session date."""

    def __init__(self, series_list: list, bench, horizon: int, keys: list[str] | None = None, fundamentals: dict | None = None):
        self.keys = keys or DEFAULT_KEYS
        self.horizon = horizon
        self.symbols = []
        self.data: dict[str, dict] = {}
        for s in series_list:
            f = FA.compute_factors(s, bench, (fundamentals or {}).get(s.symbol))
            n = len(s.c)
            fwd = [s.c[i + horizon] / s.c[i] - 1 if i + horizon < n and s.c[i] > 0 else None for i in range(n)]
            self.data[s.symbol] = {"idx": s.index_of(), "dates": s.dates, "f": [f[k] for k in self.keys], "fwd": fwd, "n": n, "v": s.v}
            self.symbols.append(s.symbol)

    def cross_section(self, d: date, need_label: bool = True) -> list[tuple[str, list[float], float | None]]:
        """(symbol, features, forward return) for every stock with complete features on date d."""
        out = []
        for sym in self.symbols:
            rec = self.data[sym]
            i = rec["idx"].get(d)
            if i is None or rec["v"][i] <= 0:
                continue
            x = [col[i] for col in rec["f"]]
            if any(v is None or not math.isfinite(v) for v in x):
                continue
            y = rec["fwd"][i]
            if need_label and y is None:
                continue
            out.append((sym, x, y))
        return out

    def rows(self, dates: list[date], rank_features: bool = True, rank_label: bool = True, min_stocks: int = 10) -> list[dict]:
        """One record per session with ranked (or raw) features and labels."""
        out = []
        for d in dates:
            cs = self.cross_section(d)
            if len(cs) < min_stocks:
                continue
            X = [x for _, x, _ in cs]
            y = [v for _, _, v in cs]
            if rank_features:
                cols = [cs_rank([x[j] for x in X]) for j in range(len(self.keys))]
                X = [[cols[j][i] for j in range(len(self.keys))] for i in range(len(X))]
            yr = cs_rank(y) if rank_label else y
            out.append({"date": d, "symbols": [s for s, _, _ in cs], "X": X, "y": yr, "yRaw": y})
        return out


# --------------------------------------------------------------------------- model zoo
def make_model(name: str, task: str = "reg", seed: int = 0, size: str = "small"):
    big = size == "large"
    if name == "ridge":
        return _Linear("ridge", lam=10.0)
    if name == "lasso":
        return _Linear("lasso", lam=0.002)
    if name == "rf":
        return TR.RandomForest(n_trees=40 if big else 25, max_depth=5 if big else 4, min_leaf=30, task=task, max_features="third", bins=16, seed=seed)
    if name == "gbm":
        return TR.GradientBoosting(n_estimators=80 if big else 40, learning_rate=0.08, max_depth=3, min_leaf=40, subsample=0.7, colsample=0.8, task=task, bins=16, seed=seed,
                                   early_stopping=8 if big else 0)
    raise ValueError(name)


class _Linear:
    def __init__(self, kind: str, lam: float):
        self.kind, self.lam, self.model = kind, lam, None
        self.importances: list[float] = []

    def fit(self, X, y):
        self.model = LIN.ridge(X, y, self.lam) if self.kind == "ridge" else LIN.lasso(X, y, self.lam)
        tot = sum(abs(c) for c in self.model.coef) or 1.0
        self.importances = [abs(c) / tot for c in self.model.coef]
        return self

    def predict(self, X):
        return self.model.predict(X)


# --------------------------------------------------------------------------- cross-validation of the zoo
def cross_validate(records: list[dict], model_name: str, n_folds: int = 5, horizon: int = 5, embargo: int | None = None, seed: int = 0,
                   max_rows: int = MAX_TRAIN_ROWS, task: str = "reg") -> dict:
    """Purged K-fold over sessions. Each record is one session; a session's label window ends `horizon` sessions
    later, so training sessions whose window overlaps the test block are purged and `embargo` more are dropped."""
    T = len(records)
    if T < n_folds * 4:
        return {"model": model_name, "error": f"Only {T} sessions; need {n_folds * 4}+."}
    embargo = horizon if embargo is None else embargo
    label_end = [min(T - 1, i + horizon) for i in range(T)]
    folds = CV.purged_kfold(T, n_folds, label_end, embargo)
    rng = random.Random(seed)
    fold_out = []
    all_ic: list[float] = []
    all_pred: list[float] = []
    all_y: list[float] = []
    importances: list[list[float]] = []
    for k, (train, test) in enumerate(folds):
        X, y = [], []
        for i in train:
            r = records[i]
            X.extend(r["X"])
            y.extend(r["y"] if task == "reg" else [1.0 if v > 0 else 0.0 for v in r["yRaw"]])
        if len(X) > max_rows:
            pick = rng.sample(range(len(X)), max_rows)
            X = [X[i] for i in pick]
            y = [y[i] for i in pick]
        if len(X) < 50:
            continue
        model = make_model(model_name, task, seed + k)
        model.fit(X, y)
        ics, hits, n_test = [], 0, 0
        preds, acts = [], []
        for i in test:
            r = records[i]
            p = model.predict(r["X"])
            icv = LA.spearman(p, r["yRaw"])
            if icv is not None:
                ics.append(icv)
            for pv, yv in zip(p, r["yRaw"]):
                preds.append(pv)
                acts.append(yv)
                thr = 0.5 if task == "clf" else 0.0
                hits += (pv > thr) == (yv > 0)
                n_test += 1
        if not ics:
            continue
        m, sd = LA.mean(ics), LA.std(ics)
        fold_out.append({"fold": k, "trainRows": len(X), "testSessions": len(test), "icMean": m, "icStd": sd, "icIR": m / sd if sd > 0 else None,
                         "hitRate": hits / n_test if n_test else None, "auc": LIN.auc(preds, [1 if a > 0 else 0 for a in acts]),
                         "rmse": LIN.rmse(preds, acts) if task == "reg" else None})
        all_ic.extend(ics)
        all_pred.extend(preds)
        all_y.extend(acts)
        if getattr(model, "importances", None):
            importances.append(list(model.importances))
    if not all_ic:
        return {"model": model_name, "error": "No fold produced a test IC."}
    m, sd = LA.mean(all_ic), LA.std(all_ic)
    imp = [LA.mean([row[j] for row in importances]) for j in range(len(importances[0]))] if importances else None
    return {"model": model_name, "label": MODEL_LABELS.get(model_name, model_name), "task": task, "folds": fold_out,
            "icMean": m, "icStd": sd, "icIR": m / sd if sd > 0 else None, "icT": m / sd * math.sqrt(len(all_ic)) if sd > 0 else None,
            "icPositiveShare": sum(1 for v in all_ic if v > 0) / len(all_ic), "sessions": len(all_ic),
            "hitRate": sum(1 for p, a in zip(all_pred, all_y) if (p > (0.5 if task == "clf" else 0.0)) == (a > 0)) / len(all_y),
            "auc": LIN.auc(all_pred, [1 if a > 0 else 0 for a in all_y]), "importances": imp}


def quantile_spread(records: list[dict], predictions: list[list[float]], q: int = 5) -> dict:
    """Mean raw forward return of the top and bottom prediction quintile across sessions (long-short spread)."""
    tops, bottoms = [], []
    for r, p in zip(records, predictions):
        if len(p) < q * 2:
            continue
        labels = FA.quantile_labels(p, q)
        t = [y for y, l in zip(r["yRaw"], labels) if l == q]
        b = [y for y, l in zip(r["yRaw"], labels) if l == 1]
        if t and b:
            tops.append(LA.mean(t))
            bottoms.append(LA.mean(b))
    if not tops:
        return {}
    return {"topMean": LA.mean(tops), "bottomMean": LA.mean(bottoms), "spread": LA.mean(tops) - LA.mean(bottoms), "periods": len(tops)}


# --------------------------------------------------------------------------- live / backtest ranker
class MLRanker:
    """Fits `model` at a rebalance date on the trailing `train_window` sessions (labels known by then, with an embargo
    of `horizon` sessions) and returns cross-sectional scores. Caches the last fit so repeated calls on the same
    date are free."""

    def __init__(self, panel: Panel, model: str, horizon: int, train_window: int = 504, seed: int = 0, max_rows: int = MAX_TRAIN_ROWS):
        self.panel, self.model_name, self.horizon, self.train_window, self.seed, self.max_rows = panel, model, horizon, train_window, seed, max_rows
        self.last: tuple | None = None
        self.fits = 0

    def scores(self, calendar: list[date], t: int) -> list[tuple[float, str]]:
        d = calendar[t]
        if self.last and self.last[0] == d:
            return self.last[1]
        # training sessions: labels must have resolved by d: session index u with u + horizon <= t - 1 (embargo = horizon).
        # Sessions are sampled every `horizon` steps so labels do not overlap (Jansen ch. 6: overlapping labels are
        # serially correlated and overstate the sample size).
        hi = t - 2 * self.horizon
        lo = max(0, hi - self.train_window)
        if hi - lo < 60:
            return []
        rng = random.Random(self.seed + t)
        step = max(1, self.horizon)
        X, y = [], []
        for u in range(lo, hi, step):
            cs = self.panel.cross_section(calendar[u])
            if len(cs) < 10:
                continue
            cols = [cs_rank([x[j] for _, x, _ in cs]) for j in range(len(self.panel.keys))]
            yr = cs_rank([v for _, _, v in cs])
            for i in range(len(cs)):
                X.append([cols[j][i] for j in range(len(cols))])
                y.append(yr[i])
        if len(X) < 200:
            return []
        if len(X) > self.max_rows:
            pick = rng.sample(range(len(X)), self.max_rows)
            X = [X[i] for i in pick]
            y = [y[i] for i in pick]
        model = make_model(self.model_name, "reg", self.seed)
        model.fit(X, y)
        self.fits += 1
        today = self.panel.cross_section(d, need_label=False)
        if len(today) < 10:
            self.last = (d, [])
            return []
        cols = [cs_rank([x[j] for _, x, _ in today]) for j in range(len(self.panel.keys))]
        Xt = [[cols[j][i] for j in range(len(cols))] for i in range(len(today))]
        pred = model.predict(Xt)
        out = sorted(((p, sym) for p, (sym, _, _) in zip(pred, today)), reverse=True)
        self.last = (d, out)
        return out

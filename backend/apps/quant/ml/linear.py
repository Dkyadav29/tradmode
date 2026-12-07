"""Linear models for return forecasting (Jansen ch. 7).

* `ols`: multiple regression with the diagnostics the chapter walks through — R², adjusted R², t-statistics and
  p-values, Durbin-Watson (serial correlation), Breusch-Pagan (heteroskedasticity), Jarque-Bera (residual normality),
  variance inflation factors and the condition number (multicollinearity).
* `ridge`, `lasso`, `elastic_net`: shrinkage by closed form (ridge) or cyclic coordinate descent (lasso / elastic
  net) on standardised features, with `lasso_path` for the coefficient path the book plots.
* `logistic`: L2-penalised logistic regression by Newton's method, with `auc` for evaluation.
* `fama_macbeth`: two-pass cross-sectional regressions for factor risk premia, with t-statistics on the time series
  of estimates.
* `ic`, `rmse`, `r2`: the evaluation metrics used to compare signals.

All inputs are plain lists; X rows may include a leading 1.0 for the intercept (ols) or not (the shrinkage models
add their own unpenalised intercept).
"""

from __future__ import annotations

import math
from operator import mul

from ..stats import solve
from . import dist as D
from . import linalg as LA


# --------------------------------------------------------------------------- metrics
def rmse(pred: list[float], actual: list[float]) -> float:
    n = len(pred)
    return math.sqrt(sum((p - a) ** 2 for p, a in zip(pred, actual)) / n) if n else float("nan")


def r2(pred: list[float], actual: list[float]) -> float | None:
    n = len(actual)
    if n < 2:
        return None
    m = sum(actual) / n
    ss_tot = sum((a - m) ** 2 for a in actual)
    ss_res = sum((a - p) ** 2 for p, a in zip(pred, actual))
    return 1 - ss_res / ss_tot if ss_tot > 0 else None


def ic(pred: list[float], actual: list[float]) -> float | None:
    """Information coefficient = Spearman rank correlation of predictions and outcomes."""
    return LA.spearman(pred, actual)


def auc(scores: list[float], labels: list[int]) -> float | None:
    """Area under the ROC curve by the rank (Mann-Whitney) formula; ties get half credit."""
    pos = [s for s, y in zip(scores, labels) if y]
    neg = [s for s, y in zip(scores, labels) if not y]
    if not pos or not neg:
        return None
    ranks = LA.rank(scores)
    sum_pos = sum(r for r, y in zip(ranks, labels) if y)
    n1, n0 = len(pos), len(neg)
    return (sum_pos - n1 * (n1 + 1) / 2) / (n1 * n0)


def accuracy(pred_labels: list[int], labels: list[int]) -> float:
    return sum(1 for p, y in zip(pred_labels, labels) if p == y) / len(labels) if labels else float("nan")


def confusion(pred_labels: list[int], labels: list[int]) -> dict:
    tp = sum(1 for p, y in zip(pred_labels, labels) if p and y)
    tn = sum(1 for p, y in zip(pred_labels, labels) if not p and not y)
    fp = sum(1 for p, y in zip(pred_labels, labels) if p and not y)
    fn = sum(1 for p, y in zip(pred_labels, labels) if not p and y)
    prec = tp / (tp + fp) if tp + fp else None
    rec = tp / (tp + fn) if tp + fn else None
    return {"tp": tp, "tn": tn, "fp": fp, "fn": fn, "precision": prec, "recall": rec,
            "f1": (2 * prec * rec / (prec + rec)) if prec and rec else None}


# --------------------------------------------------------------------------- OLS with diagnostics
def ols(y: list[float], X: list[list[float]], names: list[str] | None = None, intercept_included: bool = True) -> dict:
    n, k = len(y), len(X[0])
    XtX = [[sum(X[i][a] * X[i][b] for i in range(n)) for b in range(k)] for a in range(k)]
    Xty = [sum(X[i][a] * y[i] for i in range(n)) for a in range(k)]
    beta = solve(XtX, Xty)
    fitted = [sum(map(mul, beta, row)) for row in X]
    resid = [yi - fi for yi, fi in zip(y, fitted)]
    dof = n - k
    s2 = sum(r * r for r in resid) / dof if dof > 0 else float("nan")
    inv = LA.inverse(XtX)
    se = [math.sqrt(max(0.0, s2 * inv[a][a])) for a in range(k)]
    t = [b / s if s > 0 else None for b, s in zip(beta, se)]
    p = [D.t_two_sided_p(tt, dof) if tt is not None and dof > 0 else None for tt in t]
    ybar = sum(y) / n
    ss_tot = sum((v - ybar) ** 2 for v in y)
    ss_res = sum(r * r for r in resid)
    r2_ = 1 - ss_res / ss_tot if ss_tot > 0 else None
    adj = 1 - (1 - r2_) * (n - 1) / dof if r2_ is not None and dof > 0 else None
    # Durbin-Watson
    dw = sum((resid[i] - resid[i - 1]) ** 2 for i in range(1, n)) / ss_res if ss_res > 0 else None
    # Breusch-Pagan: regress squared residuals on X, LM = n·R²
    bp = None
    if k > 1 and dof > 0:
        e2 = [r * r for r in resid]
        try:
            g = solve([[sum(X[i][a] * X[i][b] for i in range(n)) for b in range(k)] for a in range(k)], [sum(X[i][a] * e2[i] for i in range(n)) for a in range(k)])
            fit2 = [sum(map(mul, g, row)) for row in X]
            m2 = sum(e2) / n
            tot2 = sum((v - m2) ** 2 for v in e2)
            r2b = 1 - sum((a - b) ** 2 for a, b in zip(e2, fit2)) / tot2 if tot2 > 0 else 0.0
            lm = n * r2b
            bp = {"lm": lm, "pValue": D.chi2_sf(lm, k - 1 if intercept_included else k)}
        except Exception:
            bp = None
    # Jarque-Bera
    jb = None
    if n > 7:
        m = sum(resid) / n
        sd = math.sqrt(sum((r - m) ** 2 for r in resid) / n)
        if sd > 0:
            sk = sum(((r - m) / sd) ** 3 for r in resid) / n
            ku = sum(((r - m) / sd) ** 4 for r in resid) / n
            stat = n / 6 * (sk * sk + (ku - 3) ** 2 / 4)
            jb = {"stat": stat, "pValue": D.chi2_sf(stat, 2), "skew": sk, "kurtosis": ku}
    # VIF and condition number on the non-intercept columns
    cols = list(range(1 if intercept_included else 0, k))
    vif: dict[str, float | None] = {}
    cond = None
    if len(cols) >= 2:
        for a in cols:
            others = [c for c in cols if c != a]
            Xo = [[1.0] + [row[c] for c in others] for row in X]
            ya = [row[a] for row in X]
            try:
                r = _plain_ols(ya, Xo)
                vif[(names[a] if names else f"x{a}")] = 1 / (1 - r) if r is not None and r < 1 else None
            except Exception:
                vif[(names[a] if names else f"x{a}")] = None
        Z, _, _ = LA.zscore_rows([[row[c] for c in cols] for row in X])
        G = [[sum(Z[i][a] * Z[i][b] for i in range(n)) / n for b in range(len(cols))] for a in range(len(cols))]
        vals, _ = LA.sym_eigen(G)
        if vals and vals[-1] > 0:
            cond = math.sqrt(vals[0] / vals[-1])
    f_stat = f_p = None
    if r2_ is not None and k > 1 and dof > 0 and r2_ < 1:
        q = k - 1 if intercept_included else k
        f_stat = (r2_ / q) / ((1 - r2_) / dof)
        f_p = D.f_sf(f_stat, q, dof)
    return {"beta": beta, "se": se, "t": t, "p": p, "names": names, "n": n, "k": k, "dof": dof, "resid": resid, "fitted": fitted,
            "r2": r2_, "adjR2": adj, "residStd": math.sqrt(s2) if s2 == s2 else None, "durbinWatson": dw, "breuschPagan": bp, "jarqueBera": jb,
            "vif": vif, "conditionNumber": cond, "fStat": f_stat, "fPValue": f_p,
            "aic": n * math.log(ss_res / n) + 2 * k if ss_res > 0 else None, "bic": n * math.log(ss_res / n) + k * math.log(n) if ss_res > 0 else None}


def _plain_ols(y: list[float], X: list[list[float]]) -> float | None:
    n, k = len(y), len(X[0])
    beta = solve([[sum(X[i][a] * X[i][b] for i in range(n)) for b in range(k)] for a in range(k)], [sum(X[i][a] * y[i] for i in range(n)) for a in range(k)])
    fitted = [sum(map(mul, beta, row)) for row in X]
    return r2(fitted, y)


# --------------------------------------------------------------------------- shrinkage
class LinearModel:
    """Fitted linear model on standardised features with an unpenalised intercept."""

    def __init__(self, coef: list[float], intercept: float, mu: list[float], sd: list[float], kind: str, lam: float, iters: int = 0):
        self.coef, self.intercept, self.mu, self.sd, self.kind, self.lam, self.iters = coef, intercept, mu, sd, kind, lam, iters

    def predict_one(self, x: list[float]) -> float:
        return self.intercept + sum(c * (v - m) / s for c, v, m, s in zip(self.coef, x, self.mu, self.sd))

    def predict(self, X: list[list[float]]) -> list[float]:
        return [self.predict_one(x) for x in X]

    @property
    def nonzero(self) -> int:
        return sum(1 for c in self.coef if abs(c) > 1e-12)


def _standardise(X: list[list[float]]) -> tuple[list[list[float]], list[float], list[float]]:
    return LA.zscore_rows(X)


def ridge(X: list[list[float]], y: list[float], lam: float = 1.0) -> LinearModel:
    Z, mu, sd = _standardise(X)
    n, k = len(Z), len(Z[0])
    ybar = sum(y) / n
    yc = [v - ybar for v in y]
    cols = [[z[j] for z in Z] for j in range(k)]
    G = [[sum(map(mul, cols[a], cols[b])) for b in range(k)] for a in range(k)]
    for a in range(k):
        G[a][a] += lam
    b = [sum(map(mul, cols[a], yc)) for a in range(k)]
    w = solve(G, b)
    return LinearModel(w, ybar, mu, sd, "ridge", lam)


def elastic_net(X: list[list[float]], y: list[float], lam: float = 0.01, l1_ratio: float = 1.0, iters: int = 200, tol: float = 1e-7) -> LinearModel:
    """Cyclic coordinate descent on ½·mean squared error + λ·(ρ‖w‖₁ + (1−ρ)/2 ‖w‖²). ρ = 1 is the lasso."""
    Z, mu, sd = _standardise(X)
    n, k = len(Z), len(Z[0])
    ybar = sum(y) / n
    r = [v - ybar for v in y]  # residual with w = 0
    cols = [[z[j] for z in Z] for j in range(k)]
    norms = [sum(c * c for c in col) / n for col in cols]
    w = [0.0] * k
    l1, l2 = lam * l1_ratio, lam * (1 - l1_ratio)
    it = 0
    for it in range(1, iters + 1):
        max_delta = 0.0
        for j in range(k):
            if norms[j] == 0:
                continue
            col = cols[j]
            wj = w[j]
            rho = sum(map(mul, col, r)) / n + norms[j] * wj
            new = _soft(rho, l1) / (norms[j] + l2)
            if new != wj:
                d = new - wj
                for i in range(n):
                    r[i] -= d * col[i]
                w[j] = new
                max_delta = max(max_delta, abs(d))
        if max_delta < tol:
            break
    return LinearModel(w, ybar, mu, sd, "lasso" if l1_ratio == 1.0 else "elastic_net", lam, it)


def lasso(X: list[list[float]], y: list[float], lam: float = 0.01, iters: int = 200) -> LinearModel:
    return elastic_net(X, y, lam, 1.0, iters)


def _soft(x: float, t: float) -> float:
    return math.copysign(max(abs(x) - t, 0.0), x)


def lasso_path(X: list[list[float]], y: list[float], lambdas: list[float]) -> list[dict]:
    out = []
    for lam in sorted(lambdas, reverse=True):
        m = lasso(X, y, lam)
        out.append({"lambda": lam, "coef": m.coef, "nonzero": m.nonzero})
    return out


def cv_lambda(X: list[list[float]], y: list[float], lambdas: list[float], splits: list[tuple[list[int], list[int]]], kind: str = "lasso") -> dict:
    """Pick λ by cross-validated IC (the book's choice of score for return forecasts) and RMSE."""
    rows = []
    for lam in lambdas:
        ics, errs = [], []
        for tr, te in splits:
            if len(tr) < 10 or len(te) < 5:
                continue
            Xt, yt = [X[i] for i in tr], [y[i] for i in tr]
            m = lasso(Xt, yt, lam) if kind == "lasso" else ridge(Xt, yt, lam)
            pred = m.predict([X[i] for i in te])
            act = [y[i] for i in te]
            v = ic(pred, act)
            if v is not None:
                ics.append(v)
            errs.append(rmse(pred, act))
        rows.append({"lambda": lam, "icMean": LA.mean(ics) if ics else None, "icStd": LA.std(ics) if len(ics) > 1 else 0.0, "rmse": LA.mean(errs) if errs else None, "folds": len(ics)})
    best = max((r for r in rows if r["icMean"] is not None), key=lambda r: r["icMean"], default=None)
    return {"rows": rows, "best": best}


# --------------------------------------------------------------------------- logistic regression
class LogisticModel:
    def __init__(self, w: list[float], mu: list[float], sd: list[float], l2: float, iters: int):
        self.w, self.mu, self.sd, self.l2, self.iters = w, mu, sd, l2, iters

    def predict_proba_one(self, x: list[float]) -> float:
        z = self.w[0] + sum(wj * (v - m) / s for wj, v, m, s in zip(self.w[1:], x, self.mu, self.sd))
        z = max(-30.0, min(30.0, z))
        return 1.0 / (1.0 + math.exp(-z))

    def predict_proba(self, X: list[list[float]]) -> list[float]:
        return [self.predict_proba_one(x) for x in X]

    @property
    def coef(self) -> list[float]:
        return self.w[1:]


def logistic(X: list[list[float]], y: list[int], l2: float = 1.0, iters: int = 12) -> LogisticModel:
    """Newton's method on the L2-penalised log-likelihood (intercept unpenalised); the same estimator as a MAP
    Bayesian logistic regression with a Gaussian prior of variance 1/l2 on the coefficients (book ch. 10)."""
    Z, mu, sd = _standardise(X)
    n, k = len(Z), len(Z[0]) + 1
    cols = [[1.0] * n] + [[z[j] for z in Z] for j in range(k - 1)]
    w = [0.0] * k
    ys = [1.0 if v else 0.0 for v in y]
    it = 0
    for it in range(1, iters + 1):
        p = [1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, w[0] + sum(map(mul, w[1:], zi)))))) for zi in Z]
        e = [pi - yi for pi, yi in zip(p, ys)]
        wgt = [pi * (1.0 - pi) for pi in p]
        g = [sum(map(mul, cols[a], e)) for a in range(k)]
        H = [[0.0] * k for _ in range(k)]
        for a in range(k):
            ca = list(map(mul, cols[a], wgt))
            for c in range(a, k):
                H[a][c] = H[c][a] = sum(map(mul, ca, cols[c]))
        for a in range(1, k):
            g[a] += l2 * w[a]
            H[a][a] += l2
        step = solve(H, g)
        w = [wi - si for wi, si in zip(w, step)]
        if max(abs(s_) for s_ in step) < 1e-7:
            break
    return LogisticModel(w, mu, sd, l2, it)


def log_loss(p: list[float], y: list[int]) -> float:
    eps = 1e-12
    return -sum(math.log(max(eps, pi)) if yi else math.log(max(eps, 1 - pi)) for pi, yi in zip(p, y)) / len(y)


# --------------------------------------------------------------------------- Fama-MacBeth
def fama_macbeth(cross_sections: list[tuple], names: list[str]) -> dict:
    """`cross_sections`: list over dates of (date, [(y_i, [x_i1, ..., x_ik])...]). First pass: one OLS per date of
    returns on exposures (with an intercept) → the period's factor premia. Second pass: the time-series mean of each
    premium and its t-statistic (mean / (std / √T)); Newey-West (lag 1) standard errors are reported alongside."""
    T_est: list[list[float]] = []
    dates = []
    for d, rows in cross_sections:
        if len(rows) < len(names) + 5:
            continue
        y = [r[0] for r in rows]
        X = [[1.0] + list(r[1]) for r in rows]
        try:
            n, k = len(y), len(X[0])
            beta = solve([[sum(X[i][a] * X[i][b] for i in range(n)) for b in range(k)] for a in range(k)], [sum(X[i][a] * y[i] for i in range(n)) for a in range(k)])
        except Exception:
            continue
        T_est.append(beta)
        dates.append(d)
    if len(T_est) < 3:
        return {"periods": len(T_est), "note": "Too few cross-sections."}
    T = len(T_est)
    out = []
    for j, nm in enumerate(["alpha"] + list(names)):
        series = [b[j] for b in T_est]
        m = LA.mean(series)
        sd = LA.std(series)
        se = sd / math.sqrt(T) if sd > 0 else 0.0
        # Newey-West with one lag
        dev = [s - m for s in series]
        g0 = sum(x * x for x in dev) / T
        g1 = sum(dev[t] * dev[t - 1] for t in range(1, T)) / T
        nw = math.sqrt(max(0.0, (g0 + 2 * 0.5 * g1) / T))
        t = m / se if se > 0 else None
        out.append({"factor": nm, "premium": m, "se": se, "t": t, "pValue": D.t_two_sided_p(t, T - 1) if t is not None else None,
                    "seNeweyWest": nw, "tNeweyWest": m / nw if nw > 0 else None, "positiveShare": sum(1 for s in series if s > 0) / T})
    return {"periods": T, "from": str(dates[0]), "to": str(dates[-1]), "premia": out}


# --------------------------------------------------------------------------- factor models (CAPM / Fama-French style)
def factor_model(stock_rets: list[float], factor_rets: list[list[float]], names: list[str], rf: float = 0.0) -> dict:
    """Time-series regression of a stock's excess returns on factor returns (CAPM when one factor). `factor_rets[t]`
    is the list of factor returns at time t."""
    y = [r - rf for r in stock_rets]
    X = [[1.0] + list(f) for f in factor_rets]
    res = ols(y, X, ["alpha"] + list(names))
    return {"alpha": res["beta"][0], "alphaT": res["t"][0], "betas": dict(zip(names, res["beta"][1:])), "betaT": dict(zip(names, res["t"][1:])),
            "r2": res["r2"], "adjR2": res["adjR2"], "n": res["n"], "durbinWatson": res["durbinWatson"], "residStd": res["residStd"]}

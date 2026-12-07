"""Time-series statistics for mean-reversion research (Chan, *Quantitative Trading*, ch. 7).

* `adf`            augmented Dickey-Fuller test: is a series stationary (integrated of order zero)?
* `cointegration`  Engle-Granger two-step: OLS hedge ratio, then an ADF test on the spread (Example 7.2).
* `ou_half_life`   Ornstein-Uhlenbeck half-life of a mean-reverting series (Example 7.5) — the robust estimate of
                   how long a mean-reversion position should take to pay off.
* `best_partner`   picks, for one stock, the sector peer whose spread with it is most clearly stationary.

Pure Python; no Django, no numpy. Regressions are small (3 regressors), so normal equations are fine.
"""

from __future__ import annotations

import math

# Dickey-Fuller critical values, regression with a constant and no trend (asymptotic, MacKinnon 1991).
ADF_CRIT = {0.01: -3.43, 0.05: -2.86, 0.10: -2.57}
# Engle-Granger residual-based test for two variables (asymptotic). Chan's finite-sample values for the GLD/GDX
# window were -3.819 / -3.343 / -3.042.
CADF_CRIT = {0.01: -3.90, 0.05: -3.34, 0.10: -3.04}


def solve(A: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting. A and b are copied."""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[piv] = M[piv], M[c]
        d = M[c][c] or 1e-12
        rc = M[c]
        for r in range(n):
            if r == c:
                continue
            f = M[r][c] / d
            if f == 0.0:
                continue
            rr = M[r]
            for k in range(c, n + 1):
                rr[k] -= f * rc[k]
    return [M[i][n] / (M[i][i] or 1e-12) for i in range(n)]


def ols(y: list[float], X: list[list[float]]) -> dict:
    """Ordinary least squares. X rows are the regressors for each observation (include 1.0 for an intercept)."""
    n, k = len(y), len(X[0])
    XtX = [[sum(X[i][a] * X[i][b] for i in range(n)) for b in range(k)] for a in range(k)]
    Xty = [sum(X[i][a] * y[i] for i in range(n)) for a in range(k)]
    beta = solve(XtX, Xty)
    resid = [y[i] - sum(beta[a] * X[i][a] for a in range(k)) for i in range(n)]
    dof = n - k
    s2 = sum(r * r for r in resid) / dof if dof > 0 else float("nan")
    inv_diag = []
    for a in range(k):
        e = [1.0 if i == a else 0.0 for i in range(k)]
        inv_diag.append(solve(XtX, e)[a])
    se = [math.sqrt(max(0.0, s2 * d)) for d in inv_diag]
    return {"beta": beta, "se": se, "resid": resid, "n": n, "s2": s2}


def adf(y: list[float], lags: int = 1) -> dict | None:
    """Augmented Dickey-Fuller t-statistic for γ in  Δy_t = a + γ·y_{t-1} + Σ δ_j Δy_{t-j} + ε.
    A clearly negative statistic (below the critical value) rejects the unit root, i.e. the series is stationary."""
    n = len(y)
    if n < lags + 30:
        return None
    rows, target = [], []
    for t in range(lags + 1, n):
        rows.append([1.0, y[t - 1]] + [y[t - j] - y[t - j - 1] for j in range(1, lags + 1)])
        target.append(y[t] - y[t - 1])
    r = ols(target, rows)
    gamma, se = r["beta"][1], r["se"][1]
    t = gamma / se if se > 0 else None
    return {"tstat": t, "gamma": gamma, "lags": lags, "n": len(target), "crit": ADF_CRIT,
            "stationary": t is not None and t < ADF_CRIT[0.05]}


def hedge_ratio(y: list[float], x: list[float]) -> tuple[float, float, list[float]]:
    """OLS y = alpha + beta·x. Returns (beta, alpha, spread = residuals)."""
    r = ols(y, [[1.0, xi] for xi in x])
    return r["beta"][1], r["beta"][0], r["resid"]


def ou_half_life(z: list[float]) -> float | None:
    """Fit dz_t = θ·(z_{t-1} − mean) + ε (Chan, Example 7.5). Half-life = −ln 2 / θ in sessions; None when θ ≥ 0,
    which means the series shows no mean reversion over the window."""
    n = len(z)
    if n < 20:
        return None
    mean = sum(z) / n
    xs = [z[i - 1] - mean for i in range(1, n)]
    dz = [z[i] - z[i - 1] for i in range(1, n)]
    sxx = sum(x * x for x in xs)
    if sxx <= 0:
        return None
    theta = sum(x * d for x, d in zip(xs, dz)) / sxx
    return -math.log(2) / theta if theta < 0 else None


def cointegration(y: list[float], x: list[float], lags: int = 1) -> dict | None:
    """Engle-Granger: hedge ratio by OLS, then ADF on the spread, judged against the two-variable critical values."""
    if len(y) != len(x) or len(y) < lags + 30:
        return None
    beta, alpha, spread = hedge_ratio(y, x)
    a = adf(spread, lags)
    if a is None or a["tstat"] is None:
        return None
    t = a["tstat"]
    return {"beta": beta, "alpha": alpha, "tstat": t, "crit": CADF_CRIT, "cointegrated": t < CADF_CRIT[0.05],
            "halfLife": ou_half_life(spread), "n": a["n"]}


def aligned(a_dates, a_vals, b_dates, b_vals, start=None, end=None) -> tuple[list, list[float], list[float]]:
    """Values of two series on their common dates within [start, end)."""
    bmap = dict(zip(b_dates, b_vals))
    ds, out_a, out_b = [], [], []
    for d, v in zip(a_dates, a_vals):
        if (start is not None and d < start) or (end is not None and d >= end):
            continue
        w = bmap.get(d)
        if w is not None:
            ds.append(d)
            out_a.append(v)
            out_b.append(w)
    return ds, out_a, out_b


def best_partner(target, peers: list, start=None, end=None, logs: dict | None = None, min_days: int = 250,
                 min_half_life: float = 2.0, max_half_life: float = 120.0, min_beta: float = 0.2, max_beta: float = 5.0) -> dict | None:
    """Engle-Granger screen of `target` against each peer (objects with .symbol, .dates, .c) on the window
    [start, end). Keeps the most negative ADF statistic that passes the 5% critical value, whose half-life is
    tradeable and whose log-price hedge ratio lies in [min_beta, max_beta]: a ratio near zero or negative means the
    "spread" is just the target's own price, not a relative-value relationship. `logs` caches log-price lists."""
    logs = logs if logs is not None else {}

    def lg(s):
        if s.symbol not in logs:
            logs[s.symbol] = [math.log(c) for c in s.c]
        return logs[s.symbol]

    best = None
    ly = lg(target)
    for p in peers:
        if p.symbol == target.symbol:
            continue
        ds, yy, xx = aligned(target.dates, ly, p.dates, lg(p), start, end)
        if len(ds) < min_days:
            continue
        r = cointegration(yy, xx)
        if r is None or not r["cointegrated"] or not (min_beta <= r["beta"] <= max_beta):
            continue
        hl = r["halfLife"]
        if hl is None or hl < min_half_life or hl > max_half_life:
            continue
        if best is None or r["tstat"] < best["tstat"]:
            best = {"symbol": p.symbol, "beta": r["beta"], "alpha": r["alpha"], "tstat": r["tstat"], "halfLife": hl,
                    "days": len(ds), "from": ds[0].isoformat(), "to": ds[-1].isoformat()}
    return best


def spread_series(target, partner, beta: float) -> list[float | None]:
    """log(target close) − beta·log(partner close) on every target bar, using the partner's latest close on or
    before that date (None until the partner has data). Causal: nothing after bar t is used."""
    pmap = dict(zip(partner.dates, partner.c))
    pdates = partner.dates
    out: list[float | None] = [None] * len(target.c)
    j, last = 0, None
    for i, d in enumerate(target.dates):
        while j < len(pdates) and pdates[j] <= d:
            last = pmap[pdates[j]]
            j += 1
        if last is not None and last > 0:
            out[i] = math.log(target.c[i]) - beta * math.log(last)
    return out

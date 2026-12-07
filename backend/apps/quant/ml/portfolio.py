"""Portfolio optimisation and performance evaluation (Jansen ch. 5, with the HRP of ch. 13).

Allocation methods on an estimated mean vector and covariance (all long-only, fully invested unless noted):
`equal_weight` (1/N), `min_variance`, `max_sharpe` (mean-variance, projected gradient on the simplex),
`efficient_frontier`, `risk_parity` (equal risk contribution by cyclical coordinate descent), `black_litterman`
(posterior expected returns from market equilibrium plus views, then max-Sharpe), `hrp_weights` and the Kelly rule
from `metrics`. `compare_allocations` runs them all through a monthly-rebalanced backtest on a return panel with
a rolling estimation window, which is the chapter's comparison of 1/N against the optimisers.

Performance evaluation (the pyfolio tear sheet): `tear_sheet` with annual return, volatility, Sharpe, Sortino,
Calmar, max drawdown and the drawdown periods table, rolling Sharpe and volatility, monthly return table, tail
ratio, VaR / CVaR, skew / kurtosis, plus `event_risk` for returns around dated events.
"""

from __future__ import annotations

import math
from datetime import date

from .. import metrics as M
from . import linalg as LA
from . import unsupervised as U

PERIODS = 252


# --------------------------------------------------------------------------- weights
def equal_weight(k: int) -> list[float]:
    return [1.0 / k] * k


def _project_simplex(v: list[float]) -> list[float]:
    """Euclidean projection onto {w ≥ 0, Σw = 1}."""
    u = sorted(v, reverse=True)
    css = 0.0
    rho = 0
    for i, x in enumerate(u, 1):
        css += x
        if x - (css - 1) / i > 0:
            rho = i
            theta = (css - 1) / i
    theta = (sum(u[:rho]) - 1) / rho if rho else 0.0
    return [max(0.0, x - theta) for x in v]


def _pgd(grad, k: int, iters: int = 2000, lr: float = 0.05, w0: list[float] | None = None) -> list[float]:
    w = w0 or equal_weight(k)
    for _ in range(iters):
        g = grad(w)
        w_new = _project_simplex([wi - lr * gi for wi, gi in zip(w, g)])
        if max(abs(a - b) for a, b in zip(w, w_new)) < 1e-9:
            w = w_new
            break
        w = w_new
    return w


def min_variance(cov: list[list[float]], long_only: bool = True) -> list[float]:
    k = len(cov)
    if not long_only:
        ones = [1.0] * k
        x = LA.matvec(LA.inverse(LA.nearest_psd(cov)), ones)
        s = sum(x)
        return [v / s for v in x]
    scale = max(1e-12, max(cov[i][i] for i in range(k)))
    C = [[v / scale for v in row] for row in cov]
    return _pgd(lambda w: [2 * v for v in LA.matvec(C, w)], k, lr=0.1)


def max_sharpe(mu: list[float], cov: list[list[float]], rf: float = 0.0, long_only: bool = True) -> list[float]:
    k = len(mu)
    ex = [m - rf for m in mu]
    if not long_only:
        x = LA.matvec(LA.inverse(LA.nearest_psd(cov)), ex)
        s = sum(x)
        return [v / s for v in x] if abs(s) > 1e-12 else equal_weight(k)
    if max(ex) <= 0:
        return min_variance(cov)
    scale = max(1e-12, max(cov[i][i] for i in range(k)))
    C = [[v / scale for v in row] for row in cov]
    mu_s = [m / math.sqrt(scale) for m in ex]

    def grad(w):
        cw = LA.matvec(C, w)
        var = LA.dot(w, cw)
        sd = math.sqrt(max(var, 1e-18))
        ret = LA.dot(mu_s, w)
        # d(−ret/sd)/dw = −(mu·sd − ret·cw/sd)/var
        return [-(m * sd - ret * c / sd) / max(var, 1e-18) for m, c in zip(mu_s, cw)]

    return _pgd(grad, k, iters=3000, lr=0.02)


def target_return(mu: list[float], cov: list[list[float]], target: float, penalty: float = 50.0) -> list[float]:
    k = len(mu)
    scale = max(1e-12, max(cov[i][i] for i in range(k)))
    C = [[v / scale for v in row] for row in cov]
    mu_s = [m / math.sqrt(scale) for m in mu]
    t_s = target / math.sqrt(scale)

    def grad(w):
        cw = LA.matvec(C, w)
        gap = LA.dot(mu_s, w) - t_s
        return [2 * c + 2 * penalty * gap * m for c, m in zip(cw, mu_s)]

    return _pgd(grad, k, iters=3000, lr=0.02)


def efficient_frontier(mu: list[float], cov: list[list[float]], points: int = 12) -> list[dict]:
    lo = LA.dot(min_variance(cov), mu)
    hi = max(mu)
    out = []
    for i in range(points):
        t = lo + (hi - lo) * i / (points - 1)
        w = target_return(mu, cov, t)
        out.append({"target": t, "return": LA.dot(w, mu), "vol": math.sqrt(max(LA.quad_form(w, cov), 0.0)), "weights": w})
    return out


def risk_parity(cov: list[list[float]], iters: int = 500) -> list[float]:
    """Equal risk contribution (Spinu-style cyclical coordinate descent): w_i ∝ b_i / (Σ_j C_ij w_j) with b = 1/k."""
    k = len(cov)
    w = [1.0 / k] * k
    b = 1.0 / k
    for _ in range(iters):
        changed = 0.0
        for i in range(k):
            cw = sum(cov[i][j] * w[j] for j in range(k) if j != i)
            # solve cov_ii w_i² + cw w_i − b σ² = 0 with σ² the current portfolio variance
            var = LA.quad_form(w, cov)
            disc = cw * cw + 4 * cov[i][i] * b * var
            new = (-cw + math.sqrt(max(disc, 0.0))) / (2 * cov[i][i]) if cov[i][i] > 0 else w[i]
            changed = max(changed, abs(new - w[i]))
            w[i] = max(new, 1e-9)
        s = sum(w)
        w = [x / s for x in w]
        if changed < 1e-10:
            break
    return w


def risk_contributions(w: list[float], cov: list[list[float]]) -> list[float]:
    cw = LA.matvec(cov, w)
    var = LA.dot(w, cw)
    return [wi * ci / var for wi, ci in zip(w, cw)] if var > 0 else [0.0] * len(w)


def black_litterman(cov: list[list[float]], market_weights: list[float], views_P: list[list[float]], views_Q: list[float],
                    risk_aversion: float = 2.5, tau: float = 0.05, omega: list[list[float]] | None = None) -> dict:
    """Black-Litterman posterior expected returns. Π = δ Σ w_mkt (equilibrium), views Q = P μ + ε with
    Ω = diag(P τΣ Pᵀ) by default. μ_BL = [(τΣ)⁻¹ + PᵀΩ⁻¹P]⁻¹ [(τΣ)⁻¹Π + PᵀΩ⁻¹Q]."""
    k = len(cov)
    pi = [risk_aversion * v for v in LA.matvec(cov, market_weights)]
    tS = [[tau * v for v in row] for row in cov]
    tS_inv = LA.inverse(LA.nearest_psd(tS))
    if not views_P:
        return {"prior": pi, "posterior": pi, "weights": max_sharpe(pi, cov)}
    P = views_P
    PtS = LA.matmul(P, tS)
    PtSPt = LA.matmul(PtS, LA.transpose(P))
    if omega is None:
        omega = [[PtSPt[i][j] if i == j else 0.0 for j in range(len(P))] for i in range(len(P))]
    om_inv = LA.inverse(omega)
    A = LA.add(tS_inv, LA.matmul(LA.matmul(LA.transpose(P), om_inv), P))
    b = [x + y for x, y in zip(LA.matvec(tS_inv, pi), LA.matvec(LA.matmul(LA.transpose(P), om_inv), views_Q))]
    mu_bl = LA.matvec(LA.inverse(A), b)
    return {"prior": pi, "posterior": mu_bl, "weights": max_sharpe(mu_bl, cov), "omega": omega}


def hrp_weights(cov: list[list[float]]) -> list[float]:
    return U.hrp(cov)["weights"]


METHODS = ["equal", "min_variance", "max_sharpe", "risk_parity", "hrp", "inverse_vol"]


def allocate(method: str, mu: list[float], cov: list[list[float]]) -> list[float]:
    k = len(mu)
    if method == "equal":
        return equal_weight(k)
    if method == "min_variance":
        return min_variance(cov)
    if method == "max_sharpe":
        return max_sharpe(mu, cov)
    if method == "risk_parity":
        return risk_parity(cov)
    if method == "hrp":
        return hrp_weights(cov)
    if method == "inverse_vol":
        iv = [1 / math.sqrt(cov[i][i]) if cov[i][i] > 0 else 0.0 for i in range(k)]
        s = sum(iv) or 1.0
        return [v / s for v in iv]
    raise ValueError(method)


# --------------------------------------------------------------------------- allocation backtest
def compare_allocations(R: list[list[float]], dates: list, window: int = 252, rebalance: int = 21, methods: list[str] | None = None,
                        cost: float = 0.001, shrink: float = 0.2) -> dict:
    """R[i][t] is asset i's return on dates[t]. Every `rebalance` sessions the weights are re-estimated on the trailing
    `window` with shrinkage of the covariance toward constant correlation; the portfolio drifts between rebalances
    and pays `cost` per unit of turnover. Returns each method's daily returns, tear-sheet statistics and turnover."""
    methods = methods or METHODS
    k, T = len(R), len(dates)
    if T <= window + rebalance:
        return {"error": f"Need more than {window + rebalance} sessions."}
    out: dict = {"methods": {}, "from": str(dates[window]), "to": str(dates[-1]), "assets": k, "window": window, "rebalance": rebalance}
    for method in methods:
        w = None
        rets: list[float] = []
        turnover = 0.0
        n_reb = 0
        weights_hist = []
        for t in range(window, T):
            if (t - window) % rebalance == 0:
                hist = [r[t - window:t] for r in R]
                mu = [LA.mean(h) * PERIODS for h in hist]
                cov = LA.shrink_covariance(LA.covariance_matrix(hist), shrink)
                cov = [[v * PERIODS for v in row] for row in cov]
                try:
                    new_w = allocate(method, mu, cov)
                except Exception:
                    new_w = equal_weight(k)
                if w is not None:
                    turn = sum(abs(a - b) for a, b in zip(new_w, w))
                    turnover += turn
                    rets.append(-cost * turn)  # charge at the open of the rebalance session
                else:
                    rets.append(-cost * sum(new_w))
                w = new_w
                n_reb += 1
                weights_hist.append({"date": str(dates[t]), "weights": [round(x, 4) for x in w]})
            else:
                rets.append(0.0)
            port = sum(wi * R[i][t] for i, wi in enumerate(w))
            rets[-1] += port
            # drift
            gross = [wi * (1 + R[i][t]) for i, wi in enumerate(w)]
            s = sum(gross) or 1.0
            w = [g / s for g in gross]
        ts = tear_sheet(rets, dates[window:])
        out["methods"][method] = {"stats": ts["stats"], "equity": ts["equity"][:: max(1, len(ts["equity"]) // 200)], "avgTurnover": turnover / max(1, n_reb - 1),
                                  "lastWeights": weights_hist[-1] if weights_hist else None, "drawdowns": ts["drawdowns"][:3]}
    return out


# --------------------------------------------------------------------------- tear sheet
def drawdown_periods(rets: list[float], dates: list, top: int = 5) -> list[dict]:
    eq, hwm = 1.0, 1.0
    peak_i = 0
    periods = []
    cur = None
    for i, r in enumerate(rets):
        eq *= 1 + r
        if eq >= hwm:
            if cur is not None:
                cur["recovery"] = str(dates[i])
                cur["duration"] = i - cur["_peak_i"]
                periods.append(cur)
                cur = None
            hwm, peak_i = eq, i
        else:
            dd = eq / hwm - 1
            if cur is None:
                cur = {"peak": str(dates[peak_i]), "_peak_i": peak_i, "valley": str(dates[i]), "depth": dd, "recovery": None, "duration": None}
            elif dd < cur["depth"]:
                cur["valley"], cur["depth"] = str(dates[i]), dd
    if cur is not None:
        cur["duration"] = len(rets) - 1 - cur["_peak_i"]
        periods.append(cur)
    for p in periods:
        p.pop("_peak_i", None)
    return sorted(periods, key=lambda p: p["depth"])[:top]


def rolling_sharpe(rets: list[float], window: int = 126) -> list[float | None]:
    out: list[float | None] = [None] * len(rets)
    for i in range(window - 1, len(rets)):
        w = rets[i - window + 1:i + 1]
        sd = LA.std(w)
        out[i] = LA.mean(w) / sd * math.sqrt(PERIODS) if sd > 0 else None
    return out


def tear_sheet(rets: list[float], dates: list | None = None, bench: list[float] | None = None) -> dict:
    n = len(rets)
    dates = dates or list(range(n))
    stats = M.return_stats(rets) if n >= 2 else {"days": n}
    eq = 1.0
    equity = []
    for d, r in zip(dates, rets):
        eq *= 1 + r
        equity.append([str(d), round(eq, 6)])
    srt = sorted(rets)
    var95 = LA.quantile(srt, 0.05) if n else None
    cvar95 = LA.mean([x for x in srt if var95 is not None and x <= var95]) if n and var95 is not None else None
    tail = (abs(LA.quantile(srt, 0.95) or 0) / abs(LA.quantile(srt, 0.05) or 1e-9)) if n else None
    monthly: dict[str, float] = {}
    for d, r in zip(dates, rets):
        key = f"{d.year}-{d.month:02d}" if isinstance(d, date) else str(d)[:7]
        monthly[key] = (1 + monthly.get(key, 0.0)) * (1 + r) - 1
    rs = rolling_sharpe(rets)
    out = {
        "stats": {**{k: v for k, v in stats.items() if k in ("days", "totalReturn", "cagr", "annVol", "sharpe", "sortino", "maxDrawdown", "maxDrawdownDuration", "calmar", "skew", "kurtosis", "psr")},
                  "var95": var95, "cvar95": cvar95, "tailRatio": tail, "bestDay": max(rets) if n else None, "worstDay": min(rets) if n else None,
                  "positiveDays": sum(1 for r in rets if r > 0) / n if n else None},
        "equity": equity, "drawdowns": drawdown_periods(rets, dates), "monthly": monthly,
        "rollingSharpe": [[str(dates[i]), round(v, 3)] for i, v in enumerate(rs) if v is not None][:: max(1, n // 200)],
    }
    if bench and len(bench) == n:
        out["stats"]["informationRatio"] = M.information_ratio(rets, bench)
        out["stats"]["beta"] = None
        vb = LA.variance(bench, 0)
        if vb > 0:
            mb, mr = LA.mean(bench), LA.mean(rets)
            beta = sum((b - mb) * (r - mr) for b, r in zip(bench, rets)) / (vb * n)
            out["stats"]["beta"] = beta
            out["stats"]["alphaAnnual"] = (mr - beta * mb) * PERIODS
    return out


def event_risk(rets: dict, event_dates: list, before: int = 5, after: int = 5) -> dict:
    """Average path of cumulative returns around dated events (the chapter's "modeling event risk")."""
    ds = sorted(rets)
    idx = {d: i for i, d in enumerate(ds)}
    paths = []
    for e in event_dates:
        i = idx.get(e)
        if i is None or i - before < 0 or i + after >= len(ds):
            continue
        cum, path = 1.0, []
        for k in range(i - before, i + after + 1):
            cum *= 1 + rets[ds[k]]
            path.append(cum - 1)
        paths.append(path)
    if not paths:
        return {"events": 0}
    m = len(paths[0])
    return {"events": len(paths), "offsets": list(range(-before, after + 1)), "meanPath": [LA.mean([p[j] for p in paths]) for j in range(m)],
            "worstPath": [min(p[j] for p in paths) for j in range(m)]}

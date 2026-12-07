"""Time-series models (Jansen ch. 9): diagnostics, ARIMA-family models, GARCH volatility, VAR and Johansen.

* Diagnostics: `acf`, `pacf` (Durbin-Levinson), `ljung_box`, classical `decompose`, `difference`, ADF (from stats).
* Univariate: `ar_fit` (OLS, AIC/BIC, `ar_select` by BIC), `arma_fit` (Hannan-Rissanen two-step), `arima_fit`
  (differencing + ARMA), forecasts with the differencing undone.
* Volatility: `ewma_vol` (RiskMetrics), `garch11_fit` (maximum likelihood by Nelder-Mead on a bounded
  re-parameterisation), `garch_forecast` (multi-step), `arch_lm_test` for ARCH effects.
* Multivariate: `var_fit` / `var_forecast` (OLS equation by equation), `johansen` trace test for cointegration rank
  with MacKinnon-Haug-Michelis critical values (constant term, up to 5 series).

Pure Python; sizes are those of daily stock data (a few thousand observations, lag orders ≤ 10).
"""

from __future__ import annotations

import math

from ..stats import adf, ols as _ols_small, solve
from . import dist as D
from . import linalg as LA


# --------------------------------------------------------------------------- diagnostics
def acf(x: list[float], nlags: int = 20) -> list[float]:
    n = len(x)
    m = sum(x) / n
    d = [v - m for v in x]
    var = sum(v * v for v in d)
    if var == 0:
        return [1.0] + [0.0] * nlags
    return [1.0] + [sum(d[t] * d[t - k] for t in range(k, n)) / var for k in range(1, nlags + 1)]


def pacf(x: list[float], nlags: int = 20) -> list[float]:
    """Partial autocorrelations by the Durbin-Levinson recursion."""
    r = acf(x, nlags)
    out = [1.0]
    phi_prev: list[float] = []
    for k in range(1, nlags + 1):
        if k == 1:
            phi = [r[1]]
        else:
            num = r[k] - sum(phi_prev[j] * r[k - 1 - j] for j in range(k - 1))
            den = 1 - sum(phi_prev[j] * r[j + 1] for j in range(k - 1))
            pk = num / den if den != 0 else 0.0
            phi = [phi_prev[j] - pk * phi_prev[k - 2 - j] for j in range(k - 1)] + [pk]
        out.append(phi[-1])
        phi_prev = phi
    return out


def ljung_box(x: list[float], lags: int = 10, dof_adjust: int = 0) -> dict:
    n = len(x)
    r = acf(x, lags)
    q = n * (n + 2) * sum(r[k] ** 2 / (n - k) for k in range(1, lags + 1))
    df = max(1, lags - dof_adjust)
    return {"stat": q, "pValue": D.chi2_sf(q, df), "lags": lags, "df": df}


def difference(x: list[float], d: int = 1) -> list[float]:
    for _ in range(d):
        x = [x[i] - x[i - 1] for i in range(1, len(x))]
    return x


def decompose(x: list[float], period: int = 21) -> dict:
    """Classical additive decomposition: centred moving-average trend, periodic means as the seasonal component,
    the rest as residual. None where the centred window is not available."""
    n = len(x)
    half = period // 2
    trend: list[float | None] = [None] * n
    for i in range(half, n - half):
        w = x[i - half:i - half + period]
        trend[i] = sum(w) / period
    detr = [x[i] - trend[i] if trend[i] is not None else None for i in range(n)]
    seas_m = [0.0] * period
    seas_c = [0] * period
    for i, v in enumerate(detr):
        if v is not None:
            seas_m[i % period] += v
            seas_c[i % period] += 1
    seas = [seas_m[k] / seas_c[k] if seas_c[k] else 0.0 for k in range(period)]
    mean_s = sum(seas) / period
    seas = [s - mean_s for s in seas]
    seasonal = [seas[i % period] for i in range(n)]
    resid = [x[i] - trend[i] - seasonal[i] if trend[i] is not None else None for i in range(n)]
    return {"trend": trend, "seasonal": seasonal, "resid": resid, "period": period}


def stationarity_report(x: list[float]) -> dict:
    """ADF on the level and on first differences, plus the rolling-mean/std drift the chapter plots."""
    lev = adf(x, 1)
    dif = adf(difference(x), 1) if len(x) > 40 else None
    n = len(x)
    q = n // 4
    quarters = [x[i * q:(i + 1) * q] for i in range(4)] if q >= 10 else []
    return {"adfLevel": lev, "adfDiff": dif, "quarterMeans": [LA.mean(w) for w in quarters], "quarterStd": [LA.std(w) for w in quarters]}


# --------------------------------------------------------------------------- AR / ARMA / ARIMA
def ar_fit(x: list[float], p: int) -> dict:
    n = len(x)
    if n <= p + 5:
        return {"p": p, "error": "too short"}
    rows = [[1.0] + [x[t - j] for j in range(1, p + 1)] for t in range(p, n)]
    y = [x[t] for t in range(p, n)]
    r = _ols_small(y, rows)
    resid = r["resid"]
    m = len(y)
    ss = sum(e * e for e in resid)
    k = p + 1
    ll = -0.5 * m * (math.log(2 * math.pi * ss / m) + 1)
    return {"p": p, "const": r["beta"][0], "phi": r["beta"][1:], "se": r["se"], "resid": resid, "sigma2": ss / m,
            "aic": -2 * ll + 2 * k, "bic": -2 * ll + k * math.log(m), "n": m,
            "ljungBox": ljung_box(resid, min(10, m // 5), dof_adjust=p) if m > 30 else None}


def ar_select(x: list[float], pmax: int = 10, criterion: str = "bic") -> dict:
    best = None
    rows = []
    for p in range(1, pmax + 1):
        f = ar_fit(x, p)
        if "error" in f:
            break
        rows.append({"p": p, "aic": f["aic"], "bic": f["bic"]})
        if best is None or f[criterion] < best[criterion]:
            best = f
    return {"best": best, "table": rows, "criterion": criterion}


def ar_forecast(fit: dict, history: list[float], steps: int = 5) -> list[float]:
    h = list(history)
    out = []
    for _ in range(steps):
        nxt = fit["const"] + sum(ph * h[-1 - j] for j, ph in enumerate(fit["phi"]))
        out.append(nxt)
        h.append(nxt)
    return out


def arma_fit(x: list[float], p: int, q: int) -> dict:
    """Hannan-Rissanen: fit a long AR to get innovations, then regress x_t on its own lags and lagged innovations."""
    n = len(x)
    if q == 0:
        return ar_fit(x, p)
    long_p = min(max(p + q + 2, int(math.log(n) ** 1.5)), n // 4)
    first = ar_fit(x, long_p)
    if "error" in first:
        return {"p": p, "q": q, "error": "too short"}
    eps = [0.0] * long_p + first["resid"]
    start = max(p, q, long_p)
    rows = [[1.0] + [x[t - j] for j in range(1, p + 1)] + [eps[t - j] for j in range(1, q + 1)] for t in range(start, n)]
    y = [x[t] for t in range(start, n)]
    r = _ols_small(y, rows)
    resid = r["resid"]
    m = len(y)
    ss = sum(e * e for e in resid)
    k = p + q + 1
    ll = -0.5 * m * (math.log(2 * math.pi * ss / m) + 1)
    return {"p": p, "q": q, "const": r["beta"][0], "phi": r["beta"][1:1 + p], "theta": r["beta"][1 + p:], "se": r["se"], "resid": resid,
            "sigma2": ss / m, "aic": -2 * ll + 2 * k, "bic": -2 * ll + k * math.log(m), "n": m, "lastEps": resid[-q:] if q else [],
            "ljungBox": ljung_box(resid, min(10, m // 5), dof_adjust=p + q) if m > 30 else None}


def arma_forecast(fit: dict, history: list[float], steps: int = 5) -> list[float]:
    h = list(history)
    eps = list(fit.get("lastEps", []))
    out = []
    for _ in range(steps):
        nxt = fit["const"] + sum(ph * h[-1 - j] for j, ph in enumerate(fit["phi"])) + sum(th * eps[-1 - j] for j, th in enumerate(fit.get("theta", [])) if len(eps) > j)
        out.append(nxt)
        h.append(nxt)
        eps.append(0.0)
    return out


def arima_fit(x: list[float], p: int, d: int, q: int) -> dict:
    y = difference(x, d) if d else list(x)
    f = arma_fit(y, p, q)
    f["d"] = d
    return f


def arima_forecast(fit: dict, x: list[float], steps: int = 5) -> list[float]:
    d = fit.get("d", 0)
    y = difference(x, d) if d else list(x)
    fy = arma_forecast(fit, y, steps)
    # undo differencing
    out = []
    last_levels = list(x[-d:]) if d else []
    for v in fy:
        lvl = v
        if d == 1:
            lvl = last_levels[-1] + v
            last_levels.append(lvl)
        elif d == 2:
            lvl = 2 * last_levels[-1] - last_levels[-2] + v
            last_levels.append(lvl)
        out.append(lvl)
    return out


def arima_select(x: list[float], max_p: int = 3, max_d: int = 1, max_q: int = 2) -> dict:
    best = None
    table = []
    for d in range(max_d + 1):
        for p in range(max_p + 1):
            for q in range(max_q + 1):
                if p == 0 and q == 0:
                    continue
                f = arima_fit(x, p, d, q)
                if "error" in f:
                    continue
                table.append({"p": p, "d": d, "q": q, "aic": f["aic"], "bic": f["bic"]})
                if best is None or f["bic"] < best["bic"]:
                    best = f
    return {"best": best, "table": sorted(table, key=lambda r: r["bic"])[:10]}


# --------------------------------------------------------------------------- volatility
def ewma_vol(r: list[float], lam: float = 0.94) -> list[float]:
    """RiskMetrics exponentially weighted variance, returned as per-period volatility."""
    if not r:
        return []
    v = LA.variance(r[: min(len(r), 60)], 0) or (r[0] * r[0])
    out = []
    for x in r:
        v = lam * v + (1 - lam) * x * x
        out.append(math.sqrt(v))
    return out


def arch_lm_test(r: list[float], lags: int = 5) -> dict:
    """Engle's LM test: regress squared (demeaned) returns on their lags; LM = n·R² ~ χ²(lags)."""
    m = LA.mean(r)
    e2 = [(x - m) ** 2 for x in r]
    n = len(e2)
    if n <= lags + 10:
        return {"stat": None, "pValue": None}
    rows = [[1.0] + [e2[t - j] for j in range(1, lags + 1)] for t in range(lags, n)]
    y = [e2[t] for t in range(lags, n)]
    res = _ols_small(y, rows)
    ybar = sum(y) / len(y)
    tot = sum((v - ybar) ** 2 for v in y)
    rr = 1 - sum(e * e for e in res["resid"]) / tot if tot > 0 else 0.0
    lm = len(y) * rr
    return {"stat": lm, "pValue": D.chi2_sf(lm, lags), "lags": lags}


def nelder_mead(f, x0: list[float], step: float = 0.5, iters: int = 400, tol: float = 1e-9) -> tuple[list[float], float]:
    n = len(x0)
    pts = [list(x0)] + [[x0[j] + (step if j == i else 0.0) for j in range(n)] for i in range(n)]
    vals = [f(p) for p in pts]
    for _ in range(iters):
        order = sorted(range(n + 1), key=lambda i: vals[i])
        pts = [pts[i] for i in order]
        vals = [vals[i] for i in order]
        if abs(vals[-1] - vals[0]) < tol:
            break
        cen = [sum(p[j] for p in pts[:-1]) / n for j in range(n)]
        xr = [cen[j] + (cen[j] - pts[-1][j]) for j in range(n)]
        fr = f(xr)
        if fr < vals[0]:
            xe = [cen[j] + 2 * (cen[j] - pts[-1][j]) for j in range(n)]
            fe = f(xe)
            pts[-1], vals[-1] = (xe, fe) if fe < fr else (xr, fr)
        elif fr < vals[-2]:
            pts[-1], vals[-1] = xr, fr
        else:
            xc = [cen[j] + 0.5 * (pts[-1][j] - cen[j]) for j in range(n)]
            fc = f(xc)
            if fc < vals[-1]:
                pts[-1], vals[-1] = xc, fc
            else:
                best = pts[0]
                pts = [best] + [[best[j] + 0.5 * (p[j] - best[j]) for j in range(n)] for p in pts[1:]]
                vals = [vals[0]] + [f(p) for p in pts[1:]]
    i = min(range(n + 1), key=lambda k: vals[k])
    return pts[i], vals[i]


def _sig(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, x))))


def garch11_fit(r: list[float]) -> dict:
    """GARCH(1,1) with a constant mean: r_t = μ + ε_t, σ²_t = ω + α ε²_{t−1} + β σ²_{t−1}. Maximum likelihood with
    ω > 0, α, β ≥ 0, α + β < 1 enforced by the parameterisation. Returns per-period parameters, the fitted
    conditional volatility path, persistence and the unconditional volatility."""
    n = len(r)
    if n < 100:
        return {"error": "Need at least 100 returns."}
    mu0 = LA.mean(r)
    var0 = LA.variance(r, 0) or 1e-8

    def unpack(th):
        a = 0.999 * _sig(th[0])
        b = (0.999 - a) * _sig(th[1])
        omega = math.exp(th[2]) * var0
        mu = th[3] * math.sqrt(var0)
        return mu, omega, a, b

    def nll(th):
        mu, omega, a, b = unpack(th)
        s2 = var0
        ll = 0.0
        prev_e2 = var0
        for x in r:
            s2 = omega + a * prev_e2 + b * s2
            if s2 <= 1e-18:
                return 1e12
            e = x - mu
            ll += math.log(s2) + e * e / s2
            prev_e2 = e * e
        return 0.5 * ll

    th0 = [math.log(0.08 / 0.92), math.log(0.9 / 0.1), math.log(0.02), mu0 / math.sqrt(var0)]
    th, val = nelder_mead(nll, th0, step=0.4, iters=600)
    mu, omega, a, b = unpack(th)
    s2 = var0
    prev_e2 = var0
    sig = []
    for x in r:
        s2 = omega + a * prev_e2 + b * s2
        sig.append(math.sqrt(s2))
        prev_e2 = (x - mu) ** 2
    pers = a + b
    unc = math.sqrt(omega / (1 - pers)) if pers < 1 else None
    std_resid = [(x - mu) / s for x, s in zip(r, sig)]
    return {"mu": mu, "omega": omega, "alpha": a, "beta": b, "persistence": pers, "unconditionalVol": unc, "logLik": -val,
            "aic": 2 * val + 2 * 4, "bic": 2 * val + 4 * math.log(n), "sigma": sig, "lastSigma": sig[-1], "lastEps2": prev_e2, "lastSigma2": s2,
            "stdResidLjungBox": ljung_box([e * e for e in std_resid], 10) if n > 60 else None, "halfLifeDays": (math.log(0.5) / math.log(pers)) if 0 < pers < 1 else None}


def garch_forecast(fit: dict, steps: int = 10) -> list[float]:
    """h-step-ahead conditional volatility: σ²_{t+1} = ω + α ε²_t + β σ²_t, then σ²_{t+h} = ω + (α+β) σ²_{t+h−1}."""
    if "error" in fit:
        return []
    s2 = fit["omega"] + fit["alpha"] * fit["lastEps2"] + fit["beta"] * fit["lastSigma2"]
    out = [math.sqrt(s2)]
    for _ in range(steps - 1):
        s2 = fit["omega"] + fit["persistence"] * s2
        out.append(math.sqrt(s2))
    return out


def realised_vol_forecast_eval(r: list[float], window: int = 250, lam: float = 0.94) -> dict:
    """Walk-forward comparison of next-day |return| forecasts: EWMA vs GARCH(1,1) vs the trailing 20-day std. Scores
    by mean absolute error of σ against |r|·√(π/2) (unbiased for Gaussian returns) and by QLIKE."""
    n = len(r)
    if n < window + 60:
        return {"error": f"Need {window + 60}+ returns."}
    ew = ewma_vol(r, lam)
    rows = {"ewma": [], "garch": [], "roll20": []}
    gfit = None
    for t in range(window, n - 1):
        if (t - window) % 60 == 0:
            gfit = garch11_fit(r[t - window:t])
        target = abs(r[t + 1]) * math.sqrt(math.pi / 2)
        rows["ewma"].append((ew[t], target))
        rows["roll20"].append((LA.std(r[t - 19:t + 1], 0), target))
        if gfit and "error" not in gfit:
            # roll the GARCH recursion forward with the fitted parameters to time t
            s2 = gfit["lastSigma2"]
            e2 = gfit["lastEps2"]
            k0 = t - ((t - window) % 60)
            for u in range(k0, t + 1):
                s2 = gfit["omega"] + gfit["alpha"] * e2 + gfit["beta"] * s2
                e2 = (r[u] - gfit["mu"]) ** 2
            rows["garch"].append((math.sqrt(gfit["omega"] + gfit["alpha"] * e2 + gfit["beta"] * s2), target))

    def score(pairs):
        if not pairs:
            return None
        mae = sum(abs(a - b) for a, b in pairs) / len(pairs)
        ql = sum((b * b) / (a * a) - math.log((b * b) / (a * a)) - 1 for a, b in pairs if a > 0 and b > 0) / max(1, len(pairs))
        return {"mae": mae, "qlike": ql, "n": len(pairs)}

    return {k: score(v) for k, v in rows.items()}


# --------------------------------------------------------------------------- VAR
def var_fit(Y: list[list[float]], p: int = 1) -> dict:
    """Y[t] is the vector of k series at time t. Equation-by-equation OLS with a constant."""
    T = len(Y)
    k = len(Y[0])
    if T <= k * p + 5:
        return {"error": "too short"}
    rows = [[1.0] + [Y[t - j][i] for j in range(1, p + 1) for i in range(k)] for t in range(p, T)]
    coefs = []
    resid = []
    for eq in range(k):
        y = [Y[t][eq] for t in range(p, T)]
        r = _ols_small(y, rows)
        coefs.append(r["beta"])
        resid.append(r["resid"])
    m = T - p
    S = LA.covariance_matrix(resid, 0)
    det = _det(S)
    nparams = k * (k * p + 1)
    ll = -0.5 * m * (k * math.log(2 * math.pi) + math.log(det) + k) if det > 0 else None
    return {"p": p, "k": k, "coef": coefs, "resid": resid, "n": m, "sigma": S,
            "aic": (-2 * ll + 2 * nparams) if ll is not None else None, "bic": (-2 * ll + nparams * math.log(m)) if ll is not None else None}


def var_forecast(fit: dict, Y: list[list[float]], steps: int = 5) -> list[list[float]]:
    p, k = fit["p"], fit["k"]
    hist = [list(y) for y in Y[-p:]]
    out = []
    for _ in range(steps):
        x = [1.0] + [hist[-j][i] for j in range(1, p + 1) for i in range(k)]
        nxt = [sum(a * b for a, b in zip(fit["coef"][eq], x)) for eq in range(k)]
        out.append(nxt)
        hist.append(nxt)
    return out


def var_select(Y: list[list[float]], pmax: int = 5) -> dict:
    best, rows = None, []
    for p in range(1, pmax + 1):
        f = var_fit(Y, p)
        if "error" in f or f["bic"] is None:
            break
        rows.append({"p": p, "aic": f["aic"], "bic": f["bic"]})
        if best is None or f["bic"] < best["bic"]:
            best = f
    return {"best": best, "table": rows}


def granger_causality(Y: list[list[float]], cause: int, effect: int, p: int = 2) -> dict:
    """F-test that lags of series `cause` add explanatory power for series `effect` beyond its own lags."""
    T = len(Y)
    rows_r = [[1.0] + [Y[t - j][effect] for j in range(1, p + 1)] for t in range(p, T)]
    rows_u = [r + [Y[t - j][cause] for j in range(1, p + 1)] for r, t in zip(rows_r, range(p, T))]
    y = [Y[t][effect] for t in range(p, T)]
    rr = sum(e * e for e in _ols_small(y, rows_r)["resid"])
    ru = sum(e * e for e in _ols_small(y, rows_u)["resid"])
    n = len(y)
    dfd = n - 2 * p - 1
    f = ((rr - ru) / p) / (ru / dfd) if ru > 0 and dfd > 0 else None
    return {"f": f, "pValue": D.f_sf(f, p, dfd) if f is not None else None, "lags": p}


def _det(A: list[list[float]]) -> float:
    n = len(A)
    M = [row[:] for row in A]
    det = 1.0
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[piv][c]) < 1e-300:
            return 0.0
        if piv != c:
            M[c], M[piv] = M[piv], M[c]
            det = -det
        det *= M[c][c]
        for r in range(c + 1, n):
            f = M[r][c] / M[c][c]
            for k in range(c, n):
                M[r][k] -= f * M[c][k]
    return det


# --------------------------------------------------------------------------- Johansen
# MacKinnon-Haug-Michelis (1999) trace-test critical values, constant term, by number of series minus rank (1..5).
JOHANSEN_TRACE_CRIT = {
    1: {0.90: 2.7055, 0.95: 3.8415, 0.99: 6.6349},
    2: {0.90: 13.4294, 0.95: 15.4943, 0.99: 19.9349},
    3: {0.90: 27.0669, 0.95: 29.7961, 0.99: 35.4628},
    4: {0.90: 44.4929, 0.95: 47.8545, 0.99: 54.6815},
    5: {0.90: 65.8202, 0.95: 69.8189, 0.99: 77.8202},
}


def johansen(Y: list[list[float]], lags: int = 1) -> dict:
    """Johansen trace test for the cointegration rank of k ≤ 5 series (levels in Y[t]). Residuals of Δy_t and y_{t−1}
    on lagged differences and a constant give S00, S11, S01; the eigenvalues of S11⁻¹ S10 S00⁻¹ S01 (computed
    symmetrically through the Cholesky factor of S11) give the trace statistics −T Σ ln(1 − λ_i). The
    eigenvector of the largest eigenvalue is the cointegrating vector."""
    T = len(Y)
    k = len(Y[0])
    if k > 5 or T < 30 + lags:
        return {"error": "Up to 5 series and 30+ observations."}
    dY = [[Y[t][i] - Y[t - 1][i] for i in range(k)] for t in range(1, T)]
    rows_x, r0, r1 = [], [], []
    for t in range(lags, len(dY)):
        x = [1.0] + [dY[t - j][i] for j in range(1, lags + 1) for i in range(k)]
        rows_x.append(x)
        r0.append(dY[t])
        r1.append(Y[t])  # y_{t-1} relative to dY[t] = Y[t+1]-Y[t]
    n = len(rows_x)
    kx = len(rows_x[0])
    XtX = [[sum(rows_x[i][a] * rows_x[i][b] for i in range(n)) for b in range(kx)] for a in range(kx)]

    def resid(cols):
        out = [[0.0] * k for _ in range(n)]
        for j in range(k):
            y = [c[j] for c in cols]
            beta = solve(XtX, [sum(rows_x[i][a] * y[i] for i in range(n)) for a in range(kx)])
            for i in range(n):
                out[i][j] = y[i] - sum(beta[a] * rows_x[i][a] for a in range(kx))
        return out

    R0, R1 = resid(r0), resid(r1)
    S00 = [[sum(R0[t][a] * R0[t][b] for t in range(n)) / n for b in range(k)] for a in range(k)]
    S11 = [[sum(R1[t][a] * R1[t][b] for t in range(n)) / n for b in range(k)] for a in range(k)]
    S01 = [[sum(R0[t][a] * R1[t][b] for t in range(n)) / n for b in range(k)] for a in range(k)]
    S10 = LA.transpose(S01)
    L = LA.cholesky(S11)
    if L is None:
        return {"error": "S11 not positive definite."}
    Linv = LA.inverse(L)
    S00inv = LA.inverse(S00)
    M = LA.matmul(LA.matmul(LA.matmul(Linv, S10), LA.matmul(S00inv, S01)), LA.transpose(Linv))
    M = [[(M[i][j] + M[j][i]) / 2 for j in range(k)] for i in range(k)]
    vals, V = LA.sym_eigen(M)
    vals = [min(0.999999, max(1e-12, v)) for v in vals]
    # cointegrating vectors: β = L^{-T} v
    LinvT = LA.transpose(Linv)
    vecs = [LA.matvec(LinvT, [V[i][j] for i in range(k)]) for j in range(k)]
    trace = []
    rank = 0
    for r in range(k):
        stat = -n * sum(math.log(1 - vals[i]) for i in range(r, k))
        crit = JOHANSEN_TRACE_CRIT.get(k - r, {})
        reject95 = stat > crit.get(0.95, float("inf"))
        trace.append({"rank": r, "trace": stat, "crit90": crit.get(0.90), "crit95": crit.get(0.95), "crit99": crit.get(0.99), "reject95": reject95})
        if reject95 and rank == r:
            rank = r + 1
    beta = vecs[0]
    norm = beta[0] if beta[0] else 1.0
    return {"eigenvalues": vals, "trace": trace, "rank": rank, "cointegratingVector": [b / norm for b in beta], "n": n, "lags": lags,
            "note": "Critical values: MacKinnon-Haug-Michelis (1999), constant term."}

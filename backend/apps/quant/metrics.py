"""Performance and validation statistics. Pure Python (statistics.NormalDist).

Chan (*Quantitative Trading*) conventions used here: Sharpe annualised by sqrt(periods); drawdown and drawdown
duration from the high-water mark of the compounded equity curve (ex. 3.5); the information ratio for a long-only
strategy against its benchmark (ch. 2); the Kelly leverage f* = m/s^2, half-Kelly, and the maximum compounded growth
rate g = r + S^2/2 (ch. 6); the multi-strategy allocation F* = C^-1 M (ex. 6.3).
"""

from __future__ import annotations

import math
from statistics import NormalDist

from .stats import solve

N = NormalDist()
PERIODS = 252
EULER_GAMMA = 0.5772156649
RISK_FREE = {"IN": 0.065, "US": 0.04}


def _moments(xs: list[float]) -> tuple[float, float, float, float]:
    n = len(xs)
    if n < 2:
        return (xs[0] if xs else 0.0), 0.0, 0.0, 3.0
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    sd = math.sqrt(var)
    if sd == 0:
        return m, 0.0, 0.0, 3.0
    skew = sum(((x - m) / sd) ** 3 for x in xs) / n
    kurt = sum(((x - m) / sd) ** 4 for x in xs) / n
    return m, sd, skew, kurt


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float | None, float | None]:
    if n == 0:
        return None, None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)


def psr(sr: float, t: int, skew: float, kurt: float, sr_star: float = 0.0) -> float | None:
    """Probabilistic Sharpe ratio (per-period SRs): P(true SR > sr_star)."""
    if t < 10:
        return None
    den = 1 - skew * sr + (kurt - 1) / 4 * sr * sr
    if den <= 0:
        return None
    return N.cdf((sr - sr_star) * math.sqrt(t - 1) / math.sqrt(den))


def expected_max_sharpe(n_trials: int, sr_var: float) -> float:
    """Expected maximum per-period Sharpe among n_trials unskilled strategies (Bailey & López de Prado)."""
    if n_trials < 2 or sr_var <= 0:
        return 0.0
    return math.sqrt(sr_var) * ((1 - EULER_GAMMA) * N.inv_cdf(1 - 1 / n_trials) + EULER_GAMMA * N.inv_cdf(1 - 1 / (n_trials * math.e)))


# --------------------------------------------------------------------------- drawdown (Chan ex. 3.5)
def drawdown_stats(rets: list[float]) -> dict:
    """High-water mark of the compounded equity curve; drawdown = equity / high-water mark − 1; the duration counts
    consecutive sessions spent below the high-water mark and the maximum of that is the max drawdown duration."""
    eq, hwm, mdd, dur, mdur = 1.0, 1.0, 0.0, 0, 0
    for r in rets:
        eq *= 1 + r
        if eq >= hwm:
            hwm, dur = eq, 0
        else:
            dur += 1
            mdd = min(mdd, eq / hwm - 1)
        mdur = max(mdur, dur)
    return {"maxDrawdown": mdd, "maxDrawdownDuration": mdur, "currentDrawdown": eq / hwm - 1 if hwm else 0.0, "currentDrawdownDuration": dur}


# --------------------------------------------------------------------------- Kelly (Chan ch. 6)
def kelly_leverage(mean: float, var: float) -> float | None:
    """f* = m / s^2 for one strategy with Gaussian per-period excess returns. Independent of the time scale."""
    return mean / var if var > 0 else None


def growth_rate(f: float, mean: float, var: float, rf: float = 0.0) -> float:
    """Compounded, levered growth rate per period: g(f) = r + f·m − s^2·f^2 / 2."""
    return rf + f * mean - var * f * f / 2


def kelly_block(rets: list[float], periods: int = PERIODS) -> dict:
    """Kelly figures for a return series (per-period excess returns; here the risk-free rate is zero because idle cash
    earns nothing in the simulation). Growth rates are annualised. `growthRateMax` = S^2/2 is what the strategy would
    compound at under full Kelly leverage; the worst period bounds the leverage a loss limit allows."""
    n = len(rets)
    if n < 2:
        return {}
    m, sd, _, _ = _moments(rets)
    var = sd * sd
    f = kelly_leverage(m, var)
    out = {"kellyLeverage": f, "halfKelly": f / 2 if f is not None else None, "worstDay": min(rets), "bestDay": max(rets),
           "growthRateUnlevered": periods * (m - var / 2)}
    if f is not None:
        out["growthRateMax"] = periods * growth_rate(f, m, var)
        out["growthRateHalfKelly"] = periods * growth_rate(f / 2, m, var)
    return out


def leverage_cap(worst_period_loss: float, max_tolerable_loss: float) -> float | None:
    """Chan ch. 6: leverage = (max one-period drawdown you can tolerate) / (worst historical one-period loss).
    The leverage to use is the smaller of this and half-Kelly."""
    if worst_period_loss is None or worst_period_loss >= 0:
        return None
    return max_tolerable_loss / abs(worst_period_loss)


def information_ratio(rets: list[float], bench: list[float], periods: int = PERIODS) -> float | None:
    """Annualised mean / std of (strategy − benchmark) returns on aligned periods (Chan ch. 2, long-only strategies)."""
    if len(rets) != len(bench) or len(rets) < 3:
        return None
    ex = [r - b for r, b in zip(rets, bench)]
    m, sd, _, _ = _moments(ex)
    return (m / sd) * math.sqrt(periods) if sd > 0 else None


def kelly_allocation_from_moments(M: list[float], C: list[list[float]], rf: float = 0.0, max_leverage: float | None = None) -> dict:
    """Chan ex. 6.3: F* = C^-1 M (annualised mean excess returns M, annualised covariance C). Growth g = r + F'CF/2,
    portfolio Sharpe S = sqrt(F'CF). Half-Kelly halves every f; a leverage cap scales all f by L / sum|f| when the
    unrestricted total exceeds L (retail accounts cannot borrow freely; a cash account has L = 1)."""
    k = len(M)
    F = solve(C, M)
    q = sum(F[i] * C[i][j] * F[j] for i in range(k) for j in range(k))
    half = [f / 2 for f in F]
    total_half = sum(abs(f) for f in half)
    scaled = half
    if max_leverage is not None and total_half > max_leverage > 0:
        scaled = [f * max_leverage / total_half for f in half]
    return {"kelly": F, "halfKelly": half, "scaled": scaled, "maxLeverage": max_leverage, "growthRate": rf + q / 2,
            "sharpe": math.sqrt(q) if q > 0 else None, "totalLeverage": sum(abs(f) for f in F), "totalHalfKelly": total_half}


def kelly_allocation(series: dict[str, dict], rf: float = 0.0, periods: int = PERIODS, max_leverage: float | None = 1.0, min_days: int = 60) -> dict:
    """Multi-strategy Kelly allocation from daily return dicts {name: {date: ret}} on their common dates."""
    names = list(series)
    if not names:
        return {"names": [], "note": "No strategies with stored returns."}
    common = sorted(set.intersection(*(set(s) for s in series.values())))
    if len(common) < min_days:
        return {"names": names, "commonDays": len(common), "note": f"Only {len(common)} common sessions; need {min_days}+ to estimate the covariance."}
    R = [[series[n][d] for d in common] for n in names]
    k = len(names)
    means = [sum(r) / len(r) for r in R]
    n = len(common)
    C = [[periods * sum((R[a][t] - means[a]) * (R[b][t] - means[b]) for t in range(n)) / (n - 1) for b in range(k)] for a in range(k)]
    M = [periods * m for m in means]
    alloc = kelly_allocation_from_moments(M, C, rf, max_leverage)
    per = []
    for i, nm in enumerate(names):
        var_p = C[i][i] / periods
        vol = math.sqrt(C[i][i]) if C[i][i] > 0 else 0.0
        per.append({"name": nm, "meanAnnual": M[i], "volAnnual": vol, "sharpe": M[i] / vol if vol > 0 else None,
                    "kellyStandalone": kelly_leverage(means[i], var_p), "kelly": alloc["kelly"][i], "halfKelly": alloc["halfKelly"][i], "scaled": alloc["scaled"][i]})
    return {"names": names, "commonDays": n, "from": common[0].isoformat() if hasattr(common[0], "isoformat") else str(common[0]),
            "to": common[-1].isoformat() if hasattr(common[-1], "isoformat") else str(common[-1]),
            "M": M, "C": C, "strategies": per, **alloc, "riskFree": rf}


# --------------------------------------------------------------------------- summaries
def return_stats(rets: list[float], exposure: list[float] | None = None) -> dict:
    """Annualised statistics from daily net returns. Sharpe/Sortino use a zero risk-free rate
    because the simulation earns nothing on idle cash; the risk-free hurdle is a separate gate."""
    n = len(rets)
    if n < 2:
        return {"days": n}
    ex = rets
    m, sd, skew, kurt = _moments(ex)
    downside = [min(0.0, x) for x in ex]
    dd_sd = math.sqrt(sum(x * x for x in downside) / n)
    dd = drawdown_stats(rets)
    eq = 1.0
    for r in rets:
        eq *= 1 + r
    mdd = dd["maxDrawdown"]
    years = n / PERIODS
    cagr = eq ** (1 / years) - 1 if eq > 0 and years > 0 else -1.0
    sr_p = m / sd if sd else 0.0
    se = math.sqrt((1 + 0.5 * sr_p * sr_p) / n) * math.sqrt(PERIODS) if n else None
    return {
        "days": n,
        "totalReturn": eq - 1,
        "cagr": cagr,
        "annVol": sd * math.sqrt(PERIODS),
        "sharpe": sr_p * math.sqrt(PERIODS),
        "sharpeSE": se,
        "sortino": (m / dd_sd) * math.sqrt(PERIODS) if dd_sd else None,
        "maxDrawdown": mdd,
        "maxDrawdownDuration": dd["maxDrawdownDuration"],
        "calmar": cagr / abs(mdd) if mdd < 0 else None,
        "skew": skew,
        "kurtosis": kurt,
        "psr": psr(sr_p, n, skew, kurt),
        "srPerPeriod": sr_p,
        "exposure": sum(exposure) / len(exposure) if exposure else None,
        **kelly_block(rets),
    }


def trade_stats(trades: list[dict]) -> dict:
    closed = [t for t in trades if t.get("netRet") is not None and t.get("reason") != "open"]
    n = len(closed)
    if not n:
        return {"trades": 0}
    wins = [t["netRet"] for t in closed if t["netRet"] > 0]
    losses = [t["netRet"] for t in closed if t["netRet"] <= 0]
    lo, hi = wilson(len(wins), n)
    gross_win, gross_loss = sum(wins), -sum(losses)
    t1 = [t for t in closed if t.get("hitT1") is not None]
    t1k = sum(1 for t in t1 if t["hitT1"])
    t1lo, t1hi = wilson(t1k, len(t1))
    rets = [t["netRet"] for t in closed]
    tm, tsd, _, _ = _moments(rets)
    # Per-trade Kelly: each trade's return is on the capital committed to it, so f = m / s^2 is the fraction of
    # equity to commit per trade (the same formula as the leverage version; Kelly f is time-scale free).
    kf = kelly_leverage(tm, tsd * tsd) if n >= 10 else None
    return {
        "trades": n,
        "winRate": len(wins) / n,
        "winRateCI": [lo, hi],
        "profitFactor": gross_win / gross_loss if gross_loss > 0 else None,
        "expectancy": sum(rets) / n,
        "expectancyGross": sum(t.get("grossRet") or 0 for t in closed) / n,
        "avgWin": sum(wins) / len(wins) if wins else None,
        "avgLoss": sum(losses) / len(losses) if losses else None,
        "avgBars": sum(t.get("bars", 0) for t in closed) / n,
        "worstTrade": min(rets),
        "tradeStd": tsd,
        "kellyFraction": kf,
        "kellyHalf": kf / 2 if kf is not None else None,
        "t1Samples": len(t1),
        "t1HitRate": t1k / len(t1) if t1 else None,
        "t1HitRateCI": [t1lo, t1hi],
        "exitReasons": {r: sum(1 for t in closed if t["reason"] == r) for r in sorted({t["reason"] for t in closed})},
    }


def brier(pairs: list[tuple[float, int]]) -> dict:
    """pairs of (forecast probability, outcome 0/1) -> Brier score, base-rate reference and reliability bins."""
    n = len(pairs)
    if not n:
        return {"n": 0}
    bs = sum((p - y) ** 2 for p, y in pairs) / n
    base = sum(y for _, y in pairs) / n
    ref = sum((base - y) ** 2 for _, y in pairs) / n
    bins = []
    for lo in [i / 10 for i in range(10)]:
        hi = lo + 0.1
        b = [(p, y) for p, y in pairs if lo <= p < hi or (hi >= 1 and p == 1)]
        if b:
            k = sum(y for _, y in b)
            ci = wilson(k, len(b))
            bins.append({"from": lo, "to": hi, "n": len(b), "meanForecast": sum(p for p, _ in b) / len(b), "observed": k / len(b), "observedCI": list(ci)})
    return {"n": n, "brier": bs, "baseRate": base, "brierOfBaseRate": ref, "skill": 1 - bs / ref if ref else None, "bins": bins}


def correlation(a: list[float], b: list[float]) -> float | None:
    n = len(a)
    if n < 3 or n != len(b):
        return None
    ma, mb = sum(a) / n, sum(b) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    return cov / math.sqrt(va * vb) if va > 0 and vb > 0 else None


def percentiles(xs: list[float], qs=(0.5, 0.95, 0.99)) -> dict:
    if not xs:
        return {}
    s = sorted(xs)
    out = {}
    for q in qs:
        k = min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))
        out[f"p{int(q * 100)}"] = s[k]
    return out

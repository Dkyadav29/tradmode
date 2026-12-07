"""Bayesian machine learning for trading (Jansen ch. 10), without PyMC3.

* `beta_binomial`: conjugate updating of a hit rate (wins out of n) — posterior mean, 95% credible interval,
  P(p > 0.5). `rolling_beta_posterior` gives the "dynamic probability estimates of asset price moves" the chapter
  opens with: a Beta posterior updated session by session with exponential forgetting.
* `student_mean_posterior`: with a flat prior and unknown variance the posterior of a mean return is Student-t;
  P(mean > 0) follows directly.
* `bayesian_sharpe`: posterior draws of the annualised Sharpe ratio from the conjugate Normal-Inverse-χ² model
  (the chapter's Bayesian Sharpe uses a Student-t likelihood sampled with MCMC; the conjugate normal version is the
  closed-form analogue and runs in milliseconds). `compare_sharpe` returns P(SR_A > SR_B) and the difference's
  credible interval, which is how the chapter compares two return series.
* `kalman_regression`: the Bayesian rolling regression for pairs trading (state = [intercept, hedge ratio] following
  a random walk) with the prediction error and its variance → a standardised spread signal.
* `map_logistic`: Bayesian logistic regression at the MAP point (Gaussian prior ⇒ L2 penalty), the chapter's
  recession-prediction setup.
* `stochastic_volatility_filter`: a particle-free approximation to the chapter's stochastic volatility model — a
  log-variance random walk estimated with a Kalman filter on log squared returns.
"""

from __future__ import annotations

import math
import random

from . import dist as D
from . import linalg as LA
from . import linear as L


# --------------------------------------------------------------------------- Beta-Binomial
def beta_binomial(wins: int, n: int, a: float = 1.0, b: float = 1.0) -> dict:
    """Posterior Beta(a + wins, b + losses). Prior Beta(1, 1) is uniform."""
    pa, pb = a + wins, b + (n - wins)
    mean = pa / (pa + pb)
    mode = (pa - 1) / (pa + pb - 2) if pa > 1 and pb > 1 else None
    lo, hi = D.beta_ppf(0.025, pa, pb), D.beta_ppf(0.975, pa, pb)
    p_gt_half = 1.0 - D.beta_cdf(0.5, pa, pb)
    return {"wins": wins, "n": n, "alpha": pa, "beta": pb, "mean": mean, "mode": mode, "ci95": [lo, hi], "probAbove50": p_gt_half,
            "sd": math.sqrt(pa * pb / ((pa + pb) ** 2 * (pa + pb + 1)))}


def rolling_beta_posterior(outcomes: list[int], forget: float = 0.98, a: float = 1.0, b: float = 1.0) -> list[dict]:
    """Session-by-session Beta posterior of P(up) with exponential forgetting (effective window ≈ 1/(1 − forget))."""
    pa, pb = a, b
    out = []
    for y in outcomes:
        pa = a + forget * (pa - a) + (1 if y else 0)
        pb = b + forget * (pb - b) + (0 if y else 1)
        out.append({"alpha": pa, "beta": pb, "mean": pa / (pa + pb), "ci95": [D.beta_ppf(0.025, pa, pb), D.beta_ppf(0.975, pa, pb)]})
    return out


# --------------------------------------------------------------------------- Normal mean with unknown variance
def student_mean_posterior(x: list[float], periods: int = 252) -> dict:
    n = len(x)
    if n < 3:
        return {"n": n}
    m = LA.mean(x)
    s = LA.std(x)
    se = s / math.sqrt(n) if s > 0 else 0.0
    t = m / se if se > 0 else float("inf")
    return {"n": n, "mean": m, "sd": s, "se": se, "probPositive": D.t_cdf(t, n - 1) if se > 0 else (1.0 if m > 0 else 0.0),
            "ci95": [m - D.t_ppf(0.975, n - 1) * se, m + D.t_ppf(0.975, n - 1) * se], "annualisedMean": m * periods}


def _nix_draws(x: list[float], draws: int, rng: random.Random) -> list[tuple[float, float]]:
    """(μ, σ²) draws from the Normal-Inverse-χ² posterior with the non-informative prior p(μ, σ²) ∝ 1/σ²."""
    n = len(x)
    m = LA.mean(x)
    s2 = LA.variance(x, 1)
    out = []
    for _ in range(draws):
        # σ² | x ~ Inv-χ²(n−1, s²): σ² = (n−1) s² / χ²_{n−1}
        chi2 = sum(rng.gauss(0, 1) ** 2 for _ in range(min(n - 1, 400)))
        if n - 1 > 400:  # normal approximation for large df
            chi2 = (n - 1) + math.sqrt(2 * (n - 1)) * rng.gauss(0, 1)
        sigma2 = (n - 1) * s2 / max(chi2, 1e-9)
        mu = rng.gauss(m, math.sqrt(sigma2 / n))
        out.append((mu, sigma2))
    return out


def bayesian_sharpe(x: list[float], draws: int = 2000, periods: int = 252, seed: int = 0) -> dict:
    """Posterior of the annualised Sharpe ratio μ/σ·√periods."""
    if len(x) < 10:
        return {"n": len(x), "note": "Need 10+ observations."}
    if LA.variance(x, 1) <= 0:
        return {"n": len(x), "note": "No variation in the returns (flat series); the Sharpe ratio is undefined."}
    rng = random.Random(seed)
    srs = sorted(mu / math.sqrt(s2) * math.sqrt(periods) for mu, s2 in _nix_draws(x, draws, rng))
    return {"n": len(x), "draws": draws, "mean": LA.mean(srs), "median": LA.quantile(srs, 0.5),
            "ci95": [LA.quantile(srs, 0.025), LA.quantile(srs, 0.975)], "probPositive": sum(1 for s in srs if s > 0) / len(srs),
            "pointEstimate": LA.mean(x) / LA.std(x) * math.sqrt(periods) if LA.std(x) > 0 else None}


def compare_sharpe(a: list[float], b: list[float], draws: int = 2000, periods: int = 252, seed: int = 0) -> dict:
    """P(SR_a > SR_b) and the credible interval of the difference (independent posteriors)."""
    if len(a) < 10 or len(b) < 10:
        return {"note": "Need 10+ observations in both series."}
    if LA.variance(a, 1) <= 0 or LA.variance(b, 1) <= 0:
        return {"note": "One series has no variation; the comparison is undefined."}
    rng = random.Random(seed)
    da = _nix_draws(a, draws, rng)
    db = _nix_draws(b, draws, rng)
    diff = sorted((ma / math.sqrt(sa) - mb / math.sqrt(sb)) * math.sqrt(periods) for (ma, sa), (mb, sb) in zip(da, db))
    vol_ratio = sorted(math.sqrt(sa / sb) for (_, sa), (_, sb) in zip(da, db))
    return {"probAGreater": sum(1 for d in diff if d > 0) / len(diff), "diffMean": LA.mean(diff),
            "diffCI95": [LA.quantile(diff, 0.025), LA.quantile(diff, 0.975)], "volRatioMedian": LA.quantile(vol_ratio, 0.5), "draws": draws}


def effect_size(a: list[float], b: list[float]) -> float | None:
    """Cohen's d of mean returns (BEST-style comparison summary)."""
    sa, sb = LA.variance(a), LA.variance(b)
    pooled = math.sqrt((sa + sb) / 2)
    return (LA.mean(a) - LA.mean(b)) / pooled if pooled > 0 else None


# --------------------------------------------------------------------------- Kalman rolling regression (pairs)
def kalman_regression(y: list[float], x: list[float], delta: float = 1e-4, obs_var: float = 1e-3, warmup: int = 20) -> dict:
    """State θ_t = [α_t, β_t] follows a random walk with transition covariance (δ / (1 − δ))·I; observation
    y_t = α_t + β_t x_t + ε_t, ε ~ N(0, obs_var). Returns the filtered α, β, the prediction error e_t and its variance
    Q_t, and the standardised error z_t = e_t / √Q_t that pairs rules trade on (|z| > entry, exit at 0)."""
    n = len(y)
    theta = [0.0, 1.0]
    P = [[1.0, 0.0], [0.0, 1.0]]
    Vw = delta / (1 - delta)
    alphas, betas, errs, qs, zs = [], [], [], [], []
    for t in range(n):
        H = [1.0, x[t]]
        # predict
        P = [[P[0][0] + Vw, P[0][1]], [P[1][0], P[1][1] + Vw]]
        yhat = theta[0] + theta[1] * x[t]
        e = y[t] - yhat
        PH = [P[0][0] * H[0] + P[0][1] * H[1], P[1][0] * H[0] + P[1][1] * H[1]]
        Q = H[0] * PH[0] + H[1] * PH[1] + obs_var
        K = [PH[0] / Q, PH[1] / Q]
        theta = [theta[0] + K[0] * e, theta[1] + K[1] * e]
        P = [[P[0][0] - K[0] * PH[0], P[0][1] - K[0] * PH[1]], [P[1][0] - K[1] * PH[0], P[1][1] - K[1] * PH[1]]]
        alphas.append(theta[0])
        betas.append(theta[1])
        errs.append(e)
        qs.append(Q)
        zs.append(e / math.sqrt(Q) if Q > 0 and t >= warmup else None)
    return {"alpha": alphas, "beta": betas, "error": errs, "errorVar": qs, "z": zs, "delta": delta, "obsVar": obs_var}


def kalman_pairs_backtest(y: list[float], x: list[float], entry: float = 1.0, exit_: float = 0.0, delta: float = 1e-4, cost: float = 0.0) -> dict:
    """Long-spread / short-spread rule on the Kalman z (book ch. 10, "Bayesian rolling regression for pairs trading").
    Returns per-period P&L of a unit-notional spread position; the hedge uses the previous session's β so nothing
    after t enters the decision. Market-neutral in notional, not simulated by the paper engine (reference only)."""
    kf = kalman_regression(y, x, delta)
    z = kf["z"]
    pos = 0  # +1 long spread (long y, short β x), −1 short spread
    pnl: list[float] = []
    trades = 0
    for t in range(1, len(y)):
        if z[t - 1] is None:
            pnl.append(0.0)
            continue
        beta = kf["beta"][t - 1]
        spread_change = (y[t] - y[t - 1]) - beta * (x[t] - x[t - 1])
        pnl.append(pos * spread_change / max(1e-9, abs(y[t - 1])) - (cost if False else 0.0))
        zt = z[t - 1]
        new = pos
        if pos == 0:
            new = -1 if zt > entry else 1 if zt < -entry else 0
        elif pos == 1 and zt >= -exit_:
            new = 0
        elif pos == -1 and zt <= exit_:
            new = 0
        if new != pos:
            trades += 1
            pnl[-1] -= cost
        pos = new
    sd = LA.std(pnl)
    return {"pnl": pnl, "trades": trades, "sharpe": (LA.mean(pnl) / sd * math.sqrt(252)) if sd > 0 else None, "total": sum(pnl),
            "lastZ": z[-1], "lastBeta": kf["beta"][-1], "lastAlpha": kf["alpha"][-1]}


# --------------------------------------------------------------------------- MAP logistic
def map_logistic(X: list[list[float]], y: list[int], prior_sd: float = 1.0) -> L.LogisticModel:
    """Gaussian prior N(0, prior_sd²) on standardised coefficients ⇒ L2 penalty 1/prior_sd²."""
    return L.logistic(X, y, l2=1.0 / (prior_sd * prior_sd))


# --------------------------------------------------------------------------- stochastic volatility (approximate)
def stochastic_volatility_filter(r: list[float], q: float = 0.02) -> dict:
    """log σ²_t follows a random walk; the observation log r_t² = log σ²_t + log χ²₁ noise (mean −1.27, variance
    π²/2). A Kalman filter on that linearised model gives a smooth volatility path — the quasi-maximum-likelihood
    approximation (Harvey-Ruiz-Shephard) of the chapter's PyMC3 stochastic volatility model."""
    obs = [math.log(max(x * x, 1e-12)) + 1.27 for x in r]
    v = 2.0
    h = LA.mean(obs[: min(60, len(obs))]) if obs else 0.0
    P = 1.0
    out = []
    for z in obs:
        P += q
        K = P / (P + math.pi ** 2 / 2)
        h = h + K * (z - h)
        P = (1 - K) * P
        out.append(math.exp(h / 2))
    return {"sigma": out, "q": q, "lastSigma": out[-1] if out else None}

"""Alpha factors and factor evaluation (Jansen, *ML for Algorithmic Trading*, ch. 4).

Two halves:

1. **Factor library.** Causal indicators on plain lists (the TA-Lib set the book uses: Bollinger %B and bandwidth,
   MACD, stochastic oscillator, Williams %R, OBV, CCI, ADX, Aroon, Ultimate Oscillator, NATR, PPO, MFI), a 1-D Kalman
   filter for denoising, multi-horizon momentum with the one-month skip, short-term reversal, volatility, size and
   liquidity (Amihud) proxies, rolling beta, and value / quality factors read from stored fundamentals. Every
   function returns a list the same length as its input where element i uses bars 0..i only.

2. **Alphalens-style evaluation.** Forward returns by horizon, the information coefficient (Spearman rank
   correlation between the factor and the forward return across stocks on each date) with its mean, standard
   deviation, risk-adjusted IC and t-statistic, mean forward return by factor quantile with the top-minus-bottom
   spread, factor turnover of the top quantile, and the fundamental law of active management
   (IR ≈ IC · √breadth).

Everything is pure Python. Costs are O(stocks × dates) per factor plus a sort per date for the ranks.
"""

from __future__ import annotations

import math
from collections import deque

from .. import features as F
from . import linalg as LA

# --------------------------------------------------------------------------- TA-Lib style indicators
def bollinger(c: list[float], n: int = 20, k: float = 2.0) -> tuple[list[float | None], list[float | None]]:
    """(%B, bandwidth). %B = (close − lower) / (upper − lower); bandwidth = (upper − lower) / middle."""
    m, sd = F.sma(c, n), F.rolling_std(c, n)
    pb: list[float | None] = [None] * len(c)
    bw: list[float | None] = [None] * len(c)
    for i in range(len(c)):
        if m[i] is None or sd[i] is None:
            continue
        up, lo = m[i] + k * sd[i], m[i] - k * sd[i]
        width = up - lo
        pb[i] = (c[i] - lo) / width if width > 0 else 0.5
        bw[i] = width / m[i] if m[i] else None
    return pb, bw


def macd(c: list[float], fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """(MACD line, signal line, histogram), all as a fraction of price so stocks are comparable."""
    ef, es = F.ema(c, fast), F.ema(c, slow)
    line: list[float | None] = [None if (ef[i] is None or es[i] is None or not c[i]) else (ef[i] - es[i]) / c[i] for i in range(len(c))]
    first = next((i for i, v in enumerate(line) if v is not None), None)
    sig: list[float | None] = [None] * len(c)
    if first is not None:
        vals = [v for v in line[first:]]
        e = F.ema(vals, signal)
        sig[first:] = e
    hist = [None if (line[i] is None or sig[i] is None) else line[i] - sig[i] for i in range(len(c))]
    return line, sig, hist


def stochastic(h: list[float], l: list[float], c: list[float], n: int = 14, d: int = 3) -> tuple[list[float | None], list[float | None]]:
    """(%K, %D): position of the close in the n-bar high-low range, 0..100, and its d-bar average."""
    hh, ll = _rolling_max(h, n), _rolling_min(l, n)
    k: list[float | None] = [None] * len(c)
    for i in range(len(c)):
        if hh[i] is None or ll[i] is None:
            continue
        rng = hh[i] - ll[i]
        k[i] = 100.0 * (c[i] - ll[i]) / rng if rng > 0 else 50.0
    first = next((i for i, v in enumerate(k) if v is not None), None)
    dd: list[float | None] = [None] * len(c)
    if first is not None:
        dd[first:] = F.sma([v for v in k[first:]], d)
    return k, dd


def williams_r(h: list[float], l: list[float], c: list[float], n: int = 14) -> list[float | None]:
    hh, ll = _rolling_max(h, n), _rolling_min(l, n)
    out: list[float | None] = [None] * len(c)
    for i in range(len(c)):
        if hh[i] is None or ll[i] is None:
            continue
        rng = hh[i] - ll[i]
        out[i] = -100.0 * (hh[i] - c[i]) / rng if rng > 0 else -50.0
    return out


def obv(c: list[float], v: list[float]) -> list[float]:
    out = [0.0] * len(c)
    for i in range(1, len(c)):
        out[i] = out[i - 1] + (v[i] if c[i] > c[i - 1] else -v[i] if c[i] < c[i - 1] else 0.0)
    return out


def obv_slope(c: list[float], v: list[float], n: int = 20) -> list[float | None]:
    """OBV change over n bars scaled by the n-bar volume total (comparable across stocks)."""
    o = obv(c, v)
    vs = F.sma(v, n)
    return [None if i < n or not vs[i] else (o[i] - o[i - n]) / (vs[i] * n) for i in range(len(c))]


def cci(h: list[float], l: list[float], c: list[float], n: int = 20) -> list[float | None]:
    tp = [(h[i] + l[i] + c[i]) / 3 for i in range(len(c))]
    m = F.sma(tp, n)
    out: list[float | None] = [None] * len(c)
    for i in range(n - 1, len(c)):
        md = sum(abs(tp[k] - m[i]) for k in range(i - n + 1, i + 1)) / n
        out[i] = (tp[i] - m[i]) / (0.015 * md) if md > 0 else 0.0
    return out


def adx(h: list[float], l: list[float], c: list[float], n: int = 14) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """(ADX, +DI, −DI), Wilder smoothing."""
    n_ = len(c)
    tr = F.true_range(h, l, c)
    pdm = [0.0] * n_
    ndm = [0.0] * n_
    for i in range(1, n_):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if up > dn and up > 0 else 0.0
        ndm[i] = dn if dn > up and dn > 0 else 0.0
    adx_out: list[float | None] = [None] * n_
    pdi: list[float | None] = [None] * n_
    ndi: list[float | None] = [None] * n_
    if n_ <= 2 * n:
        return adx_out, pdi, ndi
    s_tr, s_p, s_n = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(ndm[1:n + 1])
    dx_hist: list[float] = []
    a = None
    for i in range(n + 1, n_):
        s_tr = s_tr - s_tr / n + tr[i]
        s_p = s_p - s_p / n + pdm[i]
        s_n = s_n - s_n / n + ndm[i]
        p = 100 * s_p / s_tr if s_tr > 0 else 0.0
        q = 100 * s_n / s_tr if s_tr > 0 else 0.0
        pdi[i], ndi[i] = p, q
        dx = 100 * abs(p - q) / (p + q) if (p + q) > 0 else 0.0
        if a is None:
            dx_hist.append(dx)
            if len(dx_hist) == n:
                a = sum(dx_hist) / n
                adx_out[i] = a
        else:
            a = (a * (n - 1) + dx) / n
            adx_out[i] = a
    return adx_out, pdi, ndi


def aroon(h: list[float], l: list[float], n: int = 25) -> tuple[list[float | None], list[float | None]]:
    """(Aroon up, Aroon down): 100 × (n − bars since the n-bar high/low) / n."""
    up: list[float | None] = [None] * len(h)
    dn: list[float | None] = [None] * len(h)
    for i in range(n, len(h)):
        win_h = h[i - n:i + 1]
        win_l = l[i - n:i + 1]
        ih = max(range(len(win_h)), key=lambda k: (win_h[k], k))
        il = min(range(len(win_l)), key=lambda k: (win_l[k], -k))
        up[i] = 100.0 * (n - (n - ih)) / n
        dn[i] = 100.0 * (n - (n - il)) / n
    return up, dn


def ultimate_oscillator(h: list[float], l: list[float], c: list[float], s: int = 7, m: int = 14, lg: int = 28) -> list[float | None]:
    n = len(c)
    bp = [0.0] * n
    tr = [0.0] * n
    for i in range(1, n):
        lo = min(l[i], c[i - 1])
        hi = max(h[i], c[i - 1])
        bp[i] = c[i] - lo
        tr[i] = hi - lo
    out: list[float | None] = [None] * n

    def avg(i, k):
        t = sum(tr[i - k + 1:i + 1])
        return sum(bp[i - k + 1:i + 1]) / t if t > 0 else 0.0

    for i in range(lg, n):
        out[i] = 100.0 * (4 * avg(i, s) + 2 * avg(i, m) + avg(i, lg)) / 7
    return out


def natr(h: list[float], l: list[float], c: list[float], n: int = 14) -> list[float | None]:
    a = F.atr(h, l, c, n)
    return [None if a[i] is None or not c[i] else 100.0 * a[i] / c[i] for i in range(len(c))]


def ppo(c: list[float], fast: int = 12, slow: int = 26) -> list[float | None]:
    ef, es = F.ema(c, fast), F.ema(c, slow)
    return [None if ef[i] is None or not es[i] else 100.0 * (ef[i] - es[i]) / es[i] for i in range(len(c))]


def mfi(h: list[float], l: list[float], c: list[float], v: list[float], n: int = 14) -> list[float | None]:
    tp = [(h[i] + l[i] + c[i]) / 3 for i in range(len(c))]
    mf = [tp[i] * v[i] for i in range(len(c))]
    out: list[float | None] = [None] * len(c)
    for i in range(n, len(c)):
        pos = sum(mf[k] for k in range(i - n + 1, i + 1) if tp[k] > tp[k - 1])
        neg = sum(mf[k] for k in range(i - n + 1, i + 1) if tp[k] < tp[k - 1])
        out[i] = 100.0 - 100.0 / (1 + pos / neg) if neg > 0 else 100.0
    return out


def kalman_filter(xs: list[float], q: float = 1e-5, r: float = 1e-2) -> list[float]:
    """1-D local-level Kalman filter (book ch. 4, "Denoising alpha factors with the Kalman filter"): the state is
    the unobserved level, the observation is the close. `q` is the process (transition) variance and `r` the
    observation variance, both relative to squared price scaled by the first observation so the defaults work for
    any price level. Returns the filtered level at every bar (causal)."""
    if not xs:
        return []
    scale = xs[0] * xs[0] if xs[0] else 1.0
    q, r = q * scale, r * scale
    x, p = xs[0], 1.0 * scale
    out = [x]
    for z in xs[1:]:
        p = p + q
        k = p / (p + r)
        x = x + k * (z - x)
        p = (1 - k) * p
        out.append(x)
    return out


def _rolling_max(xs: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(xs)
    dq: deque[int] = deque()
    for i, x in enumerate(xs):
        while dq and xs[dq[-1]] <= x:
            dq.pop()
        dq.append(i)
        if dq[0] <= i - n:
            dq.popleft()
        if i >= n - 1:
            out[i] = xs[dq[0]]
    return out


def _rolling_min(xs: list[float], n: int) -> list[float | None]:
    neg = _rolling_max([-x for x in xs], n)
    return [None if v is None else -v for v in neg]


def rolling_beta(r: list[float], rb: list[float], n: int = 60) -> list[float | None]:
    """Rolling OLS slope of stock returns on benchmark returns (aligned lists)."""
    out: list[float | None] = [None] * len(r)
    for i in range(n - 1, len(r)):
        a, b = r[i - n + 1:i + 1], rb[i - n + 1:i + 1]
        ma, mb = sum(a) / n, sum(b) / n
        vb = sum((y - mb) ** 2 for y in b)
        out[i] = sum((x - ma) * (y - mb) for x, y in zip(a, b)) / vb if vb > 0 else None
    return out


def amihud_illiquidity(c: list[float], v: list[float], n: int = 20) -> list[float | None]:
    """Average |return| / traded value over n bars (×1e9 for readability): higher = less liquid."""
    lr = F.log_returns(c)
    ratio = [abs(lr[i]) / (c[i] * v[i]) * 1e9 if c[i] * v[i] > 0 else None for i in range(len(c))]
    out: list[float | None] = [None] * len(c)
    for i in range(n - 1, len(c)):
        w = [x for x in ratio[i - n + 1:i + 1] if x is not None]
        out[i] = sum(w) / len(w) if len(w) >= n // 2 else None
    return out


# --------------------------------------------------------------------------- factor set
# (key, label, group, higher-is-better-hypothesis, book reference)
FACTOR_META: list[tuple[str, str, str, str]] = [
    ("mom_1m", "1-month return", "momentum", "ch. 4 momentum (short horizon often reverses)"),
    ("mom_3m", "3-month return", "momentum", "ch. 4 momentum"),
    ("mom_6m", "6-month return", "momentum", "ch. 4 momentum"),
    ("mom_12m_skip", "12-month return skipping the last month", "momentum", "ch. 4 Jegadeesh-Titman 12-1 momentum"),
    ("rev_1w", "1-week return (reversal candidate)", "reversal", "ch. 4 short-term reversal"),
    ("vol_20", "20-session realised volatility", "volatility", "ch. 4 low-volatility anomaly (expect negative IC)"),
    ("vol_60", "60-session realised volatility", "volatility", "ch. 4 low-volatility anomaly"),
    ("beta_60", "60-session beta to the benchmark", "volatility", "ch. 4 betting against beta (expect negative IC)"),
    ("size_tv", "Size proxy: log 20-day average traded value", "size", "ch. 4 size anomaly (expect negative IC)"),
    ("amihud", "Amihud illiquidity (20 sessions)", "liquidity", "ch. 4 liquidity premium"),
    ("rsi_14", "RSI 14", "technical", "ch. 4 TA-Lib momentum indicator"),
    ("macd_hist", "MACD histogram / price", "technical", "ch. 4 TA-Lib"),
    ("bb_pctb", "Bollinger %B (20, 2)", "technical", "ch. 4 TA-Lib"),
    ("bb_width", "Bollinger bandwidth (20, 2)", "volatility", "ch. 4 TA-Lib"),
    ("stoch_k", "Stochastic %K (14)", "technical", "ch. 4 TA-Lib"),
    ("williams_r", "Williams %R (14)", "technical", "ch. 4 TA-Lib"),
    ("cci_20", "Commodity Channel Index (20)", "technical", "ch. 4 TA-Lib"),
    ("adx_14", "ADX 14 (trend strength)", "technical", "ch. 4 TA-Lib"),
    ("aroon_osc", "Aroon oscillator (25)", "technical", "ch. 4 TA-Lib"),
    ("ult_osc", "Ultimate oscillator", "technical", "ch. 4 TA-Lib"),
    ("natr_14", "Normalised ATR 14", "volatility", "ch. 4 TA-Lib"),
    ("ppo", "Percentage price oscillator", "technical", "ch. 4 TA-Lib"),
    ("mfi_14", "Money flow index 14", "technical", "ch. 4 TA-Lib"),
    ("obv_slope", "OBV 20-session slope / volume", "volume", "ch. 4 TA-Lib"),
    ("kalman_dev", "Close vs Kalman-filtered level", "technical", "ch. 4 Kalman denoising"),
    ("dist_sma200", "Price vs SMA 200", "trend", "ch. 4 trend"),
    ("high_252", "Price vs 52-week high", "momentum", "ch. 4 52-week-high momentum"),
    ("ep", "Earnings yield (1 / P/E)", "value", "ch. 4 value factors (from stored fundamentals)"),
    ("bp", "Book-to-price (1 / P/B)", "value", "ch. 4 value factors"),
    ("roe", "Return on equity (TTM)", "quality", "ch. 4 quality factors"),
    ("net_margin", "Net margin", "quality", "ch. 4 quality factors"),
    ("leverage", "Debt to equity (expect negative IC)", "quality", "ch. 4 quality factors"),
    ("rev_growth", "Revenue growth YoY", "growth", "ch. 4 fundamentals"),
]
FACTOR_KEYS = [k for k, *_ in FACTOR_META]
FUNDAMENTAL_KEYS = {"ep": ("ratios", "pe", "inv"), "bp": ("ratios", "pb", "inv"), "roe": ("ratios", "roeTTM", "id"),
                    "net_margin": ("ratios", "netMargin", "id"), "leverage": ("ratios", "debtToEquity", "id"), "rev_growth": ("growth", "revenueYoY", "id")}


def compute_factors(s, bench=None, fundamentals: dict | None = None) -> dict[str, list[float | None]]:
    """Every factor for one Series (objects with .dates/.o/.h/.l/.c/.v). Fundamentals, when given, are the
    `apps.marketdata.fundamentals.summary` dict and are treated as a constant across the window (the latest
    reported values); they are point-in-time only to the extent the stored statements are."""
    c, h, l, v = s.c, s.h, s.l, s.v
    n = len(c)
    out: dict[str, list[float | None]] = {}
    out["mom_1m"] = F.roc(c, 21)
    out["mom_3m"] = F.roc(c, 63)
    out["mom_6m"] = F.roc(c, 126)
    out["mom_12m_skip"] = [None if i < 252 or c[i - 252] <= 0 else c[i - 21] / c[i - 252] - 1 for i in range(n)]
    out["rev_1w"] = F.roc(c, 5)
    out["vol_20"] = F.realized_vol(c, 20)
    out["vol_60"] = F.realized_vol(c, 60)
    lr = F.log_returns(c)
    if bench is not None and len(bench):
        bmap = dict(zip(bench.dates, F.log_returns(bench.c)))
        rb = [bmap.get(d, 0.0) for d in s.dates]
        out["beta_60"] = rolling_beta(lr, rb, 60)
    else:
        out["beta_60"] = [None] * n
    tv = F.sma([c[i] * v[i] for i in range(n)], 20)
    out["size_tv"] = [None if not x or x <= 0 else math.log(x) for x in tv]
    out["amihud"] = amihud_illiquidity(c, v, 20)
    out["rsi_14"] = F.rsi(c, 14)
    _, _, hist = macd(c)
    out["macd_hist"] = hist
    pb, bw = bollinger(c)
    out["bb_pctb"], out["bb_width"] = pb, bw
    k, _d = stochastic(h, l, c)
    out["stoch_k"] = k
    out["williams_r"] = williams_r(h, l, c)
    out["cci_20"] = cci(h, l, c, 20)
    a, _p, _q = adx(h, l, c, 14)
    out["adx_14"] = a
    up, dn = aroon(h, l, 25)
    out["aroon_osc"] = [None if up[i] is None else up[i] - dn[i] for i in range(n)]
    out["ult_osc"] = ultimate_oscillator(h, l, c)
    out["natr_14"] = natr(h, l, c, 14)
    out["ppo"] = ppo(c)
    out["mfi_14"] = mfi(h, l, c, v, 14)
    out["obv_slope"] = obv_slope(c, v, 20)
    kf = kalman_filter(c)
    out["kalman_dev"] = [c[i] / kf[i] - 1 if kf[i] else None for i in range(n)]
    m200 = F.sma(c, 200)
    out["dist_sma200"] = [None if m200[i] is None else c[i] / m200[i] - 1 for i in range(n)]
    hi = F.prior_high(h, 252)
    out["high_252"] = [None if hi[i] is None else c[i] / max(hi[i], h[i]) - 1 for i in range(n)]
    for key, (sect, item, mode) in FUNDAMENTAL_KEYS.items():
        val = None
        if fundamentals:
            raw = (fundamentals.get(sect) or {}).get(item)
            if raw is not None and isinstance(raw, (int, float)) and math.isfinite(raw):
                val = (1.0 / raw if raw else None) if mode == "inv" else float(raw)
        out[key] = [val] * n
    return out


def forward_returns(c: list[float], horizons: tuple[int, ...] = (1, 5, 21)) -> dict[int, list[float | None]]:
    """c[i+h] / c[i] − 1 for each horizon; None where the future is not in the data."""
    n = len(c)
    return {h: [c[i + h] / c[i] - 1 if i + h < n and c[i] > 0 else None for i in range(n)] for h in horizons}


# --------------------------------------------------------------------------- Alphalens-style evaluation
def information_coefficient(factor: list[float], fwd: list[float]) -> float | None:
    """Spearman rank correlation across the cross-section on one date."""
    return LA.spearman(factor, fwd)


def quantile_labels(values: list[float], q: int) -> list[int]:
    """Quantile 1..q of each value within the cross-section (1 = lowest)."""
    n = len(values)
    order = sorted(range(n), key=lambda i: values[i])
    out = [0] * n
    for pos, i in enumerate(order):
        out[i] = min(q, int(pos * q / n) + 1)
    return out


def evaluate_factor(panel: list[tuple], horizons: tuple[int, ...] = (1, 5, 21), quantiles: int = 5, min_stocks: int = 20) -> dict:
    """`panel` is a list over dates of (date, [(symbol, factor_value, {h: fwd_return})...]). Produces, for each
    horizon: IC statistics, mean forward return per quantile, top-minus-bottom spread, top-quantile turnover and the
    fundamental law's implied information ratio. Forward returns are per horizon, not annualised."""
    out: dict = {"dates": len(panel), "horizons": {}}
    for h in horizons:
        ics: list[float] = []
        qret: dict[int, list[float]] = {q: [] for q in range(1, quantiles + 1)}
        top_prev: set | None = None
        turnovers: list[float] = []
        breadths: list[int] = []
        prev_date_idx = -1
        for idx, (d, rows) in enumerate(panel):
            usable = [(sym, f, fr[h]) for sym, f, fr in rows if f is not None and fr.get(h) is not None]
            if len(usable) < min_stocks:
                continue
            fv = [u[1] for u in usable]
            rv = [u[2] for u in usable]
            ic = information_coefficient(fv, rv)
            if ic is None:
                continue
            ics.append(ic)
            breadths.append(len(usable))
            labels = quantile_labels(fv, quantiles)
            sums = [0.0] * (quantiles + 1)
            cnts = [0] * (quantiles + 1)
            for lab, r in zip(labels, rv):
                sums[lab] += r
                cnts[lab] += 1
            for q in range(1, quantiles + 1):
                if cnts[q]:
                    qret[q].append(sums[q] / cnts[q])
            top = {u[0] for u, lab in zip(usable, labels) if lab == quantiles}
            if top_prev is not None and top and idx - prev_date_idx >= h:
                turnovers.append(len(top - top_prev) / len(top))
                top_prev, prev_date_idx = top, idx
            elif top_prev is None:
                top_prev, prev_date_idx = top, idx
        if not ics:
            out["horizons"][h] = {"periods": 0}
            continue
        m = LA.mean(ics)
        sd = LA.std(ics)
        qmeans = {q: (LA.mean(v) if v else None) for q, v in qret.items()}
        qs = [q for q in range(1, quantiles + 1) if qmeans[q] is not None]
        mono = LA.spearman([float(q) for q in qs], [qmeans[q] for q in qs]) if len(qs) >= 3 else None
        breadth = LA.mean([float(b) for b in breadths]) * 252.0 / h if breadths else 0.0
        out["horizons"][h] = {
            "periods": len(ics), "icMean": m, "icStd": sd, "icIR": (m / sd) if sd > 0 else None,
            "icT": (m / sd * math.sqrt(len(ics))) if sd > 0 else None, "icPositiveShare": sum(1 for x in ics if x > 0) / len(ics),
            "quantileMeanReturn": {str(q): qmeans[q] for q in range(1, quantiles + 1)},
            "spread": (qmeans[quantiles] - qmeans[1]) if qmeans[quantiles] is not None and qmeans[1] is not None else None,
            "monotonicity": mono, "topQuantileTurnover": LA.mean(turnovers) if turnovers else None,
            "avgBreadth": LA.mean([float(b) for b in breadths]) if breadths else None,
            "fundamentalLawIR": fundamental_law(m, breadth),
        }
    return out


def fundamental_law(ic: float, breadth: float) -> float | None:
    """Grinold-Kahn: IR ≈ IC · √BR with BR = independent bets per year."""
    return ic * math.sqrt(breadth) if breadth > 0 else None


def build_panel(series_list: list, bench, factors: dict[str, dict[str, list]] | None, horizons: tuple[int, ...], dates: list, fundamentals: dict | None = None) -> dict[str, list[tuple]]:
    """Factor panels for a list of Series on the given dates: {factor_key: [(date, [(symbol, value, {h: fwd})...])...]}.
    `factors` may carry precomputed per-symbol factor dicts; otherwise they are computed here."""
    per_sym: dict[str, dict] = {}
    for s in series_list:
        f = (factors or {}).get(s.symbol) or compute_factors(s, bench, (fundamentals or {}).get(s.symbol))
        fr = forward_returns(s.c, horizons)
        per_sym[s.symbol] = {"idx": s.index_of(), "f": f, "fr": fr}
    panels: dict[str, list[tuple]] = {k: [] for k in FACTOR_KEYS}
    for d in dates:
        rows_by_factor: dict[str, list] = {k: [] for k in FACTOR_KEYS}
        for sym, rec in per_sym.items():
            i = rec["idx"].get(d)
            if i is None:
                continue
            fwd = {h: rec["fr"][h][i] for h in horizons}
            for k in FACTOR_KEYS:
                val = rec["f"][k][i] if i < len(rec["f"][k]) else None
                if val is not None and math.isfinite(val):
                    rows_by_factor[k].append((sym, val, fwd))
        for k in FACTOR_KEYS:
            panels[k].append((d, rows_by_factor[k]))
    return panels

"""Strategy hypothesis space.

A *candidate* is (family, core params, overlay params). Families encode a market hypothesis
(trend persistence, mean reversion, breakout after compression, ...). Overlays add the risk
model: a regime filter, an ATR stop and a time stop. The generator samples candidates from
this space; nothing is assumed to work until it survives validation.

All signals are computed on the close of bar i using data up to i; the backtester fills them
at the open of bar i+1.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import random
from dataclasses import dataclass
from typing import Callable

from . import features as F
from .data import Series
from .stats import spread_series


class Ctx:
    """Per-series indicator cache so a grid of candidates reuses computations."""

    def __init__(self, s: Series, bench_up: dict | None = None):
        self.s = s
        self.bench_up = bench_up or {}
        self._cache: dict = {}
        # (partner Series, hedge ratio) for the relative-value family; set by the research Lab or the decision
        # context from an Engle-Granger screen of same-sector peers. None = no cointegrated peer -> no signals.
        self.partner: tuple[Series, float] | None = None

    def get(self, name: str, *args):
        key = (name, *args)
        if key not in self._cache:
            s = self.s
            fn = {
                "sma": lambda n: F.sma(s.c, n),
                "ema": lambda n: F.ema(s.c, n),
                "atr": lambda n: F.atr(s.h, s.l, s.c, n),
                "rsi": lambda n: F.rsi(s.c, n),
                "hi": lambda n: F.prior_high(s.h, n),
                "lo": lambda n: F.prior_low(s.l, n),
                "roc": lambda n: F.roc(s.c, n),
                "z": lambda n: F.zscore(s.c, n),
                "vol": lambda n: F.realized_vol(s.c, n),
                "vma": lambda n: F.sma(s.v, n),
            }[name]
            self._cache[key] = fn(*args)
        return self._cache[key]


@dataclass(frozen=True)
class Family:
    id: str
    label: str
    kind: str  # trend | momentum | breakout | mean_reversion | volatility | cross_sectional | ml
    hypothesis: str
    entry: str
    exit: str
    grid: dict
    valid: Callable[[dict], bool] = lambda p: True
    signals: Callable[[Ctx, dict], tuple[list[bool], list[bool]]] | None = None
    warmup: Callable[[dict], int] = lambda p: 200


def _gt(a, b):
    return a is not None and b is not None and a > b


def _lt(a, b):
    return a is not None and b is not None and a < b


def _sig_ma_cross(x: Ctx, p):
    f, s = x.get("ema", p["fast"]), x.get("ema", p["slow"])
    n = len(x.s)
    en, ex = [False] * n, [False] * n
    for i in range(1, n):
        en[i] = _gt(f[i], s[i]) and not _gt(f[i - 1], s[i - 1])
        ex[i] = _lt(f[i], s[i])
    return en, ex


def _sig_tsmom(x: Ctx, p):
    r, m = x.get("roc", p["lookback"]), x.get("sma", 200)
    n, c = len(x.s), x.s.c
    en, ex = [False] * n, [False] * n
    th = p["threshold"]
    for i in range(1, n):
        en[i] = r[i] is not None and r[i] > th and (r[i - 1] is None or r[i - 1] <= th) and _gt(c[i], m[i])
        ex[i] = r[i] is not None and r[i] < 0
    return en, ex


def _sig_donchian(x: Ctx, p):
    hi, lo = x.get("hi", p["entry_n"]), x.get("lo", p["exit_n"])
    n, c = len(x.s), x.s.c
    return [_gt(c[i], hi[i]) for i in range(n)], [_lt(c[i], lo[i]) for i in range(n)]


def _sig_squeeze(x: Ctx, p):
    """Volatility compression (short ATR well below long ATR) followed by a range break."""
    a_s, a_l, hi = x.get("atr", 10), x.get("atr", 100), x.get("hi", p["entry_n"])
    m = x.get("sma", 20)
    n, c = len(x.s), x.s.c
    en, ex = [False] * n, [False] * n
    for i in range(1, n):
        compressed = a_s[i - 1] is not None and a_l[i - 1] and a_s[i - 1] / a_l[i - 1] < p["ratio"]
        en[i] = bool(compressed) and _gt(c[i], hi[i])
        ex[i] = _lt(c[i], m[i])
    return en, ex


def _sig_zrev(x: Ctx, p):
    z, trend = x.get("z", p["n"]), x.get("sma", 200)
    n, c = len(x.s), x.s.c
    en, ex = [False] * n, [False] * n
    for i in range(n):
        ok_trend = (not p["trend_filter"]) or _gt(c[i], trend[i])
        en[i] = z[i] is not None and z[i] < -p["k"] and ok_trend
        ex[i] = z[i] is not None and z[i] > 0
    return en, ex


def _sig_rsi2(x: Ctx, p):
    r, m200, m5 = x.get("rsi", 2), x.get("sma", 200), x.get("sma", 5)
    n, c = len(x.s), x.s.c
    return (
        [r[i] is not None and r[i] < p["threshold"] and _gt(c[i], m200[i]) for i in range(n)],
        [_gt(c[i], m5[i]) for i in range(n)],
    )


def _sig_lowvol_trend(x: Ctx, p):
    """Trend persistence only while the stock's own volatility is in the lower part of its range."""
    m, vol = x.get("sma", p["ma"]), x.get("vol", 20)
    n, c = len(x.s), x.s.c
    rank = x._cache.setdefault(("volrank",), F.rolling_percentile_rank(vol, 252))
    en, ex = [False] * n, [False] * n
    for i in range(1, n):
        calm = rank[i] is not None and rank[i] < p["max_vol_pct"]
        above = _gt(c[i], m[i])
        en[i] = calm and above and not (_gt(c[i - 1], m[i - 1]) and rank[i - 1] is not None and rank[i - 1] < p["max_vol_pct"])
        ex[i] = _lt(c[i], m[i]) or (rank[i] is not None and rank[i] > 0.9)
    return en, ex


def _sig_volume_break(x: Ctx, p):
    hi, vma, m = x.get("hi", p["lookback"]), x.get("vma", 20), x.get("sma", 20)
    n, c, v = len(x.s), x.s.c, x.s.v
    en = [False] * n
    for i in range(1, n):
        en[i] = _gt(c[i], hi[i]) and vma[i - 1] is not None and vma[i - 1] > 0 and v[i] >= p["vol_mult"] * vma[i - 1]
    return en, [_lt(c[i], m[i]) for i in range(n)]


def _sig_pair_rev(x: Ctx, p):
    """Long leg of a pairs trade (Chan ex. 3.6 / 7.2): buy when the stock's log-price spread against its
    cointegrated sector peer is unusually low; exit when the spread is back at its rolling mean."""
    n = len(x.s)
    en, ex = [False] * n, [False] * n
    if not x.partner:
        return en, ex
    key = ("spread_z", p["n"])
    if key not in x._cache:
        partner, beta = x.partner
        sp = spread_series(x.s, partner, beta)
        first = next((i for i, v in enumerate(sp) if v is not None), None)
        z: list = [None] * n
        if first is not None:
            z[first:] = F.zscore([v for v in sp[first:]], p["n"])
        x._cache[key] = z
    z = x._cache[key]
    for i in range(n):
        en[i] = z[i] is not None and z[i] < -p["k"]
        ex[i] = z[i] is not None and z[i] >= 0
    return en, ex


FAMILIES: dict[str, Family] = {f.id: f for f in [
    Family("ma_cross", "EMA trend crossover", "trend",
           "Trends persist: once a fast average moves above a slow one, prices keep drifting up more often than not.",
           "Fast EMA crosses above slow EMA", "Fast EMA back below slow EMA",
           {"fast": [10, 20, 30], "slow": [50, 100, 150]}, lambda p: p["fast"] * 2 <= p["slow"], _sig_ma_cross,
           lambda p: p["slow"] + 5),
    Family("tsmom", "Time-series momentum", "momentum",
           "Stocks with strong past returns over months continue to outperform over the following weeks.",
           "N-day return crosses above threshold while price is above SMA 200", "N-day return turns negative",
           {"lookback": [63, 126, 189], "threshold": [0.05, 0.10, 0.20]}, signals=_sig_tsmom,
           warmup=lambda p: max(200, p["lookback"]) + 5),
    Family("donchian", "Donchian breakout", "breakout",
           "A close above the recent range high starts a move that is larger than the typical daily noise.",
           "Close above prior N-day high", "Close below prior M-day low",
           {"entry_n": [20, 55, 100], "exit_n": [10, 20, 40]}, lambda p: p["exit_n"] < p["entry_n"], _sig_donchian,
           lambda p: p["entry_n"] + 5),
    Family("squeeze", "Volatility-compression breakout", "volatility",
           "Volatility clusters: after an unusually quiet period, a range break is followed by expansion in that direction.",
           "ATR(10)/ATR(100) below ratio, then close above prior N-day high", "Close below SMA 20",
           {"ratio": [0.6, 0.75, 0.9], "entry_n": [10, 20, 40]}, signals=_sig_squeeze, warmup=lambda p: 110),
    Family("zrev", "Z-score mean reversion", "mean_reversion",
           "Large short-term deviations from the recent mean partly revert within days.",
           "Close more than k std devs below its N-day mean (optionally only above SMA 200)", "Close back above the mean",
           {"n": [10, 20, 40], "k": [1.5, 2.0, 2.5], "trend_filter": [0, 1]}, signals=_sig_zrev,
           warmup=lambda p: 205 if p["trend_filter"] else p["n"] + 5),
    Family("rsi2", "Short-term pullback in up-trend", "mean_reversion",
           "In a long up-trend, a sharp 1–3 day sell-off is more often bought than extended.",
           "RSI(2) below threshold and close above SMA 200", "Close above SMA 5",
           {"threshold": [5, 10, 20]}, signals=_sig_rsi2, warmup=lambda p: 205),
    Family("lowvol_trend", "Calm-trend persistence", "trend",
           "Up-trends in a stock's own low-volatility state are more persistent than those in high-volatility states.",
           "Close above SMA N while 20-day volatility ranks below the threshold of its past year", "Close below SMA N, or volatility in its top 10%",
           {"ma": [50, 100, 200], "max_vol_pct": [0.3, 0.5, 0.7]}, signals=_sig_lowvol_trend,
           warmup=lambda p: max(p["ma"], 280) + 5),
    Family("volume_break", "Volume-confirmed breakout", "breakout",
           "Breakouts with unusually high participation are less likely to fail than quiet ones.",
           "Close above prior N-day high on volume ≥ X × 20-day average", "Close below SMA 20",
           {"lookback": [20, 50], "vol_mult": [1.5, 2.0, 3.0]}, signals=_sig_volume_break,
           warmup=lambda p: p["lookback"] + 25),
    Family("pair_rev", "Relative value vs cointegrated peer", "mean_reversion",
           "A stock and a same-sector peer whose log-price spread is stationary (Engle–Granger ADF test on the development window) "
           "keep drifting back together, so a large negative deviation of the spread closes within its half-life. Long leg only: "
           "the short hedge is not simulated, so the position still carries market risk.",
           "Spread z-score (N-day) below −k against the chosen peer", "Spread back at its mean (z ≥ 0)",
           {"n": [20, 40, 60], "k": [1.5, 2.0]}, signals=_sig_pair_rev, warmup=lambda p: p["n"] + 5),
    Family("xs_mom", "Cross-sectional momentum rotation", "cross_sectional",
           "Relative strength persists: the universe's recent winners (skipping the last week) beat its laggards next month.",
           "Every R sessions, hold the top K stocks by L-day return (excluding the last 5 days), equal weight",
           "Dropped at the next rebalance when no longer in the top K",
           {"lookback": [63, 126, 252], "top_k": [3, 5, 10], "rebalance": [10, 21]}, warmup=lambda p: p["lookback"] + 10),
    Family("ml_rank", "ML-ranked rotation", "ml",
           "A supervised model fitted on the universe's own alpha factors (momentum, reversal, volatility, liquidity, technicals; "
           "Jansen, *Machine Learning for Algorithmic Trading* ch. 4, 7, 11–12) predicts which stocks rank highest over the next H "
           "sessions. The model is re-fitted at every rebalance on the trailing two years with an embargo of H sessions, so every "
           "score is out of sample.",
           "Every H sessions, hold the top K stocks by model score (features and labels ranked within the session), equal weight",
           "Dropped at the next rebalance when no longer in the top K",
           {"model": ["ridge", "lasso", "gbm", "rf"], "horizon": [10, 21], "top_k": [5, 10]}, warmup=lambda p: 330 + 2 * p["horizon"]),
]}

OVERLAYS = {
    "regime": ["none", "bench_up", "bench_up_lowvol"],
    "stop_atr": [0, 2.0, 3.0],
    "max_hold": [0, 20, 60],
}
CROSS_SECTIONAL_OVERLAYS = {"regime": ["none", "bench_up"], "stop_atr": [0], "max_hold": [0]}


def candidate_spec(family: str, params: dict, overlay: dict) -> dict:
    return {"family": family, "params": params, "overlay": overlay}


def free_parameters(spec: dict) -> int:
    """Chan ch. 3: every fitted quantity counts — core parameters plus each risk overlay that is switched on."""
    ov = spec.get("overlay", {})
    return len(spec.get("params", {})) + sum(1 for v in ov.values() if v not in (0, "none", None))


def spec_hash(spec: dict) -> str:
    return hashlib.sha1(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:16]


def all_candidates() -> list[dict]:
    out = []
    for fam in FAMILIES.values():
        keys = list(fam.grid)
        ov = CROSS_SECTIONAL_OVERLAYS if fam.kind in ("cross_sectional", "ml") else OVERLAYS
        okeys = list(ov)
        for combo in itertools.product(*(fam.grid[k] for k in keys)):
            p = dict(zip(keys, combo))
            if not fam.valid(p):
                continue
            for ocombo in itertools.product(*(ov[k] for k in okeys)):
                out.append(candidate_spec(fam.id, p, dict(zip(okeys, ocombo))))
    return out


def generate(budget: int, seed: int, tested: set[str], families: list[str] | None = None) -> list[dict]:
    """Sample up to `budget` untested candidates, stratified so every family gets a share."""
    rng = random.Random(seed)
    pool = [c for c in all_candidates() if spec_hash(c) not in tested and (not families or c["family"] in families)]
    by_fam: dict[str, list] = {}
    for c in pool:
        by_fam.setdefault(c["family"], []).append(c)
    for v in by_fam.values():
        rng.shuffle(v)
    picked: list[dict] = []
    while len(picked) < budget and any(by_fam.values()):
        for f in sorted(by_fam):
            if by_fam[f] and len(picked) < budget:
                picked.append(by_fam[f].pop())
    return picked


def describe(spec: dict) -> dict:
    fam = FAMILIES[spec["family"]]
    ov = spec["overlay"]
    risk = []
    if ov.get("regime") == "bench_up":
        risk.append("trade only while the benchmark is above its 200-day average")
    elif ov.get("regime") == "bench_up_lowvol":
        risk.append("trade only while the benchmark is above its 200-day average and its volatility is below its 1-year median")
    if ov.get("stop_atr"):
        risk.append(f"protective stop {ov['stop_atr']:g} × ATR(14) below entry")
    if ov.get("max_hold"):
        risk.append(f"time stop after {ov['max_hold']} sessions")
    cautions = []
    if fam.kind == "mean_reversion" and ov.get("stop_atr"):
        cautions.append("A stop-loss on a mean-reversion hypothesis exits at the worst point of the move unless the move is news-driven; "
                        "Chan (ch. 6–7) recommends a time stop or profit cap instead. The stop is tested here, not assumed to help.")
    if fam.kind in ("trend", "momentum", "breakout", "volatility") and not ov.get("stop_atr"):
        cautions.append("No price stop: the exit rule (the opposite signal) acts as the stop, which Chan (ch. 7) considers the natural exit for momentum-type hypotheses.")
    if fam.id == "pair_rev":
        cautions.append("Long leg only: the short hedge is not simulated, so this is a relative-value entry signal, not a market-neutral pair. "
                        "The partner and hedge ratio are chosen on the development window, so the development Sharpe is partly in-sample; the holdout is clean.")
    if fam.kind == "ml":
        cautions.append("Walk-forward machine learning: each rebalance re-fits the model on past sessions only (labels resolved before the "
                        "rebalance, with an embargo), so no score uses the future. The model class and horizon were still chosen by this search, "
                        "which the deflated Sharpe and the family's probability of backtest overfitting account for. Long only, equal weight.")
    return {
        "family": fam.id, "familyLabel": fam.label, "kind": fam.kind,
        "hypothesis": fam.hypothesis, "entry": fam.entry, "exit": fam.exit,
        "params": spec["params"], "overlay": ov,
        "riskModel": "; ".join(risk) or "rule exit only (no stop)",
        "freeParameters": free_parameters(spec), "cautions": cautions,
    }

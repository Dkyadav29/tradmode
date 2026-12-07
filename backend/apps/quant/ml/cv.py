"""Cross-validation for financial data (Jansen ch. 6 and ch. 8; López de Prado 2018).

* `kfold`, `time_series_split`: the scikit-learn iterators the book starts from.
* `purged_kfold`: K-fold where training rows whose label window overlaps a test fold are *purged*, and the rows that
  follow a test fold are *embargoed*, so an overlapping forward-return label cannot leak from test to train.
* `combinatorial_purged_cv`: all C(N, k) ways of choosing k of N groups as the test set, each purged and embargoed,
  giving many out-of-sample paths instead of one walk-forward path.
* `pbo`: the probability of backtest overfitting by combinatorially symmetric cross-validation (Bailey, Borwein,
  López de Prado & Zhu 2014) from a matrix of candidate returns.
* `min_backtest_length`: the minimum backtest length in years that keeps the expected maximum Sharpe of N unskilled
  trials below a target (Bailey, Borwein, López de Prado, Zhu 2014; book ch. 8).
* `mutual_information`: information-theoretic feature screening (book ch. 6).
* `learning_curve`, `validation_curve`: bias-variance diagnostics for any fit/score callables.
"""

from __future__ import annotations

import math
import random
from itertools import combinations

from . import linalg as LA

EULER_GAMMA = 0.5772156649015329


# --------------------------------------------------------------------------- iterators
def kfold(n: int, k: int = 5, shuffle: bool = False, seed: int = 0) -> list[tuple[list[int], list[int]]]:
    idx = list(range(n))
    if shuffle:
        random.Random(seed).shuffle(idx)
    folds = [idx[i::k] for i in range(k)] if shuffle else [idx[i * n // k:(i + 1) * n // k] for i in range(k)]
    out = []
    for f in folds:
        test = set(f)
        out.append(([i for i in idx if i not in test], sorted(f)))
    return out


def time_series_split(n: int, k: int = 5, test_size: int | None = None, gap: int = 0) -> list[tuple[list[int], list[int]]]:
    """Expanding-window splits: train on everything before the test block (minus `gap` rows)."""
    test_size = test_size or n // (k + 1)
    out = []
    for i in range(k):
        test_start = n - (k - i) * test_size
        test_end = test_start + test_size
        if test_start - gap <= 0:
            continue
        out.append((list(range(0, test_start - gap)), list(range(test_start, test_end))))
    return out


def purged_kfold(n: int, k: int, label_end: list[int], embargo: int = 0, groups: list[list[int]] | None = None) -> list[tuple[list[int], list[int]]]:
    """Purged K-fold. `label_end[i]` is the index of the last row whose information enters the label of row i
    (for an h-period forward return, label_end[i] = i + h). A training row is dropped when its label window
    overlaps the test fold's span, and `embargo` rows after the fold are dropped as well."""
    groups = groups or [list(range(i * n // k, (i + 1) * n // k)) for i in range(k)]
    out = []
    for test in groups:
        if not test:
            continue
        t0, t1 = test[0], test[-1]
        test_set = set(test)
        train = [i for i in range(n) if i not in test_set and not (label_end[i] >= t0 and i <= t1 + embargo) and not (i <= t1 and label_end[i] >= t0)]
        out.append((train, list(test)))
    return out


def combinatorial_purged_cv(n: int, n_groups: int, k_test: int, label_end: list[int], embargo: int = 0) -> list[tuple[list[int], list[int], tuple[int, ...]]]:
    """Every combination of `k_test` of `n_groups` contiguous groups as the test set (purged + embargoed train)."""
    groups = [list(range(i * n // n_groups, (i + 1) * n // n_groups)) for i in range(n_groups)]
    out = []
    for combo in combinations(range(n_groups), k_test):
        test = sorted(i for g in combo for i in groups[g])
        test_set = set(test)
        spans = [(groups[g][0], groups[g][-1]) for g in combo]
        train = []
        for i in range(n):
            if i in test_set:
                continue
            bad = False
            for a, b in spans:
                if (i <= b + embargo and label_end[i] >= a) or (a <= i <= b):
                    bad = True
                    break
            if not bad:
                train.append(i)
        out.append((train, test, combo))
    return out


def cpcv_paths(n_groups: int, k_test: int) -> int:
    """Number of complete backtest paths CPCV yields: φ = C(N, k) · k / N."""
    return math.comb(n_groups, k_test) * k_test // n_groups


# --------------------------------------------------------------------------- PBO (CSCV)
def _sharpe(xs: list[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = LA.mean(xs)
    sd = LA.std(xs)
    return m / sd * math.sqrt(252) if sd > 0 else 0.0


def pbo(returns: list[list[float]], n_groups: int = 8, metric=_sharpe) -> dict:
    """Probability of backtest overfitting. `returns[j]` is candidate j's per-period return series (equal lengths).
    Rows are cut into `n_groups` blocks; for every half-split the in-sample best candidate's out-of-sample rank
    gives a logit λ. PBO = share of λ ≤ 0 (the IS winner is below the OOS median). Also reports the slope of OOS
    on IS performance (degradation) and the probability that the IS winner loses out of sample."""
    N = len(returns)
    if N < 2:
        return {"pbo": None, "note": "Need at least two candidates."}
    T = min(len(r) for r in returns)
    if T < 2 * n_groups:
        return {"pbo": None, "note": f"Need at least {2 * n_groups} periods; have {T}."}
    size = T // n_groups
    blocks = [(g * size, (g + 1) * size if g < n_groups - 1 else T) for g in range(n_groups)]
    half = n_groups // 2
    logits: list[float] = []
    pairs: list[tuple[float, float]] = []
    losses = 0
    combos = list(combinations(range(n_groups), half))
    for combo in combos:
        is_rows = [t for g in combo for t in range(*blocks[g])]
        oos_rows = [t for g in range(n_groups) if g not in combo for t in range(*blocks[g])]
        is_perf = [metric([returns[j][t] for t in is_rows]) for j in range(N)]
        oos_perf = [metric([returns[j][t] for t in oos_rows]) for j in range(N)]
        best = max(range(N), key=lambda j: is_perf[j])
        ranks = LA.rank(oos_perf)
        omega = ranks[best] / (N + 1)
        omega = min(1 - 1e-9, max(1e-9, omega))
        logits.append(math.log(omega / (1 - omega)))
        pairs.append((is_perf[best], oos_perf[best]))
        losses += oos_perf[best] < 0
    slope = None
    xs = [p[0] for p in pairs]
    ys = [p[1] for p in pairs]
    vx = LA.variance(xs, 0)
    if vx > 0:
        mx, my = LA.mean(xs), LA.mean(ys)
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (vx * len(xs))
    return {"pbo": sum(1 for l in logits if l <= 0) / len(logits), "splits": len(combos), "candidates": N, "periods": T,
            "degradationSlope": slope, "probLossOOS": losses / len(combos), "meanLogit": LA.mean(logits),
            "isBestMeanOOS": LA.mean(ys), "note": "PBO ≥ 0.5 means picking the in-sample best is no better than a coin flip out of sample."}


# --------------------------------------------------------------------------- minimum backtest length
def expected_max_sharpe(n_trials: int) -> float:
    """E[max of N standard normals] ≈ (1 − γ)·Z⁻¹(1 − 1/N) + γ·Z⁻¹(1 − 1/(N·e))."""
    if n_trials < 2:
        return 0.0
    return (1 - EULER_GAMMA) * LA.normal_ppf(1 - 1 / n_trials) + EULER_GAMMA * LA.normal_ppf(1 - 1 / (n_trials * math.e))


def min_backtest_length(n_trials: int, target_sharpe: float = 1.0) -> float | None:
    """Years of daily history needed so the expected maximum annualised Sharpe of `n_trials` unskilled strategies
    stays below `target_sharpe` (Bailey et al. 2014, MinBTL ≈ (E[max_N] / SR*)²)."""
    if target_sharpe <= 0 or n_trials < 2:
        return None
    return (expected_max_sharpe(n_trials) / target_sharpe) ** 2


def max_trials_for_history(years: float, target_sharpe: float = 1.0) -> int:
    """Largest number of trials a backtest of `years` supports before an unskilled maximum reaches the target."""
    n = 1
    while n < 100000 and (min_backtest_length(n + 1, target_sharpe) or 0) <= years:
        n += 1
    return n


# --------------------------------------------------------------------------- information theory
def mutual_information(x: list[float], y: list[float], bins: int = 10) -> float:
    """MI in nats between two continuous variables via equal-frequency binning of each."""
    n = len(x)
    if n < bins * 2 or n != len(y):
        return 0.0
    xq = _equal_freq_bins(x, bins)
    yq = _equal_freq_bins(y, bins)
    joint: dict[tuple[int, int], int] = {}
    px = [0] * bins
    py = [0] * bins
    for a, b in zip(xq, yq):
        joint[(a, b)] = joint.get((a, b), 0) + 1
        px[a] += 1
        py[b] += 1
    mi = 0.0
    for (a, b), c in joint.items():
        p = c / n
        mi += p * math.log(p / ((px[a] / n) * (py[b] / n)))
    return max(0.0, mi)


def _equal_freq_bins(xs: list[float], bins: int) -> list[int]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    out = [0] * len(xs)
    for pos, i in enumerate(order):
        out[i] = min(bins - 1, pos * bins // len(xs))
    return out


def mutual_information_classif(x: list[float], y: list[int], bins: int = 10) -> float:
    n = len(x)
    if n < bins * 2:
        return 0.0
    xq = _equal_freq_bins(x, bins)
    joint: dict[tuple[int, int], int] = {}
    px = [0] * bins
    py: dict[int, int] = {}
    for a, b in zip(xq, y):
        joint[(a, b)] = joint.get((a, b), 0) + 1
        px[a] += 1
        py[b] = py.get(b, 0) + 1
    mi = 0.0
    for (a, b), c in joint.items():
        p = c / n
        mi += p * math.log(p / ((px[a] / n) * (py[b] / n)))
    return max(0.0, mi)


# --------------------------------------------------------------------------- learning / validation curves
def learning_curve(fit_score, n: int, fractions=(0.2, 0.4, 0.6, 0.8, 1.0), test_fraction: float = 0.3) -> list[dict]:
    """`fit_score(train_idx, test_idx) -> (train_score, test_score)` evaluated with growing training sets drawn
    from the first part of the data; the test block is always the final `test_fraction`."""
    cut = int(n * (1 - test_fraction))
    test = list(range(cut, n))
    out = []
    for f in fractions:
        m = max(10, int(cut * f))
        tr, te = fit_score(list(range(cut - m, cut)), test)
        out.append({"trainSize": m, "trainScore": tr, "testScore": te})
    return out


def validation_curve(fit_score, params: list, splits: list[tuple[list[int], list[int]]]) -> list[dict]:
    """`fit_score(param, train_idx, test_idx) -> (train_score, test_score)` averaged over the splits."""
    out = []
    for p in params:
        tr, te = [], []
        for a, b in splits:
            s1, s2 = fit_score(p, a, b)
            tr.append(s1)
            te.append(s2)
        out.append({"param": p, "trainScore": LA.mean(tr), "testScore": LA.mean(te), "testStd": LA.std(te) if len(te) > 1 else 0.0})
    return out

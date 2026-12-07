"""Causal indicators on plain Python lists.

Every function returns a list the same length as its input, where element i uses only
inputs 0..i (no look-ahead). Values that are not yet defined (warm-up) are None.
"""

from __future__ import annotations

import math
from collections import deque


def sma(xs: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(xs)
    s = 0.0
    for i, x in enumerate(xs):
        s += x
        if i >= n:
            s -= xs[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(xs: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(xs)
    if len(xs) < n:
        return out
    k = 2 / (n + 1)
    e = sum(xs[:n]) / n
    out[n - 1] = e
    for i in range(n, len(xs)):
        e = xs[i] * k + e * (1 - k)
        out[i] = e
    return out


def rolling_std(xs: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(xs)
    s = s2 = 0.0
    for i, x in enumerate(xs):
        s += x
        s2 += x * x
        if i >= n:
            y = xs[i - n]
            s -= y
            s2 -= y * y
        if i >= n - 1:
            m = s / n
            out[i] = math.sqrt(max(0.0, s2 / n - m * m))
    return out


def true_range(h: list[float], l: list[float], c: list[float]) -> list[float]:
    tr = [h[0] - l[0]]
    for i in range(1, len(c)):
        tr.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    return tr


def atr(h: list[float], l: list[float], c: list[float], n: int = 14) -> list[float | None]:
    """Wilder ATR."""
    tr = true_range(h, l, c)
    out: list[float | None] = [None] * len(tr)
    if len(tr) < n:
        return out
    a = sum(tr[:n]) / n
    out[n - 1] = a
    for i in range(n, len(tr)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def rsi(c: list[float], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(c)
    if len(c) <= n:
        return out
    gain = loss = 0.0
    for i in range(1, n + 1):
        d = c[i] - c[i - 1]
        gain += max(d, 0)
        loss += max(-d, 0)
    gain /= n
    loss /= n
    out[n] = 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)
    for i in range(n + 1, len(c)):
        d = c[i] - c[i - 1]
        gain = (gain * (n - 1) + max(d, 0)) / n
        loss = (loss * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)
    return out


def prior_high(h: list[float], n: int) -> list[float | None]:
    """Highest high of the n bars *before* i (excludes bar i)."""
    out: list[float | None] = [None] * len(h)
    dq: deque[int] = deque()
    for i in range(len(h)):
        if i >= n:
            out[i] = h[dq[0]]
        # push i
        while dq and h[dq[-1]] <= h[i]:
            dq.pop()
        dq.append(i)
        if dq[0] <= i - n:
            dq.popleft()
    return out


def prior_low(l: list[float], n: int) -> list[float | None]:
    neg = prior_high([-x for x in l], n)
    return [None if v is None else -v for v in neg]


def roc(c: list[float], n: int) -> list[float | None]:
    return [None if i < n or c[i - n] <= 0 else c[i] / c[i - n] - 1 for i in range(len(c))]


def log_returns(c: list[float]) -> list[float]:
    return [0.0] + [math.log(c[i] / c[i - 1]) if c[i - 1] > 0 and c[i] > 0 else 0.0 for i in range(1, len(c))]


def realized_vol(c: list[float], n: int = 20) -> list[float | None]:
    """Annualised close-to-close volatility over n sessions."""
    sd = rolling_std(log_returns(c), n)
    return [None if v is None or i < n else v * math.sqrt(252) for i, v in enumerate(sd)]


def zscore(c: list[float], n: int) -> list[float | None]:
    m, sd = sma(c, n), rolling_std(c, n)
    return [None if m[i] is None or not sd[i] else (c[i] - m[i]) / sd[i] for i in range(len(c))]


def efficiency_ratio(c: list[float], n: int = 20) -> list[float | None]:
    """Kaufman efficiency ratio: |net move| / path length, 0 (noise) .. 1 (straight trend)."""
    out: list[float | None] = [None] * len(c)
    for i in range(n, len(c)):
        path = sum(abs(c[k] - c[k - 1]) for k in range(i - n + 1, i + 1))
        out[i] = abs(c[i] - c[i - n]) / path if path else 0.0
    return out


def rolling_percentile_rank(xs: list[float | None], n: int) -> list[float | None]:
    """Rank of xs[i] among the previous n defined values (0..1)."""
    out: list[float | None] = [None] * len(xs)
    window: deque[float] = deque()
    for i, x in enumerate(xs):
        if x is not None and len(window) >= max(20, n // 4):
            out[i] = sum(1 for w in window if w <= x) / len(window)
        if x is not None:
            window.append(x)
            if len(window) > n:
                window.popleft()
    return out


def resample(dates: list, o: list, h: list, l: list, c: list, v: list, key) -> dict:
    """Aggregate daily bars into weekly/monthly bars; `key(date)` gives the bucket.
    The last bucket may be incomplete (it is the current week/month so far)."""
    out = {"key": [], "o": [], "h": [], "l": [], "c": [], "v": []}
    for i, d in enumerate(dates):
        k = key(d)
        if out["key"] and out["key"][-1] == k:
            out["h"][-1] = max(out["h"][-1], h[i])
            out["l"][-1] = min(out["l"][-1], l[i])
            out["c"][-1] = c[i]
            out["v"][-1] += v[i]
        else:
            for name, val in (("key", k), ("o", o[i]), ("h", h[i]), ("l", l[i]), ("c", c[i]), ("v", v[i])):
                out[name].append(val)
    return out


def week_key(d) -> tuple:
    iso = d.isocalendar()
    return (iso[0], iso[1])


def month_key(d) -> tuple:
    return (d.year, d.month)

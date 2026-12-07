"""Performance metrics for tracked AI predictions.

A model is never called good on accuracy alone: the health label also needs an edge over the
naive baseline that is unlikely to be luck, and a profit factor above 1 on the calls themselves.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, timedelta

from django.db.models import QuerySet

from .models import Prediction

MIN_SAMPLES = 50  # completed evaluations before any verdict
MIN_RETRAIN = 100
TREND_DAYS = 30
TREND_DROP = 0.05
ALPHA = 0.05

FIELDS = ("id", "as_of", "symbol", "model", "horizon", "direction", "prob_up", "entry_price",
          "evaluation__actual_return", "evaluation__signed_return", "evaluation__correct",
          "evaluation__stop_hit", "evaluation__target_hit", "evaluation__first_hit", "evaluation__inside_range")


def binom_tail(n: int, k: int, p: float) -> float:
    """P(X >= k), X ~ Binomial(n, p)."""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    if n > 2000:  # normal approximation with continuity correction
        mu, sd = n * p, math.sqrt(n * p * (1 - p))
        return 0.5 * math.erfc((k - 0.5 - mu) / (sd * math.sqrt(2)))
    lp, lq = math.log(p), math.log1p(-p)
    total = 0.0
    for i in range(k, n + 1):
        total += math.exp(math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * lp + (n - i) * lq)
    return min(1.0, total)


def _drawdown(rows: list[dict]) -> float:
    """Max drawdown of an equal-weight book that follows every call: per forecast date, the mean
    signed return of that date's calls, compounded in date order. Holding periods overlap, so this
    is an indicator of loss streaks, not a tradable equity curve."""
    by_day: dict[date, list[float]] = defaultdict(list)
    for r in rows:
        by_day[r["as_of"]].append(r["evaluation__signed_return"])
    eq = peak = 1.0
    mdd = 0.0
    for d in sorted(by_day):
        eq *= 1 + sum(by_day[d]) / len(by_day[d])
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
    return mdd


def summarise(rows: list[dict]) -> dict:
    """Metrics for a list of prediction rows (dicts with FIELDS)."""
    total = len(rows)
    up = sum(1 for r in rows if r["direction"] == "UP")
    done = [r for r in rows if r["evaluation__correct"] is not None]
    n = len(done)
    out = {"total": total, "up": up, "down": total - up, "completed": n, "pending": total - n}
    if not n:
        return out | {"correct": 0, "incorrect": 0, "accuracy": None}
    correct = sum(1 for r in done if r["evaluation__correct"])
    signed = [r["evaluation__signed_return"] for r in done]
    gains = sum(x for x in signed if x > 0)
    losses = -sum(x for x in signed if x < 0)
    rose = sum(1 for r in done if r["evaluation__actual_return"] > 0)
    fell = sum(1 for r in done if r["evaluation__actual_return"] < 0)
    # Naive baseline on the very same stock-dates: always call the more common direction.
    baseline = max(rose, fell) / n
    acc = correct / n
    null_p = min(0.99, max(0.5, baseline))
    p_value = binom_tail(n, correct, null_p)
    return out | {
        "correct": correct, "incorrect": n - correct, "accuracy": acc,
        "baselineAccuracy": baseline, "randomAccuracy": 0.5, "edge": acc - baseline,
        "pValue": p_value,
        "avgActualReturn": sum(r["evaluation__actual_return"] for r in done) / n,
        "avgSignedReturn": sum(signed) / n,
        "winRate": sum(1 for x in signed if x > 0) / n,
        "lossRate": sum(1 for x in signed if x < 0) / n,
        "profitFactor": (gains / losses) if losses > 0 else None,
        "maxDrawdown": _drawdown(done),
        "stopHitPct": sum(1 for r in done if r["evaluation__stop_hit"]) / n,
        "targetHitPct": sum(1 for r in done if r["evaluation__target_hit"]) / n,
        "targetFirstPct": sum(1 for r in done if r["evaluation__first_hit"] == "TARGET") / n,
        "stopFirstPct": sum(1 for r in done if r["evaluation__first_hit"] == "STOP") / n,
        "rangeCoverage": sum(1 for r in done if r["evaluation__inside_range"]) / n,
    }


def trend(rows: list[dict], days: int = TREND_DAYS) -> dict:
    """Accuracy of the latest `days` of forecast dates vs the `days` before them."""
    done = [r for r in rows if r["evaluation__correct"] is not None]
    if not done:
        return {"recent": None, "previous": None, "change": None, "declining": False}
    last = max(r["as_of"] for r in done)
    cut, cut2 = last - timedelta(days=days), last - timedelta(days=2 * days)
    rec = [r["evaluation__correct"] for r in done if r["as_of"] > cut]
    prev = [r["evaluation__correct"] for r in done if cut2 < r["as_of"] <= cut]
    a = sum(rec) / len(rec) if rec else None
    b = sum(prev) / len(prev) if prev else None
    change = (a - b) if a is not None and b is not None else None
    declining = change is not None and change <= -TREND_DROP and len(rec) >= 30 and len(prev) >= 30
    return {"recent": a, "recentN": len(rec), "previous": b, "previousN": len(prev), "change": change, "declining": declining}


def health(s: dict, t: dict) -> dict:
    """Plain-language verdict. Accuracy alone never makes a model 'useful'."""
    n = s.get("completed", 0)
    if n < MIN_SAMPLES:
        return {"label": "Not enough data", "level": "info", "reason": f"{n} of {MIN_SAMPLES} completed evaluations needed before any verdict."}
    pf = s.get("profitFactor") or 0
    edge = s["edge"]
    if edge > 0 and s["pValue"] < ALPHA and pf > 1 and not t["declining"]:
        return {"label": "Beats baseline", "level": "good",
                "reason": f"Accuracy {s['accuracy']:.1%} vs baseline {s['baselineAccuracy']:.1%} (luck chance {s['pValue']:.1%}) and profit factor {pf:.2f}. Keep monitoring."}
    if (edge < 0 and n >= MIN_RETRAIN) or (t["declining"] and pf < 1):
        why = f"accuracy {s['accuracy']:.1%} is below the naive baseline {s['baselineAccuracy']:.1%}" if edge < 0 else f"accuracy fell {abs(t['change']):.1%} in the last {TREND_DAYS} days"
        return {"label": "Needs retraining", "level": "bad", "reason": f"{why[0].upper()}{why[1:]}; profit factor {pf:.2f}."}
    if t["declining"]:
        return {"label": "Declining", "level": "warn", "reason": f"Accuracy fell {abs(t['change']):.1%} in the last {TREND_DAYS} days."}
    if edge < 0:
        return {"label": "Below baseline", "level": "warn", "reason": f"Accuracy {s['accuracy']:.1%} vs baseline {s['baselineAccuracy']:.1%}."}
    return {"label": "No proven edge", "level": "warn",
            "reason": f"Edge {edge:+.1%} over baseline is not statistically clear (luck chance {s['pValue']:.0%}) or profit factor {pf:.2f} ≤ 1."}


def filtered(qs: QuerySet, p) -> QuerySet:
    """Apply the dashboard filters from query params."""
    if p.get("from"):
        qs = qs.filter(as_of__gte=p["from"])
    if p.get("to"):
        qs = qs.filter(as_of__lte=p["to"])
    if p.get("symbol"):
        qs = qs.filter(symbol__iexact=p["symbol"].strip())
    if p.get("model"):
        qs = qs.filter(model__in=p["model"].split(","))
    if p.get("direction"):
        qs = qs.filter(direction=p["direction"].upper())
    if p.get("horizon"):
        qs = qs.filter(horizon__in=[int(h) for h in str(p["horizon"]).split(",") if h.strip().isdigit()])
    status = (p.get("status") or "").upper()
    if status == "PENDING":
        qs = qs.filter(evaluation__isnull=True)
    elif status == "COMPLETED":
        qs = qs.filter(evaluation__isnull=False)
    elif status == "CORRECT":
        qs = qs.filter(evaluation__correct=True)
    elif status == "INCORRECT":
        qs = qs.filter(evaluation__correct=False)
    return qs


def dashboard(qs: QuerySet) -> dict:
    rows = list(qs.values(*FIELDS))
    by_model: dict[str, list[dict]] = defaultdict(list)
    by_mh: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        by_model[r["model"]].append(r)
        by_mh[(r["model"], r["horizon"])].append(r)
    labels = dict(Prediction.Model.choices)
    models = []
    for m in [x.value for x in Prediction.Model]:
        mr = by_model.get(m, [])
        s, t = summarise(mr), trend(mr)
        models.append({
            "model": m, "label": labels[m], "isBaseline": m == Prediction.Model.BASE_RATE,
            "overall": s, "trend": t, "health": health(s, t),
            "byHorizon": {h: summarise(by_mh.get((m, h), [])) for h in Prediction.HORIZONS},
        })
    ranked = [x for x in models if not x["isBaseline"] and x["overall"].get("completed", 0) >= MIN_SAMPLES]
    ranked.sort(key=lambda x: (x["overall"]["avgSignedReturn"], x["overall"]["edge"]), reverse=True)
    comp = {
        "rankedBy": "average return of following each call (after the call's direction), then edge over baseline",
        "best": ranked[0]["model"] if ranked else None,
        "worst": ranked[-1]["model"] if len(ranked) > 1 else None,
        "beatBaseline": [x["model"] for x in ranked if x["overall"]["edge"] > 0 and x["overall"]["pValue"] < ALPHA],
        "belowBaseline": [x["model"] for x in ranked if x["overall"]["edge"] < 0],
        "profitable": [x["model"] for x in ranked if (x["overall"].get("profitFactor") or 0) > 1],
        "declining": [x["model"] for x in models if x["trend"]["declining"]],
        "needsRetraining": [x["model"] for x in models if x["health"]["label"] == "Needs retraining"],
        "minSamples": MIN_SAMPLES,
    }
    dates = [r["as_of"] for r in rows]
    return {"totals": summarise(rows), "models": models, "comparison": comp,
            "range": {"from": min(dates).isoformat() if dates else None, "to": max(dates).isoformat() if dates else None}}


def by_stock(qs: QuerySet, limit: int = 500) -> list[dict]:
    rows = list(qs.values(*FIELDS))
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        groups[r["symbol"]].append(r)
    out = [{"symbol": s, **summarise(g)} for s, g in groups.items()]
    out.sort(key=lambda x: (x.get("completed", 0) > 0, x.get("avgSignedReturn") or 0), reverse=True)
    return out[:limit]

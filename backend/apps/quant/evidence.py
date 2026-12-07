"""The evidence hub: every stored, backtest-like record in TrdoMode in one list with the same columns.

A signal anywhere in the app should trace back to one of these rows. Modules that compute in the browser and keep no
record are listed as well (``unstored``) so the gap is visible instead of hidden behind a chart.
"""

from __future__ import annotations

from django.db.models import Avg, Count, Max, Min, Q
from django.utils import timezone

from apps.aimonitor.models import Prediction, PredictionEvaluation

from .metrics import wilson
from .models import Backtest, Decision, Experiment, ForecastRun, MLStudy, ResearchRun, SessionForecast, StrategyVersion
from .strategies import FAMILIES

PRINCIPLE = ("Every number that can move money comes from a stored record that was computed with costs, judged out of sample, "
             "or scored live after the fact. Browser-only calculations are previews, not evidence.")

UNSTORED = [
    {"id": "strategies_matrix", "module": "Strategies · Signal matrix", "route": "/strategies",
     "what": "Rule signals for every strategy × stock, computed in the browser for the latest session; nothing is kept.",
     "fix": "Use the flask icon on a row: the Backtesting page maps the rule to the engine family and stores the result."},
    {"id": "ai_analysis", "module": "AI Analysis · Historical matches", "route": "/analysis",
     "what": "k-NN matches and the model comparison are computed in the browser per request; nothing is kept.",
     "fix": "The stored, scored version of these models is the admin AI Monitor (daily picks) and Quant Lab → Next session."},
    {"id": "stock_panels", "module": "Markets · Next move / forecast panels", "route": "/markets",
     "what": "Per-stock browser forecasts with an on-the-fly walk-forward record; recomputed on every visit.",
     "fix": "Quant Lab → Next session stores the same forecast at the close and scores it after the next close."},
    {"id": "screener", "module": "Screener", "route": "/screener",
     "what": "Filters on the latest session. Descriptive, not predictive.", "fix": "Not evidence by design."},
]


def _iso(x):
    return x.isoformat() if x else None


def _day(x):
    if x is None:
        return None
    return x.date().isoformat() if hasattr(x, "date") and not isinstance(x, type(timezone.now().date())) else x.isoformat()


def _rate(hits: int, n: int, label: str) -> dict:
    if not n:
        return {"label": label, "value": None, "unit": "pct", "n": 0, "ci": None}
    lo, hi = wilson(hits, n)
    return {"label": label, "value": hits / n, "unit": "pct", "n": n, "ci": [lo, hi]}


def _row(id_, module, what, *, kind, route, records=0, scored=None, headline=None, period=None, costs=None, oos=None,
         live=False, updated=None, note="", extra=None) -> dict:
    return {"id": id_, "module": module, "what": what, "kind": kind, "route": route, "records": records, "scored": scored,
            "headline": headline, "period": period, "costs": costs, "outOfSample": oos, "liveScored": live, "stored": True,
            "updatedAt": _iso(updated), "note": note, "extra": extra or {}}


def _research(market: str) -> dict:
    exps = Experiment.objects.filter(market=market)
    total = exps.count()
    validated = exps.filter(status="VALIDATED").count()
    best = exps.exclude(score__isnull=True).aggregate(m=Max("score"))["m"]
    runs = ResearchRun.objects.filter(market=market).aggregate(first=Min("created_at"), last=Max("finished_at"), n=Count("id"))
    fams: dict = {}
    for f, st, sc in exps.values_list("family", "status", "score"):
        e = fams.setdefault(f, {"family": f, "label": FAMILIES[f].label if f in FAMILIES else f, "tested": 0, "validated": 0, "bestHoldoutSharpe": None})
        e["tested"] += 1
        e["validated"] += 1 if st == "VALIDATED" else 0
        if sc is not None and (e["bestHoldoutSharpe"] is None or sc > e["bestHoldoutSharpe"]):
            e["bestHoldoutSharpe"] = sc
    return _row("research", "Quant Lab · Research",
                "Strategy candidates through 4 walk-forward folds, a 30% holdout and 14 gates; every trial is kept, rejected ones included",
                kind="research", route="/quant", records=total, scored=validated,
                headline={"label": "Best out-of-sample Sharpe", "value": best, "unit": "num", "n": total, "ci": None},
                period={"from": _day(runs["first"]), "to": _day(runs["last"])}, costs=True, oos=True, updated=runs["last"],
                note=f"{validated} validated of {total} experiments in {runs['n']} runs",
                extra={"families": sorted(fams.values(), key=lambda x: -x["tested"])})


def _strategies(market: str) -> dict:
    svs = StrategyVersion.objects.filter(market=market)
    total = svs.count()
    active = svs.filter(status="ACTIVE").count()
    return _row("strategies", "Quant Lab · Strategies", "Validated strategies an admin approved: the only source of strategy BUY / SELL decisions",
                kind="registry", route="/quant", records=total, scored=active,
                headline={"label": "Approved (active) strategies", "value": active, "unit": "count", "n": total, "ci": None},
                costs=True, oos=True, updated=svs.aggregate(m=Max("created_at"))["m"],
                note="" if active else "No approved strategy, so every strategy decision reads WAIT by design")


def _backtests(market: str, user, is_staff: bool) -> dict:
    qs = Backtest.objects.filter(market=market, status="DONE")
    if not is_staff:
        qs = qs.filter(user=user) if user is not None and getattr(user, "pk", None) else qs.none()
    n = qs.count()
    agg = qs.aggregate(first=Min("start"), last=Max("end"), upd=Max("created_at"))
    best = None
    for res in qs.values_list("result", flat=True)[:200]:
        sh = ((res or {}).get("holdout") or {}).get("sharpe")
        if sh is not None and (best is None or sh > best):
            best = sh
    return _row("backtests", "Backtesting · Stored backtests",
                "Your symbols and parameters through the research simulator with a development / holdout split; every run kept",
                kind="backtest", route="/backtest", records=n, scored=n,
                headline={"label": "Best out-of-sample Sharpe", "value": best, "unit": "num", "n": n, "ci": None},
                period={"from": _iso(agg["first"]), "to": _iso(agg["last"])}, costs=True, oos=True, updated=agg["upd"],
                note="All users' backtests" if is_staff else "Your backtests")


def _decisions(market: str) -> dict:
    ds = Decision.objects.filter(market=market)
    total = ds.count()
    judged = ds.filter(outcome__in=["T1_FIRST", "STOP_FIRST"])
    n = judged.count()
    hits = judged.filter(outcome="T1_FIRST").count()
    agg = ds.aggregate(first=Min("session_date"), last=Max("session_date"), upd=Max("created_at"))
    return _row("decisions", "Quant Lab · Decisions", "Strategy decisions stored when made and scored after the fact: did T1 come before the stop?",
                kind="live", route="/quant", records=total, scored=n, headline=_rate(hits, n, "T1 reached before stop"),
                period={"from": _iso(agg["first"]), "to": _iso(agg["last"])}, costs=True, oos=True, live=True, updated=agg["upd"],
                note=f"{ds.exclude(outcome='').count()} resolved including not-filled and expired")


def _forecasts(market: str) -> dict:
    fs = SessionForecast.objects.filter(market=market)
    total = fs.count()
    resolved = fs.filter(correct__isnull=False)
    n = resolved.count()
    hits = resolved.filter(correct=True).count()
    bri, k, by_call = 0.0, 0, {}
    for call, p, ok in resolved.values_list("call", "prob_up", "correct"):
        if p is not None:
            bri += (p - (1.0 if ok else 0.0)) ** 2
            k += 1
        c = by_call.setdefault(call, {"call": call, "n": 0, "hits": 0})
        c["n"] += 1
        c["hits"] += 1 if ok else 0
    for c in by_call.values():
        c["hitRate"] = c["hits"] / c["n"] if c["n"] else None
    last = ForecastRun.objects.filter(market=market, status__iexact="done").exclude(as_of__isnull=True).order_by("-as_of", "-id").first()
    latest = {}
    if last is not None:
        lq = fs.filter(run=last)
        wf = lq.aggregate(hit=Avg("eval_hit_rate"), skill=Avg("eval_skill"))
        latest = {"asOf": last.as_of.isoformat(), "stocks": lq.count(),
                  "calls": {r["call"]: r["n"] for r in lq.values("call").annotate(n=Count("id"))},
                  "walkForwardHitRate": wf["hit"], "walkForwardSkill": wf["skill"]}
    agg = fs.aggregate(first=Min("as_of"), last=Max("as_of"), upd=Max("created_at"))
    note = (f"Brier {bri / k:.3f} (0.25 is a coin flip)" if k else "No forecast scored yet")
    if latest:
        note += f"; latest run as of {latest['asOf']}, mean 120-session walk-forward hit rate {latest['walkForwardHitRate']:.1%}" if latest.get("walkForwardHitRate") is not None else f"; latest run as of {latest['asOf']}"
    return _row("forecasts", "Quant Lab · Next session", "Per-stock next-session forecasts stored at the close and scored after the next close",
                kind="live", route="/quant", records=total, scored=n, headline=_rate(hits, n, "Direction hit rate (scored forecasts)"),
                period={"from": _iso(agg["first"]), "to": _iso(agg["last"])}, costs=False, oos=True, live=True, updated=agg["upd"],
                note=note, extra={"byCall": sorted(by_call.values(), key=lambda c: c["call"]), "latest": latest})


def _ai_monitor(market: str) -> dict:
    preds = Prediction.objects.filter(market=market)
    total = preds.count()
    evs = PredictionEvaluation.objects.filter(prediction__market=market)
    n = evs.count()
    hits = evs.filter(correct=True).count()
    by = evs.values("prediction__model", "prediction__horizon").annotate(n=Count("id"), hits=Count("id", filter=Q(correct=True))).order_by("prediction__model", "prediction__horizon")
    agg = preds.aggregate(first=Min("as_of"), last=Max("as_of"), upd=Max("created_at"))
    return _row("ai_monitor", "AI Monitor (admin)", "Daily picks of the browser AI models, stored append-only and scored at their horizon",
                kind="live", route="/admin/ai-monitor", records=total, scored=n, headline=_rate(hits, n, "Direction hit rate"),
                period={"from": _iso(agg["first"]), "to": _iso(agg["last"])}, costs=False, oos=True, live=True, updated=agg["upd"],
                extra={"byModel": [{"model": r["prediction__model"], "horizon": r["prediction__horizon"], "n": r["n"],
                                    "hitRate": r["hits"] / r["n"] if r["n"] else None} for r in by]})


def _ml_studies(market: str) -> dict:
    st = MLStudy.objects.filter(market=market)
    total = st.count()
    done = st.filter(status__iexact="done").count()
    kinds = st.values("kind").annotate(n=Count("id")).order_by("-n")
    return _row("ml_studies", "Quant Lab · ML lab", "Studies from Jansen's ML4T on stored data, kept on record; informational, no gate",
                kind="study", route="/quant", records=total, scored=done,
                headline={"label": "Completed studies", "value": done, "unit": "count", "n": total, "ci": None},
                costs=None, oos=None, updated=st.aggregate(m=Max("finished_at"))["m"],
                extra={"byKind": [{"kind": k["kind"], "n": k["n"]} for k in kinds]})


def evidence(market: str, user=None, is_staff: bool = False) -> dict:
    rows = [_research(market), _strategies(market), _backtests(market, user, is_staff), _decisions(market), _forecasts(market)]
    if is_staff:
        rows.append(_ai_monitor(market))
    rows.append(_ml_studies(market))
    return {"market": market, "generatedAt": timezone.now().isoformat(), "principle": PRINCIPLE, "rows": rows, "unstored": UNSTORED}

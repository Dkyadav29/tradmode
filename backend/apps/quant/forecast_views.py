"""API for Quant Lab → Next session: stored next-session forecasts, their measured record and admin-started runs."""

from __future__ import annotations

import math

from django.core.cache import cache
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.audit import audit
from apps.core.exceptions import DomainError
from apps.marketdata.models import Instrument
from apps.marketdata.views import get_market

from . import decision as D
from . import forecast
from . import metrics as M
from .backtest import CostModel
from .models import ForecastRun, RiskProfile, SessionForecast

EVAL_KEYS = ("sessions", "from", "to", "hitRate", "hitRateCI", "baseHitRate", "brier", "brierBase", "skill", "coverage80", "mae",
             "upCalls", "downCalls", "downCallsAvgReturn", "plan", "byConfidence", "planGrid")


def _row(f: SessionForecast, full: bool = False) -> dict:
    p = f.payload or {}
    ev = p.get("evaluation") or {}
    vd = p.get("verdict") or {}
    ctx = p.get("context") or {}
    fund = ctx.get("fundamentals") or {}
    pred = p.get("prediction") or {}
    d = {
        "id": f.pk, "symbol": f.symbol, "name": p.get("name"), "sector": p.get("sector"), "asOf": f.as_of.isoformat(), "nextSession": f.next_session.isoformat(),
        "close": f.close, "probUp": f.prob_up, "edge": f.prob_up - 0.5, "median": f.median, "p10": f.p10, "p90": f.p90,
        "call": f.call, "direction": f.direction, "tier": f.tier, "tierBasis": vd.get("tierBasis"), "flags": vd.get("flags") or [],
        "levels": p.get("levels"), "models": pred.get("models"), "path": pred.get("path"),
        "evaluation": {k: ev.get(k) for k in EVAL_KEYS} if ev else None,
        "newsCount": ctx.get("newsCount", 0), "events": ctx.get("events") or [], "resultsPending": fund.get("resultsPending"),
        "fundamentalCautions": fund.get("cautions") or [], "fundamentalStrengths": fund.get("strengths") or [],
        "dataOk": (ctx.get("freshness") or {}).get("ok"), "explanation": p.get("explanation"), "createdAt": f.created_at.isoformat(),
        "outcome": None,
    }
    if f.resolved_at:
        d["outcome"] = {"date": f.actual_date.isoformat() if f.actual_date else None, "open": f.actual_open, "high": f.actual_high, "low": f.actual_low,
                        "close": f.actual_close, "return": f.actual_return, "correct": f.correct, "insideRange": f.inside_range,
                        "planFilled": f.plan_filled, "planExit": f.plan_exit_reason, "planNetReturn": f.plan_net_return}
    if full:
        d.update({"features": p.get("features"), "featureLabels": {k: label for k, label, _ in forecast.FEATURES}, "context": ctx,
                  "folds": ev.get("folds"), "ensemble": pred.get("ensemble")})
    return d


def _run(r: ForecastRun) -> dict:
    return {"id": r.pk, "market": r.market, "universe": r.universe, "status": r.status, "asOf": r.as_of.isoformat() if r.as_of else None,
            "createdAt": r.created_at.isoformat(), "startedAt": r.started_at.isoformat() if r.started_at else None,
            "finishedAt": r.finished_at.isoformat() if r.finished_at else None, "progress": r.progress, "summary": r.summary,
            "error": r.log if r.status == ForecastRun.Status.FAILED else ""}


def size_plans(user, market: str, rows: list[dict]) -> None:
    """Quantity for each BUY call under the caller's risk limits and paper equity. Prices are shown regardless;
    only the size is withheld when the kill switch is on."""
    prof = RiskProfile.objects.get_or_create(user=user)[0]
    buys = [r for r in rows if r["call"] == "BUY" and r.get("levels")]
    if not buys:
        return
    if prof.kill_switch:
        for r in buys:
            r["sizing"] = {"quantity": None, "note": "Kill switch is on (Risk limits): no position size is issued."}
        return
    try:
        pf = D.Context(user, market).portfolio
    except Exception:
        pf = None
    if not pf:
        for r in buys:
            r["sizing"] = {"quantity": None, "note": "Paper account unavailable for sizing."}
        return
    for r in buys:
        lv = r["levels"]
        entry, stop = lv["entry"], lv["stop"]
        cm = CostModel.from_config(pf["charges"], ref_price=entry)
        per_share = (entry - stop) + entry * cm.buy + stop * cm.sell
        q = {
            "riskBudget": math.floor(pf["equity"] * prof.risk_per_trade_pct / 100 / per_share) if per_share > 0 else 0,
            "positionCap": math.floor(pf["equity"] * prof.max_position_pct / 100 / entry) if entry > 0 else 0,
            "cash": math.floor(pf["cash"] / (entry * (1 + cm.buy))) if entry > 0 else 0,
        }
        qty = max(0, min(q.values()))
        r["sizing"] = {"quantity": qty, "limits": q, "binding": min(q, key=q.get), "equity": pf["equity"], "riskPerTradePct": prof.risk_per_trade_pct,
                       "capitalRequired": round(qty * entry * (1 + cm.buy), 2), "maxPlannedLoss": round(qty * per_share, 2),
                       "note": "" if qty > 0 else "Position size rounds to zero under your risk limits."}


class ForecastView(APIView):
    """Stored forecasts for the latest completed session (or ?as_of=YYYY-MM-DD), with the measured record."""

    throttle_scope = "quant_decision"

    def get(self, request):
        market = get_market(request)
        universe = "all" if request.query_params.get("universe") == "all" else "app"
        if cache.add(f"quant:forecast:resolve:{market}", 1, 600):
            forecast.resolve_pending(market)
        qs = SessionForecast.objects.filter(market=market)
        as_of = request.query_params.get("as_of") or qs.order_by("-as_of").values_list("as_of", flat=True).first()
        rows: list[dict] = []
        if as_of:
            day = qs.filter(as_of=as_of)
            if universe == "app":
                day = day.filter(symbol__in=list(Instrument.objects.filter(market=market, is_active=True, kind="EQ").values_list("symbol", flat=True)))
            rows = [_row(f) for f in day.order_by("symbol")]
            size_plans(request.user, market, rows)
        order = {"BUY": 0, "AVOID": 1, "WAIT": 2}
        rows.sort(key=lambda r: (order.get(r["call"], 3), -abs(r["edge"])))
        latest_run = ForecastRun.objects.filter(market=market).first()
        prof = RiskProfile.objects.get_or_create(user=request.user)[0]
        wf_key = f"quant:forecast:wf:{market}:{as_of}:{latest_run.pk if latest_run else 0}:{latest_run.status if latest_run else ''}"
        wf = cache.get(wf_key)
        if wf is None:
            wf = forecast.walk_forward_summary(market, as_of) if as_of else {"asOf": None, "stocks": 0}
            cache.set(wf_key, wf, 900)
        return Response({
            "market": market, "universe": universe, "asOf": str(as_of) if as_of else None,
            "nextSession": rows[0]["nextSession"] if rows else None, "results": rows,
            "run": _run(latest_run) if latest_run else None, "isAdmin": bool(request.user.is_staff), "killSwitch": prof.kill_switch,
            "summary": forecast.summary(market), "walkForward": wf, "rules": forecast.RULES, "modelLabels": forecast.MODEL_LABELS,
            "features": [{"key": k, "label": label} for k, label, _ in forecast.FEATURES],
            "sessions": [d.isoformat() for d in qs.order_by("-as_of").values_list("as_of", flat=True).distinct()[:30]],
        })


class ForecastRunView(APIView):
    throttle_scope = "quant_decision"

    def get(self, request):
        return Response([_run(r) for r in ForecastRun.objects.filter(market=get_market(request))[:10]])

    def post(self, request):
        if not request.user.is_staff:
            raise PermissionDenied("Only an admin can start a forecast run.")
        market = get_market(request)
        universe = "all" if request.data.get("universe") == "all" else "app"
        try:
            run = forecast.start(market, universe, user=request.user, force=bool(request.data.get("force")))
        except RuntimeError as e:
            raise DomainError(str(e))
        audit("quant.forecast.start", request=request, target=str(run.pk), data={"universe": universe})
        return Response(_run(run), status=201)


class ForecastDetailView(APIView):
    throttle_scope = "quant_decision"

    def get(self, request, symbol: str):
        sym = symbol.upper()
        f = SessionForecast.objects.filter(symbol=sym).order_by("-as_of").first()
        if f is None:
            raise NotFound("No forecast stored for this symbol yet.")
        row = _row(f, full=True)
        size_plans(request.user, f.market, [row])
        history = [_row(h) for h in SessionForecast.objects.filter(symbol=sym).order_by("-as_of")[:60]]
        scored = [h for h in history if h["outcome"]]
        hits = sum(1 for h in scored if h["outcome"]["correct"])
        buys_filled = [h for h in scored if h["call"] == "BUY" and h["outcome"]["planFilled"]]
        return Response({
            **row,
            "history": [{k: h[k] for k in ("asOf", "nextSession", "close", "probUp", "call", "tier", "levels", "outcome")} for h in history],
            "record": {"scored": len(scored), "hitRate": hits / len(scored) if scored else None,
                       "hitRateCI": list(M.wilson(hits, len(scored))) if scored else None,
                       "coverage80": sum(1 for h in scored if h["outcome"]["insideRange"]) / len(scored) if scored else None,
                       "buyCalls": sum(1 for h in scored if h["call"] == "BUY"), "buyFilled": len(buys_filled),
                       "buyNet": sum(h["outcome"]["planNetReturn"] or 0 for h in buys_filled)},
        })

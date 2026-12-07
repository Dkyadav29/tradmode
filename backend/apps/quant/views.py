from datetime import date

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.audit import audit
from apps.core.exceptions import DomainError
from apps.marketdata.views import get_market

from . import backtests as BT
from . import decision as D
from . import evidence as EV
from . import evaluation, research
from . import metrics as M
from .models import Backtest, Experiment, ResearchRun, RiskProfile, StrategyVersion
from .strategies import FAMILIES, OVERLAYS, all_candidates, spec_hash


def _run(r: ResearchRun) -> dict:
    return {"id": r.pk, "market": r.market, "status": r.status, "createdAt": r.created_at.isoformat(),
            "startedAt": r.started_at.isoformat() if r.started_at else None, "finishedAt": r.finished_at.isoformat() if r.finished_at else None,
            "seed": r.seed, "budget": r.budget, "config": r.config, "summary": r.summary, "progress": r.progress,
            "error": r.log if r.status == ResearchRun.Status.FAILED else ""}


def _exp(e: Experiment, full: bool = False) -> dict:
    m = e.metrics or {}
    d = {"id": e.pk, "runId": e.run_id, "family": e.family, "status": e.status, "score": e.score, "trial": e.trial_number,
         "createdAt": e.created_at.isoformat(), "description": e.description,
         "failed": [g["gate"] for g in e.reasons if not g["pass"]],
         "holdout": {k: (m.get("holdout") or {}).get(k) for k in ("sharpe", "cagr", "maxDrawdown", "maxDrawdownDuration", "trades", "winRate", "profitFactor", "psr", "exposure", "kellyLeverage", "kellyFraction")},
         "dev": {k: (m.get("dev") or {}).get(k) for k in ("sharpe", "cagr", "maxDrawdown", "trades")},
         "dsr": (m.get("dsr") or {}).get("value")}
    if full:
        d.update({"gates": e.reasons, "metrics": m, "spec": e.spec})
    return d


def _sv(v: StrategyVersion) -> dict:
    return {"id": v.pk, "market": v.market, "family": v.family, "label": FAMILIES[v.family].label, "version": v.version, "status": v.status,
            "spec": v.spec, "experimentId": v.experiment_id, "previousId": v.previous_id, "note": v.note,
            "createdAt": v.created_at.isoformat(), "approvedAt": v.approved_at.isoformat() if v.approved_at else None,
            "approvedBy": v.approved_by.get_username() if v.approved_by else None, "retiredAt": v.retired_at.isoformat() if v.retired_at else None,
            "holdout": {k: (v.experiment.metrics.get("holdout") or {}).get(k) for k in ("sharpe", "cagr", "maxDrawdown", "maxDrawdownDuration", "trades", "winRate", "profitFactor", "kellyLeverage", "kellyFraction")},
            "hasHoldoutReturns": bool(v.experiment.metrics.get("holdoutRets")),
            "description": v.experiment.description}


class OverviewView(APIView):
    def get(self, request):
        market = get_market(request)
        exps = Experiment.objects.filter(market=market)
        ctx = D.Context(None, market)
        return Response({
            "market": market,
            "isAdmin": bool(request.user.is_staff),
            "experiments": {"total": exps.count(), "validated": exps.filter(status="VALIDATED").count(), "rejected": exps.filter(status="REJECTED").count()},
            "searchSpace": len(all_candidates()),
            "families": [{"id": f.id, "label": f.label, "kind": f.kind, "hypothesis": f.hypothesis, "entry": f.entry, "exit": f.exit, "grid": f.grid} for f in FAMILIES.values()],
            "strategies": [_sv(v) for v in StrategyVersion.objects.filter(market=market).exclude(status="RETIRED").select_related("experiment", "approved_by")],
            "runs": [_run(r) for r in ResearchRun.objects.filter(market=market)[:5]],
            "marketRegime": ctx.market_regime,
            "benchmark": ctx.bench.symbol if ctx.bench else None,
            "gates": research.GATES,
            "modes": {
                "research": "Available (admin starts runs)", "backtest": "Automatic inside research runs",
                "paperTrade": "Use a BUY plan on the Manual Trading page (simulated orders)",
                "liveAnalysis": "Available — signals only, never sends orders",
                "controlledAutomation": "Off. The decision engine never places orders; broker orders stay manual under Broker Accounts limits.",
            },
        })


class RunStartSerializer(serializers.Serializer):
    budget = serializers.IntegerField(min_value=5, max_value=400, default=60)
    seed = serializers.IntegerField(min_value=1, max_value=2**31 - 1, required=False)
    families = serializers.ListField(child=serializers.ChoiceField(choices=list(FAMILIES)), required=False, allow_empty=True)


class RunsView(APIView):
    def get(self, request):
        return Response([_run(r) for r in ResearchRun.objects.filter(market=get_market(request))[:50]])

    def post(self, request):
        if not request.user.is_staff:
            raise PermissionDenied("Only an admin can start research runs.")
        ser = RunStartSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            run = research.start(get_market(request), ser.validated_data["budget"], request.user, ser.validated_data.get("seed"), ser.validated_data.get("families") or None)
        except RuntimeError as e:
            raise DomainError(str(e))
        audit("quant.research.start", request=request, target=str(run.pk), data={"budget": run.budget, "seed": run.seed})
        return Response(_run(run), status=201)


class RunDetailView(APIView):
    def get(self, request, run_id: int):
        r = ResearchRun.objects.filter(pk=run_id).first()
        if r is None:
            raise NotFound("Run not found.")
        return Response(_run(r))


class ExperimentsView(APIView):
    def get(self, request):
        qs = Experiment.objects.filter(market=get_market(request))
        p = request.query_params
        if p.get("status"):
            qs = qs.filter(status=p["status"].upper())
        if p.get("family"):
            qs = qs.filter(family=p["family"])
        if p.get("run"):
            qs = qs.filter(run_id=p["run"])
        qs = qs.order_by("-score" if p.get("sort", "score") == "score" else "-created_at")
        limit = min(500, int(p.get("limit", 200)))
        rows = [_exp(e) for e in qs[:limit]]
        rows.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0)) if p.get("sort", "score") == "score" else 0)
        return Response({"count": qs.count(), "results": rows})


class ExperimentDetailView(APIView):
    def get(self, request, exp_id: int):
        e = Experiment.objects.filter(pk=exp_id).first()
        if e is None:
            raise NotFound("Experiment not found.")
        return Response(_exp(e, full=True))


class StrategiesView(APIView):
    def get(self, request):
        return Response([_sv(v) for v in StrategyVersion.objects.filter(market=get_market(request)).select_related("experiment", "approved_by")])


class StrategyActionView(APIView):
    """approve | retire | rollback — human-in-the-loop changes to what the decision engine uses."""

    def post(self, request, sv_id: int, action: str):
        if not request.user.is_staff:
            raise PermissionDenied("Only an admin can change strategy status.")
        with transaction.atomic():
            v = StrategyVersion.objects.select_for_update().filter(pk=sv_id).first()
            if v is None:
                raise NotFound("Strategy version not found.")
            now = timezone.now()
            if action == "approve":
                if v.experiment.status != Experiment.Status.VALIDATED:
                    raise DomainError("Only validated experiments can be approved.")
                if v.status != StrategyVersion.Status.PENDING:
                    raise DomainError(f"Version is {v.status}, not awaiting approval.")
                prev = StrategyVersion.objects.filter(market=v.market, family=v.family, status=StrategyVersion.Status.ACTIVE).exclude(pk=v.pk).first()
                if prev:
                    prev.status, prev.retired_at = StrategyVersion.Status.RETIRED, now
                    prev.save(update_fields=["status", "retired_at"])
                    v.previous = prev
                v.status, v.approved_by, v.approved_at = StrategyVersion.Status.ACTIVE, request.user, now
                v.note = (request.data.get("note") or "")[:300] or v.note
                v.save()
            elif action == "retire":
                v.status, v.retired_at = StrategyVersion.Status.RETIRED, now
                v.save(update_fields=["status", "retired_at"])
            elif action == "rollback":
                if v.status != StrategyVersion.Status.ACTIVE or not v.previous_id:
                    raise DomainError("Rollback needs an active version that replaced an earlier one.")
                prev = v.previous
                v.status, v.retired_at = StrategyVersion.Status.RETIRED, now
                v.save(update_fields=["status", "retired_at"])
                prev.status, prev.retired_at = StrategyVersion.Status.ACTIVE, None
                prev.save(update_fields=["status", "retired_at"])
            else:
                raise NotFound("Unknown action.")
        audit(f"quant.strategy.{action}", request=request, target=str(v.pk), data={"family": v.family, "spec": v.spec})
        return Response(_sv(StrategyVersion.objects.select_related("experiment", "approved_by").get(pk=v.pk)))


class DecisionView(APIView):
    throttle_scope = "quant_decision"

    def get(self, request, symbol: str):
        from apps.marketdata.models import Instrument

        inst = Instrument.objects.filter(symbol=symbol.upper()).first()
        if inst is None:
            raise NotFound("Unknown symbol.")
        ctx = D.Context(request.user, inst.market)
        return Response(D.decide(ctx, inst.symbol))


class ScanView(APIView):
    throttle_scope = "quant_scan"

    def get(self, request):
        from django.core.cache import cache
        from django.db.models import Max

        from apps.marketdata.ingest import data_version
        from apps.trading.models import Order

        market = get_market(request)
        universe = "all" if request.query_params.get("universe") == "all" else "app"
        # Same inputs -> same answer: reuse a scan until data, strategies, risk limits or orders change.
        prof = RiskProfile.objects.get_or_create(user=request.user)[0]
        active = sorted(StrategyVersion.objects.filter(market=market, status="ACTIVE").values_list("pk", flat=True))
        last_order = Order.objects.filter(user=request.user).aggregate(m=Max("updated_at"))["m"]
        key = f"quant:scan:{request.user.pk}:{market}:{universe}:{data_version()}:{active}:{prof.updated_at.timestamp()}:{last_order}"
        hit = None if request.query_params.get("refresh") else cache.get(key)
        if hit:
            return Response({**hit, "cached": True})
        ctx = D.Context(request.user, market)
        rows = D.scan(ctx, universe=universe)
        order = {"BUY": 0, "SELL": 1, "WAIT": 2}
        rows.sort(key=lambda r: (order.get(r.get("signal"), 3), r.get("symbol")))
        body = {"generatedAt": timezone.now().isoformat(), "universe": universe, "universeSize": len(rows), "activeStrategies": len(ctx.strategies),
                "marketRegime": ctx.market_regime, "results": rows, "latency": D.latency_summary()}
        cache.set(key, body, 600)
        return Response(body)


class AllocationView(APIView):
    """Chan ch. 6: Kelly leverage per active strategy and the covariance-aware allocation F* = C^-1 M across them,
    from the daily holdout returns stored with each validated experiment. Advisory only: sizing in Decisions uses
    the per-trade Kelly fraction and the user's risk limits."""

    def get(self, request):
        market = get_market(request)
        prof = RiskProfile.objects.get_or_create(user=request.user)[0]
        active = list(StrategyVersion.objects.filter(market=market, status="ACTIVE").select_related("experiment"))
        series, rows = {}, []
        for v in active:
            m = v.experiment.metrics or {}
            hr = m.get("holdoutRets")
            name = f"{FAMILIES[v.family].label} v{v.version}"
            rows.append({"id": v.pk, "name": name, "family": v.family, "hasReturns": bool(hr), "kelly": m.get("kelly"),
                         "holdout": {k: (m.get("holdout") or {}).get(k) for k in ("sharpe", "cagr", "annVol", "maxDrawdown", "maxDrawdownDuration", "worstDay")}})
            if hr:
                series[name] = {date.fromisoformat(d): r for d, r in hr}
        if series:
            alloc = M.kelly_allocation(series, rf=0.0, max_leverage=1.0)
        else:
            alloc = {"names": [], "note": "No active strategy has stored holdout returns yet (research runs store them for validated candidates)."}
        return Response({
            "market": market, "strategies": rows, "allocation": alloc, "userKellyFraction": prof.kelly_fraction,
            "note": "Advisory. F* = C⁻¹M on annualised holdout returns with a zero risk-free rate (idle cash earns nothing in the simulation). "
                    "Half-Kelly is scaled so total leverage stays ≤ 1 for a cash account. A negative f means the formula would short that strategy, which this engine never does.",
        })


class CalibrationView(APIView):
    def get(self, request):
        evaluation.resolve_pending(500)
        return Response({**evaluation.calibration(get_market(request)), "latency": D.latency_summary()})


class RiskProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = RiskProfile
        fields = ["risk_per_trade_pct", "max_position_pct", "max_portfolio_exposure_pct", "max_sector_pct", "max_daily_loss_pct",
                  "max_drawdown_pct", "max_correlation", "max_adv_participation_pct", "min_confidence", "kelly_fraction", "kill_switch", "updated_at"]
        read_only_fields = ["updated_at"]
        extra_kwargs = {
            "risk_per_trade_pct": {"min_value": 0.05, "max_value": 5},
            "max_position_pct": {"min_value": 1, "max_value": 100},
            "max_portfolio_exposure_pct": {"min_value": 5, "max_value": 100},
            "max_sector_pct": {"min_value": 5, "max_value": 100},
            "max_daily_loss_pct": {"min_value": 0.1, "max_value": 20},
            "max_drawdown_pct": {"min_value": 1, "max_value": 60},
            "max_correlation": {"min_value": 0.1, "max_value": 1},
            "max_adv_participation_pct": {"min_value": 0.01, "max_value": 10},
            "min_confidence": {"min_value": 0.3, "max_value": 0.99},
            "kelly_fraction": {"min_value": 0.1, "max_value": 1.0},
        }


class RiskProfileView(APIView):
    def get(self, request):
        return Response(RiskProfileSerializer(RiskProfile.objects.get_or_create(user=request.user)[0]).data)

    def put(self, request):
        prof = RiskProfile.objects.get_or_create(user=request.user)[0]
        ser = RiskProfileSerializer(prof, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        audit("quant.risk.update", request=request, data=ser.validated_data)
        return Response(ser.data)


# ---------------------------------------------------------------------------- stored backtests + evidence hub


class BacktestRequestSerializer(serializers.Serializer):
    symbols = serializers.ListField(child=serializers.CharField(max_length=32), min_length=1, max_length=BT.MAX_SYMBOLS)
    spec = serializers.DictField()
    start = serializers.DateField()
    end = serializers.DateField()
    oosFraction = serializers.FloatField(min_value=0.1, max_value=0.5, default=0.3)
    capital = serializers.FloatField(min_value=10_000, max_value=1_000_000_000, default=500_000)
    note = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    source = serializers.ChoiceField(choices=["page", "strategies"], default="page")


def _bt(b: Backtest, full: bool = False, viewer=None) -> dict:
    res = b.result or {}
    ho, dev = res.get("holdout") or {}, res.get("dev") or {}
    checks = res.get("researchChecks") or []
    d = {"id": b.pk, "createdAt": b.created_at.isoformat(), "market": b.market, "family": b.family,
         "label": FAMILIES[b.family].label if b.family in FAMILIES else b.family, "spec": b.spec, "symbols": b.symbols,
         "start": b.start.isoformat(), "end": b.end.isoformat(), "oosFraction": b.oos_fraction, "capital": b.capital,
         "status": b.status, "error": b.error, "seconds": b.seconds, "note": b.note, "source": b.source,
         "mine": viewer is not None and b.user_id == getattr(viewer, "pk", None),
         "summary": {"holdoutSharpe": ho.get("sharpe"), "holdoutReturn": ho.get("totalReturn"), "holdoutMaxDrawdown": ho.get("maxDrawdown"),
                     "holdoutTrades": ho.get("trades"), "holdoutWinRate": ho.get("winRate"), "devSharpe": dev.get("sharpe"),
                     "benchmarkHoldoutSharpe": (ho.get("benchmark") or {}).get("sharpe"),
                     "checksPassed": sum(1 for c in checks if c.get("pass")), "checksTotal": len(checks)}}
    if full:
        d["result"] = res
    return d


class BacktestsView(APIView):
    """GET: the families a user can run here plus the stored backtests they may see. POST: run and store one."""

    def get(self, request):
        market = get_market(request)
        qs = Backtest.objects.filter(market=market)
        if not request.user.is_staff:
            qs = qs.filter(user=request.user)
        return Response({"market": market, "families": BT.interactive_families(), "overlays": OVERLAYS, "limits": BT.LIMITS,
                         "universeFamilies": sorted(BT.UNIVERSE_FAMILIES), "results": [_bt(b, viewer=request.user) for b in qs[:100]]})

    def post(self, request):
        market = get_market(request)
        ser = BacktestRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        v = ser.validated_data
        res = BT.run_backtest(market, v["symbols"], v["spec"], v["start"], v["end"], v["oosFraction"], v["capital"])
        b = Backtest.objects.create(user=request.user, market=market, family=res["spec"]["family"], spec_hash=spec_hash(res["spec"]), spec=res["spec"],
                                    symbols=res["symbols"], start=v["start"], end=v["end"], oos_fraction=v["oosFraction"], capital=v["capital"],
                                    source=v["source"], note=v["note"], status=Backtest.Status.DONE, seconds=res["seconds"], result=res)
        audit("quant.backtest.run", request=request, target=str(b.pk), data={"family": b.family, "symbols": b.symbols, "start": res["start"], "end": res["end"]})
        return Response(_bt(b, full=True, viewer=request.user), status=201)


class BacktestDetailView(APIView):
    def get(self, request, bt_id: int):
        b = Backtest.objects.filter(pk=bt_id).first()
        if b is None or (b.user_id != request.user.pk and not request.user.is_staff):
            raise NotFound("Backtest not found.")
        return Response(_bt(b, full=True, viewer=request.user))


class EvidenceView(APIView):
    """Every stored, backtest-like record in the app in one list (plus the browser-only modules that keep none)."""

    def get(self, request):
        return Response(EV.evidence(get_market(request), user=request.user, is_staff=bool(request.user.is_staff)))

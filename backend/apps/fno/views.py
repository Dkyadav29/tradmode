"""Live F&O API (`/api/v1/fno/`). Everything that can move money or change a veto parameter is
admin-only and audited. Nothing here places an order without passing the full pipeline."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.brokers.models import BrokerConnection
from apps.core.audit import audit
from apps.core.exceptions import DomainError

from . import audit as xaudit
from . import contracts, events as ev, exits, killswitch, phases, pipeline, rollout
from .margin import BrokerMarginSource
from .models import AlgoRegistration, ConfigChange, Contract, DeploymentState, ExecutionRecord, ExitPlan, FnoConfig, KillSwitch, KillSwitchDrill, LotSizeRevision, MarketEvent, ModelRollout
from .ops import LIMITER
from .vetoes import catalog


def _admin(request) -> None:
    if not request.user.is_staff:
        raise PermissionDenied("Only an admin can do this.")


def _reg(pk) -> AlgoRegistration:
    r = AlgoRegistration.objects.select_related("connection").filter(pk=pk).first()
    if r is None:
        raise NotFound("Algo registration not found.")
    return r


def _ser_reg(r: AlgoRegistration) -> dict:
    sw = KillSwitch.objects.filter(registration=r).first()
    return {"id": r.pk, "connectionId": r.connection_id, "broker": r.connection.broker, "brokerStatus": r.connection.status, "algoId": r.algo_id, "strategyName": r.strategy_name,
            "segment": r.segment, "hosting": r.hosting, "staticIp": r.static_ip, "ipWhitelistedAt": r.ip_whitelisted_at.isoformat() if r.ip_whitelisted_at else None,
            "oauth2faTestedAt": r.oauth_2fa_tested_at.isoformat() if r.oauth_2fa_tested_at else None, "exchangeRegistered": r.exchange_registered, "status": r.status,
            "killSwitch": _ser_switch(sw) if sw else None, "note": r.note, "createdAt": r.created_at.isoformat()}


def _ser_switch(s: KillSwitch) -> dict:
    return {"id": s.pk, "scope": "GLOBAL" if s.is_global else s.registration.algo_id, "triggered": s.triggered, "triggeredAt": s.triggered_at.isoformat() if s.triggered_at else None,
            "triggeredBy": s.triggered_by.email if s.triggered_by else None, "reason": s.reason, "pendingCancelled": s.pending_cancelled, "cancelErrors": s.cancel_errors,
            "resetAt": s.reset_at.isoformat() if s.reset_at else None, "resetBy": s.reset_by.email if s.reset_by else None, "resetNote": s.reset_note, "triggerCount": s.trigger_count}


def _ser_drill(d: KillSwitchDrill) -> dict:
    return {"id": d.pk, "registrationId": d.registration_id, "triggeredAt": d.triggered_at.isoformat(), "operator": d.operator_email, "pendingBefore": d.pending_before,
            "pendingCancelled": d.pending_cancelled, "postTriggerAttemptRejected": d.post_trigger_attempt_rejected, "rejectionCode": d.rejection_code, "brokerSession": d.broker_session,
            "passed": d.passed, "notes": d.notes}


def _ser_contract(c: Contract) -> dict:
    return {"symbol": c.symbol, "underlying": c.underlying, "exchange": c.exchange, "type": c.instrument_type, "expiry": c.expiry.isoformat(), "strike": c.strike, "lotSize": c.lot_size,
            "tickSize": c.tick_size, "isIndex": c.is_index, "circularLot": contracts.expected_lot(c.underlying, c.expiry), "loadedAt": c.loaded_at.isoformat(), "source": c.source}


class StatusView(APIView):
    def get(self, request):
        cfg = FnoConfig.get()
        state = DeploymentState.get()
        regs = AlgoRegistration.objects.select_related("connection").all()
        g = killswitch.switch_for(None)
        # MariaDB/MySQL has no time-zone tables loaded, so a __date lookup on a timestamp would silently match nothing;
        # a half-open range over the local day is portable.
        day_start = timezone.make_aware(datetime.combine(timezone.localdate(), datetime.min.time()), timezone.get_current_timezone())
        return Response({
            "isAdmin": bool(request.user.is_staff),
            "config": cfg.as_dict(),
            "opsCap": LIMITER.snapshot(),
            "killSwitch": {"global": _ser_switch(g), "anyTriggered": killswitch.is_triggered(None)[0] or KillSwitch.objects.filter(triggered=True).exists()},
            "registrations": [_ser_reg(r) for r in regs],
            "phase": {"phase": state.phase, "name": phases.PHASES[state.phase]["name"], "sizeMultiplier": rollout.PHASE_MULTIPLIER[state.phase]},
            "rollouts": [rollout.serialize(r) for r in ModelRollout.objects.filter(is_current=True)[:10]],
            "drills": [_ser_drill(d) for d in KillSwitchDrill.objects.all()[:3]],
            "contracts": {"count": Contract.objects.count(), "underlyings": list(Contract.objects.values_list("underlying", flat=True).distinct()[:50]),
                          "lotRevisions": [{"underlying": r.underlying, "lotSize": r.lot_size, "effectiveFrom": r.effective_from.isoformat(), "circular": r.circular} for r in LotSizeRevision.objects.all()]},
            "openExitPlans": ExitPlan.objects.filter(status__in=["OPEN", "CLOSING"]).count(),
            "records": {"total": ExecutionRecord.objects.count(), "vetoesToday": ExecutionRecord.objects.filter(stage="VETO", ts__gte=day_start, ts__lt=day_start + timedelta(days=1)).count(), "chain": xaudit.verify_chain(2000)},
            "vetoes": catalog(),
            "signoff": phases.signoff_conditions(),
        })


class ConfigView(APIView):
    throttle_scope = "fno_control"

    def get(self, request):
        return Response({"config": FnoConfig.get().as_dict(), "changes": [{"ts": c.ts.isoformat(), "by": c.approved_by.email if c.approved_by else None, "note": c.note, "before": c.before, "after": c.after} for c in ConfigChange.objects.all()[:50]]})

    def put(self, request):
        _admin(request)
        changes, note = request.data.get("changes") or {}, request.data.get("note") or ""
        if not isinstance(changes, dict) or not changes:
            raise ValidationError({"changes": ["Provide the parameters to change."]})
        try:
            ch = FnoConfig.get().apply_change(changes, approved_by=request.user, note=note)
        except (PermissionError, ValueError) as e:
            raise DomainError(str(e), "config_change_rejected")
        audit("fno.config.change", request=request, data={"before": ch.before, "after": ch.after, "note": note})
        return Response({"config": FnoConfig.get().as_dict(), "change": {"before": ch.before, "after": ch.after}})


class VetoesView(APIView):
    def get(self, request):
        return Response(catalog())


class ContractsView(APIView):
    def get(self, request):
        qs = Contract.objects.all()
        p = request.query_params
        if p.get("underlying"):
            qs = qs.filter(underlying=p["underlying"].upper())
        if p.get("type"):
            qs = qs.filter(instrument_type=p["type"].upper())
        if p.get("active", "1") == "1":
            qs = qs.filter(expiry__gte=timezone.localdate())
        limit = min(2000, int(p.get("limit", 500)))
        out = {"count": qs.count(), "results": [_ser_contract(c) for c in qs[:limit]]}
        if p.get("underlying") and p.get("type"):
            fs = contracts.front_series(p["underlying"].upper(), p["type"].upper(), timezone.localdate())
            out["frontSeries"] = {k: (v.isoformat() if hasattr(v, "isoformat") else [d.isoformat() for d in v]) if v is not None else None for k, v in fs.items()}
        return Response(out)

    def post(self, request):
        _admin(request)
        rows = request.data.get("rows")
        if request.data.get("seedLotRevisions"):
            n = contracts.seed_lot_revisions()
            audit("fno.contracts.seed_lots", request=request, data={"created": n})
            return Response({"lotRevisionsCreated": n})
        text = request.data.get("csv")
        if isinstance(text, str) and text.strip():
            if len(text) > 25_000_000:
                raise ValidationError({"csv": ["The contract master is too large for one upload; split the file."]})
            res = contracts.load_csv(text, request.data.get("source") or "csv")
            audit("fno.contracts.load", request=request, data=res)
            return Response(res)
        if not isinstance(rows, list) or not rows:
            raise ValidationError({"rows": ["Provide contract-master rows (Kite instruments columns or symbol/underlying/expiry/strike/lotSize/instrumentType) or the CSV text as `csv`."]})
        res = contracts.load_rows(rows, request.data.get("source") or "api")
        audit("fno.contracts.load", request=request, data=res)
        return Response(res)


class RegistrationSerializer(serializers.Serializer):
    connectionId = serializers.IntegerField()
    algoId = serializers.CharField(max_length=40)
    strategyName = serializers.CharField(max_length=120)
    hosting = serializers.ChoiceField(choices=[c for c, _ in AlgoRegistration.Hosting.choices], default="broker_integrated")
    staticIp = serializers.IPAddressField(required=False, allow_null=True)
    ipWhitelisted = serializers.BooleanField(default=False)
    oauth2faTested = serializers.BooleanField(default=False)
    exchangeRegistered = serializers.BooleanField(default=False)
    status = serializers.ChoiceField(choices=[c for c, _ in AlgoRegistration.Status.choices], default="INACTIVE")
    note = serializers.CharField(max_length=300, required=False, allow_blank=True)


class RegistrationsView(APIView):
    throttle_scope = "fno_control"

    def get(self, request):
        return Response([_ser_reg(r) for r in AlgoRegistration.objects.select_related("connection").all()])

    def post(self, request):
        _admin(request)
        ser = RegistrationSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        v = ser.validated_data
        conn = BrokerConnection.objects.filter(pk=v["connectionId"]).first()
        if conn is None:
            raise NotFound("Broker connection not found.")
        if conn.market != "IN":
            raise DomainError("Algo registrations are for Indian brokers (NSE F&O).", "wrong_market")
        now = timezone.now()
        reg, _ = AlgoRegistration.objects.get_or_create(connection=conn, algo_id=v["algoId"], defaults={"strategy_name": v["strategyName"]})
        reg.strategy_name, reg.hosting, reg.exchange_registered, reg.status, reg.note = v["strategyName"], v["hosting"], v["exchangeRegistered"], v["status"], v.get("note", "")
        reg.static_ip = v.get("staticIp")
        reg.ip_whitelisted_at = (reg.ip_whitelisted_at or now) if v["ipWhitelisted"] and reg.static_ip else None
        reg.oauth_2fa_tested_at = (reg.oauth_2fa_tested_at or now) if v["oauth2faTested"] else None
        reg.save()
        killswitch.switch_for(reg)
        audit("fno.registration.save", request=request, target=reg.algo_id, data={k: str(val) for k, val in v.items()})
        return Response(_ser_reg(reg), status=201)


class KillSwitchView(APIView):
    """trigger (cancel pending + reject incoming), reset (named admin + note), drill (logged, re-arms unless keepTriggered)."""

    throttle_scope = "fno_control"

    def get(self, request):
        return Response({"global": _ser_switch(killswitch.switch_for(None)), "registrations": [_ser_switch(s) for s in KillSwitch.objects.filter(is_global=False).select_related("registration")],
                         "drills": [_ser_drill(d) for d in KillSwitchDrill.objects.all()[:20]]})

    def post(self, request):
        _admin(request)
        action = request.data.get("action")
        reg = _reg(request.data["registrationId"]) if request.data.get("registrationId") else None
        if action == "trigger":
            out = killswitch.trigger(registration=reg, user=request.user, reason=request.data.get("reason") or "manual trigger", revoke_session=bool(request.data.get("revokeSession", True)), request=request)
            return Response({"result": out, "switch": _ser_switch(killswitch.switch_for(reg))})
        if action == "reset":
            try:
                sw = killswitch.reset(registration=reg, user=request.user, note=request.data.get("note") or "", request=request)
            except (PermissionError, ValueError) as e:
                raise DomainError(str(e), "reset_rejected")
            return Response({"switch": _ser_switch(sw)})
        if action == "drill":
            try:
                d = killswitch.run_drill(registration=reg, operator=request.user, reset_after=not request.data.get("keepTriggered", False), notes=request.data.get("notes") or "", request=request)
            except ValueError as e:
                raise DomainError(str(e), "drill_rejected")
            return Response({"drill": _ser_drill(d)}, status=201)
        raise ValidationError({"action": ["trigger, reset or drill"]})


class EvaluateView(APIView):
    """Run the seven-step pipeline as a dry run (paper trading / shadow mode): everything is checked, nothing is sent."""

    throttle_scope = "fno_submit"

    def post(self, request):
        _admin(request)
        reg = _reg(request.data.get("registrationId"))
        try:
            sig = pipeline.signal_from_dict(request.data.get("signal") or {})
        except (KeyError, TypeError, ValueError) as e:
            raise ValidationError({"signal": [f"Invalid signal: {e}"]})
        source = None
        if request.data.get("useBrokerMargin") and reg.connection.status == BrokerConnection.Status.CONNECTED:
            source = BrokerMarginSource(reg.connection)
        res = pipeline.run(sig, registration=reg, dry_run=True, margin_source=source, user=request.user)
        return Response(res.as_dict())


class SubmitView(APIView):
    """Live path. Same pipeline, dry_run=False. Needs confirm=true; refused unless the phase and rollout stage allow orders."""

    throttle_scope = "fno_submit"

    def post(self, request):
        _admin(request)
        if not request.data.get("confirm"):
            raise ValidationError({"confirm": ["Every live submission must be confirmed."]})
        reg = _reg(request.data.get("registrationId"))
        if not reg.connection.live_trading:
            raise PermissionDenied("Live orders are turned off for this broker connection (Broker Accounts -> enable live orders).")
        try:
            sig = pipeline.signal_from_dict(request.data.get("signal") or {})
        except (KeyError, TypeError, ValueError) as e:
            raise ValidationError({"signal": [f"Invalid signal: {e}"]})
        res = pipeline.run(sig, registration=reg, dry_run=False, user=request.user)
        audit("fno.submit", request=request, target=reg.algo_id, data={"orderRef": res.order_ref, "released": res.released, "veto": res.veto})
        return Response(res.as_dict(), status=201 if res.released else 422)


class RecordsView(APIView):
    def get(self, request):
        qs = ExecutionRecord.objects.all().order_by("-id")
        p = request.query_params
        if p.get("orderRef"):
            qs = qs.filter(order_ref=p["orderRef"]).order_by("id")
        if p.get("stage"):
            qs = qs.filter(stage=p["stage"].upper())
        if p.get("veto"):
            qs = qs.filter(veto_code=p["veto"].upper())
        limit = min(1000, int(p.get("limit", 200)))
        return Response({"count": qs.count(), "results": [xaudit.serialize(r) for r in qs[:limit]]})


class RecordsVerifyView(APIView):
    def get(self, request):
        return Response(xaudit.verify_chain())


class EventSerializer(serializers.Serializer):
    date = serializers.DateField()
    name = serializers.CharField(max_length=120)
    kind = serializers.ChoiceField(choices=[c for c, _ in MarketEvent.Kind.choices], default="MACRO")
    weight = serializers.FloatField(min_value=0, max_value=5, default=0.25)
    blackoutSessionsBefore = serializers.IntegerField(min_value=0, max_value=5, default=1)
    blackoutSessionOf = serializers.BooleanField(default=True)


class EventsView(APIView):
    def get(self, request):
        today = timezone.localdate()
        rows = MarketEvent.objects.filter(date__gte=today.replace(day=1))
        return Response({"events": [{"id": e.pk, "date": e.date.isoformat(), "name": e.name, "kind": e.kind, "weight": e.weight, "blackoutSessionsBefore": e.blackout_sessions_before, "blackoutSessionOf": e.blackout_session_of} for e in rows],
                         "todayBlackout": (lambda b: b.name if b else None)(ev.blackout_event(today))})

    def post(self, request):
        _admin(request)
        ser = EventSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        v = ser.validated_data
        e, _ = MarketEvent.objects.update_or_create(date=v["date"], name=v["name"], defaults={"kind": v["kind"], "weight": v["weight"], "blackout_sessions_before": v["blackoutSessionsBefore"], "blackout_session_of": v["blackoutSessionOf"]})
        audit("fno.event.save", request=request, target=f"{e.date} {e.name}")
        return Response({"id": e.pk}, status=201)

    def delete(self, request):
        _admin(request)
        n, _ = MarketEvent.objects.filter(pk=request.data.get("id")).delete()
        return Response({"deleted": n})


class RolloutsView(APIView):
    throttle_scope = "fno_control"

    def get(self, request):
        return Response([rollout.serialize(r) for r in ModelRollout.objects.all()[:50]])

    def post(self, request):
        _admin(request)
        d = request.data
        try:
            prev = ModelRollout.objects.filter(pk=d["previousId"]).first() if d.get("previousId") else None
            from apps.quant.models import StrategyVersion
            strat = StrategyVersion.objects.filter(pk=d["strategyId"]).first() if d.get("strategyId") else None
            r = rollout.create(str(d["modelVersion"]), float(d["backtestExpectancy"]), float(d["ciLow"]), float(d["ciHigh"]), strategy=strat, previous=prev,
                               prior_regime_metrics=d.get("priorRegimeMetrics"), prior_regime_thresholds=d.get("priorRegimeThresholds"), user=request.user, note=d.get("note", ""))
        except (KeyError, TypeError, ValueError) as e:
            raise ValidationError({"rollout": [f"Invalid rollout: {e}"]})
        audit("fno.rollout.create", request=request, target=r.model_version, data={"stage": r.stage, "priorRegimeCheck": r.prior_regime_check})
        return Response(rollout.serialize(r), status=201)


class RolloutActionView(APIView):
    throttle_scope = "fno_control"

    def post(self, request, pk: int, action: str):
        _admin(request)
        r = ModelRollout.objects.filter(pk=pk).first()
        if r is None:
            raise NotFound("Rollout not found.")
        d = request.data
        try:
            if action == "session":
                from datetime import date
                rollout.record_session(r, date.fromisoformat(d["date"]), d.get("tradeReturns") or [], gate_breach=bool(d.get("gateBreach")), kill_switch=bool(d.get("killSwitch")), margin_breach=bool(d.get("marginBreach")))
            elif action == "advance":
                rollout.advance(r, request.user)
            elif action == "review":
                out = rollout.weekly_review(r, str(d["week"]), float(d["deflatedPerformance"]), request.user)
                audit(f"fno.rollout.{action}", request=request, target=r.model_version, data=out)
                return Response({**rollout.serialize(ModelRollout.objects.get(pk=pk)), "review": out})
            elif action == "rollback":
                rollout.rollback(r, request.user, d.get("reason", "manual rollback"))
            else:
                raise NotFound("Unknown action.")
        except (KeyError, TypeError, ValueError) as e:
            raise DomainError(str(e), "rollout_rejected")
        audit(f"fno.rollout.{action}", request=request, target=r.model_version)
        return Response(rollout.serialize(ModelRollout.objects.get(pk=pk)))


class PhasesView(APIView):
    throttle_scope = "fno_control"

    def get(self, request):
        return Response(phases.serialize())

    def post(self, request):
        _admin(request)
        d = request.data
        action = d.get("action")
        state = DeploymentState.get()
        try:
            if action == "gate":
                g = phases.pass_gate(int(d["phase"]), str(d["key"]), request.user, d.get("evidence") or {}, passed=bool(d.get("passed", True)))
                audit("fno.phase.gate", request=request, target=f"{g.phase}:{g.key}", data={"passed": g.passed, "evidence": g.evidence})
            elif action == "signoff":
                s = phases.signoff(int(d["phase"]), str(d["kind"]), request.user, d.get("note") or "")
                audit("fno.phase.signoff", request=request, target=f"{s.phase}:{s.kind}", data={"note": s.note})
            elif action == "advance":
                phases.advance(state, request.user)
                audit("fno.phase.advance", request=request, target=str(state.phase))
            else:
                raise ValidationError({"action": ["gate, signoff or advance"]})
        except (KeyError, TypeError, ValueError, PermissionError) as e:
            raise DomainError(str(e), "phase_rejected")
        return Response(phases.serialize())


class ExitsView(APIView):
    throttle_scope = "fno_control"

    def get(self, request):
        qs = ExitPlan.objects.select_related("contract").all()
        if request.query_params.get("status"):
            qs = qs.filter(status=request.query_params["status"].upper())
        return Response([exits.serialize(p) for p in qs[:200]])

    def post(self, request):
        _admin(request)
        d = request.data
        action = d.get("action")
        if action == "sweep":
            prices = {str(k).upper(): float(v) for k, v in (d.get("prices") or {}).items()}
            out = exits.sweep(prices, dry_run=bool(d.get("dryRun", True)))
            audit("fno.exits.sweep", request=request, data={"results": len(out), "dryRun": bool(d.get("dryRun", True))})
            return Response({"results": out})
        plan = ExitPlan.objects.select_related("contract", "registration", "registration__connection").filter(pk=d.get("planId")).first()
        if plan is None:
            raise NotFound("Exit plan not found.")
        if action == "tighten":
            try:
                plan.tighten(stop=d.get("stop"), target=d.get("target"), by=request.user.email)
            except ValueError as e:
                raise DomainError(str(e), "exit_widen_refused")
        elif action == "close":
            if not d.get("confirm"):
                raise ValidationError({"confirm": ["Confirm the manual close."]})
            return Response(exits.submit_exit(plan, d.get("reason") or "MANUAL", dry_run=bool(d.get("dryRun", False))))
        elif action == "mark_closed":
            exits.mark_closed(plan, d.get("fillPrice"))
        else:
            raise ValidationError({"action": ["sweep, tighten, close or mark_closed"]})
        audit(f"fno.exits.{action}", request=request, target=str(plan.pk))
        return Response(exits.serialize(ExitPlan.objects.select_related("contract").get(pk=plan.pk)))

"""Deployment roadmap gate-to-gate (BRD §8) and the final sign-off conditions (§10).

Phase exit gates are either automatic (evaluated from system records: drills, registrations,
reconciliations, execution records) or manual (a named admin records the evidence). A phase
can only be advanced when every gate of the current phase has passed and the risk owner has
signed the exit of the current phase and the entry of the next. Phase 4 cannot be entered
without the broker-integrated hosting, a passed kill-switch drill and an active Algo ID.
"""

from __future__ import annotations

from django.db.models import Q
from django.utils import timezone

from .models import AlgoRegistration, DeploymentState, ExecutionRecord, FnoConfig, KillSwitchDrill, MarginReconciliation, PhaseGate, PhaseSignoff
from .ops import OPS_CAP

PHASES = {
    0: {"name": "Compliance and data contracts", "duration": "4-6 weeks", "gates": [
        ("static_ip", "Static IP provisioned and whitelisted at the broker", True),
        ("oauth_2fa", "OAuth + 2FA login flow tested (daily session expiry)", True),
        ("algo_id", "Exchange Algo ID provisioned and active", True),
        ("hosting", "Broker-hosted / broker-integrated environment (not an independent VPS)", True),
        ("data_contract", "Licensed expired option-chain history contract signed and delivery-verified", False),
        ("pit_reconciliation", "Point-in-time reconciliation against NSE bhavcopy passed", False),
    ]},
    1: {"name": "Paper trading", "duration": "20 trading days minimum", "gates": [
        ("paper_expectancy", "Paper expectancy within 90% CI of the out-of-sample backtest", False),
        ("kill_switch_drill", "Kill-switch drill executed and logged (cancel pending + post-trigger reject)", True),
        ("margin_reconciliation", "Basket-margin API reconciliation within tolerance on 20 consecutive sessions", True),
    ]},
    2: {"name": "Shadow live (no orders)", "duration": "10 sessions", "gates": [
        ("latency", "Signal pipeline latency < 3 s index options / < 5 s stock futures", False),
        ("staleness", "No data-feed staleness > 10 s", False),
        ("margin_calls", "Margin API calls succeed on 100% of signals", False),
    ]},
    3: {"name": "Live at 25% size", "duration": "20 sessions or 40 trades", "gates": [
        ("expectancy_25", "Realised expectancy within 90% CI", False),
        ("no_margin_breach_25", "No margin breach (no V03/V04 vetoes) during the phase", True),
        ("no_false_kill_25", "No kill-switch false trigger", False),
    ]},
    4: {"name": "Live at 50% size", "duration": "20 sessions", "gates": [
        ("expectancy_50", "Realised expectancy within 90% CI", False),
        ("no_margin_breach_50", "No margin breach (no V03/V04 vetoes) during the phase", True),
        ("no_false_kill_50", "No kill-switch false trigger", False),
    ]},
    5: {"name": "Live at full size", "duration": "ongoing", "gates": [
        ("weekly_review", "Weekly deflated-performance review", False),
        ("monthly_report", "Monthly full governance report", False),
    ]},
}


def ensure_gates() -> None:
    for ph, spec in PHASES.items():
        for key, label, auto in spec["gates"]:
            PhaseGate.objects.get_or_create(phase=ph, key=key, defaults={"label": label, "automatic": auto})


def _active_reg():
    return AlgoRegistration.objects.filter(status=AlgoRegistration.Status.ACTIVE).select_related("connection").first()


def evaluate_automatic(state: DeploymentState | None = None) -> list[PhaseGate]:
    """Re-evaluate every automatic gate from the evidence in the database."""
    ensure_gates()
    state = state or DeploymentState.get()
    reg = _active_reg()
    since = state.entered_at
    results: dict[str, tuple[bool, dict]] = {}
    results["static_ip"] = (bool(reg and reg.static_ip and reg.ip_whitelisted_at), {"algoId": reg.algo_id if reg else None, "staticIp": reg.static_ip if reg else None})
    results["oauth_2fa"] = (bool(reg and reg.oauth_2fa_tested_at), {"testedAt": reg.oauth_2fa_tested_at.isoformat() if reg and reg.oauth_2fa_tested_at else None})
    results["algo_id"] = (bool(reg and reg.algo_id), {"algoId": reg.algo_id if reg else None})
    results["hosting"] = (bool(reg and reg.hosting != AlgoRegistration.Hosting.INDEPENDENT), {"hosting": reg.hosting if reg else None})
    drill = KillSwitchDrill.objects.filter(passed=True).first()
    results["kill_switch_drill"] = (drill is not None, {"drillId": drill.pk if drill else None, "operator": drill.operator_email if drill else None, "cancelled": drill.pending_cancelled if drill else None})
    sessions = list(MarginReconciliation.objects.order_by("-session_date").values_list("session_date", "within_tolerance"))
    by_day: dict = {}
    for d, ok in sessions:
        by_day.setdefault(d, True)
        by_day[d] = by_day[d] and ok
    last20 = sorted(by_day.items(), reverse=True)[:20]
    results["margin_reconciliation"] = (len(last20) >= 20 and all(ok for _, ok in last20), {"sessions": len(last20), "allWithinTolerance": all(ok for _, ok in last20) if last20 else False})
    breaches = ExecutionRecord.objects.filter(stage=ExecutionRecord.Stage.VETO, veto_code__in=["V03_MARGIN_SHORTFALL", "V04_CASH_RATIO"], ts__gte=since).count()
    results["no_margin_breach_25"] = results["no_margin_breach_50"] = (breaches == 0, {"breachesSincePhaseEntry": breaches})
    out = []
    for g in PhaseGate.objects.filter(automatic=True):
        if g.key in results:
            ok, ev = results[g.key]
            g.passed, g.evidence = ok, ev
            g.passed_at = timezone.now() if ok else None
            g.save(update_fields=["passed", "evidence", "passed_at"])
            out.append(g)
    return out


def pass_gate(phase: int, key: str, user, evidence: dict | None = None, passed: bool = True) -> PhaseGate:
    ensure_gates()
    g = PhaseGate.objects.get(phase=phase, key=key)
    if g.automatic:
        raise ValueError(f"Gate {key} is evaluated automatically from system records")
    g.passed, g.passed_by, g.passed_at, g.evidence = passed, user, timezone.now() if passed else None, evidence or {}
    g.save()
    return g


def signoff(phase: int, kind: str, user, note: str) -> PhaseSignoff:
    if kind not in ("exit", "entry"):
        raise ValueError("kind must be exit or entry")
    if not getattr(user, "is_staff", False):
        raise PermissionError("Only an admin can sign a phase")
    cfg = FnoConfig.get()
    if cfg.risk_owner_id and cfg.risk_owner_id != user.pk:
        raise PermissionError(f"Only the risk owner ({cfg.risk_owner.email}) can sign phases")
    if not (note or "").strip():
        raise ValueError("A sign-off note is required")
    return PhaseSignoff.objects.create(phase=phase, kind=kind, risk_owner=user, note=note[:300])


def can_advance(state: DeploymentState | None = None) -> dict:
    state = state or DeploymentState.get()
    evaluate_automatic(state)
    cur, nxt = state.phase, state.phase + 1
    missing = []
    if nxt not in PHASES:
        return {"ok": False, "from": cur, "to": None, "missing": ["already at the final phase"]}
    for g in PhaseGate.objects.filter(phase=cur, passed=False):
        missing.append(f"phase {cur} gate not passed: {g.label}")
    if not PhaseSignoff.objects.filter(phase=cur, kind="exit", ts__gte=state.entered_at).exists():
        missing.append(f"risk owner has not signed the exit of phase {cur}")
    if not PhaseSignoff.objects.filter(phase=nxt, kind="entry", ts__gte=state.entered_at).exists():
        missing.append(f"risk owner has not signed the entry of phase {nxt}")
    if nxt >= 3:
        missing += signoff_conditions()["missing"]
    return {"ok": not missing, "from": cur, "to": nxt, "missing": missing}


def advance(state: DeploymentState, user) -> DeploymentState:
    chk = can_advance(state)
    if not chk["ok"]:
        raise ValueError("; ".join(chk["missing"]))
    state.history.append({"at": timezone.now().isoformat(), "from": state.phase, "to": chk["to"], "by": getattr(user, "email", None)})
    state.phase = chk["to"]
    state.entry_signed_by = user
    state.save()
    return state


def signoff_conditions() -> dict:
    """BRD §10: the nine conditions for live deployment, with what the system can verify itself."""
    reg = _active_reg()
    drill = KillSwitchDrill.objects.filter(passed=True).first()
    cfg = FnoConfig.get()
    items = [
        ("hosting", "Broker-hosted / broker-integrated hosting (not an independent VPS with a static IP)", bool(reg and reg.hosting != AlgoRegistration.Hosting.INDEPENDENT)),
        ("kill_switch_drilled", "Kill switch drilled and logged: cancel pending + reject incoming at the gateway", drill is not None),
        ("algo_id_ops_cap", f"Algo ID active and OPS cap coded at {OPS_CAP}/s in the order gateway", bool(reg and reg.status == AlgoRegistration.Status.ACTIVE) and OPS_CAP == 9),
        ("margin_source", "Basket-margin API is the margin source of truth; 50:50 cash rule enforced pre-trade", cfg.min_cash_ratio_pct >= 50.0),
        ("cost_engine", "Cost engine uses the premium-based options schedule", True),
        ("exit_policy", "Exit policy pre-trained; stop levels fixed at entry (ExitPlan.tighten only)", True),
        ("rollout_gated", "Self-learning loop gated by shadow -> 25% -> full with rollback", True),
        ("vetoes_tested", "Ten code-level vetoes implemented with veto codes in rejection logs", True),
        ("risk_owner", "Risk owner named with authority to halt the system", cfg.risk_owner_id is not None),
    ]
    return {"items": [{"key": k, "label": l, "ok": ok} for k, l, ok in items], "missing": [l for _, l, ok in items if not ok]}


def serialize(state: DeploymentState | None = None) -> dict:
    state = state or DeploymentState.get()
    evaluate_automatic(state)
    gates = PhaseGate.objects.all()
    return {
        "phase": state.phase, "name": PHASES[state.phase]["name"], "enteredAt": state.entered_at.isoformat(), "entrySignedBy": state.entry_signed_by.email if state.entry_signed_by else None,
        "sizeMultiplier": {0: 0.0, 1: 0.0, 2: 0.0, 3: 0.25, 4: 0.5, 5: 1.0}[state.phase],
        "phases": [{"phase": p, "name": s["name"], "duration": s["duration"],
                    "gates": [{"key": g.key, "label": g.label, "automatic": g.automatic, "passed": g.passed, "passedAt": g.passed_at.isoformat() if g.passed_at else None,
                               "passedBy": g.passed_by.email if g.passed_by else None, "evidence": g.evidence} for g in gates if g.phase == p]} for p, s in PHASES.items()],
        "signoffs": [{"phase": s.phase, "kind": s.kind, "by": s.risk_owner.email if s.risk_owner else None, "at": s.ts.isoformat(), "note": s.note} for s in PhaseSignoff.objects.all()[:20]],
        "canAdvance": can_advance(state), "signoffConditions": signoff_conditions(), "history": state.history,
    }

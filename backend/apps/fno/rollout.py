"""Staged rollout of retrained models (BRD §7) and the deployment-phase size multipliers (§8).

Stage 1 SHADOW (>= 5 sessions, no orders) -> Stage 2 PARTIAL (25% of the risk budget, >= 10 sessions
and >= 20 trades) -> Stage 3 FULL (weekly deflated-performance review; two consecutive negative
weeks roll the model back to the prior approved version and the loop restarts at Stage 1).
A retrained model whose validation on the *prior regime* falls below threshold is rejected
outright, however good its blended numbers look (anti-catastrophic-forgetting gate).
"""

from __future__ import annotations

from datetime import date

from django.utils import timezone

from .models import ModelRollout

STAGE_MULTIPLIER = {"SHADOW": 0.0, "PARTIAL": 0.25, "FULL": 1.0, "ROLLED_BACK": 0.0, "REJECTED": 0.0}
PHASE_MULTIPLIER = {0: 0.0, 1: 0.0, 2: 0.0, 3: 0.25, 4: 0.5, 5: 1.0}
SHADOW_MIN_SESSIONS = 5
PARTIAL_MIN_SESSIONS = 10
PARTIAL_MIN_TRADES = 20


def current(model_version: str) -> ModelRollout | None:
    return ModelRollout.objects.filter(model_version=model_version, is_current=True).exclude(stage__in=["ROLLED_BACK", "REJECTED"]).first()


def anti_forgetting(prior_regime_metrics: dict | None, thresholds: dict | None) -> dict:
    """Every metric on the prior regime's validation slice must meet its threshold."""
    if not thresholds:
        return {"checked": False, "passed": True, "detail": "no prior-regime thresholds supplied"}
    if not prior_regime_metrics:
        return {"checked": True, "passed": False, "detail": "retrained model was not validated on the prior regime's data"}
    fails = {k: (prior_regime_metrics.get(k), t) for k, t in thresholds.items() if prior_regime_metrics.get(k) is None or prior_regime_metrics[k] < t}
    return {"checked": True, "passed": not fails, "detail": fails or "prior-regime validation within threshold", "metrics": prior_regime_metrics, "thresholds": thresholds}


def create(model_version: str, backtest_expectancy: float, ci_low: float, ci_high: float, *, strategy=None, previous: ModelRollout | None = None,
           prior_regime_metrics: dict | None = None, prior_regime_thresholds: dict | None = None, user=None, note: str = "") -> ModelRollout:
    chk = anti_forgetting(prior_regime_metrics, prior_regime_thresholds)
    stage = ModelRollout.Stage.SHADOW if chk["passed"] else ModelRollout.Stage.REJECTED
    r = ModelRollout.objects.create(model_version=model_version, strategy=strategy, previous=previous, stage=stage, backtest_expectancy=backtest_expectancy, ci_low=ci_low, ci_high=ci_high,
                                    prior_regime_check=chk, created_by=user, note=note[:300], is_current=chk["passed"],
                                    history=[{"at": timezone.now().isoformat(), "stage": stage, "by": getattr(user, "email", None), "note": "created"}])
    return r


def expectancy(r: ModelRollout) -> float | None:
    return sum(r.trade_returns) / len(r.trade_returns) if r.trade_returns else None


def record_session(r: ModelRollout, session_date: date, trade_returns: list[float] | None = None, *, gate_breach: bool = False, kill_switch: bool = False, margin_breach: bool = False) -> ModelRollout:
    d = session_date.isoformat()
    if d not in r.sessions:
        r.sessions.append(d)
    if trade_returns:
        r.trade_returns.extend(float(x) for x in trade_returns)
    r.gate_breaches += int(gate_breach)
    r.kill_switch_triggers += int(kill_switch)
    r.margin_breaches += int(margin_breach)
    r.save()
    return r


def _within_ci(r: ModelRollout) -> tuple[bool, str]:
    e = expectancy(r)
    if e is None:
        return False, "no realised trades yet"
    ok = r.ci_low <= e <= r.ci_high
    return ok, f"realised expectancy {e:.4f} {'within' if ok else 'outside'} 90% CI [{r.ci_low:.4f}, {r.ci_high:.4f}]"


def gate(r: ModelRollout) -> dict:
    """Is the rollout allowed to move to the next stage?"""
    reasons = []
    if r.stage == ModelRollout.Stage.SHADOW:
        if len(r.sessions) < SHADOW_MIN_SESSIONS:
            reasons.append(f"{len(r.sessions)} shadow sessions; {SHADOW_MIN_SESSIONS} needed")
        ok, why = _within_ci(r)
        if not ok:
            reasons.append("shadow " + why)
        if r.gate_breaches:
            reasons.append(f"{r.gate_breaches} gate breach(es) in shadow")
        nxt = ModelRollout.Stage.PARTIAL
    elif r.stage == ModelRollout.Stage.PARTIAL:
        if len(r.sessions) < PARTIAL_MIN_SESSIONS:
            reasons.append(f"{len(r.sessions)} partial-size sessions; {PARTIAL_MIN_SESSIONS} needed")
        if len(r.trade_returns) < PARTIAL_MIN_TRADES:
            reasons.append(f"{len(r.trade_returns)} partial-size trades; {PARTIAL_MIN_TRADES} needed")
        ok, why = _within_ci(r)
        if not ok:
            reasons.append("partial-size " + why)
        if r.kill_switch_triggers:
            reasons.append("kill switch was triggered during partial size")
        if r.margin_breaches:
            reasons.append("margin breach during partial size")
        nxt = ModelRollout.Stage.FULL
    else:
        return {"ok": False, "next": None, "reasons": [f"stage {r.stage} has no next stage"]}
    return {"ok": not reasons, "next": nxt, "reasons": reasons}


def advance(r: ModelRollout, user=None) -> ModelRollout:
    g = gate(r)
    if not g["ok"]:
        raise ValueError("; ".join(g["reasons"]))
    r.history.append({"at": timezone.now().isoformat(), "from": r.stage, "to": g["next"], "by": getattr(user, "email", None), "sessions": len(r.sessions), "trades": len(r.trade_returns), "expectancy": expectancy(r)})
    r.stage = g["next"]
    r.sessions, r.trade_returns = [], []
    r.gate_breaches = r.kill_switch_triggers = r.margin_breaches = 0
    r.stage_started_at = timezone.now()
    r.save()
    return r


def rollback(r: ModelRollout, user=None, reason: str = "") -> ModelRollout | None:
    """Roll back to the prior approved version. Returns the version now current (or None if there was none)."""
    r.history.append({"at": timezone.now().isoformat(), "from": r.stage, "to": "ROLLED_BACK", "by": getattr(user, "email", None), "reason": reason})
    r.stage, r.is_current = ModelRollout.Stage.ROLLED_BACK, False
    r.save()
    prev = r.previous
    if prev is not None:
        prev.is_current = True
        prev.history.append({"at": timezone.now().isoformat(), "note": f"restored after rollback of {r.model_version}"})
        prev.save()
    return prev


def weekly_review(r: ModelRollout, week: str, deflated_performance: float, user=None) -> dict:
    r.weekly_reviews.append({"week": week, "deflatedPerformance": float(deflated_performance), "at": timezone.now().isoformat()})
    r.save()
    last = r.weekly_reviews[-2:]
    if r.stage == ModelRollout.Stage.FULL and len(last) == 2 and all(w["deflatedPerformance"] < 0 for w in last):
        prev = rollback(r, user, reason=f"deflated performance negative in {last[0]['week']} and {last[1]['week']}")
        return {"rolledBack": True, "restored": prev.model_version if prev else None, "reviews": r.weekly_reviews}
    return {"rolledBack": False, "reviews": r.weekly_reviews}


def size_multiplier(phase: int, r: ModelRollout | None) -> dict:
    p = PHASE_MULTIPLIER.get(phase, 0.0)
    s = STAGE_MULTIPLIER.get(r.stage, 0.0) if r else 0.0
    return {"phase": phase, "phaseMultiplier": p, "rolloutStage": r.stage if r else None, "rolloutMultiplier": s, "multiplier": min(p, s)}


def serialize(r: ModelRollout) -> dict:
    g = gate(r) if r.stage in ("SHADOW", "PARTIAL") else {"ok": False, "next": None, "reasons": []}
    return {"id": r.pk, "modelVersion": r.model_version, "strategyId": r.strategy_id, "previousId": r.previous_id, "stage": r.stage, "isCurrent": r.is_current,
            "backtestExpectancy": r.backtest_expectancy, "ci": [r.ci_low, r.ci_high], "priorRegimeCheck": r.prior_regime_check, "stageStartedAt": r.stage_started_at.isoformat(),
            "sessions": len(r.sessions), "trades": len(r.trade_returns), "realisedExpectancy": expectancy(r), "gateBreaches": r.gate_breaches,
            "killSwitchTriggers": r.kill_switch_triggers, "marginBreaches": r.margin_breaches, "weeklyReviews": r.weekly_reviews, "gate": g, "history": r.history,
            "sizeMultiplier": STAGE_MULTIPLIER.get(r.stage, 0.0), "note": r.note, "createdAt": r.created_at.isoformat()}

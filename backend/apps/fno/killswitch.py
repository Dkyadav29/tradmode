"""Gateway-level kill switch (BRD §1.3).

Trigger = two actions in sequence: (1) cancel every pending order carrying the algo tag at the
broker, (2) reject every incoming order at the order gateway (OrderGateway checks the switch
before anything else, and the broker session is revoked so a runaway process cannot re-enter).
A "stop sending signals" flag in the strategy layer is not a kill switch and is not what this is.
"""

from __future__ import annotations

from django.utils import timezone

from apps.brokers.adapters import BrokerError, SessionExpired, adapter_for
from apps.brokers.models import BrokerConnection
from apps.core.audit import audit

from . import audit as xaudit
from .models import AlgoRegistration, ExecutionRecord, KillSwitch, KillSwitchDrill
from .vetoes import Rejected, V01_KILL_SWITCH


def switch_for(registration: AlgoRegistration | None = None) -> KillSwitch:
    if registration is None:
        return KillSwitch.objects.get_or_create(is_global=True, defaults={"registration": None})[0]
    return KillSwitch.objects.get_or_create(registration=registration, defaults={"is_global": False})[0]


def is_triggered(registration: AlgoRegistration | None = None) -> tuple[bool, str]:
    g = KillSwitch.objects.filter(is_global=True, triggered=True).first()
    if g:
        return True, f"global kill switch triggered {g.triggered_at:%Y-%m-%d %H:%M:%S} ({g.reason or 'no reason given'})"
    if registration is not None:
        s = KillSwitch.objects.filter(registration=registration, triggered=True).first()
        if s:
            return True, f"kill switch for {registration.algo_id} triggered {s.triggered_at:%Y-%m-%d %H:%M:%S} ({s.reason or 'no reason given'})"
    return False, ""


def assert_armed(registration: AlgoRegistration | None = None) -> None:
    hit, why = is_triggered(registration)
    if hit:
        raise Rejected(V01_KILL_SWITCH, why)


def _cancel_pending(conn: BrokerConnection, tag: str) -> tuple[int, int, list[str]]:
    """Returns (pending before, cancelled, errors). Never raises."""
    try:
        adapter = adapter_for(conn)
        pending = adapter.pending_orders(tag)
    except (BrokerError, SessionExpired) as e:
        return 0, 0, [f"list orders: {e}"]
    cancelled, errors = 0, []
    for o in pending:
        try:
            adapter.cancel_order(str(o["id"]))
            cancelled += 1
        except (BrokerError, SessionExpired) as e:
            errors.append(f"cancel {o.get('id')}: {e}")
    return len(pending), cancelled, errors


def trigger(*, registration: AlgoRegistration | None = None, user=None, reason: str = "", revoke_session: bool = True, request=None) -> dict:
    now = timezone.now()
    sw = switch_for(registration)
    # 1) flip the gate FIRST so every in-flight release is rejected from this instant
    sw.triggered, sw.triggered_at, sw.triggered_by, sw.reason = True, now, user, reason[:300]
    sw.trigger_count += 1
    sw.reset_at = sw.reset_by = None
    sw.reset_note = ""
    sw.save()
    # 2) cancel pending orders for the algo id(s) and shut the broker door
    targets = [registration] if registration else list(AlgoRegistration.objects.select_related("connection").exclude(status=AlgoRegistration.Status.INACTIVE))
    pending_before = cancelled = 0
    errors: list[str] = []
    sessions = 0
    for reg in targets:
        conn = reg.connection
        if conn.status == BrokerConnection.Status.CONNECTED:
            sessions += 1
            p, c, errs = _cancel_pending(conn, reg.tag)
            pending_before += p
            cancelled += c
            errors += errs
        changed = []
        if conn.live_trading:
            conn.live_trading = False
            changed.append("live_trading")
        if revoke_session and conn.status == BrokerConnection.Status.CONNECTED:
            conn.update_creds(access_token="")
            conn.status = BrokerConnection.Status.EXPIRED
            conn.last_error = "Session revoked by kill switch"
            changed += ["secrets", "status", "last_error"]
        if changed:
            conn.save(update_fields=changed)
    sw.pending_cancelled, sw.cancel_errors = cancelled, errors[:50]
    sw.save(update_fields=["pending_cancelled", "cancel_errors"])
    rec = xaudit.record(ExecutionRecord.Stage.KILL, f"kill_{now:%Y%m%d%H%M%S}", registration=registration, reason=reason[:400],
                        data={"pendingBefore": pending_before, "cancelled": cancelled, "errors": errors[:20], "sessionRevoked": revoke_session, "targets": [r.algo_id for r in targets]})
    audit("fno.killswitch.trigger", user=user, request=request, target=registration.algo_id if registration else "GLOBAL", data={"reason": reason, "cancelled": cancelled, "recordId": rec.pk})
    return {"triggeredAt": now.isoformat(), "pendingBefore": pending_before, "cancelled": cancelled, "errors": errors, "brokerSessions": sessions, "sessionRevoked": revoke_session, "recordId": rec.pk}


def reset(*, registration: AlgoRegistration | None = None, user, note: str, request=None) -> KillSwitch:
    if user is None or not getattr(user, "is_staff", False):
        raise PermissionError("Only a named admin (risk owner) can re-arm the kill switch")
    if not (note or "").strip():
        raise ValueError("A reset note is required")
    sw = switch_for(registration)
    sw.triggered = False
    sw.reset_at, sw.reset_by, sw.reset_note = timezone.now(), user, note[:300]
    sw.save()
    audit("fno.killswitch.reset", user=user, request=request, target=registration.algo_id if registration else "GLOBAL", data={"note": note})
    return sw


def run_drill(*, registration: AlgoRegistration | None, operator, reset_after: bool = True, notes: str = "", request=None) -> KillSwitchDrill:
    """Execute and log the drill the BRD requires before the first live order: trigger, count cancelled
    pending orders, prove a post-trigger order attempt is rejected at the gateway, record the operator."""
    from .gateway import OrderGateway

    if operator is None:
        raise ValueError("A named operator is required for the drill")
    t = trigger(registration=registration, user=operator, reason="KILL-SWITCH DRILL", revoke_session=False, request=request)
    rejected, code = False, ""
    try:
        if registration is not None:
            OrderGateway(registration).preflight()
        else:
            assert_armed(None)
    except Rejected as e:
        rejected, code = e.code == V01_KILL_SWITCH.code, e.code
    drill = KillSwitchDrill.objects.create(
        registration=registration, triggered_at=t["triggeredAt"], operator=operator, operator_email=getattr(operator, "email", str(operator)),
        pending_before=t["pendingBefore"], pending_cancelled=t["cancelled"], post_trigger_attempt_rejected=rejected, rejection_code=code,
        broker_session=t["brokerSessions"] > 0, passed=rejected, notes=(notes + ("\n" if notes else "") + "; ".join(t["errors"]))[:2000],
    )
    audit("fno.killswitch.drill", user=operator, request=request, target=registration.algo_id if registration else "GLOBAL", data={"drillId": drill.pk, "passed": drill.passed})
    if reset_after:
        reset(registration=registration, user=operator, note=f"Re-armed after drill #{drill.pk}", request=request)
    return drill

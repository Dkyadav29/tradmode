"""Order gateway (BRD §4 steps 5-7, §9). The only code path that may hand an order to a broker.

Checks, in order, on every release: kill switch (V01) -> Algo ID active (V09) -> hosting (S13)
-> static-IP / daily 2FA session (V10) -> lot size vs contract master read now (V06) -> OPS slot
in the rolling 9/s window (V02). Then the Algo ID tag is attached and the order goes out exactly
once; a broker rejection is logged with its reason and is never retried here.
"""

from __future__ import annotations

from datetime import datetime

from django.utils import timezone

from apps.brokers.adapters import BrokerError, SessionExpired, adapter_for
from apps.brokers.models import BrokerConnection
from apps.marketdata.calendar import IST

from . import audit as xaudit
from . import contracts, killswitch
from .models import AlgoRegistration, ExecutionRecord
from .ops import LIMITER, OpsLimiter
from .vetoes import Rejected, S13_HOSTING, V02_OPS_CAP, V09_ALGO_ID, V10_SESSION


class OrderGateway:
    def __init__(self, registration: AlgoRegistration, *, limiter: OpsLimiter = LIMITER):
        self.reg = registration
        self.limiter = limiter

    # ---- individual checks --------------------------------------------------------------
    def check_kill_switch(self) -> None:
        killswitch.assert_armed(self.reg)

    def check_algo(self) -> None:
        if not self.reg.algo_id or self.reg.status != AlgoRegistration.Status.ACTIVE:
            raise Rejected(V09_ALGO_ID, f"Algo ID {self.reg.algo_id or '(missing)'} is {self.reg.status}")
        if self.reg.hosting == AlgoRegistration.Hosting.INDEPENDENT:
            raise Rejected(S13_HOSTING, "Registration is hosted on an independent VPS; live orders need a broker-hosted or broker-integrated environment")

    def check_session(self, now: datetime | None = None) -> None:
        now = now or timezone.now()
        conn: BrokerConnection = self.reg.connection
        if not self.reg.static_ip or not self.reg.ip_whitelisted_at:
            raise Rejected(V10_SESSION, "Static IP is not provisioned / whitelisted for this Algo ID")
        if conn.status != BrokerConnection.Status.CONNECTED:
            raise Rejected(V10_SESSION, f"Broker session is {conn.status}; log in again (OAuth + 2FA)")
        if not conn.connected_at or conn.connected_at.astimezone(IST).date() != now.astimezone(IST).date():
            raise Rejected(V10_SESSION, "2FA session has expired (sessions expire daily); log in again")

    def check_ops(self, consume: bool = False) -> int:
        seg = self.reg.segment
        if consume:
            ok, n = self.limiter.try_acquire(seg)
        else:
            n = self.limiter.count(seg)
            ok = n < self.limiter.cap
        if not ok:
            raise Rejected(V02_OPS_CAP, f"{n} orders already in the rolling window on {seg}; cap is {self.limiter.cap}/s", {"inWindow": n, "cap": self.limiter.cap})
        return n

    # ---- step 5 --------------------------------------------------------------------------
    def preflight(self, now: datetime | None = None) -> dict:
        """BRD step 5: rolling OPS < 9, kill switch not triggered, Algo ID active, session valid. No slot is consumed."""
        self.check_kill_switch()
        in_window = self.check_ops(consume=False)
        self.check_algo()
        self.check_session(now)
        return {"opsInWindow": in_window, "opsCap": self.limiter.cap, "algoId": self.reg.algo_id, "segment": self.reg.segment}

    # ---- step 6 + 7 ----------------------------------------------------------------------
    def release(self, order: dict, *, order_ref: str, adapter=None, now: datetime | None = None, context: dict | None = None) -> dict:
        now = now or timezone.now()
        ctx = context or {}
        self.check_kill_switch()
        self.check_algo()
        self.check_session(now)
        c = contracts.verify_order_lot(order)               # lot read from the master now, not from config
        self.check_ops(consume=True)                        # the slot is taken only once every veto has passed
        out = {**order, "exchange": c.exchange, "product": order.get("product") or "NRML", "tag": self.reg.tag, "algo_id": self.reg.algo_id, "validity": "DAY"}
        xaudit.record(ExecutionRecord.Stage.RELEASED, order_ref, registration=self.reg, symbol=c.symbol, order=out, ts=now, **ctx)
        adapter = adapter or adapter_for(self.reg.connection)
        try:
            r = adapter.place_order(out)
        except SessionExpired as e:
            conn = self.reg.connection
            conn.status = BrokerConnection.Status.EXPIRED
            conn.save(update_fields=["status"])
            xaudit.record(ExecutionRecord.Stage.REJECTED, order_ref, registration=self.reg, symbol=c.symbol, order=out, reason=str(e)[:400], **ctx)
            return {"status": "REJECTED", "reason": str(e), "order": out}
        except BrokerError as e:
            xaudit.record(ExecutionRecord.Stage.REJECTED, order_ref, registration=self.reg, symbol=c.symbol, order=out, reason=str(e)[:400], **ctx)
            return {"status": "REJECTED", "reason": str(e), "order": out}
        ack = {"brokerOrderId": str(r.get("brokerOrderId", "")), "status": r.get("status", "SUBMITTED"), "raw": r.get("raw") if isinstance(r.get("raw"), (dict, list)) else {"raw": r.get("raw")}}
        xaudit.record(ExecutionRecord.Stage.ACK, order_ref, registration=self.reg, symbol=c.symbol, order=out, broker_ack=ack, **ctx)
        return {"status": "ACK", "ack": ack, "order": out}

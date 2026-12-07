"""Immutable, hash-chained execution records (BRD §1.4).

Each record's hash covers its own content plus the previous record's hash, so an edited or
deleted row breaks the chain and `verify_chain` reports where. Rows cannot be updated or
deleted through the ORM (see models.Immutable).
"""

from __future__ import annotations

import hashlib
import json
import threading
import uuid

from django.db import transaction

from .models import ExecutionRecord

_LOCK = threading.Lock()


def new_order_ref() -> str:
    return f"fo_{uuid.uuid4().hex[:20]}"


def feature_hash(features: dict | None) -> str:
    if not features:
        return ""
    return hashlib.sha256(json.dumps(features, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def record(stage: str, order_ref: str, *, registration=None, **fields) -> ExecutionRecord:
    with _LOCK, transaction.atomic():
        last = ExecutionRecord.objects.order_by("-id").only("hash").first()
        rec = ExecutionRecord(stage=stage, order_ref=order_ref, registration=registration, algo_id=registration.algo_id if registration else "", prev_hash=last.hash if last else "")
        for k, v in fields.items():
            setattr(rec, k, v)
        rec.hash = rec.compute_hash()
        rec.save()
        return rec


def verify_chain(limit: int | None = None) -> dict:
    """Recompute every hash in insertion order; report the first break."""
    qs = ExecutionRecord.objects.order_by("id")
    if limit:
        qs = qs[:limit]
    prev, checked = "", 0
    for rec in qs.iterator():
        if rec.prev_hash != prev or rec.compute_hash() != rec.hash:
            return {"ok": False, "checked": checked, "brokenAt": rec.pk, "orderRef": rec.order_ref}
        prev, checked = rec.hash, checked + 1
    return {"ok": True, "checked": checked, "brokenAt": None}


def serialize(rec: ExecutionRecord) -> dict:
    return {
        "id": rec.pk, "ts": rec.ts.isoformat(), "orderRef": rec.order_ref, "stage": rec.stage, "algoId": rec.algo_id, "modelVersion": rec.model_version,
        "rolloutStage": rec.rollout_stage, "phase": rec.phase, "signalTs": rec.signal_ts.isoformat() if rec.signal_ts else None, "featureHash": rec.feature_hash,
        "symbol": rec.symbol, "order": rec.order, "vetoCode": rec.veto_code, "reason": rec.reason, "brokerAck": rec.broker_ack, "fillPrice": rec.fill_price,
        "filledQty": rec.filled_qty, "data": rec.data, "prevHash": rec.prev_hash, "hash": rec.hash,
    }

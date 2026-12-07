"""Record AI forecasts and score them against actual NSE prices.

Forecasts come from the existing model code (src/lib/models.ts) via the daily picks run
(scripts/daily-picks) — this module never re-implements a model. It only stores what the
models said and, later, what actually happened.
"""

from __future__ import annotations

import json
import logging
import os
from collections import defaultdict
from datetime import date

from django.db import models as dj_models
from django.db import transaction
from django.utils import timezone

from apps.core.audit import audit
from apps.marketdata.adjustments import dividends_between, split_factor
from apps.marketdata.models import DailyBar, Instrument
from apps.trading.charges import compute_charges, default_charge_config
from apps.trading.slippage import BASE_SLIP, slippage_from_bars

from .models import Prediction, PredictionEvaluation, PredictionRun

log = logging.getLogger("trdomode.aimonitor")
TRACKED_MODELS = [m.value for m in Prediction.Model]
STOP_ATR = 2.0
TARGET_ATR = 3.0
NOTIONAL = 100_000.0     # reference order size for charges and impact


def round_trip_charges(market: str = "IN", ref_price: float = 1000.0) -> float:
    """Delivery (CNC) buy + sell charges on the reference notional, as a fraction of notional. Every tracked horizon
    (5/10/20 sessions) is a multi-day hold, so the delivery schedule applies."""
    cfg = default_charge_config(market)
    qty = max(1, round(NOTIONAL / ref_price))
    b = compute_charges(cfg, "BUY", "CNC", qty, ref_price)
    s = compute_charges(cfg, "SELL", "CNC", qty, ref_price)
    return (b["total"] + s["total"]) / (qty * ref_price)


def slippage_estimate(hist: list[tuple]) -> float:
    """One-way slippage from the 20 sessions before the forecast (apps.trading.slippage has the formula)."""
    return slippage_from_bars(hist, NOTIONAL)


def record_picks(picks: dict, market: str = "IN", source: str = "daily-picks") -> PredictionRun:
    """Store every model forecast in a picks.json payload. Existing (as_of, symbol, model, horizon)
    rows are kept as they are — a prediction, once made, is never overwritten."""
    as_of = date.fromisoformat(picks["asOf"])
    rows = picks.get("rows") or []
    existing = set(Prediction.objects.filter(market=market, as_of=as_of).values_list("symbol", "model", "horizon"))
    new: list[Prediction] = []
    skipped = 0
    for r in rows:
        if r.get("stale"):
            continue  # no fresh bar for this stock on as_of: entry price would be wrong
        close = r.get("close")
        setup = r.get("setup") or {}
        atr = setup.get("atr")
        if not close or not atr or atr <= 0:
            continue
        for model, m in (r.get("models") or {}).items():
            if model not in TRACKED_MODELS:
                continue
            for h_key, f in (m.get("horizons") or {}).items():
                h = int(h_key)
                if h not in Prediction.HORIZONS:
                    continue
                if (r["symbol"], model, h) in existing:
                    skipped += 1
                    continue
                up = f["dir"] == "UP"
                new.append(Prediction(
                    market=market, as_of=as_of, symbol=r["symbol"], model=model, horizon=h, direction=f["dir"],
                    prob_up=f["probUp"], median=f.get("median"), p10=f["p10"], p90=f["p90"], entry_price=close,
                    stop_loss=round(close - STOP_ATR * atr if up else close + STOP_ATR * atr, 4),
                    target=round(close + TARGET_ATR * atr if up else close - TARGET_ATR * atr, 4),
                ))
    with transaction.atomic():
        run = PredictionRun(market=market, as_of=as_of, source=source, stocks=len(rows), created=len(new), skipped=skipped,
                            meta={"generated": picks.get("generated"), "window": picks.get("window")})
        run.save()
        for p in new:
            p.run = run
        Prediction.objects.bulk_create(new, batch_size=1000)
    audit("aimonitor.record", target=f"{market} {as_of}", data={"run": run.pk, "created": len(new), "skipped": skipped})
    log.info("recorded %s predictions for %s %s (%s already existed)", len(new), market, as_of, skipped)
    return run


def _score(p: Prediction, bars: list[tuple], factor: float = 1.0, dividends: float = 0.0, charges: float | None = None, slip: float | None = None) -> PredictionEvaluation:
    """bars: the first `horizon` completed sessions after as_of, as (date, high, low, close).

    `factor` brings the stored entry, stop and target into the terms of the bars (splits, bonuses, demergers between
    as_of and the exit); `dividends` is cash paid inside the horizon, added to the exit price so the return is a total
    return; `charges` and `slip` make net_signed_return a cost-adjusted figure. Direction accuracy stays gross."""
    up = p.direction == Prediction.Direction.UP
    entry, stop, target = p.entry_price * factor, p.stop_loss * factor, p.target * factor
    first_hit = PredictionEvaluation.FirstHit.NONE
    stop_hit = target_hit = False
    best = worst = 0.0
    for _, hi, lo, _ in bars:
        fav = (hi / entry - 1) if up else (1 - lo / entry)
        adv = (lo / entry - 1) if up else (1 - hi / entry)
        best, worst = max(best, fav), min(worst, adv)
        s = lo <= stop if up else hi >= stop
        t = hi >= target if up else lo <= target
        stop_hit |= s
        target_hit |= t
        if first_hit == PredictionEvaluation.FirstHit.NONE:
            # both levels inside one daily bar: order unknown, so count the stop first (conservative)
            if s:
                first_hit = PredictionEvaluation.FirstHit.STOP
            elif t:
                first_hit = PredictionEvaluation.FirstHit.TARGET
    exit_date, _, _, exit_price = bars[-1]
    ret = (exit_price + dividends) / entry - 1
    signed = ret if up else -ret
    net = None
    if charges is not None or slip is not None:
        net = signed - (charges or 0.0) - 2 * (slip or 0.0)
    return PredictionEvaluation(
        prediction=p, exit_date=exit_date, exit_price=exit_price, actual_return=ret, signed_return=signed,
        correct=signed > 0, stop_hit=stop_hit, target_hit=target_hit, first_hit=first_hit,
        max_favorable=best, max_adverse=worst, inside_range=p.p10 <= ret <= p.p90,
        adjust_factor=factor, dividends=dividends, charges=charges, slippage=slip, net_signed_return=net,
    )


def evaluate_pending(market: str | None = None, today: date | None = None, as_of: date | None = None) -> dict:
    """Score every prediction whose horizon has fully passed, using completed (non-provisional) bars only.
    Split-aware (stored levels are re-based across any split, bonus or manual adjustment inside the horizon),
    dividend-aware (total return) and cost-aware (net_signed_return after delivery charges and slippage)."""
    qs = Prediction.objects.filter(evaluation__isnull=True)
    if market:
        qs = qs.filter(market=market)
    if today:
        qs = qs.filter(as_of__lt=today)
    if as_of:
        qs = qs.filter(as_of=as_of)
    pending = list(qs.order_by("symbol", "as_of"))
    by_symbol: dict[tuple, list[Prediction]] = defaultdict(list)
    for p in pending:
        by_symbol[(p.market, p.symbol)].append(p)
    done: list[PredictionEvaluation] = []
    charges_by_market: dict[str, float] = {}
    for (mkt, sym), preds in by_symbol.items():
        inst = Instrument.objects.filter(market=mkt, symbol=sym).first()
        if inst is None:
            continue
        if mkt not in charges_by_market:
            charges_by_market[mkt] = round_trip_charges(mkt)
        start = min(p.as_of for p in preds)
        bars = list(DailyBar.objects.filter(instrument=inst, date__gt=start, provisional=False).order_by("date").values_list("date", "high", "low", "close"))
        slip_cache: dict[date, float] = {}
        for p in preds:
            after = [b for b in bars if b[0] > p.as_of]
            if len(after) < p.horizon:
                continue
            window = after[: p.horizon]
            exit_date = window[-1][0]
            if p.as_of not in slip_cache:
                hist = list(DailyBar.objects.filter(instrument=inst, date__lte=p.as_of, provisional=False).order_by("-date").values_list("high", "low", "close", "volume")[:20])
                slip_cache[p.as_of] = slippage_estimate(hist)
            last_bar = bars[-1][0]
            done.append(_score(p, window, factor=split_factor(inst, p.as_of, exit_date, last_bar), dividends=dividends_between(inst, p.as_of, exit_date, last_bar),
                               charges=charges_by_market[mkt], slip=slip_cache[p.as_of]))
    with transaction.atomic():
        PredictionEvaluation.objects.bulk_create(done, batch_size=1000, ignore_conflicts=True)
    result = {"pending": len(pending), "evaluated": len(done), "stillPending": len(pending) - len(done)}
    if done:
        audit("aimonitor.evaluate", target=market or "all", data=result)
    log.info("prediction evaluation: %s", result)
    return result


def rescore(as_of: date, market: str = "IN", reason: str = "", backup_dir: str = os.path.join("..", "reports", "autopilot")) -> dict:
    """Replace the evaluations of one forecast date after a scoring defect (for example split-blind scoring).

    This is the single sanctioned exception to the append-only rule for PredictionEvaluation, and it keeps the audit
    trail intact: every superseded row is written to a JSON backup first, the deletion is recorded in the audit log
    with the reason, and the predictions themselves are never touched. Returns before/after per-model summaries."""
    qs = PredictionEvaluation.objects.filter(prediction__market=market, prediction__as_of=as_of).select_related("prediction")
    old = list(qs)
    if not old:
        return {"asOf": as_of.isoformat(), "superseded": 0, "before": {}, "after": {}}

    def summarise(evs) -> dict:
        by: dict[tuple, dict] = defaultdict(lambda: {"n": 0, "correct": 0, "stopHit": 0, "inside": 0, "sumSigned": 0.0, "sumNet": 0.0, "netN": 0})
        for e in evs:
            k = (e.prediction.model, e.prediction.horizon)
            b = by[k]
            b["n"] += 1
            b["correct"] += bool(e.correct)
            b["stopHit"] += bool(e.stop_hit)
            b["inside"] += bool(e.inside_range)
            b["sumSigned"] += e.signed_return
            if e.net_signed_return is not None:
                b["sumNet"] += e.net_signed_return
                b["netN"] += 1
        return {f"{m}|{h}": {"n": v["n"], "directionRight": v["correct"] / v["n"], "stopHit": v["stopHit"] / v["n"], "insideRange": v["inside"] / v["n"],
                             "avgSignedReturn": v["sumSigned"] / v["n"], "avgNetSignedReturn": (v["sumNet"] / v["netN"]) if v["netN"] else None}
                for (m, h), v in sorted(by.items())}

    before = summarise(old)
    os.makedirs(backup_dir, exist_ok=True)
    path = os.path.join(backup_dir, f"rescore-backup-{as_of.isoformat()}-{timezone.now():%Y%m%d-%H%M%S}.json")
    fields = [f.name for f in PredictionEvaluation._meta.fields if f.name != "prediction"]
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"asOf": as_of.isoformat(), "market": market, "reason": reason, "rows": [
            {"prediction": e.prediction_id, "symbol": e.prediction.symbol, "model": e.prediction.model, "horizon": e.prediction.horizon,
             **{f: getattr(e, f) for f in fields}} for e in old]}, fh, indent=1, default=str)
    with transaction.atomic():
        deleted = dj_models.QuerySet.delete(qs)[0]  # bypass the append-only guard, deliberately and once
        audit("aimonitor.rescore", target=f"{market} {as_of}", data={"superseded": deleted, "reason": reason, "backup": path})
    result = evaluate_pending(market, as_of=as_of)
    after = summarise(PredictionEvaluation.objects.filter(prediction__market=market, prediction__as_of=as_of).select_related("prediction"))
    log.info("rescored %s %s: %s superseded, %s re-evaluated (%s)", market, as_of, deleted, result["evaluated"], reason)
    return {"asOf": as_of.isoformat(), "superseded": deleted, "reEvaluated": result["evaluated"], "backup": path, "before": before, "after": after}

"""Self-learning memory for the next-session BUY plans.

The loop, run every evening by `manage.py learn_and_predict` (and by the nightly script):

  1. verify   every plan published for a session that has since closed is checked against the session's prices
              (1-minute bars when available, else the daily bar): filled or not, stop or target first, net after charges,
              how far above the target it went, the worst point, and the data-only reasons of apps.quant.live_tracker.
              The result is written once into PlanLesson. Nothing is ever deleted: the memory only grows.
  2. learn    the whole memory (PlanLesson, plus the older scored SessionForecast BUY plans from before the memory
              existed, so nothing already known is forgotten) is summarised per stock, per tier and overall:
              fill rate, target-first rate, stop rate, win rate with a 95% Wilson interval, average net, and how much of
              the planned reward the realised best point actually reached.
  3. predict  the model's forecast for the next session is adjusted by rules that act only when the record is big
              enough to mean something (MIN_STOCK_N filled plans per stock; MIN_GLOBAL_N overall or per tier, spread over at
              least MIN_SESSIONS sessions, because one day's plans rise and fall together):
                * a stock whose past plans lost even at the top of their confidence interval is demoted BUY -> WAIT;
                * the take-profit is trimmed toward what past plans actually reached when the median realised best
                  point was well short of the planned reward;
                * the stop is widened when stops were hit far more often than the model's 10% design, or tightened
                  when the realised worst points stayed well inside it;
                * the entry limit is raised toward the typical opening gap when too many plans never filled.
              Every change is written next to the plan as a sentence with its numbers, so the Excel shows what the memory
              changed and why. With too little history the model's levels pass through unchanged and the note says so.

Honest limits: next-session returns are mostly noise and a few weeks of lessons cannot prove an edge. The rules here
can only correct systematic biases that the record shows clearly; the measured record (forecast.summary and this memory)
stays the only accuracy figure to quote.
"""
from __future__ import annotations

import csv
import io
import re
import statistics
import threading
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from datetime import timezone as dt_tz
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.db import close_old_connections
from django.utils import timezone

from apps.marketdata.calendar import is_trading_day, next_trading_day, spec, today_local
from apps.marketdata.models import Instrument
from apps.quant import live_tracker as LT
from apps.quant.data import last_completed_session
from apps.quant.decision import tick_round
from apps.quant.forecast import plan_costs
from apps.quant.metrics import wilson
from apps.quant.models import ForecastRun, PlanLesson, SessionForecast

MIN_STOCK_N = 8          # filled plans on one stock before a per-stock rule may act
MIN_GLOBAL_N = 20        # filled plans overall (or per tier) before a level rule may act
MIN_SESSIONS = 3         # ...spread over at least this many sessions (one day's plans move together)
TARGET_SCALE_FLOOR = 0.5  # never trim the take-profit below half the model's reward
TARGET_TRIM_BELOW = 0.8   # trim when the median realised best point is under 80% of the planned reward
STOP_WIDEN_ABOVE = 0.30   # widen when the stop-first share (CI lower bound) exceeds 30% (the model designs for 10%)
STOP_TIGHTEN_BELOW = 0.6  # tighten when the 90th percentile of worst points is under 60% of the planned risk
STOP_SCALE = (0.6, 1.3)
NOT_FILLED_ABOVE = 0.30   # raise the entry when the not-filled share (CI lower bound) exceeds 30%
ENTRY_CAP = 0.005         # ...but never more than 0.5% above the previous close


class NoForecast(Exception):
    pass


def default_out_dir() -> Path:
    return Path(settings.BASE_DIR).parent / "reports" / "tomorrow"


def q(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    k = min(len(s) - 1, max(0, int(round(p * (len(s) - 1)))))
    return s[k]


# --------------------------------------------------------------------------- 2. the memory
def _blank() -> dict:
    return {"plans": 0, "filled": 0, "wins": 0, "targetFirst": 0, "stopFirst": 0, "closed": 0, "notFilled": 0, "netSum": 0.0,
            "mfeRatios": [], "maeRatios": [], "openGaps": [], "aboveTarget": [], "sessions": set()}


def _add(g: dict, p: dict) -> None:
    g["plans"] += 1
    g["sessions"].add(p["session"])
    if p["openGap"] is not None:
        g["openGaps"].append(p["openGap"])
    if not p["filled"]:
        g["notFilled"] += 1
        return
    g["filled"] += 1
    if (p["net"] or 0) > 0:
        g["wins"] += 1
    g[{"TARGET": "targetFirst", "STOP": "stopFirst"}.get(p["status"], "closed")] += 1
    g["netSum"] += p["net"] or 0.0
    reward, risk = p["target"] / p["fill"] - 1, 1 - p["stop"] / p["fill"]
    if reward > 0 and p["best"] is not None:
        g["mfeRatios"].append(max(0.0, p["best"]) / reward)
    if risk > 0 and p["worst"] is not None:
        g["maeRatios"].append(max(0.0, -p["worst"]) / risk)
    if p["status"] == "TARGET" and p["aboveTarget"] is not None:
        g["aboveTarget"].append(p["aboveTarget"])


def _finish(g: dict) -> dict:
    f = g["filled"]
    lo, hi = wilson(g["wins"], f) if f else (None, None)
    nf_lo, _ = wilson(g["notFilled"], g["plans"]) if g["plans"] else (None, None)
    st_lo, _ = wilson(g["stopFirst"], f) if f else (None, None)
    return {
        **{k: v for k, v in g.items() if k not in ("mfeRatios", "maeRatios", "openGaps", "aboveTarget", "sessions")},
        "sessions": len(g["sessions"]), "winRate": g["wins"] / f if f else None, "winCI": [lo, hi], "avgNet": g["netSum"] / f if f else None,
        "targetFirstRate": g["targetFirst"] / f if f else None, "stopFirstRate": g["stopFirst"] / f if f else None, "stopFirstCILow": st_lo,
        "notFilledRate": g["notFilled"] / g["plans"] if g["plans"] else None, "notFilledCILow": nf_lo,
        "mfeRatioMedian": statistics.median(g["mfeRatios"]) if g["mfeRatios"] else None,
        "maeRatioP90": q(g["maeRatios"], 0.9), "openGapMedian": statistics.median(g["openGaps"]) if g["openGaps"] else None,
        "aboveTargetMedian": statistics.median(g["aboveTarget"]) if g["aboveTarget"] else None,
    }


def _from_lesson(l: PlanLesson) -> dict:
    return {"symbol": l.symbol, "session": l.session, "tier": l.tier, "status": l.status, "filled": l.status in ("TARGET", "STOP", "OPEN"),
            "fill": l.fill_px, "net": l.net_return, "best": l.best, "worst": l.worst, "aboveTarget": l.above_target, "openGap": l.open_gap,
            "entry": l.entry, "stop": l.stop, "target": l.target, "source": "lesson"}


def _from_forecast(f: SessionForecast) -> dict:
    """A scored BUY plan from before the memory existed, read the way the scorer saw it (daily bar)."""
    factor = float(((f.payload or {}).get("resolution") or {}).get("adjustFactor") or 1.0)
    entry, stop, target, prev = f.entry * factor, f.stop * factor, f.target * factor, f.close * factor
    o, h, l = f.actual_open, f.actual_high, f.actual_low
    if o is None or h is None or l is None:
        return {"symbol": f.symbol, "session": f.next_session, "tier": f.tier, "status": "NO_TRADES", "filled": False, "fill": None, "net": None, "best": None,
                "worst": None, "aboveTarget": None, "openGap": None, "entry": entry, "stop": stop, "target": target, "source": "scored forecast"}
    filled = bool(f.plan_filled)
    fill = (o if o <= entry else entry) if filled else None
    status = {"target": "TARGET", "stop": "STOP", "close": "OPEN"}.get(f.plan_exit_reason or "", "NOT_FILLED") if filled else "NOT_FILLED"
    return {"symbol": f.symbol, "session": f.next_session, "tier": f.tier, "status": status, "filled": filled, "fill": fill, "net": f.plan_net_return,
            "best": (h / fill - 1) if fill else None, "worst": (l / fill - 1) if fill else None,
            "aboveTarget": (h / target - 1) if (filled and status == "TARGET") else None, "openGap": (o / prev - 1) if prev else None,
            "entry": entry, "stop": stop, "target": target, "source": "scored forecast"}


def memory(market: str, before: date | None = None) -> dict:
    """Everything the system remembers about its BUY plans up to (excluding) `before`: per stock, per tier, overall."""
    plans: dict[tuple[str, date], dict] = {}
    qs = PlanLesson.objects.filter(market=market, verified_at__isnull=False, call="BUY").exclude(status__in=["", "NO_TRADES", "NO_QUOTE"])
    if before:
        qs = qs.filter(session__lt=before)
    for l in qs.iterator(chunk_size=2000):
        plans[(l.symbol, l.session)] = _from_lesson(l)
    fq = SessionForecast.objects.filter(market=market, call="BUY", resolved_at__isnull=False, actual_close__isnull=False)
    if before:
        fq = fq.filter(next_session__lt=before)
    for f in fq.iterator(chunk_size=2000):
        plans.setdefault((f.symbol, f.next_session), _from_forecast(f))
    by_stock, by_tier, overall = defaultdict(_blank), defaultdict(_blank), _blank()
    for p in plans.values():
        _add(by_stock[p["symbol"]], p)
        _add(by_tier[p["tier"] or "?"], p)
        _add(overall, p)
    return {
        "before": before.isoformat() if before else None, "plans": len(plans),
        "lessons": sum(1 for p in plans.values() if p["source"] == "lesson"), "inherited": sum(1 for p in plans.values() if p["source"] != "lesson"),
        "overall": _finish(overall), "byTier": {k: _finish(v) for k, v in by_tier.items()}, "byStock": {k: _finish(v) for k, v in by_stock.items()},
    }


# --------------------------------------------------------------------------- 3. the rules
def adjust(plan: dict, mem: dict) -> dict:
    """Apply the memory to one model plan. Returns the plan with call/entry/stop/target possibly changed and `notes`."""
    sym, tier, tick = plan["symbol"], plan.get("tier") or "?", plan.get("tick") or 0.05
    prev, entry, stop, target = plan["prevClose"], plan["entry"], plan["stop"], plan["target"]
    notes: list[str] = []
    call = plan["call"]
    st = mem["byStock"].get(sym)
    if call == "BUY" and st and st["filled"] >= MIN_STOCK_N and st["winCI"][1] is not None and st["winCI"][1] < 0.5:
        call = "WAIT"
        notes.append(f"Demoted to WAIT: {st['wins']} of {st['filled']} past plans on {sym} made money (95% CI at most {st['winCI'][1]:.0%}), "
                     f"average net {st['avgNet']:+.2%}; the system waits until this record improves.")
    # level rules: the stock's own record when big enough, else the tier's, else the overall record
    def ready(grp, n):
        return grp is not None and grp["filled"] >= n and grp["sessions"] >= MIN_SESSIONS

    g, basis = None, ""
    if ready(st, MIN_STOCK_N):
        g, basis = st, f"{st['filled']} past filled plans on {sym} over {st['sessions']} sessions"
    elif ready(mem["byTier"].get(tier), MIN_GLOBAL_N):
        t = mem["byTier"][tier]
        g, basis = t, f"{t['filled']} past filled {tier} plans over {t['sessions']} sessions"
    elif ready(mem["overall"], MIN_GLOBAL_N):
        ov = mem["overall"]
        g, basis = ov, f"{ov['filled']} past filled plans over {ov['sessions']} sessions"
    if g:
        r = g["mfeRatioMedian"]
        if r is not None and r < TARGET_TRIM_BELOW and target > entry:
            scale = max(TARGET_SCALE_FLOOR, r)
            new_t = tick_round(entry + (target - entry) * scale, tick, "up")
            if new_t > entry and new_t < target:
                notes.append(f"Take-profit trimmed from {target} to {new_t}: in {basis} the best point reached a median {r:.0%} of the planned reward.")
                target = new_t
        if g["stopFirstCILow"] is not None and g["stopFirstCILow"] > STOP_WIDEN_ABOVE and stop < entry:
            new_s = tick_round(entry - (entry - stop) * STOP_SCALE[1], tick, "down")
            notes.append(f"Stop widened from {stop} to {new_s}: the stop was hit first in {g['stopFirst']} of {g['filled']} plans ({basis}); the model designs for 10%.")
            stop = new_s
        elif g["maeRatioP90"] is not None and g["maeRatioP90"] < STOP_TIGHTEN_BELOW and g["filled"] >= MIN_GLOBAL_N and stop < entry:
            new_s = tick_round(entry - (entry - stop) * max(STOP_SCALE[0], g["maeRatioP90"] + 0.1), tick, "down")
            if new_s > stop:
                notes.append(f"Stop tightened from {stop} to {new_s}: in {basis} nine out of ten worst points stayed within {g['maeRatioP90']:.0%} of the planned risk.")
                stop = new_s
        if g["notFilledCILow"] is not None and g["notFilledCILow"] > NOT_FILLED_ABOVE and g["openGapMedian"] is not None and g["openGapMedian"] > 0:
            new_e = tick_round(min(prev * (1 + g["openGapMedian"]), prev * (1 + ENTRY_CAP)), tick, "down")
            if new_e > entry:
                notes.append(f"Entry raised from {entry} to {new_e}: {g['notFilled']} of {g['plans']} plans never filled ({basis}); the typical open was {g['openGapMedian']:+.2%} above the previous close.")
                entry = new_e
                if target <= entry:
                    target = tick_round(entry * 1.005, tick, "up")
    else:
        notes.append(f"Model levels kept: the memory holds {mem['overall']['filled']} filled plans over {mem['overall']['sessions']} session(s) ({mem['plans']} plans); "
                     f"level rules act from {MIN_GLOBAL_N} filled plans spread over {MIN_SESSIONS} sessions, or {MIN_STOCK_N} filled plans on one stock.")
    if stop >= entry:
        stop = tick_round(entry * 0.99, tick, "down")
    return {**plan, "call": call, "entry": entry, "stop": stop, "target": target, "modelEntry": plan["entry"], "modelStop": plan["stop"], "modelTarget": plan["target"],
            "notes": notes, "lessonsUsed": mem["plans"], "stockRecord": st}


# --------------------------------------------------------------------------- 3b. publish the plan
def plan_session(market: str, as_of: date | None = None) -> tuple[date, date]:
    as_of = as_of or last_completed_session(market)
    return as_of, next_trading_day(as_of + timedelta(days=1), market)


def predict(market: str, session: date | None = None, forecast_if_missing: bool = False, log=None) -> dict:
    """Publish the plan for `session` (default: the next session) from the stored forecast, adjusted by the memory
    built from everything verified before that session. Existing lessons for the session are never overwritten."""
    log = log or (lambda s: None)
    if session:
        fq = SessionForecast.objects.filter(market=market, next_session=session)
        if not fq.exists():
            raise NoForecast(f"No forecast is stored for {session}.")
        as_of = fq.order_by("-as_of").first().as_of
    else:
        as_of, session = plan_session(market)
        fq = SessionForecast.objects.filter(market=market, next_session=session)
        if not fq.exists() and forecast_if_missing:
            from apps.quant import forecast as FC
            log(f"No forecast for {session} yet; running forecast_next_session (universe all) from the {as_of} close...")
            FC.resolve_pending(market)
            run = FC.start(market, "all", background=False)
            if run.status != "DONE":
                raise NoForecast(f"Forecast run failed: {run.log[-400:]}")
            fq = SessionForecast.objects.filter(market=market, next_session=session)
        if not fq.exists():
            raise NoForecast(f"No forecast is stored for {session} (made from the {as_of} close). The nightly run makes it after the EOD ingest; "
                             f"or run: python manage.py forecast_next_session --market {market} --universe all")
    if ForecastRun.objects.filter(market=market, status=ForecastRun.Status.RUNNING).exists():
        log(f"Note: a forecast run is still in progress ({fq.count()} stocks forecast for {session} so far); BUY calls it has not reached yet "
            "are added to this plan the next time learn_and_predict runs. Plans already published are kept as they are.")
    mem = memory(market, before=session)
    buys = list(fq.filter(call="BUY").order_by("-prob_up", "symbol"))
    insts = {i.symbol: i for i in Instrument.objects.filter(symbol__in=[b.symbol for b in buys])}
    created, kept, rows = 0, 0, []
    for f in buys:
        inst = insts.get(f.symbol)
        plan = {"symbol": f.symbol, "name": inst.name if inst else "", "sector": inst.sector if inst else "", "call": "BUY", "tier": f.tier, "probUp": f.prob_up,
                "prevClose": f.close, "entry": f.entry, "stop": f.stop, "target": f.target, "tick": float(inst.tick_size) if inst else 0.05,
                "expectedOpen": f.expected_open, "expectedClose": round(f.close * (1 + (f.median or 0)), 2), "p10": f.p10, "p90": f.p90,
                "basis": ((f.payload or {}).get("verdict") or {}).get("tierBasis", ""), "evalHitRate": f.eval_hit_rate, "evalSessions": f.eval_sessions}
        adj = adjust(plan, mem)
        lesson, is_new = PlanLesson.objects.get_or_create(
            market=market, symbol=f.symbol, session=session,
            defaults={"as_of": as_of, "forecast": f, "call": adj["call"], "model_call": "BUY", "tier": f.tier, "prob_up": f.prob_up, "prev_close": f.close,
                      "entry": adj["entry"], "stop": adj["stop"], "target": adj["target"], "model_entry": f.entry, "model_stop": f.stop, "model_target": f.target,
                      "adjustments": adj["notes"], "lessons_used": mem["plans"]})
        if is_new:
            created += 1
        else:
            kept += 1
            adj.update(call=lesson.call, entry=lesson.entry, stop=lesson.stop, target=lesson.target, notes=lesson.adjustments, lessonsUsed=lesson.lessons_used)
        rows.append({**adj, "lessonId": lesson.pk, "isNew": is_new})
    log(f"Plan for {session} (from the {as_of} close): {len(rows)} model BUY calls, {sum(1 for r in rows if r['call'] == 'BUY')} kept as BUY, "
        f"{sum(1 for r in rows if r['call'] != 'BUY')} demoted; {created} new lessons stored, {kept} already existed (kept as published). Memory used: {mem['plans']} plans.")
    return {"session": session, "asOf": as_of, "rows": rows, "memory": mem, "created": created, "kept": kept}


# --------------------------------------------------------------------------- 1. self-verification
def verify_pending(market: str, log=None) -> list[dict]:
    """Write the outcome into every published plan whose session has closed. Returns the verified lessons as dicts."""
    log = log or (lambda s: None)
    last = last_completed_session(market)
    pending = PlanLesson.objects.filter(market=market, verified_at__isnull=True, session__lte=last).order_by("session", "symbol")
    by_session: dict[date, list[PlanLesson]] = defaultdict(list)
    for l in pending:
        by_session[l.session].append(l)
    out = []
    costs = plan_costs(market)
    for session, lessons in sorted(by_session.items()):
        symbols = {l.symbol for l in lessons} | set(LT.INDICES)
        insts = {i.symbol: i for i in Instrument.objects.filter(symbol__in=symbols)}
        live, errors = LT.fetch_all([insts[s] for s in sorted(symbols) if s in insts], session, market, historical=True)
        bench = LT.history(insts["NIFTY50"], session - timedelta(days=1)) if "NIFTY50" in insts else {"closes": {}}
        indices = {}
        for ix in LT.INDICES:
            lv = live.get(ix)
            if lv and lv["last"] and lv.get("prevClose"):
                indices[ix] = {"last": lv["last"], "prevClose": lv["prevClose"], "pct": lv["last"] / lv["prevClose"] - 1}
        news = LT.news_for(session, market, {l.symbol for l in lessons})
        sectors: dict[str, dict] = defaultdict(lambda: {"n": 0, "moves": []})
        for l in lessons:
            lv = live.get(l.symbol)
            sec = insts[l.symbol].sector if l.symbol in insts else ""
            sectors[sec]["n"] += 1
            if lv and lv["last"]:
                sectors[sec]["moves"].append((l.symbol, lv["last"] / l.prev_close - 1))
        ctx = {"frac": 1.0, "left": "the session is over", "final": True, "indices": indices, "sectors": sectors, "calls": {}, "errors": errors}
        n_ok = 0
        for l in lessons:
            inst, lv = insts.get(l.symbol), live.get(l.symbol)
            hist = LT.history(inst, l.as_of) if inst else {"closes": {}, "slip": 0.0}
            beta = LT.beta_of(hist["closes"], bench["closes"]) if inst else None
            if lv is None:
                w = {"status": "NO_QUOTE", "error": errors.get(l.symbol, "no data")}
            elif lv["bars"]:
                w = LT.walk_plan(l.entry, l.stop, l.target, lv["bars"])
            elif lv.get("daily"):
                w = LT.walk_daily(l.entry, l.stop, l.target, *lv["daily"], costs, hist["slip"])
            else:
                w = {"status": "NO_TRADES"}
            w.update(entry=l.entry, stop=l.stop, target=l.target, close=l.prev_close, sector=inst.sector if inst else "")
            gross = net = None
            if w["status"] in ("TARGET", "STOP", "OPEN"):
                exit_px = w["exitPx"] if w["status"] != "OPEN" else lv["last"]
                gross, net = LT.plan_returns(w["fillPx"], exit_px, w["status"], costs, hist["slip"])
                w["exitPx"] = exit_px
            f = l.forecast or SimpleNamespace(symbol=l.symbol, p10=-0.02, p90=0.02, prob_up=l.prob_up)
            reasons = LT.explain_plan(f, lv, w, ctx, hist, beta, news.get(l.symbol, []), market)
            _, vol_ratio = LT.volume_sentence(lv.get("volume") if lv else None, hist, 1.0)
            filled = w["status"] in ("TARGET", "STOP", "OPEN")
            if l.call != "BUY":
                reasons = [f"Published as WAIT (demoted by the memory); shown for the record: {' '.join(reasons)}"]
            l.status = w["status"]
            if lv:
                l.open, l.high, l.low, l.close = lv["open"], lv["high"], lv["low"], lv["last"]
                l.day_return = (lv["last"] / l.prev_close - 1) if lv["last"] else None
                l.open_gap = (lv["open"] / l.prev_close - 1) if lv["open"] else None
            l.fill_px, l.exit_px = w.get("fillPx"), LT.num(w.get("exitPx"))
            l.gross_return, l.net_return = gross, net
            l.above_target = (lv["high"] / l.target - 1) if (w["status"] == "TARGET" and lv and lv["high"]) else None
            l.best, l.worst = (w.get("mfe") if filled else None), (w.get("mae") if filled else None)
            l.close_vs_fill = (lv["last"] / w["fillPx"] - 1) if (filled and lv and lv["last"]) else None
            l.features = {"nifty50Pct": indices.get("NIFTY50", {}).get("pct"), "niftyBankPct": indices.get("NIFTYBANK", {}).get("pct"), "beta": beta,
                          "volumeVsNormal": vol_ratio, "newsCount": len(news.get(l.symbol, [])), "fillAtOpen": w.get("atOpen"), "timesKnown": w.get("timesKnown", True),
                          "fillTime": LT.hhmm(w.get("fillTs"), market) if w.get("fillTs") else None, "exitTime": LT.hhmm(w.get("exitTs"), market) if w.get("exitTs") else None,
                          "priceSource": lv.get("source") if lv else None, "targetReachedWithoutUs": (lv["high"] >= l.target) if (w["status"] == "NOT_FILLED" and lv and lv["high"]) else None}
            l.reasons = reasons
            l.verified_at = timezone.now()
            l.save()
            n_ok += 1
            out.append(lesson_dict(l))
        log(f"Verified {n_ok} plan(s) for {session}: " + ", ".join(f"{k} {v}" for k, v in sorted(
            defaultdict(int, {s: sum(1 for l in lessons if l.status == s) for s in {l.status for l in lessons}}).items())))
    return out


def lesson_dict(l: PlanLesson) -> dict:
    return {"session": l.session.isoformat(), "asOf": l.as_of.isoformat(), "symbol": l.symbol, "call": l.call, "modelCall": l.model_call, "source": l.source, "tier": l.tier, "probUp": l.prob_up,
            "prevClose": l.prev_close, "entry": l.entry, "stop": l.stop, "target": l.target, "modelEntry": l.model_entry, "modelStop": l.model_stop, "modelTarget": l.model_target,
            "adjustments": l.adjustments, "lessonsUsed": l.lessons_used, "status": l.status, "open": l.open, "high": l.high, "low": l.low, "close": l.close,
            "fillPx": l.fill_px, "exitPx": l.exit_px, "grossPct": l.gross_return, "netPct": l.net_return, "aboveTargetPct": l.above_target, "bestPct": l.best, "worstPct": l.worst,
            "closeVsFillPct": l.close_vs_fill, "dayPct": l.day_return, "openGapPct": l.open_gap, "features": l.features, "reasons": l.reasons,
            "verifiedAt": l.verified_at.isoformat() if l.verified_at else None}


# --------------------------------------------------------------------------- outputs
def write_excel(path: Path, plan: dict, verified: list[dict], mem: dict) -> str:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    head_fill, head_font, note = PatternFill("solid", fgColor="1F3A5F"), Font(bold=True, color="FFFFFF"), Font(italic=True, color="555555")
    green, red, amber, grey = (PatternFill("solid", fgColor=c) for c in ("DDF1E4", "F9E0E0", "FBF0D9", "EDEDED"))
    status_fill = {"TARGET": green, "STOP": red, "OPEN": amber, "NOT_FILLED": grey, "NO_TRADES": grey, "NO_QUOTE": grey}
    pct = LT.pct

    def sheet(ws, headers, rows, pct_cols, widths, title, wrap_cols=(), fill_col=None):
        r0 = 1
        for line in title:
            ws.cell(row=r0, column=1, value=line).font = note
            r0 += 1
        r0 += 1
        for j, h in enumerate(headers, 1):
            c = ws.cell(row=r0, column=j, value=h)
            c.fill, c.font = head_fill, head_font
            c.alignment = Alignment(wrap_text=True, vertical="center")
        for i, row in enumerate(rows, 1):
            for j, v in enumerate(row, 1):
                c = ws.cell(row=r0 + i, column=j, value=v)
                if headers[j - 1] in pct_cols and isinstance(v, (int, float)):
                    c.number_format = "0.00%"
                if headers[j - 1] in wrap_cols:
                    c.alignment = Alignment(wrap_text=True, vertical="top")
                if fill_col and headers[j - 1] == fill_col:
                    f_ = fill_col_fill(v)
                    if f_:
                        c.fill = f_
        for j, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(j)].width = w
        ws.freeze_panes = ws.cell(row=r0 + 1, column=2)
        if rows:
            ws.auto_filter.ref = f"A{r0}:{get_column_letter(len(headers))}{r0 + len(rows)}"

    def fill_col_fill(v):
        return {"BUY": green, "WAIT": grey, "TARGET HIT": green, "STOP HIT": red, "OPEN": amber, "CLOSED": amber, "NOT FILLED": grey}.get(v)

    wb = Workbook()
    ws = wb.active
    ws.title = "Tomorrow plan"
    rows = plan["rows"]
    o = mem["overall"]
    title = [f"TrdoMode plan for session {plan['session']} (made from the {plan['asOf']} close). Entry = limit buy, Stop loss, Take profit; one-session plan, exit at the close if neither trades. "
             "Edit Entry / Stop loss / Take profit / Call in this sheet and upload it back in AI Model Monitoring -> Tomorrow plan; set Call to WAIT to drop a stock.",
             f"Memory used: {mem['plans']} past plans ({mem['lessons']} verified lessons + {mem['inherited']} scored forecasts from before the memory). "
             f"Overall record: {o['filled']} filled, win rate {pct(o['winRate'], sign=False)} (95% CI {pct(o['winCI'][0], 0, False)}-{pct(o['winCI'][1], 0, False)}), average net {pct(o['avgNet'], 2)}, "
             f"target first {o['targetFirst']}, stop first {o['stopFirst']}, not filled {o['notFilled']}." if o["filled"] else f"Memory used: {mem['plans']} past plans; no filled plan yet.",
             "Only a measured record is a fair accuracy figure; a few sessions prove nothing. 'What the memory changed' is empty when the record is too small for a rule to act."]
    headers = ["Stock", "Name", "Sector", "Call", "Model call", "Source", "Tier", "P(up)", "Prev close", "Entry", "Stop loss", "Take profit", "Risk %", "Reward %", "R:R",
               "Model entry", "Model stop", "Model target", "Expected open", "Expected close", "Past plans (stock)", "Past win % (stock)", "Past avg net % (stock)",
               "Walk-forward hit rate", "Why the model called BUY", "What the memory changed"]
    data = []
    for r in rows:
        risk, reward = 1 - r["stop"] / r["entry"], r["target"] / r["entry"] - 1
        st = r.get("stockRecord") or {}
        data.append([r["symbol"], r["name"], r["sector"], r["call"], r.get("modelCall") or "BUY", r.get("source") or "model", r["tier"], r["probUp"], r["prevClose"], r["entry"], r["stop"], r["target"], risk, reward,
                     round(reward / risk, 2) if risk else None, r["modelEntry"], r["modelStop"], r["modelTarget"], r["expectedOpen"], r["expectedClose"],
                     st.get("filled"), st.get("winRate"), st.get("avgNet"), r.get("evalHitRate"), r.get("basis"), " ".join(r["notes"])])
    sheet(ws, headers, data, {"P(up)", "Risk %", "Reward %", "Past win % (stock)", "Past avg net % (stock)", "Walk-forward hit rate"},
          [12, 26, 22, 7, 9, 8, 8, 7, 10, 10, 10, 10, 8, 8, 6, 10, 10, 10, 10, 10, 9, 9, 9, 9, 60, 90], title, wrap_cols=("Why the model called BUY", "What the memory changed"), fill_col="Call")

    ws2 = wb.create_sheet("Verified")
    vh = ["Session", "Stock", "Call", "Tier", "P(up)", "Prev close", "Entry", "Stop", "Take profit", "Open", "High", "Low", "Close", "Day %", "Status", "Fill", "Fill time", "Exit", "Exit time",
          "Net %", "Above target %", "Best %", "Worst %", "Close vs fill %", "NIFTY 50 %", "Beta", "Vol vs normal", "News", "What the memory changed", "Why (data only)"]
    vd = []
    for l in verified:
        f_ = l["features"] or {}
        vd.append([l["session"], l["symbol"], l["call"], l["tier"], l["probUp"], l["prevClose"], l["entry"], l["stop"], l["target"], l["open"], l["high"], l["low"], l["close"], l["dayPct"],
                   LT.STATUS_LABEL.get(l["status"], l["status"]).replace("OPEN", "CLOSED"), l["fillPx"], f_.get("fillTime"), l["exitPx"], f_.get("exitTime"), l["netPct"], l["aboveTargetPct"],
                   l["bestPct"], l["worstPct"], l["closeVsFillPct"], f_.get("nifty50Pct"), LT.num(f_.get("beta")), LT.num(f_.get("volumeVsNormal")), f_.get("newsCount"),
                   " ".join(l["adjustments"] or []), " ".join(l["reasons"] or [])])
    vt = [f"Self-verification of published plans ({len(verified)} rows). Status follows the session's 1-minute bars in order; CLOSED = filled, neither stop nor target traded, exit at the close.",
          "Above target % = how far past the take-profit the high went; Worst % = lowest point after the fill; Close vs fill % = result of simply holding to the close."]
    sheet(ws2, vh, vd, {"P(up)", "Day %", "Net %", "Above target %", "Best %", "Worst %", "Close vs fill %", "NIFTY 50 %"},
          [11, 12, 6, 8, 7, 10, 10, 10, 10, 10, 10, 10, 10, 8, 12, 10, 8, 10, 8, 8, 9, 8, 8, 9, 9, 6, 8, 6, 60, 110], vt, wrap_cols=("What the memory changed", "Why (data only)"), fill_col="Status")

    ws3 = wb.create_sheet("Memory")
    mh = ["Group", "Plans", "Sessions", "Filled", "Not filled", "Target first", "Stop first", "Closed", "Wins", "Win %", "Win CI low", "Win CI high", "Avg net %", "Sum net %",
          "Median best / planned reward", "P90 worst / planned risk", "Median open gap %", "Median above target %", "Rules can act"]

    def mrow(name, g, min_n):
        return [name, g["plans"], g["sessions"], g["filled"], g["notFilled"], g["targetFirst"], g["stopFirst"], g["closed"], g["wins"], g["winRate"], g["winCI"][0], g["winCI"][1],
                g["avgNet"], g["netSum"] if g["filled"] else None, g["mfeRatioMedian"], g["maeRatioP90"], g["openGapMedian"], g["aboveTargetMedian"],
                "Yes" if (g["filled"] >= min_n and g["sessions"] >= MIN_SESSIONS) else f"No (needs {min_n} filled plans over {MIN_SESSIONS} sessions)"]
    md = [mrow("ALL", mem["overall"], MIN_GLOBAL_N)] + [mrow(f"Tier {k}", v, MIN_GLOBAL_N) for k, v in sorted(mem["byTier"].items())] + \
         [mrow(k, v, MIN_STOCK_N) for k, v in sorted(mem["byStock"].items(), key=lambda kv: (-kv[1]["filled"], kv[0]))]
    mt = [f"What the system remembers before {mem['before'] or 'now'}: every BUY plan it published (verified lessons) plus every scored BUY plan from before the memory existed. Nothing is deleted.",
          f"Rules: demote a stock to WAIT when its win-rate CI top is under 50% ({MIN_STOCK_N}+ filled plans); trim the take-profit when the median best point is under {TARGET_TRIM_BELOW:.0%} of the planned reward; "
          f"widen the stop when the stop-first share (CI low) is over {STOP_WIDEN_ABOVE:.0%}; tighten it when 9 of 10 worst points stay under {STOP_TIGHTEN_BELOW:.0%} of the planned risk; "
          f"raise the entry when the not-filled share (CI low) is over {NOT_FILLED_ABOVE:.0%}. Level rules need {MIN_GLOBAL_N}+ filled plans spread over {MIN_SESSIONS}+ sessions in the group."]
    sheet(ws3, mh, md, {"Win %", "Win CI low", "Win CI high", "Avg net %", "Sum net %", "Median open gap %", "Median above target %"},
          [16, 7, 8, 7, 9, 10, 9, 8, 6, 8, 9, 9, 9, 9, 12, 12, 10, 11, 14], mt)

    ws4 = wb.create_sheet("Read me")
    ws4.column_dimensions["A"].width = 150
    for i, line in enumerate(title + [""] + [l.strip() for l in __doc__.strip().splitlines()], 1):
        ws4.cell(row=i, column=1, value=line).alignment = Alignment(wrap_text=True, vertical="top")
    wb.save(path)
    return str(path)


def append_journal(path: Path, plan: dict | None, verified: list[dict], mem: dict, note: str = "") -> None:
    """Human-readable, append-only memory journal next to the Excel files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(dt_tz.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    L = [f"## {now}" + (f" - {note}" if note else ""), ""]
    if verified:
        by = defaultdict(list)
        for l in verified:
            by[l["session"]].append(l)
        for s, ls in sorted(by.items()):
            filled = [l for l in ls if l["netPct"] is not None]
            L.append(f"**Verified {s}**: {len(ls)} plans; target hit {sum(1 for l in ls if l['status'] == 'TARGET')}, stop hit {sum(1 for l in ls if l['status'] == 'STOP')}, "
                     f"closed without either {sum(1 for l in ls if l['status'] == 'OPEN')}, not filled {sum(1 for l in ls if l['status'] == 'NOT_FILLED')}; "
                     + (f"average net {sum(l['netPct'] for l in filled) / len(filled):+.2%} over {len(filled)} filled." if filled else "nothing filled."))
            for l in ls:
                L.append(f"- {l['symbol']} ({l['call']}, entry {l['entry']} / stop {l['stop']} / target {l['target']}): {LT.STATUS_LABEL.get(l['status'], l['status'])}"
                         + (f", net {l['netPct']:+.2%}" if l["netPct"] is not None else "") + ". " + " ".join(l["reasons"] or []))
            L.append("")
    o = mem["overall"]
    L.append(f"**Memory now**: {mem['plans']} plans ({mem['lessons']} lessons, {mem['inherited']} inherited); filled {o['filled']}, "
             + (f"win rate {o['winRate']:.0%} (CI {o['winCI'][0]:.0%}-{o['winCI'][1]:.0%}), average net {o['avgNet']:+.2%}, median best/reward {o['mfeRatioMedian']:.0%}." if o["filled"] and o["mfeRatioMedian"] is not None else "no filled plan yet."))
    if plan:
        changed = [r for r in plan["rows"] if r["notes"] and not r["notes"][0].startswith("Model levels kept")]
        L.append(f"**Plan for {plan['session']}**: {len(plan['rows'])} model BUY calls, {sum(1 for r in plan['rows'] if r['call'] == 'BUY')} published as BUY, "
                 f"{len(changed)} changed by the memory, {plan['created']} new, {plan['kept']} already stored.")
        for r in changed:
            L.append(f"- {r['symbol']}: " + " ".join(r["notes"]))
    L.append("")
    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")


RULES_TEXT = [
    f"A stock is demoted to WAIT when, over {MIN_STOCK_N}+ filled plans, even the top of its win-rate confidence interval is under 50%.",
    f"The take-profit is trimmed toward the median best point reached when that median is under {TARGET_TRIM_BELOW:.0%} of the planned reward (never below half).",
    f"The stop is widened when the stop was hit first in over {STOP_WIDEN_ABOVE:.0%} of plans (interval low), and tightened when nine of ten worst points stayed under {STOP_TIGHTEN_BELOW:.0%} of the planned risk.",
    f"The entry limit is raised toward the typical opening gap when over {NOT_FILLED_ABOVE:.0%} of plans never filled (interval low), at most {ENTRY_CAP:.1%} above the previous close.",
    f"Level rules act only with {MIN_GLOBAL_N}+ filled plans spread over {MIN_SESSIONS}+ sessions (a stock's own record first, then its tier, then all plans). Until then the model's levels pass through and the plan says so.",
    "Nothing is ever deleted: every published plan, its outcome and its reasons stay in the memory. An uploaded plan is stored the same way and verified after its session.",
]


# --------------------------------------------------------------------------- stored plans: what the UI, the Excel and uploads work from
def prev_trading_day(d: date, market: str) -> date:
    x = d - timedelta(days=1)
    for _ in range(30):
        if is_trading_day(x, market):
            return x
        x -= timedelta(days=1)
    return x


def xlsx_path(session: date, out_dir: Path | None = None) -> Path:
    return (out_dir or default_out_dir()) / f"TrdoMode-Tomorrow-{session}.xlsx"


def plan_rows(market: str, session: date) -> dict | None:
    """The plan stored for `session`, with outcomes where verified, in the row shape predict() returns (plus 'outcome')."""
    lessons = list(PlanLesson.objects.filter(market=market, session=session).select_related("forecast").order_by("-prob_up", "symbol"))
    if not lessons:
        return None
    mem = memory(market, before=session)
    insts = {i.symbol: i for i in Instrument.objects.filter(symbol__in=[l.symbol for l in lessons])}
    rows = []
    for l in lessons:
        inst, f = insts.get(l.symbol), l.forecast
        rows.append({
            "symbol": l.symbol, "name": inst.name if inst else "", "sector": inst.sector if inst else "", "call": l.call, "modelCall": l.model_call, "tier": l.tier,
            "probUp": l.prob_up, "prevClose": l.prev_close, "entry": l.entry, "stop": l.stop, "target": l.target,
            "modelEntry": l.model_entry, "modelStop": l.model_stop, "modelTarget": l.model_target, "source": l.source,
            "expectedOpen": f.expected_open if f else None, "expectedClose": round(f.close * (1 + (f.median or 0)), 2) if f else None,
            "p10": f.p10 if f else None, "p90": f.p90 if f else None, "basis": (((f.payload or {}).get("verdict") or {}).get("tierBasis", "") if f else ""),
            "evalHitRate": f.eval_hit_rate if f else None, "evalSessions": f.eval_sessions if f else None,
            "notes": list(l.adjustments or []), "lessonsUsed": l.lessons_used, "stockRecord": mem["byStock"].get(l.symbol), "lessonId": l.pk,
            "outcome": lesson_dict(l) if l.verified_at else None,
        })
    return {"session": session, "asOf": lessons[0].as_of, "rows": rows, "memory": mem, "created": 0, "kept": len(rows),
            "verified": sum(1 for l in lessons if l.verified_at)}


def sessions_with_plans(market: str) -> list[dict]:
    out = []
    for s in PlanLesson.objects.filter(market=market).order_by("-session").values_list("session", flat=True).distinct():
        ls = PlanLesson.objects.filter(market=market, session=s)
        st = Counter(ls.values_list("status", flat=True))
        out.append({"session": s.isoformat(), "plans": ls.count(), "buy": ls.filter(call="BUY").count(), "verified": ls.filter(verified_at__isnull=False).count(),
                    "target": st.get("TARGET", 0), "stop": st.get("STOP", 0), "closed": st.get("OPEN", 0), "notFilled": st.get("NOT_FILLED", 0),
                    "uploaded": ls.filter(source="upload").count(), "hasExcel": xlsx_path(s).exists()})
    return out


def memory_summary(mem: dict) -> dict:
    o = mem["overall"]
    return {"before": mem["before"], "plans": mem["plans"], "lessons": mem["lessons"], "inherited": mem["inherited"], "sessions": o["sessions"], "filled": o["filled"],
            "notFilled": o["notFilled"], "targetFirst": o["targetFirst"], "stopFirst": o["stopFirst"], "closed": o["closed"], "wins": o["wins"], "winRate": o["winRate"],
            "winCI": o["winCI"], "avgNet": o["avgNet"], "netSum": o["netSum"] if o["filled"] else None, "mfeRatioMedian": o["mfeRatioMedian"], "maeRatioP90": o["maeRatioP90"],
            "notFilledRate": o["notFilledRate"], "rulesActive": o["filled"] >= MIN_GLOBAL_N and o["sessions"] >= MIN_SESSIONS,
            "rules": {"minGlobalN": MIN_GLOBAL_N, "minStockN": MIN_STOCK_N, "minSessions": MIN_SESSIONS},
            "byTier": {k: {"plans": v["plans"], "filled": v["filled"], "sessions": v["sessions"], "winRate": v["winRate"], "winCI": v["winCI"], "avgNet": v["avgNet"]} for k, v in sorted(mem["byTier"].items())},
            "stocksWithRecord": sum(1 for v in mem["byStock"].values() if v["filled"] >= MIN_STOCK_N)}


def write_outputs(market: str, session: date, verified: list[dict] | None = None, note: str = "", out_dir: Path | None = None, counts: tuple[int, int] | None = None) -> Path | None:
    """The Excel for the plan stored for `session` (its 'Verified' sheet shows the latest verified session) and a journal entry."""
    out_dir = out_dir or default_out_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    plan = plan_rows(market, session)
    if not plan:
        return None
    if counts:
        plan["created"], plan["kept"] = counts
    latest = PlanLesson.objects.filter(market=market, verified_at__isnull=False).order_by("-session").values_list("session", flat=True).first()
    shown = [lesson_dict(l) for l in PlanLesson.objects.filter(market=market, session=latest).order_by("symbol")] if latest else []
    path = xlsx_path(session, out_dir)
    write_excel(path, plan, shown, plan["memory"])
    append_journal(out_dir / "memory.md", plan, verified or [], plan["memory"], note=note)
    return path


# --------------------------------------------------------------------------- uploads: a plan handed back from Excel
HEADER_ALIASES = {
    "symbol": ("stock", "symbol", "ticker", "scrip"),
    "entry": ("entry", "entry price", "limit", "buy price", "buy"),
    "stop": ("stop", "stop loss", "stoploss", "stop-loss", "sl"),
    "target": ("target", "take profit", "take-profit", "takeprofit", "target price", "tp"),
    "call": ("call", "action", "decision"),
    "session": ("session", "date", "for session", "trading day"),
}


def _norm(h) -> str:
    return re.sub(r"[^a-z0-9 -]", "", str(h or "").strip().lower())


def parse_upload(data: bytes, filename: str) -> dict:
    """Read a plan from an uploaded Excel or CSV. Returns {sessionHint, rows: [{symbol, entry, stop, target, call, session, line}], errors}.
    Accepts the 'Tomorrow plan' sheet as written by this module (edited or not) or any sheet with Stock/Entry/Stop/Target columns."""
    name = (filename or "").lower()
    hint = None
    m = re.search(r"(\d{4}-\d{2}-\d{2})", name)
    if m:
        hint = m.group(1)
    if name.endswith((".csv", ".txt")):
        table = [row for row in csv.reader(io.StringIO(data.decode("utf-8-sig", errors="replace")))]
    else:
        from openpyxl import load_workbook
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as e:
            return {"sessionHint": hint, "rows": [], "errors": [f"Not a readable .xlsx file: {str(e)[:120]}"]}
        ws = wb["Tomorrow plan"] if "Tomorrow plan" in wb.sheetnames else wb.worksheets[0]
        table = [list(r) for r in ws.iter_rows(values_only=True)]
    hdr_i, cols = None, {}
    for i, row in enumerate(table[:40]):
        names = {_norm(c): j for j, c in enumerate(row) if c is not None}
        found = {k: next((names[a] for a in aliases if a in names), None) for k, aliases in HEADER_ALIASES.items()}
        if found["symbol"] is not None and found["entry"] is not None:
            hdr_i, cols = i, found
            break
        for c in row:  # the title line of our own sheet names the session
            if isinstance(c, str):
                mm = re.search(r"session (\d{4}-\d{2}-\d{2})", c)
                if mm:
                    hint = mm.group(1)
    if hdr_i is None:
        return {"sessionHint": hint, "rows": [],
                "errors": ["No header row with 'Stock' and 'Entry' columns was found. Use the 'Tomorrow plan' sheet layout: Stock, Entry, Stop loss, Take profit (Call and Session optional)."]}
    rows, errors = [], []
    for n, row in enumerate(table[hdr_i + 1:], start=hdr_i + 2):
        def get(k):
            j = cols.get(k)
            return row[j] if j is not None and j < len(row) else None
        sym = get("symbol")
        if sym is None or str(sym).strip() == "":
            continue
        try:
            entry, stop, target = (float(str(get(k)).replace(",", "")) for k in ("entry", "stop", "target"))
        except (TypeError, ValueError):
            errors.append(f"Row {n} ({sym}): entry, stop loss and take profit must all be numbers.")
            continue
        call = str(get("call") or "BUY").strip().upper()
        sess = get("session")
        if isinstance(sess, datetime):
            sess = sess.date()
        elif isinstance(sess, str) and sess.strip():
            try:
                sess = date.fromisoformat(sess.strip()[:10])
            except ValueError:
                errors.append(f"Row {n} ({sym}): session '{sess}' is not YYYY-MM-DD.")
                continue
        elif not isinstance(sess, date):
            sess = None
        rows.append({"symbol": str(sym).strip().upper(), "entry": entry, "stop": stop, "target": target, "call": call, "session": sess, "line": n})
    return {"sessionHint": hint, "rows": rows, "errors": errors}


def import_plan(market: str, session: date, rows: list[dict], user=None) -> dict:
    """Store an uploaded plan for `session` in the memory. New stocks are added (source 'upload'); a stored plan not yet verified
    takes the uploaded levels and call with a dated note; a verified plan is never changed, so the record stays whole."""
    who = getattr(user, "email", None) or getattr(user, "username", None) or "Super Admin"
    stamp = datetime.now(dt_tz.utc).astimezone(spec(market).tz).strftime("%Y-%m-%d %H:%M")
    result = {"session": session.isoformat(), "added": 0, "updated": 0, "unchanged": 0, "skipped": 0, "errors": [], "rows": len(rows)}
    if not is_trading_day(session, market):
        result["errors"].append(f"{session} is not a trading session.")
        result["skipped"] = len(rows)
        return result
    as_of = prev_trading_day(session, market)
    symbols = sorted({r["symbol"] for r in rows})
    insts = {i.symbol: i for i in Instrument.objects.filter(symbol__in=symbols)}
    fcs = {f.symbol: f for f in SessionForecast.objects.filter(market=market, next_session=session, symbol__in=symbols)}
    existing = {l.symbol: l for l in PlanLesson.objects.filter(market=market, session=session, symbol__in=symbols)}
    seen = set()
    for r in rows:
        sym, entry, stop, target, call = r["symbol"], r["entry"], r["stop"], r["target"], r["call"]
        line = f"Row {r.get('line', '?')} ({sym})"
        if sym in seen:
            result["errors"].append(f"{line}: listed twice; the first row counts."); result["skipped"] += 1; continue
        seen.add(sym)
        if r.get("session") and r["session"] != session:
            result["errors"].append(f"{line}: its session {r['session']} differs from the upload session {session}; skipped."); result["skipped"] += 1; continue
        inst = insts.get(sym)
        if not inst:
            result["errors"].append(f"{line}: not a tracked instrument."); result["skipped"] += 1; continue
        if call not in ("BUY", "WAIT", "SKIP", "AVOID", "NO"):
            result["errors"].append(f"{line}: call '{call}' is not BUY or WAIT."); result["skipped"] += 1; continue
        call = "BUY" if call == "BUY" else "WAIT"
        if not (0 < stop < entry < target):
            result["errors"].append(f"{line}: needs stop loss < entry < take profit (got {stop} / {entry} / {target})."); result["skipped"] += 1; continue
        l = existing.get(sym)
        if l is not None:
            if l.verified_at:
                result["errors"].append(f"{sym}: the plan for {session} is already verified; the record is kept as it was."); result["skipped"] += 1; continue
            changes = [f"{k} {old} -> {new}" for k, old, new in (("entry", l.entry, entry), ("stop", l.stop, stop), ("target", l.target, target), ("call", l.call, call)) if old != new]
            if not changes:
                result["unchanged"] += 1; continue
            l.entry, l.stop, l.target, l.call = entry, stop, target, call
            l.adjustments = list(l.adjustments or []) + [f"Set by {who} (Excel upload, {stamp}): " + ", ".join(changes) + "."]
            l.save(update_fields=["entry", "stop", "target", "call", "adjustments"])
            result["updated"] += 1
        else:
            f = fcs.get(sym)
            prev = f.close if f else LT.previous_close(inst, session)
            if not prev:
                result["errors"].append(f"{line}: no previous close is stored, so the plan could not be measured; skipped."); result["skipped"] += 1; continue
            note = (f"Added by {who} (Excel upload, {stamp}); the model's call was {f.call} (entry {f.entry} / stop {f.stop} / target {f.target})."
                    if f else f"Added by {who} (Excel upload, {stamp}); the model had no forecast for this stock on this session.")
            PlanLesson.objects.create(market=market, symbol=sym, session=session, as_of=f.as_of if f else as_of, forecast=f, call=call,
                                      model_call=f.call if f else "NONE", tier=f.tier if f else "", prob_up=f.prob_up if f else 0.5, prev_close=prev,
                                      entry=entry, stop=stop, target=target, model_entry=f.entry if f else entry, model_stop=f.stop if f else stop,
                                      model_target=f.target if f else target, adjustments=[note], lessons_used=0, source="upload")
            result["added"] += 1
    return result


# --------------------------------------------------------------------------- background job for the UI
_job_lock = threading.Lock()
_job: dict = {"status": "IDLE", "mode": None, "session": None, "market": None, "startedAt": None, "finishedAt": None, "startedBy": None, "error": None, "log": []}


def job_status() -> dict:
    with _job_lock:
        return {**_job, "log": list(_job["log"])}


def start_background(market: str, user=None, forecast: bool = False, verify_only: bool = False, session: date | None = None) -> dict:
    """Run verify -> learn -> plan (or verify only) in a daemon thread; one run at a time. Progress lines are read with job_status()."""
    with _job_lock:
        if _job["status"] == "RUNNING":
            raise RuntimeError(f"The learning loop is already running (started {_job['startedAt']}).")
        _job.update(status="RUNNING", mode="verify" if verify_only else "full", session=session.isoformat() if session else None, market=market,
                    startedAt=datetime.now(dt_tz.utc).isoformat(), finishedAt=None,
                    startedBy=getattr(user, "email", None) or getattr(user, "username", None), error=None, log=[])
        snapshot = {**_job, "log": []}

    def log(line: str) -> None:
        with _job_lock:
            _job["log"].append(line)

    def _work():
        try:
            verified = verify_pending(market, log=log)
            if not verified:
                log("Nothing left to verify: every published plan whose session has closed is already in the memory.")
            target, counts = session, None
            if not verify_only:
                try:
                    plan = predict(market, forecast_if_missing=forecast, log=log)
                    target, counts = plan["session"], (plan["created"], plan["kept"])
                except NoForecast as e:
                    log(str(e))
            if target is None:
                target = PlanLesson.objects.filter(market=market).order_by("-session").values_list("session", flat=True).first()
            if target:
                path = write_outputs(market, target, verified, note="from the Super Admin UI" + (" (verify only)" if verify_only else ""), counts=counts)
                if path:
                    log(f"Excel written: {path.name}")
            with _job_lock:
                _job.update(status="DONE", session=target.isoformat() if target else None, finishedAt=datetime.now(dt_tz.utc).isoformat())
        except Exception as e:  # reported to the UI, never raised in the thread
            with _job_lock:
                _job.update(status="FAILED", finishedAt=datetime.now(dt_tz.utc).isoformat(), error=str(e)[:600])
        finally:
            close_old_connections()

    threading.Thread(target=_work, name="learning-loop", daemon=True).start()
    return snapshot

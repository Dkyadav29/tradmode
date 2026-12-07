"""Weekly live-vs-backtest review of the next-session forecaster. Read-only.

Every resolved SessionForecast carries, in payload["evaluation"]["plan"], the walk-forward record the forecaster
had for that stock when the call was made (fill rate, win rate, average net return of the one-session plan).
This module compares the live BUY plan outcomes with that record. Drift is only called when at least MIN_FILLS live
fills exist and the backtest expectancy sits outside the live 90% confidence interval; with fewer fills the status
is "insufficient". Direction hit rate is reported next to the realised share of up sessions as a diagnostic only:
a hit rate near the base rate is what a no-skill forecaster gets. Nothing here writes to the database.
"""

from __future__ import annotations

import json
import math
import os
import statistics
from collections import Counter

from django.utils import timezone

from apps.quant.metrics import wilson
from apps.quant.models import SessionForecast

from .baskets import MINIMUM_SESSIONS, completed_sessions_since

MIN_FILLS = 30
Z90 = 1.6449  # two-sided 90% normal quantile


def mean_ci(xs: list[float], z: float = Z90) -> tuple[float | None, list[float] | None, float | None]:
    """(mean, [lo, hi] normal-approximation interval, sample sd). The interval needs at least two values."""
    n = len(xs)
    if not n:
        return None, None, None
    m = statistics.fmean(xs)
    if n < 2:
        return m, None, None
    sd = statistics.stdev(xs)
    half = z * sd / math.sqrt(n)
    return m, [m - half, m + half], sd


def _share(k: int, n: int) -> float | None:
    return k / n if n else None


def review(market: str = "IN") -> dict:
    qs = SessionForecast.objects.filter(market=market)
    resolved = qs.filter(resolved_at__isnull=False)
    first_as_of = qs.order_by("as_of").values_list("as_of", flat=True).first()
    out: dict = {
        "generated": timezone.now().isoformat(timespec="seconds"), "market": market,
        "resolved": resolved.count(), "pending": qs.filter(resolved_at__isnull=True).count(),
        "firstAsOf": first_as_of.isoformat() if first_as_of else None,
        "lastResolvedAsOf": None, "sessionsElapsed": completed_sessions_since(first_as_of, market) if first_as_of else 0,
        "minimumSessions": MINIMUM_SESSIONS,
    }
    out["claimAllowed"] = out["sessionsElapsed"] >= MINIMUM_SESSIONS
    last = resolved.order_by("-as_of").values_list("as_of", flat=True).first()
    out["lastResolvedAsOf"] = last.isoformat() if last else None

    # ---- live BUY plan vs the stored walk-forward record of the same rows
    buys = list(resolved.filter(call="BUY").values_list("plan_filled", "plan_net_return", "plan_exit_reason", "payload__evaluation__plan"))
    filled = [(float(net), plan, reason) for f, net, reason, plan in buys if f and net is not None]
    nets = [net for net, _, _ in filled]
    wins = sum(1 for x in nets if x > 0)
    mean, ci, sd = mean_ci(nets)
    out["liveBuyPlan"] = {
        "calls": len(buys), "filled": len(nets), "fillRate": _share(len(nets), len(buys)), "wins": wins,
        "winRate": _share(wins, len(nets)), "winRateCI95": list(wilson(wins, len(nets))) if nets else None,
        "meanNetReturn": mean, "meanNetReturnCI90": ci, "sdNetReturn": sd, "sumNetReturn": sum(nets) if nets else None,
        "exitReasons": dict(Counter(reason or "unknown" for _, _, reason in filled)),
    }
    bt_net = [p["avgNetReturn"] for _, p, _ in filled if isinstance(p, dict) and p.get("avgNetReturn") is not None]
    bt_win = [p["winRate"] for _, p, _ in filled if isinstance(p, dict) and p.get("winRate") is not None]
    out["backtest"] = {
        "n": len(bt_net), "avgNetReturn": statistics.fmean(bt_net) if bt_net else None, "winRate": statistics.fmean(bt_win) if bt_win else None,
        "source": "mean of payload.evaluation.plan.avgNetReturn / winRate over the same filled BUY rows",
    }
    bt_mean = out["backtest"]["avgNetReturn"]
    win_ci = out["liveBuyPlan"]["winRateCI95"]
    win_inside = (win_ci[0] <= out["backtest"]["winRate"] <= win_ci[1]) if (win_ci and out["backtest"]["winRate"] is not None) else None
    if len(nets) >= MIN_FILLS and ci is not None and bt_mean is not None:
        inside = ci[0] <= bt_mean <= ci[1]
        status = "consistent" if inside else "drift"
        detail = (f"{len(nets)} filled BUY plans: live mean net return {mean:+.3%} (90% CI {ci[0]:+.3%} to {ci[1]:+.3%}) "
                  f"{'contains' if inside else 'does not contain'} the backtest expectancy {bt_mean:+.3%}.")
    else:
        status = "insufficient"
        detail = f"{len(nets)} filled BUY plans so far; {MIN_FILLS} are needed before live and backtest can be compared."
    out["drift"] = {"status": status, "minFills": MIN_FILLS, "detail": detail, "backtestMeanInsideLiveCI90": (ci[0] <= bt_mean <= ci[1]) if (ci and bt_mean is not None) else None,
                    "backtestWinRateInsideLiveCI95": win_inside}

    # ---- every resolved forecast: direction (diagnostic), range coverage, the WAIT bucket
    rows = list(resolved.values_list("call", "actual_return", "correct", "inside_range"))
    n = len(rows)
    hits = sum(1 for r in rows if r[2])
    ups = sum(1 for r in rows if (r[1] or 0.0) > 0)
    out["direction"] = {"n": n, "hitRate": _share(hits, n), "hitRateCI95": list(wilson(hits, n)) if n else None, "realisedShareUp": _share(ups, n),
                        "note": "Diagnostic only: compare the hit rate with the realised share up, not with 50%."}
    out["coverage80"] = _share(sum(1 for r in rows if r[3]), n)
    waits = [r for r in rows if r[0] == "WAIT"]
    wr = [float(r[1]) for r in waits if r[1] is not None]
    out["wait"] = {"n": len(waits), "meanActualReturn": statistics.fmean(wr) if wr else None,
                   "meanAbsActualReturn": statistics.fmean(abs(x) for x in wr) if wr else None,
                   "insideRange": _share(sum(1 for r in waits if r[3]), len(waits))}
    avoids = [r for r in rows if r[0] == "AVOID"]
    ar = [float(r[1]) for r in avoids if r[1] is not None]
    out["avoid"] = {"n": len(avoids), "meanActualReturn": statistics.fmean(ar) if ar else None, "shareUp": _share(sum(1 for x in ar if x > 0), len(ar))}
    return out


def _ret(x) -> str:
    """A return as a signed percentage, '-' when unknown."""
    return "-" if x is None else f"{x:+.3%}"


def _share_txt(x) -> str:
    """A share as a percentage, '-' when unknown."""
    return "-" if x is None else f"{x:.1%}"


def _interval(ci, fmt) -> str:
    return f"[{fmt(ci[0])}, {fmt(ci[1])}]" if ci else "-"


def format_report(r: dict) -> str:
    lp, bt, d, dr, w = r["liveBuyPlan"], r["backtest"], r["drift"], r["direction"], r["wait"]
    lines = [
        f"Paper review {r['market']} generated {r['generated']}",
        f"resolved forecasts: {r['resolved']} (pending {r['pending']}); first as-of {r['firstAsOf']}; "
        f"sessions elapsed {r['sessionsElapsed']} of {r['minimumSessions']} needed; claim allowed: {r['claimAllowed']}",
        f"live BUY plan: {lp['calls']} calls, {lp['filled']} filled; win rate {_share_txt(lp['winRate'])} 95% CI {_interval(lp['winRateCI95'], _share_txt)}; "
        f"mean net {_ret(lp['meanNetReturn'])} 90% CI {_interval(lp['meanNetReturnCI90'], _ret)}; exits {lp['exitReasons']}",
        f"backtest (same rows): n {bt['n']}, avg net {_ret(bt['avgNetReturn'])}, win rate {_share_txt(bt['winRate'])}",
        f"drift status: {d['status']} - {d['detail']}",
        f"direction (diagnostic): hit rate {_share_txt(dr['hitRate'])} vs realised share up {_share_txt(dr['realisedShareUp'])}; coverage80 {_share_txt(r['coverage80'])}",
        f"WAIT bucket: n {w['n']}, mean return {_ret(w['meanActualReturn'])}, mean |return| {_ret(w['meanAbsActualReturn'])}, inside range {_share_txt(w['insideRange'])}",
    ]
    return "\n".join(lines)


def write(out_path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, default=str)

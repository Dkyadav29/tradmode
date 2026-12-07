"""Per-stock profit frequency: how often each stock made money when the system called it, across every recorded call.

Run from backend/:  python manage.py profit_frequency [--market IN] [--out-dir ../reports/nightly/<today>] [--min-scored 20] [--top 15]

Sources (append-only records written by the nightly run; nothing here changes them):
  * Quant Lab -> Next session (SessionForecast): direction right; BUY plan filled, won (net return > 0), net return.
  * Daily-picks AI models (Prediction + PredictionEvaluation, ensemble model): direction right; net signed return > 0
    after charges and slippage (following the call made money); target or stop hit first.
  * Quant decision engine (Decision): BUY decisions whose target 1 was reached before the stop.
  * The stock's own base rate: share of up sessions over the last 250 sessions, so a hit rate has a comparison.

"Profit frequency" = profitable calls / scored calls, pooled over the three sources, with a 95% Wilson interval. A call
is scored only once its outcome is known; a BUY plan that never filled is neither a win nor a loss and is not counted.
Stocks with fewer than --min-scored scored calls are listed but not ranked: the interval is too wide to mean anything.

Writes <out-dir>/profit-frequency.csv, profit-frequency.json and profit-frequency.md (the tables the nightly summary embeds).
"""
from __future__ import annotations

import csv
import json
import os
from collections import defaultdict
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from apps.aimonitor.models import Prediction
from apps.marketdata.calendar import today_local
from apps.marketdata.models import DailyBar, Instrument
from apps.quant.metrics import wilson
from apps.quant.models import Decision, SessionForecast

BASE_SESSIONS = 250
MIN_BASE_SESSIONS = 30


def _ratio(k: int, n: int) -> float | None:
    return (k / n) if n else None


def _pct(x: float | None, d: int = 1) -> str:
    return "" if x is None else f"{x * 100:.{d}f}"


def _ci(lo: float | None, hi: float | None) -> str:
    return "" if lo is None or hi is None else f"{lo * 100:.0f}-{hi * 100:.0f}%"


def _blank() -> dict:
    return {
        "nsScored": 0, "nsDirRight": 0, "nsBuyCalls": 0, "nsBuyFilled": 0, "nsBuyWins": 0, "nsBuyNetSum": 0.0,
        "nsAvoidCalls": 0, "nsAvoidRight": 0, "nsWaitCalls": 0, "nsPending": 0,
        "nsLatestAsOf": None, "nsLatestCall": None, "nsLatestProbUp": None, "nsNextSession": None,
        "aiCalls": 0, "aiScored": 0, "aiDirRight": 0, "aiNetN": 0, "aiProfitable": 0, "aiNetSum": 0.0, "aiTargetFirst": 0, "aiStopFirst": 0,
        "aiByHorizon": defaultdict(lambda: [0, 0]),
        "qdBuyDecisions": 0, "qdResolved": 0, "qdTargetFirst": 0, "qdStopFirst": 0,
        "timesCalledBuy": 0,
        "baseSessions": 0, "baseUpRate": None, "baseAvgAbsMove": None,
    }


# --------------------------------------------------------------------------- collection
def collect(market: str) -> dict[str, dict]:
    acc: dict[str, dict] = defaultdict(_blank)

    qs = SessionForecast.objects.filter(market=market).order_by("as_of").values_list(
        "symbol", "as_of", "next_session", "call", "prob_up", "correct", "plan_filled", "plan_net_return", "resolved_at")
    for sym, as_of, nxt, call, prob, correct, filled, net, resolved in qs.iterator(chunk_size=5000):
        a = acc[sym]
        if a["nsLatestAsOf"] is None or as_of >= a["nsLatestAsOf"]:
            a.update(nsLatestAsOf=as_of, nsLatestCall=call, nsLatestProbUp=prob, nsNextSession=nxt)
        if call == "BUY":
            a["timesCalledBuy"] += 1
        if resolved is None:
            a["nsPending"] += 1
            continue
        a["nsScored"] += 1
        a["nsDirRight"] += 1 if correct else 0
        if call == "BUY":
            a["nsBuyCalls"] += 1
            if filled:
                a["nsBuyFilled"] += 1
                a["nsBuyNetSum"] += net or 0.0
                if (net or 0.0) > 0:
                    a["nsBuyWins"] += 1
        elif call == "AVOID":
            a["nsAvoidCalls"] += 1
            a["nsAvoidRight"] += 1 if correct else 0
        else:
            a["nsWaitCalls"] += 1

    qs = Prediction.objects.filter(market=market, model="ensemble").values_list(
        "symbol", "horizon", "direction", "evaluation__correct", "evaluation__net_signed_return", "evaluation__signed_return", "evaluation__first_hit")
    for sym, h, direction, correct, net, signed, first in qs.iterator(chunk_size=5000):
        a = acc[sym]
        a["aiCalls"] += 1
        if direction == "UP":
            a["timesCalledBuy"] += 1
        if correct is None:
            continue
        a["aiScored"] += 1
        a["aiDirRight"] += 1 if correct else 0
        ret = net if net is not None else signed
        if ret is not None:
            a["aiNetN"] += 1
            a["aiNetSum"] += ret
            a["aiByHorizon"][int(h)][0] += 1
            if ret > 0:
                a["aiProfitable"] += 1
                a["aiByHorizon"][int(h)][1] += 1
        if first == "TARGET":
            a["aiTargetFirst"] += 1
        elif first == "STOP":
            a["aiStopFirst"] += 1

    for sym, outcome in Decision.objects.filter(market=market, signal="BUY").values_list("symbol", "outcome").iterator(chunk_size=5000):
        a = acc[sym]
        a["qdBuyDecisions"] += 1
        a["timesCalledBuy"] += 1
        if outcome:
            a["qdResolved"] += 1
            if outcome == "T1_FIRST":
                a["qdTargetFirst"] += 1
            elif outcome == "STOP_FIRST":
                a["qdStopFirst"] += 1
    return acc


def add_base_rates(market: str, acc: dict[str, dict]) -> None:
    """Share of up sessions and mean absolute move over the last BASE_SESSIONS sessions of every stock with a record."""
    if not acc:
        return
    insts = Instrument.objects.filter(market=market, symbol__in=list(acc.keys()))
    since = today_local(market) - timedelta(days=int(BASE_SESSIONS * 1.7))
    closes: dict[str, list[float]] = defaultdict(list)
    qs = DailyBar.objects.filter(instrument__in=insts, date__gte=since).order_by("instrument__symbol", "date").values_list("instrument__symbol", "close")
    for sym, c in qs.iterator(chunk_size=10000):
        closes[sym].append(c)
    for sym, cs in closes.items():
        cs = cs[-(BASE_SESSIONS + 1):]
        rets = [cs[i] / cs[i - 1] - 1 for i in range(1, len(cs)) if cs[i - 1]]
        if len(rets) < MIN_BASE_SESSIONS:
            continue
        a = acc[sym]
        a["baseSessions"] = len(rets)
        a["baseUpRate"] = sum(1 for r in rets if r > 0) / len(rets)
        a["baseAvgAbsMove"] = sum(abs(r) for r in rets) / len(rets)


def instrument_meta(market: str, symbols: list[str]) -> dict[str, dict]:
    rows = Instrument.objects.filter(market=market, symbol__in=symbols).values_list("symbol", "name", "sector", "is_active", "in_research", "status")
    return {s: {"name": n, "sector": sec, "inApp": bool(act), "inResearch": bool(res), "status": st} for s, n, sec, act, res, st in rows}


# --------------------------------------------------------------------------- rows and totals
def build_rows(acc: dict[str, dict], meta: dict[str, dict], min_scored: int) -> list[dict]:
    rows = []
    for sym, a in acc.items():
        m = meta.get(sym, {})
        scored = a["nsBuyFilled"] + a["aiNetN"] + a["qdTargetFirst"] + a["qdStopFirst"]
        profitable = a["nsBuyWins"] + a["aiProfitable"] + a["qdTargetFirst"]
        lo, hi = wilson(profitable, scored)
        dir_scored = a["nsScored"] + a["aiScored"]
        dir_right = a["nsDirRight"] + a["aiDirRight"]
        if scored < min_scored:
            verdict = f"too few scored calls (<{min_scored})"
        elif lo is not None and lo > 0.5:
            verdict = "profitable more often than not (95% CI above 50%)"
        elif hi is not None and hi < 0.5:
            verdict = "loses more often than not (95% CI below 50%)"
        else:
            verdict = "no clear edge yet"
        by_h = {str(h): {"scored": v[0], "profitable": v[1], "profitFrequency": _ratio(v[1], v[0])} for h, v in sorted(a["aiByHorizon"].items())}
        rows.append({
            "symbol": sym, "name": m.get("name") or "", "sector": m.get("sector") or "", "inApp": m.get("inApp", False), "inResearch": m.get("inResearch", False),
            "status": m.get("status") or "",
            "scoredCalls": scored, "profitableCalls": profitable, "profitFrequency": _ratio(profitable, scored), "profitFrequencyCI": [lo, hi], "verdict": verdict,
            "timesCalledBuy": a["timesCalledBuy"], "directionScored": dir_scored, "directionRight": _ratio(dir_right, dir_scored),
            "baseSessions": a["baseSessions"], "baseUpRate": a["baseUpRate"], "baseAvgAbsMove": a["baseAvgAbsMove"],
            "nextSession": {
                "scored": a["nsScored"], "pending": a["nsPending"], "directionRight": _ratio(a["nsDirRight"], a["nsScored"]),
                "buyCalls": a["nsBuyCalls"], "buyFilled": a["nsBuyFilled"], "buyWins": a["nsBuyWins"], "buyWinRate": _ratio(a["nsBuyWins"], a["nsBuyFilled"]),
                "buyAvgNetReturn": (a["nsBuyNetSum"] / a["nsBuyFilled"]) if a["nsBuyFilled"] else None, "buySumNetReturn": a["nsBuyNetSum"] if a["nsBuyFilled"] else None,
                "avoidCalls": a["nsAvoidCalls"], "avoidRight": _ratio(a["nsAvoidRight"], a["nsAvoidCalls"]), "waitCalls": a["nsWaitCalls"],
                "latestAsOf": a["nsLatestAsOf"].isoformat() if a["nsLatestAsOf"] else None, "latestCall": a["nsLatestCall"], "latestProbUp": a["nsLatestProbUp"],
                "latestNextSession": a["nsNextSession"].isoformat() if a["nsNextSession"] else None,
            },
            "aiModels": {
                "calls": a["aiCalls"], "scored": a["aiScored"], "directionRight": _ratio(a["aiDirRight"], a["aiScored"]),
                "netScored": a["aiNetN"], "profitable": a["aiProfitable"], "profitFrequency": _ratio(a["aiProfitable"], a["aiNetN"]),
                "avgNetReturn": (a["aiNetSum"] / a["aiNetN"]) if a["aiNetN"] else None, "targetFirst": a["aiTargetFirst"], "stopFirst": a["aiStopFirst"],
                "byHorizon": by_h,
            },
            "decisionEngine": {
                "buyDecisions": a["qdBuyDecisions"], "resolved": a["qdResolved"], "targetFirst": a["qdTargetFirst"], "stopFirst": a["qdStopFirst"],
                "profitFrequency": _ratio(a["qdTargetFirst"], a["qdTargetFirst"] + a["qdStopFirst"]),
            },
        })
    ranked = [r for r in rows if r["scoredCalls"] >= min_scored]
    rest = [r for r in rows if r["scoredCalls"] < min_scored]
    ranked.sort(key=lambda r: (-(r["profitFrequency"] or 0.0), -r["scoredCalls"], r["symbol"]))
    rest.sort(key=lambda r: (-r["scoredCalls"], r["symbol"]))
    return ranked + rest


def totals(rows: list[dict], min_scored: int) -> dict:
    def pooled(k: int, n: int) -> dict:
        lo, hi = wilson(k, n)
        return {"scored": n, "profitable": k, "profitFrequency": _ratio(k, n), "profitFrequencyCI": [lo, hi]}

    ns_n = sum(r["nextSession"]["buyFilled"] for r in rows)
    ns_k = sum(r["nextSession"]["buyWins"] for r in rows)
    ai_n = sum(r["aiModels"]["netScored"] for r in rows)
    ai_k = sum(r["aiModels"]["profitable"] for r in rows)
    qd_n = sum(r["decisionEngine"]["targetFirst"] + r["decisionEngine"]["stopFirst"] for r in rows)
    qd_k = sum(r["decisionEngine"]["targetFirst"] for r in rows)
    dir_n = sum(r["directionScored"] for r in rows)
    dir_k = sum(round((r["directionRight"] or 0.0) * r["directionScored"]) for r in rows)
    return {
        "stocks": len(rows), "stocksRanked": sum(1 for r in rows if r["scoredCalls"] >= min_scored), "minScored": min_scored,
        "pooled": pooled(ns_k + ai_k + qd_k, ns_n + ai_n + qd_n),
        "direction": {"scored": dir_n, "right": dir_k, "hitRate": _ratio(dir_k, dir_n)},
        "bySource": {"nextSession": pooled(ns_k, ns_n), "aiModels": pooled(ai_k, ai_n), "decisionEngine": pooled(qd_k, qd_n)},
        "timesCalledBuy": sum(r["timesCalledBuy"] for r in rows),
    }


# --------------------------------------------------------------------------- output
CSV_COLUMNS = [
    ("Symbol", lambda r: r["symbol"]), ("Name", lambda r: r["name"]), ("Sector", lambda r: r["sector"]), ("In app", lambda r: "yes" if r["inApp"] else ""),
    ("Scored calls", lambda r: r["scoredCalls"]), ("Profitable calls", lambda r: r["profitableCalls"]), ("Profit frequency %", lambda r: _pct(r["profitFrequency"])),
    ("CI low %", lambda r: _pct(r["profitFrequencyCI"][0], 0)), ("CI high %", lambda r: _pct(r["profitFrequencyCI"][1], 0)), ("Verdict", lambda r: r["verdict"]),
    ("Times called BUY (all sources)", lambda r: r["timesCalledBuy"]), ("Direction scored", lambda r: r["directionScored"]), ("Direction right %", lambda r: _pct(r["directionRight"])),
    ("Stock up-session rate % (250 sessions)", lambda r: _pct(r["baseUpRate"])), ("Avg abs daily move %", lambda r: _pct(r["baseAvgAbsMove"], 2)),
    ("Next-session: scored", lambda r: r["nextSession"]["scored"]), ("Next-session: direction right %", lambda r: _pct(r["nextSession"]["directionRight"])),
    ("Next-session: BUY calls", lambda r: r["nextSession"]["buyCalls"]), ("Next-session: BUY filled", lambda r: r["nextSession"]["buyFilled"]),
    ("Next-session: BUY wins", lambda r: r["nextSession"]["buyWins"]), ("Next-session: BUY win %", lambda r: _pct(r["nextSession"]["buyWinRate"])),
    ("Next-session: BUY avg net %", lambda r: _pct(r["nextSession"]["buyAvgNetReturn"], 2)), ("Next-session: BUY sum net %", lambda r: _pct(r["nextSession"]["buySumNetReturn"], 2)),
    ("Next-session: AVOID calls", lambda r: r["nextSession"]["avoidCalls"]), ("Next-session: AVOID right %", lambda r: _pct(r["nextSession"]["avoidRight"])),
    ("Next-session: latest call", lambda r: r["nextSession"]["latestCall"] or ""), ("Next-session: latest P(up) %", lambda r: _pct(r["nextSession"]["latestProbUp"])),
    ("Next-session: latest as of", lambda r: r["nextSession"]["latestAsOf"] or ""), ("Next-session: for session", lambda r: r["nextSession"]["latestNextSession"] or ""),
    ("AI models: calls", lambda r: r["aiModels"]["calls"]), ("AI models: scored", lambda r: r["aiModels"]["scored"]), ("AI models: direction right %", lambda r: _pct(r["aiModels"]["directionRight"])),
    ("AI models: profitable", lambda r: r["aiModels"]["profitable"]), ("AI models: profit %", lambda r: _pct(r["aiModels"]["profitFrequency"])),
    ("AI models: avg net %", lambda r: _pct(r["aiModels"]["avgNetReturn"], 2)), ("AI models: target first", lambda r: r["aiModels"]["targetFirst"]), ("AI models: stop first", lambda r: r["aiModels"]["stopFirst"]),
    ("AI models: profit % 5 sessions", lambda r: _pct((r["aiModels"]["byHorizon"].get("5") or {}).get("profitFrequency"))),
    ("AI models: profit % 10 sessions", lambda r: _pct((r["aiModels"]["byHorizon"].get("10") or {}).get("profitFrequency"))),
    ("AI models: profit % 20 sessions", lambda r: _pct((r["aiModels"]["byHorizon"].get("20") or {}).get("profitFrequency"))),
    ("Decision engine: BUY decisions", lambda r: r["decisionEngine"]["buyDecisions"]), ("Decision engine: resolved", lambda r: r["decisionEngine"]["resolved"]),
    ("Decision engine: target first", lambda r: r["decisionEngine"]["targetFirst"]), ("Decision engine: stop first", lambda r: r["decisionEngine"]["stopFirst"]),
    ("Decision engine: profit %", lambda r: _pct(r["decisionEngine"]["profitFrequency"])),
]


def write_csv(path: str, rows: list[dict]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([h for h, _ in CSV_COLUMNS])
        for r in rows:
            w.writerow([f(r) for _, f in CSV_COLUMNS])


def _table_line(i: int, r: dict) -> str:
    lo, hi = r["profitFrequencyCI"]
    return (f"| {i} | {r['symbol']} | {r['scoredCalls']} | {r['profitableCalls']} | {_pct(r['profitFrequency'])}% | {_ci(lo, hi)} | "
            f"{_pct(r['directionRight'])}% | {_pct(r['baseUpRate'])}% | {r['timesCalledBuy']} | {r['nextSession']['latestCall'] or '-'} |")


def markdown(rows: list[dict], t: dict, market: str, top: int) -> str:
    p = t["pooled"]
    lo, hi = p["profitFrequencyCI"]
    out = [f"## Per-stock profit frequency ({market}, computed {timezone.localtime().strftime('%d %b %Y %H:%M')})", ""]
    if p["scored"]:
        out.append(f"Pooled over {t['stocks']} stocks: {p['scored']} scored calls, {p['profitable']} profitable, profit frequency {_pct(p['profitFrequency'])}% "
                   f"(95% CI {_ci(lo, hi)}). Direction right on {t['direction']['scored']} scored calls: {_pct(t['direction']['hitRate'])}%. "
                   f"Stocks with at least {t['minScored']} scored calls: {t['stocksRanked']} of {t['stocks']}.")
    else:
        out.append(f"No call has a known outcome yet ({t['stocks']} stocks have records). Outcomes are written after the next session closes "
                   f"(next-session forecasts) or after 5/10/20 sessions (AI model predictions).")
    out.append("")
    out.append("A call is \"profitable\" when following it made money after charges and slippage, and it is scored only once its outcome is "
               "known. Ranking is noisy until a stock has a few hundred scored calls; the interval says how noisy.")
    out.append("")
    out.append("| Source | Scored | Profitable | Profit frequency | 95% CI |")
    out.append("| --- | ---: | ---: | ---: | ---: |")
    labels = {"nextSession": "Next-session BUY plans (filled)", "aiModels": "AI model predictions (ensemble, 5/10/20 sessions)", "decisionEngine": "Quant decision engine BUY (target vs stop)"}
    for key, label in labels.items():
        s = t["bySource"][key]
        slo, shi = s["profitFrequencyCI"]
        out.append(f"| {label} | {s['scored']} | {s['profitable']} | {_pct(s['profitFrequency']) + '%' if s['scored'] else '-'} | {_ci(slo, shi) or '-'} |")
    header = ["", "| # | Stock | Scored | Profitable | Profit freq | 95% CI | Dir right | Stock up-rate | Called BUY | Latest call |",
              "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |"]
    ranked = [r for r in rows if r["scoredCalls"] >= t["minScored"]]
    if ranked:
        out += [f"", f"### Top {min(top, len(ranked))} by profit frequency (at least {t['minScored']} scored calls)"] + header
        out += [_table_line(i + 1, r) for i, r in enumerate(ranked[:top])]
        if len(ranked) > top:
            out += ["", f"### Bottom {min(top, len(ranked) - top)}"] + header
            tail = ranked[-top:] if len(ranked) - top >= top else ranked[top:]
            out += [_table_line(len(ranked) - len(tail) + i + 1, r) for i, r in enumerate(tail)]
    else:
        most = [r for r in rows if r["scoredCalls"] > 0][:top]
        out += ["", f"### No stock has {t['minScored']} scored calls yet; the {len(most)} most-scored stocks"] + header
        out += [_table_line(i + 1, r) for i, r in enumerate(most)]
    return "\n".join(out) + "\n"


class Command(BaseCommand):
    help = ("Per-stock profit frequency across every recorded call (next-session forecasts, AI model predictions, quant decisions), "
            "with the stock's own up-session base rate; writes CSV, JSON and Markdown under --out-dir. Read-only.")

    def add_arguments(self, parser):
        parser.add_argument("--market", default="IN")
        parser.add_argument("--out-dir", default=None, help="Default ../reports/nightly/<today>")
        parser.add_argument("--min-scored", type=int, default=20, help="Scored calls a stock needs before it is ranked")
        parser.add_argument("--top", type=int, default=15, help="Rows in the top / bottom tables")

    def handle(self, *args, market, out_dir, min_scored, top, **o):
        market = market.upper()
        out_dir = out_dir or os.path.join("..", "reports", "nightly", today_local(market).isoformat())
        os.makedirs(out_dir, exist_ok=True)
        acc = collect(market)
        add_base_rates(market, acc)
        meta = instrument_meta(market, list(acc.keys()))
        rows = build_rows(acc, meta, min_scored)
        t = totals(rows, min_scored)
        write_csv(os.path.join(out_dir, "profit-frequency.csv"), rows)
        with open(os.path.join(out_dir, "profit-frequency.json"), "w", encoding="utf-8") as fh:
            json.dump({"generated": timezone.now().isoformat(timespec="seconds"), "market": market, "totals": t, "stocks": rows}, fh, indent=1, default=str)
        md = markdown(rows, t, market, top)
        with open(os.path.join(out_dir, "profit-frequency.md"), "w", encoding="utf-8") as fh:
            fh.write(md)
        p = t["pooled"]
        self.stdout.write(f"{t['stocks']} stocks, {p['scored']} scored calls, {p['profitable']} profitable "
                          f"({_pct(p['profitFrequency']) or '-'}%), {t['stocksRanked']} stocks with >= {min_scored} scored calls.")
        for line in md.splitlines():
            if line.startswith("|") or line.startswith("###"):
                self.stdout.write(line)
        self.stdout.write(self.style.SUCCESS(f"Written to {os.path.abspath(out_dir)}"))

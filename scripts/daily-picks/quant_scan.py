r"""Quant Lab daily scan: run the decision engine on every Indian equity (app + research universe) and record the result.

Run from backend/:  .venv\Scripts\python.exe manage.py shell -c "exec(open(r'..\scripts\daily-picks\quant_scan.py', encoding='utf-8').read())"
Env: QUANT_SCAN_OUT (JSON path; a .csv is written beside it), QUANT_SCAN_MARKET (default IN),
     QUANT_SCAN_USER ("none" = default risk limits and no portfolio; an email = that user's limits and holdings; unset = first superuser).
BUY / SELL decisions are stored in the Decision table (as the app does); WAIT rows are only written to the files.
"""
import csv
import json
import os
import time
from collections import Counter

from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.quant import decision as D
from apps.quant.models import Decision, Experiment, ResearchRun, StrategyVersion

OUT = os.environ["QUANT_SCAN_OUT"]
market = os.environ.get("QUANT_SCAN_MARKET", "IN")
who = os.environ.get("QUANT_SCAN_USER", "")  # "none" = default risk limits, no portfolio; an email = that user; empty = first superuser
if who.lower() == "none":
    user = None
elif who:
    user = get_user_model().objects.get(email=who)
else:
    user = get_user_model().objects.filter(is_superuser=True).order_by("id").first()
t0 = time.time()
ctx = D.Context(user, market)
before = Decision.objects.count()
rows = D.scan(ctx, universe="all", persist=True)
seconds = round(time.time() - t0, 1)

order = {"BUY": 0, "SELL": 1, "WAIT": 2}
rows.sort(key=lambda r: (order.get(r.get("signal"), 3), r.get("symbol") or ""))
compact = []
for r in rows:
    sr = r.get("stockRegime") or {}
    fr = r.get("dataFreshness") or {}
    compact.append({
        "symbol": r.get("symbol"), "name": r.get("stock"), "signal": r.get("signal"), "action": r.get("action"),
        "sessionDate": r.get("sessionDate"), "lastClose": r.get("lastClose"), "currentPrice": r.get("currentPrice"),
        "stockRegime": sr.get("primary"), "stockRegimeLabel": sr.get("label"), "regimeFlags": sr.get("flags"),
        "timeframes": r.get("timeframes"), "dataOk": fr.get("ok"), "dataIssues": fr.get("issues"),
        "entryPrice": r.get("entryPrice"), "stopLoss": r.get("stopLoss"), "targets": r.get("targets"), "quantity": r.get("quantity"),
        "modelConfidence": r.get("modelConfidence"), "forecastT1": r.get("forecastT1"),
        "strategy": (r.get("strategy") or {}).get("label"), "reasons": r.get("reasons"), "error": r.get("error"),
    })

exps = Experiment.objects.filter(market=market)
summary = {
    "generatedAt": timezone.now().isoformat(), "market": market, "seconds": seconds,
    "universeSize": len(rows), "signals": dict(Counter(r["signal"] for r in compact)),
    "stockRegimes": dict(Counter(r["stockRegime"] or "n/a" for r in compact)),
    "dataOk": sum(1 for r in compact if r["dataOk"]), "dataStale": sum(1 for r in compact if r["dataOk"] is False),
    "marketRegime": ctx.market_regime and {k: ctx.market_regime.get(k) for k in ("primary", "label", "flags", "reason")},
    "benchmark": ctx.bench.symbol if ctx.bench else None,
    "activeStrategies": [{"id": v.pk, "family": v.family, "version": v.version} for v in ctx.strategies],
    "riskProfile": {"user": user.email if user else None, "killSwitch": ctx.profile.kill_switch, "minConfidence": ctx.profile.min_confidence, "riskPerTradePct": ctx.profile.risk_per_trade_pct},
    "strategyVersions": dict(Counter(StrategyVersion.objects.filter(market=market).values_list("status", flat=True))),
    "experiments": {"total": exps.count(), "validated": exps.filter(status="VALIDATED").count(), "rejected": exps.filter(status="REJECTED").count()},
    "researchRuns": list(ResearchRun.objects.filter(market=market).values("id", "status", "budget", "summary")[:3]),
    "decisionsStored": Decision.objects.count() - before,
    "latency": D.latency_summary(),
}
os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
with open(OUT, "w", encoding="utf-8") as f:
    json.dump({"summary": summary, "rows": compact}, f, ensure_ascii=False, indent=1, default=str)
with open(os.path.splitext(OUT)[0] + ".csv", "w", encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(["Symbol", "Name", "Signal", "Action", "Session", "Last close", "Current price", "Stock regime", "Regime flags", "Data OK", "Entry", "Stop-loss", "Target 1", "Qty", "Confidence", "Strategy", "Reasons"])
    for r in compact:
        w.writerow([r["symbol"], r["name"], r["signal"], r["action"], r["sessionDate"], r["lastClose"], r["currentPrice"], r["stockRegimeLabel"] or r["stockRegime"],
                    ", ".join(r["regimeFlags"] or []), r["dataOk"], r["entryPrice"], r["stopLoss"], (r["targets"] or [None])[0], r["quantity"], r["modelConfidence"], r["strategy"],
                    " | ".join(r["reasons"] or ([r["error"]] if r["error"] else []))])
print(json.dumps({k: v for k, v in summary.items() if k not in ("latency", "researchRuns")}, default=str))

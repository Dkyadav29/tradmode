"""Export IN daily data (app + NIFTY 500 research stocks) plus Quant Lab status for the daily picks run.

Run from backend/:  .venv\\Scripts\\python.exe manage.py shell -c "exec(open(r'..\\scripts\\daily-picks\\export.py').read())"
Output path comes from the PICKS_DATASET environment variable.
"""
import json
import os
from collections import Counter

from django.db.models import Q

from apps.marketdata import services
from apps.marketdata.models import Instrument
from apps.quant.models import Experiment, StrategyVersion

OUT = os.environ["PICKS_DATASET"]

ds = services.build_dataset("IN")
days = ds["days"]
daily = dict(ds["daily"])
app = [m["symbol"] for m in ds["instruments"]]
meta = {}
for inst in Instrument.objects.filter(market="IN", symbol__in=app):
    meta[inst.symbol] = {"name": inst.name, "sector": inst.sector, "group": "App stock"}
research = []
for inst in Instrument.objects.filter(market="IN", kind=Instrument.Kind.EQUITY).filter(Q(in_research=True)).exclude(symbol__in=app):
    s = services.aligned_series(inst, ds)
    if not s or s["historyStart"] > days[300]:
        continue  # history too short: back-filled flat bars would distort the models
    daily[inst.symbol] = s["daily"]
    research.append(inst.symbol)
    meta[inst.symbol] = {"name": inst.name, "sector": inst.sector, "group": "NIFTY 500"}

# Model labels train on a total-return series: every ex-dividend drop is removed backwards so it is not learnt as a fall.
# The latest bar is never scaled, so today's close, stops and targets stay in traded rupees.
from datetime import date as _date
from apps.marketdata.adjustments import apply_total_return
_day_dates = [_date.fromisoformat(d) for d in days]
_insts = {i.symbol: i for i in Instrument.objects.filter(market="IN", symbol__in=list(daily))}
tr_applied = 0
for _sym, _rows in list(daily.items()):
    _inst = _insts.get(_sym)
    if _inst is None or _inst.kind != Instrument.Kind.EQUITY:
        continue
    _adj, _applied = apply_total_return([(_day_dates[i], r[0], r[1], r[2], r[3], r[4]) for i, r in enumerate(_rows)], _inst)
    if _applied:
        daily[_sym] = [[round(r[1], 4), round(r[2], 4), round(r[3], 4), round(r[4], 4), int(r[5])] for r in _adj]
        tr_applied += 1
holidays = ds.get("holidays") or [h["date"] for h in services.holidays_payload("IN")]

quant = {
    "experiments": Experiment.objects.filter(market="IN").count(),
    "validated": Experiment.objects.filter(market="IN", status="VALIDATED").count(),
    "versions": dict(Counter(StrategyVersion.objects.filter(market="IN").values_list("status", flat=True))),
    "active": [
        {"family": v.family, "spec": v.spec, "version": v.version}
        for v in StrategyVersion.objects.filter(market="IN", status="ACTIVE")
    ],
}

with open(OUT, "w") as f:
    json.dump({"days": days, "benchmark": ds["benchmark"], "app": app, "research": research, "daily": daily, "meta": meta, "quant": quant,
               "holidays": holidays, "adjustments": {"totalReturnStocks": tr_applied, "manual": "applied in services.build_dataset / aligned_series"}}, f)
print("exported", len(days), "days", days[0], "->", days[-1], "| app", len(app), "| research", len(research), "| total-return adjusted", tr_applied, "| holidays", len(holidays))

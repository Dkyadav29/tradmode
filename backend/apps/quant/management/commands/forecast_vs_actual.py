"""Forecast vs actual, day after day: what Quant Lab said the evening before against what the price did the next day.

Run from backend/:
    python manage.py forecast_vs_actual [--market IN] [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--calls BUY,WAIT,AVOID] [--out FILE.xlsx]

For every session in the range that has a stored next-session forecast (Quant Lab -> Next session, made from the previous
close for the whole universe) and a stored bar for that session, one row per stock:
  forecast  : call, tier, P(up), previous close, expected open, expected close, 80% close range, entry, stop, target
  actual    : open, high, low, close, day %, highest point and lowest point against the previous close
  checks    : direction right, close inside the 80% range, open error, close error, target reached (and how far above),
              stop reached (and how far below), and for BUY plans: filled, exit, net % after charges and slippage
  verdict   : one plain sentence per stock

Outcomes come from the stored resolution when the nightly run has scored the session (resolve_pending: split- and
dividend-aware, same charges as the Quant Lab record); otherwise from the stored daily bar with the same rule.
Nothing here changes stored data.

Excel: one "Summary by day" sheet, one "All days" sheet (every row, filterable), one sheet per day, one "By stock" sheet
over the range, and a "Read me". A CSV of "All days" is written next to it.
Default output: <repo>/reports/forecast-vs-actual/TrdoMode-Forecast-vs-Actual-<from>_<to>.xlsx
Default range: from the first stored forecast to the last completed session.
"""
from __future__ import annotations

import csv
from collections import defaultdict
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.marketdata.adjustments import split_factor
from apps.marketdata.models import DailyBar, Instrument
from apps.quant import live_tracker as LT
from apps.quant.data import last_completed_session
from apps.quant.forecast import _plan_outcome, plan_costs
from apps.quant.metrics import wilson
from apps.quant.models import SessionForecast

MAX_DAY_SHEETS = 40
EXIT_LABEL = {"target": "Target", "stop": "Stop", "close": "Close", "not filled": "Not filled"}


def yn(b) -> str:
    return "" if b is None else ("Yes" if b else "No")


def pct(x, d: int = 1, sign: bool = True) -> str:
    return LT.pct(x, d, sign)


def r2(x):
    return None if x is None else round(float(x), 2)


def verdict(row: dict) -> str:
    call, day = row["call"], row["dayPct"]
    if call == "BUY":
        if not row["planFilled"]:
            return f"BUY: not filled (opened at {row['open']}, {pct(row['open'] / row['entry'] - 1)} above the {row['entry']} limit); without us it closed {pct(day)}" + \
                   (f", the target {row['target']} was reached anyway." if row["targetReached"] else ".")
        if row["planExit"] == "target":
            s = f"BUY: target {row['target']} reached, high {row['high']} ({pct(row['aboveTargetPct'])} above it); net {pct(row['planNetPct'], 2)}; closed {pct(day)} on the day"
            return s + (", holding to the close would have made more." if row["close"] > row["target"] else ", holding to the close would have given some back.")
        if row["planExit"] == "stop":
            return f"BUY: stop {row['stop']} hit, low {row['low']} ({pct(row['belowStopPct'])} below it); net {pct(row['planNetPct'], 2)}; closed {pct(day)} on the day."
        s = f"BUY: filled, neither stop nor target traded; closed {pct(day)} on the day, net {pct(row['planNetPct'], 2)}"
        if row["targetReached"]:
            return s + f"; the high did touch the target but after an intraday fill, so it is not credited."
        return s + f"; the high {row['high']} missed the target by {pct(row['target'] / row['high'] - 1, sign=False)}."
    if call == "AVOID":
        return f"AVOID: closed {pct(day)} ({'right' if day < 0 else 'wrong'}: the stock {'fell' if day < 0 else 'rose'}); low {row['low']} ({pct(row['maxDownPct'])}), high {row['high']} ({pct(row['maxUpPct'])})."
    return f"WAIT: closed {pct(day)}; range {row['low']} to {row['high']} ({pct(row['maxDownPct'])} to {pct(row['maxUpPct'])}); direction call {'right' if row['directionRight'] else 'wrong'}."


def build_rows(market: str, sessions: list[date], calls: set[str] | None, log) -> tuple[list[dict], dict]:
    insts = {i.symbol: i for i in Instrument.objects.filter(market=market)}
    costs = plan_costs(market)
    nifty = {d: c for d, c in DailyBar.objects.filter(instrument__symbol="NIFTY50").order_by("date").values_list("date", "close")}
    ndates = sorted(nifty)

    def nifty_pct(d: date):
        if d not in nifty:
            return None
        i = ndates.index(d)
        return (nifty[d] / nifty[ndates[i - 1]] - 1) if i > 0 else None

    rows: list[dict] = []
    pending = defaultdict(int)
    qs = SessionForecast.objects.filter(market=market, next_session__in=sessions)
    if calls:
        qs = qs.filter(call__in=calls)
    for f in qs.order_by("next_session", "call", "-prob_up").iterator(chunk_size=2000):
        inst = insts.get(f.symbol)
        if f.resolved_at and f.actual_close is not None:
            o, h, l, c = f.actual_open, f.actual_high, f.actual_low, f.actual_close
            factor = float(((f.payload or {}).get("resolution") or {}).get("adjustFactor") or 1.0)
            filled, exit_reason, net = bool(f.plan_filled), f.plan_exit_reason or "", f.plan_net_return
            correct, inside = f.correct, f.inside_range
            source = "scored"
        else:
            bar = DailyBar.objects.filter(instrument=inst, date=f.next_session).values_list("open", "high", "low", "close").first() if inst else None
            if not bar:
                pending[f.next_session] += 1
                continue
            o, h, l, c = bar
            factor = split_factor(inst, f.as_of, f.next_session) if inst else 1.0
            slip = LT.history(inst, f.as_of)["slip"] if inst else 0.0
            po = _plan_outcome(f.entry * factor, f.stop * factor, f.target * factor, o, h, l, c, costs, slip=slip)
            filled, exit_reason, net = po["filled"], po["reason"], po["net"]
            correct = inside = None
            source = "daily bar"
        prev = f.close * factor
        entry, stop, target = (round(x * factor, 2) for x in (f.entry, f.stop, f.target))
        exp_open, exp_close = round(f.expected_open * factor, 2), round(prev * (1 + (f.median or 0.0)), 2)
        lo, hi = round(prev * (1 + f.p10), 2), round(prev * (1 + f.p90), 2)
        day = c / prev - 1
        if correct is None:
            correct = (day > 0) == (f.prob_up >= 0.5)
        if inside is None:
            inside = f.p10 <= day <= f.p90
        target_reached, stop_reached = h >= target, l <= stop
        row = {
            "date": f.next_session.isoformat(), "asOf": f.as_of.isoformat(), "symbol": f.symbol, "name": inst.name if inst else "", "sector": inst.sector if inst else "",
            "call": f.call, "tier": f.tier, "probUp": f.prob_up, "prevClose": round(prev, 2), "expectedOpen": exp_open, "expectedClose": exp_close,
            "rangeLow": lo, "rangeHigh": hi, "entry": entry, "stop": stop, "target": target,
            "open": r2(o), "high": r2(h), "low": r2(l), "close": r2(c), "dayPct": day, "maxUpPct": h / prev - 1, "maxDownPct": l / prev - 1,
            "directionRight": bool(correct), "insideRange": bool(inside), "openErrorPct": o / exp_open - 1 if exp_open else None,
            "closeErrorPct": c / exp_close - 1 if exp_close else None,
            "targetReached": target_reached, "aboveTargetPct": (h / target - 1) if target_reached else None,
            "stopReached": stop_reached, "belowStopPct": (l / stop - 1) if stop_reached else None,
            "planFilled": filled if f.call == "BUY" else None, "planExit": exit_reason if (f.call == "BUY" and filled) else ("not filled" if f.call == "BUY" else ""),
            "planNetPct": net if (f.call == "BUY" and filled) else None,
            "nifty50Pct": nifty_pct(f.next_session), "outcomeSource": source,
        }
        row["verdict"] = verdict(row)
        rows.append(row)
    log(f"{len(rows)} forecast rows across {len({r['date'] for r in rows})} session(s)" + (f"; pending (no bar yet): {dict(pending)}" if pending else ""))
    return rows, {"pending": dict(pending)}


def summarise_days(rows: list[dict]) -> list[dict]:
    out = []
    for d in sorted({r["date"] for r in rows}):
        rs = [r for r in rows if r["date"] == d]
        buys = [r for r in rs if r["call"] == "BUY"]
        filled = [r for r in buys if r["planFilled"]]
        wins = [r for r in filled if (r["planNetPct"] or 0) > 0]
        hits = sum(1 for r in rs if r["directionRight"])
        lo, hi = wilson(hits, len(rs)) if rs else (None, None)
        out.append({
            "date": d, "asOf": rs[0]["asOf"], "forecasts": len(rs), "buy": len(buys), "wait": sum(1 for r in rs if r["call"] == "WAIT"), "avoid": sum(1 for r in rs if r["call"] == "AVOID"),
            "directionRightPct": hits / len(rs) if rs else None, "directionCI": f"{lo:.0%}-{hi:.0%}" if rs else "",
            "insideRangePct": sum(1 for r in rs if r["insideRange"]) / len(rs) if rs else None,
            "meanAbsCloseErrorPct": sum(abs(r["closeErrorPct"] or 0) for r in rs) / len(rs) if rs else None,
            "meanAbsOpenErrorPct": sum(abs(r["openErrorPct"] or 0) for r in rs) / len(rs) if rs else None,
            "buyFilled": len(filled), "buyTargetFirst": sum(1 for r in filled if r["planExit"] == "target"), "buyStop": sum(1 for r in filled if r["planExit"] == "stop"),
            "buyClosed": sum(1 for r in filled if r["planExit"] == "close"), "buyNotFilled": len(buys) - len(filled),
            "buyWinPct": len(wins) / len(filled) if filled else None, "buyAvgNetPct": sum(r["planNetPct"] or 0 for r in filled) / len(filled) if filled else None,
            "buySumNetPct": sum(r["planNetPct"] or 0 for r in filled) if filled else None,
            "buyTargetReachedPct": sum(1 for r in buys if r["targetReached"]) / len(buys) if buys else None,
            "avoidRightPct": (sum(1 for r in rs if r["call"] == "AVOID" and r["dayPct"] < 0) / sum(1 for r in rs if r["call"] == "AVOID")) if any(r["call"] == "AVOID" for r in rs) else None,
            "marketUpSharePct": sum(1 for r in rs if r["dayPct"] > 0) / len(rs) if rs else None, "nifty50Pct": rs[0]["nifty50Pct"],
            "scored": sum(1 for r in rs if r["outcomeSource"] == "scored"),
        })
    return out


def summarise_stocks(rows: list[dict]) -> list[dict]:
    by = defaultdict(list)
    for r in rows:
        by[r["symbol"]].append(r)
    out = []
    for sym, rs in sorted(by.items()):
        buys = [r for r in rs if r["call"] == "BUY"]
        filled = [r for r in buys if r["planFilled"]]
        out.append({
            "symbol": sym, "name": rs[0]["name"], "sector": rs[0]["sector"], "forecasts": len(rs),
            "directionRightPct": sum(1 for r in rs if r["directionRight"]) / len(rs), "insideRangePct": sum(1 for r in rs if r["insideRange"]) / len(rs),
            "meanAbsCloseErrorPct": sum(abs(r["closeErrorPct"] or 0) for r in rs) / len(rs),
            "buyCalls": len(buys), "buyFilled": len(filled), "targetsReached": sum(1 for r in buys if r["targetReached"]), "stopsHit": sum(1 for r in filled if r["planExit"] == "stop"),
            "buyAvgNetPct": sum(r["planNetPct"] or 0 for r in filled) / len(filled) if filled else None, "buySumNetPct": sum(r["planNetPct"] or 0 for r in filled) if filled else None,
            "avoidCalls": sum(1 for r in rs if r["call"] == "AVOID"), "waitCalls": sum(1 for r in rs if r["call"] == "WAIT"),
            "latestDate": max(r["date"] for r in rs), "latestCall": max(rs, key=lambda r: r["date"])["call"],
        })
    return out


ROW_COLS = [
    ("date", "Date"), ("asOf", "Forecast made on"), ("symbol", "Stock"), ("name", "Name"), ("sector", "Sector"), ("call", "Call"), ("tier", "Tier"), ("probUp", "P(up)"),
    ("prevClose", "Prev close"), ("expectedOpen", "Expected open"), ("expectedClose", "Expected close"), ("rangeLow", "Range low (80%)"), ("rangeHigh", "Range high (80%)"),
    ("entry", "Entry"), ("stop", "Stop"), ("target", "Target"),
    ("open", "Actual open"), ("high", "Actual high"), ("low", "Actual low"), ("close", "Actual close"), ("dayPct", "Day %"), ("maxUpPct", "Highest vs prev %"), ("maxDownPct", "Lowest vs prev %"),
    ("directionRight", "Direction right"), ("insideRange", "Inside 80% range"), ("openErrorPct", "Open error %"), ("closeErrorPct", "Close error %"),
    ("targetReached", "Target reached"), ("aboveTargetPct", "Above target %"), ("stopReached", "Stop reached"), ("belowStopPct", "Below stop %"),
    ("planFilled", "Plan filled"), ("planExit", "Plan exit"), ("planNetPct", "Plan net %"), ("nifty50Pct", "NIFTY 50 %"), ("outcomeSource", "Outcome from"), ("verdict", "Verdict"),
]
PCT_COLS = {"P(up)", "Day %", "Highest vs prev %", "Lowest vs prev %", "Open error %", "Close error %", "Above target %", "Below stop %", "Plan net %", "NIFTY 50 %"}
YN_COLS = {"Direction right", "Inside 80% range", "Target reached", "Stop reached", "Plan filled"}
DAY_COLS = [
    ("date", "Date"), ("asOf", "Forecast made on"), ("forecasts", "Forecasts"), ("buy", "BUY"), ("wait", "WAIT"), ("avoid", "AVOID"), ("scored", "Scored by nightly run"),
    ("directionRightPct", "Direction right %"), ("directionCI", "95% CI"), ("insideRangePct", "Inside 80% range %"), ("meanAbsCloseErrorPct", "Mean |close error| %"),
    ("meanAbsOpenErrorPct", "Mean |open error| %"), ("buyFilled", "BUY filled"), ("buyTargetFirst", "BUY target first"), ("buyStop", "BUY stop"), ("buyClosed", "BUY closed (neither)"),
    ("buyNotFilled", "BUY not filled"), ("buyWinPct", "BUY win %"), ("buyAvgNetPct", "BUY avg net %"), ("buySumNetPct", "BUY sum net %"), ("buyTargetReachedPct", "BUY target touched %"),
    ("avoidRightPct", "AVOID right %"), ("marketUpSharePct", "Stocks up %"), ("nifty50Pct", "NIFTY 50 %"),
]
DAY_PCT = {"Direction right %", "Inside 80% range %", "Mean |close error| %", "Mean |open error| %", "BUY win %", "BUY avg net %", "BUY sum net %", "BUY target touched %", "AVOID right %", "Stocks up %", "NIFTY 50 %"}
STOCK_COLS = [
    ("symbol", "Stock"), ("name", "Name"), ("sector", "Sector"), ("forecasts", "Forecasts"), ("directionRightPct", "Direction right %"), ("insideRangePct", "Inside 80% range %"),
    ("meanAbsCloseErrorPct", "Mean |close error| %"), ("buyCalls", "BUY calls"), ("buyFilled", "BUY filled"), ("targetsReached", "Targets touched"), ("stopsHit", "Stops hit"),
    ("buyAvgNetPct", "BUY avg net %"), ("buySumNetPct", "BUY sum net %"), ("avoidCalls", "AVOID calls"), ("waitCalls", "WAIT calls"), ("latestDate", "Latest date"), ("latestCall", "Latest call"),
]
STOCK_PCT = {"Direction right %", "Inside 80% range %", "Mean |close error| %", "BUY avg net %", "BUY sum net %"}
README = [
    "Each row is one stock on one session: the forecast Quant Lab made from the previous close (evening before) and what the price did that day.",
    "Expected open / expected close / 80% range come from the forecast; entry, stop and target are the one-session BUY plan prices (shown for every call so WAIT and AVOID can be judged too).",
    "Direction right: the close moved the way P(up) said (up when P(up) >= 50%). Inside 80% range: the close landed inside the forecast's 10-90% band; about 8 in 10 should.",
    "Target reached / stop reached: the day's high or low touched the level, whatever the call. Above target % and below stop % say how far past the level the price went.",
    "Plan columns (BUY only): the limit buy fills at the open when the open is at or below the limit, else at the limit if the low reached it; stop first, then target (only when held from the open), else exit at the close. Net % is after charges and slippage, the same rule as the Quant Lab record.",
    "Outcome from 'scored' = the nightly run's stored resolution (split- and dividend-aware); 'daily bar' = computed here from the stored bar because the session was not scored yet.",
    "Hit rates on one day are noisy; the 95% CI on the Summary sheet says how noisy. Only the measured record over many sessions is a fair accuracy figure.",
]


def write_excel(path: Path, rows: list[dict], days: list[dict], stocks: list[dict], meta: dict, title_lines: list[str]) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    head_fill, head_font, note = PatternFill("solid", fgColor="1F3A5F"), Font(bold=True, color="FFFFFF"), Font(italic=True, color="555555")
    green, red, amber, grey = (PatternFill("solid", fgColor=c) for c in ("DDF1E4", "F9E0E0", "FBF0D9", "EDEDED"))

    def sheet(ws, cols, data, pct_cols, yn_cols=(), title=(), widths=None, colour=None):
        r0 = 1
        for line in title:
            ws.cell(row=r0, column=1, value=line).font = note
            r0 += 1
        if title:
            r0 += 1
        for j, (_, h) in enumerate(cols, 1):
            c = ws.cell(row=r0, column=j, value=h)
            c.fill, c.font = head_fill, head_font
            c.alignment = Alignment(wrap_text=True, vertical="center")
        for i, row in enumerate(data, 1):
            for j, (k, h) in enumerate(cols, 1):
                v = row.get(k)
                if h in yn_cols:
                    v = yn(v)
                c = ws.cell(row=r0 + i, column=j, value=v)
                if h in pct_cols and isinstance(v, (int, float)):
                    c.number_format = "0.00%"
                if h in yn_cols and v:
                    c.fill = green if v == "Yes" else red
                if colour:
                    fill = colour(k, row)
                    if fill:
                        c.fill = fill
                if h == "Verdict":
                    c.alignment = Alignment(wrap_text=True, vertical="top")
        for j in range(1, len(cols) + 1):
            ws.column_dimensions[get_column_letter(j)].width = (widths[j - 1] if widths and j - 1 < len(widths) else 12)
        ws.freeze_panes = ws.cell(row=r0 + 1, column=4)
        if data:
            ws.auto_filter.ref = f"A{r0}:{get_column_letter(len(cols))}{r0 + len(data)}"

    def row_colour(k, row):
        if k == "call":
            return {"BUY": green, "AVOID": red, "WAIT": grey}.get(row["call"])
        if k == "planExit" and row["call"] == "BUY":
            return {"target": green, "stop": red, "close": amber, "not filled": grey}.get(row["planExit"])
        return None

    row_widths = [11, 11, 12, 26, 22, 7, 8, 7, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 8, 9, 9, 9, 9, 9, 9, 9, 9, 9, 9, 8, 10, 9, 9, 10, 110]
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary by day"
    sheet(ws, DAY_COLS, days, DAY_PCT, title=title_lines, widths=[11, 11, 9, 7, 7, 7, 9, 10, 10, 10, 10, 10, 9, 9, 9, 9, 9, 9, 9, 9, 10, 9, 9, 9])
    sheet(wb.create_sheet("All days"), ROW_COLS, rows, PCT_COLS, YN_COLS, widths=row_widths, colour=row_colour)
    dates = sorted({r["date"] for r in rows})
    for d in dates[-MAX_DAY_SHEETS:]:
        sheet(wb.create_sheet(d), ROW_COLS, [r for r in rows if r["date"] == d], PCT_COLS, YN_COLS, widths=row_widths, colour=row_colour)
    sheet(wb.create_sheet("By stock"), STOCK_COLS, stocks, STOCK_PCT, widths=[12, 26, 22, 9, 10, 10, 10, 8, 8, 9, 8, 10, 10, 8, 8, 11, 9])
    ws_r = wb.create_sheet("Read me")
    ws_r.column_dimensions["A"].width = 150
    for i, line in enumerate(title_lines + [""] + README + ([""] + [f"Pending (forecast stored, no bar yet): {meta['pending']}"] if meta.get("pending") else []), 1):
        ws_r.cell(row=i, column=1, value=line).alignment = Alignment(wrap_text=True, vertical="top")
    if len(dates) > MAX_DAY_SHEETS:
        ws_r.cell(row=ws_r.max_row + 1, column=1, value=f"Only the last {MAX_DAY_SHEETS} days have their own sheet; every day is in 'All days'.")
    wb.save(path)


class Command(BaseCommand):
    help = "Day-after-day comparison of the Quant Lab next-session forecast with the actual prices, as one Excel (summary by day, all rows, one sheet per day, by stock)."

    def add_arguments(self, parser):
        parser.add_argument("--market", default="IN")
        parser.add_argument("--from", dest="date_from", help="First session (default: first stored forecast)")
        parser.add_argument("--to", dest="date_to", help="Last session (default: last completed session)")
        parser.add_argument("--calls", default="", help="Comma-separated calls to include, e.g. BUY or BUY,AVOID (default: all)")
        parser.add_argument("--out", help="Excel path (default <repo>/reports/forecast-vs-actual/TrdoMode-Forecast-vs-Actual-<from>_<to>.xlsx)")

    def handle(self, *args, **o):
        market = o["market"].upper()
        stored = SessionForecast.objects.filter(market=market).values_list("next_session", flat=True).distinct().order_by("next_session")
        stored = list(stored)
        if not stored:
            raise CommandError("No next-session forecast is stored yet. The nightly run creates one per session (forecast_next_session).")
        d_from = date.fromisoformat(o["date_from"]) if o["date_from"] else stored[0]
        d_to = date.fromisoformat(o["date_to"]) if o["date_to"] else max(last_completed_session(market), stored[0])
        sessions = [d for d in stored if d_from <= d <= d_to]
        if not sessions:
            raise CommandError(f"No stored forecast between {d_from} and {d_to}. Sessions with a forecast: {', '.join(d.isoformat() for d in stored)}")
        calls = {c.strip().upper() for c in o["calls"].split(",") if c.strip()} or None

        rows, meta = build_rows(market, sessions, calls, self.stdout.write)
        if not rows:
            raise CommandError("Forecasts exist for the range but no session has a stored bar yet (ingest_history runs in the nightly job).")
        days, stocks = summarise_days(rows), summarise_stocks(rows)

        out_dir = Path(settings.BASE_DIR).parent / "reports" / "forecast-vs-actual"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = Path(o["out"]) if o["out"] else out_dir / f"TrdoMode-Forecast-vs-Actual-{sessions[0]}_{sessions[-1]}.xlsx"
        n_dir = sum(1 for r in rows if r["directionRight"])
        lo, hi = wilson(n_dir, len(rows))
        buys = [r for r in rows if r["call"] == "BUY"]
        filled = [r for r in buys if r["planFilled"]]
        wins = sum(1 for r in filled if (r["planNetPct"] or 0) > 0)
        title = [
            f"TrdoMode forecast vs actual, {market}: sessions {sessions[0]} to {sessions[-1]} ({len(days)} day(s), {len(rows)} stock-days)" + (f", calls {','.join(sorted(calls))}" if calls else ""),
            f"Direction right {n_dir / len(rows):.1%} (95% CI {lo:.0%}-{hi:.0%}); close inside the 80% range {sum(1 for r in rows if r['insideRange']) / len(rows):.1%}; "
            f"mean |close error| {sum(abs(r['closeErrorPct'] or 0) for r in rows) / len(rows):.2%}.",
            f"BUY plans: {len(buys)} calls, {len(filled)} filled, target first {sum(1 for r in filled if r['planExit'] == 'target')}, stop {sum(1 for r in filled if r['planExit'] == 'stop')}, "
            f"win rate {wins / len(filled):.1%} , average net {sum(r['planNetPct'] or 0 for r in filled) / len(filled):+.2%} per filled plan, sum {sum(r['planNetPct'] or 0 for r in filled):+.2%}."
            if filled else f"BUY plans: {len(buys)} calls, none filled.",
        ]
        write_excel(path, rows, days, stocks, meta, title)
        csv_path = path.with_suffix(".csv")
        with csv_path.open("w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow([h for _, h in ROW_COLS])
            for r in rows:
                w.writerow([yn(r.get(k)) if h in YN_COLS else r.get(k) for k, h in ROW_COLS])

        for line in title:
            self.stdout.write(line)
        self.stdout.write("")
        self.stdout.write(f"{'Date':<11}{'N':>5}{'BUY':>5}{'Dir right':>10}{'In range':>10}{'BUY filled':>11}{'Target':>7}{'Stop':>6}{'Win %':>7}{'Avg net':>9}{'Sum net':>9}{'NIFTY':>8}")
        for d in days:
            self.stdout.write(f"{d['date']:<11}{d['forecasts']:>5}{d['buy']:>5}{pct(d['directionRightPct'], sign=False):>10}{pct(d['insideRangePct'], sign=False):>10}"
                              f"{d['buyFilled']:>11}{d['buyTargetFirst']:>7}{d['buyStop']:>6}{pct(d['buyWinPct'], sign=False):>7}{pct(d['buyAvgNetPct'], 2):>9}{pct(d['buySumNetPct'], 2):>9}{pct(d['nifty50Pct']):>8}")
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(f"Written: {path}  (+ {csv_path.name})"))

"""Nightly data-quality report for the stored daily history. Prints a table and writes JSON for the dashboard.

Every count is a known defect class; the goal is zero on every row marked FAIL. Nothing is modified.
Output: reports/data-quality/dq-<date>.json and reports/data-quality/latest.json (path overridable).
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta

from django.core.management.base import BaseCommand
from django.db import connection
from django.db.models import Count, Max, Q

from apps.marketdata.adjustments import ADJUST_TYPE, SPLIT_TYPES, parse_factor
from apps.marketdata.calendar import SPECIAL_SESSIONS, is_trading_day, spec, today_local
from apps.marketdata.models import CorporateAction, DailyBar, Instrument, MarketHoliday
from apps.marketdata.sqlutil import date_add_expr, is_weekend_expr

UNIVERSE = Q(is_active=True) | Q(in_research=True)


def _one(sql: str, params=()) -> tuple:
    with connection.cursor() as c:
        c.execute(sql, params)
        return c.fetchone()


class Command(BaseCommand):
    help = "Data-quality scan of stored daily bars: phantom bars, non-session bars, unexplained gaps, stale data, holiday coverage."

    def add_arguments(self, parser):
        parser.add_argument("--market", default="IN")
        parser.add_argument("--out-dir", default=os.path.join("..", "reports", "data-quality"))

    def handle(self, *args, market, out_dir, **o):
        today = today_local(market)
        checks: list[dict] = []

        def check(key: str, label: str, value, fail_if, detail: str = "", level: str = "FAIL"):
            bad = fail_if(value)
            checks.append({"key": key, "label": label, "value": value, "status": level if bad else "PASS", "detail": detail})

        eq = Instrument.objects.filter(UNIVERSE, market=market, kind="EQ").exclude(status="DELISTED")
        eq_ids = list(eq.values_list("pk", flat=True))
        ph = _one("""select count(*), count(distinct b.date) from marketdata_dailybar b join marketdata_instrument i on i.id=b.instrument_id
                     where i.market=%s and i.kind='EQ' and b.volume=0 and b.open=b.high and b.high=b.low and b.low=b.close""", [market])
        check("phantom", "Phantom bars (equity, zero volume, flat prices)", ph[0], lambda v: v > 0, f"on {ph[1]} dates; remove with clean_phantom_bars --apply")
        special = sorted(d.isoformat() for d in SPECIAL_SESSIONS.get(spec(market).holiday_exchange, {}))
        with connection.cursor() as c:
            c.execute(f"""select b.date, count(*) from marketdata_dailybar b join marketdata_instrument i on i.id=b.instrument_id
                         where i.market=%s and {is_weekend_expr('b.date')} group by b.date""", [market])
            wk_rows = [(str(d), n) for d, n in c.fetchall()]
        wk_bad = [(d, n) for d, n in wk_rows if d not in special]
        check("weekend", "Bars dated on a weekend that is not a declared special session", sum(n for _, n in wk_bad), lambda v: v > 0,
              ("; ".join(f"{d}: {n}" for d, n in wk_bad[:6]) + (f"; declared special sessions kept: {', '.join(special)}" if special else "")).strip("; "))
        hol = list(MarketHoliday.objects.values_list("date", flat=True))
        nh = DailyBar.objects.filter(instrument__market=market, date__in=hol).count() if hol else 0
        check("holidayBars", "Bars dated on a loaded exchange holiday", nh, lambda v: v > 0)
        zv = _one("""select count(*) from marketdata_dailybar b join marketdata_instrument i on i.id=b.instrument_id
                     where i.market=%s and i.kind='EQ' and b.volume=0 and not (b.open=b.high and b.high=b.low and b.low=b.close)""", [market])
        check("zeroVolMoved", "Zero-volume equity bars that still moved price", zv[0], lambda v: v > 0, "vendor volume missing; prices kept", level="WARN")
        locked = _one("""select count(*) from marketdata_dailybar b join marketdata_instrument i on i.id=b.instrument_id
                         where i.market=%s and i.kind='EQ' and b.volume>0 and b.high=b.low and b.date >= %s""", [market, (today - timedelta(days=365)).isoformat()])
        check("limitLocked", "Limit-locked sessions in the last year (high = low, volume > 0)", locked[0], lambda v: False, "real sessions; flagged CIRCUIT_LOCKED by the forecaster", level="INFO")

        # Unexplained >40% one-day moves: no SPLIT/BONUS/ADJUST within three days.
        with connection.cursor() as c:
            c.execute(f"""
              with b as (select instrument_id, date, open, close, lag(close) over (partition by instrument_id order by date) pc from marketdata_dailybar)
              select i.symbol, b.date, b.pc, b.open, b.close from b join marketdata_instrument i on i.id=b.instrument_id
              where b.pc is not null and abs(b.close/b.pc-1) > 0.4 and i.market=%s and i.kind='EQ' and (i.is_active = TRUE or i.in_research = TRUE) and i.status<>'DELISTED'
                and not exists (select 1 from marketdata_corporateaction a where a.instrument_id=b.instrument_id and a.type in ('SPLIT','BONUS','ADJUST')
                                and a.ex_date between {date_add_expr('b.date', -3)} and {date_add_expr('b.date', 3)})
              order by b.date""", [market])
            gaps = [{"symbol": r[0], "date": str(r[1]), "prevClose": r[2], "open": r[3], "close": r[4], "move": round(r[4] / r[2] - 1, 3)} for r in c.fetchall()]
        check("unexplainedGaps", "Unexplained >40% one-day moves (no split/bonus/manual adjustment)", len(gaps), lambda v: v > 0, "; ".join(f"{g['symbol']} {g['date']} {g['move']:+.0%}" for g in gaps[:8]))

        # ADJUST factors the vendor has since fixed itself (gap gone in raw data -> double adjustment risk).
        stale_adj = []
        for a in CorporateAction.objects.filter(type=ADJUST_TYPE, instrument__market=market).select_related("instrument"):
            prev = DailyBar.objects.filter(instrument=a.instrument, date__lt=a.ex_date).order_by("-date").values_list("close", flat=True).first()
            nxt = DailyBar.objects.filter(instrument=a.instrument, date__gte=a.ex_date).order_by("date").values_list("open", flat=True).first()
            if prev and nxt and abs(nxt / prev - 1) < 0.2:
                stale_adj.append(f"{a.instrument.symbol} {a.ex_date} x{a.ratio}")
        check("adjustNoLongerNeeded", "Manual adjustments whose raw gap has disappeared (vendor fixed; remove the row)", len(stale_adj), lambda v: v > 0, "; ".join(stale_adj))

        # Freshness and depth.
        last = DailyBar.objects.filter(instrument__market=market).aggregate(mx=Max("date"))["mx"]
        missing_last = [s for s, mx in eq.annotate(mx=Max("daily_bars__date")).values_list("symbol", "mx") if mx != last]
        check("missingLastSession", f"Universe stocks without a bar on the latest session ({last})", len(missing_last), lambda v: v > 0, ", ".join(missing_last[:10]), level="WARN")
        thin = eq.annotate(n=Count("daily_bars")).filter(n__lt=500).count()
        check("thinHistory", "Universe stocks with under 500 bars (skipped by the forecaster)", thin, lambda v: False, level="INFO")

        # Holiday calendar coverage: the table must reach beyond the next 45 days.
        max_hol = max(hol) if hol else None
        horizon = today + timedelta(days=45)
        check("holidayCoverage", "Holiday calendar covers the next 45 days", max_hol.isoformat() if max_hol else None,
              lambda v: (max_hol is None) or (max_hol < horizon), f"latest holiday loaded {max_hol}; load next year's official NSE list" if max_hol and max_hol < horizon else "")
        # Dividends present but (by design) not applied to stored prices: informational.
        ndiv = CorporateAction.objects.filter(type="DIVIDEND", instrument__in=eq_ids).count()
        check("dividendsStored", "Dividend records available for total-return adjustment", ndiv, lambda v: False, level="INFO")
        # Forecasts targeting a non-session.
        from apps.quant.models import SessionForecast
        bad_next = sum(1 for d in SessionForecast.objects.filter(market=market, resolved_at__isnull=True).values_list("next_session", flat=True).distinct() if not is_trading_day(d, market))
        check("forecastNonSession", "Unresolved forecasts whose target date is not a session", bad_next, lambda v: v > 0)

        fails = [c for c in checks if c["status"] == "FAIL"]
        for c in checks:
            style = self.style.ERROR if c["status"] == "FAIL" else (self.style.WARNING if c["status"] == "WARN" else self.style.SUCCESS)
            self.stdout.write(f"{style(c['status']):5s} {c['label']}: {c['value']}" + (f"  ({c['detail']})" if c["detail"] else ""))
        self.stdout.write(("FAIL " if fails else "OK ") + f"{len(fails)} failing checks of {len(checks)}")
        out = {"market": market, "date": today.isoformat(), "lastBar": last.isoformat() if last else None, "checks": checks, "unexplainedGaps": gaps, "failing": len(fails)}
        os.makedirs(out_dir, exist_ok=True)
        for name in (f"dq-{today.isoformat()}.json", "latest.json"):
            with open(os.path.join(out_dir, name), "w", encoding="utf-8") as fh:
                json.dump(out, fh, indent=1, default=str)

"""Remove vendor placeholder bars and non-session bars from the stored daily history.

Dry run by default: prints what would go. `--apply` deletes, after writing every removed row to a JSON backup under
reports/autopilot/, and records a SyncRun so cached datasets rebuild.

Rules (each is reported separately):
  R1 phantom   equity bar with zero volume and four identical prices (the vendor had no data that day)
  R2 session   bar dated on a weekend or on a loaded exchange holiday (Muhurat sessions on weekends included)
  R3 spike     a single equity bar that moves >40% away from its neighbours and straight back, with no split,
               bonus or manual adjustment within three days (a bad print)
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta

from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.utils import timezone

from apps.marketdata.adjustments import ADJUST_TYPE, SPLIT_TYPES, is_phantom_bar
from apps.marketdata.calendar import is_trading_day
from apps.marketdata.models import CorporateAction, DailyBar, Instrument, SyncRun
from apps.marketdata.sqlutil import is_weekend_expr

try:
    from apps.core.audit import audit
except Exception:  # pragma: no cover - audit is optional here
    def audit(*a, **k):
        return None


class Command(BaseCommand):
    help = "Delete phantom (flat, zero-volume), non-session and single-bar-spike daily bars. Dry run unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--market", default="IN")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--out", default=None, help="Backup JSON path (default reports/autopilot/deleted-bars-<ts>.json)")

    def handle(self, *args, market, apply, out, **o):
        insts = {i.pk: i for i in Instrument.objects.filter(market=market)}
        actions: dict[int, list[date]] = {}
        for inst_id, ex in CorporateAction.objects.filter(instrument_id__in=insts, type__in=SPLIT_TYPES + (ADJUST_TYPE,)).values_list("instrument_id", "ex_date"):
            actions.setdefault(inst_id, []).append(ex)
        victims: dict[str, list[dict]] = {"R1 phantom": [], "R2 session": [], "R3 spike": []}
        seen: set[int] = set()
        # A weekend date on which at least half the equity universe traded was a real special session (for example
        # the Union Budget Saturday). Keep it and say so; sparse weekend dates (Muhurat hour, vendor noise) go.
        keep_weekend: set[date] = set()
        with connection.cursor() as c:
            c.execute(f"""select b.date, sum(case when b.volume>0 then 1 else 0 end) from marketdata_dailybar b join marketdata_instrument i on i.id=b.instrument_id
                         where i.market=%s and i.kind='EQ' and {is_weekend_expr('b.date')} group by b.date""", [market])
            weekend_dates = [(date.fromisoformat(d) if isinstance(d, str) else d, real or 0) for d, real in c.fetchall()]
            for d, real in weekend_dates:
                # Denominator: equities that traded during the preceding week (the live universe at the time).
                c.execute("""select count(distinct b.instrument_id) from marketdata_dailybar b join marketdata_instrument i on i.id=b.instrument_id
                             where i.market=%s and i.kind='EQ' and b.volume>0 and b.date >= %s and b.date < %s""", [market, (d - timedelta(days=7)).isoformat(), d.isoformat()])
                n_eq = max(1, c.fetchone()[0])
                if real >= 0.6 * n_eq and not is_trading_day(d, market):
                    keep_weekend.add(d)
                    self.stdout.write(self.style.WARNING(f"{d}: {real} stocks traded on a weekend; kept as a special session (add it to calendar.SPECIAL_SESSIONS)"))

        def take(rule: str, inst: Instrument, row: tuple):
            if row[0] in seen:
                return
            seen.add(row[0])
            victims[rule].append({"id": row[0], "symbol": inst.symbol, "date": row[1].isoformat(), "open": row[2], "high": row[3], "low": row[4], "close": row[5], "volume": row[6]})

        for inst in insts.values():
            rows = list(DailyBar.objects.filter(instrument=inst).order_by("date").values_list("id", "date", "open", "high", "low", "close", "volume"))
            if not rows:
                continue
            for r in rows:
                if is_phantom_bar(inst.kind, r[2], r[3], r[4], r[5], r[6]):
                    take("R1 phantom", inst, r)
                elif not is_trading_day(r[1], market) and r[1] not in keep_weekend:
                    take("R2 session", inst, r)
            if inst.kind != "EQ":
                continue
            near = actions.get(inst.pk, [])
            for k in range(1, len(rows) - 1):
                prev_c, c, next_c = rows[k - 1][5], rows[k][5], rows[k + 1][5]
                if not (prev_c and c and next_c):
                    continue
                up, back = c / prev_c - 1, next_c / c - 1
                if abs(up) > 0.4 and abs(back) > 0.4 and (up > 0) != (back > 0) and abs(next_c / prev_c - 1) < 0.2:
                    d = rows[k][1]
                    if not any(abs((ex - d).days) <= 3 for ex in near):
                        take("R3 spike", inst, rows[k])

        total = sum(len(v) for v in victims.values())
        for rule, rows_ in victims.items():
            dates = sorted({r["date"] for r in rows_})
            self.stdout.write(f"{rule}: {len(rows_)} bars across {len({r['symbol'] for r in rows_})} instruments and {len(dates)} dates")
            for r in rows_[:5]:
                self.stdout.write(f"    {r['symbol']:12s} {r['date']} o={r['open']} h={r['high']} l={r['low']} c={r['close']} v={r['volume']}")
            if len(rows_) > 5:
                self.stdout.write(f"    ... {len(rows_) - 5} more")
        if not apply:
            self.stdout.write(self.style.WARNING(f"Dry run: {total} bars would be deleted. Re-run with --apply."))
            return
        if not total:
            self.stdout.write(self.style.SUCCESS("Nothing to delete."))
            return
        ts = timezone.now().strftime("%Y%m%d-%H%M%S")
        path = out or os.path.join("..", "reports", "autopilot", f"deleted-bars-{ts}.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"deletedAt": timezone.now().isoformat(), "market": market, "rules": victims}, fh, indent=1)
        ids = [r["id"] for v in victims.values() for r in v]
        with transaction.atomic():
            deleted = 0
            for i in range(0, len(ids), 900):
                deleted += DailyBar.objects.filter(id__in=ids[i:i + 900]).delete()[0]
            SyncRun.objects.create(kind="clean", source="audit", rows=deleted, ok=True, finished_at=timezone.now(),
                                   message=f"clean_phantom_bars removed {deleted} bars; backup {path}")
        audit("marketdata.clean_phantom_bars", target=market, data={"deleted": deleted, "backup": path, "byRule": {k: len(v) for k, v in victims.items()}})
        self.stdout.write(self.style.SUCCESS(f"Deleted {deleted} bars. Backup: {path}"))

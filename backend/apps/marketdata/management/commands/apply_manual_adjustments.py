"""Record manual price-adjustment factors (ADJUST corporate actions) for events the vendor never adjusted.

Each row scales every stored bar *before* its ex-date when a series is built (see adjustments.apply_manual); the
database keeps the raw vendor prices. Factors were measured as open on the ex-date / close of the previous session,
and replaced by the exact ratio where the event is a known split or bonus.

Dry run prints the before/after gap at each ex-date. `--apply` writes the rows (idempotent) and records a SyncRun.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.marketdata.adjustments import ADJUST_TYPE, apply_manual
from apps.marketdata.models import CorporateAction, DailyBar, Instrument, SyncRun

# (symbol, ex_date, factor, reason). Audit of 2026-12-02 over the whole stored history (>40% one-day moves with no
# split/bonus recorded within three days).
MANUAL: list[tuple[str, date, float, str]] = [
    ("CGCL", date(2024, 1, 1), 0.25, "missed-split"),       # 769.65 -> 191.20 open: 4-for-1 (bonus + split), vendor series unadjusted before 2024
    ("GPIL", date(2024, 1, 1), 0.20, "missed-split"),       # 756.85 -> 151.60 open: 5-for-1 split
    ("MOTILALOFS", date(2024, 1, 1), 0.25, "missed-split"), # 1240.85 -> 310.21 open: 3:1 bonus (4x shares)
    ("TMPV", date(2025, 10, 14), 0.605373, "demerger"),     # Tata Motors PV/CV demerger: 660.75 -> 400.00 open
    ("VEDL", date(2026, 4, 30), 0.374224, "demerger"),      # Vedanta demerger: 773.60 -> 289.50 open
    ("HEGAM", date(2026, 9, 7), 0.357020, "demerger"),      # HEG demerger: 728.25 -> 260.00 open
]


class Command(BaseCommand):
    help = "Write ADJUST corporate actions for demergers and vendor-missed splits. Dry run unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, apply, **o):
        written = 0
        for symbol, ex, factor, reason in MANUAL:
            inst = Instrument.objects.filter(symbol=symbol, market="IN").first()
            if inst is None:
                self.stdout.write(self.style.WARNING(f"{symbol}: instrument not found, skipped"))
                continue
            rows = list(DailyBar.objects.filter(instrument=inst, date__range=(ex - timedelta(days=10), ex + timedelta(days=3))).order_by("date").values_list("date", "open", "high", "low", "close", "volume"))
            before = [r for r in rows if r[0] < ex]
            after = [r for r in rows if r[0] >= ex]
            if not before or not after:
                self.stdout.write(self.style.WARNING(f"{symbol}: no bars around {ex}, skipped"))
                continue
            raw_gap = after[0][4] / before[-1][4] - 1
            existing = CorporateAction.objects.filter(instrument=inst, ex_date=ex, type=ADJUST_TYPE).first()
            if apply:
                with transaction.atomic():
                    _, created = CorporateAction.objects.update_or_create(
                        instrument=inst, ex_date=ex, type=ADJUST_TYPE,
                        defaults={"ratio": f"{factor:.6f}", "amount": None, "source": f"audit:{reason}"},
                    )
                written += int(created)
            adj_rows, applied = apply_manual(rows, inst) if (apply or existing) else (
                [(r[0], r[1] * factor, r[2] * factor, r[3] * factor, r[4] * factor, r[5] / factor) if r[0] < ex else r for r in rows], [{"factor": factor}])
            adj_before = [r for r in adj_rows if r[0] < ex]
            adj_gap = after[0][4] / adj_before[-1][4] - 1
            state = "written" if apply else ("already stored" if existing else "dry run")
            self.stdout.write(f"{symbol:12s} {ex} x{factor:<9.6f} {reason:13s} close gap {raw_gap:+.1%} -> {adj_gap:+.1%}  [{state}]")
        if apply:
            SyncRun.objects.create(kind="adjust", source="audit", rows=max(1, written), ok=True, finished_at=timezone.now(),
                                   message=f"apply_manual_adjustments: {written} new ADJUST rows ({len(MANUAL)} defined)")
            self.stdout.write(self.style.SUCCESS(f"{written} new ADJUST rows written ({len(MANUAL)} defined)."))
        else:
            self.stdout.write(self.style.WARNING("Dry run. Re-run with --apply to store the factors."))

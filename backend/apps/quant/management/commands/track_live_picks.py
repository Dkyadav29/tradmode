"""Picks tracker: which stocks the system said to BUY for a session, at what prices, whether each price was reached,
and if not why (from the tape). Thin wrapper over apps.quant.live_tracker (also used by the Super Admin UI).

Run from backend/ during the session (live) or any time after it (the whole day's prices against the plan):
    python manage.py track_live_picks [--market IN] [--date YYYY-MM-DD] [--symbols A B] [--no-ai] [--out-dir DIR] [--quiet]
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.quant import live_tracker as LT


class Command(BaseCommand):
    help = LT.__doc__.splitlines()[0]

    def add_arguments(self, parser):
        parser.add_argument("--market", default="IN")
        parser.add_argument("--date", help="Session to track (default: today if it is a trading day, else the last completed session)")
        parser.add_argument("--symbols", nargs="*", help="Only these stocks")
        parser.add_argument("--no-ai", action="store_true", help="Skip the daily-picks AI swing picks")
        parser.add_argument("--out-dir", help="Default <repo>/reports/live-tracker/<session>")
        parser.add_argument("--workers", type=int, default=4)
        parser.add_argument("--quiet", action="store_true", help="Only the summary lines, no table")

    def handle(self, *args, **o):
        market = o["market"].upper()
        session = date.fromisoformat(o["date"]) if o["date"] else LT.default_session(market)
        try:
            report = LT.run(market, session, symbols=o["symbols"], include_ai=not o["no_ai"],
                            out_dir=Path(o["out_dir"]) if o["out_dir"] else None, workers=o["workers"], log=self.stdout.write)
        except LT.NoSession as e:
            self.stdout.write(self.style.WARNING(str(e)))
            return
        except Exception as e:
            raise CommandError(str(e))

        pct, label = LT.pct, LT.STATUS_LABEL
        for line in report["lines"]:
            self.stdout.write(line)
        if not o["quiet"]:
            self.stdout.write("")
            self.stdout.write(f"{'Stock':<12}{'Entry':>10}{'Stop':>10}{'Target':>10}{'Open':>10}{'High':>10}{'Low':>10}{'Last':>10}{'Day':>8}  "
                              f"{'Status':<14}{'Net':>8}{'AboveTgt':>9}{'Worst':>8}  {'Scorer':<24}Why")
            for r in report["plans"]:
                why = " ".join(r["reasons"])
                self.stdout.write(f"{r['symbol']:<12}{r['entry']:>10}{r['stop']:>10}{r['target']:>10}{(r['open'] or '-'):>10}{(r['high'] or '-'):>10}"
                                  f"{(r['low'] or '-'):>10}{(r['last'] or '-'):>10}{pct(r['dayPct']):>8}  {label.get(r['status'], r['status']):<14}"
                                  f"{pct(r['netPct'], 2):>8}{pct(r['aboveTargetPct']):>9}{pct(r['worstPct']):>8}  {(r['scorerOutcome'] or '-'):<24}"
                                  f"{why[:150]}{'...' if len(why) > 150 else ''}")
            if report["swing"]:
                self.stdout.write("")
                self.stdout.write(f"AI swing picks from {report['swingAsOf']} ({report['swingHorizon']} sessions):")
                self.stdout.write(f"{'Stock':<12}{'Entry':>10}{'Stop':>10}{'Target':>10}{'Last':>10}{'Day':>8}{'Since':>8}{'Best':>8}{'Worst':>8}{'ToTgt':>8}  {'Status':<12}Why")
                for r in report["swing"]:
                    why = " ".join(r["reasons"])
                    self.stdout.write(f"{r['symbol']:<12}{r['entry']:>10}{r['stop']:>10}{r['target']:>10}{(r['last'] or '-'):>10}{pct(r['dayPct']):>8}"
                                      f"{pct(r['grossPct']):>8}{pct(r['bestPct']):>8}{pct(r['worstPct']):>8}{pct(r['toTargetPct']):>8}  "
                                      f"{label.get(r['status'], r['status']):<12}{why[:130]}{'...' if len(why) > 130 else ''}")
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("Written: " + "; ".join(f"{k}: {v}" for k, v in report["files"].items())))

"""Self-learning loop: verify yesterday's published plans, learn from the whole memory, publish tomorrow's plan as Excel.

Run from backend/ after the EOD ingest and forecast (the nightly script does this):
    python manage.py learn_and_predict [--market IN] [--forecast] [--verify-only] [--session YYYY-MM-DD] [--out-dir DIR]

  default          1. verify every published plan whose session has closed (writes outcome + reasons into PlanLesson)
                   2. publish the plan for the next session from the stored forecast, adjusted by the memory
                   3. write reports/tomorrow/TrdoMode-Tomorrow-<session>.xlsx and append reports/tomorrow/memory.md
  --forecast       if no forecast exists for the next session yet, run forecast_next_session first (universe all)
  --session D      backfill: publish the plan for a past session D from the forecast stored for it, using only what
                   was known before D, then verify it (used to seed the memory from stored history)
  --verify-only    only step 1 (and the journal)
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.quant import learning as L
from apps.quant import live_tracker as LT
from apps.quant.models import PlanLesson


class Command(BaseCommand):
    help = "Verify yesterday's published BUY plans, learn from the memory, and publish tomorrow's entry / stop-loss / take-profit plan as Excel."

    def add_arguments(self, parser):
        parser.add_argument("--market", default="IN")
        parser.add_argument("--forecast", action="store_true", help="Run forecast_next_session first when the next session has no forecast yet")
        parser.add_argument("--verify-only", action="store_true")
        parser.add_argument("--session", help="Backfill a past session (YYYY-MM-DD) from its stored forecast, then verify it")
        parser.add_argument("--out-dir", help="Default <repo>/reports/tomorrow")
        parser.add_argument("--quiet", action="store_true")

    def handle(self, *args, **o):
        market = o["market"].upper()
        out_dir = Path(o["out_dir"]) if o["out_dir"] else L.default_out_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        log = self.stdout.write
        plan = None
        try:
            if o["session"]:
                plan = L.predict(market, session=date.fromisoformat(o["session"]), log=log)
            verified = L.verify_pending(market, log=log)
            if not o["session"] and not o["verify_only"]:
                plan = L.predict(market, forecast_if_missing=o["forecast"], log=log)
        except L.NoForecast as e:
            verified = verified if "verified" in locals() else []
            self.stdout.write(self.style.WARNING(str(e)))
            if not verified:
                return
        if plan:
            try:
                path = L.write_outputs(market, plan["session"], verified, note="backfill" if o["session"] else "nightly", out_dir=out_dir, counts=(plan["created"], plan["kept"]))
            except PermissionError:
                raise CommandError(f"Close the Excel file first: {L.xlsx_path(plan['session'], out_dir)}")
            pct = LT.pct
            if not o["quiet"]:
                self.stdout.write("")
                self.stdout.write(f"Plan for {plan['session']} (from the {plan['asOf']} close):")
                self.stdout.write(f"{'Stock':<12}{'Call':<6}{'Tier':<8}{'P(up)':>6}{'Prev':>10}{'Entry':>10}{'Stop':>10}{'Target':>10}{'Risk':>7}{'Reward':>8}  Memory")
                for r in plan["rows"]:
                    risk, reward = 1 - r["stop"] / r["entry"], r["target"] / r["entry"] - 1
                    self.stdout.write(f"{r['symbol']:<12}{r['call']:<6}{r['tier']:<8}{r['probUp']:>6.2f}{r['prevClose']:>10}{r['entry']:>10}{r['stop']:>10}{r['target']:>10}"
                                      f"{pct(risk, sign=False):>7}{pct(reward, sign=False):>8}  {(' '.join(r['notes']))[:120]}")
            self.stdout.write("")
            self.stdout.write(self.style.SUCCESS(f"Written: {path}; journal: {out_dir / 'memory.md'}"))
        else:
            L.append_journal(out_dir / "memory.md", None, verified, L.memory(market), note="verify only")
            self.stdout.write(self.style.SUCCESS(f"Verified {len(verified)} plan(s); journal: {out_dir / 'memory.md'}"))

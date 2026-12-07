import json
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from apps.aimonitor.tracking import record_picks
from apps.marketdata.calendar import now_local


class Command(BaseCommand):
    help = "Store every AI model forecast from a daily picks file (scripts/daily-picks) for Super Admin tracking. Never overwrites."

    def add_arguments(self, parser):
        parser.add_argument("picks", help="Path to picks.json produced by scripts/daily-picks")
        parser.add_argument("--market", default="IN")
        parser.add_argument("--force", action="store_true", help="Record even if the session's close is not final yet")

    def handle(self, *args, **o):
        try:
            with open(o["picks"], encoding="utf-8") as f:
                picks = json.load(f)
        except (OSError, ValueError) as e:
            raise CommandError(f"Cannot read {o['picks']}: {e}")
        as_of = date.fromisoformat(picks["asOf"])
        now = now_local(o["market"])
        # Forecasts from an unfinished session would use a part-day price as the entry; only track final closes.
        if as_of == now.date() and now.time().hour < 16 and not o["force"]:
            raise CommandError(f"{as_of} is today's session and the close is not final until 16:00. Use --force to record anyway.")
        run = record_picks(picks, market=o["market"])
        self.stdout.write(self.style.SUCCESS(f"Recorded {run.created} new predictions for {run.as_of} ({run.skipped} already recorded, kept unchanged)."))

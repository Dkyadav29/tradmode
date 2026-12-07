from django.core.management.base import BaseCommand

from apps.marketdata.fundamentals import ingest_fundamentals


class Command(BaseCommand):
    help = "Fetch quarterly/annual statements and valuation ratios for the app + research universe (Yahoo fundamentals; development source)."

    def add_arguments(self, parser):
        parser.add_argument("--market", default="IN")
        parser.add_argument("--symbols", nargs="*")
        parser.add_argument("--max-age-days", type=int, default=7, help="Skip stocks refreshed within this many days (0 = refresh all)")
        parser.add_argument("--workers", type=int, default=2)

    def handle(self, *args, **o):
        run = ingest_fundamentals(symbols=o["symbols"], market=o["market"].upper(), max_age_days=o["max_age_days"], workers=o["workers"])
        style = self.style.SUCCESS if run.ok else self.style.WARNING
        self.stdout.write(style(f"{run.message} ({run.rows} statement periods stored)"))

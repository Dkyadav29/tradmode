from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.marketdata.ingest import ingest_history


class Command(BaseCommand):
    help = "Download end-of-day history (and corporate actions) from the configured market-data source."

    def add_arguments(self, parser):
        parser.add_argument("--symbols", nargs="*", help="Limit to these app symbols")
        parser.add_argument("--years", type=int, default=settings.HISTORY_YEARS)
        parser.add_argument("--full", action="store_true", help="Re-download the whole window instead of the last few sessions")
        parser.add_argument("--workers", type=int, default=4)

    def handle(self, *args, **o):
        self.stdout.write(f"Ingesting daily history from '{settings.MARKET_DATA_SOURCE}' ({o['years']}y)…")
        run = ingest_history(symbols=o["symbols"], years=o["years"], full=o["full"], workers=o["workers"])
        self.stdout.write(f"{run.rows} daily bars written.")
        if run.message:
            self.stderr.write(run.message)
        if not run.ok and not run.rows:
            raise CommandError("History ingest failed")
        self.stdout.write(self.style.SUCCESS("Done." if run.ok else "Done with errors (see above)."))

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.marketdata.ingest import ingest_intraday


class Command(BaseCommand):
    help = "Download recent 1-minute bars from the configured market-data source."

    def add_arguments(self, parser):
        parser.add_argument("--symbols", nargs="*")
        parser.add_argument("--days", type=int, default=7, help="Calendar days of 1-minute bars (Yahoo: max 7)")
        parser.add_argument("--workers", type=int, default=6)

    def handle(self, *args, **o):
        self.stdout.write(f"Ingesting 1-minute bars from '{settings.MARKET_DATA_SOURCE}' ({o['days']}d)…")
        run = ingest_intraday(symbols=o["symbols"], days=o["days"], workers=o["workers"])
        self.stdout.write(f"{run.rows} minute bars written.")
        if run.message:
            self.stderr.write(run.message)
        if not run.ok and not run.rows:
            raise CommandError("Intraday ingest failed")
        self.stdout.write(self.style.SUCCESS("Done." if run.ok else "Done with errors (see above)."))

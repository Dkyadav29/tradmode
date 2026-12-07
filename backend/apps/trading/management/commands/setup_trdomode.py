from datetime import date

from django.core.management import call_command
from django.core.management.base import BaseCommand

from apps.trading.charges import DEFAULT_CHARGE_CONFIG
from apps.trading.models import ChargeSchedule


class Command(BaseCommand):
    help = "First-time setup: seed instruments and the default charge schedule, then load market data."

    def add_arguments(self, parser):
        parser.add_argument("--skip-data", action="store_true", help="Don't download market data")

    def handle(self, *args, **o):
        call_command("seed_instruments", stdout=self.stdout)
        if not ChargeSchedule.objects.exists():
            ChargeSchedule.objects.create(
                name=DEFAULT_CHARGE_CONFIG["profileName"],
                rates=DEFAULT_CHARGE_CONFIG,
                effective_from=date(2026, 1, 1),
                source_note="Illustrative example values carried over from the frontend. Verify against your broker's current schedule.",
            )
            self.stdout.write("Default charge schedule created (example values — review in /admin).")
        if not o["skip_data"]:
            call_command("ingest_history", stdout=self.stdout, stderr=self.stderr)
            call_command("ingest_intraday", stdout=self.stdout, stderr=self.stderr)
            call_command("ingest_news", stdout=self.stdout, stderr=self.stderr)
            from apps.marketdata.ingest import ingest_bars5m

            run = ingest_bars5m()
            self.stdout.write(f"{run.rows} five-minute bars stored.")
        self.stdout.write(self.style.SUCCESS("TrdoMode backend is ready."))

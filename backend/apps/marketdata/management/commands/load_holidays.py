import csv
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from apps.marketdata.calendar import clear_holiday_cache
from apps.marketdata.models import MarketHoliday


class Command(BaseCommand):
    help = (
        "Load exchange trading holidays from a CSV with columns: date (YYYY-MM-DD), name[, exchange]. "
        "Use the official list published by NSE each December."
    )

    def add_arguments(self, parser):
        parser.add_argument("csv_path")
        parser.add_argument("--exchange", default="NSE")
        parser.add_argument("--replace-year", type=int, help="Delete existing holidays for this year first")

    def handle(self, *args, csv_path, exchange, replace_year, **o):
        try:
            fh = open(csv_path, newline="", encoding="utf-8-sig")
        except OSError as e:
            raise CommandError(str(e))
        if replace_year:
            MarketHoliday.objects.filter(exchange=exchange, date__year=replace_year).delete()
        n = 0
        with fh:
            for row in csv.DictReader(fh):
                d = date.fromisoformat(row["date"].strip())
                MarketHoliday.objects.update_or_create(date=d, exchange=(row.get("exchange") or exchange).strip(), defaults={"name": row["name"].strip()})
                n += 1
        clear_holiday_cache()
        self.stdout.write(self.style.SUCCESS(f"{n} holidays loaded."))

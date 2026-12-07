"""Load every NSE-listed equity into the instrument master so search can find any Indian stock.

Source: NSE's official list of listed securities (EQUITY_L.csv: symbol, company name, series,
listing date, market lot, ISIN, face value). Pass --file to use a downloaded copy if the
site blocks the request.

New stocks are added with is_active=False and in_research=False: they are searchable, and
their daily history is fetched on demand the first time someone opens them
(GET /api/v1/market/series/<symbol>). Existing stocks keep their flags; only a missing
ISIN or listing date is filled in.
"""

import csv
import io
from datetime import datetime

import requests
from django.core.management.base import BaseCommand, CommandError

from apps.marketdata.models import Instrument

URLS = [
    "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
    "https://archives.nseindia.com/content/equities/EQUITY_L.csv",
]
HEADERS = {"User-Agent": "Mozilla/5.0 (TrdoMode instrument loader)", "Accept": "text/csv,*/*"}
SERIES = {"EQ", "BE", "BZ"}  # main board: rolling settlement, trade-for-trade, Z category


def _date(s: str):
    try:
        return datetime.strptime(s.strip(), "%d-%b-%Y").date()
    except ValueError:
        return None


class Command(BaseCommand):
    help = "Load all NSE-listed equities (EQUITY_L.csv) into the instrument master for search."

    def add_arguments(self, parser):
        parser.add_argument("--file", help="Local EQUITY_L.csv instead of downloading")

    def _download(self) -> str:
        errors = []
        for url in URLS:
            try:
                r = requests.get(url, headers=HEADERS, timeout=30)
                if r.ok and "SYMBOL" in r.text[:200]:
                    self.stdout.write(f"Downloaded {url}")
                    return r.text
                errors.append(f"{url}: HTTP {r.status_code}")
            except requests.RequestException as e:
                errors.append(f"{url}: {e}")
        raise CommandError("Could not download the NSE equity list:\n  " + "\n  ".join(errors) + "\nDownload it manually and pass --file.")

    def handle(self, *args, **o):
        text = open(o["file"], encoding="utf-8-sig").read() if o.get("file") else self._download()
        rows = [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(io.StringIO(text.lstrip("﻿")))]
        rows = [r for r in rows if r.get("SYMBOL") and r.get("SERIES") in SERIES]
        if len(rows) < 500:
            raise CommandError(f"Only {len(rows)} rows parsed; is this the right file?")

        existing = {i.symbol: i for i in Instrument.objects.filter(symbol__in=[r["SYMBOL"].upper() for r in rows])}
        new, updated = [], 0
        for r in rows:
            sym = r["SYMBOL"].upper()
            if len(sym) > 32:
                continue
            isin, listed = r.get("ISIN NUMBER", "")[:12], _date(r.get("DATE OF LISTING", ""))
            lot = int(r["MARKET LOT"]) if r.get("MARKET LOT", "").isdigit() else 1
            inst = existing.get(sym)
            if inst is None:
                new.append(Instrument(
                    symbol=sym, name=r.get("NAME OF COMPANY", sym)[:160], market="IN", currency="INR", exchange="NSE",
                    kind=Instrument.Kind.EQUITY, isin=isin, listed_on=listed, lot_size=max(1, lot),
                    source_symbols={"yahoo": f"{sym}.NS", "kite": f"NSE:{sym}"},
                    is_active=False, in_research=False, display_order=5000,
                ))
            else:
                fields = []
                if not inst.isin and isin:
                    inst.isin = isin
                    fields.append("isin")
                if not inst.listed_on and listed:
                    inst.listed_on = listed
                    fields.append("listed_on")
                if fields:
                    inst.save(update_fields=fields)
                    updated += 1
        Instrument.objects.bulk_create(new, batch_size=500, ignore_conflicts=True)
        total = Instrument.objects.filter(market="IN", kind=Instrument.Kind.EQUITY).count()
        self.stdout.write(self.style.SUCCESS(
            f"NSE equities: {len(rows)} listed, {len(new)} added, {updated} updated. {total} Indian stocks are now searchable. "
            "Prices load on demand when a stock is opened."))

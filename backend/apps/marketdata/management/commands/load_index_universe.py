"""Add an NSE index's constituents (default NIFTY 500) as the Quant Lab research universe.

Source: the official constituent CSV published by NSE Indices
(columns: Company Name, Industry, Symbol, Series, ISIN Code). Pass --file to use a
downloaded copy if the site blocks the request.

Stocks already in the app universe keep is_active=True; new ones are added with
is_active=False + in_research=True, so they get daily history for research and decisions
but no live ticks and no browser download.

Note: today's constituent list has survivorship bias for past periods (stocks that dropped
out of the index are missing unless they are already stored).
"""

import csv
import io

import requests
from django.core.management.base import BaseCommand, CommandError

from apps.marketdata.models import Instrument

INDEX_FILES = {
    "nifty500": "ind_nifty500list.csv",
    "nifty200": "ind_nifty200list.csv",
    "nifty100": "ind_nifty100list.csv",
    "nifty50": "ind_nifty50list.csv",
    "niftymidcap150": "ind_niftymidcap150list.csv",
    "niftysmallcap250": "ind_niftysmallcap250list.csv",
}
URLS = ["https://niftyindices.com/IndexConstituent/{f}", "https://archives.nseindia.com/content/indices/{f}"]
HEADERS = {"User-Agent": "Mozilla/5.0 (TrdoMode research loader)", "Accept": "text/csv,*/*"}


class Command(BaseCommand):
    help = "Load NSE index constituents (default NIFTY 500) as the research universe."

    def add_arguments(self, parser):
        parser.add_argument("--index", default="nifty500", choices=list(INDEX_FILES))
        parser.add_argument("--file", help="Local CSV instead of downloading")
        parser.add_argument("--replace", action="store_true", help="Clear in_research on stocks not in this list")

    def _download(self, name: str) -> str:
        errors = []
        for u in URLS:
            url = u.format(f=name)
            try:
                r = requests.get(url, headers=HEADERS, timeout=30)
                if r.ok and "Symbol" in r.text[:500]:
                    self.stdout.write(f"Downloaded {url}")
                    return r.text
                errors.append(f"{url}: HTTP {r.status_code}")
            except requests.RequestException as e:
                errors.append(f"{url}: {e}")
        raise CommandError("Could not download the constituent list:\n  " + "\n  ".join(errors) + "\nDownload it manually and pass --file.")

    def handle(self, *args, **o):
        text = open(o["file"], encoding="utf-8-sig").read() if o.get("file") else self._download(INDEX_FILES[o["index"]])
        rows = [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(io.StringIO(text.lstrip("﻿")))]
        rows = [r for r in rows if r.get("Symbol") and r.get("Series", "EQ") == "EQ"]
        if len(rows) < 10:
            raise CommandError(f"Only {len(rows)} rows parsed; is this the right file?")
        created = updated = 0
        symbols = set()
        for n, r in enumerate(rows):
            sym = r["Symbol"].upper()
            symbols.add(sym)
            inst = Instrument.objects.filter(symbol=sym).first()
            if inst is None:
                Instrument.objects.create(
                    symbol=sym, name=r.get("Company Name", sym)[:160], market="IN", currency="INR", exchange="NSE",
                    kind=Instrument.Kind.EQUITY, isin=r.get("ISIN Code", "")[:12], sector=r.get("Industry", "")[:64],
                    industry=r.get("Industry", "")[:96], source_symbols={"yahoo": f"{sym}.NS", "kite": f"NSE:{sym}"},
                    is_active=False, in_research=True, display_order=1000 + n,
                )
                created += 1
            else:
                inst.in_research = True
                if not inst.isin and r.get("ISIN Code"):
                    inst.isin = r["ISIN Code"][:12]
                inst.save(update_fields=["in_research", "isin"])
                updated += 1
        if o["replace"]:
            gone = Instrument.objects.filter(market="IN", in_research=True).exclude(symbol__in=symbols).update(in_research=False)
            self.stdout.write(f"{gone} stock(s) removed from the research universe.")
        self.stdout.write(self.style.SUCCESS(
            f"{o['index'].upper()}: {len(rows)} constituents ({created} added, {updated} already present). "
            "Next: python manage.py ingest_history --workers 4  (daily history for all of them)."))
        # Record today's list as dated index membership (apps.marketdata.membership), so research code can tell when
        # each stock was a constituent. The history starts at the first snapshot and cannot recover earlier years.
        # The loader must never fail because of it.
        try:
            from apps.marketdata.calendar import today_local
            from apps.marketdata.membership import snapshot
            names = {"nifty500": "NIFTY 500", "nifty200": "NIFTY 200", "nifty100": "NIFTY 100", "nifty50": "NIFTY 50",
                     "niftymidcap150": "NIFTY MIDCAP 150", "niftysmallcap250": "NIFTY SMALLCAP 250"}
            counts = snapshot(names.get(o["index"], o["index"].upper()), symbols, today_local("IN"), source="load_index_universe")
            self.stdout.write(f"Index membership recorded as of today: {counts['opened']} opened, {counts['closed']} closed, {counts['unchanged']} unchanged.")
        except Exception as e:  # noqa: BLE001
            self.stdout.write(self.style.WARNING(f"Index membership snapshot skipped: {e}"))

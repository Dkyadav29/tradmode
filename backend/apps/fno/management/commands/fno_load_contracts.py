from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.fno import contracts


class Command(BaseCommand):
    help = ("Load the NSE F&O contract master from an instruments CSV (Kite 'instruments' dump columns: instrument_token, exchange_token, "
            "tradingsymbol, name, expiry, strike, tick_size, lot_size, instrument_type, segment, exchange). Only NFO/BFO FUT/CE/PE rows are kept.")

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--source", default="kite")

    def handle(self, *args, **opts):
        p = Path(opts["path"])
        if not p.exists():
            raise CommandError(f"{p} not found")
        res = contracts.load_csv(p.read_text(encoding="utf-8"), opts["source"])
        contracts.seed_lot_revisions()
        self.stdout.write(f"contracts created={res['created']} updated={res['updated']} skipped={res['skipped']} (source {opts['source']})")

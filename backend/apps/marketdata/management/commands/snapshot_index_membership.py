"""Record the current research universe as the dated membership of an index (default NIFTY 500).

load_index_universe calls the same function after every load; run this by hand to (re)record a
snapshot for today. The history starts at the first snapshot and cannot be backfilled: for earlier
dates apps.marketdata.membership.members_on() returns None and research code must warn about
survivorship bias.
"""

from datetime import date

from django.core.management.base import BaseCommand, CommandError

from apps.marketdata.calendar import today_local
from apps.marketdata.membership import DEFAULT_INDEX, history_start, snapshot
from apps.marketdata.models import Instrument


class Command(BaseCommand):
    help = "Snapshot the in_research equities as dated members of an index (point-in-time membership history)."

    def add_arguments(self, parser):
        parser.add_argument("--index", default=DEFAULT_INDEX, help=f'Index name, default "{DEFAULT_INDEX}"')
        parser.add_argument("--as-of", help="Snapshot date YYYY-MM-DD (default: today, IST)")

    def handle(self, *args, index, as_of, **o):
        d = date.fromisoformat(as_of) if as_of else today_local("IN")
        symbols = set(Instrument.objects.filter(in_research=True, market="IN", kind=Instrument.Kind.EQUITY).values_list("symbol", flat=True))
        if not symbols:
            raise CommandError("No in_research equities found; run load_index_universe first.")
        try:
            counts = snapshot(index, symbols, d, source="load_index_universe")
        except ValueError as e:
            raise CommandError(str(e))
        self.stdout.write(self.style.SUCCESS(
            f"{index} as of {d}: {len(symbols)} members; {counts['opened']} opened, {counts['closed']} closed, {counts['unchanged']} unchanged."))
        self.stdout.write(f"Membership history recorded from {history_start(index)}; earlier dates have no membership data (survivorship bias applies).")

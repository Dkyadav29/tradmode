from django.core.management.base import BaseCommand

from apps.brokers.adapters import BrokerError, adapter_for
from apps.brokers.models import BrokerConnection
from apps.fno import exits
from apps.fno.models import ExitPlan


class Command(BaseCommand):
    help = "Evaluate every open exit plan (stop / target / time stop / expiry force-close) against broker last prices and submit the exits that are due through the gateway."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        prices: dict[str, float] = {}
        conns = {p.registration.connection_id for p in ExitPlan.objects.filter(status="OPEN").select_related("registration") if p.registration_id}
        for conn in BrokerConnection.objects.filter(pk__in=conns, status=BrokerConnection.Status.CONNECTED):
            try:
                for p in adapter_for(conn).positions():
                    if p.get("symbol") and p.get("ltp"):
                        prices[str(p["symbol"]).upper()] = float(p["ltp"])
            except BrokerError as e:
                self.stderr.write(f"{conn.broker}: {e}")
        out = exits.sweep(prices, dry_run=opts["dry_run"])
        self.stdout.write(f"prices for {len(prices)} symbols; exits submitted: {len(out)}")
        for r in out:
            self.stdout.write(f"  plan {r.get('planId')}: {r.get('status')} {r.get('reason') or ''}")

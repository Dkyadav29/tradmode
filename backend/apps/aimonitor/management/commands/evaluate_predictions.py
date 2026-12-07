from django.core.management.base import BaseCommand

from apps.aimonitor.tracking import evaluate_pending


class Command(BaseCommand):
    help = "Score tracked AI predictions whose 5/10/20-session horizon has passed against actual daily prices."

    def add_arguments(self, parser):
        parser.add_argument("--market", default=None)

    def handle(self, *args, **o):
        r = evaluate_pending(o["market"])
        self.stdout.write(self.style.SUCCESS(f"Evaluated {r['evaluated']} predictions; {r['stillPending']} still waiting for enough sessions."))

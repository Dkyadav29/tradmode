import os

from django.core.management.base import BaseCommand

from apps.aimonitor import paper_review


class Command(BaseCommand):
    help = ("Weekly live-vs-backtest review of the next-session forecaster: live BUY plan outcomes against the walk-forward record "
            "stored with each forecast, with a drift flag once 30 fills exist. Read-only; writes only the JSON report.")

    def add_arguments(self, parser):
        parser.add_argument("--out", default=os.path.join("..", "reports", "paper-review", "latest.json"))
        parser.add_argument("--market", default="IN")

    def handle(self, *args, **o):
        res = paper_review.review(o["market"])
        paper_review.write(o["out"], res)
        self.stdout.write(paper_review.format_report(res))
        self.stdout.write(self.style.SUCCESS(f"Wrote {o['out']}"))

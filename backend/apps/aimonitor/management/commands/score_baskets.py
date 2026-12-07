import os

from django.core.management.base import BaseCommand

from apps.aimonitor import baskets

HISTORY = os.path.join("..", "reports", "daily-picks", "history")


class Command(BaseCommand):
    help = ("Score every saved daily-picks file (topPicks / avoid / setupBuy / universe) over 1, 5, 10 and 20 completed sessions "
            "against split- and dividend-adjusted prices, NIFTY 50 and random baskets, and summarise scored AI predictions. Read-only.")

    def add_arguments(self, parser):
        parser.add_argument("--history-dir", default=HISTORY)
        parser.add_argument("--out", default=os.path.join(HISTORY, "basket-scores.json"))
        parser.add_argument("--summary-out", default=os.path.join("..", "reports", "daily-picks", "work", "aimonitor-summary.json"))
        parser.add_argument("--seed", type=int, default=7)
        parser.add_argument("--market", default="IN")

    def handle(self, *args, **o):
        res, summary = baskets.run(o["history_dir"], o["out"], o["summary_out"], seed=o["seed"], market=o["market"])
        self.stdout.write(baskets.format_table(res))
        self.stdout.write("")
        self.stdout.write(baskets.format_summary(summary))
        self.stdout.write(self.style.SUCCESS(f"Wrote {o['out']} ({len(res['dates'])} date/horizon rows from {res['files']} files) and {o['summary_out']} ({summary['evaluated']} evaluations)."))

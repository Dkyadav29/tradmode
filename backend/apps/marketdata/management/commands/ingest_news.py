from django.core.management.base import BaseCommand

from apps.marketdata.news import ingest_news


class Command(BaseCommand):
    help = "Fetch recent headlines for the universe and the market (Google News RSS) and tag them."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30, help="Look-back window for the RSS search")

    def handle(self, *args, **o):
        run = ingest_news(days=o["days"])
        self.stdout.write(f"{run.rows} new headlines stored.")
        if run.message:
            self.stderr.write(run.message)
        self.stdout.write(self.style.SUCCESS("Done." if run.ok else "Done with errors (see above)."))

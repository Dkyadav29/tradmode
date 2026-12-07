import signal

from django.core.management.base import BaseCommand

from apps.trading.feed import MarketFeed


class Command(BaseCommand):
    help = (
        "Long-running worker: during market hours polls 1-minute bars, fills resting LIMIT/SL paper orders, "
        "squares off intraday (MIS) positions at 15:20 IST, expires DAY orders, refreshes news every 15 minutes "
        "and runs the end-of-day history ingest. Run exactly one instance (set MARKET_FEED_IN_WEB=false then)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=int, default=60, help="Seconds between polls while the market is open")
        parser.add_argument("--idle-interval", type=int, default=300, help="Seconds between checks while the market is closed")
        parser.add_argument("--eod-after", default="16:00", help="IST time after which the daily EOD ingest runs (HH:MM)")
        parser.add_argument("--news-every", type=int, default=900, help="Seconds between news refreshes")
        parser.add_argument("--once", action="store_true", help="Run one cycle and exit (for cron / Task Scheduler)")

    def handle(self, *args, **o):
        feed = MarketFeed(o["interval"], o["idle_interval"], o["eod_after"], o["news_every"])
        if o["once"]:
            feed.cycle()
            return
        stop = lambda *_: feed.stop.set()  # noqa: E731
        signal.signal(signal.SIGINT, stop)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, stop)
        self.stdout.write("Market feed started. Ctrl+C to stop.")
        feed.run_forever()

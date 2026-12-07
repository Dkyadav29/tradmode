from django.core.management.base import BaseCommand, CommandError

from apps.quant import forecast


class Command(BaseCommand):
    help = ("Score yesterday's next-session forecasts against the realised bars, then forecast the next session for every stock "
            "from the last completed close (Quant Lab → Next session). Run after ingest_history.")

    def add_arguments(self, parser):
        parser.add_argument("--market", default="IN")
        parser.add_argument("--universe", choices=["app", "all"], default="all", help="app = stocks shown in the app; all = app + research universe")
        parser.add_argument("--symbols", nargs="*")
        parser.add_argument("--force", action="store_true", help="Recompute forecasts that already exist for the session (unscored ones only)")
        parser.add_argument("--no-resolve", action="store_true", help="Skip scoring earlier forecasts")

    def handle(self, *args, **o):
        market = o["market"].upper()
        if not o["no_resolve"]:
            n = forecast.resolve_pending(market)
            self.stdout.write(f"Scored {n} earlier forecast(s).")
        try:
            run = forecast.start(market, o["universe"], symbols=o["symbols"], force=o["force"], background=False)
        except RuntimeError as e:
            raise CommandError(str(e))
        if run.status != "DONE":
            raise CommandError(f"Forecast run failed: {run.log[-600:]}")
        s = run.summary
        self.stdout.write(self.style.SUCCESS(
            f"{run.as_of}: {s['created']} forecasts stored ({s['skipped']} already existed, {s['errors']} errors) in {s['seconds']}s. "
            f"Calls: {s['calls']}"))
        rec = forecast.summary(market)
        if rec.get("resolved"):
            self.stdout.write(f"Record so far: {rec['resolved']} scored, direction right {rec['hitRate']:.1%} "
                              f"(95% CI {rec['hitRateCI'][0]:.0%}–{rec['hitRateCI'][1]:.0%}), base rate {rec['baseRate']:.1%}, Brier skill {(rec['skill'] or 0):+.1%}.")
        else:
            self.stdout.write(rec.get("note", ""))

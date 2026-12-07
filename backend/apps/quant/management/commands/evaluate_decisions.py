from django.core.management.base import BaseCommand

from apps.quant.evaluation import calibration, resolve_pending


class Command(BaseCommand):
    help = "Score past BUY decisions against subsequent prices and print calibration (Brier score)."

    def add_arguments(self, parser):
        parser.add_argument("--market", default="IN")

    def handle(self, *args, **o):
        n = resolve_pending()
        c = calibration(o["market"].upper())
        self.stdout.write(f"Resolved {n} decision(s). Outcomes: {c['outcomes']}")
        if c.get("n"):
            self.stdout.write(f"Brier {c['brier']:.4f} vs base-rate {c['brierOfBaseRate']:.4f} (n={c['n']})")
        if c.get("note"):
            self.stdout.write(c["note"])

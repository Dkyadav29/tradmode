from django.core.management.base import BaseCommand

from apps.quant import research
from apps.quant.strategies import FAMILIES


class Command(BaseCommand):
    help = "Run one research cycle: generate untested strategy candidates, backtest, validate and record them."

    def add_arguments(self, parser):
        parser.add_argument("--market", default="IN")
        parser.add_argument("--budget", type=int, default=60, help="Candidates to test")
        parser.add_argument("--seed", type=int)
        parser.add_argument("--family", action="append", choices=list(FAMILIES), help="Restrict to a family (repeatable)")

    def handle(self, *args, **o):
        run = research.start(o["market"].upper(), o["budget"], seed=o.get("seed"), families=o.get("family"), background=False)
        if run.status != "DONE":
            self.stderr.write(self.style.ERROR(f"Run {run.pk} {run.status}: {run.log[:2000]}"))
            return
        s = run.summary
        self.stdout.write(self.style.SUCCESS(f"Run {run.pk}: tested {s['tested']}, validated {s['validated']}, rejected {s['rejected']} "
                                             f"({s['trialsToDate']} trials to date, {s['seconds']}s)."))
        for gate, n in sorted(s.get("gateFailures", {}).items(), key=lambda x: -x[1]):
            self.stdout.write(f"  failed {gate}: {n}")
        for fam, wf in s.get("walkForward", {}).items():
            oos = wf["oos"]
            self.stdout.write(f"  walk-forward {fam}: OOS Sharpe {oos.get('sharpe', 0) or 0:.2f}, return {oos.get('totalReturn', 0) or 0:+.1%}")

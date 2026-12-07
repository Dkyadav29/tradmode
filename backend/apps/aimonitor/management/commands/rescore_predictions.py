from datetime import date

from django.core.management.base import BaseCommand, CommandError

from apps.aimonitor.tracking import rescore


class Command(BaseCommand):
    help = ("Re-score the predictions of one forecast date after a scoring defect (for example a split inside the horizon "
            "that the old scorer ignored). Superseded evaluations are backed up to reports/autopilot/ and the deletion is audited.")

    def add_arguments(self, parser):
        parser.add_argument("--as-of", required=True, help="Forecast date YYYY-MM-DD")
        parser.add_argument("--market", default="IN")
        parser.add_argument("--reason", required=True, help="Why these evaluations are being replaced (goes into the audit log)")
        parser.add_argument("--apply", action="store_true", help="Without this flag only the current per-model summary is printed")

    def handle(self, *args, **o):
        try:
            as_of = date.fromisoformat(o["as_of"])
        except ValueError:
            raise CommandError("--as-of must be YYYY-MM-DD")
        if not o["apply"]:
            from collections import defaultdict
            from apps.aimonitor.models import PredictionEvaluation
            by = defaultdict(lambda: [0, 0, 0])
            for e in PredictionEvaluation.objects.filter(prediction__market=o["market"], prediction__as_of=as_of).select_related("prediction"):
                b = by[(e.prediction.model, e.prediction.horizon)]
                b[0] += 1
                b[1] += bool(e.correct)
                b[2] += bool(e.stop_hit)
            for (m, h), (n, c, s) in sorted(by.items()):
                self.stdout.write(f"  {m:12s} h={h:<3d} n={n:4d} direction right {c / n:6.1%}  stop hit {s / n:6.1%}")
            self.stdout.write(self.style.WARNING("Dry run: nothing changed. Add --apply to back up, delete and re-score."))
            return
        r = rescore(as_of, o["market"], o["reason"])
        self.stdout.write(f"Superseded {r['superseded']} evaluations (backup {r.get('backup')}); re-evaluated {r.get('reEvaluated', 0)}.")
        self.stdout.write(f"  {'model|h':16s} {'n':>5s} {'dir before':>10s} {'dir after':>9s} {'stop before':>11s} {'stop after':>10s} {'net after':>10s}")
        for k in sorted(set(r["before"]) | set(r["after"])):
            b, a = r["before"].get(k, {}), r["after"].get(k, {})
            net = a.get("avgNetSignedReturn")
            self.stdout.write(f"  {k:16s} {a.get('n', b.get('n', 0)):5d} {b.get('directionRight', 0):10.1%} {a.get('directionRight', 0):9.1%} "
                              f"{b.get('stopHit', 0):11.1%} {a.get('stopHit', 0):10.1%} {(net if net is not None else float('nan')):+10.3%}")
        self.stdout.write(self.style.SUCCESS("Done."))

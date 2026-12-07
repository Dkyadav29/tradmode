from django.core.management.base import BaseCommand

from apps.quant import studies


class Command(BaseCommand):
    help = "Run one ML lab study (Jansen, Machine Learning for Algorithmic Trading) on stored data and print its headline."

    def add_arguments(self, parser):
        parser.add_argument("--market", default="IN")
        parser.add_argument("--kind", required=True, choices=studies.KINDS)
        parser.add_argument("--param", action="append", default=[], help="key=value (repeatable), e.g. --param symbol=RELIANCE --param sessions=600")

    def handle(self, *args, **o):
        # Windows consoles default to cp1252; study notes carry symbols such as χ², α, β.
        for stream in (self.stdout, self.stderr):
            if hasattr(stream, "_out") and hasattr(stream._out, "reconfigure"):
                try:
                    stream._out.reconfigure(errors="replace")
                except (ValueError, AttributeError):
                    pass
        params = {}
        for kv in o["param"]:
            k, _, v = kv.partition("=")
            try:
                params[k] = int(v) if v.isdigit() else float(v) if v.replace(".", "", 1).isdigit() else v
            except ValueError:
                params[k] = v
        s = studies.start(o["market"].upper(), o["kind"], params, background=False)
        if s.status != "DONE":
            self.stderr.write(self.style.ERROR(f"Study {s.pk} {s.status}: {s.log[:2000]}"))
            return
        r = s.result
        self.stdout.write(self.style.SUCCESS(f"Study {s.pk} ({s.kind}, ch. {r.get('chapter')}, {r.get('seconds')}s): {r.get('headline')}"))
        for t in r.get("tables", []):
            self.stdout.write(f"\n{t['title']}\n  " + " | ".join(t["columns"]))
            for row in t["rows"][:12]:
                self.stdout.write("  " + " | ".join("" if v is None else str(v) for v in row))
        for n in r.get("notes", []):
            self.stdout.write(f"- {n}")

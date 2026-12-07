"""Reconcile stored (Yahoo) daily closes with the official NSE bhavcopy for one session. Read-only.

Writes reports/data-quality/bhavcopy-<date>.json and prints a summary. When NSE does not serve the
file (it often blocks non-browser clients, and the file appears only around 16:30 IST), the JSON
records {"status": "unavailable", "reason": ...} and the command still exits 0. No bar is modified.
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta

from django.core.management.base import BaseCommand

from apps.marketdata import bhavcopy
from apps.marketdata.calendar import is_trading_day, now_local, spec


def last_completed_session(market: str = "IN") -> date:
    """Today if it is a session and EOD data is due (after eod_after), else the previous trading day."""
    now = now_local(market)
    d = now.date()
    if not (is_trading_day(d, market) and now.time() >= spec(market).eod_after):
        d -= timedelta(days=1)
        while not is_trading_day(d, market):
            d -= timedelta(days=1)
    return d


class Command(BaseCommand):
    help = "Compare stored daily closes with the official NSE bhavcopy for one session (read-only; writes a JSON report)."

    def add_arguments(self, parser):
        parser.add_argument("--date", help="Session YYYY-MM-DD (default: last completed session, IST)")
        parser.add_argument("--out-dir", default=os.path.join("..", "reports", "data-quality"))

    def handle(self, *args, out_dir, **o):
        d = date.fromisoformat(o["date"]) if o.get("date") else last_completed_session()
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, f"bhavcopy-{d.isoformat()}.json")
        errors: list[str] = []
        official: dict[str, dict] = {}
        raw = bhavcopy.download(d, errors=errors)
        if raw is not None:
            try:
                official = bhavcopy.parse(raw)
            except Exception as e:  # noqa: BLE001 - a corrupt download is "unavailable", not a crash
                errors.append(f"could not parse the zip: {e}")
            else:
                if not official:
                    errors.append("the file contained no EQ-series rows")
        if not official:
            reason = "; ".join(errors) or "unknown"
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"date": d.isoformat(), "status": "unavailable", "reason": reason, "source": bhavcopy.url_for(d)}, fh, indent=1)
            self.stdout.write(self.style.WARNING(
                f"Bhavcopy for {d} unavailable ({reason}). NSE often blocks non-browser clients and publishes the file around "
                f"16:30 IST; nothing was compared and no result was fabricated. Wrote {path}"))
            return
        result = bhavcopy.compare(d, official)
        result.update(status="ok", officialEqRows=len(official), source=bhavcopy.url_for(d))
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=1)
        n_mis, n_mo, n_ms = len(result["mismatches"]), len(result["missingOfficial"]), len(result["missingStored"])
        style = self.style.SUCCESS if not n_mis and not n_ms else self.style.WARNING
        self.stdout.write(style(
            f"Bhavcopy {d}: {len(official)} official EQ rows. Universe {result['universe']}: {result['matched']} compared, "
            f"{result['within5bp']} within 5 bp, {n_mis} mismatches > {bhavcopy.MISMATCH_PCT}%, {n_mo} not in bhavcopy, {n_ms} without a stored bar"
            + (f", {result['provisional']} provisional" if result["provisional"] else "") + "."))
        for m in result["mismatches"][:10]:
            self.stdout.write(f"  MISMATCH {m['symbol']}: stored {m['stored']} vs official {m['official']} ({m['diffPct']:+}%)")
        if n_mo:
            self.stdout.write("  Not in bhavcopy (EQ series): " + ", ".join(result["missingOfficial"][:15]) + (" ..." if n_mo > 15 else ""))
        if n_ms:
            self.stdout.write("  No stored bar: " + ", ".join(result["missingStored"][:15]) + (" ..." if n_ms > 15 else ""))
        self.stdout.write(f"Wrote {path}")

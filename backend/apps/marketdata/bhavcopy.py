"""Official NSE end-of-day prices (the equity "bhavcopy") for read-only reconciliation of stored bars.

Stored DailyBar rows come from Yahoo and had never been checked against the exchange. This module
downloads the official UDiFF file BhavCopy_NSE_CM_0_0_0_<YYYYMMDD>_F_0000.csv.zip (one row per
security per session), keeps the EQ series, and compares official closes with the stored closes.
Nothing here writes bars.

Caveats: stored prices are split/bonus-adjusted and the bhavcopy is not, so compare() is exact only
for sessions after the last corporate action (always true for the latest session). NSE serves the
archive from nsearchives.nseindia.com, publishes it around 16:30 IST, and frequently blocks
non-browser clients; download() returns None in every failure case and callers must report the
session as unavailable, never fabricate a result.
"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date

import requests
from django.db.models import Q

from .models import DailyBar, Instrument

URL = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}
TIMEOUT = 20
ATTEMPTS = 2
# UDiFF column names, confirmed against BhavCopy_NSE_CM_0_0_0_20261202_F_0000.csv.
COL_SYMBOL, COL_SERIES = "TckrSymb", "SctySrs"
COLS = {"open": "OpnPric", "high": "HghPric", "low": "LwPric", "close": "ClsPric", "volume": "TtlTradgVol"}
SERIES = "EQ"
MISMATCH_PCT = 0.5  # |stored/official - 1| above this (in %) is reported as a mismatch
WITHIN_BP = 5       # ... at or below this (in basis points) counts as agreeing

UNIVERSE = Q(is_active=True) | Q(in_research=True)


def url_for(d: date) -> str:
    return URL.format(ymd=d.strftime("%Y%m%d"))


def download(d: date, errors: list[str] | None = None) -> bytes | None:
    """Zip bytes of the bhavcopy for session `d`, or None when NSE refuses, blocks or has no file.

    Never raises. Pass a list as `errors` to receive one reason per failed attempt.
    """
    url = url_for(d)
    for attempt in range(1, ATTEMPTS + 1):
        try:
            r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        except Exception as e:  # noqa: BLE001 - any network failure is "unavailable"
            if errors is not None:
                errors.append(f"attempt {attempt}: {e.__class__.__name__}: {e}")
            continue
        if r.status_code == 200 and r.content[:2] == b"PK":
            return r.content
        if errors is not None:
            what = "not a zip file (blocked or an error page)" if r.status_code == 200 else f"HTTP {r.status_code}"
            errors.append(f"attempt {attempt}: {what}")
    return None


def parse(zip_bytes: bytes) -> dict[str, dict]:
    """{symbol: {"open", "high", "low", "close", "volume"}} for the EQ-series rows of a bhavcopy zip."""
    out: dict[str, dict] = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        names = [n for n in z.namelist() if n.lower().endswith(".csv")] or z.namelist()
        if not names:
            return out
        text = z.read(names[0]).decode("utf-8-sig", errors="replace")
    for raw in csv.DictReader(io.StringIO(text)):
        row = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
        if row.get(COL_SERIES) != SERIES or not row.get(COL_SYMBOL):
            continue
        try:
            rec = {k: float(row[c]) for k, c in COLS.items() if k != "volume"}
            rec["volume"] = int(float(row.get(COLS["volume"]) or 0))
        except (KeyError, ValueError):
            continue
        out[row[COL_SYMBOL].upper()] = rec
    return out


def universe_qs(market: str = "IN"):
    return Instrument.objects.filter(UNIVERSE, market=market, kind=Instrument.Kind.EQUITY).exclude(status=Instrument.Status.DELISTED)


def compare(d: date, official: dict[str, dict], market: str = "IN") -> dict:
    """Stored closes vs official closes for session `d` over the equity universe. Read-only.

    matched: universe symbols with both a stored bar and an official row; within5bp: matched whose
    closes agree to 5 bp; mismatches: matched whose closes differ by more than 0.5% (largest first);
    missingOfficial: universe symbols absent from the bhavcopy (renamed, suspended or not in the EQ
    series that day); missingStored: universe symbols in the bhavcopy with no stored bar for `d`;
    provisional: matched bars that were still intraday builds, so their close is not final.
    """
    qs = universe_qs(market)
    symbols = sorted(qs.values_list("symbol", flat=True))
    stored = {sym: (close, prov) for sym, close, prov in
              DailyBar.objects.filter(instrument__in=qs, date=d).values_list("instrument__symbol", "close", "provisional")}
    matched = within = provisional = 0
    mismatches: list[dict] = []
    missing_official: list[str] = []
    missing_stored: list[str] = []
    for sym in symbols:
        off = official.get(sym)
        if off is None:
            missing_official.append(sym)
            continue
        if sym not in stored:
            missing_stored.append(sym)
            continue
        close, prov = stored[sym]
        matched += 1
        provisional += 1 if prov else 0
        oc = off["close"]
        if not oc or oc <= 0:
            mismatches.append({"symbol": sym, "stored": close, "official": oc, "diffPct": None})
            continue
        diff = close / oc - 1.0
        if abs(diff) * 10000 <= WITHIN_BP:
            within += 1
        if abs(diff) * 100 > MISMATCH_PCT:
            mismatches.append({"symbol": sym, "stored": close, "official": oc, "diffPct": round(diff * 100, 3)})
    mismatches.sort(key=lambda m: -abs(m["diffPct"] if m["diffPct"] is not None else float("inf")))
    return {
        "date": d.isoformat(), "universe": len(symbols), "matched": matched, "within5bp": within, "provisional": provisional,
        "mismatches": mismatches, "missingOfficial": missing_official, "missingStored": missing_stored,
    }

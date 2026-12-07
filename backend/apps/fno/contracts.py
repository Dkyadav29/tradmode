"""Contract master and series validation (BRD §2).

Lot sizes are read from the contract master row *at order-construction time*, never from a
configuration file. Index lots are additionally cross-checked against the exchange circular
table (NSE FAOP70616, 3 Oct 2025: Nifty 75 -> 65, Bank Nifty 35 -> 30, FinNifty 65 -> 60,
Midcap Select 140 -> 120 from the January 2026 series). A master row that disagrees with the
circular is treated as stale and the order is vetoed (V06) instead of being sent 15% too large.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime

from django.db import transaction

from .models import Contract, LotSizeRevision
from .vetoes import Rejected, S04_SERIES, V06_LOT_SIZE

INDEX_UNDERLYINGS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"}

# (underlying, lot before Jan-2026 series, lot from Jan-2026 series). Source: NSE circular FAOP70616 dated 3 Oct 2025.
# Nifty: last old-lot weekly expiry 23 Dec 2025, first new-lot expiry 6 Jan 2026. Bank Nifty and the other
# index monthlies transition at the 27 Jan 2026 expiry. Every contract expiring on/after 1 Jan 2026 carries the new lot.
INDEX_LOT_REVISIONS = [
    ("NIFTY", 75, 65),
    ("BANKNIFTY", 35, 30),
    ("FINNIFTY", 65, 60),
    ("MIDCPNIFTY", 140, 120),
]
REVISION_EFFECTIVE = date(2026, 1, 1)
PRIOR_EFFECTIVE = date(2024, 11, 20)
CIRCULAR = "NSE FAOP70616 (3 Oct 2025)"


def seed_lot_revisions() -> int:
    n = 0
    for und, old, new in INDEX_LOT_REVISIONS:
        _, c1 = LotSizeRevision.objects.update_or_create(underlying=und, effective_from=PRIOR_EFFECTIVE, defaults={"lot_size": old, "circular": "pre-Jan-2026 series", "note": "Lot before the January 2026 revision"})
        _, c2 = LotSizeRevision.objects.update_or_create(underlying=und, effective_from=REVISION_EFFECTIVE, defaults={"lot_size": new, "circular": CIRCULAR, "note": "January 2026 contract series onward"})
        n += int(c1) + int(c2)
    return n


def expected_lot(underlying: str, expiry: date) -> int | None:
    """Lot the exchange circular prescribes for a contract expiring on `expiry` (None when the underlying is not tracked)."""
    rev = LotSizeRevision.objects.filter(underlying=underlying.upper(), effective_from__lte=expiry).order_by("-effective_from").first()
    return rev.lot_size if rev else None


def lot_size_for(symbol: str) -> int:
    """Fresh read of the master at order-construction time (never cached)."""
    c = Contract.objects.filter(symbol=symbol).only("lot_size").first()
    if c is None:
        raise Rejected(S04_SERIES, f"{symbol} is not in the contract master")
    return c.lot_size


def contract_for(symbol: str) -> Contract:
    c = Contract.objects.filter(symbol=symbol).first()
    if c is None:
        raise Rejected(S04_SERIES, f"{symbol} is not in the contract master")
    return c


def _monthly_expiries(underlying: str, as_of: date) -> list[date]:
    """Monthly expiry = the last expiry date within each calendar month among the underlying's contracts."""
    by_month: dict[tuple[int, int], date] = {}
    for e in Contract.objects.filter(underlying=underlying, expiry__gte=as_of).values_list("expiry", flat=True).distinct():
        k = (e.year, e.month)
        if k not in by_month or e > by_month[k]:
            by_month[k] = e
    return sorted(by_month.values())


def front_series(underlying: str, instrument_type: str, as_of: date) -> dict:
    """Front-week and front-month expiries for the underlying as of a date."""
    qs = Contract.objects.filter(underlying=underlying, instrument_type=instrument_type, expiry__gte=as_of)
    expiries = sorted(set(qs.values_list("expiry", flat=True)))
    monthly = _monthly_expiries(underlying, as_of)
    return {"frontWeek": expiries[0] if expiries else None, "frontMonth": next((m for m in monthly if m in set(expiries)), None) if expiries else None, "all": expiries}


def validate_contract(c: Contract, as_of: date) -> dict:
    """Reject expired / non-front series (S04) and lot sizes that disagree with the exchange circular (V06)."""
    if c.expiry < as_of:
        raise Rejected(S04_SERIES, f"{c.symbol} expired on {c.expiry}")
    fs = front_series(c.underlying, c.instrument_type, as_of)
    allowed = {fs["frontWeek"], fs["frontMonth"]} - {None}
    if c.instrument_type == Contract.Type.FUT:
        allowed = {fs["frontWeek"]} - {None}  # futures: nearest expiry = front month
    if c.expiry not in allowed:
        raise Rejected(S04_SERIES, f"{c.symbol} ({c.expiry}) is not the front-week/front-month series (allowed: {sorted(d.isoformat() for d in allowed)})")
    exp = expected_lot(c.underlying, c.expiry)
    if exp is not None and exp != c.lot_size:
        raise Rejected(V06_LOT_SIZE, f"Contract master lot {c.lot_size} for {c.symbol} disagrees with {CIRCULAR} lot {exp}: master is stale",
                       {"masterLot": c.lot_size, "circularLot": exp})
    series = "front-week" if c.expiry == fs["frontWeek"] and c.expiry != fs["frontMonth"] else "front-month"
    return {"series": series, "expiry": c.expiry.isoformat(), "lotSize": c.lot_size}


def verify_order_lot(order: dict) -> Contract:
    """Gateway-side check (V06): the lot size in the order must equal the master row read now, and qty must be whole lots."""
    c = contract_for(order["symbol"])
    lot = int(order.get("lot_size") or 0)
    qty = int(order.get("qty") or 0)
    if lot != c.lot_size:
        raise Rejected(V06_LOT_SIZE, f"Order lot size {lot} does not match the contract master ({c.lot_size}) for {c.symbol}", {"orderLot": lot, "masterLot": c.lot_size})
    if qty <= 0 or qty % c.lot_size != 0:
        raise Rejected(V06_LOT_SIZE, f"Quantity {qty} is not a whole number of {c.lot_size}-unit lots for {c.symbol}", {"qty": qty, "masterLot": c.lot_size})
    exp = expected_lot(c.underlying, c.expiry)
    if exp is not None and exp != c.lot_size:
        raise Rejected(V06_LOT_SIZE, f"Contract master lot {c.lot_size} for {c.symbol} disagrees with {CIRCULAR} lot {exp}", {"masterLot": c.lot_size, "circularLot": exp})
    return c


# --------------------------------------------------------------------------- loading
def _parse_date(v) -> date | None:
    if not v:
        return None
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d%b%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def load_rows(rows: list[dict], source: str = "manual") -> dict:
    """Upsert contract-master rows. Accepts the Kite instruments CSV columns (instrument_token, exchange_token,
    tradingsymbol, name, expiry, strike, tick_size, lot_size, instrument_type, segment, exchange) or a
    plain {symbol, underlying, expiry, strike, lotSize, tickSize, instrumentType, exchangeToken, sourceKeys} shape."""
    n_new = n_upd = n_skip = 0
    with transaction.atomic():
        for r in rows:
            sym = (r.get("tradingsymbol") or r.get("symbol") or "").strip().upper()
            typ = (r.get("instrument_type") or r.get("instrumentType") or "").strip().upper()
            exp = _parse_date(r.get("expiry"))
            und = (r.get("name") or r.get("underlying") or "").strip().upper()
            exch = (r.get("exchange") or "NFO").strip().upper()
            if not sym or typ not in ("FUT", "CE", "PE") or exp is None or not und or exch not in ("NFO", "BFO"):
                n_skip += 1
                continue
            lot = int(float(r.get("lot_size") or r.get("lotSize") or 0))
            if lot <= 0:
                n_skip += 1
                continue
            defaults = {
                "underlying": und, "exchange": exch, "segment": "NSE-FO" if exch == "NFO" else "BSE-FO", "instrument_type": typ, "expiry": exp,
                "strike": float(r.get("strike") or 0), "lot_size": lot, "tick_size": float(r.get("tick_size") or r.get("tickSize") or 0.05),
                "is_index": und in INDEX_UNDERLYINGS, "exchange_token": str(r.get("exchange_token") or r.get("exchangeToken") or ""),
                "source": source,
            }
            keys = r.get("sourceKeys") or {}
            if r.get("instrument_token"):
                keys = {**keys, "kite": str(r["instrument_token"])}
            if keys:
                defaults["source_keys"] = keys
            _, created = Contract.objects.update_or_create(symbol=sym, defaults=defaults)
            n_new += int(created)
            n_upd += int(not created)
    return {"created": n_new, "updated": n_upd, "skipped": n_skip}


def load_csv(text: str, source: str = "kite") -> dict:
    return load_rows(list(csv.DictReader(io.StringIO(text))), source)

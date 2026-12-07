"""Point-in-time index membership: a scaffold that starts recording history from today.

The research universe was built by load_index_universe from *today's* NIFTY 500 list, which
carries no dates. Any backtest over earlier years therefore runs on today's survivors and
silently omits every stock that was dropped from the index along the way (survivorship bias).

This module records the constituency as half-open intervals [valid_from, valid_to) from the
first snapshot onwards, so the history accumulates from now on. It cannot reconstruct the past:
members_on() returns None for any date before the earliest snapshot, and callers must warn
about survivorship bias in that case rather than quietly fall back to the current list. Only a
dated historical constituent series (which NSE Indices does not publish as a file) could fill
in the earlier years.
"""

from __future__ import annotations

from datetime import date

from django.db import transaction
from django.db.models import Max, Min, Q

from .models import IndexMembership, Instrument

DEFAULT_INDEX = "NIFTY 500"


def snapshot(index_name: str, symbols: set[str], as_of: date, source: str) -> dict:
    """Record that `symbols` are the members of `index_name` on `as_of`.

    Open rows (valid_to IS NULL) whose symbol is not in `symbols` are closed with valid_to=as_of;
    symbols without an open row get a new row with valid_from=as_of. Re-running on the same day
    with the same set changes nothing. Symbols with no Instrument row are ignored (the loader
    creates instruments first). Snapshots are append-only: an `as_of` earlier than the latest
    recorded valid_from raises ValueError, because today's list says nothing about earlier dates.
    Returns {"opened": n, "closed": n, "unchanged": n}.
    """
    wanted = {s.strip().upper() for s in symbols if s and s.strip()}
    latest = IndexMembership.objects.filter(index_name=index_name).aggregate(m=Max("valid_from"))["m"]
    if latest is not None and as_of < latest:
        raise ValueError(f"{index_name}: snapshot for {as_of} is earlier than the latest recorded change ({latest}); history is append-only")
    with transaction.atomic():
        open_rows = IndexMembership.objects.filter(index_name=index_name, valid_to__isnull=True).select_related("instrument")
        open_by_symbol = {r.instrument.symbol: r for r in open_rows}
        close_pks = [r.pk for sym, r in open_by_symbol.items() if sym not in wanted]
        if close_pks:
            IndexMembership.objects.filter(pk__in=close_pks).update(valid_to=as_of)
        opened = 0
        to_open = wanted - set(open_by_symbol)
        if to_open:
            insts = list(Instrument.objects.filter(symbol__in=to_open))
            # A row opened and closed on the same day (the set changed twice today) is reopened, not duplicated.
            same_day = IndexMembership.objects.filter(index_name=index_name, valid_from=as_of, instrument__in=insts)
            reopened = set(same_day.values_list("instrument_id", flat=True))
            if reopened:
                same_day.update(valid_to=None, source=source)
            IndexMembership.objects.bulk_create([
                IndexMembership(instrument=i, index_name=index_name, valid_from=as_of, source=source) for i in insts if i.pk not in reopened])
            opened = len(insts)
    return {"opened": opened, "closed": len(close_pks), "unchanged": len(open_by_symbol) - len(close_pks)}


def history_start(index_name: str) -> date | None:
    """Earliest recorded valid_from for the index, or None when nothing has been recorded."""
    return IndexMembership.objects.filter(index_name=index_name).aggregate(m=Min("valid_from"))["m"]


def members_on(index_name: str, d: date) -> set[str] | None:
    """Symbols that were members of `index_name` on `d`.

    Returns None when `d` is before the first snapshot (membership unknown; the caller must warn
    about survivorship bias), otherwise the symbols whose [valid_from, valid_to) covers `d`.
    """
    first = history_start(index_name)
    if first is None or d < first:
        return None
    rows = IndexMembership.objects.filter(index_name=index_name, valid_from__lte=d).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=d))
    return set(rows.values_list("instrument__symbol", flat=True))

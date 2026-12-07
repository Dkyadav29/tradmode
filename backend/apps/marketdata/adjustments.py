"""Price adjustments the vendor does not make, and the arithmetic to compare prices across them.

Stored daily bars are whatever the vendor serves: Yahoo re-bases the whole history when it knows about a
split or bonus, never adjusts for dividends, and misses demergers entirely. Three kinds of adjustment live here:

* SPLIT / BONUS - stored bars are already consistent after the vendor's reload, but any *stored price* made
  before the ex-date (a forecast's close, entry, stop, target; a pick's close) is in old terms. `split_factor`
  converts such a price into the terms of a later bar, so scoring never books a 2:1 split as a 50% crash.
* ADJUST - a manual factor for events the vendor missed (demergers, unrecorded splits). Stored bars before the
  ex-date are in old terms; `apply_manual` scales them when a series is built, so the database stays raw and
  the factor is visible in the corporate-actions table. `split_factor` includes ADJUST rows too.
* DIVIDEND - never applied to stored prices. `dividends_between` lets scoring add them back (total return) and
  `apply_total_return` builds a dividend-adjusted series for model labels and backtests. Display paths keep raw.

Every function is pure arithmetic over (date, open, high, low, close, volume) rows plus the stored actions.
"""

from __future__ import annotations

from datetime import date

from .models import CorporateAction, Instrument

SPLIT_TYPES = ("SPLIT", "BONUS")
ADJUST_TYPE = "ADJUST"
Row = tuple  # (date, open, high, low, close, volume[, ...]) - extra trailing fields are preserved untouched


def parse_factor(action_type: str, ratio: str) -> float:
    """Price factor of one action: what one pre-event rupee of price becomes after it.

    SPLIT/BONUS ratios are the vendor's "new:old" shares (2:1 -> price halves -> 0.5; 4:3 -> 0.75).
    ADJUST stores the factor itself as text (0.605400). Anything unparseable is a no-op (1.0)."""
    txt = (ratio or "").strip()
    try:
        if action_type == ADJUST_TYPE:
            f = float(txt)
            return f if 0 < f < 100 else 1.0
        if ":" in txt:
            num, den = (float(x) for x in txt.split(":", 1))
            return den / num if num > 0 and den > 0 else 1.0
        if txt:
            f = float(txt)  # a bare multiplier such as "2" means 2-for-1
            return 1.0 / f if f > 0 else 1.0
    except ValueError:
        pass
    return 1.0


def _actions(inst: Instrument | int, types: tuple[str, ...]) -> list[tuple[date, str, str, float | None]]:
    inst_id = inst.pk if isinstance(inst, Instrument) else inst
    return list(CorporateAction.objects.filter(instrument_id=inst_id, type__in=types).order_by("ex_date").values_list("ex_date", "type", "ratio", "amount"))


# --------------------------------------------------------------------------- comparing a stored price with later bars
def _last_bar(inst: Instrument | int) -> date | None:
    from django.db.models import Max

    from .models import DailyBar

    inst_id = inst.pk if isinstance(inst, Instrument) else inst
    return DailyBar.objects.filter(instrument_id=inst_id).aggregate(mx=Max("date"))["mx"]


def _counts(ex: date, typ: str, after: date, upto: date, rebased_until: date | None) -> bool:
    """Does an action with ex-date `ex` separate a price quoted at `after` from a stored bar dated `upto`?

    SPLIT/BONUS: the vendor re-bases the *whole* stored history as soon as the split happens, so every stored bar,
    including bars dated before the ex-date, is in post-split terms once the split is in the past. The stored price
    (made at `after`) is not. So any split with ex > after that has already been applied to the history counts,
    whether or not the bar is dated after it. ADJUST: manual, applied only to bars before its ex-date when a series
    is built; stored bars stay raw, so it counts only when the bar is on or after the ex-date."""
    if ex <= after:
        return False
    if typ == ADJUST_TYPE:
        return ex <= upto
    return rebased_until is None or ex <= rebased_until


def split_factor(inst: Instrument | int, after: date, upto: date, last_bar: date | None = None) -> float:
    """Multiply a price quoted at the close of `after` by this to express it in the terms of the stored bar dated
    `upto`. `last_bar` is the latest stored bar for the instrument (looked up when omitted): a split is counted once
    its ex-date is within the stored history, because the vendor has then re-based every bar. 1.0 when nothing applies."""
    if upto <= after:
        return 1.0
    acts = _actions(inst, SPLIT_TYPES + (ADJUST_TYPE,))
    if not acts:
        return 1.0
    rebased_until = last_bar or _last_bar(inst)
    f = 1.0
    for ex, typ, ratio, _ in acts:
        if _counts(ex, typ, after, upto, rebased_until):
            f *= parse_factor(typ, ratio)
    return f


def dividends_between(inst: Instrument | int, after: date, upto: date, last_bar: date | None = None) -> float:
    """Cash dividends per share with after < ex_date <= upto, each expressed in the price terms of the stored bar
    dated `upto` (scaled by every split that has since re-based the history, by the same rule as split_factor)."""
    if upto <= after:
        return 0.0
    acts = _actions(inst, SPLIT_TYPES + (ADJUST_TYPE, "DIVIDEND"))
    divs = [(ex, amt) for ex, typ, _, amt in acts if typ == "DIVIDEND" and amt and after < ex <= upto]
    if not divs:
        return 0.0
    rebased_until = last_bar or _last_bar(inst)
    total = 0.0
    for ex, amt in divs:
        f = 1.0
        for ex2, typ2, ratio2, _ in acts:
            if typ2 != "DIVIDEND" and _counts(ex2, typ2, ex, upto, rebased_until):
                f *= parse_factor(typ2, ratio2)
        total += float(amt) * f
    return total


def scale_levels(levels: dict, factor: float) -> dict:
    """Entry/stop/target/close (any price-valued keys) multiplied by `factor`; other keys untouched."""
    if factor == 1.0:
        return dict(levels)
    out = dict(levels)
    for k, v in levels.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool) and k in PRICE_KEYS:
            out[k] = v * factor
    return out


PRICE_KEYS = {"close", "entry", "entry_price", "stop", "stop_loss", "target", "expected_open", "expectedOpen", "expectedClose", "price"}


# --------------------------------------------------------------------------- building an adjusted series
def _scale_rows(rows: list[Row], before: date, factor: float, scale_volume: bool = True) -> list[Row]:
    """Multiply prices of bars dated before `before` by `factor`. Share-count events (splits, demergers) also divide
    volume so turnover is preserved; cash events (dividends) leave volume alone."""
    if factor == 1.0:
        return rows
    out = []
    for r in rows:
        if r[0] < before:
            o, h, l, c = (float(r[i]) * factor for i in (1, 2, 3, 4))
            if len(r) > 5:
                v = r[5]
                if scale_volume and v is not None:
                    v = float(v) / factor
                out.append((r[0], o, h, l, c, v) + tuple(r[6:]))
            else:
                out.append((r[0], o, h, l, c))
        else:
            out.append(r)
    return out


def apply_manual(rows: list[Row], inst: Instrument | int) -> tuple[list[Row], list[dict]]:
    """Scale bars before each ADJUST ex-date by its factor (demergers, splits the vendor missed).
    Returns (rows, applied) where applied lists {exDate, factor}."""
    applied = []
    for ex, typ, ratio, _ in _actions(inst, (ADJUST_TYPE,)):
        f = parse_factor(typ, ratio)
        if f != 1.0 and rows and rows[0][0] < ex:
            rows = _scale_rows(rows, ex, f)
            applied.append({"exDate": ex.isoformat(), "factor": f})
    return rows, applied


def apply_total_return(rows: list[Row], inst: Instrument | int) -> tuple[list[Row], list[dict]]:
    """Dividend-adjust backwards: every bar before an ex-date is multiplied by (1 - dividend / previous close), so
    the ex-dividend drop is no longer a 'return'. The latest bar is never scaled. Volume is left alone."""
    applied = []
    if not rows:
        return rows, applied
    divs = [(ex, amt) for ex, typ, _, amt in _actions(inst, ("DIVIDEND",)) if amt and rows[0][0] < ex <= rows[-1][0]]
    if not divs:
        return rows, applied
    for ex, amt in sorted(divs):
        prev_close = None
        for r in rows:
            if r[0] >= ex:
                break
            prev_close = float(r[4])
        if not prev_close or prev_close <= 0:
            continue
        f = 1.0 - float(amt) / prev_close
        if not 0.5 < f < 1.0:  # a dividend above half the price is a data error, not a payout
            continue
        rows = _scale_rows(rows, ex, f, scale_volume=False)
        applied.append({"exDate": ex.isoformat(), "amount": float(amt), "factor": round(f, 6)})
    return rows, applied


def adjust_rows(rows: list[Row], inst: Instrument | int, manual: bool = True, total_return: bool = False) -> tuple[list[Row], dict]:
    """Apply the adjustments a model series needs. `rows` are raw (date, o, h, l, c, v[, ...]) in date order."""
    info: dict = {"manual": [], "dividends": []}
    if manual:
        rows, info["manual"] = apply_manual(rows, inst)
    if total_return:
        rows, info["dividends"] = apply_total_return(rows, inst)
    return rows, info


# --------------------------------------------------------------------------- data hygiene rules (shared by ingest and the cleaner)
def is_phantom_bar(kind: str, o: float, h: float, l: float, c: float, volume: int | None) -> bool:
    """A vendor placeholder, not a session: an equity bar with no volume and four identical prices.
    Indices legitimately carry zero volume, so the rule needs the flat prices too."""
    return kind == "EQ" and not volume and o == h == l == c

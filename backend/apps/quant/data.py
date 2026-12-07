"""Loads stored daily bars for research and decisions.

Unlike the frontend dataset (current, active universe, forward-filled), research loads every
equity that ever had bars in the market, including suspended and delisted ones, each on its
own dates. That limits survivorship bias to whatever the data source itself dropped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from django.conf import settings
from django.utils import timezone

from apps.marketdata.adjustments import adjust_rows
from apps.marketdata.calendar import is_trading_day, spec
from apps.marketdata.models import DailyBar, Instrument, MinuteBar

# Model labels and backtests use a total-return series (dividends adjusted backwards) and manual ADJUST factors for
# events the vendor missed. The latest bar is never scaled, so levels quoted from s.c[-1] stay in today's terms.
TOTAL_RETURN = bool(getattr(settings, "QUANT_TOTAL_RETURN", True))


@dataclass
class Series:
    symbol: str
    name: str
    sector: str
    status: str
    tick: float
    lot: int
    dates: list[date] = field(default_factory=list)
    o: list[float] = field(default_factory=list)
    h: list[float] = field(default_factory=list)
    l: list[float] = field(default_factory=list)
    c: list[float] = field(default_factory=list)
    v: list[float] = field(default_factory=list)
    provisional_last: bool = False
    adjustments: dict = field(default_factory=dict)  # {"manual": [...], "dividends": [...]} applied to earlier bars

    def __len__(self) -> int:
        return len(self.c)

    def index_of(self) -> dict[date, int]:
        return {d: i for i, d in enumerate(self.dates)}


def _series(inst: Instrument, since: date | None = None, completed_only: bool = False, adjust: bool = True) -> Series:
    qs = DailyBar.objects.filter(instrument=inst)
    if since:
        qs = qs.filter(date__gte=since)
    rows = list(qs.order_by("date").values_list("date", "open", "high", "low", "close", "volume", "provisional"))
    if completed_only and rows and rows[-1][6]:
        rows = rows[:-1]
    adjustments: dict = {}
    if adjust and rows and inst.kind == Instrument.Kind.EQUITY:
        rows, adjustments = adjust_rows(rows, inst, manual=True, total_return=TOTAL_RETURN)
    s = Series(inst.symbol, inst.name, inst.sector or "Other", inst.status, float(inst.tick_size or 0.05), int(inst.lot_size or 1))
    s.adjustments = adjustments
    for d, o, h, l, c, v, _p in rows:
        if c is None or c <= 0 or o is None or o <= 0:
            continue  # data integrity: never trade on a broken bar
        s.dates.append(d)
        s.o.append(float(o))
        s.h.append(float(max(h, o, c)))
        s.l.append(float(min(l, o, c)))
        s.c.append(float(c))
        s.v.append(float(v or 0))
    s.provisional_last = bool(rows and rows[-1][6])
    return s


def load_universe(market: str = "IN", years: int | None = None, completed_only: bool = True, min_bars: int = 260) -> tuple[list[Series], Series | None]:
    """(equities, benchmark). Includes inactive/delisted equities that have history."""
    since = timezone.localdate() - timedelta(days=int(years * 365.25)) if years else None
    insts = Instrument.objects.filter(market=market)
    bench_inst = insts.filter(is_benchmark=True).first()
    bench = _series(bench_inst, since, completed_only) if bench_inst else None
    out = []
    for inst in insts.filter(kind=Instrument.Kind.EQUITY):
        s = _series(inst, since, completed_only)
        if len(s) >= min_bars:
            out.append(s)
    return out, bench


def load_symbol(symbol: str, completed_only: bool = True) -> tuple[Series | None, Instrument | None]:
    inst = Instrument.objects.filter(symbol=symbol.upper()).first()
    if inst is None:
        return None, None
    return _series(inst, completed_only=completed_only), inst


def benchmark_for(market: str, completed_only: bool = True) -> Series | None:
    inst = Instrument.objects.filter(market=market, is_benchmark=True).first()
    return _series(inst, completed_only=completed_only) if inst else None


# --------------------------------------------------------------------------- freshness
def last_completed_session(market: str, now: datetime | None = None) -> date:
    """The latest session whose regular hours have ended."""
    ms = spec(market)
    now = (now or datetime.now(ms.tz)).astimezone(ms.tz)
    d = now.date()
    if not (is_trading_day(d, market) and now.time() >= ms.close):
        d -= timedelta(days=1)
    for _ in range(30):
        if is_trading_day(d, market):
            return d
        d -= timedelta(days=1)
    return d


def freshness(inst: Instrument, s: Series, now: datetime | None = None) -> dict:
    """Is the stored history complete up to the last finished session, and how old is the latest price?

    `ok` False means the decision engine must not emit an executable signal.
    """
    ms = spec(inst.market)
    now = now or timezone.now()
    expected = last_completed_session(inst.market, now)
    last_bar = s.dates[-1] if s.dates else None
    issues = []
    if last_bar is None:
        issues.append("No stored daily history.")
    elif last_bar < expected:
        issues.append(f"Daily history ends {last_bar}; the last completed session was {expected}.")
    m = MinuteBar.objects.filter(instrument=inst).order_by("-ts").values_list("ts", "close").first()
    last_tick_age = (now - m[0]).total_seconds() if m else None
    if inst.status != Instrument.Status.ACTIVE:
        issues.append(f"Instrument status is {inst.status}.")
    # Integrity: a >40% one-day move without a corporate action usually means a bad print.
    if len(s) >= 2 and s.c[-2] > 0 and abs(s.c[-1] / s.c[-2] - 1) > 0.4:
        issues.append(f"Last bar moved {s.c[-1] / s.c[-2] - 1:+.0%} in one session; check for an unadjusted corporate action.")
    return {
        "ok": not issues,
        "expectedSession": expected.isoformat(),
        "lastBar": last_bar.isoformat() if last_bar else None,
        "lastMinuteBarAt": m[0].astimezone(ms.tz).isoformat() if m else None,
        "lastMinuteBarAgeSec": round(last_tick_age) if last_tick_age is not None else None,
        "lastMinuteClose": float(m[1]) if m else None,
        "issues": issues,
    }

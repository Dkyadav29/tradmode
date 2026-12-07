"""Read side of market data: quotes, candles, and the aligned dataset the frontend loads."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from django.conf import settings
from django.utils import timezone

from .calendar import MARKETS, is_market_open, market_session, session_close_dt, spec, today_local, wall_epoch
from .ingest import data_version, refresh_instrument
from .adjustments import apply_manual
from .models import CorporateAction, DailyBar, Instrument, MarketHoliday, MinuteBar, SyncRun
from .sources import get_source

log = logging.getLogger(__name__)
INTRADAY_SESSIONS = 5
FRESH_FEED_SECONDS = 300


# --------------------------------------------------------------------------- prices
@dataclass
class Price:
    price: float
    session_date: date
    as_of: datetime
    basis: str
    intraday: bool


def latest_price(inst: Instrument) -> Price | None:
    d = DailyBar.objects.filter(instrument=inst).order_by("-date").first()
    m = MinuteBar.objects.filter(instrument=inst).order_by("-ts").first()
    if m is not None:
        ms = spec(inst.market)
        local = m.ts.astimezone(ms.tz)
        if d is None or local.date() >= d.date:
            return Price(m.close, local.date(), m.ts + timedelta(minutes=1), f"1-minute bar close at {local:%H:%M} {ms.tz_label} on {local.date()}", True)
    if d is None:
        return None
    return Price(d.close, d.date, session_close_dt(d.date, inst.market), f"Session close on {d.date}", False)


def current_price(inst: Instrument) -> Price | None:
    """Latest price: the live tick when fresh, else stored bars (refreshed from the source if stale)."""
    if is_market_open(market=inst.market):
        from .stream import hub

        hub.ensure_started()
        t = hub.latest(inst.symbol)
        if t:
            ms = spec(inst.market)
            local = datetime.fromtimestamp(t.ts_ms / 1000, ms.tz)
            return Price(t.price, local.date(), datetime.fromtimestamp(t.received, ms.tz), f"Live tick at {local:%H:%M:%S} {ms.tz_label}", True)
    p = latest_price(inst)
    if is_market_open(market=inst.market) and (p is None or (timezone.now() - p.as_of).total_seconds() > settings.QUOTE_MAX_AGE_SECONDS):
        if refresh_instrument(inst):
            p = latest_price(inst)
    return p


# --------------------------------------------------------------------------- provenance
def source_info(market: str = "IN") -> dict:
    ms = spec(market)
    src_name = settings.MARKET_DATA_SOURCE
    try:
        src = get_source()
        label, note, fresh_kind = src.label, src.note, src.fresh_kind
    except Exception:
        label, note, fresh_kind = src_name, "", "delayed"
    last_feed = SyncRun.objects.filter(kind__in=["feed", "refresh", "intraday"], ok=True, rows__gt=0).order_by("-finished_at").values_list("finished_at", flat=True).first()
    bench = Instrument.objects.filter(is_benchmark=True, market=ms.code).first()
    p = latest_price(bench) if bench else None
    fresh = bool(is_market_open(market=ms.code) and last_feed and (timezone.now() - last_feed).total_seconds() < FRESH_FEED_SECONDS)
    kind = fresh_kind if fresh else "cached"
    as_of = p.as_of if p else None
    return {
        "kind": kind,
        "provider": src_name,
        "label": label,
        "asOf": as_of.astimezone(ms.tz).isoformat() if as_of else None,
        "lastSession": p.session_date.isoformat() if p else None,
        "lastFeedAt": last_feed.isoformat() if last_feed else None,
        "note": note if fresh else f"{note} Showing stored prices (last update {as_of.astimezone(ms.tz):%d %b %Y %H:%M} {ms.tz_label})." if as_of else note,
        "market": market_session(market=ms.code),
        "currency": ms.currency,
    }


# --------------------------------------------------------------------------- aligned dataset
_ds_lock = threading.Lock()
_ds_cache: dict[str, dict] = {}


def _instrument_meta(inst: Instrument, last_close: float, actions: list[CorporateAction]) -> dict:
    if inst.kind == Instrument.Kind.INDEX:
        return {"symbol": inst.symbol, "name": inst.name, "exchange": inst.exchange, "anchorPrice": last_close}
    return {
        "symbol": inst.symbol,
        "name": inst.name,
        "exchange": inst.exchange,
        "sector": inst.sector or "Other",
        "industry": inst.industry or "",
        "beta": round(inst.beta, 3) if inst.beta is not None else 1.0,
        "vol": round(inst.volatility, 4) if inst.volatility is not None else 0.25,
        "anchorPrice": last_close,
        "avgVolume": round(inst.avg_volume or 0),
        "marketCapCr": inst.market_cap_cr,
        "status": inst.status if inst.status != Instrument.Status.DELISTED else "SUSPENDED",
        "corporateActions": [{"date": a.ex_date.isoformat(), "type": a.type, "detail": a.detail} for a in actions],
    }


def build_dataset(market: str = "IN") -> dict:
    """All active instruments' daily bars aligned to one session calendar, plus recent 1-minute bars.

    The frontend's analysis, backtest, screener and risk code index every series by the same
    session position, so missing sessions are forward-filled (flat bar, zero volume) and the
    window starts at the latest first-bar date across the universe.
    """
    ms = spec(market)
    version = data_version()
    with _ds_lock:
        hit = _ds_cache.get(ms.code)
        if hit and hit["version"] == version and hit["day"] == today_local(ms.code):
            return hit["data"]

    cutoff = today_local(ms.code) - timedelta(days=int(settings.HISTORY_YEARS * 365.25))
    instruments = list(Instrument.objects.filter(is_active=True, market=ms.code))
    by_inst: dict[int, dict[date, tuple]] = {}
    for inst in instruments:
        rows = list(DailyBar.objects.filter(instrument=inst, date__gte=cutoff).order_by("date").values_list("date", "open", "high", "low", "close", "volume"))
        rows, _ = apply_manual(rows, inst)  # demergers and vendor-missed splits; dividends stay raw for display
        series = {r[0]: r[1:] for r in rows}
        if len(series) >= 2:
            by_inst[inst.pk] = series
    instruments = [i for i in instruments if i.pk in by_inst]
    if not instruments:
        data = {"version": version, "market": ms.code, "currency": ms.currency, "benchmark": None, "days": [], "instruments": [], "indices": [], "daily": {}, "intraday": {}, "intradaySessions": [], "excluded": []}
        with _ds_lock:
            _ds_cache[ms.code] = {"version": version, "day": today_local(ms.code), "data": data}
        return data

    bench = next((i for i in instruments if i.is_benchmark), None)
    calendar_dates = sorted(by_inst[bench.pk].keys()) if bench else sorted({d for s in by_inst.values() for d in s})
    first_dates = {i.symbol: min(by_inst[i.pk]) for i in instruments}
    window_start = max(first_dates.values())
    excluded = []
    # Don't let one recent listing shrink everyone's history by more than a year.
    if window_start > calendar_dates[0] + timedelta(days=365):
        for i in list(instruments):
            if first_dates[i.symbol] > calendar_dates[0] + timedelta(days=365):
                excluded.append({"symbol": i.symbol, "reason": f"History starts {first_dates[i.symbol]}"})
                instruments.remove(i)
        window_start = max(first_dates[i.symbol] for i in instruments)
    days = [d for d in calendar_dates if d >= window_start]

    daily: dict[str, list] = {}
    metas_eq, metas_idx = [], []
    actions_by_inst: dict[int, list] = {}
    for a in CorporateAction.objects.filter(instrument__in=instruments, ex_date__gte=days[0]).order_by("ex_date"):
        actions_by_inst.setdefault(a.instrument_id, []).append(a)

    for inst in instruments:
        series = by_inst[inst.pk]
        out = []
        prev = None
        for d in days:
            bar = series.get(d)
            if bar is None:
                if prev is None:  # before the first stored bar: a flat zero-volume bar at the first close, so it is recognisable as synthetic
                    c = next(series[x] for x in sorted(series) if x >= d)[3]
                else:
                    c = prev[3]
                bar = (c, c, c, c, 0)
            out.append([bar[0], bar[1], bar[2], bar[3], int(bar[4])])
            prev = bar
        daily[inst.symbol] = out
        meta = _instrument_meta(inst, out[-1][3], actions_by_inst.get(inst.pk, []))
        (metas_idx if inst.kind == Instrument.Kind.INDEX else metas_eq).append(meta)

    # Recent intraday sessions (from the benchmark's minute bars)
    intraday: dict[str, list] = {}
    sessions: list[str] = []
    since = timezone.now() - timedelta(days=14)
    ref = bench or instruments[0]
    ref_days = sorted({ts.astimezone(ms.tz).date() for ts in MinuteBar.objects.filter(instrument=ref, ts__gte=since).values_list("ts", flat=True)})
    ref_days = [d for d in ref_days if d in set(days)][-INTRADAY_SESSIONS:]
    if ref_days:
        start = datetime.combine(ref_days[0], datetime.min.time(), tzinfo=ms.tz)
        allowed = set(ref_days)
        for inst in instruments:
            rows = MinuteBar.objects.filter(instrument=inst, ts__gte=start).order_by("ts").values_list("ts", "open", "high", "low", "close", "volume")
            intraday[inst.symbol] = [[wall_epoch(r[0], ms.code), r[1], r[2], r[3], r[4], int(r[5])] for r in rows if r[0].astimezone(ms.tz).date() in allowed]
        sessions = [d.isoformat() for d in ref_days]

    data = {
        "version": version,
        "market": ms.code,
        "currency": ms.currency,
        "days": [d.isoformat() for d in days],
        "instruments": metas_eq,
        "indices": metas_idx,
        "benchmark": bench.symbol if bench else None,
        "daily": daily,
        "intraday": intraday,
        "intradaySessions": sessions,
        "excluded": excluded,
        "holidays": [h["date"] for h in holidays_payload(ms.code)],
    }
    with _ds_lock:
        _ds_cache[ms.code] = {"version": version, "day": today_local(ms.code), "data": data}
    return data


def aligned_series(inst: Instrument, ds: dict) -> dict | None:
    """One stock's daily bars on the dataset's session calendar (same rules as build_dataset:
    missing sessions carry the previous close as a flat zero-volume bar; so do sessions before the first stored bar).

    Returns {"meta", "daily": [[o,h,l,c,v], ...] one per ds["days"], "historyStart"} or None."""
    days = [date.fromisoformat(d) for d in ds["days"]]
    rows = list(DailyBar.objects.filter(instrument=inst, date__gte=days[0]).order_by("date").values_list("date", "open", "high", "low", "close", "volume"))
    rows, _ = apply_manual(rows, inst)
    series = {r[0]: r[1:] for r in rows}
    if len(series) < 2:
        return None
    first = min(series)
    out, prev = [], None
    for d in days:
        bar = series.get(d)
        if bar is None:
            # Before listing: a flat zero-volume bar at the first real close (never the first bar's real volume), so
            # model code can recognise and skip it. After listing: carry the previous close, zero volume.
            c = series[first][3] if prev is None else prev[3]
            bar = (c, c, c, c, 0)
        out.append([bar[0], bar[1], bar[2], bar[3], int(bar[4])])
        prev = bar
    actions = list(CorporateAction.objects.filter(instrument=inst, ex_date__gte=days[0]).order_by("ex_date"))
    return {"meta": _instrument_meta(inst, out[-1][3], actions), "days": ds["days"], "daily": out, "historyStart": first.isoformat(), "loaded": inst.is_active}


def holidays_payload(market: str = "IN") -> list[dict]:
    return [{"date": h.date.isoformat(), "name": h.name} for h in MarketHoliday.objects.filter(exchange=spec(market).holiday_exchange)]


# --------------------------------------------------------------------------- quotes & candles
def quote_from_dataset(ds: dict, symbol: str, src: dict) -> dict | None:
    bars = ds["daily"].get(symbol)
    if not bars or len(bars) < 2:
        return None
    last, prev = bars[-1], bars[-2]
    year = bars[-252:]
    meta = next((m for m in ds["instruments"] + ds["indices"] if m["symbol"] == symbol), {})
    return {
        "symbol": symbol,
        "last": last[3],
        "prevClose": prev[3],
        "change": last[3] - prev[3],
        "changePct": last[3] / prev[3] - 1 if prev[3] else 0,
        "open": last[0],
        "high": last[1],
        "low": last[2],
        "volume": last[4],
        "asOf": src["asOf"],
        "sourceKind": src["kind"],
        "status": meta.get("status", "ACTIVE"),
        "high52": max(b[1] for b in year),
        "low52": min(b[2] for b in year),
        "sessionDate": ds["days"][-1],
    }


TF_SESSIONS = {"1D": 1, "5D": 5, "1M": 21, "3M": 63, "6M": 126, "1Y": 252, "5Y": 1260, "MAX": 10**9}
MINUTES = {"1m": 1, "5m": 5, "15m": 15, "1h": 60}


def supported_intervals(tf: str) -> list[str]:
    if tf == "1D":
        return ["1m", "5m", "15m", "1h"]
    if tf == "5D":
        return ["1m", "5m", "15m", "1h", "1d"]
    return ["1d"]


def default_interval(tf: str) -> str:
    return "5m" if tf == "1D" else "15m" if tf == "5D" else "1d"


def _aggregate(bars: list[list], minutes: int) -> list[dict]:
    out: list[dict] = []
    for t, o, h, l, c, v in bars:
        day_start = t - t % 86400 + (9 * 60 + 15) * 60
        bucket = day_start + ((t - day_start) // (minutes * 60)) * minutes * 60
        if out and out[-1]["time"] == bucket:
            last = out[-1]
            last["high"] = max(last["high"], h)
            last["low"] = min(last["low"], l)
            last["close"] = c
            last["volume"] += v
        else:
            out.append({"time": bucket, "open": o, "high": h, "low": l, "close": c, "volume": v})
    return out


def candles(ds: dict, symbol: str, tf: str, interval: str) -> dict:
    tf = tf if tf in TF_SESSIONS else "6M"
    valid = interval if interval in supported_intervals(tf) else default_interval(tf)
    if valid != "1d" and ds["intraday"].get(symbol):
        bars = ds["intraday"][symbol]
        if tf == "1D":
            last_day = bars[-1][0] // 86400
            bars = [b for b in bars if b[0] // 86400 == last_day]
        return {"candles": _aggregate(bars, MINUTES[valid]), "interval": valid, "intraday": True, "warmup": 0}
    daily = ds["daily"].get(symbol, [])
    n = min(len(daily), TF_SESSIONS[tf])
    warmup = min(60, len(daily) - n)
    start = len(daily) - n - warmup
    rows = [
        {"time": ds["days"][start + k], "open": b[0], "high": b[1], "low": b[2], "close": b[3], "volume": b[4]}
        for k, b in enumerate(daily[start:])
    ]
    return {"candles": rows, "interval": "1d", "intraday": False, "warmup": warmup}

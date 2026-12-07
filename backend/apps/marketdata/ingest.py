"""Write side of market data: pull from the configured source into the database."""

from __future__ import annotations

import logging
import math
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta

from django.conf import settings
from django.db import connections, models, transaction
from django.utils import timezone

from .adjustments import is_phantom_bar
from .calendar import is_holiday, is_market_open, spec, today_local
from .models import CorporateAction, DailyBar, Instrument, MinuteBar, SyncRun
from .sources import MarketDataSource, SourceError, get_source

log = logging.getLogger(__name__)
MINUTE_RETENTION_DAYS = 30


def data_version() -> int:
    """Changes whenever any process writes market data (every write path records a SyncRun).

    Read from the database rather than the cache so the web server sees writes made by
    the separate feed process even with the per-process memory cache.
    """
    # "ondemand" runs only touch stocks outside the app dataset, so they don't invalidate it.
    return SyncRun.objects.filter(rows__gt=0).exclude(kind__in=["news", "bars5m", "ondemand"]).order_by("-id").values_list("id", flat=True).first() or 0


def _upsert_kwargs(unique_fields: list[str]) -> dict:
    """bulk_create upsert options for the active backend. PostgreSQL and SQLite need the conflict target; MySQL and
    MariaDB use ON DUPLICATE KEY UPDATE on any unique key and refuse an explicit target."""
    from django.db import connection

    kw: dict = {"update_conflicts": True}
    if connection.features.supports_update_conflicts_with_target:
        kw["unique_fields"] = unique_fields
    return kw


def _upsert_daily(inst: Instrument, bars, source: str, provisional_today: bool) -> int:
    today = today_local(inst.market)
    rows = []
    dropped = 0
    for b in bars:
        # Data hygiene: the vendor emits placeholder bars (zero volume, four identical prices) on days it has no
        # data, and bars dated on exchange holidays. Neither is a session; storing them puts fake flat returns into
        # every model's history and makes holiday-dated forecasts look resolvable. Weekend bars are left to the nightly
        # cleaner, which keeps full special sessions (Budget Saturdays) and drops sparse Muhurat ones.
        if is_phantom_bar(inst.kind, b.open, b.high, b.low, b.close, b.volume) or is_holiday(b.date, inst.market):
            dropped += 1
            continue
        rows.append(DailyBar(
            instrument=inst, date=b.date, open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume,
            provisional=provisional_today and b.date == today, source=source,
        ))
    if dropped:
        log.info("%s: dropped %d phantom/non-session bars from the vendor feed", inst.symbol, dropped)
    if not rows:
        return 0
    DailyBar.objects.bulk_create(
        rows, batch_size=500, update_fields=["open", "high", "low", "close", "volume", "provisional", "source", "updated_at"],
        **_upsert_kwargs(["instrument", "date"]),
    )
    return len(rows)


def _upsert_minutes(inst: Instrument, bars, source: str) -> int:
    rows = [MinuteBar(instrument=inst, ts=b.ts, open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume, source=source) for b in bars]
    if not rows:
        return 0
    MinuteBar.objects.bulk_create(
        rows, batch_size=1000, update_fields=["open", "high", "low", "close", "volume", "source"],
        **_upsert_kwargs(["instrument", "ts"]),
    )
    return len(rows)


def _provisional_daily_from_minutes(inst: Instrument, day: date, source: str) -> None:
    """Build (or refresh) the in-progress session bar from that day's 1-minute bars."""
    start = datetime.combine(day, datetime.min.time(), tzinfo=spec(inst.market).tz)
    mins = list(MinuteBar.objects.filter(instrument=inst, ts__gte=start, ts__lt=start + timedelta(days=1)).order_by("ts").values_list("open", "high", "low", "close", "volume"))
    if not mins:
        return
    existing = DailyBar.objects.filter(instrument=inst, date=day).first()
    if existing and not existing.provisional and not is_market_open(market=inst.market):
        return  # final EOD bar already stored
    o = mins[0][0]
    h = max(m[1] for m in mins)
    l = min(m[2] for m in mins)
    c = mins[-1][3]
    v = sum(m[4] for m in mins)
    DailyBar.objects.update_or_create(
        instrument=inst, date=day,
        defaults={"open": o, "high": h, "low": l, "close": c, "volume": v, "provisional": is_market_open(market=inst.market), "source": source},
    )


def _store_actions(inst: Instrument, actions, source: str) -> bool:
    """Returns True when a split/bonus appears that wasn't stored before (history must be re-fetched)."""
    new_split = False
    for a in actions:
        _, created = CorporateAction.objects.update_or_create(
            instrument=inst, ex_date=a.ex_date, type=a.type,
            defaults={"ratio": a.ratio, "amount": a.amount, "source": source},
        )
        if created and a.type == "SPLIT":
            new_split = True
    return new_split


def _history_start(years: int, market: str = "IN") -> date:
    return today_local(market) - timedelta(days=int(years * 365.25) + 10)


def fetch_history(inst: Instrument, src: MarketDataSource, years: int, full: bool = False):
    last = DailyBar.objects.filter(instrument=inst, provisional=False).order_by("-date").values_list("date", flat=True).first()
    start = _history_start(years, inst.market)
    incremental = bool(last and not full)
    if incremental:
        start = max(start, last - timedelta(days=10))
    bars, actions = src.fetch_daily(inst, start)
    return bars, actions, incremental


def store_history(inst: Instrument, src: MarketDataSource, fetched, years: int) -> int:
    bars, actions, incremental = fetched
    with transaction.atomic():
        new_split = _store_actions(inst, actions, src.name)
        if new_split and incremental:
            # The vendor re-adjusted the whole series for the new split; reload everything.
            log.info("%s: new split detected, reloading full history", inst.symbol)
            DailyBar.objects.filter(instrument=inst).delete()
            bars, _ = src.fetch_daily(inst, _history_start(years, inst.market))
        return _upsert_daily(inst, bars, src.name, provisional_today=is_market_open(market=inst.market))


def store_intraday(inst: Instrument, src: MarketDataSource, bars) -> int:
    with transaction.atomic():
        n = _upsert_minutes(inst, bars, src.name)
        session_days = sorted({b.ts.astimezone(spec(inst.market).tz).date() for b in bars})
        if session_days:
            latest = session_days[-1]
            has_final = DailyBar.objects.filter(instrument=inst, date=latest, provisional=False).exists()
            if not has_final or is_market_open(market=inst.market):
                _provisional_daily_from_minutes(inst, latest, src.name)
    return n


def ingest_intraday_for(inst: Instrument, src: MarketDataSource, days: int) -> int:
    return store_intraday(inst, src, src.fetch_intraday(inst, days))


def _run(kind: str, instruments, fetch, store, workers: int) -> SyncRun:
    """Fetch in parallel (network-bound), write sequentially (SQLite allows one writer)."""
    src = get_source()
    run = SyncRun.objects.create(kind=kind, source=src.name)
    total = 0
    errors: list[str] = []

    def fetch_in_thread(inst):
        try:
            return fetch(inst, src)
        finally:
            connections.close_all()  # thread-local DB connections opened by the fetch step

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(fetch_in_thread, inst): inst for inst in instruments}
        for f in as_completed(futures):
            inst = futures[f]
            try:
                total += store(inst, src, f.result())
            except SourceError as e:
                errors.append(f"{inst.symbol}: {e}")
            except Exception as e:  # keep going for other symbols
                log.exception("ingest failed for %s", inst.symbol)
                errors.append(f"{inst.symbol}: {type(e).__name__}: {e}")
    run.finished_at = timezone.now()
    run.rows = total
    run.ok = not errors
    run.message = "\n".join(errors)[:5000]
    run.save()
    return run


def _traded_symbols(open_only: bool) -> list[str]:
    """Stocks outside the app universe that users trade: open orders need 1-minute bars to fill,
    and holdings need fresh daily closes to be valued."""
    from apps.trading.models import Order

    qs = Order.objects.filter(status=Order.Status.OPEN) if open_only else Order.objects.all()
    return list(qs.values_list("symbol", flat=True).distinct())


def ingest_history(symbols: list[str] | None = None, years: int | None = None, full: bool = False, workers: int = 4, market: str | None = None) -> SyncRun:
    years = years or settings.HISTORY_YEARS
    # App universe, the research-only universe, and any stock someone has traded (daily bars only for those).
    qs = Instrument.objects.filter(
        models.Q(is_active=True) | models.Q(in_research=True) | models.Q(symbol__in=_traded_symbols(open_only=False))
    ).exclude(status=Instrument.Status.DELISTED)
    if market:
        qs = qs.filter(market=market)
    if symbols:
        qs = qs.filter(symbol__in=symbols)
    run = _run(
        "history", list(qs),
        lambda inst, src: fetch_history(inst, src, years, full),
        lambda inst, src, fetched: store_history(inst, src, fetched, years),
        workers,
    )
    recompute_stats()
    return run


def ingest_intraday(symbols: list[str] | None = None, days: int = 1, workers: int = 6, market: str | None = None) -> SyncRun:
    # App universe plus stocks with resting orders (their limit/stop orders fill from these bars).
    qs = Instrument.objects.filter(models.Q(is_active=True) | models.Q(symbol__in=_traded_symbols(open_only=True)))
    if market:
        qs = qs.filter(market=market)
    if symbols:
        qs = qs.filter(symbol__in=symbols)
    run = _run(
        "intraday" if days > 1 else "feed", list(qs),
        lambda inst, src: src.fetch_intraday(inst, days),
        store_intraday,
        workers,
    )
    prune_minutes()
    return run


_ondemand_locks: dict[int, threading.Lock] = {}
_ondemand_guard = threading.Lock()


def ondemand_history(inst: Instrument) -> str | None:
    """Fetch (or top up) one stock's daily history when a user opens it. Returns an error message or None.

    One fetch per stock at a time: concurrent requests for the same stock wait and reuse the result."""
    with _ondemand_guard:
        lock = _ondemand_locks.setdefault(inst.pk, threading.Lock())
    with lock:
        src = get_source()
        run = SyncRun.objects.create(kind="ondemand", source=src.name, message=inst.symbol)
        try:
            run.rows = store_history(inst, src, fetch_history(inst, src, settings.HISTORY_YEARS), settings.HISTORY_YEARS)
            run.ok = True
            return None
        except Exception as e:
            log.warning("on-demand history failed for %s: %s", inst.symbol, e)
            run.message = f"{inst.symbol}: {e}"[:5000]
            return str(e)[:200]
        finally:
            run.finished_at = timezone.now()
            run.save()


def ondemand_intraday(inst: Instrument, days: int = 5) -> str | None:
    """Fetch one stock's recent 1-minute bars when a user opens its intraday chart. Returns an error or None.
    Recorded as an "ondemand" run (message "1m:<symbol>"), which does not invalidate the app dataset."""
    with _ondemand_guard:
        lock = _ondemand_locks.setdefault(-inst.pk, threading.Lock())
    with lock:
        src = get_source(fast=True)
        run = SyncRun.objects.create(kind="ondemand", source=src.name, message=f"1m:{inst.symbol}")
        try:
            run.rows = ingest_intraday_for(inst, src, days)
            run.ok = True
            return None
        except Exception as e:
            log.warning("on-demand 1-minute bars failed for %s: %s", inst.symbol, e)
            run.message = f"1m:{inst.symbol}: {e}"[:5000]
            return str(e)[:200]
        finally:
            run.finished_at = timezone.now()
            run.save()


def refresh_instrument(inst: Instrument) -> bool:
    """Synchronous single-symbol refresh used when an order needs a current price."""
    run = None
    try:
        src = get_source(fast=True)  # never keep an order waiting on a slow source
        run = SyncRun.objects.create(kind="refresh", source=src.name, message=inst.symbol)
        run.rows = ingest_intraday_for(inst, src, 1)
        run.ok = True
        return True
    except Exception as e:
        log.warning("price refresh failed for %s: %s", inst.symbol, e)
        if run:
            run.message = f"{inst.symbol}: {e}"[:5000]
        return False
    finally:
        if run:
            run.finished_at = timezone.now()
            run.save()


def store_bars5m(inst: Instrument, src: MarketDataSource, bars) -> int:
    from .models import Bar5m

    rows = [Bar5m(instrument=inst, ts=b.ts, open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume) for b in bars]
    if rows:
        Bar5m.objects.bulk_create(rows, batch_size=1000, update_fields=["open", "high", "low", "close", "volume"], **_upsert_kwargs(["instrument", "ts"]))
    return len(rows)


def ingest_bars5m(symbols: list[str] | None = None, market: str | None = None, workers: int = 4) -> SyncRun:
    """Download 60 days of 5-minute bars (kept permanently, so history grows over time)."""
    qs = Instrument.objects.filter(is_active=True)
    if market:
        qs = qs.filter(market=market)
    if symbols:
        qs = qs.filter(symbol__in=symbols)
    return _run("bars5m", list(qs), lambda inst, src: src.fetch_bars(inst, "5m", "60d"), store_bars5m, workers)


def prune_minutes() -> None:
    MinuteBar.objects.filter(ts__lt=timezone.now() - timedelta(days=MINUTE_RETENTION_DAYS)).delete()


def _returns(closes: list[float]) -> list[float]:
    return [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes)) if closes[i - 1]]


def recompute_stats(window: int = 252) -> None:
    for market in Instrument.objects.values_list("market", flat=True).distinct():
        _recompute_market_stats(market, window)


def _recompute_market_stats(market: str, window: int) -> None:
    bench = Instrument.objects.filter(is_benchmark=True, market=market).first()
    bench_closes = dict(DailyBar.objects.filter(instrument=bench).order_by("-date").values_list("date", "close")[: window + 1]) if bench else {}
    for inst in Instrument.objects.filter(is_active=True, market=market):
        rows = list(DailyBar.objects.filter(instrument=inst).order_by("-date").values_list("date", "close", "volume")[: window + 1])[::-1]
        if len(rows) < 30:
            continue
        rets = _returns([r[1] for r in rows])
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / max(1, len(rets) - 1)
        inst.volatility = math.sqrt(var) * math.sqrt(252)
        inst.avg_volume = sum(r[2] for r in rows[-50:]) / len(rows[-50:])
        if bench_closes and inst.kind == Instrument.Kind.EQUITY:
            pairs = [(r[1], bench_closes[r[0]]) for r in rows if r[0] in bench_closes]
            rs = _returns([p[0] for p in pairs])
            rb = _returns([p[1] for p in pairs])
            if len(rb) > 20:
                mb = sum(rb) / len(rb)
                ms = sum(rs) / len(rs)
                cov = sum((a - ms) * (b - mb) for a, b in zip(rs, rb)) / (len(rb) - 1)
                vb = sum((b - mb) ** 2 for b in rb) / (len(rb) - 1)
                inst.beta = cov / vb if vb else None
        elif inst.kind == Instrument.Kind.INDEX:
            inst.beta = 1.0 if inst.is_benchmark else inst.beta
        inst.save(update_fields=["volatility", "avg_volume", "beta", "updated_at"])

import json
import threading
import time
from datetime import date, datetime, timedelta

from django.db.models import Case, IntegerField, Q, Value, When
from django.utils import timezone
from django.http import HttpResponse, StreamingHttpResponse
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import AllowAny, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.audit import audit

from . import services
from .calendar import MARKETS, market_session
from .ingest import ingest_history, ingest_intraday
from .models import DailyBar, Instrument, MinuteBar, NewsItem, SyncRun
from .news import recent_news, serialize_news

def get_market(request) -> str:
    m = str(request.query_params.get("market", "IN")).upper()
    if m not in MARKETS:
        raise ValidationError({"market": [f"Unknown market '{m}'. Use one of: {', '.join(MARKETS)}."]})
    return m


_json_lock = threading.Lock()
_json_cache: dict = {"key": None, "bytes": b""}


def _dataset_bytes(ds: dict) -> bytes:
    key = (ds.get("market"), ds["version"], ds["days"][-1] if ds["days"] else None, id(ds))
    with _json_lock:
        if _json_cache["key"] != key:
            _json_cache["bytes"] = json.dumps(ds, separators=(",", ":")).encode()
            _json_cache["key"] = key
        return _json_cache["bytes"]


class BootstrapView(APIView):
    """Everything the frontend needs to render real market data in one (gzip-compressed) response."""

    throttle_scope = "bootstrap"

    def get(self, request):
        market = get_market(request)
        ds = services.build_dataset(market)
        head = {"source": services.source_info(market), "holidays": services.holidays_payload(market), "news": recent_news(market=market)}
        body = json.dumps(head, separators=(",", ":"))[:-1].encode() + b',"dataset":' + _dataset_bytes(ds) + b"}"
        resp = HttpResponse(body, content_type="application/json")
        resp["Cache-Control"] = "private, no-cache"
        return resp


class MarketLatestView(APIView):
    """Incremental update for an already-loaded client: the last two sessions' daily bars,
    the latest session's 1-minute bars, and news newer than `newsSince`. Polled about once a minute."""

    def get(self, request):
        market = get_market(request)
        ds = services.build_dataset(market)
        out: dict = {"version": ds["version"], "source": services.source_info(market)}
        if str(ds["version"]) != request.query_params.get("version") and ds["days"]:
            tail = 2
            out["tail"] = {
                "days": ds["days"][-tail:],
                "daily": {s: rows[-tail:] for s, rows in ds["daily"].items()},
                "intradaySessions": ds["intradaySessions"],
                "intraday": {},
            }
            if ds["intradaySessions"]:
                last = date.fromisoformat(ds["intradaySessions"][-1])
                day_no = (last - date(1970, 1, 1)).days
                out["tail"]["intraday"] = {s: [b for b in bars if b[0] // 86400 == day_no] for s, bars in ds["intraday"].items()}
        try:
            since = int(request.query_params.get("newsSince", "0"))
        except ValueError:
            since = 0
        out["news"] = recent_news(since_id=since, market=market) if since else []
        return Response(out)


class NewsView(APIView):
    def get(self, request):
        qs = NewsItem.objects.filter(market=get_market(request))
        p = request.query_params
        if p.get("symbol"):
            sym = p["symbol"].upper()
            qs = [n for n in qs.filter(published_at__gte=timezone.now() - timedelta(days=365)) if sym in n.symbols]
        else:
            qs = list(qs.filter(published_at__gte=timezone.now() - timedelta(days=365)))
        if p.get("category"):
            qs = [n for n in qs if n.category == p["category"]]
        if p.get("from"):
            qs = [n for n in qs if n.session_date.isoformat() >= p["from"]]
        if p.get("to"):
            qs = [n for n in qs if n.session_date.isoformat() <= p["to"]]
        return Response([serialize_news(n) for n in qs[:500]])


class StreamView(APIView):
    """Server-Sent Events: live ticks for one market, pushed as they arrive (batched twice a second).

    Each event: data: {"ticks": [{"s": symbol, "p": price, "t": epoch ms, "c": change, "cp": change %, "v": day volume}], "hub": {...}}
    The stream ends after a few minutes; clients reconnect (that also re-checks the auth token).
    """

    throttle_scope = "bootstrap"

    def get(self, request):
        from .stream import hub

        market = get_market(request)
        hub.ensure_started()

        def events():
            yield "retry: 3000\n\n"
            seq = 0
            end = time.time() + 300
            while time.time() < end:
                ticks = hub.since(seq, market)
                if ticks:
                    seq = max(t.seq for t in ticks)
                    yield "data: " + json.dumps({"ticks": [t.as_dict() for t in ticks], "hub": hub.status()}, separators=(",", ":")) + "\n\n"
                else:
                    yield ": ping\n\n"
                hub.wait(seq, 15)
                time.sleep(0.5)

        resp = StreamingHttpResponse(events(), content_type="text/event-stream")
        resp["Cache-Control"] = "no-cache, no-transform"
        resp["X-Accel-Buffering"] = "no"  # nginx: don't buffer
        resp["Content-Encoding"] = "identity"  # keeps GZipMiddleware from buffering the stream
        return resp


class IntradayBarsView(APIView):
    """5-minute bars for a stock and its market benchmark: stored history (up to 60+ days)
    plus today's session built from 1-minute bars. Times are exchange wall-clock seconds."""

    def get(self, request, symbol: str):
        from .calendar import spec, wall_epoch
        from .ingest import ingest_bars5m
        from .models import Bar5m

        inst = Instrument.objects.filter(symbol=symbol.upper(), is_active=True).first()
        if inst is None:
            raise NotFound(f"No instrument {symbol}")
        bench = Instrument.objects.filter(market=inst.market, is_benchmark=True).first()
        targets = [i for i in (inst, bench) if i]
        missing = [i.symbol for i in targets if not Bar5m.objects.filter(instrument=i).exists()]
        if missing:
            ingest_bars5m(symbols=missing)  # first use: fetch 60 days on demand
        ms = spec(inst.market)
        out = {}
        for i in targets:
            rows = {wall_epoch(ts, ms.code): [o, h, l, c, int(v)] for ts, o, h, l, c, v in Bar5m.objects.filter(instrument=i).values_list("ts", "open", "high", "low", "close", "volume")}
            # Days with 1-minute bars (always includes today, live) are rebuilt from them: fresher.
            agg: dict[int, list] = {}
            for ts, o, h, l, c, v in MinuteBar.objects.filter(instrument=i).order_by("ts").values_list("ts", "open", "high", "low", "close", "volume"):
                w = wall_epoch(ts, ms.code)
                b = w - w % 300
                cur = agg.get(b)
                agg[b] = [o, h, l, c, int(v)] if cur is None else [cur[0], max(cur[1], h), min(cur[2], l), c, cur[4] + int(v)]
            minute_days = {b // 86400 for b in agg}
            rows = {t: r for t, r in rows.items() if t // 86400 not in minute_days}
            rows.update(agg)
            out[i.symbol] = [[t, *rows[t]] for t in sorted(rows)]
        return Response({"symbol": inst.symbol, "market": inst.market, "benchmark": bench.symbol if bench else None, "interval": 5, "bars": out})


class MarketStatusView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        return Response(services.source_info(get_market(request)))


class MarketsView(APIView):
    """Markets the app supports, with their session hours and currency."""

    permission_classes = [AllowAny]

    def get(self, request):
        return Response([
            {"code": m.code, "name": m.name, "currency": m.currency, "timezone": str(m.tz), "tzLabel": m.tz_label,
             "open": f"{m.open:%H:%M}", "close": f"{m.close:%H:%M}", "preOpen": f"{m.pre_open:%H:%M}", "session": market_session(market=m.code)}
            for m in MARKETS.values()
        ])


class InstrumentsView(APIView):
    """Search the whole instrument master (every listed stock), best matches first.

    `loaded` is true for stocks in the app dataset (live prices); the others get their
    daily history on demand from GET /market/series/<symbol>."""

    def get(self, request):
        q = request.query_params.get("q", "").strip()
        qs = Instrument.objects.filter(market=get_market(request), kind=Instrument.Kind.EQUITY).exclude(status=Instrument.Status.DELISTED)
        if q:
            qs = qs.filter(Q(symbol__icontains=q) | Q(name__icontains=q) | Q(sector__icontains=q) | Q(isin__iexact=q))
            qs = qs.annotate(rank=Case(
                When(symbol__iexact=q, then=Value(0)), When(symbol__istartswith=q, then=Value(1)),
                When(name__istartswith=q, then=Value(2)), default=Value(3), output_field=IntegerField(),
            )).order_by("rank", "-is_active", "-in_research", "symbol")
        else:
            qs = qs.order_by("-is_active", "display_order", "symbol")
        try:
            limit = max(1, min(50, int(request.query_params.get("limit", 20))))
        except ValueError:
            limit = 20
        return Response(
            [
                {
                    "symbol": i.symbol, "name": i.name, "market": i.market, "currency": i.currency, "exchange": i.exchange, "kind": i.kind, "sector": i.sector,
                    "industry": i.industry, "isin": i.isin, "status": i.status, "lotSize": i.lot_size, "tickSize": float(i.tick_size), "loaded": i.is_active,
                }
                for i in qs[:limit]
            ]
        )


class SeriesView(APIView):
    """One stock's daily bars aligned to the app's session calendar, for stocks outside the
    loaded dataset. History is fetched from the data source on first use and refreshed when stale."""

    throttle_scope = "bootstrap"

    def get(self, request, symbol: str):
        from .calendar import is_market_open
        from .ingest import ondemand_history

        inst = Instrument.objects.filter(symbol=symbol.upper(), kind=Instrument.Kind.EQUITY).first()
        if inst is None:
            raise NotFound(f"No stock {symbol}")
        ds = services.build_dataset(inst.market)
        if not ds["days"]:
            raise NotFound("The server has no market data yet.")
        last_day = date.fromisoformat(ds["days"][-1])
        latest = DailyBar.objects.filter(instrument=inst).order_by("-date").values_list("date", "provisional", "updated_at").first()
        last_bar = latest[0] if latest else None
        stale = (
            last_bar is None or last_bar < last_day
            # today's in-progress bar: refresh at most every 5 minutes while the market is open
            or (latest[1] and is_market_open(market=inst.market) and (timezone.now() - latest[2]).total_seconds() > 300)
        )
        # The source can lag a session for small stocks: retry at most every 5 minutes, not on every open.
        recent = SyncRun.objects.filter(kind="ondemand", message__startswith=inst.symbol, started_at__gte=timezone.now() - timedelta(minutes=5)).exists()
        if stale and not recent and inst.status != Instrument.Status.DELISTED:
            err = ondemand_history(inst)
            if err and last_bar is None:
                raise NotFound(f"Price history for {inst.symbol} is not available from the data source ({err}).")
        series = services.aligned_series(inst, ds)
        if series is None:
            raise NotFound(f"Not enough price history for {inst.symbol}.")
        return Response(series)


class QuotesView(APIView):
    def get(self, request):
        market = get_market(request)
        ds = services.build_dataset(market)
        src = services.source_info(market)
        raw = request.query_params.get("symbols", "")
        symbols = [s.strip().upper() for s in raw.split(",") if s.strip()] or [m["symbol"] for m in ds["instruments"] + ds["indices"]]
        out = [q for s in symbols[:100] if (q := services.quote_from_dataset(ds, s, src))]
        return Response({"source": src, "quotes": out})


class MinutesView(APIView):
    """One stock's 1-minute bars for the last few sessions, for stocks outside the app dataset
    (which carries minute bars for the app stocks only). Fetched from the data source on demand:
    at most once per 2 minutes per stock while the market is open, once per hour otherwise,
    so browsing many stocks cannot get the server rate-limited by the source."""

    throttle_scope = "bootstrap"

    def get(self, request, symbol: str):
        from .calendar import is_market_open, wall_epoch
        from .ingest import ondemand_intraday

        inst = Instrument.objects.filter(symbol=symbol.upper()).first()
        if inst is None:
            raise NotFound(f"No stock {symbol}")
        open_now = is_market_open(market=inst.market)
        latest = MinuteBar.objects.filter(instrument=inst).order_by("-ts").values_list("ts", flat=True).first()
        max_age = timedelta(minutes=2) if open_now else timedelta(hours=12)
        stale = latest is None or timezone.now() - latest > max_age
        cooldown = timedelta(minutes=2) if open_now else timedelta(hours=1)
        recent = SyncRun.objects.filter(kind="ondemand", message__startswith=f"1m:{inst.symbol}", started_at__gte=timezone.now() - cooldown).exists()
        error = None
        if stale and not recent and inst.status != Instrument.Status.DELISTED:
            error = ondemand_intraday(inst, days=services.INTRADAY_SESSIONS + 2)
        ms = services.spec(inst.market)
        sessions = sorted({ts.astimezone(ms.tz).date() for ts in MinuteBar.objects.filter(instrument=inst, ts__gte=timezone.now() - timedelta(days=14)).values_list("ts", flat=True)})[-services.INTRADAY_SESSIONS:]
        rows = []
        if sessions:
            start = datetime.combine(sessions[0], datetime.min.time(), tzinfo=ms.tz)
            rows = [[wall_epoch(r[0], inst.market), r[1], r[2], r[3], r[4], int(r[5])]
                    for r in MinuteBar.objects.filter(instrument=inst, ts__gte=start).order_by("ts").values_list("ts", "open", "high", "low", "close", "volume")]
        if not rows and error:
            raise NotFound(f"1-minute prices for {inst.symbol} are not available from the data source right now ({error}).")
        return Response({"symbol": inst.symbol, "bars": rows, "sessions": [d.isoformat() for d in sessions], "live": open_now})


class CandlesView(APIView):
    def get(self, request, symbol: str):
        inst = Instrument.objects.filter(symbol=symbol.upper()).first()
        market = inst.market if inst else get_market(request)
        ds = services.build_dataset(market)
        symbol = symbol.upper()
        if symbol not in ds["daily"]:
            raise NotFound(f"No data for {symbol}")
        tf = request.query_params.get("tf", "6M")
        interval = request.query_params.get("interval", "1d")
        return Response({"symbol": symbol, "source": services.source_info(market), **services.candles(ds, symbol, tf, interval)})


class DataStatusView(APIView):
    """Admin: freshness of stored market data per instrument and recent ingest runs."""

    permission_classes = [IsAdminUser]

    def get(self, request):
        rows = []
        # Stocks that are only in the searchable master (no stored bars) are left out.
        for inst in Instrument.objects.filter(Q(is_active=True) | Q(in_research=True) | Q(daily_bars__isnull=False)).distinct():
            last_d = DailyBar.objects.filter(instrument=inst).order_by("-date").first()
            last_m = MinuteBar.objects.filter(instrument=inst).order_by("-ts").values_list("ts", flat=True).first()
            rows.append({
                "symbol": inst.symbol, "market": inst.market, "active": inst.is_active, "status": inst.status,
                "dailyBars": DailyBar.objects.filter(instrument=inst).count(),
                "lastDaily": last_d.date.isoformat() if last_d else None,
                "lastDailyProvisional": bool(last_d and last_d.provisional),
                "lastMinute": last_m.isoformat() if last_m else None,
            })
        runs = [
            {"id": r.id, "kind": r.kind, "source": r.source, "startedAt": r.started_at.isoformat(), "finishedAt": r.finished_at.isoformat() if r.finished_at else None, "ok": r.ok, "rows": r.rows, "message": r.message}
            for r in SyncRun.objects.all()[:20]
        ]
        return Response({"markets": {m: market_session(market=m) for m in MARKETS}, "instruments": rows, "runs": runs})


class SyncView(APIView):
    """Admin: run an ingest now. kind = history | intraday."""

    permission_classes = [IsAdminUser]

    def post(self, request):
        kind = request.data.get("kind", "intraday")
        symbols = request.data.get("symbols") or None
        market = request.data.get("market") or None
        if kind == "history":
            run = ingest_history(symbols=symbols, full=bool(request.data.get("full")), market=market)
        elif kind == "intraday":
            run = ingest_intraday(symbols=symbols, days=int(request.data.get("days", 1)), market=market)
        else:
            raise ValidationError({"kind": ["Must be 'history' or 'intraday'."]})
        audit("admin.market_sync", request=request, data={"kind": kind, "run": run.id, "ok": run.ok})
        return Response({"id": run.id, "ok": run.ok, "rows": run.rows, "message": run.message})

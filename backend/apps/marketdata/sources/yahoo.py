"""Yahoo Finance chart API adapter.

DEVELOPMENT / PERSONAL USE ONLY. Yahoo's public endpoints are unofficial and are
not licensed for redistributing exchange data to other users. Before a public
launch, replace with a licensed vendor (see docs/backend-architecture.html §5).
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

from ..calendar import in_regular_session, spec
from .base import Action, DayBar, MarketDataSource, MinBar, SourceError

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
BASE = "https://query1.finance.yahoo.com/v8/finance/chart/"


class YahooSource(MarketDataSource):
    name = "yahoo"
    fresh_kind = "delayed"
    label = "NSE/BSE via Yahoo Finance"
    note = (
        "Exchange prices fetched by the TrdoMode server from Yahoo Finance. Development source: "
        "may be delayed and is not licensed for public redistribution."
    )

    def __init__(self, timeout: float = 20.0, retries: int = 2):
        self.timeout = timeout
        self.retries = retries
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; TrdoMode/1.0)", "Accept": "application/json"})

    def _chart(self, ticker: str, params: dict) -> dict:
        last_err: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                r = self.session.get(BASE + requests.utils.quote(ticker, safe=""), params=params, timeout=self.timeout)
                if r.status_code == 429:
                    raise SourceError("Rate limited by Yahoo (HTTP 429)")
                payload = r.json().get("chart", {})
                if payload.get("error"):
                    err = payload["error"]
                    raise SourceError(f"{ticker}: {err.get('code')} {err.get('description')}")
                results = payload.get("result") or []
                if not results:
                    raise SourceError(f"{ticker}: empty response")
                return results[0]
            except (requests.RequestException, ValueError, SourceError) as e:
                last_err = e
                if isinstance(e, SourceError) and "Not Found" in str(e):
                    break
                if attempt < self.retries:
                    time.sleep(1.0)
        raise SourceError(str(last_err))

    @staticmethod
    def _rows(res: dict):
        ts = res.get("timestamp") or []
        q = (res.get("indicators", {}).get("quote") or [{}])[0]
        o, h, l, c, v = (q.get(k) or [] for k in ("open", "high", "low", "close", "volume"))
        for i, t in enumerate(ts):
            try:
                vals = (o[i], h[i], l[i], c[i])
            except IndexError:
                continue
            if any(x is None for x in vals):
                continue
            vol = v[i] if i < len(v) and v[i] is not None else 0
            yield t, float(vals[0]), float(vals[1]), float(vals[2]), float(vals[3]), int(vol)

    def fetch_daily(self, instrument, start: date, end: date | None = None):
        ticker = self.ticker(instrument)
        p1 = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp())
        end = end or (date.today() + timedelta(days=1))
        p2 = int(datetime(end.year, end.month, end.day, tzinfo=timezone.utc).timestamp())
        res = self._chart(ticker, {"period1": p1, "period2": p2, "interval": "1d", "events": "div,splits", "includeAdjustedClose": "false"})
        tz = spec(getattr(instrument, "market", "IN")).tz
        bars: dict[date, DayBar] = {}
        for t, o, h, l, c, v in self._rows(res):
            d = datetime.fromtimestamp(t, tz).date()
            hi, lo = max(h, o, c), min(l, o, c)
            bars[d] = DayBar(d, round(o, 2), round(hi, 2), round(lo, 2), round(c, 2), v)
        actions: list[Action] = []
        ev = res.get("events") or {}
        for s in (ev.get("splits") or {}).values():
            num, den = s.get("numerator"), s.get("denominator")
            if num and den:
                actions.append(Action(datetime.fromtimestamp(s["date"], tz).date(), "SPLIT", ratio=f"{num:g}:{den:g}"))
        for dv in (ev.get("dividends") or {}).values():
            if dv.get("amount") is not None:
                actions.append(Action(datetime.fromtimestamp(dv["date"], tz).date(), "DIVIDEND", amount=float(dv["amount"])))
        return sorted(bars.values(), key=lambda b: b.date), actions

    def fetch_bars(self, instrument, interval: str = "5m", range_: str = "60d"):
        """Intraday bars of any Yahoo interval (5m/15m: up to 60 days), regular session only."""
        ticker = self.ticker(instrument)
        step = {"5m": 300, "15m": 900, "1h": 3600}[interval]
        res = self._chart(ticker, {"range": range_, "interval": interval, "includePrePost": "false"})
        out: list[MinBar] = []
        for t, o, h, l, c, v in self._rows(res):
            ts = datetime.fromtimestamp(t - t % step, timezone.utc)
            if not in_regular_session(ts, getattr(instrument, "market", "IN")):
                continue
            out.append(MinBar(ts, round(o, 2), round(max(h, o, c), 2), round(min(l, o, c), 2), round(c, 2), v))
        return out

    def fetch_intraday(self, instrument, days: int = 1):
        ticker = self.ticker(instrument)
        days = max(1, min(days, 7))  # Yahoo serves 1-minute bars for at most 7 days per request
        res = self._chart(ticker, {"range": f"{days}d", "interval": "1m", "includePrePost": "false"})
        out: list[MinBar] = []
        for t, o, h, l, c, v in self._rows(res):
            ts = datetime.fromtimestamp(t - t % 60, timezone.utc)
            if not in_regular_session(ts, getattr(instrument, "market", "IN")):  # regular session only
                continue
            out.append(MinBar(ts, round(o, 2), round(max(h, o, c), 2), round(min(l, o, c), 2), round(c, 2), v))
        return out

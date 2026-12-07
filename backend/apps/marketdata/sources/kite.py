"""Zerodha Kite Connect historical-data adapter.

Requires a Kite Connect app with the historical-data add-on (KITE_API_KEY) and a
daily access token obtained through the Kite login flow (KITE_ACCESS_TOKEN; it
expires every day). Broker data is licensed for the account holder's own use: do
not display it to other users of a public app.

Instrument tickers use the Kite "EXCHANGE:TRADINGSYMBOL" form, e.g. "NSE:RELIANCE"
or "NSE:NIFTY 50", stored in Instrument.source_symbols["kite"].
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from django.conf import settings

from .base import DayBar, MarketDataSource, MinBar, SourceError

IST = ZoneInfo("Asia/Kolkata")
API = "https://api.kite.trade"


class KiteSource(MarketDataSource):
    name = "kite"
    fresh_kind = "live"
    label = "NSE/BSE via Kite Connect"
    note = "Exchange prices from Zerodha Kite Connect. Licensed for the account holder's own use only."

    def __init__(self, timeout: float = 20.0):
        if not settings.KITE_API_KEY or not settings.KITE_ACCESS_TOKEN:
            raise SourceError("KITE_API_KEY and KITE_ACCESS_TOKEN must be set to use the Kite source")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"X-Kite-Version": "3", "Authorization": f"token {settings.KITE_API_KEY}:{settings.KITE_ACCESS_TOKEN}"})
        self._tokens: dict[str, int] | None = None

    def _token(self, instrument) -> int:
        key = self.ticker(instrument)
        if self._tokens is None:
            self._tokens = {}
            for exch in ("NSE", "BSE"):
                r = self.session.get(f"{API}/instruments/{exch}", timeout=self.timeout)
                if r.status_code != 200:
                    raise SourceError(f"Kite instruments download failed: HTTP {r.status_code}")
                for row in csv.DictReader(io.StringIO(r.text)):
                    self._tokens[f"{row['exchange']}:{row['tradingsymbol']}"] = int(row["instrument_token"])
        if key not in self._tokens:
            raise SourceError(f"Kite has no instrument {key}")
        return self._tokens[key]

    def _candles(self, token: int, interval: str, start: datetime, end: datetime) -> list[list]:
        r = self.session.get(
            f"{API}/instruments/historical/{token}/{interval}",
            params={"from": start.strftime("%Y-%m-%d %H:%M:%S"), "to": end.strftime("%Y-%m-%d %H:%M:%S")},
            timeout=self.timeout,
        )
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code != 200 or body.get("status") != "success":
            raise SourceError(f"Kite historical error: HTTP {r.status_code} {body.get('message', '')}")
        return body["data"]["candles"]

    def fetch_daily(self, instrument, start: date, end: date | None = None):
        token = self._token(instrument)
        end = end or date.today()
        bars: list[DayBar] = []
        cur = start
        while cur <= end:  # Kite limits a day-interval request to ~2000 days
            chunk_end = min(end, cur + timedelta(days=1900))
            for ts, o, h, l, c, v in self._candles(token, "day", datetime.combine(cur, datetime.min.time()), datetime.combine(chunk_end, datetime.max.time().replace(microsecond=0))):
                d = datetime.fromisoformat(ts).astimezone(IST).date()
                bars.append(DayBar(d, float(o), float(h), float(l), float(c), int(v or 0)))
            cur = chunk_end + timedelta(days=1)
        # Kite returns split-adjusted history but no corporate-action events.
        return bars, []

    def fetch_intraday(self, instrument, days: int = 1):
        token = self._token(instrument)
        now = datetime.now(IST)
        start = (now - timedelta(days=max(1, days) + 2)).replace(hour=9, minute=0, second=0, microsecond=0)
        out = []
        for ts, o, h, l, c, v in self._candles(token, "minute", start.replace(tzinfo=None), now.replace(tzinfo=None, microsecond=0)):
            out.append(MinBar(datetime.fromisoformat(ts), float(o), float(h), float(l), float(c), int(v or 0)))
        return out

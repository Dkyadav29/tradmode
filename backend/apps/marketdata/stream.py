"""Live tick hub: one streaming connection for every active instrument, ticks kept in memory.

Source: Yahoo Finance's public price stream (wss://streamer.finance.yahoo.com, the feed its
own website uses). Free, no key, about one update per second per active symbol. Like the
chart API it is unofficial and for development / personal use; a licensed vendor's
WebSocket can replace it behind the same `TickHub` interface.

The hub runs as a daemon thread in each process that needs it (web server, feed worker)
and is started lazily on first use. Browsers receive ticks over Server-Sent Events
(see views.StreamView); order fills use the latest tick when it is fresh.
"""

from __future__ import annotations

import base64
import json
import logging
import struct
import threading
import time
from dataclasses import dataclass

from django.conf import settings

log = logging.getLogger("trdomode.stream")
URL = "wss://streamer.finance.yahoo.com/?version=2"


def _varint(b: bytes, i: int) -> tuple[int, int]:
    r = s = 0
    while True:
        x = b[i]
        i += 1
        r |= (x & 0x7F) << s
        s += 7
        if x < 0x80:
            return r, i


def decode_pricing(b: bytes) -> dict[int, object]:
    """Minimal protobuf decoder for Yahoo's PricingData message (field number → value)."""
    out: dict[int, object] = {}
    i = 0
    while i < len(b):
        key, i = _varint(b, i)
        field, wire = key >> 3, key & 7
        if wire == 0:
            v, i = _varint(b, i)
            out[field] = (v >> 1) ^ -(v & 1)  # sint64 zigzag (time, volume)
        elif wire == 5:
            out[field] = struct.unpack("<f", b[i : i + 4])[0]
            i += 4
        elif wire == 1:
            out[field] = struct.unpack("<d", b[i : i + 8])[0]
            i += 8
        elif wire == 2:
            n, i = _varint(b, i)
            raw = b[i : i + n]
            i += n
            try:
                out[field] = raw.decode()
            except UnicodeDecodeError:
                out[field] = raw
        else:
            break
    return out


@dataclass
class Tick:
    symbol: str
    market: str
    price: float
    ts_ms: int  # exchange time of the last trade
    received: float  # local time.time()
    change: float | None
    change_pct: float | None
    day_volume: int | None
    seq: int

    def as_dict(self) -> dict:
        return {"s": self.symbol, "p": self.price, "t": self.ts_ms, "c": self.change, "cp": self.change_pct, "v": self.day_volume}


class TickHub:
    def __init__(self):
        self.ticks: dict[str, Tick] = {}
        self.seq = 0
        self.cond = threading.Condition()
        self.connected = False
        self.last_message = 0.0
        self.error = ""
        self._ticker_to = {}  # yahoo ticker -> (symbol, market)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ---- lifecycle ----------------------------------------------------------------
    def ensure_started(self) -> None:
        if not settings.LIVE_TICKS or settings.MARKET_DATA_SOURCE != "yahoo":
            return
        if self._thread and self._thread.is_alive():
            return
        with self.cond:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="tick-hub", daemon=True)
            self._thread.start()

    def _load_universe(self) -> list[str]:
        from django.db import connections

        from .models import Instrument

        try:
            rows = list(Instrument.objects.filter(is_active=True).values_list("symbol", "market", "source_symbols"))
        finally:
            connections.close_all()
        self._ticker_to = {src["yahoo"]: (sym, mkt) for sym, mkt, src in rows if (src or {}).get("yahoo")}
        return list(self._ticker_to)

    def _run(self) -> None:
        import websocket  # websocket-client

        backoff = 2.0
        while not self._stop.is_set():
            ws = None
            try:
                tickers = self._load_universe()
                if not tickers:
                    time.sleep(30)
                    continue
                ws = websocket.create_connection(URL, timeout=30, header=["User-Agent: TrdoMode/1.0"])
                ws.send(json.dumps({"subscribe": tickers}))
                self.connected, self.error, backoff = True, "", 2.0
                log.info("tick hub connected (%d tickers)", len(tickers))
                resubscribe_at = time.time() + 600
                while not self._stop.is_set():
                    msg = ws.recv()
                    if not msg:
                        continue
                    self._handle(msg)
                    if time.time() > resubscribe_at:  # pick up instruments added in /admin
                        ws.send(json.dumps({"subscribe": self._load_universe()}))
                        resubscribe_at = time.time() + 600
            except Exception as e:  # network drop, timeout outside market hours, etc.
                self.connected = False
                self.error = f"{type(e).__name__}: {e}"[:200]
                log.info("tick hub disconnected (%s); retrying in %.0fs", self.error, backoff)
            finally:
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 60.0)

    def _handle(self, msg: str) -> None:
        try:
            payload = json.loads(msg)["message"] if msg.startswith("{") else msg
            d = decode_pricing(base64.b64decode(payload))
        except Exception:
            return
        ticker, price, ts = d.get(1), d.get(2), d.get(3)
        if not isinstance(ticker, str) or not isinstance(price, float) or ticker not in self._ticker_to:
            return
        symbol, market = self._ticker_to[ticker]
        now = time.time()
        with self.cond:
            self.seq += 1
            self.ticks[symbol] = Tick(
                symbol=symbol, market=market, price=round(price, 2), ts_ms=int(ts) if isinstance(ts, int) else int(now * 1000), received=now,
                change=d.get(12) if isinstance(d.get(12), float) else None, change_pct=d.get(8) if isinstance(d.get(8), float) else None,
                day_volume=d.get(9) if isinstance(d.get(9), int) else None, seq=self.seq,
            )
            self.last_message = now
            self.cond.notify_all()

    # ---- reads ----------------------------------------------------------------------
    def latest(self, symbol: str, max_age: float = 20.0) -> Tick | None:
        t = self.ticks.get(symbol)
        return t if t and time.time() - t.received <= max_age else None

    def since(self, seq: int, market: str) -> list[Tick]:
        with self.cond:
            return [t for t in self.ticks.values() if t.seq > seq and t.market == market]

    def wait(self, seq: int, timeout: float) -> int:
        with self.cond:
            if self.seq <= seq:
                self.cond.wait(timeout)
            return self.seq

    def status(self) -> dict:
        return {"connected": self.connected, "lastMessageAgo": round(time.time() - self.last_message, 1) if self.last_message else None, "symbols": len(self.ticks), "error": self.error}


hub = TickHub()

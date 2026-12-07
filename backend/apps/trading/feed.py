"""The market feed loop: prices, order matching, MIS square-off, DAY expiry, news, EOD.

Runs either as `manage.py run_market_feed` (production: exactly one process) or, for
development, as a background thread inside `runserver` (MARKET_FEED_IN_WEB=true).
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import time as dtime

from django.db import close_old_connections

from apps.marketdata.calendar import MARKETS, is_trading_day, market_session, now_ist, now_local
from apps.marketdata.ingest import ingest_bars5m, ingest_history, ingest_intraday
from apps.marketdata.news import ingest_news

from .engine import expire_day_orders, match_open_orders, square_off_intraday

log = logging.getLogger("trdomode.feed")
SQUARE_OFF_AT = dtime(15, 20)


class MarketFeed:
    def __init__(self, interval: int = 60, idle_interval: int = 300, eod_after: str = "16:00", news_every: int = 900):
        self.interval = interval
        self.idle_interval = idle_interval
        h, m = (int(x) for x in eod_after.split(":"))
        self.eod_after = dtime(h, m)
        self.news_every = news_every
        self.stop = threading.Event()
        self._last_eod: dict = {}
        self._last_news = 0.0

    def cycle(self) -> str:
        """One pass over every market. Returns "OPEN" if any market is open (poll faster)."""
        close_old_connections()
        any_open = False
        try:
            for code, m in MARKETS.items():
                now = now_local(code)
                session = market_session(now, code)
                if session["state"] == "OPEN":
                    any_open = True
                    run = ingest_intraday(days=1, market=code)
                    filled = match_open_orders()
                    log.info("feed[%s]: %s minute bars, %s resting orders filled%s", code, run.rows, filled, "" if run.ok else " (errors)")
                if code == "IN":
                    ist = now_ist()
                    # Outside the intraday window no MIS position may stay open (also catches a feed started late).
                    if not (session["state"] == "OPEN" and ist.time() < SQUARE_OFF_AT):
                        n = square_off_intraday()
                        if n:
                            log.info("feed: MIS square-off placed %s orders", n)
                if is_trading_day(now.date(), code) and now.time() >= m.eod_after and self._last_eod.get(code) != now.date():
                    log.info("feed[%s]: end-of-day ingest", code)
                    ingest_intraday(days=1, market=code)
                    match_open_orders()
                    ingest_history(market=code)
                    ingest_bars5m(market=code)
                    try:  # score tracked AI predictions whose horizon has now passed (Super Admin monitor)
                        from apps.aimonitor.tracking import evaluate_pending

                        evaluate_pending(code)
                    except Exception:
                        log.exception("feed[%s]: AI prediction evaluation failed", code)
                    self._last_eod[code] = now.date()
            expired = expire_day_orders()
            if expired:
                log.info("feed: %s DAY orders expired", expired)
            if time.monotonic() - self._last_news >= self.news_every or not self._last_news:
                r = ingest_news(days=2 if self._last_news else 30)
                self._last_news = time.monotonic()
                log.info("feed: %s new headlines", r.rows)
        except Exception:
            log.exception("feed cycle failed")
        finally:
            close_old_connections()
        return "OPEN" if any_open else "CLOSED"

    def run_forever(self) -> None:
        log.info("market feed started")
        while not self.stop.is_set():
            state = self.cycle()
            self.stop.wait(self.interval if state == "OPEN" else self.idle_interval)
        log.info("market feed stopped")


_thread: threading.Thread | None = None


def start_in_background() -> None:
    """Start one feed thread in this process (development convenience)."""
    global _thread
    if _thread and _thread.is_alive():
        return
    from apps.marketdata.stream import hub

    hub.ensure_started()
    feed = MarketFeed()
    _thread = threading.Thread(target=feed.run_forever, name="market-feed", daemon=True)
    _thread.start()

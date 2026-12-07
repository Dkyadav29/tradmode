"""Picks tracker: did each stock the system said to BUY reach its price, and if not, why not.

Used by the management command `track_live_picks` and by the Super Admin API (AI Model Monitoring -> Live picks check).
Works during the session (live) and for any past session (the whole day's prices compared with the plan made the
evening before). Read-only: nothing here changes a stored forecast, prediction or bar.

Sources
  * Quant Lab -> Next session: every SessionForecast whose next_session is the session and whose call is BUY
    (limit entry near the expected open, stop, target), made from the previous close for the whole universe.
  * Daily-picks AI models: the picks of the latest reports/daily-picks/history/picks-<date>.json made before the
    session opened (20-session horizon, close / stop-loss / target), followed as swing positions.
  * Prices: Yahoo chart API, 1-minute bars of the session for every tracked stock and for NIFTY 50, NIFTY BANK and
    NIFTY IT (one request per symbol). For a past session Yahoo serves 1-minute bars for about seven days; older
    sessions fall back to the stored 1-minute bars, then to the stored daily bar (times unknown then).

For each BUY plan the minute bars say what happened, in order: filled or not (open at or below the limit, or a later
low reaching it), then whether the stop or the target was touched first, else still open at the last price. The
"scorer" column applies the daily-bar rule of forecast.resolve_pending to the same session so the reader sees how the
nightly record will count the call (that rule never credits a target after an intraday fill, because a daily bar does
not say whether the high or the low came first).

The "why" column is built from the tape and the stored forecast only: the fill, the stop, how far above the target the
stock went on, how much it lost at the worst point and where it closed, NIFTY 50 and the stock's beta, the distance left
against a normal day's range and the time left, volume against what is normal for the hour, today's headlines tagged to
the stock, the other tracked names of the same sector, and whether the move is inside the forecast's own 80% range.
Nothing is invented: every sentence is a number.

Output per run: <out-dir>/live-picks-<HHMM>.json, latest.json, latest.csv, latest.md, TrdoMode-Live-Picks-<date>.xlsx.
Default out-dir: <repo>/reports/live-tracker/<session>/.
"""
from __future__ import annotations

import csv
import json
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from datetime import timezone as dt_tz
from pathlib import Path

from django.conf import settings
from django.db import close_old_connections
from django.db.models import Count

from apps.marketdata.adjustments import split_factor
from apps.marketdata.calendar import is_trading_day, market_session, next_trading_day, now_local, spec, today_local
from apps.marketdata.models import DailyBar, Instrument, MinuteBar, NewsItem
from apps.marketdata.sources.yahoo import YahooSource
from apps.quant.data import Series, last_completed_session
from apps.quant.forecast import _plan_outcome, plan_costs, plan_slippage
from apps.quant.forecast import summary as forecast_summary
from apps.quant.models import SessionForecast

INDICES = ("NIFTY50", "NIFTYBANK", "NIFTYIT")
INDEX_LABEL = {"NIFTY50": "NIFTY 50", "NIFTYBANK": "NIFTY BANK", "NIFTYIT": "NIFTY IT"}
SECTOR_INDEX = {"Financial Services": "NIFTYBANK", "Information Technology": "NIFTYIT"}
RANGE_SESSIONS = 20
BETA_SESSIONS = 60
MIN_BETA_POINTS = 30
THIN_VOLUME = 0.7
HEAVY_VOLUME = 1.4
NEAR_MISS = 0.005
YAHOO_MINUTE_DAYS = 7
STATUS_LABEL = {
    "TARGET": "TARGET HIT", "STOP": "STOP HIT", "OPEN": "OPEN", "NOT_FILLED": "NOT FILLED",
    "NO_TRADES": "NO TRADES YET", "NO_QUOTE": "NO QUOTE", "RUNNING": "RUNNING",
}
HOW_TO_READ = [
    "Status follows the plan through the session's 1-minute bars in order: fill (open at or below the limit, or a later low reaching it), "
    "then stop or target, whichever came first; OPEN means filled and neither touched, valued at the last price (the close once the session is over) "
    "with the scorer's charges and slippage.",
    "Above target % is how far beyond the target the stock went on after hitting it; Worst % is the lowest point after the fill against the fill price; "
    "Close vs fill % is the full result of simply holding to the close.",
    "Scorer is how the nightly resolve_pending will count the same session from the daily bar: it never credits a target after an intraday fill, "
    "because a daily bar does not say whether the high or the low came first.",
    "Every reason is a number from the tape or the stored forecast: NIFTY 50 and the stock's beta (60 sessions), the distance left against the stock's "
    "normal 20-session day range, the time left, volume against the 20-session average pro-rated to the hour, the day's headlines tagged to the stock, "
    "the other tracked names in the sector, and the forecast's own 80% range.",
    "Prices come from Yahoo Finance and may be a few minutes delayed; a past session older than a week uses the stored bars. "
    "The official outcome is written by the nightly run after the close.",
]


class NoSession(Exception):
    """The requested date is not a trading session, or no forecast was stored for it."""


# --------------------------------------------------------------------------- small helpers
def pct(x, d: int = 1, sign: bool = True) -> str:
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return "-"
    return f"{x * 100:+.{d}f}%" if sign else f"{x * 100:.{d}f}%"


def num(x, d: int = 2):
    return None if x is None else round(float(x), d)


def hhmm(ts, market: str) -> str:
    return ts.astimezone(spec(market).tz).strftime("%H:%M") if ts else "-"


def default_session(market: str = "IN") -> date:
    """Today when it is a trading day (the plans for it exist from last night), else the last completed session."""
    t = today_local(market)
    return t if is_trading_day(t, market) else last_completed_session(market)


def parse_session(value: str | None, market: str = "IN") -> date:
    return date.fromisoformat(value) if value else default_session(market)


def default_out_dir(session: date) -> Path:
    return Path(settings.BASE_DIR).parent / "reports" / "live-tracker" / session.isoformat()


def session_progress(session: date, market: str) -> tuple[float, str, datetime]:
    """Fraction of the regular session elapsed (0..1), the time left as text, and the current local time."""
    m = spec(market)
    now = now_local(market)
    open_dt = datetime.combine(session, m.open, tzinfo=m.tz)
    close_dt = datetime.combine(session, m.close, tzinfo=m.tz)
    if now >= close_dt:
        return 1.0, "the session is over", now
    if now <= open_dt:
        return 0.0, "the session has not opened", now
    mins = int((close_dt - now).total_seconds() // 60)
    return (now - open_dt) / (close_dt - open_dt), f"{mins // 60}h {mins % 60:02d}m left in the session", now


# --------------------------------------------------------------------------- prices
def _bars_from_rows(rows, session: date, market: str) -> list:
    m = spec(market)
    bars = []
    for t, o, h, l, c, v in rows:
        ts = datetime.fromtimestamp(t - t % 60, dt_tz.utc).astimezone(m.tz)
        if ts.date() != session or not (m.open <= ts.time() < m.close):
            continue
        bars.append((ts, round(o, 2), round(max(h, o, c), 2), round(min(l, o, c), 2), round(c, 2), int(v or 0)))
    return bars


def _summarise(out: dict) -> dict:
    bars = out["bars"]
    if bars:
        out["open"] = bars[0][1]
        out["high"] = max(b[2] for b in bars)
        out["low"] = min(b[3] for b in bars)
        if out["last"] is None:
            out["last"], out["lastTs"] = bars[-1][4], bars[-1][0]
        if out["volume"] is None:
            out["volume"] = sum(b[5] for b in bars)
        out["high"] = max(out["high"], out["last"])
        out["low"] = min(out["low"], out["last"])
    return out


def fetch_yahoo(inst: Instrument, session: date, market: str, historical: bool) -> dict:
    """The session's 1-minute bars (and, for today, the last quote) for one instrument from one Yahoo chart request."""
    src = YahooSource(timeout=15, retries=1)
    rng = f"{YAHOO_MINUTE_DAYS}d" if historical else "1d"
    res = src._chart(src.ticker(inst), {"range": rng, "interval": "1m", "includePrePost": "false"})
    m = spec(market)
    meta = res.get("meta") or {}
    out = {"bars": _bars_from_rows(YahooSource._rows(res), session, market), "prevClose": None, "last": None, "lastTs": None,
           "open": None, "high": None, "low": None, "volume": None, "source": "yahoo 1m"}
    if not historical:
        prev = meta.get("chartPreviousClose") or meta.get("previousClose")
        out["prevClose"] = round(float(prev), 2) if prev else None
        mt = meta.get("regularMarketTime")
        if mt and datetime.fromtimestamp(mt, dt_tz.utc).astimezone(m.tz).date() == session and meta.get("regularMarketPrice"):
            out["last"] = round(float(meta["regularMarketPrice"]), 2)
            out["lastTs"] = datetime.fromtimestamp(mt, dt_tz.utc)
            out["volume"] = meta.get("regularMarketVolume")
    return _summarise(out)


def stored_bars(inst: Instrument, session: date, market: str) -> dict | None:
    """Fallback for a past session: the stored 1-minute bars, else the stored daily bar (times unknown then)."""
    m = spec(market)
    start = datetime.combine(session, m.open, tzinfo=m.tz)
    end = datetime.combine(session, m.close, tzinfo=m.tz)
    rows = list(MinuteBar.objects.filter(instrument=inst, ts__gte=start, ts__lt=end).order_by("ts").values_list("ts", "open", "high", "low", "close", "volume"))
    if rows:
        bars = [(ts.astimezone(m.tz), round(o, 2), round(max(h, o, c), 2), round(min(l, o, c), 2), round(c, 2), int(v or 0)) for ts, o, h, l, c, v in rows]
        return _summarise({"bars": bars, "prevClose": None, "last": None, "lastTs": None, "open": None, "high": None, "low": None, "volume": None,
                           "source": "stored 1m"})
    d = DailyBar.objects.filter(instrument=inst, date=session).values_list("open", "high", "low", "close", "volume").first()
    if not d:
        return None
    o, h, l, c, v = d
    return {"bars": [], "daily": (o, h, l, c), "prevClose": None, "last": c, "lastTs": None, "open": o, "high": h, "low": l, "volume": v,
            "source": "stored daily bar"}


def previous_close(inst: Instrument, session: date) -> float | None:
    row = DailyBar.objects.filter(instrument=inst, date__lt=session, provisional=False).order_by("-date").values_list("close", flat=True).first()
    return row


def fetch_all(insts: list[Instrument], session: date, market: str, historical: bool, workers: int = 4) -> tuple[dict, dict]:
    live, errors = {}, {}

    def job(inst):
        try:
            return inst.symbol, fetch_yahoo(inst, session, market, historical), None
        except Exception as e:  # one bad symbol must not stop the report
            return inst.symbol, None, str(e)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for sym, data, err in pool.map(job, insts):
            if err:
                errors[sym] = err
            else:
                live[sym] = data
    if historical:
        # Yahoo serves about a week of minute bars; older sessions (or a failed request) come from the database.
        for inst in insts:
            got = live.get(inst.symbol)
            if got and got["bars"]:
                continue
            fb = stored_bars(inst, session, market)
            if fb:
                live[inst.symbol] = fb
                errors.pop(inst.symbol, None)
        for inst in insts:
            lv = live.get(inst.symbol)
            if not lv:
                continue
            if lv.get("prevClose") is None:
                lv["prevClose"] = previous_close(inst, session)
            # Yahoo's minute volumes add up to less than the official day volume; the stored daily bar has the real figure.
            day_vol = DailyBar.objects.filter(instrument=inst, date=session).values_list("volume", flat=True).first()
            if day_vol:
                lv["volume"] = day_vol
    return live, errors


# --------------------------------------------------------------------------- stored history
def history(inst: Instrument, as_of: date) -> dict:
    """Normal day range, normal volume, closes for beta and the scorer's slippage, from the bars up to as_of."""
    rows = list(DailyBar.objects.filter(instrument=inst, date__lte=as_of, provisional=False).order_by("-date")
                .values_list("date", "high", "low", "close", "volume")[:BETA_SESSIONS + 1])
    rows.reverse()
    last = rows[-RANGE_SESSIONS:]
    rng = [(h - l) / c for _, h, l, c, _ in last if c]
    vols = [v or 0 for *_, v in last]
    s = Series(inst.symbol, "", "", "", 0.05, 1)
    for _, h, l, c, v in last:
        s.h.append(h)
        s.l.append(l)
        s.c.append(c)
        s.v.append(v or 0)
    return {
        "avgRange": (sum(rng) / len(rng)) if rng else None,
        "avgVolume": (sum(vols) / len(vols)) if vols else None,
        "closes": {d: c for d, _, _, c, _ in rows},
        "slip": plan_slippage(s, len(s) - 1) if len(s) else 0.0,
        "prevClose": rows[-1][3] if rows else None,
    }


def beta_of(closes: dict, bench: dict) -> float | None:
    dates = sorted(set(closes) & set(bench))
    if len(dates) < MIN_BETA_POINTS:
        return None
    rs = [closes[dates[i]] / closes[dates[i - 1]] - 1 for i in range(1, len(dates))]
    rb = [bench[dates[i]] / bench[dates[i - 1]] - 1 for i in range(1, len(dates))]
    ms, mb = sum(rs) / len(rs), sum(rb) / len(rb)
    var = sum((b - mb) ** 2 for b in rb)
    if var <= 0:
        return None
    return sum((a - ms) * (b - mb) for a, b in zip(rs, rb)) / var


def news_for(session: date, market: str, symbols: set[str]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {s: [] for s in symbols}
    qs = NewsItem.objects.filter(market=market, session_date=session).exclude(symbols=[]).order_by("-published_at")
    for headline, syms, sentiment, source, published, url in qs.values_list("headline", "symbols", "sentiment", "source", "published_at", "url"):
        for s in syms or []:
            if s in out:
                out[s].append({"headline": headline, "sentiment": sentiment, "source": source, "publishedAt": published.isoformat(), "url": url})
    return out


# --------------------------------------------------------------------------- following the plans
def walk_plan(entry: float, stop: float, target: float, bars: list) -> dict:
    """Follow the one-session plan through the minute bars in order, with the rules of forecast._plan_outcome applied
    bar by bar: the limit fills at the open when the open is at or below it, else at the limit when a later bar's low
    reaches it; a bar touching the stop exits at the stop (at the open when the open gapped through it); the target
    counts when a bar after the fill reaches it. In the bar of an intraday fill the order of high and low is unknown,
    so a target in that same bar does not count while a stop does (the conservative side, as the scorer)."""
    if not bars:
        return {"status": "NO_TRADES"}
    o = bars[0][1]
    fill_i, fill_px, at_open = None, None, False
    if o <= entry:
        fill_i, fill_px, at_open = 0, o, True
    else:
        for i, b in enumerate(bars):
            if b[3] <= entry:
                fill_i, fill_px = i, entry
                break
    if fill_i is None:
        return {"status": "NOT_FILLED", "fillPx": None, "fillTs": None, "atOpen": False}
    res = {"status": "OPEN", "fillPx": fill_px, "fillTs": bars[fill_i][0], "atOpen": at_open, "exitPx": None, "exitTs": None,
           "mfe": 0.0, "mfeTs": bars[fill_i][0], "mae": 0.0, "maeTs": bars[fill_i][0], "targetInFillBar": False, "timesKnown": True}
    best, best_ts, worst, worst_ts = fill_px, bars[fill_i][0], fill_px, bars[fill_i][0]
    for i in range(fill_i, len(bars)):
        ts, bo, bh, bl, bc, _ = bars[i]
        if bl <= stop:
            px = min(fill_px, stop) if (i == fill_i and at_open and bo <= stop) else stop
            res.update(status="STOP", exitPx=px, exitTs=ts, mfe=best / fill_px - 1, mfeTs=best_ts, mae=min(worst, px) / fill_px - 1, maeTs=ts)
            return res
        if bl < worst:
            worst, worst_ts = bl, ts
        if i == fill_i and not at_open:
            if bh >= target:
                res["targetInFillBar"] = True
            if bc > best:
                best, best_ts = bc, ts
            continue
        if bh >= target:
            res.update(status="TARGET", exitPx=target, exitTs=ts, mfe=target / fill_px - 1, mfeTs=ts, mae=worst / fill_px - 1, maeTs=worst_ts)
            return res
        if bh > best:
            best, best_ts = bh, ts
    res.update(mfe=best / fill_px - 1, mfeTs=best_ts, mae=worst / fill_px - 1, maeTs=worst_ts)
    return res


def walk_daily(entry: float, stop: float, target: float, o: float, h: float, l: float, c: float, costs, slip: float) -> dict:
    """The same plan read from a single daily bar (no minute bars stored): the scorer's rule, times unknown."""
    po = _plan_outcome(entry, stop, target, o, h, l, c, costs, slip=slip)
    if not po["filled"]:
        return {"status": "NOT_FILLED", "fillPx": None, "fillTs": None, "atOpen": False, "timesKnown": False}
    fill = o if o <= entry else entry
    status = {"stop": "STOP", "target": "TARGET", "close": "OPEN"}[po["reason"]]
    exit_px = stop if status == "STOP" else target if status == "TARGET" else None
    return {"status": status, "fillPx": fill, "fillTs": None, "atOpen": o <= entry, "exitPx": exit_px, "exitTs": None,
            "mfe": h / fill - 1, "mfeTs": None, "mae": l / fill - 1, "maeTs": None, "targetInFillBar": False, "timesKnown": False}


def plan_returns(fill: float, exit_px: float, status: str, costs, slip: float) -> tuple[float, float]:
    """Gross and net return of the plan, with the scorer's charges: a target is a limit sell (no slippage), a stop or an
    exit at the current price is a market order and pays `slip`."""
    px = exit_px if status == "TARGET" else exit_px * (1 - slip)
    gross = px / fill - 1
    return gross, gross - costs.buy - costs.sell * (px / fill)


def walk_swing(entry: float, stop: float, target: float, days: list) -> tuple[str, str | None]:
    """First touch of stop or target over completed sessions then the session's bar; both in one day counts as a stop."""
    for label, _o, h, l, _c in days:
        if l <= stop:
            return "STOP", label
        if h >= target:
            return "TARGET", label
    return "RUNNING", None


# --------------------------------------------------------------------------- reasons (every sentence is a number)
def market_sentence(ctx: dict, sector: str, day: float | None, beta: float | None) -> str | None:
    idx = ctx["indices"].get("NIFTY50", {}).get("pct")
    if idx is None:
        return None
    parts = [f"NIFTY 50 {'was' if ctx['final'] else 'is'} {pct(idx)} on the day"]
    sec_idx = SECTOR_INDEX.get(sector)
    if sec_idx and ctx["indices"].get(sec_idx, {}).get("pct") is not None:
        parts.append(f"{INDEX_LABEL[sec_idx]} {pct(ctx['indices'][sec_idx]['pct'])}")
    s = ", ".join(parts)
    if day is not None and beta is not None and abs(idx) >= 0.002:
        expl = beta * idx
        resid = day - expl
        if abs(beta) < 0.3:
            s += f"; the stock barely follows the index (beta {beta:.1f}), so the market explains almost none of its {pct(day)}"
        else:
            s += f"; with beta {beta:.1f} the market alone accounts for about {pct(expl)} of the stock's {pct(day)}"
        if resid <= -0.005:
            s += ": the stock is weaker than the market explains"
        elif resid >= 0.005:
            s += ": the stock is stronger than the market"
    elif day is not None:
        s += f"; the stock is {pct(day)}"
    return s + "."


def sector_sentence(ctx: dict, symbol: str, sector: str) -> str | None:
    grp = ctx["sectors"].get(sector)
    if not grp or grp["n"] < 2:
        return None
    others = [m for s, m in grp["moves"] if s != symbol]
    if not others:
        return None
    avg = sum(others) / len(others)
    if abs(avg) < 0.003:
        return None
    return f"The other {len(others)} tracked {sector} name(s) average {pct(avg)} on the day: a sector-wide move."


def volume_sentence(volume, hist: dict, frac: float) -> tuple[str | None, float | None]:
    avg = hist.get("avgVolume")
    if not volume or not avg or frac <= 0:
        return None, None
    ratio = volume / (avg * max(frac, 0.05))
    s = f"Volume {int(volume):,} is {ratio:.0%} of normal" + ("" if frac >= 1 else " for this point of the session")
    if ratio < THIN_VOLUME:
        s += ": thin, no buying follow-through"
    elif ratio > HEAVY_VOLUME:
        s += ": heavy, the move is being traded in size"
    return s + ".", ratio


def news_sentence(items: list[dict]) -> str | None:
    if not items:
        return None
    first = items[0]
    s = f"Headlines that day ({len(items)}): \"{first['headline']}\" ({first['sentiment']}, {first['source']})"
    if len(items) > 1:
        s += f"; \"{items[1]['headline']}\" ({items[1]['sentiment']})"
    return s + "."


def odds_sentence(f: SessionForecast, day: float | None, has_news: bool = False) -> str | None:
    if day is None:
        return None
    inside = f.p10 <= day <= f.p90
    s = (f"The forecast gave P(up) {f.prob_up:.0%} with an 80% close range of {pct(f.p10)}..{pct(f.p90)}; "
         f"the day's {pct(day)} is {'inside' if inside else 'outside'} it")
    if inside and day < 0:
        return s + ": nothing off-model, the call is on the losing side of its own odds."
    if not inside and day < 0:
        return s + (": an unusual move; the headlines above are the likely cause." if has_news
                    else ": an unusual move, and no headline that day is tagged to the stock, so the cause is not in the data TrdoMode holds.")
    if not inside:
        return s + ": a bigger move than the forecast expected, in the called direction."
    return s + "."


def explain_plan(f: SessionForecast, lv: dict | None, w: dict, ctx: dict, hist: dict, beta, news: list[dict], market: str) -> list[str]:
    st = w["status"]
    if st == "NO_QUOTE":
        return [f"Price data unavailable: {w.get('error', 'no data')}."]
    if st == "NO_TRADES":
        return ["No trades for this session yet (the market has not opened, or the quote is not available)."]
    o, h, l, last = lv["open"], lv["high"], lv["low"], lv["last"]
    entry, stop, target = w["entry"], w["stop"], w["target"]
    day = (last / w["close"] - 1) if (last and w["close"]) else None
    final = ctx["final"]
    times = w.get("timesKnown", True)
    at = (lambda ts: f" at {hhmm(ts, market)}") if times else (lambda ts: "")
    r: list[str] = []
    if st == "TARGET":
        r.append(f"Target {target} reached{at(w['exitTs'])} after the fill at {w['fillPx']}{at(w['fillTs'])}.")
        if h is not None and h > target:
            r.append(f"It went on to a high of {h} ({pct(h / target - 1)} above the target); "
                     f"{'it closed' if final else 'the last price is'} {last} ({pct(last / w['fillPx'] - 1)} on the fill), so holding "
                     f"{'to the close ' if final else ''}would have {'made more' if last > target else 'given some back'}.")
        elif last is not None:
            r.append(f"{'It closed' if final else 'The last price is'} {last} ({pct(last / w['fillPx'] - 1)} on the fill).")
        if not w.get("atOpen"):
            r.append("The fill was intraday, so the nightly scorer counts the exit at the close, not at the target: "
                     "a daily bar does not say whether the high or the low came first.")
        if not times:
            r.append("Times are unknown: this session was read from the stored daily bar.")
        return r
    if st == "NOT_FILLED":
        r.append(f"Not filled: opened at {o} ({pct(o / entry - 1)} above the {entry} limit) and the day's low {l} stayed {pct(l / entry - 1)} above it.")
        if final and last:
            r.append(f"Without us it closed at {last} ({pct(day)} on the day); the target {target} was {'reached' if h >= target else 'not reached'} "
                     f"({'high ' + str(h) if h is not None else ''}).")
        elif last:
            r.append(f"The limit is {pct(entry / last - 1)} from the last price {last}, with {ctx['left']}.")
    elif st == "STOP":
        r.append(f"Stop {stop} hit{at(w['exitTs'])}: {pct(w['exitPx'] / w['fillPx'] - 1)} from the fill {w['fillPx']}{at(w['fillTs'])}; day low {l} "
                 f"({pct(l / stop - 1)} below the stop).")
        if w.get("mfe", 0) > 0.002:
            r.append(f"Before that the stock was {pct(w['mfe'])} in profit{at(w.get('mfeTs'))}.")
        if last:
            r.append(f"{'It closed' if final else 'The last price is'} {last} ({pct(last / w['fillPx'] - 1)} on the fill), so the stop "
                     f"{'saved' if last < w['exitPx'] else 'cost'} {pct(abs(last / w['exitPx'] - 1), sign=False)} against holding.")
    else:  # OPEN
        if final:
            r.append(f"Filled at {w['fillPx']}{at(w['fillTs'])}; neither the stop {stop} nor the target {target} traded. Closed at {last}: "
                     f"{pct(last / w['fillPx'] - 1)} on the fill; best point {h} ({pct(w['mfe'])}{at(w.get('mfeTs'))}), worst point {l} ({pct(w['mae'])}{at(w.get('maeTs'))}).")
            if h is not None and h < target:
                near = target / h - 1
                r.append(f"The high came within {pct(near, sign=False)} of the target" + (": a near miss." if near <= NEAR_MISS else "."))
        else:
            r.append(f"Filled at {w['fillPx']}{at(w['fillTs'])}; last {last} is {pct(last / w['fillPx'] - 1)} on the fill and needs "
                     f"{pct(target / last - 1)} more to reach {target}; worst point so far {l} ({pct(w['mae'])}).")
            if w.get("targetInFillBar"):
                r.append("The target traded in the same minute as the fill; the order is unknown, so it is not counted.")
            elif h is not None and h < target:
                near = target / h - 1
                r.append(f"Day high {h}{at(w.get('mfeTs'))} came within {pct(near, sign=False)} of the target" + (": a near miss." if near <= NEAR_MISS else "."))
            if hist.get("avgRange") and last:
                need = target / last - 1
                r.append(f"A normal {f.symbol} day ranges {pct(hist['avgRange'], sign=False)} high to low; the {pct(need, sign=False)} still needed is "
                         f"{need / hist['avgRange']:.1f}x that, with {ctx['left']}.")
        if not times:
            r.append("Times are unknown: this session was read from the stored daily bar.")
    ms = market_sentence(ctx, w["sector"], day, beta)
    if ms:
        r.append(ms)
    ss = sector_sentence(ctx, f.symbol, w["sector"])
    if ss:
        r.append(ss)
    vs, _ = volume_sentence(lv.get("volume"), hist, ctx["frac"])
    if vs:
        r.append(vs)
    ns = news_sentence(news)
    if ns:
        r.append(ns)
    if st == "STOP" or (day is not None and day < 0):
        osn = odds_sentence(f, day, bool(news))
        if osn:
            r.append(osn)
    return r


def explain_swing(p: dict, lv: dict | None, status: str, label, n: int, horizon: int, ctx: dict, hist: dict, beta, news: list[dict], sector: str,
                  best: float | None, worst: float | None) -> list[str]:
    if status == "NO_QUOTE":
        return [f"Price data unavailable: {p.get('error', 'no data')}."]
    if status == "NO_TRADES":
        return ["No trades for this session yet."]
    last = lv["last"]
    entry, stop, target = p["close"], p["stopLoss"], p["target"]
    since = last / entry - 1 if last else None
    day = (last / lv["prevClose"] - 1) if (last and lv.get("prevClose")) else None
    if status == "TARGET":
        return [f"Target {target} traded on {label} (session {n} of {horizon}); best point since entry {pct(best)}, "
                f"{'close' if ctx['final'] else 'last'} {last} is {pct(since)} from the entry {entry}."]
    if status == "STOP":
        return [f"Stop-loss {stop} traded on {label} (session {n} of {horizon}); worst point since entry {pct(worst)}, "
                f"{'close' if ctx['final'] else 'last'} {last} is {pct(since)} from the entry {entry}."]
    r = [f"Session {n} of {horizon}: {'close' if ctx['final'] else 'last'} {last} is {pct(since)} from the entry {entry} and {pct(target / last - 1)} from the target {target}"
         + (f" ({(target / last - 1) / hist['avgRange']:.1f}x a normal day's range)" if hist.get("avgRange") else "")
         + (f"; best point so far {pct(best)}, worst {pct(worst)}" if best is not None else "")
         + (f"; a {horizon}-session pick is not meant to get there in {n} session(s)." if n <= 3 else ".")]
    ms = market_sentence(ctx, sector, day, beta)
    if ms:
        r.append(ms)
    vs, _ = volume_sentence(lv.get("volume"), hist, ctx["frac"])
    if vs:
        r.append(vs)
    ns = news_sentence(news)
    if ns:
        r.append(ns)
    return r


# --------------------------------------------------------------------------- picks file
def load_picks_file(history_dir: Path, session: date) -> dict | None:
    """The latest daily-picks file made from a close before the session (the picks that were 'buy today' at the open)."""
    best = None
    for p in sorted(history_dir.glob("picks-*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            as_of = date.fromisoformat(d["asOf"])
        except Exception:
            continue
        if as_of < session and (best is None or as_of > best[0]):
            best = (as_of, p, d)
    if not best:
        return None
    as_of, p, d = best
    return {"asOf": as_of, "file": str(p), "horizon": int(d.get("horizon") or 20), "picks": d.get("picks") or [], "avoid": d.get("avoid") or []}


# --------------------------------------------------------------------------- output
def ctx_lines(report: dict) -> list[str]:
    c = report["context"]
    when = "final, the session is over" if report["final"] else c["left"]
    lines = [f"Session {report['session']} ({report['state']}; {when}); prices as of {report['generatedLocal']} from {report['priceSource']}."]
    idx = ", ".join(f"{INDEX_LABEL[k]} {v['last']} ({pct(v['pct'])})" for k, v in c["indices"].items() if v.get("last") is not None)
    if idx:
        lines.append("Indices: " + idx + ".")
    s = c["summary"]
    lines.append(f"BUY plans: {s['plans']} (target hit {s['target']}, stop hit {s['stop']}, {'closed without either' if report['final'] else 'open'} {s['open']}, "
                 f"not filled {s['notFilled']}, no data {s['noData']}); {s['plansUp']} of {s['plansWithPrice']} ended above the previous close. "
                 f"The forecaster also said AVOID on {c['calls'].get('AVOID', 0)} and WAIT on {c['calls'].get('WAIT', 0)} stocks.")
    if s.get("netSum") is not None:
        lines.append(f"Following every filled plan with equal money: average net {pct(s['netAvg'], 2)} per plan, sum {pct(s['netSum'], 2)} "
                     f"over {s['filled']} filled plans (charges and slippage included).")
    if report["swing"]:
        sw = s["swing"]
        lines.append(f"AI swing picks (from {report['swingAsOf']}, {report['swingHorizon']} sessions): {sw['n']} picks, target hit {sw['target']}, "
                     f"stop hit {sw['stop']}, running {sw['running']}; {sw['up']} above entry.")
    rec = report.get("record") or {}
    if rec.get("filled"):
        lines.append(f"Measured record of next-session BUY plans so far: {rec['filled']} filled, win rate {pct(rec['winRate'], sign=False)} "
                     f"(95% CI {pct(rec['winRateCI'][0], 0, False)}-{pct(rec['winRateCI'][1], 0, False)}), average net {pct(rec['avgNetReturn'], 2)} per plan. "
                     f"This is the only accuracy figure to quote.")
    if c.get("errors"):
        lines.append("Prices missing: " + "; ".join(f"{k}: {v}" for k, v in c["errors"].items()) + ".")
    return lines


def render_md(report: dict) -> str:
    L = [f"# TrdoMode picks tracker - {report['session']}", ""]
    L += report["lines"]
    L += ["", "## Next-session BUY plans (one-session plan from the previous close)", "",
          "| # | Stock | Entry | Stop | Target | Open | High | Low | Last/Close | Day | Status | Net | Above target | Worst | Close vs fill | Scorer | Why |",
          "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | --- | --- |"]
    for i, r in enumerate(report["plans"], 1):
        L.append(f"| {i} | {r['symbol']} | {r['entry']} | {r['stop']} | {r['target']} | {r['open'] or '-'} | {r['high'] or '-'} | {r['low'] or '-'} | "
                 f"{r['last'] or '-'} | {pct(r['dayPct'])} | {STATUS_LABEL.get(r['status'], r['status'])} | {pct(r['netPct'], 2)} | {pct(r['aboveTargetPct'])} | "
                 f"{pct(r['worstPct'])} | {pct(r['closeVsFillPct'])} | {r['scorerOutcome'] or '-'} | {' '.join(r['reasons'])} |")
    if report["swing"]:
        L += ["", f"## AI model swing picks (made from the {report['swingAsOf']} close, {report['swingHorizon']}-session horizon)", "",
              "| # | Stock | Entry | Stop | Target | Last/Close | Day | Since entry | Best | Worst | To target | Status | Why |",
              "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |"]
        for i, r in enumerate(report["swing"], 1):
            L.append(f"| {i} | {r['symbol']} | {r['entry']} | {r['stop']} | {r['target']} | {r['last'] or '-'} | {pct(r['dayPct'])} | {pct(r['grossPct'])} | "
                     f"{pct(r['bestPct'])} | {pct(r['worstPct'])} | {pct(r['toTargetPct'])} | {STATUS_LABEL.get(r['status'], r['status'])} | {' '.join(r['reasons'])} |")
    L += ["", "## How to read it", ""] + [f"- {t}" for t in HOW_TO_READ]
    return "\n".join(L) + "\n"


def write_xlsx(path: Path, report: dict) -> str:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    head_fill = PatternFill("solid", fgColor="1F3A5F")
    head_font = Font(bold=True, color="FFFFFF")
    note_font = Font(italic=True, color="555555")
    fills = {"TARGET HIT": PatternFill("solid", fgColor="DDF1E4"), "STOP HIT": PatternFill("solid", fgColor="F9E0E0"),
             "OPEN": PatternFill("solid", fgColor="FBF0D9"), "RUNNING": PatternFill("solid", fgColor="FBF0D9"),
             "NOT FILLED": PatternFill("solid", fgColor="EDEDED"), "NO TRADES YET": PatternFill("solid", fgColor="EDEDED"),
             "NO QUOTE": PatternFill("solid", fgColor="EDEDED")}

    def sheet(ws, headers, rows, widths, title_lines, pct_cols):
        r0 = 1
        for line in title_lines:
            ws.cell(row=r0, column=1, value=line).font = note_font
            r0 += 1
        r0 += 1
        for j, h in enumerate(headers, 1):
            c = ws.cell(row=r0, column=j, value=h)
            c.fill, c.font = head_fill, head_font
            c.alignment = Alignment(wrap_text=True, vertical="center")
        status_col = headers.index("Status") if "Status" in headers else None
        for i, row in enumerate(rows, 1):
            for j, v in enumerate(row, 1):
                c = ws.cell(row=r0 + i, column=j, value=v)
                if status_col is not None and j - 1 == status_col and v in fills:
                    c.fill = fills[v]
                if headers[j - 1] in pct_cols:
                    c.number_format = "0.00%"
                if headers[j - 1] == "Why":
                    c.alignment = Alignment(wrap_text=True, vertical="top")
        for j, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(j)].width = w
        ws.freeze_panes = ws.cell(row=r0 + 1, column=2)
        if rows:
            ws.auto_filter.ref = f"A{r0}:{get_column_letter(len(headers))}{r0 + len(rows)}"

    wb = Workbook()
    ws = wb.active
    ws.title = "BUY plans"
    headers = ["Stock", "Name", "Sector", "P(up)", "Tier", "Prev close", "Entry", "Stop", "Target", "Open", "High", "Low", "Last/Close", "Day %", "Status",
               "Fill", "Fill time", "Exit", "Exit time", "Gross %", "Net %", "Above target %", "Best %", "Worst %", "Close vs fill %", "Scorer", "Scorer net %",
               "Volume", "Vol vs normal", "NIFTY 50 %", "Beta", "News", "Why"]
    rows = [[r["symbol"], r["name"], r["sector"], num(r["probUp"], 3), r["tier"], r["prevClose"], r["entry"], r["stop"], r["target"], r["open"], r["high"], r["low"],
             r["last"], num(r["dayPct"], 4), STATUS_LABEL.get(r["status"], r["status"]), r["fillPx"], r["fillTime"], r["exitPx"], r["exitTime"],
             num(r["grossPct"], 4), num(r["netPct"], 4), num(r["aboveTargetPct"], 4), num(r["bestPct"], 4), num(r["worstPct"], 4), num(r["closeVsFillPct"], 4),
             r["scorerOutcome"], num(r["scorerNetPct"], 4), r["volume"], num(r["volumeVsNormal"], 2), num(r["nifty50Pct"], 4), num(r["beta"], 2), r["newsCount"],
             " ".join(r["reasons"])] for r in report["plans"]]
    sheet(ws, headers, rows, [12, 28, 24, 7, 8, 10, 10, 10, 10, 10, 10, 10, 10, 8, 13, 10, 9, 10, 9, 8, 8, 9, 8, 8, 9, 20, 10, 12, 9, 9, 6, 6, 110],
          report["lines"], {"Day %", "Gross %", "Net %", "Above target %", "Best %", "Worst %", "Close vs fill %", "Scorer net %", "NIFTY 50 %"})

    if report["swing"]:
        ws2 = wb.create_sheet("AI swing picks")
        headers2 = ["Stock", "Name", "Sector", "Score", "Entry", "Stop", "Target", "Last/Close", "Day %", "Since entry %", "Best %", "Worst %", "To target %",
                    "Progress", "Session", "Status", "Touched on", "Volume", "Vol vs normal", "Beta", "News", "Why"]
        rows2 = [[r["symbol"], r["name"], r["sector"], r.get("score"), r["entry"], r["stop"], r["target"], r["last"], num(r["dayPct"], 4), num(r["grossPct"], 4),
                  num(r["bestPct"], 4), num(r["worstPct"], 4), num(r["toTargetPct"], 4), num(r["progress"], 3), f"{r['sessionN']} of {report['swingHorizon']}",
                  STATUS_LABEL.get(r["status"], r["status"]), r["touchedOn"], r["volume"], num(r["volumeVsNormal"], 2), num(r["beta"], 2), r["newsCount"],
                  " ".join(r["reasons"])] for r in report["swing"]]
        sheet(ws2, headers2, rows2, [12, 28, 24, 7, 10, 10, 10, 10, 8, 9, 8, 8, 9, 9, 9, 12, 11, 12, 9, 6, 6, 100],
              [f"AI model picks made from the {report['swingAsOf']} close with a {report['swingHorizon']}-session horizon (file {report['swingFile']}). "
               f"Status is the first touch of stop or target over the sessions since."],
              {"Day %", "Since entry %", "Best %", "Worst %", "To target %"})

    ws3 = wb.create_sheet("Read me")
    ws3.column_dimensions["A"].width = 140
    for i, line in enumerate(report["lines"] + [""] + HOW_TO_READ, 1):
        ws3.cell(row=i, column=1, value=line).alignment = Alignment(wrap_text=True, vertical="top")
    wb.save(path)
    return str(path)


def xlsx_path(session: date, out_dir: Path | None = None) -> Path:
    return (out_dir or default_out_dir(session)) / f"TrdoMode-Live-Picks-{session.isoformat()}.xlsx"


def write_outputs(out_dir: Path, report: dict) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = report["generatedLocal"][11:16].replace(":", "")
    files = {}
    js = json.dumps(report, indent=1, default=str)
    (out_dir / f"live-picks-{stamp}.json").write_text(js, encoding="utf-8")
    (out_dir / "latest.json").write_text(js, encoding="utf-8")
    files["json"] = str(out_dir / "latest.json")

    cols = ["source", "symbol", "name", "sector", "prevClose", "entry", "stop", "target", "open", "high", "low", "last", "dayPct", "status", "fillPx", "fillTime",
            "exitPx", "exitTime", "grossPct", "netPct", "aboveTargetPct", "bestPct", "worstPct", "closeVsFillPct", "scorerOutcome", "scorerNetPct", "volume",
            "volumeVsNormal", "nifty50Pct", "beta", "probUp", "tier", "newsCount", "reason"]
    with (out_dir / "latest.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        wr = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        wr.writeheader()
        for row in report["plans"] + report["swing"]:
            wr.writerow({**row, "status": STATUS_LABEL.get(row["status"], row["status"]), "reason": " ".join(row["reasons"])})
    files["csv"] = str(out_dir / "latest.csv")

    (out_dir / "latest.md").write_text(render_md(report), encoding="utf-8")
    files["md"] = str(out_dir / "latest.md")
    xlsx = xlsx_path(report_session(report), out_dir)
    try:
        files["xlsx"] = write_xlsx(xlsx, report)
    except PermissionError:
        files["xlsx"] = f"not written, the file is open in another program: {xlsx}"
    return files


def report_session(report: dict) -> date:
    return date.fromisoformat(report["session"])


def latest_report(session: date, out_dir: Path | None = None) -> dict | None:
    p = (out_dir or default_out_dir(session)) / "latest.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


# --------------------------------------------------------------------------- the run
def run(market: str = "IN", session: date | None = None, symbols: list[str] | None = None, include_ai: bool = True,
        out_dir: Path | None = None, workers: int = 4, log=None) -> dict:
    """Build the report for one session and write the files. Raises NoSession for a non-trading day or a day without a stored forecast."""
    log = log or (lambda s: None)
    market = market.upper()
    session = session or default_session(market)
    out_dir = out_dir or default_out_dir(session)
    root = Path(settings.BASE_DIR).parent
    if not is_trading_day(session, market):
        raise NoSession(f"{session} is not a trading session for {market}; the next one is {next_trading_day(session, market)}.")

    all_calls = SessionForecast.objects.filter(market=market, next_session=session)
    calls = dict(all_calls.values("call").annotate(n=Count("id")).values_list("call", "n"))
    if not calls:
        raise NoSession(f"No next-session forecast is stored for {session}. It is made by the nightly run; "
                        f"to make it now: python manage.py forecast_next_session --market {market} --universe all")
    buys = list(all_calls.filter(call="BUY").order_by("-prob_up", "symbol"))
    want = {s.upper() for s in symbols} if symbols else None
    if want:
        buys = [b for b in buys if b.symbol in want]
    as_of = buys[0].as_of if buys else max(all_calls.values_list("as_of", flat=True))

    swing_src = load_picks_file(root / "reports" / "daily-picks" / "history", session) if include_ai else None
    swing_picks = (swing_src or {}).get("picks", [])
    if want:
        swing_picks = [p for p in swing_picks if p["symbol"] in want]

    tracked = {b.symbol for b in buys} | {p["symbol"] for p in swing_picks} | set(INDICES)
    insts = {i.symbol: i for i in Instrument.objects.filter(symbol__in=tracked)}
    frac, left, now = session_progress(session, market)
    historical = session < today_local(market)
    if historical:
        frac, left = 1.0, "the session is over"
    final = frac >= 1.0
    state = "CLOSED" if historical else market_session(now, market)["state"]
    log(f"Tracking {len(buys)} BUY plan(s) for {session} (made from the {as_of} close) and {len(swing_picks)} AI swing pick(s); market {state}, {left}. Fetching prices...")

    live, errors = fetch_all([insts[s] for s in sorted(tracked) if s in insts], session, market, historical, workers)
    for s in sorted(tracked - set(insts)):
        errors[s] = "no instrument"
    costs = plan_costs(market)
    sources = sorted({v.get("source", "yahoo 1m") for v in live.values()})
    price_source = ", ".join(sources) if sources else "no data"

    # --- market context
    bench_hist = history(insts["NIFTY50"], as_of) if "NIFTY50" in insts else {"closes": {}, "prevClose": None}
    indices = {}
    for ix in INDICES:
        lv = live.get(ix)
        if not lv:
            continue
        prev = lv.get("prevClose") or (previous_close(insts[ix], session) if ix in insts else None)
        indices[ix] = {"last": lv["last"], "prevClose": prev, "pct": (lv["last"] / prev - 1) if (lv["last"] and prev) else None,
                       "open": lv["open"], "high": lv["high"], "low": lv["low"], "asOf": hhmm(lv.get("lastTs"), market)}
    news = news_for(session, market, {b.symbol for b in buys} | {p["symbol"] for p in swing_picks})

    # --- the plans: first pass collects sector moves, second pass explains
    sectors: dict[str, dict] = {}
    prepared = []
    for f in buys:
        inst = insts.get(f.symbol)
        lv = live.get(f.symbol)
        factor = split_factor(inst, f.as_of, session) if inst else 1.0
        close0, entry, stop, target = (round(x * factor, 2) for x in (f.close, f.entry, f.stop, f.target))
        day = (lv["last"] / close0 - 1) if (lv and lv["last"] and close0) else None
        sector = (inst.sector if inst else "") or ((f.payload or {}).get("sector") or "")
        grp = sectors.setdefault(sector, {"n": 0, "moves": []})
        grp["n"] += 1
        if day is not None:
            grp["moves"].append((f.symbol, day))
        prepared.append((f, inst, lv, factor, close0, entry, stop, target, day, sector))
    ctx = {"frac": frac, "left": left, "final": final, "indices": indices, "sectors": sectors, "calls": calls, "errors": errors}

    plans = []
    for f, inst, lv, factor, close0, entry, stop, target, day, sector in prepared:
        hist = history(inst, f.as_of) if inst else {"closes": {}, "slip": 0.0}
        beta = beta_of(hist["closes"], bench_hist["closes"]) if inst else None
        if lv is None:
            w = {"status": "NO_QUOTE", "error": errors.get(f.symbol, "no data")}
        elif lv["bars"]:
            w = walk_plan(entry, stop, target, lv["bars"])
        elif lv.get("daily"):
            w = walk_daily(entry, stop, target, *lv["daily"], costs, hist["slip"])
        else:
            w = {"status": "NO_TRADES"}
        w.update(entry=entry, stop=stop, target=target, close=close0, sector=sector)
        gross = net = None
        scorer = {"reason": None, "net": None}
        if w["status"] in ("TARGET", "STOP", "OPEN"):
            exit_px = w["exitPx"] if w["status"] != "OPEN" else lv["last"]
            gross, net = plan_returns(w["fillPx"], exit_px, w["status"], costs, hist["slip"])
            w["exitPx"] = exit_px
        if lv and lv["open"] is not None:
            po = _plan_outcome(entry, stop, target, lv["open"], lv["high"], lv["low"], lv["last"], costs, slip=hist["slip"])
            scorer = {"reason": po["reason"] + (" (if it closed here)" if (po["reason"] == "close" and not final) else ""), "net": po["net"]}
        _, vol_ratio = volume_sentence(lv.get("volume") if lv else None, hist, frac)
        filled = w["status"] in ("TARGET", "STOP", "OPEN")
        plans.append({
            "source": "next-session BUY plan", "symbol": f.symbol, "name": inst.name if inst else "", "sector": sector, "probUp": f.prob_up, "tier": f.tier,
            "prevClose": close0, "entry": entry, "stop": stop, "target": target, "adjustFactor": factor,
            "open": lv["open"] if lv else None, "high": lv["high"] if lv else None, "low": lv["low"] if lv else None, "last": lv["last"] if lv else None,
            "lastTime": hhmm(lv.get("lastTs"), market) if lv else None, "dayPct": day, "status": w["status"],
            "fillPx": w.get("fillPx"), "fillTime": hhmm(w.get("fillTs"), market) if w.get("fillTs") else None,
            "exitPx": num(w.get("exitPx")), "exitTime": hhmm(w.get("exitTs"), market) if w.get("exitTs") else None,
            "grossPct": gross, "netPct": net,
            "aboveTargetPct": (lv["high"] / target - 1) if (w["status"] == "TARGET" and lv and lv["high"]) else None,
            "bestPct": w.get("mfe") if filled else None, "worstPct": w.get("mae") if filled else None,
            "closeVsFillPct": (lv["last"] / w["fillPx"] - 1) if (filled and lv and lv["last"]) else None,
            "targetReachedWithoutUs": (lv["high"] >= target) if (w["status"] == "NOT_FILLED" and lv and lv["high"]) else None,
            "scorerOutcome": scorer["reason"], "scorerNetPct": scorer["net"],
            "volume": lv.get("volume") if lv else None, "volumeVsNormal": vol_ratio,
            "nifty50Pct": indices.get("NIFTY50", {}).get("pct"), "beta": beta, "newsCount": len(news.get(f.symbol, [])), "news": news.get(f.symbol, [])[:5],
            "timesKnown": w.get("timesKnown", True), "reasons": explain_plan(f, lv, w, ctx, hist, beta, news.get(f.symbol, []), market),
        })

    # --- AI swing picks
    swing = []
    if swing_src:
        for p in swing_picks:
            inst = insts.get(p["symbol"])
            lv = live.get(p["symbol"])
            sector = inst.sector if inst else ""
            hist = history(inst, swing_src["asOf"]) if inst else {"closes": {}}
            beta = beta_of(hist["closes"], bench_hist["closes"]) if inst else None
            completed = list(DailyBar.objects.filter(instrument=inst, date__gt=swing_src["asOf"], date__lt=session, provisional=False)
                             .order_by("date").values_list("date", "open", "high", "low", "close")) if inst else []
            days = [(d.isoformat(), o_, h, l, c) for d, o_, h, l, c in completed]
            if lv and lv["open"] is not None:
                days.append((session.isoformat(), lv["open"], lv["high"], lv["low"], lv["last"]))
                if not lv.get("prevClose") and completed:
                    lv["prevClose"] = completed[-1][4]
            n = len(days)
            if lv is None:
                status, label = "NO_QUOTE", None
                p = {**p, "error": errors.get(p["symbol"], "no data")}
            elif not days:
                status, label = "NO_TRADES", None
            else:
                status, label = walk_swing(p["close"], p["stopLoss"], p["target"], days)
            last = lv["last"] if lv else None
            best = (max(h for _, _, h, _, _ in days) / p["close"] - 1) if days else None
            worst = (min(l for _, _, _, l, _ in days) / p["close"] - 1) if days else None
            _, vol_ratio = volume_sentence(lv.get("volume") if lv else None, hist, frac)
            swing.append({
                "source": f"AI picks {swing_src['asOf']} ({swing_src['horizon']} sessions)", "symbol": p["symbol"], "name": inst.name if inst else "",
                "sector": sector, "score": p.get("score"), "prevClose": lv.get("prevClose") if lv else None, "entry": p["close"], "stop": p["stopLoss"], "target": p["target"],
                "open": lv["open"] if lv else None, "high": lv["high"] if lv else None, "low": lv["low"] if lv else None, "last": last,
                "dayPct": (last / lv["prevClose"] - 1) if (lv and last and lv.get("prevClose")) else None,
                "grossPct": (last / p["close"] - 1) if last else None, "netPct": None, "bestPct": best, "worstPct": worst, "aboveTargetPct": None, "closeVsFillPct": None,
                "toTargetPct": (p["target"] / last - 1) if last else None,
                "progress": ((last - p["close"]) / (p["target"] - p["close"])) if (last and p["target"] != p["close"]) else None,
                "status": status, "touchedOn": label, "sessionN": n, "fillPx": p["close"], "fillTime": swing_src["asOf"].isoformat(),
                "exitPx": None, "exitTime": None, "scorerOutcome": None, "scorerNetPct": None,
                "volume": lv.get("volume") if lv else None, "volumeVsNormal": vol_ratio, "nifty50Pct": indices.get("NIFTY50", {}).get("pct"), "beta": beta,
                "probUp": None, "tier": None, "newsCount": len(news.get(p["symbol"], [])), "news": news.get(p["symbol"], [])[:5],
                "reasons": explain_swing(p, lv, status, label, n, swing_src["horizon"], ctx, hist, beta, news.get(p["symbol"], []), sector, best, worst),
            })

    # --- summary, record, files
    st = [p["status"] for p in plans]
    with_price = [p for p in plans if p["dayPct"] is not None]
    filled_rows = [p for p in plans if p["netPct"] is not None]
    summary = {"plans": len(plans), "target": st.count("TARGET"), "stop": st.count("STOP"), "open": st.count("OPEN"), "notFilled": st.count("NOT_FILLED"),
               "noData": st.count("NO_TRADES") + st.count("NO_QUOTE"), "plansWithPrice": len(with_price),
               "plansUp": sum(1 for p in with_price if p["dayPct"] > 0), "filled": len(filled_rows),
               "netSum": sum(p["netPct"] for p in filled_rows) if filled_rows else None,
               "netAvg": (sum(p["netPct"] for p in filled_rows) / len(filled_rows)) if filled_rows else None,
               "swing": {"n": len(swing), "target": sum(1 for s in swing if s["status"] == "TARGET"), "stop": sum(1 for s in swing if s["status"] == "STOP"),
                         "running": sum(1 for s in swing if s["status"] == "RUNNING"), "up": sum(1 for s in swing if (s["grossPct"] or 0) > 0)}}
    rec = forecast_summary(market).get("buyCalls") or {}
    report = {
        "generated": datetime.now(dt_tz.utc).isoformat(), "generatedLocal": now.strftime("%Y-%m-%d %H:%M:%S"), "market": market,
        "session": session.isoformat(), "asOf": as_of.isoformat(), "state": state, "final": final, "historical": historical, "priceSource": price_source,
        "context": {**ctx, "summary": summary,
                    "sectors": {k: {"n": v["n"], "avgPct": (sum(m for _, m in v["moves"]) / len(v["moves"])) if v["moves"] else None} for k, v in sectors.items()}},
        "record": rec, "plans": plans, "swing": swing,
        "swingAsOf": swing_src["asOf"].isoformat() if swing_src else None, "swingHorizon": swing_src["horizon"] if swing_src else None,
        "swingFile": swing_src["file"] if swing_src else None,
    }
    report["lines"] = ctx_lines(report)
    report["files"] = write_outputs(out_dir, report)
    return report


# --------------------------------------------------------------------------- background job (Super Admin UI)
_job_lock = threading.Lock()
_job: dict = {"status": "IDLE", "session": None, "market": None, "startedAt": None, "finishedAt": None, "startedBy": None, "error": None}


def job_status() -> dict:
    with _job_lock:
        return dict(_job)


def start_background(market: str, session: date, user=None) -> dict:
    """Run the tracker in a daemon thread; one run at a time. The result is read back with latest_report()."""
    with _job_lock:
        if _job["status"] == "RUNNING":
            raise RuntimeError(f"A picks check is already running (session {_job['session']}, started {_job['startedAt']}).")
        _job.update(status="RUNNING", session=session.isoformat(), market=market, startedAt=datetime.now(dt_tz.utc).isoformat(), finishedAt=None,
                    startedBy=getattr(user, "username", None) or getattr(user, "email", None), error=None)
        snapshot = dict(_job)

    def _work():
        try:
            run(market, session)
            with _job_lock:
                _job.update(status="DONE", finishedAt=datetime.now(dt_tz.utc).isoformat())
        except Exception as e:  # reported to the UI, never raised in the thread
            with _job_lock:
                _job.update(status="FAILED", finishedAt=datetime.now(dt_tz.utc).isoformat(), error=str(e)[:600])
        finally:
            close_old_connections()

    threading.Thread(target=_work, name=f"picks-tracker-{session}", daemon=True).start()
    return snapshot

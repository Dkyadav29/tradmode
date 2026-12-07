"""Score the saved daily-picks baskets against what the market did next, and summarise the scored AI predictions.

Read-only measurement: nothing here writes to the database. Every reports/daily-picks/history/picks-<date>.json is
scored over 1, 5, 10 and 20 completed sessions after its asOf (whenever the benchmark has that many bars) as four
baskets: topPicks (the Excel's picks), avoid, setupBuy (every stock whose setup was BUY) and universe (every stock
in the file). A random control - ten baskets the size of topPicks drawn from the same universe - says whether the
picks did anything that picking at random would not have done.

Returns are total returns with the stored close brought into the terms of the stored bars:

    return = (close_h + dividends) / (stored_close * factor) - 1

`factor` starts from `adjustments.split_factor(asOf, exit)` (SPLIT, BONUS and manual ADJUST rows inside the window).
It also counts splits/bonuses whose ex-date is *after* the exit bar but inside the stored history: the vendor
re-bases every earlier bar once a split happens, so a 25 Nov close compared with a 26 Nov bar is already in
post-split terms as soon as a 30 Nov split is known. Without that a 2:1 split scores as a 50% crash at h=1.
Manual ADJUST rows are different: the database keeps those bars raw, so only ex-dates up to the bar count.
"""

from __future__ import annotations

import glob
import json
import os
import random
import statistics
from collections import Counter, defaultdict
from datetime import date, timedelta

from django.db import utils as db_utils
from django.utils import timezone

from apps.marketdata.adjustments import dividends_between, split_factor
from apps.marketdata.calendar import is_trading_day
from apps.marketdata.models import CorporateAction, DailyBar, Instrument
from apps.quant.data import last_completed_session

from .models import PredictionEvaluation

HORIZONS = (1, 5, 10, 20)
RANDOM_BASKETS = 10
MINIMUM_SESSIONS = 60
Bar = tuple  # (date, high, low, close)


def _chunks(seq, size: int = 500):
    seq = list(seq)
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def _quantile(xs: list[float], q: float) -> float | None:
    """Linear-interpolation quantile of an unsorted list (q in 0..1)."""
    if not xs:
        return None
    s = sorted(xs)
    pos = q * (len(s) - 1)
    lo, hi = int(pos), min(int(pos) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, default=str)


# --------------------------------------------------------------------------- inputs
def load_picks_files(history_dir: str) -> list[dict]:
    """Every picks-<date>.json in the folder, oldest first. Unreadable files are skipped."""
    out = []
    for path in sorted(glob.glob(os.path.join(history_dir, "picks-*.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            as_of = date.fromisoformat(str(data["asOf"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not isinstance(data.get("calls"), dict):
            continue
        data["_asOf"] = as_of
        data["_path"] = path
        out.append(data)
    out.sort(key=lambda d: d["_asOf"])
    return out


def _symbols_in(files: list[dict]) -> set[str]:
    syms: set[str] = set()
    for f in files:
        syms |= set(f.get("calls") or {})
        syms |= {p["symbol"] for p in (f.get("picks") or []) if p.get("symbol")}
        syms |= {a["symbol"] for a in (f.get("avoid") or []) if a.get("symbol")}
    return syms


class Market:
    """Completed bars after `since` and corporate actions for a set of symbols, loaded once for the whole run."""

    def __init__(self, symbols, since: date):
        self.inst_id: dict[str, int] = {}
        for chunk in _chunks(symbols):
            for pk, sym in Instrument.objects.filter(symbol__in=chunk).values_list("pk", "symbol"):
                self.inst_id[sym] = pk
        self.bars: dict[int, list[Bar]] = defaultdict(list)
        for chunk in _chunks(self.inst_id.values()):
            qs = DailyBar.objects.filter(instrument_id__in=chunk, date__gt=since, provisional=False).order_by("instrument_id", "date")
            for iid, d, h, l, c in qs.values_list("instrument_id", "date", "high", "low", "close").iterator(chunk_size=5000):
                self.bars[iid].append((d, float(h), float(l), float(c)))
        self.actions: dict[int, list[tuple[date, str, str]]] = defaultdict(list)
        for chunk in _chunks(self.inst_id.values()):
            qs = CorporateAction.objects.filter(instrument_id__in=chunk, ex_date__gt=since).order_by("ex_date")
            for iid, ex, typ, ratio in qs.values_list("instrument_id", "ex_date", "type", "ratio"):
                self.actions[iid].append((ex, typ, ratio))

    def bars_after(self, symbol: str, as_of: date, h: int) -> tuple[int | None, list[Bar]]:
        """(instrument id, the first h completed bars dated after as_of) - an empty list when fewer than h exist."""
        iid = self.inst_id.get(symbol)
        if iid is None:
            return None, []
        after = [b for b in self.bars.get(iid, ()) if b[0] > as_of]
        return iid, (after[:h] if len(after) >= h else [])

    def _last_bar(self, iid: int, default: date) -> date:
        return self.bars[iid][-1][0] if self.bars.get(iid) else default

    def factor(self, iid: int, as_of: date, bar_date: date) -> float:
        """Multiply a price stored at the `as_of` close by this to compare it with the stored bar dated `bar_date`.
        adjustments.split_factor already counts every split the vendor has re-based the history for (ex-dates after
        `as_of` up to the last stored bar), plus manual ADJUST rows on or before the bar."""
        if not self.actions.get(iid):
            return 1.0
        return split_factor(iid, as_of, bar_date, last_bar=self._last_bar(iid, bar_date))

    def dividends(self, iid: int, as_of: date, exit_date: date) -> float:
        """Cash dividends per share inside (as_of, exit_date], in the terms of the stored exit bar."""
        acts = self.actions.get(iid)
        if not acts or not any(t == "DIVIDEND" for _, t, _ in acts):
            return 0.0
        return dividends_between(iid, as_of, exit_date, last_bar=self._last_bar(iid, exit_date))


# --------------------------------------------------------------------------- one symbol
def total_return(mkt: Market, iid: int | None, as_of: date, stored_close, bars_h: list[Bar]) -> float | None:
    if iid is None or not bars_h or not stored_close or stored_close <= 0:
        return None
    exit_date, _, _, exit_close = bars_h[-1]
    f = mkt.factor(iid, as_of, exit_date)
    if f <= 0:
        return None
    return (exit_close + mkt.dividends(iid, as_of, exit_date)) / (float(stored_close) * f) - 1


def first_touch(mkt: Market, iid: int, as_of: date, stop, target, bars_h: list[Bar]) -> str:
    """Which split-adjusted level the bars traded through first: 'stop', 'target' or 'neither'.
    A bar that touches both counts as the stop (the order inside the day is unknown)."""
    if not stop or not target or iid is None:
        return "neither"
    for d, hi, lo, _ in bars_h:
        f = mkt.factor(iid, as_of, d)
        if lo <= float(stop) * f:
            return "stop"
        if hi >= float(target) * f:
            return "target"
    return "neither"


# --------------------------------------------------------------------------- baskets
def basket_stats(rets: list[float]) -> dict:
    n = len(rets)
    if not n:
        return {"n": 0, "mean": None, "median": None, "shareUp": None}
    return {"n": n, "mean": statistics.fmean(rets), "median": statistics.median(rets), "shareUp": sum(1 for r in rets if r > 0) / n}


def random_baskets(pool: list[str], size: int, as_of: date, h: int, seed: int) -> list[list[str]]:
    """RANDOM_BASKETS baskets of `size` symbols drawn without replacement from `pool`, seeded from (as_of, h, seed)
    so a re-run reproduces them exactly. Fewer symbols than `size` shrinks the baskets to the pool."""
    pool = sorted(set(pool))
    size = min(int(size), len(pool))
    if size <= 0:
        return []
    rng = random.Random(f"{as_of.isoformat()}|{h}|{seed}")
    return [rng.sample(pool, size) for _ in range(RANDOM_BASKETS)]


def score_date(mkt: Market, picks: dict, h: int, sessions_available: int, nifty: float | None, seed: int) -> dict:
    as_of: date = picks["_asOf"]
    calls: dict = picks.get("calls") or {}

    def ret(symbol: str, close) -> float | None:
        iid, bars = mkt.bars_after(symbol, as_of, h)
        return total_return(mkt, iid, as_of, close, bars)

    universe: dict[str, float] = {}
    for sym, c in calls.items():
        r = ret(sym, (c or {}).get("close"))
        if r is not None:
            universe[sym] = r
    setup_buy = [universe[s] for s, c in calls.items() if (c or {}).get("setup") == "BUY" and s in universe]
    top: list[float] = []
    touches: Counter = Counter()
    exit_date = None
    for p in picks.get("picks") or []:
        sym = p.get("symbol")
        r = ret(sym, p.get("close")) if sym else None
        if r is None:
            continue
        top.append(r)
        iid, bars = mkt.bars_after(sym, as_of, h)
        exit_date = exit_date or bars[-1][0]
        touches[first_touch(mkt, iid, as_of, p.get("stopLoss"), p.get("target"), bars)] += 1
    avoid = []
    for a in picks.get("avoid") or []:
        r = ret(a.get("symbol"), a.get("close")) if a.get("symbol") else None
        if r is not None:
            avoid.append(r)

    tp = basket_stats(top)
    tp["targetFirst"] = touches["target"] / len(top) if top else None
    tp["stopFirst"] = touches["stop"] / len(top) if top else None
    tp["neither"] = touches["neither"] / len(top) if top else None

    rnd = {"mean": None, "p10": None, "p90": None, "n": 0, "size": len(top)}
    percentile = None
    if top and universe:
        baskets = random_baskets(list(universe), len(top), as_of, h, seed)
        means = [statistics.fmean(universe[s] for s in b) for b in baskets]
        if means:
            rnd = {"mean": statistics.fmean(means), "p10": _quantile(means, 0.1), "p90": _quantile(means, 0.9), "n": len(means), "size": len(baskets[0])}
            percentile = sum(1 for m in means if m < tp["mean"]) / len(means)
    return {
        "asOf": as_of.isoformat(), "horizon": h, "sessions": sessions_available,
        "exitDate": exit_date.isoformat() if exit_date else None,
        "baskets": {"topPicks": tp, "avoid": basket_stats(avoid), "setupBuy": basket_stats(setup_buy), "universe": basket_stats(list(universe.values()))},
        "nifty": nifty, "random": rnd, "topPicksPercentile": percentile,
    }


def aggregate(dates: list[dict]) -> dict:
    out = {}
    for h in HORIZONS:
        rows = [e for e in dates if e["horizon"] == h and e["baskets"]["topPicks"]["n"]]
        vs_nifty = [e["baskets"]["topPicks"]["mean"] - e["nifty"] for e in rows if e["nifty"] is not None]
        vs_random = [e["baskets"]["topPicks"]["mean"] - e["random"]["mean"] for e in rows if e["random"]["mean"] is not None]
        pct = [e["topPicksPercentile"] for e in rows if e["topPicksPercentile"] is not None]
        out[str(h)] = {
            "dates": len(rows),
            "topPicksExcessVsNifty": statistics.fmean(vs_nifty) if vs_nifty else None,
            "topPicksExcessVsRandom": statistics.fmean(vs_random) if vs_random else None,
            "shareDatesBeatRandomMedian": (sum(1 for p in pct if p > 0.5) / len(pct)) if pct else None,
        }
    return out


def completed_sessions_since(as_of: date, market: str = "IN") -> int:
    """Completed sessions after `as_of`: benchmark bars when the benchmark has history, otherwise exchange-calendar
    days up to the last finished session."""
    bench = Instrument.objects.filter(market=market, is_benchmark=True).first()
    if bench is not None and DailyBar.objects.filter(instrument=bench).exists():
        return DailyBar.objects.filter(instrument=bench, date__gt=as_of, provisional=False).count()
    n, d, end = 0, as_of + timedelta(days=1), last_completed_session(market)
    while d <= end:
        n += 1 if is_trading_day(d, market) else 0
        d += timedelta(days=1)
    return n


def score_history(history_dir: str, seed: int = 7, market: str = "IN") -> dict:
    """Score every saved picks file over every horizon the benchmark has completed sessions for."""
    files = load_picks_files(history_dir)
    result: dict = {"generated": timezone.now().isoformat(timespec="seconds"), "horizons": list(HORIZONS), "dates": [],
                    "aggregate": aggregate([]), "sessionsTracked": 0, "minimumSessions": MINIMUM_SESSIONS, "claimAllowed": False,
                    "files": len(files), "seed": seed, "randomBaskets": RANDOM_BASKETS}
    if not files:
        result["note"] = f"No picks-<date>.json files in {history_dir}."
        return result
    earliest = files[0]["_asOf"]
    bench = Instrument.objects.filter(market=market, is_benchmark=True).first()
    bench_bars: list[tuple[date, float]] = []
    if bench is not None:
        bench_bars = [(d, float(c)) for d, c in DailyBar.objects.filter(instrument=bench, date__gt=earliest - timedelta(days=21), provisional=False).order_by("date").values_list("date", "close")]
    else:
        result["note"] = f"No benchmark instrument for market {market}; nothing can be scored."
    mkt = Market(_symbols_in(files), earliest)
    for f in files:
        as_of = f["_asOf"]
        after = [(d, c) for d, c in bench_bars if d > as_of]
        before = [c for d, c in bench_bars if d <= as_of]
        if not before and bench is not None:
            row = DailyBar.objects.filter(instrument=bench, date__lte=as_of, provisional=False).order_by("-date").values_list("close", flat=True).first()
            before = [float(row)] if row else []
        bench_close = before[-1] if before else None
        for h in HORIZONS:
            if len(after) < h:
                continue
            nifty = (after[h - 1][1] / bench_close - 1) if bench_close else None
            result["dates"].append(score_date(mkt, f, h, len(after), nifty, seed))
    result["sessionsTracked"] = completed_sessions_since(earliest, market)
    result["claimAllowed"] = result["sessionsTracked"] >= MINIMUM_SESSIONS
    result["aggregate"] = aggregate(result["dates"])
    return result


# --------------------------------------------------------------------------- scored AI predictions
def prediction_summary(market: str = "IN") -> dict:
    """PredictionEvaluation joined to Prediction, by model and horizon. `avgNetSignedReturn` is null until the
    evaluation table carries `net_signed_return` (another change adds it); the code works either way."""
    names = {f.name for f in PredictionEvaluation._meta.get_fields()}
    base_cols = ["prediction__model", "prediction__horizon", "correct", "inside_range", "stop_hit", "target_hit", "signed_return", "actual_return"]

    def rows(with_net: bool):
        cols = base_cols + (["net_signed_return"] if with_net else [])
        return list(PredictionEvaluation.objects.filter(prediction__market=market).values_list(*cols).iterator(chunk_size=5000)), with_net

    has_net = "net_signed_return" in names
    try:
        data, has_net = rows(has_net)
    except (db_utils.OperationalError, db_utils.ProgrammingError):
        if not has_net:
            raise
        data, has_net = rows(False)  # model has the column, database not migrated yet
    acc: dict = defaultdict(lambda: {"n": 0, "correct": 0, "inside": 0, "stop": 0, "target": 0, "signed": 0.0, "net": 0.0, "netN": 0})
    ups: dict = defaultdict(lambda: [0, 0])
    for row in data:
        model, h, correct, inside, stop, target, signed, actual = row[:8]
        net = row[8] if has_net else None
        a = acc[(model, int(h))]
        a["n"] += 1
        a["correct"] += 1 if correct else 0
        a["inside"] += 1 if inside else 0
        a["stop"] += 1 if stop else 0
        a["target"] += 1 if target else 0
        a["signed"] += float(signed or 0.0)
        if net is not None:
            a["net"] += float(net)
            a["netN"] += 1
        if model == "ensemble":
            u = ups[int(h)]
            u[0] += 1
            u[1] += 1 if (actual or 0.0) > 0 else 0
    by: dict = {}
    for (model, h), a in sorted(acc.items()):
        by.setdefault(model, {})[str(h)] = {
            "n": a["n"], "directionRight": a["correct"] / a["n"], "insideRange": a["inside"] / a["n"], "stopHit": a["stop"] / a["n"],
            "targetHit": a["target"] / a["n"], "avgSignedReturn": a["signed"] / a["n"],
            "avgNetSignedReturn": (a["net"] / a["netN"]) if a["netN"] else None,
        }
    return {"generated": timezone.now().isoformat(timespec="seconds"), "market": market, "evaluated": len(data), "netReturnAvailable": has_net,
            "byModelHorizon": by, "realisedShareUp": {str(h): u[1] / u[0] for h, u in sorted(ups.items()) if u[0]}}


# --------------------------------------------------------------------------- output
def _pct(x) -> str:
    return "-" if x is None else f"{x:+.2%}"


def format_table(res: dict) -> str:
    head = (f"{'asOf':<10} {'h':>2} {'sess':>4} | {'n':>3} {'topPicks':>9} {'median':>8} {'up':>4} {'tgt1st':>6} {'stop1st':>7} | "
            f"{'avoid':>8} {'buy':>8} {'universe':>8} | {'nifty':>8} | {'random':>8} {'p10':>8} {'p90':>8} {'pctl':>5}")
    lines = [head, "-" * len(head)]
    for e in res.get("dates", []):
        b = e["baskets"]
        tp, rnd = b["topPicks"], e["random"]
        up = "-" if tp["shareUp"] is None else f"{tp['shareUp']:.0%}"
        t1 = "-" if tp.get("targetFirst") is None else f"{tp['targetFirst']:.0%}"
        s1 = "-" if tp.get("stopFirst") is None else f"{tp['stopFirst']:.0%}"
        pct = "-" if e["topPicksPercentile"] is None else f"{e['topPicksPercentile']:.1f}"
        lines.append(f"{e['asOf']:<10} {e['horizon']:>2} {e['sessions']:>4} | {tp['n']:>3} {_pct(tp['mean']):>9} {_pct(tp['median']):>8} {up:>4} {t1:>6} {s1:>7} | "
                     f"{_pct(b['avoid']['mean']):>8} {_pct(b['setupBuy']['mean']):>8} {_pct(b['universe']['mean']):>8} | {_pct(e['nifty']):>8} | "
                     f"{_pct(rnd['mean']):>8} {_pct(rnd['p10']):>8} {_pct(rnd['p90']):>8} {pct:>5}")
    if not res.get("dates"):
        lines.append("(no date has enough completed sessions yet)" if res.get("files") else "(no picks files)")
    lines.append("")
    lines.append(f"{'h':>2} {'dates':>5} {'excess vs NIFTY':>16} {'excess vs random':>17} {'beat random median':>19}")
    for h, a in res.get("aggregate", {}).items():
        share = "-" if a["shareDatesBeatRandomMedian"] is None else f"{a['shareDatesBeatRandomMedian']:.0%}"
        lines.append(f"{h:>2} {a['dates']:>5} {_pct(a['topPicksExcessVsNifty']):>16} {_pct(a['topPicksExcessVsRandom']):>17} {share:>19}")
    lines.append(f"sessions tracked: {res.get('sessionsTracked', 0)} of {res.get('minimumSessions', MINIMUM_SESSIONS)} needed; claim allowed: {res.get('claimAllowed', False)}")
    if res.get("note"):
        lines.append(res["note"])
    return "\n".join(lines)


def format_summary(summary: dict) -> str:
    lines = [f"{'model':<12} {'h':>2} {'n':>6} {'dirRight':>8} {'inRange':>7} {'stopHit':>7} {'tgtHit':>6} {'avgSigned':>10} {'avgNet':>9}"]
    for model, hs in summary.get("byModelHorizon", {}).items():
        for h, s in hs.items():
            lines.append(f"{model:<12} {h:>2} {s['n']:>6} {s['directionRight']:>8.1%} {s['insideRange']:>7.1%} {s['stopHit']:>7.1%} {s['targetHit']:>6.1%} "
                         f"{_pct(s['avgSignedReturn']):>10} {_pct(s['avgNetSignedReturn']):>9}")
    share = ", ".join(f"h{h}: {v:.1%}" for h, v in summary.get("realisedShareUp", {}).items()) or "-"
    lines.append(f"realised share up (ensemble rows): {share}")
    return "\n".join(lines)


def run(history_dir: str, out: str, summary_out: str, seed: int = 7, market: str = "IN") -> tuple[dict, dict]:
    res = score_history(history_dir, seed=seed, market=market)
    _write_json(out, res)
    summary = prediction_summary(market)
    _write_json(summary_out, summary)
    return res, summary

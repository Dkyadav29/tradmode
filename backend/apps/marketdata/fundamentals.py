"""Company fundamentals: quarterly and annual statements plus valuation ratios.

Source: the Yahoo Finance fundamentals time-series endpoint (reported values, as filed; INR for NSE
stocks). DEVELOPMENT / PERSONAL USE ONLY, like the price adapter in sources/yahoo.py: unofficial and
not licensed for redistribution. A public launch needs a licensed fundamentals vendor.

What is stored: one `Fundamental` row per instrument × period end × period type (3M quarterly, 12M
annual) holding the reported items as a dict. What is derived at read time (`summary`): growth,
margins, return on equity, leverage, liquidity, valuation and a "results pending" flag, so the
numbers shown can always be traced back to the filed figures.

Honest limit: balance sheets say what you own when you buy a stock and when a results day is coming;
they have no measurable power over the next session's return. The forecast layer therefore shows
them as context and caution flags, never as a model input.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import requests
from django.db import connections, models, transaction
from django.utils import timezone

from .models import Fundamental, Instrument, SyncRun

log = logging.getLogger(__name__)
BASE = "https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/"
UA = {"User-Agent": "Mozilla/5.0 (compatible; TrdoMode/1.0)", "Accept": "application/json"}
QUARTERLY = ["TotalRevenue", "NetIncome", "OperatingIncome", "EBITDA", "GrossProfit", "InterestExpense", "TotalDebt", "LongTermDebt", "NetDebt",
             "StockholdersEquity", "CashAndCashEquivalents", "TotalAssets", "CurrentAssets", "CurrentLiabilities", "PeRatio", "PbRatio"]
ANNUAL = ["TotalRevenue", "NetIncome", "OperatingIncome", "EBITDA", "StockholdersEquity", "TotalDebt", "FreeCashFlow"]
FINANCIAL_SECTORS = ("bank", "financ", "insurance", "nbfc", "capital market", "asset management")


class FundamentalsError(RuntimeError):
    pass


def ticker_for(inst: Instrument) -> str:
    t = (inst.source_symbols or {}).get("yahoo")
    if t:
        return t
    return f"{inst.symbol}.NS" if inst.market == "IN" else inst.symbol


def fetch(ticker: str, years: int = 6, session: requests.Session | None = None, timeout: float = 20.0, retries: int = 2) -> list[tuple[date, str, str, float, str]]:
    """Reported items as (period_end, period_type, item, value, currency)."""
    s = session or requests.Session()
    s.headers.update(UA)
    types = ",".join([f"quarterly{t}" for t in QUARTERLY] + [f"annual{t}" for t in ANNUAL])
    now = int(time.time())
    params = {"type": types, "period1": now - int(years * 365.25 * 86400), "period2": now + 30 * 86400}
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            r = s.get(BASE + requests.utils.quote(ticker, safe=""), params=params, timeout=timeout)
            if r.status_code == 429:
                raise FundamentalsError("Rate limited by Yahoo (HTTP 429)")
            if r.status_code == 404:
                raise FundamentalsError(f"{ticker}: not found")
            payload = r.json().get("timeseries") or {}
            if payload.get("error"):
                raise FundamentalsError(f"{ticker}: {payload['error'].get('description')}")
            return list(_parse(payload.get("result") or []))
        except (requests.RequestException, ValueError, FundamentalsError) as e:
            last = e
            if isinstance(e, FundamentalsError) and ("not found" in str(e) or "429" in str(e)):
                break
            if attempt < retries:
                time.sleep(1.0)
    raise FundamentalsError(str(last))


def _parse(results: list[dict]):
    for item in results:
        t = ((item.get("meta") or {}).get("type") or [None])[0]
        if not t:
            continue
        name = t[len("quarterly"):] if t.startswith("quarterly") else t[len("annual"):] if t.startswith("annual") else None
        if not name:
            continue
        for v in item.get(t) or []:
            if not v:
                continue
            raw = (v.get("reportedValue") or {}).get("raw")
            if raw is None:
                continue
            try:
                end = date.fromisoformat(v["asOfDate"])
            except (KeyError, ValueError):
                continue
            yield end, v.get("periodType") or ("3M" if t.startswith("quarterly") else "12M"), name, float(raw), v.get("currencyCode") or ""


def retry_locked(fn, attempts: int = 5, wait: float = 1.5):
    """Run fn(); on SQLite 'database is locked' (the dev server's feed worker writes to the same file) wait and retry."""
    from django.db import OperationalError

    for k in range(attempts):
        try:
            return fn()
        except OperationalError as e:
            if "locked" not in str(e).lower() or k == attempts - 1:
                raise
            time.sleep(wait * (k + 1))
    return None  # pragma: no cover


def store(inst: Instrument, rows: list[tuple[date, str, str, float, str]], source: str = "yahoo") -> int:
    return retry_locked(lambda: _store(inst, rows, source))


def _store(inst: Instrument, rows: list[tuple[date, str, str, float, str]], source: str) -> int:
    grouped: dict[tuple[date, str], dict] = {}
    currency: dict[tuple[date, str], str] = {}
    for end, ptype, name, value, cur in rows:
        if ptype not in ("3M", "12M"):
            continue
        grouped.setdefault((end, ptype), {})[name] = value
        if cur:
            currency[(end, ptype)] = cur
    n = 0
    with transaction.atomic():
        for (end, ptype), data in grouped.items():
            obj, created = Fundamental.objects.get_or_create(instrument=inst, period_end=end, period_type=ptype,
                                                             defaults={"data": data, "currency": currency.get((end, ptype), inst.currency), "source": source})
            if not created:
                merged = {**obj.data, **data}
                if merged != obj.data or obj.source != source:
                    obj.data, obj.source = merged, source
                    obj.save(update_fields=["data", "source", "fetched_at"])
                else:
                    obj.save(update_fields=["fetched_at"])
            n += 1
    return n


def universe(market: str | None = "IN", symbols: list[str] | None = None):
    qs = Instrument.objects.filter(kind=Instrument.Kind.EQUITY).filter(models.Q(is_active=True) | models.Q(in_research=True)).exclude(status=Instrument.Status.DELISTED)
    if market:
        qs = qs.filter(market=market)
    if symbols:
        qs = qs.filter(symbol__in=[x.upper() for x in symbols])
    return qs.order_by("display_order", "symbol")


def ingest_fundamentals(symbols: list[str] | None = None, market: str | None = "IN", max_age_days: int = 7, workers: int = 2, pause: float = 0.3) -> SyncRun:
    """Refresh statements for every stock in the app + research universe whose latest fetch is older than
    `max_age_days`. Fetches run in a small pool; writes happen in the calling thread."""
    run = SyncRun.objects.create(kind="fundamentals", source="yahoo")
    insts = list(universe(market, symbols))
    if max_age_days and not symbols:
        cutoff = timezone.now() - timedelta(days=max_age_days)
        fresh = set(Fundamental.objects.filter(instrument__in=insts, fetched_at__gte=cutoff).values_list("instrument_id", flat=True))
        insts = [i for i in insts if i.pk not in fresh]
    session = requests.Session()
    errors: list[str] = []

    def work(inst: Instrument):
        try:
            rows = fetch(ticker_for(inst), session=session)
            time.sleep(pause)
            return inst, rows, None
        except Exception as e:
            return inst, [], str(e)
        finally:
            connections.close_all()

    rows_total = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for inst, rows, err in pool.map(work, insts):
            if err:
                errors.append(f"{inst.symbol}: {err}")
                if "429" in err:
                    break
                continue
            rows_total += store(inst, rows)
    run.finished_at, run.rows, run.ok = timezone.now(), rows_total, len(errors) < max(1, len(insts)) // 2 + 1
    run.message = f"{len(insts) - len(errors)} of {len(insts)} stocks refreshed" + (f"; errors: {'; '.join(errors[:10])}" + (" …" if len(errors) > 10 else "") if errors else "")
    run.save()
    log.info("fundamentals ingest: %s", run.message)
    return run


# --------------------------------------------------------------------------- derived summary
def _g(d: dict | None, k: str) -> float | None:
    v = (d or {}).get(k)
    return float(v) if v is not None else None


def _ratio(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b


def _growth(cur: float | None, prev: float | None) -> float | None:
    if cur is None or prev is None or prev <= 0:
        return None
    return cur / prev - 1


def _quarter_ends_before(as_of: date, n: int = 8) -> list[date]:
    """Calendar quarter ends strictly before as_of, newest first."""
    out: list[date] = []
    y, qm = as_of.year, ((as_of.month - 1) // 3 + 1) * 3  # last month of the current calendar quarter
    for _ in range(n + 1):
        end = (date(y, qm, 1) + timedelta(days=31)).replace(day=1) - timedelta(days=1)
        if end < as_of:
            out.append(end)
        qm -= 3
        if qm <= 0:
            qm, y = 12, y - 1
    return out[:n]


def results_pending(quarters: list[Fundamental], as_of: date) -> dict | None:
    """The newest calendar quarter that has ended, has no filed figures yet, and is still inside (or just past)
    its SEBI filing window: 45 days after quarter end, 60 for the March quarter. Only raised when the source
    is otherwise up to date (the previous quarter is present); older gaps are a data lag, not a pending filing."""
    ends = _quarter_ends_before(as_of)
    if len(ends) < 2 or not quarters:
        return None
    qe, prev_qe = ends[0], ends[1]
    if (as_of - qe).days < 1:
        return None
    if any(abs((q.period_end - qe).days) <= 7 for q in quarters):
        return None  # filed
    if not any(abs((q.period_end - prev_qe).days) <= 7 for q in quarters):
        return None  # the source lags by more than a quarter: nothing can be inferred
    due = qe + timedelta(days=60 if qe.month == 3 else 45)
    if as_of > due + timedelta(days=30):
        return None  # most likely a source lag, not an unfiled result
    return {"quarterEnd": qe.isoformat(), "dueBy": due.isoformat(), "overdue": as_of > due}


def summary(inst: Instrument, as_of: date | None = None) -> dict | None:
    as_of = as_of or timezone.localdate()
    rows = list(Fundamental.objects.filter(instrument=inst, period_end__lte=as_of).order_by("-period_end"))
    quarters = [r for r in rows if r.period_type == "3M"]
    annuals = [r for r in rows if r.period_type == "12M"]
    if not quarters and not annuals:
        return None
    q = quarters[0] if quarters else None
    qd = q.data if q else {}
    prev_year = next((r for r in quarters if q and 350 <= (q.period_end - r.period_end).days <= 380), None)
    # trailing twelve months from four consecutive quarters, else the latest annual
    ttm_rows = quarters[:4] if len(quarters) >= 4 and (quarters[0].period_end - quarters[3].period_end).days <= 290 else []
    ttm = {k: sum(_g(r.data, k) or 0.0 for r in ttm_rows) if ttm_rows and all(_g(r.data, k) is not None for r in ttm_rows) else None
           for k in ("TotalRevenue", "NetIncome", "EBITDA", "OperatingIncome")}
    a = annuals[0] if annuals else None
    if a and all(v is None for v in ttm.values()):
        ttm = {k: _g(a.data, k) for k in ttm}
        ttm_basis = f"annual FY ending {a.period_end.isoformat()}"
    else:
        ttm_basis = f"four quarters to {q.period_end.isoformat()}" if ttm_rows else ""
    equity, debt, net_debt = _g(qd, "StockholdersEquity"), _g(qd, "TotalDebt"), _g(qd, "NetDebt")
    if equity is None and a:
        equity, debt = _g(a.data, "StockholdersEquity"), _g(a.data, "TotalDebt")
    financial = any(w in (inst.sector or "").lower() or w in (inst.industry or "").lower() for w in FINANCIAL_SECTORS)
    ratios = {
        "netMargin": _ratio(_g(qd, "NetIncome"), _g(qd, "TotalRevenue")),
        "operatingMargin": _ratio(_g(qd, "OperatingIncome"), _g(qd, "TotalRevenue")),
        "roeTTM": _ratio(ttm.get("NetIncome"), equity),
        "debtToEquity": _ratio(debt, equity),
        "netDebtToEbitdaTTM": _ratio(net_debt, ttm.get("EBITDA")),
        "interestCoverage": _ratio(_g(qd, "OperatingIncome"), _g(qd, "InterestExpense")),
        "currentRatio": _ratio(_g(qd, "CurrentAssets"), _g(qd, "CurrentLiabilities")),
        "pe": _g(qd, "PeRatio"), "pb": _g(qd, "PbRatio"),
    }
    growth = {
        "revenueYoY": _growth(_g(qd, "TotalRevenue"), _g(prev_year.data if prev_year else None, "TotalRevenue")),
        "netIncomeYoY": _growth(_g(qd, "NetIncome"), _g(prev_year.data if prev_year else None, "NetIncome")),
        "revenueQoQ": _growth(_g(qd, "TotalRevenue"), _g(quarters[1].data if len(quarters) > 1 else None, "TotalRevenue")),
    }
    cautions, strengths = [], []
    if ttm.get("NetIncome") is not None and ttm["NetIncome"] < 0:
        cautions.append(f"Loss-making over the trailing twelve months ({ttm_basis}).")
    if growth["revenueYoY"] is not None and growth["revenueYoY"] < -0.10:
        cautions.append(f"Quarterly revenue fell {growth['revenueYoY']:.0%} year on year.")
    if growth["netIncomeYoY"] is not None and growth["netIncomeYoY"] < -0.30:
        cautions.append(f"Quarterly net income fell {growth['netIncomeYoY']:.0%} year on year.")
    if not financial:
        if ratios["debtToEquity"] is not None and ratios["debtToEquity"] > 2:
            cautions.append(f"Debt is {ratios['debtToEquity']:.1f}× equity.")
        if ratios["interestCoverage"] is not None and 0 <= ratios["interestCoverage"] < 2:
            cautions.append(f"Operating income covers interest only {ratios['interestCoverage']:.1f}×.")
        if net_debt is not None and net_debt < 0:
            strengths.append("Net cash balance sheet (cash exceeds debt).")
    if ratios["roeTTM"] is not None and ratios["roeTTM"] > 0.15:
        strengths.append(f"Return on equity {ratios['roeTTM']:.0%} (trailing twelve months).")
    if growth["revenueYoY"] is not None and growth["revenueYoY"] > 0.15:
        strengths.append(f"Quarterly revenue up {growth['revenueYoY']:.0%} year on year.")
    pending = results_pending(quarters, as_of)
    return {
        "currency": (q or a).currency, "financialCompany": financial, "source": "Yahoo Finance fundamentals (reported values; development source)",
        "fetchedAt": max(r.fetched_at for r in rows).isoformat(),
        "latestQuarter": {"periodEnd": q.period_end.isoformat(), **{k[0].lower() + k[1:]: _g(qd, k) for k in QUARTERLY}} if q else None,
        "latestAnnual": {"periodEnd": a.period_end.isoformat(), **{k[0].lower() + k[1:]: _g(a.data, k) for k in ANNUAL}} if a else None,
        "ttm": {"basis": ttm_basis, **{k[0].lower() + k[1:]: v for k, v in ttm.items()}},
        "ratios": ratios, "growth": growth, "cautions": cautions, "strengths": strengths, "resultsPending": pending,
        "quartersStored": len(quarters), "annualsStored": len(annuals),
    }

"""News ingestion from Google News RSS, with transparent rule-based tagging.

Source: the public Google News RSS search feed (headline, publisher, link, time).
Only those fields are stored. Category and sentiment come from keyword rules
(tagger="rules") and are shown as such in the UI. Phase 2 replaces the rules with
Claude structured tagging (docs/backend-architecture.html §6).
"""

from __future__ import annotations

import hashlib
import html
import logging
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from email.utils import parsedate_to_datetime

import requests
from django.db import connections
from django.utils import timezone

from .calendar import next_trading_day, spec
from .models import Instrument, NewsItem, SyncRun

log = logging.getLogger(__name__)
RSS = "https://news.google.com/rss/search"
UA = {"User-Agent": "TrdoMode/1.0 (+news reader)"}

MARKET_QUERIES = {
    "IN": ['"Sensex" OR "Nifty" stock market', '"RBI" monetary policy', '"SEBI" market regulation'],
    "US": ['"S&P 500" OR "Dow Jones" OR "Nasdaq" stocks', '"Federal Reserve" interest rates', '"SEC" Wall Street regulation'],
}
LOCALE = {"IN": {"hl": "en-IN", "gl": "IN", "ceid": "IN:en"}, "US": {"hl": "en-US", "gl": "US", "ceid": "US:en"}}

# Order matters: first match wins.
CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("Quarterly earnings", ("q1 ", "q2 ", "q3 ", "q4 ", "quarterly", "results", "earnings", "q1fy", "q2fy", "q3fy", "q4fy")),
    ("Revenue & profit", ("profit", "revenue", "net income", "ebitda", "margin", "sales growth")),
    ("Management change", ("ceo", "cfo", "md ", "managing director", "chairman", "appoint", "resign", "steps down", "board member")),
    ("Mergers & acquisitions", ("acquire", "acquisition", "merger", "merge", "stake sale", "buyout", "takeover", "demerger")),
    ("Institutional investment", ("fii", "fpi", "dii", "mutual fund", "block deal", "bulk deal", "stake", "institutional")),
    ("Regulatory", ("sebi", " sec ", "ftc", "doj", "antitrust", "penalty", "regulator", "court", "tribunal", "nclt", "probe", "lawsuit", "compliance", "licence", "license")),
    ("Government policy", ("rbi", "federal reserve", "fed rate", "government", "budget", "policy", "tax", "gst", "ministry", "repo rate", "tariff", "white house", "treasury")),
    ("Product / business launch", ("launch", "unveil", "rollout", "introduces", "new product", "order win", "bags order", "contract")),
    ("Global markets", ("global", "us fed", "fed ", "wall street", "crude", "dollar", "china", "geopolit")),
    ("Sector development", ("sector", "industry", "peers", "banks ", "it stocks", "auto stocks", "pharma stocks")),
]
POSITIVE = (
    "surge", "jump", "rally", "soar", " gain", "gains", " rise", "rises", "record high", "beat", "beats", "upgrade", "strong",
    "ends higher", "close higher", "boost", "outperform", "bullish", "top gainer", "best day", "climb", "winning streak",
    "rebound", "recover", "buy rating", "target price raised", "in green",
)
NEGATIVE = (
    " fall", "falls", "drop", "slump", "plunge", "decline", " loss", "losses", "miss", "misses", "downgrade", "weak", "ends lower",
    "end lower", "close lower", "slip", "slips", " cut", "probe", "penalty", "bearish", "top loser", "worst", "slide", "tumble",
    "crash", "concern", "in red", "sell rating", "target price cut", "snaps", "pressure", "selloff", "sell-off", "pauses",
)
MARKET_WORDS = ("sensex", "nifty", "stock market", "dalal street", "markets", "market ", "s&p 500", "dow jones", "nasdaq", "wall street", "stocks ")


def classify(headline: str, symbols: list[str] | None = None) -> tuple[str, str]:
    h = f" {headline.lower()} "
    default = "Market update" if not symbols and any(w in h for w in MARKET_WORDS) else "Company announcement"
    category = next((cat for cat, words in CATEGORY_RULES if any(w in h for w in words)), default)
    pos = sum(w in h for w in POSITIVE)
    neg = sum(w in h for w in NEGATIVE)
    sentiment = "positive" if pos > neg else "negative" if neg > pos else "neutral"
    return category, sentiment


def session_for(published: datetime, market: str = "IN"):
    m = spec(market)
    local = published.astimezone(m.tz)
    d = local.date()
    if local.time() >= m.close:
        d += timedelta(days=1)
    return next_trading_day(d, market)


def _company_terms(inst: Instrument) -> list[str]:
    base = re.sub(r",?\s+(Ltd|Limited|Inc|Corporation|Corp|Co|Company)\.?$", "", inst.name).strip()
    base = re.sub(r"\s+(Industries|Platforms|Holdings)$", "", base).strip()
    terms = {inst.symbol.lower(), base.lower()}
    first = base.split()[0].lower() if base else ""
    if len(first) > 3 and first not in {"state", "bank", "tata", "india", "the", "home", "exxon", "procter", "johnson", "united"}:
        terms.add(first)
    return [t for t in terms if t]


def _query_name(inst: Instrument) -> str:
    return re.sub(r",?\s+(Ltd|Limited|Inc|Corporation|Corp)\.?$", "", inst.name).strip()


def _fetch(query: str, days: int, market: str = "IN") -> list[dict]:
    r = requests.get(RSS, params={"q": f"{query} when:{days}d", **LOCALE[market]}, headers=UA, timeout=20)
    r.raise_for_status()
    out = []
    for item in ET.fromstring(r.content).iter("item"):
        title = html.unescape(item.findtext("title") or "").strip()
        src_el = item.find("source")
        source = (src_el.text or "").strip() if src_el is not None else ""
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3].strip()
        pub = item.findtext("pubDate")
        link = item.findtext("link") or ""
        if not title or not pub or not link:
            continue
        out.append({"headline": title, "source": source or "News", "url": link, "published_at": parsedate_to_datetime(pub)})
    return out


def ingest_news(days: int = 7) -> SyncRun:
    run = SyncRun.objects.create(kind="news", source="google-news")
    run.rows = 0
    errors: list[str] = []
    for market in LOCALE:
        n, errs = _ingest_market_news(market, days)
        run.rows += n
        errors += errs
    run.finished_at = timezone.now()
    run.ok = not errors
    run.message = "\n".join(errors)[:5000]
    run.save()
    return run


def _ingest_market_news(market: str, days: int) -> tuple[int, list[str]]:
    equities = list(Instrument.objects.filter(is_active=True, kind=Instrument.Kind.EQUITY, market=market))
    if not equities:
        return 0, []
    queries: list[tuple[str | None, str]] = [(i.symbol, f'"{_query_name(i)}"' + (" stock" if market == "US" else "")) for i in equities]
    queries += [(None, q) for q in MARKET_QUERIES[market]]
    terms = {i.symbol: _company_terms(i) for i in equities}

    def work(q):
        try:
            return q, _fetch(q[1], days, market), None
        except Exception as e:  # network / parse
            return q, [], f"{q[1]}: {e}"
        finally:
            connections.close_all()

    errors, written = [], 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(work, queries))
    for (symbol, _), items, err in results:
        if err:
            errors.append(err)
        for it in items:
            low = it["headline"].lower()
            # A company query must actually mention the company; tag every universe company it mentions.
            mentioned = [s for s, ts in terms.items() if any(re.search(rf"\b{re.escape(t)}\b", low) for t in ts)]
            if symbol and symbol not in mentioned:
                continue
            uid = hashlib.sha1((market + ":" + re.sub(r"\W+", " ", low).strip()).encode()).hexdigest()
            category, sentiment = classify(it["headline"], mentioned)
            obj, created = NewsItem.objects.get_or_create(
                uid=uid,
                defaults={
                    "headline": it["headline"][:400], "url": it["url"][:1000], "source": it["source"][:120],
                    "published_at": it["published_at"], "session_date": session_for(it["published_at"], market), "market": market,
                    "symbols": mentioned, "category": category, "sentiment": sentiment, "tagger": "rules",
                },
            )
            if not created and mentioned and set(mentioned) - set(obj.symbols):
                obj.symbols = sorted(set(obj.symbols) | set(mentioned))
                obj.save(update_fields=["symbols"])
            written += created
    return written, errors


def retag_rules() -> int:
    """Re-apply the current keyword rules to rule-tagged items (after the rules change)."""
    n = 0
    for item in NewsItem.objects.filter(tagger="rules"):
        cat, sent = classify(item.headline, item.symbols)
        if (cat, sent) != (item.category, item.sentiment):
            item.category, item.sentiment = cat, sent
            item.save(update_fields=["category", "sentiment"])
            n += 1
    return n


def serialize_news(n: NewsItem) -> dict:
    return {
        "id": f"n{n.pk}",
        "symbols": n.symbols,
        "headline": n.headline,
        "source": n.source,
        "publishedAt": n.published_at.astimezone(spec(n.market).tz).isoformat(),
        "sessionDate": n.session_date.isoformat(),
        "category": n.category,
        "sentiment": n.sentiment,
        "summary": "",
        "url": n.url,
        "sourceKind": "delayed",
        "tagger": n.tagger,
    }


def recent_news(days: int = 120, since_id: int = 0, market: str = "IN") -> list[dict]:
    qs = NewsItem.objects.filter(published_at__gte=timezone.now() - timedelta(days=days), pk__gt=since_id, market=market)
    return [serialize_news(n) for n in qs[:3000]]

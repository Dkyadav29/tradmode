"""Talk to the system brain: a spoken (or typed) question in, a spoken answer out.

There is no language model behind this. The question is matched to an intent by keywords (English, Hinglish and a few
Hindi words), and every answer is read straight from the database: the latest plan, the forecasts, the self-learning
memory, the measured record and the nightly pipeline. If the brain does not know, it says so and lists what it can
answer. It never states a number that is not stored, and it never calls readiness "accuracy".
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from django.utils import timezone

# Keywords are regex fragments matched as whole words (so "kal" never matches inside "KALYAN"). Order matters: the first
# intent whose words appear wins, except that a named stock turns picks/learned/result/accuracy questions into a stock
# answer and price words with a stock into a price-history answer.
INTENTS: list[tuple[str, tuple[str, ...]]] = [
    ("identity", (r"your name", r"who are you", r"what are you", r"tumhara naam", r"aapka naam", r"tera naam", r"naam kya", r"नाम")),
    ("founder", (r"founder", r"founded", r"owner", r"who (made|built|created|developed) you", r"your (creator|maker|developer)", r"kisne banaya", r"banaya kisne", r"malik", r"संस्थापक", r"मालिक")),
    ("help", (r"help", r"what can you", r"kya kar sakte", r"kya puch\w*", r"madad", r"मदद")),
    ("time", (r"what time", r"time (is it|now)", r"kitne baje", r"today'?s date", r"what date", r"which day", r"aaj ki date", r"date kya", r"समय")),
    ("price", (r"price\w*", r"history", r"historical", r"close[ds]?", r"closing", r"open(ed|ing)?", r"high", r"low", r"52", r"week", r"month\w*", r"year", r"days", r"rate", r"bhav", r"bhaav",
               r"kitne ka", r"kitna tha", r"chart", r"performance", r"return\w*", r"trend", r"भाव", r"कीमत", r"दाम")),
    ("status", (r"status", r"running", r"heartbeat", r"pipeline", r"nightly", r"chal raha", r"abhi kya", r"what are you doing", r"doing now", r"चल")),
    ("result", (r"result\w*", r"yesterday", r"how did", r"kaisa raha", r"outcome", r"nateeja", r"target hit", r"stop hit", r"परिणाम", r"रिजल्ट")),
    ("accuracy", (r"accura\w*", r"win rate", r"how good", r"correct", r"sahi", r"hit rate", r"profit rate", r"सही")),
    ("rules", (r"rules?", r"niyam", r"नियम")),
    ("learned", (r"learn\w*", r"memory", r"remember", r"seekh\w*", r"sikh\w*", r"yaad", r"brain", r"dimag", r"सीख", r"याद", r"दिमाग")),
    ("picks", (r"tomorrow", r"buy", r"picks?", r"kal", r"kya le", r"kya kharid\w*", r"kharid\w*", r"recommend\w*", r"which stocks?", r"stocks", r"next session", r"today", r"aaj", r"खरीद", r"कल", r"आज")),
    ("thanks", (r"thanks?", r"thank you", r"shukriya", r"dhanyavad", r"dhanyawad", r"धन्यवाद", r"शुक्रिया")),
    ("greet", (r"hello", r"hi", r"hey", r"namaste", r"namaskar", r"good (morning|afternoon|evening)", r"how are you", r"kaise ho", r"नमस्ते")),
]
_INTENT_RX = [(k, re.compile(r"(?<![a-z0-9])(?:" + "|".join(ws) + r")(?![a-z0-9])", re.I)) for k, ws in INTENTS]
STOP_WORDS = {"PRICE", "HISTORY", "CLOSE", "OPEN", "HIGH", "LOW", "WEEK", "MONTH", "YEAR", "DAYS", "RATE", "CHART", "TREND", "LAST", "THIS", "WAS", "ON", "OF", "IN", "AT", "TO",
              "DK", "HEY", "HELLO", "HI", "NAME", "YOUR", "WHO", "FOUNDER", "TIME", "DATE", "TODAY", "TOMORROW", "YESTERDAY", "THANKS", "THANK", "THE", "AND", "FOR", "BUY", "WHAT", "HOW", "KAL", "AAJ", "YOU", "ARE", "SELL", "STOCK", "ABOUT", "TELL", "SHOW", "WHY", "NOT", "HAS", "WAS", "CAN", "ALL", "ANY",
              "ONE", "TOP", "NEW", "NOW", "DAY", "KYA", "HAI", "LIFE", "BEST", "GOOD", "ME", "MY", "IS", "IT"}


def _pct(v, d=0) -> str:
    return "unknown" if v is None else f"{v * 100:.{d}f} percent"


def _rs(v) -> str:
    return "unknown" if v is None else f"{v:,.2f}".rstrip("0").rstrip(".")


def _say_date(d) -> str:
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return f"{d:%A} {d.day} {d:%B}" + ("" if d.year == timezone.localdate().year else f" {d.year}")


# Everyday names people say for a stock or index (only used when the target exists in the instrument table).
ALIASES: list[tuple[str, str]] = sorted([
    ("state bank", "SBIN"), ("sbi life", "SBILIFE"), ("sbi", "SBIN"), ("hdfc life", "HDFCLIFE"), ("hdfc bank", "HDFCBANK"), ("hdfc", "HDFCBANK"),
    ("airtel", "BHARTIARTL"), ("bharti", "BHARTIARTL"), ("l&t", "LT"), ("l and t", "LT"), ("l n t", "LT"), ("larsen", "LT"), ("hul", "HINDUNILVR"),
    ("hindustan unilever", "HINDUNILVR"), ("m&m", "M&M"), ("mahindra and mahindra", "M&M"), ("mahindra", "M&M"), ("infosys", "INFY"), ("kotak", "KOTAKBANK"),
    ("axis", "AXISBANK"), ("icici bank", "ICICIBANK"), ("icici", "ICICIBANK"), ("bajaj finance", "BAJFINANCE"), ("bajaj auto", "BAJAJ-AUTO"), ("maruti", "MARUTI"),
    ("tata steel", "TATASTEEL"), ("tata power", "TATAPOWER"), ("tata motors", "TMPV"), ("tata motors passenger", "TMPV"), ("tata motors commercial", "TMCV"),
    ("sun pharma", "SUNPHARMA"), ("asian paints", "ASIANPAINT"), ("ultratech", "ULTRACEMCO"), ("power grid", "POWERGRID"), ("coal india", "COALINDIA"),
    ("adani ports", "ADANIPORTS"), ("adani enterprises", "ADANIENT"), ("hcl", "HCLTECH"), ("tech mahindra", "TECHM"), ("nestle", "NESTLEIND"), ("hero", "HEROMOTOCO"),
    ("eicher", "EICHERMOT"), ("dr reddy", "DRREDDY"), ("doctor reddy", "DRREDDY"), ("divis", "DIVISLAB"), ("jsw steel", "JSWSTEEL"), ("indusind", "INDUSINDBK"),
    ("zomato", "ETERNAL"), ("eternal", "ETERNAL"), ("paytm", "PAYTM"), ("dmart", "DMART"), ("d mart", "DMART"), ("bank nifty", "NIFTYBANK"), ("nifty bank", "NIFTYBANK"),
    ("nifty it", "NIFTYIT"), ("nifty", "NIFTY50"), ("sensex", "SENSEX"), ("bharat electronics", "BEL"), ("hindustan aeronautics", "HAL"),
], key=lambda kv: -len(kv[0]))

# Words that are never a stock, so fuzzy matching must leave them alone.
COMMON = {w.upper() for w in """price prices history historical close closed closing open opened opening high low week weeks month months year years days day
    tomorrow yesterday today learned learn learning accurate accuracy memory rules rule status running result results performance return returns trend chart
    what which should tell about last this stock stocks share shares kitne kitna tha kaisa hai kya kharide kharidna please show give name founder time date
    thanks hello hey morning evening buy sell plan plans pick picks session sessions rate bhav from with into over since were your have been doing now good
    rupees percent change gain loss best worst top list compare versus between""".split()}


def _instruments(market: str) -> list[tuple[str, str]]:
    from apps.marketdata.models import Instrument

    return list(Instrument.objects.filter(market=market).values_list("symbol", "name"))


def _core(name: str) -> list[str]:
    core = re.sub(r"\b(limited|ltd|ltd\.|industries|the|corporation|corp|company|co|inc|plc)\b", " ", (name or "").lower())
    return re.sub(r"[^a-z0-9& ]", " ", core).split()


def find_symbol_ex(text: str, market: str) -> tuple[str | None, str]:
    """(symbol, how) for a stock named in the question. how = exact | alias | name | word | fuzzy | none.
    Tries, in order: the symbol itself (also spelled letter by letter, "B E L"), everyday aliases ("SBI", "Airtel"),
    the company name, a word of the name that belongs to one company only, then close spellings (speech mishearing)."""
    import difflib

    up = text.upper()
    tokens = re.findall(r"[A-Z0-9&-]+", up)
    joined, run = [], ""
    for t in tokens + [""]:
        if len(t) == 1:
            run += t
        else:
            if len(run) >= 2:
                joined.append(run)
            run = ""
    candidates = [t for t in tokens + joined if len(t) >= 2 and t not in STOP_WORDS and t not in COMMON]
    insts = _instruments(market)
    symbols = {s for s, _ in insts}
    for t in candidates:
        if t in symbols:
            return t, "exact"
    low = " " + re.sub(r"[^a-z0-9& ]", " ", text.lower().replace("&", " & ")).replace(" & ", "&") + " "
    low = re.sub(r"\s+", " ", low)
    for alias, sym in ALIASES:
        if f" {alias} " in low and sym in symbols:
            return sym, "alias"
    best = None
    words: dict[str, set[str]] = {}
    for sym, name in insts:
        core = _core(name)
        phrase = " ".join(core)
        if core and len(phrase) >= 4 and f" {phrase} " in low and (not best or len(phrase) > len(best[1])):
            best = (sym, phrase)
        for w in core:
            if len(w) >= 5:
                words.setdefault(w, set()).add(sym)
    if best:
        return best[0], "name"
    qwords = [w for w in low.split() if len(w) >= 5 and w.upper() not in COMMON]
    for w in qwords:
        if len(words.get(w, ())) == 1:
            return next(iter(words[w])), "word"
    # mishearing: close spelling of a symbol or of a distinctive name word
    for t in candidates:
        if len(t) >= 4:
            m = difflib.get_close_matches(t, symbols, n=1, cutoff=0.86)
            if m:
                return m[0], "fuzzy"
    uniq = [w for w, ss in words.items() if len(ss) == 1]
    for w in qwords:
        m = difflib.get_close_matches(w, uniq, n=1, cutoff=0.84)
        if m:
            return next(iter(words[m[0]])), "fuzzy"
    return None, "none"


def find_symbol(text: str, market: str) -> str | None:
    return find_symbol_ex(text, market)[0]


def intent_of(text: str) -> str:
    for key, rx in _INTENT_RX:
        if rx.search(text):
            return key
    return "unknown"


def _latest_plan(market: str):
    from apps.quant.models import PlanLesson

    s = PlanLesson.objects.filter(market=market).order_by("-session").values_list("session", flat=True).first()
    return s, (list(PlanLesson.objects.filter(market=market, session=s).order_by("-prob_up", "symbol")) if s else [])


def answer_picks(market: str) -> dict:
    session, plans = _latest_plan(market)
    if not plans:
        from apps.quant.models import SessionForecast

        nxt = SessionForecast.objects.filter(market=market).order_by("-next_session").values_list("next_session", flat=True).first()
        if not nxt:
            return {"answer": "I have no plan and no forecast stored yet. Run the nightly pipeline first.", "rows": []}
        fs = list(SessionForecast.objects.filter(market=market, next_session=nxt, call="BUY").order_by("-prob_up")[:5])
        return {"answer": f"There is no plan yet for {_say_date(nxt)}, but the forecast has {len(fs)} buy calls. Top: "
                          + ", ".join(f"{f.symbol} at {_pct(f.prob_up)} chance up" for f in fs) + ".",
                "rows": [{"symbol": f.symbol, "call": f.call, "probUp": f.prob_up, "entry": f.entry, "stop": f.stop, "target": f.target} for f in fs]}
    buys = [p for p in plans if p.call == "BUY"]
    top = buys[:5]
    changed = sum(1 for p in plans if p.adjustments and not str(p.adjustments[0]).startswith("Model levels kept"))
    today = timezone.localdate()
    when = "today" if session == today else "tomorrow" if (session - today).days == 1 else None
    if session < today:
        lines = [f"I have not made a plan for the coming session yet. The latest plan I have is for {_say_date(session)}: {len(plans)} plans, {len(buys)} of them buy calls."]
    else:
        lines = [f"For {when + ', ' if when else ''}{_say_date(session)}, I have {len(plans)} plans, {len(buys)} of them buy calls."]
    if top:
        lines.append("The top ones by chance of going up are " + "; ".join(
            f"{p.symbol}, {_pct(p.prob_up)} chance up, buy near {_rupee(p.entry)}, stop {_rupee(p.stop)}, target {_rupee(p.target)}" for p in top) + ".")
    lines.append(f"My memory changed {changed} of them." if changed else "My memory has not changed any of them yet, because its rules are still waiting for enough history.")
    lines.append("Remember, my measured record is close to a coin flip, so treat these as candidates, not certainties.")
    return {"answer": " ".join(lines), "region": "frontal",
            "rows": [{"symbol": p.symbol, "call": p.call, "tier": p.tier, "probUp": p.prob_up, "entry": p.entry, "stop": p.stop, "target": p.target, "status": p.status or "PENDING"} for p in top]}


def answer_stock(market: str, sym: str) -> dict:
    from apps.quant import learning as L
    from apps.quant.models import PlanLesson, SessionForecast

    lines = []
    rows = []
    f = SessionForecast.objects.filter(market=market, symbol=sym).order_by("-next_session", "-created_at").first()
    if f:
        lines.append(f"{sym}: for {_say_date(f.next_session)} the forecast says {f.call}, {_pct(f.prob_up)} chance of closing up, "
                     f"{f.tier.lower()} tier. The plan is to buy near {_rupee(f.entry)}, with a stop at {_rupee(f.stop)} and a target of {_rupee(f.target)}.")
        if f.eval_sessions:
            lines.append(f"On this stock the model's past direction calls were right {_pct(f.eval_hit_rate)} of {f.eval_sessions} test sessions.")
        if f.resolved_at:
            lines.append(f"That session is done: it closed {f.actual_return:+.2%}, so the call was {'right' if f.correct else 'wrong'}.")
        rows.append({"symbol": sym, "call": f.call, "tier": f.tier, "probUp": f.prob_up, "entry": f.entry, "stop": f.stop, "target": f.target, "session": f.next_session.isoformat()})
    else:
        lines.append(f"I have no forecast stored for {sym}.")
    g = L.memory(market)["byStock"].get(sym)
    if g and g["plans"]:
        lines.append(f"In my memory {sym} has {g['plans']} plans, {g['filled']} bought, {g['wins']} made money"
                     + (f", average net {g['avgNet']:+.2%}" if g["avgNet"] is not None else "") + ".")
        need = L.MIN_STOCK_N - g["filled"]
        lines.append(f"I need {need} more bought plans before I can judge this stock on its own." if need > 0 else "That is enough history for me to judge it.")
    else:
        lines.append(f"My memory has no verified plan for {sym} yet.")
    last = PlanLesson.objects.filter(market=market, symbol=sym, verified_at__isnull=False).order_by("-session").first()
    if last:
        lines.append(f"Last checked plan, {_say_date(last.session)}: {(last.status or '').replace('_', ' ').lower()}"
                     + (f", net {last.net_return:+.2%}" if last.net_return is not None else "") + ".")
    return {"answer": " ".join(lines), "rows": rows, "symbol": sym, "region": "frontal"}


def answer_learned(market: str) -> dict:
    from . import heartbeat as HB

    st = HB.learning_state(market)
    rd, m, th = st["readiness"], st["memory"], st["thresholds"]
    lines = [f"My memory holds {m['verified']} checked plans from {m['sessions']} trading days.",
             f"I am {_pct(rd['overall'])} ready: I need {th['minGlobalN']} bought plans over {th['minSessions']} days before my rules may change a plan, and I am waiting on {rd['binding']}."]
    lines += st["lessons"][:3]
    lines.append("Readiness is how much history I hold, not how accurate I am.")
    return {"answer": " ".join(lines), "region": "parietal"}


def answer_rules(market: str) -> dict:
    from . import heartbeat as HB

    st = HB.learning_state(market)
    parts = []
    for r in st["rules"]:
        state = ("would act today" if r["wouldAct"] else "ready, nothing to change") if r["ready"] else ("would act once ready" if r["wouldAct"] else "not ready yet")
        parts.append(f"{r['label']}: {round(r['readiness'] * 100)} percent ready, {state}")
    return {"answer": "My five rules. " + ". ".join(parts) + ".", "region": "temporal"}


def answer_accuracy(market: str) -> dict:
    from apps.quant import forecast as F
    from apps.quant import learning as L

    s = F.summary(market)
    lines = []
    if s.get("resolved"):
        lo, hi = s["hitRateCI"]
        lines.append(f"Measured on {s['resolved']} scored forecasts, my direction was right {_pct(s['hitRate'], 1)}, with a 95 percent interval of {_pct(lo)} to {_pct(hi)}."
                     f" Always guessing the commoner direction would have scored {_pct(s['baseRate'], 1)}.")
    else:
        lines.append("No forecast has been scored yet.")
    o = L.memory(market)["overall"]
    if o["filled"]:
        lines.append(f"Of my {o['filled']} bought plans, {o['wins']} made money, {_pct(o['winRate'])}, average net {o['avgNet']:+.2%} after costs.")
    lines.append("So my honest record today is close to a coin flip. I will not claim more than this.")
    return {"answer": " ".join(lines), "region": "occipital"}


def answer_result(market: str) -> dict:
    from apps.quant.models import PlanLesson

    s = PlanLesson.objects.filter(market=market, verified_at__isnull=False).order_by("-session").values_list("session", flat=True).first()
    if not s:
        return {"answer": "No plan has been checked against the market yet.", "rows": []}
    ls = list(PlanLesson.objects.filter(market=market, session=s, verified_at__isnull=False))
    cnt = {k: sum(1 for l in ls if l.status == k) for k in ("TARGET", "STOP", "OPEN", "NOT_FILLED")}
    filled = [l for l in ls if l.net_return is not None and l.status != "NOT_FILLED"]
    filled.sort(key=lambda l: l.net_return, reverse=True)
    lines = [f"On {_say_date(s)} I checked {len(ls)} plans: {cnt['TARGET']} hit target, {cnt['STOP']} hit stop, {cnt['OPEN']} closed at the end of day, {cnt['NOT_FILLED']} {'was' if cnt['NOT_FILLED'] == 1 else 'were'} never bought."]
    if filled:
        net = sum(l.net_return for l in filled) / len(filled)
        lines.append(f"Average net on bought plans {net:+.2%}. Best {filled[0].symbol} {filled[0].net_return:+.2%}, worst {filled[-1].symbol} {filled[-1].net_return:+.2%}.")
    return {"answer": " ".join(lines), "region": "cerebellum",
            "rows": [{"symbol": l.symbol, "status": l.status, "net": l.net_return, "entry": l.entry, "stop": l.stop, "target": l.target} for l in filled[:5] + filled[-3:][::-1] if filled] }


def answer_status() -> dict:
    from . import heartbeat as HB

    st = HB.status()
    state = st["state"]
    if state == "RUNNING" and st.get("current"):
        steps = st["steps"]
        done = sum(1 for s in steps if s["status"] in ("OK", "FAILED", "SKIPPED"))
        text = f"I am running the nightly pipeline right now: step {done + 1} of {len(steps)}, {st['current']['name']}, for {int(st['current']['elapsed'] or 0) // 60} minutes."
    elif state == "NEVER":
        text = "The nightly pipeline has never run on this machine."
    else:
        run = st.get("run") or {}
        ok = sum(1 for s in st["steps"] if s["status"] == "OK")
        failed = [s["label"] if "label" in s else s["key"] for s in st["steps"] if s["status"] == "FAILED"]
        text = f"I am resting. The last nightly run {('finished' if state == 'DONE' else state.lower())}" + (f" on {_say_date(run['date'])}" if run.get("date") else "") + f", {ok} steps OK"
        text += (f", failed: {', '.join(failed)}." if failed else ", nothing failed.")
    task = next((t for t in st.get("tasks", []) if t and t.get("nextRun")), None)
    if task:
        text += f" Next scheduled run: {task['nextRun']}."
    return {"answer": text, "region": "temporal"}


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _asked_date(text: str) -> date | None:
    """'1 December', 'dec 1', '1 dec 2025', '2026-12-01', '01/12/2026' (day first, as in India)."""
    t = text.lower()
    today = timezone.localdate()
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.search(r"(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})", t)
    if m:
        y = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        return date(y, int(m[2]), int(m[1]))
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:\s*,?\s*(\d{4}))?", t) \
        or re.search(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s*,?\s*(\d{4}))?", t)
    if m:
        a, b, y = m[1], m[2], m[3]
        day, mon = (int(a), MONTHS[b]) if a.isdigit() else (int(b), MONTHS[a])
        yr = int(y) if y else today.year
        d = date(yr, mon, day)
        return d if y or d <= today else date(yr - 1, mon, day)
    if re.search(r"(?<![a-z])(yesterday)(?![a-z])", t):
        return today - timedelta(days=1)
    return None


def _asked_span(text: str) -> int | None:
    t = text.lower()
    if re.search(r"52[\s-]*(week|wk|hafte)", t):
        return 252
    m = re.search(r"(?:last|past|pichhle|pichle)?\s*(\d{1,3})\s*(day|days|din|session|sessions|week|weeks|month|months|year|years)", t)
    if m:
        n, unit = int(m[1]), m[2]
        return n * (5 if unit.startswith("week") else 21 if unit.startswith("month") else 252 if unit.startswith("year") else 1)
    if re.search(r"52|year|saal|साल", t):
        return 252
    if re.search(r"six month|6 month|half year", t):
        return 126
    if re.search(r"quarter|three month|3 month", t):
        return 63
    if re.search(r"month|mahin", t):
        return 21
    if re.search(r"week|hafte|hafta", t):
        return 5
    return None


def _rupee(v) -> str:
    return "unknown" if v is None else "₹" + _rs(v)


def answer_price(market: str, sym: str, text: str) -> dict:
    """Stored daily bars only. Quotes for a single day are the prices actually traded; comparisons across days use the
    series with manual corporate-action factors applied (demergers the vendor missed), skip vendor placeholder bars,
    and say so when a jump of more than 20% has no recorded corporate action."""
    from apps.marketdata.adjustments import adjust_rows, is_phantom_bar
    from apps.marketdata.models import CorporateAction, DailyBar, Instrument

    inst = Instrument.objects.filter(symbol=sym, market=market).first()
    if not inst:
        return {"answer": f"I do not know the stock {sym}.", "rows": [], "symbol": sym}
    raw = [r for r in DailyBar.objects.filter(instrument=inst).order_by("date").values_list("date", "open", "high", "low", "close", "volume")
           if not is_phantom_bar(inst.kind, r[1], r[2], r[3], r[4], r[5])]
    if not raw:
        return {"answer": f"I have no price history stored for {sym}.", "rows": [], "symbol": sym}
    adj, info = adjust_rows(raw, inst, manual=True)
    rowf = lambda r: {"date": r[0].isoformat(), "open": round(r[1], 2), "high": round(r[2], 2), "low": round(r[3], 2), "close": round(r[4], 2), "volume": r[5]}
    last = raw[-1]
    today = timezone.localdate()
    stale = (today - last[0]).days > 4
    tail = f" My data for {sym} stops at {_say_date(last[0])}." if stale else ""
    name = (inst.name or sym).rstrip(". ")
    unit = (lambda v: "unknown" if v is None else _rs(v) + " pts") if inst.kind == "INDEX" else _rupee
    who = f"{sym}" if (name or "").upper().startswith(sym) else f"{sym}, {name}"

    def notes(lo_i: int, hi_i: int) -> str:
        out = []
        acts = CorporateAction.objects.filter(instrument=inst, ex_date__gt=raw[lo_i][0], ex_date__lte=raw[hi_i][0]).exclude(type="DIVIDEND")
        for a_ in acts:
            out.append(f"There was a {a_.get_type_display().lower()} {a_.ratio} on {_say_date(a_.ex_date)}; the comparison accounts for it.")
        known = {a_.ex_date for a_ in acts}
        for k in range(max(lo_i, 1), hi_i + 1):
            ch = adj[k][4] / adj[k - 1][4] - 1
            if abs(ch) > 0.2 and adj[k][0] not in known:
                out.append(f"Careful: the close moved {ch:+.0%} on {_say_date(adj[k][0])} with no corporate action recorded, so that bar may be a data error.")
                break
        return (" " + " ".join(out)) if out else ""

    want = _asked_date(text)
    if want:
        idx = max((i for i, r in enumerate(raw) if r[0] <= want), default=None)
        if idx is None:
            return {"answer": f"My history for {sym} starts on {_say_date(raw[0][0])}, so I have nothing for {_say_date(want)}.", "rows": [], "symbol": sym}
        r = raw[idx]
        if want > last[0] and want <= today:
            lead = f"I do not have {_say_date(want)} yet. The latest session I have is {_say_date(r[0])}: "
        elif r[0] != want:
            lead = f"There was no trading on {_say_date(want)}. The session before, {_say_date(r[0])}: "
        else:
            lead = f"On {_say_date(r[0])}, "
        chg = f", {adj[idx][4] / adj[idx - 1][4] - 1:+.2%} on the day" if idx > 0 else ""
        return {"answer": f"{who}. {lead}it opened at {unit(r[1])}, went as high as {unit(r[2])} and as low as {unit(r[3])}, and closed at {unit(r[4])}{chg}."
                          + (notes(idx - 1, idx) if idx > 0 else ""),
                "rows": [rowf(x) for x in raw[max(0, idx - 4): idx + 1][::-1]], "symbol": sym, "kind": "bars"}
    span = _asked_span(text)
    n = len(raw) - 1
    if span:
        lo_i = max(0, n - span)
        win = range(lo_i, n + 1)
        hi_k = max(win, key=lambda k: adj[k][2])
        lo_k = min(win, key=lambda k: adj[k][3])
        return {"answer": f"{who}, over the last {n - lo_i} sessions: from {unit(adj[lo_i][4])} on {_say_date(raw[lo_i][0])} to {unit(last[4])} on {_say_date(last[0])}, "
                          f"that is {adj[n][4] / adj[lo_i][4] - 1:+.2%}. The highest point was {unit(adj[hi_k][2])} on {_say_date(raw[hi_k][0])}, "
                          f"and the lowest {unit(adj[lo_k][3])} on {_say_date(raw[lo_k][0])}." + notes(lo_i, n) + tail,
                "rows": [rowf(raw[k]) for k in range(n, max(lo_i, n - 10), -1)], "symbol": sym, "kind": "bars"}
    lo_i = max(0, n - 252)
    hi_k = max(range(lo_i, n + 1), key=lambda k: adj[k][2])
    lo_k = min(range(lo_i, n + 1), key=lambda k: adj[k][3])
    ch = lambda d: f"{adj[n][4] / adj[n - d][4] - 1:+.2%}" if n >= d else "unknown"
    return {"answer": f"{who} last closed at {unit(last[4])} on {_say_date(last[0])}. That is {ch(1)} on the day, {ch(5)} over a week, and {ch(21)} over a month. "
                      f"Its 52-week high is {unit(adj[hi_k][2])}, on {_say_date(raw[hi_k][0])}, and its low is {unit(adj[lo_k][3])}, on {_say_date(raw[lo_k][0])}."
                      + notes(lo_i, n) + tail,
            "rows": [rowf(raw[k]) for k in range(n, max(-1, n - 10), -1)], "symbol": sym, "kind": "bars"}


def _greeting() -> str:
    h = timezone.localtime().hour
    return "Good morning" if h < 12 else "Good afternoon" if h < 17 else "Good evening"


def answer_identity() -> dict:
    return {"answer": "My name is TrdoMode. I am the brain of this trading research system: I read your stored market data, the nightly forecasts, "
                      "and the plans I check against the market every day, and I answer only from that data."}


def answer_founder() -> dict:
    from django.conf import settings

    who = getattr(settings, "TRDOMODE_FOUNDER", "") or ""
    if who:
        return {"answer": f"TrdoMode was founded by {who}."}
    return {"answer": "My founder's name has not been stored in my settings yet, so I will not guess. The Super Admin can set TRDOMODE_FOUNDER in the backend .env file."}


def answer_time() -> dict:
    now = timezone.localtime()
    return {"answer": f"It is {now:%I:%M %p} on {_say_date(now.date())}.".replace(" 0", " ", 1)}


HELP = ("You can ask me: what to buy tomorrow; the price history of a stock, for example Reliance price last month, or TCS close on 1 December; tell me about a stock, for example Reliance or BEL; what have you learned; "
        "how accurate are you; how did yesterday go; what are your rules; or what are you doing now.")


NEEDS_STOCK = ("price", "stock")


def _score(q: str, market: str) -> tuple[int, str, str | None, str]:
    """How well a heard version of the question can be answered: a known intent and, where one is needed, a stock."""
    intent = intent_of(q)
    sym, how = (None, "none") if intent in ("status", "rules", "help", "identity", "founder", "time", "thanks") else find_symbol_ex(q, market)
    score = (2 if intent != "unknown" else 0) + (2 if sym and how != "fuzzy" else 1 if sym else 0) - (1 if intent == "price" and not sym else 0)
    return score, intent, sym, how


def _speech(text: str) -> str:
    t = re.sub(r"([+-])(\d+(?:\.\d+)?)%", lambda m: ("up " if m[1] == "+" else "down ") + m[2] + " percent", text)
    t = re.sub(r"₹\s?(\d{1,3}(?:,\d{2,3})*(?:\.\d+)?)", r"\1 rupees", t)
    t = re.sub(r"(\d) pts\b", r"\1 points", t)
    t = t.replace("%", " percent").replace("TrdoMode", "Trado Mode").replace("P(up)", "chance of going up")
    t = re.sub(r"\b(\d+) percent chance\b", r"\1 percent chance", t)
    return t


OPENERS = {"price": ("Sure.", "Here it is.", "Okay."), "stock": ("Sure.", "Let me tell you.", "Okay."), "picks": ("Okay.", "Here's my plan.", "Sure."),
           "learned": ("Here's what I've learned.",), "accuracy": ("Honestly,",), "result": ("Here's how it went.",), "rules": ("",), "status": ("",)}


def ask(question: str, market: str = "IN", alternatives: list[str] | None = None) -> dict:
    heard = [x.strip() for x in [question, *(alternatives or [])] if x and x.strip()]
    if not heard:
        return {"answer": "I did not hear a question. " + HELP, "intent": "empty", "rows": [], "speak": _speech("I did not hear a question. " + HELP), "at": timezone.now().isoformat()}
    # speech gives several guesses; answer the one that makes the most sense (the first wins ties)
    scored = [(_score(h, market), k, h) for k, h in enumerate(heard[:4])]
    (score, intent, sym, how), _, q = max(scored, key=lambda x: (x[0][0], -x[1]))
    if sym and (intent == "price" or (_asked_date(q) and intent in ("unknown", "result", "greet"))):
        out, intent = answer_price(market, sym, q), "price"
    elif sym and intent in ("unknown", "picks", "learned", "result", "accuracy", "greet"):
        out, intent = answer_stock(market, sym), "stock"
    elif intent == "price":
        out = {"answer": "Which stock? Say its name or symbol, for example: Reliance price last month."}
    elif intent == "picks":
        out = answer_picks(market)
    elif intent == "learned":
        out = answer_learned(market)
    elif intent == "rules":
        out = answer_rules(market)
    elif intent == "accuracy":
        out = answer_accuracy(market)
    elif intent == "result":
        out = answer_result(market)
    elif intent == "status":
        out = answer_status()
    elif intent == "identity":
        out = answer_identity()
    elif intent == "founder":
        out = answer_founder()
    elif intent == "time":
        out = answer_time()
    elif intent == "greet":
        out = {"answer": f"{_greeting()}! Welcome to TrdoMode. I am listening. Ask me about tomorrow's picks, any stock's price history, or what I have learned."}
    elif intent == "thanks":
        out = {"answer": "You are welcome. Say Hey DK whenever you need me."}
    elif intent == "help":
        out = {"answer": HELP}
    else:
        out = {"answer": f"Sorry, I didn't catch that. I heard \"{q}\". " + HELP}
    res = {"question": q, "heard": heard, "intent": intent, "rows": [], **out, "at": timezone.now().isoformat()}
    if sym and how == "fuzzy" and intent in NEEDS_STOCK:
        res["answer"] = f"I think you mean {sym}. " + res["answer"]
    import random

    opener = random.choice(OPENERS.get(intent, ("",)))
    res["speak"] = _speech(((opener + " ") if opener else "") + res["answer"])
    return res

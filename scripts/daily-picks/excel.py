"""Build the daily picks Excel workbook (one sheet per system) from picks.json.

Usage: python excel.py <picks.json> <out.xlsx | out-dir> [<history.json | history-dir>]

Range-first: the calibrated 80% price ranges are the product and drive the ranking; direction
accuracy is shown last, as a diagnostic that is expected to sit near the base rate. Every accuracy
figure in the workbook is read from picks.json or from the two measurement files the AI monitor
writes (basket-scores.json, aimonitor-summary.json). Nothing is hard-coded; a measurement that does
not exist yet is printed as "not yet measured".
"""
import json
import statistics
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parents[2]
BASKET_PATH = ROOT / "reports" / "daily-picks" / "history" / "basket-scores.json"
AIMON_PATH = ROOT / "reports" / "daily-picks" / "work" / "aimonitor-summary.json"
NOT_MEASURED = "not yet measured"
MIN_COVERAGE = 0.70  # ensemble walk-forward coverage a stock needs before it can be a Top Pick
MAX_PICKS = 15
MEASURED_H = "5"  # horizon (sessions) of the live-measured direction figures shown on the Summary sheet

src, out = sys.argv[1], sys.argv[2]
hist_path = sys.argv[3] if len(sys.argv) > 3 else None
d = json.load(open(src, encoding="utf-8"))
if not out.lower().endswith(".xlsx"):  # a folder: name the file after the session date
    out = f"{out.rstrip('/')}/TrdoMode-Daily-Picks-{d['asOf']}.xlsx"
if hist_path and not hist_path.lower().endswith(".json"):
    hist_path = f"{hist_path.rstrip('/')}/picks-{d['asOf']}.json"
rows = d["rows"]
H = d["horizon"]
R = d["rules"]
FDR_Q = R.get("FDR_Q")
SHRINK_K = R.get("SHRINK_K")
MODELS = [("ensemble", "Ensemble"), ("knn", "k-NN"), ("ridge", "Ridge"), ("logistic", "Logistic"), ("regime", "Regime"), ("monte-carlo", "Monte Carlo")]
BASE = ("base-rate", "Base rate")
ALL_MODELS = MODELS + [BASE]


def load_optional(path):
    """A measurement file another process writes; absent until it has been measured."""
    try:
        return json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return None


basket = load_optional(BASKET_PATH)
aimon = load_optional(AIMON_PATH)


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def fpct(v, dp=0):
    return NOT_MEASURED if v is None else f"{v:.{dp}%}"


def fnum(v, dp=2):
    return NOT_MEASURED if v is None else f"{v:,.{dp}f}"


HEAD_FILL = PatternFill("solid", fgColor="1F3A5F")
HEAD_FONT = Font(bold=True, color="FFFFFF")
GREEN = PatternFill("solid", fgColor="DDF1E4")
RED = PatternFill("solid", fgColor="F9E0E0")
AMBER = PatternFill("solid", fgColor="FBF0D9")
BOLD = Font(bold=True)
NOTE_FONT = Font(italic=True, color="555555")
PCT, PCT1, NUM, INT, DEC1 = "0%", "0.0%", "#,##0.00", "#,##0", "0.0"


# ---------------------------------------------------------------- range quality and consensus
def range_quality(r, m="ensemble"):
    """(band width, walk-forward coverage, covOk) of model m on this stock; tolerant of older picks.json files."""
    x = r["models"].get(m) or {}
    q = x.get("rangeQuality") or {}
    bw = q.get("bandWidth")
    if bw is None and x.get("p90") is not None and x.get("p10") is not None:
        bw = x["p90"] - x["p10"]
    cov = q.get("coverage", x.get("coverage"))
    cov_ok = q.get("covOk")
    if cov_ok is None:
        cov_ok = 0 if cov is None else (1 if abs(cov - 0.8) <= 0.05 else 0.5 if cov >= MIN_COVERAGE else 0)
    return bw, cov, cov_ok


_widths = [bw for r in rows for bw in [range_quality(r)[0]] if bw]
UNIVERSE_MEDIAN_WIDTH = statistics.median(_widths) if _widths else None


def consensus(r):
    ms = r["models"]
    up = [m for m, _ in MODELS if m in ms and ms[m]["dir"] == "UP"]
    trusted_up = [m for m in up if ms[m].get("trusted")]
    trusted_down = [m for m, _ in MODELS if m in ms and ms[m]["dir"] == "DOWN" and ms[m].get("trusted")]
    raw_up = [m for m in up if ms[m].get("trustedRaw", ms[m].get("trusted"))]
    # expected number of the 6 models that would clear the OLD per-stock rule here by luck alone
    luck_p = sum((ms[m].get("luckP") or 0) for m, _ in MODELS if m in ms)
    bw, cov, cov_ok = range_quality(r)
    # Range score: 0–2. Full marks for a well-calibrated (coverage ≈ 80%) band half as wide as the universe median;
    # a band wider than the median, or one whose coverage missed, scores less. Nothing for coverage under 70%.
    range_score = cov_ok * min(2, UNIVERSE_MEDIAN_WIDTH / bw) if bw and UNIVERSE_MEDIAN_WIDTH else 0
    setup = (r.get("setup") or {}).get("action")
    trend = (r.get("setup") or {}).get("trend")
    sim = r.get("sim") or {}
    score = 4 * range_score + 2 * len(trusted_up) - 2 * len(trusted_down) + (2 if setup == "BUY" else 0) + (1 if (sim.get("positiveFreq") or 0) >= 0.6 else 0)
    label = "AVOID" if setup == "WAIT" and trend == "DOWN" else setup or "-"
    return {"up": len(up), "trustedUp": len(trusted_up), "trustedDown": len(trusted_down), "trustedRawUp": len(raw_up), "luckP": luck_p,
            "bandWidth": bw, "coverage": cov, "covOk": cov_ok, "rangeScore": range_score,
            "setup": label, "score": round(score, 2), "trustedNames": ", ".join(n for m, n in MODELS if m in trusted_up)}


for r in rows:
    r["c"] = consensus(r)

# ---------------------------------------------------------------- market gate
market = d.get("market")
if market:
    gate_open = bool(market.get("gateOpen"))
    reasons = []
    if not market.get("benchAboveSma200"):
        reasons.append(f"NIFTY {fnum(market.get('benchClose'))} below its 200-day average {fnum(market.get('benchSma200'))}")
    if market.get("breadth") is None or market["breadth"] < 0.40:
        reasons.append(f"breadth {fpct(market.get('breadth'))} of stocks above their 50-day average (need ≥40%)")
    gate_reason = "; ".join(reasons)
    gate_text = (f"{'OPEN' if gate_open else 'CLOSED'} — NIFTY {fnum(market.get('benchClose'))} vs 200-day average {fnum(market.get('benchSma200'))} "
                 f"({'above' if market.get('benchAboveSma200') else 'below'}); breadth {fpct(market.get('breadth'))} of {market.get('breadthStocks', '?')} stocks above their 50-day average (need ≥40%). "
                 f"Rule: {market.get('rule', 'no BUY when NIFTY < SMA200 or breadth < 40%')}.")
else:
    gate_open, gate_reason, gate_text = True, "", f"{NOT_MEASURED} (picks.json has no market block; gate not applied)"

# ---------------------------------------------------------------- setup rule record, aggregated across stocks
_recs = [((r.get("setup") or {}).get("record") or {}) for r in rows]
_recs = [x for x in _recs if x.get("winRate") is not None]
SETUP_AGG = {
    "stocks": len(_recs), "trades": sum(x.get("trades") or 0 for x in _recs),
    "winRate": mean([x.get("winRate") for x in _recs]), "baseWinRate": mean([x.get("baseWinRate") for x in _recs]),
    "avgReturn": mean([x.get("avgReturn") for x in _recs]), "baseAvgReturn": mean([x.get("baseAvgReturn") for x in _recs]),
}
SETUP_TEXT = (f"walk-forward on {SETUP_AGG['stocks']} stocks ({SETUP_AGG['trades']:,} past signals): mean win rate {fpct(SETUP_AGG['winRate'])} vs {fpct(SETUP_AGG['baseWinRate'])} on random days; "
              f"{SETUP_AGG['avgReturn']:+.2%} vs {SETUP_AGG['baseAvgReturn']:+.2%} per trade after costs") if _recs else NOT_MEASURED

# ---------------------------------------------------------------- measured figures (AI monitor), if present
def measured(m, h=MEASURED_H):
    """Live-measured record of model m at horizon h from aimonitor-summary.json, or None."""
    return ((aimon or {}).get("byModelHorizon") or {}).get(m, {}).get(str(h)) if aimon else None


def measured_direction_text(m):
    x = measured(m)
    if not x or x.get("directionRight") is None:
        return NOT_MEASURED
    return f"{x['directionRight']:.1%} ({MEASURED_H} sessions, n={x.get('n', '?')})"


def measured_inside_text(m, h=MEASURED_H):
    x = measured(m, h)
    if not x or x.get("insideRange") is None:
        return NOT_MEASURED
    return f"{x['insideRange']:.0%} (n={x.get('n', '?')})"


wb = Workbook()


def sheet(title, headers, data, formats=None, widths=None, note=None, fills=None):
    ws = wb.create_sheet(title)
    start = 1
    if note:
        ws.cell(row=1, column=1, value=note).font = NOTE_FONT
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(6, len(headers)))
        ws.row_dimensions[1].height = 44
        ws.cell(row=1, column=1).alignment = Alignment(wrap_text=True, vertical="top")
        start = 3
    for j, h in enumerate(headers, 1):
        c = ws.cell(row=start, column=j, value=h)
        c.fill, c.font = HEAD_FILL, HEAD_FONT
        c.alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[start].height = 30
    for i, row in enumerate(data, start + 1):
        for j, v in enumerate(row, 1):
            c = ws.cell(row=i, column=j, value=v)
            if formats and j - 1 < len(formats) and formats[j - 1] and isinstance(v, (int, float)):
                c.number_format = formats[j - 1]
        if fills:
            f = fills(i - start - 1)
            if f:
                for j in range(1, len(headers) + 1):
                    ws.cell(row=i, column=j).fill = f
    for j in range(1, len(headers) + 1):
        ws.column_dimensions[get_column_letter(j)].width = (widths[j - 1] if widths and j - 1 < len(widths) else 12)
    ws.freeze_panes = ws.cell(row=start + 1, column=2)
    if data:
        ws.auto_filter.ref = f"A{start}:{get_column_letter(len(headers))}{start + len(data)}"
    return ws, start


def table(ws, r, headers, data, formats=None):
    """Write a styled header row and data rows at row r; return the next free row."""
    for j, h in enumerate(headers, 1):
        c = ws.cell(row=r, column=j, value=h)
        c.font, c.fill = HEAD_FONT, HEAD_FILL
        c.alignment = Alignment(wrap_text=True, vertical="center")
    for row in data:
        r += 1
        for j, v in enumerate(row, 1):
            c = ws.cell(row=r, column=j, value=v if v is not None else NOT_MEASURED)
            if formats and j - 1 < len(formats) and formats[j - 1] and isinstance(v, (int, float)):
                c.number_format = formats[j - 1]
    return r + 1


def color_dir(ws, col, first, last):
    rng = f"{col}{first}:{col}{last}"
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=['"UP"'], fill=GREEN))
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=['"BUY"'], fill=GREEN))
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=['"DOWN"'], fill=RED))
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=['"AVOID"'], fill=RED))
    ws.conditional_formatting.add(rng, CellIsRule(operator="equal", formula=['"WAIT"'], fill=AMBER))


def base(r):
    return [r["symbol"], r["name"], r["sector"], r["group"], r["close"], r["change"]]


BASE_H = ["Symbol", "Name", "Sector", "Group", "Close", "Day change"]
BASE_F = [None, None, None, None, NUM, PCT1]
BASE_W = [14, 30, 22, 11, 11, 10]

# ---------------------------------------------------------------- Top Picks (range-first) and Avoid
candidates = [r for r in rows if r["c"]["setup"] == "BUY" and gate_open and (r["c"]["coverage"] or 0) >= MIN_COVERAGE]
candidates.sort(key=lambda r: (r["c"]["score"], r["c"]["coverage"] or 0), reverse=True)
picks = candidates[:MAX_PICKS]
avoid = [r for r in rows if r["c"]["setup"] == "AVOID" and r["c"]["up"] <= 2]
avoid.sort(key=lambda r: (r["c"]["score"], r["c"]["coverage"] or 0), reverse=True)


def price_range(r, m="ensemble", h=None):
    x = r["models"].get(m) or {}
    if h is not None:
        x = (x.get("horizons") or {}).get(str(h)) or {}
    if x.get("p10") is None or x.get("p90") is None:
        return None
    return f"{r['close'] * (1 + x['p10']):,.2f} – {r['close'] * (1 + x['p90']):,.2f}"


def pick_row(r):
    s = r.get("setup") or {}
    rec = s.get("record") or {}
    e = r["models"].get("ensemble") or {}
    c = r["c"]
    stop = s.get("stopLoss")
    return [r["symbol"], r["name"], r["sector"], r["close"], price_range(r), c["bandWidth"], c["coverage"],
            stop, ((r["close"] - stop) / r["close"]) if stop and r["close"] else None, s.get("qty"), s.get("target"),
            rec.get("winRate"), rec.get("avgReturn"), c["score"],
            c["up"], c["trustedUp"], c["luckP"], e.get("probUp")]


PICK_H = ["Symbol", "Name", "Sector", "Close", f"Expected close range 80% ({H}D, ensemble)", "Band width %", "Range coverage (walk-forward)",
          "Stop-loss", "Stop distance %", "Qty (1% risk on ₹10 L)", "Target", "Setup rule past win %", "Setup rule avg/trade", "Score",
          "Models UP (of 6)", "Accurate models UP (FDR)", "Expected by luck (of 6, old rule)", f"Ensemble chance up ({H}D)"]
PICK_F = [None, None, None, NUM, None, PCT1, PCT, NUM, PCT1, INT, NUM, PCT, PCT1, DEC1, INT, INT, DEC1, PCT]
PICK_W = [14, 30, 22, 11, 24, 10, 11, 10, 10, 10, 10, 10, 10, 8, 9, 10, 11, 10]

if gate_open:
    sheet("Top Picks", PICK_H, [pick_row(r) for r in picks], PICK_F, PICK_W,
          note=f"BUY shortlist for {d['asOf']} (max {MAX_PICKS}): Trade Setup says BUY, the market gate is open, and the ensemble's 80% range held in at least {MIN_COVERAGE:.0%} of walk-forward tests on this stock. "
               f"Ranked by Score, which rewards a narrow, well-calibrated range first. The range, stop and target are the product; the direction columns at the far right are diagnostics "
               f"(direction accuracy sits near the base rate across the universe). A shortlist to study, not a prediction. Read the Summary sheet first.")
else:
    ws = wb.create_sheet("Top Picks")
    ws.column_dimensions["A"].width = 120
    ws.cell(row=1, column=1, value=f"No BUY candidates: market gate closed ({gate_reason}).").font = BOLD
sheet("Avoid", PICK_H, [pick_row(r) for r in avoid], PICK_F, PICK_W,
      note=f"Stocks to stay away from on {d['asOf']}: trend is DOWN (Trade Setup AVOID) and at most 2 of 6 models expect a rise. Ranked by the same range-first Score as Top Picks. If you hold one, consider exiting.")

# ---------------------------------------------------------------- Trade Setup
ts_rows = sorted(rows, key=lambda r: ({"BUY": 0, "WAIT": 1, "AVOID": 2}.get(r["c"]["setup"], 3), -((r.get("setup") or {}).get("record") or {}).get("avgReturn", -1)))
ws, st = sheet("Trade Setup", BASE_H + ["Action", "Trend", "Why", "RSI", "Entry", "Stop-loss", "Target", "Qty (₹10 L)", "Past trades", "Past win %", "Random-day win %", "Avg/trade", "Random-day avg/trade"],
               [base(r) + [r["c"]["setup"], (r.get("setup") or {}).get("trend"), (r.get("setup") or {}).get("headline"), (r.get("setup") or {}).get("rsi"),
                           (r.get("setup") or {}).get("entry"), (r.get("setup") or {}).get("stopLoss"), (r.get("setup") or {}).get("target"), (r.get("setup") or {}).get("qty"),
                           ((r.get("setup") or {}).get("record") or {}).get("trades"), ((r.get("setup") or {}).get("record") or {}).get("winRate"),
                           ((r.get("setup") or {}).get("record") or {}).get("baseWinRate"), ((r.get("setup") or {}).get("record") or {}).get("avgReturn"),
                           ((r.get("setup") or {}).get("record") or {}).get("baseAvgReturn")] for r in ts_rows],
               BASE_F + [None, None, None, "0", NUM, NUM, NUM, INT, INT, PCT, PCT, PCT1, PCT1], BASE_W + [8, 10, 44, 6, 10, 10, 10, 9, 8, 8, 9, 9, 10],
               note="Trade Setup rule (same as the card in Manual Trading): BUY when price > 50-day avg > 200-day avg and RSI 40–70; stop 2×ATR below, target 3×ATR above, max 20 sessions. "
                    f"Record of this fixed rule, {SETUP_TEXT}. BUY ideas are only shortlisted when the market gate is open (Summary sheet).")
color_dir(ws, "G", st + 1, st + len(ts_rows))

# ---------------------------------------------------------------- one sheet per model
for m, label in ALL_MODELS:
    mr = [r for r in rows if m in r["models"]]
    mr.sort(key=lambda r: (bool(r["models"][m].get("trusted")), bool(r["models"][m].get("trustedRaw")), r["models"][m]["dir"] == "UP", r["models"][m].get("hitRateShrunk") or 0), reverse=True)
    ws, st = sheet(label, BASE_H + ["Direction", f"Chance up ({H}D)", f"Median ({H}D)", "Range low (10%)", "Range high (90%)", "Price low", "Price high", "Band width %",
                                    "Range coverage (target 80%)", "Past hit rate (this stock)", "Hit rate (shrunk)", "Baseline hit rate", "Edge vs baseline (shrunk)", "Past tests",
                                    "Luck chance (overlap-adjusted)", "Luck chance (raw)", "Accurate (FDR)", "Accurate (old rule)"],
                   [base(r) + [x["dir"], x["probUp"], x["median"], x["p10"], x["p90"], r["close"] * (1 + x["p10"]), r["close"] * (1 + x["p90"]), x["p90"] - x["p10"],
                               x["coverage"], x["hitRate"], x.get("hitRateShrunk"), x["baseHitRate"],
                               (x["hitRateShrunk"] - x["baseHitRate"]) if x.get("hitRateShrunk") is not None and x.get("baseHitRate") is not None else None,
                               x["tests"], x["pValue"], x.get("pValueRaw"), "YES" if x.get("trusted") else "", "yes" if x.get("trustedRaw") else ""]
                    for r in mr for x in [r["models"][m]]],
                   BASE_F + [None, PCT, PCT1, PCT1, PCT1, NUM, NUM, PCT1, PCT, PCT, PCT, PCT, PCT1, INT, PCT, PCT, None, None], BASE_W + [9, 9, 9, 9, 9, 10, 10, 9, 10, 10, 9, 9, 10, 7, 11, 9, 9, 9],
                   note=f"{label} model, {H}-session outlook for every stock. The 10–90% range is the product; 'Range coverage' = share of walk-forward tests where the actual price landed inside it (target 80%). "
                        f"Direction columns are diagnostics: 'Hit rate (shrunk)' pulls the measured hit rate towards the baseline as if {SHRINK_K if SHRINK_K is not None else '?'} extra tests had come out at the baseline; "
                        f"'Luck chance (overlap-adjusted)' is the chance a no-skill model scores this well once the 50% overlap of test windows is accounted for. "
                        f"'Accurate (FDR)' = survives Benjamini-Hochberg at q={FDR_Q if FDR_Q is not None else '?'} across all stocks AND shrunk hit rate ≥{R['MIN_HIT']:.0%} and ≥{R['MIN_EDGE']:.0%} above baseline. "
                        f"'Accurate (old rule)' = the previous per-stock rule (≥{R['MIN_HIT']:.0%} raw hit rate, {R['MIN_TESTS']}+ tests), which luck alone clears for a large share of stocks (Summary sheet). Accurate rows sort first.",
                   fills=lambda i, mr=mr, m=m: GREEN if mr[i]["models"][m].get("trusted") and mr[i]["models"][m]["dir"] == "UP" else (RED if mr[i]["models"][m].get("trusted") else None))
    color_dir(ws, "G", st + 1, st + len(mr))

# ---------------------------------------------------------------- future prices (every model, every horizon)
HORIZONS = [5, 10, 20]
HLABEL = {5: "5 sessions (~1 week)", 10: "10 sessions (~2 weeks)", 20: "20 sessions (~1 month)"}


def mid_ret(f):
    """Expected return: the model's median, or the middle of its 10-90% range for probability-only models."""
    if f.get("median") is not None:
        return f["median"]
    return (f["p10"] + f["p90"]) / 2


def fp_row(r, h):
    close = r["close"]
    atr = (r.get("setup") or {}).get("atr")
    mids, lows, highs, ups, cells = [], [], [], 0, []
    for m, _ in ALL_MODELS:
        f = ((r["models"].get(m) or {}).get("horizons") or {}).get(str(h))
        if not f:
            cells += [None, None, None, None]
            continue
        px, lo, hi = close * (1 + mid_ret(f)), close * (1 + f["p10"]), close * (1 + f["p90"])
        cells += [f["dir"], px, lo, hi]
        if m != BASE[0]:
            mids.append(px)
            lows.append(lo)
            highs.append(hi)
            ups += f["dir"] == "UP"
    avg = sum(mids) / len(mids) if mids else None
    return (base(r) + [h, HLABEL[h], ups, avg, (avg / close - 1) if avg else None, min(lows) if lows else None, max(highs) if highs else None]
            + cells + [atr, (close - 2 * atr) if atr else None, (close + 3 * atr) if atr else None])


FP_H = BASE_H + ["Horizon (sessions)", "Outlook", "Models UP (of 6)", "Average expected price", "Average expected move", "Lowest range (10%)", "Highest range (90%)"]
for _, n in ALL_MODELS:
    FP_H += [f"{n} direction", f"{n} expected price", f"{n} low (10%)", f"{n} high (90%)"]
FP_H += ["ATR(14)", "Stop-loss if buying (2×ATR)", "Target if buying (3×ATR)"]
FP_F = BASE_F + [INT, None, INT, NUM, PCT1, NUM, NUM] + [None, NUM, NUM, NUM] * len(ALL_MODELS) + [NUM, NUM, NUM]
FP_W = BASE_W + [9, 20, 9, 11, 10, 11, 11] + [9, 11, 10, 10] * len(ALL_MODELS) + [8, 12, 12]
fp_data = [fp_row(r, h) for r in sorted(rows, key=lambda r: r["symbol"]) for h in HORIZONS]
ws, st = sheet("Future Prices", FP_H, fp_data, FP_F, FP_W,
               note=f"Expected future price of every stock from every AI model, 5, 10 and 20 sessions after the {d['asOf']} close. Expected price = close × (1 + the model's median return); "
                    "low/high = close × (1 + 10% / 90% quantile). Logistic gives probabilities only, so its expected price is the middle of its range. 'Models UP' and the averages exclude the Base rate baseline. "
                    "Direction calls sit near the base rate across the universe (Summary sheet), so treat the ranges, not the point prices or the direction, as the useful part. These rows are what the Super Admin AI monitor records and scores.")
for k in range(len(ALL_MODELS)):
    color_dir(ws, get_column_letter(len(BASE_H) + 8 + 4 * k), st + 1, st + len(fp_data))

# ---------------------------------------------------------------- similarity search
sr = sorted([r for r in rows if r.get("sim")], key=lambda r: r["sim"]["positiveFreq"], reverse=True)
sheet("AI Analysis", BASE_H + ["Similar past setups", "Rose afterwards", "Median outcome", "Worst", "Best", "Beat index", "Median vs index"],
      [base(r) + [r["sim"]["n"], r["sim"]["positiveFreq"], r["sim"]["median"], r["sim"]["worst"], r["sim"]["best"], r["sim"]["beatBench"], r["sim"]["excessMedian"]] for r in sr],
      BASE_F + [INT, PCT, PCT1, PCT1, PCT1, PCT, PCT1], BASE_W + [9, 9, 9, 9, 9, 9, 9],
      note=f"AI Historical Analysis (similarity search): what happened {H} sessions after the 30 most similar past setups of each stock. "
           "'Rose afterwards' is a diagnostic, not a forecast of direction; the worst–best spread is the useful part. Its live record is scored by the AI monitor, not asserted here.")

# ---------------------------------------------------------------- all stocks matrix
mat = sorted(rows, key=lambda r: r["c"]["score"], reverse=True)
ws, st = sheet("All Stocks", BASE_H + ["Score", "Range score", "Ensemble range coverage", "Trade Setup"] + [n for _, n in MODELS] + ["Models UP", "Accurate UP (FDR)", "Accurate DOWN (FDR)", "AI Analysis rose %"],
               [base(r) + [r["c"]["score"], r["c"]["rangeScore"], r["c"]["coverage"], r["c"]["setup"]] + [r["models"].get(m, {}).get("dir") for m, _ in MODELS]
                + [r["c"]["up"], r["c"]["trustedUp"], r["c"]["trustedDown"], (r.get("sim") or {}).get("positiveFreq")] for r in mat],
               BASE_F + [DEC1, DEC1, PCT, None] + [None] * 6 + [INT, INT, INT, PCT], BASE_W + [7, 8, 10, 10] + [9] * 6 + [8, 9, 9, 9],
               note="Every stock and every system side by side. Score = 4 × range score + 2 × (accurate models UP, FDR) − 2 × (accurate models DOWN, FDR) + 2 if Trade Setup BUY + 1 if AI Analysis ≥60% rose. "
                    "Range score (0–2) = coverage factor (1 when the ensemble's walk-forward coverage is within 5 points of 80%, 0.5 when ≥70%, else 0) × min(2, universe median band width ÷ this stock's band width).")
for col in range(10, 10 + 1 + len(MODELS)):
    color_dir(ws, get_column_letter(col), st + 1, st + len(mat))

# ---------------------------------------------------------------- range coverage (the product, measured)
ws = wb.create_sheet("Range coverage")
for c, w in zip("ABCDEFGHIJ", [16, 30, 14, 14, 14, 14, 14, 14, 14, 14]):
    ws.column_dimensions[c].width = w
ws.cell(row=1, column=1, value=f"How well each model's 80% price range holds up. (i) walk-forward on this dataset at {H} sessions; (ii) live record from the AI monitor; (iii) per stock.").font = NOTE_FONT
ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=10)
r = 3
ws.cell(row=r, column=1, value=f"(i) Walk-forward coverage at {H} sessions, across stocks").font = Font(bold=True, size=12)
r += 1
cov_rows = []
for m, label in ALL_MODELS:
    covs = [x["coverage"] for x in (rr["models"].get(m) for rr in rows) if x and x.get("coverage") is not None]
    bws = [x["p90"] - x["p10"] for x in (rr["models"].get(m) for rr in rows) if x and x.get("p90") is not None and x.get("p10") is not None]
    cov_rows.append([label, mean(covs), (sum(1 for c in covs if 0.75 <= c <= 0.85) / len(covs)) if covs else None, mean(bws), len(covs)])
r = table(ws, r, ["Model", "Mean coverage (target 80%)", "Stocks with coverage 75–85%", "Mean band width (p90 − p10)", "Stocks measured"], cov_rows, [None, PCT1, PCT, PCT1, INT])
r += 1
ws.cell(row=r, column=1, value="(ii) Live record: actual close inside the stored 80% range (AI monitor)").font = Font(bold=True, size=12)
r += 1
if aimon and aimon.get("byModelHorizon"):
    live_rows = []
    for m, label in ALL_MODELS:
        for h in HORIZONS:
            x = measured(m, h)
            live_rows.append([label, h, x.get("insideRange") if x else None, x.get("directionRight") if x else None, x.get("stopHit") if x else None, x.get("targetHit") if x else None, x.get("n") if x else None])
    r = table(ws, r, ["Model", "Horizon (sessions)", "Inside 80% range", "Direction right", "Stop hit", "Target hit", "n"], live_rows, [None, INT, PCT1, PCT1, PCT1, PCT1, INT])
    ws.cell(row=r, column=1, value=f"Source: aimonitor-summary.json generated {str(aimon.get('generated', ''))[:16].replace('T', ' ')} UTC. Realised share of stocks up: "
                                   + ", ".join(f"{h}D {v:.1%}" for h, v in sorted((aimon.get('realisedShareUp') or {}).items(), key=lambda kv: int(kv[0])))).font = NOTE_FONT
    r += 2
else:
    ws.cell(row=r, column=1, value=f"{NOT_MEASURED} (aimonitor-summary.json absent). The monitor scores stored forecasts after their horizon closes.")
    r += 2
ws.cell(row=r, column=1, value=f"(iii) Per stock: walk-forward coverage at {H} sessions by model").font = Font(bold=True, size=12)
r += 1
per_stock = [[rr["symbol"], rr["name"], rr["close"]] + [(rr["models"].get(m) or {}).get("coverage") for m, _ in ALL_MODELS] + [rr["c"]["bandWidth"]] for rr in sorted(rows, key=lambda x: x["symbol"])]
hdr_row = r
r = table(ws, r, ["Symbol", "Name", "Close"] + [f"{n} coverage" for _, n in ALL_MODELS] + ["Ensemble band width"], per_stock, [None, None, NUM] + [PCT] * len(ALL_MODELS) + [PCT1])
ws.auto_filter.ref = f"A{hdr_row}:{get_column_letter(3 + len(ALL_MODELS) + 1)}{hdr_row + len(per_stock)}"

# ---------------------------------------------------------------- quant lab
q = d.get("quant") or {}
ws = wb.create_sheet("Quant Lab")
ws.column_dimensions["A"].width = 34
ws.column_dimensions["B"].width = 60
for i, (k, v) in enumerate([
    ("Strategies tested (India)", q.get("experiments")),
    ("Passed every gate", q.get("validated")),
    ("Strategy versions by status", ", ".join(f"{k}: {v}" for k, v in (q.get("versions") or {}).items()) or "none"),
    ("Active strategies giving signals", len(q.get("active") or [])),
    ("Result today", "No BUY/SELL from Quant Lab: no strategy has passed all gates and been approved." if not q.get("active") else "See Quant Lab → Decisions in the app for today's signals."),
], 1):
    ws.cell(row=i, column=1, value=k).font = BOLD
    ws.cell(row=i, column=2, value=v)

# ---------------------------------------------------------------- summary (first sheet)
ws = wb.active
ws.title = "Summary"
ws.column_dimensions["A"].width = 30
for c in "BCDEFGH":
    ws.column_dimensions[c].width = 16
ws.column_dimensions["G"].width = 30
r0 = 1
ws.cell(row=r0, column=1, value=f"TrdoMode daily picks — {d['asOf']} close").font = Font(bold=True, size=14)
ws.cell(row=r0 + 1, column=1, value=f"{len(rows)} NSE stocks (16 app + NIFTY 500) · outlook {H} sessions (~1 month) · generated {d['generated'][:16].replace('T', ' ')} UTC · simulated research, not investment advice").font = NOTE_FONT
r = r0 + 3
ws.cell(row=r, column=1, value="System").font = BOLD
for j, h in enumerate(["Says UP", "Says DOWN", "Accurate (FDR)", "Accurate (old rule)", "Expected by luck (old rule)", f"Direction right, measured live ({MEASURED_H} sessions)"], 2):
    c = ws.cell(row=r, column=j, value=h)
    c.font, c.fill = HEAD_FONT, HEAD_FILL
    c.alignment = Alignment(wrap_text=True, vertical="center")
ws.row_dimensions[r].height = 30
ws.cell(row=r, column=1).fill = HEAD_FILL
ws.cell(row=r, column=1).font = HEAD_FONT
for m, label in ALL_MODELS:
    r += 1
    lk = d["luck"][m]
    for j, v in enumerate([label, lk["up"], lk["down"], lk["found"], lk.get("foundRaw", NOT_MEASURED), round(lk["expected"]), measured_direction_text(m)], 1):
        ws.cell(row=r, column=j, value=v)
r += 1
share_up = ((aimon or {}).get("realisedShareUp") or {}).get(MEASURED_H) if aimon else None
ws.cell(row=r, column=1, value="Always-UP baseline (realised share of stocks up)")
ws.cell(row=r, column=7, value=f"{share_up:.1%} ({MEASURED_H} sessions)" if share_up is not None else NOT_MEASURED)
counts = {}
for x in rows:
    counts[x["c"]["setup"]] = counts.get(x["c"]["setup"], 0) + 1
r += 1
ws.cell(row=r, column=1, value="Trade Setup")
ws.cell(row=r, column=2, value=f"BUY {counts.get('BUY', 0)}")
ws.cell(row=r, column=3, value=f"AVOID {counts.get('AVOID', 0)}")
ws.cell(row=r, column=4, value=f"WAIT {counts.get('WAIT', 0)}")
ws.cell(row=r, column=5, value=f"Setup rule record, {SETUP_TEXT}")
ws.merge_cells(start_row=r, start_column=5, end_row=r, end_column=8)
r += 1
ws.cell(row=r, column=1, value="Quant Lab")
ws.cell(row=r, column=2, value=f"{len(q.get('active') or [])} active strategies")
ws.cell(row=r, column=5, value=f"{q.get('validated')} of {q.get('experiments')} passed (India)")
r += 1
ws.cell(row=r, column=1, value="Market gate").font = BOLD
c = ws.cell(row=r, column=2, value=gate_text)
ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=8)
c.alignment = Alignment(wrap_text=True, vertical="top")
ws.row_dimensions[r].height = 32

# basket record
r += 2
ws.cell(row=r, column=1, value="Basket record (Top Picks vs NIFTY vs random baskets of the same size)").font = Font(bold=True, size=12)
r += 1
if basket:
    by_h = {}
    for e in basket.get("dates") or []:
        by_h.setdefault(e.get("horizon"), []).append(e)
    hs = basket.get("horizons") or sorted(h for h in by_h if h is not None)
    b_rows = []
    for h in hs:
        es = by_h.get(h, [])
        agg = (basket.get("aggregate") or {}).get(str(h)) or {}
        b_rows.append([f"{h} session{'s' if h != 1 else ''}", len(es),
                       mean([((e.get("baskets") or {}).get("topPicks") or {}).get("mean") for e in es]),
                       mean([e.get("nifty") for e in es]),
                       mean([(e.get("random") or {}).get("mean") for e in es]),
                       agg.get("topPicksExcessVsNifty"), agg.get("topPicksExcessVsRandom"), agg.get("shareDatesBeatRandomMedian")])
    r = table(ws, r, ["Horizon", "Dates scored", "Top Picks mean", "NIFTY mean", "Random-basket mean", "Excess vs NIFTY", "Excess vs random", "Dates beating random median"], b_rows,
              [None, INT, PCT1, PCT1, PCT1, PCT1, PCT1, PCT])
    tracked, minimum = basket.get("sessionsTracked"), basket.get("minimumSessions")
    ws.cell(row=r, column=1, value=f"Sessions tracked: {tracked if tracked is not None else NOT_MEASURED} of minimum {minimum if minimum is not None else 60} · "
                                   f"performance claim allowed: {'YES' if basket.get('claimAllowed') else 'NO'} · source basket-scores.json generated {str(basket.get('generated', ''))[:16].replace('T', ' ')} UTC").font = NOTE_FONT
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
else:
    ws.cell(row=r, column=1, value=f"{NOT_MEASURED} (basket-scores.json absent). No performance claim is possible until at least 60 sessions of Top Picks have been scored.")
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)

# top picks table
r += 2
ws.cell(row=r, column=1, value=f"Top picks ({len(picks)})").font = Font(bold=True, size=12)
r += 1
if not gate_open:
    ws.cell(row=r, column=1, value=f"No BUY candidates: market gate closed ({gate_reason}).")
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
else:
    for j, h in enumerate(["Symbol", "Score", "Close", f"Expected close range 80% ({H}D)", "Range coverage", "Stop-loss", "Target", "Models UP (of 6)"], 1):
        c = ws.cell(row=r, column=j, value=h)
        c.font, c.fill = HEAD_FONT, HEAD_FILL
    for x in picks:
        r += 1
        s = x.get("setup") or {}
        for j, (v, f) in enumerate([(x["symbol"], None), (x["c"]["score"], DEC1), (x["close"], NUM), (price_range(x), None), (x["c"]["coverage"], PCT), (s.get("stopLoss"), NUM), (s.get("target"), NUM), (x["c"]["up"], INT)], 1):
            c = ws.cell(row=r, column=j, value=v)
            if f and isinstance(v, (int, float)):
                c.number_format = f
    if not picks:
        r += 1
        ws.cell(row=r, column=1, value=f"No stock met every condition today (Trade Setup BUY and ensemble range coverage ≥{MIN_COVERAGE:.0%}).")

# read this first
luck_found = sum(d["luck"][m]["found"] for m, _ in MODELS)
luck_found_raw = sum(d["luck"][m].get("foundRaw", 0) for m, _ in MODELS)
luck_exp = sum(d["luck"][m]["expected"] for m, _ in MODELS)
ens_cov = mean([(rr["models"].get("ensemble") or {}).get("coverage") for rr in rows])
ens_cov_live = measured_inside_text("ensemble")
ens_dir_live = measured_direction_text("ensemble")
tracked_text = (f"{basket.get('sessionsTracked')} of {basket.get('minimumSessions', 60)} sessions scored so far" if basket and basket.get("sessionsTracked") is not None else f"sessions scored so far: {NOT_MEASURED}")
r += 2
ws.cell(row=r, column=1, value="Read this first").font = Font(bold=True, size=12)
notes = [
    f"1. Direction accuracy is a diagnostic, not the product. Across the universe every model calls direction right about as often as 'always up' does; measured live for the ensemble: {ens_dir_live} "
    f"(always-UP baseline {f'{share_up:.1%}' if share_up is not None else NOT_MEASURED}). Expect this to stay near the base rate. If it ever jumps, suspect a bug before believing it.",
    f"2. The price ranges are the product. In walk-forward tests at {H} sessions the actual price landed inside the ensemble's 80% range in {fpct(ens_cov, 1)} of tests (target 80%); "
    f"measured live at {MEASURED_H} sessions: {ens_cov_live}. Use the ranges for stop-loss and target, not the direction.",
    f"3. 'Accurate (FDR)' flags: {luck_found} stock-model pairs survive Benjamini-Hochberg at q={FDR_Q if FDR_Q is not None else '?'} on shrunk, overlap-adjusted hit rates. The old per-stock rule flagged {luck_found_raw}, "
    f"while about {round(luck_exp)} would pass it by luck alone, which is why it is no longer used for anything. Few or no flags is the honest outcome, not a failure.",
    f"4. Top Picks is a shortlist to study, not a prediction: Trade Setup BUY, market gate open, ensemble range coverage ≥{MIN_COVERAGE:.0%}, ranked by range quality. Max {MAX_PICKS}. "
    f"Always place the stop-loss and risk at most 1% of capital per trade.",
    f"5. No performance claim before 60 scored sessions ({tracked_text}). The basket record above, Top Picks against NIFTY and against random baskets of the same size, is the only record that counts.",
    "6. No live trading from this file. Simulated research on a total-return daily series (dividends adjusted backwards); today's NIFTY 500 membership (survivorship bias); "
    "forward-filled placeholder bars are excluded from training, scoring and the breadth count. Rows marked stale had no fresh bar yet.",
    "7. These picks are saved in reports/daily-picks/history so they can be scored after 5, 10 and 20 sessions. The Future Prices sheet lists every model's range for every stock and horizon.",
]
for n in notes:
    r += 1
    c = ws.cell(row=r, column=1, value=n)
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
    c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.row_dimensions[r].height = 44

# ---------------------------------------------------------------- method
ws = wb.create_sheet("Method & Limits")
ws.column_dimensions["A"].width = 120
for i, line in enumerate([
    "How this file was made",
    f"• Data: daily prices {d['window'][0]} to {d['window'][1]} from the TrdoMode database, split/bonus-adjusted and dividend-adjusted (total-return series, latest bar never scaled). "
    "Placeholder bars (zero volume, flat open = high = low = close) mark missing sessions and pre-listing history; they are skipped in training, scoring and the breadth count.",
    f"• Every system was run with the app's own code (src/lib/models.ts, analysis.ts, tradeSetup.ts) at the latest close, for a {H}-session (~1 month) outlook.",
    f"• Walk-forward test per stock and model: {R.get('TESTS', 40)} past dates, {R.get('STEP', 10)} sessions apart; at each date the model was re-trained using only data known then and its range and direction compared with what happened.",
    "• Range coverage = share of those tests where the actual price landed inside the model's 10–90% range (target 80%). This is what the ranking rewards.",
    f"• Direction flag ('Accurate (FDR)'): hit rate shrunk towards the baseline with K={SHRINK_K} pseudo-tests; p-value from a binomial tail at tests × {R.get('STEP', 10)}/{H} effective trials (windows overlap by half); "
    f"Benjamini-Hochberg across all stocks at q={FDR_Q}; then shrunk hit rate ≥{R['MIN_HIT']:.0%} and ≥{R['MIN_EDGE']:.0%} above baseline, {R['MIN_TESTS']}+ tests.",
    f"• 'Accurate (old rule)' and 'Expected by luck' are kept side by side so the size of the earlier overstatement stays visible: the old rule needed only a raw hit rate ≥{R['MIN_HIT']:.0%}.",
    "• Market gate: BUY ideas are shortlisted only when NIFTY closes above its 200-day average and at least 40% of the universe closes above its own 50-day average.",
    f"• Top Picks: Trade Setup BUY + gate open + ensemble range coverage ≥{MIN_COVERAGE:.0%}; ranked by Score = 4 × range score + 2 × accurate UP (FDR) − 2 × accurate DOWN (FDR) + 2 × BUY + 1 × (AI Analysis ≥60% rose); max {MAX_PICKS}.",
    "",
    "Limits",
    "• No system here predicts direction reliably, and none is expected to. The measured figures on the Summary sheet come from the AI monitor's scoring of stored forecasts; where it has not measured yet, the cell says so.",
    f"• The Trade Setup rule's record ({SETUP_TEXT}) is a fixed rule tested on each stock's past; it profits, when it does, through stop-loss discipline rather than foresight.",
    "• Stock list is today's NIFTY 500 (stocks that dropped out are missing), and 2020–2026 was mostly a rising market.",
    "• A performance claim needs at least 60 scored sessions of the Top Picks basket against NIFTY and random baskets. Until then this is a research log.",
    "• Simulated research. Not investment advice. No live trading.",
], 1):
    c = ws.cell(row=i, column=1, value=line)
    c.alignment = Alignment(wrap_text=True)
    if line in ("How this file was made", "Limits"):
        c.font = Font(bold=True, size=12)

order = ["Summary", "Top Picks", "Avoid", "Range coverage", "Future Prices", "Trade Setup"] + [n for _, n in MODELS] + [BASE[1], "AI Analysis", "Quant Lab", "All Stocks", "Method & Limits"]
wb._sheets = [wb[n] for n in order]
wb.save(out)

if hist_path:
    json.dump({"asOf": d["asOf"], "horizon": H, "gateOpen": gate_open,
               "picks": [{"symbol": x["symbol"], "close": x["close"], "stopLoss": (x.get("setup") or {}).get("stopLoss"), "target": (x.get("setup") or {}).get("target"), "score": x["c"]["score"]} for x in picks],
               "avoid": [{"symbol": x["symbol"], "close": x["close"]} for x in avoid],
               "calls": {x["symbol"]: {"close": x["close"], "setup": x["c"]["setup"], **{m: x["models"][m]["dir"] for m in x["models"]}} for x in rows}},
              open(hist_path, "w", encoding="utf-8"))
print(f"saved {out}: {len(picks)} top picks ({'gate open' if gate_open else 'gate closed'}), {len(avoid)} avoid, {len(rows)} stocks")

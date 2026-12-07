"""System heartbeat: the nightly pipeline (scripts/nightly/run_all.ps1) as the Super Admin sees it in the app.

Everything shown comes from what the script itself writes, so nothing is inferred:
  reports/nightly/run.lock            "<pid> <started>" while a run is alive
  reports/nightly/<date>/run.log      the PowerShell transcript: "=== <step>  HH:MM:SS ===" when a step starts,
                                      "--- <step>: OK|FAILED|SKIPPED (<n>s) <note>" when it ends
  reports/nightly/<date>/summary.json the finished run (history)
The CATALOGUE below documents every step's module and what it reads and writes (the data flow). Keep it in step with
run_all.ps1: a step the script logs but the catalogue does not know is still shown, just without its data flow.
"""
from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.utils import timezone

REPO = Path(settings.REPO_DIR)
NIGHTLY_DIR = REPO / "reports" / "nightly"
SCRIPT = REPO / "scripts" / "nightly" / "run_all.ps1"
LOCK_FRESH_HOURS = 12  # run_all.ps1 takes over a lock older than this
TASK_NAMES = ("TrdoMode nightly", "TrdoMode daily picks")
HISTORY_LIMIT = 30

STAGES = [
    {"key": "preflight", "label": "Preflight"},
    {"key": "data", "label": "Market data"},
    {"key": "picks", "label": "Daily picks (AI models)"},
    {"key": "quant", "label": "Quant Lab"},
    {"key": "monitor", "label": "Monitoring"},
    {"key": "report", "label": "Report"},
]

# One entry per step of run_all.ps1, in the order the script runs them. `match` is ("exact", name) or ("prefix", text)
# because the research and ML-study step names carry the budget / study kind.
CATALOGUE: list[dict] = [
    {"key": "preflight", "stage": "preflight", "match": ("exact", "Preflight (venv, database, calendar)"),
     "module": "manage.py shell (calendar check)",
     "reads": ["MariaDB connection", "MarketHoliday", "DailyBar (benchmark, last session)"], "writes": ["reports/nightly/run.lock"],
     "what": "Checks the Python venv and the database, decides whether today is a trading session, and takes the run lock."},
    {"key": "ingest_history", "stage": "data", "match": ("exact", "EOD prices (ingest_history)"),
     "module": "manage.py ingest_history --workers 2",
     "reads": ["EOD price feed (network)", "Instrument"], "writes": ["DailyBar", "CorporateAction", "SyncRun"],
     "what": "Downloads the day's close for every instrument and keeps prices split/bonus adjusted."},
    {"key": "ingest_intraday", "stage": "data", "match": ("exact", "1-minute bars (ingest_intraday)"),
     "module": "manage.py ingest_intraday --days 7",
     "reads": ["Intraday feed (network)", "Instrument"], "writes": ["MinuteBar", "Bar5m", "SyncRun"],
     "what": "Fetches the last 7 days of 1-minute bars; the self-learning verifier and live tracker walk these for fills, stops and targets."},
    {"key": "ingest_fundamentals", "stage": "data", "match": ("exact", "Fundamentals (ingest_fundamentals, <= 7 days old)"),
     "module": "manage.py ingest_fundamentals --market IN --max-age-days 7",
     "reads": ["Fundamentals source (network)"], "writes": ["Fundamental"],
     "what": "Refreshes statements older than 7 days; used as context flags in the forecast and as factors in research."},
    {"key": "ingest_news", "stage": "data", "match": ("exact", "News headlines (ingest_news)"),
     "module": "manage.py ingest_news --days 3",
     "reads": ["News feeds (network)"], "writes": ["NewsItem (rule-tagged sentiment)"],
     "what": "Stores headlines of the last 3 days with rule-based sentiment; forecasts and verifications quote them as context."},
    {"key": "reconcile_bhavcopy", "stage": "data", "match": ("exact", "NSE bhavcopy reconciliation (read-only)"),
     "module": "manage.py reconcile_bhavcopy",
     "reads": ["NSE bhavcopy (network)", "DailyBar"], "writes": ["reports/data-quality/bhavcopy-<date>.json"],
     "what": "Compares stored closes with the exchange's official file and reports differences; changes nothing."},
    {"key": "data_quality", "stage": "data", "match": ("exact", "Data-quality scan"),
     "module": "manage.py data_quality --market IN",
     "reads": ["DailyBar", "MinuteBar", "Instrument"], "writes": ["reports/data-quality/dq-<date>.json"],
     "what": "Looks for gaps, stale series, duplicate bars and impossible prices."},
    {"key": "phantom_bars", "stage": "data", "match": ("exact", "Phantom-bar scan (dry run, report only)"),
     "module": "manage.py clean_phantom_bars --market IN",
     "reads": ["DailyBar", "MarketHoliday"], "writes": ["report only (nothing deleted)"],
     "what": "Lists bars dated on holidays or weekends; deletion is a manual, separate decision."},
    {"key": "daily_picks", "stage": "picks", "match": ("exact", "Daily picks: every AI model on every stock -> Excel"),
     "module": "scripts/daily-picks/run.ps1 (PICKS_FULL=1)",
     "reads": ["DailyBar (via the API)", "NewsItem"], "writes": ["reports/daily-picks/TrdoMode-Daily-Picks-<date>.xlsx", "reports/daily-picks/work/picks.json"],
     "what": "Runs the seven AI prediction models (ensemble, k-NN, ridge, logistic, regime, Monte Carlo, base rate) on every stock for 5, 10 and 20 sessions."},
    {"key": "record_predictions", "stage": "picks", "match": ("exact", "Record AI predictions (record_predictions)"),
     "module": "manage.py record_predictions <picks.json>",
     "reads": ["reports/daily-picks/work/picks.json"], "writes": ["PredictionRun", "Prediction (append-only)"],
     "what": "Stores every prediction the picks made so it can be scored later; nothing can be edited afterwards."},
    {"key": "evaluate_predictions", "stage": "picks", "match": ("exact", "Score AI predictions due (evaluate_predictions)"),
     "module": "manage.py evaluate_predictions",
     "reads": ["Prediction", "DailyBar"], "writes": ["PredictionEvaluation"],
     "what": "Scores predictions whose 5/10/20-session horizon has closed, against the realised bars."},
    {"key": "evaluate_decisions", "stage": "quant", "match": ("exact", "Score past quant decisions (evaluate_decisions)"),
     "module": "manage.py evaluate_decisions --market IN",
     "reads": ["Decision", "DailyBar"], "writes": ["Decision (outcome fields)"],
     "what": "Marks past BUY decisions as target-first or stop-first from the bars since."},
    {"key": "forecast", "stage": "quant", "match": ("exact", "Next-session forecast, full universe (forecast_next_session)"),
     "module": "manage.py forecast_next_session --market IN --universe all",
     "reads": ["DailyBar", "NewsItem", "Fundamental", "CorporateAction (events)"], "writes": ["ForecastRun", "SessionForecast (scored later)"],
     "what": "Scores yesterday's forecasts against the realised bars, then fits the six-model ensemble per stock on its own history and stores tomorrow's call, levels and plan."},
    {"key": "learn", "stage": "quant", "match": ("exact", "Self-learning memory: verify today, learn, plan tomorrow (learn_and_predict)"),
     "module": "manage.py learn_and_predict --market IN --quiet",
     "reads": ["PlanLesson", "SessionForecast", "MinuteBar (fills, stop/target)", "NewsItem"], "writes": ["PlanLesson (append-only)", "reports/tomorrow/TrdoMode-Tomorrow-<session>.xlsx", "reports/tomorrow/memory.md"],
     "what": "Verifies today's published plans, applies the memory's rules to tomorrow's plan and writes the Excel and the journal."},
    {"key": "quant_scan", "stage": "quant", "match": ("exact", "Decision-engine scan of the whole universe (quant_scan.py)"),
     "module": "manage.py shell -> scripts/daily-picks/quant_scan.py",
     "reads": ["StrategyVersion (active)", "DailyBar", "RiskProfile (defaults)"], "writes": ["Decision (BUY/SELL)", "reports/daily-picks/quant/quant-scan-<date>.json/.csv"],
     "what": "Runs the decision engine on every stock with default risk limits and no portfolio: what it would say before any user's kill switch."},
    {"key": "research", "stage": "quant", "match": ("prefix", "Research cycle"),
     "module": "manage.py run_research --market IN --budget <n>",
     "reads": ["DailyBar (universe + benchmark)", "IndexMembership", "Fundamental", "Experiment (trials to date)"], "writes": ["ResearchRun", "Experiment", "StrategyVersion (validated candidates)"],
     "what": "Generates strategy candidates across the families, backtests, walk-forward, holdout and the 14 gates."},
    {"key": "ml_study", "stage": "quant", "match": ("prefix", "ML lab stud"),
     "module": "manage.py ml_study --market IN --kind <kind>",
     "reads": ["DailyBar", "NewsItem (text study)", "Fundamental"], "writes": ["MLStudy"],
     "what": "Runs the ML lab studies (Jansen) on stored data; deep, synthetic and rl only with -AllStudies."},
    {"key": "score_baskets", "stage": "monitor", "match": ("exact", "Basket scorer (score_baskets)"),
     "module": "manage.py score_baskets --market IN",
     "reads": ["reports/daily-picks/*.xlsx", "DailyBar"], "writes": ["reports/daily-picks/history/basket-scores.json"],
     "what": "Scores every saved picks file against NIFTY 50 and random baskets."},
    {"key": "paper_review", "stage": "monitor", "match": ("exact", "Live-vs-backtest paper review (paper_review)"),
     "module": "manage.py paper_review --market IN",
     "reads": ["Decision", "Experiment", "DailyBar"], "writes": ["reports/paper-review/latest.json"],
     "what": "Compares what the live decisions did with what their backtests promised."},
    {"key": "profit_frequency", "stage": "report", "match": ("exact", "Per-stock profit frequency (profit_frequency)"),
     "module": "manage.py profit_frequency --market IN --out-dir reports/nightly/<date>",
     "reads": ["SessionForecast", "PredictionEvaluation", "Decision"], "writes": ["reports/nightly/<date>/profit-frequency.csv/.json/.md", "reports/nightly/<date>/summary.md/.json"],
     "what": "Pools every scored call per stock into a profit frequency with a confidence interval, then the script writes the night's summary."},
]
_BY_KEY = {c["key"]: c for c in CATALOGUE}


def catalogue_for(step_name: str) -> dict | None:
    for c in CATALOGUE:
        kind, text = c["match"]
        if (kind == "exact" and step_name == text) or (kind == "prefix" and step_name.startswith(text)):
            return c
    return None


# --------------------------------------------------------------------------- transcript parsing
_RE_TRANSCRIPT_START = re.compile(r"^Start time: (\d{14})\s*$")
_RE_HOST = re.compile(r"^Host Application: (.*?)\s*$")
_RE_PID = re.compile(r"^Process ID: (\d+)\s*$")
_RE_RUN_START = re.compile(r"^TrdoMode nightly run\s+(\d{4}-\d{2}-\d{2})\s+market (\w+)\s+root (.*?)\s*$")
_RE_STEP_START = re.compile(r"^=== (.+?)  (\d{2}:\d{2}:\d{2}) ===\s*$")
_RE_STEP_END = re.compile(r"^--- (.+): (OK|FAILED|SKIPPED) \((\d+)s\)\s?(.*?)\s*$")
_RE_RUN_END = re.compile(r"^=+ Nightly run (\S+) finished in (\d+) min: (\d+) OK, (\d+) failed, (\d+) skipped =+\s*$")
_RE_NOISE = re.compile(r"^(PS>|>>|\*{10,}|Windows PowerShell transcript|Username:|RunAs User:|Configuration Name:|Machine:|PSVersion|PSEdition|PSCompatibleVersions|BuildVersion|CLRVersion|WSManStackVersion|PSRemotingProtocolVersion|SerializationVersion)")


@dataclass
class StepRecord:
    name: str
    status: str = "RUNNING"          # RUNNING | OK | FAILED | SKIPPED
    started_at: datetime | None = None
    seconds: float | None = None
    note: str = ""
    last_line: str = ""


@dataclass
class RunRecord:
    date: str
    market: str = "IN"
    started_at: datetime | None = None
    pid: int | None = None
    args: str = ""
    steps: list[StepRecord] = field(default_factory=list)
    finished: bool = False
    finished_at: datetime | None = None
    minutes: int | None = None
    ok: int | None = None
    failed: int | None = None
    skipped: int | None = None


def _local_tz():
    return datetime.now().astimezone().tzinfo


def _at(day: str, hms: str, after: datetime | None) -> datetime:
    """A transcript time (local clock, HH:MM:SS) on the run's date; a time earlier than the run start is past midnight."""
    t = datetime.strptime(f"{day} {hms}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=_local_tz())
    if after is not None and t < after - timedelta(minutes=1):
        t += timedelta(days=1)
    return t


def parse_log(text: str) -> list[RunRecord]:
    runs: list[RunRecord] = []
    header: dict = {}
    run: RunRecord | None = None
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        m = _RE_TRANSCRIPT_START.match(line)
        if m:
            header = {"started": datetime.strptime(m.group(1), "%Y%m%d%H%M%S").replace(tzinfo=_local_tz())}
            continue
        m = _RE_HOST.match(line)
        if m:
            host = m.group(1)
            idx = host.lower().find("run_all.ps1")
            header["args"] = host[idx + len("run_all.ps1"):].strip().strip('"').strip() if idx >= 0 else ""
            continue
        m = _RE_PID.match(line)
        if m:
            header["pid"] = int(m.group(1))
            continue
        m = _RE_RUN_START.match(line)
        if m:
            run = RunRecord(date=m.group(1), market=m.group(2), started_at=header.get("started"), pid=header.get("pid"), args=header.get("args", ""))
            runs.append(run)
            header = {}
            continue
        if run is None:
            continue
        m = _RE_STEP_START.match(line)
        if m:
            run.steps.append(StepRecord(name=m.group(1), started_at=_at(run.date, m.group(2), run.started_at)))
            continue
        m = _RE_STEP_END.match(line)
        if m:
            name, status, secs, note = m.group(1), m.group(2), float(m.group(3)), m.group(4)
            step = next((s for s in reversed(run.steps) if s.name == name and s.status == "RUNNING"), None)
            if step is None:
                step = StepRecord(name=name)
                run.steps.append(step)
            step.status, step.seconds, step.note = status, secs, note
            continue
        m = _RE_RUN_END.match(line)
        if m:
            run.finished = True
            run.minutes, run.ok, run.failed, run.skipped = int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5))
            last = [s for s in run.steps if s.started_at is not None]
            if last:
                s = last[-1]
                run.finished_at = s.started_at + timedelta(seconds=s.seconds or 0)
            continue
        current = next((s for s in reversed(run.steps) if s.status == "RUNNING"), None)
        if current is not None and line.strip() and not _RE_NOISE.match(line):
            current.last_line = line.strip()[:200]
    return runs


# --------------------------------------------------------------------------- lock, processes, folders
def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)  # POSIX only: signal 0 checks existence. Never call this on Windows (it terminates the process).
        return True
    except OSError:
        return False


def read_lock() -> dict | None:
    lock = NIGHTLY_DIR / "run.lock"
    if not lock.exists():
        return None
    try:
        text = lock.read_text(encoding="utf-8", errors="replace").strip()
        pid_s, _, started_s = text.partition(" ")
        pid = int(pid_s)
        started = datetime.fromisoformat(started_s).replace(tzinfo=_local_tz()) if started_s else None
    except (ValueError, OSError):
        pid, started = 0, None
    age_min = (timezone.now() - started).total_seconds() / 60 if started else None
    return {"pid": pid, "startedAt": started.isoformat() if started else None, "alive": pid_alive(pid), "ageMinutes": round(age_min) if age_min is not None else None,
            "stale": age_min is not None and age_min > LOCK_FRESH_HOURS * 60, "path": str(lock)}


def run_dirs() -> list[Path]:
    if not NIGHTLY_DIR.exists():
        return []
    return sorted((p for p in NIGHTLY_DIR.iterdir() if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name)), key=lambda p: p.name)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def _load_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def latest_run() -> tuple[Path | None, RunRecord | None, dict | None]:
    """The newest run the transcripts know about: its folder, the parsed record and the lock state."""
    lock = read_lock()
    dirs = run_dirs()
    candidates: list[Path] = []
    if lock and lock["startedAt"]:
        d = NIGHTLY_DIR / lock["startedAt"][:10]
        if d.exists():
            candidates.append(d)
    candidates += [d for d in reversed(dirs) if d not in candidates]
    for d in candidates:
        runs = parse_log(_read_text(d / "run.log"))
        if not runs:
            continue
        run = runs[-1]
        if lock and lock["alive"] and lock["pid"]:
            run = next((r for r in reversed(runs) if r.pid == lock["pid"]), run)
        return d, run, lock
    return (candidates[0] if candidates else None), None, lock


# --------------------------------------------------------------------------- history + typical durations
def history(limit: int = HISTORY_LIMIT) -> list[dict]:
    out = []
    for d in reversed(run_dirs()):
        s = _load_json(d / "summary.json")
        if not s:
            continue
        steps = s.get("steps") or []
        failed = [x.get("step") for x in steps if x.get("status") == "FAILED"]
        out.append({"date": s.get("date", d.name), "market": s.get("market"), "startedAt": s.get("startedAt"), "finishedAt": s.get("finishedAt"),
                    "seconds": s.get("seconds"), "tradingDay": s.get("tradingDay"), "lastSession": s.get("lastSession"),
                    "ok": s.get("ok"), "failed": s.get("failed"), "skipped": s.get("skipped"), "failedSteps": failed,
                    "status": "FAILED" if failed else "DONE", "summaryPath": str(d / "summary.md")})
        if len(out) >= limit:
            break
    return out


def typical_seconds(max_runs: int = 7) -> dict[str, float]:
    """Median seconds per step name over the last finished runs, for the time-left estimate."""
    by_name: dict[str, list[float]] = {}
    for d in reversed(run_dirs()[-max_runs:]):
        s = _load_json(d / "summary.json")
        for x in (s or {}).get("steps") or []:
            if x.get("status") == "OK" and isinstance(x.get("seconds"), (int, float)):
                by_name.setdefault(x["step"], []).append(float(x["seconds"]))
    return {k: statistics.median(v) for k, v in by_name.items()}


# --------------------------------------------------------------------------- the status the page shows
def _step_dict(s: StepRecord, entry: dict | None, typical: dict[str, float], now: datetime) -> dict:
    elapsed = (now - s.started_at).total_seconds() if s.status == "RUNNING" and s.started_at else None
    typ = typical.get(s.name)
    if typ is None and entry is not None:
        same = [v for k, v in typical.items() if catalogue_for(k) is entry]
        typ = statistics.median(same) if same else None
    return {
        "key": entry["key"] if entry else None, "stage": entry["stage"] if entry else "other", "name": s.name, "status": s.status,
        "startedAt": s.started_at.isoformat() if s.started_at else None, "seconds": s.seconds, "elapsed": round(elapsed) if elapsed is not None else None,
        "typicalSeconds": round(typ) if typ is not None else None, "note": s.note, "lastLine": s.last_line if s.status == "RUNNING" else "",
        "module": entry["module"] if entry else "", "reads": entry["reads"] if entry else [], "writes": entry["writes"] if entry else [], "what": entry["what"] if entry else "",
    }


def _pending_dict(entry: dict, typical: dict[str, float]) -> dict:
    same = [v for k, v in typical.items() if catalogue_for(k) is entry]
    kind, text = entry["match"]
    return {"key": entry["key"], "stage": entry["stage"], "name": text if kind == "exact" else f"{text}… ({entry['key']})", "status": "PENDING",
            "startedAt": None, "seconds": None, "elapsed": None, "typicalSeconds": round(sum(same) if entry["key"] == "ml_study" else statistics.median(same)) if same else None,
            "note": "", "lastLine": "", "module": entry["module"], "reads": entry["reads"], "writes": entry["writes"], "what": entry["what"]}


def merged_steps(run: RunRecord | None, running: bool, typical: dict[str, float], now: datetime) -> list[dict]:
    steps = [_step_dict(s, catalogue_for(s.name), typical, now) for s in (run.steps if run else [])]
    if running:
        seen = {catalogue_for(s.name) is not None and catalogue_for(s.name)["key"] for s in (run.steps if run else [])}
        last_idx = max((i for i, c in enumerate(CATALOGUE) if c["key"] in seen), default=-1)
        for c in CATALOGUE[last_idx + 1:]:
            if c["key"] not in seen:
                steps.append(_pending_dict(c, typical))
    return steps


def status() -> dict:
    now = timezone.now()
    folder, run, lock = latest_run()
    alive = bool(lock and lock["alive"])
    if alive:
        state = "RUNNING"
    elif lock and not lock["alive"]:
        state = "INTERRUPTED"
    elif run is None:
        state = "NEVER"
    else:
        state = "FAILED" if any(s.status == "FAILED" for s in run.steps) else "DONE"
    typical = typical_seconds()
    steps = merged_steps(run, state == "RUNNING", typical, now)
    current = next((s for s in steps if s["status"] == "RUNNING"), None)
    done = sum(1 for s in steps if s["status"] in ("OK", "FAILED", "SKIPPED"))
    eta = None
    if state == "RUNNING":
        eta = 0.0
        for s in steps:
            if s["status"] == "RUNNING" and s["typicalSeconds"] is not None:
                eta += max(0.0, s["typicalSeconds"] - (s["elapsed"] or 0))
            elif s["status"] == "PENDING" and s["typicalSeconds"] is not None:
                eta += s["typicalSeconds"]
    run_dict = None
    if run is not None:
        finished_at = run.finished_at
        if finished_at is None and state in ("DONE", "FAILED"):
            ended = [s for s in run.steps if s.started_at is not None]
            finished_at = ended[-1].started_at + timedelta(seconds=ended[-1].seconds or 0) if ended else None
        seconds = (finished_at - run.started_at).total_seconds() if finished_at and run.started_at else (now - run.started_at).total_seconds() if run.started_at and state == "RUNNING" else None
        run_dict = {
            "date": run.date, "market": run.market, "startedAt": run.started_at.isoformat() if run.started_at else None,
            "finishedAt": finished_at.isoformat() if finished_at else None, "seconds": round(seconds) if seconds is not None else None,
            "pid": run.pid, "args": run.args, "ok": sum(1 for s in run.steps if s.status == "OK"), "failed": sum(1 for s in run.steps if s.status == "FAILED"),
            "skipped": sum(1 for s in run.steps if s.status == "SKIPPED"), "logPath": str(folder / "run.log") if folder else None,
            "summaryPath": str(folder / "summary.md") if folder and (folder / "summary.md").exists() else None,
        }
    return {
        "now": now.isoformat(), "state": state, "run": run_dict, "lock": lock,
        "current": current and {"name": current["name"], "startedAt": current["startedAt"], "elapsed": current["elapsed"], "lastLine": current["lastLine"]},
        "progress": {"done": done, "total": len(steps), "etaSeconds": round(eta) if eta is not None else None},
        "stages": STAGES, "steps": steps, "tasks": [scheduled_task(n) for n in TASK_NAMES], "freshness": freshness(),
        "script": str(SCRIPT), "history": history(10),
    }


def log_tail(lines: int = 300) -> dict:
    folder, run, _ = latest_run()
    if folder is None:
        return {"date": None, "path": None, "lines": []}
    text = _read_text(folder / "run.log")
    all_lines = text.splitlines()
    # show only the latest run of the day: from its "TrdoMode nightly run" line onwards
    start = 0
    for i in range(len(all_lines) - 1, -1, -1):
        if _RE_RUN_START.match(all_lines[i].rstrip("\r")):
            start = max(0, i - 2)
            break
    chunk = [l.rstrip("\r") for l in all_lines[start:] if not _RE_NOISE.match(l)]
    return {"date": run.date if run else folder.name, "path": str(folder / "run.log"), "lines": chunk[-max(20, min(lines, 2000)):], "total": len(chunk)}


# --------------------------------------------------------------------------- data freshness (what the system has read)
def _iso(v) -> str | None:
    return v.isoformat() if v is not None else None


def freshness() -> list[dict]:
    """Latest row per dataset the pipeline reads or writes, so the page shows what the system actually holds."""
    from apps.aimonitor.models import Prediction, PredictionEvaluation, PredictionRun
    from apps.marketdata.models import Bar5m, CorporateAction, DailyBar, Fundamental, MinuteBar, NewsItem, SyncRun
    from apps.quant.models import Decision, Experiment, MLStudy, PlanLesson, ResearchRun, SessionForecast, StrategyVersion

    rows: list[dict] = []

    def add(dataset: str, latest, detail: str, written_by: str, count: int | None = None):
        read_by = [c["key"] for c in CATALOGUE if any(dataset.split(" ")[0] == r.split(" ")[0] for r in c["reads"])]
        # `count` is the table's row total: the page shows it growing while a run writes, so it must be the live number
        rows.append({"dataset": dataset, "latest": _iso(latest), "detail": detail, "writtenBy": written_by, "readBy": read_by, "count": count})

    def safe(fn):
        try:
            fn()
        except Exception as e:  # a missing table must not take the page down
            rows.append({"dataset": getattr(fn, "__name__", "?"), "latest": None, "detail": f"unavailable: {e}"[:160], "writtenBy": "", "readBy": [], "count": None})

    def daily():
        d = DailyBar.objects.order_by("-date").values_list("date", flat=True).first()
        n = DailyBar.objects.filter(date=d).count() if d else 0
        total = DailyBar.objects.count()
        add("DailyBar", d, f"{n:,} instruments on the latest session · {total:,} bars", "ingest_history", total)

    def minute():
        t = MinuteBar.objects.order_by("-ts").values_list("ts", flat=True).first()
        total = MinuteBar.objects.count()
        add("MinuteBar", t, f"{total:,} bars", "ingest_intraday", total)

    def bar5():
        t = Bar5m.objects.order_by("-ts").values_list("ts", flat=True).first()
        total = Bar5m.objects.count()
        add("Bar5m", t, f"{total:,} bars", "ingest_intraday", total)

    def fundamentals():
        t = Fundamental.objects.order_by("-fetched_at").values_list("fetched_at", flat=True).first()
        total = Fundamental.objects.count()
        add("Fundamental", t, f"{total:,} statements", "ingest_fundamentals", total)

    def news():
        t = NewsItem.objects.order_by("-published_at").values_list("published_at", flat=True).first()
        recent = NewsItem.objects.filter(published_at__gte=timezone.now() - timedelta(days=3)).count()
        total = NewsItem.objects.count()
        add("NewsItem", t, f"{recent:,} headlines in the last 3 days · {total:,} stored", "ingest_news", total)

    def actions():
        d = CorporateAction.objects.order_by("-ex_date").values_list("ex_date", flat=True).first()
        total = CorporateAction.objects.count()
        add("CorporateAction", d, f"{total:,} actions", "ingest_history", total)

    def sync():
        s = SyncRun.objects.order_by("-started_at").values("kind", "source", "started_at", "finished_at").first()
        add("SyncRun", s["finished_at"] or s["started_at"] if s else None, f"last ingest: {s['kind']} from {s['source']}" if s else "no ingest recorded", "ingest_history", SyncRun.objects.count())

    def forecasts():
        d = SessionForecast.objects.order_by("-as_of").values_list("as_of", flat=True).first()
        n = SessionForecast.objects.filter(as_of=d).count() if d else 0
        scored = SessionForecast.objects.filter(resolved_at__isnull=False).count()
        total = SessionForecast.objects.count()
        add("SessionForecast", d, f"{n:,} stocks forecast from the latest close · {scored:,} scored of {total:,}", "forecast", total)

    def lessons():
        d = PlanLesson.objects.order_by("-session").values_list("session", flat=True).first()
        total = PlanLesson.objects.count()
        add("PlanLesson", d, f"{PlanLesson.objects.filter(verified_at__isnull=False).count():,} verified of {total:,} plans", "learn", total)

    def predictions():
        r = PredictionRun.objects.order_by("-as_of", "-id").values("as_of", "created", "stocks").first()
        add("Prediction", r["as_of"] if r else None,
            f"{(r or {}).get('created', 0):,} recorded for {(r or {}).get('stocks', 0)} stocks in the latest run · {PredictionEvaluation.objects.count():,} scored of {Prediction.objects.count():,}", "record_predictions",
            Prediction.objects.count())

    def decisions():
        d = Decision.objects.order_by("-session_date").values_list("session_date", flat=True).first()
        n = Decision.objects.filter(session_date=d).count() if d else 0
        total = Decision.objects.count()
        add("Decision", d, f"{n:,} BUY/SELL decisions on the latest session · {total:,} total", "quant_scan", total)

    def research():
        r = ResearchRun.objects.order_by("-id").values("id", "status", "budget", "finished_at", "started_at").first()
        n = Experiment.objects.filter(run_id=r["id"]).count() if r else 0
        validated = StrategyVersion.objects.filter(status__icontains="VALID").count()
        add("ResearchRun", (r["finished_at"] or r["started_at"]) if r else None,
            f"run {r['id']} {r['status']}, budget {r['budget']}, {n} experiments · {Experiment.objects.count():,} experiments total · {validated} validated strategies" if r else "no research run", "research",
            Experiment.objects.count())

    def studies():
        s = MLStudy.objects.order_by("-id").values("kind", "created_at", "status").first()
        add("MLStudy", s["created_at"] if s else None, f"latest: {s['kind']} ({s['status']}) · {MLStudy.objects.count()} studies kept" if s else "no study yet", "ml_study", MLStudy.objects.count())

    for fn in (daily, minute, bar5, fundamentals, news, actions, sync, forecasts, lessons, predictions, decisions, research, studies):
        safe(fn)
    return rows


# --------------------------------------------------------------------------- Windows Task Scheduler
_task_cache: dict[str, tuple[float, dict]] = {}
# schtasks prints the last result as a signed or unsigned 32-bit number depending on the Windows build; both spellings are listed.
_LAST_RESULT = {"0": "last run OK", "267009": "running now", "267011": "never run", "267014": "terminated", "1": "exited 1 (a step failed)", "2": "exited 2 (locked by another run)",
                "2147943467": "start-in folder invalid or the task was interrupted (0x8007010B)", "-2147023829": "start-in folder invalid or the task was interrupted (0x8007010B)",
                "2147942402": "file not found (0x80070002)", "-2147024894": "file not found (0x80070002)", "2147943645": "not scheduled to run", "-2147023651": "not scheduled to run"}


def scheduled_task(name: str) -> dict:
    hit = _task_cache.get(name)
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    info: dict = {"name": name, "registered": False}
    if sys.platform != "win32":
        info["note"] = "Task Scheduler is Windows only"
    else:
        try:
            p = subprocess.run(["schtasks", "/Query", "/TN", name, "/FO", "LIST", "/V"], capture_output=True, text=True, errors="replace", timeout=10)
        except (OSError, subprocess.TimeoutExpired) as e:
            info["note"] = f"schtasks failed: {e}"[:160]
        else:
            if p.returncode == 0:
                kv: dict[str, str] = {}
                for line in p.stdout.splitlines():
                    k, sep, v = line.partition(":")
                    if sep and k.strip():
                        kv.setdefault(k.strip(), v.strip())
                result = kv.get("Last Result", "")
                info.update({"registered": True, "status": kv.get("Status"), "state": kv.get("Scheduled Task State"), "nextRun": kv.get("Next Run Time"),
                             "lastRun": kv.get("Last Run Time"), "lastResult": result, "lastResultText": _LAST_RESULT.get(result, result), "schedule": kv.get("Schedule Type"),
                             "startTime": kv.get("Start Time"), "command": (kv.get("Task To Run") or "")[:240]})
    _task_cache[name] = (time.time(), info)
    return info


# --------------------------------------------------------------------------- starting a run from the app
class RunInProgress(RuntimeError):
    pass


_FLAGS = {"noIngest": "-NoIngest", "noPicks": "-NoPicks", "noForecast": "-NoForecast", "noScan": "-NoScan", "noResearch": "-NoResearch",
          "noStudies": "-NoStudies", "noMonitoring": "-NoMonitoring", "allStudies": "-AllStudies", "force": "-Force"}


def build_args(opts: dict) -> list[str]:
    from apps.quant.studies import KINDS

    args = ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT)]
    for key, flag in _FLAGS.items():
        if opts.get(key):
            args.append(flag)
    budget = opts.get("researchBudget")
    if budget is not None and budget != "":
        try:
            b = max(0, min(500, int(budget)))
        except (TypeError, ValueError):
            raise ValueError("researchBudget must be a whole number")
        args += ["-ResearchBudget", str(b)]
    studies = opts.get("studies")
    if studies:
        kinds = [s.strip() for s in (studies.split(",") if isinstance(studies, str) else studies) if s and s.strip()]
        bad = [k for k in kinds if k not in KINDS]
        if bad:
            raise ValueError(f"unknown study kind(s): {', '.join(bad)}")
        args += ["-Studies", ",".join(kinds)]
    market = (opts.get("market") or "IN").upper()
    if market != "IN":
        args += ["-Market", market]
    return args


def start_run(opts: dict) -> dict:
    lock = read_lock()
    if lock and lock["alive"]:
        raise RunInProgress(f"A nightly run is already going (pid {lock['pid']}, started {lock['startedAt']}).")
    if not SCRIPT.exists():
        raise FileNotFoundError(f"{SCRIPT} not found")
    args = build_args(opts)
    NIGHTLY_DIR.mkdir(parents=True, exist_ok=True)
    launch_log = NIGHTLY_DIR / "ui-launch.log"
    exe = "powershell.exe" if sys.platform == "win32" else "pwsh"
    kwargs: dict = {"cwd": str(REPO), "stdin": subprocess.DEVNULL, "close_fds": True}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000  # CREATE_NO_WINDOW
    with open(launch_log, "ab") as out:
        out.write(f"\n[{timezone.now().isoformat()}] {exe} {' '.join(args)}\n".encode())
        out.flush()
        try:
            proc = subprocess.Popen([exe, *args], stdout=out, stderr=subprocess.STDOUT, **dict(kwargs, creationflags=kwargs.get("creationflags", 0) | (0x01000000 if sys.platform == "win32" else 0)))
        except OSError:
            proc = subprocess.Popen([exe, *args], stdout=out, stderr=subprocess.STDOUT, **kwargs)  # no breakaway from the job allowed
    lock_seen = False
    for _ in range(12):  # the script writes the lock within a second or two
        time.sleep(0.25)
        lk = read_lock()
        if lk and lk["pid"] == proc.pid:
            lock_seen = True
            break
        if proc.poll() is not None:
            break
    exited = proc.poll()
    if exited == 2:
        raise RunInProgress("The script found another run's lock and exited.")
    return {"pid": proc.pid, "args": args, "lockSeen": lock_seen, "exited": exited, "launchLog": str(launch_log)}


# --------------------------------------------------------------------------- self-learning memory, as the page shows it
def _pct(v, d: int = 0) -> str:
    return f"{v * 100:.{d}f}%" if v is not None else "n/a"


def learning_state(market: str = "IN") -> dict:
    """What the self-learning loop has really learned: the memory's measured numbers, how far it is from each rule's
    threshold (readiness, which is not accuracy), which rules would act today, and what it changed in the latest plan.
    Everything comes from apps.quant.learning on the stored PlanLesson rows; nothing is projected."""
    from apps.quant import learning as L
    from apps.quant.models import PlanLesson

    mem = L.memory(market, before=None)
    ov, by_stock = mem["overall"], mem["byStock"]
    fill = min(1.0, ov["filled"] / L.MIN_GLOBAL_N)
    sess = min(1.0, ov["sessions"] / L.MIN_SESSIONS)
    global_ready = ov["filled"] >= L.MIN_GLOBAL_N and ov["sessions"] >= L.MIN_SESSIONS
    readiness = min(fill, sess)
    binding = "sessions" if sess < fill else "filled plans"
    top_sym, top = max(by_stock.items(), key=lambda kv: kv[1]["filled"], default=(None, None))
    stock_ready = [s for s, g in by_stock.items() if g["filled"] >= L.MIN_STOCK_N]
    demote_now = [s for s in stock_ready if by_stock[s]["winCI"][1] is not None and by_stock[s]["winCI"][1] < 0.5]
    none_yet = "no filled plan verified yet"
    rules = [
        {"key": "demote", "label": "Demote a stock to WAIT", "region": "frontal",
         "trigger": f"{L.MIN_STOCK_N}+ filled plans on one stock and even the top of its win-rate interval under 50%",
         "readiness": min(1.0, (top["filled"] if top else 0) / L.MIN_STOCK_N), "ready": bool(stock_ready), "wouldAct": len(demote_now),
         "evidence": f"most-traded stock {top_sym}: {top['filled']} of {L.MIN_STOCK_N} filled plans; {len(stock_ready)} stock(s) have a full record" if top else none_yet},
        {"key": "trim_target", "label": "Trim the take-profit", "region": "parietal",
         "trigger": f"median best point under {L.TARGET_TRIM_BELOW:.0%} of the planned reward ({L.MIN_GLOBAL_N} filled plans over {L.MIN_SESSIONS} sessions)",
         "readiness": readiness, "ready": global_ready, "wouldAct": int(ov["mfeRatioMedian"] is not None and ov["mfeRatioMedian"] < L.TARGET_TRIM_BELOW),
         "evidence": f"the median plan reached {_pct(ov['mfeRatioMedian'])} of its planned reward" if ov["mfeRatioMedian"] is not None else none_yet},
        {"key": "widen_stop", "label": "Widen the stop", "region": "temporal",
         "trigger": f"stop hit first in over {L.STOP_WIDEN_ABOVE:.0%} of plans (interval low)",
         "readiness": readiness, "ready": global_ready, "wouldAct": int(ov["stopFirstCILow"] is not None and ov["stopFirstCILow"] > L.STOP_WIDEN_ABOVE),
         "evidence": f"stop hit first in {ov['stopFirst']} of {ov['filled']} plans ({_pct(ov['stopFirstRate'])}); interval low {_pct(ov['stopFirstCILow'])}" if ov["filled"] else none_yet},
        {"key": "tighten_stop", "label": "Tighten the stop", "region": "occipital",
         "trigger": f"nine of ten worst points under {L.STOP_TIGHTEN_BELOW:.0%} of the planned risk",
         "readiness": readiness, "ready": global_ready, "wouldAct": int(ov["maeRatioP90"] is not None and ov["maeRatioP90"] < L.STOP_TIGHTEN_BELOW),
         "evidence": f"nine of ten worst points stayed within {_pct(ov['maeRatioP90'])} of the planned risk" if ov["maeRatioP90"] is not None else none_yet},
        {"key": "raise_entry", "label": "Raise the entry limit", "region": "cerebellum",
         "trigger": f"over {L.NOT_FILLED_ABOVE:.0%} of plans never filled (interval low) and the open gaps up",
         "readiness": readiness, "ready": global_ready,
         "wouldAct": int(ov["notFilledCILow"] is not None and ov["notFilledCILow"] > L.NOT_FILLED_ABOVE and (ov["openGapMedian"] or 0) > 0),
         "evidence": f"{ov['notFilled']} of {ov['plans']} plans never filled ({_pct(ov['notFilledRate'])}); typical open {ov['openGapMedian']:+.2%} vs the previous close" if ov["plans"] and ov["openGapMedian"] is not None else none_yet},
    ]
    latest = PlanLesson.objects.filter(market=market).order_by("-session").values_list("session", flat=True).first()
    rows = list(PlanLesson.objects.filter(market=market, session=latest).values("call", "model_call", "adjustments")) if latest else []
    changed = [r for r in rows if r["adjustments"] and not str(r["adjustments"][0]).startswith("Model levels kept")]
    lessons: list[str] = []
    if ov["filled"]:
        lessons.append(f"{ov['wins']} of {ov['filled']} filled plans made money: {_pct(ov['winRate'])} (95% interval {_pct(ov['winCI'][0])} to {_pct(ov['winCI'][1])}); average net {ov['avgNet']:+.2%} per plan.")
        if ov["mfeRatioMedian"] is not None:
            lessons.append(f"Targets: the median plan reached only {_pct(ov['mfeRatioMedian'])} of its planned reward, so the take-profit rule will trim targets once the memory is ready."
                           if ov["mfeRatioMedian"] < L.TARGET_TRIM_BELOW else f"Targets: the median plan reached {_pct(ov['mfeRatioMedian'])} of its planned reward; no trimming is called for.")
        lessons.append(f"Stops: hit first in {ov['stopFirst']} of {ov['filled']} plans ({_pct(ov['stopFirstRate'])}); nine of ten worst points stayed within {_pct(ov['maeRatioP90'])} of the planned risk, so the stops are about right.")
        lessons.append(f"Fills: {ov['notFilled']} of {ov['plans']} plans never filled ({_pct(ov['notFilledRate'])}); the entry limit stays where the model puts it.")
        lessons.append(f"Exits: {ov['targetFirst']} plans hit the target first, {ov['stopFirst']} the stop first, {ov['closed']} closed at the end of the session without touching either level.")
    else:
        lessons.append("No filled plan has been verified yet, so nothing has been measured.")
    by_stock_rows = sorted(({"symbol": sym, "plans": g["plans"], "filled": g["filled"], "wins": g["wins"], "winRate": g["winRate"], "winCI": g["winCI"], "avgNet": g["avgNet"],
                             "targetFirst": g["targetFirst"], "stopFirst": g["stopFirst"], "notFilled": g["notFilled"], "bestOfRewardMedian": g["mfeRatioMedian"],
                             "wouldDemote": sym in demote_now, "sessions": g["sessions"]} for sym, g in by_stock.items()), key=lambda r: (-r["filled"], r["symbol"]))
    by_tier_rows = {k: {"plans": v["plans"], "filled": v["filled"], "sessions": v["sessions"], "wins": v["wins"], "winRate": v["winRate"], "winCI": v["winCI"], "avgNet": v["avgNet"],
                        "mfeRatioMedian": v["mfeRatioMedian"], "maeRatioP90": v["maeRatioP90"], "stopFirstRate": v["stopFirstRate"], "notFilledRate": v["notFilledRate"]}
                    for k, v in sorted(mem["byTier"].items())}
    return {
        "plans": plan_rows(market, limit=400), "byStock": by_stock_rows[:80], "byTier": by_tier_rows,
        "market": market, "thresholds": {"minGlobalN": L.MIN_GLOBAL_N, "minStockN": L.MIN_STOCK_N, "minSessions": L.MIN_SESSIONS},
        "memory": {"plans": mem["plans"], "lessons": mem["lessons"], "inherited": mem["inherited"], "filled": ov["filled"], "sessions": ov["sessions"], "wins": ov["wins"],
                   "winRate": ov["winRate"], "winCI": ov["winCI"], "avgNet": ov["avgNet"], "stocks": len(by_stock), "stocksWithRecord": len(stock_ready),
                   "verified": PlanLesson.objects.filter(market=market, verified_at__isnull=False).count(), "stored": PlanLesson.objects.filter(market=market).count()},
        "readiness": {"overall": readiness, "filledPct": fill, "sessionsPct": sess, "binding": binding, "rulesActive": global_ready},
        "rules": rules, "lessons": lessons,
        "latestPlan": {"session": latest.isoformat() if latest else None, "plans": len(rows), "buy": sum(1 for r in rows if r["call"] == "BUY"), "changed": len(changed)},
        "sessions": L.sessions_with_plans(market)[:12], "rulesText": list(L.RULES_TEXT),
    }


def plan_rows(market: str, limit: int | None = None, with_reasons: bool = False) -> list[dict]:
    """Every verified plan the memory is built from, with the ratios the rules use (same arithmetic as learning._add):
    best point as a share of the planned reward, worst point as a share of the planned risk."""
    from apps.quant.models import PlanLesson

    qs = PlanLesson.objects.filter(market=market, verified_at__isnull=False).order_by("-session", "symbol")
    if limit:
        qs = qs[:limit]
    out = []
    for l in qs:
        filled = l.status in ("TARGET", "STOP", "OPEN")
        reward = (l.target / l.fill_px - 1) if filled and l.fill_px else None
        risk = (1 - l.stop / l.fill_px) if filled and l.fill_px else None
        row = {"session": l.session.isoformat(), "asOf": l.as_of.isoformat() if l.as_of else None, "symbol": l.symbol, "tier": l.tier, "call": l.call, "modelCall": l.model_call,
               "source": l.source, "status": l.status or "PENDING", "filled": filled, "probUp": l.prob_up, "prevClose": l.prev_close,
               "entry": l.entry, "stop": l.stop, "target": l.target, "modelEntry": l.model_entry, "modelStop": l.model_stop, "modelTarget": l.model_target,
               "fill": l.fill_px, "exit": l.exit_px, "gross": l.gross_return, "net": l.net_return, "best": l.best, "worst": l.worst, "openGap": l.open_gap, "dayReturn": l.day_return,
               "bestOfReward": (max(0.0, l.best) / reward) if reward and reward > 0 and l.best is not None else None,
               "worstOfRisk": (max(0.0, -l.worst) / risk) if risk and risk > 0 and l.worst is not None else None,
               "adjusted": bool(l.adjustments) and not str(l.adjustments[0]).startswith("Model levels kept"),
               "adjustments": " ".join(map(str, l.adjustments or [])), "verifiedAt": l.verified_at.isoformat() if l.verified_at else None}
        if with_reasons:
            r = l.reasons
            row["reasons"] = " ".join(map(str, r)) if isinstance(r, list) else (str(r) if r else "")
        out.append(row)
    return out


def learning_export(market: str, fmt: str) -> tuple[bytes, str, str]:
    """The whole memory to take away: every verified plan with its outcome, reasons and ratios, the per-stock and per-tier
    records, the rules with their readiness and evidence, and what has been learned, as Excel or JSON."""
    import io

    state = learning_state(market)
    plans = plan_rows(market, with_reasons=True)
    stamp = timezone.localtime().strftime("%Y-%m-%d-%H%M")
    if fmt == "json":
        data = {**state, "plans": plans, "byStock": state["byStock"], "exportedAt": timezone.now().isoformat(),
                "note": "Every number is measured on verified plans stored by the self-learning loop; readiness is progress toward a rule's threshold, not accuracy."}
        return json.dumps(data, default=str, indent=1).encode("utf-8"), "application/json", f"trdomode-memory-{market}-{stamp}.json"
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Read me"
    m, rd = state["memory"], state["readiness"]
    for line in [
        f"TrdoMode self-learning memory, {market}, exported {timezone.localtime():%d %b %Y %H:%M}",
        "",
        f"Memory readiness {rd['overall']:.0%}: {m['filled']} filled plans of {state['thresholds']['minGlobalN']} needed, {m['sessions']} sessions of {state['thresholds']['minSessions']} needed; waiting on {rd['binding']}.",
        f"Verified plans {m['verified']} of {m['stored']} stored; {m['stocks']} stocks with any record, {m['stocksWithRecord']} with a full record of {state['thresholds']['minStockN']}+ filled plans.",
        f"Win rate so far {m['winRate']:.0%} (95% interval {m['winCI'][0]:.0%} to {m['winCI'][1]:.0%}), average net {m['avgNet']:+.2%} per filled plan." if m["winRate"] is not None else "No filled plan verified yet.",
        "",
        "Readiness is progress toward a rule's threshold. It is not accuracy: the win rate and its interval are the only measure of that.",
        "Sheets: Learned (what has been measured, the rules and their evidence), Lessons (every verified plan with outcome, reasons and the ratios the rules use), By stock, By tier, Sessions.",
        "Nothing is ever deleted from this memory; an export is a copy.",
    ]:
        ws.append([line])
    ws["A1"].font = Font(bold=True)
    ws.column_dimensions["A"].width = 140

    ws = wb.create_sheet("Learned")
    ws.append(["What it has actually learned"]); ws["A1"].font = Font(bold=True)
    for l in state["lessons"]:
        ws.append([l])
    ws.append([])
    ws.append(["Rule", "Region", "Fires when", "Readiness", "Ready", "Would act today", "Evidence"])
    ws[ws.max_row][0].font = Font(bold=True)
    for r in state["rules"]:
        ws.append([r["label"], r["region"], r["trigger"], round(r["readiness"], 3), "yes" if r["ready"] else "no", r["wouldAct"], r["evidence"]])
    ws.append([])
    ws.append(["The rules in full"]); ws[ws.max_row][0].font = Font(bold=True)
    for t in state["rulesText"]:
        ws.append([t])
    ws.column_dimensions["A"].width = 60; ws.column_dimensions["C"].width = 70; ws.column_dimensions["G"].width = 80

    ws = wb.create_sheet("Lessons")
    cols = list(plans[0].keys()) if plans else ["session", "symbol", "status"]
    ws.append(cols)
    for c in ws[1]:
        c.font = Font(bold=True)
    for p in plans:
        ws.append([p.get(c) for c in cols])
    ws.freeze_panes = "C2"

    ws = wb.create_sheet("By stock")
    cols = ["symbol", "plans", "filled", "wins", "winRate", "winCI", "avgNet", "targetFirst", "stopFirst", "notFilled", "bestOfRewardMedian", "wouldDemote", "sessions"]
    ws.append(cols)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in state["byStock"]:
        ws.append([", ".join(f"{x:.0%}" if isinstance(x, float) else "n/a" for x in r[c]) if c == "winCI" else r.get(c) for c in cols])

    ws = wb.create_sheet("By tier")
    ws.append(["tier", "plans", "filled", "sessions", "wins", "winRate", "winCI", "avgNet", "mfeRatioMedian", "maeRatioP90", "stopFirstRate", "notFilledRate"])
    for c in ws[1]:
        c.font = Font(bold=True)
    for k, v in state["byTier"].items():
        ws.append([k, v["plans"], v["filled"], v["sessions"], v["wins"], v["winRate"], ", ".join(f"{x:.0%}" if isinstance(x, float) else "n/a" for x in v["winCI"]), v["avgNet"], v["mfeRatioMedian"], v["maeRatioP90"], v["stopFirstRate"], v["notFilledRate"]])

    ws = wb.create_sheet("Sessions")
    cols = ["session", "plans", "buy", "verified", "target", "stop", "closed", "notFilled", "uploaded"]
    ws.append(cols)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in state["sessions"]:
        ws.append([r.get(c) for c in cols])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"TrdoMode-Memory-{market}-{stamp}.xlsx"

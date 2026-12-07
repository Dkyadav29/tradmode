# Nightly run: every module, every stock, one command

`scripts\nightly\run_all.ps1` runs the whole TrdoMode system after the close and leaves one folder per night under
`reports\nightly\<date>\`. It replaces the habit of starting each piece by hand; the pieces themselves are unchanged
and can still be run on their own.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\nightly\run_all.ps1                 # the full night (1.5–3 h)
powershell -ExecutionPolicy Bypass -File scripts\nightly\run_all.ps1 -NoIngest -NoPicks -ResearchBudget 0   # scoring + report only (minutes)
powershell -ExecutionPolicy Bypass -File scripts\nightly\register_task.ps1           # schedule it: daily 20:00, task "TrdoMode nightly"
```

Added 2026-12-07. Nothing in the run places orders, and every stored record it writes is append-only (forecasts,
predictions, decisions, studies, experiments), so re-running a night is safe: nothing is overwritten, duplicates are skipped.

## What runs, in order

| # | Step | Command | What it is for | Typical time |
| --- | --- | --- | --- | --- |
| 0 | Preflight | `manage.py shell` | venv present, database reachable, is today a trading session (NSE calendar), last stored benchmark session; a lock file stops a second copy | seconds |
| 1 | EOD prices | `ingest_history --workers 2` | today's daily bars and corporate actions for the app + research universe (~500 stocks) | 5–15 min |
| 1 | 1-minute bars | `ingest_intraday --days 7` | charts and resting-order fills for the app stocks | 1–2 min |
| 1 | Fundamentals | `ingest_fundamentals --max-age-days 7` | statements and ratios older than a week | 1–10 min |
| 1 | News | `ingest_news --days 3` | headlines for the universe, rule-tagged | 1–5 min (rate limits are logged, not fatal) |
| 1 | Bhavcopy check | `reconcile_bhavcopy` | stored closes vs the official NSE file (read-only report) | 1 min |
| 1 | Data quality | `data_quality`, `clean_phantom_bars` (dry run) | phantom bars, gaps, stale stocks, holiday coverage; reports only, nothing deleted | 1 min |
| 2 | Daily picks | `scripts\daily-picks\run.ps1` with `PICKS_FULL=1 PICKS_SKIP_INGEST=1 PICKS_ONLY=1` | every AI model on every stock, Excel `reports\daily-picks\TrdoMode-Daily-Picks-<date>.xlsx` | 5–15 min |
| 2 | Record / score AI predictions | `record_predictions`, `evaluate_predictions` | AI Model Monitoring: store today's model calls, score those whose 5/10/20-session horizon has passed | 1–3 min |
| 3 | Score quant decisions | `evaluate_decisions` | past BUY decisions against later prices, calibration | seconds |
| 3 | Next-session forecast | `forecast_next_session --universe all` | Quant Lab → Next session: score yesterday's forecasts, forecast tomorrow for every stock | 10–40 min (about 1–4 s per stock) |
| 3 | Decision-engine scan | `scripts\daily-picks\quant_scan.py` (default risk limits) | what the Quant Lab decision engine says for every stock tonight; `reports\daily-picks\quant\quant-scan-<date>.csv` | 1–5 min |
| 3 | Research cycle | `run_research --budget 60` | 60 new strategy candidates through the 14 validation gates; validated ones appear in Quant Lab → Research for human approval | 20–30 min |
| 3 | ML lab studies | `ml_study --kind …` for bayes, risk_factors, factors, models, portfolio, volatility, pairs_kalman, text | the book's methods re-run on tonight's data, kept as `MLStudy` records (ML lab tab) | 3–8 min; `-AllStudies` adds deep, synthetic, rl (+5–10 min) |
| 4 | Basket scorer | `score_baskets` | every saved picks file against NIFTY 50 and random baskets over 1/5/10/20 sessions | 1–3 min |
| 4 | Paper review | `paper_review` | live BUY plan outcomes vs the walk-forward record (claim gate) | seconds |
| 5 | Profit frequency | `profit_frequency` | per-stock profit frequency across every recorded call (below) | seconds |

Each step is timed; a failure is recorded in the summary and the run continues. The exit code is 0 when every step
passed, 1 when any failed (Task Scheduler shows it), 2 when another run held the lock.

On a weekend or NSE holiday the download, picks, forecast-creation and scan steps are skipped (there is no new session);
scoring, research, studies and the report still run. `-Force` overrides the calendar.

### Switches

`-ResearchBudget N` (0 = skip research), `-Studies a,b,c` (empty = none), `-AllStudies`, `-Force`, `-NoIngest`,
`-NoPicks`, `-NoForecast`, `-NoScan`, `-NoResearch`, `-NoStudies`, `-NoMonitoring`, `-Market IN`.

## Output: `reports\nightly\<date>\`

| File | Contents |
| --- | --- |
| `summary.md` | the step table (status, seconds, note), links to every module report, and the profit-frequency tables |
| `summary.json` | the same, machine-readable |
| `run.log` | full transcript of every command |
| `profit-frequency.csv` | one row per stock, 45 columns (opens in Excel) |
| `profit-frequency.json` | the same rows plus pooled totals and per-source totals |
| `profit-frequency.md` | the top / bottom tables embedded in `summary.md` |

The module reports keep their usual places: `reports\daily-picks\` (Excel, `history\picks-<date>.json`,
`quant\quant-scan-<date>.csv`), `reports\data-quality\` (`dq-<date>.json`, `bhavcopy-<date>.json`),
`reports\paper-review\latest.json`, `reports\daily-picks\history\basket-scores.json`.

## Per-stock profit frequency (`manage.py profit_frequency`)

"How often did this stock make money when the system called it?" The command pools every recorded call whose outcome
is known, per stock:

| Source | A call is… | Scored when | Profitable when |
| --- | --- | --- | --- |
| Quant Lab → Next session (`SessionForecast`) | a BUY plan (entry / stop / target for the next session) | the next session has closed and the plan filled | net return after charges and slippage > 0 |
| Daily-picks AI models (`Prediction`, ensemble model) | an UP / DOWN call for 5, 10 or 20 sessions | the horizon has passed | following the call made money after charges and slippage |
| Quant decision engine (`Decision`) | a BUY decision | target 1 or the stop was hit | target 1 first |

Profit frequency = profitable ÷ scored, with a 95% Wilson interval. A BUY plan that never filled is neither a win nor a
loss and is not counted. Stocks with fewer than `--min-scored` (default 20) scored calls are listed but not ranked:
with a handful of calls the interval spans almost everything. Beside it the file carries the direction hit rate over
all scored calls (including AVOID and WAIT), the stock's own up-session rate over the last 250 sessions (the number a
hit rate has to beat), how many times the system has called BUY on the stock, the latest next-session call, and the
per-source breakdown (BUY win %, average and total net return, AVOID accuracy, AI profit % by horizon, decision-engine
target-vs-stop count).

The verdict column is deliberately plain: "profitable more often than not (95% CI above 50%)", "loses more often than
not", "no clear edge yet", or "too few scored calls". As of the first run (7 Dec 2026) the record is 460 scored
next-session forecasts and 2,856 scored AI predictions, so almost every stock is still in the last bucket; the ranking
becomes meaningful after a few weeks of nights.

```powershell
cd backend
.venv\Scripts\python.exe manage.py profit_frequency --market IN --out-dir ..\reports\nightly\2026-12-07 --min-scored 20 --top 15
```

## Scheduling

`scripts\nightly\register_task.ps1` registers the Task Scheduler job **TrdoMode nightly**: daily at 20:00, wake the PC
if asleep, start late if the time was missed, one instance at a time, 10-hour limit. It runs as the logged-on user (no
password stored). `-At 21:30` changes the time, `-ExtraArgs '-ResearchBudget 30'` passes switches to the run,
`-Unregister` removes it. The weekday **TrdoMode daily picks** task (`loop.ps1` from 09:00, intraday snapshots and a
16:20 final run) is independent; the two overlap only in the forecast and picks steps, which are append-only and cheap
the second time.

## Watching it from the app (Super Admin → System Heartbeat)

`/admin/heartbeat` shows the pipeline live, read from what the script itself writes (the lock file, the transcript
`run.log` and `summary.json`), so nothing is inferred:

* **Now**: running / finished / interrupted, the step being executed with its elapsed time and the last line it printed,
  steps done out of total, and a time-left estimate from the median duration of the same steps in the last runs.
* **Pipeline**: every step in order, grouped by stage, with its module (the `manage.py` command or script), what it
  **reads** and what it **writes** (the data flow), seconds, and the failure note when there is one. The catalogue
  lives in `backend/apps/core/heartbeat.py` and must be kept in step with `run_all.ps1`.
* **Data freshness**: the latest row of every dataset the pipeline reads or writes (bars, news, fundamentals,
  forecasts, plan lessons, predictions, decisions, research, studies) and which steps write and read it.
* **Schedule**: whether the Task Scheduler jobs "TrdoMode nightly" and "TrdoMode daily picks" are registered, their
  next and last run and the decoded last result.
* **Log**: the tail of the current run's transcript, refreshed every 3 s while a run is alive.
* **Run now**: starts `run_all.ps1` detached from the web server with the same switches as the command line
  (skip blocks, research budget, all studies, force). It refuses with 409 while another run holds the lock, and the
  start is written to the audit log. API: `GET /api/v1/admin/heartbeat/{status,log,history}`, `POST .../run`
  (superuser only; everyone else gets 403).

## Honest limits

* The run measures; it does not promise. Every accuracy figure in the reports is a measured record with an interval,
  and most of them are still near coin-flip. The research cycle has validated 0 strategies to date; the decision
  engine therefore says WAIT for every stock, and the kill switch on the admin risk profile is on.
* Yahoo is the development price source. It rate-limits (HTTP 429) during the day and occasionally lacks the last
  session for some tickers until the evening; the 20:00 start is chosen for that. News fetches hit the same limits.
* Load the next year's NSE holiday list before December ends (`load_holidays`), or the calendar check will treat
  2027 holidays as trading days (the data-quality scan flags this).

### Inspecting and taking the self-learning memory

On the System Heartbeat page, the "Self-learning memory" card's brain is clickable. Click a region, or its row in the legend or the rules table, to open the exact data behind that rule:

- Frontal (demote a stock): every stock's record. Shows filled plans against the 8 it needs, wins, the top of the 95% win interval, average net, target-first vs stop-first, and whether it would be demoted.
- Parietal (trim target): every filled plan, sorted by its best point as a share of the planned reward.
- Temporal (widen stop) and Occipital (tighten stop): every filled plan, sorted by its worst point as a share of the planned risk.
- Cerebellum (raise entry): every plan, with the plans that were not filled first, then by opening gap.

"Take the memory (Excel)" downloads `TrdoMode-Memory-IN-<date>.xlsx` from `GET /api/v1/admin/heartbeat/learning/export?format=xlsx|json` (Super Admin only, audited as `heartbeat.memory_export`). It has these sheets:

- Read me
- Learned: the lessons, the rules with readiness and evidence, and the rule text
- Lessons: every verified plan with levels, fill, exit, net, best/worst, the rules' ratios, adjustments and reasons
- By stock
- By tier
- Sessions

Every number is computed from the stored PlanLesson rows. Nothing is sample data.

### Talking to the brain (voice)

The Self-learning memory card has a mic button. Click it and ask a question in English or Hinglish. The browser turns your speech into text (Web Speech API, which works in Chrome and Edge; allow the microphone). `POST /api/v1/admin/heartbeat/ask` answers, and the browser speaks the answer while the 3D brain pulses with each word. Typing works in any browser. "Conversation" keeps the mic listening after each answer.

No language model is involved. `apps/core/brain_talk.py` matches the question to an intent by keyword and reads the answer from the database:

| Intent | Example | Where the answer comes from |
|---|---|---|
| picks | "what should I buy tomorrow", "kal kya kharide" | Latest PlanLesson plan, or the latest SessionForecast if there is no plan |
| stock | "tell me about BEL", "state bank of india" | That stock's latest SessionForecast and its record in the memory |
| learned | "what have you learned" | `learning_state()` |
| rules | "what are your rules" | `learning_state()` |
| accuracy | "how accurate are you" | `forecast.summary()` and the memory's win rate |
| result | "how did yesterday go" | The latest verified session |
| status | "what are you doing now" | Heartbeat `status()` |

**Hands-free "Hey DK".** The "Hey DK" switch keeps the microphone listening, and it stays on across visits (localStorage). Say "Hey DK" and TrdoMode greets you by time of day ("Good evening! Welcome to TrdoMode. I'm listening…") and listens for the question. "Hey DK, Reliance price last month" answers straight away. After each answer it listens for a follow-up for 9 seconds, then goes back to waiting for "Hey DK". "Stop", "bye" or "bas" ends the conversation. Answers are spoken sentence by sentence, because Chrome cuts off long utterances, in the voice picked in the panel; Edge's "Neerja" en-IN natural voice is preferred if it is installed.

More intents:

- **price**: needs a stock. For example "TCS close on 1 December", "BEL 3/12/2025", "Infosys last month", "52 week high", "last 10 days". The answer comes from stored DailyBar rows only.
- **identity**: "what is your name" gives TrdoMode.
- **founder**: the name comes from the `TRDOMODE_FOUNDER` env setting. If it is empty, the brain says it does not know and does not guess.
- **time**, **greet** and **thanks**.

**Accuracy.**

- The browser sends its top three guesses of what was said, and the backend answers the one that best names a known intent and stock.
- Stocks are matched by symbol (also spelled out, "B E L"), by everyday alias (`ALIASES`: SBI, Airtel, L&T, HUL, Nifty…), by company name, or by a word that belongs to one company only.
- Close spellings are matched too, and the answer then starts "I think you mean …".
- Price answers quote the p
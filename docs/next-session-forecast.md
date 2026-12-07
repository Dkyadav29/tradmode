# Quant Lab → Next session

*What the next session looks like for every stock, from today's close — with the measured record of
past calls shown next to every number.*

Code: `backend/apps/quant/forecast.py` (engine), `forecast_views.py` (API), `models.py`
(`ForecastRun`, `SessionForecast`), `management/commands/forecast_next_session.py`;
fundamentals in `backend/apps/marketdata/fundamentals.py` (`Fundamental` model,
`ingest_fundamentals` command); UI in `src/components/quant/NextSession.tsx` (Quant Lab tab).

## What it answers

For each stock, after the session closes:

| Output | How it is produced |
| --- | --- |
| **P(next close > today's close)** | Average of six models fitted on the stock's own history (below), plus the base rate for reference |
| **Expected open / close and 80% ranges** | Median and 10–90% quantiles of the next-session open and close from the models and from the similar sessions |
| **One-session plan levels** | Entry = limit at the expected open; stop = the level only 10% of similar sessions traded below; target = the level 25% traded above. Pure arithmetic on the similar-session distribution |
| **Call: BUY / AVOID / WAIT with a confidence tier** | Deterministic rules on the edge, this stock's walk-forward record and caution flags (below) |
| **Quantity** | For BUY calls only, under the viewer's Risk limits and paper equity. Withheld when the kill switch is on; prices are always shown |
| **Walk-forward record** | The stock's last 120 sessions re-forecast honestly (models re-fitted per 30-session block on earlier data only): direction hit rate with a 95% interval, base rate, Brier skill, 80% range coverage, and what the plan rule would have earned net of intraday charges |
| **Measured record (headline)** | Every stored forecast is scored after its next session closes (`resolve_pending`). The page headlines only this figure |

## Models (pure Python, deterministic, causal)

Features at session *t* use bars up to *t* only: 1/2/5/20/60-session returns, today's gap, day range,
close position in the range, 20-day volatility and its 5/20 ratio, volume vs 20-day average, RSI 14,
price vs SMA 20/50/200, 20-day z-score, benchmark 1/5/20-session returns, up/down streak, distance
from the 52-week high, day of week.

* **k-nearest neighbours** — the 60 most similar past sessions (standardised, weighted distance); the
  distribution of what followed them. Their next-session open/high/low also drive the plan levels.
* **Ridge regression** — features → next-session return; range from its own residuals.
* **Logistic regression** — P(up), Newton's method with L2 penalty.
* **Regime model** — outcomes of past sessions in the same trend (vs SMA 200) × volatility-tercile bucket.
* **Lasso regression** (added 2026-12-06; Jansen, *ML for Algorithmic Trading* ch. 7) — L1-penalised regression on
  the standardised features, so features without signal are zeroed; range from its own residuals.
* **Gradient-boosted trees** (Jansen ch. 12) — 20 depth-2 trees on the direction (log loss), pure Python; captures
  interactions the linear models cannot. P(up) only; no median.
* **Base rate** — all past next-session returns, unconditioned. Anything useful must beat this.
* **Ensemble** — average of the models' probabilities; median and range from the models that give one. The
  headline probability and range. `QUANT_FORECAST_MODELS` in settings lists the models; dropping `lasso` and
  `gbm` restores the original four-model ensemble bit for bit.

The walk-forward record also stores a per-model direction hit rate (`evaluation.byModel`), shown in the stock's
detail panel, so a model that adds nothing is visible. Cost: the two extra models roughly double the nightly fit
time (about 1 s per stock on 1,500 bars).

Training rows for a forecast at *t* are sessions *i ≤ t − 1* (their next session has closed). In the
walk-forward test, each 30-session block is predicted by models fitted on rows before the block.
`tests_forecast.py` checks that a forecast for *t* does not change when later bars are appended.

## Verdict rules (`forecast.RULES`)

* Edge = P(up) − 0.5. **HIGH** tier: |edge| ≥ 10%, positive Brier skill and the hit-rate interval
  entirely above 50%. **MEDIUM**: |edge| ≥ 5% with positive skill. Otherwise **LOW**.
* Each downgrading flag lowers the tier one step: **NEWS_DRIVEN** (≥ 3 headlines in 3 days *and* at
  least twice this stock's usual count), **EVENT** (a scheduled market event from the F&O event
  calendar before the next session), **RESULTS_PENDING** (a quarter has ended and its results are not
  filed yet, within the SEBI window).
* Blocking flags force WAIT: **STALE_DATA**, **CIRCUIT** (last session moved ≥ 9.5%), **ILLIQUID**.
* Informational flags: **HIGH_VOLATILITY**, **FUNDAMENTALS** (balance-sheet cautions).
* BUY = direction up with tier HIGH or MEDIUM. AVOID = direction down with tier HIGH or MEDIUM; the
  engine never shorts. Everything else is WAIT — a valid answer.

## Pushing accuracy honestly: confidence bins and the plan-rule grid

Two tables on the tab answer "how high can the hit rate go, and at what price":

* **Accuracy by confidence** (`CONF_BINS`): every walk-forward session is binned by
  max(P(up), 1 − P(up)) in 0.50–0.55, 0.55–0.60, 0.60–0.65, 0.65–0.70, 0.70+. Acting only on the
  strongest calls is the one legitimate way to raise a measured hit rate; the share column shows how
  few sessions qualify. The live counterpart bins stored forecasts by their stated probability once
  they are scored. The tab's confidence filter applies the same cut to today's calls.
* **Plan rule design** (`PLAN_RULES`): on the same UP calls, seven target/stop rules are evaluated
  side by side (exit at close; target at the median / 75th / 90th percentile of the similar
  sessions' next-day high; stop at the 10th or 25th percentile of their low). A smaller target with a
  wider stop produces a higher hit rate and a worse net return. The grid shows both columns so a
  "90% hit rate" is always read next to what it costs after intraday charges.

Neither table changes the call. They exist so the trade-off is visible and no accuracy figure can be
quoted without its sample size, interval and net return.

## Company fundamentals

`ingest_fundamentals` stores quarterly (3M) and annual (12M) statements per stock from the Yahoo
Finance fundamentals time-series endpoint (reported values; **development source**, not licensed for
redistribution — same caveat as prices). `summary()` derives revenue and net-income growth, margins,
return on equity (TTM), debt/equity, net debt/EBITDA, interest cover, current ratio, P/E, P/B,
cautions and strengths, and the results-pending window. Bank-type companies skip the leverage
cautions. Fundamentals are **context and flags**, not model inputs: the filing history is far shorter
than the price history and balance sheets have no measurable power over the next session.

## Honest limits

Next-session returns are mostly noise. A good result is a direction hit rate a few points above the
base rate with positive Brier skill; the 80% range should cover about 80% of outcomes. The first real
run (2 Dec 2026, 16 app stocks) gave hit rates of 43–60% against base rates of 43–56%, with skill
between −2.7% and +3.1%, and the one-session plan rule roughly break-even after intraday charges. Every
stock came out WAIT. Nothing here promises a profit, and the page says so.

## Operating it

```
python manage.py ingest_fundamentals --market IN --max-age-days 7   # statements older than a week
python manage.py forecast_next_session --market IN --universe all   # score yesterday, forecast tomorrow
```

`scripts/daily-picks/run.ps1` runs both after the close (step 6/6). The Quant Lab tab shows the latest
stored session, lets an admin press **Compute now** for the app stocks, and lists earlier sessions
with their realised outcomes. Forecasts are never overwritten; a session is forecast once per stock.
**Download report** saves the table exactly as filtered on screen (universe, Buy / avoid filter, minimum
confidence) as a UTF-8 CSV named `trdomode-next-session-<as-of>-<universe>[-filter][-confNN].csv` in the
browser's download folder: one row per stock with close, P(up), call and tier, expected open / close with
80% ranges, entry / stop / target, quantity and capital from the risk profile, the stock's own measured
record, flags, scheduled events, the explanation and, once the session has closed, the realised outcome.

API: `GET /api/v1/quant/forecast?market=IN&universe=app|all[&as_of=]`,
`GET /api/v1/quant/forecast/<symbol>`, `GET|POST /api/v1/quant/forecast/runs` (POST admin-only).

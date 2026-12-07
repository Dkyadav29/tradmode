# AI Model Monitoring API (Super Admin only)

Backend app: `backend/apps/aimonitor` · Frontend page: `/admin/ai-monitor` (`src/pages/AIMonitor.tsx`)

## Access

| Caller | Result |
|---|---|
| Not signed in | `401` |
| Signed-in user (any role other than Super Admin, including Admin / `is_staff`) | `403 Forbidden` + `aimonitor.denied` audit-log entry |
| Super Admin (`is_superuser = True`) | `200` |

TrdoMode has two staff roles: **Admin** (`is_staff`) and **Super Admin** (`is_superuser`). Only the Super Admin can use this module. The check is enforced on every endpoint by `IsSuperAdmin` (`apps/aimonitor/views.py`); the frontend additionally hides the sidebar entry and the page for everyone else (`user.isSuperAdmin` in `/auth/me`).
Django admin shows the three tables read-only, to superusers only.

Make someone Super Admin: `manage.py createsuperuser`, or in `/admin` → Users → tick *Superuser status*.

## Data flow

```
After 16:00 IST  scripts/daily-picks/run.ps1
                   → existing models (src/lib/models.ts) forecast 5/10/20 sessions for every stock
                   → manage.py record_predictions picks.json   (Prediction rows, append-only)
                   → manage.py evaluate_predictions             (PredictionEvaluation rows, append-only)
Every trading day  market feed end-of-day step (apps/trading/feed.py, 16:00 IST)
                   → evaluate_pending(): scores predictions whose horizon has passed
```

No prediction engine is duplicated: the backend stores and scores what the app's own model code produced.
The project has no Celery; scheduling uses the existing market-feed worker (`run_market_feed` or the in-process feed of `runserver`), the same place the end-of-day price ingest runs.

### Records are never overwritten

- `Prediction` is unique on (market, date, symbol, model, horizon). Re-recording the same day skips existing rows (`skipped` count) instead of replacing them.
- `Prediction`, `PredictionEvaluation` and `PredictionRun` reject `save()` on existing rows, `delete()`, and queryset `update()` / `delete()`.
- Each recording, evaluation batch, export and denied access attempt is written to the append-only `AuditLog`.

### How a prediction is scored

| Field | Rule |
|---|---|
| Entry | Close on the forecast date. Stocks without a fresh bar that day are not recorded. |
| Stop-loss / target | 2×ATR against / 3×ATR in the predicted direction (same levels as the Trade Setup rule). |
| Exit | Close of the `horizon`-th completed session after the forecast date (provisional intraday bars are ignored). |
| Correct | UP and the stock rose, or DOWN and it fell. |
| Follow-the-call return | +stock return for UP, −stock return for DOWN. |
| First hit | Whether target or stop traded first; if both fall inside one daily bar, the stop is counted first. |

## Endpoints

Base: `/api/v1/admin/ai-monitor/` · Auth: `Authorization: Bearer <access token>`

### Filters (all endpoints except `runs`)

| Param | Example | Meaning |
|---|---|---|
| `from`, `to` | `2026-11-01` | Forecast date range (inclusive) |
| `symbol` | `TCS` | One stock |
| `model` | `ensemble,knn` | `ensemble`, `knn`, `ridge`, `logistic`, `regime`, `monte-carlo`, `base-rate` |
| `direction` | `UP` | `UP` or `DOWN` |
| `status` | `PENDING` | `PENDING`, `COMPLETED`, `CORRECT`, `INCORRECT` |
| `horizon` | `5,20` | 5, 10 and/or 20 sessions |

### `GET summary`
Model-wise metrics overall and per horizon, health verdict, and comparison. (Example shape; the numbers are illustrative.)

```json
{
  "totals": { "total": 8568, "up": 6100, "down": 2468, "completed": 2856, "pending": 5712, "correct": 1460, "incorrect": 1396,
              "accuracy": 0.511, "baselineAccuracy": 0.53, "edge": -0.019, "pValue": 0.97, "avgActualReturn": 0.004,
              "avgSignedReturn": 0.001, "winRate": 0.51, "lossRate": 0.49, "profitFactor": 1.03, "maxDrawdown": -0.08,
              "stopHitPct": 0.21, "targetHitPct": 0.17, "rangeCoverage": 0.79 },
  "models": [{ "model": "ensemble", "label": "Ensemble", "isBaseline": false, "overall": { ... },
               "byHorizon": { "5": { ... }, "10": { ... }, "20": { ... } },
               "trend": { "recent": 0.52, "previous": 0.55, "change": -0.03, "declining": false },
               "health": { "label": "No proven edge", "level": "warn", "reason": "..." } }],
  "comparison": { "best": "regime", "worst": "ridge", "beatBaseline": [], "belowBaseline": ["ridge"], "profitable": ["regime"],
                  "declining": [], "needsRetraining": ["ridge"], "minSamples": 50, "rankedBy": "..." },
  "range": { "from": "2026-11-25", "to": "2026-12-20" }
}
```

Health labels: `Not enough data` (< 50 completed), `Beats baseline` (edge > 0 **and** luck chance < 5% **and** profit factor > 1 **and** not declining), `Needs retraining` (below baseline with ≥ 100 completed, or declining with profit factor < 1), `Declining`, `Below baseline`, `No proven edge`. Accuracy alone never earns `Beats baseline`.

Metric definitions: *baseline accuracy* = always calling the more common direction on the same stock-dates; *luck chance* = binomial probability that a no-skill model scores at least this well; *profit factor* = sum of positive follow-the-call returns ÷ sum of negative ones; *max drawdown* = compounding the mean follow-the-call return of each forecast date (holding periods overlap, so this indicates loss streaks rather than a tradable equity curve); *trend* = accuracy of the last 30 days of forecast dates vs the 30 days before (declining = drop ≥ 5 points with ≥ 30 evaluations in each window).

### `GET predictions?page=1&pageSize=100`
Prediction history with evaluation (newest first, max 500 per page): `{ count, page, pageSize, results: [{ asOf, symbol, model, horizon, direction, probUp, median, p10, p90, entry, stopLoss, target, status, exitDate, exitPrice, actualReturn, signedReturn, correct, stopHit, targetHit, firstHit, insideRange, evaluatedAt }] }`

### `GET stocks`
Stock-wise performance for the current filters: `{ results: [{ symbol, total, completed, accuracy, baselineAccuracy, avgActualReturn, avgSignedReturn, profitFactor, ... }] }`

### `GET runs`
Recording log: `[{ id, market, asOf, source, createdAt, stocks, created, skipped }]`

### `GET export?format=xlsx|csv`
Same filters. `csv`: one row per prediction. `xlsx`: sheets *Model summary*, *By horizon*, *Predictions*, *Comparison*. Up to 200,000 rows. Every export is audit-logged.

## Commands

```powershell
cd backend
.\.venv\Scripts\python.exe manage.py record_predictions ..\reports\daily-picks\work\picks.json   # after 16:00; --force to record an unfinished session
.\.venv\Scripts\python.exe manage.py evaluate_predictions                                       # also runs automatically at the feed's end-of-day step
.\.venv\Scripts\python.exe manage.py test apps.aimonitor
```

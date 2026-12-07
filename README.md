# TrdoMode — Paper Trading & Historical Analysis

A trading workspace for Indian equities with a React + TypeScript frontend and a Django backend (`backend/`). It has two modes:

- **Manual Trading**: an interactive candlestick chart and an order ticket supporting market, limit and stop-loss orders, for delivery or intraday. It shows itemised Indian equity charge estimates and risk-to-reward, asks for confirmation, and records each trade in a server-side paper-trading ledger.
- **AI Historical Analysis**: a transparent nearest-neighbour search. It compares a proposed trade with the stock's most similar past setups and reports what followed: returns, drawdowns and how the benchmark moved. Results always show sample sizes and uncertainty, and the page says plainly when there is not enough data.

Also included: dashboard, markets, screener, portfolio, trade journal with thesis-vs-outcome review, backtesting, risk analysis, reports (CSV export), and settings.

**Two markets:** a top-bar switch moves between **India** (NSE/BSE, ₹, IST) and the **US** (NYSE/Nasdaq, $, ET), each with its own prices, calendar, charges, news and paper account.

**AI model types:** seven models on the AI Analysis page: k-NN, ridge and logistic regression, regime, Monte Carlo, ensemble and a base-rate baseline. Each is scored by walk-forward testing.

**Quant Lab (server-side research engine, `backend/apps/quant`):**
- **Research cycle.** It samples untested candidates from about 2,090 combinations of 11 hypothesis families: trend, momentum, breakout, volatility compression, mean reversion, relative value against a cointegrated sector peer (Engle–Granger screen), volume, cross-sectional rotation and a walk-forward **ML-ranked rotation** (ridge / lasso / random forest / gradient boosting on 19 cross-sectional alpha factors, re-fitted at every rebalance with an embargo). Each candidate also gets risk overlays (regime filter, ATR stop, time stop).
- **Backtests.** Fills are at the next open, with real charges, slippage plus impact, partial fills and gap-through stops. Delisted and suspended stocks are included when they have history.
- **Validation and the registry.** Candidates are validated with 4-fold walk-forward on the first 70% of history and an untouched 30% holdout. They must pass 14 gates, including a deflated Sharpe that counts every experiment ever run, at least 252 backtest sessions per free parameter and a cap on the longest drawdown. Each experiment also reports Kelly leverage, information ratio, mean-reversion half-life, year-by-year / month-by-month returns, the family's probability of backtest overfitting (CSCV), the minimum backtest length for the number of trials and Bayesian posteriors of the holdout Sharpe and win rate. Every experiment is stored permanently, including rejected ones.
- **Promotion.** Validated strategies need admin approval, and versions support rollback.
- **Position sizing.** Every decision carries a Kelly-based size next to the fixed risk-per-trade limits: the strategy's out-of-sample per-trade Kelly fraction × your Kelly fraction (default 0.5, half-Kelly), capped by the worst historical trade against your daily-loss limit. Mean-reversion plans use the Ornstein–Uhlenbeck half-life as their holding horizon. The Strategies tab shows a multi-strategy Kelly allocation (F* = C⁻¹M) across active strategies, advisory only. Stocks below ₹20 (US: $5) are blocked. The methodology follows Chan, *Quantitative Trading*; see `docs/quant-lab-chan-checklist.md`.
- **Decisions.** The decision engine is deterministic and never places orders. It outputs BUY, SELL or WAIT with a full priced plan, and any regime, freshness, conflict or risk-limit check can force WAIT. Decisions are scored afterwards (Brier score and calibration bins), and stage latency is reported as P50, P95 and P99.
- **Next session.** After the close, an ensemble of six models (k-NN, ridge, lasso, logistic, regime buckets, gradient-boosted trees) plus the base rate gives every stock a probability of closing higher next session, an expected open and close with 80% ranges, one-session plan levels and a BUY / AVOID / WAIT call with a confidence tier. Each stock carries its own 120-session walk-forward record (overall and per model), and every stored forecast is scored after the next session closes; the page headlines only that measured accuracy. News bursts, scheduled events, pending quarterly results and balance-sheet cautions (from stored company fundamentals) appear as flags. See `docs/next-session-forecast.md`.
- **ML lab.** Studies from Jansen, *Machine Learning for Algorithmic Trading* (2nd ed.), run on the stored data and kept on record: alpha-factor evaluation, a model zoo under purged cross-validation, portfolio optimisation (min-variance, risk parity, HRP) with a tear sheet, GARCH / ARIMA, PCA risk factors and clustering, Johansen and Kalman pairs, Bayesian Sharpe ratios, news-text sentiment and topics, MLP / CNN / LSTM / autoencoders, GAN synthetic series and a Q-learning / DQN agent. Everything is pure Python (`backend/apps/quant/ml`). See `docs/ml4t-integration.md`.

**Broker Accounts:** connect your own Zerodha, Upstox, Dhan or Alpaca account to sync funds, holdings and orders. Optional live orders are off by default and have to be explicitly enabled, with value and daily limits and a kill switch. Users register and sign in, and orders, journal notes, watchlist, charge rates and risk thresholds are stored per account on the server.

**Live F&O layer (`backend/apps/fno`, admin-only):** the production execution layer specified in `docs/fno-live-brd-v2.md`: NSE contract master with the January-2026 lot sizes, premium-based F&O cost engine, 0.5% / 1.5% / 4% risk vetoes, broker basket-margin and 50:50 cash check, a strict seven-step signal-to-order pipeline, an order gateway with a hard-coded 9 orders/second cap, a gateway-level kill switch with a logged drill, entry-fixed exit policy, staged model rollout (shadow → 25% → full) and gate-to-gate deployment phases. Every order stage is written to an immutable, hash-chained record. Nothing is sent to a broker until deployment phase 3 and only through the pipeline (`docs/fno-implementation-map.md`). Admins operate it from **Live F&O Control** (`/admin/fno`): configure the veto parameters with a logged approval note, register the Algo ID and hosting, pass phase gates and sign-offs, manage model rollouts, run signals through the pipeline (dry run or, from phase 3, live after a typed confirmation), manage exit plans, load the contract master and event calendar, and inspect the execution log.

> **Paper trading only.** Prices are real NSE/BSE exchange data, fetched by the backend. Orders are simulated by the server; the equity engine never sends anything to a broker or exchange, and the F&O layer stays in dry-run mode until an admin advances the deployment phase. Nothing here is investment advice.

## Quick start (development)

Requirements: Node 18+ and Python 3.12+.

**One click (Windows, after the one-time setup below):** double-click `start.cmd`. It checks the MariaDB service, starts the backend
(API + market feed) on :8000 and the Vite frontend on :5173, each in its own window, and opens the app. `start.cmd prod` builds the
frontend and serves everything from :8000. `stop.cmd` stops both servers. Details: `scripts\dev\start.ps1`.

```bash
# 1. Backend: API on http://127.0.0.1:8000
cd backend
pip install -r requirements.txt
cp .env.example .env               # set DJANGO_SECRET_KEY
python manage.py migrate
python manage.py createsuperuser   # admin login for /admin
python manage.py setup_trdomode    # instruments, charge schedule, ~6y daily + 7d 1-minute history
python manage.py runserver        # also runs the market feed (prices, fills, news) in-process

# 2. Frontend: http://localhost:5173 (Vite proxies /api to :8000)
npm install
npm run dev
```

**Single-origin mode.** Run `npm run build`, then `python manage.py runserver`. Django then serves the built site and the API together on :8000. For production, use `docker compose up -d --build`; see `docker-compose.yml` and `backend/README.md`.

| Command | What it does |
| --- | --- |
| `npm run build` | Type-check and build the frontend to `dist/` |
| `npm run parity:fixtures` | Regenerate the TS→Python parity fixtures used by the backend tests |
| `python manage.py test apps` | Backend test suite (auth, orders, matcher, parity, quant) |
| `python manage.py load_index_universe --index nifty500` | Add NSE index constituents as the Quant Lab research universe (daily bars only, no live ticks or browser download); then run `ingest_history` |
| `python manage.py run_research --budget 60` | One research cycle (also startable by an admin from Quant Lab → Research) |
| `python manage.py ml_study --kind factors` | Run one ML lab study (`factors`, `models`, `portfolio`, `volatility`, `risk_factors`, `pairs_kalman`, `bayes`, `text`, `deep`, `synthetic`, `rl`; `--param key=value`) and print its tables |
| `python manage.py evaluate_decisions` | Score past BUY decisions against later prices (run daily after the EOD ingest) |
| `python manage.py forecast_next_session --universe all` | Score yesterday's next-session forecasts and forecast the next session for every stock (Quant Lab → Next session) |
| `python manage.py ingest_fundamentals --max-age-days 7` | Refresh quarterly/annual statements and valuation ratios for the app + research universe |
| `python manage.py profit_frequency` | Per-stock profit frequency across every recorded call (next-session plans, AI predictions, quant decisions) with the stock's own base rate; CSV/JSON/MD under `reports/nightly/<date>/` |
| `powershell -ExecutionPolicy Bypass -File scripts/nightly/run_all.ps1` | The whole system every night: prices, fundamentals, news, data quality, every AI model on every stock, next-session forecast, decision scan, research cycle, ML lab studies, monitoring, profit-frequency report. `scripts/nightly/register_task.ps1` schedules it daily at 20:00. See [docs/nightly-run.md](docs/nightly-run.md) |

## Stack

**Frontend:** React 18, TypeScript, Vite 5, Tailwind CSS 3, lightweight-charts 4, Recharts 2, Zustand, React Hook Form + Zod, React Router 6.

**Backend:** Django 5.2, Django REST Framework, SimpleJWT, WhiteNoise. The database is SQLite in development and PostgreSQL 16 + TimescaleDB in production. Redis is optional, for shared cache and rate limits. See [backend/README.md](backend/README.md).

## Project layout

```
backend/            Django API (accounts, marketdata, trading, core) — see backend/README.md
src/
  api/              HTTP client (JWT + refresh) and response types
  components/auth/  Sign-in / registration and the gate that loads session + market data
  data/
    bootstrap.ts    Loads the market dataset from GET /api/v1/market/bootstrap
    provider.ts     Market-data access layer the UI reads (filled by bootstrap.ts)
    stocks.ts       Instrument universe (from the backend instrument master)
    calendar.ts     Session calendar + exchange holidays (from the backend)
    news.ts         News accessors — empty until the licensed feed (phase 2)
  lib/              charges, portfolio ledger, analysis, backtest, risk, indicators
  store/            Zustand store: UI prefs locally; orders/settings via the API
  pages/            One file per route
scripts/parity/     Runs the TS charge/ledger code to produce backend parity fixtures
docs/               Architecture, BRD, user manual (user-manual.html) and per-module SOPs (sop.html)
```

## How the key pieces behave

**Market data.** The backend ingests daily and 1-minute bars from a swappable source adapter (`MARKET_DATA_SOURCE`). At sign-in the browser loads every instrument's history in one gzip-compressed request, aligned to a single session calendar. The analysis, backtest, screener and risk modules then run locally on that data. Every price block shows its provenance: **Delayed** means the feed refreshed within the last few minutes during market hours, and **Stored** means the server's last update, with its timestamp.

**Fills (server-side).**
- A market order fills at the latest stored price. During market hours the server first refreshes that price if it is older than 90 seconds.
- A marketable limit order fills the same way. Any other limit or stop-loss order rests as `OPEN`; the feed worker fills it from 1-minute bars once the price crosses, and cancels it at the end of its session (DAY validity).
- Orders carry an idempotency key, so a retry never creates a duplicate. Every state change is written to an append-only `OrderEvent` log.
- Short selling is not simulated.

**Charges.** Admins manage a versioned default charge schedule in `/admin`, and users may save their own rates under Settings. The server computes charges on every order using a Python port of `src/lib/charges.ts`. Parity tests confirm both versions give identical results on 11,000+ generated orders. The defaults are illustrative; check them against your broker's current schedule before relying on them.

**P&L.** Positions use weighted-average cost per symbol and product. Buy-side charges stay with the position and are released proportionally on each partial exit, so realised P&L is net of all charges.

**Historical analysis.**
- Features for the buy date use only data available on that date.
- Candidate matches must have their entire holding window end before the buy date.
- Results show the sample size, a bootstrap interval for the median, and notes on possible bias. Frequencies are described as observations, never as probabilities.

**Live updates.** While the app is open it polls `GET /api/v1/market/latest`: every minute during market hours, every 5 minutes otherwise, and again whenever the tab regains focus. Each poll merges new prices, 1-minute bars, news and order fills into the page without a reload.

**Intraday (MIS).** MIS orders are accepted only from 09:15 to 15:20 IST. At 15:20 the server cancels any pending MIS orders and squares off open MIS positions at market.

**News.** Real headlines come from Google News RSS: the headline, publisher, time and link only. They are mapped to the stocks they mention and to the first session the market could react; after-close items map to the next session. Category and sentiment are assigned by keyword rules, marked "auto-tagged" in the UI. Claude-based tagging is planned for phase 2 (module M9).

## Data notes

- Daily history covers about 6 years; 1-minute bars cover the last 5 sessions shown. Timestamps are in IST.
- Prices are split- and bonus-adjusted; dividends are not adjusted. Corporate actions come from the source.
- The development source is the Yahoo Finance chart API. It is **not licensed for showing exchange data to other users**. A public launch needs a licensed vendor and display approval (see `docs/backend-architecture.html` §5).
- Load the official NSE holiday list every year: `python manage.py load_holidays holidays.csv`.

# TrdoMode backend (Django)

This is Phase 1 ("Foundation") of `docs/backend-architecture.html`: modules M2 auth & accounts, M3 instruments & history, M4 the paper-trading engine, and the API side of M5. It is built with Django and Django REST Framework, as an alternative to the FastAPI suggested in the doc.

## Apps

| App | Responsibility |
| --- | --- |
| `apps.accounts` | Email/password users (JWT access 15 min + rotating refresh 7 d, blacklist on logout), paper `Account` (starting cash, ledger epoch, risk thresholds, charge override, watchlist, privacy consent), account deletion |
| `apps.marketdata` | Instrument master, `DailyBar`, `MinuteBar`, corporate actions, holidays, `SyncRun` log; source adapters (`sources/yahoo.py`, `sources/kite.py`); ingest + aligned dataset |
| `apps.trading` | Charge schedules, `Order` + append-only `OrderEvent`, charges/ledger ports of the TS code, order engine (idempotent placement, matcher, DAY expiry), feed worker |
| `apps.core` | Immutable `AuditLog`, uniform error format, health check, SPA serving |
| `apps.brokers` | Broker connections (Zerodha, Upstox, Dhan, Alpaca): encrypted credentials, OAuth callback, sync, gated live orders (`LiveOrder`), basket-margin / funds-detail / pending-order helpers for the F&O layer |
| `apps.fno` | Live NSE F&O execution layer built to `docs/fno-live-brd-v2.md`: contract master + NSE lot table, premium-based cost engine, sizing and risk vetoes, broker basket-margin + 50:50 cash check, seven-step pipeline, order gateway with the hard-coded 9/s OPS cap, gateway kill switch + drill, entry-fixed exit policy, staged rollout, deployment phases, hash-chained `ExecutionRecord`. See `docs/fno-implementation-map.md` |

## API (`/api/v1`, JSON, `Authorization: Bearer <access>`)

| Method & path | Purpose |
| --- | --- |
| `POST auth/register` · `auth/login` · `auth/refresh` · `auth/logout` · `auth/password` | Session management |
| `GET · PATCH · DELETE me` | Profile; delete requires the password |
| `POST account/reset` | Start a fresh paper ledger (old orders kept for audit) |
| `GET market/bootstrap` | Instruments, aligned daily bars, recent 1-minute bars, holidays, news, source/as-of |
| `GET market/latest?version=&newsSince=` | Incremental update (last 2 sessions, latest 1-minute session, new news) |
| `GET news?symbol=&category=&from=&to=` | Tagged headlines |
| `GET market/status` · `instruments?q=` · `quotes?symbols=` · `candles/{symbol}?tf=&interval=` | Market data |
| `GET · POST orders` · `GET · DELETE orders/{id}` | Place (needs `clientOrderId`) / list / inspect with events / cancel |
| `GET portfolio` · `portfolio/history` | Holdings, cash, P&L; equity curve |
| `POST charges/estimate` | Itemised charges for one or more legs |
| `GET journal` · `GET · PATCH journal/{id}` | Trade reviews |
| `GET · PUT · DELETE settings/charges` · `GET · PUT settings/risk` · `settings/preferences` | User settings |
| `GET admin/market/status` · `POST admin/market/sync` | Admin only (403 for users) |
| `GET health` | Liveness + DB check |
| `GET markets` · any market endpoint `?market=IN\|US` | India and US markets: separate data, calendar, paper cash (`startingCashUsd`), charges |
| `GET brokers/catalog` · `GET · POST brokers` · `POST brokers/{id}/sync` · `POST brokers/{id}/live` · `POST brokers/{id}/orders` | Broker connections; live orders need `live` enabled (password + typed phrase + limits) and `confirm: true` |
| `GET fno/status` · `fno/config` · `fno/vetoes` · `fno/contracts` · `fno/registrations` · `fno/killswitch` · `POST fno/evaluate` · `POST fno/submit` · `fno/records` · `fno/events` · `fno/rollouts` · `fno/phases` · `fno/exits` | Live F&O layer (admin-only mutations). `evaluate` runs the full pipeline as a dry run; `submit` is the live path and is refused (422 + veto code) unless the deployment phase, rollout stage, kill switch, margin, OPS cap and session checks all pass |

Errors always look like `{"error": "...", "code"?, "details"?}`. Business-rule rejections such as insufficient cash return HTTP 422, and the rejected order is still stored.

## Operations

```bash
python manage.py setup_trdomode              # first run: seed + full data load
python manage.py ingest_history [--full]     # EOD history (incremental; auto-reloads after a new split)
python manage.py ingest_intraday --days 7    # 1-minute bars
python manage.py ingest_news --days 30       # headlines (Google News RSS) + rule-based tags
python manage.py run_market_feed             # worker: 60 s polling in market hours, matcher, MIS square-off 15:20, DAY expiry, news every 15 min, EOD ingest 16:00 IST
python manage.py run_market_feed --once      # one cycle (for cron / Task Scheduler)
python manage.py load_holidays nse-2027.csv  # columns: date,name — official NSE list
python manage.py fno_seed                    # F&O layer: NSE lot-size table, phase gates, config, armed kill switch
python manage.py fno_load_contracts instruments.csv   # F&O contract master from the exchange / Kite instruments file
python manage.py fno_killswitch_drill --operator admin@example.com --registration 1   # logged drill (BRD §1.3)
python manage.py fno_exit_sweep [--dry-run]  # evaluate open exit plans against broker prices
python manage.py test apps                   # tests (includes TS↔Python parity on 500 sequences)
python manage.py profit_frequency            # per-stock profit frequency across every recorded call -> ../reports/nightly/<date>/
powershell -ExecutionPolicy Bypass -File ../scripts/nightly/run_all.ps1   # the whole system every night (docs/nightly-run.md); register_task.ps1 schedules it
```

In development, `runserver` runs the feed as a background thread (`MARKET_FEED_IN_WEB=true`). In production set `MARKET_FEED_IN_WEB=false` and run exactly **one** feed worker. Web processes only read market data, except for a single-symbol price refresh just before a market order fills.

## Market data sources

- `yahoo` (default) is the public Yahoo Finance chart API. Use it only for development and personal use: it is unofficial and not licensed for redistribution.
- `kite` is Zerodha Kite Connect. It needs `KITE_API_KEY` and a daily `KITE_ACCESS_TOKEN`, and the data is for the account holder only. This adapter has not been exercised without credentials.
- For a public launch, add a licensed-vendor adapter by implementing `MarketDataSource` in `apps/marketdata/sources/`.

## Not in Phase 1 yet

- M1 infrastructure: Terraform/AWS, CI/CD, Secrets Manager, Sentry and OpenTelemetry. `docker-compose.yml` and the `Dockerfile` are provided but have not been run.
- An OIDC provider and MFA. Auth is Django's own password hashing plus JWT.
- TimescaleDB hypertables and continuous aggregates. Bars are stored in plain tables and aggregated in Python.
- WebSocket streaming (M6). The browser polls once a minute instead.
- Scheduled results dates and market caps: these need a licensed corporate-data feed, so they are blank until one is connected. Market cap can be entered per instrument in /admin.
- Claude news tagging and explanations (M9/M10). News currently uses keyword rules.

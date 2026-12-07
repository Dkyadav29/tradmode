# Live F&O BRD v2.0 — implementation map

Where each requirement of `docs/fno-live-brd-v2.md` lives in `backend/apps/fno`, how it is tested, and what still has to be provisioned outside the code before the system may go live. Status legend: **code** = implemented and tested here; **provisioning** = needs an external party (broker, exchange, data vendor); **manual gate** = a human records the evidence through the API.

The layer sends nothing to a broker until all of these are true: deployment phase ≥ 3, the model version has a rollout in PARTIAL or FULL stage, the broker connection has live orders enabled, an admin posts to `/api/v1/fno/submit` with `confirm: true`, and the full seven-step pipeline passes. Today the deployment phase is 0 and the global kill switch is armed.

## 1. Regulatory and infrastructure baseline

| BRD | Implementation | Status |
|---|---|---|
| 1.1 Broker-hosted / broker-integrated hosting, static IP, OAuth + 2FA, daily session expiry | `AlgoRegistration` records hosting kind, static IP and the whitelisting / 2FA-test timestamps. `OrderGateway.check_algo` rejects `independent_vps` (S13); `check_session` rejects when the IP is not whitelisted or the broker session was not opened today IST (V10). Broker login stays the existing OAuth flow in `apps.brokers`. | code + **provisioning** (hosting surface, static IP whitelisting at the broker) |
| 1.2 Algo ID on every order; hard client-side OPS cap 9/s, rolling window with safety margin, at the gateway | `ops.OPS_CAP = 9` is a module constant; `OpsLimiter` measures a 1.1 s rolling window per segment and refuses construction with a higher cap. `OrderGateway.release` takes the slot only after every other veto passes and attaches `tag=algo_id`. | code + **provisioning** (exchange Algo ID) |
| 1.3 Kill switch: cancel pending + reject incoming at the gateway; drill logged before the first live order | `killswitch.trigger` flips the gate first, cancels every pending order carrying the Algo tag through the broker adapter, turns `live_trading` off and revokes the broker session token so a runaway process cannot re-enter. `run_drill` records time, operator, pending cancelled and the post-trigger V01 rejection in `KillSwitchDrill`. Command: `manage.py fno_killswitch_drill --operator <email> --registration <id>`. | code (the broker-side kill switch in the broker's console remains a manual emergency step) |
| 1.4 Immutable per-order audit: signal ts, model version, feature hash, order params, broker ack, fill, rejection reason | `ExecutionRecord` (append-only, SHA-256 hash chain, `audit.verify_chain`). Stages SIGNAL / SHADOW / VETO / RELEASED / ACK / REJECTED / FILL / EXIT / KILL. | code |

## 2. Contract specifications

| BRD | Implementation | Status |
|---|---|---|
| 2.1 Index lots from NSE FAOP70616 (65 / 30 / 60 / 120 from the Jan-2026 series); lot read from the contract master at order construction | `LotSizeRevision` seeded by `contracts.seed_lot_revisions`; `Contract` master loaded from the exchange / Kite instruments file (`manage.py fno_load_contracts`). `construct_orders` reads `lot_size_for(symbol)` from the DB at construction; `verify_order_lot` re-reads at release and rejects mismatches and stale masters (V06). | code + **provisioning** (load the live contract master; the Kite dump needs an API session) |
| 2.2 Front-week / front-month only; expired or non-tradable series rejected before the broker | `contracts.validate_contract` (S04) in pipeline step 1. | code |

## 3. Margin, sizing, capital

| BRD | Implementation | Status |
|---|---|---|
| 3.1 SPAN + ELM + exposure funded before release; short option legs hedged at entry | Broker basket margin is the source of truth (`margin.BrokerMarginSource`: Zerodha `/margins/basket`, Upstox `/charges/margin`, Dhan `/margincalculator`). The local SPAN/ELM estimate (`estimate_margin`, 2% / 3.5% ELM, +2% expiry-day index short option) is used only for Phase-1 reconciliation. Naked short option legs are rejected (S11) and hedge legs are released first. | code + **provisioning** (broker credentials with margin endpoints) |
| 3.2 50:50 cash rule, both total and cash component, basket-margin API before release, no stale cache | `margin.pre_trade_check`: V03 on total or cash-component shortfall, V04 on post-trade cash ratio; every call hits the broker; the gateway refuses a quote older than `margin_quote_max_age_sec` (S08). A missing margin source is a veto, never an estimate, in live mode. | code |
| 3.3 Lots = floor(Capital × 0.5% / LossPerLot); 1.5% daily loss; 4% heat; no override without logged named approval | `sizing.loss_per_lot`, `lots_for`, `risk_vetoes` (S03). Parameters live in `FnoConfig` and change only via `FnoConfig.apply_change` (admin approver + note, logged in `ConfigChange`); `/admin` shows them read-only. | code |

## 4. Signal-to-order pipeline

`pipeline.run` executes the seven steps in order and stops at the first failure; the margin API is not called unless steps 1–3 passed (tested: `test_micro_veto_happens_before_any_margin_call`).

| Step | Implementation | Veto codes |
|---|---|---|
| 1 Signal gate | `step1_signal_gate`: regime confidence, directional probability, meta-model viability after costs, contract/series validation, hedge check | S01, S04, V06, S11 |
| 2 Participation | `step2_micro_gate` on a `MicroSnapshot` (strike-level OI above/below spot with session-open OI, breadth, divergence). No snapshot = refuse. | V07, V08, S05, S10 |
| 3 Event / volatility | `events.blackout_event`, `adjusted_vix` (VIX × (1 + weight) in the 3 sessions before), `volatility_gate` (reduce within 10% above band, veto beyond) | V05, S02 |
| 4 Sizing + margin | `step4_size_and_margin`: phase/rollout multiplier, sizing, daily-loss/heat vetoes, broker basket margin + cash ratio | S03, S06, S07, S08, V03, V04 |
| 5 Gateway preflight | `OrderGateway.preflight`: kill switch, rolling OPS, Algo ID, hosting, static-IP / daily 2FA session | V01, V02, V09, V10, S13 |
| 6 Construction + release | `construct_orders` (lot from master now, hedges first), latency limit, `OrderGateway.release` (re-checks, consumes the OPS slot, tags Algo ID, one send) | S12, V02, V06 |
| 7 Ack / fill | ACK or REJECTED record per leg; `ExitPlan` created on the acked quantity; no automatic retry loop (`_retry_check`: one re-attempt only for transient vetoes after the cooldown) | S09 |

The strike-level OI snapshot, breadth and the cash-vs-futures divergence score are **inputs** the caller supplies from a licensed option-chain / positioning feed; `OiSnapshot` stores collected OI for audit. Without that feed the micro gate vetoes every signal (V07), which is the BRD's intended behaviour when participation is unresolved. **Provisioning.**

## 5. Exit policy

`exits.create_plan` fixes stop and target at fill time; `ExitPlan.tighten` only tightens; the time stop is set from the strategy's maximum holding sessions; short option legs get `expiry_force_close_at` = expiry day 14:30 IST (`FnoConfig.expiry_force_close_time`) unless the strategy is a validated expiry-day hold. `submit_exit` goes through the same gateway (OPS cap, kill switch); with the switch triggered the plan becomes MANUAL for the risk owner. `manage.py fno_exit_sweep` evaluates open plans against broker last prices. **Code.** The training/validation of a learned exit policy is outside this layer; the layer enforces the entry-fixed contract whatever produced the levels.

## 6. Cost model

`costs.FO_DEFAULT_CHARGE_CONFIG` holds the FY 2026-27 schedule (futures on notional, options on premium, GST on brokerage + exchange + SEBI). An admin `ChargeSchedule` with segment `FO` overrides it. `net_expected_return` gives the viability check the meta-model must pass. **Code.**

## 7. Self-learning rollout

`rollout.create` applies the anti-catastrophic-forgetting gate (prior-regime metrics vs thresholds; failing = REJECTED, never current). Stages SHADOW (≥ 5 sessions, expectancy within the 90% CI, no gate breach) → PARTIAL at 25% (≥ 10 sessions and ≥ 20 trades, no kill-switch trigger, no margin breach) → FULL; `weekly_review` rolls back after two consecutive negative deflated weeks and restores the previous version. The pipeline multiplies size by `min(phase multiplier, stage multiplier)` and refuses live orders for SHADOW / rolled-back / unknown versions (S06). **Code.** Hooking the weekly retrain and drift detection (PSI, IC decay) to `rollouts` is the Quant Lab's job and is not wired yet.

## 8. Deployment roadmap

`phases.PHASES` encodes the six phases and their exit gates; `PhaseGate` rows are automatic (static IP, OAuth/2FA, Algo ID, hosting, kill-switch drill, 20-session margin reconciliation, no margin breach) or manual with evidence. `phases.advance` needs every gate of the current phase, the risk owner's exit sign-off, the next phase's entry sign-off and, from phase 3 on, the §10 conditions. Phase multipliers: 0/0/0/25%/50%/100%. **Code + manual gates.**

## 9. The ten vetoes

`vetoes.py`: V01–V10 numbered as in the BRD plus S01–S13 for the rejections the BRD specifies elsewhere. Every `Rejected` becomes a VETO `ExecutionRecord` with its code; `test_every_mandated_veto_has_a_code` proves all ten appear in the logs. **Code.**

## 10. Sign-off conditions

`phases.signoff_conditions` evaluates the nine conditions from system state (hosting, drill, Algo ID + OPS cap, cash ratio ≥ 50%, cost engine, exit policy, rollout gating, vetoes, named risk owner) and blocks phase 3+ until they hold. `FnoConfig.risk_owner` names the human with halt authority; `PhaseSignoff` records exit/entry signatures. **Code + manual.**

## API (`/api/v1/fno/`, admin-only for every mutation)

| Endpoint | Purpose |
|---|---|
| `GET status` | Config, OPS window, kill switches, registrations, phase, rollouts, drills, contract-master summary, audit-chain check, veto catalogue, sign-off conditions |
| `GET · PUT config` | Veto parameters; PUT needs `{changes, note}` and logs a `ConfigChange`. Values are type-checked (numbers ≥ 0, JSON maps of numbers, `HH:MM` time); `changes.riskOwner` (admin email or null) names the risk owner through the same approved path |
| `GET vetoes` | Veto catalogue |
| `GET · POST contracts` | Contract master (filters, front series); POST loads `rows`, the instruments file as `csv` text (the UI uploads it in 1,500-line chunks), or `seedLotRevisions` |
| `GET · POST registrations` | Algo registrations (Algo ID, hosting, static IP, 2FA test, status) |
| `GET · POST killswitch` | `{action: trigger | reset | drill, registrationId?, reason/note}` |
| `POST evaluate` | Dry run of the pipeline (paper / shadow); `useBrokerMargin: true` reconciles against the broker |
| `POST submit` | Live path; `confirm: true`; 422 with the veto code when refused |
| `GET records` · `GET records/verify` | Execution records and hash-chain verification |
| `GET · POST · DELETE events` | Event calendar |
| `GET · POST rollouts` · `POST rollouts/{id}/{session|advance|review|rollback}` | Staged rollout |
| `GET · POST phases` | `{action: gate | signoff | advance}` |
| `GET · POST exits` | Exit plans; `{action: sweep | tighten | close | mark_closed}` |

## Control room (frontend, `/admin/fno`, admins only)

`src/pages/LiveFno.tsx` with one panel per area in `src/components/fno/`; every panel talks to the API above through `src/api/fno.ts`. Nothing in the UI bypasses the pipeline or the approval rules; it only fills the requests the API already requires.

| Tab | What it does |
|---|---|
| Overview | Phase, OPS window, risk numbers, contract-master and audit-chain summary; global and per-Algo kill-switch trigger, re-arm with note, logged drill; §10 sign-off conditions; current rollouts; a "what is next" list that follows the operating sequence |
| Configure | Every `FnoConfig` parameter grouped by BRD section with its help text, a diff of pending changes, baseline warnings (e.g. risk per trade above 0.5%), the required approval note, the risk-owner field, the fixed-in-code values (OPS cap, cost schedule, lot table) shown read-only, and the append-only change log |
| Registrations | Algo registrations table and form: broker connection, exchange Algo ID, strategy, hosting kind, static IP + whitelisted flag, OAuth/2FA test flag, exchange registration, status, note |
| Phases | Phase ladder with every gate (automatic ones evaluated from records; manual ones take recorded evidence), risk-owner exit/entry sign-offs with note, the advance button when every condition holds, history |
| Rollouts | Create a model version (expectancy, 90% CI, prior-regime metrics/thresholds for the anti-forgetting gate), record sessions and trade returns, weekly deflated review, advance when the gate passes, roll back with reason |
| Pipeline | Full signal form (legs with contract-master lookup, micro-structure snapshot, VIX, regime, meta-model), **Evaluate** = dry run that records SHADOW, **Submit live** = same code with sending enabled, only after typing `SUBMIT LIVE` and only when the visible preconditions (phase ≥ 3, rollout at PARTIAL/FULL for that model version, active registration, connected broker, kill switch armed) hold; step-by-step result with veto codes, sizing and margin |
| Exits | Open exit plans; tighten stop/target (widening refused), manual close (dry run or live, through the gateway), mark closed from a broker fill; exit sweep against pasted prices |
| Contracts & events | Load the broker instruments CSV in chunks, seed the NSE lot table, browse contracts with the circular lot highlighted when it disagrees, front-series lookup; event calendar with weights and blackout windows |
| Execution log | Filter by stage, veto code or order ref, expand any record to its order, acknowledgement, data and hashes; verify the hash chain |
| Vetoes | The veto catalogue with BRD references |

## Operating sequence

1. `manage.py fno_seed` (done on 2026-12-01: lot table, phase gates, config, global kill switch armed).
2. Connect the Indian broker under Broker Accounts; register the exchange Algo ID, hosting kind and static IP under Live F&O Control → Registrations once the broker whitelists it.
3. Load the contract master (Contracts tab, or `manage.py fno_load_contracts <instruments.csv>`) whenever it changes, at least every expiry week.
4. Configure tab: name the risk owner, set `trading_capital`, review the veto parameters; Contracts & events tab: load the event calendar.
5. Phase 1: run every signal through Pipeline → Evaluate with the broker margin API for 20 sessions; run the kill-switch drill from the Overview.
6. Phase 2: same, with the live feed, checking latency and staleness; record gate evidence and sign-offs under Phases.
7. Phase 3+: Pipeline → Submit live only; the gateway and vetoes do the rest. Schedule `manage.py fno_exit_sweep` every minute during market hours.

## Tests

`manage.py test apps.fno` — 41 tests: OPS cap, cost engine, sizing, contract master, margin, kill switch and gateway, pipeline order and all ten vetoes, dry run vs live release, retry policy, event-adjusted VIX, hedged short structures, exit policy, rollout gates and rollback, audit chain, API permissions, config type-checking and risk-owner naming, CSV contract upload, and the phase flow. The full backend suite (114 tests) passes.

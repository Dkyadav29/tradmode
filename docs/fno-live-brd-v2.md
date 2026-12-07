# Final Live-Trading BRD — Futures & Options, India NSE F&O

**Version 2.0 — Production Deployment Specification**
**Effective framework date: 1 December 2026. Compliance baseline: SEBI retail algo framework effective 1 April 2026.**

Implementation: `backend/apps/fno` (see `docs/fno-implementation-map.md` for the section-by-section traceability).

This document converts the research and micro-analysis into a **production BRD for live futures and options trading**. The distinction from earlier versions is narrow but decisive: every gate, every margin number, every order-routing rule, and every kill-switch action is specified to the level where a development team can build it and a risk owner can sign it off. Nothing here is left as "to be determined at deployment."

---

## 1. Regulatory and Infrastructure Baseline — Non-Negotiable Before Any Code

### 1.1 API access and order routing

SEBI's retail algo framework, mandatory since **1 April 2026**, bars open APIs. Automated order flow must route through a **broker-hosted environment** with a **client-specific API key bound to a whitelisted static IP**, **OAuth-based authentication**, and **compulsory two-factor authentication** with daily session expiry. Third-party servers or cloud environments are permitted **only if fully integrated with the broker's systems**; a standalone cloud script talking to a broker API is non-compliant.

**Production requirement:** the live system must be deployed **on the broker's approved hosting surface or a broker-integrated environment**, not on an independent VPS. The static IP must be provisioned and whitelisted **before** the first paper-trading session. A system that has not completed static-IP whitelisting and OAuth+2FA login flow cannot enter Phase 4.

### 1.2 Algo ID and the 10 OPS threshold

Every automated order must carry an **exchange-issued Algo ID** traceable to the registered strategy. The registration threshold is **10 orders per second per exchange segment**. Below 10 OPS, separate exchange registration is generally not required; at or above 10 OPS, **broker-mediated registration and system audit are mandatory**.

**Production requirement:** the system must enforce a **hard client-side OPS cap at 9 orders per second** unless the strategy has completed exchange registration. This cap must be coded at the order-gateway layer, not left as a configuration setting that can be changed without a logged approval. The cap applies per segment (NSE F&O) and must be measured over a rolling one-second window with a safety margin, not a strict token-bucket that can burst to 10.

### 1.3 Kill switch — engineered before the first live order

The kill switch must perform **two actions in sequence**: (1) cancel all pending orders for the algo ID, and (2) **reject all incoming orders** from that algo ID at the broker/exchange gateway level. A "stop sending new signals" button in the application layer is **not** a kill switch. The reject must occur at the API/order-gateway layer so that even a runaway process cannot re-enter.

**Production requirement:** the kill-switch drill must be executed and logged **before** the first live order. The drill record must show: time of trigger, number of pending orders cancelled, confirmation that a post-trigger order attempt was rejected, and the identity of the human operator who triggered it. Without this record, Phase 4 does not start.

### 1.4 Audit trail and order tagging

Brokers must maintain **logs of strategy execution, pre-trade risk checks, and full audit trails** accessible to the exchange and SEBI. The live system must persist, per order: **signal timestamp, model version, feature vector hash, order parameters, broker acknowledgement, fill price, and rejection reason**. Retention must cover the exchange-mandated audit window. Logs must be **immutable** (append-only or write-once storage).

---

## 2. Contract Specifications — Hard-Coded, Not Configurable at Runtime

### 2.1 Index lot sizes (post-January 2026 revision)

NSE reduced index lot sizes effective the **January 2026 contract series**. The binding values for the live system are:

| Contract | Old lot (pre-Jan 2026) | **Live lot (Jan 2026 onward)** |
|---|---|---|
| **Nifty 50** | 75 | **65** |
| **Bank Nifty** | 35 | **30** |
| Nifty Financial Services | 65 | 60 |
| Nifty Mid Select | 140 | 120 |

These figures derive from NSE circular **FAOP70616 dated 3 October 2025** and are effective for all contracts from the January 2026 series onward. The system must **read the lot size from the contract master at order-construction time**, not from a stale configuration file. A hard-coded stale lot size (e.g., 75 for Nifty) would inflate position size by 15.4% relative to the correct 65-lot contract.

### 2.2 Expiry and weekly contract scope

Nifty weekly options remain available, with the last old-lot weekly expiry on **23 December 2025** and the first new-lot expiry on **6 January 2026**. Bank Nifty and other index monthlies transitioned at the **27 January 2026** expiry.

**Production requirement:** the system must **validate that the contract selected for a signal is the current front-week or front-month series** and that the lot size matches the NSE contract master. A signal that targets an expired or non-tradable series must be **rejected at the order-construction layer**, not sent to the broker and bounced back.

---

## 3. Margin, Position Sizing, and Capital Rules — Pre-Trade Hard Checks

### 3.1 Margin composition

F&O margin is **SPAN + Extreme Loss Margin (ELM) + Exposure Margin**, collected upfront. SPAN is a portfolio-level worst-case one-day loss estimate at **99% confidence**, recalculated daily and during the day. ELM is an additional buffer: **2% for index derivatives, 3.5% for stock derivatives**. On expiry day, **short index options attract an additional +2% ELM**.

For a directional futures position, SPAN + ELM + exposure must be fully funded before the order is released. For a short option leg, the same applies, and the short leg must be hedged at entry (no naked unlimited-risk selling, per the prohibition in the prior BRD).

### 3.2 The 50:50 cash rule

At least **50% of the margin must be in cash or cash equivalents**; the remainder can come from pledged non-cash collateral (stocks, equity MFs) after VaR haircut. If cash falls short of 50%, the broker funds the gap from its own capital, and an **additional ₹20 per order** may apply when the shortfall exceeds ₹5 lakh at Zerodha; other brokers may charge interest at **7–18% per annum** on the shortfall.

**Production requirement:** the pre-trade margin check must compute **both** total margin and **cash-component margin**. A trade that passes total margin but breaches the 50:50 cash rule must be **blocked**, not routed with the broker absorbing the shortfall. The system must query the broker's **basket-margin API** before order release and must not rely on a locally cached margin estimate older than the most recent SPAN file refresh.

### 3.3 Position-sizing formula (hard-coded)

    Lots = floor( Capital × Risk Budget per Trade / Loss per Lot )

Where **Loss per Lot** = entry-to-stop distance × lot size × point value, plus estimated round-trip costs. The default **risk budget per trade is 0.5% of trading capital**; the **daily loss limit is 1.5%**; **portfolio heat cap is 4%**. These are **pre-trade veto parameters**, not advisory targets. The model cannot override them, and no manual override is permitted without a logged, named approval from the risk owner.

**Margin-side constraint:** even if the risk-budget formula permits a size, the order must still pass the **basket-margin check** (total + cash component) and the **OPS cap**. If any of the three fails, the order is rejected.

---

## 4. Signal-to-Order Pipeline — Production Sequence

Every live entry follows this **strict sequence**. No step can be skipped, reordered, or executed asynchronously in a way that allows an order to reach the broker before a prior step has passed.

**Step 1 — Signal generation (Layer 2 output).** The directional model emits a calibrated probability. The regime classifier emits a regime label with confidence. The meta-model emits a trade-viability score after costs. **Gate:** regime confidence ≥ calibrated threshold **and** directional probability ≥ pre-fixed threshold **and** meta-model confirms.

**Step 2 — Participation confirmation (micro gate).** For a long index signal: **Call OI at the strike immediately above spot must not be rising** on the session. For a short signal: **Put OI at the strike immediately below spot must not be rising** in a way that suggests aggressive dip-buying. Breadth filter: for long index trades, ≥ 60% of Nifty constituents advancing; for short trades, the reverse condition is not required, but deteriorating breadth must not contradict the short thesis. **Gate:** if the strike-level OI check fails, the signal is **vetoed at Step 2**, before any margin API call.

**Step 3 — Event and volatility filter.** The system checks the event calendar for RBI, Union Budget, Fed, and major scheduled macro releases. Within a **pre-declared blackout window** (default: the session before and the session of the event), new entries are **blocked** unless a separately validated event strategy is active. The effective volatility input is **VIX × (1 + event_weight)** in the 3 sessions before a binary event; if the adjusted input exceeds the regime-specific band, position size is reduced or the signal is vetoed.

**Step 4 — Pre-trade margin and cash check.** The system calls the broker's **basket-margin API** with the proposed order legs. It checks: total margin ≤ available total margin; cash-component margin ≤ available cash/cash-equivalent margin; post-trade cash ratio ≥ 50%. **Gate:** any failure → reject.

**Step 5 — OPS and kill-switch state check.** The order gateway verifies: current rolling OPS < 9; kill switch is **not** in triggered state; algo ID is active. **Gate:** any failure → reject.

**Step 6 — Order construction and release.** Lot size read from contract master; order type and price specified; **Algo ID attached**; static-IP session valid. Order released to broker API.

**Step 7 — Acknowledgement and fill tracking.** Broker acknowledgement logged. If rejected by broker/exchange, the rejection reason is logged and the signal is **not** automatically retried more than once within the same session. Partial fills are tracked; the exit policy applies to the **filled quantity**, not the intended quantity.

---

## 5. Exit Policy — Pre-Trained, Not Live-Discretionary

Exits are governed by a **separate policy** that is trained and validated **before** live deployment. The exit policy may be rule-based (stop-loss, take-profit, time-stop) or a tabular Q-learning agent trained on **actual trade journeys**, but in either case:

- Stop-loss and take-profit levels are **set at entry** and **cannot be widened** by the model after entry.
- A time-stop closes the position if neither stop nor target is hit within the pre-declared maximum holding period for the strategy.
- On expiry day for short option legs, the exit policy must **force-close or roll** positions by a pre-declared time (default: 14:30 IST) unless the strategy is explicitly an expiry-day hold strategy that has passed its own validation gate.
- The exit policy cannot place an exit order that violates the **OPS cap** or the **kill-switch state**. If the kill switch is triggered, exits are handled manually by the risk owner under a documented emergency procedure.

---

## 6. Cost Model — Embedded in Signal Viability, Not a Post-Hoc Deduction

The meta-model's trade-viability score must use the **actual statutory cost schedule**. The binding rates for FY 2026–27 are:

| Charge | Futures | Options |
|---|---|---|
| **STT** | 0.05% on **sell side** (notional) | 0.15% on **sell side** (premium) |
| **Stamp duty** | 0.002% on **buy side** | 0.003% on **buy side** (premium) |
| **NSE transaction + IPFT** | ~0.00183% per side | ~0.03553% of premium per side |
| **SEBI fee** | ₹10 per crore | ₹10 per crore |
| **GST** | 18% on (brokerage + exchange + SEBI + IPFT) | Same |
| **Brokerage** | Per broker (₹20/order at Zerodha) | Same |

These rates are current to the **1 April 2026 STT revision**. The critical modelling point is that **options STT and exchange charges are levied on premium, not notional**. A backtest that applies a flat percentage to notional for options will **overstate costs for cheap options and understate them for expensive options**. The production cost engine must use the premium-based schedule.

**Pass condition for live viability:** the meta-model's expected return after these costs must be positive on the walk-forward out-of-sample fold **immediately preceding deployment**. A strategy whose edge disappears under the actual cost schedule is **not live-viable**, regardless of its gross win rate.

---

## 7. Self-Learning in Production — Staged, Gated, Non-Spontaneous

The model may retrain **weekly** on an expanded window and **event-triggered** on drift detection (PSI breach or rolling Information Coefficient decay). But no retrained model reaches live size without passing the following **staged rollout**, which is a production gate, not a research preference:

**Stage 1 — Shadow mode (minimum 5 sessions).** The retrained model generates signals but **no orders are sent**. Signal outcomes are logged against live market data. **Gate to Stage 2:** shadow-mode expectancy falls within the 90% confidence interval of the retrained model's out-of-sample backtest expectancy; no gate breach in shadow.

**Stage 2 — Partial size (minimum 10 sessions or 20 trades, whichever is longer).** Live orders at **25% of the full risk budget**. **Gate to Stage 3:** partial-size realised expectancy within the 90% confidence interval; no kill-switch trigger; no margin breach.

**Stage 3 — Full size.** 100% of the risk budget. **Ongoing gate:** weekly review of deflated performance. If the deflated performance turns negative for two consecutive weeks, the model is **rolled back** to the prior approved version, and the retrain loop restarts at Stage 1.

**Anti-catastrophic-forgetting constraint (hard gate):** the retrained model's validation set must include the **prior regime's data**. A retrained model that improves on the current regime but degrades below threshold on the prior regime is **rejected**, even if its overall blended performance looks better. This prevents the live-learning loop from silently destroying previously learned behaviour during a regime shift.

---

## 8. Deployment Roadmap — Gate-to-Gate

| Phase | Duration | Exit gate (must pass to proceed) |
|---|---|---|
| **Phase 0 — Compliance and data contracts** | 4–6 weeks | Static IP whitelisted; OAuth+2FA login flow tested; Algo ID provisioned; licensed expired option-chain history contract signed and delivery-verified; point-in-time reconciliation against NSE bhavcopy passed |
| **Phase 1 — Paper trading** | **20 trading days minimum** | Paper expectancy within 90% CI of OOS backtest; kill-switch drill logged; basket-margin API reconciliation within tolerance on 20 consecutive sessions |
| **Phase 2 — Shadow live (no orders)** | 10 sessions | Signal pipeline latency < 3 s for index options / < 5 s for stock futures; no data-feed staleness > 10 s; margin API calls succeed on 100% of signals |
| **Phase 3 — Live at 25% size** | 20 sessions or 40 trades | Realised expectancy within 90% CI; no margin breach; no kill-switch false trigger |
| **Phase 4 — Live at 50% size** | 20 sessions | Same gates as Phase 3 |
| **Phase 5 — Live at full size** | Ongoing | Weekly deflated-performance review; monthly full governance report |

**Total to full live size:** approximately **18–22 weeks** from Phase 0 start, assuming no gate failure. A gate failure **resets that phase**, not the whole programme, but the risk owner must re-sign the phase entry.

---

## 9. What the System Must Refuse to Do — Code-Level Vetoes

The following are **hard-coded vetoes**, not policy statements. If any condition is true, the order is rejected before it reaches the broker:

1. **Kill switch is in triggered state.**
2. **OPS would exceed 9 per second** on the NSE F&O segment.
3. **Basket-margin API returns total margin shortfall or cash-component shortfall.**
4. **Post-trade cash ratio < 50%** of required margin.
5. **Signal is in an event blackout window** without an active event strategy.
6. **Lot size in the order does not match the NSE contract master** for the selected series.
7. **Strike-level OI veto is active** (Call OI rising immediately above spot for a long signal; Put OI rising immediately below spot in a way that contradicts a short signal, per the micro gate).
8. **Futures-side positioning contradicts the cash thesis with a divergence score above threshold** (cash buying + FII futures net short widening, or the reverse).
9. **Algo ID is missing or inactive.**
10. **Static-IP session is invalid or 2FA session has expired.**

A rejection at any of these points is **logged with the specific veto code** and does **not** trigger an automatic retry loop. The signal is discarded for that session unless the veto condition is transient (e.g., OPS cap momentarily reached) and the strategy's retry policy explicitly permits one re-attempt after a pre-declared cooldown.

---

## 10. Final Sign-Off Conditions

This BRD is approved for **live futures and options deployment** only when all of the following are true and documented:

1. **The broker-hosted / broker-integrated hosting requirement is satisfied** — not an independent VPS with a static IP.
2. **The kill switch has been drilled and logged** — cancel pending + reject incoming, at the gateway layer.
3. **The Algo ID is active and the OPS cap is coded at 9/s** — with the cap at the order gateway, not the strategy layer.
4. **The basket-margin API is the margin source of truth** — not a locally cached estimate, and the 50:50 cash rule is enforced pre-trade.
5. **The cost engine uses the premium-based options schedule** — not a flat notional percentage.
6. **The exit policy is pre-trained and stop levels are entry-fixed** — not live-discretionary.
7. **The self-learning loop is gated by the three-stage rollout** — shadow → 25% → full, with rollback on deflated-performance deterioration.
8. **The ten code-level vetoes are implemented and tested** — with rejection logs showing veto codes, not generic failures.
9. **The risk owner has signed the Phase 0 exit and the Phase 1 entry** — with authority to halt the system independent of the AI.

The November–December micro analysis established that price, cash flows, futures positioning, and option-chain structure can **diverge for weeks**. The live system's edge is not in predicting which side wins that divergence in advance. It is in **refusing to trade when the divergence is unresolved, sizing small when confirmation is partial, and stopping faster than a human can when the veto conditions fire**. The margin rules, the OPS cap, the kill switch, and the cash-ratio check are not overhead on the strategy — they are the conditions under which the strategy is permitted to exist in live Indian F&O markets.

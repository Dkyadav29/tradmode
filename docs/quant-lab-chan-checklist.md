# Quant Lab vs. Chan, *Quantitative Trading* (Wiley, 2009)

Audit of the Quant Lab (`backend/apps/quant`, `src/pages/QuantLab.tsx`) against the methodology in
Ernest P. Chan's *Quantitative Trading: How to Build Your Own Algorithmic Trading Business*.
Done 2026-12-06. "Existing" means it was already in place before that date; "Added" means it was added
on 2026-12-06 (pre-edit copies and rollback steps: `reports/autopilot/backup-2026-12-06/CHANGES.md`).

The book's numbers are used as test vectors in `backend/apps/quant/tests.py`
(Example 6.2: f* = 2.528, g = 13.14%; Example 6.3: F* = (1.29, 1.17, −1.49), g = 15.29%, S = 0.4751).

## Chapter 2 – Fishing for ideas (what makes a strategy worth testing)

| Book item | Implementation | Status |
|---|---|---|
| Sharpe ratio, √252 annualised, subtract the risk-free rate only when the strategy ties up capital | `metrics.return_stats` (Sharpe on excess return 0 for self-financing long-only daily returns); `risk_free` gate compares return on deployed capital with the risk-free rate | Existing |
| Information ratio vs a benchmark | `metrics.information_ratio`; shown as "Information ratio vs benchmark" in the experiment detail | Added |
| Maximum drawdown **and** maximum drawdown duration (high-water mark) | `metrics.drawdown_stats` → `maxDrawdown`, `maxDrawdownDuration`; gate `drawdown_duration` ≤ 126 sessions | Added (duration), Existing (depth) |
| Does the strategy beat buy-and-hold on the benchmark? | `benchmark` gate (beats benchmark Sharpe or diversifies by low correlation) | Existing |
| Transaction costs decide whether an edge survives | `backtest.CostModel` with real charges, slippage, impact, partial fills; `expectancy` vs `expectancyGross` | Existing |
| Survivorship bias | Delisted / suspended stocks stay in the research universe when they have history | Existing |
| Does the strategy suffer from data-snooping bias? | `dsr` gate (deflated Sharpe over every trial ever run), `decay`, `robustness`, `walk_forward` gates | Existing |
| Holding period vs Sharpe, "sharp" short-term strategies | Experiment metrics report `avgBars`; half-life now reported next to average hold | Existing + Added |
| Capacity / 1% of average daily volume | Decision engine caps quantity at a share of the 20-day ADV (sizing limit `liquidity`, driven by `RiskProfile.max_adv_participation_pct`) | Existing |

## Chapter 3 – Backtesting

| Book item | Implementation | Status |
|---|---|---|
| Split and dividend adjustment | Corporate-action aware tape repair (2026-12-02 autopilot pass), multiplier adjustment in ingestion | Existing |
| Highs/lows are noisy, prefer close-based rules | Fills at next **open**, stops are gap-through aware; no fills at the daily high/low | Existing |
| Look-ahead bias (truncation test) | `test_no_lookahead_in_simulation` truncates every family’s history and re-simulates; `test_pair_rev_is_causal_and_silent_without_partner` does the same for `pair_rev` with a partner series that runs past the cut-off | Existing + Added |
| Data-snooping bias: ≤ 5 parameters, 252 data points per parameter | `strategies.free_parameters` (params + active overlays); gate `sample_size` ≥ 252 sessions per free parameter; `freeParameters` shown in the detail | Added |
| Out-of-sample test, train/test split | 70% development / 30% holdout, holdout is never used for selection | Existing |
| Moving (rolling) optimisation / walk-forward | 4 expanding walk-forward folds, gate `walk_forward` | Existing |
| Sensitivity analysis and averaging over parameter sets | `robustness` gate (neighbouring parameter sets); neighbour-ensemble Sharpe and drawdown reported (`ensembleSharpeHoldout`) | Existing + Added |
| Check for data errors (outliers) | Ingestion validation, phantom-bar and empty-holiday checks (2026-12-02) | Existing |
| Strategy refinement must be out of sample | Overlays are part of the candidate spec and counted as free parameters | Existing + Added |
| Does the edge fade over the years? Seasonality by month | `byYear` and `byMonth` tables in the experiment detail | Added |

## Chapter 5 – Execution

| Book item | Implementation | Status |
|---|---|---|
| Paper trading, then compare live fills with the backtest | Decisions are stored and scored afterwards (Brier, calibration bins); next-session forecasts scored daily | Existing |
| Order size ≤ 1% of ADV; partial fills | ADV cap and partial-fill model in `backtest.py` and `decision.py` | Existing |
| Avoid stocks under $5 (illiquid, wide spreads, hard to borrow) | `regime.LOW_PRICE` flag (close < ₹20, US < $5) is a blocking flag like `ILLIQUID` | Added |
| Latency matters even for daily strategies | Decision-stage latency reported as P50 / P95 / P99 | Existing |

## Chapter 6 – Money and risk management

| Book item | Implementation | Status |
|---|---|---|
| Kelly leverage f* = m / s², growth rate g = r + S² / 2 | `metrics.kelly_leverage`, `growth_rate`, `kelly_block` (per experiment, out of sample) | Added |
| Half-Kelly in practice | `RiskProfile.kelly_fraction` default 0.5, editable 0.1–1.0 in Risk limits | Added |
| Per-trade Kelly fraction from trade returns | `trade_stats.kellyFraction`, `kellyHalf`, used by the decision engine's `kelly` sizing limit | Added |
| Leverage cap = max tolerable loss / worst historical loss | `metrics.leverage_cap`; the decision engine caps the Kelly fraction by worst trade vs `max_daily_loss_pct` | Added |
| Multi-strategy allocation F* = C⁻¹ M, portfolio g and S | `metrics.kelly_allocation`; `GET /api/v1/quant/allocation`; Strategies tab panel. Holdout daily returns are stored for VALIDATED experiments for this purpose | Added |
| Stop-loss suits momentum, hurts mean reversion | `describe().cautions` warns when a mean-reversion family carries a stop, or a momentum family has none | Added |
| Regime indicators (VIX, TED spread) as risk filters | Benchmark-regime overlay (`bench_up` etc.) and multi-timeframe regime checks | Existing |
| Risk per trade and daily loss limits, kill switch | `RiskProfile` (risk per trade, daily loss, kill switch) | Existing |

## Chapter 7 – Special topics

| Book item | Implementation | Status |
|---|---|---|
| Mean reversion vs momentum, regime matters | Family `kind` (mean_reversion / momentum / breakout …), `regimes` gate (worst-regime Sharpe) | Existing |
| Stationarity (ADF test) | `stats.adf` (Dickey–Fuller with lag, 1% / 5% / 10% critical values) | Added |
| Cointegration (Engle–Granger / CADF), hedge ratio by OLS | `stats.cointegration`, `stats.best_partner`; same-sector screen in `research.Lab.ensure_partners` | Added |
| Ornstein–Uhlenbeck half-life as holding horizon | `stats.ou_half_life`; `halfLife` metric; decision plan `horizonSessions` / `holdingBasis` for mean reversion | Added |
| Pair trading | Family `pair_rev` (long the cheap leg of a cointegrated same-sector pair; short leg not traded in a cash-equity account) | Added |
| Exit strategies: fixed hold, target, opposite signal, stop | Overlays `max_hold`, `stop_atr`, family exit rules | Existing |
| Seasonality (January effect etc.) | `byMonth` diagnostic (reporting only; no seasonal family) | Added |
| Regime switching models | Multi-timeframe regime classification, regime overlay | Existing |
| Factor models / PCA | — | Not implemented: needs fundamental factor data and a numeric library; not justified at the current edge level |
| High-frequency trading | — | Not implemented: daily bars only |
| Futures seasonal / roll-yield trades, short hedge legs | — | Not implemented: cash-equity scope |

## Chapter 8 – Capacity

| Book item | Implementation | Status |
|---|---|---|
| Growth beyond capacity comes from more strategies, not more leverage | Allocation panel scales total leverage to ≤ 1 (cash account); Kelly figures are advisory and never change an order | Added |

## Reading the new numbers honestly

* Every Kelly figure is derived from the out-of-sample record of a strategy that passed the gates. It is a
  **ceiling**, not a forecast. The decision engine always takes the smallest of the Kelly size and the fixed
  risk limits.
* Experiments validated before 2026-12-06 have no stored holdout returns; the allocation panel lists them
  without a weight until a research cycle re-validates them.
* As of the 2026-12-02 edge audit the measured edge is still at coin-flip level; none of this changes that
  finding, it only makes the scoring and sizing follow the book's checklist.

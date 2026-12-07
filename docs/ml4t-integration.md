# Machine Learning for Algorithmic Trading → Quant Lab

How Stefan Jansen's *Machine Learning for Algorithmic Trading* (2nd ed., Packt 2020) is implemented in TrdoMode,
chapter by chapter, and what each part is honestly able to do on this data. Everything is pure Python in
`backend/apps/quant/ml` (no numpy, pandas, scikit-learn or TensorFlow are installed in the backend environment),
so it runs wherever the rest of the lab runs and every number is reproducible from the stored bars.

Added 2026-12-06 alongside the Chan (*Quantitative Trading*) checks already in the lab. Nothing here places orders,
and no page claims accuracy that was not measured on stored forecasts or holdout data.

## What changed for a user

| Where | What |
| --- | --- |
| Quant Lab → **Research** | New hypothesis family **ML-ranked rotation** (`ml_rank`): a model on 19 cross-sectional alpha factors ranks the universe every H sessions; the top K are held equal weight. Grid: model ∈ {ridge, lasso, gbm, rf} × horizon ∈ {10, 21} × top K ∈ {5, 10} × regime overlay. The model is re-fitted at every rebalance on the trailing 504 sessions using only labels resolved before the rebalance, with an embargo of H sessions, so every backtest score is out of sample. It goes through the same 14 gates as every other family. |
| Research run summary and each experiment | **Probability of backtest overfitting** per family (combinatorially symmetric cross-validation over the family's candidates in the run), the **minimum backtest length** implied by the number of trials to date, and **Bayesian posteriors** of the holdout Sharpe (normal-inverse-χ²) and win rate (Beta-Binomial). All informational; the deflated Sharpe remains the binding multiple-testing gate. |
| Quant Lab → **Next session** | The ensemble gains **lasso regression** and a small **gradient-boosted tree** classifier (six models + base rate). The walk-forward record stores a per-model hit rate, shown in the detail panel. `QUANT_FORECAST_MODELS` in settings controls the set. |
| Quant Lab → **ML lab** (new tab) | Eleven studies, one per topic of the book, run on stored data by an admin and kept on record (`MLStudy`), rendered from a generic headline / notes / tables / charts result. Also `python manage.py ml_study --kind …`. |
| Decisions | Active `ml_rank` strategies vote like the momentum rotation: a stock is BUY while it sits in the model's current top-K basket, re-fitted on the latest history by the same code path the backtest used. |

## Chapter map

| Ch. | Topic | Module | Where it is used |
| --- | --- | --- | --- |
| 2–3 | Market and alternative data | `apps.marketdata` (existing) | Daily / minute bars, fundamentals, headlines |
| 4 | Alpha factors, Kalman filter, Alphalens evaluation | `ml/factors.py` | ML lab *Alpha factors*; features of the `ml_rank` family |
| 5 | Portfolio optimisation (MVO, min-variance, max Sharpe, risk parity, Black-Litterman), pyfolio tear sheet | `ml/portfolio.py` | ML lab *Portfolio optimisation* |
| 6 | The ML process: purged / embargoed K-fold, combinatorial purged CV, mutual information, learning curves | `ml/cv.py` | ML lab *Model zoo*; `ml_rank` training (non-overlapping labels + embargo) |
| 7 | Linear models: OLS diagnostics, ridge, lasso, elastic net, logistic, Fama-MacBeth, factor models | `ml/linear.py` | Forecast lasso model; `ml_rank` ridge / lasso; ML lab |
| 8 | ML4T workflow: pooled panel, model → ranking → strategy, PBO, minimum backtest length | `ml/workflow.py`, `ml/cv.py` | `ml_rank` family; research `pbo`, `multipleTesting` |
| 9 | Time series: ACF/PACF, ARIMA, GARCH(1,1), VAR, Granger, Johansen | `ml/timeseries.py` | ML lab *Volatility*, *Pairs* |
| 10 | Bayesian ML: Beta-Binomial, Bayesian Sharpe, pairwise comparison, Kalman regression, stochastic volatility | `ml/bayes.py` | Research `bayes` metrics; ML lab *Bayesian* and *Pairs* |
| 11 | Decision trees, random forests (OOB, importance) | `ml/trees.py` | `ml_rank` rf; ML lab *Model zoo* |
| 12 | AdaBoost, gradient boosting (histogram splits, early stopping), permutation importance, partial dependence | `ml/trees.py` | Forecast gbm model; `ml_rank` gbm; ML lab |
| 13 | PCA, eigenportfolios, ICA, k-means, hierarchical clustering, DBSCAN, GMM, HRP | `ml/unsupervised.py` | ML lab *Risk factors*, *Portfolio* (HRP) |
| 14 | Text: tokenising, bag of words, TF-IDF, naive Bayes sentiment, lexicon | `ml/text.py` | ML lab *News text* |
| 15 | Topic models: LSI, LDA, coherence | `ml/text.py` | ML lab *News text* |
| 16 | Word embeddings (skip-gram word2vec) | `ml/text.py` | ML lab *News text* |
| 17 | Feed-forward networks (Adam, dropout, early stopping) | `ml/deep.py` `MLP` | ML lab *Deep learning*; DQN Q-network |
| 18 | CNN for time series | `ml/deep.py` `CNN1D` | ML lab *Deep learning* |
| 19 | RNN / LSTM | `ml/deep.py` `LSTM` | ML lab *Deep learning* |
| 20 | Autoencoders, conditional autoencoder (Gu-Kelly-Xiu asset pricing) | `ml/deep.py` | ML lab *Deep learning* |
| 21 | GAN for synthetic series, block bootstrap baseline | `ml/deep.py` `GAN` | ML lab *Synthetic* |
| 22 | Deep RL: Q-learning, double DQN trading agent | `ml/rl.py` | ML lab *Reinforcement learning* |
| — | Linear algebra (Jacobi eigen, Cholesky, shrinkage), distributions (t, χ², F, Beta) | `ml/linalg.py`, `ml/dist.py` | Everything above |

## The `ml_rank` family in detail

* **Features** (`workflow.DEFAULT_KEYS`): 1/3/6-month and 12-month-skip momentum, 1-week reversal, 20/60-day
  volatility, 60-day beta, log traded value, Amihud illiquidity, RSI 14, MACD histogram, Bollinger %B, stochastic %K,
  ADX 14, OBV slope, Kalman-filter deviation, distance from SMA 200, distance from the 52-week high. All causal.
* **Labels**: H-session forward return. Features and labels are **ranked within each session** (percentile − 0.5),
  so the models learn relative returns, as the book's cross-sectional framing requires.
* **Walk-forward fit**: at a rebalance on session *t*, training sessions are *u ≤ t − 2H* sampled every H sessions
  (non-overlapping labels), over the trailing 504 sessions; at most 4,000 rows per fit. Scores on *t* use only bars
  up to *t*. `tests_ml.py` checks that appending later bars does not change a past score.
* **Execution**: the existing rotation simulator (`backtest.simulate_cross_sectional`) with a pluggable scorer; same
  costs, slippage, partial fills, delisting handling and regime overlay as the momentum rotation. Long only.
* **Cost**: a research run with ML candidates is slower than before (each gbm / rf candidate re-fits ~50 times;
  roughly 1–3 minutes per candidate on a 460-stock universe). Candidates are stratified across families, so a budget
  of 60 includes about five.

## Honest limits

* **Next-session returns are mostly noise.** Across the models in the ML lab's model zoo, a daily rank IC of 0.02–0.05
  with a t-statistic above 2 is a real but small signal; whether it survives costs is exactly what the `ml_rank`
  family has to prove through the 14 gates. Nothing here, or anywhere in the app, approaches "100% accuracy"; the
  headline on every page is the measured record, with a confidence interval.
* **Small models by design.** Pure Python bounds the sizes: GBMs of 20–80 shallow trees, networks of a few dozen
  units, GANs of 150 epochs. They demonstrate each method on this data and are good enough for ranking signals; they
  are not a substitute for a GPU workflow.
* **Survivorship in the studies.** The ML lab studies take the most liquid *active* stocks for speed, so their absolute
  returns are flattered. Research runs still include delisted and suspended names.
* **Text data is headlines only** (stored by design), and the sentiment labels are the ingest tagger's rules; the text
  study measures agreement with those rules, not with the market.
* **Fundamental factors** use the latest stored statement as a constant over the window and are only as
  point-in-time as the stored filings.

## Files

* `backend/apps/quant/ml/` — the chapter modules (`__init__.py` has the map); `workflow.py` is the ML4T pipeline.
* `backend/apps/quant/studies.py` — the eleven studies and the `MLStudy` runner; `ml_views.py` the API
  (`/api/v1/quant/ml/catalog`, `/ml/studies`, `/ml/studies/<id>`); `management/commands/ml_study.py`.
* `backend/apps/quant/strategies.py` (`ml_rank`), `backtest.py` (scorer hook), `research.py` (PBO, minimum backtest
  length, Bayesian metrics, panel cache), `regime.py` (`ml` kind), `decision.py` (ML basket membership),
  `forecast.py` (lasso, gbm, `byModel`), `models.py` + migration `0004_mlstudy`.
* `src/components/quant/MLLab.tsx`, `src/api/quant.ts` (types + `mlCatalog` / `mlStudies` / `mlStudy` /
  `startMlStudy`), `src/pages/QuantLab.tsx` (tab).
* `backend/apps/quant/tests_ml.py` — pure-module tests, causality tests for factors and the ranker, the family in a
  research run, the forecast models, the studies on a synthetic market and the API permissions.

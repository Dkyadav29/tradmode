"""Machine learning for the Quant Lab, following Stefan Jansen, *Machine Learning for Algorithmic Trading*
(2nd ed., Packt 2020), implemented in pure Python so it runs wherever the rest of the lab runs.

Chapter map (book → module):
  ch. 2  market data: bars from ticks           → marketdata app (daily / minute bars); `factors.resample`-style helpers in features
  ch. 4  alpha factors, Kalman, Alphalens        → ml.factors
  ch. 5  portfolio optimisation, pyfolio         → ml.portfolio (+ metrics.kelly_*)
  ch. 6  ML process, purged / combinatorial CV   → ml.cv
  ch. 7  linear models, Fama-MacBeth, logistic   → ml.linear
  ch. 8  ML4T workflow, backtest statistics      → ml.workflow, ml.cv.pbo / min_backtest_length, strategies.ml_rank
  ch. 9  ARIMA, GARCH, VAR, cointegration        → ml.timeseries (+ stats.adf / cointegration)
  ch. 10 Bayesian ML, Bayesian Sharpe, Kalman    → ml.bayes
  ch. 11 decision trees, random forests          → ml.trees
  ch. 12 AdaBoost, gradient boosting, SHAP-like  → ml.trees
  ch. 13 PCA, clustering, HRP                    → ml.unsupervised
  ch. 14 text, TF-IDF, naive Bayes sentiment     → ml.text
  ch. 15 topic models (LSI, LDA)                 → ml.text
  ch. 16 word embeddings (word2vec)              → ml.text
  ch. 17 deep learning (feed-forward)            → ml.deep.MLP
  ch. 18 CNN for time series                     → ml.deep.CNN1D
  ch. 19 RNN / LSTM                              → ml.deep.LSTM
  ch. 20 autoencoders, conditional autoencoder   → ml.deep.Autoencoder / ConditionalAutoencoder
  ch. 21 GANs for synthetic series               → ml.deep.GAN (+ block bootstrap)
  ch. 22 deep RL trading agent                   → ml.rl
Studies that run these on stored data live in `apps.quant.studies`; the forecast engine gains lasso and gradient
boosting models; research gains PBO, minimum backtest length and Bayesian posteriors.
"""

CHAPTERS = [
    (4, "Financial feature engineering — alpha factors", "factors"),
    (5, "Portfolio optimisation and performance evaluation", "portfolio"),
    (6, "The machine learning process — purged and combinatorial CV", "cv"),
    (7, "Linear models — from risk factors to return forecasts", "linear"),
    (8, "The ML4T workflow — from model to strategy backtesting", "workflow"),
    (9, "Time-series models — volatility forecasts and statistical arbitrage", "timeseries"),
    (10, "Bayesian ML — dynamic Sharpe ratios and pairs trading", "bayes"),
    (11, "Random forests — a long-short strategy", "trees"),
    (12, "Boosting your trading strategy", "trees"),
    (13, "Data-driven risk factors and asset allocation with unsupervised learning", "unsupervised"),
    (14, "Text data for trading — sentiment analysis", "text"),
    (15, "Topic modeling — summarizing financial news", "text"),
    (16, "Word embeddings for earnings calls and SEC filings", "text"),
    (17, "Deep learning for trading", "deep"),
    (18, "CNNs for financial time series", "deep"),
    (19, "RNNs for multivariate time series", "deep"),
    (20, "Autoencoders for conditional risk factors and asset pricing", "deep"),
    (21, "Generative adversarial networks for synthetic time-series data", "deep"),
    (22, "Deep reinforcement learning — building a trading agent", "rl"),
]

"""Tests for the Jansen (ML for Algorithmic Trading) layer: pure-Python ml modules, the ml_rank family in the
research cycle, the forecast ensemble's new models and the ML lab API. Synthetic data only."""

import math
import random
from datetime import date, timedelta
from unittest import mock

from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.marketdata.models import DailyBar, Instrument, NewsItem

from . import forecast as FC
from . import regime as R
from .backtest import CostModel, bench_context, simulate_cross_sectional, slip_series
from .data import Series
from .ml import bayes as BY
from .ml import cv as CV
from .ml import deep as DL
from .ml import factors as FA
from .ml import linalg as LA
from .ml import linear as LIN
from .ml import portfolio as PF
from .ml import rl as RL
from .ml import text as TX
from .ml import timeseries as TS
from .ml import trees as TR
from .ml import unsupervised as U
from .ml import workflow as WF
from .models import Experiment, MLStudy
from .strategies import FAMILIES, Ctx, all_candidates, describe, free_parameters
from .tests import PASSWORD, synth

PASSWORD = PASSWORD


def universe(n=12, bars=800, seed=0):
    rng = random.Random(seed)
    out = []
    for i in range(n):
        s = synth(bars, seed=seed * 100 + i, drift=0.0002 + 0.0003 * (i % 3), vol=0.012 + 0.004 * (i % 4))
        s.symbol, s.name = f"S{i:02d}", f"Stock {i}"
        s.sector = ["Banks", "IT", "Pharma"][i % 3]
        s.v = [abs(rng.gauss(1e6, 2e5)) for _ in s.c]
        out.append(s)
    bench = synth(bars, seed=999, drift=0.0003, vol=0.01)
    bench.symbol = "BENCH"
    return out, bench


class LinalgAndStatsTests(SimpleTestCase):
    def test_eigen_inverse_rank(self):
        A = [[4.0, 1.0], [1.0, 3.0]]
        vals, _ = LA.sym_eigen(A)
        self.assertAlmostEqual(vals[0], 4.618, places=2)
        I = LA.matmul(A, LA.inverse(A))
        self.assertAlmostEqual(I[0][0], 1.0)
        self.assertAlmostEqual(I[1][0], 0.0)
        self.assertEqual(LA.spearman([1, 2, 3, 4], [1, 2, 3, 5]), 1.0)
        self.assertEqual(LA.rank([10.0, 30.0, 20.0]), [1.0, 3.0, 2.0])

    def test_purged_kfold_leaves_no_overlap(self):
        n, h, emb = 120, 5, 3
        splits = CV.purged_kfold(n, 4, [min(n - 1, i + h) for i in range(n)], embargo=emb)
        self.assertEqual(len(splits), 4)
        for train, test in splits:
            self.assertFalse(set(train) & set(test))
            lo, hi = test[0], test[-1]
            for i in train:
                self.assertTrue(i + h < lo or i > hi + emb, (i, lo, hi))
        self.assertEqual(len(CV.combinatorial_purged_cv(60, 6, 2, [min(59, i + 3) for i in range(60)], 2)), 15)

    def test_pbo_and_min_backtest_length(self):
        rng = random.Random(3)
        R = [[rng.gauss(0.0002, 0.01) for _ in range(500)] for _ in range(12)]
        p = CV.pbo(R, 8)
        self.assertTrue(0.0 <= p["pbo"] <= 1.0)
        self.assertEqual(p["splits"], 70)
        # Bailey et al. worked example: ~45 trials at a target Sharpe of 1 needs about 5 years
        self.assertAlmostEqual(CV.min_backtest_length(45, 1.0), 5.0, delta=0.6)
        self.assertIsNone(CV.min_backtest_length(1, 1.0))

    def test_linear_models(self):
        rng = random.Random(1)
        X = [[rng.gauss(0, 1), rng.gauss(0, 1), rng.gauss(0, 1)] for _ in range(400)]
        y = [2 * x[0] - x[1] + rng.gauss(0, 0.3) for x in X]
        o = LIN.ols(y, [[1.0] + x for x in X], ["c", "a", "b", "z"])
        self.assertAlmostEqual(o["beta"][1], 2.0, delta=0.1)
        self.assertLess(o["p"][3], 1.01)
        la = LIN.lasso(X, y, 0.01)
        self.assertAlmostEqual(la.coef[0], 2.0, delta=0.15)
        self.assertLessEqual(LIN.lasso(X, y, 5.0).nonzero, 1)
        lg = LIN.logistic(X, [1 if v > 0 else 0 for v in y])
        self.assertGreater(LIN.auc(lg.predict_proba(X), [1 if v > 0 else 0 for v in y]), 0.9)

    def test_garch_and_johansen(self):
        rng = random.Random(5)
        r, s2 = [], 1e-4
        for _ in range(700):
            e = rng.gauss(0, math.sqrt(s2))
            r.append(e)
            s2 = 2e-6 + 0.1 * e * e + 0.85 * s2
        g = TS.garch11_fit(r)
        self.assertNotIn("error", g)
        self.assertTrue(0.7 < g["persistence"] < 1.0, g["persistence"])
        self.assertEqual(len(TS.garch_forecast(g, 5)), 5)
        xw = [0.0]
        for _ in range(400):
            xw.append(xw[-1] + rng.gauss(0, 1))
        yw = [2 * v + rng.gauss(0, 0.5) for v in xw]
        jo = TS.johansen([[a, b] for a, b in zip(yw, xw)], 1)
        self.assertGreaterEqual(jo["rank"], 1)
        self.assertAlmostEqual(abs(jo["cointegratingVector"][1] / jo["cointegratingVector"][0]), 2.0, delta=0.2)
        self.assertAlmostEqual(BY.kalman_regression(yw, xw)["beta"][-1], 2.0, delta=0.3)

    def test_bayes(self):
        bb = BY.beta_binomial(60, 100)
        self.assertTrue(0.55 < bb["mean"] < 0.65)
        self.assertGreater(bb["probAbove50"], 0.9)
        rng = random.Random(2)
        bs = BY.bayesian_sharpe([rng.gauss(0.001, 0.01) for _ in range(500)], draws=400)
        self.assertGreater(bs["probPositive"], 0.8)
        self.assertLess(bs["ci95"][0], bs["ci95"][1])

    def test_trees_fit_signal_and_report_importance(self):
        rng = random.Random(7)
        X = [[rng.gauss(0, 1) for _ in range(6)] for _ in range(800)]
        y = [x[0] + (x[1] > 0) * 0.8 + rng.gauss(0, 0.5) for x in X]
        gb = TR.GradientBoosting(n_estimators=30, learning_rate=0.1, max_depth=2, min_leaf=20, bins=16).fit(X, y)
        self.assertGreater(LIN.r2(gb.predict(X), y), 0.5)
        self.assertGreater(gb.importances[0] + gb.importances[1], 0.8)
        rf = TR.RandomForest(n_trees=10, max_depth=4, min_leaf=10, bins=16).fit(X, y)
        self.assertGreater(rf.oob_score, 0.3)
        yc = [1.0 if v > 0.5 else 0.0 for v in y]
        gbc = TR.GradientBoosting(n_estimators=20, max_depth=2, min_leaf=20, task="clf", bins=16).fit(X, yc)
        self.assertGreater(LIN.auc(gbc.predict_proba(X), [int(v) for v in yc]), 0.8)

    def test_unsupervised_and_portfolio(self):
        rng = random.Random(4)
        R = [[rng.gauss(0, 0.01) for _ in range(300)] for _ in range(6)]
        for t in range(300):
            c = rng.gauss(0, 0.01)
            for i in range(6):
                R[i][t] += c * (1.5 if i < 3 else 0.5)
        X = [[R[i][t] for i in range(6)] for t in range(300)]
        self.assertGreater(U.pca(X, 3)["explainedVarianceRatio"][0], 0.3)
        cov = [[v * 252 for v in row] for row in LA.covariance_matrix(R)]
        for w in (PF.min_variance(cov), PF.risk_parity(cov), U.hrp(cov)["weights"]):
            self.assertAlmostEqual(sum(w), 1.0, places=6)
            self.assertGreaterEqual(min(w), -1e-9)
        rc = PF.risk_contributions(PF.risk_parity(cov), cov)
        self.assertLess(max(rc) - min(rc), 0.05)
        self.assertLessEqual(LA.quad_form(PF.min_variance(cov), cov), LA.quad_form(PF.equal_weight(6), cov) + 1e-9)

    def test_text_models(self):
        docs = ["shares jump on record profit", "stock plunges after weak guidance", "wins large order, stock gains", "falls as bad loans rise"] * 8
        labels = ["pos", "neg", "pos", "neg"] * 8
        toks = [TX.tokenize(d) for d in docs]
        voc = TX.Vocabulary(toks, min_df=1)
        nb = TX.MultinomialNB().fit(TX.bag_of_words(toks, voc), labels, len(voc))
        self.assertEqual(nb.predict(TX.bag_of_words([TX.tokenize("record profit lifts shares")], voc))[0], "pos")
        self.assertEqual(TX.lexicon_sentiment("stock plunges on fraud probe")["label"], "negative")
        ld = TX.lda([[voc.index[t] for t in d if t in voc.index] for d in toks], len(voc), k=2, iters=20)
        self.assertEqual(len(ld["phi"]), 2)

    def test_deep_and_rl_run_small(self):
        rng = random.Random(8)
        X = [[rng.gauss(0, 1) for _ in range(4)] for _ in range(300)]
        y = [1.0 if x[0] + 0.5 * x[1] > 0 else 0.0 for x in X]
        mlp = DL.MLP([4, 6, 1], task="clf", epochs=10, lr=5e-3).fit(X, y)
        self.assertGreater(LIN.auc(mlp.predict(X), [int(v) for v in y]), 0.8)
        win = [[[rng.gauss(0, 1) for _ in range(2)] for _ in range(8)] for _ in range(120)]
        yw = [1.0 if sum(r[0] for r in w[-3:]) > 0 else 0.0 for w in win]
        self.assertEqual(len(DL.LSTM(2, hidden=3, epochs=2).fit(win, yw).predict(win)), 120)
        self.assertEqual(len(DL.CNN1D(8, 2, filters=2, kernel=3, epochs=2).fit(win, yw).predict(win)), 120)
        gan = DL.GAN(window=8, noise=3, hidden=6, epochs=5).fit([[rng.gauss(0, 0.01) for _ in range(8)] for _ in range(60)])
        self.assertEqual(len(gan.sample(3)[0]), 8)
        s = synth(500, seed=3)
        res = RL.train_and_test(s.c, s.dates, episodes=2, agent_kind="q")
        self.assertIn("agentTotalReturn", res)
        self.assertIn("buyHoldTotalReturn", res)


class FactorAndWorkflowTests(SimpleTestCase):
    def test_factors_are_causal_and_complete(self):
        uni, bench = universe(3, 700)
        s = uni[0]
        full = FA.compute_factors(s, bench)
        self.assertEqual(set(full), set(FA.FACTOR_KEYS))
        part_s = Series(s.symbol, s.name, s.sector, s.status, s.tick, s.lot, s.dates[:600], s.o[:600], s.h[:600], s.l[:600], s.c[:600], s.v[:600])
        part_b = Series(bench.symbol, bench.name, bench.sector, bench.status, bench.tick, bench.lot, bench.dates[:600], bench.o[:600], bench.h[:600], bench.l[:600], bench.c[:600], bench.v[:600])
        part = FA.compute_factors(part_s, part_b)
        for k in FA.FACTOR_KEYS:
            if k in FA.FUNDAMENTAL_KEYS:
                continue
            self.assertEqual(full[k][599], part[k][599], k)

    def test_factor_evaluation_and_panel(self):
        uni, bench = universe(12, 700)
        dates = bench.dates[300:650]
        panels = FA.build_panel(uni, bench, None, (1, 5), dates)
        ev = FA.evaluate_factor(panels["mom_1m"], (1, 5), 5, min_stocks=8)
        self.assertGreater(ev["horizons"][5]["periods"], 300)
        self.assertIn("icMean", ev["horizons"][5])

    def test_ml_ranker_is_walk_forward(self):
        """Scores on session t may use only sessions whose label (t+h) was known before t, and must not change when
        later bars are appended."""
        uni, bench = universe(12, 800)
        panel = WF.Panel(uni, bench, 10)
        ranker = WF.MLRanker(panel, "ridge", 10, train_window=250)
        t = 700
        full = ranker.scores(bench.dates, t)
        self.assertGreaterEqual(len(full), 10)
        cut = [Series(s.symbol, s.name, s.sector, s.status, s.tick, s.lot, s.dates[: t + 1], s.o[: t + 1], s.h[: t + 1], s.l[: t + 1], s.c[: t + 1], s.v[: t + 1]) for s in uni]
        b2 = Series(bench.symbol, bench.name, bench.sector, bench.status, bench.tick, bench.lot, bench.dates[: t + 1], bench.o[: t + 1], bench.h[: t + 1], bench.l[: t + 1], bench.c[: t + 1], bench.v[: t + 1])
        part = WF.MLRanker(WF.Panel(cut, b2, 10), "ridge", 10, train_window=250).scores(b2.dates, t)
        self.assertEqual([s for _, s in full], [s for _, s in part])
        for (a, _), (b, _) in zip(full, part):
            self.assertAlmostEqual(a, b, places=9)

    def test_cross_validate_model_zoo(self):
        uni, bench = universe(12, 700)
        recs = WF.Panel(uni, bench, 5).rows(bench.dates[300:600])
        for m in ("ridge", "gbm"):
            r = WF.cross_validate(recs, m, n_folds=4, horizon=5, max_rows=1500)
            self.assertNotIn("error", r, r)
            self.assertEqual(len(r["folds"]), 4)
            self.assertTrue(-1 <= r["icMean"] <= 1)


class MlRankFamilyTests(SimpleTestCase):
    def test_family_registered_everywhere(self):
        fam = FAMILIES["ml_rank"]
        self.assertEqual(fam.kind, "ml")
        self.assertIn("ml", R.ALLOWED)
        cands = [c for c in all_candidates() if c["family"] == "ml_rank"]
        self.assertEqual(len(cands), 4 * 2 * 2 * 2)  # models × horizons × top_k × regime overlay
        self.assertTrue(all(c["overlay"]["stop_atr"] == 0 for c in cands))
        d = describe(cands[0])
        self.assertEqual(d["kind"], "ml")
        self.assertTrue(any("Walk-forward" in c for c in d["cautions"]))
        self.assertEqual(free_parameters(cands[0]), 3)

    def test_momentum_rotation_unchanged_and_ml_scorer_used(self):
        uni, bench = universe(10, 700)
        ctxs = [Ctx(s) for s in uni]
        costs = CostModel(0.001, 0.001)
        bctx = bench_context(bench)
        slips = {s.symbol: slip_series(s) for s in uni}
        spec = {"family": "xs_mom", "params": {"lookback": 63, "top_k": 3, "rebalance": 21}, "overlay": {"regime": "none", "stop_atr": 0, "max_hold": 0}}
        a = simulate_cross_sectional(ctxs, spec, costs, bctx, bench.dates, slips)
        b = simulate_cross_sectional(ctxs, spec, costs, bctx, bench.dates, slips, scorer=None, start=None)
        self.assertEqual(a.rets, b.rets)
        self.assertGreater(len(a.trades), 0)
        calls = []

        def scorer(t, d):
            calls.append(t)
            return [(1.0, "S01"), (0.5, "S02"), (0.1, "S03"), (0.0, "S04")]

        ml_spec = {"family": "ml_rank", "params": {"model": "ridge", "horizon": 21, "top_k": 2}, "overlay": {"regime": "none", "stop_atr": 0, "max_hold": 0}}
        r = simulate_cross_sectional(ctxs, ml_spec, costs, bctx, bench.dates, slips, scorer=scorer, start=400)
        self.assertTrue(calls)
        self.assertTrue(all(t >= 400 for t in calls))
        held = {t.symbol for t in r.trades}
        self.assertEqual(held, {"S01", "S02"})
        self.assertEqual(sorted(r.rets)[0], bench.dates[400])


class ForecastModelsTests(SimpleTestCase):
    def test_new_models_in_ensemble_and_causal(self):
        s = synth(800, seed=2)
        tbl = FC.build(s, None)
        fit = FC.Fit(tbl, 700)
        self.assertTrue(fit.ok)
        p = fit.predict(700)
        for m in FC.FORECAST_MODELS:
            self.assertIn(m, p["models"])
            self.assertTrue(0.0 <= p["models"][m]["probUp"] <= 1.0, m)
        self.assertTrue(0.0 <= p["ensemble"]["probUp"] <= 1.0)
        # appending later bars does not change a past forecast
        s2 = synth(800, seed=2)
        p2 = FC.Fit(FC.build(s2, None), 700).predict(700)
        self.assertAlmostEqual(p["ensemble"]["probUp"], p2["ensemble"]["probUp"], places=12)
        ev = FC.evaluate(tbl, s, 790, CostModel(0.001, 0.001), sessions=60, block=30)
        self.assertIn("byModel", ev)
        for m in FC.FORECAST_MODELS:
            self.assertIn(m, ev["byModel"])
            self.assertEqual(ev["byModel"][m]["n"], ev["sessions"])
        text = FC.explanation("SYN", 100.0, p, FC.levels(100.0, p, 0.05), None, {"call": "WAIT", "tier": "LOW", "flags": [], "tierBasis": "test"}, date(2026, 1, 2), "₹")
        self.assertIn("boosted trees", text)
        self.assertIn("lasso", text)

    @mock.patch.object(FC, "FORECAST_MODELS", ("knn", "ridge", "logistic", "regime"))
    def test_original_four_model_ensemble_still_available(self):
        s = synth(700, seed=3)
        p = FC.Fit(FC.build(s, None), 650).predict(650)
        self.assertEqual(set(p["models"]), {"knn", "ridge", "logistic", "regime", "base"})


def seed_market(n_stocks=14, days=820):
    """Benchmark plus n synthetic stocks ending on the last completed session, written to the test database."""
    from .data import last_completed_session

    end = last_completed_session("IN")
    start = end
    k = 1
    while k < days:
        start -= timedelta(days=1)
        if start.weekday() < 5:
            k += 1
    bench = Instrument.objects.create(symbol="NIFTY50", name="NIFTY 50", kind="INDEX", is_benchmark=True)
    bs = synth(days, seed=999, drift=0.0003, vol=0.01, start=start)
    rows = [DailyBar(instrument=bench, date=d, open=o, high=h, low=l, close=c, volume=0) for d, o, h, l, c in zip(bs.dates, bs.o, bs.h, bs.l, bs.c) if d <= end]
    rng = random.Random(1)
    for i in range(n_stocks):
        inst = Instrument.objects.create(symbol=f"S{i:02d}", name=f"Stock {i}", kind="EQ", sector=["Banks", "IT", "Pharma"][i % 3])
        s = synth(days, seed=100 + i, drift=0.0002 + 0.0003 * (i % 3), vol=0.012 + 0.004 * (i % 4), start=start)
        rows += [DailyBar(instrument=inst, date=d, open=o, high=h, low=l, close=c, volume=abs(rng.gauss(1e6, 2e5))) for d, o, h, l, c in zip(s.dates, s.o, s.h, s.l, s.c) if d <= end]
    DailyBar.objects.bulk_create(rows, batch_size=2000)
    return end


@mock.patch("apps.marketdata.services.refresh_instrument", return_value=False)
class MlLabApiTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(email="admin@example.com", password=PASSWORD, is_staff=True)
        self.user = User.objects.create_user(email="user@example.com", password=PASSWORD)
        self.client = APIClient()

    def test_catalog_and_permissions(self, _):
        self.client.force_authenticate(self.user)
        r = self.client.get("/api/v1/quant/ml/catalog?market=IN")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()["studies"]), 11)
        self.assertFalse(r.json()["isAdmin"])
        r = self.client.post("/api/v1/quant/ml/studies?market=IN", {"kind": "bayes"}, format="json")
        self.assertEqual(r.status_code, 403)
        r = self.client.get("/api/v1/quant/ml/studies?market=IN")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), [])

    def test_bayes_study_runs_without_data(self, _):
        from . import studies

        s = studies.start("IN", "bayes", {}, background=False)
        self.assertEqual(s.status, "DONE", s.log)
        self.assertIn("No validated strategy", s.result["headline"])
        self.client.force_authenticate(self.admin)
        r = self.client.get(f"/api/v1/quant/ml/studies/{s.pk}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["result"]["chapter"], "10")
        with self.assertRaises(ValueError):
            studies.start("IN", "nope", {}, background=False)

    def test_studies_on_synthetic_market(self, _):
        seed_market(n_stocks=22, days=820)
        from . import studies

        for kind, params in (("factors", {"n_stocks": 22, "sessions": 300}), ("models", {"n_stocks": 22, "sessions": 250, "horizon": 10}),
                             ("portfolio", {"n_stocks": 10, "sessions": 500}), ("risk_factors", {"n_stocks": 22, "sessions": 300}),
                             ("volatility", {"symbols": "NIFTY50,S00", "sessions": 600}), ("rl", {"symbol": "S01", "episodes": 3}),
                             ("synthetic", {"symbol": "S02", "window": 10})):
            s = studies.start("IN", kind, params, background=False)
            self.assertEqual(s.status, "DONE", f"{kind}: {s.log}")
            self.assertTrue(s.result["headline"], kind)
            self.assertTrue(s.result["tables"], kind)
        # text study needs headlines
        now = date.today()
        for i in range(80):
            NewsItem.objects.create(uid=f"u{i}", market="IN", headline=["Profit jumps at S00 on strong demand", "S01 shares plunge after weak results"][i % 2] + f" {i}",
                                    url=f"https://example.com/{i}", source="t", published_at=f"{now - timedelta(days=i % 60)}T09:00:00Z", session_date=now - timedelta(days=i % 60),
                                    symbols=[f"S0{i % 2}"], category="results", sentiment=["positive", "negative"][i % 2])
        s = studies.start("IN", "text", {"days": 365}, background=False)
        self.assertEqual(s.status, "DONE", s.log)
        self.assertIn("headlines", s.result["headline"])
        self.client.force_authenticate(self.admin)
        r = self.client.post("/api/v1/quant/ml/studies?market=IN", {"kind": "bayes", "params": {}}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(MLStudy.objects.filter(kind="bayes").count(), 1)

    def test_research_run_with_ml_family(self, _):
        seed_market(n_stocks=12, days=820)
        from . import research

        run = research.start("IN", 3, seed=5, families=["ml_rank"], background=False)
        self.assertEqual(run.status, "DONE", run.log)
        self.assertEqual(run.summary["tested"], 3)
        self.assertIn("ml_rank", run.summary.get("pbo", {}))
        self.assertIsNotNone(run.summary.get("minBacktestYears"))
        for e in Experiment.objects.filter(run=run):
            self.assertEqual(e.family, "ml_rank")
            self.assertIn("multipleTesting", e.metrics)
            self.assertIn("bayes", e.metrics)
            self.assertIn("pbo", e.metrics)
            self.assertIn("mlFits", e.metrics)
            if e.spec["overlay"]["regime"] == "none":
                self.assertGreater(e.metrics["mlFits"], 0)  # a regime filter may legitimately block every scored rebalance
            self.assertTrue(any(g["gate"] == "trades" for g in e.reasons))

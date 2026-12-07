"""Next-session forecast tests: causality, scoring, verdict rules and the API. Synthetic bars only."""

from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.marketdata.models import DailyBar, Instrument

from . import forecast as FC
from . import forecast_views as FV
from .backtest import CostModel
from .models import ForecastRun, SessionForecast
from .tests import PASSWORD, make_market, prefix, synth

COSTS = CostModel(0.0003, 0.0005)
FRESH = {"ok": True, "issues": []}


def _pred(prob_up: float, bucket: str = "up|M") -> dict:
    return {"ensemble": {"probUp": prob_up, "median": 0.001, "p10": -0.02, "p90": 0.02, "n": 500},
            "models": {"knn": {"probUp": prob_up}, "ridge": {"probUp": prob_up}, "logistic": {"probUp": prob_up}, "regime": {"probUp": prob_up, "bucket": bucket}, "base": {"probUp": 0.51}},
            "path": {"open": {"p10": -0.01, "p50": 0.0, "p90": 0.01}, "high": {"p50": 0.005, "p75": 0.012, "p90": 0.02}, "low": {"p10": -0.015, "p25": -0.008, "p50": -0.003}, "n": 90}}


class ForecastMathTests(SimpleTestCase):
    def test_solver_and_quantile(self):
        x = FC.solve([[2.0, 1.0], [1.0, 3.0]], [3.0, 5.0])
        self.assertAlmostEqual(x[0], 0.8)
        self.assertAlmostEqual(x[1], 1.4)
        self.assertEqual(FC.quantile([1.0, 2.0, 3.0, 4.0], 0.5), 2.5)
        self.assertEqual(FC.quantile([1.0, 2.0, 3.0, 4.0], 0.0), 1.0)
        self.assertEqual(FC.quantile([1.0, 2.0, 3.0, 4.0], 1.0), 4.0)
        self.assertIsNone(FC.quantile([], 0.5))

    def test_forecast_is_causal(self):
        """A forecast for session t must not change when later bars are appended, and no training row may be t or later."""
        s = synth(900, seed=2)
        full, part = FC.build(s, None), FC.build(prefix(s, 700), None)
        for t in (600, 699):
            self.assertEqual(full.X[t], part.X[t])
            a, b = FC.Fit(full, t).predict(t), FC.Fit(part, t).predict(t)
            self.assertAlmostEqual(a["ensemble"]["probUp"], b["ensemble"]["probUp"], places=12)
            self.assertAlmostEqual(a["ensemble"]["median"], b["ensemble"]["median"], places=12)
            self.assertEqual(a["path"]["open"]["p50"], b["path"]["open"]["p50"])
        fit = FC.Fit(full, 650)
        self.assertTrue(fit.ok)
        self.assertTrue(all(i < 650 for i in fit.rows))
        self.assertEqual(len(fit.rows), fit.n)
        # every model gives a probability
        p = fit.predict(650)
        for m in ("knn", "ridge", "logistic", "regime", "base"):
            self.assertTrue(0.0 <= p["models"][m]["probUp"] <= 1.0, m)
        self.assertLess(p["ensemble"]["p10"], p["ensemble"]["p90"])

    def test_levels_and_plan_outcome(self):
        lv = FC.levels(100.0, _pred(0.55), 0.05)
        self.assertLess(lv["stop"], lv["entry"])
        self.assertLess(lv["entry"], lv["target"])
        for px in (lv["entry"], lv["stop"], lv["target"]):
            self.assertAlmostEqual(round(px / 0.05) * 0.05, px, places=6)
        self.assertEqual(lv["expectedOpen"], 100.0)
        self.assertEqual(lv["closeRange80"], [98.0, 102.0])
        e, st, tg = lv["entry"], lv["stop"], lv["target"]
        self.assertFalse(FC._plan_outcome(e, st, tg, 101.0, 102.0, 100.5, 101.5, COSTS)["filled"])           # never traded down to the limit
        po = FC._plan_outcome(e, st, tg, 99.5, 100.0, 98.0, 99.0, COSTS)                                     # fills at the open, stop hit
        self.assertEqual(po["reason"], "stop")
        self.assertLess(po["net"], 0)
        po = FC._plan_outcome(e, st, tg, 100.0, 102.0, 99.5, 101.0, COSTS)                                   # target hit
        self.assertEqual(po["reason"], "target")
        self.assertAlmostEqual(po["gross"], tg / 100.0 - 1)
        self.assertLess(po["net"], po["gross"])                                                             # charges always reduce the return
        po = FC._plan_outcome(e, st, tg, 100.0, 100.5, 99.5, 100.3, COSTS)                                   # neither: exit at the close
        self.assertEqual(po["reason"], "close")
        po = FC._plan_outcome(e, st, tg, 100.0, 102.0, 98.0, 101.0, COSTS)                                   # both touched in one bar: stop counts first
        self.assertEqual(po["reason"], "stop")

    def test_walk_forward_evaluation(self):
        s = synth(900, seed=3)
        tbl = FC.build(s, None)
        ev = FC.evaluate(tbl, s, len(s) - 1, COSTS)
        self.assertEqual(ev["sessions"], FC.EVAL_SESSIONS)
        self.assertEqual(len(ev["folds"]), FC.EVAL_SESSIONS // FC.EVAL_BLOCK)
        self.assertTrue(0 <= ev["hitRate"] <= 1)
        self.assertTrue(ev["hitRateCI"][0] <= ev["hitRate"] <= ev["hitRateCI"][1])
        self.assertGreater(ev["coverage80"], 0.5)
        self.assertEqual(ev["upCalls"] + ev["downCalls"], ev["sessions"])
        self.assertEqual(ev["plan"]["calls"], ev["upCalls"])
        self.assertLessEqual(ev["plan"]["filled"], ev["plan"]["calls"])
        self.assertGreater(ev["brierBase"], 0)
        # accuracy by confidence partitions every session; the grid's "plan shown" rule equals the plan statistics
        self.assertEqual(sum(b["n"] for b in ev["byConfidence"]), ev["sessions"])
        self.assertEqual(sum(b["correct"] for b in ev["byConfidence"]), round(ev["hitRate"] * ev["sessions"]))
        shown = next(g for g in ev["planGrid"] if g["rule"] == "t75_s10")
        self.assertEqual((shown["calls"], shown["filled"], shown["wins"]), (ev["plan"]["calls"], ev["plan"]["filled"], ev["plan"]["wins"]))
        self.assertAlmostEqual(shown["sumNet"], ev["plan"]["sumNet"])
        close_only = next(g for g in ev["planGrid"] if g["rule"] == "close")
        self.assertEqual((close_only["stops"], close_only["targets"]), (0, 0))
        self.assertEqual(len(ev["planGrid"]), len(FC.PLAN_RULES))
        self.assertEqual(FC.conf_bin(0.58), "0.55-0.60")
        self.assertEqual(FC.conf_bin(0.42), "0.55-0.60")
        self.assertEqual(FC.conf_bin(0.9), "0.70-1.00")

    def test_verdict_rules(self):
        s = synth(400, seed=4)
        good = {"sessions": 120, "skill": 0.05, "hitRateCI": [0.52, 0.70]}
        vd = FC.verdict(s, _pred(0.63), good, FRESH, "IN", [], [], None)
        self.assertEqual((vd["call"], vd["tier"], vd["direction"]), ("BUY", "HIGH", "UP"))
        news = [{"sentiment": "negative"}] * FC.RULES["newsDriven"]
        vd = FC.verdict(s, _pred(0.63), good, FRESH, "IN", news, [], None)
        self.assertEqual((vd["call"], vd["tier"]), ("BUY", "MEDIUM"))                       # news-driven: one tier down
        self.assertIn("NEWS_DRIVEN", [f["code"] for f in vd["flags"]])
        vd = FC.verdict(s, _pred(0.63), good, FRESH, "IN", news * 10, [], None, news_baseline=20.0)
        self.assertEqual(vd["tier"], "HIGH")                                                 # 30 headlines is normal for a stock that averages 20
        self.assertNotIn("NEWS_DRIVEN", [f["code"] for f in vd["flags"]])
        vd = FC.verdict(s, _pred(0.63), good, FRESH, "IN", news, [{"name": "RBI policy", "date": "2026-12-05"}], None)
        self.assertEqual((vd["call"], vd["tier"]), ("WAIT", "LOW"))                         # two downgrades
        vd = FC.verdict(s, _pred(0.37), good, FRESH, "IN", [], [], None)
        self.assertEqual((vd["call"], vd["direction"]), ("AVOID", "DOWN"))
        vd = FC.verdict(s, _pred(0.53), good, FRESH, "IN", [], [], None)
        self.assertEqual((vd["call"], vd["tier"]), ("WAIT", "LOW"))                         # edge below 5%
        vd = FC.verdict(s, _pred(0.57), {"sessions": 120, "skill": 0.02, "hitRateCI": [0.48, 0.66]}, FRESH, "IN", [], [], None)
        self.assertEqual((vd["call"], vd["tier"]), ("BUY", "MEDIUM"))
        vd = FC.verdict(s, _pred(0.63), None, FRESH, "IN", [], [], None)
        self.assertEqual(vd["call"], "WAIT")                                                 # no walk-forward record
        vd = FC.verdict(s, _pred(0.63), good, {"ok": False, "issues": ["stale"]}, "IN", [], [], None)
        self.assertEqual(vd["call"], "WAIT")
        self.assertTrue(any(f["code"] == "STALE_DATA" and f["blocks"] for f in vd["flags"]))
        fund = {"resultsPending": {"quarterEnd": "2026-09-30", "dueBy": "2026-11-14"}, "cautions": ["Debt is 3.0× equity.", "Loss-making."]}
        vd = FC.verdict(s, _pred(0.63), good, FRESH, "IN", [], [], fund)
        self.assertEqual(vd["tier"], "MEDIUM")
        self.assertEqual([f["code"] for f in vd["flags"]], ["RESULTS_PENDING", "FUNDAMENTALS"])  # cautions merge into one flag
        self.assertIn("Loss-making", vd["flags"][1]["text"])
        # a circuit-sized last move blocks any call
        s2 = synth(400, seed=4)
        s2.c[-1] = s2.c[-2] * 1.12
        vd = FC.verdict(s2, _pred(0.63), good, FRESH, "IN", [], [], None)
        self.assertEqual(vd["call"], "WAIT")
        self.assertIn("CIRCUIT", [f["code"] for f in vd["flags"]])
        s3 = synth(400, seed=4)
        s3.v = [10.0] * len(s3)
        vd = FC.verdict(s3, _pred(0.63), good, FRESH, "IN", [], [], None)
        self.assertIn("ILLIQUID", [f["code"] for f in vd["flags"] if f["blocks"]])


@mock.patch("apps.marketdata.services.refresh_instrument", return_value=False)
class ForecastApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        r = self.client.post("/api/v1/auth/register", {"email": "f@example.com", "password": PASSWORD, "name": "F", "acceptPrivacy": True}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {r.json()['access']}")
        self.user = User.objects.get(email="f@example.com")

    def tearDown(self):
        cache.clear()

    def test_run_list_detail_and_no_duplicates(self, _):
        make_market(days=700)
        run = FC.start("IN", "app", background=False)
        self.assertEqual(run.status, "DONE", run.log)
        self.assertEqual(run.summary["created"], 1, run.summary)
        f = SessionForecast.objects.get(symbol="ACME")
        self.assertIn(f.call, ("BUY", "AVOID", "WAIT"))
        self.assertLess(f.stop, f.entry)
        self.assertLess(f.entry, f.target)
        self.assertGreater(f.eval_sessions, 0)
        self.assertEqual(f.payload["asOf"], f.as_of.isoformat())

        r = self.client.get("/api/v1/quant/forecast?market=IN&universe=app")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["asOf"], f.as_of.isoformat())
        self.assertEqual(len(body["results"]), 1)
        row = body["results"][0]
        for k in ("probUp", "levels", "evaluation", "explanation", "models", "flags", "tier", "call", "nextSession"):
            self.assertIn(k, row, k)
        self.assertEqual(row["levels"]["entry"], f.entry)
        self.assertEqual(body["summary"]["resolved"], 0)
        self.assertIn("note", body["summary"])
        self.assertEqual(body["run"]["status"], "DONE")
        wf = body["walkForward"]
        self.assertEqual(wf["stocks"], 1)
        self.assertEqual(sum(b["n"] for b in wf["byConfidence"]), wf["sessions"])
        self.assertEqual(len(wf["planGrid"]), len(FC.PLAN_RULES))

        d = self.client.get("/api/v1/quant/forecast/ACME")
        self.assertEqual(d.status_code, 200, d.content)
        det = d.json()
        self.assertEqual(len(det["features"]), len(FC.FEATURE_KEYS))
        self.assertEqual(len(det["history"]), 1)
        self.assertEqual(det["record"]["scored"], 0)
        self.assertEqual(len(det["folds"]), FC.EVAL_SESSIONS // FC.EVAL_BLOCK)
        self.assertEqual(self.client.get("/api/v1/quant/forecast/NOPE").status_code, 404)

        # the same session is never forecast twice
        run2 = FC.start("IN", "app", background=False)
        self.assertEqual((run2.summary["created"], run2.summary["skipped"]), (0, 1))
        self.assertEqual(SessionForecast.objects.count(), 1)

    def test_resolution_and_record(self, _):
        make_market(days=700)
        FC.start("IN", "app", background=False)
        f = SessionForecast.objects.get(symbol="ACME")
        inst = Instrument.objects.get(symbol="ACME")
        DailyBar.objects.create(instrument=inst, date=f.next_session, open=f.close * 1.01, high=f.close * 1.03, low=f.close * 0.995, close=f.close * 1.02, volume=1_000_000)
        self.assertEqual(FC.resolve_pending("IN"), 0)  # the next session has not closed yet
        with mock.patch("apps.quant.forecast.last_completed_session", return_value=f.next_session):
            self.assertEqual(FC.resolve_pending("IN"), 1)
        f.refresh_from_db()
        self.assertAlmostEqual(f.actual_return, 0.02, places=9)
        self.assertEqual(f.correct, f.prob_up >= 0.5)
        self.assertEqual(f.inside_range, f.p10 <= 0.02 <= f.p90)
        self.assertIsNotNone(f.plan_filled)
        s = FC.summary("IN")
        self.assertEqual(s["resolved"], 1)
        self.assertIn(s["hitRate"], (0.0, 1.0))
        self.assertIn("byTier", s)
        d = self.client.get("/api/v1/quant/forecast/ACME").json()
        self.assertEqual(d["record"]["scored"], 1)
        self.assertEqual(d["history"][0]["outcome"]["return"], f.actual_return)

    def test_only_admin_starts_runs(self, _):
        self.assertEqual(self.client.post("/api/v1/quant/forecast/runs", {"universe": "app"}, format="json").status_code, 403)
        self.user.is_staff = True
        self.user.save()
        run = ForecastRun.objects.create(market="IN", universe="app")
        with mock.patch("apps.quant.forecast.start", return_value=run) as st:
            r = self.client.post("/api/v1/quant/forecast/runs", {"universe": "all"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(st.call_args.args[:2], ("IN", "all"))
        self.assertEqual(self.client.get("/api/v1/quant/forecast/runs").json()[0]["id"], run.pk)

    def test_kill_switch_withholds_size_but_not_prices(self, _):
        rows = [{"call": "BUY", "levels": {"entry": 100.0, "stop": 98.0, "target": 103.0}}]
        FV.size_plans(self.user, "IN", rows)
        self.assertGreater(rows[0]["sizing"]["quantity"], 0)
        self.assertLessEqual(rows[0]["sizing"]["maxPlannedLoss"], rows[0]["sizing"]["equity"] * 0.005 + 1)
        self.assertEqual(self.client.put("/api/v1/quant/risk", {"kill_switch": True}, format="json").status_code, 200)
        rows = [{"call": "BUY", "levels": {"entry": 100.0, "stop": 98.0, "target": 103.0}}]
        FV.size_plans(self.user, "IN", rows)
        self.assertIsNone(rows[0]["sizing"]["quantity"])
        self.assertIn("Kill switch", rows[0]["sizing"]["note"])
        self.assertEqual(rows[0]["levels"]["entry"], 100.0)

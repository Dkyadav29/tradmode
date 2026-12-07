"""Execution realism, the market gate and split-aware resolution in the next-session forecaster. Synthetic bars only."""

from datetime import date, timedelta

from django.test import SimpleTestCase, TestCase

from apps.marketdata.models import CorporateAction, DailyBar, Instrument

from . import forecast as FC
from .backtest import CostModel
from .models import ForecastRun, SessionForecast
from .tests import synth
from .tests_forecast import FRESH, _pred

COSTS = CostModel(0.0003, 0.0005)
GOOD_EV = {"sessions": 120, "skill": 0.02, "hitRate": 0.62, "hitRateCI": [0.55, 0.7], "baseHitRate": 0.5, "coverage80": 0.8, "plan": {"filled": 0}}


class PlanOutcomeTests(SimpleTestCase):
    def test_target_counts_only_when_held_from_the_open(self):
        # open above the limit, low reaches the limit later, high reaches the target: order unknown -> exit at close
        po = FC._plan_outcome(entry=100.0, stop=95.0, target=104.0, o=101.0, h=105.0, l=99.5, c=102.0, costs=COSTS)
        self.assertEqual(po["reason"], "close")
        # filled at the open: the whole day's high came after the fill -> target
        po = FC._plan_outcome(entry=100.0, stop=95.0, target=104.0, o=99.0, h=105.0, l=98.5, c=102.0, costs=COSTS)
        self.assertEqual(po["reason"], "target")
        self.assertEqual(po["exit"], 104.0)

    def test_slippage_hits_market_exits_but_not_the_limit_target(self):
        stop = FC._plan_outcome(100.0, 95.0, 110.0, o=99.0, h=100.0, l=94.0, c=96.0, costs=COSTS, slip=0.002)
        self.assertEqual(stop["reason"], "stop")
        self.assertAlmostEqual(stop["exit"], 95.0 * 0.998)
        close = FC._plan_outcome(100.0, 95.0, 110.0, o=99.0, h=101.0, l=98.0, c=100.0, costs=COSTS, slip=0.002)
        self.assertAlmostEqual(close["exit"], 100.0 * 0.998)
        target = FC._plan_outcome(100.0, 95.0, 104.0, o=99.0, h=105.0, l=98.5, c=102.0, costs=COSTS, slip=0.002)
        self.assertEqual(target["exit"], 104.0)
        gap = FC._plan_outcome(100.0, 95.0, 110.0, o=93.0, h=94.0, l=92.0, c=93.5, costs=COSTS, slip=0.002)
        self.assertAlmostEqual(gap["exit"], 93.0 * 0.998)  # gapped through the stop: out at the open

    def test_plan_slippage_is_bounded(self):
        s = synth(300, seed=5)
        v = FC.plan_slippage(s, len(s) - 1)
        self.assertGreater(v, 0.0005)
        self.assertLessEqual(v, 0.02)


class GateTests(TestCase):
    def test_market_gate_turns_a_buy_into_wait_with_a_blocking_flag(self):
        s = synth(400, seed=3)
        open_ctx = {"gateOpen": True, "benchAboveSma200": True, "breadth": 0.55}
        closed_ctx = {"gateOpen": False, "benchAboveSma200": False, "benchClose": 24000.0, "benchSma200": 25000.0, "breadth": 0.31}
        vd_open = FC.verdict(s, _pred(0.65), GOOD_EV, FRESH, "IN", [], [], None, market_ctx=open_ctx)
        self.assertEqual(vd_open["call"], "BUY")
        vd = FC.verdict(s, _pred(0.65), GOOD_EV, FRESH, "IN", [], [], None, market_ctx=closed_ctx)
        self.assertEqual(vd["call"], "WAIT")
        gate = [f for f in vd["flags"] if f["code"] == "MARKET_GATE"]
        self.assertEqual(len(gate), 1)
        self.assertTrue(gate[0]["blocks"])
        self.assertIn("below its 200-session average", gate[0]["text"])
        # AVOID calls are not gated: standing aside needs no bull market
        vd_avoid = FC.verdict(s, _pred(0.35), GOOD_EV, FRESH, "IN", [], [], None, market_ctx=closed_ctx)
        self.assertEqual(vd_avoid["call"], "AVOID")

    def test_limit_locked_session_blocks_and_expiry_is_informational(self):
        s = synth(400, seed=4)
        s.h[-1] = s.l[-1] = s.c[-1]
        s.v[-1] = 1000.0
        vd = FC.verdict(s, _pred(0.65), GOOD_EV, FRESH, "IN", [], [], None)
        self.assertEqual(vd["call"], "WAIT")
        self.assertTrue(any(f["code"] == "CIRCUIT_LOCKED" and f["blocks"] for f in vd["flags"]))
        s2 = synth(400, seed=4)
        vd2 = FC.verdict(s2, _pred(0.65), GOOD_EV, FRESH, "IN", [], [], None, next_session=date(2026, 12, 29))  # last Tuesday of Dec 2026
        exp = [f for f in vd2["flags"] if f["code"] == "FNO_EXPIRY"]
        self.assertEqual(len(exp), 1)
        self.assertFalse(exp[0]["blocks"])
        self.assertFalse(exp[0]["downgrades"])
        self.assertEqual(vd2["call"], "BUY")
        self.assertTrue(FC._monthly_expiry(date(2026, 12, 29), "IN"))
        self.assertFalse(FC._monthly_expiry(date(2026, 12, 22), "IN"))

    def test_market_context_reads_benchmark_and_breadth(self):
        bench = synth(400, seed=9)
        ctx = FC.market_context(bench, "IN")
        self.assertIn(ctx["benchAboveSma200"], (True, False))
        self.assertEqual(ctx["breadthN"], 0)  # no universe in this test database
        self.assertIsNone(ctx["breadth"])


class ResolveTests(TestCase):
    def test_resolution_is_split_aware_and_records_provenance(self):
        inst = Instrument.objects.create(symbol="ACME", name="Acme Ltd", kind="EQ")
        d0, d1 = date(2026, 1, 5), date(2026, 1, 6)
        for d in [d0 - timedelta(days=k) for k in range(1, 30)]:
            if d.weekday() < 5:
                DailyBar.objects.create(instrument=inst, date=d, open=100, high=101, low=99, close=100, volume=100_000)
        DailyBar.objects.create(instrument=inst, date=d0, open=100, high=101, low=99, close=100, volume=100_000)
        DailyBar.objects.create(instrument=inst, date=d1, open=50.2, high=50.9, low=49.6, close=50.5, volume=250_000)  # 2:1 split day
        CorporateAction.objects.create(instrument=inst, ex_date=d1, type="SPLIT", ratio="2:1")
        run = ForecastRun.objects.create(market="IN", universe="all", status="DONE", as_of=d0)
        f = SessionForecast.objects.create(run=run, market="IN", symbol="ACME", as_of=d0, next_session=d1, close=100.0, prob_up=0.6, median=0.005, p10=-0.02, p90=0.03,
                                           expected_open=100.0, entry=99.9, stop=97.0, target=102.0, call="BUY", direction="UP", tier="MEDIUM", payload={})
        n = FC.resolve_pending("IN")
        self.assertEqual(n, 1)
        f.refresh_from_db()
        self.assertAlmostEqual(f.actual_return, 50.5 / 50.0 - 1, places=9)
        self.assertTrue(f.correct)
        self.assertTrue(f.inside_range)
        self.assertEqual(f.payload["resolution"]["adjustFactor"], 0.5)
        self.assertTrue(f.plan_filled)
        self.assertNotEqual(f.plan_exit_reason, "stop")

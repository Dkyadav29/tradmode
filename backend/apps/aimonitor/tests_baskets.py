"""Basket scorer and paper review. Synthetic bars and picks files only; the real reports folder is never touched."""

import json
import os
import tempfile
from datetime import date, timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.db.models.query import QuerySet
from django.test import TestCase
from django.utils import timezone

from apps.marketdata.adjustments import split_factor
from apps.marketdata.models import CorporateAction, DailyBar, Instrument
from apps.quant.models import ForecastRun, SessionForecast

from . import baskets as B
from . import paper_review as PR
from .tracking import evaluate_pending, record_picks

D0 = date(2026, 1, 5)  # a Monday


def sessions(n: int, start: date = D0) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def make_bars(symbol: str, closes: list[float], highs=None, lows=None, start: date = D0, kind="EQ", benchmark=False) -> Instrument:
    inst, _ = Instrument.objects.get_or_create(symbol=symbol, defaults={"market": "IN", "name": symbol, "kind": kind, "is_benchmark": benchmark})
    for i, (d, c) in enumerate(zip(sessions(len(closes), start), closes)):
        DailyBar.objects.create(instrument=inst, date=d, open=c, high=(highs[i] if highs else c), low=(lows[i] if lows else c), close=c,
                                volume=0 if kind == "INDEX" else 1000)
    return inst


def write_picks(folder: str, as_of: date, picks: list, avoid: list, calls: dict) -> str:
    path = os.path.join(folder, f"picks-{as_of.isoformat()}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"asOf": as_of.isoformat(), "horizon": 20, "picks": picks, "avoid": avoid, "calls": calls}, f)
    return path


def call(close: float, setup: str = "WAIT") -> dict:
    return {"close": close, "setup": setup, "ensemble": "UP", "knn": "UP", "ridge": "UP", "logistic": "UP", "regime": "UP", "monte-carlo": "UP", "base-rate": "UP"}


class BasketScoringTests(TestCase):
    def setUp(self):
        self.history = tempfile.mkdtemp()
        self.out = os.path.join(self.history, "basket-scores.json")
        self.summary_out = os.path.join(self.history, "work", "aimonitor-summary.json")
        make_bars("NIFTY50", [1000, 1010, 1020, 1030, 1040, 1050], kind="INDEX", benchmark=True)  # as_of + 5 completed sessions

    def by_h(self, res: dict) -> dict:
        return {e["horizon"]: e for e in res["dates"]}

    def test_scores_every_horizon_the_benchmark_has_bars_for(self):
        make_bars("AAA", [100, 101, 102, 103, 104, 105])
        make_bars("BBB", [200, 199, 198, 197, 196, 195])
        make_bars("CCC", [50, 50, 51, 52, 53, 55])
        make_bars("DDD", [10, 10, 10, 10, 10, 12])
        write_picks(self.history, D0,
                    picks=[{"symbol": "AAA", "close": 100, "stopLoss": 95, "target": 104.5, "score": 14}, {"symbol": "BBB", "close": 200, "stopLoss": 190, "target": 210, "score": 12}],
                    avoid=[{"symbol": "CCC", "close": 50}],
                    calls={"AAA": call(100, "BUY"), "BBB": call(200, "BUY"), "CCC": call(50, "AVOID"), "DDD": call(10)})
        res = B.score_history(self.history, seed=7)
        self.assertEqual(res["horizons"], [1, 5, 10, 20])
        self.assertEqual(sorted(self.by_h(res)), [1, 5])  # 10 and 20 sessions have not passed
        h1, h5 = self.by_h(res)[1], self.by_h(res)[5]
        self.assertEqual((h1["asOf"], h1["sessions"], h1["exitDate"]), ("2026-01-05", 5, "2026-01-06"))
        tp = h1["baskets"]["topPicks"]
        self.assertEqual(tp["n"], 2)
        self.assertAlmostEqual(tp["mean"], (0.01 - 0.005) / 2)
        self.assertAlmostEqual(tp["median"], (0.01 - 0.005) / 2)
        self.assertEqual(tp["shareUp"], 0.5)
        self.assertEqual((tp["targetFirst"], tp["stopFirst"], tp["neither"]), (0.0, 0.0, 1.0))
        self.assertAlmostEqual(h1["baskets"]["avoid"]["mean"], 0.0)
        self.assertAlmostEqual(h1["baskets"]["setupBuy"]["mean"], tp["mean"])
        self.assertAlmostEqual(h1["baskets"]["universe"]["mean"], (0.01 - 0.005 + 0.0 + 0.0) / 4)
        self.assertAlmostEqual(h1["nifty"], 0.01)
        tp5 = h5["baskets"]["topPicks"]
        self.assertAlmostEqual(tp5["mean"], (0.05 - 0.025) / 2)
        self.assertEqual((tp5["targetFirst"], tp5["stopFirst"]), (0.5, 0.0))  # AAA trades 105 >= 104.5 on the fifth bar; BBB touches nothing
        self.assertAlmostEqual(h5["baskets"]["avoid"]["mean"], 0.10)
        self.assertAlmostEqual(h5["baskets"]["universe"]["mean"], (0.05 - 0.025 + 0.10 + 0.20) / 4)
        self.assertAlmostEqual(h5["nifty"], 0.05)
        self.assertEqual(h5["random"]["n"], 10)
        self.assertEqual(h5["random"]["size"], 2)
        self.assertTrue(0.0 <= h5["topPicksPercentile"] <= 1.0)
        self.assertEqual((res["sessionsTracked"], res["minimumSessions"], res["claimAllowed"]), (5, 60, False))
        agg = res["aggregate"]
        self.assertEqual(set(agg), {"1", "5", "10", "20"})
        self.assertEqual(agg["1"]["dates"], 1)
        self.assertAlmostEqual(agg["1"]["topPicksExcessVsNifty"], (0.01 - 0.005) / 2 - 0.01)
        self.assertAlmostEqual(agg["5"]["topPicksExcessVsRandom"], tp5["mean"] - h5["random"]["mean"])
        self.assertEqual(agg["10"], {"dates": 0, "topPicksExcessVsNifty": None, "topPicksExcessVsRandom": None, "shareDatesBeatRandomMedian": None})

    def test_command_writes_both_files_and_prints_a_table(self):
        make_bars("AAA", [100, 101, 102, 103, 104, 105])
        write_picks(self.history, D0, picks=[{"symbol": "AAA", "close": 100, "stopLoss": 95, "target": 110, "score": 14}], avoid=[], calls={"AAA": call(100, "BUY")})
        out = StringIO()
        call_command("score_baskets", "--history-dir", self.history, "--out", self.out, "--summary-out", self.summary_out, "--seed", "3", stdout=out)
        text = out.getvalue()
        self.assertIn("2026-01-05  1", text)
        self.assertIn("claim allowed: False", text)
        with open(self.out, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual({"generated", "horizons", "dates", "aggregate", "sessionsTracked", "minimumSessions", "claimAllowed"} - set(saved), set())
        self.assertEqual(saved["dates"][0]["baskets"]["topPicks"]["n"], 1)
        with open(self.summary_out, encoding="utf-8") as f:
            summary = json.load(f)
        self.assertEqual(summary["byModelHorizon"], {})
        self.assertEqual(summary["realisedShareUp"], {})

    def test_split_between_as_of_and_exit_is_not_a_crash(self):
        """The Tech Mahindra case: a 1800 close stored before a 2:1 split, bars re-based by the vendor afterwards."""
        days = sessions(6)
        inst = make_bars("SPL", [900, 905, 910, 915, 920, 925])  # the vendor serves every bar in post-split terms
        CorporateAction.objects.create(instrument=inst, ex_date=days[3], type="SPLIT", ratio="2:1")  # between as_of and the h=5 exit
        write_picks(self.history, D0, picks=[{"symbol": "SPL", "close": 1800, "stopLoss": 1700, "target": 1840, "score": 14}], avoid=[], calls={"SPL": call(1800, "BUY")})
        res = self.by_h(B.score_history(self.history))
        self.assertAlmostEqual(res[5]["baskets"]["topPicks"]["mean"], 925 / 900 - 1, places=9)   # +2.8%, not -48.6%
        self.assertAlmostEqual(res[5]["baskets"]["universe"]["mean"], 925 / 900 - 1, places=9)
        self.assertEqual((res[5]["baskets"]["topPicks"]["targetFirst"], res[5]["baskets"]["topPicks"]["stopFirst"]), (1.0, 0.0))  # target 1840 -> 920, hit on bar 4
        # h=1 exits before the ex-date, but the stored bars are already re-based, so the split still has to be counted
        self.assertAlmostEqual(res[1]["baskets"]["topPicks"]["mean"], 905 / 900 - 1, places=9)
        self.assertGreater(res[1]["baskets"]["topPicks"]["mean"], -0.01)
        # inside the window the factor is exactly adjustments.split_factor
        mkt = B.Market({"SPL"}, D0)
        self.assertEqual(mkt.factor(inst.pk, D0, days[5]), split_factor(inst, D0, days[5]))
        self.assertEqual(mkt.factor(inst.pk, D0, days[5]), 0.5)

    def test_manual_adjust_counts_only_up_to_the_bar(self):
        """ADJUST rows are not re-based by the vendor: bars before the ex-date stay in old terms."""
        days = sessions(6)
        inst = make_bars("DEM", [100, 101, 102, 51, 52, 53])  # demerger on bar 3, vendor missed it
        CorporateAction.objects.create(instrument=inst, ex_date=days[3], type="ADJUST", ratio="0.5", source="audit:demerger")
        write_picks(self.history, D0, picks=[], avoid=[], calls={"DEM": call(100, "BUY")})
        res = self.by_h(B.score_history(self.history))
        self.assertAlmostEqual(res[1]["baskets"]["universe"]["mean"], 0.01, places=9)
        self.assertAlmostEqual(res[5]["baskets"]["universe"]["mean"], 53 / 50 - 1, places=9)

    def test_dividend_inside_the_window_is_added_back(self):
        days = sessions(6)
        inst = make_bars("DIV", [100, 98, 98, 98, 98, 98])  # drops by the dividend on the ex-date and stays there
        CorporateAction.objects.create(instrument=inst, ex_date=days[1], type="DIVIDEND", amount=2.0)
        CorporateAction.objects.create(instrument=inst, ex_date=days[0], type="DIVIDEND", amount=50.0)  # on as_of itself: already in the close
        write_picks(self.history, D0, picks=[{"symbol": "DIV", "close": 100, "stopLoss": 90, "target": 110, "score": 10}], avoid=[], calls={"DIV": call(100, "BUY")})
        res = self.by_h(B.score_history(self.history))
        self.assertAlmostEqual(res[1]["baskets"]["topPicks"]["mean"], 0.0, places=9)  # (98 + 2) / 100 - 1
        self.assertAlmostEqual(res[5]["baskets"]["topPicks"]["mean"], 0.0, places=9)
        self.assertAlmostEqual(res[5]["baskets"]["universe"]["mean"], 0.0, places=9)

    def test_random_control_draws_ten_baskets_of_the_pick_size(self):
        symbols = [f"S{i:02d}" for i in range(12)]
        for i, s in enumerate(symbols):
            make_bars(s, [100] + [100 + i * 0.5 + k for k in range(1, 6)])
        make_bars("SHORT", [100, 101])  # only one completed bar after as_of
        write_picks(self.history, D0,
                    picks=[{"symbol": s, "close": 100, "stopLoss": 90, "target": 120, "score": 14} for s in symbols[:3]],
                    avoid=[], calls={**{s: call(100, "BUY") for s in symbols}, "SHORT": call(100)})
        res = self.by_h(B.score_history(self.history, seed=7))
        self.assertEqual(res[1]["baskets"]["universe"]["n"], 13)  # SHORT has one bar
        self.assertEqual(res[5]["baskets"]["universe"]["n"], 12)  # ...but not five
        for h in (1, 5):
            self.assertEqual((res[h]["random"]["n"], res[h]["random"]["size"]), (10, 3))
            self.assertLessEqual(res[h]["random"]["p10"], res[h]["random"]["mean"])
            self.assertLessEqual(res[h]["random"]["mean"], res[h]["random"]["p90"])
            self.assertTrue(0.0 <= res[h]["topPicksPercentile"] <= 1.0)
        baskets = B.random_baskets(symbols, 3, D0, 5, 7)
        self.assertEqual(len(baskets), 10)
        for b in baskets:
            self.assertEqual((len(b), len(set(b))), (3, 3))
            self.assertTrue(set(b) <= set(symbols))
        self.assertEqual(baskets, B.random_baskets(list(reversed(symbols)), 3, D0, 5, 7))  # deterministic, order-independent
        self.assertNotEqual(baskets, B.random_baskets(symbols, 3, D0, 5, 8))
        self.assertEqual(B.random_baskets(symbols[:2], 3, D0, 5, 7)[0].__len__(), 2)  # pool smaller than the basket
        again = self.by_h(B.score_history(self.history, seed=7))
        self.assertEqual(again[5]["random"], res[5]["random"])

    def test_prediction_summary_by_model_and_horizon(self):
        from .tests import picks_payload

        make_bars("ACME", [100, 101, 104, 103, 103, 105], highs=[100, 102, 107, 104, 104, 106], lows=[100, 99, 103, 102, 101, 104])
        record_picks(picks_payload(D0, horizons=(5,)))
        self.assertEqual(evaluate_pending("IN")["evaluated"], 7)
        s = B.prediction_summary("IN")
        self.assertEqual(s["evaluated"], 7)
        e5 = s["byModelHorizon"]["ensemble"]["5"]
        self.assertEqual((e5["n"], e5["directionRight"], e5["insideRange"], e5["stopHit"], e5["targetHit"]), (1, 1.0, 1.0, 0.0, 1.0))
        self.assertAlmostEqual(e5["avgSignedReturn"], 0.05)
        self.assertIn("avgNetSignedReturn", e5)
        self.assertEqual(s["realisedShareUp"], {"5": 1.0})
        self.assertEqual(set(s["byModelHorizon"]), {"ensemble", "knn", "ridge", "logistic", "regime", "monte-carlo", "base-rate"})

    def test_no_files_and_no_benchmark_do_not_crash(self):
        res = B.score_history(tempfile.mkdtemp())
        self.assertEqual((res["dates"], res["files"], res["claimAllowed"]), ([], 0, False))
        self.assertIn("note", res)
        Instrument.objects.filter(symbol="NIFTY50").delete()
        write_picks(self.history, D0, picks=[], avoid=[], calls={"AAA": call(100)})
        res = B.score_history(self.history)
        self.assertEqual(res["dates"], [])
        self.assertIn("benchmark", res["note"])


class PaperReviewTests(TestCase):
    def setUp(self):
        self.run = ForecastRun.objects.create(market="IN", universe="all", as_of=D0)

    def forecast(self, symbol: str, call: str, filled=None, net=None, actual=0.01, correct=True, inside=True, plan=None, resolved=True, reason="close") -> SessionForecast:
        payload = {"evaluation": {"plan": plan if plan is not None else {"calls": 100, "filled": 85, "fillRate": 0.85, "winRate": 0.55, "avgNetReturn": 0.004, "n": 85}}}
        return SessionForecast.objects.create(
            run=self.run, market="IN", symbol=symbol, as_of=D0, next_session=D0 + timedelta(days=1), close=100.0, prob_up=0.6 if call == "BUY" else 0.45,
            median=0.001, p10=-0.02, p90=0.02, expected_open=100.0, entry=100.0, stop=98.0, target=103.0, call=call, direction="UP" if call == "BUY" else "DOWN",
            tier="MEDIUM", payload=payload,
            actual_date=D0 + timedelta(days=1) if resolved else None, actual_open=100.0 if resolved else None, actual_high=101.0 if resolved else None,
            actual_low=99.0 if resolved else None, actual_close=100.0 * (1 + actual) if resolved else None, actual_return=actual if resolved else None,
            correct=correct if resolved else None, inside_range=inside if resolved else None, plan_filled=filled if resolved else None,
            plan_exit_reason=(reason if filled else "not filled") if resolved else "", plan_net_return=net if resolved else None,
            resolved_at=timezone.now() if resolved else None,
        )

    def test_insufficient_below_thirty_fills_and_nothing_is_written(self):
        nets = [0.01, 0.02, -0.005, 0.003, -0.01]
        for i, n in enumerate(nets):
            self.forecast(f"B{i}", "BUY", filled=True, net=n, actual=n, correct=n > 0)
        self.forecast("B9", "BUY", filled=False, actual=0.0, correct=False)
        self.forecast("W1", "WAIT", actual=0.004, correct=True, inside=True)
        self.forecast("W2", "WAIT", actual=-0.03, correct=False, inside=False)
        self.forecast("A1", "AVOID", actual=-0.01, correct=True)
        self.forecast("P1", "BUY", resolved=False)
        before = list(SessionForecast.objects.order_by("pk").values())
        with mock.patch.object(SessionForecast, "save", side_effect=AssertionError("paper_review must not save")), \
             mock.patch.object(QuerySet, "update", side_effect=AssertionError("paper_review must not update")), \
             mock.patch.object(QuerySet, "delete", side_effect=AssertionError("paper_review must not delete")):
            r = PR.review("IN")
        self.assertEqual(list(SessionForecast.objects.order_by("pk").values()), before)
        self.assertEqual(r["drift"]["status"], "insufficient")
        self.assertIn("30", r["drift"]["detail"])
        self.assertEqual((r["resolved"], r["pending"]), (9, 1))
        lp = r["liveBuyPlan"]
        self.assertEqual((lp["calls"], lp["filled"], lp["wins"]), (6, 5, 3))
        self.assertAlmostEqual(lp["winRate"], 0.6)
        self.assertAlmostEqual(lp["meanNetReturn"], sum(nets) / 5)
        self.assertEqual(len(lp["winRateCI95"]), 2)
        self.assertLess(lp["meanNetReturnCI90"][0], lp["meanNetReturn"])
        self.assertEqual(lp["exitReasons"], {"close": 5})
        self.assertEqual(r["backtest"]["n"], 5)
        self.assertAlmostEqual(r["backtest"]["avgNetReturn"], 0.004)
        self.assertAlmostEqual(r["backtest"]["winRate"], 0.55)
        self.assertAlmostEqual(r["direction"]["hitRate"], 5 / 9)  # B0 B1 B3 W1 A1 were right
        self.assertAlmostEqual(r["direction"]["realisedShareUp"], 4 / 9)
        self.assertAlmostEqual(r["coverage80"], 8 / 9)
        self.assertEqual(r["wait"]["n"], 2)
        self.assertAlmostEqual(r["wait"]["meanActualReturn"], (0.004 - 0.03) / 2)
        self.assertAlmostEqual(r["wait"]["meanAbsActualReturn"], (0.004 + 0.03) / 2)
        self.assertEqual(r["wait"]["insideRange"], 0.5)
        self.assertEqual((r["firstAsOf"], r["minimumSessions"]), ("2026-01-05", 60))
        self.assertGreaterEqual(r["sessionsElapsed"], 0)
        out = StringIO()
        path = os.path.join(tempfile.mkdtemp(), "paper-review", "latest.json")
        call_command("paper_review", "--out", path, stdout=out)
        self.assertIn("drift status: insufficient", out.getvalue())
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["drift"]["status"], "insufficient")
        self.assertEqual(list(SessionForecast.objects.order_by("pk").values()), before)

    def test_drift_and_consistent_once_thirty_fills_exist(self):
        for i in range(30):
            self.forecast(f"B{i:02d}", "BUY", filled=True, net=0.01 + (0.001 if i % 2 else -0.001), actual=0.01, plan={"avgNetReturn": -0.003, "winRate": 0.4})
        r = PR.review("IN")
        self.assertEqual(r["liveBuyPlan"]["filled"], 30)
        self.assertEqual(r["drift"]["status"], "drift")  # live ~+1.0% vs backtest -0.3%
        self.assertFalse(r["drift"]["backtestMeanInsideLiveCI90"])
        for f in SessionForecast.objects.all():  # a test fixture edit, not something paper_review does
            f.payload = {"evaluation": {"plan": {"avgNetReturn": 0.0101, "winRate": 1.0}}}
            f.save(update_fields=["payload"])
        self.assertEqual(PR.review("IN")["drift"]["status"], "consistent")

    def test_empty_table(self):
        r = PR.review("IN")
        self.assertEqual((r["resolved"], r["pending"], r["drift"]["status"], r["sessionsElapsed"], r["claimAllowed"]), (0, 0, "insufficient", 0, False))
        self.assertIsNone(r["liveBuyPlan"]["winRate"])
        self.assertIsNone(r["direction"]["hitRate"])
        self.assertIn("insufficient", PR.format_report(r))

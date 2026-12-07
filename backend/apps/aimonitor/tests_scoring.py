"""Split-, dividend- and cost-aware scoring of tracked predictions, and the audited re-score path."""

import json
import os
import tempfile
from datetime import date, timedelta

from django.test import SimpleTestCase, TestCase

from apps.core.models import AuditLog
from apps.marketdata.models import CorporateAction, DailyBar, Instrument

from . import tracking as T
from .models import Prediction, PredictionEvaluation, PredictionRun


def sessions(n: int, start: date = date(2026, 1, 5)) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _pred(run, as_of, symbol="ACME", direction="UP", entry=100.0, stop=90.0, target=115.0, horizon=5, p10=-0.05, p90=0.07) -> Prediction:
    return Prediction.objects.create(run=run, market="IN", as_of=as_of, symbol=symbol, model="ensemble", horizon=horizon, direction=direction,
                                     prob_up=0.6 if direction == "UP" else 0.4, median=0.01, p10=p10, p90=p90, entry_price=entry, stop_loss=stop, target=target)


class ScoreMathTests(TestCase):  # TestCase: round_trip_charges reads the charge schedule table
    def test_split_factor_rebases_levels_so_a_split_is_not_a_crash(self):
        """Tech Mahindra shape: entry 1801 before a 2:1 split, bars around 906 after it."""
        run = PredictionRun(market="IN", as_of=date(2026, 11, 25))
        p = Prediction(run=run, market="IN", as_of=date(2026, 11, 25), symbol="TECHM", model="knn", horizon=5, direction="UP",
                       prob_up=0.6, p10=-0.05, p90=0.07, entry_price=1801.2, stop_loss=1711.0, target=1936.0)
        bars = [(date(2026, 11, 26), 928.95, 902.5, 927.35), (date(2026, 11, 27), 934.7, 906.95, 906.95), (date(2026, 11, 30), 950.5, 897.9, 950.5),
                (date(2026, 12, 1), 952.45, 910.0, 924.45), (date(2026, 12, 2), 918.0, 900.0, 906.5)]
        e = T._score(p, bars, factor=0.5)
        self.assertAlmostEqual(e.actual_return, 906.5 / 900.6 - 1, places=6)
        self.assertFalse(e.stop_hit)
        self.assertEqual(e.adjust_factor, 0.5)
        blind = T._score(p, bars)  # the old behaviour, for contrast
        self.assertLess(blind.actual_return, -0.49)
        self.assertTrue(blind.stop_hit)

    def test_dividend_is_added_to_the_exit_and_costs_make_the_net_figure(self):
        run = PredictionRun(market="IN", as_of=date(2026, 1, 5))
        p = Prediction(run=run, market="IN", as_of=date(2026, 1, 5), symbol="ACME", model="ridge", horizon=5, direction="UP",
                       prob_up=0.6, p10=-0.05, p90=0.07, entry_price=100.0, stop_loss=90.0, target=115.0)
        bars = [(d, 101.0, 97.0, 98.0) for d in sessions(5, date(2026, 1, 6))]
        e = T._score(p, bars, dividends=2.0, charges=0.0024, slip=0.001)
        self.assertAlmostEqual(e.actual_return, 0.0, places=9)
        self.assertFalse(e.correct)
        self.assertAlmostEqual(e.net_signed_return, 0.0 - 0.0024 - 0.002, places=9)
        self.assertEqual(e.dividends, 2.0)

    def test_slippage_and_charges_are_sane(self):
        hist = [(102.0, 98.0, 100.0, 1_000_000)] * 20  # 4% range, 10 crore a day
        s = T.slippage_estimate(hist)
        self.assertGreater(s, 0.004)
        self.assertLess(s, 0.006)
        self.assertEqual(T.slippage_estimate([]), T.BASE_SLIP + 0.002)
        self.assertLessEqual(T.slippage_estimate([(130.0, 70.0, 100.0, 10)] * 20), 0.02)
        rt = T.round_trip_charges("IN")
        self.assertGreater(rt, 0.001)
        self.assertLess(rt, 0.005)


class EvaluatePendingTests(TestCase):
    def setUp(self):
        self.inst = Instrument.objects.create(symbol="ACME", name="Acme Ltd", kind="EQ")
        self.days = sessions(30)
        self.as_of = self.days[9]
        # 100-ish before a 2:1 split on day 12, 50-ish after it (vendor re-based history is what the DB would hold
        # after a reload; here we simply store post-split bars after the ex-date and pre-split ones before it).
        for i, d in enumerate(self.days):
            px = 100.0 + i * 0.5 if i < 12 else (100.0 + i * 0.5) / 2
            DailyBar.objects.create(instrument=self.inst, date=d, open=px, high=px * 1.01, low=px * 0.99, close=px, volume=500_000)
        CorporateAction.objects.create(instrument=self.inst, ex_date=self.days[12], type="SPLIT", ratio="2:1")
        CorporateAction.objects.create(instrument=self.inst, ex_date=self.days[13], type="DIVIDEND", amount=1.0)
        self.run = PredictionRun.objects.create(market="IN", as_of=self.as_of)

    def test_evaluation_is_split_dividend_and_cost_aware(self):
        p = _pred(self.run, self.as_of, entry=104.5, stop=94.0, target=120.0, horizon=5)
        r = T.evaluate_pending("IN")
        self.assertEqual(r["evaluated"], 1)
        e = PredictionEvaluation.objects.get(prediction=p)
        self.assertEqual(e.adjust_factor, 0.5)
        self.assertEqual(e.dividends, 1.0)
        exit_px = DailyBar.objects.get(instrument=self.inst, date=self.days[14]).close
        self.assertAlmostEqual(e.actual_return, (exit_px + 1.0) / (104.5 * 0.5) - 1, places=9)
        self.assertFalse(e.stop_hit)           # 94 * 0.5 = 47: never traded there
        self.assertIsNotNone(e.net_signed_return)
        self.assertLess(e.net_signed_return, e.signed_return)
        self.assertIsNotNone(e.slippage)
        self.assertGreater(e.charges, 0)

    def test_rescore_backs_up_audits_and_replaces(self):
        p = _pred(self.run, self.as_of, entry=104.5, stop=94.0, target=120.0, horizon=5)
        # an old, split-blind evaluation as the earlier code would have written it
        PredictionEvaluation.objects.create(prediction=p, exit_date=self.days[14], exit_price=53.5, actual_return=-0.49, signed_return=-0.49, correct=False,
                                            stop_hit=True, target_hit=False, first_hit="STOP", max_favorable=0.0, max_adverse=-0.5, inside_range=False)
        audits = AuditLog.objects.count()
        with tempfile.TemporaryDirectory() as tmp:
            r = T.rescore(self.as_of, "IN", reason="unit test", backup_dir=tmp)
            self.assertEqual(r["superseded"], 1)
            self.assertEqual(r["reEvaluated"], 1)
            self.assertTrue(os.path.exists(r["backup"]))
            with open(r["backup"], encoding="utf-8") as fh:
                dump = json.load(fh)
            self.assertEqual(dump["rows"][0]["symbol"], "ACME")
            self.assertEqual(dump["reason"], "unit test")
        e = PredictionEvaluation.objects.get(prediction=p)
        self.assertFalse(e.stop_hit)
        self.assertEqual(e.adjust_factor, 0.5)
        self.assertEqual(Prediction.objects.count(), 1)  # predictions untouched
        self.assertGreater(AuditLog.objects.count(), audits)
        self.assertEqual(r["before"]["ensemble|5"]["stopHit"], 1.0)
        self.assertEqual(r["after"]["ensemble|5"]["stopHit"], 0.0)

    def test_append_only_guard_still_blocks_ordinary_deletes(self):
        p = _pred(self.run, self.as_of)
        T.evaluate_pending("IN")
        with self.assertRaises(RuntimeError):
            PredictionEvaluation.objects.filter(prediction=p).delete()
        with self.assertRaises(RuntimeError):
            PredictionEvaluation.objects.get(prediction=p).delete()

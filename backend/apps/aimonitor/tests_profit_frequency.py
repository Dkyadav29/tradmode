"""The nightly per-stock profit-frequency report pools the three recorded-call sources correctly and writes its files."""

import csv
import json
import os
import tempfile
from datetime import date, timedelta

from django.core.management import call_command
from django.test import TestCase

from apps.marketdata.models import DailyBar, Instrument
from apps.quant.models import Decision, ForecastRun, SessionForecast

from .models import Prediction, PredictionEvaluation, PredictionRun


def _sessions(n: int, start: date = date(2026, 1, 5)) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


class ProfitFrequencyTests(TestCase):
    def setUp(self):
        self.inst = Instrument.objects.create(symbol="ACME", market="IN", name="Acme Ltd", sector="Metals", is_active=True)
        self.days = _sessions(40, start=date.today() - timedelta(days=80))
        price = 100.0
        for i, d in enumerate(self.days):
            price *= 1.01 if i % 3 else 0.99  # two up sessions in three
            DailyBar.objects.create(instrument=self.inst, date=d, open=price, high=price * 1.01, low=price * 0.99, close=price, volume=1000)

        run = ForecastRun.objects.create(market="IN", universe="all", status="DONE", as_of=self.days[-2])
        common = dict(run=run, market="IN", symbol="ACME", close=100.0, prob_up=0.6, median=0.004, p10=-0.02, p90=0.03, expected_open=100.2,
                      entry=100.0, stop=98.0, target=103.0, direction="UP", tier="MEDIUM", payload={})
        # three resolved BUY plans: two filled and won, one filled and lost; one AVOID right; one pending BUY
        for i, net in enumerate([0.012, 0.008, -0.015]):
            SessionForecast.objects.create(as_of=self.days[i], next_session=self.days[i + 1], call="BUY", correct=net > 0, plan_filled=True,
                                           plan_net_return=net, actual_return=net, resolved_at=run.created_at, **common)
        SessionForecast.objects.create(as_of=self.days[5], next_session=self.days[6], call="AVOID", correct=True, plan_filled=None,
                                       actual_return=-0.01, resolved_at=run.created_at, **{**common, "direction": "DOWN", "prob_up": 0.4})
        SessionForecast.objects.create(as_of=self.days[-2], next_session=self.days[-1], call="BUY", **common)

        prun = PredictionRun.objects.create(market="IN", as_of=self.days[0])

        def pred(i, horizon, direction="UP"):
            return Prediction.objects.create(run=prun, market="IN", as_of=self.days[i], symbol="ACME", model="ensemble", horizon=horizon, direction=direction,
                                             prob_up=0.6, median=0.01, p10=-0.05, p90=0.07, entry_price=100.0, stop_loss=90.0, target=115.0)

        def evaluate(p, net, first):
            PredictionEvaluation.objects.create(prediction=p, exit_date=self.days[10], exit_price=100 * (1 + net), actual_return=net, signed_return=net,
                                                correct=net > 0, stop_hit=first == "STOP", target_hit=first == "TARGET", first_hit=first,
                                                max_favorable=abs(net), max_adverse=-abs(net) / 2, inside_range=True, net_signed_return=net - 0.002)
        evaluate(pred(0, 5), 0.03, "TARGET")      # profitable after costs
        evaluate(pred(1, 10), -0.02, "STOP")      # loss
        evaluate(pred(2, 20), 0.001, "NONE")      # gross gain, net loss after 0.2% costs
        pred(3, 5)                                # pending, not scored
        # a non-ensemble model row must not be counted
        Prediction.objects.create(run=prun, market="IN", as_of=self.days[0], symbol="ACME", model="knn", horizon=5, direction="UP", prob_up=0.6,
                                  median=0.01, p10=-0.05, p90=0.07, entry_price=100.0, stop_loss=90.0, target=115.0)

        for outcome in ("T1_FIRST", "STOP_FIRST", "EXPIRED", ""):
            Decision.objects.create(market="IN", symbol="ACME", session_date=self.days[0], signal="BUY", action="LONG_ENTRY", entry=100.0, stop=95.0,
                                    payload={}, outcome=outcome)

    def test_pools_sources_and_writes_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            call_command("profit_frequency", market="IN", out_dir=tmp, min_scored=5, top=5, verbosity=0)
            with open(os.path.join(tmp, "profit-frequency.json"), encoding="utf-8") as fh:
                data = json.load(fh)
            with open(os.path.join(tmp, "profit-frequency.csv"), encoding="utf-8-sig", newline="") as fh:
                csv_rows = list(csv.DictReader(fh))
            md = open(os.path.join(tmp, "profit-frequency.md"), encoding="utf-8").read()

        self.assertEqual(len(data["stocks"]), 1)
        r = data["stocks"][0]
        # next-session: 3 filled BUY plans, 2 wins; AI: 3 scored, 1 profitable after costs; decisions: T1 + STOP resolved, 1 win
        self.assertEqual(r["nextSession"]["buyFilled"], 3)
        self.assertEqual(r["nextSession"]["buyWins"], 2)
        self.assertEqual(r["nextSession"]["pending"], 1)
        self.assertEqual(r["nextSession"]["avoidCalls"], 1)
        self.assertEqual(r["nextSession"]["latestCall"], "BUY")
        self.assertEqual(r["aiModels"]["calls"], 4)
        self.assertEqual(r["aiModels"]["scored"], 3)
        self.assertEqual(r["aiModels"]["profitable"], 1)
        self.assertEqual(r["aiModels"]["targetFirst"], 1)
        self.assertEqual(r["decisionEngine"]["buyDecisions"], 4)
        self.assertEqual(r["decisionEngine"]["resolved"], 3)
        self.assertEqual(r["decisionEngine"]["targetFirst"], 1)
        self.assertEqual(r["scoredCalls"], 3 + 3 + 2)
        self.assertEqual(r["profitableCalls"], 2 + 1 + 1)
        self.assertAlmostEqual(r["profitFrequency"], 4 / 8)
        self.assertEqual(r["timesCalledBuy"], 4 + 4 + 4)  # 4 BUY forecasts, 4 ensemble UP predictions, 4 BUY decisions
        self.assertEqual(r["baseSessions"], 39)
        self.assertAlmostEqual(r["baseUpRate"], 26 / 39, places=6)
        self.assertEqual(r["verdict"], "no clear edge yet")
        self.assertEqual(data["totals"]["stocksRanked"], 1)
        self.assertEqual(data["totals"]["pooled"]["scored"], 8)
        self.assertEqual(data["totals"]["bySource"]["aiModels"]["scored"], 3)

        self.assertEqual(len(csv_rows), 1)
        self.assertEqual(csv_rows[0]["Symbol"], "ACME")
        self.assertEqual(csv_rows[0]["Scored calls"], "8")
        self.assertEqual(csv_rows[0]["Profit frequency %"], "50.0")
        self.assertEqual(csv_rows[0]["Next-session: BUY win %"], "66.7")
        self.assertIn("| 1 | ACME | 8 | 4 | 50.0% |", md)

    def test_empty_market_still_writes_a_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            call_command("profit_frequency", market="US", out_dir=tmp, verbosity=0)
            with open(os.path.join(tmp, "profit-frequency.json"), encoding="utf-8") as fh:
                data = json.load(fh)
            md = open(os.path.join(tmp, "profit-frequency.md"), encoding="utf-8").read()
        self.assertEqual(data["stocks"], [])
        self.assertEqual(data["totals"]["pooled"]["scored"], 0)
        self.assertIn("No call has a known outcome yet", md)

"""Fundamentals: parsing the reported statements, derived ratios and the results-pending window."""

from datetime import date
from unittest import mock

from django.test import SimpleTestCase, TestCase

from . import fundamentals as FD
from .models import Fundamental, Instrument

Q_ENDS = ["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]


def _series(type_: str, values: list[float], ends=Q_ENDS, ptype="3M"):
    return {"meta": {"symbol": ["ACME.NS"], "type": [type_]},
            type_: [{"asOfDate": d, "periodType": ptype, "currencyCode": "INR", "reportedValue": {"raw": v}} for d, v in zip(ends, values)]}


def payload():
    return [
        _series("quarterlyTotalRevenue", [100, 105, 110, 115, 120]),
        _series("quarterlyNetIncome", [10, 11, 12, 13, 14]),
        _series("quarterlyEBITDA", [20, 21, 22, 23, 24]),
        _series("quarterlyOperatingIncome", [15, 16, 17, 18, 19]),
        _series("quarterlyInterestExpense", [2, 2, 2, 2, 2]),
        _series("quarterlyStockholdersEquity", [200, 205, 210, 215, 220]),
        _series("quarterlyTotalDebt", [80, 80, 80, 80, 80]),
        _series("quarterlyNetDebt", [50, 48, 46, 44, -5]),
        _series("quarterlyCurrentAssets", [60, 60, 60, 60, 60]),
        _series("quarterlyCurrentLiabilities", [30, 30, 30, 30, 30]),
        _series("quarterlyPeRatio", [20, 20, 20, 20, 18.5]),
        _series("annualTotalRevenue", [380, 430], ends=["2025-03-31", "2026-03-31"], ptype="12M"),
        _series("annualNetIncome", [38, 46], ends=["2025-03-31", "2026-03-31"], ptype="12M"),
        {"meta": {"symbol": ["ACME.NS"], "type": ["quarterlyPbRatio"]}, "quarterlyPbRatio": [None, {"asOfDate": "2026-09-30", "periodType": "3M", "reportedValue": {"raw": 2.5}}]},
    ]


class QuarterWindowTests(SimpleTestCase):
    def test_quarter_ends_before(self):
        ends = FD._quarter_ends_before(date(2026, 12, 2))
        self.assertEqual(ends[:3], [date(2026, 9, 30), date(2026, 6, 30), date(2026, 3, 31)])
        self.assertEqual(FD._quarter_ends_before(date(2026, 1, 1))[0], date(2025, 12, 31))
        self.assertEqual(FD._quarter_ends_before(date(2026, 9, 30))[0], date(2026, 6, 30))  # strictly before


class FundamentalsTests(TestCase):
    def setUp(self):
        self.inst = Instrument.objects.create(symbol="ACME", name="Acme Ltd", kind="EQ", sector="Industrials", source_symbols={"yahoo": "ACME.NS"})

    def _fetch_and_store(self):
        resp = mock.Mock(status_code=200)
        resp.json.return_value = {"timeseries": {"result": payload()}}
        with mock.patch("requests.Session.get", return_value=resp) as g:
            rows = FD.fetch("ACME.NS")
            self.assertEqual(g.call_count, 1)
        return FD.store(self.inst, rows)

    def test_parse_store_and_summary(self):
        n = self._fetch_and_store()
        self.assertEqual(n, 7)  # 5 quarters + 2 annual periods
        self.assertEqual(Fundamental.objects.filter(instrument=self.inst, period_type="3M").count(), 5)
        q = Fundamental.objects.get(instrument=self.inst, period_type="3M", period_end=date(2026, 9, 30))
        self.assertEqual(q.data["TotalRevenue"], 120.0)
        self.assertEqual(q.data["PbRatio"], 2.5)
        self.assertEqual(q.currency, "INR")

        s = FD.summary(self.inst, as_of=date(2026, 11, 20))
        self.assertEqual(s["latestQuarter"]["periodEnd"], "2026-09-30")
        self.assertAlmostEqual(s["growth"]["revenueYoY"], 0.2)
        self.assertAlmostEqual(s["growth"]["netIncomeYoY"], 0.4)
        self.assertAlmostEqual(s["ttm"]["netIncome"], 11 + 12 + 13 + 14)
        self.assertAlmostEqual(s["ratios"]["roeTTM"], 50 / 220)
        self.assertAlmostEqual(s["ratios"]["debtToEquity"], 80 / 220)
        self.assertAlmostEqual(s["ratios"]["interestCoverage"], 19 / 2)
        self.assertAlmostEqual(s["ratios"]["currentRatio"], 2.0)
        self.assertEqual(s["ratios"]["pe"], 18.5)
        self.assertIsNone(s["resultsPending"])  # the September quarter is filed
        self.assertTrue(any("Net cash" in x for x in s["strengths"]))
        self.assertTrue(any("Return on equity" in x for x in s["strengths"]))
        self.assertTrue(any("revenue up 20%" in x for x in s["strengths"]))
        self.assertEqual(s["cautions"], [])

    def test_results_pending_window(self):
        self._fetch_and_store()
        s = FD.summary(self.inst, as_of=date(2027, 1, 15))      # December quarter ended, nothing filed, inside the 45-day window
        self.assertEqual(s["resultsPending"], {"quarterEnd": "2026-12-31", "dueBy": "2027-02-14", "overdue": False})
        s = FD.summary(self.inst, as_of=date(2027, 2, 20))      # past the deadline but within the grace period
        self.assertTrue(s["resultsPending"]["overdue"])
        s = FD.summary(self.inst, as_of=date(2027, 3, 25))      # long past: treated as a source lag, not flagged
        self.assertIsNone(s["resultsPending"])
        s = FD.summary(self.inst, as_of=date(2027, 4, 2))       # March quarter ended, but December is also missing: source lag, not flagged
        self.assertIsNone(s["resultsPending"])
        Fundamental.objects.create(instrument=self.inst, period_end=date(2026, 12, 31), period_type="3M", data={"TotalRevenue": 125})
        s = FD.summary(self.inst, as_of=date(2027, 4, 2))       # now the previous quarter is present: March quarter pending, 60-day window
        self.assertEqual(s["resultsPending"]["dueBy"], "2027-05-30")
        self.assertIsNone(FD.summary(Instrument.objects.create(symbol="NODATA", name="No data", kind="EQ"), as_of=date(2027, 1, 1)))

    def test_cautions_for_weak_balance_sheet(self):
        Fundamental.objects.create(instrument=self.inst, period_end=date(2026, 9, 30), period_type="3M",
                                   data={"TotalRevenue": 80, "NetIncome": -5, "OperatingIncome": 1, "InterestExpense": 2, "StockholdersEquity": 20, "TotalDebt": 70})
        Fundamental.objects.create(instrument=self.inst, period_end=date(2025, 9, 30), period_type="3M", data={"TotalRevenue": 100, "NetIncome": 4})
        Fundamental.objects.create(instrument=self.inst, period_end=date(2026, 3, 31), period_type="12M", data={"TotalRevenue": 350, "NetIncome": -12})
        s = FD.summary(self.inst, as_of=date(2026, 11, 1))
        self.assertEqual(s["ttm"]["basis"], "annual FY ending 2026-03-31")  # fewer than four quarters stored
        texts = " ".join(s["cautions"])
        for needle in ("Loss-making", "revenue fell", "Debt is 3.5×", "covers interest only 0.5×"):
            self.assertIn(needle, texts, texts)

    def test_ingest_skips_recently_fetched(self):
        resp = mock.Mock(status_code=200)
        resp.json.return_value = {"timeseries": {"result": payload()}}
        with mock.patch("requests.Session.get", return_value=resp) as g, mock.patch("apps.marketdata.fundamentals.time.sleep"):
            run = FD.ingest_fundamentals(market="IN", max_age_days=7, workers=1)
            self.assertTrue(run.ok, run.message)
            self.assertEqual(g.call_count, 1)
            run2 = FD.ingest_fundamentals(market="IN", max_age_days=7, workers=1)
            self.assertEqual(g.call_count, 1)  # fresh: not fetched again
            self.assertIn("0 of 0", run2.message)

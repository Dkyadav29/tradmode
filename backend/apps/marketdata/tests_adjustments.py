"""Price adjustments, data-hygiene rules and the calendar's special sessions. Synthetic bars only."""

from collections import namedtuple
from datetime import date, timedelta
from io import StringIO
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from . import adjustments as A
from . import calendar as C
from . import ingest
from .models import CorporateAction, DailyBar, Instrument, MarketHoliday

Bar = namedtuple("Bar", "date open high low close volume")


def weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


class FactorMathTests(SimpleTestCase):
    def test_parse_factor(self):
        self.assertEqual(A.parse_factor("SPLIT", "2:1"), 0.5)
        self.assertAlmostEqual(A.parse_factor("BONUS", "4:3"), 0.75)
        self.assertAlmostEqual(A.parse_factor("ADJUST", "0.605373"), 0.605373)
        self.assertEqual(A.parse_factor("SPLIT", ""), 1.0)
        self.assertEqual(A.parse_factor("SPLIT", "garbage"), 1.0)
        self.assertEqual(A.parse_factor("ADJUST", "0"), 1.0)

    def test_phantom_rule(self):
        self.assertTrue(A.is_phantom_bar("EQ", 100, 100, 100, 100, 0))
        self.assertFalse(A.is_phantom_bar("INDEX", 100, 100, 100, 100, 0))  # indices carry no volume
        self.assertFalse(A.is_phantom_bar("EQ", 100, 101, 99, 100, 0))      # moved: not a placeholder
        self.assertFalse(A.is_phantom_bar("EQ", 100, 100, 100, 100, 5000))  # limit-locked session is real

    def test_scale_rows_scales_prices_and_divides_volume_before_the_date_only(self):
        d = weekdays(date(2026, 1, 5), 3)
        rows = [(d[0], 100.0, 110.0, 90.0, 100.0, 1000), (d[1], 100.0, 110.0, 90.0, 100.0, 1000), (d[2], 50.0, 55.0, 45.0, 50.0, 2000)]
        out = A._scale_rows(rows, d[2], 0.5)
        self.assertEqual(out[0][1:], (50.0, 55.0, 45.0, 50.0, 2000.0))
        self.assertEqual(out[2], rows[2])


class AdjustmentDbTests(TestCase):
    def setUp(self):
        self.inst = Instrument.objects.create(symbol="ACME", name="Acme Ltd", kind="EQ")
        self.days = weekdays(date(2026, 1, 5), 10)

    def test_split_factor_counts_splits_bonuses_and_manual_adjustments_inside_the_window(self):
        CorporateAction.objects.create(instrument=self.inst, ex_date=self.days[4], type="SPLIT", ratio="2:1")
        CorporateAction.objects.create(instrument=self.inst, ex_date=self.days[6], type="ADJUST", ratio="0.25", source="audit:demerger")
        last = self.days[9]
        self.assertEqual(A.split_factor(self.inst, self.days[3], self.days[4], last), 0.5)
        self.assertEqual(A.split_factor(self.inst, self.days[3], self.days[9], last), 0.125)
        self.assertEqual(A.split_factor(self.inst, self.days[4], self.days[5], last), 1.0)  # split ex-date itself is 'after'; ADJUST is later than the bar
        self.assertEqual(A.split_factor(self.inst, self.days[9], self.days[3], last), 1.0)  # inverted window is a no-op

    def test_a_split_after_the_exit_bar_still_counts_because_the_vendor_rebased_the_history(self):
        """Tech Mahindra, 1-session horizon: pick made 25 Nov, exit 26 Nov, split ex 30 Nov. The stored 26 Nov bar is
        already in post-split terms (the whole series was reloaded), so the pre-split pick price must be halved."""
        for d in self.days:
            DailyBar.objects.create(instrument=self.inst, date=d, open=50, high=51, low=49, close=50, volume=1000)
        CorporateAction.objects.create(instrument=self.inst, ex_date=self.days[6], type="SPLIT", ratio="2:1")
        self.assertEqual(A.split_factor(self.inst, self.days[1], self.days[3]), 0.5)                 # looked up: last bar days[9] >= ex
        self.assertEqual(A.split_factor(self.inst, self.days[1], self.days[3], self.days[5]), 1.0)   # history not yet re-based
        CorporateAction.objects.create(instrument=self.inst, ex_date=self.days[2], type="DIVIDEND", amount=10.0)
        self.assertEqual(A.dividends_between(self.inst, self.days[1], self.days[3]), 5.0)             # paid pre-split, expressed post-split

    def test_dividends_between_are_expressed_in_later_split_terms(self):
        CorporateAction.objects.create(instrument=self.inst, ex_date=self.days[2], type="DIVIDEND", amount=10.0)
        CorporateAction.objects.create(instrument=self.inst, ex_date=self.days[5], type="SPLIT", ratio="2:1")
        self.assertEqual(A.dividends_between(self.inst, self.days[0], self.days[3], last_bar=self.days[4]), 10.0)  # split not yet in the history
        self.assertEqual(A.dividends_between(self.inst, self.days[0], self.days[8], last_bar=self.days[8]), 5.0)
        self.assertEqual(A.dividends_between(self.inst, self.days[2], self.days[8], last_bar=self.days[8]), 0.0)

    def test_scoring_a_pre_split_level_against_post_split_bars(self):
        """The Tech Mahindra case: entry 1801 before a 2:1 split, exit 906.5 after it is a +0.6% move, not -49.7%."""
        CorporateAction.objects.create(instrument=self.inst, ex_date=self.days[5], type="SPLIT", ratio="2:1")
        f = A.split_factor(self.inst, self.days[2], self.days[7], last_bar=self.days[9])
        entry = 1801.2 * f
        self.assertAlmostEqual(906.5 / entry - 1, 0.00655, places=4)

    def test_apply_manual_scales_only_bars_before_the_ex_date(self):
        CorporateAction.objects.create(instrument=self.inst, ex_date=self.days[5], type="ADJUST", ratio="0.5", source="audit:demerger")
        rows = [(d, 100.0, 101.0, 99.0, 100.0, 1000) for d in self.days[:5]] + [(d, 50.0, 51.0, 49.0, 50.0, 2000) for d in self.days[5:]]
        out, applied = A.apply_manual(rows, self.inst)
        self.assertEqual(applied, [{"exDate": self.days[5].isoformat(), "factor": 0.5}])
        self.assertAlmostEqual(out[4][4], 50.0)
        self.assertAlmostEqual(out[4][5], 2000.0)
        self.assertEqual(out[5], rows[5])
        self.assertAlmostEqual(out[5][4] / out[4][4] - 1, 0.0)  # the fake crash is gone

    def test_total_return_removes_the_ex_dividend_drop_and_never_touches_the_latest_bar(self):
        CorporateAction.objects.create(instrument=self.inst, ex_date=self.days[5], type="DIVIDEND", amount=2.0)
        rows = [(d, 100.0, 100.0, 100.0, 100.0, 1000) for d in self.days[:5]] + [(d, 98.0, 98.0, 98.0, 98.0, 1000) for d in self.days[5:]]
        out, applied = A.apply_total_return(rows, self.inst)
        self.assertEqual(len(applied), 1)
        self.assertAlmostEqual(applied[0]["factor"], 0.98)
        self.assertAlmostEqual(out[4][4], 98.0)
        self.assertEqual(out[-1], rows[-1])
        self.assertEqual(out[4][5], 1000)  # volume untouched

    def test_total_return_ignores_impossible_dividends(self):
        CorporateAction.objects.create(instrument=self.inst, ex_date=self.days[5], type="DIVIDEND", amount=80.0)
        rows = [(d, 100.0, 100.0, 100.0, 100.0, 1000) for d in self.days]
        out, applied = A.apply_total_return(rows, self.inst)
        self.assertEqual(applied, [])
        self.assertEqual(out, rows)


class IngestHygieneTests(TestCase):
    def setUp(self):
        cache.clear()
        self.inst = Instrument.objects.create(symbol="ACME", name="Acme Ltd", kind="EQ")

    def test_upsert_drops_phantom_and_holiday_bars(self):
        MarketHoliday.objects.create(date=date(2026, 1, 7), name="Test holiday")
        C.clear_holiday_cache()
        bars = [
            Bar(date(2026, 1, 5), 100, 102, 99, 101, 5000),
            Bar(date(2026, 1, 6), 101, 101, 101, 101, 0),       # phantom
            Bar(date(2026, 1, 7), 101, 103, 100, 102, 4000),    # holiday-dated
            Bar(date(2026, 1, 8), 102, 104, 101, 103, 6000),
        ]
        with mock.patch.object(ingest, "today_local", return_value=date(2026, 1, 9)):
            n = ingest._upsert_daily(self.inst, bars, "test", provisional_today=False)
        self.assertEqual(n, 2)
        self.assertEqual(list(DailyBar.objects.filter(instrument=self.inst).values_list("date", flat=True)), [date(2026, 1, 5), date(2026, 1, 8)])

    def test_upsert_keeps_index_bars_with_zero_volume(self):
        idx = Instrument.objects.create(symbol="NIFTY50", name="NIFTY 50", kind="INDEX", is_benchmark=True)
        bars = [Bar(date(2026, 1, 5), 25000, 25100, 24900, 25050, 0)]
        with mock.patch.object(ingest, "today_local", return_value=date(2026, 1, 9)):
            self.assertEqual(ingest._upsert_daily(idx, bars, "test", provisional_today=False), 1)


class CalendarTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_special_weekend_session_and_holidays(self):
        self.assertTrue(C.is_trading_day(date(2025, 2, 1)))   # Union Budget Saturday
        self.assertFalse(C.is_trading_day(date(2025, 2, 2)))  # Sunday
        MarketHoliday.objects.create(date=date(2026, 12, 25), name="Christmas")
        C.clear_holiday_cache()
        self.assertFalse(C.is_trading_day(date(2026, 12, 25)))
        self.assertTrue(C.is_holiday(date(2026, 12, 25)))
        self.assertEqual(C.next_trading_day(date(2026, 12, 25)), date(2026, 12, 28))


class CleanerTests(TestCase):
    def setUp(self):
        cache.clear()
        self.a = Instrument.objects.create(symbol="AAA", name="A", kind="EQ")
        self.b = Instrument.objects.create(symbol="BBB", name="B", kind="EQ")
        d = weekdays(date(2026, 1, 5), 6)
        for inst in (self.a, self.b):
            for i, day in enumerate(d):
                DailyBar.objects.create(instrument=inst, date=day, open=100 + i, high=101 + i, low=99 + i, close=100 + i, volume=1000)
        # phantom bar for A on a weekday with no data
        DailyBar.objects.create(instrument=self.a, date=date(2026, 1, 13), open=105, high=105, low=105, close=105, volume=0)
        # a full special session on a Saturday: both stocks traded -> kept
        DailyBar.objects.create(instrument=self.a, date=date(2026, 1, 10), open=104, high=105, low=103, close=104.5, volume=900)
        DailyBar.objects.create(instrument=self.b, date=date(2026, 1, 10), open=104, high=105, low=103, close=104.5, volume=900)
        # a sparse Sunday bar (Muhurat-like): only A -> dropped
        DailyBar.objects.create(instrument=self.a, date=date(2026, 1, 11), open=104, high=105, low=104, close=104.8, volume=10)
        # a single-bar spike for B
        DailyBar.objects.create(instrument=self.b, date=date(2026, 1, 13), open=210, high=212, low=208, close=211, volume=1000)
        DailyBar.objects.create(instrument=self.b, date=date(2026, 1, 14), open=106, high=107, low=105, close=106, volume=1000)

    def test_dry_run_deletes_nothing_and_apply_removes_the_right_bars(self):
        before = DailyBar.objects.count()
        out = StringIO()
        call_command("clean_phantom_bars", stdout=out)
        self.assertEqual(DailyBar.objects.count(), before)
        self.assertIn("Dry run", out.getvalue())
        out = StringIO()
        import tempfile, os
        path = os.path.join(tempfile.mkdtemp(), "deleted.json")
        call_command("clean_phantom_bars", "--apply", "--out", path, stdout=out)
        text = out.getvalue()
        self.assertFalse(DailyBar.objects.filter(instrument=self.a, date=date(2026, 1, 13)).exists())  # phantom
        self.assertFalse(DailyBar.objects.filter(instrument=self.a, date=date(2026, 1, 11)).exists())  # sparse Sunday
        self.assertTrue(DailyBar.objects.filter(date=date(2026, 1, 10)).count() == 2)                   # special Saturday kept
        self.assertFalse(DailyBar.objects.filter(instrument=self.b, date=date(2026, 1, 13)).exists())  # spike
        self.assertIn("Deleted 3 bars", text)
        self.assertTrue(os.path.exists(path))

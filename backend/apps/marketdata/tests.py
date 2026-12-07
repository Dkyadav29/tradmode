from datetime import date, datetime

from django.test import TestCase

from apps.marketdata.calendar import IST
from apps.marketdata.models import MarketHoliday
from apps.marketdata.news import classify, session_for


class NewsRulesTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # the holiday lookup is cached per process; other tests may have cached an empty table

    def test_category_and_sentiment(self):
        self.assertEqual(classify("Infosys Q2 results beat estimates; profit rises 8%", ["INFY"]), ("Quarterly earnings", "positive"))
        self.assertEqual(classify("Sensex, Nifty slip as metal stocks drag", []), ("Market update", "negative"))
        self.assertEqual(classify("SEBI imposes penalty on broker", []), ("Regulatory", "negative"))
        self.assertEqual(classify("Maruti Suzuki to launch new SUV next month", ["MARUTI"]), ("Product / business launch", "neutral"))

    def test_after_close_news_maps_to_next_session(self):
        MarketHoliday.objects.create(date=date(2026, 11, 10), name="Test holiday")
        # Monday 16:00 IST -> Tuesday is a holiday -> Wednesday
        self.assertEqual(session_for(datetime(2026, 11, 9, 16, 0, tzinfo=IST)), date(2026, 11, 11))
        # Friday 10:00 IST -> same day
        self.assertEqual(session_for(datetime(2026, 11, 6, 10, 0, tzinfo=IST)), date(2026, 11, 6))
        # Saturday -> Monday
        self.assertEqual(session_for(datetime(2026, 11, 7, 10, 0, tzinfo=IST)), date(2026, 11, 9))

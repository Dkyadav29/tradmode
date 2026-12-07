"""Picks tracker (apps.quant.live_tracker): the plan-following rules and the Super Admin endpoints."""
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.quant import live_tracker as LT
from apps.quant.backtest import CostModel

IST = ZoneInfo("Asia/Kolkata")
PASSWORD = "Str0ng-pass-123!"


def bar(hhmm: str, o, h, l, c, v=100):
    hh, mm = map(int, hhmm.split(":"))
    return (datetime(2026, 12, 7, hh, mm, tzinfo=IST), o, max(h, o, c), min(l, o, c), c, v)


class WalkPlanTests(TestCase):
    """entry 100, stop 95, target 105."""

    def test_open_fill_then_target(self):
        bars = [bar("09:15", 99, 100, 98, 99.5), bar("09:16", 99.5, 103, 99, 102), bar("09:17", 102, 105.5, 101, 104)]
        w = LT.walk_plan(100, 95, 105, bars)
        self.assertEqual(w["status"], "TARGET")
        self.assertEqual(w["fillPx"], 99)
        self.assertTrue(w["atOpen"])
        self.assertEqual(w["exitTs"].strftime("%H:%M"), "09:17")
        self.assertAlmostEqual(w["mfe"], 105 / 99 - 1)
        self.assertAlmostEqual(w["mae"], 98 / 99 - 1)

    def test_stop_before_target_counts_as_stop(self):
        bars = [bar("09:15", 99, 100, 98, 99.5), bar("09:16", 99.5, 99.8, 94.5, 95.2), bar("09:17", 95.2, 106, 95, 105.5)]
        w = LT.walk_plan(100, 95, 105, bars)
        self.assertEqual(w["status"], "STOP")
        self.assertEqual(w["exitPx"], 95)
        self.assertEqual(w["exitTs"].strftime("%H:%M"), "09:16")

    def test_gap_through_stop_exits_at_open(self):
        bars = [bar("09:15", 93, 94, 92, 93.5)]
        w = LT.walk_plan(100, 95, 105, bars)
        self.assertEqual(w["status"], "STOP")
        self.assertEqual(w["exitPx"], 93)  # min(fill, stop) when the open gapped through the stop

    def test_intraday_fill_target_in_same_bar_not_counted(self):
        bars = [bar("09:15", 101, 102, 100.5, 101.5), bar("09:16", 101.5, 105.5, 99.9, 104), bar("09:17", 104, 104.5, 103, 104.2)]
        w = LT.walk_plan(100, 95, 105, bars)
        self.assertEqual(w["status"], "OPEN")
        self.assertEqual(w["fillPx"], 100)
        self.assertFalse(w["atOpen"])
        self.assertTrue(w["targetInFillBar"])

    def test_intraday_fill_then_target_next_bar(self):
        bars = [bar("09:15", 101, 102, 100.5, 101.5), bar("09:16", 101.5, 102, 99.9, 101), bar("09:17", 101, 105.2, 100.8, 105)]
        w = LT.walk_plan(100, 95, 105, bars)
        self.assertEqual(w["status"], "TARGET")
        self.assertEqual(w["fillTs"].strftime("%H:%M"), "09:16")

    def test_not_filled_and_no_trades(self):
        self.assertEqual(LT.walk_plan(100, 95, 105, [bar("09:15", 101, 103, 100.5, 102)])["status"], "NOT_FILLED")
        self.assertEqual(LT.walk_plan(100, 95, 105, [])["status"], "NO_TRADES")

    def test_daily_bar_fallback_matches_scorer_rule(self):
        costs = CostModel(0.0005, 0.0005)
        self.assertEqual(LT.walk_daily(100, 95, 105, 99, 106, 98, 104, costs, 0.0)["status"], "TARGET")
        self.assertEqual(LT.walk_daily(100, 95, 105, 101, 106, 99, 104, costs, 0.0)["status"], "OPEN")  # intraday fill: target not credited
        self.assertEqual(LT.walk_daily(100, 95, 105, 99, 101, 94, 96, costs, 0.0)["status"], "STOP")
        self.assertEqual(LT.walk_daily(100, 95, 105, 101, 103, 100.5, 102, costs, 0.0)["status"], "NOT_FILLED")
        self.assertFalse(LT.walk_daily(100, 95, 105, 99, 106, 98, 104, costs, 0.0)["timesKnown"])

    def test_plan_returns_charges_and_slippage(self):
        costs = CostModel(0.001, 0.001)
        gross, net = LT.plan_returns(100, 105, "TARGET", costs, slip=0.01)
        self.assertAlmostEqual(gross, 0.05)
        self.assertAlmostEqual(net, 0.05 - 0.001 - 0.001 * 1.05)
        gross_stop, _ = LT.plan_returns(100, 95, "STOP", costs, slip=0.01)
        self.assertAlmostEqual(gross_stop, 95 * 0.99 / 100 - 1)

    def test_swing_first_touch(self):
        days = [("d1", 100, 103, 99, 102), ("d2", 102, 104, 94, 95), ("d3", 95, 111, 94, 110)]
        self.assertEqual(LT.walk_swing(100, 95, 110, days), ("STOP", "d2"))
        self.assertEqual(LT.walk_swing(100, 90, 103, days), ("TARGET", "d1"))
        self.assertEqual(LT.walk_swing(100, 90, 120, days), ("RUNNING", None))


@override_settings(ALLOWED_HOSTS=["testserver", "localhost"])
class LiveCheckEndpointTests(TestCase):
    URL = "/api/v1/admin/ai-monitor/live-check"

    def setUp(self):
        self.su = User.objects.create_superuser("root@example.com", PASSWORD) if "email" in [f.name for f in User._meta.fields] and User.USERNAME_FIELD == "email" \
            else User.objects.create_superuser("root", "root@example.com", PASSWORD)
        self.staff = User.objects.create_user(**({"email": "staff@example.com"} if User.USERNAME_FIELD == "email" else {"username": "staff", "email": "staff@example.com"}),
                                              password=PASSWORD, is_staff=True)
        self.client = APIClient()

    def test_super_admin_only(self):
        self.assertEqual(APIClient().get(self.URL).status_code, 401)
        c = APIClient()
        c.force_authenticate(self.staff)
        self.assertEqual(c.get(self.URL).status_code, 403)
        self.assertEqual(c.post(self.URL, {"date": "2026-12-07"}, format="json").status_code, 403)
        self.assertEqual(c.get(self.URL + "/export?date=2026-12-07").status_code, 403)

    def test_get_state_without_a_run(self):
        c = APIClient()
        c.force_authenticate(self.su)
        with TemporaryDirectory() as tmp, patch.object(LT, "default_out_dir", lambda s: Path(tmp) / s.isoformat()):
            r = c.get(self.URL + "?date=2026-12-05")  # a Saturday
            self.assertEqual(r.status_code, 200)
            d = r.json()
            self.assertEqual(d["session"], "2026-12-05")
            self.assertFalse(d["isTradingDay"])
            self.assertIsNone(d["report"])
            self.assertFalse(d["hasExcel"])
            self.assertEqual(d["job"]["status"], "IDLE")
            self.assertEqual(c.get(self.URL + "?date=nonsense").status_code, 400)
            r = c.post(self.URL, {"date": "2026-12-05"}, format="json")
            self.assertEqual(r.status_code, 400)
            self.assertIn("not a trading session", r.json()["error"])
            r = c.get(self.URL + "/export?date=2026-12-05")
            self.assertEqual(r.status_code, 404)

    def test_post_runs_in_background_and_export_serves_the_file(self):
        c = APIClient()
        c.force_authenticate(self.su)
        with TemporaryDirectory() as tmp, patch.object(LT, "default_out_dir", lambda s: Path(tmp) / s.isoformat()):
            session = date(2026, 12, 8)
            calls = {}

            def fake_run(market, s, **kw):
                calls["args"] = (market, s)
                out = LT.default_out_dir(s)
                out.mkdir(parents=True)
                (out / "latest.json").write_text('{"session": "%s", "plans": [], "swing": []}' % s.isoformat(), encoding="utf-8")
                LT.xlsx_path(s).write_bytes(b"PK\x03\x04fake")

            with patch.object(LT, "run", fake_run):
                r = c.post(self.URL, {"date": session.isoformat()}, format="json")
                self.assertEqual(r.status_code, 202)
                self.assertEqual(r.json()["job"]["status"], "RUNNING")
                for _ in range(50):  # the worker thread finishes almost at once
                    if LT.job_status()["status"] != "RUNNING":
                        break
                    import time
                    time.sleep(0.05)
            self.assertEqual(LT.job_status()["status"], "DONE")
            self.assertEqual(calls["args"], ("IN", session))
            r = c.get(self.URL + f"?date={session.isoformat()}")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["report"]["session"], session.isoformat())
            self.assertTrue(r.json()["hasExcel"])
            r = c.get(self.URL + f"/export?date={session.isoformat()}")
            self.assertEqual(r.status_code, 200)
            self.assertIn("TrdoMode-Live-Picks-2026-12-08.xlsx", r["Content-Disposition"])
            self.assertEqual(b"".join(r.streaming_content)[:2], b"PK")

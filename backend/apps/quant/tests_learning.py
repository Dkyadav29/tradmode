"""Tests for the self-learning memory (apps.quant.learning): the rules, the aggregation, verification and publishing."""
from collections import defaultdict
from datetime import date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.utils import timezone

from apps.marketdata.models import Instrument
from apps.quant import learning as L
from apps.quant.models import ForecastRun, PlanLesson, SessionForecast

IST = ZoneInfo("Asia/Kolkata")
D0 = date(2026, 11, 2)
MODEL = {"symbol": "ACME", "name": "Acme", "sector": "Industrials", "tier": "MEDIUM", "call": "BUY", "prevClose": 100.0,
         "entry": 100.2, "stop": 97.0, "target": 103.0, "tick": 0.05, "probUp": 0.6}
REWARD = 103.0 / 100.2 - 1   # planned reward of the MODEL plan
RISK = 1 - 97.0 / 100.2      # planned risk


def plan(sym, i, status, best, worst, net, open_gap=0.001, tier="MEDIUM", entry=100.2, stop=97.0, target=103.0):
    filled = status in ("TARGET", "STOP", "OPEN")
    return {"symbol": sym, "session": D0 + timedelta(days=i), "tier": tier, "status": status, "filled": filled, "fill": entry if filled else None,
            "net": net if filled else None, "best": best if filled else None, "worst": worst if filled else None,
            "aboveTarget": 0.002 if status == "TARGET" else None, "openGap": open_gap, "entry": entry, "stop": stop, "target": target, "source": "lesson"}


def mem_from(plans):
    by_stock, by_tier, overall = defaultdict(L._blank), defaultdict(L._blank), L._blank()
    for p in plans:
        L._add(by_stock[p["symbol"]], p)
        L._add(by_tier[p["tier"]], p)
        L._add(overall, p)
    return {"before": None, "plans": len(plans), "lessons": len(plans), "inherited": 0, "overall": L._finish(overall),
            "byTier": {k: L._finish(v) for k, v in by_tier.items()}, "byStock": {k: L._finish(v) for k, v in by_stock.items()}}


class MemoryAggregationTests(TestCase):
    def test_counts_rates_and_intervals(self):
        plans = [plan("A", 0, "TARGET", REWARD + 0.002, -0.005, 0.02), plan("A", 1, "STOP", 0.001, -RISK, -0.033),
                 plan("A", 2, "OPEN", 0.01, -0.01, 0.005), plan("A", 3, "NOT_FILLED", None, None, None)]
        g = mem_from(plans)["overall"]
        self.assertEqual((g["plans"], g["filled"], g["notFilled"], g["targetFirst"], g["stopFirst"], g["closed"], g["wins"], g["sessions"]), (4, 3, 1, 1, 1, 1, 2, 4))
        self.assertAlmostEqual(g["winRate"], 2 / 3)
        self.assertLess(g["winCI"][0], g["winRate"])
        self.assertGreater(g["winCI"][1], g["winRate"])
        self.assertAlmostEqual(g["avgNet"], (0.02 - 0.033 + 0.005) / 3)
        self.assertAlmostEqual(g["notFilledRate"], 0.25)
        self.assertAlmostEqual(g["aboveTargetMedian"], 0.002)


class AdjustRuleTests(TestCase):
    def test_empty_memory_keeps_model_levels(self):
        out = L.adjust(dict(MODEL), mem_from([]))
        self.assertEqual((out["call"], out["entry"], out["stop"], out["target"]), ("BUY", 100.2, 97.0, 103.0))
        self.assertTrue(out["notes"][0].startswith("Model levels kept"))
        self.assertEqual(out["lessonsUsed"], 0)

    def test_losing_stock_is_demoted_to_wait(self):
        plans = [plan("ACME", i, "STOP", 0.002, -RISK, -0.033) for i in range(9)] + [plan("ACME", 9, "OPEN", 0.01, -0.004, 0.008)]
        out = L.adjust(dict(MODEL), mem_from(plans))
        self.assertEqual(out["call"], "WAIT")
        self.assertIn("Demoted to WAIT", out["notes"][0])
        self.assertEqual(out["stockRecord"]["filled"], 10)

    def test_take_profit_trimmed_when_best_points_fall_short(self):
        # 24 filled plans on 4 stocks over 6 sessions; the best point reaches 30% of the planned reward
        plans = [plan(f"S{k}", i, "OPEN", 0.3 * REWARD, -0.025, 0.004) for i in range(6) for k in range(4)]
        out = L.adjust(dict(MODEL), mem_from(plans))
        self.assertEqual(out["target"], 101.6)   # entry + half the planned reward (floor 0.5), rounded up to the tick
        self.assertEqual((out["entry"], out["stop"], out["call"]), (100.2, 97.0, "BUY"))
        self.assertTrue(any(n.startswith("Take-profit trimmed") for n in out["notes"]))
        self.assertEqual((out["modelEntry"], out["modelStop"], out["modelTarget"]), (100.2, 97.0, 103.0))

    def test_rules_wait_for_enough_sessions(self):
        plans = [plan(f"S{k}", 0, "OPEN", 0.3 * REWARD, -0.025, 0.004) for k in range(24)]   # 24 plans, but all from one session
        out = L.adjust(dict(MODEL), mem_from(plans))
        self.assertEqual(out["target"], 103.0)
        self.assertTrue(out["notes"][0].startswith("Model levels kept"))

    def test_stop_widened_when_stops_hit_too_often(self):
        plans = [plan(f"S{k}", i, "STOP", 0.002, -RISK, -0.033) for i in range(5) for k in range(3)] + \
                [plan(f"S{k}", i, "OPEN", 0.012, -0.005, 0.01) for i in range(5) for k in range(3, 5)]
        out = L.adjust(dict(MODEL), mem_from(plans))
        self.assertEqual(out["stop"], 96.0)    # 1.3 x the planned risk, rounded down to the tick
        self.assertTrue(any(n.startswith("Stop widened") for n in out["notes"]))

    def test_stop_tightened_when_worst_points_stay_shallow(self):
        plans = [plan(f"S{k}", i, "OPEN", 0.9 * REWARD, -0.1 * RISK, 0.01) for i in range(5) for k in range(5)]
        out = L.adjust(dict(MODEL), mem_from(plans))
        self.assertEqual(out["stop"], 98.25)   # 0.6 x the planned risk (floor), rounded down to the tick
        self.assertEqual(out["target"], 103.0)
        self.assertTrue(any(n.startswith("Stop tightened") for n in out["notes"]))

    def test_entry_raised_when_too_many_plans_never_fill(self):
        plans = [plan(f"S{k}", i, "NOT_FILLED", None, None, None, open_gap=0.004) for i in range(6) for k in range(4)] + \
                [plan(f"S{k}", i, "OPEN", 0.9 * REWARD, -0.02, 0.01, open_gap=0.004) for i in range(6) for k in range(4, 8)]
        out = L.adjust(dict(MODEL), mem_from(plans))
        self.assertEqual(out["entry"], 100.4)  # the typical open gap, under the 0.5% cap, rounded down to the tick
        self.assertTrue(any(n.startswith("Entry raised") for n in out["notes"]))


def bar(hh, mm, o, h, l, c, v=1000):
    return (datetime(2026, 12, 1, hh, mm, tzinfo=IST), o, h, l, c, v)


class VerifyAndPredictTests(TestCase):
    def setUp(self):
        self.bench = Instrument.objects.create(symbol="NIFTY50", name="NIFTY 50", kind="INDEX", is_benchmark=True)
        self.inst = Instrument.objects.create(symbol="ACME", name="Acme Ltd", kind="EQ", sector="Industrials")
        self.d0, self.d1 = date(2026, 11, 30), date(2026, 12, 1)

    def test_verify_pending_writes_outcome_and_reasons_once(self):
        lesson = PlanLesson.objects.create(market="IN", symbol="ACME", session=self.d1, as_of=self.d0, call="BUY", model_call="BUY", tier="MEDIUM", prob_up=0.6,
                                           prev_close=100.0, entry=100.2, stop=97.0, target=103.0, model_entry=100.2, model_stop=97.0, model_target=103.0)
        bars = [bar(9, 15, 100.0, 100.5, 99.8, 100.3), bar(9, 16, 100.3, 103.4, 100.2, 103.1), bar(9, 17, 103.1, 103.6, 102.9, 103.2)]
        acme = {"bars": bars, "open": 100.0, "high": 103.6, "low": 99.8, "last": 103.2, "lastTs": bars[-1][0], "prevClose": 100.0, "volume": 3000, "source": "test 1m"}
        nifty = {"bars": [], "open": 1.0, "high": 1.01, "low": 1.0, "last": 1.01, "lastTs": None, "prevClose": 1.0, "volume": None, "source": "test"}
        hist = {"avgRange": 0.02, "avgVolume": 2000, "closes": {}, "slip": 0.0005, "prevClose": 100.0}
        with patch.object(L.LT, "fetch_all", return_value=({"ACME": acme, "NIFTY50": nifty}, {})), \
             patch.object(L.LT, "history", return_value=hist), patch.object(L.LT, "news_for", return_value={"ACME": []}):
            out = L.verify_pending("IN")
        self.assertEqual(len(out), 1)
        lesson.refresh_from_db()
        self.assertEqual(lesson.status, "TARGET")
        self.assertEqual((lesson.fill_px, lesson.exit_px), (100.0, 103.0))
        self.assertAlmostEqual(lesson.above_target, 103.6 / 103.0 - 1, places=9)
        self.assertGreater(lesson.net_return, 0.025)
        self.assertAlmostEqual(lesson.open_gap, 0.0)
        self.assertTrue(lesson.features["fillAtOpen"])
        self.assertAlmostEqual(lesson.features["nifty50Pct"], 0.01)
        self.assertTrue(lesson.reasons)
        self.assertIsNotNone(lesson.verified_at)
        self.assertEqual(L.memory("IN")["lessons"], 1)       # the lesson now feeds the memory
        self.assertEqual(L.verify_pending("IN"), [])          # and is never verified twice

    def test_predict_stores_each_plan_once_and_never_rewrites_it(self):
        run = ForecastRun.objects.create(market="IN", universe="all", status="DONE", as_of=self.d0)
        SessionForecast.objects.create(run=run, market="IN", symbol="ACME", as_of=self.d0, next_session=self.d1, close=100.0, prob_up=0.6, median=0.005, p10=-0.02, p90=0.03,
                                       expected_open=100.0, entry=100.2, stop=97.0, target=103.0, call="BUY", direction="UP", tier="MEDIUM", payload={})
        SessionForecast.objects.create(run=run, market="IN", symbol="NIFTY50", as_of=self.d0, next_session=self.d1, close=1.0, prob_up=0.4, median=-0.001, p10=-0.02, p90=0.02,
                                       expected_open=1.0, entry=1.0, stop=0.98, target=1.02, call="AVOID", direction="DOWN", tier="LOW", payload={})
        out = L.predict("IN", session=self.d1)
        self.assertEqual((out["created"], out["kept"], len(out["rows"])), (1, 0, 1))
        row = out["rows"][0]
        self.assertEqual((row["symbol"], row["call"], row["entry"], row["stop"], row["target"]), ("ACME", "BUY", 100.2, 97.0, 103.0))
        self.assertTrue(row["notes"][0].startswith("Model levels kept"))
        PlanLesson.objects.filter(symbol="ACME").update(target=102.0)   # the published plan is what the memory keeps
        again = L.predict("IN", session=self.d1)
        self.assertEqual((again["created"], again["kept"], again["rows"][0]["target"]), (0, 1, 102.0))
        self.assertEqual(PlanLesson.objects.count(), 1)
        with self.assertRaises(L.NoForecast):
            L.predict("IN", session=self.d1 + timedelta(days=1))

    def test_memory_inherits_scored_forecasts_from_before_the_memory(self):
        run = ForecastRun.objects.create(market="IN", universe="all", status="DONE", as_of=self.d0)
        SessionForecast.objects.create(run=run, market="IN", symbol="ACME", as_of=self.d0, next_session=self.d1, close=100.0, prob_up=0.6, median=0.005, p10=-0.02, p90=0.03,
                                       expected_open=100.0, entry=100.2, stop=97.0, target=103.0, call="BUY", direction="UP", tier="MEDIUM", payload={},
                                       actual_open=100.0, actual_high=103.5, actual_low=99.5, actual_close=103.0, actual_return=0.03, correct=True,
                                       plan_filled=True, plan_exit_reason="target", plan_net_return=0.027, resolved_at=timezone.now())
        m = L.memory("IN")
        self.assertEqual((m["plans"], m["lessons"], m["inherited"]), (1, 0, 1))
        self.assertEqual((m["overall"]["filled"], m["overall"]["targetFirst"], m["overall"]["wins"]), (1, 1, 1))
        self.assertAlmostEqual(m["byStock"]["ACME"]["aboveTargetMedian"], 103.5 / 103.0 - 1)
        self.assertEqual(L.memory("IN", before=self.d1)["plans"], 0)   # a plan for a session knows nothing from that session on


# --------------------------------------------------------------------------- Super Admin endpoints
from io import BytesIO  # noqa: E402
from pathlib import Path  # noqa: E402
from tempfile import TemporaryDirectory  # noqa: E402

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.core.signals import request_finished  # noqa: E402
from django.db import close_old_connections  # noqa: E402
from django.test import override_settings  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.marketdata.models import DailyBar  # noqa: E402

PASSWORD = "Str0ng-pass-123!"


@override_settings(ALLOWED_HOSTS=["testserver", "localhost"])
class LearningEndpointTests(TestCase):
    URL = "/api/v1/admin/ai-monitor/learning"

    def setUp(self):
        self.su = User.objects.create_superuser("root@example.com", PASSWORD) if User.USERNAME_FIELD == "email" else User.objects.create_superuser("root", "root@example.com", PASSWORD)
        self.staff = User.objects.create_user(**({"email": "staff@example.com"} if User.USERNAME_FIELD == "email" else {"username": "staff", "email": "staff@example.com"}),
                                              password=PASSWORD, is_staff=True)
        Instrument.objects.create(symbol="NIFTY50", name="NIFTY 50", kind="INDEX", is_benchmark=True)
        self.inst = Instrument.objects.create(symbol="ACME", name="Acme Ltd", kind="EQ", sector="Industrials")
        self.other = Instrument.objects.create(symbol="OTHER", name="Other Ltd", kind="EQ")
        self.d0, self.d1 = date(2026, 11, 30), date(2026, 12, 1)
        run = ForecastRun.objects.create(market="IN", universe="all", status="DONE", as_of=self.d0)
        self.fc = SessionForecast.objects.create(run=run, market="IN", symbol="ACME", as_of=self.d0, next_session=self.d1, close=100.0, prob_up=0.6, median=0.005, p10=-0.02, p90=0.03,
                                                 expected_open=100.0, entry=100.2, stop=97.0, target=103.0, call="BUY", direction="UP", tier="MEDIUM", payload={})
        DailyBar.objects.create(instrument=self.other, date=self.d0, open=50, high=51, low=49, close=50.0, volume=1000)

    def su_client(self):
        c = APIClient()
        c.force_authenticate(self.su)
        return c

    @staticmethod
    def xlsx(rows, title=None, headers=("Stock", "Call", "Entry", "Stop loss", "Take profit"), name="TrdoMode-Tomorrow-plan.xlsx"):
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = "Tomorrow plan"
        r = 1
        if title:
            ws.cell(row=1, column=1, value=title)
            r = 3
        for j, h in enumerate(headers, 1):
            ws.cell(row=r, column=j, value=h)
        for i, row in enumerate(rows, 1):
            for j, v in enumerate(row, 1):
                ws.cell(row=r + i, column=j, value=v)
        buf = BytesIO()
        wb.save(buf)
        return SimpleUploadedFile(name, buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    def test_super_admin_only(self):
        self.assertEqual(APIClient().get(self.URL).status_code, 401)
        c = APIClient()
        c.force_authenticate(self.staff)
        self.assertEqual(c.get(self.URL).status_code, 403)
        self.assertEqual(c.post(self.URL, {}, format="json").status_code, 403)
        self.assertEqual(c.post(self.URL + "/upload", {"file": self.xlsx([])}, format="multipart").status_code, 403)
        self.assertEqual(c.get(self.URL + "/export").status_code, 403)

    def test_state_without_plans(self):
        c = self.su_client()
        with TemporaryDirectory() as tmp, patch.object(L, "default_out_dir", lambda: Path(tmp)):
            r = c.get(self.URL)
            self.assertEqual(r.status_code, 200)
            d = r.json()
            self.assertIsNone(d["plan"])
            self.assertEqual(d["sessions"], [])
            self.assertEqual(d["memory"]["plans"], 0)
            self.assertFalse(d["memory"]["rulesActive"])
            self.assertEqual(d["job"]["status"], "IDLE")
            self.assertTrue(d["rules"])
            self.assertEqual(c.get(self.URL + "/export?session=2026-12-01").status_code, 404)
            self.assertEqual(c.get(self.URL + "?session=nonsense").status_code, 400)

    def test_upload_adds_updates_and_protects_verified_rows(self):
        c = self.su_client()
        PlanLesson.objects.create(market="IN", symbol="OTHER", session=self.d1, as_of=self.d0, call="BUY", model_call="BUY", tier="LOW", prob_up=0.55, prev_close=50.0,
                                  entry=50.1, stop=48.5, target=51.5, model_entry=50.1, model_stop=48.5, model_target=51.5, status="OPEN", net_return=0.001, verified_at=timezone.now())
        started = []
        with TemporaryDirectory() as tmp, patch.object(L, "default_out_dir", lambda: Path(tmp)), \
             patch.object(L, "start_background", side_effect=lambda *a, **k: started.append(k) or {"status": "RUNNING", "log": []}):
            f = self.xlsx([["ACME", "BUY", 100.5, 97.5, 102.5], ["OTHER", "BUY", 50.2, 48.0, 52.0], ["NOPE", "BUY", 10, 9, 11], ["ACME", "BUY", 1, 2, 3]],
                          title=f"TrdoMode plan for session {self.d1} (made from the {self.d0} close).")
            r = c.post(self.URL + "/upload", {"file": f}, format="multipart")
            self.assertEqual(r.status_code, 200, r.content)
            d = r.json()
            self.assertEqual((d["session"], d["added"], d["updated"], d["skipped"]), (self.d1.isoformat(), 1, 0, 3))
            self.assertTrue(any("already verified" in e for e in d["errors"]))
            self.assertTrue(any("not a tracked instrument" in e for e in d["errors"]))
            self.assertTrue(any("listed twice" in e for e in d["errors"]))
            l = PlanLesson.objects.get(symbol="ACME", session=self.d1)
            self.assertEqual((l.source, l.call, l.entry, l.stop, l.target, l.model_call, l.model_entry), ("upload", "BUY", 100.5, 97.5, 102.5, "BUY", 100.2))
            self.assertEqual(l.forecast_id, self.fc.pk)
            self.assertTrue(started and started[0]["verify_only"] and started[0]["session"] == self.d1)
            self.assertEqual(PlanLesson.objects.get(symbol="OTHER").entry, 50.1)   # a verified row never changes
            # a second upload with new levels for a plan not yet verified records the change with a dated note
            f2 = self.xlsx([["ACME", "WAIT", 100.6, 97.5, 102.5]], title=f"TrdoMode plan for session {self.d1}.")
            d2 = c.post(self.URL + "/upload", {"file": f2}, format="multipart").json()
            self.assertEqual((d2["added"], d2["updated"]), (0, 1))
            l.refresh_from_db()
            self.assertEqual((l.call, l.entry), ("WAIT", 100.6))
            self.assertIn("Excel upload", l.adjustments[-1])
            # the stored plan is what GET shows
            d3 = c.get(self.URL + f"?session={self.d1}").json()
            self.assertEqual(len(d3["plan"]["rows"]), 2)
            acme = next(row for row in d3["plan"]["rows"] if row["symbol"] == "ACME")
            self.assertEqual((acme["call"], acme["source"], acme["entry"]), ("WAIT", "upload", 100.6))
            self.assertEqual(d3["sessions"][0]["uploaded"], 1)
            # a sheet naming no session, with no session in the form, is refused; with the form's session it is stored
            self.assertEqual(c.post(self.URL + "/upload", {"file": self.xlsx([["ACME", "BUY", 100.5, 97.5, 102.5]])}, format="multipart").status_code, 400)
            r5 = c.post(self.URL + "/upload", {"file": self.xlsx([["ACME", "BUY", 100.5, 97.5, 102.5]]), "session": self.d1.isoformat()}, format="multipart")
            self.assertEqual((r5.status_code, r5.json()["updated"]), (200, 1))

    def test_run_posts_a_job_and_export_serves_the_plan_excel(self):
        c = self.su_client()
        with TemporaryDirectory() as tmp, patch.object(L, "default_out_dir", lambda: Path(tmp)):
            with patch.object(L, "start_background", return_value={"status": "RUNNING", "log": []}) as sb:
                r = c.post(self.URL, {"forecast": True}, format="json")
                self.assertEqual(r.status_code, 202)
                self.assertTrue(sb.call_args.kwargs["forecast"])
                self.assertFalse(sb.call_args.kwargs["verify_only"])
            with patch.object(L, "start_background", side_effect=RuntimeError("already running")):
                self.assertEqual(c.post(self.URL, {}, format="json").status_code, 409)
            L.predict("IN", session=self.d1)
            path = L.write_outputs("IN", self.d1, note="test")
            self.assertTrue(path and path.exists())
            r = c.get(self.URL + f"/export?session={self.d1}")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r["Content-Disposition"], f'attachment; filename="TrdoMode-Tomorrow-{self.d1}.xlsx"')
            # Exhausting the stream makes the test client close the response (releasing the file for the temp-folder cleanup on Windows),
            # but that fires request_finished, which would close the test DB connection mid-transaction: hold that handler off meanwhile.
            request_finished.disconnect(close_old_connections)
            try:
                body = b"".join(r.streaming_content)
            finally:
                request_finished.connect(close_old_connections)
            self.assertEqual(body[:2], b"PK")
            self.assertTrue(c.get(self.URL + f"?session={self.d1}").json()["hasExcel"])

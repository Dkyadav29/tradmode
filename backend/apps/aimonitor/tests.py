from datetime import date, timedelta

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.core.models import AuditLog
from apps.marketdata.models import DailyBar, Instrument

from . import metrics as M
from .models import Prediction, PredictionEvaluation, PredictionRun
from .tracking import evaluate_pending, record_picks

PASSWORD = "Str0ng-pass-123!"
D0 = date(2026, 1, 5)  # a Monday


def sessions(n: int, start: date = D0) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def picks_payload(as_of: date, symbol="ACME", close=100.0, atr=2.0, direction="UP", stale=False, horizons=(5, 10, 20)) -> dict:
    f = {"dir": direction, "probUp": 0.6 if direction == "UP" else 0.4, "median": 0.02 if direction == "UP" else -0.02, "p10": -0.05, "p90": 0.07}
    return {"asOf": as_of.isoformat(), "generated": "2026-01-05T11:00:00Z", "window": ["2020-01-01", as_of.isoformat()], "rows": [{
        "symbol": symbol, "close": close, "stale": stale, "setup": {"atr": atr},
        "models": {m: {"horizons": {str(h): f for h in horizons}} for m in ("ensemble", "knn", "ridge", "logistic", "regime", "monte-carlo", "base-rate")},
    }]}


def make_bars(symbol: str, closes: list[float], highs=None, lows=None, start: date = D0) -> Instrument:
    inst, _ = Instrument.objects.get_or_create(symbol=symbol, defaults={"market": "IN", "name": symbol})
    for i, (d, c) in enumerate(zip(sessions(len(closes), start), closes)):
        DailyBar.objects.create(instrument=inst, date=d, open=c, high=(highs[i] if highs else c), low=(lows[i] if lows else c), close=c, volume=1000)
    return inst


class RecordingTests(TestCase):
    def test_records_every_model_and_horizon_with_atr_levels(self):
        run = record_picks(picks_payload(D0))
        self.assertEqual(run.created, 7 * 3)
        p = Prediction.objects.get(symbol="ACME", model="ensemble", horizon=20)
        self.assertEqual((p.direction, p.entry_price, p.stop_loss, p.target), ("UP", 100.0, 96.0, 106.0))
        down = record_picks(picks_payload(D0 + timedelta(days=1), direction="DOWN"))
        q = down.predictions.get(model="knn", horizon=5)
        self.assertEqual((q.stop_loss, q.target), (104.0, 94.0))

    def test_never_overwrites_an_existing_prediction(self):
        record_picks(picks_payload(D0, direction="UP"))
        run = record_picks(picks_payload(D0, direction="DOWN", close=50.0))
        self.assertEqual((run.created, run.skipped), (0, 21))
        self.assertFalse(Prediction.objects.filter(direction="DOWN").exists())
        self.assertEqual(Prediction.objects.get(model="ridge", horizon=10).entry_price, 100.0)

    def test_stale_rows_are_not_recorded(self):
        self.assertEqual(record_picks(picks_payload(D0, stale=True)).created, 0)

    def test_records_are_append_only(self):
        record_picks(picks_payload(D0))
        p = Prediction.objects.first()
        p.direction = "DOWN"
        with self.assertRaises(RuntimeError):
            p.save()
        with self.assertRaises(RuntimeError):
            p.delete()
        with self.assertRaises(RuntimeError):
            Prediction.objects.all().update(direction="DOWN")
        with self.assertRaises(RuntimeError):
            Prediction.objects.all().delete()
        with self.assertRaises(RuntimeError):
            PredictionRun.objects.all().delete()


class EvaluationTests(TestCase):
    def test_waits_until_horizon_sessions_exist(self):
        make_bars("ACME", [100, 101, 102])  # as_of + 2 sessions only
        record_picks(picks_payload(D0, horizons=(5,)))
        r = evaluate_pending("IN")
        self.assertEqual(r["evaluated"], 0)
        self.assertEqual(PredictionEvaluation.objects.count(), 0)

    def test_scores_direction_return_and_first_hit(self):
        # entry 100 (atr 2 → UP stop 96, target 106). Day 2 trades 107 (target) before any stop.
        closes = [100, 101, 104, 103, 103, 105]
        highs = [100, 102, 107, 104, 104, 106]
        lows = [100, 99, 103, 102, 101, 104]
        make_bars("ACME", closes, highs, lows)
        record_picks(picks_payload(D0, horizons=(5,)))
        r = evaluate_pending("IN")
        self.assertEqual(r["evaluated"], 7)
        e = PredictionEvaluation.objects.get(prediction__model="ensemble")
        self.assertAlmostEqual(e.actual_return, 0.05)
        self.assertTrue(e.correct)
        self.assertEqual((e.target_hit, e.stop_hit, e.first_hit), (True, False, "TARGET"))
        self.assertEqual(e.exit_date, sessions(6)[5])
        self.assertTrue(e.inside_range)  # +5% is inside the −5%..+7% range
        # re-running never creates duplicates or changes anything
        self.assertEqual(evaluate_pending("IN")["evaluated"], 0)

    def test_down_call_scores_inverse_and_stop_counts_first_on_same_bar(self):
        closes = [100, 103, 95, 95, 95, 95]
        highs = [100, 105, 96, 96, 96, 96]  # DOWN stop at 104 hit on day 1
        lows = [100, 93, 94, 94, 94, 94]   # DOWN target at 94 also inside day 1 → stop counted first
        make_bars("ACME", closes, highs, lows)
        record_picks(picks_payload(D0, direction="DOWN", horizons=(5,)))
        evaluate_pending("IN")
        e = PredictionEvaluation.objects.get(prediction__model="knn")
        self.assertAlmostEqual(e.signed_return, 0.05)
        self.assertTrue(e.correct)
        self.assertEqual(e.first_hit, "STOP")

    def test_provisional_bars_are_ignored(self):
        inst = make_bars("ACME", [100, 101, 102, 103, 104])
        DailyBar.objects.create(instrument=inst, date=sessions(6)[5], open=1, high=1, low=1, close=1, provisional=True)
        record_picks(picks_payload(D0, horizons=(5,)))
        self.assertEqual(evaluate_pending("IN")["evaluated"], 0)


class MetricsTests(TestCase):
    def rows(self, signed: list[float], actual=None, days=None):
        out = []
        for i, s in enumerate(signed):
            a = actual[i] if actual else s
            out.append({"id": i, "as_of": (days[i] if days else D0 + timedelta(days=i)), "symbol": "X", "model": "ensemble", "horizon": 5,
                        "direction": "UP", "prob_up": 0.6, "entry_price": 100, "evaluation__actual_return": a, "evaluation__signed_return": s,
                        "evaluation__correct": s > 0, "evaluation__stop_hit": s < 0, "evaluation__target_hit": s > 0,
                        "evaluation__first_hit": "TARGET" if s > 0 else "STOP", "evaluation__inside_range": True})
        return out

    def test_profit_factor_win_rate_and_drawdown(self):
        s = M.summarise(self.rows([0.10, -0.05, -0.05, 0.02]))
        self.assertAlmostEqual(s["accuracy"], 0.5)
        self.assertAlmostEqual(s["profitFactor"], 0.12 / 0.10)
        self.assertAlmostEqual(s["winRate"], 0.5)
        self.assertAlmostEqual(s["maxDrawdown"], 0.95 * 0.95 - 1)
        self.assertAlmostEqual(s["stopHitPct"], 0.5)

    def test_pending_rows_count_but_are_not_scored(self):
        rows = self.rows([0.01])
        rows.append(dict(rows[0], id=99, evaluation__correct=None, evaluation__signed_return=None, evaluation__actual_return=None))
        s = M.summarise(rows)
        self.assertEqual((s["total"], s["completed"], s["pending"]), (2, 1, 1))

    def test_accuracy_alone_does_not_make_a_model_good(self):
        # 70% right, but every win is tiny and every loss large → profit factor < 1
        signed = [0.001] * 70 + [-0.05] * 30
        s = M.summarise(self.rows(signed, actual=[0.001] * 70 + [-0.05] * 30))
        h = M.health(s, M.trend(self.rows(signed)))
        self.assertNotEqual(h["label"], "Beats baseline")
        self.assertLess(s["profitFactor"], 1)

    def test_below_baseline_with_enough_data_needs_retraining(self):
        # stocks rose 80% of the time, model called UP correctly only 55% → below the naive baseline
        actual = [0.02] * 80 + [-0.02] * 20
        signed = [0.02] * 55 + [-0.02] * 25 + [-0.02] * 20
        s = M.summarise(self.rows(signed, actual=actual))
        self.assertAlmostEqual(s["baselineAccuracy"], 0.8)
        self.assertEqual(M.health(s, {"declining": False})["label"], "Needs retraining")

    def test_not_enough_data(self):
        s = M.summarise(self.rows([0.01] * 10))
        self.assertEqual(M.health(s, M.trend(self.rows([0.01] * 10)))["label"], "Not enough data")


class AccessTests(TestCase):
    def setUp(self):
        cache.clear()
        record_picks(picks_payload(D0))

    def tearDown(self):
        cache.clear()

    def client_for(self, email, superuser=False, staff=False):
        User.objects.create_user(email=email, password=PASSWORD, name=email.split("@")[0])
        User.objects.filter(email=email).update(is_superuser=superuser, is_staff=staff or superuser)
        c = APIClient()
        r = c.post("/api/v1/auth/login", {"email": email, "password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {r.json()['access']}")
        return c

    URLS = ["summary", "predictions", "stocks", "runs", "export?format=csv", "export?format=xlsx"]

    def test_regular_user_and_admin_get_403_everywhere(self):
        for email, staff in (("user@example.com", False), ("admin@example.com", True)):
            c = self.client_for(email, staff=staff)
            for u in self.URLS:
                r = c.get(f"/api/v1/admin/ai-monitor/{u}")
                self.assertEqual(r.status_code, 403, f"{email} {u}")
        self.assertTrue(AuditLog.objects.filter(action="aimonitor.denied").exists())

    def test_anonymous_is_rejected(self):
        r = APIClient().get("/api/v1/admin/ai-monitor/summary")
        self.assertIn(r.status_code, (401, 403))

    def test_super_admin_sees_everything(self):
        c = self.client_for("root@example.com", superuser=True)
        s = c.get("/api/v1/admin/ai-monitor/summary").json()
        self.assertEqual(s["totals"]["total"], 21)
        self.assertEqual([m["model"] for m in s["models"]][:6], ["ensemble", "knn", "ridge", "logistic", "regime", "monte-carlo"])
        self.assertEqual(set(s["models"][0]["byHorizon"]), {"5", "10", "20"})
        p = c.get("/api/v1/admin/ai-monitor/predictions?model=knn&horizon=5&direction=UP&status=pending").json()
        self.assertEqual(p["count"], 1)
        self.assertEqual(p["results"][0]["status"], "PENDING")
        self.assertEqual(c.get("/api/v1/admin/ai-monitor/predictions?symbol=NOPE").json()["count"], 0)
        csv = c.get("/api/v1/admin/ai-monitor/export?format=csv")
        self.assertEqual(csv.status_code, 200)
        self.assertIn("text/csv", csv["Content-Type"])
        self.assertEqual(csv.content.decode().count("\n"), 22)
        x = c.get("/api/v1/admin/ai-monitor/export?format=xlsx")
        self.assertEqual(x.status_code, 200)
        self.assertTrue(x.content.startswith(b"PK"))
        self.assertTrue(AuditLog.objects.filter(action="aimonitor.export").exists())

    def test_user_payload_flags_super_admin(self):
        c = self.client_for("root2@example.com", superuser=True)
        me = c.get("/api/v1/me").json()
        self.assertTrue(me["user"]["isSuperAdmin"])
        c2 = self.client_for("plain@example.com")
        self.assertFalse(c2.get("/api/v1/me").json()["user"]["isSuperAdmin"])

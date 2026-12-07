"""System heartbeat: transcript parsing, step catalogue merge, run options, and the Super Admin-only API."""
import json
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from . import heartbeat as HB

SAMPLE = r"""**********************
Windows PowerShell transcript start
Start time: 20261207182653
Username: TRIGYN\x
Host Application: C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\Users\x\trdomode\scripts\nightly\run_all.ps1 -AllStudies -ResearchBudget 30
Process ID: 48908
PSVersion: 5.1
**********************
TrdoMode nightly run  2026-12-07  market IN  root C:\Users\x\trdomode

=== Preflight (venv, database, calendar)  18:26:53 ===
Database OK. TRADING_DAY=YES. Last stored benchmark session: 2026-12-04
--- Preflight (venv, database, calendar): OK (4s)

--- EOD prices (ingest_history): SKIPPED (0s) -NoIngest

=== Next-session forecast, full universe (forecast_next_session)  18:55:49 ===
PS>TerminatingError(): "manage.py forecast_next_session exited with code 1"
--- Next-session forecast, full universe (forecast_next_session): FAILED (4s) manage.py forecast_next_session exited with code 1

=== Research cycle, budget 30 (run_research)  18:56:36 ===
Generated 30 candidates
350/408 (1771s)
"""

FINISHED = SAMPLE + """--- Research cycle, budget 30 (run_research): OK (900s)

================ Nightly run 2026-12-07 finished in 19 min: 2 OK, 1 failed, 1 skipped ================
"""


class ParseLogTests(SimpleTestCase):
    def test_parses_header_steps_and_running_step(self):
        runs = HB.parse_log(SAMPLE)
        self.assertEqual(len(runs), 1)
        run = runs[0]
        self.assertEqual((run.date, run.market, run.pid), ("2026-12-07", "IN", 48908))
        self.assertEqual(run.args, "-AllStudies -ResearchBudget 30")
        self.assertEqual(run.started_at.strftime("%H:%M:%S"), "18:26:53")
        self.assertEqual([s.status for s in run.steps], ["OK", "SKIPPED", "FAILED", "RUNNING"])
        self.assertEqual(run.steps[0].started_at.strftime("%Y-%m-%d %H:%M"), "2026-12-07 18:26")
        self.assertEqual(run.steps[1].note, "-NoIngest")
        self.assertIn("exited with code 1", run.steps[2].note)
        self.assertEqual(run.steps[3].last_line, "350/408 (1771s)")  # the transcript's PS> noise is not a "last line"
        self.assertFalse(run.finished)

    def test_finished_run(self):
        run = HB.parse_log(FINISHED)[0]
        self.assertTrue(run.finished)
        self.assertEqual((run.ok, run.failed, run.skipped, run.minutes), (2, 1, 1, 19))
        self.assertEqual(run.steps[-1].status, "OK")
        self.assertEqual(run.steps[-1].seconds, 900)
        self.assertEqual(run.finished_at.strftime("%H:%M:%S"), "19:11:36")

    def test_two_runs_in_one_transcript_file(self):
        runs = HB.parse_log(FINISHED + SAMPLE)
        self.assertEqual(len(runs), 2)
        self.assertTrue(runs[0].finished)
        self.assertFalse(runs[1].finished)


class CatalogueTests(SimpleTestCase):
    def test_matching(self):
        self.assertEqual(HB.catalogue_for("Research cycle, budget 60 (run_research)")["key"], "research")
        self.assertEqual(HB.catalogue_for("ML lab study: bayes (ml_study)")["key"], "ml_study")
        self.assertEqual(HB.catalogue_for("ML lab studies")["key"], "ml_study")
        self.assertEqual(HB.catalogue_for("Preflight (venv, database, calendar)")["key"], "preflight")
        self.assertIsNone(HB.catalogue_for("Something new the script logs"))

    def test_every_entry_has_a_data_flow(self):
        for c in HB.CATALOGUE:
            self.assertTrue(c["module"] and c["reads"] and c["writes"] and c["what"], c["key"])
            self.assertIn(c["stage"], {s["key"] for s in HB.STAGES})

    def test_pending_steps_follow_the_running_one(self):
        run = HB.parse_log(SAMPLE)[0]
        steps = HB.merged_steps(run, running=True, typical={"Basket scorer (score_baskets)": 6.0}, now=run.steps[-1].started_at)
        names = [s["status"] for s in steps]
        self.assertEqual(names[:4], ["OK", "SKIPPED", "FAILED", "RUNNING"])
        pending = [s["key"] for s in steps if s["status"] == "PENDING"]
        self.assertEqual(pending, ["ml_study", "score_baskets", "paper_review", "profit_frequency"])
        self.assertEqual(next(s for s in steps if s["key"] == "score_baskets")["typicalSeconds"], 6)
        self.assertEqual(steps[3]["elapsed"], 0)
        # a finished run shows no pending rows
        self.assertFalse(any(s["status"] == "PENDING" for s in HB.merged_steps(run, running=False, typical={}, now=run.steps[-1].started_at)))


class BuildArgsTests(SimpleTestCase):
    def test_flags_budget_and_studies(self):
        args = HB.build_args({"noIngest": True, "allStudies": True, "researchBudget": "30", "studies": "bayes, text"})
        self.assertEqual(args[:5], ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(HB.SCRIPT)])
        self.assertIn("-NoIngest", args)
        self.assertIn("-AllStudies", args)
        self.assertEqual(args[args.index("-ResearchBudget") + 1], "30")
        self.assertEqual(args[args.index("-Studies") + 1], "bayes,text")

    def test_rejects_unknown_study_and_clamps_budget(self):
        with self.assertRaises(ValueError):
            HB.build_args({"studies": "bayes,nonsense"})
        self.assertEqual(HB.build_args({"researchBudget": 9999})[-1], "500")
        self.assertNotIn("-ResearchBudget", HB.build_args({}))


class StatusTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "2026-12-07").mkdir()
        (self.dir / "2026-12-07" / "run.log").write_text(SAMPLE, encoding="utf-8")
        self.patches = [mock.patch.object(HB, "NIGHTLY_DIR", self.dir), mock.patch.object(HB, "scheduled_task", lambda n: {"name": n, "registered": False})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_running_when_lock_pid_is_alive(self):
        (self.dir / "run.lock").write_text("48908 2026-12-07T18:26:53", encoding="ascii")
        with mock.patch.object(HB, "pid_alive", return_value=True):
            st = HB.status()
        self.assertEqual(st["state"], "RUNNING")
        self.assertEqual(st["current"]["name"], "Research cycle, budget 30 (run_research)")
        self.assertEqual(st["progress"]["done"], 3)
        self.assertGreater(st["progress"]["total"], 4)
        self.assertEqual(st["run"]["pid"], 48908)
        self.assertTrue(any(f["dataset"] == "DailyBar" for f in st["freshness"]))

    def test_interrupted_when_lock_pid_is_dead(self):
        (self.dir / "run.lock").write_text("48908 2026-12-07T18:26:53", encoding="ascii")
        with mock.patch.object(HB, "pid_alive", return_value=False):
            self.assertEqual(HB.status()["state"], "INTERRUPTED")

    def test_failed_without_lock_and_log_tail(self):
        st = HB.status()
        self.assertEqual(st["state"], "FAILED")
        self.assertFalse(any(s["status"] == "PENDING" for s in st["steps"]))
        tail = HB.log_tail(50)
        self.assertEqual(tail["date"], "2026-12-07")
        self.assertIn("350/408 (1771s)", tail["lines"])
        self.assertFalse(any(l.startswith("PS>") for l in tail["lines"]))

    def test_never_ran(self):
        with mock.patch.object(HB, "NIGHTLY_DIR", self.dir / "nowhere"):
            self.assertEqual(HB.status()["state"], "NEVER")


class ApiTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(email="user@example.com", password="pw12345678", name="user")
        self.admin = User.objects.create_user(email="root@example.com", password="pw12345678", name="root")
        self.admin.is_staff = self.admin.is_superuser = True
        self.admin.save()
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [mock.patch.object(HB, "NIGHTLY_DIR", Path(self.tmp.name)), mock.patch.object(HB, "scheduled_task", lambda n: {"name": n, "registered": False})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_only_the_super_admin_may_read(self):
        c = APIClient()
        self.assertIn(c.get("/api/v1/admin/heartbeat/status").status_code, (401, 403))
        c.force_authenticate(self.user)
        self.assertEqual(c.get("/api/v1/admin/heartbeat/status").status_code, 403)
        self.assertEqual(c.post("/api/v1/admin/heartbeat/run", {}, format="json").status_code, 403)
        c.force_authenticate(self.admin)
        r = c.get("/api/v1/admin/heartbeat/status")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["state"], "NEVER")
        self.assertEqual({s["key"] for s in r.data["stages"]}, {"preflight", "data", "picks", "quant", "monitor", "report"})
        self.assertEqual(c.get("/api/v1/admin/heartbeat/history").data, {"runs": []})
        self.assertEqual(c.get("/api/v1/admin/heartbeat/log").data["lines"], [])

    def test_run_refuses_while_a_run_is_alive(self):
        c = APIClient()
        c.force_authenticate(self.admin)
        with mock.patch.object(HB, "read_lock", return_value={"pid": 1, "alive": True, "startedAt": "2026-12-07T18:26:53"}):
            r = c.post("/api/v1/admin/heartbeat/run", {}, format="json")
        self.assertEqual(r.status_code, 409)

    def test_run_spawns_the_script_detached(self):
        c = APIClient()
        c.force_authenticate(self.admin)
        fake = mock.Mock(pid=4242)
        fake.poll.return_value = None
        with mock.patch.object(HB, "read_lock", side_effect=[None, {"pid": 4242, "alive": True, "startedAt": "x"}]), \
                mock.patch.object(HB.subprocess, "Popen", return_value=fake) as popen, mock.patch.object(HB.time, "sleep"), \
                mock.patch.object(HB.SCRIPT.__class__, "exists", return_value=True):
            r = c.post("/api/v1/admin/heartbeat/run", {"noIngest": True, "researchBudget": 10}, format="json")
        self.assertEqual(r.status_code, 202, r.data)
        self.assertEqual(r.data["pid"], 4242)
        self.assertTrue(r.data["lockSeen"])
        argv = popen.call_args.args[0]
        self.assertIn("-NoIngest", argv)
        self.assertEqual(argv[argv.index("-ResearchBudget") + 1], "10")
        self.assertEqual(popen.call_args.kwargs["cwd"], str(HB.REPO))
        with self.subTest("bad options"):
            r = c.post("/api/v1/admin/heartbeat/run", {"studies": "nope"}, format="json")
            self.assertEqual(r.status_code, 400)


class LearningStateTests(TestCase):
    def test_empty_memory_is_honest(self):
        st = HB.learning_state("IN")
        self.assertEqual(st["readiness"]["overall"], 0.0)
        self.assertFalse(st["readiness"]["rulesActive"])
        self.assertEqual(len(st["rules"]), 5)
        self.assertTrue(all(0.0 <= r["readiness"] <= 1.0 and r["wouldAct"] == 0 for r in st["rules"]))
        self.assertIn("nothing has been measured", st["lessons"][0])
        self.assertEqual(st["latestPlan"]["plans"], 0)

    def test_api_is_super_admin_only(self):
        User = get_user_model()
        user = User.objects.create_user(email="u2@example.com", password="pw12345678", name="u2")
        root = User.objects.create_user(email="r2@example.com", password="pw12345678", name="r2")
        root.is_staff = root.is_superuser = True
        root.save()
        c = APIClient()
        c.force_authenticate(user)
        self.assertEqual(c.get("/api/v1/admin/heartbeat/learning").status_code, 403)
        c.force_authenticate(root)
        r = c.get("/api/v1/admin/heartbeat/learning")
        self.assertEqual(r.status_code, 200)
        self.assertEqual({x["region"] for x in r.data["rules"]}, {"frontal", "parietal", "temporal", "occipital", "cerebellum"})

    def test_memory_export_xlsx_and_json(self):
        User = get_user_model()
        root = User.objects.create_user(email="r3@example.com", password="pw12345678", name="r3")
        root.is_staff = root.is_superuser = True
        root.save()
        c = APIClient()
        c.force_authenticate(root)
        r = c.get("/api/v1/admin/heartbeat/learning/export")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"PK"))  # a real .xlsx (zip) even with an empty memory
        self.assertIn(".xlsx", r["Content-Disposition"])
        r = c.get("/api/v1/admin/heartbeat/learning/export?format=json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(json.loads(r.content)["plans"], [])
        self.assertEqual(c.get("/api/v1/admin/heartbeat/learning/export?format=pdf").status_code, 400)
        self.assertEqual(c.get("/api/v1/admin/heartbeat/learning").data["byStock"], [])

    def test_ask_brain_answers_only_from_data(self):
        from apps.core import brain_talk as B

        self.assertEqual(B.intent_of("kal kya kharide"), "picks")
        self.assertEqual(B.intent_of("how accurate are you"), "accuracy")
        self.assertEqual(B.intent_of("what have you learned"), "learned")
        User = get_user_model()
        root = User.objects.create_user(email="r4@example.com", password="pw12345678", name="r4")
        root.is_staff = root.is_superuser = True
        root.save()
        c = APIClient()
        c.force_authenticate(root)
        r = c.post("/api/v1/admin/heartbeat/ask", {"question": "what should I buy tomorrow"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertIn("no plan and no forecast", r.data["answer"])  # empty database: says so, invents nothing
        self.assertEqual(c.post("/api/v1/admin/heartbeat/ask", {"question": "how did yesterday go"}, format="json").data["intent"], "result")
        plain = User.objects.create_user(email="p4@example.com", password="pw12345678", name="p4")
        c.force_authenticate(plain)
        self.assertEqual(c.post("/api/v1/admin/heartbeat/ask", {"question": "hi"}, format="json").status_code, 403)

    def test_ask_brain_small_talk_and_dates(self):
        from datetime import date as D

        from apps.core import brain_talk as B

        self.assertEqual(B.intent_of("what is your name"), "identity")
        self.assertEqual(B.intent_of("who is the founder"), "founder")
        self.assertEqual(B.intent_of("hey dk"), "greet")
        self.assertEqual(B.intent_of("KALYANKJIL"), "unknown")  # "kal" must not match inside a symbol
        self.assertEqual(B.intent_of("reliance price last month"), "price")
        self.assertIn("TrdoMode", B.ask("what is your name")["answer"])
        self.assertIn("Trado Mode", B.ask("what is your name")["speak"])
        self.assertIn("will not guess", B.ask("who is the founder")["answer"])
        self.assertEqual(B._asked_date("TCS close on 1 December 2025"), D(2025, 12, 1))
        self.assertEqual(B._asked_date("bel 3/12/2025"), D(2025, 12, 3))
        self.assertEqual(B._asked_span("52 week high"), 252)
        self.assertEqual(B._asked_span("last 10 days"), 10)
        self.assertEqual(B._asked_span("last month"), 21)

    def test_ask_brain_price_accuracy(self):
        from datetime import date as D, timedelta as TD

        from apps.core import brain_talk as B
        from apps.marketdata.models import DailyBar, Instrument

        sbi = Instrument.objects.create(symbol="SBIN", name="State Bank of India", market="IN")
        Instrument.objects.create(symbol="RELIANCE", name="Reliance Industries Ltd", market="IN")
        d0 = D(2026, 11, 2)
        for k in range(20):
            c = 100 + k if k != 10 else 140  # one unexplained +27% jump
            DailyBar.objects.create(instrument=sbi, date=d0 + TD(days=k), open=c, high=c + 1, low=c - 1, close=c, volume=1000)
        self.assertEqual(B.find_symbol_ex("sbi price", "IN"), ("SBIN", "alias"))
        self.assertEqual(B.find_symbol_ex("relince price", "IN")[0], "RELIANCE")
        self.assertIsNone(B.find_symbol("price history last month", "IN"))  # common words never become a stock
        r = B.ask("sbi close on 5 november 2026")
        self.assertEqual(r["intent"], "price")
        self.assertIn("closed at ₹103", r["answer"])
        self.assertIn("103 rupees", r["speak"])
        r = B.ask("state bank last 15 days")
        self.assertIn("may be a data error", r["answer"])
        r = B.ask("realise price", alternatives=["sbi price"])  # the second guess is the one that makes sense
        self.assertEqual(r["question"], "sbi price")

"""Bhavcopy parse/compare and point-in-time index membership. Synthetic rows only; no network."""

import io
import json
import os
import tempfile
import zipfile
from datetime import date, timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from . import bhavcopy as B
from . import membership as M
from .models import DailyBar, IndexMembership, Instrument

HEADER = "TradDt,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol"
IDX = "NIFTY 500"


def make_zip(rows: list[str], header: str = HEADER, name: str = "BhavCopy_NSE_CM_0_0_0_20260105_F_0000.csv") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, header + "\n" + "\n".join(rows) + "\n")
    return buf.getvalue()


class ParseTests(SimpleTestCase):
    def test_keeps_eq_rows_only_and_types_the_fields(self):
        z = make_zip([
            "2026-01-05,RELIANCE,EQ,1362.10,1368.00,1340.00,1349.10,16139138",
            "2026-01-05,SGBJUN28,GB,12365.00,12499.99,12350.00,12456.66,344",   # gold bond series
            "2026-01-05,ACME,BE,10,11,9,10.5,100",                              # trade-for-trade series
            "2026-01-05,ACME,EQ,100.00,101.00,99.00,100.50,2500",
        ])
        out = B.parse(z)
        self.assertEqual(set(out), {"RELIANCE", "ACME"})
        self.assertEqual(out["RELIANCE"], {"open": 1362.1, "high": 1368.0, "low": 1340.0, "close": 1349.1, "volume": 16139138})
        self.assertEqual(out["ACME"]["close"], 100.5)
        self.assertIsInstance(out["ACME"]["volume"], int)

    def test_blocked_html_is_not_a_zip(self):
        with self.assertRaises(zipfile.BadZipFile):
            B.parse(b"<html>Access Denied</html>")


class CompareTests(TestCase):
    def setUp(self):
        self.d = date(2026, 1, 5)

        def mk(sym, **kw):
            return Instrument.objects.create(symbol=sym, name=sym, kind="EQ", **kw)

        self.aaa = mk("AAA", is_active=False, in_research=True)   # agrees within 5 bp
        self.bbb = mk("BBB", is_active=True)                       # 1% off
        self.ccc = mk("CCC", is_active=False, in_research=True)   # universe, absent from the bhavcopy
        self.ddd = mk("DDD", is_active=False, in_research=True)   # universe, in the bhavcopy, no stored bar
        mk("OLD", is_active=False, in_research=True, status="DELISTED")  # excluded from the universe
        mk("OUT", is_active=False)                                        # not in the universe
        for inst, close in ((self.aaa, 100.02), (self.bbb, 101.0), (self.ccc, 50.0)):
            DailyBar.objects.create(instrument=inst, date=self.d, open=close, high=close, low=close, close=close, volume=1000)
        DailyBar.objects.create(instrument=self.ddd, date=self.d - timedelta(days=1), open=1, high=1, low=1, close=1, volume=1)  # other day
        self.official = {s: {"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 1} for s in ("AAA", "BBB", "DDD", "OUT", "OLD")}

    def test_buckets_and_read_only(self):
        before = DailyBar.objects.count()
        r = B.compare(self.d, self.official)
        self.assertEqual(r["date"], "2026-01-05")
        self.assertEqual(r["universe"], 4)
        self.assertEqual(r["matched"], 2)
        self.assertEqual(r["within5bp"], 1)
        self.assertEqual(r["provisional"], 0)
        self.assertEqual([m["symbol"] for m in r["mismatches"]], ["BBB"])
        self.assertEqual(r["mismatches"][0]["stored"], 101.0)
        self.assertEqual(r["mismatches"][0]["official"], 100.0)
        self.assertAlmostEqual(r["mismatches"][0]["diffPct"], 1.0)
        self.assertEqual(r["missingOfficial"], ["CCC"])
        self.assertEqual(r["missingStored"], ["DDD"])
        self.assertEqual(DailyBar.objects.count(), before)


class ReconcileCommandTests(TestCase):
    def setUp(self):
        self.out_dir = tempfile.mkdtemp()

    def _read(self, d="2026-01-05"):
        with open(os.path.join(self.out_dir, f"bhavcopy-{d}.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_unavailable_download_writes_status_and_exits_cleanly(self):
        def refused(d, errors=None):
            errors.append("attempt 1: HTTP 403")
            return None

        out = StringIO()
        with mock.patch.object(B, "download", side_effect=refused):
            call_command("reconcile_bhavcopy", "--date", "2026-01-05", "--out-dir", self.out_dir, stdout=out)
        data = self._read()
        self.assertEqual(data["status"], "unavailable")
        self.assertIn("HTTP 403", data["reason"])
        self.assertIn("unavailable", out.getvalue())
        self.assertIn("non-browser", out.getvalue())

    def test_successful_download_writes_the_comparison(self):
        inst = Instrument.objects.create(symbol="AAA", name="A", kind="EQ")
        DailyBar.objects.create(instrument=inst, date=date(2026, 1, 5), open=1, high=1, low=1, close=100.0, volume=1)
        z = make_zip(["2026-01-05,AAA,EQ,99,101,98,100.00,500"])
        out = StringIO()
        with mock.patch.object(B, "download", return_value=z):
            call_command("reconcile_bhavcopy", "--date", "2026-01-05", "--out-dir", self.out_dir, stdout=out)
        data = self._read()
        self.assertEqual(data["status"], "ok")
        self.assertEqual((data["universe"], data["matched"], data["within5bp"], data["mismatches"]), (1, 1, 1, []))
        self.assertEqual(data["officialEqRows"], 1)
        self.assertIn("1 compared, 1 within 5 bp", out.getvalue())


class MembershipTests(TestCase):
    def setUp(self):
        self.a, self.b, self.c = (Instrument.objects.create(symbol=s, name=s, kind="EQ", is_active=False, in_research=True) for s in ("AAA", "BBB", "CCC"))
        self.d1, self.d2, self.d3 = date(2026, 1, 5), date(2026, 1, 12), date(2026, 1, 19)

    def test_open_close_and_idempotent_rerun(self):
        self.assertEqual(M.snapshot(IDX, {"AAA", "BBB"}, self.d1, "test"), {"opened": 2, "closed": 0, "unchanged": 0})
        self.assertEqual(M.snapshot(IDX, {"AAA", "BBB"}, self.d1, "test"), {"opened": 0, "closed": 0, "unchanged": 2})
        self.assertEqual(IndexMembership.objects.count(), 2)
        self.assertEqual(M.snapshot(IDX, {"AAA", "CCC"}, self.d2, "test"), {"opened": 1, "closed": 1, "unchanged": 1})
        bbb = IndexMembership.objects.get(instrument=self.b)
        self.assertEqual((bbb.valid_from, bbb.valid_to, bbb.source), (self.d1, self.d2, "test"))
        self.assertIsNone(IndexMembership.objects.get(instrument=self.a).valid_to)

    def test_members_on_including_before_history(self):
        self.assertIsNone(M.members_on(IDX, self.d1))  # nothing recorded at all
        M.snapshot(IDX, {"AAA", "BBB"}, self.d1, "test")
        M.snapshot(IDX, {"AAA", "CCC"}, self.d2, "test")
        self.assertIsNone(M.members_on(IDX, self.d1 - timedelta(days=1)))  # before the first snapshot: unknown
        self.assertEqual(M.members_on(IDX, self.d1), {"AAA", "BBB"})
        self.assertEqual(M.members_on(IDX, self.d1 + timedelta(days=3)), {"AAA", "BBB"})
        self.assertEqual(M.members_on(IDX, self.d2), {"AAA", "CCC"})  # valid_to is exclusive
        self.assertEqual(M.members_on(IDX, self.d3), {"AAA", "CCC"})
        self.assertIsNone(M.members_on("NIFTY 50", self.d2))  # another index with no history
        self.assertEqual(M.history_start(IDX), self.d1)

    def test_same_day_flip_reopens_the_row_instead_of_duplicating(self):
        M.snapshot(IDX, {"AAA", "CCC"}, self.d1, "test")
        M.snapshot(IDX, {"AAA"}, self.d1, "test")  # CCC closed the same day it opened: empty interval
        self.assertEqual(M.members_on(IDX, self.d1), {"AAA"})
        self.assertEqual(M.snapshot(IDX, {"AAA", "CCC"}, self.d1, "test"), {"opened": 1, "closed": 0, "unchanged": 1})
        self.assertEqual(IndexMembership.objects.filter(instrument=self.c).count(), 1)
        self.assertEqual(M.members_on(IDX, self.d1), {"AAA", "CCC"})

    def test_backdated_snapshot_is_refused_and_unknown_symbols_ignored(self):
        self.assertEqual(M.snapshot(IDX, {"AAA", "NOPE"}, self.d2, "test")["opened"], 1)
        with self.assertRaises(ValueError):
            M.snapshot(IDX, {"AAA"}, self.d1, "test")


class SnapshotCommandTests(TestCase):
    def test_command_records_the_research_equities(self):
        Instrument.objects.create(symbol="AAA", name="A", kind="EQ", is_active=False, in_research=True)
        Instrument.objects.create(symbol="NIFTY500", name="I", kind="INDEX", in_research=True)  # not an equity
        Instrument.objects.create(symbol="ZZZ", name="Z", kind="EQ", is_active=True)             # app universe, not research
        out = StringIO()
        call_command("snapshot_index_membership", "--as-of", "2026-01-05", stdout=out)
        self.assertEqual(M.members_on(IDX, date(2026, 1, 5)), {"AAA"})
        self.assertEqual(IndexMembership.objects.get().source, "load_index_universe")
        self.assertIn("1 opened, 0 closed, 0 unchanged", out.getvalue())
        self.assertIn("survivorship", out.getvalue())

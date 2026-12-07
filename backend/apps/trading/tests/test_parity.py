"""Parity: the Python port must reproduce the frontend's TypeScript results exactly.

Fixture: fixtures/parity.json.gz, produced by `npm run parity:fixtures`, which runs
src/lib/charges.ts and src/lib/portfolio.ts over 700 random trade sequences
(500 with Indian charge configs, 200 with US configs).
"""

import gzip
import json
from pathlib import Path

from django.test import SimpleTestCase

from apps.trading.charges import compute_charges
from apps.trading.ledger import derive_portfolio

FIXTURE = Path(__file__).parent / "fixtures" / "parity.json.gz"
POSITION_FIELDS = ("key", "symbol", "product", "qty", "avgPrice", "openBuyCharges", "realizedGross", "realizedNet", "chargesPaid", "openedOn", "orderIds")


class ParityTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with gzip.open(FIXTURE, "rt", encoding="utf-8") as fh:
            cls.sequences = json.load(fh)

    def test_fixture_size(self):
        self.assertEqual(len(self.sequences), 700)
        self.assertEqual(sum(1 for s in self.sequences if s["cfg"].get("market") == "US"), 200)

    def test_charges_match_typescript_exactly(self):
        n = 0
        for s, seq in enumerate(self.sequences):
            for o in seq["orders"]:
                got = compute_charges(seq["cfg"], o["side"], o["product"], o["qty"], o["price"])
                self.assertEqual(got, o["charges"], f"sequence {s} order {o['id']}")
                n += 1
        self.assertGreater(n, 10_000)

    def test_ledger_matches_typescript_exactly(self):
        for s, seq in enumerate(self.sequences):
            # Recompute charges in Python too, so the whole pipeline is server-side.
            orders = [{**o, "charges": compute_charges(seq["cfg"], o["side"], o["product"], o["qty"], o["price"])} for o in seq["orders"]]
            got = derive_portfolio(orders, seq["initialCash"])
            exp = seq["expected"]
            msg = f"sequence {s}"
            for k in ("cash", "realizedGross", "realizedNet", "totalCharges"):
                self.assertEqual(got[k], exp[k], f"{msg}: {k}")
                self.assertLess(abs(got[k] - exp[k]), 0.005, f"{msg}: {k} differs by more than a paisa")
            self.assertEqual(len(got["positions"]), len(exp["positions"]), msg)
            for gp, ep in zip(got["positions"], exp["positions"]):
                for f in POSITION_FIELDS:
                    self.assertEqual(gp[f], ep[f], f"{msg}: position {ep['key']} {f}")
            self.assertEqual(got["closed"], exp["closed"], f"{msg}: closed lots")

"""API tests for auth, market data endpoints and the paper-trading engine.

No network: tests build their own instruments and bars, and price refreshes from the
market-data source are patched out.
"""

from datetime import date, datetime, timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.marketdata.calendar import IST
from apps.marketdata.models import DailyBar, Instrument, MinuteBar
from apps.trading.engine import expire_day_orders, match_open_orders, square_off_intraday
from apps.trading.models import Order, OrderEvent

PASSWORD = "Correct-Horse-42"


def make_universe(days: int = 300, last_close: float = 100.0):
    bench = Instrument.objects.create(symbol="NIFTY50", name="NIFTY 50", kind="INDEX", is_benchmark=True, source_symbols={"yahoo": "^NSEI"})
    stock = Instrument.objects.create(symbol="ACME", name="Acme Ltd", kind="EQ", sector="Industrials", source_symbols={"yahoo": "ACME.NS"})
    d = date.today() - timedelta(days=days * 2)
    rows = []
    n = 0
    while n < days:
        d += timedelta(days=1)
        if d.weekday() >= 5:
            continue
        px = last_close * (0.8 + 0.2 * n / days)
        rows.append(DailyBar(instrument=stock, date=d, open=px, high=px * 1.01, low=px * 0.99, close=round(px, 2), volume=1000 + n))
        rows.append(DailyBar(instrument=bench, date=d, open=px * 200, high=px * 202, low=px * 198, close=px * 200, volume=0))
        n += 1
    DailyBar.objects.bulk_create(rows)
    # Make the last close exactly `last_close`
    DailyBar.objects.filter(instrument=stock, date=d).update(close=last_close)
    return stock, d


@mock.patch("apps.marketdata.services.refresh_instrument", return_value=False)
class TradingApiTests(TestCase):
    def setUp(self):
        cache.clear()  # reset rate-limit counters between tests
        self.stock, self.last_day = make_universe()
        self.client = APIClient()
        r = self.client.post("/api/v1/auth/register", {"email": "Trader@Example.com", "password": PASSWORD, "name": "Test Trader", "acceptPrivacy": True}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {r.json()['access']}")
        self.user = User.objects.get(email="trader@example.com")

    def order(self, **kw):
        body = {"clientOrderId": kw.pop("cid", f"test_{timezone.now().timestamp()}_{Order.objects.count()}"), "symbol": "ACME", "side": "BUY", "orderType": "MARKET", "product": "CNC", "qty": 10, **kw}
        return self.client.post("/api/v1/orders", body, format="json")

    # ---- auth --------------------------------------------------------------
    def test_unauthenticated_calls_return_401(self, _):
        anon = APIClient()
        for path in ("/api/v1/me", "/api/v1/orders", "/api/v1/portfolio", "/api/v1/market/bootstrap", "/api/v1/settings/charges"):
            self.assertEqual(anon.get(path).status_code, 401, path)

    def test_admin_routes_return_403_for_users(self, _):
        self.assertEqual(self.client.get("/api/v1/admin/market/status").status_code, 403)
        self.assertEqual(self.client.post("/api/v1/admin/market/sync", {"kind": "intraday"}, format="json").status_code, 403)

    def test_login_is_case_insensitive_and_returns_profile(self, _):
        r = APIClient().post("/api/v1/auth/login", {"email": "TRADER@example.com", "password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["user"]["email"], "trader@example.com")
        self.assertIn("refresh", r.json())

    def test_register_requires_privacy_consent_and_strong_password(self, _):
        c = APIClient()
        r = c.post("/api/v1/auth/register", {"email": "a@b.com", "password": PASSWORD, "acceptPrivacy": False}, format="json")
        self.assertEqual(r.status_code, 400)
        r = c.post("/api/v1/auth/register", {"email": "a@b.com", "password": "12345678", "acceptPrivacy": True}, format="json")
        self.assertEqual(r.status_code, 400)

    # ---- market data ---------------------------------------------------------
    def test_bootstrap_returns_aligned_dataset(self, _):
        r = self.client.get("/api/v1/market/bootstrap")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        ds = body["dataset"]
        self.assertEqual(len(ds["days"]), 300)
        self.assertEqual(len(ds["daily"]["ACME"]), len(ds["days"]))
        self.assertEqual(ds["daily"]["ACME"][-1][3], 100.0)
        self.assertEqual(ds["instruments"][0]["symbol"], "ACME")
        self.assertIn(body["source"]["kind"], ("live", "delayed", "cached"))

    def test_quotes_and_candles(self, _):
        q = self.client.get("/api/v1/quotes?symbols=ACME").json()["quotes"][0]
        self.assertEqual(q["last"], 100.0)
        c = self.client.get("/api/v1/candles/ACME?tf=1M&interval=1d").json()
        self.assertEqual(len(c["candles"]), 21 + c["warmup"])
        self.assertEqual(self.client.get("/api/v1/candles/NOPE").status_code, 404)

    # ---- orders ----------------------------------------------------------------
    def test_market_buy_fills_at_latest_price_plus_slippage_with_charges(self, _):
        from apps.trading.slippage import slippage_for_symbol
        r = self.order(qty=10)
        self.assertEqual(r.status_code, 201, r.content)
        o = r.json()["order"]
        self.assertEqual(o["status"], "EXECUTED")
        slip = slippage_for_symbol("ACME")
        self.assertGreater(slip, 0)
        self.assertEqual(o["price"], round(100.0 * (1 + slip), 2))  # a market buy pays up, never the mid print
        self.assertIn("slippage", o["priceBasis"])
        self.assertEqual(o["sessionDate"], self.last_day.isoformat())
        self.assertGreater(o["charges"]["total"], 0)
        self.assertEqual(OrderEvent.objects.filter(order_id=o["id"]).count(), 2)  # CREATED + EXECUTED
        pf = self.client.get("/api/v1/portfolio").json()
        self.assertAlmostEqual(pf["cash"], 1_000_000 - 10 * o["price"] - o["charges"]["total"], places=6)
        self.assertEqual(pf["holdings"][0]["qty"], 10)

    def test_retry_with_same_client_order_id_is_idempotent(self, _):
        a = self.order(cid="retry_key_123456")
        b = self.order(cid="retry_key_123456", qty=999)
        self.assertEqual(a.status_code, 201)
        self.assertEqual(b.status_code, 200)
        self.assertTrue(b.json()["replayed"])
        self.assertEqual(a.json()["order"]["id"], b.json()["order"]["id"])
        self.assertEqual(Order.objects.count(), 1)

    def test_insufficient_cash_is_rejected_and_recorded(self, _):
        r = self.order(qty=20_000)  # ₹20 lakh > ₹10 lakh starting cash
        self.assertEqual(r.status_code, 422)
        self.assertIn("Insufficient simulated cash", r.json()["error"])
        self.assertEqual(r.json()["order"]["status"], "REJECTED")

    def test_cannot_sell_more_than_held(self, _):
        self.order(qty=5)
        r = self.order(side="SELL", qty=6)
        self.assertEqual(r.status_code, 422)
        self.assertIn("at most 5", r.json()["error"])
        self.assertEqual(self.order(side="SELL", qty=5).status_code, 201)

    def test_limit_order_validation(self, _):
        r = self.order(orderType="LIMIT")
        self.assertEqual(r.status_code, 400)
        self.assertIn("limitPrice", r.json()["error"])

    def test_resting_limit_order_cancel(self, _):
        r = self.order(orderType="LIMIT", limitPrice=90)
        o = r.json()["order"]
        self.assertEqual(o["status"], "OPEN")
        self.assertIsNone(o["price"])
        c = self.client.delete(f"/api/v1/orders/{o['id']}")
        self.assertEqual(c.status_code, 200)
        self.assertEqual(c.json()["order"]["status"], "CANCELLED")
        self.assertEqual(self.client.delete(f"/api/v1/orders/{o['id']}").status_code, 422)

    def test_matcher_fills_resting_limit_from_minute_bars(self, _):
        o = self.order(orderType="LIMIT", limitPrice=95).json()["order"]
        created = Order.objects.get(pk=o["id"]).created_at
        t = created.replace(second=0, microsecond=0) + timedelta(minutes=2)
        MinuteBar.objects.create(instrument=self.stock, ts=t, open=97, high=98, low=96, close=97, volume=10)
        self.assertEqual(match_open_orders(), 0)  # never traded at 95
        MinuteBar.objects.create(instrument=self.stock, ts=t + timedelta(minutes=1), open=96, high=96, low=94.5, close=95.5, volume=10)
        self.assertEqual(match_open_orders(), 1)
        filled = Order.objects.get(pk=o["id"])
        self.assertEqual(filled.status, "EXECUTED")
        self.assertEqual(filled.price, 95)
        self.assertEqual(filled.session_date, (t + timedelta(minutes=1)).astimezone(IST).date())

    def test_stop_limit_buy_rests_through_a_gap_and_fills_inside_its_limit(self, _):
        o = self.order(orderType="SL", triggerPrice=105, limitPrice=106).json()["order"]
        self.assertEqual(o["status"], "OPEN")  # last price 100 is below the trigger
        created = Order.objects.get(pk=o["id"]).created_at
        t = created.replace(second=0, microsecond=0) + timedelta(minutes=2)
        MinuteBar.objects.create(instrument=self.stock, ts=t, open=108, high=109, low=107.5, close=108.5, volume=10)  # gaps above the limit
        self.assertEqual(match_open_orders(), 0)  # a limit at 106 cannot fill when the market opened at 108
        MinuteBar.objects.create(instrument=self.stock, ts=t + timedelta(minutes=1), open=105.5, high=106, low=105, close=105.8, volume=10)
        self.assertEqual(match_open_orders(), 1)
        filled = Order.objects.get(pk=o["id"])
        self.assertEqual(filled.status, "EXECUTED")
        self.assertEqual(filled.price, 105.5)

    def test_stop_market_buy_fills_at_the_trigger_plus_slippage(self, _):
        from apps.trading.slippage import slippage_for_symbol
        o = self.order(orderType="SL", triggerPrice=105).json()["order"]
        self.assertEqual(o["status"], "OPEN")
        created = Order.objects.get(pk=o["id"]).created_at
        t = created.replace(second=0, microsecond=0) + timedelta(minutes=2)
        MinuteBar.objects.create(instrument=self.stock, ts=t, open=104, high=106, low=103.5, close=105.5, volume=10)
        self.assertEqual(match_open_orders(), 1)
        filled = Order.objects.get(pk=o["id"])
        self.assertEqual(filled.price, round(105 * (1 + slippage_for_symbol("ACME")), 2))
        self.assertIn("slippage", filled.price_basis)

    def test_day_orders_expire_after_their_session(self, _):
        o = self.order(orderType="LIMIT", limitPrice=50).json()["order"]
        Order.objects.filter(pk=o["id"]).update(session_date=date.today() - timedelta(days=1))
        self.assertEqual(expire_day_orders(), 1)
        self.assertEqual(Order.objects.get(pk=o["id"]).status, "CANCELLED")

    def test_journal_patch_and_event(self, _):
        o = self.order(rationale="Breakout").json()["order"]
        r = self.client.patch(f"/api/v1/journal/{o['id']}", {"lessons": "Kept the stop"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["lessons"], "Kept the stop")
        self.assertEqual(r.json()["rationale"], "Breakout")
        self.assertTrue(OrderEvent.objects.filter(order_id=o["id"], type="JOURNAL_UPDATED").exists())

    def test_reset_account_starts_new_ledger_but_keeps_history(self, _):
        self.order(qty=10)
        self.assertEqual(len(self.client.get("/api/v1/orders").json()), 1)
        r = self.client.post("/api/v1/account/reset")
        self.assertEqual(r.json()["account"]["ledgerEpoch"], 2)
        self.assertEqual(self.client.get("/api/v1/orders").json(), [])
        self.assertEqual(Order.objects.filter(user=self.user).count(), 1)
        self.assertEqual(self.client.get("/api/v1/portfolio").json()["cash"], 1_000_000)

    def test_charge_settings_validate_and_apply(self, _):
        cfg = self.client.get("/api/v1/settings/charges").json()["config"]
        bad = {**cfg, "gstPct": 99}
        self.assertEqual(self.client.put("/api/v1/settings/charges", bad, format="json").status_code, 400)
        mine = {**cfg, "profileName": "Flat 20", "brokerage": {**cfg["brokerage"], "CNC": {"mode": "flat", "flat": 20, "percent": 0, "cap": 0}}}
        r = self.client.put("/api/v1/settings/charges", mine, format="json")
        self.assertEqual(r.json()["source"]["kind"], "custom")
        est = self.client.post("/api/v1/charges/estimate", {"side": "BUY", "product": "CNC", "qty": 10, "price": 100}, format="json").json()
        self.assertEqual(est["legs"][0]["brokerage"], 20)
        o = self.order(qty=10).json()["order"]
        self.assertEqual(o["charges"]["brokerage"], 20)

    def test_risk_settings_round_trip(self, _):
        r = self.client.put("/api/v1/settings/risk", {"maxPositionPct": 30, "maxSectorPct": 50, "maxRiskPerTradePct": 1, "maxPortfolioDrawdownPct": 10}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/api/v1/settings/risk").json()["maxPositionPct"], 30)

    def test_users_cannot_see_each_others_orders(self, _):
        o = self.order().json()["order"]
        other = APIClient()
        tok = other.post("/api/v1/auth/register", {"email": "other@example.com", "password": PASSWORD, "acceptPrivacy": True}, format="json").json()["access"]
        other.credentials(HTTP_AUTHORIZATION=f"Bearer {tok}")
        self.assertEqual(other.get("/api/v1/orders").json(), [])
        self.assertEqual(other.get(f"/api/v1/orders/{o['id']}").status_code, 404)
        self.assertEqual(other.delete(f"/api/v1/orders/{o['id']}").status_code, 404)

    def test_mis_orders_blocked_outside_intraday_window(self, _):
        with mock.patch("apps.trading.engine.is_market_open", return_value=False):
            r = self.order(product="MIS")
        self.assertEqual(r.status_code, 422)
        self.assertIn("Intraday (MIS)", r.json()["error"])

    def test_mis_positions_are_squared_off(self, _):
        ten_am = datetime.combine(date.today(), datetime.min.time(), tzinfo=IST).replace(hour=10)
        with mock.patch("apps.trading.engine.is_market_open", return_value=True), mock.patch("apps.trading.engine.now_ist", return_value=ten_am):
            self.assertEqual(self.order(product="MIS", qty=7).status_code, 201)
        resting = self.order(product="CNC", orderType="LIMIT", limitPrice=50).json()["order"]
        self.assertEqual(square_off_intraday(), 1)
        self.assertEqual(square_off_intraday(), 0)  # idempotent
        pf = self.client.get("/api/v1/portfolio").json()
        self.assertEqual([h for h in pf["holdings"] if h["product"] == "MIS"], [])
        sq = Order.objects.get(client_order_id__startswith="sqoff_")
        self.assertEqual((sq.side, sq.qty, sq.status), ("SELL", 7, "EXECUTED"))
        self.assertEqual(Order.objects.get(pk=resting["id"]).status, "OPEN")  # CNC orders untouched

    def test_market_latest_returns_tail_only_when_version_changes(self, _):
        boot = self.client.get("/api/v1/market/bootstrap").json()
        v = boot["dataset"]["version"]
        same = self.client.get(f"/api/v1/market/latest?version={v}").json()
        self.assertNotIn("tail", same)
        changed = self.client.get("/api/v1/market/latest?version=-1").json()
        self.assertEqual(changed["tail"]["days"], boot["dataset"]["days"][-2:])
        self.assertEqual(changed["tail"]["daily"]["ACME"][-1][3], 100.0)

    # ---- US market -------------------------------------------------------------
    def _us_universe(self):
        spx = Instrument.objects.create(symbol="SPX", name="S&P 500", kind="INDEX", market="US", currency="USD", is_benchmark=True)
        aapl = Instrument.objects.create(symbol="AAPL", name="Apple Inc.", kind="EQ", market="US", currency="USD", sector="Technology")
        days = list(DailyBar.objects.filter(instrument=self.stock).order_by("date").values_list("date", flat=True))
        DailyBar.objects.bulk_create(
            [DailyBar(instrument=aapl, date=d, open=200, high=202, low=198, close=200, volume=100) for d in days]
            + [DailyBar(instrument=spx, date=d, open=7000, high=7010, low=6990, close=7000, volume=0) for d in days]
        )
        return aapl

    def test_us_market_has_separate_dollar_account_and_charges(self, _):
        self._us_universe()
        ds = self.client.get("/api/v1/market/bootstrap?market=US").json()["dataset"]
        self.assertEqual((ds["market"], ds["currency"], ds["benchmark"]), ("US", "USD", "SPX"))
        self.assertEqual([i["symbol"] for i in ds["instruments"]], ["AAPL"])
        self.assertNotIn("ACME", ds["daily"])  # Indian stocks stay in the India dataset

        from apps.trading.slippage import slippage_for_symbol
        slip = slippage_for_symbol("AAPL")
        buy = self.order(symbol="AAPL", qty=10).json()["order"]
        self.assertEqual((buy["market"], buy["status"], buy["price"]), ("US", "EXECUTED", round(200.0 * (1 + slip), 2)))
        self.assertEqual(buy["charges"]["total"], 0)  # commission-free; no fees on buys
        sell = self.order(symbol="AAPL", side="SELL", qty=10).json()["order"]
        self.assertEqual(sell["price"], round(200.0 * (1 - slip), 2))
        self.assertGreater(sell["charges"]["sebi"], 0)  # SEC fee on sells
        self.assertGreater(sell["charges"]["exchangeTxn"], 0)  # FINRA TAF on sells
        self.assertEqual(sell["charges"]["stt"], 0)

        us = self.client.get("/api/v1/portfolio?market=US").json()
        india = self.client.get("/api/v1/portfolio?market=IN").json()
        self.assertEqual((us["currency"], us["initialCash"]), ("USD", 100_000))
        self.assertAlmostEqual(us["cash"], 100_000 - 10 * buy["price"] + 10 * sell["price"] - sell["charges"]["total"], places=6)
        self.assertEqual(india["cash"], 1_000_000)  # the rupee account is untouched
        self.assertEqual(len(self.client.get("/api/v1/orders?market=US").json()), 2)
        self.assertEqual(self.client.get("/api/v1/orders?market=IN").json(), [])

    def test_us_rejects_intraday_product(self, _):
        self._us_universe()
        r = self.order(symbol="AAPL", product="MIS")
        self.assertEqual(r.status_code, 422)
        self.assertIn("Indian-market product", r.json()["error"])

    def test_us_charge_settings_are_separate(self, _):
        us = self.client.get("/api/v1/settings/charges?market=US").json()
        self.assertEqual(us["config"]["market"], "US")
        mine = {**us["config"], "profileName": "IBKR-like", "commissionPerShare": 0.005, "commissionMin": 1}
        r = self.client.put("/api/v1/settings/charges?market=US", mine, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["source"]["kind"], "custom")
        self.assertNotEqual(self.client.get("/api/v1/settings/charges?market=IN").json()["source"]["kind"], "custom")
        self.assertEqual(self.client.get("/api/v1/market/bootstrap?market=XX").status_code, 400)

    def test_account_deletion_requires_password(self, _):
        self.assertEqual(self.client.delete("/api/v1/me", {"password": "wrong"}, format="json").status_code, 400)
        self.assertEqual(self.client.delete("/api/v1/me", {"password": PASSWORD}, format="json").status_code, 204)
        self.assertFalse(User.objects.filter(email="trader@example.com").exists())

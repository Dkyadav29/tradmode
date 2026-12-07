"""Broker connection tests. Broker HTTP APIs are mocked: these tests check our request
formation, credential handling and safety gates, not the brokers' live services."""

import hashlib
import json
from datetime import date
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.core import signing
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from apps.marketdata.models import DailyBar, Instrument

from .models import BrokerConnection, LiveOrder
from .views import ACK_PHRASE, STATE_SALT

PASSWORD = "Broker-Test-2026!"


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class Router:
    """Routes mocked requests.Session.request calls by (METHOD, url-suffix)."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, session, method, url, **kw):
        self.calls.append((method, url, kw))
        for (m, suffix), resp in self.routes.items():
            if m == method and url.split("?")[0].endswith(suffix):
                return resp(kw) if callable(resp) else resp
        return FakeResponse(404, {"message": f"no route {method} {url}"})


ALPACA_ROUTES = {
    ("GET", "/v2/account"): FakeResponse(200, {"account_number": "PA123", "status": "ACTIVE", "currency": "USD", "cash": "10000", "buying_power": "20000", "equity": "10500"}),
    ("GET", "/v2/positions"): FakeResponse(200, [{"symbol": "AAPL", "qty": "3", "avg_entry_price": "190", "current_price": "200", "unrealized_pl": "30"}]),
    ("GET", "/v2/orders"): FakeResponse(200, []),
    ("POST", "/v2/orders"): FakeResponse(200, {"id": "alp-order-1", "status": "accepted"}),
}


class BrokerTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        r = self.client.post("/api/v1/auth/register", {"email": "b@example.com", "password": PASSWORD, "acceptPrivacy": True}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {r.json()['access']}")
        aapl = Instrument.objects.create(symbol="AAPL", name="Apple Inc.", kind="EQ", market="US", currency="USD")
        Instrument.objects.create(symbol="RELIANCE", name="Reliance", kind="EQ", market="IN")
        DailyBar.objects.create(instrument=aapl, date=date(2026, 11, 6), open=200, high=201, low=199, close=200, volume=1)

    def connect_alpaca(self, router):
        with mock.patch("requests.Session.request", new=lambda s, m, u, **kw: router(s, m, u, **kw)):
            return self.client.post("/api/v1/brokers", {"broker": "alpaca", "environment": "paper", "credentials": {"key_id": "KEYID", "secret_key": "SUPERSECRET"}}, format="json")

    def test_catalog(self):
        cat = self.client.get("/api/v1/brokers/catalog").json()
        ids = {b["id"]: b for b in cat["brokers"]}
        self.assertEqual(set(ids), {"zerodha", "upstox", "dhan", "alpaca"})
        self.assertTrue(ids["zerodha"]["redirectUri"].endswith("/api/v1/brokers/callback/zerodha"))
        self.assertIsNone(ids["alpaca"]["redirectUri"])
        self.assertEqual(ids["alpaca"]["market"], "US")

    def test_alpaca_connect_sync_and_secrets_never_exposed(self):
        router = Router(ALPACA_ROUTES)
        r = self.connect_alpaca(router)
        self.assertEqual(r.status_code, 201, r.content)
        body = r.json()
        self.assertEqual((body["status"], body["accountId"], body["environment"]), ("CONNECTED", "PA123", "paper"))
        self.assertEqual(body["snapshot"]["funds"]["available"], 20000)
        self.assertEqual(body["snapshot"]["holdings"][0]["symbol"], "AAPL")
        self.assertNotIn("SUPERSECRET", r.content.decode())
        self.assertEqual(body["savedFields"], ["key_id", "secret_key"])
        method, url, kw = router.calls[0]
        self.assertTrue(url.startswith("https://paper-api.alpaca.markets"))
        self.assertEqual(kw["headers"]["APCA-API-KEY-ID"], "KEYID")
        raw = BrokerConnection.objects.get().secrets
        self.assertNotIn("SUPERSECRET", raw)  # encrypted at rest
        self.assertEqual(BrokerConnection.objects.get().creds["secret_key"], "SUPERSECRET")

    def test_bad_credentials_are_rejected(self):
        r = self.connect_alpaca(Router({("GET", "/v2/account"): FakeResponse(403, {"message": "forbidden."})}))
        self.assertEqual(r.status_code, 422)
        self.assertIn("did not accept", r.json()["error"])
        self.assertEqual(BrokerConnection.objects.get().status, "ERROR")

    def test_zerodha_oauth_flow(self):
        r = self.client.post("/api/v1/brokers", {"broker": "zerodha", "credentials": {"api_key": "kiteapikey", "api_secret": "kitesecret"}}, format="json")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["status"], "PENDING")
        login = urlparse(r.json()["loginUrl"])
        q = parse_qs(login.query)
        self.assertEqual((login.netloc, q["api_key"][0]), ("kite.zerodha.com", "kiteapikey"))
        state = parse_qs(q["redirect_params"][0])["state"][0]

        seen = {}

        def token(kw):
            seen.update(kw["data"])
            return FakeResponse(200, {"status": "success", "data": {"access_token": "ACCESS1", "user_id": "AB1234"}})

        router = Router({
            ("POST", "/session/token"): token,
            ("GET", "/user/profile"): FakeResponse(200, {"status": "success", "data": {"user_id": "AB1234", "user_name": "Test User"}}),
            ("GET", "/user/margins"): FakeResponse(200, {"status": "success", "data": {"equity": {"net": 5000, "available": {"cash": 5000}}}}),
            ("GET", "/portfolio/holdings"): FakeResponse(200, {"status": "success", "data": []}),
            ("GET", "/portfolio/positions"): FakeResponse(200, {"status": "success", "data": {"net": []}}),
            ("GET", "/orders"): FakeResponse(200, {"status": "success", "data": []}),
        })
        anon = APIClient()
        with mock.patch("requests.Session.request", new=lambda s, m, u, **kw: router(s, m, u, **kw)):
            cb = anon.get("/api/v1/brokers/callback/zerodha", {"request_token": "REQTOKEN", "status": "success", "state": state})
        self.assertEqual(cb.status_code, 302)
        self.assertIn("connected=zerodha", cb["Location"])
        self.assertEqual(seen["checksum"], hashlib.sha256(b"kiteapikeyREQTOKENkitesecret").hexdigest())
        c = BrokerConnection.objects.get(broker="zerodha")
        self.assertEqual((c.status, c.account_id, c.creds["access_token"]), ("CONNECTED", "AB1234", "ACCESS1"))
        # Kite auth header format
        _, _, kw = router.calls[-1]
        self.assertEqual(kw["headers"]["Authorization"], "token kiteapikey:ACCESS1")

    def test_callback_rejects_forged_state(self):
        self.client.post("/api/v1/brokers", {"broker": "zerodha", "credentials": {"api_key": "k", "api_secret": "s"}}, format="json")
        forged = signing.dumps({"c": 999, "u": 1}, salt=STATE_SALT)
        cb = APIClient().get("/api/v1/brokers/callback/zerodha", {"request_token": "x", "state": forged})
        self.assertIn("error=", cb["Location"])
        cb = APIClient().get("/api/v1/brokers/callback/zerodha", {"request_token": "x", "state": "garbage"})
        self.assertIn("error=", cb["Location"])

    def test_live_order_safety_gates(self):
        router = Router(ALPACA_ROUTES)
        cid = self.connect_alpaca(router).json()["id"]
        order = {"clientOrderId": "live_test_0001", "symbol": "AAPL", "side": "BUY", "orderType": "MARKET", "qty": 5, "confirm": True}
        patch = mock.patch("requests.Session.request", new=lambda s, m, u, **kw: router(s, m, u, **kw))

        # 1. Off by default
        with patch:
            self.assertEqual(self.client.post(f"/api/v1/brokers/{cid}/orders", order, format="json").status_code, 403)
        # 2. Enabling needs the password, the typed phrase and a limit
        bad_pw = self.client.post(f"/api/v1/brokers/{cid}/live", {"enabled": True, "password": "wrong", "acknowledgement": ACK_PHRASE, "maxOrderValue": "2000"}, format="json")
        self.assertEqual(bad_pw.status_code, 400)
        bad_ack = self.client.post(f"/api/v1/brokers/{cid}/live", {"enabled": True, "password": PASSWORD, "acknowledgement": "yes", "maxOrderValue": "2000"}, format="json")
        self.assertEqual(bad_ack.status_code, 400)
        ok = self.client.post(f"/api/v1/brokers/{cid}/live", {"enabled": True, "password": PASSWORD, "acknowledgement": ACK_PHRASE.lower(), "maxOrderValue": "2000", "maxOrdersPerDay": 2}, format="json")
        self.assertEqual(ok.status_code, 200, ok.content)
        self.assertTrue(ok.json()["liveTrading"])
        with patch:
            # 3. Explicit confirmation required on every order
            self.assertEqual(self.client.post(f"/api/v1/brokers/{cid}/orders", {**order, "confirm": False}, format="json").status_code, 400)
            # 4. Value limit: 20 × $200 = $4,000 > $2,000
            over = self.client.post(f"/api/v1/brokers/{cid}/orders", {**order, "qty": 20}, format="json")
            self.assertEqual(over.status_code, 422)
            self.assertIn("above your live limit", over.json()["error"])
            # 5. Market must match the broker (Indian stock on a US broker)
            self.assertEqual(self.client.post(f"/api/v1/brokers/{cid}/orders", {**order, "symbol": "RELIANCE", "clientOrderId": "live_test_0002"}, format="json").status_code, 422)
            # 6. A valid order reaches the broker
            placed = self.client.post(f"/api/v1/brokers/{cid}/orders", order, format="json")
            self.assertEqual(placed.status_code, 201, placed.content)
            self.assertEqual(placed.json()["order"]["brokerOrderId"], "alp-order-1")
            sent = [c for c in router.calls if c[0] == "POST"][-1][2]["json"]
            self.assertEqual((sent["symbol"], sent["qty"], sent["side"], sent["type"], sent["time_in_force"]), ("AAPL", "5", "buy", "market", "day"))
            # 7. Retries never duplicate
            again = self.client.post(f"/api/v1/brokers/{cid}/orders", order, format="json")
            self.assertTrue(again.json()["replayed"])
            self.assertEqual(LiveOrder.objects.count(), 1)
            # 8. Daily limit (2)
            self.client.post(f"/api/v1/brokers/{cid}/orders", {**order, "clientOrderId": "live_test_0003"}, format="json")
            limit = self.client.post(f"/api/v1/brokers/{cid}/orders", {**order, "clientOrderId": "live_test_0004"}, format="json")
            self.assertEqual(limit.status_code, 422)
            self.assertIn("Daily live-order limit", limit.json()["error"])
        # 9. Kill switch is instant and needs no password
        off = self.client.post(f"/api/v1/brokers/{cid}/live", {"enabled": False}, format="json")
        self.assertFalse(off.json()["liveTrading"])
        with patch:
            self.assertEqual(self.client.post(f"/api/v1/brokers/{cid}/orders", {**order, "clientOrderId": "live_test_0005"}, format="json").status_code, 403)

    def test_users_cannot_touch_other_users_connections(self):
        cid = self.connect_alpaca(Router(ALPACA_ROUTES)).json()["id"]
        other = APIClient()
        tok = other.post("/api/v1/auth/register", {"email": "o@example.com", "password": PASSWORD, "acceptPrivacy": True}, format="json").json()["access"]
        other.credentials(HTTP_AUTHORIZATION=f"Bearer {tok}")
        self.assertEqual(other.get(f"/api/v1/brokers/{cid}").status_code, 404)
        self.assertEqual(other.post(f"/api/v1/brokers/{cid}/orders", {}, format="json").status_code, 404)
        self.assertEqual(other.get("/api/v1/brokers").json(), [])

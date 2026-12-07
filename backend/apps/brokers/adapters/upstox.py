"""Upstox API v2 (Indian stocks).

Docs: https://upstox.com/developer/api-documentation/ — OAuth code flow; orders need an
instrument_key (e.g. NSE_EQ|INE002A01018), resolved from Upstox's public instruments file.
"""

import gzip
import json
import threading
import time
from urllib.parse import urlencode

import requests

from .base import BrokerAdapter, BrokerError, BrokerInfo, CredentialField, f

API = "https://api.upstox.com/v2"
INSTRUMENTS = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
PRODUCT = {"CNC": "D", "MIS": "I"}
TYPE = {"MARKET": "MARKET", "LIMIT": "LIMIT", "SL": "SL"}

_keys: dict[str, str] = {}
_keys_at = 0.0
_lock = threading.Lock()


def instrument_key(symbol: str) -> str:
    """NSE equity symbol → Upstox instrument_key (public file, cached for a day)."""
    global _keys_at
    with _lock:
        if not _keys or time.time() - _keys_at > 86400:
            r = requests.get(INSTRUMENTS, timeout=30)
            r.raise_for_status()
            rows = json.loads(gzip.decompress(r.content))
            _keys.clear()
            for row in rows:
                if row.get("segment") == "NSE_EQ" and row.get("instrument_type") in ("EQ", "BE", None):
                    _keys[row.get("trading_symbol", "")] = row.get("instrument_key", "")
            _keys_at = time.time()
    key = _keys.get(symbol)
    if not key:
        raise BrokerError(f"Upstox has no NSE equity instrument for {symbol}")
    return key


class UpstoxAdapter(BrokerAdapter):
    info = BrokerInfo(
        id="upstox",
        name="Upstox",
        market="IN",
        auth="oauth",
        docs_url="https://upstox.com/developer/api-documentation/",
        pricing="Upstox API apps are free to create; check Upstox for current order charges.",
        fields=[
            CredentialField("client_id", "API key (client ID)", help="Upstox developer console → your app"),
            CredentialField("client_secret", "API secret", secret=True),
        ],
        setup_steps=[
            "Create an app in the Upstox developer console.",
            "Set the app's Redirect URL to the address shown below.",
            "Paste the API key and secret here, save, then press “Log in with Upstox”. Tokens expire daily.",
        ],
    )

    def _h(self) -> dict:
        return {"Authorization": f"Bearer {self.creds.get('access_token', '')}", "Accept": "application/json"}

    def _data(self, method: str, path: str, **kw):
        body = self._req(method, API + path, headers=self._h(), **kw)
        if isinstance(body, dict) and body.get("status") == "error":
            raise BrokerError(self._error_text(body) or "Upstox error")
        return body.get("data") if isinstance(body, dict) else body

    def login_url(self, state: str, redirect_uri: str) -> str:
        q = {"response_type": "code", "client_id": self.creds.get("client_id", ""), "redirect_uri": redirect_uri, "state": state}
        return f"{API}/login/authorization/dialog?{urlencode(q)}"

    def complete_login(self, params: dict, redirect_uri: str) -> dict:
        code = params.get("code")
        if not code:
            raise BrokerError("Upstox login was cancelled or failed.")
        body = self._req(
            "POST", API + "/login/authorization/token", headers={"Accept": "application/json"},
            data={"code": code, "client_id": self.creds.get("client_id", ""), "client_secret": self.creds.get("client_secret", ""), "redirect_uri": redirect_uri, "grant_type": "authorization_code"},
        )
        if not body.get("access_token"):
            raise BrokerError(self._error_text(body) or "Upstox did not return an access token")
        return {"access_token": body["access_token"], "user_id": body.get("user_id", "")}

    def profile(self) -> dict:
        p = self._data("GET", "/user/profile") or {}
        return {"accountId": p.get("user_id", ""), "name": p.get("user_name", "")}

    def funds(self) -> dict:
        eq = (self._data("GET", "/user/get-funds-and-margin", params={"segment": "SEC"}) or {}).get("equity", {})
        return {"currency": "INR", "cash": f(eq.get("available_margin")), "available": f(eq.get("available_margin")), "equity": f(eq.get("available_margin")) + f(eq.get("used_margin"))}

    def holdings(self) -> list[dict]:
        return [
            {"symbol": h.get("tradingsymbol") or h.get("trading_symbol"), "qty": f(h.get("quantity")), "avgPrice": f(h.get("average_price")), "ltp": f(h.get("last_price")), "pnl": f(h.get("pnl"))}
            for h in self._data("GET", "/portfolio/long-term-holdings") or []
        ]

    def positions(self) -> list[dict]:
        return [
            {"symbol": p.get("tradingsymbol") or p.get("trading_symbol"), "product": "MIS" if p.get("product") == "I" else "CNC", "qty": f(p.get("quantity")), "avgPrice": f(p.get("average_price")), "ltp": f(p.get("last_price")), "pnl": f(p.get("pnl"))}
            for p in self._data("GET", "/portfolio/short-term-positions") or []
        ]

    def orders(self) -> list[dict]:
        return [
            {
                "id": o.get("order_id"), "symbol": o.get("tradingsymbol") or o.get("trading_symbol"), "side": o.get("transaction_type"), "type": o.get("order_type"),
                "qty": f(o.get("quantity")), "filledQty": f(o.get("filled_quantity")), "price": f(o.get("average_price") or o.get("price"), None),
                "status": str(o.get("status", "")).upper(), "time": o.get("order_timestamp"), "tag": o.get("tag") or "",
            }
            for o in reversed(self._data("GET", "/order/retrieve-all") or [])
        ]

    def basket_margin(self, legs: list[dict]) -> dict:
        """POST /charges/margin. F&O legs need their Upstox instrument_key (contract master source_keys.upstox)."""
        instruments = []
        for lg in legs:
            key = (lg.get("source_keys") or {}).get("upstox")
            if not key:
                if lg.get("exchange", "NFO") != "NSE":
                    raise BrokerError(f"No Upstox instrument_key for {lg['symbol']}; load the F&O contract master with Upstox keys")
                key = instrument_key(lg["symbol"])
            instruments.append({"instrument_key": key, "quantity": int(lg["qty"]), "transaction_type": lg["side"], "product": "D"})
        data = self._data("POST", "/charges/margin", json={"instruments": instruments}) or {}
        return {"total": f(data.get("final_margin", data.get("required_margin"))), "span": 0.0, "exposure": 0.0, "optionPremium": 0.0, "raw": data}

    def funds_detail(self) -> dict:
        eq = (self._data("GET", "/user/get-funds-and-margin", params={"segment": "SEC"}) or {}).get("equity", {})
        avail, used = f(eq.get("available_margin")), f(eq.get("used_margin"))
        return {"cashAvailable": avail, "collateralAvailable": 0.0, "usedTotal": used, "usedCash": None, "net": avail}

    def place_order(self, o: dict) -> dict:
        key = (o.get("source_keys") or {}).get("upstox") if o.get("exchange", "NSE") != "NSE" else None
        body = {
            "instrument_token": key or instrument_key(o["symbol"]), "quantity": o["qty"], "product": PRODUCT.get(o["product"], "D"), "validity": "DAY",
            "price": o.get("limit_price") or 0, "trigger_price": o.get("trigger_price") or 0, "disclosed_quantity": 0,
            "transaction_type": o["side"], "is_amo": False, "tag": (o.get("tag") or o["client_order_id"])[:20],
            "order_type": "SL-M" if o["order_type"] == "SL" and not o.get("limit_price") else TYPE[o["order_type"]],
        }
        data = self._data("POST", "/order/place", json=body) or {}
        return {"brokerOrderId": data.get("order_id", ""), "status": "SUBMITTED", "raw": data}

    def cancel_order(self, broker_order_id: str) -> dict:
        self._data("DELETE", "/order/cancel", params={"order_id": broker_order_id})
        return {"status": "CANCEL_REQUESTED"}

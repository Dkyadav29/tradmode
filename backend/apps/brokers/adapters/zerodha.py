"""Zerodha Kite Connect (Indian stocks).

Docs: https://kite.trade/docs/connect/v3/ — browser login returns a request_token,
exchanged for a daily access_token with checksum = SHA-256(api_key + request_token + api_secret).
"""

import hashlib
from urllib.parse import urlencode

from .base import BrokerAdapter, BrokerError, BrokerInfo, CredentialField, f

API = "https://api.kite.trade"
LOGIN = "https://kite.zerodha.com/connect/login"
TYPE = {"MARKET": "MARKET", "LIMIT": "LIMIT", "SL": "SL"}


class ZerodhaAdapter(BrokerAdapter):
    info = BrokerInfo(
        id="zerodha",
        name="Zerodha (Kite Connect)",
        market="IN",
        auth="oauth",
        docs_url="https://kite.trade/docs/connect/v3/",
        pricing="Kite Connect app subscription is charged by Zerodha (about ₹500/month); personal API without market data is free.",
        fields=[
            CredentialField("api_key", "API key", help="developers.kite.trade → your app"),
            CredentialField("api_secret", "API secret", secret=True),
        ],
        setup_steps=[
            "Create an app at developers.kite.trade.",
            "Set the app's Redirect URL to the address shown below.",
            "Paste the API key and secret here, save, then press “Log in with Zerodha”. Sessions expire every morning; log in again each day.",
        ],
    )

    def _h(self) -> dict:
        return {"X-Kite-Version": "3", "Authorization": f"token {self.creds.get('api_key', '')}:{self.creds.get('access_token', '')}"}

    def _data(self, method: str, path: str, **kw):
        body = self._req(method, API + path, headers=self._h(), **kw)
        if isinstance(body, dict) and body.get("status") == "error":
            raise BrokerError(body.get("message", "Zerodha error"))
        return body.get("data") if isinstance(body, dict) else body

    def login_url(self, state: str, redirect_uri: str) -> str:
        return f"{LOGIN}?{urlencode({'v': 3, 'api_key': self.creds.get('api_key', ''), 'redirect_params': urlencode({'state': state})})}"

    def complete_login(self, params: dict, redirect_uri: str) -> dict:
        token = params.get("request_token")
        if params.get("status") not in (None, "success") or not token:
            raise BrokerError("Zerodha login was cancelled or failed.")
        api_key, secret = self.creds.get("api_key", ""), self.creds.get("api_secret", "")
        checksum = hashlib.sha256(f"{api_key}{token}{secret}".encode()).hexdigest()
        body = self._req("POST", API + "/session/token", headers={"X-Kite-Version": "3"}, data={"api_key": api_key, "request_token": token, "checksum": checksum})
        data = body.get("data") or {}
        if not data.get("access_token"):
            raise BrokerError(body.get("message", "Zerodha did not return an access token"))
        return {"access_token": data["access_token"], "user_id": data.get("user_id", "")}

    def profile(self) -> dict:
        p = self._data("GET", "/user/profile")
        return {"accountId": p.get("user_id", ""), "name": p.get("user_name", "")}

    def funds(self) -> dict:
        eq = (self._data("GET", "/user/margins") or {}).get("equity", {})
        avail = eq.get("available", {})
        return {"currency": "INR", "cash": f(avail.get("cash")), "available": f(eq.get("net")), "equity": f(eq.get("net"))}

    def holdings(self) -> list[dict]:
        return [
            {"symbol": h.get("tradingsymbol"), "qty": f(h.get("quantity")) + f(h.get("t1_quantity")), "avgPrice": f(h.get("average_price")), "ltp": f(h.get("last_price")), "pnl": f(h.get("pnl"))}
            for h in self._data("GET", "/portfolio/holdings") or []
        ]

    def positions(self) -> list[dict]:
        net = (self._data("GET", "/portfolio/positions") or {}).get("net", [])
        return [
            {"symbol": p.get("tradingsymbol"), "product": p.get("product"), "qty": f(p.get("quantity")), "avgPrice": f(p.get("average_price")), "ltp": f(p.get("last_price")), "pnl": f(p.get("pnl"))}
            for p in net
        ]

    def orders(self) -> list[dict]:
        return [
            {
                "id": o.get("order_id"), "symbol": o.get("tradingsymbol"), "side": o.get("transaction_type"), "type": o.get("order_type"),
                "qty": f(o.get("quantity")), "filledQty": f(o.get("filled_quantity")), "price": f(o.get("average_price") or o.get("price"), None),
                "status": o.get("status"), "time": o.get("order_timestamp"), "tag": o.get("tag") or "",
            }
            for o in reversed(self._data("GET", "/orders") or [])
        ]

    def basket_margin(self, legs: list[dict]) -> dict:
        """POST /margins/basket (consider_positions=true): the margin Zerodha would block for the whole basket."""
        body = [
            {"exchange": lg.get("exchange", "NFO"), "tradingsymbol": lg["symbol"], "transaction_type": lg["side"], "variety": "regular",
             "product": lg.get("product", "NRML"), "order_type": "MARKET", "quantity": int(lg["qty"]), "price": 0, "trigger_price": 0}
            for lg in legs
        ]
        data = self._data("POST", "/margins/basket", params={"consider_positions": "true"}, json=body) or {}
        fin = data.get("final") or data.get("initial") or {}
        return {"total": f(fin.get("total")), "span": f(fin.get("span")), "exposure": f(fin.get("exposure")), "optionPremium": f(fin.get("option_premium")),
                "additional": f(fin.get("additional")), "raw": data}

    def funds_detail(self) -> dict:
        eq = (self._data("GET", "/user/margins") or {}).get("equity", {})
        avail, used = eq.get("available", {}), eq.get("utilised", {})
        return {"cashAvailable": f(avail.get("live_balance", avail.get("cash"))), "collateralAvailable": f(avail.get("collateral")),
                "usedTotal": f(used.get("debits")), "usedCash": None, "net": f(eq.get("net"))}

    def place_order(self, o: dict) -> dict:
        form = {
            "tradingsymbol": o["symbol"], "exchange": o.get("exchange") or "NSE", "transaction_type": o["side"], "quantity": o["qty"],
            "product": o["product"], "validity": "DAY", "tag": (o.get("tag") or o["client_order_id"])[:20],
        }
        if o["order_type"] == "SL" and not o.get("limit_price"):
            form["order_type"] = "SL-M"
        else:
            form["order_type"] = TYPE[o["order_type"]]
        if o.get("limit_price") and o["order_type"] != "MARKET":
            form["price"] = o["limit_price"]
        if o["order_type"] == "SL":
            form["trigger_price"] = o["trigger_price"]
        data = self._data("POST", "/orders/regular", data=form)
        return {"brokerOrderId": (data or {}).get("order_id", ""), "status": "SUBMITTED", "raw": data}

    def cancel_order(self, broker_order_id: str) -> dict:
        self._data("DELETE", f"/orders/regular/{broker_order_id}")
        return {"status": "CANCEL_REQUESTED"}

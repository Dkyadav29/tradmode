"""Alpaca (US stocks). Free account; free paper-trading environment.

Docs: https://docs.alpaca.markets/reference — auth with APCA-API-KEY-ID / APCA-API-SECRET-KEY.
"""

from .base import BrokerAdapter, BrokerError, BrokerInfo, CredentialField, f

PAPER = "https://paper-api.alpaca.markets"
LIVE = "https://api.alpaca.markets"
TYPE = {"MARKET": "market", "LIMIT": "limit", "SL": "stop"}


class AlpacaAdapter(BrokerAdapter):
    info = BrokerInfo(
        id="alpaca",
        name="Alpaca",
        market="US",
        auth="keys",
        has_paper=True,
        docs_url="https://docs.alpaca.markets/docs/getting-started",
        pricing="Free account and API; commission-free US stocks. Paper trading is free.",
        fields=[
            CredentialField("key_id", "API key ID", help="Alpaca dashboard → API keys"),
            CredentialField("secret_key", "API secret key", secret=True),
        ],
        setup_steps=[
            "Create a free account at alpaca.markets.",
            "Open the dashboard, choose Paper or Live trading, and generate an API key.",
            "Paste the key ID and secret here and choose the same environment.",
        ],
    )

    @property
    def base(self) -> str:
        return PAPER if self.environment == "paper" else LIVE

    def _h(self) -> dict:
        return {"APCA-API-KEY-ID": self.creds.get("key_id", ""), "APCA-API-SECRET-KEY": self.creds.get("secret_key", "")}

    def _get(self, path: str, **params):
        return self._req("GET", self.base + path, headers=self._h(), params=params or None)

    def profile(self) -> dict:
        a = self._get("/v2/account")
        if a.get("status") not in (None, "ACTIVE"):
            raise BrokerError(f"Alpaca account status is {a.get('status')}")
        return {"accountId": a.get("account_number", ""), "name": f"Alpaca {'paper' if self.environment == 'paper' else 'live'} account"}

    def funds(self) -> dict:
        a = self._get("/v2/account")
        return {"currency": a.get("currency", "USD"), "cash": f(a.get("cash")), "available": f(a.get("buying_power")), "equity": f(a.get("equity"))}

    def holdings(self) -> list[dict]:
        return [
            {"symbol": p["symbol"], "qty": f(p.get("qty")), "avgPrice": f(p.get("avg_entry_price")), "ltp": f(p.get("current_price")), "pnl": f(p.get("unrealized_pl"))}
            for p in self._get("/v2/positions")
        ]

    def positions(self) -> list[dict]:
        return [{**h, "product": "CNC"} for h in self.holdings()]

    def orders(self) -> list[dict]:
        out = []
        for o in self._get("/v2/orders", status="all", limit=50, direction="desc"):
            out.append({
                "id": o["id"], "symbol": o.get("symbol"), "side": str(o.get("side", "")).upper(), "type": str(o.get("type", "")).upper(),
                "qty": f(o.get("qty")), "filledQty": f(o.get("filled_qty")), "price": f(o.get("filled_avg_price") or o.get("limit_price") or o.get("stop_price"), None),
                "status": str(o.get("status", "")).upper(), "time": o.get("submitted_at"),
            })
        return out

    def place_order(self, o: dict) -> dict:
        body = {
            "symbol": o["symbol"], "qty": str(o["qty"]), "side": o["side"].lower(), "type": TYPE[o["order_type"]],
            "time_in_force": "day", "client_order_id": o["client_order_id"][:48],
        }
        if o["order_type"] == "LIMIT":
            body["limit_price"] = str(o["limit_price"])
        if o["order_type"] == "SL":
            body["stop_price"] = str(o["trigger_price"])
            if o.get("limit_price"):
                body["type"] = "stop_limit"
                body["limit_price"] = str(o["limit_price"])
        r = self._req("POST", self.base + "/v2/orders", headers=self._h(), json=body)
        return {"brokerOrderId": r.get("id", ""), "status": str(r.get("status", "SUBMITTED")).upper(), "raw": r}

    def cancel_order(self, broker_order_id: str) -> dict:
        self._req("DELETE", f"{self.base}/v2/orders/{broker_order_id}", headers=self._h())
        return {"status": "CANCEL_REQUESTED"}

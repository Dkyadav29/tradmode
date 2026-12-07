"""Dhan HQ API v2 (Indian stocks).

Docs: https://dhanhq.co/docs/v2/ — the user generates an access token in Dhan web
(Profile → DhanHQ Trading APIs). Orders need Dhan's securityId, resolved from Dhan's
public scrip master.
"""

import csv
import io
import threading
import time

import requests

from .base import BrokerAdapter, BrokerError, BrokerInfo, CredentialField, f

API = "https://api.dhan.co/v2"
SCRIP_MASTER = "https://images.dhan.co/api-data/api-scrip-master.csv"
PRODUCT = {"CNC": "CNC", "MIS": "INTRADAY"}
TYPE = {"MARKET": "MARKET", "LIMIT": "LIMIT", "SL": "STOP_LOSS"}

_ids: dict[str, str] = {}
_ids_at = 0.0
_lock = threading.Lock()


def security_id(symbol: str) -> str:
    global _ids_at
    with _lock:
        if not _ids or time.time() - _ids_at > 86400:
            r = requests.get(SCRIP_MASTER, timeout=60)
            r.raise_for_status()
            _ids.clear()
            for row in csv.DictReader(io.StringIO(r.text)):
                if row.get("SEM_EXM_EXCH_ID") == "NSE" and row.get("SEM_SEGMENT") == "E" and row.get("SEM_SERIES") == "EQ":
                    _ids[row.get("SEM_TRADING_SYMBOL", "")] = row.get("SEM_SMST_SECURITY_ID", "")
            _ids_at = time.time()
    sid = _ids.get(symbol)
    if not sid:
        raise BrokerError(f"Dhan has no NSE equity security for {symbol}")
    return sid


class DhanAdapter(BrokerAdapter):
    info = BrokerInfo(
        id="dhan",
        name="Dhan",
        market="IN",
        auth="keys",
        docs_url="https://dhanhq.co/docs/v2/",
        pricing="Dhan trading APIs are free for Dhan customers.",
        fields=[
            CredentialField("client_id", "Dhan client ID"),
            CredentialField("access_token", "Access token", secret=True, help="Dhan web → Profile → Access DhanHQ APIs → generate token"),
        ],
        setup_steps=[
            "Log in to web.dhan.co → Profile → “Access DhanHQ APIs”.",
            "Generate an access token (it has an expiry date).",
            "Paste your client ID and the token here.",
        ],
    )

    def _h(self) -> dict:
        return {"access-token": self.creds.get("access_token", ""), "client-id": self.creds.get("client_id", ""), "Content-Type": "application/json", "Accept": "application/json"}

    def _get(self, path: str):
        return self._req("GET", API + path, headers=self._h())

    def profile(self) -> dict:
        p = self._get("/profile")
        return {"accountId": str(p.get("dhanClientId") or self.creds.get("client_id", "")), "name": "Dhan account"}

    def funds(self) -> dict:
        fl = self._get("/fundlimit")
        avail = fl.get("availabelBalance", fl.get("availableBalance"))  # Dhan's field name is spelt "availabel"
        return {"currency": "INR", "cash": f(avail), "available": f(fl.get("withdrawableBalance", avail)), "equity": f(fl.get("sodLimit", avail))}

    def holdings(self) -> list[dict]:
        rows = self._get("/holdings")
        return [
            {"symbol": h.get("tradingSymbol"), "qty": f(h.get("totalQty")), "avgPrice": f(h.get("avgCostPrice")), "ltp": f(h.get("lastTradedPrice"), None), "pnl": None}
            for h in (rows if isinstance(rows, list) else [])
        ]

    def positions(self) -> list[dict]:
        rows = self._get("/positions")
        return [
            {"symbol": p.get("tradingSymbol"), "product": "MIS" if p.get("productType") == "INTRADAY" else "CNC", "qty": f(p.get("netQty")), "avgPrice": f(p.get("buyAvg")), "ltp": None, "pnl": f(p.get("unrealizedProfit")) + f(p.get("realizedProfit"))}
            for p in (rows if isinstance(rows, list) else [])
        ]

    def orders(self) -> list[dict]:
        rows = self._get("/orders")
        return [
            {
                "id": o.get("orderId"), "symbol": o.get("tradingSymbol"), "side": o.get("transactionType"), "type": o.get("orderType"),
                "qty": f(o.get("quantity")), "filledQty": f(o.get("filledQty")), "price": f(o.get("averageTradedPrice") or o.get("price"), None),
                "status": o.get("orderStatus"), "time": o.get("createTime"), "tag": o.get("correlationId") or "",
            }
            for o in (rows if isinstance(rows, list) else [])
        ]

    def basket_margin(self, legs: list[dict]) -> dict:
        """POST /margincalculator per leg (Dhan prices one order at a time); totals are summed."""
        total = span = exposure = 0.0
        raws = []
        for lg in legs:
            sid = (lg.get("source_keys") or {}).get("dhan")
            if not sid:
                raise BrokerError(f"No Dhan securityId for {lg['symbol']}; load the F&O contract master with Dhan ids")
            body = {"dhanClientId": self.creds.get("client_id", ""), "exchangeSegment": "NSE_FNO", "transactionType": lg["side"], "quantity": int(lg["qty"]),
                    "productType": "MARGIN", "securityId": str(sid), "price": float(lg.get("price") or 0)}
            r = self._req("POST", API + "/margincalculator", headers=self._h(), json=body)
            total += f(r.get("totalMargin"))
            span += f(r.get("spanMargin"))
            exposure += f(r.get("exposureMargin"))
            raws.append(r)
        return {"total": total, "span": span, "exposure": exposure, "optionPremium": 0.0, "raw": raws}

    def funds_detail(self) -> dict:
        fl = self._get("/fundlimit")
        avail = f(fl.get("availabelBalance", fl.get("availableBalance")))
        return {"cashAvailable": avail, "collateralAvailable": f(fl.get("collateralAmount")), "usedTotal": f(fl.get("utilizedAmount")), "usedCash": None, "net": avail}

    def place_order(self, o: dict) -> dict:
        fno = o.get("exchange", "NSE") in ("NFO", "NSE_FNO")
        sid = (o.get("source_keys") or {}).get("dhan") if fno else None
        if fno and not sid:
            raise BrokerError(f"No Dhan securityId for {o['symbol']}; load the F&O contract master with Dhan ids")
        body = {
            "dhanClientId": self.creds.get("client_id", ""), "correlationId": (o.get("tag") or o["client_order_id"])[:25], "transactionType": o["side"],
            "exchangeSegment": "NSE_FNO" if fno else "NSE_EQ", "productType": "MARGIN" if fno else PRODUCT[o["product"]], "validity": "DAY", "securityId": sid or security_id(o["symbol"]),
            "quantity": o["qty"], "price": o.get("limit_price") or 0, "triggerPrice": o.get("trigger_price") or 0,
            "orderType": "STOP_LOSS_MARKET" if o["order_type"] == "SL" and not o.get("limit_price") else TYPE[o["order_type"]],
        }
        r = self._req("POST", API + "/orders", headers=self._h(), json=body)
        if not r.get("orderId"):
            raise BrokerError(self._error_text(r) or "Dhan did not accept the order")
        return {"brokerOrderId": str(r["orderId"]), "status": str(r.get("orderStatus", "SUBMITTED")).upper(), "raw": r}

    def cancel_order(self, broker_order_id: str) -> dict:
        self._req("DELETE", f"{API}/orders/{broker_order_id}", headers=self._h())
        return {"status": "CANCEL_REQUESTED"}

"""Broker adapter interface. Every broker returns the same normalised shapes so the
rest of the app (and the UI) never deals with broker-specific formats."""

from __future__ import annotations

from dataclasses import dataclass, field

import requests


class BrokerError(Exception):
    """A broker rejected the call or could not be reached. Message is safe to show the user."""


class SessionExpired(BrokerError):
    pass


@dataclass
class CredentialField:
    key: str
    label: str
    secret: bool = False
    help: str = ""
    required: bool = True
    kind: str = "text"  # text | password | bool


@dataclass
class BrokerInfo:
    id: str
    name: str
    market: str  # IN | US
    auth: str  # oauth | keys
    fields: list[CredentialField]
    docs_url: str
    pricing: str
    setup_steps: list[str] = field(default_factory=list)
    has_paper: bool = False


class BrokerAdapter:
    info: BrokerInfo
    timeout = 20

    def __init__(self, creds: dict, environment: str = "live"):
        self.creds = creds
        self.environment = environment
        self.http = requests.Session()

    # ---- helpers ---------------------------------------------------------------
    def _req(self, method: str, url: str, **kw) -> dict | list:
        try:
            r = self.http.request(method, url, timeout=self.timeout, **kw)
        except requests.RequestException as e:
            raise BrokerError(f"{self.info.name} could not be reached: {type(e).__name__}") from e
        try:
            body = r.json()
        except ValueError:
            body = {"raw": r.text[:300]}
        if r.status_code in (401, 403):
            raise SessionExpired(self._error_text(body) or f"{self.info.name} rejected the credentials (HTTP {r.status_code}). Reconnect the account.")
        if r.status_code >= 400:
            raise BrokerError(self._error_text(body) or f"{self.info.name} returned HTTP {r.status_code}")
        return body

    @staticmethod
    def _error_text(body) -> str:
        if isinstance(body, dict):
            for k in ("message", "errorMessage", "error", "errors", "remarks"):
                v = body.get(k)
                if isinstance(v, str) and v:
                    return v[:300]
                if isinstance(v, list) and v:
                    first = v[0]
                    return str(first.get("message") if isinstance(first, dict) else first)[:300]
        return ""

    # ---- auth --------------------------------------------------------------------
    def login_url(self, state: str, redirect_uri: str) -> str:
        raise BrokerError(f"{self.info.name} does not use a browser login")

    def complete_login(self, params: dict, redirect_uri: str) -> dict:
        """Exchange the OAuth callback parameters for a session; returns credential updates."""
        raise BrokerError(f"{self.info.name} does not use a browser login")

    # ---- account -----------------------------------------------------------------
    def profile(self) -> dict:
        """{"accountId": str, "name": str} — also verifies the credentials."""
        raise NotImplementedError

    def funds(self) -> dict:
        """{"currency", "cash", "available", "equity"}"""
        raise NotImplementedError

    def holdings(self) -> list[dict]:
        """[{"symbol", "qty", "avgPrice", "ltp", "pnl"}]"""
        raise NotImplementedError

    def positions(self) -> list[dict]:
        """[{"symbol", "product", "qty", "avgPrice", "ltp", "pnl"}]"""
        raise NotImplementedError

    def orders(self) -> list[dict]:
        """[{"id", "symbol", "side", "type", "qty", "filledQty", "price", "status", "time", "tag"?}]"""
        raise NotImplementedError

    def place_order(self, o: dict) -> dict:
        """o: {symbol, side, order_type, product, qty, limit_price, trigger_price, client_order_id, exchange?, tag?}
        returns {"brokerOrderId", "status", "raw"}"""
        raise NotImplementedError

    def cancel_order(self, broker_order_id: str) -> dict:
        raise NotImplementedError

    # ---- F&O / live-algo support (apps.fno) ----------------------------------------
    PENDING_STATUSES = {"OPEN", "PENDING", "TRIGGER PENDING", "TRIGGER_PENDING", "AMO REQ RECEIVED", "PUT ORDER REQ RECEIVED", "MODIFY PENDING", "OPEN PENDING", "VALIDATION PENDING", "TRANSIT", "ACCEPTED", "NEW", "PARTIALLY_FILLED", "PARTIALLY FILLED"}

    def pending_orders(self, tag: str | None = None) -> list[dict]:
        """Open (cancellable) orders, optionally only those carrying `tag` (the Algo ID tag)."""
        out = []
        for o in self.orders():
            if str(o.get("status", "")).upper() not in self.PENDING_STATUSES:
                continue
            if tag and (o.get("tag") or "") != tag:
                continue
            out.append(o)
        return out

    def basket_margin(self, legs: list[dict]) -> dict:
        """Margin the broker would block for the basket, from its own margin calculator.
        legs: [{symbol, exchange, side, qty, price, instrument_type, source_keys}]
        returns {"total", "span", "exposure", "optionPremium", "raw"}"""
        raise BrokerError(f"{self.info.name} adapter has no basket-margin support")

    def funds_detail(self) -> dict:
        """{"cashAvailable", "collateralAvailable", "usedTotal", "usedCash" (None when the broker does not split it), "net"}"""
        fu = self.funds()
        cash, avail, equity = f(fu.get("cash")), f(fu.get("available")), f(fu.get("equity"))
        return {"cashAvailable": cash, "collateralAvailable": max(0.0, avail - cash), "usedTotal": max(0.0, equity - avail), "usedCash": None, "net": avail}


def f(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default

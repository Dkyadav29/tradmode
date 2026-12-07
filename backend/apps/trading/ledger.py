"""Paper-trading ledger — a port of src/lib/portfolio.ts (weighted-average cost).

Functions take orders in the API's camelCase shape (the same objects the
frontend receives), so the server and the browser derive identical positions.
Buy-side charges are tracked per position and released proportionally on each
partial exit, so realised P&L is always net of charges.
"""

from __future__ import annotations


def _executed(orders: list[dict]) -> list[dict]:
    ex = [o for o in orders if o["status"] == "EXECUTED" and o.get("price") is not None]
    # Same ordering as the TS comparator: by session date, then executedAt string.
    return sorted(ex, key=lambda o: (o["sessionDate"], o.get("executedAt") or ""))


def derive_portfolio(orders: list[dict], initial_cash: float) -> dict:
    cash = initial_cash
    pos: dict[str, dict] = {}
    order_keys: list[str] = []
    closed: list[dict] = []
    total_charges = 0

    for o in _executed(orders):
        price = o["price"]
        key = f"{o['symbol']}|{o['product']}"
        total_charges += o["charges"]["total"]
        p = pos.get(key)
        if o["side"] == "BUY":
            cash -= o["qty"] * price + o["charges"]["total"]
            if not p or p["qty"] == 0:
                if not p:
                    p = {"key": key, "symbol": o["symbol"], "product": o["product"], "qty": 0, "avgPrice": 0, "openBuyCharges": 0,
                         "realizedGross": 0, "realizedNet": 0, "chargesPaid": 0, "orderIds": [], "openedOn": o["sessionDate"]}
                    order_keys.append(key)
                p["openedOn"] = o["sessionDate"]
                pos[key] = p
            p["avgPrice"] = (p["qty"] * p["avgPrice"] + o["qty"] * price) / (p["qty"] + o["qty"])
            p["qty"] += o["qty"]
            p["openBuyCharges"] += o["charges"]["total"]
            p["chargesPaid"] += o["charges"]["total"]
            p["orderIds"].append(o["id"])
        else:
            cash += o["qty"] * price - o["charges"]["total"]
            if not p or p["qty"] <= 0:
                continue  # rejected upstream; defensive (matches TS)
            q = min(o["qty"], p["qty"])
            released = p["openBuyCharges"] * (q / p["qty"])
            gross = (price - p["avgPrice"]) * q
            net = gross - o["charges"]["total"] - released
            closed.append({
                "orderId": o["id"], "symbol": o["symbol"], "product": o["product"], "qty": q, "avgCost": p["avgPrice"],
                "exitPrice": price, "entryDate": p["openedOn"], "exitDate": o["sessionDate"], "gross": gross,
                "charges": o["charges"]["total"] + released, "net": net,
            })
            p["openBuyCharges"] -= released
            p["qty"] -= q
            p["realizedGross"] += gross
            p["realizedNet"] += net
            p["chargesPaid"] += o["charges"]["total"]
            p["orderIds"].append(o["id"])
            if p["qty"] == 0:
                p["openBuyCharges"] = 0

    positions = [pos[k] for k in order_keys]
    realized_gross = 0
    realized_net = 0
    for p in positions:
        realized_gross += p["realizedGross"]
        realized_net += p["realizedNet"]
    return {
        "cash": cash,
        "positions": positions,
        "closed": list(reversed(closed)),
        "realizedGross": realized_gross,
        "realizedNet": realized_net,
        "totalCharges": total_charges,
    }


def held_qty(state: dict, symbol: str, product: str) -> int:
    for p in state["positions"]:
        if p["symbol"] == symbol and p["product"] == product:
            return p["qty"]
    return 0


def holding_views(state: dict, quotes: dict[str, dict], sectors: dict[str, str]) -> list[dict]:
    out = []
    for p in state["positions"]:
        if p["qty"] <= 0:
            continue
        q = quotes.get(p["symbol"]) or {}
        ltp = q.get("last", p["avgPrice"])
        market_value = p["qty"] * ltp
        invested = p["qty"] * p["avgPrice"]
        unrealized = market_value - invested
        out.append({
            **p,
            "ltp": ltp,
            "marketValue": market_value,
            "invested": invested,
            "unrealized": unrealized,
            "unrealizedNet": unrealized - p["openBuyCharges"],
            "unrealizedPct": unrealized / invested if invested else 0,
            "dayChange": p["qty"] * q.get("change", 0),
            "sector": sectors.get(p["symbol"], "—"),
        })
    return sorted(out, key=lambda h: -h["marketValue"])


def equity_history(orders: list[dict], initial_cash: float, days: list[str], daily: dict[str, list]) -> list[dict]:
    """Daily marked portfolio value from the ledger and aligned daily closes ([o,h,l,c,v] rows)."""
    ex = _executed(orders)
    if not days:
        return []
    if not ex:
        return [{"date": days[-1], "value": initial_cash, "cash": initial_cash, "invested": 0}]
    index = {d: i for i, d in enumerate(days)}
    start = max(0, index.get(ex[0]["sessionDate"], -1) - 5)
    qty: dict[str, int] = {}
    cash = initial_cash
    k = 0
    out = []
    for i in range(start, len(days)):
        d = days[i]
        while k < len(ex) and ex[k]["sessionDate"] <= d:
            o = ex[k]
            k += 1
            sign = 1 if o["side"] == "BUY" else -1
            qty[o["symbol"]] = qty.get(o["symbol"], 0) + sign * o["qty"]
            cash += -sign * o["qty"] * o["price"] - o["charges"]["total"]
        invested = 0
        for s, q in qty.items():
            if q and s in daily:
                invested += q * daily[s][i][3]
        out.append({"date": d, "value": cash + invested, "cash": cash, "invested": invested})
    return out

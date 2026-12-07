from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.audit import audit
from apps.core.exceptions import DomainError
from apps.marketdata.services import build_dataset, quote_from_dataset, source_info
from apps.marketdata.views import get_market

from . import engine
from .charges import compute_charges, effective_charge_config, r2
from .ledger import derive_portfolio, equity_history, holding_views
from .models import Order
from .serializers import ChargeEstimateSerializer, JournalPatchSerializer, OrderInputSerializer


class OrdersView(APIView):
    def get_throttles(self):
        self.throttle_scope = "orders" if self.request.method == "POST" else None
        return super().get_throttles()

    def get(self, request):
        market = request.query_params.get("market")
        orders = engine.ledger_orders(request.user, market=get_market(request) if market else None)
        st = request.query_params.get("status")
        if st:
            orders = orders.filter(status=st.upper())
        return Response([engine.serialize_order(o) for o in orders])

    def post(self, request):
        ser = OrderInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        order, created = engine.place_order(request.user, ser.validated_data)
        payload = engine.serialize_order(order)
        if created:
            audit("order.place", request=request, target=order.id, data={"symbol": order.symbol, "side": order.side, "qty": order.qty, "status": order.status})
        if order.status == Order.Status.REJECTED:
            return Response({"error": order.reject_reason, "code": "rejected", "order": payload}, status=422)
        return Response({"order": payload, "replayed": not created}, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class OrderDetailView(APIView):
    def get(self, request, order_id):
        o = Order.objects.filter(user=request.user, pk=order_id).first()
        if o is None:
            raise NotFound("Order not found.")
        return Response({**engine.serialize_order(o), "events": [{"ts": e.ts.isoformat(), "type": e.type, "data": e.data} for e in o.events.all()]})

    def delete(self, request, order_id):
        try:
            o = engine.cancel_order(request.user, order_id)
        except DomainError as e:
            if e.code == "not_found":
                raise NotFound(e.message)
            raise
        audit("order.cancel", request=request, target=o.id)
        return Response({"order": engine.serialize_order(o)})


class PortfolioView(APIView):
    def get(self, request):
        market = get_market(request)
        acct = request.user.account
        starting = acct.cash_for(market)
        orders = [engine.serialize_order(o) for o in engine.ledger_orders(request.user, acct.ledger_epoch, market)]
        state = derive_portfolio(orders, starting)
        ds = build_dataset(market)
        src = source_info(market)
        symbols = {p["symbol"] for p in state["positions"]}
        quotes = {s: q for s in symbols if (q := quote_from_dataset(ds, s, src))}
        sectors = {m["symbol"]: m.get("sector", "—") for m in ds["instruments"]}
        holdings = holding_views(state, quotes, sectors)
        market_value = sum(h["marketValue"] for h in holdings)
        invested = sum(h["invested"] for h in holdings)
        unrealized = sum(h["unrealized"] for h in holdings)
        day_change = sum(h["dayChange"] for h in holdings)
        equity = state["cash"] + market_value
        return Response({
            **state,
            "initialCash": starting,
            "holdings": holdings,
            "marketValue": market_value,
            "invested": invested,
            "unrealized": unrealized,
            "dayChange": day_change,
            "equity": equity,
            "totalReturn": equity / starting - 1 if starting else 0,
            "market": market,
            "currency": ds.get("currency", "INR"),
            "source": src,
        })


class PortfolioHistoryView(APIView):
    def get(self, request):
        market = get_market(request)
        acct = request.user.account
        orders = [engine.serialize_order(o) for o in engine.ledger_orders(request.user, acct.ledger_epoch, market)]
        ds = build_dataset(market)
        return Response(equity_history(orders, acct.cash_for(market), ds["days"], ds["daily"]))


class ChargesEstimateView(APIView):
    def post(self, request):
        data = request.data if "legs" in request.data else {"legs": [request.data]}
        ser = ChargeEstimateSerializer(data=data)
        ser.is_valid(raise_exception=True)
        cfg, src = effective_charge_config(request.user.account, get_market(request))
        legs = [compute_charges(cfg, l["side"], l["product"], l["qty"], l["price"], l.get("exchange")) for l in ser.validated_data["legs"]]
        total = 0
        for l in legs:
            total = total + l["total"]
        return Response({"legs": legs, "total": r2(total), "profile": src})


class JournalListView(APIView):
    def get(self, request):
        market = request.query_params.get("market")
        orders = engine.ledger_orders(request.user, market=get_market(request) if market else None).filter(status=Order.Status.EXECUTED).order_by("-session_date", "-executed_at")
        return Response([engine.serialize_order(o) for o in orders])


class JournalDetailView(APIView):
    def _get(self, request, order_id) -> Order:
        o = Order.objects.filter(user=request.user, pk=order_id).first()
        if o is None:
            raise NotFound("Journal entry not found.")
        return o

    def get(self, request, order_id):
        return Response(engine.serialize_order(self._get(request, order_id)))

    def patch(self, request, order_id):
        o = self._get(request, order_id)
        ser = JournalPatchSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        changed = {}
        for k in ("rationale", "lessons"):
            if k in ser.validated_data:
                v = (ser.validated_data[k] or "").strip()
                if getattr(o, k) != v:
                    setattr(o, k, v)
                    changed[k] = v
        if changed:
            o.save(update_fields=[*changed.keys(), "updated_at"])
            o.log("JOURNAL_UPDATED", changed)
        return Response(engine.serialize_order(o))

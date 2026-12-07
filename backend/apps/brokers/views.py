"""Broker connections: link a user's own trading account, sync it, and (only when the
user explicitly enables it, with limits) send real orders to it."""

from __future__ import annotations

import logging
from decimal import Decimal
from urllib.parse import urlencode

from django.conf import settings
from django.core import signing
from django.db import IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.audit import audit
from apps.core.exceptions import DomainError
from apps.marketdata.models import Instrument
from apps.marketdata.services import latest_price

from .adapters import ADAPTERS, BrokerError, SessionExpired, adapter_for
from .models import BrokerConnection, LiveOrder

log = logging.getLogger(__name__)
STATE_SALT = "broker-oauth"
ACK_PHRASE = "PLACE REAL ORDERS"


def redirect_uri(broker: str) -> str:
    return f"{settings.PUBLIC_BASE_URL.rstrip('/')}/api/v1/brokers/callback/{broker}"


def catalog_entry(cls) -> dict:
    i = cls.info
    return {
        "id": i.id, "name": i.name, "market": i.market, "auth": i.auth, "docsUrl": i.docs_url, "pricing": i.pricing,
        "hasPaper": i.has_paper, "setupSteps": i.setup_steps,
        "fields": [{"key": fl.key, "label": fl.label, "secret": fl.secret, "help": fl.help, "required": fl.required} for fl in i.fields],
        "redirectUri": redirect_uri(i.id) if i.auth == "oauth" else None,
    }


def serialize(c: BrokerConnection) -> dict:
    info = ADAPTERS[c.broker].info
    creds = c.creds
    return {
        "id": c.id, "broker": c.broker, "brokerName": info.name, "market": c.market, "auth": info.auth, "status": c.status,
        "environment": c.environment, "accountId": c.account_id, "accountName": c.account_name,
        "liveTrading": c.live_trading, "maxOrderValue": float(c.max_order_value), "maxOrdersPerDay": c.max_orders_per_day,
        "liveOrdersToday": c.live_orders_today(), "liveEnabledAt": c.live_enabled_at.isoformat() if c.live_enabled_at else None,
        "connectedAt": c.connected_at.isoformat() if c.connected_at else None, "lastSyncAt": c.last_sync_at.isoformat() if c.last_sync_at else None,
        "lastError": c.last_error, "snapshot": c.snapshot,
        # Which credential fields are saved (never their values)
        "savedFields": sorted(k for k in creds if k in {fl.key for fl in info.fields}),
        "liveOrders": [
            {"id": o.id, "brokerOrderId": o.broker_order_id, "symbol": o.symbol, "side": o.side, "orderType": o.order_type, "product": o.product,
             "qty": o.qty, "status": o.status, "message": o.message, "createdAt": o.created_at.isoformat()}
            for o in c.live_orders.all()[:20]
        ],
    }


def get_conn(request, pk) -> BrokerConnection:
    c = BrokerConnection.objects.filter(user=request.user, pk=pk).first()
    if c is None:
        raise NotFound("Broker connection not found.")
    return c


def sync_connection(c: BrokerConnection) -> BrokerConnection:
    a = adapter_for(c)
    try:
        snap = {"funds": a.funds(), "holdings": a.holdings(), "positions": a.positions(), "orders": a.orders()[:50]}
        c.snapshot = snap
        c.status = BrokerConnection.Status.CONNECTED
        c.last_error = ""
        c.last_sync_at = timezone.now()
    except SessionExpired as e:
        c.status = BrokerConnection.Status.EXPIRED
        c.last_error = str(e)[:500]
    except BrokerError as e:
        c.last_error = str(e)[:500]
    c.save()
    return c


class CatalogView(APIView):
    def get(self, request):
        return Response({"brokers": [catalog_entry(cls) for cls in ADAPTERS.values()], "ackPhrase": ACK_PHRASE})


class ConnectSerializer(serializers.Serializer):
    broker = serializers.ChoiceField(choices=list(ADAPTERS))
    credentials = serializers.DictField(child=serializers.CharField(allow_blank=True, max_length=500))
    environment = serializers.ChoiceField(choices=["live", "paper"], default="live")


class ConnectionsView(APIView):
    def get(self, request):
        return Response([serialize(c) for c in BrokerConnection.objects.filter(user=request.user)])

    def post(self, request):
        ser = ConnectSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        broker = ser.validated_data["broker"]
        info = ADAPTERS[broker].info
        env = ser.validated_data["environment"] if info.has_paper else "live"
        sent = {k: v.strip() for k, v in ser.validated_data["credentials"].items() if v.strip()}
        conn, _ = BrokerConnection.objects.get_or_create(user=request.user, broker=broker, defaults={"market": info.market})
        merged = {**conn.creds, **{fl.key: sent[fl.key] for fl in info.fields if fl.key in sent}}
        missing = [fl.label for fl in info.fields if fl.required and not merged.get(fl.key)]
        if missing:
            raise ValidationError({"credentials": [f"Missing: {', '.join(missing)}"]})
        if env != conn.environment:  # switching paper/live always turns live orders off
            conn.live_trading = False
        conn.environment = env
        conn.market = info.market
        conn.set_creds(merged)
        if info.auth == "oauth":
            conn.status = BrokerConnection.Status.PENDING
            conn.save()
            audit("broker.keys_saved", request=request, target=broker)
            return Response({**serialize(conn), "loginUrl": self._login_url(conn)}, status=status.HTTP_201_CREATED)
        try:
            prof = adapter_for(conn).profile()
        except BrokerError as e:
            conn.status = BrokerConnection.Status.ERROR
            conn.last_error = str(e)[:500]
            conn.save()
            raise DomainError(f"{info.name} did not accept these credentials: {e}", "broker_auth_failed")
        conn.account_id, conn.account_name = prof.get("accountId", ""), prof.get("name", "")
        conn.status = BrokerConnection.Status.CONNECTED
        conn.connected_at = timezone.now()
        conn.last_error = ""
        conn.save()
        audit("broker.connect", request=request, target=broker, data={"environment": env, "account": conn.account_id})
        sync_connection(conn)
        return Response(serialize(conn), status=status.HTTP_201_CREATED)

    @staticmethod
    def _login_url(conn: BrokerConnection) -> str:
        state = signing.dumps({"c": conn.pk, "u": conn.user_id}, salt=STATE_SALT)
        return adapter_for(conn).login_url(state, redirect_uri(conn.broker))


class ConnectionDetailView(APIView):
    def get(self, request, pk):
        return Response(serialize(get_conn(request, pk)))

    def delete(self, request, pk):
        c = get_conn(request, pk)
        audit("broker.disconnect", request=request, target=c.broker)
        c.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class LoginUrlView(APIView):
    def get(self, request, pk):
        c = get_conn(request, pk)
        if ADAPTERS[c.broker].info.auth != "oauth":
            raise ValidationError({"broker": ["This broker connects with API keys, not a browser login."]})
        return Response({"url": ConnectionsView._login_url(c)})


class CallbackView(APIView):
    """The broker redirects the user's browser here after login."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, broker):
        front = settings.FRONTEND_URL.rstrip("/") + "/brokers"
        params = {k: v for k, v in request.query_params.items()}
        try:
            data = signing.loads(params.get("state", ""), salt=STATE_SALT, max_age=900)
            c = BrokerConnection.objects.get(pk=data["c"], user_id=data["u"], broker=broker)
        except (signing.BadSignature, BrokerConnection.DoesNotExist, KeyError):
            return HttpResponseRedirect(f"{front}?{urlencode({'error': 'Login link expired or invalid. Start the connection again.'})}")
        try:
            a = adapter_for(c)
            c.update_creds(**a.complete_login(params, redirect_uri(broker)))
            prof = adapter_for(c).profile()
            c.account_id, c.account_name = prof.get("accountId", ""), prof.get("name", "")
            c.status = BrokerConnection.Status.CONNECTED
            c.connected_at = timezone.now()
            c.last_error = ""
            c.save()
            audit("broker.connect", user=c.user, request=request, target=broker, data={"account": c.account_id})
            sync_connection(c)
            return HttpResponseRedirect(f"{front}?{urlencode({'connected': broker})}")
        except BrokerError as e:
            c.status = BrokerConnection.Status.ERROR
            c.last_error = str(e)[:500]
            c.save()
            return HttpResponseRedirect(f"{front}?{urlencode({'error': str(e)[:200]})}")


class SyncView(APIView):
    def post(self, request, pk):
        c = get_conn(request, pk)
        if c.status == BrokerConnection.Status.PENDING:
            raise DomainError("Finish the broker login first.", "not_connected")
        return Response(serialize(sync_connection(c)))


class LiveSettingsSerializer(serializers.Serializer):
    enabled = serializers.BooleanField()
    password = serializers.CharField(required=False, allow_blank=True, trim_whitespace=False)
    acknowledgement = serializers.CharField(required=False, allow_blank=True)
    maxOrderValue = serializers.DecimalField(max_digits=16, decimal_places=2, min_value=Decimal("1"), required=False)
    maxOrdersPerDay = serializers.IntegerField(min_value=1, max_value=200, required=False)


class LiveSettingsView(APIView):
    """Turn real-order placement on (needs password + typed acknowledgement + limits) or off (kill switch, instant)."""

    throttle_scope = "auth"

    def post(self, request, pk):
        c = get_conn(request, pk)
        ser = LiveSettingsSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        v = ser.validated_data
        if not v["enabled"]:
            c.live_trading = False
            c.save(update_fields=["live_trading"])
            audit("broker.live_off", request=request, target=c.broker)
            return Response(serialize(c))
        if c.status != BrokerConnection.Status.CONNECTED:
            raise DomainError("Connect and sync the account before enabling live orders.", "not_connected")
        if not request.user.check_password(v.get("password", "")):
            raise ValidationError({"password": ["Password is incorrect."]})
        if v.get("acknowledgement", "").strip().upper() != ACK_PHRASE:
            raise ValidationError({"acknowledgement": [f"Type “{ACK_PHRASE}” to confirm."]})
        if not v.get("maxOrderValue"):
            raise ValidationError({"maxOrderValue": ["Set a maximum value per order."]})
        c.live_trading = True
        c.max_order_value = v["maxOrderValue"]
        c.max_orders_per_day = v.get("maxOrdersPerDay", c.max_orders_per_day)
        c.live_enabled_at = timezone.now()
        c.save()
        audit("broker.live_on", request=request, target=c.broker, data={"maxOrderValue": str(c.max_order_value), "maxOrdersPerDay": c.max_orders_per_day, "environment": c.environment})
        return Response(serialize(c))


class LiveOrderSerializer(serializers.Serializer):
    clientOrderId = serializers.RegexField(r"^[A-Za-z0-9_\-]{8,64}$")
    symbol = serializers.CharField(max_length=32)
    side = serializers.ChoiceField(choices=["BUY", "SELL"])
    orderType = serializers.ChoiceField(choices=["MARKET", "LIMIT", "SL"])
    product = serializers.ChoiceField(choices=["CNC", "MIS"], default="CNC")
    qty = serializers.IntegerField(min_value=1, max_value=1_000_000)
    limitPrice = serializers.FloatField(required=False, allow_null=True, min_value=0.01)
    triggerPrice = serializers.FloatField(required=False, allow_null=True, min_value=0.01)
    confirm = serializers.BooleanField()

    def validate(self, a):
        if not a["confirm"]:
            raise serializers.ValidationError({"confirm": ["Every live order must be confirmed."]})
        if a["orderType"] == "LIMIT" and not a.get("limitPrice"):
            raise serializers.ValidationError({"limitPrice": ["Limit orders need a limit price."]})
        if a["orderType"] == "SL" and not a.get("triggerPrice"):
            raise serializers.ValidationError({"triggerPrice": ["Stop-loss orders need a trigger price."]})
        return a


class LiveOrdersView(APIView):
    throttle_scope = "orders"

    def post(self, request, pk):
        c = get_conn(request, pk)
        ser = LiveOrderSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        v = ser.validated_data
        existing = c.live_orders.filter(client_order_id=v["clientOrderId"]).first()
        if existing:
            return Response({"order": {"id": existing.id, "brokerOrderId": existing.broker_order_id, "status": existing.status, "message": existing.message}, "replayed": True})
        if not c.live_trading:
            raise PermissionDenied("Live orders are turned off for this broker. Enable them in Broker Accounts first.")
        if c.status != BrokerConnection.Status.CONNECTED:
            raise DomainError("The broker session is not active. Reconnect the account.", "not_connected")
        symbol = v["symbol"].upper()
        inst = Instrument.objects.filter(symbol=symbol, is_active=True, kind=Instrument.Kind.EQUITY).first()
        if inst is None or inst.market != c.market:
            raise DomainError(f"{symbol} is not a {c.market} stock in the TrdoMode universe; {ADAPTERS[c.broker].info.name} trades {c.market} stocks.", "wrong_market")
        if v["product"] == "MIS" and c.market != "IN":
            raise DomainError("Intraday (MIS) is only available for Indian brokers.", "mis_not_available")
        ref = v.get("limitPrice") or v.get("triggerPrice")
        if not ref:
            p = latest_price(inst)
            ref = p.price if p else None
        if not ref:
            raise DomainError("No reference price available to check the order value limit.", "no_price")
        value = ref * v["qty"]
        if value > float(c.max_order_value):
            raise DomainError(f"Order value {value:,.2f} is above your live limit of {float(c.max_order_value):,.2f}. Change the limit in Broker Accounts if intended.", "over_limit")
        if c.live_orders_today() >= c.max_orders_per_day:
            raise DomainError(f"Daily live-order limit reached ({c.max_orders_per_day}).", "daily_limit")
        payload = {
            "symbol": symbol, "side": v["side"], "order_type": v["orderType"], "product": v["product"], "qty": v["qty"],
            "limit_price": v.get("limitPrice"), "trigger_price": v.get("triggerPrice"), "client_order_id": v["clientOrderId"],
        }
        try:
            with transaction.atomic():
                lo = LiveOrder.objects.create(
                    connection=c, client_order_id=v["clientOrderId"], symbol=symbol, side=v["side"], order_type=v["orderType"], product=v["product"],
                    qty=v["qty"], limit_price=v.get("limitPrice"), trigger_price=v.get("triggerPrice"), reference_value=value, request=payload, status="SENDING",
                )
        except IntegrityError:
            raise DomainError("Duplicate order submission.", "duplicate")
        try:
            r = adapter_for(c).place_order(payload)
            lo.broker_order_id = str(r.get("brokerOrderId", ""))
            lo.status = r.get("status", "SUBMITTED")[:20]
            lo.response = r.get("raw") if isinstance(r.get("raw"), dict) else {"raw": r.get("raw")}
        except SessionExpired as e:
            lo.status, lo.message = "REJECTED", str(e)[:500]
            c.status = BrokerConnection.Status.EXPIRED
            c.save(update_fields=["status"])
        except BrokerError as e:
            lo.status, lo.message = "REJECTED", str(e)[:500]
        lo.save()
        audit("broker.live_order", request=request, target=c.broker, data={"symbol": symbol, "side": v["side"], "qty": v["qty"], "value": round(value, 2), "status": lo.status, "brokerOrderId": lo.broker_order_id})
        body = {"order": {"id": lo.id, "brokerOrderId": lo.broker_order_id, "status": lo.status, "message": lo.message}}
        if lo.status == "REJECTED":
            return Response({"error": f"{ADAPTERS[c.broker].info.name} rejected the order: {lo.message}", **body}, status=422)
        return Response(body, status=status.HTTP_201_CREATED)


class LiveOrderCancelView(APIView):
    def delete(self, request, pk, broker_order_id):
        c = get_conn(request, pk)
        try:
            r = adapter_for(c).cancel_order(broker_order_id)
        except BrokerError as e:
            raise DomainError(str(e), "broker_error")
        LiveOrder.objects.filter(connection=c, broker_order_id=broker_order_id).update(status="CANCEL_REQUESTED")
        audit("broker.live_cancel", request=request, target=c.broker, data={"brokerOrderId": broker_order_id})
        return Response(r)

from django.contrib.auth import password_validation
from django.db import transaction
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from apps.core.audit import audit
from apps.marketdata.views import get_market
from apps.trading.charges import config_serializer, default_charge_config, effective_charge_config
from apps.trading.models import Order

from .models import Account
from .serializers import EmailTokenSerializer, PreferencesSerializer, RegisterSerializer, RiskSerializer, user_payload


def tokens_for(user) -> dict:
    refresh = RefreshToken.for_user(user)
    return {"access": str(refresh.access_token), "refresh": str(refresh)}


class RegisterView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = "auth"

    def post(self, request):
        ser = RegisterSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        user = ser.save()
        audit("auth.register", user=user, request=request, target=user.email)
        return Response({**tokens_for(user), **user_payload(user)}, status=status.HTTP_201_CREATED)


class LoginView(TokenObtainPairView):
    serializer_class = EmailTokenSerializer
    throttle_scope = "auth"

    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        if response.status_code == 200:
            from .models import User

            user = User.objects.get(email=str(request.data.get("email", "")).strip().lower())
            Account.objects.get_or_create(user=user)
            audit("auth.login", user=user, request=request, target=user.email)
            response.data = {**response.data, **user_payload(user)}
        return response


class RefreshView(TokenRefreshView):
    # Every page load refreshes the access token, so this needs a looser limit than login.
    throttle_scope = "refresh"


class LogoutView(APIView):
    def post(self, request):
        token = request.data.get("refresh")
        if token:
            try:
                RefreshToken(token).blacklist()
            except TokenError:
                pass
        audit("auth.logout", request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    def get(self, request):
        Account.objects.get_or_create(user=request.user)
        return Response(user_payload(request.user))

    def patch(self, request):
        name = request.data.get("name")
        if name is not None:
            request.user.name = str(name).strip()[:120]
            request.user.save(update_fields=["name"])
        return Response(user_payload(request.user))

    def delete(self, request):
        """Account deletion (DPDP right to erasure). Requires the current password."""
        if not request.user.check_password(request.data.get("password", "")):
            raise ValidationError({"password": ["Password is incorrect."]})
        email = request.user.email
        audit("account.delete", request=request, target=email)
        request.user.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ChangePasswordView(APIView):
    throttle_scope = "auth"

    def post(self, request):
        user = request.user
        if not user.check_password(request.data.get("currentPassword", "")):
            raise ValidationError({"currentPassword": ["Current password is incorrect."]})
        new = request.data.get("newPassword", "")
        password_validation.validate_password(new, user)
        user.set_password(new)
        user.save(update_fields=["password"])
        audit("auth.password_change", request=request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class RiskSettingsView(APIView):
    def get(self, request):
        return Response(request.user.account.risk_thresholds)

    def put(self, request):
        ser = RiskSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        acct = request.user.account
        acct.risk = ser.validated_data
        acct.save(update_fields=["risk", "updated_at"])
        audit("settings.risk", request=request, data=ser.validated_data)
        return Response(acct.risk_thresholds)


class ChargeSettingsView(APIView):
    """Charge rates per market (?market=IN|US)."""

    @staticmethod
    def _field(market: str) -> str:
        return "charge_config_us" if market == "US" else "charge_config"

    def _payload(self, acct, market):
        cfg, source = effective_charge_config(acct, market)
        return Response({"market": market, "config": cfg, "source": source, "default": default_charge_config(market)})

    def get(self, request):
        return self._payload(request.user.account, get_market(request))

    def put(self, request):
        market = get_market(request)
        ser = config_serializer(market)(data=request.data)
        ser.is_valid(raise_exception=True)
        acct = request.user.account
        setattr(acct, self._field(market), {**ser.validated_data, **({"market": "US"} if market == "US" else {})})
        acct.save(update_fields=[self._field(market), "updated_at"])
        audit("settings.charges", request=request, data={"market": market, "profileName": ser.validated_data["profileName"]})
        return self._payload(acct, market)

    def delete(self, request):
        market = get_market(request)
        acct = request.user.account
        setattr(acct, self._field(market), None)
        acct.save(update_fields=[self._field(market), "updated_at"])
        audit("settings.charges_reset", request=request, data={"market": market})
        return self._payload(acct, market)


class PreferencesView(APIView):
    def get(self, request):
        return Response({"watchlist": request.user.account.watchlist})

    def put(self, request):
        ser = PreferencesSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        acct = request.user.account
        acct.watchlist = list(dict.fromkeys(s.upper() for s in ser.validated_data["watchlist"]))
        acct.save(update_fields=["watchlist", "updated_at"])
        return Response({"watchlist": acct.watchlist})


class ResetAccountView(APIView):
    """Start a fresh paper ledger. Earlier orders stay in the database for audit."""

    def post(self, request):
        with transaction.atomic():
            acct = Account.objects.select_for_update().get(user=request.user)
            open_orders = Order.objects.filter(user=request.user, epoch=acct.ledger_epoch, status=Order.Status.OPEN)
            for o in open_orders:
                o.transition(Order.Status.CANCELLED, "Account reset")
            acct.ledger_epoch += 1
            acct.save(update_fields=["ledger_epoch", "updated_at"])
        audit("account.reset", request=request, data={"epoch": acct.ledger_epoch})
        return Response(user_payload(request.user))

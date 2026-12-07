from django.contrib.auth import password_validation
from django.db import transaction
from django.utils import timezone
from django.conf import settings
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from .models import DEFAULT_WATCHLIST, Account, User


class RegisterSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    name = serializers.CharField(max_length=120, required=False, allow_blank=True)
    acceptPrivacy = serializers.BooleanField()

    def validate_email(self, value: str) -> str:
        value = value.strip().lower()
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return value

    def validate_acceptPrivacy(self, value: bool) -> bool:
        if not value:
            raise serializers.ValidationError("You must accept the privacy notice to create an account.")
        return value

    def validate(self, attrs):
        password_validation.validate_password(attrs["password"], User(email=attrs["email"], name=attrs.get("name", "")))
        return attrs

    @transaction.atomic
    def create(self, data):
        user = User.objects.create_user(email=data["email"], password=data["password"], name=data.get("name", "").strip())
        Account.objects.create(
            user=user,
            watchlist=list(DEFAULT_WATCHLIST),
            privacy_version=settings.PRIVACY_NOTICE_VERSION,
            privacy_accepted_at=timezone.now(),
        )
        return user


class EmailTokenSerializer(TokenObtainPairSerializer):
    def validate(self, attrs):
        attrs[self.username_field] = attrs.get(self.username_field, "").strip().lower()
        return super().validate(attrs)


def user_payload(user: User) -> dict:
    acct = user.account
    return {
        "user": {
            "id": user.pk,
            "email": user.email,
            "name": user.name,
            "initials": user.initials,
            "isAdmin": user.is_staff,
            "isSuperAdmin": user.is_superuser,
            "dateJoined": user.date_joined.isoformat(),
        },
        "account": {
            "mode": acct.mode,
            "startingCash": float(acct.starting_cash),
            "startingCashUsd": float(acct.starting_cash_usd),
            "ledgerEpoch": acct.ledger_epoch,
            "privacyVersion": acct.privacy_version,
            "privacyAcceptedAt": acct.privacy_accepted_at.isoformat() if acct.privacy_accepted_at else None,
        },
    }


class RiskSerializer(serializers.Serializer):
    maxPositionPct = serializers.FloatField(min_value=1, max_value=100)
    maxSectorPct = serializers.FloatField(min_value=1, max_value=100)
    maxRiskPerTradePct = serializers.FloatField(min_value=0.1, max_value=20)
    maxPortfolioDrawdownPct = serializers.FloatField(min_value=1, max_value=100)


class PreferencesSerializer(serializers.Serializer):
    watchlist = serializers.ListField(child=serializers.CharField(max_length=32), max_length=100)

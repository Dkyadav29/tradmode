from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models

DEFAULT_RISK = {"maxPositionPct": 25, "maxSectorPct": 40, "maxRiskPerTradePct": 2, "maxPortfolioDrawdownPct": 15}
DEFAULT_WATCHLIST = ["RELIANCE", "TCS", "INFY", "HDFCBANK", "ICICIBANK", "SBIN", "TMPV", "BHARTIARTL", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "TSLA"]


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra):
        if not email:
            raise ValueError("Email is required")
        email = self.normalize_email(email).lower()
        user = self.model(email=email, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra)

    def create_superuser(self, email, password=None, **extra):
        extra["is_staff"] = True
        extra["is_superuser"] = True
        return self._create_user(email, password, **extra)


class User(AbstractUser):
    """Login is by email. `is_staff` is the admin role."""

    username = None
    email = models.EmailField("email address", unique=True)
    name = models.CharField(max_length=120, blank=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: list[str] = []

    objects = UserManager()

    def __str__(self) -> str:
        return self.email

    @property
    def initials(self) -> str:
        src = self.name.strip() or self.email.split("@")[0]
        parts = [p for p in src.replace(".", " ").replace("_", " ").split() if p]
        return ("".join(p[0] for p in parts[:2]) or src[:2]).upper()


def default_starting_cash() -> Decimal:
    return Decimal(settings.PAPER_STARTING_CASH)


def default_starting_cash_usd() -> Decimal:
    return Decimal(settings.PAPER_STARTING_CASH_USD)


class Account(models.Model):
    """A user's trading account. Phase 1 supports paper mode only."""

    MODE_CHOICES = [("paper", "Paper")]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="account")
    mode = models.CharField(max_length=8, choices=MODE_CHOICES, default="paper")
    starting_cash = models.DecimalField(max_digits=16, decimal_places=2, default=default_starting_cash, help_text="Paper cash for Indian markets (₹)")
    starting_cash_usd = models.DecimalField(max_digits=16, decimal_places=2, default=default_starting_cash_usd, help_text="Paper cash for US markets ($)")
    # Incremented by "reset account": orders from earlier epochs are kept for audit but hidden.
    ledger_epoch = models.PositiveIntegerField(default=1)
    risk = models.JSONField(default=dict, blank=True)
    # Null = use the admin-managed default charge schedule.
    charge_config = models.JSONField(null=True, blank=True)
    charge_config_us = models.JSONField(null=True, blank=True)
    watchlist = models.JSONField(default=list, blank=True)
    privacy_version = models.CharField(max_length=20, blank=True)
    privacy_accepted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.user.email} ({self.mode})"

    def cash_for(self, market: str) -> float:
        return float(self.starting_cash_usd if market == "US" else self.starting_cash)

    @property
    def risk_thresholds(self) -> dict:
        return {**DEFAULT_RISK, **(self.risk or {})}

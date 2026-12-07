from django.conf import settings
from django.db import models
from django.utils import timezone

from .crypto import decrypt, encrypt


class BrokerConnection(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Waiting for broker login"
        CONNECTED = "CONNECTED", "Connected"
        EXPIRED = "EXPIRED", "Session expired"
        ERROR = "ERROR", "Error"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="broker_connections")
    broker = models.CharField(max_length=20)
    market = models.CharField(max_length=2)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    # Encrypted JSON: API keys, secrets and session tokens. Never returned by the API.
    secrets = models.TextField(blank=True)
    account_id = models.CharField(max_length=80, blank=True)
    account_name = models.CharField(max_length=120, blank=True)
    environment = models.CharField(max_length=10, default="live", help_text="live, or paper for brokers with a sandbox (Alpaca)")
    # Live order controls (off by default)
    live_trading = models.BooleanField(default=False)
    max_order_value = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    max_orders_per_day = models.PositiveIntegerField(default=20)
    live_enabled_at = models.DateTimeField(null=True, blank=True)
    connected_at = models.DateTimeField(null=True, blank=True)
    last_sync_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=500, blank=True)
    snapshot = models.JSONField(default=dict, blank=True, help_text="Last synced funds/holdings/positions/orders")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "broker"], name="one_connection_per_broker")]
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"{self.user} · {self.broker} ({self.status})"

    @property
    def creds(self) -> dict:
        return decrypt(self.secrets)

    def set_creds(self, data: dict) -> None:
        self.secrets = encrypt(data)

    def update_creds(self, **kw) -> None:
        self.set_creds({**self.creds, **kw})

    def live_orders_today(self) -> int:
        start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        return self.live_orders.filter(created_at__gte=start).count()


class LiveOrder(models.Model):
    """A real order sent to a broker. Kept even if the connection is later removed from view."""

    connection = models.ForeignKey(BrokerConnection, on_delete=models.CASCADE, related_name="live_orders")
    client_order_id = models.CharField(max_length=64)
    broker_order_id = models.CharField(max_length=80, blank=True)
    symbol = models.CharField(max_length=32)
    side = models.CharField(max_length=4)
    order_type = models.CharField(max_length=8)
    product = models.CharField(max_length=4)
    qty = models.PositiveIntegerField()
    limit_price = models.FloatField(null=True, blank=True)
    trigger_price = models.FloatField(null=True, blank=True)
    reference_value = models.FloatField(default=0, help_text="qty × reference price used for the value limit")
    status = models.CharField(max_length=20, default="SUBMITTED")
    message = models.CharField(max_length=500, blank=True)
    request = models.JSONField(default=dict)
    response = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["connection", "client_order_id"], name="uniq_live_client_order")]

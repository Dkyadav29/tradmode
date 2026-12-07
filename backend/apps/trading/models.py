import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


def new_order_id() -> str:
    return f"ord_{uuid.uuid4().hex[:16]}"


class ChargeSchedule(models.Model):
    """Admin-managed, versioned charge rates. The newest active schedule whose
    effective_from is not in the future is the default for every account."""

    name = models.CharField(max_length=80)
    segment = models.CharField(max_length=16, default="EQ")
    rates = models.JSONField(help_text="ChargeConfig shape (see src/types ChargeConfig)")
    effective_from = models.DateField()
    source_note = models.CharField(max_length=200, help_text="Where these rates come from and when they were checked")
    reviewed_by = models.CharField(max_length=120, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-effective_from", "-id"]

    def __str__(self) -> str:
        return f"{self.name} (from {self.effective_from})"


class Order(models.Model):
    class Side(models.TextChoices):
        BUY = "BUY"
        SELL = "SELL"

    class Type(models.TextChoices):
        MARKET = "MARKET"
        LIMIT = "LIMIT"
        SL = "SL"

    class Product(models.TextChoices):
        CNC = "CNC", "Delivery"
        MIS = "MIS", "Intraday"

    class Status(models.TextChoices):
        EXECUTED = "EXECUTED"
        OPEN = "OPEN"
        CANCELLED = "CANCELLED"
        REJECTED = "REJECTED"

    id = models.CharField(primary_key=True, max_length=24, default=new_order_id, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="orders")
    epoch = models.PositiveIntegerField(default=1, help_text="Account ledger epoch the order belongs to")
    market = models.CharField(max_length=2, default="IN", db_index=True)
    client_order_id = models.CharField(max_length=64, help_text="Idempotency key supplied by the client")
    symbol = models.CharField(max_length=32, db_index=True)
    side = models.CharField(max_length=4, choices=Side.choices)
    order_type = models.CharField(max_length=8, choices=Type.choices)
    product = models.CharField(max_length=4, choices=Product.choices)
    qty = models.PositiveIntegerField()
    price = models.FloatField(null=True, blank=True, help_text="Execution price")
    limit_price = models.FloatField(null=True, blank=True)
    trigger_price = models.FloatField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices)
    created_at = models.DateTimeField(default=timezone.now)
    executed_at = models.DateTimeField(null=True, blank=True)
    session_date = models.DateField()
    charges = models.JSONField(default=dict)
    charge_profile = models.CharField(max_length=80, blank=True)
    price_basis = models.CharField(max_length=160, blank=True, help_text="Which price the fill used")
    reject_reason = models.CharField(max_length=300, blank=True)
    stop_loss = models.FloatField(null=True, blank=True)
    target = models.FloatField(null=True, blank=True)
    rationale = models.TextField(blank=True)
    lessons = models.TextField(blank=True)
    analysis = models.JSONField(null=True, blank=True)
    news_ids = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [models.UniqueConstraint(fields=["user", "client_order_id"], name="uniq_client_order_id_per_user")]
        indexes = [models.Index(fields=["user", "epoch", "status"])]

    def __str__(self) -> str:
        return f"{self.id} {self.side} {self.qty} {self.symbol} {self.status}"

    def log(self, type_: str, data: dict | None = None) -> "OrderEvent":
        return OrderEvent.objects.create(order=self, type=type_, data=data or {})

    def transition(self, status: str, reason: str = "", **fields) -> None:
        old = self.status
        self.status = status
        if reason:
            self.reject_reason = reason[:300]
        for k, v in fields.items():
            setattr(self, k, v)
        self.save()
        self.log(status, {"from": old, "reason": reason, **{k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in fields.items()}})


class OrderEvent(models.Model):
    """Append-only history of every order state change."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="events")
    ts = models.DateTimeField(default=timezone.now)
    type = models.CharField(max_length=24)
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["ts", "id"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise RuntimeError("Order events are append-only")
        super().save(*args, **kwargs)

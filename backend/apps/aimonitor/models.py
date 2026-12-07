"""AI prediction tracking (Super Admin only).

Every forecast the AI models make in the daily picks run is stored as an immutable Prediction.
Once enough sessions have passed, it is scored against actual NSE prices as an immutable
PredictionEvaluation. Nothing here is ever updated or deleted, so the history is auditable.
"""

from django.db import models


class _AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise RuntimeError("Prediction tracking records are append-only and cannot be changed")

    def delete(self):
        raise RuntimeError("Prediction tracking records are append-only and cannot be deleted")


class _AppendOnly(models.Model):
    objects = _AppendOnlyQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise RuntimeError(f"{type(self).__name__} records are append-only and cannot be changed")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError(f"{type(self).__name__} records are append-only and cannot be deleted")


class PredictionRun(_AppendOnly):
    """One import of model forecasts (normally the after-close daily picks run)."""

    market = models.CharField(max_length=2, default="IN", db_index=True)
    as_of = models.DateField(db_index=True, help_text="Session whose close the forecasts are made from")
    source = models.CharField(max_length=32, default="daily-picks")
    created_at = models.DateTimeField(auto_now_add=True)
    stocks = models.PositiveIntegerField(default=0)
    created = models.PositiveIntegerField(default=0, help_text="New predictions stored")
    skipped = models.PositiveIntegerField(default=0, help_text="Already recorded earlier (never overwritten)")
    meta = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.market} {self.as_of} ({self.created} new)"


class Prediction(_AppendOnly):
    class Model(models.TextChoices):
        ENSEMBLE = "ensemble", "Ensemble"
        KNN = "knn", "k-NN"
        RIDGE = "ridge", "Ridge"
        LOGISTIC = "logistic", "Logistic"
        REGIME = "regime", "Regime"
        MONTE_CARLO = "monte-carlo", "Monte Carlo"
        BASE_RATE = "base-rate", "Base rate (baseline)"

    class Direction(models.TextChoices):
        UP = "UP", "Up"
        DOWN = "DOWN", "Down"

    HORIZONS = (5, 10, 20)

    run = models.ForeignKey(PredictionRun, on_delete=models.PROTECT, related_name="predictions")
    market = models.CharField(max_length=2, default="IN", db_index=True)
    as_of = models.DateField(db_index=True)
    symbol = models.CharField(max_length=32, db_index=True)
    model = models.CharField(max_length=16, choices=Model.choices, db_index=True)
    horizon = models.PositiveSmallIntegerField(db_index=True, help_text="Trading sessions ahead (5, 10 or 20)")
    direction = models.CharField(max_length=4, choices=Direction.choices, db_index=True)
    prob_up = models.FloatField()
    median = models.FloatField(null=True, blank=True, help_text="Median expected return (fraction); null for probability-only models")
    p10 = models.FloatField()
    p90 = models.FloatField()
    entry_price = models.FloatField(help_text="Close on as_of")
    stop_loss = models.FloatField(help_text="2×ATR against the predicted direction")
    target = models.FloatField(help_text="3×ATR in the predicted direction")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-as_of", "symbol", "model", "horizon"]
        constraints = [models.UniqueConstraint(fields=["market", "as_of", "symbol", "model", "horizon"], name="uniq_prediction")]
        indexes = [models.Index(fields=["model", "horizon", "as_of"])]

    def __str__(self) -> str:
        return f"{self.as_of} {self.symbol} {self.model} {self.horizon}D {self.direction}"


class PredictionEvaluation(_AppendOnly):
    """Outcome of one prediction, written once when `horizon` sessions of real prices exist."""

    class FirstHit(models.TextChoices):
        TARGET = "TARGET", "Target first"
        STOP = "STOP", "Stop-loss first"
        NONE = "NONE", "Neither"

    prediction = models.OneToOneField(Prediction, on_delete=models.PROTECT, related_name="evaluation")
    evaluated_at = models.DateTimeField(auto_now_add=True)
    exit_date = models.DateField()
    exit_price = models.FloatField()
    actual_return = models.FloatField(help_text="Stock return from entry to the close after `horizon` sessions")
    signed_return = models.FloatField(help_text="Return of following the call: +actual for UP, −actual for DOWN")
    correct = models.BooleanField()
    stop_hit = models.BooleanField(help_text="Stop-loss level traded at any point within the horizon")
    target_hit = models.BooleanField(help_text="Target level traded at any point within the horizon")
    first_hit = models.CharField(max_length=6, choices=FirstHit.choices)
    max_favorable = models.FloatField(help_text="Best move in the predicted direction within the horizon")
    max_adverse = models.FloatField(help_text="Worst move against the predicted direction within the horizon")
    inside_range = models.BooleanField(help_text="Actual return inside the predicted 10–90% range")
    # Scoring provenance (added 2026-12-02 with split-aware, cost-aware scoring). Rows scored earlier carry the defaults.
    adjust_factor = models.FloatField(default=1.0, help_text="Split/bonus/manual factor applied to the stored entry, stop and target before scoring")
    dividends = models.FloatField(default=0.0, help_text="Cash dividends per share inside the horizon, added to the exit price (total return)")
    charges = models.FloatField(null=True, blank=True, help_text="Round-trip delivery charges as a fraction of notional")
    slippage = models.FloatField(null=True, blank=True, help_text="One-way slippage estimate (fraction) from the 20 sessions before as_of")
    net_signed_return = models.FloatField(null=True, blank=True, help_text="signed_return minus charges and two-way slippage")

    class Meta:
        ordering = ["-evaluated_at"]

    def __str__(self) -> str:
        return f"{self.prediction} → {'correct' if self.correct else 'wrong'} {self.actual_return:+.2%}"

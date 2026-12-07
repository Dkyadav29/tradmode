from django.conf import settings
from django.db import models


class ResearchRun(models.Model):
    """One DISCOVER -> GENERATE -> BACKTEST -> VALIDATE cycle."""

    class Status(models.TextChoices):
        QUEUED = "QUEUED", "Queued"
        RUNNING = "RUNNING", "Running"
        DONE = "DONE", "Done"
        FAILED = "FAILED", "Failed"

    market = models.CharField(max_length=2, default="IN", db_index=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.QUEUED)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    seed = models.BigIntegerField()
    budget = models.PositiveIntegerField()
    config = models.JSONField(default=dict, help_text="Splits, gates, cost model, universe")
    summary = models.JSONField(default=dict, blank=True)
    progress = models.JSONField(default=dict, blank=True)
    log = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]


class Experiment(models.Model):
    """A tested strategy candidate. Permanent: experiments are never edited or deleted after they
    are written, so rejected ideas stay on record and count toward the multiple-testing total."""

    class Status(models.TextChoices):
        REJECTED = "REJECTED", "Rejected"
        VALIDATED = "VALIDATED", "Validated"
        ERROR = "ERROR", "Error"

    run = models.ForeignKey(ResearchRun, on_delete=models.PROTECT, related_name="experiments")
    market = models.CharField(max_length=2, default="IN", db_index=True)
    spec_hash = models.CharField(max_length=16, db_index=True)
    family = models.CharField(max_length=32, db_index=True)
    spec = models.JSONField()
    description = models.JSONField(default=dict)
    status = models.CharField(max_length=10, choices=Status.choices, db_index=True)
    reasons = models.JSONField(default=list, help_text="Gates that failed (or passed) with values")
    metrics = models.JSONField(default=dict, help_text="dev / holdout / folds / regimes / trades / robustness")
    score = models.FloatField(null=True, blank=True, help_text="Holdout (out-of-sample) Sharpe used for ranking")
    trial_number = models.PositiveIntegerField(help_text="Cumulative count of experiments in this market when tested")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise RuntimeError("Experiments are immutable")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("Experiments are permanent records")


class StrategyVersion(models.Model):
    """A validated strategy promoted for use. Only ACTIVE versions feed the decision engine,
    and only an admin can activate one. Parameters never change in place: a change is a new
    version, and rollback re-activates the previous one."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Awaiting approval"
        ACTIVE = "ACTIVE", "Active (analysis / paper)"
        RETIRED = "RETIRED", "Retired"

    market = models.CharField(max_length=2, default="IN", db_index=True)
    family = models.CharField(max_length=32)
    spec_hash = models.CharField(max_length=16)
    spec = models.JSONField()
    version = models.PositiveIntegerField(default=1)
    experiment = models.ForeignKey(Experiment, on_delete=models.PROTECT, related_name="versions")
    previous = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    retired_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]
        unique_together = [("market", "spec_hash", "version")]


class Decision(models.Model):
    """Every decision the engine outputs (including WAIT), so it can be scored later."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    market = models.CharField(max_length=2, default="IN")
    symbol = models.CharField(max_length=32, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    session_date = models.DateField(help_text="Last completed session the signal is based on")
    signal = models.CharField(max_length=8)  # BUY | SELL | WAIT
    action = models.CharField(max_length=24, blank=True)  # LONG_ENTRY / LONG_EXIT / DELIVERY_SALE ...
    strategy = models.ForeignKey(StrategyVersion, null=True, blank=True, on_delete=models.SET_NULL, related_name="decisions")
    entry = models.FloatField(null=True, blank=True)
    stop = models.FloatField(null=True, blank=True)
    target1 = models.FloatField(null=True, blank=True)
    forecast_t1 = models.FloatField(null=True, blank=True, help_text="Forecast P(T1 before stop)")
    expires_at = models.DateTimeField(null=True, blank=True)
    horizon_sessions = models.PositiveIntegerField(default=20)
    payload = models.JSONField()
    latency_ms = models.JSONField(default=dict)
    # filled by evaluate_decisions
    outcome = models.CharField(max_length=16, blank=True)  # T1_FIRST | STOP_FIRST | NOT_FILLED | EXPIRED
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["symbol", "session_date"])]


class RiskProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="risk_profile")
    risk_per_trade_pct = models.FloatField(default=0.5, help_text="% of equity at risk between entry and stop")
    max_position_pct = models.FloatField(default=10.0)
    max_portfolio_exposure_pct = models.FloatField(default=80.0)
    max_sector_pct = models.FloatField(default=30.0)
    max_daily_loss_pct = models.FloatField(default=2.0)
    max_drawdown_pct = models.FloatField(default=15.0)
    max_correlation = models.FloatField(default=0.85, help_text="Max 60-day correlation with any current holding")
    max_adv_participation_pct = models.FloatField(default=1.0, help_text="Max order size as % of 20-day average volume")
    min_confidence = models.FloatField(default=0.55)
    kelly_fraction = models.FloatField(default=0.5, help_text="Fraction of the Kelly-optimal bet to take per trade (0.5 = half-Kelly, Chan ch. 6); the other limits still cap the size")
    kill_switch = models.BooleanField(default=False, help_text="When on, no executable signals are produced")
    updated_at = models.DateTimeField(auto_now=True)


class ForecastRun(models.Model):
    """One next-session forecast pass over a universe (normally the nightly run after the EOD ingest)."""

    class Status(models.TextChoices):
        QUEUED = "QUEUED", "Queued"
        RUNNING = "RUNNING", "Running"
        DONE = "DONE", "Done"
        FAILED = "FAILED", "Failed"

    market = models.CharField(max_length=2, default="IN", db_index=True)
    universe = models.CharField(max_length=8, default="app")  # app | all
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.QUEUED)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    as_of = models.DateField(null=True, blank=True, help_text="Session whose close the forecasts are made from")
    progress = models.JSONField(default=dict, blank=True)
    summary = models.JSONField(default=dict, blank=True)
    log = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]


class SessionForecast(models.Model):
    """One stock's forecast for the next session, made from the `as_of` close. The forecast columns are
    written once; the `actual_*` / plan columns are filled by `forecast.resolve_pending` after the next
    session closes, so every call can be checked against what happened."""

    run = models.ForeignKey(ForecastRun, on_delete=models.PROTECT, related_name="forecasts")
    market = models.CharField(max_length=2, default="IN", db_index=True)
    symbol = models.CharField(max_length=32, db_index=True)
    as_of = models.DateField(db_index=True)
    next_session = models.DateField(db_index=True)
    close = models.FloatField(help_text="Close on as_of")
    prob_up = models.FloatField(help_text="Ensemble P(next close > close)")
    median = models.FloatField(help_text="Ensemble median next-session return")
    p10 = models.FloatField()
    p90 = models.FloatField()
    expected_open = models.FloatField()
    entry = models.FloatField(help_text="Plan: limit buy near the expected open")
    stop = models.FloatField()
    target = models.FloatField()
    call = models.CharField(max_length=8)      # BUY | AVOID | WAIT
    direction = models.CharField(max_length=4)  # UP | DOWN
    tier = models.CharField(max_length=8)      # HIGH | MEDIUM | LOW
    eval_sessions = models.PositiveIntegerField(default=0)
    eval_hit_rate = models.FloatField(null=True, blank=True)
    eval_skill = models.FloatField(null=True, blank=True)
    payload = models.JSONField(help_text="Full forecast: models, levels, walk-forward evaluation, verdict, context")
    created_at = models.DateTimeField(auto_now_add=True)
    # outcome (written once)
    actual_date = models.DateField(null=True, blank=True)
    actual_open = models.FloatField(null=True, blank=True)
    actual_high = models.FloatField(null=True, blank=True)
    actual_low = models.FloatField(null=True, blank=True)
    actual_close = models.FloatField(null=True, blank=True)
    actual_return = models.FloatField(null=True, blank=True)
    correct = models.BooleanField(null=True, blank=True, help_text="Direction call matched the realised close")
    inside_range = models.BooleanField(null=True, blank=True, help_text="Realised return inside the 10–90% range")
    plan_filled = models.BooleanField(null=True, blank=True)
    plan_exit_reason = models.CharField(max_length=12, blank=True)
    plan_net_return = models.FloatField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-as_of", "symbol"]
        constraints = [models.UniqueConstraint(fields=["market", "symbol", "as_of"], name="uniq_session_forecast")]
        indexes = [models.Index(fields=["market", "as_of", "call"])]

    def __str__(self) -> str:
        return f"{self.as_of} {self.symbol} {self.call} p={self.prob_up:.2f}"


class MLStudy(models.Model):
    """One study from Jansen, *Machine Learning for Algorithmic Trading* (2nd ed.), run on stored data
    (Quant Lab → ML lab): factor evaluation, model-zoo comparison, portfolio optimisation, volatility models,
    data-driven risk factors, Kalman pairs, Bayesian comparisons, text, deep learning, synthetic data and
    reinforcement learning. The result is a JSON summary for the UI; a study never places orders or changes a
    strategy's status."""

    class Status(models.TextChoices):
        QUEUED = "QUEUED", "Queued"
        RUNNING = "RUNNING", "Running"
        DONE = "DONE", "Done"
        FAILED = "FAILED", "Failed"

    market = models.CharField(max_length=2, default="IN", db_index=True)
    kind = models.CharField(max_length=24, db_index=True)
    params = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.QUEUED)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    progress = models.JSONField(default=dict, blank=True)
    result = models.JSONField(default=dict, blank=True)
    log = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"MLStudy {self.pk} {self.market} {self.kind} {self.status}"


class Backtest(models.Model):
    """A backtest run from the Backtesting page and kept on record. It uses the same simulator, costs and
    development / holdout split as research (see ``backtests.py``), so the evidence hub can list it next to
    experiments. Rows are written once and never edited."""

    class Status(models.TextChoices):
        DONE = "DONE", "Done"
        FAILED = "FAILED", "Failed"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    market = models.CharField(max_length=2, default="IN", db_index=True)
    family = models.CharField(max_length=32, db_index=True)
    spec_hash = models.CharField(max_length=16, db_index=True)
    spec = models.JSONField()
    symbols = models.JSONField(default=list)
    start = models.DateField()
    end = models.DateField()
    oos_fraction = models.FloatField(default=0.3)
    capital = models.FloatField(default=500_000.0)
    source = models.CharField(max_length=16, default="page")  # page | strategies
    note = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.DONE)
    error = models.TextField(blank=True)
    seconds = models.FloatField(default=0.0)
    result = models.JSONField(default=dict, blank=True, help_text="overall / dev / holdout stats, research checks, equity curve, trades")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise RuntimeError("Backtests are immutable records")
        super().save(*args, **kwargs)


class PlanLesson(models.Model):
    """The system's own memory of every next-session BUY plan it published for a stock, and what then happened.

    One row per (market, symbol, session). The plan columns are written when the plan is published (the evening
    before, after the learning layer adjusted the model's levels); the outcome columns are written once after the
    session closes (self-verification). Rows are never deleted, so the memory grows by one session every day and
    `apps.quant.learning` reads all of it before adjusting the next plan."""

    market = models.CharField(max_length=2, default="IN", db_index=True)
    symbol = models.CharField(max_length=32, db_index=True)
    session = models.DateField(db_index=True, help_text="The session the plan was for")
    as_of = models.DateField(help_text="Close the forecast was made from")
    forecast = models.ForeignKey(SessionForecast, null=True, blank=True, on_delete=models.SET_NULL, related_name="lessons")
    # plan as published
    call = models.CharField(max_length=8)          # BUY | WAIT (demoted by the memory)
    model_call = models.CharField(max_length=8)    # what the forecast model said
    tier = models.CharField(max_length=8, blank=True)
    prob_up = models.FloatField()
    prev_close = models.FloatField()
    entry = models.FloatField()
    stop = models.FloatField()
    target = models.FloatField()
    model_entry = models.FloatField()
    model_stop = models.FloatField()
    model_target = models.FloatField()
    adjustments = models.JSONField(default=list, blank=True, help_text="What the memory changed and why (list of sentences)")
    lessons_used = models.PositiveIntegerField(default=0, help_text="Verified plans in the memory when this plan was made")
    source = models.CharField(max_length=8, default="model", help_text="model = from the forecast; upload = added by a Super Admin Excel upload")
    created_at = models.DateTimeField(auto_now_add=True)
    # outcome (written once)
    status = models.CharField(max_length=12, blank=True)   # TARGET | STOP | OPEN | NOT_FILLED | NO_TRADES | NO_QUOTE
    open = models.FloatField(null=True, blank=True)
    high = models.FloatField(null=True, blank=True)
    low = models.FloatField(null=True, blank=True)
    close = models.FloatField(null=True, blank=True)
    fill_px = models.FloatField(null=True, blank=True)
    exit_px = models.FloatField(null=True, blank=True)
    gross_return = models.FloatField(null=True, blank=True)
    net_return = models.FloatField(null=True, blank=True)
    above_target = models.FloatField(null=True, blank=True, help_text="high / target - 1 when the target was hit")
    best = models.FloatField(null=True, blank=True, help_text="Best point after the fill, against the fill")
    worst = models.FloatField(null=True, blank=True, help_text="Worst point after the fill, against the fill")
    close_vs_fill = models.FloatField(null=True, blank=True)
    day_return = models.FloatField(null=True, blank=True)
    open_gap = models.FloatField(null=True, blank=True, help_text="open / previous close - 1")
    features = models.JSONField(default=dict, blank=True, help_text="Context measured at verification: index move, beta, volume ratio, news count, fill timing")
    reasons = models.JSONField(default=list, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-session", "symbol"]
        constraints = [models.UniqueConstraint(fields=["market", "symbol", "session"], name="uniq_plan_lesson")]
        indexes = [models.Index(fields=["market", "session", "call"])]

    def __str__(self) -> str:
        return f"{self.session} {self.symbol} {self.call} -> {self.status or 'pending'}"

"""Live futures & options execution layer — data model.

Implements the production BRD v2.0 (docs/fno-live-brd-v2.md) at the code level. Every
value the BRD calls "hard-coded" lives in Python constants (see ops.py, contracts.py,
costs.py); every value it calls a "pre-trade veto parameter" lives in FnoConfig and can
only change with a logged, named approval (ConfigChange). Records of orders, vetoes,
acknowledgements and fills are append-only and hash-chained (ExecutionRecord).
"""

from __future__ import annotations

import hashlib
import json
from datetime import time

from django.conf import settings
from django.db import models
from django.utils import timezone


class Immutable(models.Model):
    """Append-only row: it can be created, never updated or deleted."""

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise RuntimeError(f"{type(self).__name__} rows are immutable")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError(f"{type(self).__name__} rows are permanent records")


# --------------------------------------------------------------------------- configuration
class FnoConfig(models.Model):
    """Singleton of pre-trade veto parameters (BRD §3.3, §4). Not advisory: the pipeline rejects
    orders that breach them. Change only through `apply_change`, which needs a named approver."""

    risk_per_trade_pct = models.FloatField(default=0.5, help_text="Risk budget per trade, % of trading capital")
    daily_loss_limit_pct = models.FloatField(default=1.5)
    portfolio_heat_cap_pct = models.FloatField(default=4.0, help_text="Sum of open risk (entry to stop) as % of capital")
    min_cash_ratio_pct = models.FloatField(default=50.0, help_text="Cash share of margin that must be met (50:50 rule)")
    trading_capital = models.FloatField(default=0, help_text="Capital (INR) the risk budget is computed on; 0 = use broker net equity")
    directional_prob_threshold = models.FloatField(default=0.58)
    regime_confidence_threshold = models.FloatField(default=0.60)
    breadth_long_min_pct = models.FloatField(default=60.0, help_text="Long index trades need at least this % of constituents advancing")
    breadth_short_max_pct = models.FloatField(default=60.0, help_text="A short is contradicted when advancing % is at or above this")
    oi_rise_tolerance_pct = models.FloatField(default=2.0, help_text="OI at the gated strike counts as rising above this % change on the session")
    divergence_threshold = models.FloatField(default=0.5, help_text="Cash-vs-futures positioning divergence score above which entries are vetoed")
    vix_bands = models.JSONField(default=dict, blank=True, help_text="Max adjusted VIX per regime, e.g. {TRENDING: 22, RANGING: 18, default: 20}")
    vix_reduce_factor = models.FloatField(default=0.5, help_text="Size multiplier when adjusted VIX is within 10% above the band (else veto)")
    event_vix_sessions = models.PositiveIntegerField(default=3, help_text="Sessions before a binary event in which VIX is scaled by (1 + event_weight)")
    data_staleness_limit_sec = models.PositiveIntegerField(default=10)
    margin_quote_max_age_sec = models.PositiveIntegerField(default=60, help_text="A broker margin quote older than this is not used for release")
    signal_latency_limit_sec = models.JSONField(default=dict, blank=True, help_text="{index_options: 3, stock_futures: 5}")
    expiry_force_close_time = models.TimeField(default=time(14, 30), help_text="Short option legs are closed/rolled by this time (IST) on expiry day")
    retry_cooldown_sec = models.PositiveIntegerField(default=30)
    max_retries_per_session = models.PositiveIntegerField(default=1)
    risk_owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+", help_text="Human with authority to halt the system")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "F&O configuration"

    FIELDS = [
        "risk_per_trade_pct", "daily_loss_limit_pct", "portfolio_heat_cap_pct", "min_cash_ratio_pct", "trading_capital",
        "directional_prob_threshold", "regime_confidence_threshold", "breadth_long_min_pct", "breadth_short_max_pct",
        "oi_rise_tolerance_pct", "divergence_threshold", "vix_bands", "vix_reduce_factor", "event_vix_sessions",
        "data_staleness_limit_sec", "margin_quote_max_age_sec", "signal_latency_limit_sec", "expiry_force_close_time",
        "retry_cooldown_sec", "max_retries_per_session",
    ]

    @classmethod
    def get(cls) -> "FnoConfig":
        obj, created = cls.objects.get_or_create(pk=1)
        if created:
            obj.vix_bands = {"default": 20.0}
            obj.signal_latency_limit_sec = {"index_options": 3, "stock_futures": 5}
            obj.save()
        return obj

    def as_dict(self) -> dict:
        out = {}
        for f in self.FIELDS:
            v = getattr(self, f)
            out[f] = v.isoformat() if hasattr(v, "isoformat") else v
        out["riskOwner"] = self.risk_owner.email if self.risk_owner else None
        out["updatedAt"] = self.updated_at.isoformat() if self.updated_at else None
        return out

    def apply_change(self, changes: dict, *, approved_by, note: str) -> "ConfigChange":
        """The only sanctioned way to change a veto parameter: named approver + note, logged before/after."""
        if approved_by is None or not getattr(approved_by, "is_staff", False):
            raise PermissionError("Veto parameters change only with a named admin approval")
        if not (note or "").strip():
            raise ValueError("An approval note is required")
        before, after = {}, {}
        for k, v in changes.items():
            if k == "riskOwner":
                # The human with authority to halt the system (BRD §10). Must be an admin; null clears it.
                new_owner = None
                if v not in (None, ""):
                    from django.contrib.auth import get_user_model
                    new_owner = get_user_model().objects.filter(email__iexact=str(v).strip(), is_staff=True).first()
                    if new_owner is None:
                        raise ValueError(f"No admin user with email {v}")
                before[k] = self.risk_owner.email if self.risk_owner else None
                after[k] = new_owner.email if new_owner else None
                self.risk_owner = new_owner
                continue
            if k not in self.FIELDS:
                raise ValueError(f"Unknown parameter {k}")
            cur = getattr(self, k)
            v = self._coerce(k, cur, v)
            before[k] = cur.isoformat() if hasattr(cur, "isoformat") else cur
            after[k] = v.isoformat() if hasattr(v, "isoformat") else v
            setattr(self, k, v)
        self.save()
        return ConfigChange.objects.create(approved_by=approved_by, note=note[:300], before=before, after=after)

    @staticmethod
    def _coerce(key: str, current, value):
        """Validate the type of a parameter change (values arrive as JSON from the API)."""
        if key == "expiry_force_close_time":
            if isinstance(value, str):
                try:
                    value = time.fromisoformat(value)
                except ValueError:
                    raise ValueError(f"{key} must be a time such as 14:30")
            if not isinstance(value, time):
                raise ValueError(f"{key} must be a time such as 14:30")
            return value
        if isinstance(current, dict):
            if not isinstance(value, dict):
                raise ValueError(f"{key} must be a JSON object")
            for kk, vv in value.items():
                if not isinstance(vv, (int, float)) or isinstance(vv, bool):
                    raise ValueError(f"{key}.{kk} must be a number")
            return value
        if isinstance(current, bool):
            return bool(value)
        if isinstance(current, int) and not isinstance(current, bool):
            try:
                n = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a whole number")
            if n < 0:
                raise ValueError(f"{key} cannot be negative")
            return n
        if isinstance(current, float):
            try:
                f = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a number")
            if f != f or f < 0:
                raise ValueError(f"{key} must be a non-negative number")
            return f
        return value


class ConfigChange(Immutable):
    ts = models.DateTimeField(auto_now_add=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    note = models.CharField(max_length=300)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)

    class Meta:
        ordering = ["-ts"]


# --------------------------------------------------------------------------- regulatory baseline
class AlgoRegistration(models.Model):
    """One registered algo: exchange Algo ID, broker-hosted environment, whitelisted static IP (BRD §1)."""

    class Hosting(models.TextChoices):
        BROKER_HOSTED = "broker_hosted", "Broker-hosted environment"
        BROKER_INTEGRATED = "broker_integrated", "Third-party environment integrated with the broker"
        INDEPENDENT = "independent_vps", "Independent VPS / cloud (NOT compliant)"

    class Status(models.TextChoices):
        INACTIVE = "INACTIVE", "Inactive"
        ACTIVE = "ACTIVE", "Active"
        SUSPENDED = "SUSPENDED", "Suspended"

    connection = models.ForeignKey("brokers.BrokerConnection", on_delete=models.PROTECT, related_name="algo_registrations")
    algo_id = models.CharField(max_length=40, help_text="Exchange-issued Algo ID carried on every order")
    strategy_name = models.CharField(max_length=120)
    segment = models.CharField(max_length=12, default="NSE-FO")
    hosting = models.CharField(max_length=20, choices=Hosting.choices, default=Hosting.BROKER_INTEGRATED)
    static_ip = models.GenericIPAddressField(null=True, blank=True)
    ip_whitelisted_at = models.DateTimeField(null=True, blank=True)
    oauth_2fa_tested_at = models.DateTimeField(null=True, blank=True)
    exchange_registered = models.BooleanField(default=False, help_text="Strategy registered + audited with the exchange (needed at/above 10 OPS)")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.INACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["connection", "algo_id"], name="uniq_algo_per_connection")]

    def __str__(self) -> str:
        return f"{self.algo_id} ({self.strategy_name}) {self.status}"

    @property
    def tag(self) -> str:
        """Order tag sent to the broker (Kite allows 20 characters)."""
        return self.algo_id[:20]


class KillSwitch(models.Model):
    """Gateway-level kill switch (BRD §1.3). `registration` null = global switch for every algo."""

    registration = models.OneToOneField(AlgoRegistration, null=True, blank=True, on_delete=models.CASCADE, related_name="kill_switch")
    is_global = models.BooleanField(default=False)
    triggered = models.BooleanField(default=False)
    triggered_at = models.DateTimeField(null=True, blank=True)
    triggered_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reason = models.CharField(max_length=300, blank=True)
    pending_cancelled = models.PositiveIntegerField(default=0)
    cancel_errors = models.JSONField(default=list, blank=True)
    reset_at = models.DateTimeField(null=True, blank=True)
    reset_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reset_note = models.CharField(max_length=300, blank=True)
    trigger_count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["is_global"], condition=models.Q(is_global=True), name="one_global_kill_switch")]

    def __str__(self) -> str:
        return f"KillSwitch[{'GLOBAL' if self.is_global else self.registration}] {'TRIGGERED' if self.triggered else 'armed'}"


class KillSwitchDrill(Immutable):
    """Record of a kill-switch drill (BRD §1.3). Phase 4 cannot start without a passed drill."""

    registration = models.ForeignKey(AlgoRegistration, null=True, blank=True, on_delete=models.SET_NULL, related_name="drills")
    triggered_at = models.DateTimeField()
    operator = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    operator_email = models.CharField(max_length=254)
    pending_before = models.PositiveIntegerField(default=0)
    pending_cancelled = models.PositiveIntegerField(default=0)
    post_trigger_attempt_rejected = models.BooleanField(default=False)
    rejection_code = models.CharField(max_length=24, blank=True)
    broker_session = models.BooleanField(default=False, help_text="A live broker session was available during the drill")
    passed = models.BooleanField(default=False)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-triggered_at"]


# --------------------------------------------------------------------------- contracts
class LotSizeRevision(models.Model):
    """Exchange-circular lot sizes per underlying with their effective series (NSE FAOP70616, 3 Oct 2025)."""

    underlying = models.CharField(max_length=32, db_index=True)
    lot_size = models.PositiveIntegerField()
    effective_from = models.DateField(help_text="First expiry date the lot applies to")
    circular = models.CharField(max_length=60, blank=True)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        unique_together = [("underlying", "effective_from")]
        ordering = ["underlying", "-effective_from"]


class Contract(models.Model):
    """NSE F&O contract master row (loaded from the exchange / broker instrument file; never typed by hand)."""

    class Type(models.TextChoices):
        FUT = "FUT", "Future"
        CE = "CE", "Call"
        PE = "PE", "Put"

    symbol = models.CharField(max_length=40, unique=True, help_text="Exchange trading symbol, e.g. NIFTY26JAN24000CE")
    underlying = models.CharField(max_length=32, db_index=True)
    exchange = models.CharField(max_length=8, default="NFO")
    segment = models.CharField(max_length=12, default="NSE-FO")
    instrument_type = models.CharField(max_length=3, choices=Type.choices)
    expiry = models.DateField(db_index=True)
    strike = models.FloatField(default=0)
    lot_size = models.PositiveIntegerField()
    tick_size = models.FloatField(default=0.05)
    is_index = models.BooleanField(default=False)
    exchange_token = models.CharField(max_length=40, blank=True)
    source_keys = models.JSONField(default=dict, blank=True, help_text="Per-broker ids, e.g. {upstox: NSE_FO|12345, dhan: 12345}")
    source = models.CharField(max_length=32, blank=True)
    loaded_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["underlying", "expiry", "strike"]
        indexes = [models.Index(fields=["underlying", "instrument_type", "expiry"])]

    def __str__(self) -> str:
        return self.symbol


# --------------------------------------------------------------------------- market context
class MarketEvent(models.Model):
    """Scheduled binary events (RBI, Budget, Fed, macro). Entries are blocked in the blackout window (BRD §4 step 3)."""

    class Kind(models.TextChoices):
        RBI = "RBI", "RBI policy"
        BUDGET = "BUDGET", "Union Budget"
        FED = "FED", "US Fed"
        MACRO = "MACRO", "Major macro release"
        OTHER = "OTHER", "Other"

    date = models.DateField(db_index=True)
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.MACRO)
    weight = models.FloatField(default=0.25, help_text="event_weight: VIX is scaled by (1 + weight) in the sessions before")
    blackout_sessions_before = models.PositiveIntegerField(default=1)
    blackout_session_of = models.BooleanField(default=True)
    market = models.CharField(max_length=2, default="IN")

    class Meta:
        ordering = ["date"]

    def __str__(self) -> str:
        return f"{self.date} {self.name}"


class OiSnapshot(models.Model):
    """Strike-level open interest observed during a session (for the micro gate)."""

    underlying = models.CharField(max_length=32, db_index=True)
    session_date = models.DateField(db_index=True)
    ts = models.DateTimeField()
    spot = models.FloatField()
    strike = models.FloatField()
    option_type = models.CharField(max_length=2)
    oi = models.FloatField()
    source = models.CharField(max_length=32, default="")

    class Meta:
        ordering = ["ts"]
        indexes = [models.Index(fields=["underlying", "session_date", "strike", "option_type"])]


# --------------------------------------------------------------------------- execution records
class ExecutionRecord(Immutable):
    """One append-only, hash-chained record per pipeline stage of an order (BRD §1.4):
    signal timestamp, model version, feature-vector hash, order parameters, broker acknowledgement,
    fill price and rejection reason / veto code."""

    class Stage(models.TextChoices):
        SIGNAL = "SIGNAL"
        SHADOW = "SHADOW"          # dry run / shadow mode: evaluated, nothing sent
        VETO = "VETO"
        RELEASED = "RELEASED"
        ACK = "ACK"
        REJECTED = "REJECTED"      # by broker / exchange
        FILL = "FILL"
        CANCELLED = "CANCELLED"
        EXIT = "EXIT"
        KILL = "KILL"

    ts = models.DateTimeField(default=timezone.now, db_index=True)
    order_ref = models.CharField(max_length=40, db_index=True)
    stage = models.CharField(max_length=10, choices=Stage.choices)
    registration = models.ForeignKey(AlgoRegistration, null=True, blank=True, on_delete=models.SET_NULL, related_name="records")
    algo_id = models.CharField(max_length=40, blank=True)
    model_version = models.CharField(max_length=80, blank=True)
    rollout_stage = models.CharField(max_length=12, blank=True)
    phase = models.PositiveSmallIntegerField(default=0)
    signal_ts = models.DateTimeField(null=True, blank=True)
    feature_hash = models.CharField(max_length=64, blank=True)
    symbol = models.CharField(max_length=40, blank=True)
    order = models.JSONField(default=dict, blank=True, help_text="Order parameters as released (or as proposed when vetoed)")
    veto_code = models.CharField(max_length=24, blank=True, db_index=True)
    reason = models.CharField(max_length=400, blank=True)
    broker_ack = models.JSONField(default=dict, blank=True)
    fill_price = models.FloatField(null=True, blank=True)
    filled_qty = models.PositiveIntegerField(null=True, blank=True)
    data = models.JSONField(default=dict, blank=True)
    prev_hash = models.CharField(max_length=64, blank=True)
    hash = models.CharField(max_length=64, blank=True, db_index=True)

    class Meta:
        ordering = ["id"]

    HASHED = ("ts", "order_ref", "stage", "algo_id", "model_version", "rollout_stage", "phase", "signal_ts", "feature_hash", "symbol",
              "order", "veto_code", "reason", "broker_ack", "fill_price", "filled_qty", "data", "prev_hash")

    def payload(self) -> str:
        body = {}
        for k in self.HASHED:
            v = getattr(self, k)
            body[k] = v.isoformat() if hasattr(v, "isoformat") else v
        return json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)

    def compute_hash(self) -> str:
        return hashlib.sha256(self.payload().encode()).hexdigest()


class ExitPlan(models.Model):
    """Exit policy instance for one filled position (BRD §5): stop and target are fixed at entry and can
    only be tightened; a time stop and the expiry-day force-close are set at creation."""

    class Status(models.TextChoices):
        OPEN = "OPEN"
        CLOSING = "CLOSING"
        CLOSED = "CLOSED"
        MANUAL = "MANUAL", "Manual (kill switch triggered)"

    order_ref = models.CharField(max_length=40, db_index=True)
    registration = models.ForeignKey(AlgoRegistration, null=True, blank=True, on_delete=models.SET_NULL, related_name="exit_plans")
    contract = models.ForeignKey(Contract, on_delete=models.PROTECT, related_name="+")
    side = models.CharField(max_length=4, help_text="Side of the open position (BUY = long)")
    filled_qty = models.PositiveIntegerField()
    entry_price = models.FloatField()
    stop = models.FloatField()
    target = models.FloatField(null=True, blank=True)
    max_hold_until = models.DateTimeField(help_text="Time stop")
    expiry_force_close_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    close_reason = models.CharField(max_length=40, blank=True)
    exit_order_ref = models.CharField(max_length=40, blank=True)
    adjustments = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def tighten(self, *, stop: float | None = None, target: float | None = None, by: str = "") -> None:
        """Stops and targets may be tightened, never widened (BRD §5)."""
        long = self.side == "BUY"
        if stop is not None:
            if (long and stop < self.stop) or (not long and stop > self.stop):
                raise ValueError("Stop-loss cannot be widened after entry")
            self.adjustments.append({"at": timezone.now().isoformat(), "by": by, "stop": [self.stop, stop]})
            self.stop = stop
        if target is not None and self.target is not None:
            if (long and target > self.target) or (not long and target < self.target):
                raise ValueError("Take-profit cannot be widened after entry")
            self.adjustments.append({"at": timezone.now().isoformat(), "by": by, "target": [self.target, target]})
            self.target = target
        self.save()


class MarginReconciliation(Immutable):
    """Local SPAN+ELM+exposure estimate vs the broker basket-margin API (Phase 1 exit gate)."""

    ts = models.DateTimeField(auto_now_add=True)
    session_date = models.DateField(db_index=True)
    legs = models.JSONField(default=list)
    local_total = models.FloatField()
    broker_total = models.FloatField()
    diff_pct = models.FloatField()
    tolerance_pct = models.FloatField()
    within_tolerance = models.BooleanField()

    class Meta:
        ordering = ["-ts"]


# --------------------------------------------------------------------------- rollout & phases
class ModelRollout(models.Model):
    """Staged rollout of one model version (BRD §7): SHADOW -> PARTIAL (25%) -> FULL, with rollback."""

    class Stage(models.TextChoices):
        SHADOW = "SHADOW"
        PARTIAL = "PARTIAL"
        FULL = "FULL"
        ROLLED_BACK = "ROLLED_BACK"
        REJECTED = "REJECTED"

    model_version = models.CharField(max_length=80, db_index=True)
    strategy = models.ForeignKey("quant.StrategyVersion", null=True, blank=True, on_delete=models.SET_NULL, related_name="rollouts")
    previous = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", help_text="Prior approved model to roll back to")
    stage = models.CharField(max_length=12, choices=Stage.choices, default=Stage.SHADOW)
    backtest_expectancy = models.FloatField(help_text="Out-of-sample expectancy per trade (after costs)")
    ci_low = models.FloatField(help_text="90% CI lower bound")
    ci_high = models.FloatField(help_text="90% CI upper bound")
    prior_regime_check = models.JSONField(default=dict, blank=True, help_text="Anti-catastrophic-forgetting result")
    stage_started_at = models.DateTimeField(auto_now_add=True)
    sessions = models.JSONField(default=list, blank=True, help_text="Session dates observed in the current stage")
    trade_returns = models.JSONField(default=list, blank=True, help_text="Per-trade expectancy samples in the current stage")
    gate_breaches = models.PositiveIntegerField(default=0)
    kill_switch_triggers = models.PositiveIntegerField(default=0)
    margin_breaches = models.PositiveIntegerField(default=0)
    weekly_reviews = models.JSONField(default=list, blank=True, help_text="[{week, deflatedPerformance}]")
    history = models.JSONField(default=list, blank=True)
    is_current = models.BooleanField(default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.model_version} [{self.stage}]"


class DeploymentState(models.Model):
    """Singleton: the current deployment phase (BRD §8) and who signed it."""

    phase = models.PositiveSmallIntegerField(default=0)
    entered_at = models.DateTimeField(auto_now=True)
    entry_signed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    history = models.JSONField(default=list, blank=True)

    @classmethod
    def get(cls) -> "DeploymentState":
        return cls.objects.get_or_create(pk=1)[0]


class PhaseGate(models.Model):
    """One exit gate of a deployment phase with its evidence."""

    phase = models.PositiveSmallIntegerField(db_index=True)
    key = models.CharField(max_length=48)
    label = models.CharField(max_length=200)
    automatic = models.BooleanField(default=False, help_text="Evaluated from system records, not ticked by hand")
    passed = models.BooleanField(default=False)
    passed_at = models.DateTimeField(null=True, blank=True)
    passed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    evidence = models.JSONField(default=dict, blank=True)

    class Meta:
        unique_together = [("phase", "key")]
        ordering = ["phase", "id"]


class PhaseSignoff(Immutable):
    phase = models.PositiveSmallIntegerField()
    kind = models.CharField(max_length=5, help_text="exit | entry")
    risk_owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    ts = models.DateTimeField(auto_now_add=True)
    note = models.CharField(max_length=300)

    class Meta:
        ordering = ["-ts"]

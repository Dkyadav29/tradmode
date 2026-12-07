from django.contrib import admin

from .models import (AlgoRegistration, ConfigChange, Contract, DeploymentState, ExecutionRecord, ExitPlan, FnoConfig, KillSwitch, KillSwitchDrill, LotSizeRevision,
                     MarginReconciliation, MarketEvent, ModelRollout, OiSnapshot, PhaseGate, PhaseSignoff)


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(FnoConfig)
class FnoConfigAdmin(admin.ModelAdmin):
    """Read-only in /admin: veto parameters change only through the API with a named approval note."""

    readonly_fields = FnoConfig.FIELDS + ["updated_at"]
    fields = ["risk_owner"] + FnoConfig.FIELDS + ["updated_at"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ConfigChange)
class ConfigChangeAdmin(ReadOnly):
    list_display = ("ts", "approved_by", "note")


@admin.register(AlgoRegistration)
class AlgoRegistrationAdmin(admin.ModelAdmin):
    list_display = ("algo_id", "strategy_name", "connection", "hosting", "static_ip", "status", "exchange_registered")
    list_filter = ("status", "hosting")


@admin.register(KillSwitch)
class KillSwitchAdmin(ReadOnly):
    list_display = ("__str__", "triggered", "triggered_at", "triggered_by", "pending_cancelled", "reset_at", "trigger_count")


@admin.register(KillSwitchDrill)
class KillSwitchDrillAdmin(ReadOnly):
    list_display = ("triggered_at", "registration", "operator_email", "pending_cancelled", "post_trigger_attempt_rejected", "rejection_code", "passed")


@admin.register(LotSizeRevision)
class LotSizeRevisionAdmin(admin.ModelAdmin):
    list_display = ("underlying", "lot_size", "effective_from", "circular")


@admin.register(Contract)
class ContractAdmin(admin.ModelAdmin):
    list_display = ("symbol", "underlying", "instrument_type", "expiry", "strike", "lot_size", "is_index", "source", "loaded_at")
    list_filter = ("instrument_type", "is_index", "exchange")
    search_fields = ("symbol", "underlying")
    readonly_fields = [f.name for f in Contract._meta.fields]  # loaded from the exchange file, never typed by hand

    def has_add_permission(self, request):
        return False


@admin.register(MarketEvent)
class MarketEventAdmin(admin.ModelAdmin):
    list_display = ("date", "name", "kind", "weight", "blackout_sessions_before", "blackout_session_of")
    list_filter = ("kind",)


@admin.register(OiSnapshot)
class OiSnapshotAdmin(ReadOnly):
    list_display = ("ts", "underlying", "spot", "strike", "option_type", "oi", "source")


@admin.register(ExecutionRecord)
class ExecutionRecordAdmin(ReadOnly):
    list_display = ("ts", "order_ref", "stage", "algo_id", "symbol", "veto_code", "model_version", "phase")
    list_filter = ("stage", "veto_code")
    search_fields = ("order_ref", "symbol", "algo_id")


@admin.register(ExitPlan)
class ExitPlanAdmin(ReadOnly):
    list_display = ("created_at", "contract", "side", "filled_qty", "entry_price", "stop", "target", "max_hold_until", "expiry_force_close_at", "status")
    list_filter = ("status",)


@admin.register(MarginReconciliation)
class MarginReconciliationAdmin(ReadOnly):
    list_display = ("ts", "session_date", "local_total", "broker_total", "diff_pct", "within_tolerance")


@admin.register(ModelRollout)
class ModelRolloutAdmin(ReadOnly):
    list_display = ("model_version", "stage", "is_current", "backtest_expectancy", "ci_low", "ci_high", "stage_started_at", "created_by")
    list_filter = ("stage",)


@admin.register(DeploymentState)
class DeploymentStateAdmin(ReadOnly):
    list_display = ("phase", "entered_at", "entry_signed_by")


@admin.register(PhaseGate)
class PhaseGateAdmin(ReadOnly):
    list_display = ("phase", "key", "label", "automatic", "passed", "passed_at", "passed_by")
    list_filter = ("phase", "passed", "automatic")


@admin.register(PhaseSignoff)
class PhaseSignoffAdmin(ReadOnly):
    list_display = ("ts", "phase", "kind", "risk_owner", "note")

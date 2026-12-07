from django.contrib import admin

from .models import Backtest, Decision, Experiment, ForecastRun, MLStudy, ResearchRun, RiskProfile, SessionForecast, StrategyVersion


@admin.register(ResearchRun)
class ResearchRunAdmin(admin.ModelAdmin):
    list_display = ("id", "market", "status", "budget", "seed", "created_at", "finished_at")
    list_filter = ("market", "status")
    readonly_fields = [f.name for f in ResearchRun._meta.fields]


@admin.register(Experiment)
class ExperimentAdmin(admin.ModelAdmin):
    list_display = ("id", "market", "family", "status", "score", "trial_number", "created_at")
    list_filter = ("market", "status", "family")
    readonly_fields = [f.name for f in Experiment._meta.fields]

    def has_delete_permission(self, request, obj=None):
        return False  # permanent research record


@admin.register(StrategyVersion)
class StrategyVersionAdmin(admin.ModelAdmin):
    list_display = ("id", "market", "family", "version", "status", "approved_by", "approved_at")
    list_filter = ("market", "status", "family")
    readonly_fields = ("spec", "spec_hash", "experiment", "previous", "approved_by", "approved_at", "created_at")


@admin.register(Decision)
class DecisionAdmin(admin.ModelAdmin):
    list_display = ("id", "symbol", "signal", "session_date", "entry", "stop", "target1", "forecast_t1", "outcome", "created_at")
    list_filter = ("market", "signal", "outcome")
    search_fields = ("symbol",)


admin.site.register(RiskProfile)


@admin.register(ForecastRun)
class ForecastRunAdmin(admin.ModelAdmin):
    list_display = ("id", "market", "universe", "status", "as_of", "created_at", "finished_at")
    list_filter = ("market", "status", "universe")
    readonly_fields = [f.name for f in ForecastRun._meta.fields]


@admin.register(SessionForecast)
class SessionForecastAdmin(admin.ModelAdmin):
    list_display = ("as_of", "symbol", "call", "tier", "prob_up", "close", "entry", "stop", "target", "actual_return", "correct", "plan_net_return")
    list_filter = ("market", "call", "tier")
    search_fields = ("symbol",)
    readonly_fields = [f.name for f in SessionForecast._meta.fields]

    def has_delete_permission(self, request, obj=None):
        return False  # the forecast record is kept for scoring


@admin.register(MLStudy)
class MLStudyAdmin(admin.ModelAdmin):
    list_display = ("id", "market", "kind", "status", "started_by", "created_at", "finished_at")
    list_filter = ("market", "kind", "status")
    readonly_fields = [f.name for f in MLStudy._meta.fields]


@admin.register(Backtest)
class BacktestAdmin(admin.ModelAdmin):
    list_display = ("id", "market", "family", "symbols", "start", "end", "status", "seconds", "user", "created_at")
    list_filter = ("market", "family", "status")
    readonly_fields = [f.name for f in Backtest._meta.fields]

"""Read-only Django admin views, visible to superusers only (staff admins don't see this app)."""

from django.contrib import admin

from .models import Prediction, PredictionEvaluation, PredictionRun


class SuperuserReadOnly(admin.ModelAdmin):
    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PredictionRun)
class PredictionRunAdmin(SuperuserReadOnly):
    list_display = ("as_of", "market", "source", "stocks", "created", "skipped", "created_at")


@admin.register(Prediction)
class PredictionAdmin(SuperuserReadOnly):
    list_display = ("as_of", "symbol", "model", "horizon", "direction", "prob_up", "entry_price")
    list_filter = ("model", "horizon", "direction", "market")
    search_fields = ("symbol",)
    date_hierarchy = "as_of"


@admin.register(PredictionEvaluation)
class PredictionEvaluationAdmin(SuperuserReadOnly):
    list_display = ("prediction", "exit_date", "actual_return", "correct", "first_hit", "evaluated_at")
    list_filter = ("correct", "first_hit")

from django.contrib import admin

from .models import BrokerConnection, LiveOrder


@admin.register(BrokerConnection)
class BrokerConnectionAdmin(admin.ModelAdmin):
    list_display = ("user", "broker", "market", "environment", "status", "live_trading", "max_order_value", "last_sync_at")
    list_filter = ("broker", "status", "live_trading", "environment")
    search_fields = ("user__email", "account_id")
    # Credentials are encrypted and never shown.
    exclude = ("secrets",)
    readonly_fields = ("snapshot", "connected_at", "last_sync_at", "live_enabled_at", "created_at", "last_error")


@admin.register(LiveOrder)
class LiveOrderAdmin(admin.ModelAdmin):
    list_display = ("created_at", "connection", "symbol", "side", "order_type", "qty", "reference_value", "status", "broker_order_id")
    list_filter = ("status", "side")
    readonly_fields = [f.name for f in LiveOrder._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

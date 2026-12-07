from django.contrib import admin

from .models import ChargeSchedule, Order, OrderEvent


@admin.register(ChargeSchedule)
class ChargeScheduleAdmin(admin.ModelAdmin):
    list_display = ("name", "segment", "effective_from", "is_active", "reviewed_by", "created_at")
    list_filter = ("is_active", "segment")


class OrderEventInline(admin.TabularInline):
    model = OrderEvent
    extra = 0
    can_delete = False
    readonly_fields = ("ts", "type", "data")

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "symbol", "side", "order_type", "product", "qty", "price", "status", "session_date", "created_at")
    list_filter = ("status", "side", "order_type", "product")
    search_fields = ("id", "symbol", "user__email", "client_order_id")
    readonly_fields = [f.name for f in Order._meta.fields]
    inlines = [OrderEventInline]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

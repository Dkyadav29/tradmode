from django.contrib import admin

from .models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("ts", "action", "user", "target", "ip")
    list_filter = ("action",)
    search_fields = ("target", "user__email")
    readonly_fields = ("ts", "user", "action", "target", "data", "ip")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

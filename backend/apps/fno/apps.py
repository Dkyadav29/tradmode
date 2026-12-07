from django.apps import AppConfig


class FnoAppConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.fno"
    label = "fno"
    verbose_name = "Live F&O execution (BRD v2.0)"

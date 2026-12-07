from django.contrib import admin
from django.urls import include, path, re_path

from apps.core.views import spa_index

admin.site.site_header = "TrdoMode administration"
admin.site.site_title = "TrdoMode admin"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", include("apps.core.urls")),
    path("api/v1/", include("apps.accounts.urls")),
    path("api/v1/", include("apps.marketdata.urls")),
    path("api/v1/", include("apps.trading.urls")),
    path("api/v1/", include("apps.brokers.urls")),
    path("api/v1/quant/", include("apps.quant.urls")),
    path("api/v1/fno/", include("apps.fno.urls")),
    path("api/v1/admin/ai-monitor/", include("apps.aimonitor.urls")),
    # Anything else is a client-side route of the React app (served from ../dist).
    re_path(r"^(?!api/|admin/|static/).*$", spa_index),
]

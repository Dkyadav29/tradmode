from django.urls import path

from . import heartbeat_views as hb
from . import views

urlpatterns = [
    path("health", views.health, name="health"),
    # System heartbeat (Super Admin): the nightly pipeline live, its log, its history, and "run now"
    path("admin/heartbeat/status", hb.StatusView.as_view(), name="heartbeat-status"),
    path("admin/heartbeat/log", hb.LogView.as_view(), name="heartbeat-log"),
    path("admin/heartbeat/history", hb.HistoryView.as_view(), name="heartbeat-history"),
    path("admin/heartbeat/learning", hb.LearningView.as_view(), name="heartbeat-learning"),
    path("admin/heartbeat/learning/export", hb.LearningExportView.as_view(), name="heartbeat-learning-export"),
    path("admin/heartbeat/ask", hb.AskView.as_view(), name="heartbeat-ask"),
    path("admin/heartbeat/run", hb.RunView.as_view(), name="heartbeat-run"),
]

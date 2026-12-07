from django.urls import path

from . import views

urlpatterns = [
    path("summary", views.SummaryView.as_view(), name="aimonitor-summary"),
    path("predictions", views.PredictionsView.as_view(), name="aimonitor-predictions"),
    path("stocks", views.StocksView.as_view(), name="aimonitor-stocks"),
    path("runs", views.RunsView.as_view(), name="aimonitor-runs"),
    path("export", views.ExportView.as_view(), name="aimonitor-export"),
    path("live-check", views.LiveCheckView.as_view(), name="aimonitor-live-check"),
    path("live-check/export", views.LiveCheckExportView.as_view(), name="aimonitor-live-check-export"),
    path("learning", views.LearningView.as_view(), name="aimonitor-learning"),
    path("learning/upload", views.LearningUploadView.as_view(), name="aimonitor-learning-upload"),
    path("learning/export", views.LearningExportView.as_view(), name="aimonitor-learning-export"),
]

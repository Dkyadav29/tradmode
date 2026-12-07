from django.urls import path

from . import forecast_views as FV
from . import ml_views as MV
from . import views

urlpatterns = [
    path("overview", views.OverviewView.as_view(), name="quant-overview"),
    path("runs", views.RunsView.as_view(), name="quant-runs"),
    path("runs/<int:run_id>", views.RunDetailView.as_view(), name="quant-run"),
    path("experiments", views.ExperimentsView.as_view(), name="quant-experiments"),
    path("experiments/<int:exp_id>", views.ExperimentDetailView.as_view(), name="quant-experiment"),
    path("strategies", views.StrategiesView.as_view(), name="quant-strategies"),
    path("strategies/<int:sv_id>/<str:action>", views.StrategyActionView.as_view(), name="quant-strategy-action"),
    path("decision/<str:symbol>", views.DecisionView.as_view(), name="quant-decision"),
    path("scan", views.ScanView.as_view(), name="quant-scan"),
    path("calibration", views.CalibrationView.as_view(), name="quant-calibration"),
    path("allocation", views.AllocationView.as_view(), name="quant-allocation"),
    path("backtests", views.BacktestsView.as_view(), name="quant-backtests"),
    path("backtests/<int:bt_id>", views.BacktestDetailView.as_view(), name="quant-backtest"),
    path("evidence", views.EvidenceView.as_view(), name="quant-evidence"),
    path("risk", views.RiskProfileView.as_view(), name="quant-risk"),
    path("forecast", FV.ForecastView.as_view(), name="quant-forecast"),
    path("forecast/runs", FV.ForecastRunView.as_view(), name="quant-forecast-runs"),
    path("forecast/<str:symbol>", FV.ForecastDetailView.as_view(), name="quant-forecast-detail"),
    path("ml/catalog", MV.MLCatalogView.as_view(), name="quant-ml-catalog"),
    path("ml/studies", MV.MLStudiesView.as_view(), name="quant-ml-studies"),
    path("ml/studies/<int:study_id>", MV.MLStudyDetailView.as_view(), name="quant-ml-study"),
]

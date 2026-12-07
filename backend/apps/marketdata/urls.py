from django.urls import path

from . import views

urlpatterns = [
    path("market/bootstrap", views.BootstrapView.as_view(), name="market-bootstrap"),
    path("markets", views.MarketsView.as_view(), name="markets"),
    path("market/status", views.MarketStatusView.as_view(), name="market-status"),
    path("market/latest", views.MarketLatestView.as_view(), name="market-latest"),
    path("stream", views.StreamView.as_view(), name="stream"),
    path("intraday/<str:symbol>", views.IntradayBarsView.as_view(), name="intraday-bars"),
    path("news", views.NewsView.as_view(), name="news"),
    path("instruments", views.InstrumentsView.as_view(), name="instruments"),
    path("market/series/<str:symbol>", views.SeriesView.as_view(), name="market-series"),
    path("market/minutes/<str:symbol>", views.MinutesView.as_view(), name="market-minutes"),
    path("quotes", views.QuotesView.as_view(), name="quotes"),
    path("candles/<str:symbol>", views.CandlesView.as_view(), name="candles"),
    path("admin/market/status", views.DataStatusView.as_view(), name="admin-market-status"),
    path("admin/market/sync", views.SyncView.as_view(), name="admin-market-sync"),
]

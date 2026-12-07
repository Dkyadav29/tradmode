from django.urls import path

from . import views

urlpatterns = [
    path("orders", views.OrdersView.as_view(), name="orders"),
    path("orders/<str:order_id>", views.OrderDetailView.as_view(), name="order-detail"),
    path("portfolio", views.PortfolioView.as_view(), name="portfolio"),
    path("portfolio/history", views.PortfolioHistoryView.as_view(), name="portfolio-history"),
    path("charges/estimate", views.ChargesEstimateView.as_view(), name="charges-estimate"),
    path("journal", views.JournalListView.as_view(), name="journal"),
    path("journal/<str:order_id>", views.JournalDetailView.as_view(), name="journal-detail"),
]

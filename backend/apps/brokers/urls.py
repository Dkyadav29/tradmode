from django.urls import path

from . import views

urlpatterns = [
    path("brokers/catalog", views.CatalogView.as_view(), name="brokers-catalog"),
    path("brokers", views.ConnectionsView.as_view(), name="brokers"),
    path("brokers/callback/<str:broker>", views.CallbackView.as_view(), name="brokers-callback"),
    path("brokers/<int:pk>", views.ConnectionDetailView.as_view(), name="broker-detail"),
    path("brokers/<int:pk>/login", views.LoginUrlView.as_view(), name="broker-login"),
    path("brokers/<int:pk>/sync", views.SyncView.as_view(), name="broker-sync"),
    path("brokers/<int:pk>/live", views.LiveSettingsView.as_view(), name="broker-live"),
    path("brokers/<int:pk>/orders", views.LiveOrdersView.as_view(), name="broker-orders"),
    path("brokers/<int:pk>/orders/<str:broker_order_id>", views.LiveOrderCancelView.as_view(), name="broker-order-cancel"),
]

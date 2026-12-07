from django.urls import path

from . import views

urlpatterns = [
    path("auth/register", views.RegisterView.as_view(), name="auth-register"),
    path("auth/login", views.LoginView.as_view(), name="auth-login"),
    path("auth/refresh", views.RefreshView.as_view(), name="auth-refresh"),
    path("auth/logout", views.LogoutView.as_view(), name="auth-logout"),
    path("auth/password", views.ChangePasswordView.as_view(), name="auth-password"),
    path("me", views.MeView.as_view(), name="me"),
    path("account/reset", views.ResetAccountView.as_view(), name="account-reset"),
    path("settings/risk", views.RiskSettingsView.as_view(), name="settings-risk"),
    path("settings/charges", views.ChargeSettingsView.as_view(), name="settings-charges"),
    path("settings/preferences", views.PreferencesView.as_view(), name="settings-preferences"),
]

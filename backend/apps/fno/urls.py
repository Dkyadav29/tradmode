from django.urls import path

from . import views

urlpatterns = [
    path("status", views.StatusView.as_view(), name="fno-status"),
    path("config", views.ConfigView.as_view(), name="fno-config"),
    path("vetoes", views.VetoesView.as_view(), name="fno-vetoes"),
    path("contracts", views.ContractsView.as_view(), name="fno-contracts"),
    path("registrations", views.RegistrationsView.as_view(), name="fno-registrations"),
    path("killswitch", views.KillSwitchView.as_view(), name="fno-killswitch"),
    path("evaluate", views.EvaluateView.as_view(), name="fno-evaluate"),
    path("submit", views.SubmitView.as_view(), name="fno-submit"),
    path("records", views.RecordsView.as_view(), name="fno-records"),
    path("records/verify", views.RecordsVerifyView.as_view(), name="fno-records-verify"),
    path("events", views.EventsView.as_view(), name="fno-events"),
    path("rollouts", views.RolloutsView.as_view(), name="fno-rollouts"),
    path("rollouts/<int:pk>/<str:action>", views.RolloutActionView.as_view(), name="fno-rollout-action"),
    path("phases", views.PhasesView.as_view(), name="fno-phases"),
    path("exits", views.ExitsView.as_view(), name="fno-exits"),
]

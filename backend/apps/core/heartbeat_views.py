"""Super Admin-only API for the System heartbeat page (the nightly pipeline, live).

Every endpoint requires an authenticated superuser; anyone else gets 403 and the attempt is audited, the same rule as
AI Model Monitoring. Starting a run spawns scripts/nightly/run_all.ps1 detached from the web server, exactly as the
scheduled task does, and is audited with its arguments.
"""
from django.http import HttpResponse
from rest_framework import status as http
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.audit import audit

from . import heartbeat as HB


class IsSuperAdmin(BasePermission):
    message = "The system heartbeat is available to the Super Admin only."

    def has_permission(self, request, view):
        ok = bool(request.user and request.user.is_authenticated and request.user.is_superuser)
        if request.user and request.user.is_authenticated and not ok:
            audit("heartbeat.denied", request=request, target=request.path[:128])
        return ok


class SuperAdminView(APIView):
    permission_classes = [IsAuthenticated, IsSuperAdmin]


class StatusView(SuperAdminView):
    def get(self, request):
        return Response(HB.status())


class LogView(SuperAdminView):
    def get(self, request):
        try:
            lines = int(request.query_params.get("lines", 300))
        except ValueError:
            lines = 300
        return Response(HB.log_tail(lines))


class HistoryView(SuperAdminView):
    def get(self, request):
        return Response({"runs": HB.history()})


class LearningView(SuperAdminView):
    def get(self, request):
        return Response(HB.learning_state((request.query_params.get("market") or "IN").upper()))


class LearningExportView(SuperAdminView):
    """The whole memory as a file: ?format=xlsx (default) or json."""

    def perform_content_negotiation(self, request, force=False):
        return super().perform_content_negotiation(request, force=True)

    def get(self, request):
        market = (request.query_params.get("market") or "IN").upper()
        fmt = (request.query_params.get("format") or "xlsx").lower()
        if fmt not in ("xlsx", "json"):
            return Response({"error": "format must be xlsx or json"}, status=http.HTTP_400_BAD_REQUEST)
        data, ctype, name = HB.learning_export(market, fmt)
        audit("heartbeat.memory_export", request=request, target=name)
        resp = HttpResponse(data, content_type=ctype)
        resp["Content-Disposition"] = f'attachment; filename="{name}"'
        return resp


class AskView(SuperAdminView):
    """Talk to the system brain: {question} in, an answer read from the database out (no language model)."""

    def post(self, request):
        from . import brain_talk

        q = str((request.data or {}).get("question", ""))[:500]
        market = str((request.data or {}).get("market") or "IN").upper()
        alts = [str(a)[:500] for a in ((request.data or {}).get("alternatives") or [])][:4]
        out = brain_talk.ask(q, market, alternatives=alts)
        audit("heartbeat.ask", request=request, target=out.get("intent", "")[:64], data={"q": q[:200]})
        return Response(out)


class RunView(SuperAdminView):
    def post(self, request):
        opts = request.data if isinstance(request.data, dict) else {}
        try:
            result = HB.start_run(opts)
        except HB.RunInProgress as e:
            return Response({"error": str(e), "code": "run_in_progress"}, status=http.HTTP_409_CONFLICT)
        except ValueError as e:
            return Response({"error": str(e), "code": "bad_options"}, status=http.HTTP_400_BAD_REQUEST)
        except (FileNotFoundError, OSError) as e:
            return Response({"error": f"Could not start the nightly script: {e}", "code": "launch_failed"}, status=http.HTTP_500_INTERNAL_SERVER_ERROR)
        audit("heartbeat.run", request=request, target="run_all.ps1", data={"args": result["args"], "pid": result["pid"]})
        return Response(result, status=http.HTTP_202_ACCEPTED)

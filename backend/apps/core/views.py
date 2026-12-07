from django.conf import settings
from django.db import connection
from django.http import FileResponse, HttpResponse
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response


@api_view(["GET"])
@permission_classes([AllowAny])
@throttle_classes([])
def health(request):
    """Liveness + database check for load balancers and uptime monitors."""
    db_ok = True
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
    except Exception:  # pragma: no cover - reported, not raised
        db_ok = False
    return Response({"status": "ok" if db_ok else "degraded", "database": db_ok, "time": timezone.now().isoformat()}, status=200 if db_ok else 503)


def spa_index(request, *args, **kwargs):
    """Serve the built React app for client-side routes."""
    index = settings.FRONTEND_DIST / "index.html"
    if index.exists():
        resp = FileResponse(open(index, "rb"), content_type="text/html")
        resp["Cache-Control"] = "no-cache"
        return resp
    return HttpResponse(
        "<h1>TrdoMode API</h1><p>The frontend build was not found. Run <code>npm run build</code> in the repository root, "
        "or use the Vite dev server (<code>npm run dev</code>) during development.</p><p>API: <a href='/api/v1/health'>/api/v1/health</a></p>",
        content_type="text/html",
    )

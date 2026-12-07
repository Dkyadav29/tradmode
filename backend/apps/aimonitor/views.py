"""Super Admin-only API for AI prediction tracking and model monitoring.

Every endpoint requires an authenticated user with is_superuser=True. Anyone else — including
admins (is_staff) — gets 403 Forbidden, and the attempt is written to the audit log.
"""

import csv
import io
from datetime import date

from django.http import FileResponse, HttpResponse
from django.utils import timezone
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.audit import audit
from apps.marketdata.calendar import is_trading_day, market_session
from apps.quant import live_tracker as LT
from apps.quant import learning as LN
from rest_framework.parsers import FormParser, MultiPartParser

from . import metrics as M
from .models import Prediction, PredictionRun


class IsSuperAdmin(BasePermission):
    message = "AI model monitoring is available to the Super Admin only."

    def has_permission(self, request, view):
        ok = bool(request.user and request.user.is_authenticated and request.user.is_superuser)
        if request.user and request.user.is_authenticated and not ok:
            audit("aimonitor.denied", request=request, target=request.path[:128])
        return ok


class SuperAdminView(APIView):
    permission_classes = [IsAuthenticated, IsSuperAdmin]


def _qs(request):
    return M.filtered(Prediction.objects.all(), request.query_params)


def _row(p: dict) -> dict:
    return {
        "id": p["id"], "asOf": p["as_of"].isoformat(), "symbol": p["symbol"], "model": p["model"], "horizon": p["horizon"],
        "direction": p["direction"], "probUp": p["prob_up"], "median": p["median"], "p10": p["p10"], "p90": p["p90"],
        "entry": p["entry_price"], "stopLoss": p["stop_loss"], "target": p["target"],
        "status": "PENDING" if p["evaluation__correct"] is None else "COMPLETED",
        "exitDate": p["evaluation__exit_date"].isoformat() if p["evaluation__exit_date"] else None,
        "exitPrice": p["evaluation__exit_price"], "actualReturn": p["evaluation__actual_return"],
        "signedReturn": p["evaluation__signed_return"], "correct": p["evaluation__correct"],
        "stopHit": p["evaluation__stop_hit"], "targetHit": p["evaluation__target_hit"], "firstHit": p["evaluation__first_hit"],
        "insideRange": p["evaluation__inside_range"],
        "evaluatedAt": p["evaluation__evaluated_at"].isoformat() if p["evaluation__evaluated_at"] else None,
    }


ROW_FIELDS = ("id", "as_of", "symbol", "model", "horizon", "direction", "prob_up", "median", "p10", "p90", "entry_price", "stop_loss", "target",
              "evaluation__exit_date", "evaluation__exit_price", "evaluation__actual_return", "evaluation__signed_return",
              "evaluation__correct", "evaluation__stop_hit", "evaluation__target_hit", "evaluation__first_hit",
              "evaluation__inside_range", "evaluation__evaluated_at")


class SummaryView(SuperAdminView):
    """Model-wise metrics (overall and per 5/10/20-session horizon), health and comparison."""

    def get(self, request):
        return Response(M.dashboard(_qs(request)) | {"generatedAt": timezone.now().isoformat()})


class PredictionsView(SuperAdminView):
    """Prediction history with its evaluation, newest first. Paged with ?page=&pageSize=."""

    def get(self, request):
        qs = _qs(request).order_by("-as_of", "symbol", "model", "horizon")
        size = max(1, min(500, int(request.query_params.get("pageSize", 100))))
        page = max(1, int(request.query_params.get("page", 1)))
        total = qs.count()
        rows = [_row(p) for p in qs.values(*ROW_FIELDS)[(page - 1) * size: page * size]]
        return Response({"count": total, "page": page, "pageSize": size, "results": rows})


class StocksView(SuperAdminView):
    """Stock-wise performance for the current filters (choose a model/horizon to compare like with like)."""

    def get(self, request):
        return Response({"results": M.by_stock(_qs(request))})


class RunsView(SuperAdminView):
    """Recording history: one row per import of forecasts."""

    def get(self, request):
        return Response([{"id": r.pk, "market": r.market, "asOf": r.as_of.isoformat(), "source": r.source, "createdAt": r.created_at.isoformat(),
                          "stocks": r.stocks, "created": r.created, "skipped": r.skipped} for r in PredictionRun.objects.all()[:200]])


EXPORT_COLS = [("asOf", "Forecast date"), ("symbol", "Symbol"), ("model", "Model"), ("horizon", "Horizon (sessions)"), ("direction", "Direction"),
               ("probUp", "Chance up"), ("median", "Median return"), ("p10", "Range low (10%)"), ("p90", "Range high (90%)"),
               ("entry", "Entry"), ("stopLoss", "Stop-loss"), ("target", "Target"), ("status", "Status"), ("exitDate", "Exit date"),
               ("exitPrice", "Exit price"), ("actualReturn", "Actual return"), ("signedReturn", "Return following the call"),
               ("correct", "Correct"), ("stopHit", "Stop hit"), ("targetHit", "Target hit"), ("firstHit", "First hit"), ("insideRange", "Inside range")]
SUMMARY_COLS = [("total", "Predictions"), ("up", "UP"), ("down", "DOWN"), ("completed", "Completed"), ("pending", "Pending"),
                ("correct", "Correct"), ("incorrect", "Incorrect"), ("accuracy", "Accuracy"), ("baselineAccuracy", "Baseline accuracy"),
                ("edge", "Edge vs baseline"), ("pValue", "Luck chance"), ("avgActualReturn", "Avg actual return"),
                ("avgSignedReturn", "Avg return following calls"), ("winRate", "Win rate"), ("lossRate", "Loss rate"),
                ("profitFactor", "Profit factor"), ("maxDrawdown", "Max drawdown"), ("stopHitPct", "Stop-loss hit %"),
                ("targetHitPct", "Target hit %"), ("rangeCoverage", "Inside 10–90% range")]
MAX_EXPORT_ROWS = 200_000


class ExportView(SuperAdminView):
    """?format=csv|xlsx plus the same filters. xlsx has a summary sheet, a model×horizon sheet and the predictions."""

    def perform_content_negotiation(self, request, force=False):
        # DRF treats ?format= as a renderer name and 404s on csv/xlsx; this view builds its own file response.
        return super().perform_content_negotiation(request, force=True)

    def get(self, request):
        fmt = (request.query_params.get("format") or "xlsx").lower()
        qs = _qs(request).order_by("-as_of", "symbol", "model", "horizon")
        rows = [_row(p) for p in qs.values(*ROW_FIELDS)[:MAX_EXPORT_ROWS]]
        stamp = timezone.localtime().strftime("%Y%m%d-%H%M")
        audit("aimonitor.export", request=request, target=fmt, data={"rows": len(rows), "filters": dict(request.query_params.items())})
        if fmt == "csv":
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow([h for _, h in EXPORT_COLS])
            for r in rows:
                w.writerow([r[k] for k, _ in EXPORT_COLS])
            resp = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
            resp["Content-Disposition"] = f'attachment; filename="ai-predictions-{stamp}.csv"'
            return resp
        from openpyxl import Workbook

        dash = M.dashboard(qs)
        wb = Workbook()
        ws = wb.active
        ws.title = "Model summary"
        ws.append(["Model", "Health", "Why"] + [h for _, h in SUMMARY_COLS])
        for m in dash["models"]:
            ws.append([m["label"], m["health"]["label"], m["health"]["reason"]] + [m["overall"].get(k) for k, _ in SUMMARY_COLS])
        ws2 = wb.create_sheet("By horizon")
        ws2.append(["Model", "Horizon"] + [h for _, h in SUMMARY_COLS])
        for m in dash["models"]:
            for h, s in m["byHorizon"].items():
                ws2.append([m["label"], h] + [s.get(k) for k, _ in SUMMARY_COLS])
        ws3 = wb.create_sheet("Predictions")
        ws3.append([h for _, h in EXPORT_COLS])
        for r in rows:
            ws3.append([r[k] for k, _ in EXPORT_COLS])
        ws4 = wb.create_sheet("Comparison")
        for k, v in dash["comparison"].items():
            ws4.append([k, ", ".join(v) if isinstance(v, list) else v])
        for sheet in (ws, ws2, ws3):
            sheet.freeze_panes = "B2"
        buf = io.BytesIO()
        wb.save(buf)
        resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        resp["Content-Disposition"] = f'attachment; filename="ai-model-monitoring-{stamp}.xlsx"'
        return resp


def _session_from(value, market: str) -> date:
    try:
        return LT.parse_session(value or None, market)
    except ValueError:
        raise ValueError("date must be YYYY-MM-DD")


class LiveCheckView(SuperAdminView):
    """Picks check: did each stock the system said to BUY for a session reach its price, and if not why.

    GET  ?date=YYYY-MM-DD  -> the background job's state plus the latest saved report for that session (null until a run exists).
    POST {date}            -> run the check now in the background (one at a time; about half a minute). Poll GET afterwards.
    The report is written by apps.quant.live_tracker, the same code as `manage.py track_live_picks`; nothing is stored in the database.
    """

    def get(self, request):
        market = (request.query_params.get("market") or "IN").upper()
        try:
            session = _session_from(request.query_params.get("date"), market)
        except ValueError as e:
            return Response({"error": str(e), "detail": str(e)}, status=400)
        return Response({
            "session": session.isoformat(), "market": market, "isTradingDay": is_trading_day(session, market),
            "marketState": market_session(market=market)["state"], "defaultSession": LT.default_session(market).isoformat(),
            "job": LT.job_status(), "report": LT.latest_report(session),
            "hasExcel": LT.xlsx_path(session).exists(),
        })

    def post(self, request):
        market = (request.data.get("market") or "IN").upper()
        try:
            session = _session_from(request.data.get("date"), market)
        except ValueError as e:
            return Response({"error": str(e), "detail": str(e)}, status=400)
        if not is_trading_day(session, market):
            msg = f"{session} is not a trading session; pick a trading day."
            return Response({"error": msg, "detail": msg}, status=400)
        try:
            job = LT.start_background(market, session, user=request.user)
        except RuntimeError as e:
            return Response({"error": str(e), "detail": str(e)}, status=409)
        audit("aimonitor.livecheck.start", request=request, target=session.isoformat(), data={"market": market})
        return Response({"session": session.isoformat(), "job": job}, status=202)


class LiveCheckExportView(SuperAdminView):
    """The Excel written by the last run for ?date= (run the check first)."""

    def perform_content_negotiation(self, request, force=False):
        return super().perform_content_negotiation(request, force=True)

    def get(self, request):
        market = (request.query_params.get("market") or "IN").upper()
        try:
            session = _session_from(request.query_params.get("date"), market)
        except ValueError as e:
            return Response({"error": str(e), "detail": str(e)}, status=400)
        path = LT.xlsx_path(session)
        if not path.exists():
            msg = f"No picks check has been run for {session} yet. Run the check first, then download."
            return Response({"error": msg, "detail": msg}, status=404)
        audit("aimonitor.livecheck.export", request=request, target=session.isoformat())
        return FileResponse(open(path, "rb"), as_attachment=True, filename=path.name,
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# --------------------------------------------------------------------------- self-learning plan loop (apps.quant.learning)
def _learning_session(value) -> date | None:
    return date.fromisoformat(str(value)[:10]) if value else None


def _plan_json(plan: dict) -> dict:
    rows = []
    for r in plan["rows"]:
        st = r.get("stockRecord") or None
        rows.append({**{k: v for k, v in r.items() if k != "stockRecord"},
                     "stockRecord": {"filled": st["filled"], "plans": st["plans"], "winRate": st["winRate"], "winCI": st["winCI"], "avgNet": st["avgNet"]} if st else None,
                     "riskPct": (1 - r["stop"] / r["entry"]) if r["entry"] else None, "rewardPct": (r["target"] / r["entry"] - 1) if r["entry"] else None})
    return {"session": plan["session"].isoformat(), "asOf": plan["asOf"].isoformat(), "rows": rows, "verified": plan.get("verified", 0)}


class LearningView(SuperAdminView):
    """Tomorrow's plan with memory: entry / stop-loss / take-profit per stock, self-verified after the session, learned from.

    GET  ?session=YYYY-MM-DD -> the plan stored for that session (default: the latest one), the memory it was made from, the job state.
    POST {forecast?: bool, verifyOnly?: bool} -> run verify -> learn -> plan in the background (one at a time). Poll GET afterwards.
    """

    def get(self, request):
        market = (request.query_params.get("market") or "IN").upper()
        try:
            session = _learning_session(request.query_params.get("session"))
        except ValueError as e:
            return Response({"error": str(e), "detail": str(e)}, status=400)
        sessions = LN.sessions_with_plans(market)
        next_session = LN.plan_session(market)[1]
        if session is None:
            session = date.fromisoformat(sessions[0]["session"]) if sessions else next_session
        plan = LN.plan_rows(market, session)
        mem = plan["memory"] if plan else LN.memory(market, before=session)
        return Response({
            "session": session.isoformat(), "market": market, "isTradingDay": is_trading_day(session, market),
            "nextSession": next_session.isoformat(), "lastCompleted": LN.last_completed_session(market).isoformat(),
            "sessions": sessions, "job": LN.job_status(), "memory": LN.memory_summary(mem),
            "plan": _plan_json(plan) if plan else None, "hasExcel": LN.xlsx_path(session).exists(), "rules": LN.RULES_TEXT,
        })

    def post(self, request):
        market = (request.data.get("market") or "IN").upper()
        forecast, verify_only = bool(request.data.get("forecast")), bool(request.data.get("verifyOnly"))
        try:
            job = LN.start_background(market, user=request.user, forecast=forecast, verify_only=verify_only)
        except RuntimeError as e:
            return Response({"error": str(e), "detail": str(e)}, status=409)
        audit("aimonitor.learning.run", request=request, data={"market": market, "forecast": forecast, "verifyOnly": verify_only})
        return Response({"job": job}, status=202)


class LearningUploadView(SuperAdminView):
    """Upload a plan as Excel or CSV (the 'Tomorrow plan' sheet layout: Stock, Entry, Stop loss, Take profit; Call and Session optional).
    Rows are stored in the memory for the session (form field `session`, else the sheet's own date); the loop then verifies them if the
    session has closed and rewrites the Excel. A plan already verified is never changed."""
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        market = (request.data.get("market") or "IN").upper()
        f = request.FILES.get("file")
        if not f:
            msg = "Attach an .xlsx or .csv file."
            return Response({"error": msg, "detail": msg}, status=400)
        if f.size > 5 * 1024 * 1024:
            msg = "The file is over 5 MB; upload only the plan sheet."
            return Response({"error": msg, "detail": msg}, status=400)
        parsed = LN.parse_upload(f.read(), f.name)
        # the sheet's own session (title line, Session column, file name) wins; the form's `session` is the fallback
        try:
            session = date.fromisoformat(parsed["sessionHint"]) if parsed["sessionHint"] else None
            if session is None:
                in_rows = {r["session"] for r in parsed["rows"] if r.get("session")}
                session = in_rows.pop() if len(in_rows) == 1 else None
            if session is None:
                session = _learning_session(request.data.get("session"))
        except ValueError as e:
            return Response({"error": str(e), "detail": str(e)}, status=400)
        if session is None:
            msg = "Which session is this plan for? Pick the date above, or keep the sheet's title line or a Session column."
            return Response({"error": msg, "detail": msg, "parseErrors": parsed["errors"]}, status=400)
        result = LN.import_plan(market, session, parsed["rows"], user=request.user)
        result["errors"] = parsed["errors"] + result["errors"]
        result["filename"] = f.name
        audit("aimonitor.learning.upload", request=request, target=session.isoformat(),
              data={"file": f.name, "rows": result["rows"], "added": result["added"], "updated": result["updated"], "skipped": result["skipped"]})
        result["job"] = None
        if result["added"] or result["updated"] or result["unchanged"]:
            try:
                result["job"] = LN.start_background(market, user=request.user, verify_only=True, session=session)
            except RuntimeError as e:
                result["errors"].append(str(e))
        return Response(result)


class LearningExportView(SuperAdminView):
    """The plan Excel for ?session= (default: the latest plan). Run the loop or upload first."""

    def perform_content_negotiation(self, request, force=False):
        return super().perform_content_negotiation(request, force=True)

    def get(self, request):
        market = (request.query_params.get("market") or "IN").upper()
        try:
            session = _learning_session(request.query_params.get("session"))
        except ValueError as e:
            return Response({"error": str(e), "detail": str(e)}, status=400)
        if session is None:
            sessions = LN.sessions_with_plans(market)
            session = date.fromisoformat(sessions[0]["session"]) if sessions else LN.plan_session(market)[1]
        path = LN.xlsx_path(session)
        if not path.exists():
            msg = f"No plan Excel for {session} yet. Run the loop (or upload a plan) first, then download."
            return Response({"error": msg, "detail": msg}, status=404)
        audit("aimonitor.learning.export", request=request, target=session.isoformat())
        return FileResponse(open(path, "rb"), as_attachment=True, filename=path.name,
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

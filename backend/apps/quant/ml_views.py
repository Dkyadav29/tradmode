"""ML lab API (Quant Lab → ML lab): the study catalogue, the list of studies and one study's result.

Starting a study is admin-only, like research runs; reading is open to any signed-in user. Studies are research
summaries and never affect decisions, strategies or orders.
"""

from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.audit import audit
from apps.core.exceptions import DomainError
from apps.marketdata.views import get_market

from . import studies
from .ml import CHAPTERS
from .models import MLStudy


def _study(s: MLStudy, full: bool = False) -> dict:
    d = {"id": s.pk, "market": s.market, "kind": s.kind, "params": s.params, "status": s.status, "createdAt": s.created_at.isoformat(),
         "startedAt": s.started_at.isoformat() if s.started_at else None, "finishedAt": s.finished_at.isoformat() if s.finished_at else None,
         "startedBy": s.started_by.get_username() if s.started_by else None, "progress": s.progress,
         "headline": (s.result or {}).get("headline"), "seconds": (s.result or {}).get("seconds"),
         "error": s.log.split("\n")[0] if s.status == MLStudy.Status.FAILED else ""}
    if full:
        d["result"] = s.result
    return d


class MLCatalogView(APIView):
    def get(self, request):
        return Response({"studies": studies.CATALOG, "chapters": [{"chapter": c, "title": t, "module": m} for c, t, m in CHAPTERS],
                         "isAdmin": bool(request.user.is_staff)})


class StudyStartSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=studies.KINDS)
    params = serializers.DictField(required=False, default=dict)

    def validate_params(self, value):
        clean = {}
        for k, v in value.items():
            if not isinstance(k, str) or len(k) > 32:
                raise serializers.ValidationError("Bad parameter name.")
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                clean[k] = v
            elif isinstance(v, str) and len(v) <= 200:
                clean[k] = v
            elif v is None or v == "":
                continue
            else:
                raise serializers.ValidationError(f"Parameter {k} must be a number or a short string.")
        return clean


class MLStudiesView(APIView):
    def get(self, request):
        qs = MLStudy.objects.filter(market=get_market(request)).select_related("started_by")
        kind = request.query_params.get("kind")
        if kind:
            qs = qs.filter(kind=kind)
        return Response([_study(s) for s in qs[:60]])

    def post(self, request):
        if not request.user.is_staff:
            raise PermissionDenied("Only an admin can start ML studies.")
        ser = StudyStartSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            s = studies.start(get_market(request), ser.validated_data["kind"], ser.validated_data.get("params") or {}, request.user)
        except (RuntimeError, ValueError) as e:
            raise DomainError(str(e))
        audit("quant.ml.study.start", request=request, target=str(s.pk), data={"kind": s.kind, "params": s.params})
        return Response(_study(s), status=201)


class MLStudyDetailView(APIView):
    def get(self, request, study_id: int):
        s = MLStudy.objects.filter(pk=study_id).select_related("started_by").first()
        if s is None:
            raise NotFound("Study not found.")
        return Response(_study(s, full=True))

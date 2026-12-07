import logging

from .models import AuditLog

log = logging.getLogger("trdomode.audit")


def client_ip(request) -> str | None:
    if request is None:
        return None
    fwd = request.META.get("HTTP_X_FORWARDED_FOR")
    if fwd:
        return fwd.split(",")[0].strip() or None
    return request.META.get("REMOTE_ADDR") or None


def audit(action: str, *, user=None, request=None, target: str = "", data: dict | None = None) -> None:
    if user is None and request is not None and getattr(request, "user", None) is not None and request.user.is_authenticated:
        user = request.user
    AuditLog.objects.create(user=user, action=action, target=target[:128], data=data or {}, ip=client_ip(request))
    log.info("%s user=%s target=%s", action, getattr(user, "pk", None), target)

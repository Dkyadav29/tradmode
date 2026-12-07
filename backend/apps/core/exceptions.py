"""Uniform error shape for the API: {"error": "<human message>", "details": {...}}."""

from rest_framework.exceptions import ValidationError
from rest_framework.views import exception_handler


class DomainError(Exception):
    """A business-rule rejection (e.g. insufficient cash). Returned as HTTP 422."""

    status_code = 422

    def __init__(self, message: str, code: str = "rejected"):
        super().__init__(message)
        self.message = message
        self.code = code


def _first_message(detail) -> str:
    if isinstance(detail, list) and detail:
        return _first_message(detail[0])
    if isinstance(detail, dict) and detail:
        key, value = next(iter(detail.items()))
        msg = _first_message(value)
        return msg if key in ("non_field_errors", "detail") else f"{key}: {msg}"
    return str(detail)


def api_exception_handler(exc, context):
    from rest_framework.response import Response

    if isinstance(exc, DomainError):
        return Response({"error": exc.message, "code": exc.code}, status=exc.status_code)

    response = exception_handler(exc, context)
    if response is None:
        return None
    data = response.data
    if isinstance(exc, ValidationError):
        response.data = {"error": _first_message(data), "details": data}
    elif isinstance(data, dict) and "detail" in data:
        response.data = {"error": str(data["detail"]), "code": getattr(exc, "default_code", "error")}
    else:
        response.data = {"error": _first_message(data), "details": data}
    return response

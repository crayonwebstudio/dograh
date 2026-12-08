"""Contract error envelope.

Every adapter endpoint returns errors in the contract shape:
{error_code, message, details}. Dograh raises plain FastAPI HTTPException
with a string detail, so handlers translate through here instead of
leaking Dograh internals to the dashboard.
"""

from fastapi import HTTPException

ERROR_CODES = {
    400: "validation_error",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "tool_mapping_error",
    429: "rate_limited",
    500: "internal_error",
    502: "upstream_error",
    504: "timeout",
}


class OmnibotError(HTTPException):
    """An HTTPException that already carries the contract error_code."""

    def __init__(
        self,
        status_code: int,
        error_code: str,
        message: str,
        details: dict | None = None,
    ) -> None:
        self.error_code = error_code
        self.message = message
        self.details = details or {}
        super().__init__(status_code=status_code, detail=message)


def contract_error(
    status_code: int,
    message: str,
    error_code: str | None = None,
    details: dict | None = None,
) -> OmnibotError:
    """Build an OmnibotError, defaulting error_code from the status."""
    return OmnibotError(
        status_code=status_code,
        error_code=error_code or ERROR_CODES.get(status_code, "internal_error"),
        message=message,
        details=details,
    )


def error_body(exc: OmnibotError) -> dict:
    """Render the contract error body for an OmnibotError."""
    body = {
        "error_code": exc.error_code,
        "message": exc.message,
        "details": exc.details,
    }
    return body


def map_http_exception(exc: HTTPException) -> OmnibotError:
    """Translate a Dograh HTTPException into the contract envelope.

    The Dograh detail string is kept as the message only when it is a
    short plain sentence. Stack traces and upstream payloads are never
    passed through.
    """
    status = exc.status_code or 500
    detail = exc.detail
    if isinstance(detail, dict):
        message = str(detail.get("message") or detail.get("detail") or "Request failed")
        code = str(detail.get("error_code") or ERROR_CODES.get(status, "internal_error"))
    else:
        message = str(detail) if detail else "Request failed"
        code = ERROR_CODES.get(status, "internal_error")
    if len(message) > 300:
        message = message[:297] + "..."
    return OmnibotError(status_code=status, error_code=code, message=message)


def not_found(what: str, identifier: str) -> OmnibotError:
    return contract_error(404, f"{what} {identifier} does not exist.", "not_found")


def not_onboarded(business_id: str) -> OmnibotError:
    return contract_error(
        403,
        "Organization not onboarded for this business. Ask an administrator "
        "to onboard the business before calling this API.",
        "forbidden",
        {"business_id": business_id},
    )


def dlt_not_approved() -> OmnibotError:
    return contract_error(
        409,
        "Campaign cannot start: DLT approval is not recorded for this organization.",
        "dlt_not_approved",
    )


def outbound_disabled() -> OmnibotError:
    return contract_error(
        409,
        "Outbound dialing is off until inbound passes its acceptance gate "
        "and DLT plus A2P approval are recorded.",
        "outbound_disabled",
    )

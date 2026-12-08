"""Shared helpers for OmniBot route modules."""

from datetime import datetime

from api.services.omnibot.errors import contract_error


def iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def require_business_id(body_business_id: str | None, query_business_id: str | None = None) -> str:
    business_id = body_business_id or query_business_id
    if not business_id:
        raise contract_error(400, "business_id is required.", "validation_error")
    return business_id

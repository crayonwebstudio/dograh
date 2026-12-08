"""OmniBot gap services for the Dograh fork.

Contract: ~/workspace/omnibot/docs/execution/08-api-contracts.md.
Locked decisions: ~/workspace/omnibot/docs/01-decisions-locked.md.
"""

from typing import Annotated

from fastapi import HTTPException

from api.db.models import UserModel


def resolve_organization_id(business_id: int, user: UserModel) -> int:
    """Dograh scopes by the authenticated user's organization, never by a
    business_id parameter. The path business_id must equal the caller's
    selected organization, otherwise the request is a cross-tenant access.
    """
    selected = getattr(user, "selected_organization_id", None)
    if not selected:
        raise HTTPException(status_code=400, detail="No organization selected")
    if int(business_id) != int(selected):
        raise HTTPException(
            status_code=403, detail="Business does not belong to this user"
        )
    return int(selected)


def error_body(error_code: str, message: str, details: dict | None = None) -> dict:
    """Contract error shape: {error_code, message, details}."""
    return {"error_code": error_code, "message": message, "details": details or {}}

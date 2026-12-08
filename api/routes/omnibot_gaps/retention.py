"""Retention setting (contract section 7).

Full paths once mounted under /api/v1:
GET /api/v1/businesses/{business_id}/retention
PUT /api/v1/businesses/{business_id}/retention

Auth is the adapter context (platform token plus business_id), the
same as every other contract endpoint.
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from api.db import db_client
from api.services.omnibot.auth import (
    OmnibotContext,
    get_omnibot_context_for_path,
)
from api.services.omnibot_gaps.retention import (
    default_setting,
    next_deletion_run,
    setting_to_response,
    validate_retention,
)

router = APIRouter(prefix="/businesses", tags=["omnibot-retention"])


class RetentionRequest(BaseModel):
    retention_type: str
    retention_value: int


@router.get("/{business_id}/retention", summary="Get the retention setting")
async def get_retention(
    business_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context_for_path),
):
    organization_id = ctx.organization_id
    row = await db_client.get_retention_setting(organization_id)
    response = setting_to_response(organization_id, row)
    response["business_id"] = ctx.business_id
    return response


@router.put("/{business_id}/retention", summary="Set the retention setting")
async def put_retention(
    business_id: str,
    body: RetentionRequest,
    ctx: OmnibotContext = Depends(get_omnibot_context_for_path),
):
    from datetime import UTC, datetime

    organization_id = ctx.organization_id
    validate_retention(body.retention_type, body.retention_value)
    row = await db_client.upsert_retention_setting(
        organization_id=organization_id,
        retention_type=body.retention_type,
        retention_value=body.retention_value,
        next_deletion_run=next_deletion_run(datetime.now(UTC)),
    )
    return {
        "business_id": ctx.business_id,
        "retention_type": row.retention_type,
        "retention_value": row.retention_value,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }

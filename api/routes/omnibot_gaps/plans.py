"""Plan and packs (contract section 12).

Full path once mounted under /api/v1:
GET /api/v1/businesses/{business_id}/plan.

Auth is the adapter context (platform token plus business_id), the
same as every other contract endpoint.
"""

from fastapi import APIRouter, Depends

from api.services.omnibot.auth import (
    OmnibotContext,
    get_omnibot_context_for_path,
)
from api.services.omnibot_gaps.plans import get_plan

router = APIRouter(prefix="/businesses", tags=["omnibot-plan"])


@router.get("/{business_id}/plan", summary="Plan details and available credit packs")
async def get_business_plan(
    business_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context_for_path),
):
    result = await get_plan(ctx.organization_id)
    result["business_id"] = ctx.business_id
    return result

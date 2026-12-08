"""Analytics overview (contract section 11).

Full path once mounted under /api/v1: GET /api/v1/analytics/overview.

Auth is the adapter context (platform token plus business_id), the
same as every other contract endpoint.
"""

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query

from api.services.omnibot.auth import OmnibotContext, get_omnibot_context
from api.services.omnibot_gaps.analytics import get_overview

router = APIRouter(prefix="/analytics", tags=["omnibot-analytics"])


@router.get("/overview", summary="Server-side analytics overview for one business")
async def analytics_overview(
    from_date: Optional[datetime] = Query(default=None),
    to_date: Optional[datetime] = Query(default=None),
    use_case_id: Optional[int] = Query(default=None),
    language: Optional[str] = Query(default=None),
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    overview = await get_overview(
        organization_id=ctx.organization_id,
        from_date=from_date,
        to_date=to_date,
        workflow_id=use_case_id,
        language=language,
    )
    overview["business_id"] = ctx.business_id
    return overview

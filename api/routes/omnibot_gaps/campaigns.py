"""Campaign cancel (contract section 4).

Full path once mounted under /api/v1:
POST /api/v1/campaigns/{campaign_id}/cancel.

Cancelling is final: a cancelled campaign never resumes. To retry it,
create a new campaign. The cancel pauses the runner first when the
campaign is running, then stamps cancelled_at on the campaign row.
The campaign_state enum has no cancelled value, so cancelled_at is
the marker and the adapter maps it to status "cancelled".

Auth is the adapter context (platform token plus business_id), the
same as every other contract endpoint.
"""

from fastapi import APIRouter, Depends

from api.routes.omnibot._common import iso
from api.services.omnibot import dograh_client
from api.services.omnibot.auth import OmnibotContext, get_omnibot_context
from api.services.omnibot.errors import contract_error, not_found
from api.services.omnibot.ids import parse_int_id

router = APIRouter(prefix="/campaigns", tags=["omnibot-campaigns"])


@router.post("/{campaign_id}/cancel", summary="Cancel a campaign")
async def cancel_campaign(
    campaign_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    row = await dograh_client.get_campaign(
        ctx.organization_id, parse_int_id(campaign_id, "campaign")
    )
    if row is None:
        raise not_found("campaign", campaign_id)
    if getattr(row, "cancelled_at", None):
        return {
            "campaign_id": campaign_id,
            "status": "cancelled",
            "cancelled_at": iso(row.cancelled_at),
        }
    if row.state in ("completed", "failed"):
        raise contract_error(
            409,
            f"Campaign is {row.state} and cannot be cancelled.",
            "conflict",
        )
    updated = await dograh_client.cancel_campaign_record(
        ctx.organization_id, row.id
    )
    if updated is None:
        raise not_found("campaign", campaign_id)
    return {
        "campaign_id": campaign_id,
        "status": "cancelled",
        "cancelled_at": iso(updated.cancelled_at),
    }

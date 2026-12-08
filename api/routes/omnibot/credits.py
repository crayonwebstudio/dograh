"""Credits and billing, contract section 12 (ADAPT, except plan).

Billing is owned by the external MPS service, not by Dograh. Balance
and ledger come through the MPS proxy. Purchase maps to the MPS
checkout URL and returns payment_url. Packs, Razorpay and Stripe are
BUILD and owned by another worker, so purchase accepts pack_id but
records that pack resolution is pending their work, and no pack price
is invented. The plan endpoint is BUILD and owned by another worker.

Contract fields with no Dograh source (plan_name, plan_limit,
low_credit_threshold, auto_pause_at_zero, credits_used_this_period,
calls_this_period) are returned as null, never invented. The low
credit threshold default of 50 from the contract is reported in the
notes, not as a measured value.
"""

from fastapi import APIRouter, Depends, Header, Query

from api.services.omnibot import dograh_client
from api.services.omnibot.auth import (
    OmnibotContext,
    get_omnibot_context_for_path,
    resolve_business,
)
from api.services.omnibot.pagination import paginate, parse_page_params
from api.services.omnibot.rate_limit import check_rate_limit
from pydantic import BaseModel

router = APIRouter()

MPS_TYPE_MAP = {
    "credit": "purchase",
    "purchase": "purchase",
    "debit": "usage",
    "grant": "adjustment",
    "additional_credit": "adjustment",
}


class PurchaseBody(BaseModel):
    pack_id: str | None = None


@router.get("/businesses/{business_id}/credits")
async def get_credits(
    ctx: OmnibotContext = Depends(get_omnibot_context_for_path),
):
    billing = await dograh_client.get_billing_credits(
        ctx.organization_id, ctx.user_id, page=1, limit=1
    )
    return {
        "business_id": ctx.business_id,
        "balance_credits": billing.get("remaining_credits"),
        "plan_name": None,
        "plan_limit": None,
        "low_credit_threshold": 50,
        "auto_pause_at_zero": None,
        "credits_used_this_period": billing.get("total_credits_used"),
        "calls_this_period": None,
        "notes": (
            "plan_name, plan_limit, auto_pause_at_zero and calls_this_period "
            "have no Dograh source and are null. low_credit_threshold is the "
            "contract default of 50, not a measured value."
        ),
    }


@router.get("/businesses/{business_id}/credits/transactions")
async def list_transactions(
    ctx: OmnibotContext = Depends(get_omnibot_context_for_path),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    page, page_size = parse_page_params(page, page_size)
    billing = await dograh_client.get_billing_credits(
        ctx.organization_id, ctx.user_id, page=page, limit=page_size
    )
    items = []
    for entry in billing.get("ledger_entries", []):
        items.append(
            {
                "id": str(entry.get("id")),
                "type": MPS_TYPE_MAP.get(entry.get("entry_type"), entry.get("entry_type")),
                "amount": entry.get("credits_delta"),
                "reason": entry.get("origin") or entry.get("metric_code"),
                "call_id": (
                    str(entry.get("workflow_run_id"))
                    if entry.get("workflow_run_id")
                    else None
                ),
                "created_at": entry.get("created_at"),
            }
        )
    total = billing.get("total_count", len(items))
    return paginate(items, total, page, page_size)


@router.post("/businesses/{business_id}/credits/purchase")
async def purchase_credits(
    business_id: str,
    body: PurchaseBody,
    authorization: str | None = Header(default=None, alias="Authorization"),
):
    ctx = await resolve_business(business_id, authorization)
    await check_rate_limit(ctx.business_id)
    checkout_url = await dograh_client.create_purchase_url(
        ctx.organization_id, ctx.user_id
    )
    return {
        "id": None,
        "status": "pending",
        "payment_url": checkout_url,
        "pack_id": body.pack_id,
        "notes": (
            "Pack resolution is pending the BUILD worker: Dograh has no pack "
            "concept, only the MPS checkout URL, so no pack price is applied here."
        ),
    }

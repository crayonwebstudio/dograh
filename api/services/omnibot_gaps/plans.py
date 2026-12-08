"""Credits plan and packs (contract section 12).

Packs are configuration, read from the PlanPack model, never hardcoded in
code. The table is seeded with an empty list: milan supplies pack prices.
Plan name, limit, price and features have no Dograh source (billing is
owned by the external MPS service and OrganizationModel quota fields are
deprecated), so they are returned as null or empty with a note, never
invented.

Purchase with Razorpay/Stripe is out of scope for this pass. The adapter
worker's purchase endpoint returns the MPS checkout URL
(POST /api/v1/organizations/usage/mps-credits/purchase-url in Dograh)
until packs and Razorpay/Stripe are wired. This endpoint is what the
dashboard reads packs from.
"""

from typing import Any, Dict, List, Optional

from api.db import db_client

PLAN_NOTES = [
    "available_packs comes from the omnibot_plan_packs table, which is empty until milan supplies pack prices.",
    "plan_name, plan_limit, price and features have no Dograh source and are null or empty, not invented.",
    "Purchase is out of scope here: the adapter purchase endpoint returns the MPS checkout URL until Razorpay/Stripe are wired.",
]


async def get_plan(organization_id: int) -> Dict[str, Any]:
    packs = await db_client.list_plan_packs(organization_id)
    return {
        "business_id": str(organization_id),
        "plan_name": None,
        "plan_limit": None,
        "price": None,
        "currency": "INR",
        "billing_period": None,
        "features": [],
        "available_packs": [
            {
                "pack_id": pack.pack_id,
                "credits": pack.credits,
                "price": pack.price,
                "currency": pack.currency,
            }
            for pack in packs
        ],
        "notes": list(PLAN_NOTES),
    }

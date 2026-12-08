"""DLT gate for outbound campaigns.

Single source of truth: the DltApproval table, read through
api.services.omnibot_gaps.dlt.check_dlt_gate. The dlt_approved boolean
on OmnibotBusiness is legacy and is no longer consulted by the gate.
Outbound stays OFF until inbound passes its gate and DLT plus A2P
approval are recorded, so the gate defaults to NOT approved.
"""

from api.db.omnibot_client import omnibot_db
from api.services.omnibot_gaps.dlt import check_dlt_gate, record_dlt_approval


async def is_dlt_approved(organization_id: int) -> bool:
    """Return True only when a DltApproval row is approved."""
    gate = await check_dlt_gate(organization_id)
    return bool(gate["approved"])


async def set_dlt_approved(business_id: str, approved: bool) -> None:
    """Record DLT approval for a business. Admin use only."""
    mapping = await omnibot_db.get_by_business_id(business_id)
    if mapping is None:
        raise ValueError(f"No business mapping for {business_id}")
    await record_dlt_approval(
        mapping.organization_id, "approved" if approved else "pending"
    )

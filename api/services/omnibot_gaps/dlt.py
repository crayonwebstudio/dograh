"""DLT / TRAI gate, DND scrub and consent proof (contract section 4).

Outbound stays OFF: no outbound dialing happens until inbound passes its
gate and DLT plus A2P declaration are approved. The gate therefore defaults
to NOT approved. A campaign start must consult check_dlt_gate; the adapter
worker owns campaign start and calls this function.

Import path for the adapter worker:
    from api.services.omnibot_gaps.dlt import check_dlt_gate
    gate = await check_dlt_gate(organization_id)
    # gate == {"approved": bool, "status": str | None, "entity_id": ...,
    #          "header": ..., "approved_at": ... | None, "note": str}
    if not gate["approved"]:
        raise a 409 conflict with error_code "dlt_not_approved".

Campaign contacts carry dnd_status, consent_source and consent_date in the
queued run's context_variables (no schema change to QueuedRunModel). A
DND-flagged contact is never dialed and never retried.
"""

from datetime import UTC, datetime
from typing import Any, Dict, List, Optional

from api.db import db_client

DND_STATUSES = {"dnd", "do_not_disturb", "blocked", "dnc"}
GATE_NOT_APPROVED_NOTE = (
    "DLT is deferred until outbound starts. No DLT approval is on file, "
    "so outbound dialing is not allowed."
)


def gate_from_record(record: Any) -> dict:
    """Pure gate evaluation from a DltApprovalModel row (or None)."""
    if record is None:
        return {
            "approved": False,
            "status": None,
            "entity_id": None,
            "header": None,
            "approved_at": None,
            "note": GATE_NOT_APPROVED_NOTE,
        }
    approved = record.status == "approved" and record.approved_at is not None
    return {
        "approved": approved,
        "status": record.status,
        "entity_id": record.entity_id,
        "header": record.header,
        "approved_at": record.approved_at.isoformat() if record.approved_at else None,
        "note": (
            ""
            if approved
            else "DLT approval is not in force for this organization."
        ),
    }


async def check_dlt_gate(organization_id: int) -> dict:
    """Return the DLT gate for an organization. Defaults to NOT approved."""
    record = await db_client.get_dlt_approval(organization_id)
    return gate_from_record(record)


async def dlt_status(organization_id: int) -> dict:
    """Alias with an explicit name for dashboard or admin callers."""
    return await check_dlt_gate(organization_id)


async def record_dlt_approval(
    organization_id: int,
    status: str,
    entity_id: Optional[str] = None,
    header: Optional[str] = None,
) -> dict:
    approved_at = datetime.now(UTC) if status == "approved" else None
    row = await db_client.upsert_dlt_approval(
        organization_id=organization_id,
        status=status,
        entity_id=entity_id,
        header=header,
        approved_at=approved_at,
    )
    return gate_from_record(row)


def scrub_contact(contact: Dict[str, Any]) -> Dict[str, Any]:
    """Attach DND scrub and consent proof fields to one campaign contact.

    Input fields (from the CSV import): phone_number, first_name, last_name,
    contact_name, email, city, company, language, plus optional dnd_status,
    consent_source, consent_date supplied by milan. A contact with no
    consent proof is kept but marked not dialable until proof is supplied.
    """
    scrubbed = dict(contact)
    dnd_status = str(contact.get("dnd_status") or "unknown").strip().lower()
    scrubbed["dnd_status"] = dnd_status
    scrubbed["consent_source"] = contact.get("consent_source")
    scrubbed["consent_date"] = contact.get("consent_date")
    scrubbed["dialable"] = is_dialable(scrubbed)
    scrubbed["never_retry"] = dnd_status in DND_STATUSES
    return scrubbed


def is_dialable(contact: Dict[str, Any]) -> bool:
    """A contact is dialable only when it is not DND-flagged and has consent
    proof (source and date). DND-flagged contacts are never dialed."""
    dnd_status = str(contact.get("dnd_status") or "unknown").strip().lower()
    if dnd_status in DND_STATUSES:
        return False
    if not contact.get("consent_source") or not contact.get("consent_date"):
        return False
    return True


def filter_dialable_contacts(contacts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return only dialable contacts, each scrubbed. DND contacts are dropped
    here and must never be re-queued by a retry pass."""
    return [scrub_contact(c) for c in contacts if is_dialable(scrub_contact(c))]


async def set_recording_disclosure(run_id: int, disclosed: bool) -> None:
    """Record on the run that the caller was told the call is recorded."""
    await db_client.set_run_recording_disclosure(run_id, disclosed)

"""Campaigns, contract section 4 (ADAPT, except cancel).

Dograh campaigns are close in shape but differ in source, schedule,
retry and state vocabulary, and there is no cancel and no DLT gate.
Cancel is BUILD and owned by another worker.

Create translates the inline contacts array into a CSV source upload
for Dograh and returns the contract import_report. Start enforces the
DLT gate and never starts outbound dialing: outbound stays OFF until
inbound passes its gate and DLT plus A2P approval are recorded, so a
start with DLT approved still returns 409 outbound_disabled and the
runner is never invoked.
"""

import csv
import io
import re
import uuid

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel, Field

from api.routes.omnibot._common import iso
from api.services.omnibot import dograh_client
from api.services.omnibot.auth import (
    OmnibotContext,
    get_omnibot_context,
    resolve_business,
)
from api.services.omnibot.dlt import is_dlt_approved
from api.services.omnibot.errors import (
    contract_error,
    dlt_not_approved,
    not_found,
    outbound_disabled,
)
from api.services.omnibot.ids import parse_int_id, str_id
from api.services.omnibot.pagination import paginate, parse_page_params
from api.services.omnibot.rate_limit import check_rate_limit

router = APIRouter()

CSV_COLUMNS = [
    "phone_number",
    "first_name",
    "last_name",
    "contact_name",
    "email",
    "city",
    "company",
    "language",
]

STARTABLE_STATES = ("created", "syncing")
PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")

WEEKDAY_NUMBERS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


class ContactIn(BaseModel):
    phone_number: str
    first_name: str | None = None
    last_name: str | None = None
    contact_name: str | None = None
    email: str | None = None
    city: str | None = None
    company: str | None = None
    language: str | None = None


class RetryPolicyIn(BaseModel):
    no_answer_attempts: int | None = None
    busy_attempts: int | None = None
    carrier_failure_attempts: int | None = None
    retry_delay_minutes: int | None = None


class CampaignCreate(BaseModel):
    business_id: str
    use_case_id: str
    name: str
    contacts: list[ContactIn] = Field(default_factory=list)
    schedule_enabled: bool = False
    schedule_days: list[str] | None = None
    schedule_time_start: str | None = None
    schedule_time_end: str | None = None
    schedule_timezone: str | None = None
    scheduled_for: str | None = None
    concurrency: int = 1
    retry_policy: RetryPolicyIn | None = None


def _shape(row: dict, business_id: str, dialed: int = 0) -> dict:
    cancelled_at = row.get("cancelled_at")
    status = (
        "cancelled"
        if cancelled_at
        else dograh_client.map_campaign_state(row.get("state", ""))
    )
    return {
        "id": str_id(row.get("id")),
        "business_id": business_id,
        "use_case_id": str_id(row.get("workflow_id")),
        "name": row.get("name"),
        "status": status,
        "total_numbers": row.get("total_rows"),
        "dialed": dialed if dialed else row.get("processed_rows", 0),
        "answered": None,
        "completed": None,
        "created_at": row.get("created_at"),
        "cancelled_at": cancelled_at,
    }


def _build_csv(contacts: list[ContactIn]) -> tuple[bytes, dict]:
    """Validate contacts, dedupe by phone, build CSV and import report."""
    total_rows = len(contacts)
    seen: set[str] = set()
    valid: list[dict] = []
    invalid_rows: list[dict] = []
    duplicates_removed = 0
    for index, contact in enumerate(contacts, start=1):
        phone = (contact.phone_number or "").strip()
        if not PHONE_RE.match(phone):
            invalid_rows.append(
                {"row": index, "reason": "phone_number is not E.164"}
            )
            continue
        if phone in seen:
            duplicates_removed += 1
            continue
        seen.add(phone)
        valid.append({column: getattr(contact, column) or "" for column in CSV_COLUMNS})
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    writer.writerows(valid)
    report = {
        "total_rows": total_rows,
        "imported": len(valid),
        "skipped": len(invalid_rows) + duplicates_removed,
        "duplicates_removed": duplicates_removed,
        "invalid_rows": invalid_rows,
    }
    return buffer.getvalue().encode("utf-8"), report


def _retry_config(policy: RetryPolicyIn | None) -> dict | None:
    if policy is None:
        return None
    attempts = [
        value
        for value in (
            policy.no_answer_attempts,
            policy.busy_attempts,
            policy.carrier_failure_attempts,
        )
        if value is not None
    ]
    return {
        "enabled": True,
        "max_retries": max(attempts) if attempts else 2,
        "retry_delay_seconds": (policy.retry_delay_minutes or 30) * 60,
        "retry_on_busy": policy.busy_attempts is not None,
        "retry_on_no_answer": policy.no_answer_attempts is not None,
        "retry_on_voicemail": True,
    }


def _schedule_config(body: CampaignCreate) -> dict | None:
    if not body.schedule_enabled:
        return None
    days = body.schedule_days or []
    slots = []
    for day in days:
        number = WEEKDAY_NUMBERS.get(day.lower())
        if number is None:
            continue
        slots.append(
            {
                "day_of_week": number,
                "start_time": body.schedule_time_start or "09:00",
                "end_time": body.schedule_time_end or "18:00",
            }
        )
    if not slots:
        return None
    return {
        "enabled": True,
        "timezone": body.schedule_timezone or "UTC",
        "slots": slots,
    }


@router.get("/campaigns")
async def list_campaigns(
    ctx: OmnibotContext = Depends(get_omnibot_context),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    page, page_size = parse_page_params(page, page_size)
    rows = await dograh_client.list_campaigns(ctx.organization_id)
    items = [
        _shape(dograh_client.campaign_to_dict(row), ctx.business_id)
        for row in rows
    ]
    if status:
        items = [item for item in items if item["status"] == status]
    start = (page - 1) * page_size
    return paginate(items[start : start + page_size], len(items), page, page_size)


@router.get("/campaigns/{campaign_id}")
async def get_campaign(
    campaign_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    row = await dograh_client.get_campaign(
        ctx.organization_id, parse_int_id(campaign_id, "campaign")
    )
    if row is None:
        raise not_found("campaign", campaign_id)
    runs = await dograh_client.get_campaign_runs(
        ctx.organization_id, row.id
    )
    contacts = []
    for run in runs:
        initial = getattr(run, "initial_context", None) or {}
        gathered = getattr(run, "gathered_context", None) or {}
        contacts.append(
            {
                "contact_id": str_id(getattr(run, "id", None)),
                "phone_number": initial.get("phone_number")
                or initial.get("caller_number"),
                "name": initial.get("contact_name"),
                "status": getattr(run, "state", None),
                "outcome": gathered.get("mapped_call_disposition"),
                "attempts": None,
                "last_called_at": iso(getattr(run, "created_at", None)),
            }
        )
    result = _shape(dograh_client.campaign_to_dict(row), ctx.business_id)
    result["contacts"] = contacts
    return result


@router.post("/campaigns", status_code=201)
async def create_campaign(
    body: CampaignCreate,
    authorization: str | None = Header(default=None, alias="Authorization"),
):
    ctx = await resolve_business(body.business_id, authorization)
    await check_rate_limit(ctx.business_id)
    if body.concurrency < 1 or body.concurrency > 10:
        raise contract_error(
            400, "concurrency must be between 1 and 10.", "validation_error"
        )
    workflow_id = parse_int_id(body.use_case_id, "use case")
    workflow = await dograh_client.get_workflow(ctx.organization_id, workflow_id)
    if workflow is None:
        raise not_found("use case", body.use_case_id)
    if ctx.user_id is None:
        raise contract_error(
            403,
            "No Dograh user is linked to this business, so a campaign cannot be created.",
            "forbidden",
        )
    csv_bytes, report = _build_csv(body.contacts)
    if report["imported"] == 0:
        raise contract_error(
            400, "No valid contacts were provided.", "validation_error"
        )
    key = f"campaigns/{ctx.organization_id}/{uuid.uuid4()}.csv"
    ok = await dograh_client.upload_bytes(key, csv_bytes)
    if not ok:
        raise contract_error(
            500, "Failed to upload the campaign contact file.", "internal_error"
        )
    row = await dograh_client.create_campaign_record(
        ctx.organization_id,
        ctx.user_id,
        body.name,
        workflow_id,
        key,
        _retry_config(body.retry_policy),
        body.concurrency,
        _schedule_config(body),
    )
    result = _shape(dograh_client.campaign_to_dict(row), ctx.business_id)
    result["status"] = "draft"
    result["import_report"] = report
    return result


@router.post("/campaigns/{campaign_id}/start")
async def start_campaign(
    campaign_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    row = await dograh_client.get_campaign(
        ctx.organization_id, parse_int_id(campaign_id, "campaign")
    )
    if row is None:
        raise not_found("campaign", campaign_id)
    if getattr(row, "cancelled_at", None):
        raise contract_error(
            409,
            "Campaign is cancelled and cannot be started.",
            "conflict",
        )
    if row.state not in STARTABLE_STATES:
        raise contract_error(
            409,
            f"Campaign is {row.state} and cannot be started.",
            "conflict",
        )
    if not await is_dlt_approved(ctx.organization_id):
        raise dlt_not_approved()
    if (row.total_rows or 0) == 0:
        raise contract_error(
            409,
            "Campaign cannot start with zero imported contacts.",
            "conflict",
        )
    # Outbound dialing stays OFF even with DLT approval, until inbound
    # passes its acceptance gate. The runner is never invoked here.
    raise outbound_disabled()


@router.post("/campaigns/{campaign_id}/pause")
async def pause_campaign(
    campaign_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    row = await dograh_client.get_campaign(
        ctx.organization_id, parse_int_id(campaign_id, "campaign")
    )
    if row is None:
        raise not_found("campaign", campaign_id)
    if getattr(row, "cancelled_at", None):
        raise contract_error(
            409,
            "Campaign is cancelled and cannot be paused.",
            "conflict",
        )
    await dograh_client.pause_campaign(row.id)
    updated = await dograh_client.get_campaign(ctx.organization_id, row.id)
    state = updated.state if updated is not None else row.state
    from datetime import UTC, datetime

    return {
        "campaign_id": campaign_id,
        "status": dograh_client.map_campaign_state(state),
        "paused_at": datetime.now(UTC).isoformat(),
    }

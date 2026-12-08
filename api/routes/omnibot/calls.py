"""Calls, contract section 1 (ADAPT).

Dograh has no calls resource. A call is a WorkflowRunModel row, reached
org-wide through the usage history. Transcript turns are reconstructed
from the transcript text file in S3, and the response says so honestly.
Fields Dograh does not store (language, sentiment, classification,
carrier, voice_id, credits_used, handover_flag) are returned as null,
never invented.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, Query

from api.services.omnibot import dograh_client
from api.services.omnibot.auth import OmnibotContext, get_omnibot_context
from api.services.omnibot.errors import contract_error, not_found
from api.services.omnibot.ids import parse_int_id, str_id
from api.services.omnibot.pagination import paginate, parse_page_params
from api.services.omnibot.transcript import (
    parse_transcript_text,
    reconstruct_fallback_events,
    reconstruct_tool_calls,
)

router = APIRouter()


def _call_from_run(run: dict, business_id: str) -> dict:
    usage = run.get("usage_info") or {}
    duration = run.get("call_duration_seconds")
    if duration is None:
        duration = int(round(usage.get("call_duration_seconds", 0) or 0))
    return {
        "id": str_id(run.get("id")),
        "business_id": business_id,
        "use_case_id": str_id(run.get("workflow_id")),
        "direction": run.get("call_type"),
        "phone_number": run.get("phone_number"),
        "carrier": None,
        "language": None,
        "voice_id": None,
        "start": run.get("created_at"),
        "end": None,
        "duration_seconds": duration,
        "outcome": run.get("disposition") or run.get("state"),
        "handover_flag": None,
        "recording_s3_key": run.get("recording_url"),
        "fallback_applied": None,
        "summary": None,
        "sentiment": None,
        "classification": None,
        "credits_used": None,
        "campaign_id": str_id(run.get("campaign_id")),
    }


@router.get("/calls")
async def list_calls(
    ctx: OmnibotContext = Depends(get_omnibot_context),
    direction: str | None = Query(default=None),
    language: str | None = Query(default=None),
    outcome: str | None = Query(default=None),
    use_case_id: str | None = Query(default=None),
    campaign_id: str | None = Query(default=None),
    from_date: str | None = Query(default=None),
    to_date: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    """List calls for one business, newest first.

    Dograh usage history has no direction, language or outcome
    parameters, so direction and outcome are filtered here from the run
    fields. Language is not stored per run in Dograh, so a language
    filter cannot narrow the list and is accepted but not applied.
    """
    page, page_size = parse_page_params(page, page_size)
    start = datetime.fromisoformat(from_date) if from_date else None
    end = datetime.fromisoformat(to_date) if to_date else None
    payload = await dograh_client.list_usage_runs(
        ctx.organization_id, start=start, end=end, page=page, limit=page_size
    )
    calls = []
    for run in payload.get("runs", []):
        if direction and run.get("call_type") != direction:
            continue
        if outcome and (run.get("disposition") or run.get("state")) != outcome:
            continue
        if use_case_id and str(run.get("workflow_id")) != use_case_id:
            continue
        if campaign_id and str(run.get("campaign_id")) != campaign_id:
            continue
        calls.append(_call_from_run(run, ctx.business_id))
    # Filtering happens after the Dograh page, so the total is the
    # Dograh total only when no in-adapter filter was applied.
    total = payload.get("total_count", len(calls))
    if direction or outcome or use_case_id or campaign_id:
        total = len(calls)
    return paginate(calls, total, page, page_size)


@router.get("/calls/{call_id}")
async def get_call(
    call_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    """One call with detail.

    Transcript turns are reconstructed from the transcript text file,
    never native rows. Fallback events and tool calls are reconstructed
    from the run logs JSON, only where the logs carry them.
    """
    run_id = parse_int_id(call_id, "call")
    run = await dograh_client.get_workflow_run(ctx.organization_id, run_id)
    if run is None:
        raise not_found("call", call_id)
    call = _call_from_run(run, ctx.business_id)
    transcript_key = run.get("transcript_url")
    turns: list[dict] = []
    reconstructed = True
    if transcript_key:
        text = await dograh_client.download_text(transcript_key)
        turns, reconstructed = parse_transcript_text(text, call_id)
    call["transcript"] = turns
    call["transcript_reconstructed"] = reconstructed
    call["transcript_source"] = (
        "transcript text file in storage, parsed into turns"
        if transcript_key
        else "no transcript file stored for this call"
    )
    call["tool_calls"] = reconstruct_tool_calls(run.get("logs"), call_id)
    call["fallback_events"] = reconstruct_fallback_events(run.get("logs"), call_id)
    gathered = run.get("gathered_context") or {}
    annotations = run.get("annotations") or {}
    transfer = gathered.get("transfer") or annotations.get("transfer")
    call["transfer"] = transfer
    call["workflow_name"] = run.get("workflow_name")
    call["logs_available"] = bool(run.get("logs"))
    return call


@router.get("/calls/{call_id}/recording")
async def get_call_recording(
    call_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    """Signed recording URL, 900 second expiry, dashboard playback only."""
    run_id = parse_int_id(call_id, "call")
    run = await dograh_client.get_workflow_run(ctx.organization_id, run_id)
    if run is None:
        raise not_found("call", call_id)
    key = run.get("recording_url")
    if not key:
        extra = run.get("extra") or {}
        key = extra.get("bot_recording_url") or extra.get("user_recording_url")
    if not key:
        raise contract_error(
            404, "No recording is stored for this call.", "not_found"
        )
    url = await dograh_client.get_signed_url(key, expires_in=900)
    if not url:
        raise contract_error(
            500, "Failed to generate a signed recording URL.", "internal_error"
        )
    from datetime import UTC, timedelta

    expires_at = (datetime.now(UTC) + timedelta(seconds=900)).isoformat()
    return {"call_id": call_id, "recording_url": url, "expires_at": expires_at}

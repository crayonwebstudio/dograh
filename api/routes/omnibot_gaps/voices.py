"""Voice records, cloning and voice test (contract section 3).

Full paths once mounted under /api/v1:
POST /api/v1/voices, POST /api/v1/voices/clone,
DELETE /api/v1/voices/{voice_id}, POST /api/v1/voices/{voice_id}/test.
GET /api/v1/voices (the list) lives in the adapter router
(api/routes/omnibot/voices.py), which unions persisted records with
the provider catalog; this file owns only the record endpoints.

Auth is the adapter context (platform token plus business_id), the
same as every other contract endpoint.
"""

from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field

from api.db import db_client
from api.services.omnibot.auth import (
    OmnibotContext,
    get_omnibot_context,
    resolve_business,
)
from api.services.omnibot.rate_limit import check_rate_limit
from api.services.omnibot_gaps.constants import CONTRACT_LANGUAGES, VOICE_PROVIDERS
from api.services.omnibot_gaps.voices import (
    ProviderNotSupportedError,
    create_clone_record,
    test_voice,
)

router = APIRouter(prefix="/voices", tags=["omnibot-voices"])


class CreateVoiceRequest(BaseModel):
    business_id: str
    provider: str
    voice_id: Optional[str] = Field(default=None, description="Provider voice id to paste")
    name: str
    language: str


class VoiceTestRequest(BaseModel):
    text: str
    language: str


def _voice_response(row, business_id: str) -> dict:
    return {
        "id": row.voice_id,
        "business_id": business_id,
        "provider": row.provider,
        "voice_id": row.provider_voice_id,
        "name": row.name,
        "language": row.language,
        "cloned_flag": row.cloned_flag,
        "consent_record_id": row.consent_record_id,
        "status": row.status,
    }


@router.post("", summary="Create a voice record (stock voice, or pasted cloned voice id)")
async def create_voice(
    body: CreateVoiceRequest,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
):
    ctx = await resolve_business(body.business_id, authorization)
    await check_rate_limit(ctx.business_id)
    organization_id = ctx.organization_id
    if body.provider not in VOICE_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": "Provider must be sarvam or elevenlabs.",
                "details": {"provider": body.provider},
            },
        )
    if body.language not in CONTRACT_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": "Language must be one of hi, en, gu, de.",
                "details": {"language": body.language},
            },
        )
    # A pasted provider voice id is the first cloning path: an already
    # cloned ElevenLabs voice id, accepted without a provider call.
    pasted = bool(body.voice_id)
    row = await db_client.create_voice_record(
        organization_id=organization_id,
        provider=body.provider,
        name=body.name,
        language=body.language,
        provider_voice_id=body.voice_id,
        cloned_flag=pasted,
        status="ready",
    )
    return _voice_response(row, ctx.business_id)


@router.post("/clone", summary="Create a cloned voice from a sample file")
async def clone_voice(
    business_id: str = Form(...),
    name: str = Form(...),
    language: str = Form(...),
    provider: str = Form(...),
    consent_confirmed: bool = Form(...),
    consent_statement: str = Form(...),
    sample: UploadFile = File(...),
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
):
    ctx = await resolve_business(business_id, authorization)
    await check_rate_limit(ctx.business_id)
    organization_id = ctx.organization_id
    # A request with only a file name and no file is rejected.
    if sample is None or not sample.filename:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": "A sample audio file is required, not only a file name.",
                "details": {},
            },
        )
    if not consent_confirmed:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": "Consent must be confirmed to clone a voice.",
                "details": {},
            },
        )
    if not consent_statement or not consent_statement.strip():
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": "A consent statement is required to clone a voice.",
                "details": {},
            },
        )
    content = await sample.read()
    if not content:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": "The sample audio file is empty.",
                "details": {},
            },
        )
    try:
        result = await create_clone_record(
            organization_id=organization_id,
            provider=provider,
            name=name,
            language=language,
            filename=sample.filename,
            content=content,
            consent_statement=consent_statement,
        )
        result["business_id"] = ctx.business_id
        return result
    except ProviderNotSupportedError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "error_code": "validation_error",
                "message": str(exc),
                "details": {"provider": provider},
            },
        ) from exc


@router.delete("/{voice_id}", summary="Delete a voice")
async def delete_voice(
    voice_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    organization_id = ctx.organization_id
    deleted = await db_client.delete_voice_record(voice_id, organization_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": "not_found",
                "message": "Voice not found.",
                "details": {},
            },
        )
    from datetime import UTC, datetime

    return {
        "voice_id": voice_id,
        "deleted": True,
        "deleted_at": datetime.now(UTC).isoformat(),
    }


@router.post("/{voice_id}/test", summary="Test a cloned voice on a sample sentence")
async def test_cloned_voice(
    voice_id: str,
    body: VoiceTestRequest,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    return await test_voice(ctx.organization_id, voice_id, body.text, body.language)

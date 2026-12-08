"""Single-call delete (contract section 1).

Full path once mounted under /api/v1: POST /api/v1/calls/{call_id}/delete.
Deletion order: S3 recording, transcript object, then the call record
(soft delete). A call on legal hold is never deleted.

Auth is the adapter context (platform token plus business_id), the
same as every other contract endpoint.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from api.services.omnibot.auth import OmnibotContext, get_omnibot_context
from api.services.omnibot_gaps.retention import (
    LegalHoldError,
    StorageDeleteError,
    delete_call,
)
from api.services.storage import storage_fs

router = APIRouter(prefix="/calls", tags=["omnibot-calls"])


class DeleteCallRequest(BaseModel):
    reason: Optional[str] = None


@router.post("/{call_id}/delete", summary="Delete one call under the retention rules")
async def delete_one_call(
    call_id: int,
    body: DeleteCallRequest,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    organization_id = ctx.organization_id
    try:
        return await delete_call(
            organization_id, call_id, storage_fs, reason=body.reason
        )
    except LegalHoldError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "conflict",
                "message": str(exc),
                "details": {},
            },
        ) from exc
    except StorageDeleteError as exc:
        raise HTTPException(
            status_code=500,
            detail={
                "error_code": "internal_error",
                "message": str(exc),
                "details": {},
            },
        ) from exc

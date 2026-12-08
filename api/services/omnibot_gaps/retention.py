"""Retention (contract section 7) and single-call delete (contract section 1).

Deletion order, always: S3 recording, transcript rows (here the transcript
storage object, since Dograh stores transcripts as files, not rows), then
the call record (soft delete: deleted_at set, storage keys cleared).
A call on legal hold is never deleted.

Dograh's BaseFileSystem has no delete method, so object deletion goes
through the concrete backend: MinIO SDK remove_object, or aioboto3
delete_object for S3. If the backend cannot delete, the run is NOT marked
deleted and the failure is reported, so a purge never claims a deletion
that did not happen.
"""

import asyncio
from datetime import UTC, datetime, time, timedelta
from typing import Any, Dict, List, Optional

from loguru import logger

from api.db import db_client
from api.services.omnibot_gaps.constants import (
    RETENTION_DEFAULT_TYPE,
    RETENTION_DEFAULT_VALUE,
    RETENTION_MAX_CALLS,
    RETENTION_MAX_DAYS,
    RETENTION_MIN_VALUE,
)


class LegalHoldError(Exception):
    """The call is on legal hold and must not be deleted."""


class StorageDeleteError(Exception):
    """A storage object could not be deleted."""


def validate_retention(retention_type: str, retention_value: int) -> None:
    from fastapi import HTTPException

    if retention_type not in ("days", "call_count"):
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": "retention_type must be days or call_count.",
                "details": {"retention_type": retention_type},
            },
        )
    maximum = RETENTION_MAX_DAYS if retention_type == "days" else RETENTION_MAX_CALLS
    if retention_value < RETENTION_MIN_VALUE or retention_value > maximum:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": f"retention_value must be between 1 and {maximum}.",
                "details": {"retention_value": retention_value},
            },
        )


def default_setting(organization_id: int) -> dict:
    return {
        "business_id": str(organization_id),
        "retention_type": RETENTION_DEFAULT_TYPE,
        "retention_value": RETENTION_DEFAULT_VALUE,
        "oldest_call_kept": None,
        "next_deletion_run": next_deletion_run(datetime.now(UTC)).isoformat(),
    }


def next_deletion_run(now: datetime) -> datetime:
    """Next daily 02:00 UTC run after `now`."""
    candidate = datetime.combine(now.date(), time(2, 0), tzinfo=UTC)
    if candidate <= now:
        candidate = candidate + timedelta(days=1)
    return candidate


def setting_to_response(organization_id: int, row: Any) -> dict:
    if row is None:
        return default_setting(organization_id)
    return {
        "business_id": str(organization_id),
        "retention_type": row.retention_type,
        "retention_value": row.retention_value,
        "oldest_call_kept": (
            row.oldest_call_kept.isoformat() if row.oldest_call_kept else None
        ),
        "next_deletion_run": (
            row.next_deletion_run.isoformat() if row.next_deletion_run else None
        ),
    }


async def delete_storage_key(storage: Any, key: str) -> bool:
    """Delete one storage object. Returns True when the object is gone."""
    if not key:
        return True
    delete_method = getattr(storage, "adelete_file", None)
    if callable(delete_method):
        return bool(await delete_method(key))
    client = getattr(storage, "client", None)
    bucket = getattr(storage, "bucket_name", None)
    if client is not None and bucket:
        # MinIO SDK client (MinioFileSystem).
        try:
            await asyncio.to_thread(client.remove_object, bucket, key)
            return True
        except Exception as exc:
            logger.error(f"MinIO delete failed for {key}: {exc}")
            return False
    session = getattr(storage, "session", None)
    if session is not None and bucket:
        # S3FileSystem (aioboto3).
        try:
            kwargs = getattr(storage, "_client_kwargs", lambda: {})()
            async with session.client("s3", **kwargs) as s3_client:
                await s3_client.delete_object(Bucket=bucket, Key=key)
            return True
        except Exception as exc:
            logger.error(f"S3 delete failed for {key}: {exc}")
            return False
    logger.warning(f"No storage delete path for backend {type(storage).__name__}")
    return False


async def delete_run_artifacts(
    storage: Any, recording_key: Optional[str], transcript_key: Optional[str]
) -> Dict[str, bool]:
    """Delete recording first, then transcript. Returns per-object results."""
    recording_deleted = await delete_storage_key(storage, recording_key or "")
    transcript_deleted = await delete_storage_key(storage, transcript_key or "")
    return {"recording_deleted": recording_deleted, "transcript_deleted": transcript_deleted}


async def delete_call(
    organization_id: int, run_id: int, storage: Any, reason: Optional[str] = None
) -> dict:
    """POST /api/v1/calls/{call_id}/delete: soft delete one run plus its
    recording and transcript, respecting legal hold."""
    from fastapi import HTTPException

    run = await db_client.get_run_for_organization(run_id, organization_id)
    if not run:
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": "not_found",
                "message": "Call not found.",
                "details": {},
            },
        )
    if run.legal_hold:
        raise LegalHoldError("Call is on legal hold and cannot be deleted.")
    if run.deleted_at is not None:
        return {
            "call_id": str(run_id),
            "deleted": True,
            "deleted_at": run.deleted_at.isoformat(),
        }
    results = await delete_run_artifacts(storage, run.recording_url, run.transcript_url)
    if not results["recording_deleted"] or not results["transcript_deleted"]:
        raise StorageDeleteError(
            "A storage object could not be deleted; the call was not deleted."
        )
    deleted = await db_client.soft_delete_run(run_id, organization_id)
    logger.info(f"Deleted call run {run_id} for org {organization_id}: {reason or ''}")
    return {
        "call_id": str(run_id),
        "deleted": True,
        "deleted_at": deleted.deleted_at.isoformat() if deleted and deleted.deleted_at else None,
    }


def runs_to_purge_days(runs: List[Any], cutoff: datetime) -> List[Any]:
    """Pure selection helper (tested): runs created before the cutoff."""
    return [run for run in runs if run.created_at < cutoff]


async def purge_organization(
    organization_id: int, storage: Any, now: Optional[datetime] = None
) -> dict:
    """Run one retention purge for one organization. Returns counts."""
    now = now or datetime.now(UTC)
    row = await db_client.get_retention_setting(organization_id)
    if row is None:
        retention_type, retention_value = RETENTION_DEFAULT_TYPE, RETENTION_DEFAULT_VALUE
    else:
        retention_type, retention_value = row.retention_type, row.retention_value
    if retention_type == "days":
        cutoff = now - timedelta(days=retention_value)
        candidates = await db_client.list_runs_older_than(
            organization_id, cutoff, limit=500
        )
    else:
        candidates = await db_client.list_runs_beyond_count(
            organization_id, retention_value, limit=500
        )
    deleted = 0
    failed = 0
    skipped_legal_hold = 0
    for run in candidates:
        if run.legal_hold:
            skipped_legal_hold += 1
            continue
        try:
            results = await delete_run_artifacts(
                storage, run.recording_url, run.transcript_url
            )
            if not results["recording_deleted"] or not results["transcript_deleted"]:
                failed += 1
                continue
            await db_client.soft_delete_run(run.id, organization_id)
            deleted += 1
        except Exception as exc:
            logger.error(f"Retention purge failed for run {run.id}: {exc}")
            failed += 1
    oldest = await db_client.oldest_kept_run_created_at(organization_id)
    await db_client.update_retention_progress(
        organization_id, oldest, next_deletion_run(now)
    )
    return {
        "organization_id": organization_id,
        "retention_type": retention_type,
        "retention_value": retention_value,
        "examined": len(candidates),
        "deleted": deleted,
        "failed": failed,
        "skipped_legal_hold": skipped_legal_hold,
        "oldest_call_kept": oldest.isoformat() if oldest else None,
        "next_deletion_run": next_deletion_run(now).isoformat(),
    }

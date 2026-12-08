"""Dograh access layer for the OmniBot adapter.

Thin async wrappers around the Dograh db clients, storage and MPS
client. Route handlers call these functions, never Dograh internals
directly, so tests can monkeypatch this module with FastAPI TestClient
and no live database is needed.

Every function takes an explicit organization_id and passes it to the
Dograh client, following the house org-scoping rule.
"""

import hashlib
import os
import tempfile
from datetime import datetime

from loguru import logger

from api.constants import DEPLOYMENT_MODE, UI_APP_URL
from api.db import db_client
from api.db.workflow_template_client import WorkflowTemplateClient
from api.services.mps_service_key_client import mps_service_key_client
from api.services.omnibot.errors import contract_error
from api.services.storage import storage_fs

# ---------------------------------------------------------------- calls


async def list_usage_runs(
    organization_id: int,
    start=None,
    end=None,
    page: int = 1,
    limit: int = 50,
    filters: list | None = None,
) -> dict:
    runs, total_count, total_tokens, total_duration = await db_client.get_usage_history(
        organization_id,
        start_date=start,
        end_date=end,
        limit=limit,
        offset=(page - 1) * limit,
        filters=filters,
        sort_by="created_at",
        sort_order="desc",
    )
    return {
        "runs": runs,
        "total_count": total_count,
        "total_dograh_tokens": total_tokens,
        "total_duration_seconds": total_duration,
        "page": page,
        "limit": limit,
    }


async def get_workflow_run(organization_id: int, run_id: int) -> dict | None:
    run = await db_client.get_workflow_run(run_id, organization_id=organization_id)
    if run is None:
        return None
    usage = run.usage_info or {}
    cost = run.cost_info or {}
    initial = run.initial_context or {}
    gathered = run.gathered_context or {}
    workflow_name = await db_client.get_workflow_name(
        run.workflow_id, organization_id=organization_id
    )
    return {
        "id": run.id,
        "workflow_id": run.workflow_id,
        "workflow_name": workflow_name,
        "name": run.name,
        "mode": run.mode,
        "state": run.state,
        "is_completed": run.is_completed,
        "call_type": run.call_type,
        "created_at": run.created_at,
        "recording_url": run.recording_url,
        "transcript_url": run.transcript_url,
        "extra": run.extra or {},
        "usage_info": usage,
        "cost_info": cost,
        "initial_context": initial,
        "gathered_context": gathered,
        "logs": run.logs or {},
        "annotations": run.annotations or {},
        "campaign_id": run.campaign_id,
        "call_duration_seconds": int(
            round(usage.get("call_duration_seconds", 0) or 0)
        ),
        "disposition": gathered.get("mapped_call_disposition"),
        "phone_number": (
            initial.get("caller_number")
            if run.call_type == "inbound"
            else initial.get("phone_number")
        ),
        "caller_number": initial.get("caller_number"),
        "called_number": initial.get("called_number") or initial.get("phone_number"),
        "charge_usd": cost.get("charge_usd"),
    }


async def download_text(key: str) -> str:
    """Download a storage object (transcript text file) and return text."""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".txt")
    tmp_path = tmp.name
    tmp.close()
    try:
        ok = await storage_fs.adownload_file(key, tmp_path)
        if not ok:
            raise contract_error(
                500, "Failed to download the transcript file.", "internal_error"
            )
        with open(tmp_path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


async def get_signed_url(key: str, expires_in: int = 900) -> str | None:
    return await storage_fs.aget_signed_url(key, expiration=expires_in)


async def upload_bytes(key: str, data: bytes) -> bool:
    return await storage_fs.acreate_file_from_bytes(key, data)


# ---------------------------------------------------------------- workflows


def _iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


async def list_workflows(organization_id: int) -> list[dict]:
    rows = await db_client.get_all_workflows_for_listing(
        organization_id=organization_id, status=None
    )
    counts = await db_client.get_workflow_run_counts([row.id for row in rows])
    return [
        {
            "id": row.id,
            "name": row.name,
            "status": row.status,
            "created_at": _iso(row.created_at),
            "total_runs": counts.get(row.id, 0),
            "folder_id": row.folder_id,
            "workflow_uuid": row.workflow_uuid,
        }
        for row in rows
    ]


async def get_workflow(organization_id: int, workflow_id: int) -> dict | None:
    workflow = await db_client.get_workflow(
        workflow_id, organization_id=organization_id
    )
    if workflow is None:
        return None
    draft = await db_client.get_draft_version(workflow_id)
    if draft:
        definition = draft.workflow_json
        configurations = draft.workflow_configurations
        version_number = draft.version_number
        version_status = draft.status
    else:
        published = workflow.released_definition
        definition = published.workflow_json if published else {}
        configurations = (
            published.workflow_configurations if published else {}
        )
        version_number = published.version_number if published else None
        version_status = published.status if published else None
    return {
        "id": workflow.id,
        "name": workflow.name,
        "status": workflow.status,
        "created_at": _iso(workflow.created_at),
        "workflow_definition": definition or {},
        "workflow_configurations": configurations or {},
        "template_context_variables": (
            draft.template_context_variables
            if draft
            else (published.template_context_variables if published else {})
        ),
        "version_number": version_number,
        "version_status": version_status,
        "workflow_uuid": workflow.workflow_uuid,
    }


async def create_workflow(
    organization_id: int, user_id: int | None, name: str, definition: dict
) -> dict:
    workflow = await db_client.create_workflow(
        name, definition, user_id, organization_id, created_via="blank"
    )
    return {
        "id": workflow.id,
        "name": workflow.name,
        "status": workflow.status,
        "created_at": _iso(workflow.created_at),
        "workflow_definition": definition,
        "workflow_uuid": workflow.workflow_uuid,
    }


async def update_workflow(
    organization_id: int,
    workflow_id: int,
    name: str | None,
    definition: dict | None,
    user_id: int | None = None,
) -> dict:
    workflow = await db_client.update_workflow(
        workflow_id,
        name,
        definition,
        None,
        None,
        user_id=user_id,
        organization_id=organization_id,
    )
    detail = await get_workflow(organization_id, workflow_id)
    detail["name"] = workflow.name
    return detail


async def save_draft(
    organization_id: int, workflow_id: int, definition: dict
) -> dict:
    draft = await db_client.save_workflow_draft(
        workflow_id, workflow_definition=definition
    )
    return {
        "version_number": draft.version_number,
        "status": draft.status,
        "published_at": _iso(draft.published_at),
    }


async def publish_workflow(organization_id: int, workflow_id: int) -> dict:
    draft = await db_client.get_draft_version(workflow_id)
    if draft is None:
        detail = await get_workflow(organization_id, workflow_id)
        if detail is None:
            raise contract_error(404, "Workflow not found.", "not_found")
        draft = await db_client.save_workflow_draft(
            workflow_id, workflow_definition=detail["workflow_definition"]
        )
    published = await db_client.publish_workflow_draft(workflow_id)
    return {
        "id": workflow_id,
        "version_number": published.version_number,
        "status": published.status,
        "published_at": _iso(published.published_at),
    }


async def get_workflow_versions(organization_id: int, workflow_id: int) -> list[dict]:
    versions = await db_client.get_workflow_versions(workflow_id)
    return [
        {
            "version_number": version.version_number,
            "status": version.status,
            "created_at": _iso(version.created_at),
            "published_at": _iso(version.published_at),
            "nodes_count": len((version.workflow_json or {}).get("nodes", [])),
        }
        for version in versions
    ]


async def list_templates() -> list[dict]:
    client = WorkflowTemplateClient()
    rows = await client.get_all_workflow_templates()
    return [
        {
            "id": row.id,
            "template_name": row.template_name,
            "template_description": row.template_description,
            "template_json": row.template_json,
            "created_at": _iso(row.created_at),
        }
        for row in rows
    ]


async def create_workflow_from_template(
    organization_id: int, user_id: int | None, template_id: int
) -> dict:
    from api.services.workflow.trigger_paths import regenerate_trigger_uuids

    client = WorkflowTemplateClient()
    template = await client.get_workflow_template(template_id)
    if template is None:
        raise contract_error(404, "Flow template not found.", "not_found")
    definition = regenerate_trigger_uuids(template.template_json or {})
    return await create_workflow(
        organization_id, user_id, template.template_name, definition
    )


# ---------------------------------------------------------------- voices


async def list_provider_voices(
    organization_id: int,
    provider: str,
    connection_uuid: str | None = None,
    language: str | None = None,
    created_by: str | None = None,
) -> list[dict]:
    """List a provider catalog. Dograh has no persisted voice records."""
    if provider == "dograh":
        result = await mps_service_key_client.get_voices(
            provider=provider,
            language=language,
            organization_id=organization_id,
            created_by=created_by,
        )
        return result.get("voices", [])
    if not connection_uuid:
        return []
    from api.services.configuration.voice_catalog import get_connection_voices

    response = await get_connection_voices(
        provider,
        organization_id,
        connection_uuid,
        language=language,
    )
    return [voice.model_dump() for voice in response.voices]


# ---------------------------------------------------------------- campaigns


_CAMPAIGN_STATE_MAP = {
    "created": "draft",
    "syncing": "pending",
    "running": "running",
    "paused": "paused",
    "completed": "completed",
    "failed": "failed",
}


def map_campaign_state(state: str) -> str:
    return _CAMPAIGN_STATE_MAP.get(state, state)


async def list_campaigns(organization_id: int) -> list[dict]:
    rows = await db_client.get_campaigns(organization_id)
    return [campaign_to_dict(row) for row in rows]


def campaign_to_dict(row) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "workflow_id": row.workflow_id,
        "state": row.state,
        "status": map_campaign_state(row.state),
        "source_type": row.source_type,
        "source_id": row.source_id,
        "total_rows": row.total_rows,
        "processed_rows": row.processed_rows,
        "failed_rows": row.failed_rows,
        "created_at": _iso(row.created_at),
        "started_at": _iso(row.started_at),
        "completed_at": _iso(row.completed_at),
        "cancelled_at": _iso(getattr(row, "cancelled_at", None)),
        "retry_config": row.retry_config,
        "max_concurrency": row.max_concurrency,
        "schedule_config": row.schedule_config,
    }


async def get_campaign(organization_id: int, campaign_id: int):
    return await db_client.get_campaign(campaign_id, organization_id)


async def get_campaign_runs(organization_id: int, campaign_id: int) -> list:
    return await db_client.get_campaign_runs(campaign_id, organization_id)


async def create_campaign_record(
    organization_id: int,
    user_id: int,
    name: str,
    workflow_id: int,
    source_id: str,
    retry_config: dict | None,
    max_concurrency: int | None,
    schedule_config: dict | None,
):
    return await db_client.create_campaign(
        name=name,
        workflow_id=workflow_id,
        source_type="csv",
        source_id=source_id,
        user_id=user_id,
        organization_id=organization_id,
        retry_config=retry_config,
        max_concurrency=max_concurrency,
        schedule_config=schedule_config,
    )


async def pause_campaign(campaign_id: int) -> None:
    from api.services.campaign.runner import campaign_runner_service

    await campaign_runner_service.pause_campaign(campaign_id)


async def cancel_campaign_record(organization_id: int, campaign_id: int):
    """Pause the runner if the campaign is running, then mark it cancelled.

    Cancelling is final: a cancelled campaign never resumes. Returns the
    updated row, or None when the campaign does not belong to the org.
    """
    from datetime import UTC, datetime

    row = await get_campaign(organization_id, campaign_id)
    if row is None:
        return None
    if getattr(row, "cancelled_at", None):
        return row
    if row.state == "running":
        await pause_campaign(row.id)
    return await db_client.update_campaign(
        row.id, cancelled_at=datetime.now(UTC)
    )


async def list_voice_records(
    organization_id: int, language=None, provider=None
) -> list:
    """Persisted OmniBot voice records (cloned and pasted voices)."""
    return await db_client.list_voice_records(
        organization_id, language=language, provider=provider
    )


# ---------------------------------------------------------------- api settings


async def list_provider_connections(organization_id: int) -> list:
    return await db_client.list_provider_connections(
        organization_id, active_only=False
    )


async def get_provider_connection(organization_id: int, connection_uuid: str):
    return await db_client.get_provider_connection(
        organization_id, connection_uuid
    )


async def update_provider_connection(
    organization_id: int,
    connection_uuid: str,
    changes: dict,
    expected_revision: int | None,
):
    return await db_client.update_provider_connection(
        organization_id,
        connection_uuid,
        changes=changes,
        expected_revision=expected_revision,
    )


async def list_http_tools(organization_id: int) -> list:
    return await db_client.get_tools_for_organization(
        organization_id, category="http_api"
    )


async def get_tool_by_uuid(organization_id: int, tool_uuid: str):
    return await db_client.get_tool_by_uuid(tool_uuid, organization_id)


async def execute_tool(tool, organization_id: int, params: dict) -> dict:
    from api.services.workflow.tools.custom_tool import execute_http_tool

    return await execute_http_tool(
        tool,
        params,
        preset_params={},
        organization_id=organization_id,
        include_request_headers=False,
    )


# ---------------------------------------------------------------- knowledge base


async def list_documents(
    organization_id: int,
    status: str | None,
    limit: int,
    offset: int,
) -> list:
    return await db_client.get_documents_for_organization(
        organization_id=organization_id,
        processing_status=status,
        limit=limit,
        offset=offset,
    )


async def get_document_by_uuid(organization_id: int, document_uuid: str):
    return await db_client.get_document_by_uuid(
        document_uuid=document_uuid, organization_id=organization_id
    )


async def create_document_record(
    organization_id: int,
    created_by: int,
    filename: str,
    file_size_bytes: int,
    file_hash: str,
    mime_type: str,
    document_uuid: str,
    custom_metadata: dict | None = None,
    source_url: str | None = None,
):
    return await db_client.create_document(
        organization_id=organization_id,
        created_by=created_by,
        filename=filename,
        file_size_bytes=file_size_bytes,
        file_hash=file_hash,
        mime_type=mime_type,
        custom_metadata=custom_metadata or {},
        document_uuid=document_uuid,
        retrieval_mode="chunked",
        source_url=source_url,
    )


async def enqueue_document_processing(
    document_id: int,
    s3_key: str,
    organization_id: int,
    created_by_provider_id: str,
) -> None:
    from api.services.knowledge_base_content import enqueue_document_processing as enqueue

    await enqueue(
        document_id=document_id,
        s3_key=s3_key,
        organization_id=organization_id,
        created_by_provider_id=created_by_provider_id,
        retrieval_mode="chunked",
    )


async def delete_document(organization_id: int, document_uuid: str) -> bool:
    return await db_client.delete_document(
        document_uuid=document_uuid, organization_id=organization_id
    )


async def search_knowledge_base(
    organization_id: int, query: str, limit: int
) -> list[dict]:
    """Vector search, mirroring the Dograh knowledge base search route.

    The embedding model is OPEN in the contract, so this uses the org's
    configured embeddings, exactly as the Dograh route does.
    """
    from api.services.configuration.ai_model_configuration import (
        apply_managed_embeddings_base_url,
        get_resolved_ai_model_configuration,
    )
    from api.services.gen_ai import build_embedding_service

    resolved = await get_resolved_ai_model_configuration(
        organization_id=organization_id
    )
    effective = resolved.effective
    embeddings_api_key = None
    embeddings_model = None
    embeddings_provider = None
    embeddings_base_url = None
    embeddings_endpoint = None
    embeddings_api_version = None
    if effective.embeddings:
        embeddings_api_key = getattr(effective.embeddings, "api_key", None)
        embeddings_model = effective.embeddings.model
        embeddings_provider = getattr(effective.embeddings, "provider", None)
        embeddings_endpoint = getattr(effective.embeddings, "endpoint", None)
        embeddings_base_url = apply_managed_embeddings_base_url(
            provider=embeddings_provider,
            base_url=getattr(effective.embeddings, "base_url", None),
        )
        embeddings_api_version = getattr(
            effective.embeddings, "api_version", None
        )
    service = await build_embedding_service(
        db_client=db_client,
        provider=embeddings_provider,
        api_key=embeddings_api_key,
        model=embeddings_model,
        base_url=embeddings_base_url,
        endpoint=embeddings_endpoint,
        api_version=embeddings_api_version,
        resolve_correlation=True,
    )
    results = await service.search_similar_chunks(
        query=query,
        organization_id=organization_id,
        limit=limit,
        document_uuids=None,
    )
    return [
        {
            "document_id": result.get("document_uuid"),
            "document_uuid": result.get("document_uuid"),
            "title": result.get("filename"),
            "snippet": (result.get("chunk_text") or "")[:500],
            "score": result.get("similarity"),
        }
        for result in results
    ]


# ---------------------------------------------------------------- billing


async def get_provider_id(organization_id: int, user_id: int | None) -> str | None:
    if user_id is None:
        return None
    user = await db_client.get_user_by_id(user_id)
    if user is None:
        return None
    return str(user.provider_id) if user.provider_id else None


async def get_billing_credits(
    organization_id: int, user_id: int | None, page: int, limit: int
) -> dict:
    """Return the MPS billing ledger for the org, OSS mode included."""
    if DEPLOYMENT_MODE == "oss":
        service_key = await mps_service_key_client.find_runtime_service_key(
            organization_id
        )
        if not service_key:
            return {
                "total_credits_used": 0.0,
                "remaining_credits": 0.0,
                "total_quota": 0.0,
                "ledger_entries": [],
                "total_count": 0,
                "page": page,
                "limit": limit,
            }
        usage = await mps_service_key_client.check_service_key_usage(service_key)
        total_used = float(usage.get("total_credits_used", 0.0))
        total_remaining = float(usage.get("remaining_credits", 0.0))
        return {
            "total_credits_used": total_used,
            "remaining_credits": total_remaining,
            "total_quota": total_used + total_remaining,
            "ledger_entries": [],
            "total_count": 0,
            "page": page,
            "limit": limit,
        }
    created_by = await get_provider_id(organization_id, user_id)
    if created_by is None:
        raise contract_error(
            500,
            "No Dograh user is linked to this business, so billing cannot be read.",
            "internal_error",
        )
    ledger = await mps_service_key_client.get_credit_ledger(
        organization_id=organization_id,
        page=page,
        limit=limit,
        created_by=created_by,
    )
    account = ledger.get("account") or {}
    entries = ledger.get("ledger_entries") or []
    balance = float(account.get("cached_balance_credits") or 0.0)
    if ledger.get("total_debits_credits") is not None:
        total_debits = float(ledger["total_debits_credits"])
    else:
        total_debits = sum(
            abs(float(entry.get("credits_delta") or 0.0))
            for entry in entries
            if float(entry.get("credits_delta") or 0.0) < 0
        )
    return {
        "total_credits_used": total_debits,
        "remaining_credits": balance,
        "total_quota": balance + total_debits,
        "account": account,
        "ledger_entries": entries,
        "total_count": int(ledger.get("total_count") or 0),
        "page": int(ledger.get("page") or page),
        "limit": int(ledger.get("limit") or limit),
    }


async def create_purchase_url(
    organization_id: int, user_id: int | None
) -> str:
    """Create the MPS checkout URL. No pack, no gateway is chosen here."""
    if DEPLOYMENT_MODE == "oss":
        session = await mps_service_key_client.create_service_key_purchase_url(
            organization_id
        )
    else:
        created_by = await get_provider_id(organization_id, user_id)
        if created_by is None:
            raise contract_error(
                500,
                "No Dograh user is linked to this business, so a purchase "
                "cannot be started.",
                "internal_error",
            )
        session = await mps_service_key_client.create_credit_purchase_url(
            organization_id=organization_id,
            created_by=created_by,
            return_url=f"{UI_APP_URL.rstrip('/')}/billing",
            billing_details={
                "source": "dograh_billing",
                "dograh_user_id": str(user_id),
                "dograh_provider_id": created_by,
            },
        )
    checkout_url = session.get("checkout_url")
    if not checkout_url:
        raise contract_error(
            502, "The billing provider returned no checkout URL.", "upstream_error"
        )
    return checkout_url


# ---------------------------------------------------------------- health


async def check_db() -> bool:
    try:
        await db_client.execute_raw_query("SELECT 1")
        return True
    except Exception as exc:
        logger.warning(f"OmniBot health DB probe failed: {exc}")
        return False


async def check_redis() -> bool:
    try:
        import redis.asyncio as aioredis

        from api.constants import REDIS_URL

        client = await aioredis.from_url(REDIS_URL, decode_responses=True)
        await client.ping()
        await client.aclose()
        return True
    except Exception as exc:
        logger.warning(f"OmniBot health Redis probe failed: {exc}")
        return False


def file_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

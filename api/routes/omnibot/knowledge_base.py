"""Knowledge base, contract section 10 (ADAPT, except assign).

Dograh knowledge base is a two-step presigned upload, not a multipart
upload, and documents are org-scoped with no per-agent assignment.
Assign is BUILD and owned by another worker.

Upload translates the contract multipart upload server-side: the file
(or text, or fetched URL content) is uploaded to storage, then the
Dograh document record is created and processing is enqueued.
"""

import uuid

import httpx
from fastapi import APIRouter, Depends, File, Form, Query, UploadFile

from api.services.omnibot import dograh_client
from api.services.omnibot.auth import OmnibotContext, get_omnibot_context
from api.services.omnibot.errors import contract_error, not_found
from api.services.omnibot.ids import str_id
from api.services.omnibot.pagination import paginate, parse_page_params

router = APIRouter()

STATUS_MAP = {
    "pending": "processing",
    "processing": "processing",
    "completed": "ready",
    "failed": "failed",
}

MIME_BY_SOURCE = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "txt": "text/plain",
}


def _source_type_of(document) -> str:
    source_url = getattr(document, "source_url", None)
    if source_url:
        return "url"
    mime = (getattr(document, "mime_type", None) or "").lower()
    if "pdf" in mime:
        return "pdf"
    if "wordprocessingml" in mime or "msword" in mime:
        return "docx"
    return "txt"


def _shape(document, business_id: str) -> dict:
    metadata = getattr(document, "custom_metadata", None) or {}
    return {
        "id": str_id(getattr(document, "document_uuid", None)),
        "business_id": business_id,
        "title": getattr(document, "filename", None),
        "source_type": _source_type_of(document),
        "language": metadata.get("language"),
        "agent_ids": [],
        "chunks_created": getattr(document, "total_chunks", 0),
        "status": STATUS_MAP.get(
            getattr(document, "processing_status", "pending"), "processing"
        ),
        "error_reason": getattr(document, "processing_error", None),
        "created_at": getattr(document, "created_at", None),
    }


@router.get("/knowledge-base/documents")
async def list_documents(
    ctx: OmnibotContext = Depends(get_omnibot_context),
    language: str | None = Query(default=None),
    status: str | None = Query(default=None),
    agent_id: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    """List documents for one business.

    Dograh has no per-agent assignment, so agent_id is accepted but
    cannot filter. Dograh list returns no true total, so total is the
    size of the returned page, and the page is the whole result.
    """
    page, page_size = parse_page_params(page, page_size)
    dograh_status = None
    if status in ("processing", "ready", "failed"):
        dograh_status = {
            "processing": "processing",
            "ready": "completed",
            "failed": "failed",
        }[status]
    rows = await dograh_client.list_documents(
        ctx.organization_id,
        status=dograh_status,
        limit=page_size,
        offset=(page - 1) * page_size,
    )
    items = [_shape(row, ctx.business_id) for row in rows]
    if language:
        items = [item for item in items if item.get("language") == language]
    return paginate(items, len(items), page, page_size)


@router.post("/knowledge-base/documents", status_code=201)
async def upload_document(
    ctx: OmnibotContext = Depends(get_omnibot_context),
    business_id: str = Form(...),
    title: str = Form(...),
    source_type: str = Form(...),
    language: str | None = Form(default=None),
    agent_ids: str | None = Form(default=None),
    file: UploadFile | None = File(default=None),
    url: str | None = Form(default=None),
    text: str | None = Form(default=None),
):
    """Upload a document, translated to the Dograh two-step flow.

    Scanned PDFs with no text layer are rejected asynchronously by
    Dograh processing (status failed); the adapter cannot detect a
    missing text layer at upload time.
    """
    if business_id != ctx.business_id:
        raise contract_error(
            400, "business_id does not match the authenticated business.", "validation_error"
        )
    if source_type not in ("pdf", "docx", "txt", "url", "text"):
        raise contract_error(
            400, f"Unknown source_type: {source_type}.", "validation_error"
        )
    document_uuid = str(uuid.uuid4())
    filename = title
    content: bytes
    mime_type = MIME_BY_SOURCE.get(source_type, "text/plain")
    source_url = None
    if source_type in ("pdf", "docx", "txt"):
        if file is None:
            raise contract_error(
                400, "A file upload is required for this source_type.", "validation_error"
            )
        content = await file.read()
        filename = file.filename or title
    elif source_type == "text":
        if not text:
            raise contract_error(
                400, "The text field is required for source_type text.", "validation_error"
            )
        content = text.encode("utf-8")
        filename = f"{title}.txt"
    else:
        if not url:
            raise contract_error(
                400, "The url field is required for source_type url.", "validation_error"
            )
        source_url = url
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                response = await client.get(url)
                response.raise_for_status()
                content = response.content
        except httpx.HTTPError as exc:
            raise contract_error(
                502, "The document URL could not be fetched.", "upstream_error"
            ) from exc
        filename = f"{title}.txt"
        mime_type = "text/plain"
    if not content:
        raise contract_error(
            400, "The uploaded document is empty.", "validation_error"
        )
    s3_key = (
        f"knowledge_base/{ctx.organization_id}/{document_uuid}/{filename}"
    )
    ok = await dograh_client.upload_bytes(s3_key, content)
    if not ok:
        raise contract_error(
            500, "Failed to upload the document to storage.", "internal_error"
        )
    document = await dograh_client.create_document_record(
        ctx.organization_id,
        ctx.user_id or 0,
        filename,
        len(content),
        dograh_client.file_sha256(content),
        mime_type,
        document_uuid,
        custom_metadata={
            "s3_key": s3_key,
            "title": title,
            "language": language,
            "source_type": source_type,
        },
        source_url=source_url,
    )
    await dograh_client.enqueue_document_processing(
        document.id,
        s3_key,
        ctx.organization_id,
        str(ctx.user_id or ""),
    )
    result = _shape(document, ctx.business_id)
    result["title"] = title
    result["source_type"] = source_type
    result["language"] = language
    result["chunks_created"] = 0
    result["status"] = "processing"
    return result


@router.get("/knowledge-base/documents/{document_id}")
async def get_document(
    document_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    document = await dograh_client.get_document_by_uuid(
        ctx.organization_id, document_id
    )
    if document is None:
        raise not_found("document", document_id)
    return _shape(document, ctx.business_id)


@router.delete("/knowledge-base/documents/{document_id}")
async def delete_document(
    document_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    document = await dograh_client.get_document_by_uuid(
        ctx.organization_id, document_id
    )
    if document is None:
        raise not_found("document", document_id)
    ok = await dograh_client.delete_document(ctx.organization_id, document_id)
    if not ok:
        raise not_found("document", document_id)
    from datetime import UTC, datetime

    return {
        "document_id": document_id,
        "deleted": True,
        "deleted_at": datetime.now(UTC).isoformat(),
    }


@router.post("/knowledge-base/search")
async def search_knowledge_base(
    body: dict,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    """Search the knowledge base. Limit is clamped to 3 per contract.

    use_case_id is accepted but not applied: Dograh documents are
    org-scoped with no per-agent assignment.
    """
    query = (body or {}).get("query")
    if not query:
        raise contract_error(400, "query is required.", "validation_error")
    limit = (body or {}).get("limit", 3)
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        raise contract_error(
            400, "limit must be an integer.", "validation_error"
        ) from None
    limit = max(1, min(limit, 3))
    results = await dograh_client.search_knowledge_base(
        ctx.organization_id, query, limit
    )
    return {
        "results": [
            {
                "document_id": result.get("document_id"),
                "title": result.get("title"),
                "snippet": result.get("snippet"),
                "score": result.get("score"),
            }
            for result in results
        ]
    }

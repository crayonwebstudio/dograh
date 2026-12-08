"""Use cases, contract section 2 (ADAPT).

A contract use case maps to a Dograh workflow. Prompt, language list,
voice, allowed tools and handover rule live inside the workflow
definition JSON and configuration JSON.
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from api.routes.omnibot._common import iso
from api.services.omnibot import dograh_client
from api.services.omnibot.auth import (
    OmnibotContext,
    get_omnibot_context,
    resolve_business,
)
from api.services.omnibot.errors import contract_error, not_found
from api.services.omnibot.ids import parse_int_id, str_id
from api.services.omnibot.pagination import paginate, parse_page_params
from api.services.omnibot.rate_limit import check_rate_limit
from api.services.omnibot.use_case_mapping import (
    build_use_case_definition,
    extract_use_case,
    merge_use_case_definition,
)
from fastapi import Header, Query

router = APIRouter()


class UseCaseCreate(BaseModel):
    business_id: str
    name: str
    type: str | None = None
    prompt: str | None = None
    languages: list[str] | None = None
    voice_id: str | None = None
    allowed_tools: list[str] | None = None
    handover_rule: str | None = None


class UseCaseUpdate(BaseModel):
    name: str | None = None
    type: str | None = None
    prompt: str | None = None
    languages: list[str] | None = None
    voice_id: str | None = None
    allowed_tools: list[str] | None = None
    handover_rule: str | None = None


def _shape(workflow: dict, business_id: str) -> dict:
    extracted = extract_use_case(
        workflow,
        workflow.get("workflow_definition") or {},
        workflow.get("workflow_configurations") or {},
    )
    return {
        "id": str_id(workflow.get("id")),
        "business_id": business_id,
        "name": workflow.get("name"),
        "type": None,
        "prompt": extracted.get("prompt"),
        "languages": extracted.get("languages") or [],
        "voice_id": extracted.get("voice_id"),
        "allowed_tools": extracted.get("allowed_tools") or [],
        "handover_rule": extracted.get("handover_rule"),
        "created_at": workflow.get("created_at"),
    }


@router.get("/use-cases")
async def list_use_cases(
    ctx: OmnibotContext = Depends(get_omnibot_context),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    page, page_size = parse_page_params(page, page_size)
    workflows = await dograh_client.list_workflows(ctx.organization_id)
    items = [_shape(workflow, ctx.business_id) for workflow in workflows]
    start = (page - 1) * page_size
    return paginate(items[start : start + page_size], len(items), page, page_size)


@router.get("/use-cases/{use_case_id}")
async def get_use_case(
    use_case_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    workflow_id = parse_int_id(use_case_id, "use case")
    workflow = await dograh_client.get_workflow(ctx.organization_id, workflow_id)
    if workflow is None:
        raise not_found("use case", use_case_id)
    return _shape(workflow, ctx.business_id)


@router.post("/use-cases", status_code=201)
async def create_use_case(
    body: UseCaseCreate,
    authorization: str | None = Header(default=None, alias="Authorization"),
):
    ctx = await resolve_business(body.business_id, authorization)
    await check_rate_limit(ctx.business_id)
    languages = body.languages or []
    definition = build_use_case_definition(
        body.name,
        body.prompt,
        languages,
        body.voice_id,
        body.allowed_tools,
        body.handover_rule,
    )
    workflow = await dograh_client.create_workflow(
        ctx.organization_id, ctx.user_id, body.name, definition
    )
    detail = await dograh_client.get_workflow(ctx.organization_id, workflow["id"])
    result = _shape(detail or workflow, ctx.business_id)
    result["created_at"] = workflow.get("created_at")
    return result


@router.put("/use-cases/{use_case_id}")
async def update_use_case(
    use_case_id: str,
    body: UseCaseUpdate,
    authorization: str | None = Header(default=None, alias="Authorization"),
    business_id: str | None = Query(default=None),
):
    ctx = await resolve_business(business_id, authorization)
    await check_rate_limit(ctx.business_id)
    workflow_id = parse_int_id(use_case_id, "use case")
    workflow = await dograh_client.get_workflow(ctx.organization_id, workflow_id)
    if workflow is None:
        raise not_found("use case", use_case_id)
    updates = body.model_dump(exclude_unset=True)
    definition = merge_use_case_definition(
        workflow.get("workflow_definition") or {}, updates
    )
    updated = await dograh_client.update_workflow(
        ctx.organization_id,
        workflow_id,
        updates.get("name"),
        definition,
        user_id=ctx.user_id,
    )
    result = _shape(updated, ctx.business_id)
    result["updated_at"] = iso(updated.get("created_at"))
    return result

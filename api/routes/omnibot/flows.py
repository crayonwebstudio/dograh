"""Flows, contract section 9 (ADAPT, plus the DIRECT templates list).

A contract flow maps to a Dograh workflow, with nodes and edges inside
the workflow definition JSON. Publish enforces the contract rule
(exactly one Start, at least one End); unreachable nodes are warnings.
Updating a published flow creates a new draft version, never changing
the published version in place (Dograh update_workflow already saves
definition changes as a draft).
"""

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel

from api.services.omnibot import dograh_client
from api.services.omnibot.auth import (
    OmnibotContext,
    get_omnibot_context,
    resolve_business,
)
from api.services.omnibot.errors import not_found
from api.services.omnibot.flow_mapping import (
    contract_to_dograh_nodes,
    dograh_to_contract_nodes,
    unreachable_warnings,
    validate_publish,
)
from api.services.omnibot.ids import parse_int_id, str_id
from api.services.omnibot.pagination import paginate, parse_page_params
from api.services.omnibot.rate_limit import check_rate_limit

router = APIRouter()


class FlowCreate(BaseModel):
    business_id: str
    name: str
    nodes: list = []
    edges: list = []


class FlowUpdate(BaseModel):
    name: str | None = None
    nodes: list | None = None
    edges: list | None = None


class CloneFromTemplateBody(BaseModel):
    business_id: str
    template_id: str | None = None


def _shape(workflow: dict, business_id: str, with_nodes: bool = False) -> dict:
    definition = workflow.get("workflow_definition") or {}
    result = {
        "id": str_id(workflow.get("id")),
        "business_id": business_id,
        "name": workflow.get("name"),
        "status": _contract_status(workflow),
        "version": workflow.get("version_number"),
        "updated_at": workflow.get("created_at"),
    }
    if with_nodes:
        nodes, edges = dograh_to_contract_nodes(definition)
        result["nodes"] = nodes
        result["edges"] = edges
    return result


def _contract_status(workflow: dict) -> str:
    version_status = workflow.get("version_status")
    if version_status == "published":
        return "published"
    if workflow.get("status") == "archived":
        return "draft"
    return "draft"


@router.get("/flows")
async def list_flows(
    ctx: OmnibotContext = Depends(get_omnibot_context),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    page, page_size = parse_page_params(page, page_size)
    workflows = await dograh_client.list_workflows(ctx.organization_id)
    items = [_shape(workflow, ctx.business_id) for workflow in workflows]
    if status:
        items = [item for item in items if item["status"] == status]
    start = (page - 1) * page_size
    return paginate(items[start : start + page_size], len(items), page, page_size)


@router.post("/flows", status_code=201)
async def create_flow(
    body: FlowCreate,
    authorization: str | None = Header(default=None, alias="Authorization"),
):
    ctx = await resolve_business(body.business_id, authorization)
    await check_rate_limit(ctx.business_id)
    definition = contract_to_dograh_nodes(body.nodes, body.edges)
    workflow = await dograh_client.create_workflow(
        ctx.organization_id, ctx.user_id, body.name, definition
    )
    detail = await dograh_client.get_workflow(ctx.organization_id, workflow["id"])
    result = _shape(detail or workflow, ctx.business_id, with_nodes=True)
    result["status"] = "draft"
    result["version"] = 1
    result["created_at"] = workflow.get("created_at")
    return result


@router.get("/flows/{flow_id}")
async def get_flow(
    flow_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    workflow = await dograh_client.get_workflow(
        ctx.organization_id, parse_int_id(flow_id, "flow")
    )
    if workflow is None:
        raise not_found("flow", flow_id)
    return _shape(workflow, ctx.business_id, with_nodes=True)


@router.put("/flows/{flow_id}")
async def update_flow(
    flow_id: str,
    body: FlowUpdate,
    authorization: str | None = Header(default=None, alias="Authorization"),
    business_id: str | None = Query(default=None),
):
    ctx = await resolve_business(business_id, authorization)
    await check_rate_limit(ctx.business_id)
    workflow_id = parse_int_id(flow_id, "flow")
    workflow = await dograh_client.get_workflow(ctx.organization_id, workflow_id)
    if workflow is None:
        raise not_found("flow", flow_id)
    updates = body.model_dump(exclude_unset=True)
    definition = workflow.get("workflow_definition") or {}
    if "nodes" in updates or "edges" in updates:
        nodes = updates.get("nodes")
        edges = updates.get("edges")
        if nodes is None:
            nodes, _ = dograh_to_contract_nodes(definition)
        if edges is None:
            _, edges = dograh_to_contract_nodes(definition)
        definition = contract_to_dograh_nodes(nodes, edges)
    updated = await dograh_client.update_workflow(
        ctx.organization_id,
        workflow_id,
        updates.get("name"),
        definition,
        user_id=ctx.user_id,
    )
    return _shape(updated, ctx.business_id, with_nodes=True)


@router.post("/flows/{flow_id}/publish")
async def publish_flow(
    flow_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
):
    workflow_id = parse_int_id(flow_id, "flow")
    workflow = await dograh_client.get_workflow(ctx.organization_id, workflow_id)
    if workflow is None:
        raise not_found("flow", flow_id)
    nodes, edges = dograh_to_contract_nodes(
        workflow.get("workflow_definition") or {}
    )
    validate_publish(nodes)
    warnings = unreachable_warnings(nodes, edges)
    published = await dograh_client.publish_workflow(ctx.organization_id, workflow_id)
    return {
        "flow_id": flow_id,
        "status": "published",
        "version": published.get("version_number"),
        "published_at": published.get("published_at"),
        "warnings": warnings,
    }


@router.get("/flows/{flow_id}/versions")
async def list_flow_versions(
    flow_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    page, page_size = parse_page_params(page, page_size)
    workflow_id = parse_int_id(flow_id, "flow")
    workflow = await dograh_client.get_workflow(ctx.organization_id, workflow_id)
    if workflow is None:
        raise not_found("flow", flow_id)
    versions = await dograh_client.get_workflow_versions(
        ctx.organization_id, workflow_id
    )
    items = [
        {
            "version": version.get("version_number"),
            "status": version.get("status"),
            "published_at": version.get("published_at"),
            "nodes_count": version.get("nodes_count", 0),
        }
        for version in versions
    ]
    start = (page - 1) * page_size
    return paginate(items[start : start + page_size], len(items), page, page_size)


@router.post("/flows/{template_id}/clone-from-template", status_code=201)
async def clone_from_template(
    template_id: str,
    body: CloneFromTemplateBody,
    authorization: str | None = Header(default=None, alias="Authorization"),
):
    ctx = await resolve_business(body.business_id, authorization)
    await check_rate_limit(ctx.business_id)
    resolved_template_id = parse_int_id(
        body.template_id or template_id, "flow template"
    )
    workflow = await dograh_client.create_workflow_from_template(
        ctx.organization_id, ctx.user_id, resolved_template_id
    )
    detail = await dograh_client.get_workflow(ctx.organization_id, workflow["id"])
    result = _shape(detail or workflow, ctx.business_id, with_nodes=True)
    result["status"] = "draft"
    result["version"] = 1
    result["created_at"] = workflow.get("created_at")
    return result


@router.get("/flow-templates")
async def list_flow_templates(
    ctx: OmnibotContext = Depends(get_omnibot_context),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    """DIRECT from Dograh workflow templates, id renamed to template_id."""
    page, page_size = parse_page_params(page, page_size)
    templates = await dograh_client.list_templates()
    items = [
        {
            "template_id": str_id(template.get("id")),
            "name": template.get("template_name"),
            "description": template.get("template_description"),
        }
        for template in templates
    ]
    start = (page - 1) * page_size
    return paginate(items[start : start + page_size], len(items), page, page_size)


@router.get("/flows/{flow_id}/executions")
async def list_flow_executions(
    flow_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context),
    call_id: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    """Execution log for a flow, from its workflow runs.

    Dograh runs carry no nodes_visited, stored_fields, failure_count or
    credits_used, so those fields are returned as null, never invented.
    """
    page, page_size = parse_page_params(page, page_size)
    workflow_id = parse_int_id(flow_id, "flow")
    workflow = await dograh_client.get_workflow(ctx.organization_id, workflow_id)
    if workflow is None:
        raise not_found("flow", flow_id)
    payload = await dograh_client.list_usage_runs(
        ctx.organization_id, page=page, limit=page_size
    )
    items = []
    for run in payload.get("runs", []):
        if run.get("workflow_id") != workflow_id:
            continue
        if call_id and str(run.get("id")) != call_id:
            continue
        items.append(
            {
                "flow_id": flow_id,
                "version": workflow.get("version_number"),
                "call_id": str_id(run.get("id")),
                "nodes_visited": None,
                "timestamps": None,
                "stored_fields": None,
                "outcome": run.get("disposition") or run.get("state"),
                "failure_count": None,
                "credits_used": None,
            }
        )
    return paginate(items, len(items), page, page_size)

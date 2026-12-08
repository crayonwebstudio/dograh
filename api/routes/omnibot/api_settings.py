"""ApiSetting, contract section 5 (ADAPT).

There is no ApiSetting resource in Dograh. The nearest equivalents are
provider connections plus HTTP API tool definitions. A setting maps to
one provider connection; tool_mapping is carried in the connection
settings JSON (Dograh has no separate per-setting tool mapping store)
and in the org's http_api tools. key_reference is a secret reference,
never the key value, and the dashboard never sees a key.
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from api.services.omnibot import dograh_client
from api.services.omnibot.auth import OmnibotContext, get_omnibot_context_for_path
from api.services.omnibot.errors import contract_error, not_found
from api.services.omnibot.ids import str_id
from api.services.omnibot.pagination import paginate, parse_page_params
from fastapi import Query

router = APIRouter()


class ApiSettingUpdate(BaseModel):
    provider_name: str | None = None
    base_url: str | None = None
    key_reference: str | None = None
    tool_mapping: dict | None = None
    active_flag: bool | None = None
    timeout_seconds: int | None = None


def _tool_mapping_for_tools(tools: list) -> dict:
    mapping: dict = {}
    for tool in tools:
        definition = getattr(tool, "definition", None) or {}
        config = definition.get("config", {}) if isinstance(definition, dict) else {}
        name = getattr(tool, "name", None) or definition.get("name")
        if not name:
            continue
        mapping[name] = {
            "path": config.get("url") or config.get("path"),
            "method": (config.get("method") or "GET").upper(),
        }
    return mapping


def _shape(connection, business_id: str, tool_mapping: dict) -> dict:
    settings = getattr(connection, "connection_settings", None) or {}
    stored_mapping = settings.get("tool_mapping")
    mapping = stored_mapping if isinstance(stored_mapping, dict) else tool_mapping
    return {
        "id": str_id(getattr(connection, "uuid", None)),
        "business_id": business_id,
        "provider_name": getattr(connection, "provider", None),
        "base_url": settings.get("base_url"),
        "key_reference": f"provider-connection:{getattr(connection, 'uuid', '')}",
        "tool_mapping": mapping,
        "active_flag": getattr(connection, "is_active", True),
        "timeout_seconds": settings.get("timeout_seconds", 10),
    }


@router.get("/businesses/{business_id}/api-settings")
async def list_api_settings(
    ctx: OmnibotContext = Depends(get_omnibot_context_for_path),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    page, page_size = parse_page_params(page, page_size)
    connections = await dograh_client.list_provider_connections(ctx.organization_id)
    tools = await dograh_client.list_http_tools(ctx.organization_id)
    mapping = _tool_mapping_for_tools(tools)
    items = [_shape(conn, ctx.business_id, mapping) for conn in connections]
    start = (page - 1) * page_size
    return paginate(items[start : start + page_size], len(items), page, page_size)


@router.put("/businesses/{business_id}/api-settings/{setting_id}")
async def update_api_setting(
    setting_id: str,
    body: ApiSettingUpdate,
    ctx: OmnibotContext = Depends(get_omnibot_context_for_path),
):
    connection = await dograh_client.get_provider_connection(
        ctx.organization_id, setting_id
    )
    if connection is None:
        raise not_found("API setting", setting_id)
    settings = dict(getattr(connection, "connection_settings", None) or {})
    changes: dict = {}
    if body.base_url is not None:
        settings["base_url"] = body.base_url
    if body.timeout_seconds is not None:
        if body.timeout_seconds < 1:
            raise contract_error(
                400, "timeout_seconds must be at least 1.", "validation_error"
            )
        settings["timeout_seconds"] = body.timeout_seconds
    if body.tool_mapping is not None:
        # Dograh has no separate tool mapping store, so the mapping is
        # kept in the connection settings and returned on GET.
        settings["tool_mapping"] = body.tool_mapping
    if body.provider_name is not None:
        changes["name"] = body.provider_name
    if body.active_flag is not None:
        changes["is_active"] = body.active_flag
    changes["connection_settings"] = settings
    updated = await dograh_client.update_provider_connection(
        ctx.organization_id,
        setting_id,
        changes=changes,
        expected_revision=getattr(connection, "revision", None),
    )
    tools = await dograh_client.list_http_tools(ctx.organization_id)
    result = _shape(updated, ctx.business_id, _tool_mapping_for_tools(tools))
    from datetime import UTC, datetime

    result["updated_at"] = datetime.now(UTC).isoformat()
    return result


@router.post("/businesses/{business_id}/api-settings/{setting_id}/test")
async def test_api_setting(
    setting_id: str,
    ctx: OmnibotContext = Depends(get_omnibot_context_for_path),
):
    """Test an API setting by running the org's first HTTP API tool.

    Dograh tests one tool definition, not one ApiSetting, and there is
    no link from a provider connection to a tool, so the test runs the
    first http_api tool for the org. With no http_api tool configured
    the test reports failure with 422 tool_mapping_error.
    """
    connection = await dograh_client.get_provider_connection(
        ctx.organization_id, setting_id
    )
    if connection is None:
        raise not_found("API setting", setting_id)
    tools = await dograh_client.list_http_tools(ctx.organization_id)
    from datetime import UTC, datetime

    tested_at = datetime.now(UTC).isoformat()
    if not tools:
        raise contract_error(
            422,
            "No HTTP API tool is configured for this business, so the setting cannot be tested.",
            "tool_mapping_error",
        )
    tool = tools[0]
    try:
        result = await dograh_client.execute_tool(tool, ctx.organization_id, {})
    except Exception as exc:
        raise contract_error(
            502, "The upstream API returned an error.", "upstream_error"
        ) from exc
    status = (result or {}).get("status")
    status_code = (result or {}).get("status_code")
    if status == "error" and status_code in (None, 0):
        return {
            "success": False,
            "message": "The tool call timed out or failed before a response.",
            "tested_at": tested_at,
            "error": (result or {}).get("error"),
        }
    if status_code is not None and status_code >= 500:
        raise contract_error(
            502, "The upstream API returned an error.", "upstream_error"
        )
    return {
        "success": status == "success",
        "message": "Tool test completed.",
        "tested_at": tested_at,
        "error": (result or {}).get("error"),
    }

"""Omnimerce HTTP tools (contract section 6, docs/06-omnimerce-integration.md).

The four tools are HttpApiToolDefinition configs, resolved per business
from the business's ApiSetting, which Dograh stores as an organization
configuration row with key OMNIMERCE_API (see config keys below). The base
URL and key reference are never hardcoded and never stored in code.

Config keys (organization configuration, key "OMNIMERCE_API", JSON value):
    base_url: str, e.g. the Omnimerce API base URL for the business.
    key_reference: str, an ExternalCredential credential_uuid. The secret
        itself is never read here and never logged; the HTTP tool executor
        resolves it by reference at call time.
    timeout_seconds: int, default 10.
    tools: object keyed by tool name, each with:
        endpoint: str, path relative to base_url, e.g. "/api/orders/status".
        method: str, GET, POST, PUT, PATCH or DELETE.
        fields: object mapping tool field names to API field names.

Exact Omnimerce endpoint paths are still OPEN (milan to supply). All four
tool endpoints default to empty and fail cleanly with a 422
tool_mapping_error until supplied. The example paths in docs/06 are NOT
used as defaults.
"""

from typing import Any, Dict, Optional

import httpx
from fastapi import HTTPException
from loguru import logger

from api.db import db_client
from api.schemas.tool import HttpApiConfig, HttpApiToolDefinition

OMNIMERCE_CONFIG_KEY = "OMNIMERCE_API"
DEFAULT_TIMEOUT_SECONDS = 10

TOOL_NAMES = ("order_status", "lead_create", "booking", "payment_status")

TOOL_PARAMETERS: Dict[str, list] = {
    "order_status": [
        {"name": "order_id", "type": "string", "description": "Order id", "required": True},
        {"name": "phone", "type": "string", "description": "Caller phone or email", "required": False},
    ],
    "lead_create": [
        {"name": "name", "type": "string", "description": "Lead name", "required": True},
        {"name": "phone", "type": "string", "description": "Lead phone", "required": True},
        {"name": "email", "type": "string", "description": "Lead email", "required": False},
        {"name": "notes", "type": "string", "description": "Lead notes", "required": False},
    ],
    "booking": [
        {"name": "service", "type": "string", "description": "Service to book", "required": True},
        {"name": "date", "type": "string", "description": "Booking date", "required": True},
        {"name": "time", "type": "string", "description": "Booking time", "required": True},
        {"name": "name", "type": "string", "description": "Customer name", "required": True},
        {"name": "phone", "type": "string", "description": "Customer phone", "required": True},
    ],
    "payment_status": [
        {"name": "order_id", "type": "string", "description": "Order or invoice id", "required": True},
    ],
}

TOOL_DESCRIPTIONS = {
    "order_status": "Look up an order status by order id, phone or email.",
    "lead_create": "Save a lead with name, phone, email and notes.",
    "booking": "Create a booking for a service, date, time, name and phone.",
    "payment_status": "Look up payment status by order id or invoice id.",
}


class ToolNotConfiguredError(Exception):
    """The Omnimerce endpoint for this tool is not configured."""


async def get_omnimerce_setting(organization_id: int) -> Dict[str, Any]:
    """Read the business's ApiSetting (organization configuration OMNIMERCE_API)."""
    value = await db_client.get_configuration_value(
        organization_id, OMNIMERCE_CONFIG_KEY, default=None
    )
    if not isinstance(value, dict):
        return {}
    return value


def build_tool_definition(
    tool_name: str, setting: Dict[str, Any]
) -> HttpApiToolDefinition:
    """Build one HttpApiToolDefinition from the configured mapping.

    Raises ToolNotConfiguredError when the endpoint is empty, so a call
    fails cleanly with 422 tool_mapping_error instead of hitting a guessed URL.
    """
    tools = setting.get("tools") or {}
    mapping = tools.get(tool_name) or {}
    endpoint = (mapping.get("endpoint") or "").strip()
    if not endpoint:
        raise ToolNotConfiguredError(
            f"Omnimerce endpoint for tool '{tool_name}' is not configured. "
            "Set it in the OMNIMERCE_API organization configuration."
        )
    base_url = (setting.get("base_url") or "").rstrip("/")
    if not base_url:
        raise ToolNotConfiguredError(
            "Omnimerce base_url is not configured. "
            "Set it in the OMNIMERCE_API organization configuration."
        )
    method = str(mapping.get("method") or "GET").upper()
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        raise ToolNotConfiguredError(
            f"Omnimerce method for tool '{tool_name}' is not a valid HTTP method."
        )
    timeout_seconds = int(setting.get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS)
    return HttpApiToolDefinition(
        type="http_api",
        config=HttpApiConfig(
            method=method,
            url=f"{base_url}{endpoint}",
            credential_uuid=setting.get("key_reference"),
            parameters=[
                {
                    "name": p["name"],
                    "type": p["type"],
                    "description": p["description"],
                    "required": p["required"],
                }
                for p in TOOL_PARAMETERS[tool_name]
            ],
            timeout_ms=timeout_seconds * 1000,
        ),
    )


async def get_tool_definition(
    organization_id: int, tool_name: str
) -> HttpApiToolDefinition:
    if tool_name not in TOOL_NAMES:
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": "not_found",
                "message": "Unknown tool.",
                "details": {"tool": tool_name},
            },
        )
    setting = await get_omnimerce_setting(organization_id)
    try:
        return build_tool_definition(tool_name, setting)
    except ToolNotConfiguredError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "error_code": "tool_mapping_error",
                "message": str(exc),
                "details": {"tool": tool_name},
            },
        ) from exc


async def call_tool(
    organization_id: int, tool_name: str, arguments: Dict[str, Any]
) -> Dict[str, Any]:
    """Execute one Omnimerce tool call with the configured mapping.

    Field mapping: the configured `fields` object maps tool field names to
    API field names. Missing fields are passed through unchanged when no
    mapping is configured for them. Timeout default 10 seconds.
    """
    definition = await get_tool_definition(organization_id, tool_name)
    setting = await get_omnimerce_setting(organization_id)
    mapping = (setting.get("tools") or {}).get(tool_name) or {}
    field_map = mapping.get("fields") or {}
    payload = {
        field_map.get(key, key): value for key, value in arguments.items()
    }
    timeout_seconds = int(setting.get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS)
    config = definition.config
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            if config.method == "GET":
                response = await client.request(
                    "GET", config.url, params=payload
                )
            else:
                response = await client.request(
                    config.method, config.url, json=payload
                )
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=504,
            detail={
                "error_code": "timeout",
                "message": "The Omnimerce API timed out.",
                "details": {"tool": tool_name},
            },
        ) from exc
    if response.status_code == 404:
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": "not_found",
                "message": "The order or booking was not found.",
                "details": {"tool": tool_name},
            },
        )
    if response.status_code == 401 or response.status_code == 403:
        logger.error(f"Omnimerce auth error for tool {tool_name} (org {organization_id})")
        raise HTTPException(
            status_code=502,
            detail={
                "error_code": "upstream_error",
                "message": "The system is unavailable.",
                "details": {"tool": tool_name},
            },
        )
    if response.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail={
                "error_code": "upstream_error",
                "message": "The Omnimerce API returned an error.",
                "details": {"tool": tool_name},
            },
        )
    try:
        data = response.json()
    except Exception:
        data = {"result": response.text}
    return {"tool": tool_name, "result": data}

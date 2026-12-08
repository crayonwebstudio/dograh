"""Use case mapping: contract use case <-> Dograh workflow.

A contract use case maps to a Dograh workflow (agent). Prompt, language
list, voice, allowed tools and handover rule are not top-level workflow
fields, they live inside the workflow definition JSON and the workflow
configuration JSON, so this module extracts and builds that JSON.
"""

ALLOWED_TOOLS = ("order_status", "lead_create", "booking", "payment_status")
LANGUAGES = ("hi", "en", "gu", "de")


def _find_agent_node(definition: dict) -> dict | None:
    for node in (definition or {}).get("nodes", []):
        if isinstance(node, dict) and node.get("type") == "agentNode":
            return node
    return None


def _deep_find(data, key: str):
    """Find the first value for key anywhere in a nested dict or list."""
    if isinstance(data, dict):
        if key in data:
            return data[key]
        for value in data.values():
            found = _deep_find(value, key)
            if found is not None:
                return found
    elif isinstance(data, list):
        for value in data:
            found = _deep_find(value, key)
            if found is not None:
                return found
    return None


def extract_use_case(workflow: dict, definition: dict, configurations: dict) -> dict:
    """Extract contract use case fields from a Dograh workflow."""
    agent = _find_agent_node(definition or {})
    agent_data = (agent or {}).get("data", {}) if isinstance(agent, dict) else {}
    prompt = (
        agent_data.get("prompt")
        or agent_data.get("system_prompt")
        or agent_data.get("instructions")
        or _deep_find(definition, "system_prompt")
    )
    languages = agent_data.get("languages") or _deep_find(definition, "languages")
    if not isinstance(languages, list):
        languages = [languages] if isinstance(languages, str) else []
    languages = [lang for lang in languages if lang in LANGUAGES]
    voice = (
        _deep_find(configurations, "voice_id")
        or _deep_find(configurations, "voice")
        or agent_data.get("voice_id")
        or agent_data.get("voice")
    )
    tools = agent_data.get("allowed_tools") or agent_data.get("tools")
    if isinstance(tools, list):
        tools = [t for t in tools if t in ALLOWED_TOOLS]
    elif isinstance(tools, dict):
        tools = [name for name in tools if name in ALLOWED_TOOLS]
    else:
        tools = []
    handover = agent_data.get("handover_rule") or agent_data.get("handover")
    if isinstance(handover, dict):
        handover = handover.get("rule") or handover.get("type") or str(handover)
    return {
        "prompt": prompt,
        "languages": languages,
        "voice_id": voice if isinstance(voice, str) else None,
        "allowed_tools": tools,
        "handover_rule": handover if isinstance(handover, str) else None,
    }


def build_use_case_definition(
    name: str,
    prompt: str | None,
    languages: list | None,
    voice_id: str | None,
    allowed_tools: list | None,
    handover_rule: str | None,
) -> dict:
    """Build a minimal valid Dograh workflow definition from contract fields.

    Three nodes: startCall, agentNode carrying the prompt, languages,
    voice, tools and handover rule in its data, and endCall. No trigger
    node, so no trigger path registration is needed.
    """
    agent_data: dict = {"name": name}
    if prompt is not None:
        agent_data["prompt"] = prompt
        agent_data["system_prompt"] = prompt
    if languages is not None:
        agent_data["languages"] = [lang for lang in languages if lang in LANGUAGES]
    if voice_id is not None:
        agent_data["voice_id"] = voice_id
    if allowed_tools is not None:
        agent_data["allowed_tools"] = [
            tool for tool in allowed_tools if tool in ALLOWED_TOOLS
        ]
    if handover_rule is not None:
        agent_data["handover_rule"] = handover_rule
    return {
        "nodes": [
            {
                "id": "start-1",
                "type": "startCall",
                "position": {"x": 0, "y": 0},
                "data": {"name": "Start", "is_start": True},
            },
            {
                "id": "agent-1",
                "type": "agentNode",
                "position": {"x": 0, "y": 200},
                "data": agent_data,
            },
            {
                "id": "end-1",
                "type": "endCall",
                "position": {"x": 0, "y": 400},
                "data": {"name": "End", "is_end": True},
            },
        ],
        "edges": [
            {"id": "e1", "source": "start-1", "target": "agent-1"},
            {"id": "e2", "source": "agent-1", "target": "end-1"},
        ],
    }


def merge_use_case_definition(
    existing: dict, updates: dict
) -> dict:
    """Apply partial contract updates to an existing definition JSON.

    Only the agent node data is touched. Fields absent from updates are
    left exactly as they are.
    """
    definition = dict(existing or {})
    nodes = [dict(node) for node in definition.get("nodes", [])]
    for node in nodes:
        if node.get("type") == "agentNode":
            data = dict(node.get("data", {}))
            if "prompt" in updates and updates["prompt"] is not None:
                data["prompt"] = updates["prompt"]
                data["system_prompt"] = updates["prompt"]
            if "languages" in updates and updates["languages"] is not None:
                data["languages"] = [
                    lang for lang in updates["languages"] if lang in LANGUAGES
                ]
            if "voice_id" in updates and updates["voice_id"] is not None:
                data["voice_id"] = updates["voice_id"]
            if "allowed_tools" in updates and updates["allowed_tools"] is not None:
                data["allowed_tools"] = [
                    tool for tool in updates["allowed_tools"] if tool in ALLOWED_TOOLS
                ]
            if "handover_rule" in updates and updates["handover_rule"] is not None:
                data["handover_rule"] = updates["handover_rule"]
            node["data"] = data
            break
    definition["nodes"] = nodes
    return definition

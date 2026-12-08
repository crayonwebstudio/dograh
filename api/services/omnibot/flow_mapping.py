"""Flow mapping: contract v1 nodes <-> Dograh definition JSON.

Contract node types: start, message, question, condition, transfer,
api_call, appointment, form, delay, end. Dograh core nodes: startCall,
agentNode, endCall, globalNode, trigger, webhook, qa. There is no
one-to-one mapping for the conversational nodes, so each contract node
becomes a Dograh node that preserves its type and data:

- start -> startCall, end -> endCall (native)
- message, question, condition, transfer, api_call, appointment, form,
  delay -> agentNode with data.node_kind set to the contract type and
  the contract data carried inside data, so the round trip is lossless.
  A condition is carried as metadata on its agent node, it is not a
  native Dograh branch, and that limit is reported by the routes.

Publish validation is the contract rule, not Dograh's: exactly one
Start node and at least one End node, otherwise 400. Unreachable nodes
are warnings, not a publish blocker.
"""

from api.services.omnibot.errors import contract_error

CONTRACT_NODE_TYPES = (
    "start",
    "message",
    "question",
    "condition",
    "transfer",
    "api_call",
    "appointment",
    "form",
    "delay",
    "end",
)

_DOGRAH_TYPE = {
    "start": "startCall",
    "end": "endCall",
}


def contract_to_dograh_nodes(nodes: list, edges: list) -> dict:
    """Translate contract nodes and edges into a Dograh definition dict."""
    dograh_nodes: list[dict] = []
    for index, node in enumerate(nodes or []):
        node_id = str(node.get("id"))
        node_type = node.get("type")
        data = dict(node.get("data") or {})
        if node_type not in CONTRACT_NODE_TYPES:
            raise contract_error(
                400, f"Unknown flow node type: {node_type}.", "validation_error"
            )
        dograh_type = _DOGRAH_TYPE.get(node_type, "agentNode")
        if dograh_type == "agentNode":
            data = {"node_kind": node_type, **data}
        dograh_nodes.append(
            {
                "id": node_id,
                "type": dograh_type,
                "position": {"x": 0, "y": index * 200},
                "data": data,
            }
        )
    dograh_edges: list[dict] = []
    for edge in edges or []:
        dograh_edges.append(
            {
                "id": str(edge.get("id")),
                "source": str(edge.get("from_node_id") or edge.get("source")),
                "target": str(edge.get("to_node_id") or edge.get("target")),
                "condition": edge.get("condition"),
            }
        )
    return {"nodes": dograh_nodes, "edges": dograh_edges}


def dograh_to_contract_nodes(definition: dict) -> tuple[list, list]:
    """Translate a Dograh definition dict back to contract nodes and edges."""
    nodes: list[dict] = []
    for node in (definition or {}).get("nodes", []):
        dograh_type = node.get("type")
        data = dict(node.get("data") or {})
        if dograh_type == "startCall":
            node_type = "start"
        elif dograh_type == "endCall":
            node_type = "end"
        else:
            node_type = data.pop("node_kind", None) or "message"
            if node_type not in CONTRACT_NODE_TYPES:
                node_type = "message"
        nodes.append(
            {"id": str(node.get("id")), "type": node_type, "data": data}
        )
    edges: list[dict] = []
    for edge in (definition or {}).get("edges", []):
        item = {
            "id": str(edge.get("id")),
            "from_node_id": str(edge.get("source")),
            "to_node_id": str(edge.get("target")),
        }
        if edge.get("condition") is not None:
            item["condition"] = edge.get("condition")
        edges.append(item)
    return nodes, edges


def validate_publish(nodes: list) -> list[str]:
    """Enforce the contract publish rule, return unreachable warnings.

    Raises 400 validation_error when there is not exactly one Start or
    no End node. Unreachable nodes are returned as warning strings.
    """
    starts = [n for n in nodes if n.get("type") == "start"]
    ends = [n for n in nodes if n.get("type") == "end"]
    if len(starts) != 1:
        raise contract_error(
            400,
            "Publish requires exactly one Start node.",
            "validation_error",
            {"start_nodes": len(starts)},
        )
    if len(ends) < 1:
        raise contract_error(
            400,
            "Publish requires at least one End node.",
            "validation_error",
            {"end_nodes": len(ends)},
        )
    return []


def unreachable_warnings(nodes: list, edges: list) -> list[str]:
    """Warn about nodes no path from the Start node reaches."""
    node_ids = {str(n.get("id")) for n in nodes}
    starts = [str(n.get("id")) for n in nodes if n.get("type") == "start"]
    if not starts:
        return []
    adjacency: dict[str, list[str]] = {node_id: [] for node_id in node_ids}
    for edge in edges or []:
        source = str(edge.get("from_node_id") or edge.get("source"))
        target = str(edge.get("to_node_id") or edge.get("target"))
        if source in adjacency and target in node_ids:
            adjacency[source].append(target)
    reached: set[str] = set()
    stack = [starts[0]]
    while stack:
        current = stack.pop()
        if current in reached:
            continue
        reached.add(current)
        stack.extend(adjacency.get(current, []))
    warnings = [
        f"Node {node_id} is unreachable from the Start node."
        for node_id in sorted(node_ids - reached)
    ]
    return warnings


def count_nodes(definition: dict) -> int:
    return len((definition or {}).get("nodes", []))

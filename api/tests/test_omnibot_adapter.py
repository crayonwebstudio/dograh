"""Tests for the OmniBot adapter (api/services/omnibot and api/routes/omnibot).

Dograh clients are mocked; no live database, Redis or storage is used.
Run from the repo root with the test environment, for example:

    DATABASE_URL='postgresql+asyncpg://u:p@localhost:5432/dograh_test' \
    REDIS_URL='redis://localhost:6379/0' ENVIRONMENT=test \
    python -m pytest api/tests/test_omnibot_adapter.py -q
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes.omnibot import register_omnibot_exception_handlers
from api.routes.omnibot import router as omnibot_router
from api.services.omnibot import dograh_client as dc
from api.services.omnibot import errors as err_mod
from api.services.omnibot import flow_mapping as fm
from api.services.omnibot import pagination as pg
from api.services.omnibot import transcript as tr
from api.services.omnibot import use_case_mapping as uc
from api.services.omnibot.auth import OmnibotContext
from api.services.omnibot.errors import OmnibotError
from api.services.omnibot.ids import parse_int_id, str_id

AUTH = {"Authorization": "Bearer platform-token-1"}
CTX = OmnibotContext(
    business_id="biz-1", organization_id=7, dograh_api_key_id=None, user_id=42
)
FAKE_MAPPING = SimpleNamespace(
    business_id="biz-1",
    organization_id=7,
    dograh_api_key_id=None,
    dlt_approved=False,
)
FAKE_MAPPING_DLT = SimpleNamespace(
    business_id="biz-1",
    organization_id=7,
    dograh_api_key_id=None,
    dlt_approved=True,
)


def _app() -> TestClient:
    app = FastAPI()
    app.include_router(omnibot_router, prefix="/api/v1")
    register_omnibot_exception_handlers(app)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def client(monkeypatch):
    """TestClient with auth resolution and rate limiting stubbed out."""
    import api.routes.omnibot.api_settings as api_settings_mod
    import api.routes.omnibot.calls as calls_mod
    import api.routes.omnibot.campaigns as campaigns_mod
    import api.routes.omnibot.credits as credits_mod
    import api.routes.omnibot.flows as flows_mod
    import api.routes.omnibot.knowledge_base as kb_mod
    import api.routes.omnibot.use_cases as use_cases_mod
    import api.routes.omnibot.voices as voices_mod
    import api.services.omnibot.auth as auth_mod
    import api.services.omnibot.dlt as dlt_mod

    async def _resolve(business_id, authorization, x_platform_token=None):
        return CTX

    async def _lookup(business_id):
        return FAKE_MAPPING

    async def _no_limit(business_id):
        return None

    monkeypatch.setattr(auth_mod, "lookup_business", _lookup)
    monkeypatch.setattr(auth_mod, "check_rate_limit", _no_limit)
    for mod in (
        calls_mod,
        use_cases_mod,
        voices_mod,
        campaigns_mod,
        api_settings_mod,
        flows_mod,
        kb_mod,
        credits_mod,
    ):
        if hasattr(mod, "resolve_business"):
            monkeypatch.setattr(mod, "resolve_business", _resolve)
        if hasattr(mod, "check_rate_limit"):
            monkeypatch.setattr(mod, "check_rate_limit", _no_limit)
    async def _dlt_denied(org_id):
        return {"approved": False, "status": None, "entity_id": None}

    monkeypatch.setattr(dlt_mod, "check_dlt_gate", _dlt_denied)
    return _app()


# ---------------------------------------------------------------- helpers


def test_pagination_clamps_and_slices():
    assert pg.parse_page_params(0, 500) == (1, 100)
    assert pg.parse_page_params(None, None) == (1, 50)
    assert pg.parse_page_params(2, 2) == (2, 2)
    page = pg.slice_page([1, 2, 3, 4, 5], 2, 2)
    assert page == {"items": [3, 4], "total": 5, "page": 2, "page_size": 2}
    assert pg.from_dograh_runs({"runs": [1], "total_count": 9}, 1, 50)["total"] == 9


def test_ids_round_trip():
    assert str_id(12) == "12"
    assert str_id(None) is None
    assert parse_int_id("12", "call") == 12
    with pytest.raises(OmnibotError) as excinfo:
        parse_int_id("abc", "call")
    assert excinfo.value.status_code == 404


def test_error_mapping():
    from fastapi import HTTPException

    mapped = err_mod.map_http_exception(HTTPException(status_code=404, detail="gone"))
    assert mapped.status_code == 404
    assert mapped.error_code == "not_found"
    assert mapped.message == "gone"
    made = err_mod.contract_error(429, "slow down", details={"retry_after_seconds": 5})
    assert made.error_code == "rate_limited"
    assert made.details["retry_after_seconds"] == 5
    assert err_mod.not_onboarded("biz-9").status_code == 403
    assert err_mod.dlt_not_approved().error_code == "dlt_not_approved"


def test_transcript_parsing():
    text = "User: hello there\nBot: hi, how can I help?\ncontinued line\nCaller: I need order status"
    turns, reconstructed = tr.parse_transcript_text(text, "5")
    assert reconstructed is True
    assert [t["speaker"] for t in turns] == ["user", "bot", "user"]
    assert turns[1]["text"] == "hi, how can I help? continued line"
    assert turns[0]["turn_number"] == 1
    turns2, _ = tr.parse_transcript_text("just some text", "5")
    assert turns2[0]["speaker"] == "unknown"
    assert tr.parse_transcript_text("", "5")[0] == []


def test_fallback_reconstruction_gemini_primary_sarvam_fallback():
    logs = {
        "events": [
            {"layer": "stt", "fallback": True, "reason": "timeout"},
            {"layer": "tts", "fallback_applied": True, "trigger": "plan limit"},
            {"layer": "llm", "message": "normal log line"},
            {
                "layer": "stt",
                "fallback": True,
                "requested_model": "deepgram-nova-3",
                "actual_model": "sarvam-saaras",
                "reason": "error",
            },
        ]
    }
    events = tr.reconstruct_fallback_events(logs, "5")
    assert len(events) == 3
    stt = events[0]
    assert stt["layer"] == "stt"
    assert stt["requested_model"] == "google_realtime"
    assert stt["actual_model"] == "sarvam-saaras"
    assert stt["reason"] == "timeout"
    assert stt["reconstructed"] is True
    assert events[1]["actual_model"] == "sarvam-bulbul"
    assert events[2]["requested_model"] == "deepgram-nova-3"
    assert tr.reconstruct_fallback_events({}, "5") == []
    assert tr.reconstruct_tool_calls(
        {"events": [{"tool": "order_status", "input": {"order_id": "1"}}]}, "5"
    )[0]["tool"] == "order_status"


def test_use_case_mapping_round_trip():
    definition = uc.build_use_case_definition(
        "Support", "Be helpful", ["en", "hi"], "voice-1",
        ["order_status"], "transfer after 2 failures",
    )
    extracted = uc.extract_use_case({}, definition, {})
    assert extracted["prompt"] == "Be helpful"
    assert extracted["languages"] == ["en", "hi"]
    assert extracted["voice_id"] == "voice-1"
    assert extracted["allowed_tools"] == ["order_status"]
    assert extracted["handover_rule"] == "transfer after 2 failures"
    merged = uc.merge_use_case_definition(
        definition, {"prompt": "New prompt", "languages": ["de"]}
    )
    assert uc.extract_use_case({}, merged, {})["prompt"] == "New prompt"
    assert uc.extract_use_case({}, merged, {})["languages"] == ["de"]


def test_flow_mapping_round_trip_and_publish_rules():
    nodes = [
        {"id": "n1", "type": "start", "data": {}},
        {"id": "n2", "type": "message", "data": {"text": "hello", "language": "en"}},
        {"id": "n3", "type": "question", "data": {"text": "q?", "expected_field": "name"}},
        {"id": "n4", "type": "end", "data": {"outcome": "done"}},
        {"id": "n5", "type": "message", "data": {"text": "orphan"}},
    ]
    edges = [
        {"id": "e1", "from_node_id": "n1", "to_node_id": "n2"},
        {"id": "e2", "from_node_id": "n2", "to_node_id": "n3"},
        {"id": "e3", "from_node_id": "n3", "to_node_id": "n4"},
    ]
    definition = fm.contract_to_dograh_nodes(nodes, edges)
    back_nodes, back_edges = fm.dograh_to_contract_nodes(definition)
    assert [n["type"] for n in back_nodes] == ["start", "message", "question", "end", "message"]
    assert back_nodes[1]["data"]["text"] == "hello"
    assert fm.validate_publish(nodes) == []
    assert len(fm.unreachable_warnings(nodes, edges)) == 1
    with pytest.raises(OmnibotError) as excinfo:
        fm.validate_publish([{"id": "a", "type": "start", "data": {}}])
    assert excinfo.value.status_code == 400
    with pytest.raises(OmnibotError):
        fm.validate_publish(
            [
                {"id": "a", "type": "start", "data": {}},
                {"id": "b", "type": "start", "data": {}},
                {"id": "c", "type": "end", "data": {}},
            ]
        )
    with pytest.raises(OmnibotError):
        fm.contract_to_dograh_nodes(
            [{"id": "a", "type": "webhook", "data": {}}], []
        )


def test_rate_limit_raises_429(monkeypatch):
    import api.services.omnibot.rate_limit as rl

    class FakeRedis:
        async def incr(self, key):
            return 101

        async def expire(self, key, seconds):
            return True

    async def _fake_redis():
        return FakeRedis()

    monkeypatch.setattr(rl, "_get_redis", _fake_redis)
    with pytest.raises(OmnibotError) as excinfo:
        asyncio.run(rl.check_rate_limit("biz-1"))
    assert excinfo.value.status_code == 429
    assert excinfo.value.error_code == "rate_limited"
    assert excinfo.value.details["retry_after_seconds"] >= 0


def test_dlt_gate(monkeypatch):
    import api.services.omnibot.dlt as dlt_mod

    async def _approved(org_id):
        return {"approved": True, "status": "approved", "entity_id": "E1"}

    async def _denied(org_id):
        return {"approved": False, "status": None, "entity_id": None}

    monkeypatch.setattr(dlt_mod, "check_dlt_gate", _approved)
    assert asyncio.run(dlt_mod.is_dlt_approved(7)) is True
    monkeypatch.setattr(dlt_mod, "check_dlt_gate", _denied)
    assert asyncio.run(dlt_mod.is_dlt_approved(7)) is False


# ---------------------------------------------------------------- calls


_RUN = {
    "id": 5,
    "workflow_id": 3,
    "workflow_name": "Support",
    "name": "run",
    "mode": "voice",
    "state": "completed",
    "is_completed": True,
    "call_type": "inbound",
    "created_at": "2026-12-08T10:00:00+00:00",
    "recording_url": "recordings/5.wav",
    "transcript_url": "transcripts/5.txt",
    "extra": {},
    "usage_info": {"call_duration_seconds": 90},
    "cost_info": {},
    "initial_context": {"caller_number": "+919999999999"},
    "gathered_context": {"mapped_call_disposition": "completed"},
    "logs": {"events": [{"layer": "stt", "fallback": True, "reason": "timeout"}]},
    "annotations": {},
    "campaign_id": None,
    "call_duration_seconds": 90,
    "disposition": "completed",
    "phone_number": "+919999999999",
    "caller_number": "+919999999999",
    "called_number": None,
    "charge_usd": None,
}


def test_calls_list(monkeypatch, client):
    monkeypatch.setattr(
        dc, "list_usage_runs",
        AsyncMock(return_value={"runs": [_RUN], "total_count": 1}),
    )
    resp = client.get("/api/v1/calls?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == "5"
    assert body["items"][0]["direction"] == "inbound"
    assert body["items"][0]["outcome"] == "completed"
    assert body["items"][0]["sentiment"] is None
    assert body["items"][0]["duration_seconds"] == 90
    resp = client.get(
        "/api/v1/calls?business_id=biz-1&direction=outbound", headers=AUTH
    )
    assert resp.json()["total"] == 0


def test_call_detail_reconstructed_transcript(monkeypatch, client):
    monkeypatch.setattr(dc, "get_workflow_run", AsyncMock(return_value=_RUN))
    monkeypatch.setattr(
        dc, "download_text", AsyncMock(return_value="User: hi\nBot: hello")
    )
    resp = client.get("/api/v1/calls/5?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["transcript_reconstructed"] is True
    assert len(body["transcript"]) == 2
    assert body["transcript"][0]["speaker"] == "user"
    assert len(body["fallback_events"]) == 1
    assert body["fallback_events"][0]["actual_model"] == "sarvam-saaras"
    assert body["fallback_events"][0]["requested_model"] == "google_realtime"


def test_call_detail_missing(monkeypatch, client):
    monkeypatch.setattr(dc, "get_workflow_run", AsyncMock(return_value=None))
    resp = client.get("/api/v1/calls/99?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 404
    assert resp.json()["error_code"] == "not_found"


def test_call_recording(monkeypatch, client):
    monkeypatch.setattr(dc, "get_workflow_run", AsyncMock(return_value=_RUN))
    monkeypatch.setattr(
        dc, "get_signed_url", AsyncMock(return_value="https://example.invalid/r.wav?x=1")
    )
    resp = client.get("/api/v1/calls/5/recording?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["call_id"] == "5"
    assert body["recording_url"].startswith("https://example.invalid/")
    assert body["expires_at"]


# ---------------------------------------------------------------- use cases


_WORKFLOW = {
    "id": 3,
    "name": "Support",
    "status": "active",
    "created_at": "2026-12-08T10:00:00+00:00",
    "workflow_definition": uc.build_use_case_definition(
        "Support", "Be helpful", ["en"], "voice-1", ["order_status"], None
    ),
    "workflow_configurations": {},
    "version_number": 1,
    "version_status": "published",
    "workflow_uuid": "uuid-3",
}


def test_use_cases_list_and_get(monkeypatch, client):
    monkeypatch.setattr(dc, "list_workflows", AsyncMock(return_value=[_WORKFLOW]))
    resp = client.get("/api/v1/use-cases?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"][0]["prompt"] == "Be helpful"
    monkeypatch.setattr(dc, "get_workflow", AsyncMock(return_value=_WORKFLOW))
    resp = client.get("/api/v1/use-cases/3?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["voice_id"] == "voice-1"


def test_use_cases_create_and_update(monkeypatch, client):
    created = dict(_WORKFLOW)
    monkeypatch.setattr(dc, "create_workflow", AsyncMock(return_value=created))
    monkeypatch.setattr(dc, "get_workflow", AsyncMock(return_value=_WORKFLOW))
    resp = client.post(
        "/api/v1/use-cases",
        headers=AUTH,
        json={
            "business_id": "biz-1",
            "name": "Support",
            "prompt": "Be helpful",
            "languages": ["en"],
            "voice_id": "voice-1",
            "allowed_tools": ["order_status"],
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["id"] == "3"
    updated = dict(_WORKFLOW)
    monkeypatch.setattr(dc, "update_workflow", AsyncMock(return_value=updated))
    resp = client.put(
        "/api/v1/use-cases/3?business_id=biz-1",
        headers=AUTH,
        json={"prompt": "New prompt"},
    )
    assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------- voices


def test_voices_list(monkeypatch, client):
    conn = SimpleNamespace(provider="elevenlabs", uuid="conn-1")
    monkeypatch.setattr(
        dc, "list_provider_connections", AsyncMock(return_value=[conn])
    )

    async def _voices(org, provider, connection_uuid=None, language=None, created_by=None):
        if provider == "dograh":
            return [{"voice_id": "v-dog", "name": "Dog", "language": "en"}]
        return [{"voice_id": "v-el", "name": "El", "language": "en"}]

    monkeypatch.setattr(dc, "list_provider_voices", _voices)
    monkeypatch.setattr(
        dc, "list_voice_records", AsyncMock(return_value=[])
    )
    resp = client.get("/api/v1/voices?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 2
    assert all(item["cloned_flag"] is False for item in body["items"])
    assert any(item["provider"] == "sarvam" for item in body["items"]) is False
    assert any("sarvam" in note for note in body.get("notes", []))


def test_voices_list_unions_records_and_catalog(monkeypatch, client):
    record = SimpleNamespace(
        voice_id="v-rec-1",
        provider="elevenlabs",
        provider_voice_id="pv-rec-1",
        name="Cloned Voice",
        language="en",
        cloned_flag=True,
        consent_record_id="c-1",
    )
    monkeypatch.setattr(
        dc, "list_voice_records", AsyncMock(return_value=[record])
    )
    monkeypatch.setattr(
        dc, "list_provider_connections", AsyncMock(return_value=[])
    )

    async def _voices(org, provider, connection_uuid=None, language=None, created_by=None):
        if provider == "dograh":
            return [{"voice_id": "v-dog", "name": "Dog", "language": "en"}]
        return []

    monkeypatch.setattr(dc, "list_provider_voices", _voices)
    resp = client.get("/api/v1/voices?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["items"][0]["voice_id"] == "pv-rec-1"
    assert body["items"][0]["cloned_flag"] is True
    assert body["items"][0]["consent_record_id"] == "c-1"


# ---------------------------------------------------------------- campaigns


_CAMPAIGN_ROW = SimpleNamespace(
    id=9,
    name="Pilot",
    workflow_id=3,
    state="created",
    source_type="csv",
    source_id="campaigns/7/x.csv",
    total_rows=3,
    processed_rows=0,
    failed_rows=0,
    created_at="2026-12-08T10:00:00+00:00",
    started_at=None,
    completed_at=None,
    retry_config={},
    max_concurrency=1,
    schedule_config=None,
)


def test_campaigns_list_get_create(monkeypatch, client):
    monkeypatch.setattr(
        dc, "list_campaigns", AsyncMock(return_value=[_CAMPAIGN_ROW])
    )
    resp = client.get("/api/v1/campaigns?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"][0]["status"] == "draft"
    monkeypatch.setattr(dc, "get_campaign", AsyncMock(return_value=_CAMPAIGN_ROW))
    monkeypatch.setattr(dc, "get_campaign_runs", AsyncMock(return_value=[]))
    resp = client.get("/api/v1/campaigns/9?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["contacts"] == []
    monkeypatch.setattr(dc, "get_workflow", AsyncMock(return_value=_WORKFLOW))
    monkeypatch.setattr(dc, "upload_bytes", AsyncMock(return_value=True))
    monkeypatch.setattr(
        dc, "create_campaign_record", AsyncMock(return_value=_CAMPAIGN_ROW)
    )
    resp = client.post(
        "/api/v1/campaigns",
        headers=AUTH,
        json={
            "business_id": "biz-1",
            "use_case_id": "3",
            "name": "Pilot",
            "contacts": [
                {"phone_number": "+919999999999", "first_name": "Asha"},
                {"phone_number": "+919999999999", "first_name": "Asha"},
                {"phone_number": "not-a-phone"},
                {"phone_number": "+918888888888"},
            ],
            "concurrency": 1,
        },
    )
    assert resp.status_code == 201, resp.text
    report = resp.json()["import_report"]
    assert report["total_rows"] == 4
    assert report["imported"] == 2
    assert report["duplicates_removed"] == 1
    assert len(report["invalid_rows"]) == 1


def test_campaign_start_dlt_gate(monkeypatch, client):
    monkeypatch.setattr(dc, "get_campaign", AsyncMock(return_value=_CAMPAIGN_ROW))
    resp = client.post("/api/v1/campaigns/9/start?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 409
    assert resp.json()["error_code"] == "dlt_not_approved"


def test_campaign_start_outbound_stays_off(monkeypatch, client):
    import api.services.omnibot.dlt as dlt_mod

    async def _approved(org_id):
        return {"approved": True, "status": "approved", "entity_id": "E1"}

    monkeypatch.setattr(dlt_mod, "check_dlt_gate", _approved)
    monkeypatch.setattr(dc, "get_campaign", AsyncMock(return_value=_CAMPAIGN_ROW))
    resp = client.post("/api/v1/campaigns/9/start?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 409
    assert resp.json()["error_code"] == "outbound_disabled"


def test_campaign_pause(monkeypatch, client):
    paused = SimpleNamespace(**{**vars(_CAMPAIGN_ROW), "state": "paused"})
    monkeypatch.setattr(dc, "get_campaign", AsyncMock(return_value=paused))
    monkeypatch.setattr(dc, "pause_campaign", AsyncMock(return_value=None))
    resp = client.post("/api/v1/campaigns/9/pause?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "paused"
    assert resp.json()["paused_at"]


# ---------------------------------------------------------------- api settings


_CONN = SimpleNamespace(
    uuid="conn-1",
    provider="omnimerce",
    credentials={},
    connection_settings={"base_url": "https://api.example.invalid", "timeout_seconds": 10},
    revision=1,
    is_active=True,
)
_TOOL = SimpleNamespace(
    name="order_status",
    definition={"config": {"url": "https://api.example.invalid/orders/{order_id}", "method": "GET"}},
)


def test_api_settings_list_put_test(monkeypatch, client):
    monkeypatch.setattr(
        dc, "list_provider_connections", AsyncMock(return_value=[_CONN])
    )
    monkeypatch.setattr(dc, "list_http_tools", AsyncMock(return_value=[_TOOL]))
    resp = client.get(
        "/api/v1/businesses/biz-1/api-settings?business_id=biz-1", headers=AUTH
    )
    assert resp.status_code == 200, resp.text
    item = resp.json()["items"][0]
    assert item["provider_name"] == "omnimerce"
    assert item["key_reference"] == "provider-connection:conn-1"
    assert "order_status" in item["tool_mapping"]
    monkeypatch.setattr(dc, "get_provider_connection", AsyncMock(return_value=_CONN))
    monkeypatch.setattr(dc, "update_provider_connection", AsyncMock(return_value=_CONN))
    resp = client.put(
        "/api/v1/businesses/biz-1/api-settings/conn-1?business_id=biz-1",
        headers=AUTH,
        json={"base_url": "https://api2.example.invalid", "timeout_seconds": 15},
    )
    assert resp.status_code == 200, resp.text
    monkeypatch.setattr(
        dc, "execute_tool",
        AsyncMock(return_value={"status": "success", "status_code": 200}),
    )
    resp = client.post(
        "/api/v1/businesses/biz-1/api-settings/conn-1/test?business_id=biz-1",
        headers=AUTH,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["success"] is True


# ---------------------------------------------------------------- health


def test_health(monkeypatch, client):
    monkeypatch.setattr(dc, "check_db", AsyncMock(return_value=True))
    monkeypatch.setattr(dc, "check_redis", AsyncMock(return_value=False))
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["postgres"] == "ok"
    assert body["redis"] == "down"
    assert body["version"]


# ---------------------------------------------------------------- flows


_FLOW_NODES = [
    {"id": "n1", "type": "start", "data": {}},
    {"id": "n2", "type": "message", "data": {"text": "hello", "language": "en"}},
    {"id": "n3", "type": "end", "data": {"outcome": "done"}},
]
_FLOW_EDGES = [
    {"id": "e1", "from_node_id": "n1", "to_node_id": "n2"},
    {"id": "e2", "from_node_id": "n2", "to_node_id": "n3"},
]
_FLOW_WORKFLOW = dict(
    _WORKFLOW,
    workflow_definition=fm.contract_to_dograh_nodes(_FLOW_NODES, _FLOW_EDGES),
)


def test_flows_crud_and_publish(monkeypatch, client):
    monkeypatch.setattr(dc, "list_workflows", AsyncMock(return_value=[_FLOW_WORKFLOW]))
    resp = client.get("/api/v1/flows?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"][0]["status"] == "published"
    monkeypatch.setattr(dc, "get_workflow", AsyncMock(return_value=_FLOW_WORKFLOW))
    resp = client.get("/api/v1/flows/3?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200
    assert [n["type"] for n in resp.json()["nodes"]] == ["start", "message", "end"]
    monkeypatch.setattr(dc, "create_workflow", AsyncMock(return_value=_FLOW_WORKFLOW))
    resp = client.post(
        "/api/v1/flows",
        headers=AUTH,
        json={"business_id": "biz-1", "name": "Flow", "nodes": _FLOW_NODES, "edges": _FLOW_EDGES},
    )
    assert resp.status_code == 201, resp.text
    monkeypatch.setattr(
        dc, "publish_workflow",
        AsyncMock(return_value={"version_number": 2, "status": "published", "published_at": "2026-12-08T11:00:00+00:00"}),
    )
    resp = client.post("/api/v1/flows/3/publish?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    assert resp.json()["version"] == 2
    assert resp.json()["warnings"] == []
    monkeypatch.setattr(
        dc, "get_workflow_versions",
        AsyncMock(return_value=[{"version_number": 2, "status": "published", "published_at": "2026-12-08T11:00:00+00:00", "nodes_count": 3}]),
    )
    resp = client.get("/api/v1/flows/3/versions?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["items"][0]["nodes_count"] == 3


def test_flow_publish_validation(monkeypatch, client):
    bad = dict(_FLOW_WORKFLOW, workflow_definition=fm.contract_to_dograh_nodes(
        [{"id": "n1", "type": "message", "data": {}}], []
    ))
    monkeypatch.setattr(dc, "get_workflow", AsyncMock(return_value=bad))
    resp = client.post("/api/v1/flows/3/publish?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 400
    assert resp.json()["error_code"] == "validation_error"


def test_flow_templates_and_clone(monkeypatch, client):
    monkeypatch.setattr(
        dc, "list_templates",
        AsyncMock(return_value=[{"id": 1, "template_name": "support", "template_description": "Support flow"}]),
    )
    resp = client.get("/api/v1/flow-templates?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"][0]["template_id"] == "1"
    monkeypatch.setattr(
        dc, "create_workflow_from_template", AsyncMock(return_value=_FLOW_WORKFLOW)
    )
    monkeypatch.setattr(dc, "get_workflow", AsyncMock(return_value=_FLOW_WORKFLOW))
    resp = client.post(
        "/api/v1/flows/1/clone-from-template",
        headers=AUTH,
        json={"business_id": "biz-1", "template_id": "1"},
    )
    assert resp.status_code == 201, resp.text


# ---------------------------------------------------------------- knowledge base


_DOC = SimpleNamespace(
    document_uuid="doc-1",
    filename="guide.pdf",
    file_size_bytes=100,
    file_hash="abc",
    mime_type="application/pdf",
    processing_status="completed",
    processing_error=None,
    total_chunks=4,
    retrieval_mode="chunked",
    custom_metadata={"language": "en"},
    docling_metadata={},
    source_url=None,
    created_at="2026-12-08T10:00:00+00:00",
    updated_at="2026-12-08T10:00:00+00:00",
    organization_id=7,
    created_by=42,
    is_active=True,
    id=11,
)


def test_knowledge_base_list_get_delete(monkeypatch, client):
    monkeypatch.setattr(dc, "list_documents", AsyncMock(return_value=[_DOC]))
    resp = client.get("/api/v1/knowledge-base/documents?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    item = resp.json()["items"][0]
    assert item["id"] == "doc-1"
    assert item["status"] == "ready"
    assert item["chunks_created"] == 4
    assert item["agent_ids"] == []
    monkeypatch.setattr(dc, "get_document_by_uuid", AsyncMock(return_value=_DOC))
    resp = client.get("/api/v1/knowledge-base/documents/doc-1?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200
    monkeypatch.setattr(dc, "delete_document", AsyncMock(return_value=True))
    resp = client.delete("/api/v1/knowledge-base/documents/doc-1?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["deleted"] is True


def test_knowledge_base_upload_text(monkeypatch, client):
    monkeypatch.setattr(dc, "upload_bytes", AsyncMock(return_value=True))
    monkeypatch.setattr(dc, "create_document_record", AsyncMock(return_value=_DOC))
    monkeypatch.setattr(dc, "enqueue_document_processing", AsyncMock(return_value=None))
    resp = client.post(
        "/api/v1/knowledge-base/documents?business_id=biz-1",
        headers=AUTH,
        data={
            "business_id": "biz-1",
            "title": "Guide",
            "source_type": "text",
            "language": "en",
            "text": "Hello world",
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "processing"
    assert resp.json()["chunks_created"] == 0


def test_knowledge_base_search_clamps_limit(monkeypatch, client):
    seen = {}

    async def _search(org, query, limit):
        seen["limit"] = limit
        return [{"document_id": "doc-1", "title": "guide.pdf", "snippet": "hi", "score": 0.9}]

    monkeypatch.setattr(dc, "search_knowledge_base", _search)
    resp = client.post(
        "/api/v1/knowledge-base/search?business_id=biz-1",
        headers=AUTH,
        json={"query": "hello", "limit": 50},
    )
    assert resp.status_code == 200, resp.text
    assert seen["limit"] == 3
    assert resp.json()["results"][0]["document_id"] == "doc-1"


# ---------------------------------------------------------------- analytics


def test_analytics_calls(monkeypatch, client):
    runs = [
        dict(_RUN, id=5, workflow_id=3, workflow_name="Support", disposition="completed"),
        dict(_RUN, id=6, workflow_id=3, workflow_name="Support", disposition="handover"),
        dict(_RUN, id=7, workflow_id=4, workflow_name="Sales", disposition="completed"),
    ]
    monkeypatch.setattr(
        dc, "list_usage_runs", AsyncMock(return_value={"runs": runs, "total_count": 3})
    )
    resp = client.get("/api/v1/analytics/calls?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 3
    assert {"outcome": "completed", "count": 2} in body["by_outcome"]
    assert body["by_language"] == []
    assert body["by_sentiment"] == []
    assert body["by_classification"] == []
    assert {"use_case": "Support", "count": 2} in body["by_use_case"]


# ---------------------------------------------------------------- credits


def test_credits(monkeypatch, client):
    billing = {
        "remaining_credits": 120.0,
        "total_credits_used": 30.0,
        "total_quota": 150.0,
        "ledger_entries": [
            {
                "id": 1,
                "entry_type": "debit",
                "credits_delta": -2.0,
                "balance_after": 118.0,
                "origin": "call",
                "workflow_run_id": 5,
                "created_at": "2026-12-08T10:00:00+00:00",
            }
        ],
        "total_count": 1,
        "page": 1,
        "limit": 50,
    }
    monkeypatch.setattr(dc, "get_billing_credits", AsyncMock(return_value=billing))
    resp = client.get("/api/v1/businesses/biz-1/credits?business_id=biz-1", headers=AUTH)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["balance_credits"] == 120.0
    assert body["plan_name"] is None
    resp = client.get(
        "/api/v1/businesses/biz-1/credits/transactions?business_id=biz-1", headers=AUTH
    )
    assert resp.status_code == 200
    assert resp.json()["items"][0]["type"] == "usage"
    assert resp.json()["items"][0]["call_id"] == "5"
    monkeypatch.setattr(
        dc, "create_purchase_url",
        AsyncMock(return_value="https://checkout.example.invalid/session-1"),
    )
    resp = client.post(
        "/api/v1/businesses/biz-1/credits/purchase",
        headers=AUTH,
        json={"pack_id": "pack_100"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["payment_url"].startswith("https://checkout.example.invalid/")
    assert resp.json()["pack_id"] == "pack_100"


def test_auth_missing_token(client):
    resp = client.get("/api/v1/calls?business_id=biz-1")
    assert resp.status_code == 401

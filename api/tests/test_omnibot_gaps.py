"""OmniBot gap tests: models, services, routes, purge job, handover
counter, DLT gate, Sarvam fallback triggers.

Run from the repo root with the test environment, e.g.:
  ENVIRONMENT=test DATABASE_URL=postgresql+asyncpg://... REDIS_URL=redis://... \
    python -m pytest api/tests/test_omnibot_gaps.py -v
No live database, Redis, provider key or live call is needed: DB, storage
and Redis are mocked. Only the pure logic and the route wiring are exercised.
"""

import io
import os
import wave
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault(
    "DATABASE_URL", "postgresql+asyncpg://user:pass@localhost:5432/dograh_test"
)
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.db.models import (
    ConsentRecordModel,
    DltApprovalModel,
    PlanPackModel,
    RetentionSettingModel,
    VoiceRecordModel,
    WorkflowRunModel,
)
from api.services.omnibot_gaps import analytics as analytics_mod
from api.services.omnibot_gaps import dlt as dlt_mod
from api.services.omnibot_gaps import fallback as fallback_mod
from api.services.omnibot_gaps import handover as handover_mod
from api.services.omnibot_gaps import omnimerce_tools as omni_mod
from api.services.omnibot_gaps import plans as plans_mod
from api.services.omnibot_gaps import retention as retention_mod
from api.services.omnibot_gaps import voices as voices_mod
from api.services.omnibot_gaps.analytics import compute_overview
from api.services.omnibot_gaps.dlt import (
    check_dlt_gate,
    filter_dialable_contacts,
    gate_from_record,
    is_dialable,
    scrub_contact,
)
from api.services.omnibot_gaps.fallback import (
    build_fallback_event,
    maybe_trigger_sarvam_fallback,
    resolve_sarvam_fallback_config,
    should_fallback_to_sarvam,
)
from api.services.omnibot_gaps.handover import (
    HandoverCounter,
    decide_after_failure,
    record_turn_failure,
)
from api.services.omnibot_gaps.retention import (
    delete_storage_key,
    next_deletion_run,
    runs_to_purge_days,
    validate_retention,
)
from api.services.omnibot_gaps.voices import validate_sample


# ---------------------------------------------------------------- models
def test_models_have_omnibot_tables():
    assert VoiceRecordModel.__tablename__ == "omnibot_voices"
    assert ConsentRecordModel.__tablename__ == "omnibot_consent_records"
    assert RetentionSettingModel.__tablename__ == "omnibot_retention_settings"
    assert DltApprovalModel.__tablename__ == "omnibot_dlt_approvals"
    assert PlanPackModel.__tablename__ == "omnibot_plan_packs"


def test_workflow_run_has_gap_columns():
    columns = {c.name for c in WorkflowRunModel.__table__.columns}
    for name in (
        "handover_flag",
        "failure_count",
        "recording_disclosure",
        "legal_hold",
        "deleted_at",
    ):
        assert name in columns


# ---------------------------------------------------------------- fallback
@pytest.mark.parametrize(
    "context,expected",
    [
        ({"realtime_error": True}, "gemini_live_error"),
        ({"realtime_error": "websocket closed"}, "gemini_live_error"),
        ({"realtime_timeout": True}, "gemini_live_timeout"),
        (
            {"language": "gu", "gemini_underperforms_gujarati": True},
            "gujarati_underperformance",
        ),
        (
            {"language": "gu", "gemini_failed_gujarati": True},
            "gujarati_underperformance",
        ),
        (
            {"language": "hi", "misrecognition_count": 3},
            "repeated_misrecognition_indian_speech",
        ),
        (
            {"language": "en", "misrecognition_count": 5},
            "repeated_misrecognition_indian_speech",
        ),
        (
            {"language": "gu", "misrecognition_count": 3},
            "repeated_misrecognition_indian_speech",
        ),
        ({"language": "hi", "misrecognition_count": 2}, None),
        ({"language": "de", "misrecognition_count": 5}, None),
        ({"language": "gu"}, None),
        ({"language": "en"}, None),
        ({}, None),
    ],
)
def test_should_fallback_to_sarvam(context, expected):
    assert should_fallback_to_sarvam(context) == expected


def test_gujarati_flag_beats_misrecognition_count():
    assert (
        should_fallback_to_sarvam(
            {
                "language": "gu",
                "misrecognition_count": 3,
                "gemini_underperforms_gujarati": True,
            }
        )
        == "gujarati_underperformance"
    )


def test_timeout_beats_error():
    assert (
        should_fallback_to_sarvam(
            {"realtime_error": True, "realtime_timeout": True}
        )
        == "gemini_live_timeout"
    )


def test_resolve_sarvam_fallback_config_is_split_pipeline():
    config = resolve_sarvam_fallback_config({"language": "gu"})
    assert config["realtime"]["enabled"] is False
    assert config["applies_from"] == "next_call"
    assert config["stt"] == {
        "provider": "sarvam",
        "model": "saaras:v3",
        "language": "gu-IN",
    }
    assert config["tts"]["provider"] == "sarvam"
    assert config["tts"]["model"] == "bulbul:v3"
    assert config["llm"]["model"] == "sarvam-105b-conversations"
    assert "SARVAM_API_KEY" not in str(config)


def test_build_fallback_event_shape_and_truncation():
    event = build_fallback_event(
        run_id=42,
        layer="stt",
        language="gu",
        reason="gemini_live_error",
        error="x" * 600,
        turn_number=3,
    )
    assert event["call_id"] == "42"
    assert event["fallback_applied"] is True
    assert event["requested_model"] == "gemini-3.8-live"
    assert len(event["error"]) == 500
    assert event["turn_number"] == 3


@pytest.mark.asyncio
async def test_maybe_trigger_dormant_when_no_condition():
    assert (
        await maybe_trigger_sarvam_fallback(1, {"language": "en"})
        is None
    )


@pytest.mark.asyncio
async def test_maybe_trigger_records_event_on_gemini_error():
    fake_run = SimpleNamespace(logs={})
    fake_db = SimpleNamespace(
        get_workflow_run_by_id=AsyncMock(return_value=fake_run),
        update_workflow_run=AsyncMock(return_value=None),
    )
    with patch.object(fallback_mod, "db_client", fake_db):
        result = await maybe_trigger_sarvam_fallback(
            7, {"realtime_error": "boom"}, layer="llm", turn_number=2
        )
    assert result is not None
    assert result["reason"] == "gemini_live_error"
    assert result["event"]["fallback_applied"] is True
    assert result["next_call_config"]["stt"]["provider"] == "sarvam"
    assert result["next_call_config"]["applies_from"] == "next_call"
    fake_db.update_workflow_run.assert_awaited_once()


# ---------------------------------------------------------------- handover
@pytest.mark.parametrize(
    "count,destination,action",
    [
        (0, None, "none"),
        (1, None, "retry"),
        (1, "+911234567890", "retry"),
        (2, "+911234567890", "offer_transfer"),
        (3, "+911234567890", "offer_transfer"),
        (2, None, "callback_and_end"),
        (5, None, "callback_and_end"),
    ],
)
def test_decide_after_failure(count, destination, action):
    decision = decide_after_failure(count, destination)
    assert decision["action"] == action
    assert decision["failure_count"] == count
    if action == "offer_transfer":
        assert decision["transfer_mode"] == "conference"
        assert decision["transfer_destination"] == destination


class FakeRedis:
    def __init__(self):
        self.store = {}

    async def incr(self, key):
        self.store[key] = self.store.get(key, 0) + 1
        return self.store[key]

    async def expire(self, key, ttl):
        return True

    async def get(self, key):
        value = self.store.get(key)
        return str(value) if value is not None else None

    async def delete(self, key):
        self.store.pop(key, None)


@pytest.mark.asyncio
async def test_handover_counter_redis():
    counter = HandoverCounter(redis_client=FakeRedis())
    assert await counter.increment(11) == 1
    assert await counter.increment(11) == 2
    assert await counter.get(11) == 2
    await counter.reset(11)
    assert await counter.get(11) == 0


@pytest.mark.asyncio
async def test_record_turn_failure_first_then_second():
    fake_db = SimpleNamespace(
        record_run_handover=AsyncMock(return_value=None),
        get_workflow_run_by_id=AsyncMock(return_value=None),
    )
    counter = HandoverCounter(redis_client=FakeRedis())
    with patch.object(handover_mod, "db_client", fake_db):
        first = await record_turn_failure(
            11, "tool:order_status failed", counter=counter
        )
        second = await record_turn_failure(
            11,
            "tool:order_status failed",
            transfer_destination="+911234567890",
            counter=counter,
        )
    assert first["action"] == "retry"
    assert second["action"] == "offer_transfer"
    assert second["transfer_mode"] == "conference"
    assert fake_db.record_run_handover.await_count == 2
    _, kwargs = fake_db.record_run_handover.await_args_list[1]
    assert kwargs["failure_count"] == 2
    assert kwargs["handover_flag"] is True


@pytest.mark.asyncio
async def test_record_turn_failure_falls_back_to_run_row_without_redis():
    class BrokenRedis:
        async def incr(self, key):
            raise ConnectionError("redis down")

        async def expire(self, key, ttl):
            raise ConnectionError("redis down")

    fake_run = SimpleNamespace(annotations={"failure_count": 1})
    fake_db = SimpleNamespace(
        record_run_handover=AsyncMock(return_value=None),
        get_workflow_run_by_id=AsyncMock(return_value=fake_run),
    )
    counter = HandoverCounter(redis_client=BrokenRedis())
    with patch.object(handover_mod, "db_client", fake_db):
        decision = await record_turn_failure(12, "pipeline_error", counter=counter)
    assert decision["failure_count"] == 2
    assert decision["action"] == "callback_and_end"


# ---------------------------------------------------------------- DLT
def _dlt_row(status, approved_at=None):
    return SimpleNamespace(
        status=status,
        entity_id="ENT123",
        header="HDR",
        approved_at=approved_at,
    )


def test_gate_defaults_not_approved():
    gate = gate_from_record(None)
    assert gate["approved"] is False
    assert gate["status"] is None


def test_gate_approved_only_with_status_and_date():
    assert gate_from_record(_dlt_row("approved")).get("approved") is False
    assert (
        gate_from_record(
            _dlt_row("approved", approved_at=datetime.now(UTC))
        )["approved"]
        is True
    )
    assert (
        gate_from_record(
            _dlt_row("pending", approved_at=datetime.now(UTC))
        )["approved"]
        is False
    )


@pytest.mark.asyncio
async def test_check_dlt_gate_uses_db_row():
    fake_db = SimpleNamespace(
        get_dlt_approval=AsyncMock(
            return_value=_dlt_row("approved", approved_at=datetime.now(UTC))
        )
    )
    with patch.object(dlt_mod, "db_client", fake_db):
        gate = await check_dlt_gate(3)
    assert gate["approved"] is True
    fake_db.get_dlt_approval.assert_awaited_once_with(3)


def test_dnd_contacts_never_dialable_or_retried():
    dnd = scrub_contact(
        {
            "phone_number": "+911111111111",
            "dnd_status": "dnd",
            "consent_source": "web",
            "consent_date": "2026-12-01",
        }
    )
    assert dnd["dialable"] is False
    assert dnd["never_retry"] is True
    assert is_dialable(dnd) is False


def test_contact_without_consent_proof_not_dialable():
    contact = scrub_contact({"phone_number": "+911111111111"})
    assert contact["dialable"] is False


def test_filter_dialable_drops_dnd():
    contacts = [
        {
            "phone_number": "+911111111111",
            "dnd_status": "ok",
            "consent_source": "web",
            "consent_date": "2026-12-01",
        },
        {
            "phone_number": "+912222222222",
            "dnd_status": "dnd",
            "consent_source": "web",
            "consent_date": "2026-12-01",
        },
    ]
    assert [c["phone_number"] for c in filter_dialable_contacts(contacts)] == [
        "+911111111111"
    ]


# ---------------------------------------------------------------- retention
def test_validate_retention_bounds():
    validate_retention("days", 1)
    validate_retention("days", 365)
    validate_retention("call_count", 100000)
    with pytest.raises(Exception):
        validate_retention("days", 0)
    with pytest.raises(Exception):
        validate_retention("days", 366)
    with pytest.raises(Exception):
        validate_retention("call_count", 100001)
    with pytest.raises(Exception):
        validate_retention("weeks", 7)


def test_next_deletion_run_is_0200_utc():
    run = next_deletion_run(datetime(2026, 12, 8, 10, 0, tzinfo=UTC))
    assert run == datetime(2026, 12, 9, 2, 0, tzinfo=UTC)
    run = next_deletion_run(datetime(2026, 12, 8, 1, 0, tzinfo=UTC))
    assert run == datetime(2026, 12, 8, 2, 0, tzinfo=UTC)


def test_runs_to_purge_days_selects_old_only():
    now = datetime.now(UTC)
    old = SimpleNamespace(created_at=now - timedelta(days=40))
    new = SimpleNamespace(created_at=now - timedelta(days=5))
    assert runs_to_purge_days([old, new], now - timedelta(days=30)) == [old]


@pytest.mark.asyncio
async def test_delete_storage_key_prefers_backend_delete():
    class FakeStorage:
        def __init__(self):
            self.deleted = []

        async def adelete_file(self, key):
            self.deleted.append(key)
            return True

    storage = FakeStorage()
    assert await delete_storage_key(storage, "recordings/1/a.wav") is True
    assert storage.deleted == ["recordings/1/a.wav"]
    assert await delete_storage_key(storage, "") is True


@pytest.mark.asyncio
async def test_purge_organization_deletes_in_order_and_skips_legal_hold():
    now = datetime.now(UTC)
    old_run = SimpleNamespace(
        id=1,
        created_at=now - timedelta(days=40),
        recording_url="recordings/1/a.wav",
        transcript_url="transcripts/1.txt",
        legal_hold=False,
    )
    held_run = SimpleNamespace(
        id=2,
        created_at=now - timedelta(days=40),
        recording_url="recordings/2/a.wav",
        transcript_url="transcripts/2.txt",
        legal_hold=True,
    )
    deleted_keys = []

    class FakeStorage:
        async def adelete_file(self, key):
            deleted_keys.append(key)
            return True

    fake_db = SimpleNamespace(
        get_retention_setting=AsyncMock(
            return_value=SimpleNamespace(retention_type="days", retention_value=30)
        ),
        list_runs_older_than=AsyncMock(return_value=[old_run, held_run]),
        soft_delete_run=AsyncMock(return_value=None),
        oldest_kept_run_created_at=AsyncMock(return_value=now - timedelta(days=5)),
        update_retention_progress=AsyncMock(return_value=None),
    )
    with patch.object(retention_mod, "db_client", fake_db):
        result = await retention_mod.purge_organization(9, FakeStorage(), now=now)
    assert result["deleted"] == 1
    assert result["skipped_legal_hold"] == 1
    assert result["failed"] == 0
    # Deletion order: recording first, then transcript.
    assert deleted_keys == ["recordings/1/a.wav", "transcripts/1.txt"]
    fake_db.soft_delete_run.assert_awaited_once_with(1, 9)


@pytest.mark.asyncio
async def test_delete_call_refuses_legal_hold():
    fake_db = SimpleNamespace(
        get_run_for_organization=AsyncMock(
            return_value=SimpleNamespace(
                id=5, legal_hold=True, deleted_at=None,
                recording_url=None, transcript_url=None,
            )
        )
    )
    with patch.object(retention_mod, "db_client", fake_db):
        with pytest.raises(retention_mod.LegalHoldError):
            await retention_mod.delete_call(9, 5, MagicMock())


# ---------------------------------------------------------------- analytics
def _run(day, seconds, completed=True, handover=False):
    return SimpleNamespace(
        created_at=datetime(2026, 12, day, 10, 0, tzinfo=UTC),
        usage_info={"call_duration_seconds": seconds},
        cost_info={},
        is_completed=completed,
        handover_flag=handover,
    )


def test_compute_overview_honest_nulls_and_real_counts():
    overview = compute_overview(
        [_run(1, 90), _run(1, 30, handover=True), _run(2, 0, completed=False)]
    )
    assert overview["calls_handled"] == 3
    assert overview["handover_rate"] == round(1 / 3, 4)
    assert overview["median_turn_latency_ms"] is None
    assert overview["cost_per_minute"] == 2.02
    assert overview["credits_used"] == 3  # ceil(90/60) + ceil(30/60) + 0
    assert overview["funnel"][0]["count"] is None
    assert overview["by_category"] == []
    assert overview["daily_trend"][0] == {
        "date": "2026-12-01",
        "calls": 2,
        "completed": 2,
        "handed_off": 1,
    }
    assert overview["notes"]


def test_compute_overview_empty_range():
    overview = compute_overview([])
    assert overview["calls_handled"] == 0
    assert overview["handover_rate"] is None
    assert overview["credits_used"] == 0
    assert overview["daily_trend"] == []


# ---------------------------------------------------------------- plans
@pytest.mark.asyncio
async def test_get_plan_reads_packs_from_model_and_invents_nothing():
    fake_db = SimpleNamespace(list_plan_packs=AsyncMock(return_value=[]))
    with patch.object(plans_mod, "db_client", fake_db):
        plan = await plans_mod.get_plan(4)
    assert plan["available_packs"] == []
    assert plan["plan_name"] is None
    assert plan["price"] is None
    assert plan["currency"] == "INR"


# ---------------------------------------------------------------- omnimerce
def test_build_tool_definition_fails_cleanly_without_endpoint():
    with pytest.raises(omni_mod.ToolNotConfiguredError):
        omni_mod.build_tool_definition("order_status", {})
    with pytest.raises(omni_mod.ToolNotConfiguredError):
        omni_mod.build_tool_definition(
            "order_status", {"base_url": "https://example.invalid", "tools": {}}
        )


def test_build_tool_definition_uses_configured_mapping():
    definition = omni_mod.build_tool_definition(
        "order_status",
        {
            "base_url": "https://api.example.invalid",
            "key_reference": "cred-uuid-1",
            "timeout_seconds": 10,
            "tools": {
                "order_status": {
                    "endpoint": "/api/orders/status",
                    "method": "GET",
                    "fields": {"order_id": "orderId"},
                }
            },
        },
    )
    assert definition.type == "http_api"
    assert definition.config.url == "https://api.example.invalid/api/orders/status"
    assert definition.config.method == "GET"
    assert definition.config.credential_uuid == "cred-uuid-1"


# ---------------------------------------------------------------- voices
def _wav_bytes(seconds=200, rate=8000):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * rate * seconds)
    return buffer.getvalue()


def test_validate_sample_wav_duration():
    content = _wav_bytes(200)
    report = validate_sample("sample.wav", len(content), content)
    assert report["duration_seconds"] == pytest.approx(200.0)
    assert report["recommended_duration"] is True
    short = validate_sample("sample.wav", len(_wav_bytes(60)), _wav_bytes(60))
    assert short["recommended_duration"] is False


def test_validate_sample_rejects_bad_extension_and_oversize():
    with pytest.raises(Exception):
        validate_sample("sample.txt", 100, b"x" * 100)
    with pytest.raises(Exception):
        validate_sample("sample.wav", 51 * 1024 * 1024, b"x")


def test_validate_sample_rejects_over_10_minutes_wav():
    content = _wav_bytes(601)
    with pytest.raises(Exception):
        validate_sample("sample.wav", len(content), content)


# ---------------------------------------------------------------- routes
class FakeCtx(SimpleNamespace):
    business_id = "biz-1"
    organization_id = 7
    dograh_api_key_id = None
    user_id = 1


def _test_app():
    from api.routes.omnibot_gaps import (
        analytics_router,
        calls_router,
        campaigns_router,
        plans_router,
        retention_router,
        voices_router,
    )
    from api.services.omnibot.auth import (
        get_omnibot_context,
        get_omnibot_context_for_path,
    )

    app = FastAPI()
    app.include_router(voices_router)
    app.include_router(retention_router)
    app.include_router(plans_router)
    app.include_router(analytics_router)
    app.include_router(calls_router)
    app.include_router(campaigns_router)
    app.dependency_overrides[get_omnibot_context] = lambda: FakeCtx()
    app.dependency_overrides[get_omnibot_context_for_path] = lambda: FakeCtx()
    return TestClient(app)


def test_route_clone_rejects_filename_only_and_missing_consent():
    from api.routes.omnibot_gaps import voices as voices_route

    client = _test_app()
    with patch.object(
        voices_route,
        "resolve_business",
        AsyncMock(return_value=FakeCtx()),
    ):
        response = client.post(
            "/voices/clone",
            data={
                "business_id": "biz-1",
                "name": "X",
                "language": "en",
                "provider": "elevenlabs",
                "consent_confirmed": "false",
                "consent_statement": "I consent",
            },
            files={"sample": ("sample.wav", b"RIFF", "audio/wav")},
        )
    assert response.status_code == 400


def test_route_retention_put_validates_bounds():
    from api.routes.omnibot_gaps import retention as retention_route

    fake_db = SimpleNamespace(
        upsert_retention_setting=AsyncMock(
            return_value=SimpleNamespace(
                retention_type="days",
                retention_value=30,
                updated_at=datetime.now(UTC),
            )
        )
    )
    with patch.object(retention_route, "db_client", fake_db):
        response = _test_app().put(
            "/businesses/biz-1/retention",
            json={"retention_type": "days", "retention_value": 400},
        )
    assert response.status_code == 400
    with patch.object(retention_route, "db_client", fake_db):
        response = _test_app().put(
            "/businesses/biz-1/retention",
            json={"retention_type": "days", "retention_value": 30},
        )
    assert response.status_code == 200


def test_route_plan_returns_empty_packs():
    fake_db = SimpleNamespace(list_plan_packs=AsyncMock(return_value=[]))
    with patch.object(plans_mod, "db_client", fake_db):
        response = _test_app().get("/businesses/biz-1/plan")
    assert response.status_code == 200
    assert response.json()["available_packs"] == []


def test_route_analytics_overview_counts_real_runs():
    fake_db = SimpleNamespace(
        list_runs_for_analytics=AsyncMock(return_value=[_run(1, 90)])
    )
    with patch.object(analytics_mod, "db_client", fake_db):
        response = _test_app().get("/analytics/overview?business_id=biz-1")
    assert response.status_code == 200
    body = response.json()
    assert body["calls_handled"] == 1
    assert body["median_turn_latency_ms"] is None
    assert body["cost_per_minute"] == 2.02


def test_route_campaign_cancel_marks_cancelled():
    from api.routes.omnibot_gaps import campaigns as campaigns_route
    from api.services.omnibot import dograh_client as dc

    cancelled = SimpleNamespace(
        id=9, state="paused", cancelled_at=datetime.now(UTC)
    )
    with (
        patch.object(
            dc, "get_campaign", AsyncMock(return_value=SimpleNamespace(id=9, state="paused", cancelled_at=None))
        ),
        patch.object(
            dc, "cancel_campaign_record", AsyncMock(return_value=cancelled)
        ),
    ):
        response = _test_app().post(
            "/campaigns/9/cancel?business_id=biz-1"
        )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "cancelled"
    assert response.json()["cancelled_at"]


def test_delete_call_service_returns_404_for_unknown_run():
    from api.services.omnibot_gaps import retention as retention_svc

    fake_db = SimpleNamespace(
        get_run_for_organization=AsyncMock(return_value=None)
    )
    with patch.object(retention_svc, "db_client", fake_db):
        with pytest.raises(Exception):
            import asyncio

            asyncio.run(retention_svc.delete_call(7, 999, MagicMock()))

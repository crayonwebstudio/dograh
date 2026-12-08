"""Sarvam fallback trigger (milan, 2026-12-08: Sarvam is backup only).

Primary engine: Gemini Live, for all four languages (hi, en, gu, de).
Sarvam (Saaras STT, Bulbul TTS) stays dormant until triggered.

Trigger conditions:
(a) Gemini Live realtime service errors or times out.
(b) Repeated misrecognition on Indian speech (3 or more failed turns on
    the same request in one call).
(c) Gujarati detected and Gemini Live underperforms or fails there.

Mid-call switch: NOT reachable in Dograh's realtime path. Gemini Live runs
as a single realtime service created once per call by
create_realtime_llm_service (api/services/pipecat/service_factory.py:1657),
which builds DograhGeminiLiveLLMService
(api/services/pipecat/service_factory.py:1807-1821,
api/services/pipecat/realtime/gemini_live.py:48). Sarvam is not a realtime
provider: it exists only as separate STT, TTS and LLM services
(create_stt_service at service_factory.py:787, create_tts_service at
service_factory.py:1162, create_llm_service at service_factory.py:2025),
and there is no code path that swaps a live realtime service for a
split STT/LLM/TTS pipeline mid-call. The trigger is therefore implemented
as a next-call config switch plus an in-call record: the fallback event is
recorded on the run (contract section 1 fallback event shape), the run is
flagged so the next call for that workflow uses the Sarvam split pipeline,
and the current call continues on Gemini Live or ends under the handover
rule. Nothing here claims a live mid-call switch happened.

Fallback event shape (contract section 1): call_id, layer, language,
requested_model, actual_model, fallback_applied, reason, error (truncated
to 500 chars), timestamp, turn_number, outcome. Events are appended to
WorkflowRunModel.logs["fallback_events"]; Dograh has no fallback event
table, so the run logs JSON is the record.
"""

from datetime import UTC, datetime
from typing import Any, Dict, Optional

from loguru import logger

from api.db import db_client

PRIMARY_REALTIME_PROVIDER = "google_realtime"
PRIMARY_REALTIME_MODEL = "gemini-3.8-live"

# Sarvam split-pipeline config (registry.py: SarvamSTTConfiguration at 2374,
# SarvamTTSConfiguration at 1660, SarvamLLMConfiguration at 821).
SARVAM_STT_PROVIDER = "sarvam"
SARVAM_STT_MODEL = "saaras:v3"
SARVAM_STT_FALLBACK_MODEL = "saarika:v2.5"
SARVAM_TTS_PROVIDER = "sarvam"
SARVAM_TTS_MODEL = "bulbul:v3"
SARVAM_TTS_VOICE = "shubh"
SARVAM_LLM_PROVIDER = "sarvam"
SARVAM_LLM_MODEL = "sarvam-105b-conversations"

# (b) repeated misrecognition threshold: 3 failed turns on Indian speech.
MISRECOGNITION_THRESHOLD = 3

REASON_GEMINI_LIVE_ERROR = "gemini_live_error"
REASON_GEMINI_LIVE_TIMEOUT = "gemini_live_timeout"
REASON_REPEATED_MISRECOGNITION = "repeated_misrecognition_indian_speech"
REASON_GUJARATI_UNDERPERFORMANCE = "gujarati_underperformance"


def should_fallback_to_sarvam(run_context: Dict[str, Any]) -> Optional[str]:
    """Decide whether Sarvam fallback triggers for this run context.

    run_context fields (all optional except as noted):
      language: contract language code (hi, en, gu, de).
      detected_language: language detected on the call, if different.
      realtime_error: True, or an error string, when the Gemini Live
        realtime service errored.
      realtime_timeout: True when the Gemini Live realtime service timed out.
      misrecognition_count: number of failed turns on the same request.
      gemini_underperforms_gujarati: True when Gemini Live is observed
        underperforming on Gujarati in this call.
      gemini_failed_gujarati: True when Gemini Live failed on Gujarati.

    Returns a reason code string, or None when Sarvam stays dormant.
    Pure function, no I/O, covered by unit tests.
    """
    if run_context.get("realtime_timeout"):
        return REASON_GEMINI_LIVE_TIMEOUT
    if run_context.get("realtime_error"):
        return REASON_GEMINI_LIVE_ERROR
    language = run_context.get("detected_language") or run_context.get("language")
    if language == "gu" and (
        run_context.get("gemini_underperforms_gujarati")
        or run_context.get("gemini_failed_gujarati")
    ):
        return REASON_GUJARATI_UNDERPERFORMANCE
    misrecognition_count = run_context.get("misrecognition_count") or 0
    try:
        misrecognition_count = int(misrecognition_count)
    except (TypeError, ValueError):
        misrecognition_count = 0
    indian_languages = {"hi", "gu", "en"}
    if language in indian_languages and misrecognition_count >= MISRECOGNITION_THRESHOLD:
        return REASON_REPEATED_MISRECOGNITION
    return None


def resolve_sarvam_fallback_config(
    workflow_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Resolve the Sarvam split-pipeline config for a workflow's next call.

    Returns the provider/model/language shape the call-start path reads
    (realtime off, Sarvam STT/LLM/TTS on). Language and voice are carried
    over from the workflow config where present, defaulting to hi-IN and
    the Bulbul default voice. No secrets are included: the Sarvam API key
    stays in the workflow's provider connection, as Dograh already stores it.
    """
    workflow_config = workflow_config or {}
    language = workflow_config.get("language") or "hi"
    language_bcp47 = {
        "hi": "hi-IN",
        "en": "en-IN",
        "gu": "gu-IN",
        "de": "de-DE",
    }.get(language, "hi-IN")
    return {
        "realtime": {"enabled": False},
        "primary_engine": PRIMARY_REALTIME_MODEL,
        "fallback_engine": "sarvam",
        "applies_from": "next_call",
        "stt": {
            "provider": SARVAM_STT_PROVIDER,
            "model": SARVAM_STT_MODEL,
            "language": language_bcp47,
        },
        "llm": {
            "provider": SARVAM_LLM_PROVIDER,
            "model": SARVAM_LLM_MODEL,
        },
        "tts": {
            "provider": SARVAM_TTS_PROVIDER,
            "model": SARVAM_TTS_MODEL,
            "voice": workflow_config.get("voice") or SARVAM_TTS_VOICE,
            "language": language_bcp47,
        },
    }


def build_fallback_event(
    run_id: int,
    layer: str,
    language: str,
    reason: str,
    requested_model: str = PRIMARY_REALTIME_MODEL,
    actual_model: str = SARVAM_STT_MODEL,
    error: Optional[str] = None,
    turn_number: Optional[int] = None,
    outcome: str = "success",
    timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    """Build one contract-shaped fallback event (section 1)."""
    return {
        "call_id": str(run_id),
        "layer": layer,
        "language": language,
        "requested_model": requested_model,
        "actual_model": actual_model,
        "fallback_applied": True,
        "reason": reason,
        "error": (error or "")[:500] if error else None,
        "timestamp": timestamp or datetime.now(UTC).isoformat(),
        "turn_number": turn_number,
        "outcome": outcome,
    }


async def record_fallback_event(
    run_id: int,
    layer: str,
    language: str,
    reason: str,
    requested_model: str = PRIMARY_REALTIME_MODEL,
    actual_model: str = SARVAM_STT_MODEL,
    error: Optional[str] = None,
    turn_number: Optional[int] = None,
    outcome: str = "success",
) -> Dict[str, Any]:
    """Append a fallback event to the run's logs and flag the run so the
    next call for its workflow uses the Sarvam config.

    The in-call effect is a record only: the live Gemini Live pipeline is
    not swapped mid-call (see module docstring). Returns the event.
    """
    event = build_fallback_event(
        run_id=run_id,
        layer=layer,
        language=language,
        reason=reason,
        requested_model=requested_model,
        actual_model=actual_model,
        error=error,
        turn_number=turn_number,
        outcome=outcome,
    )
    try:
        run = await db_client.get_workflow_run_by_id(run_id)
        existing = []
        if run is not None and isinstance(run.logs, dict):
            existing = list(run.logs.get("fallback_events") or [])
        existing.append(event)
        await db_client.update_workflow_run(
            run_id=run_id,
            logs={"fallback_events": existing},
            annotations={
                "sarvam_fallback": {
                    "triggered": True,
                    "reason": reason,
                    "applies_from": "next_call",
                    "recorded_at": event["timestamp"],
                }
            },
        )
    except Exception as exc:
        logger.error(f"Failed to record Sarvam fallback event for run {run_id}: {exc}")
    return event


async def maybe_trigger_sarvam_fallback(
    run_id: int,
    run_context: Dict[str, Any],
    layer: str = "llm",
    turn_number: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Evaluate the trigger for a live run and, when it fires, record the
    fallback event and return it (plus the next-call config). Returns None
    when Sarvam stays dormant.

    Intended call sites: the terminal pipeline error handler
    (api/services/pipecat/event_handlers.py, on_pipeline_error) for
    condition (a), and the tool-layer handover hook for condition (b).
    Condition (c) is evaluated by the caller from the run context.
    """
    reason = should_fallback_to_sarvam(run_context)
    if reason is None:
        return None
    language = (
        run_context.get("detected_language") or run_context.get("language") or "en"
    )
    event = await record_fallback_event(
        run_id=run_id,
        layer=layer,
        language=language,
        reason=reason,
        error=(
            str(run_context.get("realtime_error") or "")
            if run_context.get("realtime_error")
            else None
        ),
        turn_number=turn_number,
        outcome="success",
    )
    return {
        "event": event,
        "reason": reason,
        "next_call_config": resolve_sarvam_fallback_config(
            {"language": language}
        ),
    }

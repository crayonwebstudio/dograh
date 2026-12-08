"""Transcript and fallback reconstruction from Dograh run data.

Dograh stores no per-turn transcript table. The transcript is a text
file in S3/MinIO (WorkflowRunModel.transcript_url), built from in-memory
log events. This module parses that text into contract turns and marks
them reconstructed, and rebuilds fallback events from the unstructured
run logs JSON.

Fallback direction, confirmed 2026-12-08: Gemini Live (google_realtime)
is the primary engine for all four languages. Sarvam is backup only
(Saaras for STT, Bulbul for TTS) and engages only as fallback, with the
trigger reason recorded. Reconstruction below never invents that story:
a fallback event is returned only when the logs actually carry a
fallback marker, and the primary and fallback model names are taken
from the log entry itself, falling back to the known Gemini Live
primary and Sarvam fallback labels only when the log names a layer
(STT, LLM or TTS) without naming models.
"""

import re

from api.services.omnibot.errors import contract_error

# Lines in the generated transcript text look like "User: ..." or
# "Bot: ..." (exact casing varies by generator version). Anything else
# is treated as a continuation of the previous turn.
_SPEAKER_RE = re.compile(
    r"^\s*(user|bot|agent|caller|assistant|human)\s*[:\-–]\s*(.*)$",
    re.IGNORECASE,
)

# Fallback markers found in run logs. A log entry counts as a fallback
# event only if it carries one of these keys or values.
_FALLBACK_KEYS = (
    "fallback_applied",
    "fallback",
    "fallback_event",
    "fallback_triggered",
)

# Known model labels, used only to label a layer when the log entry
# names the layer but not the models.
PRIMARY_BY_LAYER = {
    "stt": "google_realtime",
    "llm": "gemini-live",
    "tts": "google_realtime",
}
FALLBACK_BY_LAYER = {
    "stt": "sarvam-saaras",
    "llm": "sarvam",
    "tts": "sarvam-bulbul",
}


def parse_transcript_text(text: str, call_id: str) -> tuple[list[dict], bool]:
    """Parse transcript text into contract turns.

    Returns (turns, reconstructed). Turns are always reconstructed here
    because Dograh has no native per-turn rows: speaker, turn number and
    language are derived from the text, and timestamps are not stored
    in the text, so timestamp fields are omitted rather than invented.
    """
    turns: list[dict] = []
    if not text or not text.strip():
        return turns, True
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _SPEAKER_RE.match(line)
        if match:
            speaker = match.group(1).lower()
            if speaker in ("caller", "human"):
                speaker = "user"
            elif speaker == "assistant":
                speaker = "bot"
            turns.append(
                {
                    "id": f"{call_id}-turn-{len(turns) + 1}",
                    "call_id": call_id,
                    "turn_number": len(turns) + 1,
                    "speaker": speaker,
                    "text": match.group(2).strip(),
                    "language": None,
                }
            )
        elif turns:
            turns[-1]["text"] = (turns[-1]["text"] + " " + line).strip()
        else:
            turns.append(
                {
                    "id": f"{call_id}-turn-1",
                    "call_id": call_id,
                    "turn_number": 1,
                    "speaker": "unknown",
                    "text": line,
                    "language": None,
                }
            )
    return turns, True


def _iter_log_entries(logs) -> list[dict]:
    """Flatten the unstructured run logs JSON into a list of dicts."""
    if not logs:
        return []
    if isinstance(logs, dict):
        entries: list[dict] = []
        for value in logs.values():
            if isinstance(value, dict):
                entries.append(value)
            elif isinstance(value, list):
                entries.extend([v for v in value if isinstance(v, dict)])
        return entries
    if isinstance(logs, list):
        return [v for v in logs if isinstance(v, dict)]
    return []


def _is_fallback_entry(entry: dict) -> bool:
    text = " ".join(str(v).lower() for v in entry.values())
    if any(key in entry for key in _FALLBACK_KEYS):
        return True
    return "fallback" in text


def _layer_of(entry: dict) -> str | None:
    layer = entry.get("layer") or entry.get("component") or entry.get("service")
    if isinstance(layer, str):
        lowered = layer.lower()
        for known in ("stt", "llm", "tts"):
            if known in lowered:
                return known
    text = " ".join(str(v).lower() for v in entry.values())
    for known in ("stt", "llm", "tts"):
        if known in text:
            return known
    return None


def reconstruct_fallback_events(logs, call_id: str) -> list[dict]:
    """Rebuild contract fallback events from run logs JSON.

    Only entries that actually carry a fallback marker are returned.
    When the entry names a layer but no models, the primary is recorded
    as Gemini Live (google_realtime) and the fallback as Sarvam for that
    layer (Saaras STT, Bulbul TTS), per the locked fallback direction.
    When the entry names no layer and no models, the event is still
    returned with layer and models absent rather than guessed.
    """
    events: list[dict] = []
    for entry in _iter_log_entries(logs):
        if not _is_fallback_entry(entry):
            continue
        layer = _layer_of(entry)
        requested = entry.get("requested_model") or entry.get("primary_model")
        actual = entry.get("actual_model") or entry.get("fallback_model")
        if requested is None and layer:
            requested = PRIMARY_BY_LAYER.get(layer)
        if actual is None and layer:
            actual = FALLBACK_BY_LAYER.get(layer)
        reason = entry.get("reason") or entry.get("error") or entry.get("trigger")
        if isinstance(reason, str) and len(reason) > 500:
            reason = reason[:500]
        events.append(
            {
                "call_id": call_id,
                "layer": layer,
                "requested_model": requested,
                "actual_model": actual,
                "fallback_applied": True,
                "reason": reason,
                "error": _truncate(entry.get("error")),
                "timestamp": entry.get("timestamp") or entry.get("created_at"),
                "turn_number": entry.get("turn_number"),
                "outcome": entry.get("outcome") or "success",
                "reconstructed": True,
            }
        )
    return events


def _truncate(value) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text[:500] if len(text) > 500 else text


def reconstruct_tool_calls(logs, call_id: str) -> list[dict]:
    """Rebuild the tool call log from run logs JSON, if structured."""
    calls: list[dict] = []
    for entry in _iter_log_entries(logs):
        tool = entry.get("tool") or entry.get("tool_name")
        if not tool:
            continue
        calls.append(
            {
                "tool": str(tool),
                "input": entry.get("input") or entry.get("arguments"),
                "result": entry.get("result") or entry.get("output"),
                "duration": entry.get("duration_ms") or entry.get("duration"),
                "timestamp": entry.get("timestamp") or entry.get("created_at"),
                "reconstructed": True,
            }
        )
    return calls


def require_transcript_key(run: dict) -> str:
    """Return the transcript storage key for a run, or 404."""
    key = run.get("transcript_url")
    if not key:
        raise contract_error(
            404, "No transcript is stored for this call.", "not_found"
        )
    return key

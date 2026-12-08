"""Voice cloning (contract section 3).

Cloning paths, stated plainly:
- ElevenLabs: REAL cloning via the ElevenLabs API (POST /v1/voices/add).
  Needs ELEVENLABS_API_KEY in the environment. The sample file is uploaded
  to the provider; a copy is also stored in S3/MinIO for audit.
- ElevenLabs pasted voice id: REAL, first path. POST /api/v1/voices with a
  provider_voice_id accepts an already-cloned ElevenLabs voice id, no
  provider call, status ready.
- Sarvam: NO cloning API. Sarvam exposes Bulbul TTS with stock voices only;
  no voice-clone endpoint exists in the Sarvam API surface Dograh uses, and
  none is implemented here. A Sarvam clone request is rejected with 422
  and a clear message, never silently stored as a clone. Sarvam is backup
  TTS only (milan, 2026-12-08); Gemini Live is the primary voice engine.

Voice test synthesises through the configured provider TTS (ElevenLabs or
Sarvam Bulbul) and returns a short-lived signed URL. No fake audio is ever
synthesised. Without the provider key the endpoint returns 503.
"""

import io
import json
import os
import wave
from datetime import UTC, datetime
from typing import Any, Optional

import httpx
from fastapi import HTTPException
from loguru import logger

from api.db import db_client
from api.services.omnibot_gaps.constants import (
    CONTRACT_LANGUAGES,
    VOICE_PROVIDERS,
    VOICE_SAMPLE_EXTENSIONS,
    VOICE_SAMPLE_MAX_BYTES,
    VOICE_SAMPLE_MAX_SECONDS,
    VOICE_SAMPLE_RECOMMENDED_MAX_SECONDS,
    VOICE_SAMPLE_RECOMMENDED_MIN_SECONDS,
    VOICE_TEST_PREVIEW_EXPIRY_SECONDS,
)
from api.services.storage import storage_fs

ELEVENLABS_API_BASE = "https://api.elevenlabs.io/v1"
SARVAM_API_BASE = "https://api.sarvam.ai"


class ProviderUnavailableError(Exception):
    """The provider key is absent, so the provider call cannot be made."""


class ProviderNotSupportedError(Exception):
    """The provider has no cloning capability to call."""


def validate_sample(filename: str, size_bytes: int, content: bytes) -> dict:
    """Validate a clone sample. Returns a report dict, never raises for a
    merely short or long recommended sample; hard failures raise 400."""
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in VOICE_SAMPLE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": "Sample must be a WAV, MP3 or M4A audio file.",
                "details": {"filename": filename},
            },
        )
    if size_bytes <= 0 or size_bytes > VOICE_SAMPLE_MAX_BYTES:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": "Sample must be non-empty and at most 50 MB.",
                "details": {"size_bytes": size_bytes},
            },
        )
    duration_seconds: Optional[float] = None
    if ext == ".wav":
        try:
            with wave.open(io.BytesIO(content), "rb") as wav:
                duration_seconds = wav.getnframes() / float(wav.getframerate())
        except Exception:
            duration_seconds = None
        if duration_seconds is not None and duration_seconds > VOICE_SAMPLE_MAX_SECONDS:
            raise HTTPException(
                status_code=400,
                detail={
                    "error_code": "validation_error",
                    "message": "Sample must be at most 10 minutes.",
                    "details": {"duration_seconds": duration_seconds},
                },
            )
    # MP3/M4A duration is not parsed here (no ffmpeg dependency in the API
    # worker); size is the enforced bound for those formats.
    recommended = True
    if duration_seconds is not None and not (
        VOICE_SAMPLE_RECOMMENDED_MIN_SECONDS
        <= duration_seconds
        <= VOICE_SAMPLE_RECOMMENDED_MAX_SECONDS
    ):
        recommended = False
    return {
        "extension": ext,
        "size_bytes": size_bytes,
        "duration_seconds": duration_seconds,
        "recommended_duration": recommended,
    }


def sample_storage_key(organization_id: int, voice_id: str, filename: str) -> str:
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ".wav"
    return f"voices/{organization_id}/{voice_id}/sample{ext}"


async def store_sample(key: str, content: bytes) -> bool:
    return await storage_fs.acreate_file_from_bytes(key, content)


async def clone_with_elevenlabs(
    name: str, filename: str, content: bytes, language: str
) -> str:
    """Call the real ElevenLabs voice-add API. Returns the provider voice id."""
    api_key = os.environ.get("ELEVENLABS_API_KEY")
    if not api_key:
        raise ProviderUnavailableError(
            "ELEVENLABS_API_KEY is not set, so ElevenLabs cloning cannot run."
        )
    mime = {"wav": "audio/wav", "mp3": "audio/mpeg", "m4a": "audio/mp4"}.get(
        filename.rsplit(".", 1)[-1].lower(), "audio/wav"
    )
    files = {"files": (filename, content, mime)}
    data = {
        "name": name,
        "labels": json.dumps({"language": language}),
    }
    async with httpx.AsyncClient(timeout=120.0) as client:
        response = await client.post(
            f"{ELEVENLABS_API_BASE}/voices/add",
            headers={"xi-api-key": api_key},
            files=files,
            data=data,
        )
    if response.status_code >= 400:
        logger.error(f"ElevenLabs clone failed: {response.status_code}")
        raise HTTPException(
            status_code=502,
            detail={
                "error_code": "upstream_error",
                "message": "The voice provider returned an error.",
                "details": {},
            },
        )
    voice_id = response.json().get("voice_id")
    if not voice_id:
        raise HTTPException(
            status_code=502,
            detail={
                "error_code": "upstream_error",
                "message": "The voice provider returned no voice id.",
                "details": {},
            },
        )
    return str(voice_id)


async def create_clone_record(
    organization_id: int,
    provider: str,
    name: str,
    language: str,
    filename: str,
    content: bytes,
    consent_statement: str,
) -> dict:
    """Full clone flow: validate, store the sample, create the consent record,
    call the provider where a real clone API exists, persist the voice row."""
    if language not in CONTRACT_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": "Language must be one of hi, en, gu, de.",
                "details": {"language": language},
            },
        )
    if provider not in VOICE_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": "Provider must be sarvam or elevenlabs.",
                "details": {"provider": provider},
            },
        )
    if provider == "sarvam":
        raise ProviderNotSupportedError(
            "Sarvam has no voice cloning API. Use elevenlabs to clone, or "
            "paste an existing provider voice id via POST /api/v1/voices."
        )
    report = validate_sample(filename, len(content), content)
    voice = await db_client.create_voice_record(
        organization_id=organization_id,
        provider=provider,
        name=name,
        language=language,
        cloned_flag=True,
        status="processing",
    )
    key = sample_storage_key(organization_id, voice.voice_id, filename)
    stored = await store_sample(key, content)
    if not stored:
        await db_client.update_voice_record(
            voice.voice_id, organization_id, status="failed"
        )
        raise HTTPException(
            status_code=500,
            detail={
                "error_code": "internal_error",
                "message": "The voice sample could not be stored.",
                "details": {},
            },
        )
    consent = await db_client.create_consent_record(
        voice_id=voice.voice_id,
        consent_statement=consent_statement,
        confirmed_at=datetime.now(UTC),
    )
    await db_client.update_voice_record(
        voice.voice_id,
        organization_id,
        sample_storage_key=key,
        consent_record_id=consent.consent_record_id,
    )
    try:
        provider_voice_id = await clone_with_elevenlabs(
            name, filename, content, language
        )
    except ProviderUnavailableError as exc:
        await db_client.update_voice_record(
            voice.voice_id, organization_id, status="failed"
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": "upstream_error",
                "message": str(exc),
                "details": {"sample_stored": True, "consent_record_id": consent.consent_record_id},
            },
        ) from exc
    voice = await db_client.update_voice_record(
        voice.voice_id,
        organization_id,
        provider_voice_id=provider_voice_id,
        status="ready",
    )
    return {
        "id": voice.voice_id,
        "business_id": str(organization_id),
        "provider": provider,
        "voice_id": provider_voice_id,
        "name": name,
        "language": language,
        "cloned_flag": True,
        "consent_record_id": consent.consent_record_id,
        "status": "ready",
        "sample_duration_seconds": report["duration_seconds"],
        "sample_recommended_duration": report["recommended_duration"],
    }


async def _synthesize_elevenlabs(
    provider_voice_id: str, text: str, language: str
) -> bytes:
    api_key = os.environ.get("ELEVENLABS_API_KEY")
    if not api_key:
        raise ProviderUnavailableError(
            "ELEVENLABS_API_KEY is not set, so the voice test cannot run."
        )
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(
            f"{ELEVENLABS_API_BASE}/text-to-speech/{provider_voice_id}",
            headers={"xi-api-key": api_key, "Content-Type": "application/json"},
            json={
                "text": text,
                "model_id": "eleven_multilingual_v2",
                "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
            },
        )
    if response.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail={
                "error_code": "upstream_error",
                "message": "The voice provider returned an error.",
                "details": {},
            },
        )
    return response.content


async def _synthesize_sarvam(
    text: str, language: str, speaker: str = "shubh"
) -> bytes:
    api_key = os.environ.get("SARVAM_API_KEY")
    if not api_key:
        raise ProviderUnavailableError(
            "SARVAM_API_KEY is not set, so the voice test cannot run."
        )
    target_language_code = {
        "hi": "hi-IN",
        "en": "en-IN",
        "gu": "gu-IN",
        "de": "de-DE",
    }.get(language, "en-IN")
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(
            f"{SARVAM_API_BASE}/text-to-speech",
            headers={"api-subscription-key": api_key},
            json={
                "inputs": [text],
                "target_language_code": target_language_code,
                "speaker": speaker,
                "model": "bulbul:v3",
                "pitch": 0,
                "pace": 1.0,
                "loudness": 1.0,
                "speech_sample_rate": 22050,
                "enable_preprocessing": True,
            },
        )
    if response.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail={
                "error_code": "upstream_error",
                "message": "The voice provider returned an error.",
                "details": {},
            },
        )
    content_type = response.headers.get("content-type", "")
    if content_type.startswith("audio/"):
        return response.content
    payload = response.json()
    audios = payload.get("audios") or []
    if not audios:
        raise HTTPException(
            status_code=502,
            detail={
                "error_code": "upstream_error",
                "message": "The voice provider returned no audio.",
                "details": {},
            },
        )
    import base64

    return base64.b64decode(audios[0])


async def test_voice(
    organization_id: int, voice_id: str, text: str, language: str
) -> dict:
    """Synthesise `text` with the voice's provider TTS and return a signed
    URL to the audio. Never synthesises fake audio; without provider creds
    this raises a 503."""
    if language not in CONTRACT_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "validation_error",
                "message": "Language must be one of hi, en, gu, de.",
                "details": {"language": language},
            },
        )
    voice = await db_client.get_voice_record(voice_id, organization_id)
    if not voice:
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": "not_found",
                "message": "Voice not found.",
                "details": {},
            },
        )
    if voice.status != "ready":
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "conflict",
                "message": "Voice is not ready for testing.",
                "details": {"status": voice.status},
            },
        )
    try:
        if voice.provider == "elevenlabs":
            if not voice.provider_voice_id:
                raise ProviderUnavailableError(
                    "This voice has no ElevenLabs voice id to synthesise with."
                )
            audio = await _synthesize_elevenlabs(voice.provider_voice_id, text, language)
            ext = "mp3"
        elif voice.provider == "sarvam":
            audio = await _synthesize_sarvam(text, language)
            ext = "wav"
        else:
            raise HTTPException(
                status_code=400,
                detail={
                    "error_code": "validation_error",
                    "message": "Unknown voice provider.",
                    "details": {"provider": voice.provider},
                },
            )
    except ProviderUnavailableError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": "upstream_error",
                "message": str(exc),
                "details": {},
            },
        ) from exc
    key = f"voices/{organization_id}/{voice_id}/test-{int(datetime.now(UTC).timestamp())}.{ext}"
    stored = await storage_fs.acreate_file_from_bytes(key, audio)
    if not stored:
        raise HTTPException(
            status_code=500,
            detail={
                "error_code": "internal_error",
                "message": "The test audio could not be stored.",
                "details": {},
            },
        )
    preview_url = await storage_fs.aget_signed_url(
        key, expiration=VOICE_TEST_PREVIEW_EXPIRY_SECONDS
    )
    if not preview_url:
        raise HTTPException(
            status_code=500,
            detail={
                "error_code": "internal_error",
                "message": "A preview URL could not be generated.",
                "details": {},
            },
        )
    expires_at = datetime.now(UTC).timestamp() + VOICE_TEST_PREVIEW_EXPIRY_SECONDS
    return {
        "voice_id": voice_id,
        "preview_url": preview_url,
        "expires_at": datetime.fromtimestamp(expires_at, tz=UTC).isoformat(),
    }

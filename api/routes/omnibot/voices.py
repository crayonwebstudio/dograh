"""Voices, contract section 3 (ADAPT, list only).

Dograh has a provider voice catalog, not persisted voice records, so
GET /api/v1/voices lists the catalog. Clone, create, delete and test
are BUILD and owned by another worker in a separate router file; both
routers may share the /api/v1/voices prefix.

Catalog sources: the Dograh (MPS) catalog needs no provider connection,
other providers need an active provider connection in the org. When no
connection exists for a requested provider, that provider contributes
no voices, and the response says so, rather than inventing voices.
"""

from fastapi import APIRouter, Depends, Query

from api.services.omnibot import dograh_client
from api.services.omnibot.auth import OmnibotContext, get_omnibot_context
from api.services.omnibot.ids import str_id
from api.services.omnibot.pagination import paginate, parse_page_params

router = APIRouter()

CATALOG_PROVIDERS = ("dograh", "elevenlabs", "deepgram", "sarvam", "cartesia", "rime")


@router.get("/voices")
async def list_voices(
    ctx: OmnibotContext = Depends(get_omnibot_context),
    language: str | None = Query(default=None),
    provider: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    """List voices for one business: persisted OmniBot voice records
    first (cloned and pasted voices, with consent records), then the
    provider catalog (stock voices, cloned_flag false). Catalog voices
    already present as a record are not listed twice.
    """
    page, page_size = parse_page_params(page, page_size)
    records = await dograh_client.list_voice_records(
        ctx.organization_id, language=language, provider=provider
    )
    items: list[dict] = [_record_shape(record, ctx.business_id) for record in records]
    record_voice_ids = {
        getattr(record, "provider_voice_id", None) for record in records
    }
    providers = [provider] if provider else list(CATALOG_PROVIDERS)
    connections = await dograh_client.list_provider_connections(ctx.organization_id)
    by_provider = {}
    for conn in connections:
        by_provider.setdefault(getattr(conn, "provider", None), []).append(conn)
    notes: list[str] = []
    for name in providers:
        if name == "dograh":
            voices = await dograh_client.list_provider_voices(
                ctx.organization_id, "dograh", language=language
            )
            items.extend(_shape(voice, ctx.business_id, "dograh") for voice in voices)
            continue
        conns = by_provider.get(name, [])
        if not conns:
            notes.append(
                f"No active provider connection for {name}, so no {name} voices are listed."
            )
            continue
        for conn in conns:
            voices = await dograh_client.list_provider_voices(
                ctx.organization_id,
                name,
                connection_uuid=getattr(conn, "uuid", None),
                language=language,
            )
            items.extend(_shape(voice, ctx.business_id, name) for voice in voices)
    if language:
        items = [
            item
            for item in items
            if not item.get("language") or item.get("language") == language
        ]
    items = [
        item
        for item in items
        if item.get("cloned_flag")
        or item.get("voice_id") not in record_voice_ids
    ]
    start = (page - 1) * page_size
    result = paginate(items[start : start + page_size], len(items), page, page_size)
    if notes:
        result["notes"] = notes
    return result


def _record_shape(record, business_id: str) -> dict:
    return {
        "id": str_id(getattr(record, "voice_id", None)),
        "business_id": business_id,
        "provider": getattr(record, "provider", None),
        "voice_id": getattr(record, "provider_voice_id", None),
        "name": getattr(record, "name", None),
        "language": getattr(record, "language", None),
        "cloned_flag": bool(getattr(record, "cloned_flag", False)),
        "consent_record_id": getattr(record, "consent_record_id", None),
    }


def _shape(voice, business_id: str, provider: str) -> dict:
    if isinstance(voice, dict):
        voice_id = voice.get("voice_id")
        name = voice.get("name")
        lang = voice.get("language")
    else:
        voice_id = getattr(voice, "voice_id", None)
        name = getattr(voice, "name", None)
        lang = getattr(voice, "language", None)
    return {
        "id": str_id(voice_id),
        "business_id": business_id,
        "provider": provider,
        "voice_id": voice_id,
        "name": name,
        "language": lang,
        "cloned_flag": False,
        "consent_record_id": None,
    }

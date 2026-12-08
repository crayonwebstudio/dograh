"""Adapter auth: platform token plus business_id to Dograh organization.

Dograh accepts X-API-Key per org, local JWT, or Stack Auth. There is no
Nest.js platform token acceptance. The adapter bridges that gap:

1. The dashboard calls with its Nest.js platform token (Authorization:
   Bearer <token>) and a business_id.
2. The adapter resolves business_id through the OmnibotBusiness mapping
   to a Dograh organization_id.
3. Routes then use that organization_id directly against the Dograh DB
   clients, exactly as Dograh's own get_user does after X-API-Key auth.

Why the raw Dograh key is not re-presented: Dograh stores only the key
hash (APIKeyModel.key_hash). The raw key is shown once at mint time and
cannot be recovered afterwards, so an in-process adapter cannot present
it again. The minted key stays valid for external callers that do
present X-API-Key, and the mapping row records which key belongs to
the org. No organization is ever auto-created: a business with no
mapping row gets 403 "organization not onboarded".

Platform token verification against Nest.js is not done here: there is
no Nest.js token validator inside Dograh. The token is required and
must be a non-empty Bearer token; real verification against the
platform is an integration item for the coordinator, recorded in the
adapter report. The mapping lookup is the authorization check that
actually scopes the caller to one organization.
"""

from dataclasses import dataclass

from fastapi import Header, Path, Query

from api.db import db_client
from api.db.omnibot_client import omnibot_db
from api.services.omnibot.errors import contract_error, not_onboarded
from api.services.omnibot.rate_limit import check_rate_limit


@dataclass
class OmnibotContext:
    business_id: str
    organization_id: int
    dograh_api_key_id: int | None
    user_id: int | None = None


def _extract_token(
    authorization: str | None, x_platform_token: str | None
) -> str:
    if authorization:
        parts = authorization.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
        if parts and parts[0].strip():
            return parts[0].strip()
    if x_platform_token and x_platform_token.strip():
        return x_platform_token.strip()
    raise contract_error(401, "No platform token was provided.", "unauthorized")


async def lookup_business(business_id: str):
    """Return the OmnibotBusiness mapping row, or None."""
    return await omnibot_db.get_by_business_id(business_id)


async def resolve_business(
    business_id: str | None, authorization: str | None, x_platform_token: str | None = None
) -> OmnibotContext:
    """Resolve a platform token plus business_id to an org context."""
    _extract_token(authorization, x_platform_token)
    if not business_id:
        raise contract_error(
            400, "business_id is required.", "validation_error"
        )
    mapping = await lookup_business(business_id)
    if mapping is None:
        raise not_onboarded(business_id)
    user_id = None
    if mapping.dograh_api_key_id:
        user_id = await omnibot_db.get_api_key_creator(mapping.dograh_api_key_id)
    return OmnibotContext(
        business_id=business_id,
        organization_id=mapping.organization_id,
        dograh_api_key_id=mapping.dograh_api_key_id,
        user_id=user_id,
    )


async def get_omnibot_context(
    business_id: str | None = Query(default=None),
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_platform_token: str | None = Header(default=None, alias="X-Platform-Token"),
) -> OmnibotContext:
    """Dependency for GET routes: business_id comes from the query."""
    ctx = await resolve_business(business_id, authorization, x_platform_token)
    await check_rate_limit(ctx.business_id)
    return ctx


async def get_omnibot_context_for_path(
    business_id: str = Path(...),
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_platform_token: str | None = Header(default=None, alias="X-Platform-Token"),
) -> OmnibotContext:
    """Dependency for routes where business_id is a path parameter."""
    ctx = await resolve_business(business_id, authorization, x_platform_token)
    await check_rate_limit(ctx.business_id)
    return ctx


async def get_omnibot_context_no_limit(
    business_id: str | None = Query(default=None),
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_platform_token: str | None = Header(default=None, alias="X-Platform-Token"),
) -> OmnibotContext:
    """Same resolution without the rate limit check (tests use this)."""
    return await resolve_business(business_id, authorization, x_platform_token)


async def mint_api_key_for_org(
    organization_id: int, name: str, created_by: int | None = None
) -> tuple[int, str]:
    """Mint a Dograh API key for an org.

    Returns (key id, raw key). The raw key is shown once only: Dograh
    stores only its hash, so the caller must hand the raw key to the
    operator securely at mint time. The adapter never stores it.
    """
    api_key, raw_api_key = await db_client.create_api_key(
        organization_id=organization_id, name=name, created_by=created_by
    )
    return api_key.id, raw_api_key

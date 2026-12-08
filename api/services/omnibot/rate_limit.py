"""Redis fixed-window rate limiter.

Contract: 100 requests per minute per business, 429 rate_limited with a
retry_after_seconds field. One fixed window per business per minute,
keyed omnibot:ratelimit:{business_id}:{minute}. If Redis is unavailable
the limiter fails open (the request proceeds) and logs, so a cache
outage never takes the API down. That fail-open is deliberate and is
recorded in the adapter report.
"""

import time

import redis.asyncio as aioredis
from loguru import logger

from api.constants import REDIS_URL
from api.services.omnibot.errors import OmnibotError

LIMIT_PER_MINUTE = 100
WINDOW_SECONDS = 60

_redis_client: aioredis.Redis | None = None


async def _get_redis() -> aioredis.Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = await aioredis.from_url(REDIS_URL, decode_responses=True)
    return _redis_client


async def check_rate_limit(business_id: str) -> None:
    """Raise 429 rate_limited when the business used its 100/min budget."""
    window = int(time.time() // WINDOW_SECONDS)
    key = f"omnibot:ratelimit:{business_id}:{window}"
    try:
        client = await _get_redis()
        count = await client.incr(key)
        if count == 1:
            await client.expire(key, WINDOW_SECONDS)
    except Exception as exc:
        logger.warning(f"OmniBot rate limiter unavailable, failing open: {exc}")
        return
    if count > LIMIT_PER_MINUTE:
        retry_after = WINDOW_SECONDS - (int(time.time()) % WINDOW_SECONDS)
        raise OmnibotError(
            status_code=429,
            error_code="rate_limited",
            message="Too many requests. Slow down and retry shortly.",
            details={"retry_after_seconds": retry_after},
        )

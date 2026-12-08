"""Handover after 2 failures (locked decision 11).

Rule: after 1 failure on the same request, retry once with a rephrased
question. After 2 failures, offer conference transfer (locked default: the
bot stays on the line and introduces the caller, then drops off). If no
transfer number is configured, apologise, offer a callback and end the call.
Never loop.

Hook points (verified in this repo):
- Tool layer, the most specific layer that sees a per-request failure:
  api/services/workflow/pipecat_engine_custom_tools.py, HTTP tool handler
  except block (line ~400) and MCP tool handler except block (line ~423).
  Both handlers have self._engine._workflow_run_id, so a failed tool call
  increments this counter. The handler returns the error to the LLM, which
  is what rephrases and retries; at count 2 the decision returned here
  tells the agent to offer the transfer instead.
- Terminal pipeline errors: api/services/pipecat/event_handlers.py,
  on_pipeline_error (line ~407). A terminal error counts as a failure and
  is persisted, but the pipeline is already ending, so no transfer can be
  offered from that path.

What this module does NOT do: there is no per-turn failure signal in the
Pipecat pipeline for an LLM misunderstanding or a misheard answer. The
AnswerSupervisor (api/services/pipecat/processors/answer_supervisor.py)
classifies human vs machine speech at call opening, it does not emit a
turn-failure event. So a conversational failure that is not a tool error
or a terminal pipeline error does not increment this counter yet. The
counter, the decision function and the run persistence are real; the
missing piece is a turn-failure emitter at the agent node, which is
recorded as open in the report.
"""

import os
from typing import Any, Dict, Optional

import redis.asyncio as aioredis
from loguru import logger

from api.constants import REDIS_URL
from api.db import db_client

HANDOVER_REDIS_KEY_PREFIX = "omnibot:handover"
HANDOVER_REDIS_TTL_SECONDS = 86400

RETRY_LINE = (
    "Let me ask that a different way, so I can get this right for you."
)
TRANSFER_LINE = (
    "I am having trouble with this request, so let me connect you with a "
    "person who can help. I will stay on the line and introduce you, then "
    "leave you with them."
)
CALLBACK_LINE = (
    "I am sorry, I cannot reach a person right now. May I take your number "
    "and have someone call you back?"
)


def redis_key(run_id: int) -> str:
    return f"{HANDOVER_REDIS_KEY_PREFIX}:{run_id}"


def decide_after_failure(
    failure_count: int, transfer_destination: Optional[str] = None
) -> Dict[str, Any]:
    """Pure decision rule. failure_count is the count including this failure."""
    if failure_count <= 0:
        return {"action": "none", "failure_count": failure_count, "line": None}
    if failure_count == 1:
        return {
            "action": "retry",
            "failure_count": failure_count,
            "line": RETRY_LINE,
            "instruction": (
                "Retry the same request once, rephrased. Do not repeat the "
                "exact question that just failed."
            ),
        }
    if transfer_destination:
        return {
            "action": "offer_transfer",
            "failure_count": failure_count,
            "line": TRANSFER_LINE,
            "transfer_mode": "conference",
            "transfer_destination": transfer_destination,
            "instruction": (
                "Offer a conference transfer to the configured destination. "
                "The bot stays on the line, introduces the caller, then drops off."
            ),
        }
    return {
        "action": "callback_and_end",
        "failure_count": failure_count,
        "line": CALLBACK_LINE,
        "transfer_destination": None,
        "instruction": (
            "No transfer number is configured. Apologise, offer a callback, "
            "and end the call. Do not loop or retry again."
        ),
    }


class HandoverCounter:
    """Per-call failure counter in Redis, keyed by run id.

    Redis is the live counter; the run's annotations JSON plus the
    failure_count / handover_flag columns are the durable backup, written
    by record_turn_failure. If Redis is unavailable, the counter falls back
    to the run row alone.
    """

    def __init__(self, redis_client: Optional[Any] = None):
        self._redis_client = redis_client

    async def _get_redis(self) -> Any:
        if self._redis_client is None:
            self._redis_client = await aioredis.from_url(
                REDIS_URL, decode_responses=True
            )
        return self._redis_client

    async def increment(self, run_id: int) -> int:
        try:
            redis = await self._get_redis()
            count = await redis.incr(redis_key(run_id))
            await redis.expire(redis_key(run_id), HANDOVER_REDIS_TTL_SECONDS)
            return int(count)
        except Exception as exc:
            logger.warning(f"Handover counter Redis unavailable for run {run_id}: {exc}")
            return -1

    async def get(self, run_id: int) -> int:
        try:
            redis = await self._get_redis()
            value = await redis.get(redis_key(run_id))
            return int(value) if value is not None else 0
        except Exception:
            return 0

    async def reset(self, run_id: int) -> None:
        try:
            redis = await self._get_redis()
            await redis.delete(redis_key(run_id))
        except Exception:
            pass


async def record_turn_failure(
    run_id: int,
    reason: str,
    transfer_destination: Optional[str] = None,
    turn_number: Optional[int] = None,
    counter: Optional[HandoverCounter] = None,
) -> Dict[str, Any]:
    """Record one failure for a run and return the handover decision.

    Best-effort bookkeeping: a persistence failure must never mask the
    original tool or pipeline error that called this.
    """
    counter = counter or HandoverCounter()
    count = await counter.increment(run_id)
    if count < 0:
        run = await db_client.get_workflow_run_by_id(run_id)
        count = int((run.annotations or {}).get("failure_count") or 0) + 1 if run else 1
    decision = decide_after_failure(count, transfer_destination)
    try:
        await db_client.record_run_handover(
            run_id=run_id,
            failure_count=count,
            handover_flag=decision["action"] in ("offer_transfer", "callback_and_end"),
            annotations_patch={
                "handover_reason": reason,
                "handover_turn": turn_number,
                "handover_action": decision["action"],
            },
        )
    except Exception as exc:
        logger.error(f"Failed to persist handover state for run {run_id}: {exc}")
    logger.info(
        f"Run {run_id} failure {count} ({reason}): {decision['action']}"
    )
    return decision

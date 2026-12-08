"""Analytics overview (contract section 11).

Composed from Dograh daily reports and usage breakdowns: the run rows
themselves (WorkflowRunModel) carry created_at, cost_info, usage_info,
gathered_context, annotations, handover_flag and failure_count.

Honest gaps, returned as null or empty with a note, never fabricated:
- median_turn_latency_ms: no Dograh source (no per-turn latency is stored).
- funnel: no Dograh source (no per-step request/understood/action/verified
  counts). Steps are returned with null counts.
- by_category: no Dograh source (no order/support/payment/booking
  classification is stored per call). Returned empty.
- handover_rate: computed from handover_flag on runs in range; null when
  there are no calls in range.
- credits_used: computed from usage_info call_duration_seconds at 1 credit
  per minute, rounded up, minimum 1 credit per connected call (contract
  section 12). Calls with no duration contribute 0.
"""

import math
import statistics
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional

from api.db import db_client
from api.services.omnibot_gaps.constants import COST_PER_MINUTE_INR

FUNNEL_STEPS = [
    "requests received",
    "understood and planned",
    "actions executed",
    "verified and completed",
]

OVERVIEW_NOTES = [
    "median_turn_latency_ms has no Dograh source and is null, not measured.",
    "funnel steps have no Dograh source and are null, not estimated.",
    "by_category has no Dograh source and is empty, not classified.",
    "cost_per_minute is the India rate Rs 2.02 until Phase 3 measures the German rate.",
]


def _credits_for_run(run: Any) -> int:
    usage = run.usage_info or {}
    seconds = usage.get("call_duration_seconds")
    try:
        seconds = float(seconds)
    except (TypeError, ValueError):
        return 0
    if seconds <= 0:
        return 0
    return max(1, math.ceil(seconds / 60.0))


def _total_cost(run: Any) -> float:
    cost = run.cost_info or {}
    for key in ("total_cost_usd", "cost_usd", "total_cost"):
        try:
            return float(cost.get(key) or 0.0)
        except (TypeError, ValueError):
            continue
    return 0.0


def compute_overview(runs: List[Any]) -> Dict[str, Any]:
    """Pure aggregation over run rows. `runs` are WorkflowRunModel rows."""
    calls_handled = len(runs)
    handed_off = sum(1 for run in runs if getattr(run, "handover_flag", None))
    handover_rate = (
        round(handed_off / calls_handled, 4) if calls_handled else None
    )
    credits_used = sum(_credits_for_run(run) for run in runs)
    daily: Dict[str, Dict[str, int]] = defaultdict(
        lambda: {"date": "", "calls": 0, "completed": 0, "handed_off": 0}
    )
    for run in runs:
        day = run.created_at.date().isoformat() if run.created_at else "unknown"
        entry = daily[day]
        entry["date"] = day
        entry["calls"] += 1
        if getattr(run, "is_completed", None):
            entry["completed"] += 1
        if getattr(run, "handover_flag", None):
            entry["handed_off"] += 1
    daily_trend = [daily[key] for key in sorted(daily)]
    return {
        "calls_handled": calls_handled,
        "handover_rate": handover_rate,
        "median_turn_latency_ms": None,
        "cost_per_minute": COST_PER_MINUTE_INR,
        "credits_used": credits_used,
        "funnel": [
            {
                "step": step,
                "count": None,
                "went_on_pct": None,
                "handed_off": None,
                "paused_for_input": None,
                "retried": None,
            }
            for step in FUNNEL_STEPS
        ],
        "by_category": [],
        "daily_trend": daily_trend,
        "notes": list(OVERVIEW_NOTES),
    }


async def get_overview(
    organization_id: int,
    from_date: Optional[datetime] = None,
    to_date: Optional[datetime] = None,
    workflow_id: Optional[int] = None,
    language: Optional[str] = None,
) -> Dict[str, Any]:
    """GET /api/v1/analytics/overview for one organization.

    Language filtering has no run source (runs do not store a language
    field), so the language parameter is accepted and ignored, and that is
    stated in the notes rather than silently filtering on a wrong field.
    """
    runs = await db_client.list_runs_for_analytics(
        organization_id=organization_id,
        start=from_date,
        end=to_date,
        workflow_id=workflow_id,
    )
    overview = compute_overview(runs)
    overview["business_id"] = str(organization_id)
    overview["from_date"] = from_date.isoformat() if from_date else None
    overview["to_date"] = to_date.isoformat() if to_date else None
    if language is not None:
        overview["notes"].append(
            "Language filter is accepted but not applied: runs store no language field."
        )
    return overview

"""Analytics, contract section 11 (ADAPT, calls only).

GET /api/v1/analytics/calls aggregates by outcome from usage runs.
by_use_case is derived from the run workflow id and name, which Dograh
does return. by_language, by_sentiment and by_classification are not
returned by Dograh, so they are empty arrays, never fabricated values.
The overview endpoint is BUILD and owned by another worker.
"""

from collections import Counter
from datetime import datetime

from fastapi import APIRouter, Depends, Query

from api.services.omnibot import dograh_client
from api.services.omnibot.auth import OmnibotContext, get_omnibot_context

router = APIRouter()

MAX_AGGREGATE_RUNS = 1000


@router.get("/analytics/calls")
async def analytics_calls(
    ctx: OmnibotContext = Depends(get_omnibot_context),
    from_date: str | None = Query(default=None),
    to_date: str | None = Query(default=None),
    use_case_id: str | None = Query(default=None),
    language: str | None = Query(default=None),
):
    """Call aggregates for charts, computed from usage runs."""
    start = datetime.fromisoformat(from_date) if from_date else None
    end = datetime.fromisoformat(to_date) if to_date else None
    runs: list[dict] = []
    page = 1
    while len(runs) < MAX_AGGREGATE_RUNS:
        payload = await dograh_client.list_usage_runs(
            ctx.organization_id, start=start, end=end, page=page, limit=100
        )
        batch = payload.get("runs", [])
        if not batch:
            break
        runs.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    if use_case_id:
        runs = [run for run in runs if str(run.get("workflow_id")) == use_case_id]
    by_outcome = Counter(
        (run.get("disposition") or run.get("state") or "unknown") for run in runs
    )
    by_use_case = Counter(
        (run.get("workflow_name") or str(run.get("workflow_id")))
        for run in runs
    )
    return {
        "total": len(runs),
        "by_outcome": [
            {"outcome": outcome, "count": count}
            for outcome, count in sorted(by_outcome.items())
        ],
        "by_language": [],
        "by_use_case": [
            {"use_case": name, "count": count}
            for name, count in sorted(by_use_case.items())
        ],
        "by_sentiment": [],
        "by_classification": [],
        "notes": (
            "by_language, by_sentiment and by_classification are empty: "
            "Dograh stores no language, sentiment or classification per run."
        ),
    }

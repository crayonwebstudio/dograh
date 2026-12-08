"""Daily retention purge (contract section 7).

Runs daily at 02:00 UTC via the arq cron in api/tasks/arq.py. For every
organization with a retention setting (and for the default 30 days where
none is set), deletes expired calls in the contract order: S3 recording,
transcript object, then the call record. A call on legal hold is never
deleted.
"""

from loguru import logger

from api.db import db_client
from api.services.omnibot_gaps.retention import purge_organization
from api.services.storage import storage_fs


async def purge_expired_calls(_ctx) -> None:
    """Arq cron job: purge expired calls for all organizations."""
    settings = await db_client.list_retention_settings()
    organization_ids = [row.organization_id for row in settings]
    if not organization_ids:
        logger.info("Retention purge: no retention settings configured, nothing to do")
        return
    for organization_id in organization_ids:
        try:
            result = await purge_organization(organization_id, storage_fs)
            logger.info(f"Retention purge for org {organization_id}: {result}")
        except Exception as exc:
            logger.error(
                f"Retention purge failed for org {organization_id}: {exc}"
            )

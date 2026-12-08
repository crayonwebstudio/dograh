"""OmniBot gap routers.

Dograh convention: each router carries its own prefix WITHOUT the /api/v1
mount point (e.g. "/voices"). The coordinator mounts these routers under
/api/v1, so the full paths are /api/v1/voices, /api/v1/businesses/...,
/api/v1/analytics/overview and /api/v1/calls/{id}/delete.
"""

from api.routes.omnibot_gaps.analytics import router as analytics_router
from api.routes.omnibot_gaps.calls import router as calls_router
from api.routes.omnibot_gaps.campaigns import router as campaigns_router
from api.routes.omnibot_gaps.plans import router as plans_router
from api.routes.omnibot_gaps.retention import router as retention_router
from api.routes.omnibot_gaps.voices import router as voices_router

__all__ = [
    "analytics_router",
    "calls_router",
    "campaigns_router",
    "plans_router",
    "retention_router",
    "voices_router",
]

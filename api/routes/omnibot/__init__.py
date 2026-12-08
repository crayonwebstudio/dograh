"""OmniBot adapter routes, mounted under /api/v1 by the coordinator.

The coordinator wires this router into api/routes/main.py and api/app.py
(this worker does not edit those files) and calls
register_omnibot_exception_handlers(app) so adapter errors are returned
in the contract envelope {error_code, message, details} instead of
FastAPI's default {"detail": ...} shape. Each module below owns one
contract section and only the ADAPT endpoints from the mapping doc.
"""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from api.routes.omnibot import (
    analytics,
    api_settings,
    calls,
    campaigns,
    credits,
    flows,
    health,
    knowledge_base,
    use_cases,
    voices,
)
from api.services.omnibot.errors import OmnibotError, error_body

router = APIRouter(tags=["omnibot"])
router.include_router(calls.router)
router.include_router(use_cases.router)
router.include_router(voices.router)
router.include_router(campaigns.router)
router.include_router(api_settings.router)
router.include_router(health.router)
router.include_router(flows.router)
router.include_router(knowledge_base.router)
router.include_router(analytics.router)
router.include_router(credits.router)


async def omnibot_error_handler(request, exc: OmnibotError):
    return JSONResponse(status_code=exc.status_code, content=error_body(exc))


def register_omnibot_exception_handlers(app) -> None:
    """Register the contract error envelope on the FastAPI app."""
    app.add_exception_handler(OmnibotError, omnibot_error_handler)


__all__ = ["router", "register_omnibot_exception_handlers"]

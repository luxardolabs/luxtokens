"""Liveness and readiness probes (the container healthcheck and `make smoke` call /health/live).
They are not a versioned JSON API, so they live here, outside app/api/ (`--playbook api-contract`)."""

import asyncio
import logging

from fastapi import APIRouter, HTTPException

from app.db.database import async_session_maker
from app.db.db_wait import database_ready
from app.schemas.health_schema import HealthStatus
from app.services.views.health_view_service import HealthViewService

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/live", name="health.live", response_model=HealthStatus)
async def liveness() -> HealthStatus:
    """The process is up and serving."""
    return HealthViewService.status()


@router.get("/ready", name="health.ready", response_model=HealthStatus)
async def readiness() -> HealthStatus:
    """The app can serve now: its database answers (the emitted db-wait's bounded ping), and the
    page can serve live figures (shared by every probe for 5 s). Both are asked at once, each
    within 1.5 s, so the answer comes inside the healthcheck's 2 s."""
    live = asyncio.create_task(HealthViewService.ready())
    ready = await database_ready(async_session_maker)
    if not ready.ok:
        live.cancel()
        logger.warning("readiness: %s", ready.reason)
        raise HTTPException(status_code=503, detail=ready.detail)
    status = await live
    if status is None:
        raise HTTPException(status_code=503, detail="Live figures unavailable")
    return status

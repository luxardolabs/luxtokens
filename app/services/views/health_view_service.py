"""Assembles the health probes' answer: this build's identity, and whether the page can serve."""

from app.core.config import settings
from app.schemas.health_schema import HealthStatus
from app.services.core.usage_core_service import usage_core_service


class HealthViewService:
    """Shapes the liveness and readiness answers for the probe routes."""

    @staticmethod
    def status() -> HealthStatus:
        """This build's identity: the process is up and serving."""
        return HealthStatus(
            status="ok", version=settings.build_version, commit=settings.build_commit
        )

    @staticmethod
    async def ready() -> HealthStatus | None:
        """This build's identity when the page can serve live figures now, else None (the
        board's readiness, shared by every probe for 5 s)."""
        if not await usage_core_service.reachable():
            return None
        return HealthViewService.status()

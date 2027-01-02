"""luxtokens: one small page of live Claude Code usage and spend."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.v1.routers import device_router, otlp_router, usage_router
from app.cli import bootstrap_on_startup
from app.clients.influx_client import influx
from app.core.app_logging import scrub
from app.core.body_limit import SmallBodyLimitMiddleware
from app.core.config import settings
from app.core.logging_config import configure_logging
from app.core.rate_limit import RetryAfterOnRefusalMiddleware, limiter
from app.core.route_urls import bind_route_urls, route_path
from app.core.same_origin import SameOriginMiddleware
from app.core.security_headers import SecurityHeadersMiddleware, write_headers
from app.core.trusted_host import AllowedHostsMiddleware
from app.db.database import async_session_maker, dispose_engine, get_db_context
from app.db.db_wait import wait_for_database
from app.schemas.envelope_schema import ERROR_RESPONSES
from app.services.core.admin_bootstrap_core_service import AdminBootstrapCoreService
from app.services.core.database_core_service import DatabaseCoreService
from app.services.core.first_day_core_service import first_day_core_service
from app.services.core.host_pins_core_service import HostPinsCoreService
from app.services.core.insights_core_service import InsightsCoreService
from app.services.core.usage_core_service import usage_core_service
from app.utils.exception_handlers import install_error_handlers
from app.web.routers import (
    admin_bootstrap_router,
    admin_router,
    breakdowns_router,
    dashboard_router,
    docs_router,
    health_router,
    insights_router,
    releases_router,
    servers_router,
    session_router,
    trends_router,
)
from app.web.session_gate import SessionGateMiddleware, signed_in
from app.web.templates import templates

# The line that carries the one-time setup token is a WARNING: written at any LOG_LEVEL.
LOG_LEVELS = {AdminBootstrapCoreService.__module__: "WARNING"}

configure_logging(
    service="luxtokens",
    version=settings.build_version,
    environment=settings.environment,
    levels=LOG_LEVELS,
    redact=scrub,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # The database answers before anything else starts (the emitted db-wait, bounded).
    await wait_for_database(async_session_maker)
    # The admin account: seeded from INITIAL_ADMIN_* only while the users table is empty, otherwise
    # /setup opens with a one-time token in the log (FLEET-ADMIN-BOOTSTRAP-STANDARD). Once a user
    # exists the database is authoritative; recovery is
    # `python -m app.cli reset-password <username>`.
    await bootstrap_on_startup()
    async with get_db_context() as db:
        await DatabaseCoreService(db).check_rollup_zone()
        # The servers known now start pinned; one added to METRIC_HOSTS later does not.
        await HostPinsCoreService(db).keep_known()
    # blocking-io: InfluxReader.open builds a client; no filesystem I/O (added 2026-11-20)
    await influx.open()
    usage_core_service.open()
    # Every part of the page read behind the viewers while it is viewed: clicks render from memory.
    usage_core_service.start_keeping_warm()
    # Where the history's ranges begin.
    first_day_core_service.start()
    try:
        yield
    finally:
        # The shared cache read first: it must not query, or reopen, a closed client.
        await usage_core_service.close()
        await InsightsCoreService.stop_reads()
        await HostPinsCoreService.stop_reads()
        await first_day_core_service.close()
        await influx.close()
        await dispose_engine()


app = FastAPI(
    title="luxtokens",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    responses=ERROR_RESPONSES,
)
# The session gate (app/web/session_gate.py) shuts every path but its public lists; each signed-in
# page's router is also included with `Depends(signed_in)`, which refuses a request the gate did
# not sign in. The health probes and the JSON API are public and token-authenticated, so their
# routers are not under it: a dependency resolved before a token check would let its guesses go
# uncounted (FLEET-RATE-LIMIT-STANDARD §3, "Order").
# The error handler renders a page's 500 (pages/errors/500.html) from the app's templates.
app.state.templates = templates
# slowapi finds the limiter here; the emitted handler answers its 429.
app.state.limiter = limiter
# The navigation registry asks it whether to offer the developer pages' links.
app.state.settings = settings
install_error_handlers(app, headers=write_headers)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(health_router.router, prefix="/health")
# Sign-in, logout and the password change (the emitted session layer), and the first-admin setup.
app.include_router(session_router.router)
app.include_router(admin_bootstrap_router.router)
app.include_router(dashboard_router.router, dependencies=[Depends(signed_in)])
# Every server, and the pins that choose which ones Today draws.
app.include_router(servers_router.router, dependencies=[Depends(signed_in)])
app.include_router(trends_router.router, dependencies=[Depends(signed_in)])
app.include_router(breakdowns_router.router, dependencies=[Depends(signed_in)])
app.include_router(insights_router.router, dependencies=[Depends(signed_in)])
# The release notes and change logs the app ships (app/release_notes/, app/change_logs/).
app.include_router(releases_router.router, dependencies=[Depends(signed_in)])
# The guides in docs/ (ADMIN.md, API.md, HOSTING.md).
app.include_router(docs_router.router, dependencies=[Depends(signed_in)])
# The admin's device pages.
app.include_router(admin_router.router, dependencies=[Depends(signed_in)])
# The JSON API, versioned (docs/API.md): the OTLP intake Claude Code exports to, and the device
# API the desk display runs against.
app.include_router(otlp_router.router, prefix="/api/v1")
app.include_router(device_router.router, prefix="/api/v1")
app.include_router(usage_router.router, prefix="/api/v1")
# Bound after the last include_router: the Host gate's health path comes from its route name.
bind_route_urls(app)

# The body cap of what takes no sign-in is innermost, so its 413 carries the security headers too.
app.add_middleware(
    SmallBodyLimitMiddleware,
    forms=(route_path("auth.login_page"), route_path("admin.setup")),
)
app.add_middleware(RetryAfterOnRefusalMiddleware)
# Added before the Host gate, so it sits inside it (the last added is the outermost). An unhandled
# error's 500 is answered by the emitted handler outside every middleware, with its error headers.
app.add_middleware(SecurityHeadersMiddleware)
# The session gate: the last middleware but the two guards, so every other one runs inside it.
app.add_middleware(SessionGateMiddleware)
# Refuse a cross-site POST (login CSRF, FLEET-AUTH-SESSION-STANDARD §5), outside the session gate.
app.add_middleware(SameOriginMiddleware, allowed_hosts=settings.allowed_hosts)
app.add_middleware(
    AllowedHostsMiddleware,
    allowed_hosts=settings.allowed_hosts,
    # The container's own probes come from inside it, on 127.0.0.1: both health routes answer them.
    health_paths=(route_path("health.live"), route_path("health.ready")),
)

# The deployed start: one process on the container's port, behind the edge proxy.
HOST = "0.0.0.0"
PORT = 8000
GRACEFUL_SHUTDOWN_S = 10


def main() -> None:
    """The image's start (`python -m app.main`): the fleet's logging first, then uvicorn, one
    process, on the app object with `log_config=None`, so uvicorn's own lines log through the
    module too. The trusted proxy comes from FORWARDED_ALLOW_IPS, which uvicorn reads when none
    is given."""
    configure_logging(
        service="luxtokens",
        version=settings.build_version,
        environment=settings.environment,
        levels=LOG_LEVELS,
        redact=scrub,
    )
    uvicorn.run(
        app,
        host=HOST,
        port=PORT,
        proxy_headers=True,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
        log_config=None,
    )


if __name__ == "__main__":
    main()

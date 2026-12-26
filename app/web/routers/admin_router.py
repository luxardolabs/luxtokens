"""The admin's pages, behind the sign-in (the session gate, and `Depends(signed_in)` on this
router in app/main.py)."""

import re
import uuid
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BeforeValidator

from app.core.rate_limit import CLAIM_RATE_LIMIT, limiter
from app.models.enum_model import HardwareModel
from app.schemas.admin_schema import ClaimDone, DeviceDone
from app.services.views.database_view_service import DatabaseViewService
from app.services.views.layout_view_service import dev_pages_shown
from app.web.deps import AdminView, DbSession, PlaylistView
from app.web.templates import templates

router = APIRouter(prefix="/admin")

CLAIM_PAGE = "pages/admin/claim.html"
DEVICE_PAGE = "pages/admin/device.html"
DEVICE_EDIT_PAGE = "pages/admin/device_edit.html"
PLAYLISTS_PAGE = "pages/admin/playlists.html"
PLAYLIST_PAGE = "pages/admin/playlist.html"
# A build string as the firmware folder names it (firmware_core_service.VERSION_PATTERN).
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,49}")


def _named_id(value: str) -> uuid.UUID:
    """The id an address names; one that is no id names nothing: not found, as an unknown one."""
    try:
        return uuid.UUID(value)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from None


def _named_model(value: str) -> HardwareModel:
    """The model an install file's address names; an unknown one is not found."""
    try:
        return HardwareModel(value)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from None


def _named_version(value: str) -> str:
    """The build an install file's address names; what no build is called is not found."""
    if _VERSION.fullmatch(value) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return value


# A display's or a playlist's id in a page's address, and a build in an install file's.
PageId = Annotated[uuid.UUID, BeforeValidator(_named_id)]
Model = Annotated[HardwareModel, BeforeValidator(_named_model)]
Version = Annotated[str, BeforeValidator(_named_version)]


# route-smoke: covered — the suite requests the full path (/admin/).
@router.get("/", name="admin.index", response_class=HTMLResponse)
async def index(request: Request, service: AdminView) -> HTMLResponse:
    """Admin's landing: the one display's page when there is one, else the display list."""
    one_display, context = await service.landing_context(request)
    if one_display:
        return templates.TemplateResponse(request, DEVICE_PAGE, context)
    return templates.TemplateResponse(request, "pages/admin/index.html", context)


# route-smoke: covered — the suite requests the full path (/admin/firmware).
@router.get("/firmware", name="admin.firmware", response_class=HTMLResponse)
async def firmware_page(request: Request, service: AdminView) -> HTMLResponse:
    """The firmware the server offers, and where each display stands against it."""
    context = await service.firmware_context(request)
    return templates.TemplateResponse(request, "pages/admin/firmware.html", context)


# route-smoke: covered — the suite requests the full path (/admin/database).
@router.get("/database", name="admin.database", response_class=HTMLResponse)
async def database_page(request: Request, db: DbSession) -> HTMLResponse:
    """The store's health: its size and connections, each table's size, rows and compression,
    the TimescaleDB jobs, and the rows each recent day added."""
    context = await DatabaseViewService.page_context(request, db)
    return templates.TemplateResponse(request, "pages/admin/database.html", context)


# route-smoke: covered — the suite requests the full path (/admin/components).
@router.get("/components", name="admin.components", response_class=HTMLResponse)
async def components_page(request: Request) -> HTMLResponse:
    """The component catalogue: every macro of the app, drawn live in the reader's theme. A
    developer's page: not found on production."""
    if not dev_pages_shown():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return templates.TemplateResponse(request, "pages/admin/components.html", {})


# route-smoke: covered — the suite requests the full path (/admin/devices/claim).
@router.get("/devices/claim", name="admin.devices.claim", response_class=HTMLResponse)
async def claim_page(
    request: Request, service: AdminView, code: str | None = None
) -> HTMLResponse:
    """Step 1: the code. A display's QR code opens this with ``?code=``."""
    context = service.claim_context(request, code)
    return templates.TemplateResponse(request, CLAIM_PAGE, context)


# route-smoke: covered — the suite requests the full path (/admin/devices/claim/verify).
@router.get(
    "/devices/claim/verify",
    name="admin.devices.claim_verify_page",
    response_class=RedirectResponse,
    status_code=303,
)
async def claim_verify_page(request: Request) -> RedirectResponse:
    """The check form's address opened as a page (where signing in leads back to, when the session
    ended before the form was sent): the claim page, with no code. Above the page with the code in
    its path, which would read "verify" as one."""
    return RedirectResponse(
        url=str(request.app.url_path_for("admin.devices.claim")), status_code=303
    )


# route-smoke: covered — the suite requests the full path (/admin/devices/claim/ABC123).
@router.get(
    "/devices/claim/{code}",
    name="admin.devices.claim_code",
    response_class=HTMLResponse,
)
async def claim_code_page(
    request: Request,
    service: AdminView,
    code: str,
) -> HTMLResponse:
    """Step 1 with the code in the path: what a display's QR code opens. A signed-out phone is
    sent to sign in with the page's path and no query (the session gate carries no query), so the
    code survives signing in only in the path."""
    context = service.claim_context(request, code)
    return templates.TemplateResponse(request, CLAIM_PAGE, context)


# route-smoke: covered — the suite posts to the full path (/admin/devices/claim/verify).
@router.post(
    "/devices/claim/verify",
    name="admin.devices.claim_verify",
    response_class=HTMLResponse,
)
@limiter.shared_limit(CLAIM_RATE_LIMIT, scope="admin-device-claim")
async def claim_verify(
    request: Request,
    service: AdminView,
    claim_code: Annotated[str, Form()] = "",
    prefilled: Annotated[str, Form(max_length=8)] = "",
    code_confirmed: Annotated[str, Form(max_length=8)] = "",
) -> HTMLResponse:
    """Step 2: the display holding the code, and its name, to confirm. Each check of a code
    counts against one limit shared with the claim."""
    page = await service.verify(
        request, claim_code, bool(prefilled), bool(code_confirmed)
    )
    return templates.TemplateResponse(
        request, CLAIM_PAGE, page.context, status_code=page.status_code
    )


# route-smoke: covered — the suite posts to the full path (/admin/devices/claim).
@router.post("/devices/claim", name="admin.devices.claim", response_model=None)
@limiter.shared_limit(CLAIM_RATE_LIMIT, scope="admin-device-claim")
async def claim(
    request: Request,
    service: AdminView,
    claim_code: Annotated[str, Form()] = "",
    name: Annotated[str, Form()] = "",
    prefilled: Annotated[str, Form(max_length=8)] = "",
) -> HTMLResponse | RedirectResponse:
    """Claim the display, then back to the device list naming it."""
    outcome = await service.claim(request, claim_code, name, bool(prefilled))
    if isinstance(outcome, ClaimDone):
        return RedirectResponse(url=outcome.location, status_code=303)
    return templates.TemplateResponse(
        request, CLAIM_PAGE, outcome.context, status_code=outcome.status_code
    )


# route-smoke: covered — the suite requests the full path (/admin/install).
@router.get("/install", name="admin.install", response_class=HTMLResponse)
async def install_page(request: Request, service: AdminView) -> HTMLResponse:
    """The browser installer: flash a display over USB with this server written into it."""
    context = service.install_context(request)
    return templates.TemplateResponse(request, "pages/admin/install.html", context)


# route-smoke: covered — the suite requests the full path (/admin/install/d1001/<version>/manifest.json).
@router.get(
    "/install/{model}/{version}/manifest.json",
    name="admin.install.manifest",
    response_class=Response,
)
async def install_manifest(
    request: Request, service: AdminView, model: Model, version: Version
) -> Response:
    """The ESP Web Tools manifest, a file in that tool's format beside the two it names: the
    factory image at 0x0 and this server's config block at 0xC20000."""
    manifest = service.install_manifest(request, model, version)
    return Response(content=manifest, media_type="application/json")


# route-smoke: covered — the suite requests the full path (/admin/install/d1001/<version>/firmware.factory.bin).
@router.get(
    "/install/{model}/{version}/firmware.factory.bin",
    name="admin.install.factory",
    response_class=Response,
)
async def install_factory(
    service: AdminView, model: Model, version: Version
) -> Response:
    """The factory image the installer's manifest names."""
    image = service.install_factory(model, version)
    return Response(content=image, media_type="application/octet-stream")


# route-smoke: covered — the suite requests the full path (/admin/install/lxcfg.bin).
@router.get("/install/lxcfg.bin", name="admin.install.block", response_class=Response)
async def install_block(request: Request, service: AdminView) -> Response:
    """The config block naming the address the browser called."""
    block = service.install_block(request)
    return Response(content=block, media_type="application/octet-stream")


# route-smoke: covered — the suite requests the full path (/admin/devices/<id>).
@router.get(
    "/devices/{device_id}", name="admin.devices.detail", response_class=HTMLResponse
)
async def device_page(
    request: Request, service: AdminView, device_id: PageId
) -> HTMLResponse:
    """A display's settings, its latest readings and its last hour's reports."""
    context = await service.device_context(request, device_id)
    return templates.TemplateResponse(request, DEVICE_PAGE, context)


# route-smoke: covered — the suite requests the full path (/admin/devices/<id>/edit).
@router.get(
    "/devices/{device_id}/edit",
    name="admin.devices.edit",
    response_class=HTMLResponse,
)
async def device_edit_page(
    request: Request, service: AdminView, device_id: PageId
) -> HTMLResponse:
    """A display's settings: its name, playlist, clock, brightness, theme and updates."""
    context = await service.device_edit_context(request, device_id)
    return templates.TemplateResponse(request, DEVICE_EDIT_PAGE, context)


# route-smoke: covered — the suite posts to the full path (/admin/devices/<id>).
@router.post("/devices/{device_id}", name="admin.devices.update", response_model=None)
async def device_save(
    request: Request, service: AdminView, device_id: PageId
) -> HTMLResponse | RedirectResponse:
    """Store the settings form; the display reads it at its next config call."""
    form = await request.form(max_files=0, max_fields=100)
    outcome = await service.save_settings(request, device_id, form)
    if isinstance(outcome, DeviceDone):
        return RedirectResponse(url=outcome.location, status_code=303)
    return templates.TemplateResponse(
        request, DEVICE_EDIT_PAGE, outcome.context, status_code=outcome.status_code
    )


# route-smoke: covered — the suite posts to the full path (/admin/devices/<id>/enable).
@router.post(
    "/devices/{device_id}/enable", name="admin.devices.enable", response_model=None
)
async def device_enable(
    request: Request, service: AdminView, device_id: PageId
) -> HTMLResponse | RedirectResponse:
    """Turn a claimed display on."""
    outcome = await service.set_enabled(request, device_id, True)
    if isinstance(outcome, DeviceDone):
        return RedirectResponse(url=outcome.location, status_code=303)
    return templates.TemplateResponse(
        request, DEVICE_PAGE, outcome.context, status_code=outcome.status_code
    )


# route-smoke: covered — the suite posts to the full path (/admin/devices/<id>/disable).
@router.post(
    "/devices/{device_id}/disable", name="admin.devices.disable", response_model=None
)
async def device_disable(
    request: Request, service: AdminView, device_id: PageId
) -> HTMLResponse | RedirectResponse:
    """Turn a claimed display off: it shows its message and reads nothing."""
    outcome = await service.set_enabled(request, device_id, False)
    if isinstance(outcome, DeviceDone):
        return RedirectResponse(url=outcome.location, status_code=303)
    return templates.TemplateResponse(
        request, DEVICE_PAGE, outcome.context, status_code=outcome.status_code
    )


# route-smoke: covered — the suite posts to the full path (/admin/devices/<id>/key).
@router.post(
    "/devices/{device_id}/key", name="admin.devices.new_key", response_model=None
)
async def device_new_key(
    request: Request,
    service: AdminView,
    device_id: PageId,
    confirmed: Annotated[str, Form(max_length=8)] = "",
) -> HTMLResponse | RedirectResponse:
    """Replace the display's key: it registers again and is claimed again."""
    outcome = await service.replace_key(request, device_id, bool(confirmed))
    if isinstance(outcome, DeviceDone):
        return RedirectResponse(url=outcome.location, status_code=303)
    return templates.TemplateResponse(
        request, DEVICE_PAGE, outcome.context, status_code=outcome.status_code
    )


# route-smoke: covered — the suite posts to the full path (/admin/devices/<id>/delete).
@router.post(
    "/devices/{device_id}/delete", name="admin.devices.delete", response_model=None
)
async def device_delete(
    request: Request,
    service: AdminView,
    device_id: PageId,
    confirmed: Annotated[str, Form(max_length=8)] = "",
) -> HTMLResponse | RedirectResponse:
    """Delete the display and its reports, then back to the device list."""
    outcome = await service.delete(request, device_id, bool(confirmed))
    if isinstance(outcome, DeviceDone):
        return RedirectResponse(url=outcome.location, status_code=303)
    return templates.TemplateResponse(
        request, DEVICE_PAGE, outcome.context, status_code=outcome.status_code
    )


# route-smoke: covered — the suite requests the full path (/admin/playlists).
@router.get("/playlists", name="admin.playlists", response_class=HTMLResponse)
async def playlists_page(request: Request, service: PlaylistView) -> HTMLResponse:
    """Every playlist, the screens it holds and the displays showing it."""
    context = await service.list_context(request)
    return templates.TemplateResponse(request, PLAYLISTS_PAGE, context)


# route-smoke: covered — the suite requests the full path (/admin/playlists/new).
@router.get("/playlists/new", name="admin.playlists.new", response_class=HTMLResponse)
async def playlist_new_page(request: Request, service: PlaylistView) -> HTMLResponse:
    """A new playlist, starting from the standard screens."""
    return templates.TemplateResponse(
        request, PLAYLIST_PAGE, service.new_context(request)
    )


# route-smoke: covered — the suite posts to the full path (/admin/playlists).
@router.post("/playlists", name="admin.playlists.create", response_model=None)
async def playlist_create(
    request: Request, service: PlaylistView
) -> HTMLResponse | RedirectResponse:
    """Create a playlist, then its page."""
    form = await request.form(max_files=0, max_fields=100)
    outcome = await service.create(request, form)
    if isinstance(outcome, DeviceDone):
        return RedirectResponse(url=outcome.location, status_code=303)
    return templates.TemplateResponse(
        request, PLAYLIST_PAGE, outcome.context, status_code=outcome.status_code
    )


# route-smoke: covered — the suite requests the full path (/admin/playlists/<id>).
@router.get(
    "/playlists/{playlist_id}", name="admin.playlists.edit", response_class=HTMLResponse
)
async def playlist_page(
    request: Request, service: PlaylistView, playlist_id: PageId
) -> HTMLResponse:
    """A playlist: its name, default show time and its screens in order."""
    context = await service.edit_context(request, playlist_id)
    return templates.TemplateResponse(request, PLAYLIST_PAGE, context)


# route-smoke: covered — the suite posts to the full path (/admin/playlists/<id>).
@router.post(
    "/playlists/{playlist_id}", name="admin.playlists.update", response_model=None
)
async def playlist_save(
    request: Request, service: PlaylistView, playlist_id: PageId
) -> HTMLResponse | RedirectResponse:
    """Store a playlist; every display showing it reads it at its next config call."""
    form = await request.form(max_files=0, max_fields=100)
    outcome = await service.update(request, playlist_id, form)
    if isinstance(outcome, DeviceDone):
        return RedirectResponse(url=outcome.location, status_code=303)
    return templates.TemplateResponse(
        request, PLAYLIST_PAGE, outcome.context, status_code=outcome.status_code
    )


# route-smoke: covered — the suite posts to the full path (/admin/playlists/<id>/delete).
@router.post(
    "/playlists/{playlist_id}/delete",
    name="admin.playlists.delete",
    response_model=None,
)
async def playlist_delete(
    request: Request,
    service: PlaylistView,
    playlist_id: PageId,
    confirmed: Annotated[str, Form(max_length=8)] = "",
) -> HTMLResponse | RedirectResponse:
    """Delete a playlist no display shows, then back to the list."""
    outcome = await service.delete(request, playlist_id, bool(confirmed))
    if isinstance(outcome, DeviceDone):
        return RedirectResponse(url=outcome.location, status_code=303)
    return templates.TemplateResponse(
        request, PLAYLIST_PAGE, outcome.context, status_code=outcome.status_code
    )

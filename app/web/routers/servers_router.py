"""The Servers page, and the pins that choose which servers Today and the displays show."""

from typing import Annotated

from fastapi import APIRouter, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.services.views.servers_view_service import ServersViewService
from app.web.deps import SERVER_NAME_MAX, ServersPageChoice, ServersPageView
from app.web.templates import templates

router = APIRouter()


@router.get("/servers", name="web.servers", response_class=HTMLResponse)
async def servers_page(request: Request, choice: ServersPageChoice) -> HTMLResponse:
    view = await ServersViewService.page(request, choice)
    return templates.TemplateResponse(request, "pages/servers.html", {"view": view})


@router.post("/servers/pin", name="web.servers.pin", response_class=RedirectResponse)
async def servers_pin(
    request: Request,
    service: ServersPageView,
    choice: ServersPageChoice,
    host: Annotated[str, Form(max_length=SERVER_NAME_MAX)],
    pinned: Annotated[bool, Form()],
) -> RedirectResponse:
    """Pin a server to Today, or unpin it, then back to the page as it was."""
    location = await service.pin(request, choice, host, pinned)
    return RedirectResponse(url=location, status_code=status.HTTP_303_SEE_OTHER)

# luxarch:session-layer-router asset v4 - DO NOT edit this marker line; it is how repo.emitted_assets_current knows your copy is current. Re-emit with `luxarch --emit session-layer-router`.
"""Login, logout and the password change. `luxarch --emit session-layer-router`.

Drop this in at `app/web/routers/session_router.py` and include `router` in the app. HTTP only:
every decision is in the view service (`luxarch --emit session-layer-view`); the cookie is written
and cleared only through the gate's helpers (`luxarch --emit session-layer-gate`). The standard is
`luxarch --doc FLEET-AUTH-SESSION-STANDARD`.

- `GET /login` (`auth.login_page`): the form, or `/setup` while there are no users.
- `POST /login` (`auth.login_page`): sign in, set the session cookie, go to `next_path` or home (a
  seeded or reset account to the change form). One message for every failure (§7). Rate-limited
  per address by the app's limiter and per network (`login_network_key`: an IPv6 /48, an IPv4
  /24), so one sender holding a network does not get a budget per address; the owner's own browser
  (`know_browser`) has a budget apart from its neighbours'. The per-address
  limit is the decorator, checked first: an address over its own budget fills none of its network's
  and costs no read of the login it names.
- `POST /logout` (`auth.logout`): end every session of the user on the server, clear the cookie,
  go to the login page (§2.1). Never a GET: a link must not sign anyone out.
- `GET /account/password`, `POST /account/password` (`account.password`): the user's own change;
  every other session ends and this one is issued again (§2.5). Rate-limited.

The login page is public (the gate's `PUBLIC_ROUTE_NAMES`); logout and the change form need a
session, which the gate has checked before a handler runs. Every POST here sits behind the
cross-site guard (`luxarch --emit same-origin`, §5). On Python 3.14+ the slowapi decorator needs
`--doc FLEET-RATE-LIMIT-STANDARD` §4's carve-out.

`LOGIN_TEMPLATE` and `PASSWORD_TEMPLATE` are your pages: extend your layout and include
`partials/session_login_form.html` / `partials/session_password_form.html`
(`luxarch --emit session-layer-login-form`, `-password-form`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

# isort: split
# The session layer's own view and gate, at the set's paths: fixed text.
from app.services.views.session_view_service import (
    PasswordForm,
    SessionViewService,
    login_network_key,
    network_turn,
    within_limit,
)
from app.web.session_gate import (
    SignedIn,
    clear_session_cookie,
    session_cookie,
    signed_in,
)

# isort: split
# --- EDIT THIS: your limiter, request session and template environment (fleet homes shown).
from app.core.rate_limit import limiter
from app.db.database import get_db
from app.web.templates import templates

if TYPE_CHECKING:
    from slowapi import Limiter

# --- EDIT THIS: the pages that include the two form partials.
LOGIN_TEMPLATE = "pages/login.html"
PASSWORD_TEMPLATE = "pages/account_password.html"

# Your limiter under slowapi's own type, so the decorators below are typed for strict mypy.
session_limiter: Limiter = limiter

router = APIRouter(tags=["session"])

Db = Annotated[AsyncSession, Depends(get_db, scope="function")]
User = Annotated[SignedIn, Depends(signed_in)]
_SEE_OTHER = status.HTTP_303_SEE_OTHER

# The network's limit on the sign-in, counted by its handler once the address is within its own.
# Fleet choice: thirty people behind one network; no source gives a figure.
network_limited = session_limiter.limit("30/minute", key_func=login_network_key)(
    network_turn
)


@router.get(
    "/login",
    name="auth.login_page",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def login_page(request: Request, db: Db, next_path: str = "") -> Response:
    page = await SessionViewService().login_page(request, db, next_path)
    if page.redirect:
        return RedirectResponse(page.redirect, status_code=_SEE_OTHER)
    form: Response = templates.TemplateResponse(request, LOGIN_TEMPLATE, page.context)
    return form


@router.post(
    "/login",
    name="auth.login_page",
    response_class=HTMLResponse,
    include_in_schema=False,
)
# Fleet choice: ten people behind one address; no source gives a figure.
@session_limiter.limit("10/minute")
async def login_submit(
    request: Request,
    login: Annotated[str, Form()],
    password: Annotated[str, Form()],
    db: Db,
    next_path: Annotated[str, Form()] = "",
) -> Response:
    view = SessionViewService()
    counted = await view.know_browser(request, db, login.strip())
    await within_limit(network_limited, request, counted)
    page = await view.submit_login(request, db, login.strip(), password, next_path)
    if not page.token:
        again: Response = templates.TemplateResponse(
            request, LOGIN_TEMPLATE, page.context, status_code=page.status_code
        )
        return again
    signed: Response = RedirectResponse(page.redirect, status_code=_SEE_OTHER)
    session_cookie(signed, page.token)
    SessionViewService.set_device_cookie(signed, page)
    return signed


@router.post("/logout", name="auth.logout", include_in_schema=False)
async def logout(request: Request, user: User, db: Db) -> Response:
    page = await SessionViewService().logout(request, db, user.subject)
    response: Response = RedirectResponse(page.redirect, status_code=_SEE_OTHER)
    clear_session_cookie(response)
    return response


@router.get(
    "/account/password",
    name="account.password",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def password_page(request: Request, user: User) -> Response:
    page = SessionViewService().password_page(request, user.login)
    form: Response = templates.TemplateResponse(
        request, PASSWORD_TEMPLATE, page.context
    )
    return form


@router.post(
    "/account/password",
    name="account.password",
    response_class=HTMLResponse,
    include_in_schema=False,
)
# Fleet choice: one person changing one password; no source gives a figure.
@session_limiter.limit("5/minute")
async def change_password(
    request: Request,
    user: User,
    current_password: Annotated[str, Form()],
    new_password: Annotated[str, Form()],
    new_password_confirm: Annotated[str, Form()],
    db: Db,
) -> Response:
    page = await SessionViewService().submit_password(
        request,
        db,
        user.subject,
        user.login,
        PasswordForm(current_password, new_password, new_password_confirm),
    )
    if not page.token:
        again: Response = templates.TemplateResponse(
            request, PASSWORD_TEMPLATE, page.context, status_code=page.status_code
        )
        return again
    changed: Response = RedirectResponse(page.redirect, status_code=_SEE_OTHER)
    session_cookie(changed, page.token)
    SessionViewService.set_device_cookie(changed, page)
    return changed

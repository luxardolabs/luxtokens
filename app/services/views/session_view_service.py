# luxarch:session-layer-view asset v6 - DO NOT edit this marker line; it is how repo.emitted_assets_current knows your copy is current. Re-emit with `luxarch --emit session-layer-view`.
"""The web seam of the session layer. `luxarch --emit session-layer-view`.

Drop this in at `app/services/views/session_view_service.py`. It turns the login and password forms
into calls on the session core (`luxarch --emit session-layer`), the core's refusals into what the
page shows, and a request's cookie into the gate's verdict. The standard is
`luxarch --doc FLEET-AUTH-SESSION-STANDARD`.

What a failed sign-in shows is one message, whatever the cause (§7): an unknown login, a wrong
password, an account that may not sign in, a refused throttle. A password change answers a locked
current-password check with the lockout's own message (429), never as a wrong password: the owner
would otherwise reset a password that is right.

Every path it hands back is resolved from a route NAME through the request, so a mount prefix and
the app's `root_path` reach every redirect. A user-supplied `next_path` goes through the one
safe-redirect helper (`luxarch --emit safe-redirect`, §6); the gate's own `next_path` is the page's path
alone (a query can hold a token). The login page is no page to come back to: a sign-in would end on
its form again. For an htmx request that page is the one the user is on
(`HX-Current-URL`, when it is on this host), never the fragment the request fetched, which renders
bare as a document; for a form the browser sent, the page that held it (`Referer`, the same way), since
the form's own path may answer no GET. Either is come back to only where the app answers a GET. A sign-out has no page to come back to.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import unquote, urlencode, urlsplit

from fastapi import Request, Response
from slowapi.errors import RateLimitExceeded
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.routing import BaseRoute, Match
from starlette.types import Scope

# isort: split
# The session core, the admin bootstrap and the redirect helper, at their fleet homes: fixed text.
from app.core.safe_redirect import safe_redirect_target
from app.services.core.admin_bootstrap_core_service import (
    DEVICE_COOKIE_MAX_AGE_SECONDS,
    DEVICE_COOKIE_NAME,
    AdminBootstrapCoreService,
    CurrentPasswordError,
    CurrentPasswordLockedError,
    PasswordPolicyError,
)
from app.services.core.session_core_service import (
    SESSION_MAX_SECONDS,
    CurrentSession,
    SessionCoreService,
)
from app.services.views.admin_bootstrap_view_service import AdminBootstrapViewService

# --- EDIT THIS: the route NAME a sign-in goes to when it brings no `next_path`.
HOME_ROUTE = "web.dashboard"

# The names the session router registers (`luxarch --emit session-layer-router`), which the admin
# bootstrap's view resolves too.
LOGIN_ROUTE = "auth.login_page"
LOGOUT_ROUTE = "auth.logout"
CHANGE_PASSWORD_ROUTE = "account.password"

# How long a browser keeps the session cookie: as long as a session lasts, the app's own shorter
# maximum included, and no longer.
SESSION_COOKIE_MAX_AGE = SESSION_MAX_SECONDS

logger = logging.getLogger(__name__)

# What a database that is down raises, through the driver or before it.
_DOWN = (SQLAlchemyError, OSError)

SIGN_IN_FAILED = "Wrong login or password."
CURRENT_PASSWORD_WRONG = "The current password is not correct."


@dataclass(frozen=True)
class Page:
    """What the router renders: a redirect, or the page's context with a status."""

    redirect: str = ""
    status_code: int = 200
    context: dict[str, str] = field(default_factory=dict)
    token: str = ""
    device_cookie: str = ""


@dataclass(frozen=True)
class GateVerdict:
    """The gate's answer for a request that is not public."""

    signed_in: bool
    redirect: str = ""
    subject: str = ""
    login: str = ""
    refreshed: str = ""
    # the re-signed cookie's Max-Age: what the session has left of its maximum, never more
    refreshed_max_age: int = 0


class SessionViewService:
    def __init__(self) -> None:
        self.core = SessionCoreService()

    async def login_page(
        self, request: Request, db: AsyncSession, next_path: str
    ) -> Page:
        """The login form, or the setup form while there are no users to sign in as."""
        setup = await AdminBootstrapViewService().login_page_redirect(request, db)
        if setup:
            return Page(redirect=setup)
        return Page(context=self._login_context(request, "", next_path))

    async def know_browser(
        self, request: Request, db: AsyncSession, login: str
    ) -> Request:
        """The request as the network's limit counts it (`login_network_key`): with the account whose own
        browser this is (the admin bootstrap's device cookie). Asked once the address is within its own
        limit, so a refused request reads nothing. A database that fails leaves it a browser like any
        other, and the sign-in answers for it. Its state is its own: slowapi checks the limits of one
        function per request state, and the address's were this request's."""
        browser = ""
        try:
            browser = await AdminBootstrapCoreService().trusted_browser(
                db, login, request.cookies.get(DEVICE_COOKIE_NAME)
            )
        except _DOWN:
            logger.warning("sign_in_browser_unread", exc_info=True)
        return Request({**request.scope, "state": {"sign_in_browser": browser}})

    async def submit_login(
        self,
        request: Request,
        db: AsyncSession,
        login: str,
        password: str,
        next_path: str,
    ) -> Page:
        issued = await self.core.sign_in(
            db,
            login,
            password,
            client=request.client.host if request.client else "",
            device=request.cookies.get(DEVICE_COOKIE_NAME),
        )
        if issued is None:
            return Page(
                status_code=401,
                context=self._login_context(request, SIGN_IN_FAILED, next_path),
            )
        destination = await AdminBootstrapViewService().login_destination(
            request,
            db,
            issued.login,
            _back(request, next_path) or _path(request, HOME_ROUTE),
        )
        return Page(
            redirect=destination,
            token=issued.token,
            device_cookie=issued.device_cookie or "",
        )

    @staticmethod
    def set_device_cookie(response: Response, page: Page) -> None:
        """Set the admin-bootstrap device cookie a sign-in issued on `response`, with its flags: the
        browser is then a trusted client of the account at its next sign-in."""
        if page.device_cookie:
            response.set_cookie(
                DEVICE_COOKIE_NAME,
                page.device_cookie,
                max_age=DEVICE_COOKIE_MAX_AGE_SECONDS,
                path="/",
                secure=True,
                httponly=True,
                samesite="lax",
            )

    async def logout(self, request: Request, db: AsyncSession, subject: str) -> Page:
        await self.core.sign_out(db, subject)
        return Page(redirect=_path(request, LOGIN_ROUTE))

    def password_page(self, request: Request, login: str, error: str = "") -> Page:
        return Page(
            context={
                "login": login,
                "error": error,
                "action": _path(request, CHANGE_PASSWORD_ROUTE),
            }
        )

    async def submit_password(
        self,
        request: Request,
        db: AsyncSession,
        subject: str,
        login: str,
        form: PasswordForm,
    ) -> Page:
        if form.new_password != form.new_password_confirm:
            return self._password_again(
                request, login, "The new passwords do not match.", 400
            )
        try:
            issued = await self.core.change_password(
                db, subject, form.current_password, form.new_password
            )
        except CurrentPasswordLockedError as exc:
            # before its parent: refused unchecked, and its message is safe to show
            return self._password_again(request, login, str(exc), 429)
        except CurrentPasswordError:
            return self._password_again(request, login, CURRENT_PASSWORD_WRONG, 400)
        except LookupError:  # the user is gone: answered as a wrong password
            return self._password_again(request, login, CURRENT_PASSWORD_WRONG, 400)
        except PasswordPolicyError as exc:
            return self._password_again(request, login, f"Not accepted: {exc}.", 400)
        return Page(
            redirect=_path(request, HOME_ROUTE),
            token=issued.token,
            device_cookie=issued.device_cookie or "",
        )

    async def still_open(self, db: AsyncSession, token: str) -> bool:
        """Whether the session `token` holds is honoured now."""
        return await self.core.current(db, token) is not None

    async def locked(self, db: AsyncSession, token: str) -> CurrentSession | None:
        """The session `token` holds, honoured on the user's row locked in `db`'s transaction."""
        return await self.core.current_locked(db, token) if token else None

    async def gate(self, request: Request, db: AsyncSession, token: str) -> GateVerdict:
        """Whether a request for a non-public path goes on: a current session, and no forced
        change pending for any page but the change form and logout. A signed-out request is sent
        to the login page, a forced change to the change form."""
        session = await self.core.current(db, token) if token else None
        if session is None:
            return GateVerdict(signed_in=False, redirect=_login_with_next(request))
        forced = await AdminBootstrapViewService().forced_change_redirect(
            request, db, session.login, request.url.path
        )
        return GateVerdict(
            signed_in=True,
            redirect=forced,
            subject=session.subject,
            login=session.login,
            refreshed=session.refreshed,
            refreshed_max_age=session.seconds_left,
        )

    def _password_again(
        self, request: Request, login: str, error: str, status_code: int
    ) -> Page:
        page = self.password_page(request, login, error)
        return Page(status_code=status_code, context=page.context)

    @staticmethod
    def _login_context(request: Request, error: str, next_path: str) -> dict[str, str]:
        return {
            "error": error,
            "next_path": _back(request, next_path),
            "action": _path(request, LOGIN_ROUTE),
        }


@dataclass(frozen=True)
class PasswordForm:
    current_password: str
    new_password: str
    new_password_confirm: str


async def network_turn(request: Request) -> Response:
    """What the router puts the network's limit on: it does nothing, and the limit refuses for it."""
    return Response()


async def within_limit(
    limited: Callable[[Request], Awaitable[Response]],
    request: Request,
    counted: Request,
) -> None:
    """Counts `limited` on `counted`. A refusal's headers are read from `request`, which holds the
    address's count until it is given the one that refused."""
    try:
        await limited(counted)
    except RateLimitExceeded:
        request.state.view_rate_limit = counted.state.view_rate_limit
        raise


def login_network_key(request: Request) -> str:
    """The sign-in's per-network rate-limit key (FLEET-RATE-LIMIT-STANDARD §1.3), from the address
    the sign-in passes to the core as its client: an IPv6 address by its /48 (RIPE document 690: "/48
    and /56 are the recommended prefix assignment sizes for end customers"), an IPv4 address (an
    IPv4-mapped IPv6 one included) by its /24, and anything that is not an address as one shared
    `-` bucket. One sender holding a whole network then shares one budget.

    The owner's own browser (`know_browser`) has a budget of the account's there, so a neighbour's guessing
    run does not refuse them. It counts attempts at that account alone, from that network: a cookie buys
    no guess at another login, and one a password set revoked is no such browser."""
    host = request.client.host if request.client else ""
    browser = getattr(request.state, "sign_in_browser", "")
    own = f"browser:{browser}|" if browser else ""
    try:
        addr = ipaddress.ip_address(host.strip())
    except ValueError:
        return f"{own}-"
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    prefix = 48 if isinstance(addr, ipaddress.IPv6Address) else 24
    return own + str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))


def _back(request: Request, next_path: str) -> str:
    """`next_path`, when it is a page of this site to go to after a sign-in, else "": the login page
    itself, with a trailing slash or without, however it is encoded, is none."""
    back: str = safe_redirect_target(next_path, default="")
    login = _path(request, LOGIN_ROUTE)
    return "" if unquote(urlsplit(back).path).rstrip("/") == login else back


def _login_with_next(request: Request) -> str:
    """The login page, with the page's own path as `next_path` (no query: a URL can hold a token)."""
    login = _path(request, LOGIN_ROUTE)
    back = _back(request, _page_path(request))
    return f"{login}?{urlencode({'next_path': back})}" if back else login


def _page_path(request: Request) -> str:
    """The path of the page the user is on, "" when there is none on this host to come back to. For a GET
    or HEAD it is the request's own. An htmx request says it in `HX-Current-URL`, and a form the browser
    sent in `Referer`: the path either asks for is a fragment, or answers no GET. A page that only a POST
    draws (a form shown again with its errors) is none, and after a sign-out there is none."""
    method = request.scope.get("method", "GET")  # a websocket handshake names none
    if method == "POST" and request.url.path == _path(request, LOGOUT_ROUTE):
        return ""
    if "hx-request" in request.headers:
        return _on_this_host(request, request.headers.get("hx-current-url", ""))
    if method in ("GET", "HEAD"):
        return request.url.path
    return _on_this_host(request, request.headers.get("referer", ""))


def _on_this_host(request: Request, url: str) -> str:
    """The path of `url` when it is a page of this host that answers a GET, else ""."""
    try:
        page = urlsplit(url)
        host = page.netloc
    except ValueError:  # an unbalanced IPv6 bracket
        return ""
    if page.scheme not in ("http", "https") or host != request.url.netloc:
        return ""
    return page.path if _answers_get(request, page.path) else ""


def _answers_get(request: Request, path: str) -> bool:
    """Whether the app answers a GET of `path`, a path as the browser addresses it: asked of the router
    the redirects' paths are resolved through, so a mount's prefix and the app's `root_path` are in both."""
    scope = {
        **request.scope,
        "method": "GET",
        "path": unquote(path),
        "root_path": request.scope.get(
            "app_root_path", request.scope.get("root_path", "")
        ),
    }
    return _routed(request.scope["router"].routes, scope)


def _routed(routes: Iterable[BaseRoute], scope: Scope) -> bool:
    """Whether the first of `routes` to take the request whole, inside a mount too, is there. A mount with
    no route table (the static files) answers for itself."""
    for route in routes:
        found, inner = route.matches(scope)
        if found is Match.FULL:
            below = getattr(route, "routes", None)
            return not below or _routed(below, {**scope, **inner})
    return False


def _path(request: Request, name: str) -> str:
    """The route's path as the browser addresses it (mount prefix and `root_path` included)."""
    return request.url_for(name).path

# luxarch:session-layer-gate asset v5 - DO NOT edit this marker line; it is how repo.emitted_assets_current knows your copy is current. Re-emit with `luxarch --emit session-layer-gate`.
"""The auth gate: every request needs a current session unless its path is listed public.

`luxarch --emit session-layer-gate`. Drop this in at `app/web/session_gate.py` and install it on the
app the entry point serves, the one that includes `session_router.router`, unconditionally, as the
LAST middleware added but for the cross-site and host guards (the last middleware added runs first,
so the guards refuse a cross-site request or a foreign Host before the gate reads it, and every
other middleware runs inside the gate):

    from app.web.session_gate import SessionGateMiddleware

    app.add_middleware(SessionGateMiddleware)
    app.add_middleware(SameOriginMiddleware, allowed_hosts=settings.ALLOWED_HOSTS)
    app.add_middleware(AllowedHostsMiddleware, allowed_hosts=settings.ALLOWED_HOSTS)

On an app where any other middleware runs before it, the gate stops the app at startup and answers
500 to every request it sees (`placement_problem`).

Declare in pyproject.toml `starlette` and `sqlalchemy` beside `fastapi`: it imports each itself.

It is one file of the session layer (`luxarch --emit session-layer` has the table of the set); the
standard is `luxarch --doc FLEET-AUTH-SESSION-STANDARD` §2.

**Shut by default.** It runs on every http request and websocket handshake, on every route, mount
and path that matches nothing (a page added tomorrow is closed until it is listed). Open is only:

- `PUBLIC_ROUTE_NAMES`: a route's path, resolved from its NAME through the app, matched EXACTLY,
  for every method served there (a public `/` is the landing page and nothing below it). A name the
  app does not serve, or one whose path takes parameters, opens nothing;
- `PUBLIC_PATH_PREFIXES`: a path matched exactly or as a WHOLE-SEGMENT prefix (`/static` opens
  `/static` and `/static/app.css`, never `/staticfiles`). Everything the router serves under it is
  open, a catch-all page route included, so list only a prefix the app mounts (the static files)
  or whose every route authenticates by its own credential (an API key, a signed webhook). `/` is
  refused as a prefix (it would open everything): list the landing page by its route name.

A path holding an empty, `.` or `..` segment is never public, so `/static/../admin` is judged as
the page it names, not the prefix it starts with. Paths are compared under the app's mount and
`root_path`, as the router compares them.

**What a closed path needs** is the session cookie (`SESSION_COOKIE`, `__Host-` prefixed, so a
browser only accepts it set `Secure`, for `/`, from this host) holding a session the core still
honours (`SessionCoreService.current`: signature, maximum and idle time, the user exists and may
sign in, the user's `sessions_valid_after` is the one the session carries). The check reads the database in a short
transaction of its own (`get_db_context`), closed before the request's handler runs, so it holds no
second connection while the handler works.

A signed-out GET or HEAD is sent to the login page (303) with the page's path as `next_path`. So is a
form the browser sent (`Sec-Fetch-Mode: navigate`), with the page it was on (`Referer`, on this host) as
`next_path` where that page answers a GET: a 303 is followed with a GET (RFC 9110 section 15.4.4), so the form is not sent again. A
refused `POST /logout` goes to the login page alone, whoever sent it, and clears the cookie. An HTMX
request gets 401 with `HX-Redirect` to it, its `next_path` the page it was sent from
(`HX-Current-URL`, on this host), not the fragment it fetched; anything else (a script's POST, a JSON
call, a handshake) gets 401 (a handshake is closed with 1008 before it is accepted). A user on a seeded or reset password is
sent to the change form the same way (403 where it cannot be redirected). A session in use is
re-signed (`refreshed`) on the response, unless the response sets or clears the cookie itself, with
the seconds its session has left as its `Max-Age`. The session is asked for again as that response
starts: a password change or a logout that ended it while the handler ran leaves the browser the cookie
it has, never the ended session's.

Every router of signed-in pages is included with `dependencies=[Depends(signed_in)]`, and a route
that needs the user takes `Annotated[SignedIn, Depends(signed_in)]` (the user's primary key as text
and their login). It refuses (401) a request the gate did not sign in, so a route stays closed if
the gate were ever left out, and the route-auth rules read each route as authenticated. Outside tests,
`signed_in` appears only inside `Depends(signed_in)` and `SignedIn` only as a type annotation:
an app that overrides the dependency or builds a `SignedIn` of its own signs people in without
the gate.

A request carrying the cookie twice is signed out: with the `__Host-` prefix no other host can set
one, so a second copy is never this app's.

Its refusals carry the cross-site guard's fixed security headers (`Cache-Control: no-store` among
them): it runs outside the app's own headers middleware.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.middleware.errors import ServerErrorMiddleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.routing import NoMatchFound
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# isort: split
# The session layer's own view and the two guards that may run before the gate, at the set's
# paths: fixed text.
from app.core.same_origin import SameOriginMiddleware
from app.core.trusted_host import AllowedHostsMiddleware
from app.services.views.session_view_service import (
    LOGOUT_ROUTE,
    SESSION_COOKIE_MAX_AGE,
    GateVerdict,
    SessionViewService,
)

# isort: split
# --- EDIT THIS: the non-request session owner (fleet home shown).
from app.db.database import get_db_context

# --- EDIT THIS: the route NAMES anyone may request, each matched exactly. The login page and the
# setup form must stay listed: nobody is signed in on them. Add the app's landing page and health
# probes by their route names.
PUBLIC_ROUTE_NAMES: tuple[str, ...] = (
    "auth.login_page",
    "admin.setup",
    "health.live",
    "health.ready",
)

# --- EDIT THIS: the path prefixes anyone may request, each matched exactly or as a whole-segment
# prefix: the static mount, and an API that authenticates by its own credential (`/api`).
PUBLIC_PATH_PREFIXES: tuple[str, ...] = ("/static", "/api")

# The session cookie. `__Host-`: a browser accepts it only with `Secure`, `Path=/` and no `Domain`.
SESSION_COOKIE = "__Host-session"
# A new session's cookie lasts no longer than a session can: the core's maximum, the app's own
# shorter one included. A re-signed one lasts what its session has left.
COOKIE_MAX_AGE = SESSION_COOKIE_MAX_AGE
# How long an answer waits for the second look at its session (`_still_open`).
# Fleet choice: a look takes milliseconds; a pool with no connection to give must not hold the page.
SECOND_LOOK_SECONDS = 2.0
_SAFE = frozenset({"GET", "HEAD"})
_SEGMENT = re.compile(r"/[^/]+")
REFUSAL_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}


logger = logging.getLogger(__name__)


def _check_prefixes(prefixes: tuple[str, ...]) -> tuple[str, ...]:
    """The prefixes, or ValueError at import for one that would open more than it names."""
    for p in prefixes:
        if not isinstance(p, str) or not re.fullmatch(r"(?:/[^/\s.][^/\s]*)+", p):
            raise ValueError(
                f"PUBLIC_PATH_PREFIXES entry {p!r} is not a path of whole segments such as "
                "'/static' ('/' opens every path: list the landing page by its route name)"
            )
    return prefixes


_PREFIXES = _check_prefixes(PUBLIC_PATH_PREFIXES)


def route_path(scope: Scope) -> str:
    """The path the app's router matches: the request's path under the app's `root_path`."""
    path: str = scope.get("path", "")
    root: str = scope.get("root_path", "")
    if (
        root
        and path.startswith(root)
        and (len(path) == len(root) or path[len(root)] == "/")
    ):
        return path[len(root) :] or "/"
    return path


def _clean(path: str) -> bool:
    """`path` is one or more non-empty segments, none of them `.` or `..`."""
    if path == "/":
        return True
    segments = _SEGMENT.findall(path)
    return "".join(segments) == path and not any(s in ("/.", "/..") for s in segments)


def is_public(scope: Scope) -> bool:
    """Whether the request's path is listed public: a clean path that is a listed route's own path
    (resolved through the app by NAME, every method of that path), or lies under a listed prefix."""
    path = route_path(scope)
    if not _clean(path):
        return False
    if any(path == p or path.startswith(p + "/") for p in _PREFIXES):
        return True
    url_path_for = getattr(scope.get("app"), "url_path_for", None)
    if url_path_for is None:
        return False
    return any(_is_route(url_path_for, name, path) for name in PUBLIC_ROUTE_NAMES)


def _is_route(url_path_for: Callable[..., object], name: str, path: str) -> bool:
    try:
        return str(url_path_for(name)) == path
    except NoMatchFound:  # a name the app does not serve, or a path with parameters
        return False


def _is_sign_out(request: Request) -> bool:
    """Whether the request is the sign-out: a browser that asks for it keeps no session cookie, even one
    that opens nothing now."""
    url_path_for = getattr(request.scope.get("app"), "url_path_for", None)
    return (
        request.method == "POST"
        and url_path_for is not None
        and _is_route(url_path_for, LOGOUT_ROUTE, route_path(request.scope))
    )


def _cookie(scope: Scope) -> str:
    """The session cookie's value, "" when absent. A request carrying it more than once is
    signed out: which copy a server reads must not be the sender's choice."""
    found = [
        value.strip()
        for name, raw in scope.get("headers", [])
        if name == b"cookie"
        for part in raw.decode("latin-1").split(";")
        for key, _, value in [part.partition("=")]
        if key.strip() == SESSION_COOKIE
    ]
    return found[0] if len(found) == 1 else ""


def session_cookie(
    response: Response, token: str, max_age: int = COOKIE_MAX_AGE
) -> None:
    """Set the session cookie on `response`: the one place it is written with its flags. A new
    session's cookie lasts the session's maximum; a re-signed one only what its session has left
    (`max_age`), so a browser never keeps a cookie past the session it holds."""
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=min(max_age, COOKIE_MAX_AGE),
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )


def clear_session_cookie(response: Response) -> None:
    """Clear the session cookie on `response`, with the flags it was set with."""
    response.delete_cookie(
        SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax"
    )


def _shown_as_a_page(request: Request) -> bool:
    """Whether a person is shown the answer as a page, so a refusal leads them on: a GET or HEAD, a form
    the browser itself sent (`Sec-Fetch-Mode: navigate`, a header no script can write: Fetch Metadata
    section 4.2), or the sign-out, which answers so when it is let in too. htmx asks for its redirect in a
    header of its own. A browser that sends no `Sec-Fetch-Mode` gets the bare refusal for any other form."""
    if "hx-request" in request.headers:
        return False
    return (
        request.method in _SAFE
        or request.headers.get("sec-fetch-mode", "").strip().lower() == "navigate"
        or _is_sign_out(request)
    )


def _refusal(request: Request, verdict: GateVerdict) -> Response:
    status = 401 if not verdict.signed_in else 403
    if _shown_as_a_page(request):
        response: Response = RedirectResponse(verdict.redirect, status_code=303)
    else:
        text = (
            "Sign in first" if not verdict.signed_in else "Change your password first"
        )
        response = PlainTextResponse(text, status_code=status)
        if "hx-request" in request.headers:
            response.headers["HX-Redirect"] = verdict.redirect
    response.headers.update(REFUSAL_HEADERS)
    if not verdict.signed_in and _is_sign_out(request):
        clear_session_cookie(response)
    return response


# The middleware that may run before the gate: each only refuses, by the request's Host or origin.
_BEFORE_GATE: tuple[type, ...] = (SameOriginMiddleware, AllowedHostsMiddleware)


def _framework_own(node: object, added: set[type]) -> bool:
    """`node` is a layer the framework wraps every app in (its error handler, and FastAPI's own
    layers), not one the app added."""
    kind = type(node)
    return kind is ServerErrorMiddleware or (
        kind.__module__.startswith("fastapi.") and kind not in added
    )


def placement_problem(app: object, gate: object) -> str:
    """Why `gate` is not the first middleware of `app` to see a request, the framework's own layers
    and the host and cross-site guards apart ("" when it is). Starlette runs the last-added
    middleware first, so one added after the gate (`add_middleware`, `@app.middleware`) answers
    before it; the stack the app built is read, not how it was added."""
    added = {getattr(m, "cls", None) for m in getattr(app, "user_middleware", [])}
    added_types = {c for c in added if isinstance(c, type)}
    node = getattr(app, "middleware_stack", None)
    seen: set[type] = set()
    for _ in range(64):
        if node is gate:
            return ""
        kind = type(node)
        if node is None or not (
            kind in _BEFORE_GATE
            and kind not in seen
            or _framework_own(node, added_types)
        ):
            break
        seen.add(kind)
        node = getattr(node, "app", None)
    return (
        f"`{type(node).__name__}` runs before the session gate, so it answers requests the gate "
        "never sees: add every middleware but the host and cross-site guards BEFORE the gate"
    )


class SessionGateMiddleware:
    """The gate. Install it on the app with no arguments; its lists are this module's. It refuses to
    start, and answers 500, on an app where a middleware other than the host and cross-site guards
    runs before it (`placement_problem`)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._placed_on: object = None

    def _placement(self, app: object) -> str:
        if app is not None and app is self._placed_on:
            return ""
        problem = placement_problem(app, self)
        if not problem:
            self._placed_on = app
        return problem

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        app = scope.get("app")
        if scope["type"] == "lifespan":
            problem = self._placement(app)
            if problem:
                await (
                    receive()
                )  # lifespan.startup: answered as failed, so the server exits
                await send({"type": "lifespan.startup.failed", "message": problem})
                raise RuntimeError(problem)
            await self.app(scope, receive, send)
            return
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        if self._placement(app):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1011})
                return
            refused = PlainTextResponse(
                "The session gate is not the app's first middleware", status_code=500
            )
            refused.headers.update(REFUSAL_HEADERS)
            await refused(scope, receive, send)
            return
        if is_public(scope):
            await self.app(scope, receive, send)
            return
        # the view resolves route names through the request's router: the one that dispatched to
        # this app when it is mounted (its names carry the mount's prefix), else this app's own,
        # which has not reached the request yet
        router = scope.get("router") or getattr(app, "router", None)
        request = Request({**scope, "type": "http", "router": router})
        async with get_db_context() as db:
            verdict = await SessionViewService().gate(request, db, _cookie(scope))
        if not verdict.signed_in or verdict.redirect:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            await _refusal(request, verdict)(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        state["session_subject"] = verdict.subject
        state["session_login"] = verdict.login
        if not verdict.refreshed or scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        await self.app(
            scope,
            receive,
            _refreshing(send, verdict.refreshed, verdict.refreshed_max_age),
        )


async def _still_open(token: str) -> bool:
    """Whether the session `token` holds is honoured now, asked as the answer starts. A database that
    fails, or does not answer in SECOND_LOOK_SECONDS, is a no: the page is sent without the cookie, and
    the next request re-signs the session."""
    try:
        async with asyncio.timeout(SECOND_LOOK_SECONDS), get_db_context() as db:
            still_open: bool = await SessionViewService().still_open(db, token)
            return still_open
    except Exception:
        logger.warning("session_second_look_failed", exc_info=True)
        return False


def _refreshing(send: Send, token: str, max_age: int) -> Send:
    """`send`, adding the re-signed session's cookie, as `session_cookie` writes it, to a response
    that writes no session cookie of its own (a login, a logout, a password change), when the session
    is still open then."""
    carrier = Response()
    plain = set(carrier.raw_headers)
    session_cookie(carrier, token, max_age)
    added = [h for h in carrier.raw_headers if h not in plain]
    field = added[0][0]
    mine = f"{SESSION_COOKIE}=".encode("latin-1")

    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            headers = list(message.get("headers", []))
            own = any(k.lower() == field and v.startswith(mine) for k, v in headers)
            if not own and await _still_open(token):
                message = {**message, "headers": headers + added}
        await send(message)

    return wrapped


@dataclass(frozen=True)
class SignedIn:
    """The user the gate signed this request in as."""

    subject: str  # the user's primary key, as text
    login: str


def signed_in(request: Request) -> SignedIn:
    """The dependency a route takes for the signed-in user. A request the gate did not sign in
    (the gate not installed, a public path) is refused here, never served as nobody."""
    subject = getattr(request.state, "session_subject", "")
    if not subject:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    return SignedIn(subject, str(getattr(request.state, "session_login", "")))


async def signed_in_locked(request: Request, db: AsyncSession) -> SignedIn:
    """The signed-in user, asked again with their row locked until `db`'s transaction ends. A route that
    makes another credential of the account (an API token, an app password) awaits it first, then makes
    the credential with the same `db` (a web router through its view service):

        user = await signed_in_locked(request, db)
        token = await ApiTokenCoreService.create(db, user.subject, name)

    The gate let the request in before a password set that may have committed since, and a credential
    made after that would outlive it (FLEET-AUTH-SESSION-STANDARD §2.5). Here the set is waited for, and a
    session it ended is refused (401). It is a statement of the route's own body, awaited (without `await`
    it asks nothing), before anything else uses `db`, and the route commits nothing itself."""
    user = signed_in(request)
    held = await SessionViewService().locked(db, _cookie(request.scope))
    if held is None or held.subject != user.subject:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your sign-in has ended: sign in again",
        )
    return user

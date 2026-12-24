"""The headers every response the app sends carries (the Host gate's refusals set their own).

The page renders tag values any fleet machine writes (repo, host, model, tool names). They are
escaped, and the Content-Security-Policy is the backstop if one ever is not: scripts, styles,
images and requests only from this origin, no plugins, no <base>, and never framed. Style
attributes stay allowed (the bars' `--w` widths arrive in htmx swaps); <style> elements do not,
so htmx's own indicator styles and eval are turned off in the layout's htmx-config.

The HTML and the health JSON are never stored (fleet usage data, and a probe must be live);
/static keeps its caching, since its URLs carry the version (`?v=`).

An unhandled error's 500 is answered by Starlette's ServerErrorMiddleware, which sits outside
every middleware the app adds, so the error handlers (app/utils/exception_handlers.py) run
`write_headers` on every answer they build: their 500 carries the same headers as every other
answer.
"""

from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "style-src-attr 'unsafe-inline'; img-src 'self'; connect-src 'self'; "
    "manifest-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)
HEADERS = {
    "content-security-policy": CSP,
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    # luxcapital's policy: a form post names this site's origin (no-referrer makes a browser send
    # `Origin: null`, which the cross-site guard refuses), and other sites get the origin only.
    "referrer-policy": "strict-origin-when-cross-origin",
}
NO_STORE = "no-store"
STATIC_PREFIX = "/static/"


def headers_for(path: str) -> dict[str, str]:
    """HEADERS, and `Cache-Control: no-store` for every path outside /static."""
    extra = dict(HEADERS)
    if not path.startswith(STATIC_PREFIX):
        extra["cache-control"] = NO_STORE
    return extra


def write_headers(request: Request, response: Response) -> None:
    """Sets `headers_for(path)` on an answer the error handlers build (install_error_handlers'
    `headers=`), over the handler's own: the app's full CSP and no-store replace its narrower ones."""
    for name, value in headers_for(request.url.path).items():
        response.headers[name] = value


class SecurityHeadersMiddleware:
    """Adds `headers_for(path)` to every HTTP response (a header the response set itself is
    kept)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        extra = headers_for(str(scope.get("path", "")))

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                headers += [
                    (k.encode("latin-1"), v.encode("latin-1"))
                    for k, v in extra.items()
                    if k.encode("latin-1") not in present
                ]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)

"""A cap on the request body of what anyone can post to with no sign-in: the device API and the
sign-in and first-admin forms. It is applied before the body is parsed.

FastAPI reads and parses a route's body before its dependencies and its handler run, so neither a
key check nor a rate limit stops a client sending a body of any size: a form's fields are held in
memory and an uploaded file is written to disk. Each of these bodies is a few hundred bytes; this
middleware refuses one larger than SMALL_BODY_LIMIT with 413 (the
fleet error envelope, code CONTENT_TOO_LARGE), from its Content-Length when it sends one, else
while it streams, and hands the app the body it read.
"""

import json
from collections.abc import Collection

from starlette.types import ASGIApp, Message, Receive, Scope, Send

DEVICE_API_PREFIX = "/api/v1/devices/"
SMALL_BODY_LIMIT = 16 * 1024


class SmallBodyLimitMiddleware:
    """Refuses (413) a request to the device API or to one of `forms` (paths) whose body is over
    SMALL_BODY_LIMIT."""

    def __init__(self, app: ASGIApp, forms: Collection[str]) -> None:
        self.app = app
        self.forms = frozenset(forms)

    def _limited(self, path: str) -> bool:
        return path.startswith(DEVICE_API_PREFIX) or path.rstrip("/") in self.forms

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._limited(str(scope["path"])):
            await self.app(scope, receive, send)
            return
        for name, value in scope["headers"]:
            if name == b"content-length" and (
                not value.isdigit() or int(value) > SMALL_BODY_LIMIT
            ):
                await _too_large(send)
                return
        body = bytearray()
        more = True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                # The client went away: let the app see the disconnect as it would have.
                await self.app(scope, _replay(bytes(body), message), send)
                return
            body += message.get("body", b"")
            if len(body) > SMALL_BODY_LIMIT:
                await _too_large(send)
                return
            more = bool(message.get("more_body", False))
        await self.app(scope, _replay(bytes(body), None), send)


def _replay(body: bytes, last: Message | None) -> Receive:
    """A receive that hands the app the whole body once, then what the client sent next."""
    sent = False

    async def receive() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            if last is not None:
                return last
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    return receive


async def _too_large(send: Send) -> None:
    content = json.dumps(
        {
            "error": "CONTENT_TOO_LARGE",
            "message": f"this request's body is at most {SMALL_BODY_LIMIT} bytes",
            "errors": [],
            "request_id": None,
        }
    ).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(content)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": content})

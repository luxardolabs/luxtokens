"""The app's request rate limiter (slowapi, FLEET-RATE-LIMIT-STANDARD §3).

It limits the OTLP intake's bearer-token check, so a client guessing the token is refused (429,
with Retry-After) after OTLP__RATE_LIMIT calls a minute, the accepted ones counted too.

- Key: the client address uvicorn resolved, `request.client`. uvicorn rewrites it from
  X-Forwarded-For only for FORWARDED_ALLOW_IPS, which each environment sets to its edge proxy's
  one fixed address (172.30.0.2 dev, 172.30.1.2 prod), so a client cannot choose its key.
- Count: per limited function (`key_style="endpoint"`), not per concrete path.
- State: in memory. The app runs as one uvicorn process in one container, so the count is the
  whole app's; a restart resets it. There is no external store, so no store-unavailable posture
  arises.
"""

from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# headers_enabled: every 429 carries Retry-After (FLEET-RATE-LIMIT-STANDARD §1), added by the
# emitted 429 handler from the limiter's own headers. Each limited dependency takes FastAPI's
# `response`, which slowapi needs to put X-RateLimit-* on an answer that passes;
# RetryAfterOnRefusalMiddleware takes Retry-After back off any answer that is not a 429 or 503.
limiter = Limiter(
    key_func=get_remote_address, key_style="endpoint", headers_enabled=True
)


class RetryAfterOnRefusalMiddleware:
    """Keeps Retry-After only on a 429 or 503: slowapi adds it to every answer of a limited
    route, and on a 200 or 201 it would tell a client to wait for nothing."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_without_retry_after(message: Message) -> None:
            if message["type"] == "http.response.start" and message["status"] not in (
                429,
                503,
            ):
                message["headers"] = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() != b"retry-after"
                ]
            await send(message)

        await self.app(scope, receive, send_without_retry_after)


# The claim page's code checks and claims, one count for both steps (luxwx's claim limit): a
# signed-in admin mistyping a code a few times, never a run through the 32^6 codes.
CLAIM_RATE_LIMIT = "10/minute"

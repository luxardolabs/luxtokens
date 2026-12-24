"""The session gate as this app relies on it: it refuses to serve when a middleware is added after
it (app/main.py adds it last but for the two guards), and a signed-out websocket handshake is
closed. Driven as raw ASGI (lifespan and websocket scopes, which httpx's transport does not
send)."""

from typing import Any

import httpx
from fastapi import FastAPI, WebSocket
from fastapi.responses import PlainTextResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.main import app
from app.web import session_gate
from app.web.session_gate import SessionGateMiddleware


async def _passthrough(
    request: Request, call_next: RequestResponseEndpoint
) -> Response:
    return await call_next(request)


def _misplaced() -> FastAPI:
    """A gate with an app middleware added after it, so that middleware runs first."""
    other = FastAPI()

    @other.get("/page")
    async def page() -> PlainTextResponse:
        return PlainTextResponse("served")

    @other.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.close()

    other.add_middleware(SessionGateMiddleware)
    other.add_middleware(BaseHTTPMiddleware, dispatch=_passthrough)
    return other


async def _drive(
    application: Any, scope: dict[str, Any], first: dict[str, Any]
) -> list[dict[str, Any]]:
    """Run one ASGI connection: `first` is the one message the app may receive."""
    sent: list[dict[str, Any]] = []
    queue = [first]

    async def receive() -> dict[str, Any]:
        return queue.pop(0) if queue else {"type": "websocket.disconnect", "code": 1000}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    try:
        await application(scope, receive, send)
    except RuntimeError:
        sent.append({"type": "raised"})
    return sent


def _ws_scope(path: str) -> dict[str, Any]:
    return {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": "ws",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"localhost")],
        "client": ("127.0.0.1", 50000),
        "server": ("localhost", 80),
        "subprotocols": [],
    }


async def test_a_middleware_after_the_gate_makes_it_refuse_every_request() -> None:
    transport = httpx.ASGITransport(app=_misplaced())
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        answer = await c.get("/page")
    assert answer.status_code == 500
    assert "served" not in answer.text
    assert answer.headers["cache-control"] == "no-store"


async def test_a_middleware_after_the_gate_stops_the_app_starting() -> None:
    scope = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
    sent = await _drive(_misplaced(), scope, {"type": "lifespan.startup"})
    failed = [m for m in sent if m["type"] == "lifespan.startup.failed"]
    assert failed and "runs before the session gate" in failed[0]["message"], sent


async def test_a_middleware_after_the_gate_closes_a_websocket() -> None:
    sent = await _drive(_misplaced(), _ws_scope("/ws"), {"type": "websocket.connect"})
    assert {"type": "websocket.close", "code": 1011} in sent, sent
    assert not any(m["type"] == "websocket.accept" for m in sent)


def _stack(application: FastAPI) -> list[object]:
    application.middleware_stack = application.build_middleware_stack()
    node: object = application.middleware_stack
    nodes = []
    for _ in range(64):
        nodes.append(node)
        node = getattr(node, "app", None)
        if node is None:
            break
    return nodes


def test_control_the_app_s_own_gate_is_placed() -> None:
    gate = next(n for n in _stack(app) if isinstance(n, SessionGateMiddleware))
    assert session_gate.placement_problem(app, gate) == ""


async def test_a_signed_out_websocket_handshake_is_closed_before_it_is_accepted() -> (
    None
):
    gate = next(n for n in _stack(app) if isinstance(n, SessionGateMiddleware))
    scope = {**_ws_scope("/ws-nothing-here"), "app": app}
    sent = await _drive(gate, scope, {"type": "websocket.connect"})
    assert {"type": "websocket.close", "code": 1008} in sent, sent
    assert not any(m["type"] == "websocket.accept" for m in sent)

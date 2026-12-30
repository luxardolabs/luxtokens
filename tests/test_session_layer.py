# luxarch:session-layer-test asset v4 - DO NOT edit this marker line; it is how repo.emitted_assets_current knows your copy is current. Re-emit with `luxarch --emit session-layer-test`.
"""The session layer, asked of the running app (`luxarch --emit session-layer-test`).

Save as `tests/test_session_layer.py`. It is one file of the session layer (`luxarch --emit
session-layer` has the table of the set); the standard is `luxarch --doc FLEET-AUTH-SESSION-STANDARD`.
Fill the EDIT THIS block and nothing else: `fw.session_layer_canonical` compares the rest with the
released text. The tests are async and drive the app in-process through httpx's ASGI transport, so
the app's sessions join the suite's rolled-back transaction (`luxarch --emit test-db-bound`); the
suite runs pytest-asyncio in auto mode.

What it proves on YOUR app, with your routes and your gate lists:

- signed out, every route the app serves, by every method it answers, is refused (a redirect to the
  login page, or 401) unless the gate lists its path public, and nothing is ever served 2xx;
- a path that only looks like a public one (a listed prefix with letters added, a listed route's
  path with a segment added) is refused;
- a signed-in session opens PROTECTED_PATH; the session cookie carries `Secure`, `HttpOnly`,
  `SameSite=Lax` and `Path=/`;
- a cookie copied before a logout is refused after it (§2.1), on every device;
- a password change ends every other session and keeps this one (§2.5);
- a weak `SECRET_KEY` is refused, and an accepted one is not printed with the settings;
- the sign-in and change forms are served, and a refused one is shown again with its reason;
- every token this layer did not sign, or that has run out, is nobody's; a user who is gone, may not
  sign in, or has a new password or a cut-off since is signed out;
- the gate answers 500 (a websocket: closes) where another middleware runs before it, and refuses an
  HTMX request and a websocket in the form each can read.

Beside the app, the set's own modules are asked directly, with the database and the admin bootstrap
stood in for, so these tests run every line and branch of the session core, crud, view, router, gate
and secret: your suite needs none of its own for them, on PostgreSQL or SQLite.
"""

from __future__ import annotations

import base64
import importlib
import json
import re
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Mount, NoMatchFound, Route

# --- EDIT THIS ---------------------------------------------------------------------------------------
# The app the entry point serves.
APP_IMPORT = "app.main:app"
# A fixture returning (login, password) of an active user who need not change the password, in the
# database the app's tests use. The password change test changes it.
SESSION_USER_FIXTURE = "session_user"
# The URL the client sends: a host the app's trusted-host setting allows, over https (the cookie is
# `Secure`).
BASE_URL = "https://localhost"
# A GET path a signed-in user reaches with 2xx.
PROTECTED_PATH = "/"


# -----------------------------------------------------------------------------------------------------

GATE = "app.web.session_gate"
SECRET = "app.core.session_secret"
CORE = "app.services.core.session_core_service"
CRUD = "app.crud.session_crud"
ROUTER = "app.web.routers.session_router"
VIEW = "app.services.views.session_view_service"
_PARAM = re.compile(r"\{\w+(?::\w+)?\}")
_FASTAPI_OWN = frozenset({"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"})


def _app() -> Any:
    module, _, attr = APP_IMPORT.partition(":")
    return getattr(importlib.import_module(module), attr)


def _walk(routes: Any, prefix: str = "") -> Iterator[tuple[str, frozenset[str]]]:
    """(full path, methods) for every route, through mounts and included routers."""
    for r in routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:  # FastAPI 0.141+: an included router kept whole
            pre = str(getattr(getattr(r, "include_context", None), "prefix", "") or "")
            yield from _walk(getattr(inner, "routes", []), prefix + pre)
            continue
        path = prefix + str(getattr(r, "path", "") or "")
        children = getattr(r, "routes", None)
        if children:
            yield from _walk(children, path)
        elif hasattr(r, "endpoint"):
            methods = getattr(r, "methods", None)
            if methods is not None:  # a websocket route has none
                yield path, frozenset(methods)
        elif hasattr(r, "app"):  # a mount with no route table (StaticFiles)
            yield path.rstrip("/") + "/x", frozenset({"GET"})


def _concrete(path: str) -> str:
    return _PARAM.sub("1", path) or "/"


def _public(path: str) -> bool:
    gate = importlib.import_module(GATE)
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "root_path": "",
        "app": _app(),
    }
    return bool(gate.is_public(scope))


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app()),
        base_url=BASE_URL,
        follow_redirects=False,
    )


def _refused(response: httpx.Response) -> bool:
    return response.status_code in (303, 401, 403)


@pytest.fixture
def session_user(request: pytest.FixtureRequest) -> tuple[str, str]:
    login, password = request.getfixturevalue(SESSION_USER_FIXTURE)
    return str(login), str(password)


async def _sign_in(client: httpx.AsyncClient, user: tuple[str, str]) -> httpx.Response:
    gate = importlib.import_module(GATE)
    r = await client.post("/login", data={"login": user[0], "password": user[1]})
    assert r.status_code == 303, (
        f"sign-in answered {r.status_code}: check {SESSION_USER_FIXTURE}"
    )
    assert gate.SESSION_COOKIE in client.cookies
    return r


async def test_signed_out_every_route_is_refused_unless_public() -> None:
    judged = 0
    async with _client() as client:
        for path, methods in _walk(_app().routes):
            concrete = _concrete(path)
            if path in _FASTAPI_OWN or _public(concrete):
                continue
            for method in sorted(methods - {"HEAD", "OPTIONS"}):
                r = await client.request(method, concrete)
                assert _refused(r), (
                    f"{method} {concrete} answered {r.status_code} signed out"
                )
                judged += 1
    assert judged, "no route was judged: APP_IMPORT names an app with no closed route"


def test_a_path_that_looks_public_is_refused() -> None:
    gate = importlib.import_module(GATE)
    lookalikes = []
    for p in gate.PUBLIC_PATH_PREFIXES:
        lookalikes += [p + "x", p + "x/y", p + ".x"]
    app = _app()
    for name in gate.PUBLIC_ROUTE_NAMES:
        try:
            q = str(app.url_path_for(name))
        except NoMatchFound:  # a listed name the app does not serve opens nothing
            continue
        lookalikes += [q.rstrip("/") + "x", q.rstrip("/") + "/x", q + "/../x"]
    for path in lookalikes:
        if any(
            path == p or path.startswith(p + "/") for p in gate.PUBLIC_PATH_PREFIXES
        ):
            continue
        assert not _public(path), f"{path} is public but only looks like a listed path"


async def test_a_session_opens_the_protected_path_with_the_prescribed_cookie(
    session_user: tuple[str, str],
) -> None:
    async with _client() as client:
        r = await _sign_in(client, session_user)
        cookie = r.headers.get("set-cookie", "").lower()
        for flag in ("secure", "httponly", "samesite=lax", "path=/"):
            assert flag in cookie, f"the session cookie lacks {flag}: {cookie}"
        assert "domain=" not in cookie
        assert 200 <= (await client.get(PROTECTED_PATH)).status_code < 300


async def test_a_cookie_copied_before_logout_is_refused_after_it(
    session_user: tuple[str, str],
) -> None:
    gate = importlib.import_module(GATE)
    async with _client() as client, _client() as other, _client() as replay:
        await _sign_in(client, session_user)
        await _sign_in(other, session_user)
        assert 200 <= (await client.get(PROTECTED_PATH)).status_code < 300
        copied = client.cookies[gate.SESSION_COOKIE]
        assert (await client.post("/logout")).status_code < 500
        replay.cookies.set(gate.SESSION_COOKIE, copied)
        assert _refused(await replay.get(PROTECTED_PATH)), (
            "logout left the copied cookie working"
        )
        assert _refused(await other.get(PROTECTED_PATH)), (
            "logout left another device signed in"
        )


async def test_a_password_change_ends_the_other_sessions_and_keeps_this_one(
    session_user: tuple[str, str],
) -> None:
    gate = importlib.import_module(GATE)
    new = session_user[1] + "-changed-by-the-session-test"
    async with _client() as mine, _client() as stolen, _client() as replay:
        await _sign_in(mine, session_user)
        await _sign_in(stolen, session_user)
        stolen_cookie = stolen.cookies[gate.SESSION_COOKIE]
        r = await mine.post(
            "/account/password",
            data={
                "current_password": session_user[1],
                "new_password": new,
                "new_password_confirm": new,
            },
        )
        assert r.status_code == 303, f"the change answered {r.status_code}"
        assert 200 <= (await mine.get(PROTECTED_PATH)).status_code < 300
        replay.cookies.set(gate.SESSION_COOKIE, stolen_cookie)
        assert _refused(await replay.get(PROTECTED_PATH)), (
            "the change left another session working"
        )


@pytest.mark.parametrize(
    "key",
    [
        "",
        "short",
        " " * 48,
        "a" * 48,
        "changeme" * 6,
        "x" * 20 + " " + "y" * 20,
        "a" * 25 + "bcdefghijklmnopqrstuvwx",
        "a" * 17 + "b" * 17 + "cdefghijklmnop",
        None,
    ],
)
def test_a_weak_secret_key_is_refused(key: str | None) -> None:
    secret = importlib.import_module(SECRET)
    with pytest.raises(ValueError):
        secret.strong_secret_key(key)


@pytest.mark.parametrize("given", ["", "3600", "1e5", " 3600", "-1", "1", "longer"])
def test_a_limit_of_the_apps_own_is_whole_seconds_and_never_longer(given: str) -> None:
    core = importlib.import_module(CORE)
    longest = core._LONGEST_MAX_SECONDS
    text = str(longest + 1) if given == "longer" else given
    if given in ("", "3600"):
        assert core._shorter("SHORTER_MAX_SECONDS", text, longest) == int(
            given or longest
        )
        return
    with pytest.raises(
        ValueError, match="longer than" if given == "longer" else "whole seconds"
    ):
        core._shorter("SHORTER_MAX_SECONDS", text, longest)


def test_the_secret_key_is_not_printed_with_the_settings() -> None:
    core = importlib.import_module(CORE)
    key = core.settings.SECRET_KEY
    shown = f"{core.settings!r} {core.settings} {core.settings.model_dump()} {key!r}"
    shown += f"{key[:80]!r} {core.settings.model_dump(mode='json')}"
    if key[:16] in shown:
        pytest.fail("the settings print SECRET_KEY", pytrace=False)


# ── the forms, asked of the app ──


async def test_the_forms_are_served_and_a_refused_one_is_shown_again(
    session_user: tuple[str, str],
) -> None:
    view = importlib.import_module(VIEW)
    async with _client() as client:
        assert (await client.get("/login")).status_code == 200
        wrong = await client.post(
            "/login", data={"login": session_user[0], "password": "not the password"}
        )
        assert wrong.status_code == 401 and view.SIGN_IN_FAILED in wrong.text
        await _sign_in(client, session_user)
        assert (await client.get("/account/password")).status_code == 200
        unlike = {
            "current_password": session_user[1],
            "new_password": "one long new password",
            "new_password_confirm": "another long new password",
        }
        again = await client.post("/account/password", data=unlike)
        assert again.status_code == 400 and "do not match" in again.text


# ── the set's own modules, with the database and the admin bootstrap stood in for ──


def _request(path: str = "/x", method: str = "GET", **headers: str) -> Request:
    app = _app()
    host = BASE_URL.partition("://")[2]
    sent = {"host": host} | {k.replace("_", "-"): v for k, v in headers.items()}
    return Request(
        {
            "type": "http",
            "method": method,
            "scheme": BASE_URL.partition("://")[0],
            "path": path,
            "root_path": "",
            "query_string": b"",
            "headers": [(k.encode(), v.encode()) for k, v in sent.items()],
            "app": app,
            "router": app.router,
        }
    )


def _answering(value: object) -> Any:
    """An async function that answers `value`, or raises it."""

    async def answer(*_args: object, **_kwargs: object) -> object:
        if isinstance(value, Exception):
            raise value
        return value

    return answer


class _Core:
    """The session core over stand-in rows: `row` is what the crud reads."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.module = importlib.import_module(CORE)
        self.service = self.module.SessionCoreService()
        self.monkeypatch = monkeypatch
        self.row = SimpleNamespace(may=True, hash="h1", cut=None)
        bootstrap, crud = self.module.admin_bootstrap_crud, self.module.session_crud
        monkeypatch.setattr(bootstrap, "may_sign_in", lambda user: user.may)
        monkeypatch.setattr(bootstrap, "password_hash_of", lambda user: user.hash)
        monkeypatch.setattr(crud, "login_of", lambda _user, _kind: "someone")
        monkeypatch.setattr(crud, "identity_text", lambda _user: "7")
        monkeypatch.setattr(crud, "sessions_valid_after_of", lambda user: user.cut)
        self.ended: list[object] = []
        monkeypatch.setattr(crud, "end_sessions", self._end_sessions)
        self.reads(self.row, self.row)

    async def _end_sessions(self, _db: object, user: object) -> None:
        self.ended.append(user)

    def reads(self, unlocked: object, locked: object) -> None:
        crud = self.module.session_crud
        self.monkeypatch.setattr(crud, "get_unlocked", _answering(unlocked))
        self.monkeypatch.setattr(crud, "get_for_update", _answering(locked))

    def token(self, **changed: object) -> str:
        """A token this layer signs, of the claims a sign-in makes with `changed` put over them."""
        now = time.time()
        crd = self.module._credential(self.row)
        claims = {"v": self.module._VERSION, "sub": "7", "iat": now, "act": now}
        claims |= {"crd": crd, "cut": self.row.cut} | changed
        return self.signed(json.dumps(claims).encode())

    def signed(self, raw: bytes) -> str:
        body = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
        return f"{body}.{self.module._signature(body)}"


async def test_a_token_this_layer_did_not_sign_or_that_ran_out_is_nobodys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = _Core(monkeypatch)
    now = time.time()
    good = core.token()
    assert (await core.service.current(None, good)).subject == "7"
    assert (await core.service.current_locked(None, good)).login == "someone"
    old = now - core.module.SESSION_MAX_SECONDS
    idle = now - core.module.SESSION_IDLE_SECONDS
    refused = [
        "",
        "no-signature",
        "A" * 2000,
        good[:-1] + ("A" if good[-1] != "A" else "B"),
        core.signed(b"not json"),
        core.signed(b"[]"),
        core.token(v=1),
        core.token(sub=7),
        core.token(iat=True),
        core.token(act="now"),
        core.token(crd=None),
        core.token(cut="now"),
        core.token(cut=True),
        core.signed(
            json.dumps(
                {"v": core.module._VERSION, "sub": "7", "iat": now, "act": now}
                | {"crd": core.module._credential(core.row)}
            ).encode()
        ),
        core.token(iat=now + 60, act=now),
        core.token(iat=now + 9000, act=now + 9000),
        core.token(iat=old, act=now),
        core.token(iat=idle, act=idle),
    ]
    for token in refused:
        assert await core.service.current(None, token) is None, token
        assert await core.service.current_locked(None, token) is None, token


async def test_a_session_ends_with_its_user_their_password_or_a_cut_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = _Core(monkeypatch)
    token = core.token()
    now = time.time()
    rows: list[Any] = [
        None,
        SimpleNamespace(may=False, hash="h1", cut=None),
        SimpleNamespace(may=True, hash="h2", cut=None),
        SimpleNamespace(may=True, hash="h1", cut=now + 60),
        SimpleNamespace(may=True, hash="h1", cut=now - 60),
    ]
    for row in rows:
        core.reads(row, row)
        assert await core.service.current(None, token) is None, row
        assert await core.service.current_locked(None, token) is None, row
    for cut in (now - 60, now + 60):  # the cut-off it was issued under, on any clock
        held = SimpleNamespace(may=True, hash="h1", cut=cut)
        core.reads(held, held)
        assert await core.service.current(None, core.token(cut=cut)) is not None
        for other in (None, cut - 1e-6, cut + 1e-6):
            moved = core.token(cut=other)
            assert await core.service.current(None, moved) is None, other
            assert await core.service.current_locked(None, moved) is None, other


async def test_a_session_dated_ahead_is_ended_by_the_request_that_shows_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = _Core(monkeypatch)
    now = time.time()
    ahead = core.token(iat=now + 9000, act=now + 9000)
    changed = SimpleNamespace(may=True, hash="h2", cut=None)
    for token, unlocked, locked, ends in (
        (ahead, core.row, core.row, True),
        (ahead, None, None, False),
        (ahead, changed, changed, False),
        (ahead, core.row, changed, False),
        (ahead, core.row, None, False),
        (core.token(iat=0, act=0), core.row, core.row, False),
        (ahead[:-1] + ("A" if ahead[-1] != "A" else "B"), core.row, core.row, False),
    ):
        core.reads(unlocked, locked)
        core.ended.clear()
        assert await core.service.current(None, token) is None
        assert core.ended == ([locked] if ends else [])


async def test_a_session_in_use_is_signed_again_with_its_issue_time_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = _Core(monkeypatch)
    now = time.time()
    used = now - core.module.SESSION_TOUCH_SECONDS - 1
    held = await core.service.current(None, core.token(iat=used, act=used))
    body = held.refreshed.partition(".")[0]
    claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    assert claims["iat"] == used and claims["act"] >= now
    assert (await core.service.current(None, core.token())).refreshed == ""


async def test_a_refused_sign_in_and_a_user_who_is_gone_get_no_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = _Core(monkeypatch)
    bootstrap = core.module.AdminBootstrapCoreService
    monkeypatch.setattr(bootstrap, "sign_in", _answering(None))
    monkeypatch.setattr(bootstrap, "change_password", _answering(None))
    given = await core.service.sign_in(None, "u", "p", client="", device=None)
    assert given is None
    for unlocked, locked in ((None, None), (core.row, None)):
        core.reads(unlocked, locked)
        with pytest.raises(LookupError):
            await core.service.change_password(None, "7", "old", "new")
    await core.service.sign_out(None, "7")
    assert core.ended == []


def test_an_app_with_no_name_does_not_start() -> None:
    with pytest.raises(ValueError):
        importlib.import_module(CORE)._named(" ")


class _Db:
    """A session on `dialect` that keeps what it is asked to run."""

    def __init__(self, dialect: str) -> None:
        self.bind = SimpleNamespace(dialect=SimpleNamespace(name=dialect))
        self.ran: list[str] = []

    def get_bind(self) -> object:
        return self.bind

    async def execute(self, statement: Any) -> None:
        self.ran.append(str(statement))

    async def scalars(self, statement: Any) -> object:
        postgresql = importlib.import_module("sqlalchemy.dialects.postgresql")
        self.ran.append(str(statement.compile(dialect=postgresql.dialect())))
        return SimpleNamespace(first=lambda: "the row")


class _Column:
    """A database whose `sessions_valid_after` keeps what `kept` makes of a time."""

    def __init__(self, kept: Any) -> None:
        self.kept = kept

    async def flush(self) -> None:
        pass

    async def refresh(self, row: Any, _names: list[str]) -> None:
        row.sessions_valid_after = self.kept(row.sessions_valid_after)


async def test_ending_the_sessions_always_moves_the_cut_off() -> None:
    crud = importlib.import_module(CRUD)
    ahead = datetime(2300, 1, 1, tzinfo=UTC)
    exact = _Column(lambda at: at)
    seconds = _Column(lambda at: at.replace(microsecond=0))
    for column in (exact, seconds):
        for cut in (None, datetime(2026, 1, 2, tzinfo=UTC), ahead):
            row = SimpleNamespace(sessions_valid_after=cut)
            await crud.end_sessions(column, row)
            assert row.sessions_valid_after != cut
            assert cut is None or row.sessions_valid_after > cut
        endless = SimpleNamespace(sessions_valid_after=datetime.max.replace(tzinfo=UTC))
        await crud.end_sessions(column, endless)
        assert endless.sessions_valid_after < ahead
    with pytest.raises(RuntimeError, match="did not move"):
        row = SimpleNamespace(sessions_valid_after=ahead)
        await crud.end_sessions(_Column(lambda _at: ahead), row)


async def test_the_locked_read_locks_on_either_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crud = importlib.import_module(CRUD)
    monkeypatch.setattr(crud, "_identity", lambda subject: subject)
    on_postgres, on_sqlite = _Db("postgresql"), _Db("sqlite")
    for db in (on_postgres, on_sqlite):
        assert await crud.get_for_update(db, "7") == "the row"
        assert db.ran[-1].endswith("FOR NO KEY UPDATE")
    assert len(on_postgres.ran) == 1
    assert len(on_sqlite.ran) == 2 and on_sqlite.ran[0].startswith("DELETE FROM")


async def test_a_subject_that_is_no_key_names_nobody(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crud = importlib.import_module(CRUD)

    class Unnamed:
        @property
        def python_type(self) -> type:
            raise NotImplementedError

    for kind in (Unnamed(), *(SimpleNamespace(python_type=t) for t in (int, datetime))):
        column = SimpleNamespace(type=kind)
        monkeypatch.setattr(crud, "_key_column", lambda column=column: column)
        assert await crud.get_unlocked(None, "no key") is None
        assert await crud.get_for_update(None, "no key") is None


def test_a_user_model_the_layer_cannot_use_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crud = importlib.import_module(CRUD)
    with pytest.raises(RuntimeError, match="maps no `phone` column"):
        crud.login_of(SimpleNamespace(), "phone")
    aware = datetime(2026, 1, 2, tzinfo=UTC)
    for cut in (aware, aware.replace(tzinfo=None)):  # SQLite hands a column back naive
        row = SimpleNamespace(sessions_valid_after=cut)
        assert crud.sessions_valid_after_of(row) == aware.timestamp()
    odd = SimpleNamespace(primary_key=(1, 2), column_attrs={"email": object()})
    monkeypatch.setattr(crud, "inspect", lambda _model: odd)
    with pytest.raises(RuntimeError, match="is not text"):
        crud.login_of(SimpleNamespace(email=None), "email")
    with pytest.raises(RuntimeError, match="more than one column"):
        crud._key_column()
    with pytest.raises(RuntimeError, match="maps no `sessions_valid_after`"):
        crud.sessions_valid_after_of(SimpleNamespace())


async def test_every_refused_password_change_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = importlib.import_module(VIEW)
    service, request = view.SessionViewService(), _request()
    form = view.PasswordForm("old", "new", "new")
    locked, wrong = view.CurrentPasswordLockedError, view.CurrentPasswordError
    for error, status, shown in (
        (locked("Locked for now"), 429, "Locked for now"),
        (wrong("7"), 400, view.CURRENT_PASSWORD_WRONG),
        (LookupError("7"), 400, view.CURRENT_PASSWORD_WRONG),
        (view.PasswordPolicyError("too short"), 400, "Not accepted: too short."),
    ):
        monkeypatch.setattr(service.core, "change_password", _answering(error))
        page = await service.submit_password(request, None, "7", "someone", form)
        assert (page.status_code, page.context["error"]) == (status, shown)
        assert not page.token


async def test_the_login_page_gives_way_to_the_setup_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view, router = importlib.import_module(VIEW), importlib.import_module(ROUTER)
    setup = _answering("/setup")
    monkeypatch.setattr(view.AdminBootstrapViewService, "login_page_redirect", setup)
    answer = await router.login_page(_request("/login"), None, "")
    assert (answer.status_code, answer.headers["location"]) == (303, "/setup")


def test_the_device_cookie_is_set_only_when_a_sign_in_issued_one() -> None:
    view = importlib.import_module(VIEW)
    for issued in ("", "device-token"):
        response = Response()
        view.SessionViewService.set_device_cookie(
            response, view.Page(device_cookie=issued)
        )
        assert ("set-cookie" in response.headers) is bool(issued)


async def test_the_locked_session_of_a_request_with_no_cookie_is_nobodys() -> None:
    view = importlib.import_module(VIEW)
    assert await view.SessionViewService().locked(None, "") is None


def test_the_sign_ins_network_is_a_48_or_a_24() -> None:
    view = importlib.import_module(VIEW)
    for host, network in (
        ("203.0.113.9", "203.0.113.0/24"),
        ("::ffff:203.0.113.9", "203.0.113.0/24"),
        ("2001:db8:1:2::9", "2001:db8:1::/48"),
        ("testclient", "-"),
    ):
        request = SimpleNamespace(
            client=SimpleNamespace(host=host), state=SimpleNamespace()
        )
        assert view.login_network_key(request) == network
    nowhere = SimpleNamespace(client=None, state=SimpleNamespace())
    assert view.login_network_key(nowhere) == "-"


async def test_the_owners_own_browser_has_a_budget_apart_from_its_neighbours(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = importlib.import_module(VIEW)
    core = view.AdminBootstrapCoreService
    for found, own in (("7", "browser:7|"), ("", ""), (OSError("no database"), "")):
        monkeypatch.setattr(core, "trusted_browser", _answering(found))
        request = _request("/login", "POST")
        request.scope["client"] = ("203.0.113.9", 4711)
        counted = await view.SessionViewService().know_browser(request, None, "someone")
        assert view.login_network_key(counted) == f"{own}203.0.113.0/24"
        assert (await view.network_turn(counted)).status_code == 200


async def test_a_refusal_by_the_networks_limit_carries_that_limits_count() -> None:
    view = importlib.import_module(VIEW)
    request, counted = _request(), _request()
    request.state.view_rate_limit = "the address's"
    counted.state.view_rate_limit = "the network's"

    async def refuses(_request: Request) -> Response:
        raise view.RateLimitExceeded.__new__(view.RateLimitExceeded)

    await view.within_limit(view.network_turn, request, counted)
    assert request.state.view_rate_limit == "the address's"
    with pytest.raises(view.RateLimitExceeded):
        await view.within_limit(refuses, request, counted)
    assert request.state.view_rate_limit == "the network's"


async def test_a_session_is_open_while_the_core_honours_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = importlib.import_module(VIEW).SessionViewService()
    for held in (None, SimpleNamespace(subject="7")):
        monkeypatch.setattr(service.core, "current", _answering(held))
        assert await service.still_open(None, "a token") is (held is not None)


def test_the_login_page_is_no_page_to_come_back_to() -> None:
    view = importlib.import_module(VIEW)
    request = _request()
    login = view._path(request, view.LOGIN_ROUTE)
    for back, kept in ((login, ""), (f"{login}/", ""), ("/orders", "/orders")):
        assert view._back(request, back) == kept


def _logout_path() -> str:
    return str(_app().url_path_for("auth.logout"))


async def test_the_login_page_leads_back_to_the_page_the_user_is_on() -> None:
    view = importlib.import_module(VIEW)
    own = str(_app().url_path_for("account.password"))
    at, out = quote(own, safe=""), _logout_path()
    for request, back in (
        (_request("/orders"), "%2Forders"),
        (_request("/rows", hx_request="true", hx_current_url=f"{BASE_URL}{own}"), at),
        (
            _request("/rows", hx_request="true", hx_current_url="https://x.example/p"),
            "",
        ),
        (_request("/rows", hx_request="true", hx_current_url="https://[x/p"), ""),
        (_request("/rows/1/delete", "POST", referer=f"{BASE_URL}{own}?q=1"), at),
        (_request("/rows/1/delete", "POST"), ""),
        (_request(out, "POST", referer=f"{BASE_URL}{own}"), ""),
    ):
        verdict = await view.SessionViewService().gate(request, None, "")
        assert not verdict.signed_in
        assert verdict.redirect.partition("next_path=")[2] == back


def test_only_a_page_that_answers_a_get_is_come_back_to() -> None:
    view = importlib.import_module(VIEW)

    async def answer(*_args: object) -> None: ...

    router = SimpleNamespace(
        routes=[
            Route("/form", answer, methods=["POST"]),
            Mount("/in", routes=[Route("/page", answer)]),
            Mount("/files", app=answer),
        ]
    )
    for path, kept in (
        ("/form", ""),
        ("/in/page", "/in/page"),
        ("/in/other", ""),
        ("/files/a.css", "/files/a.css"),
        ("/other", ""),
    ):
        request = _request("/x", "POST")
        request.scope["router"] = router
        assert view._on_this_host(request, f"{BASE_URL}{path}") == kept


# ── the gate, driven as the server drives it ──


class _Gated:
    """A gate over an app that answers 200 (`reached` counts), on an app object whose first
    middleware it is, or `first` is."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, first: object = None) -> None:
        self.module = importlib.import_module(GATE)
        self.monkeypatch = monkeypatch
        self.reached = 0
        self.sent: list[Any] = []
        self.gate = self.module.SessionGateMiddleware(self._inner)
        self.app = SimpleNamespace(
            middleware_stack=first or self.gate, user_middleware=[], router=None
        )

        @asynccontextmanager
        async def no_db() -> AsyncIterator[None]:
            yield None

        monkeypatch.setattr(self.module, "get_db_context", no_db)
        self.still_open(True)

    async def _inner(self, scope: Any, _receive: Any, send: Any) -> None:
        self.reached += 1
        if scope["type"] == "http":
            start = {"type": "http.response.start", "status": 200, "headers": []}
            await send(start)
            await send({"type": "http.response.body", "body": b""})

    def says(self, **verdict: Any) -> None:
        given = self.module.GateVerdict(**verdict)
        view = self.module.SessionViewService
        self.monkeypatch.setattr(view, "gate", _answering(given))

    def still_open(self, answer: object) -> None:
        """What the gate hears when it asks for the session again, as the answer starts."""
        view = self.module.SessionViewService
        self.monkeypatch.setattr(view, "still_open", _answering(answer))

    async def ask(
        self, kind: str = "http", method: str = "GET", **headers: str
    ) -> list[Any]:
        async def receive() -> dict[str, str]:
            return {"type": f"{kind}.startup"}

        async def send(message: Any) -> None:
            self.sent.append(message)

        self.sent = []
        scope = dict(_request("/closed", method, **headers).scope)
        await self.gate(scope | {"type": kind, "app": self.app}, receive, send)
        return self.sent


async def test_a_signed_in_request_goes_on_and_a_used_session_is_signed_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gated = _Gated(monkeypatch)
    gated.says(signed_in=True, subject="7", login="someone")
    assert (await gated.ask())[0]["headers"] == []
    await gated.ask("websocket")
    gated.says(signed_in=True, subject="7", login="someone", refreshed="again")
    ((name, value),) = (await gated.ask())[0]["headers"]
    assert name == b"set-cookie"
    assert value.startswith(f"{gated.module.SESSION_COOKIE}=again;".encode())
    assert gated.reached == 3
    for ended in (False, OSError("the database is down")):
        gated.still_open(ended)
        assert (await gated.ask())[0]["headers"] == []


async def test_a_response_that_writes_the_session_cookie_keeps_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = importlib.import_module(GATE)
    sent: list[Any] = []

    async def send(message: Any) -> None:
        sent.append(message)

    own = (b"set-cookie", f"{gate.SESSION_COOKIE}=its-own".encode())
    start = {"type": "http.response.start", "headers": [own]}
    await gate._refreshing(send, "again", 60)(start)
    assert sent[0]["headers"] == [own]


async def test_a_refusal_is_in_the_form_the_client_can_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gated = _Gated(monkeypatch)
    for signed_in, refused in ((False, 401), (True, 403)):
        gated.says(signed_in=signed_in, redirect="/go")
        page = (await gated.ask())[0]
        assert page["status"] == 303 and (b"location", b"/go") in page["headers"]
        assert (await gated.ask(method="POST"))[0]["status"] == refused
        form = (await gated.ask(method="POST", sec_fetch_mode="navigate"))[0]
        assert form["status"] == 303 and (b"location", b"/go") in form["headers"]
        htmx = (await gated.ask(hx_request="true"))[0]
        assert htmx["status"] == refused
        assert (b"hx-redirect", b"/go") in htmx["headers"]
        assert await gated.ask("websocket") == [
            {"type": "websocket.close", "code": 1008}
        ]
    assert gated.reached == 0


async def test_a_refused_sign_out_leads_to_the_login_and_clears_the_cookie() -> None:
    gate = importlib.import_module(GATE)
    verdict = gate.GateVerdict(signed_in=False, redirect="/login")
    out = _logout_path()
    for path, method, status, clears in (
        (out, "POST", 303, True),
        (out, "GET", 303, False),
        ("/x", "POST", 401, False),
    ):
        answer = gate._refusal(_request(path, method), verdict)
        assert answer.status_code == status
        assert ("set-cookie" in answer.headers) is clears


async def test_a_middleware_before_the_gate_stops_the_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gated = _Gated(monkeypatch, first=SimpleNamespace(app=None))
    with pytest.raises(RuntimeError, match="runs before the session gate"):
        await gated.ask("lifespan")
    assert gated.sent[0]["type"] == "lifespan.startup.failed"
    assert (await gated.ask())[0]["status"] == 500
    assert await gated.ask("websocket") == [{"type": "websocket.close", "code": 1011}]
    assert gated.reached == 0


async def test_the_guards_before_the_gate_and_the_lifespan_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gated = _Gated(monkeypatch)
    module = gated.module
    layers: Any = gated.gate
    for kind in (*module._BEFORE_GATE, module.ServerErrorMiddleware):
        outer = object.__new__(kind)
        outer.app = layers
        layers = outer
    gated.app.middleware_stack = layers
    await gated.ask("lifespan")
    await gated.ask("some-other-protocol")
    assert gated.reached == 2
    twice = object.__new__(module._BEFORE_GATE[0])
    twice.app = object.__new__(module._BEFORE_GATE[0])
    twice.app.app = gated.gate
    gated.app.middleware_stack = twice
    assert "runs before" in module.placement_problem(gated.app, gated.gate)
    endless = object.__new__(module.ServerErrorMiddleware)
    endless.app = endless
    gated.app.middleware_stack = endless
    assert "runs before" in module.placement_problem(gated.app, gated.gate)


def test_a_public_list_opens_no_more_than_it_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = importlib.import_module(GATE)
    for prefix in ("/", "static", "/a//b", "/.x"):
        with pytest.raises(ValueError):
            gate._check_prefixes((prefix,))
    assert gate._check_prefixes(("/open",)) == ("/open",)
    monkeypatch.setattr(gate, "_PREFIXES", ("/open",))
    for path, public in (("/open", True), ("/open/a", True), ("/opened", False)):
        assert gate.is_public({"path": path}) is public
    scope = {"path": "/root/", "root_path": "/root"}
    assert gate.route_path(scope) == "/"
    assert gate.route_path({"path": "/rootless", "root_path": "/root"}) == "/rootless"
    assert not gate.is_public({"path": "/a/../b"})
    assert not gate.is_public({"path": "/x", "app": None})
    monkeypatch.setattr(gate, "PUBLIC_ROUTE_NAMES", ("no.such.route",))
    assert not gate.is_public({"path": "/x", "app": _app()})


async def test_a_route_takes_only_the_user_the_gate_signed_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = importlib.import_module(GATE)
    request = _request()
    with pytest.raises(HTTPException):
        gate.signed_in(request)
    request.state.session_subject, request.state.session_login = "7", "someone"
    user = gate.signed_in(request)
    assert (user.subject, user.login) == ("7", "someone")
    for held in (None, SimpleNamespace(subject="8"), SimpleNamespace(subject="7")):
        monkeypatch.setattr(gate.SessionViewService, "locked", _answering(held))
        if held is not None and held.subject == "7":
            assert await gate.signed_in_locked(request, None) == user
            continue
        with pytest.raises(HTTPException) as refused:
            await gate.signed_in_locked(request, None)
        assert refused.value.status_code == 401

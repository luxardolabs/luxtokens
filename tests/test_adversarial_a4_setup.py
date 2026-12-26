"""Attacks on how this app wires the first-admin setup (fourth audit): what the documented settings
do to the one-time token's line, what is reachable with no account, a race for the first account, a
database emptied under a running app, and what the docs promise about INITIAL_ADMIN_*."""

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from fastapi.routing import APIRoute
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cli import bootstrap_on_startup
from app.core.app_logging import scrub
from app.core.logging_config import configure_logging
from app.core.rate_limit import limiter
from app.db.database import async_session_maker
from app.main import LOG_LEVELS, app, main
from app.models.user_model import User
from app.services.core import admin_bootstrap_core_service as core_module
from app.services.core.admin_bootstrap_core_service import (
    AdminBootstrapCoreService,
    BootstrapOutcome,
)

pytestmark = [pytest.mark.db]

PASSWORD = "a-long-enough-password"
DOCS = Path(__file__).resolve().parents[1] / "docs"
SESSION = "__Host-session"


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    limiter.reset()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost"
    ) as made:
        yield made
    limiter.reset()


@pytest.fixture
def token_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "admin-setup-token"
    monkeypatch.setattr(core_module, "SETUP_TOKEN_FILE", path)
    monkeypatch.delenv("INITIAL_ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("INITIAL_ADMIN_PASSWORD", raising=False)
    return path


@pytest.fixture
def root_logger() -> Iterator[None]:
    """The root logger's handlers and level put back after a test that configures the real logging."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    single = {name: logging.getLogger(name).level for name in LOG_LEVELS}
    yield
    root.handlers[:] = handlers
    root.setLevel(level)
    for name, own in single.items():
        logging.getLogger(name).setLevel(own)


def _form(token: str, login: str = "owner") -> dict[str, str]:
    return {
        "token": token,
        "login": login,
        "password": PASSWORD,
        "password_confirm": PASSWORD,
    }


async def _token(path: Path) -> str:
    await bootstrap_on_startup()
    return await asyncio.to_thread(path.read_text)


# ---- 1. the documented way to the token, under each documented LOG_LEVEL and LOG_FORMAT -----------


@pytest.mark.parametrize("log_format", ["json", "text"])
@pytest.mark.parametrize("level", ["DEBUG", "INFO", "WARNING", "ERROR"])
async def test_the_token_is_in_the_log_at_every_documented_level(
    db: AsyncSession,
    token_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    root_logger: None,
    level: str,
    log_format: str,
) -> None:
    """docs/reference/settings.md offers these four levels; every guide says the app writes the token
    to its log at every start with no account, read with `logs app | grep admin_bootstrap`."""
    await db.execute(delete(User))
    monkeypatch.setenv("LOG_LEVEL", level)
    monkeypatch.setenv("LOG_FORMAT", log_format)
    configure_logging(
        service="luxtokens",
        version="t",
        environment="production",
        levels=LOG_LEVELS,
        redact=scrub,
    )
    capfd.readouterr()
    token = await _token(token_file)
    for handler in logging.getLogger().handlers:
        handler.flush()
    said = capfd.readouterr()
    grepped = [
        line
        for line in (said.out + said.err).splitlines()
        if "admin_bootstrap" in line and token in line
    ]
    assert grepped, f"LOG_LEVEL={level}: no line of the log holds the setup token"


def test_the_server_s_start_keeps_those_levels(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[object] = []
    monkeypatch.setattr(
        "app.main.configure_logging", lambda **given: asked.append(given["levels"])
    )
    monkeypatch.setattr("app.main.uvicorn.run", lambda *_a, **_k: None)
    main()
    assert asked == [LOG_LEVELS]


# ---- 2. INITIAL_ADMIN_* as the guides describe it -------------------------------------------------


@pytest.mark.parametrize(
    ("username", "password"),
    [
        pytest.param("owner", PASSWORD, id="control"),
        pytest.param("owner@example.com", PASSWORD, id="email"),
        pytest.param("owner", "elevenchars", id="short"),
    ],
)
async def test_a_seed_the_app_refuses_is_one_the_guides_rule_out(
    db: AsyncSession,
    token_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    username: str,
    password: str,
) -> None:
    await db.execute(delete(User))
    monkeypatch.setenv("INITIAL_ADMIN_USERNAME", username)
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", password)
    result = await AdminBootstrapCoreService().bootstrap(db)
    if result.outcome is BootstrapOutcome.SEEDED:
        return
    assert result.outcome is BootstrapOutcome.SEED_REJECTED
    settings_md = await asyncio.to_thread((DOCS / "reference/settings.md").read_text)
    section = settings_md.split("## First account")[1].split("\n## ")[0]
    ruled_out = "12" in section if "short" in result.detail else "letters" in section
    assert ruled_out, (
        f"refused ({result.detail}), and settings.md's First account does not say so"
    )


# ---- 3. what answers with no account --------------------------------------------------------------


async def test_no_page_answers_before_the_first_account(
    client: httpx.AsyncClient, db: AsyncSession, token_file: Path
) -> None:
    await db.execute(delete(User))
    token = await _token(token_file)
    open_: list[str] = []
    seen = 0
    paths = {
        (method, re.sub(r"\{[^}]+\}", "1", route.path))
        for route in _routes(app.routes)
        for method in route.methods
    }
    for method, path in sorted(paths):
        if path.startswith(("/api/", "/health/")) or path in ("/setup", "/login"):
            continue
        seen += 1
        answer = await client.request(method, path)
        assert token not in answer.text + str(answer.headers)
        if answer.status_code not in (303, 401):
            open_.append(f"{method} {path} {answer.status_code}")
    assert seen > 30, seen
    assert open_ == []


def _routes(routes: object) -> Iterator[APIRoute]:
    """Every APIRoute the app serves, included routers' own walked too."""
    for route in routes if isinstance(routes, list) else []:
        if isinstance(route, APIRoute):
            yield route
            continue
        inner = getattr(route, "original_router", None) or getattr(route, "app", None)
        yield from _routes(getattr(inner, "routes", None))


async def test_a_signed_out_page_leads_to_setup_and_then_to_the_sign_in(
    client: httpx.AsyncClient, db: AsyncSession, token_file: Path
) -> None:
    await db.execute(delete(User))
    token = await _token(token_file)
    login = await client.get((await client.get("/trends")).headers["location"])
    assert login.headers["location"] == "/setup"
    page = await client.get("/setup")
    assert page.status_code == 200
    assert token not in page.text
    assert page.headers["cache-control"] == "no-store"
    done = await client.post("/setup", data=_form(token))
    assert (done.status_code, done.headers["location"]) == (303, "/login")
    assert (await client.get("/setup")).status_code == 404
    assert (await client.post("/setup", data=_form(token))).status_code == 404


@pytest.mark.parametrize(
    ("origin", "status"),
    [
        pytest.param("http://localhost", 303, id="control"),
        pytest.param("https://localhost", 303, id="behind-tls-proxy"),
        pytest.param("https://localhost:8443", 303, id="proxy-on-another-port"),
        pytest.param("https://evil.example", 403, id="cross-site"),
        pytest.param("null", 403, id="opaque"),
    ],
)
async def test_the_form_posts_from_this_site_only(
    client: httpx.AsyncClient,
    db: AsyncSession,
    token_file: Path,
    origin: str,
    status: int,
) -> None:
    await db.execute(delete(User))
    token = await _token(token_file)
    answer = await client.post("/setup", data=_form(token), headers={"origin": origin})
    assert answer.status_code == status


# ---- 4. two first admins at once, and an emptied database -----------------------------------------


@pytest.mark.usefixtures("real_commits")
async def test_two_setups_at_once_make_one_account(
    client: httpx.AsyncClient, token_file: Path
) -> None:
    token = await _token(token_file)
    answers = await asyncio.gather(
        *(client.post("/setup", data=_form(token, f"owner{n}")) for n in range(4))
    )
    assert sorted(a.status_code for a in answers) == [303, 404, 404, 404]
    async with async_session_maker() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 1
    assert not await asyncio.to_thread(token_file.exists)


async def test_an_emptied_database_ends_old_sessions_and_the_old_token(
    client: httpx.AsyncClient, db: AsyncSession, token_file: Path
) -> None:
    """The users table emptied under a running app: the old token and session claim nothing, a
    restart opens /setup again, and the same name made again does not revive the old session."""
    await db.execute(delete(User))
    first = await _token(token_file)
    await client.post("/setup", data=_form(first))
    signed = await client.post("/login", data={"login": "owner", "password": PASSWORD})
    old = signed.cookies[SESSION]
    cookie = {"cookie": f"{SESSION}={old}"}
    assert (await client.get("/docs", headers=cookie)).status_code in (200, 307, 303)
    assert (await client.get("/account/password", headers=cookie)).status_code == 200
    await db.execute(delete(User))
    client.cookies.clear()
    assert (await client.get("/account/password", headers=cookie)).status_code == 303
    assert (await client.post("/setup", data=_form(first))).status_code == 403
    second = await _token(token_file)
    assert second != first
    assert (await client.post("/setup", data=_form(second))).status_code == 303
    assert (await client.get("/account/password", headers=cookie)).status_code == 303


async def test_the_json_line_carries_the_token_where_the_guides_say(
    db: AsyncSession,
    token_file: Path,
    capfd: pytest.CaptureFixture[str],
    root_logger: None,
) -> None:
    """docs/ADMIN.md: the line reads `open /setup and enter the token <token>`."""
    await db.execute(delete(User))
    configure_logging(
        service="luxtokens", version="t", environment="production", redact=scrub
    )
    capfd.readouterr()
    token = await _token(token_file)
    said = capfd.readouterr()
    lines = [
        json.loads(line)
        for line in (said.out + said.err).splitlines()
        if "admin_bootstrap" in line
    ]
    assert [line["attributes"]["setup"] for line in lines] == [
        f"open /setup and enter the token {token}"
    ]

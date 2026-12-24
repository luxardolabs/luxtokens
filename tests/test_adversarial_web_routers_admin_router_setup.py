"""Attacks on the first-admin setup as this app wires it (LUXTOKENS-221): what an anonymous caller
can make /setup read, what a restart does to its token, and what its refusals say."""

import asyncio
import logging
import os
import stat
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Message, Scope

from app.cli import bootstrap_on_startup
from app.core.app_logging import scrub
from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.crud import admin_bootstrap_crud
from app.main import app
from app.models.user_model import User
from app.services.core import admin_bootstrap_core_service as core_module
from tests.stalls import loop_held

pytestmark = [pytest.mark.db]

MIB = 1024 * 1024
FORM_LIMIT = 2 * MIB  # far above any setup form, which is a few hundred bytes
PASSWORD = "a-long-enough-password"
URLENCODED = b"application/x-www-form-urlencoded"
MULTIPART = b"multipart/form-data; boundary=b"
# A complete setup form, then a file in a field the form does not have.
FORM_AND_FILE = (
    b"".join(
        b'--b\r\nContent-Disposition: form-data; name="%s"\r\n\r\nx\r\n' % name
        for name in (b"token", b"login", b"password", b"password_confirm")
    )
    + b'--b\r\nContent-Disposition: form-data; name="pad"; filename="x"\r\n'
    b"Content-Type: application/octet-stream\r\n\r\n"
)
END = b"\r\n--b--\r\n"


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


def _form(token: str) -> dict[str, str]:
    return {
        "token": token,
        "login": "owner",
        "password": PASSWORD,
        "password_confirm": PASSWORD,
    }


def _temp_bytes() -> int:
    """The bytes this process holds in open, already unlinked files (a spooled upload)."""
    total = 0
    for fd in Path("/proc/self/fd").iterdir():
        try:
            st = os.stat(fd)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and st.st_nlink == 0:
            total += st.st_size
    return total


async def _post_stream(
    path: str,
    content_type: bytes,
    first: bytes,
    chunk: bytes,
    size: int,
    end: bytes = b"",
) -> tuple[int, int, int]:
    """(status, body bytes the app took before it answered, bytes it then held in temporary files)
    for an anonymous POST of about `size` bytes, streamed as uvicorn hands a body over: the app
    decides how much of it to take."""
    taken = 0
    on_disk = 0
    answered: list[tuple[int, int]] = []

    async def receive() -> Message:
        nonlocal taken, on_disk
        await asyncio.sleep(0)
        body = first if taken == 0 and first else chunk
        more = taken + len(body) < size
        if not more:
            body += end
            on_disk = _temp_bytes()
        taken += len(body)
        return {"type": "http.request", "body": body, "more_body": more}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            answered.append((message["status"], taken))

    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [
            (b"host", b"localhost"),
            (b"content-type", content_type),
            (b"content-length", str(size).encode()),
        ],
        "client": ("192.0.2.9", 40000),
        "server": ("localhost", 80),
    }
    await app(scope, receive, send)
    status, read = answered[0]
    return status, read, on_disk


# ---- 1. an anonymous body of any size ------------------------------------------------------------


async def test_setup_does_not_spool_an_anonymous_upload_of_any_size_to_disk(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """/setup stays public once an admin exists (it answers 404), so its form needs a size cap."""
    await admin_bootstrap_crud.add_admin(
        db, "owner", hash_password(PASSWORD), must_change_password=False
    )
    status, taken, on_disk = await _post_stream(
        "/setup", MULTIPART, FORM_AND_FILE, b"a" * 65536, 64 * MIB, END
    )
    assert taken <= FORM_LIMIT, (
        f"answered {status} after reading {taken / MIB:.0f} MiB, "
        f"{on_disk / MIB:.0f} MiB of it in a temporary file"
    )


async def test_the_setup_rate_limit_refuses_a_large_upload_before_it_is_read(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    """Past 5 a minute the caller is refused: the refusal must not cost the whole body."""
    await db.execute(delete(User))
    seen = [
        (await _post_stream("/setup", MULTIPART, FORM_AND_FILE, b"a", 1, END))[0]
        for _ in range(6)
    ]
    assert seen[-1] == 429, seen
    status, taken, on_disk = await _post_stream(
        "/setup", MULTIPART, FORM_AND_FILE, b"a" * 65536, 64 * MIB, END
    )
    assert taken <= FORM_LIMIT, (
        f"a {status} after reading {taken / MIB:.0f} MiB, "
        f"{on_disk / MIB:.0f} MiB of it in a temporary file"
    )


async def test_control_one_long_urlencoded_field_is_cut_off(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    status, taken, _ = await _post_stream(
        "/setup", URLENCODED, b"token=", b"a" * 65536, 64 * MIB
    )
    assert status == 413
    assert taken <= FORM_LIMIT


async def _longest_stall(work: Callable[[], object]) -> float:
    """The longest the app held its loop while `work` ran."""
    async with loop_held() as held:
        result = work()
        if asyncio.iscoroutine(result):
            await result
    return held.longest


async def test_a_form_of_many_fields_does_not_stall_every_other_request(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    stall = await _longest_stall(
        lambda: _post_stream("/setup", URLENCODED, b"", b"a=&" * 21845, 16 * MIB)
    )
    assert stall < 0.5, f"the event loop stalled {stall:.2f} s on one anonymous POST"


async def test_control_the_device_api_refuses_a_large_body_unread(
    client: httpx.AsyncClient, db: AsyncSession
) -> None:
    status, taken, _ = await _post_stream(
        "/api/v1/devices/register", b"application/json", b"", b"a" * 65536, 64 * MIB
    )
    assert (status, taken) == (413, 0)


async def test_control_a_small_setup_form_is_answered(
    client: httpx.AsyncClient, db: AsyncSession, token_file: Path
) -> None:
    await db.execute(delete(User))
    assert (await client.post("/setup", data=_form("wrong"))).status_code == 403


# ---- 2. the token across a restart ----------------------------------------------------------------


async def _start(caplog: pytest.LogCaptureFixture) -> str:
    """The setup token one start writes to the log, through the lifespan's own hook."""
    caplog.clear()
    with caplog.at_level(logging.INFO):
        await bootstrap_on_startup()
    lines = [str(r.__dict__["setup"]) for r in caplog.records if "setup" in r.__dict__]
    assert len(lines) == 1
    return lines[0].rsplit(" ", 1)[1]


async def test_a_restart_prints_the_same_token_which_still_works(
    client: httpx.AsyncClient,
    db: AsyncSession,
    token_file: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """docs/ADMIN.md: a restart (docker restart, `restart: unless-stopped`) keeps the container's
    /tmp, as this does, and so the token; recreating the container replaces it (the next test)."""
    await db.execute(delete(User))
    first = await _start(caplog)
    second = await _start(caplog)
    answer = await client.post("/setup", data=_form(first))
    assert second == first
    assert answer.status_code == 303


async def test_control_a_start_on_a_new_filesystem_prints_a_new_token(
    client: httpx.AsyncClient,
    db: AsyncSession,
    token_file: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await db.execute(delete(User))
    first = await _start(caplog)
    await asyncio.to_thread(
        token_file.unlink
    )  # a recreated container has an empty /tmp
    second = await _start(caplog)
    assert second != first
    assert (await client.post("/setup", data=_form(first))).status_code == 403
    assert (await client.post("/setup", data=_form(second))).status_code == 303


# ---- 3. what holds --------------------------------------------------------------------------------


async def test_no_setup_refusal_echoes_or_logs_the_token_or_password(
    client: httpx.AsyncClient,
    db: AsyncSession,
    token_file: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await db.execute(delete(User))
    token = await _start(caplog)
    caplog.clear()
    caplog.set_level(logging.DEBUG)
    capsys.readouterr()
    partial = _form(token)
    del partial["password_confirm"]
    mismatch = {**_form(token), "password_confirm": "something-else-entirely"}
    bad_login = {**_form(token), "login": "owner@example.com"}
    as_file = {"token": ("t", token.encode())}
    answers = [
        await client.post("/setup", data=partial),
        await client.post("/setup", data=mismatch),
        await client.post("/setup", data=bad_login),
        await client.post("/setup", data=partial, files=as_file),
    ]
    assert [a.status_code for a in answers] == [422, 400, 400, 422]
    out = capsys.readouterr()
    text = "".join(a.text for a in answers) + caplog.text + out.out + out.err
    assert token not in text
    assert PASSWORD not in text
    assert await db.scalar(select(func.count()).select_from(User)) == 0


async def test_the_redactor_leaves_the_setup_token_readable_in_the_log(
    client: httpx.AsyncClient,
    db: AsyncSession,
    token_file: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await db.execute(delete(User))
    token = await _start(caplog)
    line = {"setup": f"open /setup and enter the token {token}"}
    assert scrub(line) == line

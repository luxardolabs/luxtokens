"""app.main as assembled, with the settings an operator can give it: the start as its own process,
the OTLP token's guess limit, and the zones the pages and the store must agree on."""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, available_timezones

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import DatabaseSettings, Settings, settings
from app.core.rate_limit import limiter
from app.db.database import async_session_maker
from app.main import app

METRICS = "/api/v1/otlp/v1/metrics"


def _rate_the_app_starts_with(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> str | None:
    """OTLP__RATE_LIMIT as the environment gives it: what the app runs with, None when it refuses
    to start."""
    monkeypatch.setenv("OTLP__RATE_LIMIT", value)
    try:
        return Settings().otlp.rate_limit
    except ValidationError:
        return None


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("3/minute", id="control"),
        pytest.param("3", id="number_alone"),
        pytest.param("3/min", id="min"),
        pytest.param("", id="blank"),
        pytest.param("0/minute", id="none_at_all"),
    ],
)
async def test_the_token_guesses_are_limited_at_any_rate_the_app_starts_with(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rate the limiter cannot read is refused at the start: it would limit nothing."""
    rate = _rate_the_app_starts_with(value, monkeypatch)
    assert (rate is None) is (value != "3/minute")
    if rate is None:
        return
    limiter.reset()
    monkeypatch.setattr(settings.otlp, "rate_limit", rate)
    transport = httpx.ASGITransport(app=app, client=("10.0.0.77", 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        codes = [
            (
                await c.post(
                    METRICS,
                    content=b"",
                    headers={
                        "Authorization": f"Bearer {n:040d}",
                        "Content-Type": "application/x-protobuf",
                    },
                )
            ).status_code
            for n in range(1_300)
        ]
    assert 429 in codes, f"{len(codes)} token guesses in a row: {set(codes)}"


@pytest.mark.parametrize(
    ("url", "secret"),
    [
        pytest.param(
            "luxtokens:Qz7kWv9x@127.0.0.1:1/luxtokens", "Qz7kWv9x", id="control"
        ),
        pytest.param(
            "luxtokens:Qz7@k:Wv9x@127.0.0.1:1/luxtokens", "Wv9x", id="at_and_colon"
        ),
        pytest.param("luxtokens:Qz7@kWv9x@127.0.0.1:1/luxtokens", "kWv9x", id="at"),
        pytest.param("luxtokens:Qz7/kWv9x@127.0.0.1:1/luxtokens", "kWv9x", id="slash"),
    ],
)
def test_a_start_that_fails_never_prints_the_database_password(
    url: str, secret: str
) -> None:
    code = (
        "import app.db.db_wait as w; w.wait_for_database.__kwdefaults__.update(deadline=2.0)\n"
        "import app.main as m; m.PORT = 18099; m.HOST = '127.0.0.1'; m.main()"
    )
    ran = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "DATABASE__URL": f"postgresql+asyncpg://{url}"},
        capture_output=True,
        text=True,
        timeout=100,
        check=False,
    )
    out = ran.stdout + ran.stderr
    assert ran.returncode != 0
    assert secret not in out


@pytest.mark.parametrize(
    ("url", "said"),
    [
        pytest.param("u:p%40w@db:5432/n", None, id="control-encoded"),
        pytest.param("u:Qz7#kW?v9x@db:5432/n", None, id="hash-and-question"),
        pytest.param(
            "u:Qz7@kWv9x@db:5432/n",
            "any other (user name, password, options) as %40",
            id="at",
        ),
        pytest.param("u:Qz7kWv9x@db:port/n", "is not a database URL", id="port"),
    ],
)
def test_a_database_url_is_taken_or_refused_without_quoting_it(
    url: str, said: str | None
) -> None:
    whole = f"postgresql+asyncpg://{url}"
    if said is None:
        assert DatabaseSettings(url=SecretStr(whole)).url.get_secret_value() == whole
        return
    with pytest.raises(ValidationError) as refused:
        DatabaseSettings(url=SecretStr(whole))
    assert said in str(refused.value) and "Wv9x" not in str(refused.value)


async def test_every_zone_the_app_starts_with_is_the_same_zone_in_the_store(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store cuts days by DEFAULT_TIMEZONE, the pages by the same name in Python."""
    differ = {}
    known = 0
    for name in sorted(available_timezones() | {"localtime", "posixrules", "Factory"}):
        monkeypatch.setenv("DEFAULT_TIMEZONE", name)
        try:
            Settings()
        except ValidationError:
            continue
        for at in (
            datetime(2026, 12, 1, 12, tzinfo=UTC),
            datetime(2027, 7, 1, 12, tzinfo=UTC),
        ):
            try:
                async with db.begin_nested():
                    there = await db.scalar(
                        text("SELECT CAST(:at AS timestamptz) AT TIME ZONE :zone"),
                        {"at": at, "zone": name},
                    )
            except DBAPIError as e:
                differ[name] = type(e).__name__
                break
            here = at.astimezone(ZoneInfo(name)).replace(tzinfo=None)
            if here != there:
                differ[name] = f"{at:%b}: page {here:%H:%M}, store {there:%H:%M}"
        known += 1
    assert known > 300
    assert differ == {}


INFLUX_TOKEN = "influx-token-Kd83hZ"
TYPED = "typed-password-Vb71"
EMAIL = "partner@example.com"


async def _run_the_start(
    env: dict[str, str], visit: bool
) -> tuple[int | None, str, float, float]:
    """The image's start as a process on this test's database: (exit code, its output, seconds to
    its first answer, seconds from SIGTERM to its end)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        f"import app.main as m; m.PORT = {port}; m.HOST = '127.0.0.1'; m.main()",
        env={**os.environ, **env},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    began = time.monotonic()
    up = stop = 0.0
    talking = asyncio.create_task(server.communicate())
    async with httpx.AsyncClient(base_url=f"http://localhost:{port}", timeout=30) as c:
        while not up and not talking.done() and time.monotonic() - began < 90:
            try:
                await c.get("/health/live")
                up = time.monotonic() - began
            except httpx.TransportError:
                await asyncio.sleep(0.1)
        if up and visit:
            await c.get("/health/ready")
            await c.get(f"/trends?user={EMAIL}")
            sent = await c.post(
                "/login",
                data={"login": EMAIL, "password": TYPED},
                headers={"Origin": f"http://localhost:{port}"},
            )
            assert sent.status_code == 401
            at = str((int(time.time()) - 60) * 10**9)
            point = {
                "timeUnixNano": at,
                "asDouble": 1.0,
                "attributes": [{"key": "user.email", "value": {"stringValue": EMAIL}}],
            }
            metric = {
                "name": "claude_code.cost.usage",
                "sum": {"aggregationTemporality": 1, "dataPoints": [point]},
            }
            body = {"resourceMetrics": [{"scopeMetrics": [{"metrics": [metric]}]}]}
            token = settings.otlp.token.get_secret_value()
            stored = await c.post(
                METRICS,
                content=json.dumps(body),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
            )
            assert stored.status_code == 200
            await asyncio.sleep(3)
    if not talking.done():
        began = time.monotonic()
        server.send_signal(signal.SIGTERM)
        try:
            await asyncio.wait_for(asyncio.shield(talking), 60)
        except TimeoutError:
            server.kill()
        stop = time.monotonic() - began
    out, _ = await talking
    return server.returncode, out.decode(), up, stop


@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
async def test_no_secret_reaches_the_log_with_a_silent_influxdb(
    real_commits: None, level: str
) -> None:
    """InfluxDB takes the connection and never answers: the app starts, serves and stops inside
    compose's 20 s, and no line holds a secret, a typed password or an email."""

    async def silent(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        await reader.read()
        writer.close()
        await writer.wait_closed()

    influx = await asyncio.start_server(silent, "127.0.0.1", 0)
    where = influx.sockets[0].getsockname()[1]
    env = {
        "LOG_LEVEL": level,
        "INFLUX__URL": f"http://127.0.0.1:{where}",
        "INFLUX__ORG": "o",
        "INFLUX__TOKEN": INFLUX_TOKEN,
        "METRIC_HOSTS": "desk",
    }
    code, out, up, stop = await _run_the_start(env, visit=True)
    influx.close()
    await influx.wait_closed()
    assert 0 < up < 60
    assert stop < 20
    secrets = {
        "influx": INFLUX_TOKEN,
        "otlp": settings.otlp.token.get_secret_value(),
        "key": os.environ["SECRET_KEY"],
        "typed": TYPED,
        "email": EMAIL,
        "traceback": "Traceback",
    }
    assert [k for k, v in secrets.items() if v in out] == []


@pytest.mark.parametrize("table", ["users", "device"])
async def test_a_start_on_a_schema_behind_the_code_ends_or_is_not_ready(
    real_commits: None, table: str
) -> None:
    """This test's own database without one of the migrations' tables (put back after): the
    process ends with an error in seconds, or starts and stops cleanly; it never hangs."""
    async with async_session_maker() as s, s.begin():
        await s.execute(text(f"ALTER TABLE {table} RENAME TO {table}_away"))
    try:
        code, out, up, stop = await _run_the_start({}, visit=False)
    finally:
        async with async_session_maker() as s, s.begin():
            await s.execute(text(f"ALTER TABLE {table}_away RENAME TO {table}"))
    if table == "users":
        assert (up, stop) == (0, 0)
        assert code not in (0, None)
        assert "users" in out
    else:
        assert up > 0
        assert stop < 20

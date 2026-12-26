"""The settings the start takes and refuses, the log's email mask on hostile request targets, the
waiting list at its cap, the 405 that leads to Today, and the telemetry script's states. Each
test asserts the safe or documented behaviour; the ones named control pass."""

import asyncio
import importlib.util
import json
import os
import socket
import sys
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.app_logging import masked
from app.core.config import DatabaseSettings, OtlpSettings, Settings, settings
from app.core.rate_limit import limiter
from app.main import app
from app.models.device_model import Device, DeviceWaitingKey
from app.models.enum_model import (
    DeviceStatus,
    HardwareModel,
    NightMode,
    ThemeScheme,
    TimeFormat,
)
from app.services.core.device_core_service import (
    DEFAULT_PACK,
    UNCLAIMED_KEPT,
    WAITING_KEPT,
)
from tests.test_adversarial_api_v1_routers_device_router import at_address, register

METRICS = "/api/v1/otlp/v1/metrics"
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "claude_telemetry.py"
TOKEN = "t" * 40 + "AB12"
ENDPOINT = "https://luxtokens.example.net/api/v1/otlp"


@pytest.fixture(autouse=True)
def _fresh_limits() -> Iterator[None]:
    limiter.reset()
    yield
    limiter.reset()


# --- 1. database URLs the driver takes ---


@pytest.mark.parametrize(
    ("rest", "user", "host"),
    [
        pytest.param("u:p@db:5432/n", "u", "db", id="control"),
        pytest.param("u:p%40w@db:5432/n", "u", "db", id="encoded-at"),
        pytest.param("u:p%2Fw%3A@db/n", "u", "db", id="encoded-slash-no-port"),
        pytest.param("u@db:5432/n", "u", "db", id="no-password"),
        pytest.param("u:p@[fd00::5]:5432/n", "u", "fd00::5", id="ipv6"),
        pytest.param("u:p@/n?host=/var/run/postgresql", "u", None, id="socket"),
        pytest.param("/n?host=/var/run/postgresql", None, None, id="socket-no-user"),
        pytest.param("u:p@db:5432/n?ssl=require", "u", "db", id="ssl"),
        pytest.param(
            "u:p@/n?host=a:5432&host=b:5432", "u", None, id="two-hosts-in-the-query"
        ),
        pytest.param("me%40corp:p@db:5432/n", "me@corp", "db", id="user-at-realm"),
        pytest.param(
            "u:p@db:5432/n?passfile=/run/a%40b", "u", "db", id="at-in-the-query"
        ),
    ],
)
async def test_a_database_url_the_driver_takes_starts_the_app(
    rest: str, user: str | None, host: str | None
) -> None:
    whole = f"postgresql+asyncpg://{rest}"
    read = make_url(whole)
    assert (read.username, read.host) == (user, host)
    engine = create_async_engine(whole)
    engine.dialect.create_connect_args(engine.url)
    await engine.dispose()
    assert DatabaseSettings(url=SecretStr(whole)).url.get_secret_value() == whole


@pytest.mark.parametrize(
    "rest",
    [
        "u:Qz7kWv9x/n",
        "u:Qz7kWv9x@db:54x/n",
        "u:Qz7@Wv9x@db/n",
        "u:Qz7kWv9x@db:5432:1/n",
    ],
)
def test_a_refused_start_never_quotes_the_url(
    rest: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE__URL", f"postgresql+asyncpg://{rest}")
    with pytest.raises(ValidationError) as refused:
        Settings()
    assert "Wv9x" not in str(refused.value)


@pytest.mark.parametrize(
    "rest", ["me@corp:p@db:5432/n", "u:p@x@db/n", "u:p@db:5432/n?passfile=/run/a@b"]
)
def test_a_second_raw_at_is_refused_with_what_to_write(rest: str) -> None:
    with pytest.raises(ValidationError, match="user name, password, options"):
        DatabaseSettings(url=SecretStr(f"postgresql+asyncpg://{rest}"))


# --- 2. rates the limiter takes ---


@pytest.mark.parametrize(
    "value",
    [
        "3/minute",
        "3 per minute",
        "3/1 minute",
        "3/2minutes",
        "3 per 1 hour",
        "3/minute;1000/hour",
        "1000/hour, 3/minute",
        "3/MINUTE",
        " 3/minute ",
        "3/0minute",
        "3/month",
    ],
)
async def test_a_rate_the_start_takes_limits_the_guesses(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        rate = OtlpSettings(token=SecretStr(TOKEN), rate_limit=value).rate_limit
    except ValidationError:
        pytest.fail(f"{value!r} refused")
    monkeypatch.setattr(settings.otlp, "rate_limit", rate)
    transport = httpx.ASGITransport(app=app, client=("10.0.0.78", 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        codes = [
            (await c.post(METRICS, headers={"Authorization": "Bearer x"})).status_code
            for _ in range(5)
        ]
    assert codes == [401, 401, 401, 429, 429]


@pytest.mark.parametrize(
    "name", ["right/America/Chicago", "posix/America/Chicago", "America", "../UTC", ""]
)
def test_an_odd_zone_is_refused_with_a_setting_error(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEFAULT_TIMEZONE", name)
    with pytest.raises(ValidationError):
        Settings()


# --- 3. the mask's cost on one request target (httptools takes up to 64 KiB) ---


@pytest.mark.parametrize(
    "unit",
    [
        pytest.param("x", id="control-plain"),
        pytest.param("a" * 64 + "@" + ".a" * 126, id="dots"),
        pytest.param("a" * 64 + "%40" + "%2Ea" * 126, id="encoded-dots"),
        pytest.param("a" * 64 + "%40" + "%252Ea" * 126, id="twice-encoded-dots"),
        pytest.param("%61" * 64 + "%40" + "%2E" * 253, id="only-escapes"),
        pytest.param("%61" * 64 + "%40" + "%25" * 253, id="only-percents"),
        pytest.param("%61" * 64 + "%40" + "%252E" * 126, id="only-dots-twice"),
    ],
)
def test_one_request_target_never_holds_the_event_loop(unit: str) -> None:
    line = (unit * (64_000 // len(unit) + 1))[:64_000]
    began = time.perf_counter()
    masked(line)
    took = time.perf_counter() - began
    assert took < 0.25, f"{took:.2f} s on the event loop for one line"


PERCENTS = "%61" * 64 + "%40" + "%25" * 253


@pytest.mark.parametrize(
    ("unit", "size"),
    [("x", 64_000), (PERCENTS, 64_000)],
    ids=["control-plain", "percents"],
)
async def test_one_strangers_request_never_stops_the_server(
    real_commits: None, unit: str, size: int
) -> None:
    """The app as its own process on this container's loopback: one signed-out request with a long
    target, and how long the liveness probe sent just after it waits."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        f"import app.main as m; m.PORT = {port}; m.HOST = '127.0.0.1'; m.main()",
        env=dict(os.environ),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with httpx.AsyncClient(
            base_url=f"http://localhost:{port}", timeout=60
        ) as c:
            for _ in range(600):
                try:
                    await c.get("/health/live")
                    break
                except httpx.TransportError:
                    await asyncio.sleep(0.1)
            target = "/health/live?q=" + (unit * (size // len(unit) + 1))[:size]
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            began = time.perf_counter()
            writer.write(f"GET {target} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
            await writer.drain()
            status = await reader.readline()
            alive = await c.get("/health/live")
            took = time.perf_counter() - began
            writer.close()
    finally:
        server.terminate()
        await server.wait()
    assert alive.status_code == 200
    assert b" 200 " in status and took < 1.0, (
        f"{status!r}, the probe waited {took:.2f} s"
    )


@pytest.mark.parametrize(
    "written",
    [
        "owner@example.com",
        "owner%40example%2ecom",
        "owner%2540example%252ecom",
        "owner%252540example.com",
        "o%27brien.owner%40example.co.uk",
        "owner%40xn--exmple-cua.com",
        "owner%40ex%25C3%25A4mple.com",
    ],
)
def test_control_each_written_address_is_masked(written: str) -> None:
    said = masked(f"GET /trends?user={written}&range=7d")
    assert "owner" not in said and "ex" not in said, said


# --- 4. the waiting list at its cap ---


async def _full_list(db: AsyncSession, keys: int) -> None:
    """The cap's displays, each with `keys` registrations beside it, from 250 addresses."""
    now = datetime.now(UTC)
    ids = [uuid.uuid4() for _ in range(UNCLAIMED_KEPT)]
    db.add_all(
        Device(
            id=i,
            mac_address=f"70:B8:F6:0B:{n // 256:02X}:{n % 256:02X}",
            hardware_model=HardwareModel.D1001,
            status=DeviceStatus.UNCLAIMED,
            api_key_prefix=f"p{n:07d}",
            api_key_hash=f"{n:064d}",
            claim_address=f"198.51.100.{n % 250}",
            last_seen_at=now,
            brightness_day=80,
            brightness_night=20,
            night_start_hour=22,
            night_end_hour=7,
            theme_pack=DEFAULT_PACK,
            theme_scheme=ThemeScheme.DARK,
            time_format=TimeFormat.TWELVE,
            night_mode=NightMode.DIM,
            clock_flip=False,
            auto_update=True,
        )
        for n, i in enumerate(ids)
    )
    await db.flush()
    db.add_all(
        DeviceWaitingKey(
            id=uuid.uuid4(),
            device_id=i,
            key_prefix=f"w{n:04d}{k:03d}",
            key_hash="0" * 64,
            claim_code_expires_at=now + timedelta(days=1),
            claim_address=f"198.51.100.{(n + k) % 250}",
            waiting_since=now,
        )
        for n, i in enumerate(ids)
        for k in range(keys)
    )
    await db.flush()
    db.expire_all()


@pytest.mark.parametrize("keys", [0, WAITING_KEPT], ids=["control-none", "all-full"])
async def test_a_registration_at_the_cap_is_quick(db: AsyncSession, keys: int) -> None:
    await _full_list(db, keys)
    async with at_address("192.0.2.10") as desk:
        began = time.perf_counter()
        await register(desk)
        took = time.perf_counter() - began
    assert took < 1.0, f"{took:.2f} s, one registration at a time"


# --- 5. a page asked for where only a form is taken ---


async def test_an_api_path_keeps_its_405(admin_client: httpx.AsyncClient) -> None:
    for path in (METRICS, "/api/v1/devices/register"):
        answer = await admin_client.get(path)
        assert (answer.status_code, answer.json()["error"]) == (
            405,
            "METHOD_NOT_ALLOWED",
        )


async def test_the_405_redirect_ends_on_a_page(admin_client: httpx.AsyncClient) -> None:
    first = await admin_client.get("/logout")
    assert (first.status_code, first.headers["location"]) == (303, "/")
    assert (await admin_client.get("/")).status_code == 200


# --- 6. the telemetry script ---


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("claude_telemetry_r2", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ct = _load()


@pytest.fixture
def managed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "ClaudeCode" / "managed-settings.json"
    path.with_suffix(".d").mkdir(parents=True)
    monkeypatch.setattr(ct, "managed_path", lambda platform=sys.platform: path)
    monkeypatch.setattr(ct.os, "geteuid", lambda: 0)
    monkeypatch.setattr(
        ct, "probe", lambda endpoint, header: {"metrics": "200", "logs": "200"}
    )
    monkeypatch.setattr(ct.getpass, "getpass", lambda prompt="": TOKEN)
    return path


def _run(args: list[str]) -> str:
    """The script's ending: its code, or its own message; anything else it raises is a crash."""
    try:
        return str(ct.main(args))
    except SystemExit as said:
        return str(said.code)


SET = ["set", "--endpoint", ENDPOINT]


@pytest.mark.parametrize("command", [SET, ["check"]], ids=["set", "check"])
@pytest.mark.parametrize(
    "state",
    ["control-empty", "hidden", "dangling", "folder", "list", "env-list", "garbage"],
)
def test_every_drop_in_state_ends_with_the_scripts_own_words(
    managed: Path, capsys: pytest.CaptureFixture[str], command: list[str], state: str
) -> None:
    managed.write_text(json.dumps(ct.merged({}, TOKEN, ENDPOINT)))
    drop = managed.with_suffix(".d") / "10-other.json"
    if state == "hidden":
        drop.with_name(".10.json").write_text("not json")
    elif state == "dangling":
        drop.symlink_to(managed.parent / "gone.json")
    elif state == "folder":
        drop.mkdir()
    elif state == "list":
        drop.write_text(json.dumps([TOKEN]))
    elif state == "env-list":
        drop.write_text(json.dumps({"env": [f"OTEL_X={TOKEN}"]}))
    elif state == "garbage":
        drop.write_text(f"{{{TOKEN}")
    said = _run(command)
    out = capsys.readouterr()
    assert TOKEN not in said + out.out + out.err
    if state in ("control-empty", "hidden", "dangling", "folder"):
        assert said == "0"
    else:
        assert said != "0" and "10-other.json" in said + out.out


@pytest.mark.parametrize("held", [b"", b"\xef\xbb\xbf{}", b'{"env": null}'])
def test_control_set_writes_over_an_empty_file(managed: Path, held: bytes) -> None:
    managed.write_bytes(held)
    managed.chmod(0o640)
    assert _run(SET) == "0"
    wrote = json.loads(managed.read_text())
    assert wrote == {
        "otelHeadersHelper": "",
        "env": ct.intake_env(TOKEN, ENDPOINT),
    }
    assert managed.stat().st_mode & 0o777 == 0o640
    backups = list(managed.parent.glob("*.bak-*"))
    assert [b.stat().st_mode & 0o777 for b in backups] == [0o600]


def test_control_check_on_a_machine_the_released_script_set_up(
    managed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    managed.write_text(json.dumps({"env": ct.intake_env(TOKEN, ENDPOINT)}))
    assert _run(["check", "--endpoint", ENDPOINT]) == "0"
    out = capsys.readouterr().out
    assert "otelHeadersHelper is not turned off" in out and TOKEN not in out


@pytest.mark.parametrize("text", [TOKEN.encode("utf-16"), TOKEN.encode() + b"\xff"])
def test_a_token_file_in_another_encoding_ends_with_the_scripts_own_words(
    managed: Path, tmp_path: Path, text: bytes
) -> None:
    given = tmp_path / "token"
    given.write_bytes(text)
    said = _run([*SET, "--token-file", str(given)])
    assert said not in ("0", "None") and TOKEN not in said
    assert not managed.exists()
